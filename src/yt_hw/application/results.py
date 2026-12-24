"""Serializable results returned by application services."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from yt_hw.domain.model.agent_task import AgentTask
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import OutcomeClassification, RunMode
from yt_hw.domain.model.outcome import Outcome, OutcomeRow
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import AnswerProposal, PolicyDecision
from yt_hw.domain.model.snapshot import ProblemSnapshot


class IngestResult(DomainModel):
    leaf_id: str
    title: str
    problem_count: int
    open_count: int
    raw_hash: str
    decode_version: str


class ReviewItem(DomainModel):
    proposal: AnswerProposal
    problem: Problem | None = None
    snapshot: ProblemSnapshot | None = None
    decision: PolicyDecision | None = None
    approved: bool = False


class SubmissionResult(DomainModel):
    """Outcome of one attempt transaction at the use-case boundary."""

    disposition: str
    decision: PolicyDecision | None = None
    attempt: AttemptRecord | None = None
    outcome: Outcome | None = None
    message: str = ""
    sent: bool = False

    @property
    def was_submitted(self) -> bool:
        return self.sent


class ReconcileItem(DomainModel):
    attempt_id: str
    problem_id: str
    resolution: str
    classification: OutcomeClassification | None = None
    message: str = ""


class ReconcileReport(DomainModel):
    resolved: tuple[ReconcileItem, ...] = ()
    unresolved: tuple[ReconcileItem, ...] = ()

    @property
    def has_unresolved(self) -> bool:
        return bool(self.unresolved)


class RunAction(DomainModel):
    leaf_id: str
    title: str
    problem_id: str
    kind: str
    message: str = ""
    proposal_id: str | None = None
    answers: list[str] | None = None
    confidence: float | None = None
    decision: PolicyDecision | None = None
    attempt_id: str | None = None
    outcome: OutcomeClassification | None = None


class RunReport(DomainModel):
    mode: RunMode
    course: CourseSummary
    generated_at: datetime
    actions: tuple[RunAction, ...] = ()
    submissions: int = 0
    correct: int = 0
    wrong: int = 0
    exhausted: int = 0
    held: int = 0
    unknown: int = 0
    errors: int = 0
    skipped: int = 0
    limit_reached: bool = False
    exit_code: int = 0
    summary: str = ""


class ReportData(DomainModel):
    generated_at: datetime
    selected_course: CourseSummary | None = None
    attempted: int = 0
    classifications: dict[str, int] = Field(default_factory=dict)
    recent: tuple[OutcomeRow, ...] = ()
    unsettled_attempts: tuple[AttemptRecord, ...] = ()
    proposals_total: int = 0


class DoctorReport(DomainModel):
    home: str
    database_ok: bool
    browser_ok: bool
    session_ok: bool
    session_error: str | None = None
    selected_course: CourseSummary | None = None
    pending_confirmations: int = 0
    unresolved_attempts: int = 0


class AgentTaskView(DomainModel):
    """A task packet plus the local paths an agent or human needs."""

    task: AgentTask
    directory: str
    prompt_path: str
    answer_path: str
    manual_answers_path: str
    reused: bool = False


class AgentSubmitResult(DomainModel):
    """Validated agent answers turned into proposals; never a submission."""

    task: AgentTask
    proposals: tuple[AnswerProposal, ...] = ()
    directory: str
    manual_answers_path: str
