"""Fetch, decode and persist pending objective assignments."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import IngestResult
from yt_hw.application.usecases.planning import PlanService, eligible_assignments
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import ProblemStateStatus
from yt_hw.domain.model.problem import ExerciseBundle


class IngestService:
    """Persist raw evidence and decoded questions; this is GET-only."""

    def __init__(self, gateway: YuketangGateway, store: StateStore, clock: Clock) -> None:
        self._gateway = gateway
        self._store = store
        self._clock = clock

    @staticmethod
    def summarize(bundle: ExerciseBundle) -> IngestResult:
        open_count = sum(
            1
            for snapshot in bundle.snapshots
            if snapshot.derive_status() is ProblemStateStatus.OPEN
        )
        return IngestResult(
            leaf_id=bundle.leaf.leaf_id,
            title=bundle.leaf.title,
            problem_count=len(bundle.problems),
            open_count=open_count,
            raw_hash=bundle.raw_hash,
            decode_version=bundle.decode_version,
        )

    def ingest_one(
        self,
        course: CourseSummary,
        leaf_id: str,
        *,
        deadline: datetime | None = None,
    ) -> ExerciseBundle:
        bundle = self._gateway.fetch_exercise(course, leaf_id)
        if deadline is not None and bundle.leaf.deadline is None:
            bundle = bundle.model_copy(
                update={
                    "leaf": bundle.leaf.model_copy(update={"deadline": deadline}),
                }
            )
        self._store.save_exercise_bundle(bundle)
        return bundle

    def ingest_pending(
        self,
        course: CourseSummary,
        leaf_ids: Sequence[str] | None = None,
    ) -> list[IngestResult]:
        plan = PlanService(self._gateway, self._clock).build(course, leaf_ids)
        results: list[IngestResult] = []
        for assignment in eligible_assignments(plan):
            bundle = self.ingest_one(course, assignment.leaf_id, deadline=assignment.deadline)
            results.append(self.summarize(bundle))
        return results
