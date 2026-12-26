"""Turn normalized open questions into validated, persisted answer proposals."""

from __future__ import annotations

from uuid import uuid4

from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import ReviewItem
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProblemStateStatus, ProposalStatus, RunMode
from yt_hw.domain.model.problem import ExerciseBundle, Problem
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    PolicySettings,
    ProposalDraft,
    SolveRequest,
)
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.rules.answer_format import (
    answers_hash,
    check_answer_format,
)
from yt_hw.domain.rules.policy import decide_policy


class ProposeService:
    """Ask a solver for answers and apply local validation before persisting."""

    def __init__(
        self,
        store: StateStore,
        solver: AnswerSolver,
        clock: Clock,
    ) -> None:
        self._store = store
        self._solver = solver
        self._clock = clock

    def propose_bundle(
        self,
        bundle: ExerciseBundle,
        *,
        reuse_approved: bool = True,
    ) -> list[AnswerProposal]:
        snapshots = {snapshot.problem_id: snapshot for snapshot in bundle.snapshots}
        proposals: list[AnswerProposal] = []
        for problem in bundle.problems:
            snapshot = snapshots.get(problem.problem_id)
            if snapshot is None or snapshot.derive_status() is not ProblemStateStatus.OPEN:
                continue
            proposals.append(self.propose_problem(problem, snapshot, reuse_approved=reuse_approved))
        return proposals

    def propose_problem(
        self,
        problem: Problem,
        snapshot: ProblemSnapshot,
        *,
        reuse_approved: bool = True,
    ) -> AnswerProposal:
        if reuse_approved:
            existing = self._approved_existing(problem)
            if existing is not None:
                return existing

        draft = self._solver.propose(
            SolveRequest(
                problem=problem,
                previous_feedback=tuple(
                    snapshot.per_blank[key] for key in sorted(snapshot.per_blank)
                ),
            )
        )
        proposal = self._materialize(problem, snapshot, draft)
        self._store.save_proposal(proposal)
        return proposal

    def propose_latest(
        self,
        leaf_id: str,
        *,
        reuse_approved: bool = True,
    ) -> list[AnswerProposal]:
        bundle = self._store.get_latest_exercise(leaf_id)
        if bundle is None:
            raise ConfigError(f"本机还没有作业 {leaf_id} 的题库，请先运行 yt-hw ingest")
        return self.propose_bundle(bundle, reuse_approved=reuse_approved)

    def _approved_existing(self, problem: Problem) -> AnswerProposal | None:
        latest = self._store.latest_proposal(problem.problem_id)
        if latest is None or latest.status is not ProposalStatus.READY:
            return None
        check = check_answer_format(problem, latest.answers)
        if not check.ok or check.normalized is None:
            return None
        digest = answers_hash(problem.problem_id, check.normalized)
        if self._store.find_confirmation(problem.problem_id, digest) is None:
            return None
        return latest

    def _materialize(
        self,
        problem: Problem,
        snapshot: ProblemSnapshot,
        draft: ProposalDraft,
    ) -> AnswerProposal:
        status = draft.status
        answers = list(draft.answers) if draft.answers is not None else None
        issues: list[str] = []
        failure_reason = draft.failure_reason

        if status is ProposalStatus.READY:
            check = check_answer_format(problem, answers)
            if check.ok:
                answers = check.normalized
            else:
                status = ProposalStatus.FAILED
                issues = check.issues
                failure_reason = failure_reason or "；".join(check.issues)
        elif status is ProposalStatus.REFUSED:
            failure_reason = failure_reason or "求解器拒绝作答"
        else:
            failure_reason = failure_reason or "求解器失败"

        return AnswerProposal(
            id=str(uuid4()),
            problem_id=problem.problem_id,
            snapshot_id=snapshot.id,
            status=status,
            answers=answers,
            confidence=draft.confidence,
            explanation=draft.explanation,
            failure_reason=failure_reason,
            validation_issues=issues,
            solver=self._solver.info,
            evidence_refs=list(draft.evidence_refs),
            created_at=self._clock.now(),
        )


def build_review_item(
    store: StateStore,
    proposal: AnswerProposal,
    settings: PolicySettings,
    mode: RunMode = RunMode.AUTO,
) -> ReviewItem:
    """Shared presentation helper for review/list and reporting."""

    problem = store.get_problem(proposal.problem_id)
    snapshot = store.latest_snapshot(proposal.problem_id)
    decision = None
    approved = False
    if proposal.kind == "subjective":
        if proposal.subjective is not None:
            approved = (
                store.find_confirmation(
                    proposal.problem_id,
                    proposal.subjective.answer_hash,
                )
                is not None
            )
        return ReviewItem(
            proposal=proposal,
            problem=problem,
            snapshot=snapshot,
            decision=None,
            approved=approved,
        )
    if problem is not None and snapshot is not None:
        digest = None
        if proposal.answers is not None:
            digest = answers_hash(proposal.problem_id, proposal.answers)
        approved = (
            digest is not None and store.find_confirmation(proposal.problem_id, digest) is not None
        )
        decision = decide_policy(
            problem,
            snapshot,
            proposal,
            mode,
            settings,
            last_chance_approved=approved,
        )
    return ReviewItem(
        proposal=proposal,
        problem=problem,
        snapshot=snapshot,
        decision=decision,
        approved=approved,
    )
