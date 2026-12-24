"""End-to-end, policy-gated run orchestration."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from yt_hw.application.ports.clock import Clock, Sleeper
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import RunAction, RunReport, SubmissionResult
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.ingest import IngestService
from yt_hw.application.usecases.planning import PlanService, eligible_assignments
from yt_hw.application.usecases.propose import ProposeService
from yt_hw.application.usecases.reconcile import ReconcileService
from yt_hw.application.usecases.submit import SubmitAttemptService
from yt_hw.domain.errors import LoginExpired, SessionUnavailable, YtHwError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    RunMode,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    Confirmation,
    PolicyDecision,
    PolicySettings,
)
from yt_hw.domain.rules.answer_format import answers_hash
from yt_hw.domain.rules.policy import decide_policy


class RunService:
    """Plan -> ingest -> propose -> gate -> submit -> reconcile in one round."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        clock: Clock,
        sleeper: Sleeper,
        settings: PolicySettings,
        solver: AnswerSolver,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._clock = clock
        self._settings = settings
        self._courses = CourseService(gateway, store)
        self._plans = PlanService(gateway, clock)
        self._ingest = IngestService(gateway, store, clock)
        self._propose = ProposeService(store, solver, clock)
        self._reconcile = ReconcileService(gateway, store, clock)
        self._submit = SubmitAttemptService(gateway, store, clock, sleeper, settings)

    def run(
        self,
        mode: RunMode = RunMode.AUTO,
        leaf_ids: Sequence[str] | None = None,
    ) -> RunReport:
        course = self._courses.get_selected_course()
        generated_at = self._clock.now()
        actions: list[RunAction] = []
        counters = {
            "submissions": 0,
            "correct": 0,
            "wrong": 0,
            "exhausted": 0,
            "held": 0,
            "unknown": 0,
            "errors": 0,
            "skipped": 0,
            "proposed": 0,
        }

        reconcile = self._reconcile.reconcile(course)
        if reconcile.unresolved:
            counters["unknown"] = len(reconcile.unresolved)
            actions.extend(
                RunAction(
                    leaf_id="",
                    title="未决提交",
                    problem_id=item.problem_id,
                    kind="blocked",
                    attempt_id=item.attempt_id,
                    outcome=OutcomeClassification.UNKNOWN,
                    message=item.message,
                )
                for item in reconcile.unresolved
            )
            return self._build_report(
                mode,
                course,
                generated_at,
                actions,
                counters,
                exit_code=3,
                summary=(
                    f"有 {len(reconcile.unresolved)} 次提交未决，必须先人工核对或运行 sync；"
                    "本轮没有发送任何新提交。"
                ),
            )

        plan = self._plans.build(course, leaf_ids)
        assignments = eligible_assignments(plan)
        stopped = False
        limit_reached = False

        for assignment in assignments:
            if counters["submissions"] >= self._settings.max_submissions_per_run:
                limit_reached = True
                break
            try:
                bundle = self._ingest.ingest_one(course, assignment.leaf_id)
                proposals = self._propose.propose_bundle(bundle)
            except (LoginExpired, SessionUnavailable):
                raise
            except YtHwError as exc:
                counters["errors"] += 1
                actions.append(
                    RunAction(
                        leaf_id=assignment.leaf_id,
                        title=assignment.title,
                        problem_id="",
                        kind="error",
                        message=str(exc),
                    )
                )
                continue

            problems = {item.problem_id: item for item in bundle.problems}
            snapshots = {item.problem_id: item for item in bundle.snapshots}
            for proposal in proposals:
                problem = problems.get(proposal.problem_id)
                snapshot = snapshots.get(proposal.problem_id)
                if problem is None or snapshot is None:
                    counters["errors"] += 1
                    actions.append(
                        RunAction(
                            leaf_id=assignment.leaf_id,
                            title=assignment.title,
                            problem_id=proposal.problem_id,
                            kind="error",
                            proposal_id=proposal.id,
                            proposal_status=proposal.status,
                            failure_reason=proposal.failure_reason,
                            validation_issues=tuple(proposal.validation_issues),
                            message="提案对应的题目或状态缺失",
                        )
                    )
                    continue
                confirmation = self._confirmation_for(problem, proposal)
                if mode is not RunMode.AUTO:
                    decision = decide_policy(
                        problem,
                        snapshot,
                        proposal,
                        RunMode.AUTO,
                        self._settings,
                        last_chance_approved=confirmation is not None,
                    )
                    self._record_preview(
                        actions,
                        counters,
                        mode,
                        assignment.leaf_id,
                        assignment.title,
                        proposal,
                        decision,
                    )
                    continue

                decision = decide_policy(
                    problem,
                    snapshot,
                    proposal,
                    mode,
                    self._settings,
                    last_chance_approved=confirmation is not None,
                )
                if not decision.allowed:
                    self._record_denied(
                        actions,
                        counters,
                        assignment.leaf_id,
                        assignment.title,
                        proposal,
                        decision,
                    )
                    continue

                try:
                    result = self._submit.submit(course, assignment.leaf_id, proposal.id, mode=mode)
                except (LoginExpired, SessionUnavailable):
                    raise
                except YtHwError as exc:
                    counters["errors"] += 1
                    actions.append(
                        RunAction(
                            leaf_id=assignment.leaf_id,
                            title=assignment.title,
                            problem_id=proposal.problem_id,
                            kind="error",
                            proposal_id=proposal.id,
                            proposal_status=proposal.status,
                            failure_reason=proposal.failure_reason,
                            validation_issues=tuple(proposal.validation_issues),
                            message=str(exc),
                        )
                    )
                    continue
                self._record_submission(
                    actions,
                    counters,
                    assignment.leaf_id,
                    assignment.title,
                    proposal,
                    result,
                )
                if result.attempt is not None and result.attempt.http_status in {401, 403}:
                    raise LoginExpired(
                        f"提交被拒绝（HTTP {result.attempt.http_status}），登录态可能已过期；"
                        "本轮已停止，未自动重试"
                    )
                if result.sent:
                    counters["submissions"] += 1
                if result.disposition == "unknown":
                    stopped = True
                    break
                if counters["submissions"] >= self._settings.max_submissions_per_run:
                    limit_reached = True
                    break
            if stopped or limit_reached:
                break

        exit_code = 0
        if counters["unknown"] > 0:
            exit_code = 3
        elif counters["errors"] > 0:
            exit_code = 1
        elif counters["held"] > 0 or limit_reached:
            exit_code = 2

        summary = self._summary(
            mode,
            counters,
            exit_code=exit_code,
            limit_reached=limit_reached,
        )
        return self._build_report(
            mode,
            course,
            generated_at,
            actions,
            counters,
            exit_code=exit_code,
            summary=summary,
            limit_reached=limit_reached,
        )

    def _confirmation_for(self, problem: Problem, proposal: AnswerProposal) -> Confirmation | None:
        if proposal.answers is None:
            return None
        digest = answers_hash(problem.problem_id, proposal.answers)
        return self._store.find_confirmation(problem.problem_id, digest)

    @staticmethod
    def _record_preview(
        actions: list[RunAction],
        counters: dict[str, int],
        mode: RunMode,
        leaf_id: str,
        title: str,
        proposal: AnswerProposal,
        decision: PolicyDecision,
    ) -> None:
        counters["proposed"] += 1
        if decision.requires_confirmation:
            counters["held"] += 1
            kind = "held"
            message = f"若自动运行需人工确认：{decision.message}"
        elif decision.allowed:
            kind = "proposal"
            prefix = "dry-run 未发送" if mode is RunMode.DRY_RUN else "review 未发送"
            message = f"若自动运行将提交（{prefix}）"
        else:
            kind = "proposal"
            message = decision.message
            counters["skipped"] += 1
        actions.append(
            RunAction(
                leaf_id=leaf_id,
                title=title,
                problem_id=proposal.problem_id,
                kind=kind,
                proposal_id=proposal.id,
                proposal_status=proposal.status,
                failure_reason=proposal.failure_reason,
                validation_issues=tuple(proposal.validation_issues),
                answers=proposal.answers,
                confidence=proposal.confidence,
                decision=decision,
                message=message,
            )
        )

    @staticmethod
    def _record_denied(
        actions: list[RunAction],
        counters: dict[str, int],
        leaf_id: str,
        title: str,
        proposal: AnswerProposal,
        decision: PolicyDecision,
    ) -> None:
        if decision.requires_confirmation:
            counters["held"] += 1
            kind = "held"
        else:
            counters["skipped"] += 1
            kind = "skipped"
        actions.append(
            RunAction(
                leaf_id=leaf_id,
                title=title,
                problem_id=proposal.problem_id,
                kind=kind,
                proposal_id=proposal.id,
                proposal_status=proposal.status,
                failure_reason=proposal.failure_reason,
                validation_issues=tuple(proposal.validation_issues),
                answers=proposal.answers,
                confidence=proposal.confidence,
                decision=decision,
                message=decision.message,
            )
        )

    @staticmethod
    def _record_submission(
        actions: list[RunAction],
        counters: dict[str, int],
        leaf_id: str,
        title: str,
        proposal: AnswerProposal,
        result: SubmissionResult,
    ) -> None:
        classification = result.outcome.classification if result.outcome else None
        if result.disposition == "settled" and classification is not None:
            if classification is OutcomeClassification.CORRECT:
                counters["correct"] += 1
                kind = "submitted"
            elif classification is OutcomeClassification.EXHAUSTED:
                counters["exhausted"] += 1
                kind = "submitted"
            elif classification in {
                OutcomeClassification.WRONG_REMAINING,
                OutcomeClassification.PARTIAL_REMAINING,
            }:
                counters["wrong"] += 1
                kind = "submitted"
            elif classification is OutcomeClassification.NOT_APPLIED:
                counters["skipped"] += 1
                kind = "skipped"
            else:
                counters["unknown"] += 1
                kind = "blocked"
        elif result.disposition == "held":
            counters["held"] += 1
            kind = "held"
        elif result.disposition == "unknown":
            counters["unknown"] += 1
            kind = "blocked"
        else:
            counters["skipped"] += 1
            kind = "skipped"
        actions.append(
            RunAction(
                leaf_id=leaf_id,
                title=title,
                problem_id=proposal.problem_id,
                kind=kind,
                proposal_id=proposal.id,
                proposal_status=proposal.status,
                failure_reason=proposal.failure_reason,
                validation_issues=tuple(proposal.validation_issues),
                answers=proposal.answers,
                confidence=proposal.confidence,
                decision=result.decision,
                attempt_id=result.attempt.id if result.attempt else None,
                outcome=classification,
                message=result.message,
            )
        )

    @staticmethod
    def _summary(
        mode: RunMode,
        counters: dict[str, int],
        *,
        exit_code: int,
        limit_reached: bool,
    ) -> str:
        if mode is RunMode.AUTO:
            text = (
                f"auto 完成：提交 {counters['submissions']} 次，答对 {counters['correct']}，"
                f"待确认 {counters['held']}，未提交 {counters['skipped']}，"
                f"未决 {counters['unknown']}，错误 {counters['errors']}"
            )
        else:
            text = (
                f"{mode.value} 完成：生成/检查 {counters['proposed']} "
                f"项，待确认 {counters['held']}，跳过 {counters['skipped']}，未发送任何提交"
            )
        if limit_reached:
            text += "；达到本轮提交上限"
        if exit_code == 2:
            text += "；请运行 yt-hw review 查看待人工处理项"
        elif exit_code == 3:
            text += "；存在未决提交，请先运行 yt-hw sync"
        return text

    @staticmethod
    def _build_report(
        mode: RunMode,
        course: CourseSummary,
        generated_at: datetime,
        actions: list[RunAction],
        counters: dict[str, int],
        *,
        exit_code: int,
        summary: str,
        limit_reached: bool = False,
    ) -> RunReport:
        return RunReport(
            mode=mode,
            course=course,
            generated_at=generated_at,
            actions=tuple(actions),
            submissions=counters["submissions"],
            correct=counters["correct"],
            wrong=counters["wrong"],
            exhausted=counters["exhausted"],
            held=counters["held"],
            unknown=counters["unknown"],
            errors=counters["errors"],
            skipped=counters["skipped"],
            limit_reached=limit_reached,
            exit_code=exit_code,
            summary=summary,
        )
