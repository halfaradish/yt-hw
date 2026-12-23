"""Local ledger report aggregation (no network)."""

from __future__ import annotations

from pydantic import ValidationError

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import ReportData
from yt_hw.application.usecases.course import SETTING_SELECTED_COURSE
from yt_hw.domain.model.course import CourseSummary


class ReportService:
    """Aggregate local outcomes, unresolved attempts and the selected course."""

    def __init__(self, store: StateStore, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def build(self, *, limit: int = 30) -> ReportData:
        all_rows = self._store.list_outcome_rows(limit=10000)
        rows = all_rows[:limit]
        counts: dict[str, int] = {}
        for row in all_rows:
            key = row.outcome.classification.value
            counts[key] = counts.get(key, 0) + 1
        proposals = self._store.list_proposals(limit=10000)
        selected: CourseSummary | None = None
        raw_course = self._store.get_setting(SETTING_SELECTED_COURSE)
        if raw_course is not None:
            try:
                selected = CourseSummary.model_validate(raw_course)
            except ValidationError:
                selected = None
        return ReportData(
            generated_at=self._clock.now(),
            selected_course=selected,
            attempted=len(all_rows),
            classifications=counts,
            recent=tuple(rows),
            unsettled_attempts=tuple(self._store.list_unsettled_attempts()),
            proposals_total=len(proposals),
        )
