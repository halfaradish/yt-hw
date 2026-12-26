"""Human review operations: list proposals, approve exact answers, edit answers."""

from __future__ import annotations

import json
from uuid import uuid4

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import ReviewItem
from yt_hw.application.usecases.propose import build_review_item
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProblemStateStatus, ProposalStatus
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    Confirmation,
    PolicySettings,
    SolverInfo,
)
from yt_hw.domain.rules.answer_format import answers_hash, check_answer_format


class ReviewService:
    """Human-in-the-loop actions. Approval never posts anything by itself."""

    def __init__(self, store: StateStore, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def list_items(
        self,
        settings: PolicySettings,
        *,
        limit: int = 30,
    ) -> list[ReviewItem]:
        items = [
            build_review_item(self._store, proposal, settings)
            for proposal in self._store.list_proposals(limit=limit)
        ]
        return items

    def approve(self, proposal_id: str, settings: PolicySettings) -> Confirmation:
        proposal = self._require_proposal(proposal_id)
        if proposal.kind != "objective":
            raise ConfigError("主观题提案请使用 yt-hw subjective approve")
        if proposal.status is not ProposalStatus.READY:
            raise ConfigError("只有 ready 状态的提案可以确认")
        if proposal.validation_issues:
            raise ConfigError("该提案有校验问题，不能确认")
        problem = self._store.get_problem(proposal.problem_id)
        snapshot = self._store.latest_snapshot(proposal.problem_id)
        if problem is None or snapshot is None:
            raise ConfigError("本机缺少该题的题目或状态快照，请先运行 ingest")
        check = check_answer_format(problem, proposal.answers)
        if not check.ok or check.normalized is None:
            raise ConfigError("答案未通过本地校验: " + "；".join(check.issues))
        if proposal.confidence is None or proposal.confidence < settings.min_confidence:
            raise ConfigError(
                "该提案置信度低于自动提交阈值；请先用 review edit 修改答案并明确置信度"
            )
        state = snapshot.derive_status()
        if state is ProblemStateStatus.CORRECT:
            raise ConfigError("服务端显示该题已答对，无需确认")
        if state is not ProblemStateStatus.OPEN:
            raise ConfigError("该题当前不可作答，不能确认")

        digest = answers_hash(problem.problem_id, check.normalized)
        existing = self._store.find_confirmation(problem.problem_id, digest)
        if existing is not None:
            return existing
        confirmation = Confirmation(
            id=str(uuid4()),
            problem_id=problem.problem_id,
            proposal_id=proposal.id,
            answers_hash=digest,
            created_at=self._clock.now(),
        )
        self._store.save_confirmation(confirmation)
        return confirmation

    def edit(
        self,
        proposal_id: str,
        answers_json: str,
        *,
        confidence: float = 1.0,
        explanation: str = "人工复核修改",
    ) -> AnswerProposal:
        original = self._require_proposal(proposal_id)
        if original.kind != "objective":
            raise ConfigError("主观题提案不能使用 review edit；请修改答案单后重新 propose")
        problem = self._store.get_problem(original.problem_id)
        snapshot = self._store.get_snapshot(original.snapshot_id)
        if problem is None or snapshot is None:
            raise ConfigError("本机缺少该题的题目或状态快照，请先运行 ingest")
        try:
            raw_answers = json.loads(answers_json)
        except json.JSONDecodeError as exc:
            raise ConfigError("--answers 必须是合法 JSON 字符串数组，例如 '[\"A\"]'") from exc
        if not isinstance(raw_answers, list) or not all(
            isinstance(item, str) for item in raw_answers
        ):
            raise ConfigError("--answers 必须是 JSON 字符串数组，例如 '[\"A\"]'")
        check = check_answer_format(problem, raw_answers)
        if not check.ok or check.normalized is None:
            raise ConfigError("答案未通过本地校验: " + "；".join(check.issues))
        if not 0.0 <= confidence <= 1.0:
            raise ConfigError("confidence 必须在 0 到 1 之间")
        edited = AnswerProposal(
            id=str(uuid4()),
            problem_id=problem.problem_id,
            snapshot_id=snapshot.id,
            status=ProposalStatus.READY,
            answers=check.normalized,
            confidence=confidence,
            explanation=explanation,
            failure_reason=None,
            validation_issues=[],
            solver=SolverInfo(kind="manual", name="review-edit"),
            evidence_refs=[],
            created_at=self._clock.now(),
        )
        self._store.save_proposal(edited)
        return edited

    def _require_proposal(self, proposal_id: str) -> AnswerProposal:
        proposal = self._store.get_proposal(proposal_id)
        if proposal is None:
            raise ConfigError(f"找不到提案 {proposal_id}")
        return proposal
