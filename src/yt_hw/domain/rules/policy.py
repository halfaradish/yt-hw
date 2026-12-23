"""Deterministic policy gate: no adapter may bypass these decisions."""

from __future__ import annotations

from yt_hw.domain.model.enums import (
    PolicyReason,
    ProblemStateStatus,
    ProposalStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    PolicyDecision,
    PolicySettings,
)
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.rules.answer_format import check_answer_format


def decide_policy(
    problem: Problem,
    snapshot: ProblemSnapshot,
    proposal: AnswerProposal,
    mode: RunMode,
    settings: PolicySettings,
    *,
    last_chance_approved: bool = False,
) -> PolicyDecision:
    """Decide whether one proposal may be POSTed now.

    The caller must pass a freshly fetched ``snapshot``. A ``last_chance_approved``
    flag is only valid when a stored human confirmation matches the proposal's
    exact normalized answers; callers are responsible for that binding check.
    """

    if not problem.type.is_objective or problem.type is QuestionType.UNKNOWN:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.UNSUPPORTED_TYPE,
            message="主观题或未知题型永不自动提交",
        )
    if proposal.status is not ProposalStatus.READY:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.NOT_READY,
            message=f"提案状态为 {proposal.status.value}，不提交",
        )

    format_result = check_answer_format(problem, proposal.answers)
    if proposal.validation_issues or not format_result.ok or format_result.normalized is None:
        issues = proposal.validation_issues or format_result.issues
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.INVALID_ANSWER,
            message="答案未通过本地校验: " + "；".join(issues),
        )

    state = snapshot.derive_status()
    if state is ProblemStateStatus.CORRECT:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.ALREADY_CORRECT,
            message="服务端显示该题已答对",
        )
    if state is ProblemStateStatus.UNKNOWN:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.STATE_UNKNOWN,
            message="服务端状态字段缺失或互相矛盾，只能先复核",
        )
    if state is ProblemStateStatus.EXHAUSTED:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.NO_ATTEMPTS,
            message="该题作答次数已用尽",
        )

    remaining = snapshot.remaining
    if remaining is None:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.STATE_UNKNOWN,
            message="官方剩余次数未知",
        )
    if remaining <= 0:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.NO_ATTEMPTS,
            message="没有剩余作答机会",
        )
    if proposal.confidence is None or proposal.confidence < settings.min_confidence:
        confidence = "缺失" if proposal.confidence is None else f"{proposal.confidence:.2f}"
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.LOW_CONFIDENCE,
            requires_confirmation=True,
            message=f"置信度 {confidence} 低于阈值 {settings.min_confidence:.2f}，保留人工处理",
        )

    if mode is RunMode.DRY_RUN:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.DRY_RUN,
            message="dry-run 只生成提案，不发送提交",
        )
    if mode is RunMode.REVIEW:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.REVIEW_REQUIRED,
            requires_confirmation=True,
            message="review 模式等待人工处理",
        )

    if remaining == 1 and not last_chance_approved:
        return PolicyDecision(
            allowed=False,
            reason=PolicyReason.LAST_CHANCE_REQUIRES_CONFIRM,
            requires_confirmation=True,
            message="只剩最后一次机会，必须先用 review approve 确认这份答案",
        )

    return PolicyDecision(
        allowed=True,
        reason=PolicyReason.READY,
        message=(
            "通过策略闸门（最后一次机会已确认）"
            if remaining == 1
            else f"通过策略闸门（剩余 {remaining} 次机会）"
        ),
    )
