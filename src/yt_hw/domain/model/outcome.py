"""Post-attempt reconciliation result."""

from __future__ import annotations

from datetime import datetime

from pydantic import JsonValue

from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import OutcomeClassification
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import AnswerProposal
from yt_hw.domain.model.snapshot import BlankFeedback


class Outcome(DomainModel):
    """The platform-grounded result of one attempt."""

    attempt_id: str
    snapshot_after_id: str
    classification: OutcomeClassification
    per_blank: tuple[BlankFeedback, ...] = ()
    score_delta: float | None = None
    revealed_key: dict[str, list[str]] | list[str] | JsonValue | None = None
    created_at: datetime
    note: str = ""

    @property
    def solved(self) -> bool:
        return self.classification is OutcomeClassification.CORRECT

    @property
    def still_blocked(self) -> bool:
        return self.classification is OutcomeClassification.UNKNOWN


class OutcomeRow(DomainModel):
    """Joined audit row for reports and review."""

    attempt: AttemptRecord
    outcome: Outcome
    proposal: AnswerProposal | None = None
    problem: Problem | None = None
