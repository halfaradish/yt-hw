"""One guarded, auditable attempt transaction."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from uuid import uuid4

from pydantic import JsonValue

from yt_hw.application.ports.clock import Clock, Sleeper
from yt_hw.application.ports.gateway import SubmitReceipt, YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import SubmissionResult
from yt_hw.domain.errors import (
    ConfigError,
    RateLimited,
    StateUnknown,
    SubmissionNotSent,
    SubmissionUncertain,
    YtHwError,
)
from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    AttemptStatus,
    OutcomeClassification,
    ProblemStateStatus,
    RunMode,
)
from yt_hw.domain.model.outcome import Outcome
from yt_hw.domain.model.problem import ExerciseBundle, Problem
from yt_hw.domain.model.proposal import PolicyDecision, PolicySettings
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.rules.answer_format import answers_hash, check_answer_format
from yt_hw.domain.rules.outcome import derive_outcome
from yt_hw.domain.rules.policy import decide_policy


class SubmitAttemptService:
    """Fresh GET -> validate -> gate -> commit intent -> POST once -> reconcile."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        clock: Clock,
        sleeper: Sleeper,
        settings: PolicySettings,
        *,
        state_poll_attempts: int = 3,
        state_poll_delay_s: float = 1.0,
        max_rate_limit_retries: int = 8,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._clock = clock
        self._sleeper = sleeper
        self._settings = settings
        self._state_poll_attempts = state_poll_attempts
        self._state_poll_delay_s = state_poll_delay_s
        self._max_rate_limit_retries = max_rate_limit_retries

    def submit(
        self,
        course: CourseSummary,
        leaf_id: str,
        proposal_id: str,
        *,
        mode: RunMode = RunMode.AUTO,
    ) -> SubmissionResult:
        proposal = self._store.get_proposal(proposal_id)
        if proposal is None:
            raise ConfigError(f"找不到提案 {proposal_id}")
        if proposal.kind != "objective":
            raise ConfigError("主观题提案请使用 yt-hw subjective submit")
        if self._store.list_unsettled_attempts():
            raise StateUnknown("存在未复核的提交记录；请先运行 yt-hw sync，本轮不发送新的提交")

        fresh = self._gateway.fetch_exercise(course, leaf_id)
        self._store.save_exercise_bundle(fresh)
        problem = self._problem_for(fresh, proposal.problem_id)
        snapshot = self._snapshot_for(fresh, proposal.problem_id)
        if problem is None or snapshot is None:
            raise ConfigError("最新题目列表中没有该提案对应的问题")

        check = check_answer_format(problem, proposal.answers)
        confirmation = None
        if check.ok and check.normalized is not None:
            digest = answers_hash(problem.problem_id, check.normalized)
            confirmation = self._store.find_confirmation(problem.problem_id, digest)
        decision = decide_policy(
            problem,
            snapshot,
            proposal,
            mode,
            self._settings,
            last_chance_approved=confirmation is not None,
        )
        if not decision.allowed:
            return SubmissionResult(
                disposition="held" if decision.requires_confirmation else "denied",
                decision=decision,
                message=decision.message,
            )
        if not check.ok or check.normalized is None:
            # decide_policy already rejects this, kept as a type-narrowing guard.
            raise ConfigError("答案未通过本地校验")
        normalized = check.normalized

        payload: dict[str, JsonValue] = {
            "problem_id": problem.problem_id,
            "answers": list(normalized),
        }
        payload_hash = self._payload_hash(payload)
        attempt = AttemptRecord(
            id=str(uuid4()),
            problem_id=problem.problem_id,
            leaf_id=leaf_id,
            proposal_id=proposal.id,
            snapshot_before_id=snapshot.id,
            payload_json=payload,
            payload_hash=payload_hash,
            status=AttemptStatus.PREPARED,
            started_at=self._clock.now(),
        )
        # The intent is durable before the non-idempotent network write.
        self._store.create_attempt(attempt)

        retries = 0
        while True:
            try:
                receipt = self._gateway.submit(course, problem, normalized)
            except SubmissionNotSent as exc:
                now = self._clock.now()
                attempt = attempt.with_changes(
                    status=AttemptStatus.RESPONDED,
                    responded_at=now,
                    error=f"not sent: {exc}",
                )
                self._store.update_attempt(attempt)
                outcome = derive_outcome(
                    attempt.id, snapshot, snapshot, accepted=False, created_at=now
                )
                self._store.save_outcome(outcome)
                return SubmissionResult(
                    disposition="settled",
                    decision=decision,
                    attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
                    outcome=outcome,
                    message=f"请求未发出：{exc}",
                )
            except RateLimited as exc:
                retries += 1
                now = self._clock.now()
                attempt = attempt.with_changes(
                    status=AttemptStatus.RESPONDED,
                    responded_at=now,
                    http_status=exc.http_status,
                    response_blob_sha=exc.response_hash,
                    retry_count=retries,
                    error=f"rate limited: retry after {exc.retry_after_s:.1f}s",
                )
                self._store.update_attempt(attempt)
                if retries > self._max_rate_limit_retries:
                    return self._finish_rate_limit_exhausted(
                        course, leaf_id, attempt, snapshot, decision
                    )

                self._sleeper.sleep(max(0.0, exc.retry_after_s))
                state_bundle = self._gateway.fetch_states(course, leaf_id)
                self._store.save_state_bundle(state_bundle)
                after = self._snapshot_for_bundle(state_bundle.snapshots, problem.problem_id)
                if after is None:
                    return self._mark_unknown(
                        attempt, decision, "429 重试前复核缺少该题状态", sent=True
                    )
                changed = self._state_changed(snapshot, after)
                if changed or after.derive_status() is not ProblemStateStatus.OPEN:
                    outcome = derive_outcome(
                        attempt.id,
                        snapshot,
                        after,
                        accepted=False,
                        created_at=self._clock.now(),
                    )
                    if outcome.classification is OutcomeClassification.UNKNOWN:
                        return self._mark_unknown(
                            attempt, decision, "429 后状态仍无法判定", sent=True
                        )
                    self._store.save_outcome(outcome)
                    return SubmissionResult(
                        disposition="settled",
                        decision=decision,
                        attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
                        outcome=outcome,
                        message=self._outcome_message(outcome),
                        sent=True,
                    )
                # 429 已明确未消耗机会；仅在同一 attempt 上继续，不新建尝试。
                continue
            except SubmissionUncertain as exc:
                now = self._clock.now()
                attempt = attempt.with_changes(
                    status=AttemptStatus.UNKNOWN,
                    responded_at=now,
                    http_status=exc.http_status,
                    response_blob_sha=exc.response_hash,
                    error=str(exc),
                )
                self._store.update_attempt(attempt)
                return self._try_reconcile_after_uncertain(
                    course, leaf_id, attempt, snapshot, decision
                )
            else:
                now = self._clock.now()
                attempt = attempt.with_changes(
                    status=AttemptStatus.RESPONDED,
                    responded_at=now,
                    http_status=receipt.http_status,
                    response_blob_sha=receipt.response_blob_sha,
                    error=None if receipt.accepted else f"HTTP {receipt.http_status}",
                )
                self._store.update_attempt(attempt)
                polled = self._poll_outcome(course, leaf_id, attempt, snapshot, receipt)
                if polled is None:
                    return self._mark_unknown(
                        attempt,
                        decision,
                        "POST 已响应，但后续 GET 尚未证明结果；已保留未决状态",
                        sent=True,
                    )
                outcome, after = polled
                if outcome.classification is OutcomeClassification.UNKNOWN:
                    return self._mark_unknown(
                        attempt,
                        decision,
                        "服务端状态与提交前相比没有可判定的变化",
                        sent=True,
                    )
                self._store.save_outcome(outcome)
                return SubmissionResult(
                    disposition="settled",
                    decision=decision,
                    attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
                    outcome=outcome,
                    message=self._outcome_message(outcome),
                    sent=True,
                )

    def _poll_outcome(
        self,
        course: CourseSummary,
        leaf_id: str,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
        receipt: SubmitReceipt,
    ) -> tuple[Outcome, ProblemSnapshot] | None:
        for poll_index in range(self._state_poll_attempts):
            if poll_index > 0:
                self._sleeper.sleep(self._state_poll_delay_s)
            state_bundle = self._gateway.fetch_states(course, leaf_id)
            self._store.save_state_bundle(state_bundle)
            after = self._snapshot_for_bundle(state_bundle.snapshots, attempt.problem_id)
            if after is None:
                return None
            outcome = derive_outcome(
                attempt.id,
                before,
                after,
                accepted=receipt.accepted,
                created_at=self._clock.now(),
            )
            if outcome.classification is not OutcomeClassification.UNKNOWN:
                return outcome, after
            if not receipt.accepted:
                return outcome, after
        return None

    def _try_reconcile_after_uncertain(
        self,
        course: CourseSummary,
        leaf_id: str,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
        decision: PolicyDecision,
    ) -> SubmissionResult:
        try:
            state_bundle = self._gateway.fetch_states(course, leaf_id)
            self._store.save_state_bundle(state_bundle)
        except YtHwError as exc:
            return SubmissionResult(
                disposition="unknown",
                decision=decision,
                attempt=attempt,
                message=f"提交响应不确定，随后复核读取也失败: {exc}",
                sent=True,
            )
        after = self._snapshot_for_bundle(state_bundle.snapshots, attempt.problem_id)
        if after is None:
            return SubmissionResult(
                disposition="unknown",
                decision=decision,
                attempt=attempt,
                message="提交已发出且结果不确定；复核响应没有该题",
                sent=True,
            )
        outcome = derive_outcome(
            attempt.id,
            before,
            after,
            accepted=None,
            created_at=self._clock.now(),
        )
        if outcome.classification is OutcomeClassification.UNKNOWN:
            return SubmissionResult(
                disposition="unknown",
                decision=decision,
                attempt=attempt,
                message="提交结果不确定；已保留 UNKNOWN，先运行 sync 复核，绝不自动重发",
                sent=True,
            )
        self._store.save_outcome(outcome)
        return SubmissionResult(
            disposition="settled",
            decision=decision,
            attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
            outcome=outcome,
            message=self._outcome_message(outcome) + "（由紧接其后的 GET 复核确认）",
            sent=True,
        )

    def _finish_rate_limit_exhausted(
        self,
        course: CourseSummary,
        leaf_id: str,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
        decision: PolicyDecision,
    ) -> SubmissionResult:
        state_bundle = self._gateway.fetch_states(course, leaf_id)
        self._store.save_state_bundle(state_bundle)
        after = self._snapshot_for_bundle(state_bundle.snapshots, attempt.problem_id)
        if after is None:
            return self._mark_unknown(attempt, decision, "限速重试耗尽且缺少复核状态", sent=True)
        outcome = derive_outcome(
            attempt.id,
            before,
            after,
            accepted=False,
            created_at=self._clock.now(),
        )
        if outcome.classification is OutcomeClassification.UNKNOWN:
            return self._mark_unknown(attempt, decision, "限速重试耗尽且状态仍未知", sent=True)
        self._store.save_outcome(outcome)
        return SubmissionResult(
            disposition="settled",
            decision=decision,
            attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
            outcome=outcome,
            message="平台持续限速；未消耗作答次数，请稍后重新运行",
            sent=True,
        )

    def _mark_unknown(
        self,
        attempt: AttemptRecord,
        decision: PolicyDecision,
        message: str,
        *,
        sent: bool = False,
    ) -> SubmissionResult:
        updated = attempt.with_changes(status=AttemptStatus.UNKNOWN, error=message)
        self._store.update_attempt(updated)
        return SubmissionResult(
            disposition="unknown",
            decision=decision,
            attempt=updated,
            message=message,
            sent=sent,
        )

    @staticmethod
    def _payload_hash(payload: dict[str, JsonValue]) -> str:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _problem_for(bundle: ExerciseBundle, problem_id: str) -> Problem | None:
        return next((item for item in bundle.problems if item.problem_id == problem_id), None)

    @staticmethod
    def _snapshot_for(bundle: ExerciseBundle, problem_id: str) -> ProblemSnapshot | None:
        return SubmitAttemptService._snapshot_for_bundle(bundle.snapshots, problem_id)

    @staticmethod
    def _snapshot_for_bundle(
        snapshots: Sequence[ProblemSnapshot], problem_id: str
    ) -> ProblemSnapshot | None:
        return next((item for item in snapshots if item.problem_id == problem_id), None)

    @staticmethod
    def _state_changed(before: ProblemSnapshot, after: ProblemSnapshot) -> bool:
        if after.is_right is True:
            return True
        if before.my_count is None or after.my_count is None:
            return False
        return after.my_count > before.my_count

    @staticmethod
    def _outcome_message(outcome: Outcome) -> str:
        mapping = {
            OutcomeClassification.CORRECT: "已判对",
            OutcomeClassification.PARTIAL_REMAINING: "部分正确，仍有剩余机会",
            OutcomeClassification.WRONG_REMAINING: "判错，仍有剩余机会",
            OutcomeClassification.EXHAUSTED: "次数已用尽，未全对",
            OutcomeClassification.NOT_APPLIED: "平台未接受请求，次数未变化",
            OutcomeClassification.UNKNOWN: "结果未知",
        }
        return mapping[outcome.classification]
