"""Answer proposals, solver inputs, confirmations and policy decisions."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import PolicyReason, ProposalStatus
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.snapshot import BlankFeedback
from yt_hw.domain.model.subjective import SubjectiveProposalData


class SolverInfo(DomainModel):
    """Audit metadata identifying which solver produced a proposal."""

    kind: str
    name: str
    model: str | None = None
    prompt_version: str | None = None


class ProposalDraft(DomainModel):
    """Untrusted solver output before local validation and persistence."""

    status: ProposalStatus = ProposalStatus.READY
    answers: list[str] | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    explanation: str = ""
    failure_reason: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)


class AnswerProposal(DomainModel):
    """A validated-or-failed answer attached to one problem and observation."""

    id: str
    problem_id: str
    snapshot_id: str
    status: ProposalStatus
    answers: list[str] | None
    kind: str = "objective"
    subjective: SubjectiveProposalData | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    explanation: str = ""
    failure_reason: str | None = None
    validation_issues: list[str] = Field(default_factory=list)
    solver: SolverInfo
    evidence_refs: list[str] = Field(default_factory=list)
    created_at: datetime


class PolicySettings(DomainModel):
    """Default safety thresholds. They are intentionally independent of I/O."""

    min_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    max_submissions_per_run: int = Field(default=20, ge=1, le=200)


class PolicyDecision(DomainModel):
    """Deterministic outcome of applying the policy gate to one proposal."""

    allowed: bool
    reason: PolicyReason
    requires_confirmation: bool = False
    message: str = ""


class Confirmation(DomainModel):
    """A human approval bound to the exact problem and normalized answers."""

    id: str
    problem_id: str
    proposal_id: str
    answers_hash: str
    created_at: datetime


class SolveRequest(DomainModel):
    """Everything a solver may see. It never contains cookies or a submitter."""

    problem: Problem
    evidence: tuple[str, ...] = ()
    previous_feedback: tuple[BlankFeedback, ...] = ()
    language: str = "zh-CN"
