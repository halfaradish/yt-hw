"""Course, pending work and planning views."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field, computed_field

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import ProblemStateStatus, QuestionType


class CourseSummary(DomainModel):
    """A course classroom the logged-in account can access."""

    classroom_id: str
    classroom_name: str
    course_name: str
    university_id: str
    sku_id: str | None = None
    teacher_name: str | None = None
    university_name: str | None = None
    role: int | None = None


class TodoItem(DomainModel):
    """One pending activity returned by the course todo endpoint."""

    leaf_id: str
    title: str
    kind: str
    deadline: datetime | None = None
    expired: bool = False
    scored: bool = True


class ProblemPlan(DomainModel):
    """Read-only per-question budget preview."""

    index: int = Field(ge=1)
    problem_id: str
    type: QuestionType
    type_text: str
    score: float
    count: int | None = None
    my_count: int | None = None
    is_right: bool | None = None
    remaining: int | None = None
    state: ProblemStateStatus


class AssignmentPlan(DomainModel):
    """Objective/subjective classification plus per-question budgets."""

    leaf_id: str
    exercise_id: str
    sku_id: str
    title: str
    deadline: datetime | None = None
    locked: bool = False
    problems: tuple[ProblemPlan, ...] = ()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def objective(self) -> bool:
        """Only all-objective assignments are eligible for automated handling."""

        return bool(self.problems) and all(p.type.is_objective for p in self.problems)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def objective_count(self) -> int:
        return sum(1 for p in self.problems if p.type.is_objective)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def subjective_count(self) -> int:
        return len(self.problems) - self.objective_count

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unsupported_types(self) -> tuple[str, ...]:
        return tuple(sorted({p.type.value for p in self.problems if not p.type.is_objective}))


class PlanReport(DomainModel):
    """A read-only snapshot of pending assignments for the selected course."""

    course: CourseSummary
    assignments: tuple[AssignmentPlan, ...] = ()
    generated_at: datetime | None = None
