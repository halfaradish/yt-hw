"""SQLite implementation of the local state store and audit ledger."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self, cast

from pydantic import BaseModel, JsonValue, ValidationError

from yt_hw.adapters.storage.sqlite.db import connect, encode_json, time_key, transaction
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.enums import AttemptStatus
from yt_hw.domain.model.outcome import Outcome, OutcomeRow
from yt_hw.domain.model.problem import ExerciseBundle, ExerciseStateBundle, LeafInfo, Problem
from yt_hw.domain.model.proposal import AnswerProposal, Confirmation
from yt_hw.domain.model.snapshot import ProblemSnapshot

EventPayload = dict[str, JsonValue]

_UNSETTLED_STATUSES = (
    AttemptStatus.PREPARED.value,
    AttemptStatus.RESPONDED.value,
    AttemptStatus.UNKNOWN.value,
)


def _dump(model: BaseModel) -> str:
    """Serialize a domain model canonically using its JSON-mode dump."""

    dumped: object = model.model_dump(mode="json")
    return encode_json(dumped)


def _load[ModelT: BaseModel](model_type: type[ModelT], text: str, label: str) -> ModelT:
    """Validate a stored JSON document back into a domain model."""

    try:
        raw: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StorageError(f"corrupt SQLite row for {label}: invalid JSON") from exc
    try:
        return model_type.model_validate(raw)
    except ValidationError as exc:
        raise StorageError(f"corrupt SQLite row for {label}: {exc}") from exc


def _check_limit(limit: int) -> int:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    return limit


@contextmanager
def _errors(action: str) -> Iterator[None]:
    """Translate SQLite failures on read paths into :class:`StorageError`."""

    try:
        yield
    except StorageError:
        raise
    except sqlite3.Error as exc:
        raise StorageError(f"{action}: {exc}") from exc


@contextmanager
def _write(conn: sqlite3.Connection, action: str) -> Iterator[sqlite3.Connection]:
    """Run a write transaction and translate any SQLite failure."""

    try:
        with transaction(conn) as tx:
            yield tx
    except StorageError:
        raise
    except sqlite3.Error as exc:
        raise StorageError(f"{action}: {exc}") from exc


class SqliteStateStore:
    """One SQLite connection per instance; every public mutation is transactional."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._conn = connect(self._path)

    @property
    def path(self) -> Path:
        """Filesystem location of the SQLite database."""

        return self._path

    def close(self) -> None:
        """Close the underlying connection."""

        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ audit

    def _append_event(
        self,
        conn: sqlite3.Connection,
        kind: str,
        *,
        entity_id: str | None = None,
        problem_id: str | None = None,
        leaf_id: str | None = None,
        payload: EventPayload | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO events (kind, entity_id, problem_id, leaf_id, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                kind,
                entity_id,
                problem_id,
                leaf_id,
                encode_json(payload or {}),
                time_key(datetime.now(UTC)),
            ),
        )

    # --------------------------------------------------------------- settings

    def get_setting(self, key: str) -> dict[str, JsonValue] | None:
        """Read a JSON setting."""

        with _errors("load setting"):
            row = self._conn.execute(
                "SELECT value_json FROM settings WHERE setting_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        try:
            value: object = json.loads(cast(str, row["value_json"]))
        except json.JSONDecodeError as exc:
            raise StorageError(f"corrupt SQLite row for setting {key!r}: invalid JSON") from exc
        if not isinstance(value, dict):
            raise StorageError(f"corrupt SQLite row for setting {key!r}: expected a JSON object")
        return cast("dict[str, JsonValue]", value)

    def set_setting(self, key: str, value: dict[str, JsonValue]) -> None:
        """Write a JSON setting atomically with an audit event."""

        encoded = encode_json(value)
        now = time_key(datetime.now(UTC))
        with _write(self._conn, "save setting") as conn:
            conn.execute(
                """
                INSERT INTO settings (setting_key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, encoded, now),
            )
            self._append_event(
                conn,
                "setting.changed",
                entity_id=key,
                payload={"key": key},
            )

    # --------------------------------------------------------------- exercises

    def _load_leaf(self, text: str, leaf_id: str) -> LeafInfo:
        return _load(LeafInfo, text, f"exercise leaf {leaf_id!r}")

    def save_exercise_bundle(self, bundle: ExerciseBundle) -> None:
        """Upsert exercise metadata + current problem set and append snapshots."""

        now = time_key(datetime.now(UTC))
        leaf = bundle.leaf
        with _write(self._conn, "save exercise bundle") as conn:
            conn.execute(
                """
                INSERT INTO exercises (
                    leaf_id, leaf_json, raw_hash, font_hash, decode_version, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(leaf_id) DO UPDATE SET
                    leaf_json = excluded.leaf_json,
                    raw_hash = excluded.raw_hash,
                    font_hash = excluded.font_hash,
                    decode_version = excluded.decode_version,
                    updated_at = excluded.updated_at
                """,
                (
                    leaf.leaf_id,
                    _dump(leaf),
                    bundle.raw_hash,
                    bundle.font_hash,
                    bundle.decode_version,
                    now,
                ),
            )
            # Mark the previous problem set of this leaf as historical; rows are
            # kept so old proposals/outcomes can still join to their problem.
            conn.execute("UPDATE problems SET is_current = 0 WHERE leaf_id = ?", (leaf.leaf_id,))
            for problem in bundle.problems:
                conn.execute(
                    """
                    INSERT INTO problems (
                        problem_id, leaf_id, position, is_current, problem_json, updated_at
                    )
                    VALUES (?, ?, ?, 1, ?, ?)
                    ON CONFLICT(problem_id) DO UPDATE SET
                        leaf_id = excluded.leaf_id,
                        position = excluded.position,
                        is_current = 1,
                        problem_json = excluded.problem_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        problem.problem_id,
                        problem.leaf_id,
                        problem.ref.index,
                        _dump(problem),
                        now,
                    ),
                )
            for snapshot in bundle.snapshots:
                self._insert_snapshot(conn, snapshot)

    def save_state_bundle(self, bundle: ExerciseStateBundle) -> None:
        """Append snapshots and update the stored exercise's latest raw hash."""

        now = time_key(datetime.now(UTC))
        with _write(self._conn, "save state bundle") as conn:
            cursor = conn.execute(
                "UPDATE exercises SET raw_hash = ?, updated_at = ? WHERE leaf_id = ?",
                (bundle.raw_hash, now, bundle.leaf.leaf_id),
            )
            if cursor.rowcount != 1:
                raise StorageError(
                    f"cannot save state bundle: no exercise stored for leaf "
                    f"{bundle.leaf.leaf_id!r}; save the exercise bundle first"
                )
            for snapshot in bundle.snapshots:
                self._insert_snapshot(conn, snapshot)

    def _insert_snapshot(self, conn: sqlite3.Connection, snapshot: ProblemSnapshot) -> None:
        observed_key = time_key(snapshot.observed_at)
        conn.execute(
            """
            INSERT INTO snapshots (id, problem_id, leaf_id, observed_at, snapshot_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                snapshot.id,
                snapshot.problem_id,
                snapshot.leaf_id,
                observed_key,
                _dump(snapshot),
            ),
        )
        self._append_event(
            conn,
            "snapshot.taken",
            entity_id=snapshot.id,
            problem_id=snapshot.problem_id,
            leaf_id=snapshot.leaf_id,
            payload={
                "snapshot_id": snapshot.id,
                "problem_id": snapshot.problem_id,
                "leaf_id": snapshot.leaf_id,
                "observed_at": observed_key,
            },
        )

    def get_latest_exercise(self, leaf_id: str) -> ExerciseBundle | None:
        """Load the latest stored problem set plus each question's latest state."""

        with _errors("load latest exercise"):
            row = self._conn.execute(
                """
                SELECT leaf_json, raw_hash, font_hash, decode_version
                FROM exercises WHERE leaf_id = ?
                """,
                (leaf_id,),
            ).fetchone()
            if row is None:
                return None
            leaf = self._load_leaf(cast(str, row["leaf_json"]), leaf_id)
            problem_rows = self._conn.execute(
                """
                SELECT problem_json FROM problems
                WHERE leaf_id = ? AND is_current = 1
                ORDER BY position ASC, rowid ASC
                """,
                (leaf_id,),
            ).fetchall()
            problems: list[Problem] = []
            snapshots: list[ProblemSnapshot] = []
            for problem_row in problem_rows:
                problem = _load(Problem, cast(str, problem_row["problem_json"]), "problem")
                problems.append(problem)
                snapshot = self._fetch_latest_snapshot(problem.problem_id)
                if snapshot is not None:
                    snapshots.append(snapshot)
            return ExerciseBundle(
                leaf=leaf,
                problems=tuple(problems),
                snapshots=tuple(snapshots),
                raw_hash=cast(str, row["raw_hash"]),
                font_hash=cast("str | None", row["font_hash"]),
                decode_version=cast(str, row["decode_version"]),
            )

    def get_problem(self, problem_id: str) -> Problem | None:
        """Load a normalized problem by identifier, including historical rows."""

        with _errors("load problem"):
            row = self._conn.execute(
                "SELECT problem_json FROM problems WHERE problem_id = ?", (problem_id,)
            ).fetchone()
            if row is None:
                return None
            return _load(Problem, cast(str, row["problem_json"]), f"problem {problem_id!r}")

    def get_snapshot(self, snapshot_id: str) -> ProblemSnapshot | None:
        """Load one immutable snapshot by id."""

        with _errors("load snapshot"):
            row = self._conn.execute(
                "SELECT snapshot_json FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
            if row is None:
                return None
            return _load(
                ProblemSnapshot,
                cast(str, row["snapshot_json"]),
                f"snapshot {snapshot_id!r}",
            )

    def _fetch_latest_snapshot(self, problem_id: str) -> ProblemSnapshot | None:
        row = self._conn.execute(
            """
            SELECT snapshot_json FROM snapshots
            WHERE problem_id = ?
            ORDER BY observed_at DESC, rowid DESC
            LIMIT 1
            """,
            (problem_id,),
        ).fetchone()
        if row is None:
            return None
        return _load(
            ProblemSnapshot,
            cast(str, row["snapshot_json"]),
            f"latest snapshot for problem {problem_id!r}",
        )

    def latest_snapshot(self, problem_id: str) -> ProblemSnapshot | None:
        """Load the newest snapshot for a question (observed_at, then rowid)."""

        with _errors("load latest snapshot"):
            return self._fetch_latest_snapshot(problem_id)

    # --------------------------------------------------------------- proposals

    def save_proposal(self, proposal: AnswerProposal) -> None:
        """Persist a proposal and its audit event (append-only)."""

        with _write(self._conn, "save proposal") as conn:
            conn.execute(
                """
                INSERT INTO proposals (
                    id, problem_id, snapshot_id, status, created_at, proposal_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal.id,
                    proposal.problem_id,
                    proposal.snapshot_id,
                    proposal.status.value,
                    time_key(proposal.created_at),
                    _dump(proposal),
                ),
            )
            self._append_event(
                conn,
                "proposal.created",
                entity_id=proposal.id,
                problem_id=proposal.problem_id,
                payload={
                    "proposal_id": proposal.id,
                    "problem_id": proposal.problem_id,
                    "snapshot_id": proposal.snapshot_id,
                    "status": proposal.status.value,
                },
            )

    def get_proposal(self, proposal_id: str) -> AnswerProposal | None:
        """Load a proposal by id."""

        with _errors("load proposal"):
            row = self._conn.execute(
                "SELECT proposal_json FROM proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
            if row is None:
                return None
            return _load(
                AnswerProposal,
                cast(str, row["proposal_json"]),
                f"proposal {proposal_id!r}",
            )

    def latest_proposal(self, problem_id: str) -> AnswerProposal | None:
        """Load the newest proposal for a question."""

        with _errors("load latest proposal"):
            row = self._conn.execute(
                """
                SELECT proposal_json FROM proposals
                WHERE problem_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (problem_id,),
            ).fetchone()
            if row is None:
                return None
            return _load(
                AnswerProposal,
                cast(str, row["proposal_json"]),
                f"latest proposal for problem {problem_id!r}",
            )

    def list_proposals(self, limit: int = 30) -> list[AnswerProposal]:
        """List newest proposals first."""

        bounded = _check_limit(limit)
        with _errors("list proposals"):
            rows = self._conn.execute(
                """
                SELECT proposal_json FROM proposals
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (bounded,),
            ).fetchall()
            return [
                _load(AnswerProposal, cast(str, row["proposal_json"]), "proposal") for row in rows
            ]

    # ----------------------------------------------------------- confirmations

    def save_confirmation(self, confirmation: Confirmation) -> None:
        """Record a human approval bound to the exact normalized answers."""

        with _write(self._conn, "save confirmation") as conn:
            conn.execute(
                """
                INSERT INTO confirmations (
                    id, problem_id, proposal_id, answers_hash, created_at,
                    confirmation_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    confirmation.id,
                    confirmation.problem_id,
                    confirmation.proposal_id,
                    confirmation.answers_hash,
                    time_key(confirmation.created_at),
                    _dump(confirmation),
                ),
            )
            self._append_event(
                conn,
                "confirmation.saved",
                entity_id=confirmation.id,
                problem_id=confirmation.problem_id,
                payload={
                    "confirmation_id": confirmation.id,
                    "problem_id": confirmation.problem_id,
                    "proposal_id": confirmation.proposal_id,
                    "answers_hash": confirmation.answers_hash,
                },
            )

    def find_confirmation(self, problem_id: str, answers_hash: str) -> Confirmation | None:
        """Find the newest confirmation for this exact problem + answer tuple."""

        with _errors("find confirmation"):
            row = self._conn.execute(
                """
                SELECT confirmation_json FROM confirmations
                WHERE problem_id = ? AND answers_hash = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (problem_id, answers_hash),
            ).fetchone()
            if row is None:
                return None
            return _load(
                Confirmation,
                cast(str, row["confirmation_json"]),
                f"confirmation for problem {problem_id!r}",
            )

    # ---------------------------------------------------------------- attempts

    def create_attempt(self, attempt: AttemptRecord) -> None:
        """Commit the intent record before the non-idempotent POST."""

        with _write(self._conn, "create attempt") as conn:
            conn.execute(
                """
                INSERT INTO attempts (
                    id, problem_id, leaf_id, proposal_id, snapshot_before_id,
                    payload_json, payload_hash, status, started_at, responded_at,
                    http_status, response_blob_sha, error, retry_count, attempt_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.id,
                    attempt.problem_id,
                    attempt.leaf_id,
                    attempt.proposal_id,
                    attempt.snapshot_before_id,
                    encode_json(attempt.payload_json),
                    attempt.payload_hash,
                    attempt.status.value,
                    time_key(attempt.started_at),
                    time_key(attempt.responded_at) if attempt.responded_at is not None else None,
                    attempt.http_status,
                    attempt.response_blob_sha,
                    attempt.error,
                    attempt.retry_count,
                    _dump(attempt),
                ),
            )
            self._append_event(
                conn,
                "attempt.prepared",
                entity_id=attempt.id,
                problem_id=attempt.problem_id,
                leaf_id=attempt.leaf_id,
                payload={
                    "attempt_id": attempt.id,
                    "problem_id": attempt.problem_id,
                    "proposal_id": attempt.proposal_id,
                    "status": attempt.status.value,
                },
            )

    def get_attempt(self, attempt_id: str) -> AttemptRecord | None:
        """Load an attempt by id."""

        with _errors("load attempt"):
            row = self._conn.execute(
                "SELECT attempt_json FROM attempts WHERE id = ?", (attempt_id,)
            ).fetchone()
            if row is None:
                return None
            return _load(AttemptRecord, cast(str, row["attempt_json"]), f"attempt {attempt_id!r}")

    def list_unsettled_attempts(self) -> list[AttemptRecord]:
        """Return prepared/responded/unknown attempts in started_at order."""

        placeholders = ", ".join("?" for _ in _UNSETTLED_STATUSES)
        with _errors("list unsettled attempts"):
            rows = self._conn.execute(
                f"""
                SELECT attempt_json FROM attempts
                WHERE status IN ({placeholders})
                ORDER BY started_at ASC, rowid ASC
                """,
                _UNSETTLED_STATUSES,
            ).fetchall()
            return [
                _load(AttemptRecord, cast(str, row["attempt_json"]), "unsettled attempt")
                for row in rows
            ]

    def update_attempt(self, attempt: AttemptRecord) -> None:
        """Persist a status/response update for an existing, unsettled attempt."""

        with _write(self._conn, "update attempt") as conn:
            row = conn.execute(
                "SELECT attempt_json FROM attempts WHERE id = ?", (attempt.id,)
            ).fetchone()
            if row is None:
                raise StorageError(f"cannot update unknown attempt {attempt.id!r}")
            existing = _load(
                AttemptRecord, cast(str, row["attempt_json"]), f"attempt {attempt.id!r}"
            )
            outcome_row = conn.execute(
                "SELECT 1 FROM outcomes WHERE attempt_id = ?", (attempt.id,)
            ).fetchone()
            if existing.status is AttemptStatus.SETTLED or outcome_row is not None:
                raise StorageError(
                    f"attempt {attempt.id!r} is already settled and cannot be updated"
                )
            immutable_changed = (
                attempt.problem_id != existing.problem_id
                or attempt.leaf_id != existing.leaf_id
                or attempt.proposal_id != existing.proposal_id
                or attempt.snapshot_before_id != existing.snapshot_before_id
                or attempt.payload_json != existing.payload_json
                or attempt.payload_hash != existing.payload_hash
                or attempt.started_at != existing.started_at
            )
            if immutable_changed:
                raise StorageError(f"cannot change immutable fields of attempt {attempt.id!r}")
            cursor = conn.execute(
                """
                UPDATE attempts SET
                    status = ?,
                    responded_at = ?,
                    http_status = ?,
                    response_blob_sha = ?,
                    error = ?,
                    retry_count = ?,
                    attempt_json = ?
                WHERE id = ?
                """,
                (
                    attempt.status.value,
                    time_key(attempt.responded_at) if attempt.responded_at is not None else None,
                    attempt.http_status,
                    attempt.response_blob_sha,
                    attempt.error,
                    attempt.retry_count,
                    _dump(attempt),
                    attempt.id,
                ),
            )
            if cursor.rowcount != 1:
                raise StorageError(f"cannot update unknown attempt {attempt.id!r}")
            self._append_event(
                conn,
                "attempt.updated",
                entity_id=attempt.id,
                problem_id=attempt.problem_id,
                leaf_id=attempt.leaf_id,
                payload={
                    "attempt_id": attempt.id,
                    "problem_id": attempt.problem_id,
                    "status": attempt.status.value,
                    "retry_count": attempt.retry_count,
                },
            )

    def save_outcome(self, outcome: Outcome) -> None:
        """Append an outcome and mark its attempt settled in one transaction."""

        with _write(self._conn, "save outcome") as conn:
            row = conn.execute(
                "SELECT attempt_json FROM attempts WHERE id = ?", (outcome.attempt_id,)
            ).fetchone()
            if row is None:
                raise StorageError(
                    f"cannot save outcome for unknown attempt {outcome.attempt_id!r}"
                )
            existing_outcome = conn.execute(
                "SELECT 1 FROM outcomes WHERE attempt_id = ?", (outcome.attempt_id,)
            ).fetchone()
            if existing_outcome is not None:
                raise StorageError(
                    f"outcome for attempt {outcome.attempt_id!r} already exists; "
                    "outcomes are append-only and cannot be overwritten"
                )
            attempt = _load(
                AttemptRecord,
                cast(str, row["attempt_json"]),
                f"attempt {outcome.attempt_id!r}",
            )
            conn.execute(
                """
                INSERT INTO outcomes (attempt_id, classification, created_at, outcome_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    outcome.attempt_id,
                    outcome.classification.value,
                    time_key(outcome.created_at),
                    _dump(outcome),
                ),
            )
            settled = attempt.with_changes(status=AttemptStatus.SETTLED)
            cursor = conn.execute(
                "UPDATE attempts SET status = ?, attempt_json = ? WHERE id = ?",
                (AttemptStatus.SETTLED.value, _dump(settled), outcome.attempt_id),
            )
            if cursor.rowcount != 1:
                raise StorageError(f"cannot settle missing attempt {outcome.attempt_id!r}")
            self._append_event(
                conn,
                "outcome.reconciled",
                entity_id=outcome.attempt_id,
                problem_id=attempt.problem_id,
                leaf_id=attempt.leaf_id,
                payload={
                    "attempt_id": outcome.attempt_id,
                    "classification": outcome.classification.value,
                    "snapshot_after_id": outcome.snapshot_after_id,
                },
            )

    def list_outcome_rows(self, limit: int = 50) -> list[OutcomeRow]:
        """List newest outcome rows with their attempt, proposal and problem."""

        bounded = _check_limit(limit)
        with _errors("list outcome rows"):
            rows = self._conn.execute(
                """
                SELECT
                    o.outcome_json AS outcome_json,
                    a.attempt_json AS attempt_json,
                    p.proposal_json AS proposal_json,
                    pr.problem_json AS problem_json
                FROM outcomes AS o
                JOIN attempts AS a ON a.id = o.attempt_id
                LEFT JOIN proposals AS p ON p.id = a.proposal_id
                LEFT JOIN problems AS pr ON pr.problem_id = a.problem_id
                ORDER BY o.created_at DESC, o.rowid DESC
                LIMIT ?
                """,
                (bounded,),
            ).fetchall()
            result: list[OutcomeRow] = []
            for row in rows:
                attempt = _load(
                    AttemptRecord, cast(str, row["attempt_json"]), "attempt for outcome"
                )
                saved_outcome = _load(Outcome, cast(str, row["outcome_json"]), "outcome")
                proposal_text = cast("str | None", row["proposal_json"])
                problem_text = cast("str | None", row["problem_json"])
                proposal = (
                    _load(AnswerProposal, proposal_text, "proposal for outcome")
                    if proposal_text is not None
                    else None
                )
                problem = (
                    _load(Problem, problem_text, "problem for outcome")
                    if problem_text is not None
                    else None
                )
                result.append(
                    OutcomeRow(
                        attempt=attempt,
                        outcome=saved_outcome,
                        proposal=proposal,
                        problem=problem,
                    )
                )
            return result
