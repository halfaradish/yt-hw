"""Immutable observations of platform question state."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import ProblemStateStatus


class SubjectiveFileSnapshot(DomainModel):
    """One attachment recorded by the platform in a submitted subjective answer."""

    file_name: str = ""
    file_url: str = ""
    file_type: str = ""
    file_size: str = ""
    size_bytes: int | None = None


class SubjectiveAnswerSnapshot(DomainModel):
    """The platform's stored subjective answer, kept for audit and reconciliation."""

    content: str = ""
    attachments: tuple[SubjectiveFileSnapshot, ...] = ()
    time: str | None = None


class BlankFeedback(DomainModel):
    """Platform feedback for one fill-in blank."""

    blank: int = Field(ge=1)
    answer: str
    is_right: bool | None


class ProblemSnapshot(DomainModel):
    """One GET observation. Historical snapshots are never overwritten."""

    id: str
    problem_id: str
    leaf_id: str
    exercise_id: str
    observed_at: datetime
    count: int | None = None
    my_count: int | None = None
    is_right: bool | None = None
    my_score: float | None = None
    status: int | None = None
    my_answers: list[str] | None = None
    subjective_answer: SubjectiveAnswerSnapshot | None = None
    per_blank: dict[int, BlankFeedback] = Field(default_factory=dict)
    revealed_answers: dict[str, list[str]] | list[str] | None = None
    submit_time: str | None = None
    raw_hash: str

    @property
    def remaining(self) -> int | None:
        """Official remaining attempts, or ``None`` when ambiguous or unavailable."""

        if self.count is None or self.my_count is None or self.count < 0:
            return None
        return self.count - self.my_count

    def derive_status(self) -> ProblemStateStatus:
        """Derive the actionable status without treating missing fields as zero."""

        if self.is_right is True:
            return ProblemStateStatus.CORRECT
        if self.count is None or self.my_count is None or self.count < 0:
            return ProblemStateStatus.UNKNOWN
        if self.my_count > self.count:
            return ProblemStateStatus.UNKNOWN
        if self.count - self.my_count <= 0:
            return ProblemStateStatus.EXHAUSTED
        # The platform omits is_right for a never-attempted question (my_count == 0).
        if self.is_right is None and self.my_count > 0:
            return ProblemStateStatus.UNKNOWN
        return ProblemStateStatus.OPEN

    def derive_subjective_status(self) -> ProblemStateStatus:
        """Derive a subjective status without using ``is_right`` as a grade signal."""

        has_submission = (
            (self.my_count is not None and self.my_count > 0)
            or bool(self.submit_time)
            or self.subjective_answer is not None
        )
        if has_submission:
            if self.status == 4 or (self.my_score is not None and self.my_score >= 0):
                return ProblemStateStatus.GRADED
            return ProblemStateStatus.SUBMITTED
        if self.count is None or self.my_count is None:
            return ProblemStateStatus.UNKNOWN
        if self.count >= 0 and self.my_count > self.count:
            return ProblemStateStatus.UNKNOWN
        if self.count >= 0 and self.my_count >= self.count:
            return ProblemStateStatus.EXHAUSTED
        return ProblemStateStatus.OPEN
