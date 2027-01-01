"""Reconcile ambiguous attempts against fresh server state; never resubmit."""

from __future__ import annotations

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import ReconcileItem, ReconcileReport
from yt_hw.domain.errors import ConfigError, LoginExpired, SessionUnavailable, YtHwError
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    AttemptStatus,
    OutcomeClassification,
    ProblemStateStatus,
)
from yt_hw.domain.model.outcome import Outcome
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

    def release_subjective_not_applied(
        self,
        course: CourseSummary,
        attempt_id: str,
    ) -> ReconcileItem:
        """Release one user-verified UNKNOWN subjective attempt as not applied.

        This is an explicit human-verification path, never automatic
        reconciliation. It still performs a fresh GET first: if that proves a
        submitted/graded result, the server-observed classification wins.
        Otherwise only a non-2xx UNKNOWN attempt whose question was OPEN before
        and is still OPEN can be released. No network write is ever sent.
        """

        attempt = self._store.get_attempt(attempt_id)
        if attempt is None:
            raise ConfigError(f"找不到提交记录 {attempt_id}")
        if attempt.status is not AttemptStatus.UNKNOWN:
            raise ConfigError("只有 unknown 状态的提交记录可以人工核对释放")
        proposal = self._store.get_proposal(attempt.proposal_id)
        is_subjective = (
            proposal is not None and proposal.kind == "subjective"
        ) or attempt.payload_json.get("kind") == "subjective"
        if not is_subjective:
            raise ConfigError("只有主观题未决提交可以人工核对释放")
        if _accepted_hint(attempt) is True:
            raise ConfigError("平台曾返回 2xx，不能人工释放为未提交；请继续只读对账")
        before = self._store.get_snapshot(attempt.snapshot_before_id)
        if before is None:
            raise ConfigError("找不到提交前快照，无法人工核对释放")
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

        now = self._clock.now()
        observed = derive_subjective_outcome(
            attempt.id,
            before,
            after,
            accepted=_accepted_hint(attempt),
            created_at=now,
        )
        if observed.classification is not OutcomeClassification.UNKNOWN:
            self._store.save_outcome(observed)
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="resolved",
                classification=observed.classification,
                message=f"复核完成: {observed.classification.value}",
            )

        if (
            before.derive_subjective_status() is not ProblemStateStatus.OPEN
            or after.derive_subjective_status() is not ProblemStateStatus.OPEN
        ):
            return ReconcileItem(
                attempt_id=attempt.id,
                problem_id=attempt.problem_id,
                resolution="still_unknown",
                classification=OutcomeClassification.UNKNOWN,
                message="最新状态不是可作答的 open；不能人工释放为未提交，请继续核对",
            )

        note = (
            "用户已在平台页面核对为未提交，并明确授权将本次未决提交释放为 not_applied"
            "（人工核对，非服务端证明）"
        )
        error = f"{attempt.error}；{note}" if attempt.error else note
        self._store.update_attempt(attempt.with_changes(status=AttemptStatus.UNKNOWN, error=error))
        outcome = Outcome(
            attempt_id=attempt.id,
            snapshot_after_id=after.id,
            classification=OutcomeClassification.NOT_APPLIED,
            created_at=now,
            note=note,
        )
        self._store.save_outcome(outcome)
        return ReconcileItem(
            attempt_id=attempt.id,
            problem_id=attempt.problem_id,
            resolution="resolved",
            classification=OutcomeClassification.NOT_APPLIED,
            message="已按用户人工核对记为 not_applied；未发送任何新提交",
        )

    @staticmethod
    def _snapshot_for(
        snapshots: tuple[ProblemSnapshot, ...], problem_id: str
    ) -> ProblemSnapshot | None:
        return next((item for item in snapshots if item.problem_id == problem_id), None)
