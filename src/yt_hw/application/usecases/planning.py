"""Read-only pending-assignment planning."""

from __future__ import annotations

from collections.abc import Sequence

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.course import AssignmentPlan, CourseSummary, PlanReport


def eligible_assignments(report: PlanReport) -> list[AssignmentPlan]:
    """Return all-objective, unlocked assignments eligible for auto handling."""

    return [item for item in report.assignments if item.objective and not item.locked]


class PlanService:
    """Build a plan from GET-only endpoints; never persists or submits."""

    def __init__(self, gateway: YuketangGateway, clock: Clock) -> None:
        self._gateway = gateway
        self._clock = clock

    def build(
        self,
        course: CourseSummary,
        leaf_ids: Sequence[str] | None = None,
    ) -> PlanReport:
        if course.sku_id is None:
            raise ConfigError("所选课程缺少 SKU 信息，请重新运行 yt-hw use")
        todos = [item for item in self._gateway.list_todo(course) if item.kind == "assignment"]
        wanted = {leaf.strip() for leaf in leaf_ids or () if leaf.strip()}
        if wanted:
            pending_ids = {item.leaf_id for item in todos}
            missing = sorted(wanted - pending_ids)
            if missing:
                raise ConfigError(
                    "这些作业不在当前未完成列表中，未执行任何操作: " + ", ".join(missing)
                )
            todos = [item for item in todos if item.leaf_id in wanted]

        assignments: list[AssignmentPlan] = [
            self._gateway.plan_assignment(course, todo.leaf_id, todo=todo) for todo in todos
        ]
        return PlanReport(
            course=course,
            assignments=tuple(assignments),
            generated_at=self._clock.now(),
        )
