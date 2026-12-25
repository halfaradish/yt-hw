"""Tests for the SQLite state store using small synthetic domain objects only."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import JsonValue

from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.enums import (
    AttemptStatus,
    OutcomeClassification,
    ProposalStatus,
    QuestionType,
)
from yt_hw.domain.model.outcome import Outcome, OutcomeRow
from yt_hw.domain.model.problem import (
    Blank,
    ExerciseBundle,
    ExerciseStateBundle,
    ImageRef,
    LeafInfo,
    Option,
    Problem,
    ProblemRef,
)
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    Confirmation,
    SolverInfo,
)
from yt_hw.domain.model.snapshot import BlankFeedback, ProblemSnapshot

LEAF_ID = "leaf-demo-001"
EXERCISE_ID = "exercise-demo-001"
SKU_ID = "sku-demo-001"
T0 = datetime(2025, 1, 1, 8, 0, 0, tzinfo=UTC)


def _dt(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _problem(
    problem_id: str = "problem-demo-001",
    *,
    index: int = 1,
    leaf_id: str = LEAF_ID,
    exercise_id: str = EXERCISE_ID,
    qtype: QuestionType = QuestionType.SINGLE,
    stem: str = "合成题干：请选择正确选项",
) -> Problem:
    options: tuple[Option, ...] = ()
    blanks: tuple[Blank, ...] = ()
    images: tuple[ImageRef, ...] = ()
    if qtype is QuestionType.FILL:
        blanks = (Blank(number=1, score=2.0), Blank(number=2, score=3.0))
    elif qtype is QuestionType.SUBJECTIVE:
        pass
    else:
        options = (Option(key="A", text="合成选项甲"), Option(key="B", text="合成选项乙"))
        if qtype is QuestionType.SINGLE:
            images = (
                ImageRef(
                    sha256="a" * 64,
                    media_type="image/png",
                    url="https://example.invalid/diagram.png",
                    alt="合成示意图",
                ),
            )
    return Problem(
        ref=ProblemRef(
            leaf_id=leaf_id,
            exercise_id=exercise_id,
            problem_id=problem_id,
            index=index,
        ),
        type=qtype,
        type_text="合成题型",
        score=5.0,
        stem=stem,
        options=options,
        blanks=blanks,
        images=images,
        fingerprint=f"fingerprint-{problem_id}",
        decode_version="outline-sha1-v1",
    )


def _snapshot(
    snapshot_id: str,
    problem_id: str,
    *,
    observed_at: datetime = T0,
    count: int | None = 3,
    my_count: int | None = 0,
    is_right: bool | None = None,
    my_answers: list[str] | None = None,
    per_blank: dict[int, BlankFeedback] | None = None,
    revealed_answers: dict[str, list[str]] | list[str] | None = None,
    raw_hash: str = "raw-hash-snapshot-demo",
) -> ProblemSnapshot:
    return ProblemSnapshot(
        id=snapshot_id,
        problem_id=problem_id,
        leaf_id=LEAF_ID,
        exercise_id=EXERCISE_ID,
        observed_at=observed_at,
        count=count,
        my_count=my_count,
        is_right=is_right,
        my_score=1.0 if is_right is not None else None,
        my_answers=my_answers,
        per_blank=per_blank or {},
        revealed_answers=revealed_answers,
        submit_time="2025-01-01 08:00:00" if my_count else None,
        raw_hash=raw_hash,
    )


def _bundle(
    problems: tuple[Problem, ...] = (),
    snapshots: tuple[ProblemSnapshot, ...] = (),
    *,
    raw_hash: str = "raw-hash-demo-001",
    font_hash: str | None = "font-hash-demo-001",
    decode_version: str = "outline-sha1-v1",
    leaf_id: str = LEAF_ID,
    exercise_id: str = EXERCISE_ID,
    title: str = "合成作业（演示）",
    deadline: datetime | None = T0 + timedelta(days=7),
    locked: bool = False,
) -> ExerciseBundle:
    leaf = LeafInfo(
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        sku_id=SKU_ID,
        title=title,
        deadline=deadline,
        locked=locked,
    )
    return ExerciseBundle(
        leaf=leaf,
        problems=problems,
        snapshots=snapshots,
        raw_hash=raw_hash,
        font_hash=font_hash,
        decode_version=decode_version,
    )


def _state_bundle(
    snapshots: tuple[ProblemSnapshot, ...],
    *,
    raw_hash: str,
    leaf_id: str = LEAF_ID,
    exercise_id: str = EXERCISE_ID,
) -> ExerciseStateBundle:
    leaf = LeafInfo(
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        sku_id=SKU_ID,
        title="合成作业（演示）",
    )
    return ExerciseStateBundle(leaf=leaf, snapshots=snapshots, raw_hash=raw_hash)


def _proposal(
    proposal_id: str,
    problem_id: str = "problem-demo-001",
    snapshot_id: str = "snapshot-demo-001",
    *,
    status: ProposalStatus = ProposalStatus.READY,
    answers: list[str] | None = None,
    confidence: float | None = 0.9,
    explanation: str = "合成解释",
    failure_reason: str | None = None,
    validation_issues: list[str] | None = None,
    created_at: datetime = T0,
    solver_name: str = "synthetic-solver",
    evidence_refs: list[str] | None = None,
) -> AnswerProposal:
    if answers is None and status is ProposalStatus.READY:
        answers = ["A"]
    return AnswerProposal(
        id=proposal_id,
        problem_id=problem_id,
        snapshot_id=snapshot_id,
        status=status,
        answers=answers,
        confidence=confidence,
        explanation=explanation,
        failure_reason=failure_reason,
        validation_issues=validation_issues or [],
        solver=SolverInfo(
            kind="synthetic",
            name=solver_name,
            model="demo-model",
            prompt_version="demo-v1",
        ),
        evidence_refs=evidence_refs or [],
        created_at=created_at,
    )


def _attempt(
    attempt_id: str = "attempt-demo-001",
    *,
    problem_id: str = "problem-demo-001",
    proposal_id: str = "proposal-demo-001",
    snapshot_before_id: str = "snapshot-demo-001",
    status: AttemptStatus = AttemptStatus.PREPARED,
    started_at: datetime = T0,
    responded_at: datetime | None = None,
    http_status: int | None = None,
    response_blob_sha: str | None = None,
    error: str | None = None,
    retry_count: int = 0,
) -> AttemptRecord:
    return AttemptRecord(
        id=attempt_id,
        problem_id=problem_id,
        leaf_id=LEAF_ID,
        proposal_id=proposal_id,
        snapshot_before_id=snapshot_before_id,
        payload_json={
            "problem_id": problem_id,
            "answers": ["A"],
            "meta": {"retries": 0, "dry": False, "tags": ["x", None]},
        },
        payload_hash=f"payload-hash-{attempt_id}",
        status=status,
        started_at=started_at,
        responded_at=responded_at,
        http_status=http_status,
        response_blob_sha=response_blob_sha,
        error=error,
        retry_count=retry_count,
    )


def _outcome(
    attempt_id: str,
    *,
    classification: OutcomeClassification = OutcomeClassification.CORRECT,
    snapshot_after_id: str = "snapshot-demo-002",
    per_blank: tuple[BlankFeedback, ...] = (),
    score_delta: float | None = None,
    revealed_key: dict[str, list[str]] | list[str] | None = None,
    created_at: datetime = T0,
) -> Outcome:
    return Outcome(
        attempt_id=attempt_id,
        snapshot_after_id=snapshot_after_id,
        classification=classification,
        per_blank=per_blank,
        score_delta=score_delta,
        revealed_key=revealed_key,
        created_at=created_at,
    )


def _event_kinds(db_path: Path) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT kind FROM events ORDER BY id").fetchall()
    finally:
        conn.close()
    return [str(row[0]) for row in rows]


def _fetch_scalar(db_path: Path, sql: str) -> object:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(sql).fetchone()
    finally:
        conn.close()
    assert row is not None
    return row[0]


def _table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    finally:
        conn.close()
    return {str(row[0]) for row in rows}


def test_schema_version_tables_wal_and_foreign_key(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    with SqliteStateStore(db_path) as store:
        assert store.path == db_path
        store.set_setting("schema_probe", {"ok": True})
        assert db_path.exists()

    assert _fetch_scalar(db_path, "PRAGMA user_version") == 4
    assert _fetch_scalar(db_path, "PRAGMA journal_mode") == "wal"
    assert {
        "settings",
        "exercises",
        "problems",
        "snapshots",
        "proposals",
        "confirmations",
        "attempts",
        "outcomes",
        "events",
        "library_courses",
        "library_chapters",
        "library_nodes",
        "library_materials",
        "library_assets",
        "library_documents",
        "library_syncs",
        "library_exercises",
        "library_exercise_problems",
        "library_answer_evidence",
        "library_exercise_assets",
        "library_exercise_snapshots",
        "library_recall_attempts",
    } <= _table_names(db_path)

    conn = sqlite3.connect(db_path)
    try:
        foreign_keys = conn.execute("PRAGMA foreign_key_list(outcomes)").fetchall()
    finally:
        conn.close()
    assert any(row[2] == "attempts" for row in foreign_keys)


def test_newer_schema_version_is_rejected_without_modification(tmp_path: Path) -> None:
    db_path = tmp_path / "future.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE future_data (id INTEGER PRIMARY KEY, note TEXT NOT NULL)")
        conn.execute("INSERT INTO future_data (id, note) VALUES (1, 'keep me')")
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(StorageError, match="newer than supported"):
        SqliteStateStore(db_path)

    assert _fetch_scalar(db_path, "PRAGMA user_version") == 5
    assert _fetch_scalar(db_path, "SELECT note FROM future_data WHERE id = 1") == "keep me"


def test_settings_roundtrip_overwrite_and_persist(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    first: dict[str, JsonValue] = {
        "course": "合成课程",
        "count": 3,
        "enabled": True,
        "nothing": None,
        "nested": {"items": ["甲", 2, None, {"deep": False}]},
    }
    second: dict[str, JsonValue] = {"course": "合成课程（更新）", "count": 0}

    with SqliteStateStore(db_path) as store:
        assert store.get_setting("missing_setting") is None
        store.set_setting("selected_demo", first)
        assert store.get_setting("selected_demo") == first
        store.set_setting("selected_demo", second)
        assert store.get_setting("selected_demo") == second

    with SqliteStateStore(db_path) as reopened:
        assert reopened.get_setting("selected_demo") == second
        assert reopened.get_setting("missing_setting") is None

    assert _event_kinds(db_path) == ["setting.changed", "setting.changed"]


def test_save_and_load_exercise_bundle_roundtrip(tmp_path: Path) -> None:
    p1 = _problem("problem-demo-001", index=1)
    p2 = _problem("problem-demo-002", index=2, qtype=QuestionType.FILL)
    s1 = _snapshot(
        "snapshot-demo-001",
        p1.problem_id,
        observed_at=_dt(-30),
        my_answers=["A"],
        raw_hash="raw-hash-s1",
    )
    feedback = {
        1: BlankFeedback(blank=1, answer="甲", is_right=True),
        2: BlankFeedback(blank=2, answer="乙", is_right=False),
    }
    s2 = _snapshot(
        "snapshot-demo-002",
        p2.problem_id,
        observed_at=_dt(-20),
        count=2,
        my_count=1,
        is_right=False,
        per_blank=feedback,
        revealed_answers={"1": ["甲"], "2": ["乙"]},
        raw_hash="raw-hash-s2",
    )
    bundle = _bundle((p1, p2), (s1, s2))
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        assert store.get_latest_exercise(LEAF_ID) is None
        assert store.get_problem(p1.problem_id) is None
        assert store.get_snapshot(s1.id) is None
        assert store.latest_snapshot(p1.problem_id) is None

        store.save_exercise_bundle(bundle)

        loaded = store.get_latest_exercise(LEAF_ID)
        assert loaded is not None
        assert loaded == bundle
        assert set(loaded.snapshots[1].per_blank) == {1, 2}
        assert loaded.snapshots[1].per_blank[1] == feedback[1]
        assert loaded.snapshots[1].revealed_answers == {"1": ["甲"], "2": ["乙"]}
        assert loaded.problems[0].images[0].url == "https://example.invalid/diagram.png"
        assert loaded.problems[1].type is QuestionType.FILL
        assert loaded.problems[1].blanks[1].score == 3.0

        assert store.get_problem(p1.problem_id) == p1
        assert store.get_problem(p2.problem_id) == p2
        assert store.get_snapshot(s1.id) == s1
        assert store.get_snapshot(s2.id) == s2
        assert store.latest_snapshot(p1.problem_id) == s1
        assert store.latest_snapshot(p2.problem_id) == s2
        assert store.get_latest_exercise("leaf-unknown") is None
        assert store.get_problem("problem-unknown") is None
        assert store.get_snapshot("snapshot-unknown") is None

    assert _event_kinds(db_path) == ["snapshot.taken", "snapshot.taken"]

    with SqliteStateStore(db_path) as reopened:
        assert reopened.get_latest_exercise(LEAF_ID) == bundle


def test_state_bundle_updates_raw_hash_and_orders_latest_snapshot(tmp_path: Path) -> None:
    p1 = _problem("problem-demo-001", index=1)
    p2 = _problem("problem-demo-002", index=2, qtype=QuestionType.FILL)
    initial_s1 = _snapshot("snapshot-demo-101", p1.problem_id, observed_at=_dt(0))
    initial_s2 = _snapshot("snapshot-demo-102", p2.problem_id, observed_at=_dt(0))
    bundle = _bundle((p1, p2), (initial_s1, initial_s2))

    # 16:30 at UTC+08:00 is 08:30 UTC, i.e. 30 minutes after T0.
    newer = _snapshot(
        "snapshot-demo-103",
        p1.problem_id,
        observed_at=datetime(2025, 1, 1, 16, 30, 0, tzinfo=timezone(timedelta(hours=8))),
        count=3,
        my_count=1,
        my_answers=["B"],
        raw_hash="raw-hash-newer",
    )
    older = _snapshot(
        "snapshot-demo-104",
        p1.problem_id,
        observed_at=_dt(600),
        count=3,
        my_count=2,
        my_answers=["B"],
        raw_hash="raw-hash-older",
    )
    # Same instant as `newer`, expressed in UTC, to exercise the rowid tiebreak.
    tie_a = _snapshot(
        "snapshot-demo-105",
        p1.problem_id,
        observed_at=_dt(1800),
        count=3,
        my_count=1,
        raw_hash="raw-hash-tie-a",
    )
    tie_b = _snapshot(
        "snapshot-demo-106",
        p1.problem_id,
        observed_at=_dt(1800),
        count=3,
        my_count=1,
        raw_hash="raw-hash-tie-b",
    )
    ancient = _snapshot(
        "snapshot-demo-107",
        p1.problem_id,
        observed_at=_dt(5),
        count=3,
        my_count=0,
        raw_hash="raw-hash-ancient",
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        store.save_exercise_bundle(bundle)

        # `newer` is inserted before `older`; ordering must use observed_at.
        store.save_state_bundle(_state_bundle((newer, older), raw_hash="raw-state-a"))
        assert store.latest_snapshot(p1.problem_id) == newer
        loaded = store.get_latest_exercise(LEAF_ID)
        assert loaded is not None
        assert loaded.raw_hash == "raw-state-a"
        assert loaded.leaf == bundle.leaf
        assert loaded.problems == bundle.problems
        assert loaded.font_hash == bundle.font_hash
        assert loaded.decode_version == bundle.decode_version
        assert [item.id for item in loaded.snapshots] == [newer.id, initial_s2.id]

        # Equal observed_at falls back to the later-inserted row.
        store.save_state_bundle(_state_bundle((tie_a, tie_b), raw_hash="raw-state-b"))
        assert store.latest_snapshot(p1.problem_id) == tie_b
        assert store.get_snapshot(tie_b.id) == tie_b

        # An older observation written last must not become the latest.
        store.save_state_bundle(_state_bundle((ancient,), raw_hash="raw-state-c"))
        assert store.latest_snapshot(p1.problem_id) == tie_b
        loaded = store.get_latest_exercise(LEAF_ID)
        assert loaded is not None
        assert loaded.raw_hash == "raw-state-c"
        assert [item.id for item in loaded.snapshots] == [tie_b.id, initial_s2.id]

        for snapshot in (initial_s1, newer, older, tie_a, tie_b, ancient):
            assert store.get_snapshot(snapshot.id) == snapshot

    assert _event_kinds(db_path) == ["snapshot.taken"] * 7


def test_state_bundle_is_atomic_and_requires_stored_exercise(tmp_path: Path) -> None:
    p1 = _problem("problem-demo-001")
    first = _snapshot("snapshot-demo-201", p1.problem_id, observed_at=_dt(0))
    bundle = _bundle((p1,), (first,))
    new_snapshot = _snapshot(
        "snapshot-demo-202", p1.problem_id, observed_at=_dt(30), raw_hash="raw-new"
    )
    duplicate = _snapshot(
        "snapshot-demo-201", p1.problem_id, observed_at=_dt(60), raw_hash="raw-dup"
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        with pytest.raises(StorageError, match="no exercise stored"):
            store.save_state_bundle(_state_bundle((new_snapshot,), raw_hash="raw-state-unstored"))
        assert store.get_snapshot(new_snapshot.id) is None
        assert store.get_latest_exercise(LEAF_ID) is None

        store.save_exercise_bundle(bundle)
        with pytest.raises(StorageError, match="save state bundle"):
            store.save_state_bundle(
                _state_bundle((new_snapshot, duplicate), raw_hash="raw-state-failed")
            )

        # The whole state bundle rolls back: raw_hash, new snapshot and events.
        assert store.get_snapshot(new_snapshot.id) is None
        assert store.latest_snapshot(p1.problem_id) == first
        assert store.get_latest_exercise(LEAF_ID) == bundle

    assert _event_kinds(db_path) == ["snapshot.taken"]


def test_save_exercise_bundle_replaces_current_problem_set(tmp_path: Path) -> None:
    p1_v1 = _problem("problem-demo-001", index=1, stem="旧题干")
    p2 = _problem("problem-demo-002", index=2, qtype=QuestionType.JUDGE)
    s_old1 = _snapshot("snapshot-demo-301", p1_v1.problem_id, observed_at=_dt(0))
    s_old2 = _snapshot("snapshot-demo-302", p2.problem_id, observed_at=_dt(1))

    p1_v2 = _problem("problem-demo-001", index=2, stem="新题干")
    p3 = _problem("problem-demo-003", index=1, qtype=QuestionType.MULTIPLE)
    s_new3 = _snapshot("snapshot-demo-303", p3.problem_id, observed_at=_dt(10))
    s_new1 = _snapshot(
        "snapshot-demo-304", p1_v2.problem_id, observed_at=_dt(11), count=3, my_count=1
    )

    v1 = _bundle((p1_v1, p2), (s_old1, s_old2), raw_hash="raw-hash-v1", font_hash="font-hash-v1")
    v2 = _bundle(
        (p1_v2, p3),
        (s_new3, s_new1),
        raw_hash="raw-hash-v2",
        font_hash=None,
        decode_version="outline-sha1-v2",
        title="合成作业（第二版）",
        deadline=None,
        locked=True,
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        store.save_exercise_bundle(v1)
        store.save_exercise_bundle(v2)

        loaded = store.get_latest_exercise(LEAF_ID)
        assert loaded is not None
        assert loaded.leaf == v2.leaf
        assert loaded.leaf.locked is True
        assert loaded.leaf.title == "合成作业（第二版）"
        assert loaded.leaf.deadline is None
        assert loaded.raw_hash == "raw-hash-v2"
        assert loaded.font_hash is None
        assert loaded.decode_version == "outline-sha1-v2"
        # Current problems are ordered by ProblemRef.index, not by save order.
        assert loaded.problems == (p3, p1_v2)
        assert loaded.snapshots == (s_new3, s_new1)
        assert store.get_problem(p1_v1.problem_id) == p1_v2

        # A problem removed from the current set remains readable for history.
        assert store.get_problem(p2.problem_id) == p2
        assert store.latest_snapshot(p2.problem_id) == s_old2
        assert store.get_snapshot(s_old1.id) == s_old1

    assert _event_kinds(db_path) == ["snapshot.taken"] * 4


def test_proposals_roundtrip_ordering_and_append_only(tmp_path: Path) -> None:
    ready = _proposal(
        "proposal-demo-001",
        "problem-demo-001",
        "snapshot-demo-001",
        answers=["A", "B"],
        confidence=0.95,
        explanation="合成解释",
        created_at=_dt(0),
        evidence_refs=["blob-ref-demo-001"],
    )
    failed = _proposal(
        "proposal-demo-002",
        "problem-demo-001",
        "snapshot-demo-001",
        status=ProposalStatus.FAILED,
        answers=["Z"],
        confidence=None,
        failure_reason="合成失败原因",
        validation_issues=["选项 Z 不存在"],
        created_at=_dt(20),
        solver_name="failing-demo-solver",
    )
    refused = _proposal(
        "proposal-demo-003",
        "problem-demo-002",
        "snapshot-demo-002",
        status=ProposalStatus.REFUSED,
        answers=None,
        confidence=None,
        failure_reason="求解器拒绝作答",
        created_at=_dt(40),
        solver_name="refusing-demo-solver",
    )
    manual = _proposal(
        "proposal-demo-004",
        "problem-demo-002",
        "snapshot-demo-002",
        answers=["B"],
        confidence=0.0,
        explanation="人工复核修改",
        created_at=_dt(40),
        solver_name="manual",
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        assert store.get_proposal("proposal-missing") is None
        assert store.latest_proposal("problem-demo-001") is None
        assert store.list_proposals() == []

        for proposal in (ready, failed, refused, manual):
            store.save_proposal(proposal)

        for proposal in (ready, failed, refused, manual):
            assert store.get_proposal(proposal.id) == proposal
        assert failed.answers == ["Z"]
        assert failed.confidence is None
        assert failed.validation_issues == ["选项 Z 不存在"]
        assert refused.status is ProposalStatus.REFUSED
        assert refused.answers is None
        assert manual.confidence == 0.0

        assert store.list_proposals() == [manual, refused, failed, ready]
        assert store.list_proposals(limit=2) == [manual, refused]
        assert store.list_proposals(limit=0) == []
        assert store.latest_proposal("problem-demo-001") == failed
        assert store.latest_proposal("problem-demo-002") == manual
        assert store.latest_proposal("problem-unknown") is None

        with pytest.raises(StorageError, match="save proposal"):
            store.save_proposal(ready)
        assert store.get_proposal(ready.id) == ready
        assert store.list_proposals() == [manual, refused, failed, ready]
        with pytest.raises(ValueError, match="non-negative"):
            store.list_proposals(limit=-1)

    assert _event_kinds(db_path) == ["proposal.created"] * 4


def test_confirmations_are_exact_match_and_newest(tmp_path: Path) -> None:
    c1 = Confirmation(
        id="confirmation-demo-001",
        problem_id="problem-demo-001",
        proposal_id="proposal-demo-001",
        answers_hash="a" * 64,
        created_at=_dt(0),
    )
    c2 = Confirmation(
        id="confirmation-demo-002",
        problem_id="problem-demo-001",
        proposal_id="proposal-demo-002",
        answers_hash="b" * 64,
        created_at=_dt(10),
    )
    c3 = Confirmation(
        id="confirmation-demo-003",
        problem_id="problem-demo-001",
        proposal_id="proposal-demo-004",
        answers_hash="a" * 64,
        created_at=_dt(20),
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        assert store.find_confirmation("problem-demo-001", "a" * 64) is None
        for confirmation in (c1, c2, c3):
            store.save_confirmation(confirmation)

        assert store.find_confirmation("problem-demo-001", "a" * 64) == c3
        assert store.find_confirmation("problem-demo-001", "b" * 64) == c2
        assert store.find_confirmation("problem-demo-002", "a" * 64) is None
        assert store.find_confirmation("problem-demo-001", "A" * 64) is None
        assert store.find_confirmation("problem-demo-001", "a" * 63 + "b") is None

        with pytest.raises(StorageError, match="save confirmation"):
            store.save_confirmation(c3)
        assert store.find_confirmation("problem-demo-001", "a" * 64) == c3

    assert _event_kinds(db_path) == ["confirmation.saved"] * 3


def test_attempt_lifecycle_commits_before_return_and_settles(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    a_late = _attempt(
        "attempt-demo-001",
        started_at=_dt(20),
        status=AttemptStatus.UNKNOWN,
        error="结果未知",
    )
    a_early = _attempt(
        "attempt-demo-002",
        started_at=_dt(0),
        status=AttemptStatus.PREPARED,
    )
    a_mid = _attempt(
        "attempt-demo-003",
        problem_id="problem-demo-002",
        proposal_id="proposal-demo-002",
        snapshot_before_id="snapshot-demo-002",
        started_at=_dt(10),
        status=AttemptStatus.RESPONDED,
        responded_at=_dt(11),
        http_status=200,
        response_blob_sha="b" * 64,
    )

    with SqliteStateStore(db_path) as store:
        assert store.get_attempt(a_late.id) is None
        assert store.list_unsettled_attempts() == []

        store.create_attempt(a_late)
        # Committed before create_attempt returned: another connection sees it.
        assert _fetch_scalar(db_path, "SELECT COUNT(*) FROM attempts") == 1
        assert (
            _fetch_scalar(db_path, "SELECT COUNT(*) FROM events WHERE kind = 'attempt.prepared'")
            == 1
        )

        store.create_attempt(a_early)
        store.create_attempt(a_mid)
        for attempt in (a_late, a_early, a_mid):
            assert store.get_attempt(attempt.id) == attempt
        assert store.get_attempt("attempt-missing") is None
        # Sorted by started_at, not insertion order or id.
        assert store.list_unsettled_attempts() == [a_early, a_mid, a_late]

        with pytest.raises(StorageError, match="create attempt"):
            store.create_attempt(a_early)

        responded = a_early.with_changes(
            status=AttemptStatus.RESPONDED,
            responded_at=_dt(1),
            http_status=200,
            response_blob_sha="c" * 64,
            retry_count=1,
        )
        store.update_attempt(responded)
        assert store.get_attempt(a_early.id) == responded

        unknown = responded.with_changes(status=AttemptStatus.UNKNOWN, error="响应不确定")
        store.update_attempt(unknown)
        assert store.get_attempt(a_early.id) == unknown
        assert store.list_unsettled_attempts() == [unknown, a_mid, a_late]

        tampered = unknown.with_changes(problem_id="problem-other")
        with pytest.raises(StorageError, match="immutable"):
            store.update_attempt(tampered)
        assert store.get_attempt(a_early.id) == unknown
        with pytest.raises(StorageError, match="unknown attempt"):
            store.update_attempt(unknown.with_changes(id="attempt-missing"))

        feedback = (
            BlankFeedback(blank=1, answer="甲", is_right=True),
            BlankFeedback(blank=2, answer="乙", is_right=False),
        )
        outcome = _outcome(
            a_early.id,
            classification=OutcomeClassification.PARTIAL_REMAINING,
            per_blank=feedback,
            score_delta=2.5,
            revealed_key={"1": ["甲"], "2": ["乙"]},
            created_at=_dt(30),
        )
        store.save_outcome(outcome)

        settled = store.get_attempt(a_early.id)
        assert settled == unknown.with_changes(status=AttemptStatus.SETTLED)
        assert settled is not None
        assert settled.status is AttemptStatus.SETTLED
        assert settled.responded_at == _dt(1)
        assert settled.http_status == 200
        assert settled.response_blob_sha == "c" * 64
        assert settled.retry_count == 1
        assert store.list_unsettled_attempts() == [a_mid, a_late]

        duplicate = _outcome(
            a_early.id,
            classification=OutcomeClassification.CORRECT,
            created_at=_dt(31),
        )
        with pytest.raises(StorageError, match="already exists"):
            store.save_outcome(duplicate)
        assert store.get_attempt(a_early.id) == settled
        assert store.list_unsettled_attempts() == [a_mid, a_late]

        rows = store.list_outcome_rows()
        assert len(rows) == 1
        assert rows[0].outcome == outcome
        assert rows[0].attempt == settled
        assert rows[0].proposal is None
        assert rows[0].problem is None

        with pytest.raises(StorageError, match="settled"):
            store.update_attempt(unknown.with_changes(status=AttemptStatus.RESPONDED))
        assert store.get_attempt(a_early.id) == settled
        with pytest.raises(StorageError, match="unknown attempt"):
            store.save_outcome(_outcome("attempt-missing"))

    assert _event_kinds(db_path) == [
        "attempt.prepared",
        "attempt.prepared",
        "attempt.prepared",
        "attempt.updated",
        "attempt.updated",
        "outcome.reconciled",
    ]


def test_save_outcome_rolls_back_when_audit_event_write_fails(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    p = _problem("problem-demo-001")
    attempt = _attempt("attempt-demo-001", problem_id=p.problem_id)
    outcome = _outcome(attempt.id, classification=OutcomeClassification.CORRECT, created_at=_dt(30))

    with SqliteStateStore(db_path) as store:
        store.save_exercise_bundle(_bundle((p,), (_snapshot("snapshot-demo-001", p.problem_id),)))
        store.create_attempt(attempt)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TRIGGER block_outcome_event
            BEFORE INSERT ON events
            WHEN NEW.kind = 'outcome.reconciled'
            BEGIN
                SELECT RAISE(ABORT, 'simulated audit failure');
            END
            """
        )
        conn.commit()
    finally:
        conn.close()

    with SqliteStateStore(db_path) as store:
        with pytest.raises(StorageError, match="save outcome"):
            store.save_outcome(outcome)
        assert store.get_attempt(attempt.id) == attempt
        assert store.list_unsettled_attempts() == [attempt]
        assert store.list_outcome_rows() == []

    assert "outcome.reconciled" not in _event_kinds(db_path)
    assert _fetch_scalar(db_path, "SELECT COUNT(*) FROM outcomes") == 0


