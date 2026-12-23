"""Local state and ledger boundary."""

from __future__ import annotations

from typing import Protocol

from pydantic import JsonValue

from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.outcome import Outcome, OutcomeRow
from yt_hw.domain.model.problem import ExerciseBundle, ExerciseStateBundle, Problem
from yt_hw.domain.model.proposal import AnswerProposal, Confirmation
from yt_hw.domain.model.snapshot import ProblemSnapshot


class StateStore(Protocol):
    """Append-only snapshots/attempts plus the small set of mutable settings."""

    def get_setting(self, key: str) -> dict[str, JsonValue] | None:
        """Read a JSON setting."""

        ...

    def set_setting(self, key: str, value: dict[str, JsonValue]) -> None:
        """Write a JSON setting atomically."""

        ...

    def save_exercise_bundle(self, bundle: ExerciseBundle) -> None:
        """Persist problems, snapshots and exercise metadata/evidence."""

        ...

    def save_state_bundle(self, bundle: ExerciseStateBundle) -> None:
        """Persist newer snapshots and update the exercise's latest raw hash."""

        ...

    def get_latest_exercise(self, leaf_id: str) -> ExerciseBundle | None:
        """Load the latest stored problem set plus each question's latest state."""

        ...

    def get_problem(self, problem_id: str) -> Problem | None:
        """Load a normalized problem by identifier."""

        ...

    def get_snapshot(self, snapshot_id: str) -> ProblemSnapshot | None:
        """Load one immutable snapshot by id."""

        ...

    def latest_snapshot(self, problem_id: str) -> ProblemSnapshot | None:
        """Load the newest snapshot for a question."""

        ...

    def save_proposal(self, proposal: AnswerProposal) -> None:
        """Persist a proposal and audit event."""

        ...

    def get_proposal(self, proposal_id: str) -> AnswerProposal | None:
        """Load a proposal by id."""

        ...

    def latest_proposal(self, problem_id: str) -> AnswerProposal | None:
        """Load the newest proposal for a question."""

        ...

    def list_proposals(self, limit: int = 30) -> list[AnswerProposal]:
        """List newest proposals first."""

        ...

    def save_confirmation(self, confirmation: Confirmation) -> None:
        """Record a human approval bound to the exact normalized answers."""

        ...

    def find_confirmation(self, problem_id: str, answers_hash: str) -> Confirmation | None:
        """Find a confirmation for this exact problem + answer tuple."""

        ...

    def create_attempt(self, attempt: AttemptRecord) -> None:
        """Commit the intent record before the non-idempotent POST."""

        ...

    def get_attempt(self, attempt_id: str) -> AttemptRecord | None:
        """Load an attempt by id."""

        ...

    def list_unsettled_attempts(self) -> list[AttemptRecord]:
        """Return prepared/responded/unknown attempts that need reconciliation."""

        ...

    def update_attempt(self, attempt: AttemptRecord) -> None:
        """Persist a status/response update for an existing attempt."""

        ...

    def save_outcome(self, outcome: Outcome) -> None:
        """Persist an outcome and mark its attempt settled atomically."""

        ...

    def list_outcome_rows(self, limit: int = 50) -> list[OutcomeRow]:
        """List newest outcome rows with their attempt, proposal and problem."""

        ...
