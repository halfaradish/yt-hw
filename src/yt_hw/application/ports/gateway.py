"""Platform gateway boundary. All Yuketang DTOs stay behind this port."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from yt_hw.domain.model.course import AssignmentPlan, CourseSummary, TodoItem
from yt_hw.domain.model.problem import ExerciseBundle, ExerciseStateBundle, Problem
from yt_hw.domain.model.subjective import SubjectiveAttachment, UploadedAttachment


@dataclass(frozen=True, slots=True)
class SubmitReceipt:
    """Definite HTTP response to one submission request."""

    http_status: int
    accepted: bool
    response_blob_sha: str | None = None


class YuketangGateway(Protocol):
    """Reads course data, fetches evidence and submits only when called."""

    def check_session(self) -> bool:
        """Return whether the saved session can read the current user."""

        ...

    def list_courses(self) -> list[CourseSummary]:
        """List courses visible to the logged-in account."""

        ...

    def get_course(self, classroom_id: str) -> CourseSummary:
        """Fetch classroom details, including the default SKU."""

        ...

    def list_todo(self, course: CourseSummary) -> list[TodoItem]:
        """List pending activities for the selected classroom."""

        ...

    def plan_assignment(
        self,
        course: CourseSummary,
        leaf_id: str,
        *,
        todo: TodoItem | None = None,
    ) -> AssignmentPlan:
        """Read-only metadata and budget preview for one assignment."""

        ...

    def fetch_exercise(self, course: CourseSummary, leaf_id: str) -> ExerciseBundle:
        """Fetch, decode and persist raw evidence for one assignment."""

        ...

    def fetch_states(self, course: CourseSummary, leaf_id: str) -> ExerciseStateBundle:
        """Freshly GET question states without re-decoding question text."""

        ...

    def submit(
        self,
        course: CourseSummary,
        problem: Problem,
        answers: Sequence[str],
    ) -> SubmitReceipt:
        """POST one normalized objective answer exactly once.

        The adapter may raise ``RateLimited`` (definite 429),
        ``SubmissionNotSent`` (proven pre-send failure) or
        ``SubmissionUncertain`` (timeout/5xx; outcome ambiguous).
        """

        ...

    def upload_subjective_attachments(
        self,
        course: CourseSummary,
        exercise_id: str,
        problem_id: str,
        attachments: Sequence[SubjectiveAttachment],
    ) -> tuple[UploadedAttachment, ...]:
        """Upload content-addressed local attachments and return the exact filelist."""

        ...

    def submit_subjective(
        self,
        course: CourseSummary,
        problem: Problem,
        content_html: str,
        attachments: Sequence[UploadedAttachment],
    ) -> SubmitReceipt:
        """POST one subjective answer exactly once; never retry."""

        ...
