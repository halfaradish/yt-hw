"""Reconcile ambiguous attempts against fresh server state; never resubmit."""

from __future__ import annotations

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import ReconcileItem, ReconcileReport
from yt_hw.domain.errors import LoginExpired, SessionUnavailable, YtHwError
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import AttemptStatus, OutcomeClassification
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.rules.outcome import derive_outcome, derive_subjective_outcome


def _accepted_hint(attempt: AttemptRecord) -> bool | None:
    """Infer whether the POST was definitely accepted, definitely rejected, or ambiguous."""

    status = attempt.http_status
    if status is None:
        return None
    if 200 <= status < 300:
        # A 2xx response may have reached the server even when the post-write
        # GET has not shown a state change yet. Treating an unresolved 2xx as
        # "not applied" would permit a duplicate submission after sync.
        return True
    if 400 <= status < 500:
        return False
    return None


class ReconcileService:
    """Resolve prepared/responded/unknown attempts by GET; never POST."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        clock: Clock,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._clock = clock

    def reconcile(self, course: CourseSummary) -> ReconcileReport:
        resolved: list[ReconcileItem] = []
        unresolved: list[ReconcileItem] = []
        for attempt in sorted(self._store.list_unsettled_attempts(), key=lambda a: a.started_at):
            item = self._reconcile_one(course, attempt)
            if item.classification is OutcomeClassification.UNKNOWN:
                unresolved.append(item)
            else:
                resolved.append(item)
        return ReconcileReport(resolved=tuple(resolved), unresolved=tuple(unresolved))

    def _reconcile_one(self, course: CourseSummary, attempt: AttemptRecord) -> ReconcileItem:
        before = self._store.get_snapshot(attempt.snapshot_before_id)
        if before is None:
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="error",
                classification=OutcomeClassification.UNKNOWN,
                message="找不到提交前快照，无法自动判断",
            )
        proposal = self._store.get_proposal(attempt.proposal_id)
        is_subjective = (
            proposal is not None and proposal.kind == "subjective"
        ) or attempt.payload_json.get("kind") == "subjective"
        try:
            state_bundle = self._gateway.fetch_states(course, attempt.leaf_id)
        except (LoginExpired, SessionUnavailable):
            raise
        except YtHwError as exc:
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="error",
                classification=OutcomeClassification.UNKNOWN,
                message=f"复核读取失败: {exc}",
            )
        self._store.save_state_bundle(state_bundle)
        after = self._snapshot_for(state_bundle.snapshots, attempt.problem_id)
        if after is None:
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="error",
                classification=OutcomeClassification.UNKNOWN,
                message="复核响应中没有该题的状态",
            )

        accepted = _accepted_hint(attempt)
        if is_subjective:
            outcome = derive_subjective_outcome(
                attempt.id,
                before,
                after,
                accepted=accepted,
                created_at=self._clock.now(),
            )
        else:
            outcome = derive_outcome(
                attempt.id,
                before,
                after,
                accepted=accepted,
                created_at=self._clock.now(),
            )
        if outcome.classification is OutcomeClassification.UNKNOWN:
            updated = attempt.with_changes(
                status=AttemptStatus.UNKNOWN,
                error="复核 GET 仍无法证明该次提交的结果",
            )
            self._store.update_attempt(updated)
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="still_unknown",
                classification=outcome.classification,
                message="服务端状态没有发生可判定的变化；保留未决状态，绝不自动重发",
            )

        self._store.save_outcome(outcome)
        return ReconcileItem(
            attempt_id=attempt.id,
            problem_id=attempt.problem_id,
            resolution="resolved",
            classification=outcome.classification,
            message=f"复核完成: {outcome.classification.value}",
        )

    @staticmethod
    def _snapshot_for(
        snapshots: tuple[ProblemSnapshot, ...], problem_id: str
    ) -> ProblemSnapshot | None:
        return next((item for item in snapshots if item.problem_id == problem_id), None)