def test_list_outcome_rows_joins_and_orders_newest_first(tmp_path: Path) -> None:
    p1 = _problem("problem-demo-001", index=1)
    p2 = _problem("problem-demo-002", index=2, qtype=QuestionType.FILL)
    s1 = _snapshot("snapshot-demo-001", p1.problem_id, observed_at=_dt(0))
    s2 = _snapshot("snapshot-demo-002", p2.problem_id, observed_at=_dt(1))
    bundle = _bundle((p1, p2), (s1, s2))
    pr1 = _proposal("proposal-demo-001", p1.problem_id, s1.id, answers=["A"], created_at=_dt(2))
    pr2 = _proposal(
        "proposal-demo-002", p2.problem_id, s2.id, answers=["甲", "乙"], created_at=_dt(3)
    )
    a1 = _attempt(
        "attempt-demo-001",
        problem_id=p1.problem_id,
        proposal_id=pr1.id,
        snapshot_before_id=s1.id,
        started_at=_dt(4),
    )
    a2 = _attempt(
        "attempt-demo-002",
        problem_id=p2.problem_id,
        proposal_id=pr2.id,
        snapshot_before_id=s2.id,
        started_at=_dt(5),
    )
    a3 = _attempt(
        "attempt-demo-003",
        problem_id="problem-missing",
        proposal_id="proposal-missing",
        snapshot_before_id="snapshot-missing",
        started_at=_dt(6),
    )
    feedback = (
        BlankFeedback(blank=1, answer="甲", is_right=True),
        BlankFeedback(blank=2, answer="乙", is_right=False),
    )
    o1 = _outcome(
        a1.id,
        classification=OutcomeClassification.PARTIAL_REMAINING,
        per_blank=feedback,
        revealed_key={"1": ["甲"], "2": ["乙"]},
        created_at=_dt(30),
    )
    o2 = _outcome(
        a2.id,
        classification=OutcomeClassification.EXHAUSTED,
        revealed_key=["甲", "乙"],
        created_at=_dt(10),
    )
    o3 = _outcome(
        a3.id,
        classification=OutcomeClassification.NOT_APPLIED,
        revealed_key=None,
        created_at=_dt(20),
    )
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        store.save_exercise_bundle(bundle)
        store.save_proposal(pr1)
        store.save_proposal(pr2)
        store.create_attempt(a2)
        store.create_attempt(a3)
        store.create_attempt(a1)
        # Saved out of chronological order; listing follows outcome.created_at.
        store.save_outcome(o2)
        store.save_outcome(o3)
        store.save_outcome(o1)

        rows = store.list_outcome_rows()
        assert [row.outcome for row in rows] == [o1, o3, o2]
        row1, row3, row2 = rows
        assert isinstance(row1, OutcomeRow)
        assert row1.attempt == a1.with_changes(status=AttemptStatus.SETTLED)
        assert row1.proposal == pr1
        assert row1.problem == p1
        assert row1.outcome == o1
        assert row1.outcome.per_blank == feedback
        assert row1.outcome.revealed_key == {"1": ["甲"], "2": ["乙"]}
        assert row1.outcome.score_delta is None

        assert row2.attempt == a2.with_changes(status=AttemptStatus.SETTLED)
        assert row2.proposal == pr2
        assert row2.problem == p2
        assert row2.outcome == o2
        assert row2.outcome.revealed_key == ["甲", "乙"]

        assert row3.attempt == a3.with_changes(status=AttemptStatus.SETTLED)
        assert row3.proposal is None
        assert row3.problem is None
        assert row3.outcome == o3
        assert row3.outcome.revealed_key is None

        assert store.list_outcome_rows(limit=2) == rows[:2]
        assert store.list_outcome_rows(limit=0) == []
        with pytest.raises(ValueError, match="non-negative"):
            store.list_outcome_rows(limit=-5)


