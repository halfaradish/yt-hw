"""Task packet and answer document for handing questions to an external agent.

The task is a local, immutable snapshot of one assignment at handoff time. The
answer document is untrusted input: it is validated by the application before any
proposal is stored, and it can never submit directly.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Blank, Option

AGENT_TASK_SCHEMA_VERSION = 1


class AgentTaskStatus(StrEnum):
    OPEN = "open"
    SUBMITTED = "submitted"
    EXPIRED = "expired"


class AgentTaskImage(DomainModel):
    """A task-local image copy; ``path`` is relative to the task directory."""

    sha256: str
    media_type: str
    alt: str = ""
    path: str


class AgentTaskProblem(DomainModel):
    """Sanitized question data the external agent needs for one problem."""

    problem_id: str
    index: int = Field(ge=1)
    type: QuestionType
    type_text: str
    score: float
    stem: str
    options: tuple[Option, ...] = ()
    blanks: tuple[Blank, ...] = ()
    images: tuple[AgentTaskImage, ...] = ()
    fingerprint: str


class AgentTask(DomainModel):
    """One assignment export with local status and handoff metadata."""

    schema_version: Literal[1] = 1
    task_id: str
    leaf_id: str
    exercise_id: str
    title: str
    deadline: datetime | None = None
    created_at: datetime
    expires_at: datetime
    status: AgentTaskStatus = AgentTaskStatus.OPEN
    problems: tuple[AgentTaskProblem, ...]
    submitted_at: datetime | None = None
    agent_name: str | None = None
    proposal_ids: tuple[str, ...] = ()
    expired_reason: str | None = None


class AgentAnswerEntry(DomainModel):
    """A proposed answer for one problem. Missing confidence is preserved as None."""

    problem_id: str
    answers: list[str]
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    explanation: str = ""


class AgentRefusal(DomainModel):
    """The agent explicitly declined to answer one problem."""

    problem_id: str
    reason: str


class AgentAnswerDocument(DomainModel):
    """The single JSON object an external agent writes as ``answer.json``."""

    schema_version: int
    task_id: str
    answers: tuple[AgentAnswerEntry, ...] = ()
    refusals: tuple[AgentRefusal, ...] = ()