def test_all_state_persists_across_reopen(tmp_path: Path) -> None:
    p = _problem("problem-demo-001", qtype=QuestionType.FILL)
    s0 = _snapshot("snapshot-demo-001", p.problem_id, observed_at=_dt(0))
    bundle = _bundle((p,), (s0,), raw_hash="raw-hash-before")
    feedback = {
        1: BlankFeedback(blank=1, answer="甲", is_right=True),
        2: BlankFeedback(blank=2, answer="乙", is_right=True),
    }
    s1 = _snapshot(
        "snapshot-demo-002",
        p.problem_id,
        observed_at=_dt(60),
        count=3,
        my_count=1,
        my_answers=["甲", "乙"],
        per_blank=feedback,
        revealed_answers={"1": ["甲"], "2": ["乙"]},
        raw_hash="raw-hash-after",
    )
    state_bundle = _state_bundle((s1,), raw_hash="raw-hash-after")
    proposal = _proposal(
        "proposal-demo-001",
        p.problem_id,
        s1.id,
        answers=["甲", "乙"],
        created_at=_dt(61),
        confidence=0.88,
    )
    confirmation = Confirmation(
        id="confirmation-demo-001",
        problem_id=p.problem_id,
        proposal_id=proposal.id,
        answers_hash="f" * 64,
        created_at=_dt(62),
    )
    attempt = _attempt(
        "attempt-demo-001",
        problem_id=p.problem_id,
        proposal_id=proposal.id,
        snapshot_before_id=s0.id,
        started_at=_dt(63),
    )
    responded = attempt.with_changes(
        status=AttemptStatus.RESPONDED,
        responded_at=_dt(64),
        http_status=200,
        response_blob_sha="d" * 64,
    )
    outcome = _outcome(
        attempt.id,
        classification=OutcomeClassification.CORRECT,
        snapshot_after_id=s1.id,
        per_blank=tuple(feedback.values()),
        score_delta=5.0,
        revealed_key={"1": ["甲"], "2": ["乙"]},
        created_at=_dt(65),
    )
    setting: dict[str, JsonValue] = {"selected": "synthetic-classroom", "nested": {"n": 1}}
    db_path = tmp_path / "state.db"

    with SqliteStateStore(db_path) as store:
        store.set_setting("demo_setting", setting)
        store.save_exercise_bundle(bundle)
        store.save_state_bundle(state_bundle)
        store.save_proposal(proposal)
        store.save_confirmation(confirmation)
        store.create_attempt(attempt)
        store.update_attempt(responded)
        store.save_outcome(outcome)

    with SqliteStateStore(db_path) as reopened:
        assert reopened.get_setting("demo_setting") == setting
        expected_bundle = ExerciseBundle(
            leaf=bundle.leaf,
            problems=(p,),
            snapshots=(s1,),
            raw_hash="raw-hash-after",
            font_hash=bundle.font_hash,
            decode_version=bundle.decode_version,
        )
        assert reopened.get_latest_exercise(LEAF_ID) == expected_bundle
        assert reopened.get_problem(p.problem_id) == p
        assert reopened.get_snapshot(s0.id) == s0
        assert reopened.get_snapshot(s1.id) == s1
        assert reopened.latest_snapshot(p.problem_id) == s1
        assert reopened.get_proposal(proposal.id) == proposal
        assert reopened.latest_proposal(p.problem_id) == proposal
        assert reopened.list_proposals() == [proposal]
        assert reopened.find_confirmation(p.problem_id, "f" * 64) == confirmation
        settled = responded.with_changes(status=AttemptStatus.SETTLED)
        assert reopened.get_attempt(attempt.id) == settled
        assert reopened.list_unsettled_attempts() == []
        rows = reopened.list_outcome_rows()
        assert len(rows) == 1
        assert rows[0].attempt == settled
        assert rows[0].outcome == outcome
        assert rows[0].proposal == proposal
        assert rows[0].problem == p

    assert _event_kinds(db_path) == [
        "setting.changed",
        "snapshot.taken",
        "snapshot.taken",
        "proposal.created",
        "confirmation.saved",
        "attempt.prepared",
        "attempt.updated",
        "outcome.reconciled",
    ]
