"""Subjective proposal, human approval, guarded upload and single-submit pipeline."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from pydantic import JsonValue

from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock, Sleeper
from yt_hw.application.ports.gateway import SubmitReceipt, YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import SubmissionResult
from yt_hw.application.usecases.subjective import SubjectivePreviewService
from yt_hw.domain.errors import (
    ConfigError,
    LoginExpired,
    RateLimited,
    SessionUnavailable,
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
    ProposalStatus,
    QuestionType,
)
from yt_hw.domain.model.outcome import Outcome
from yt_hw.domain.model.problem import ExerciseBundle, Problem
from yt_hw.domain.model.proposal import (
    AnswerProposal,
    Confirmation,
    SolverInfo,
)
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.model.subjective import (
    SubjectiveAttachment,
    SubjectiveProposalData,
    UploadedAttachment,
)
from yt_hw.domain.rules.outcome import derive_subjective_outcome
from yt_hw.domain.rules.subjective import subjective_answer_hash


class SubjectiveProposeService:
    """Validate a local answer sheet, snapshot its blobs and persist a proposal."""

    def __init__(
        self,
        store: StateStore,
        preview_service: SubjectivePreviewService,
        clock: Clock,
    ) -> None:
        self._store = store
        self._preview = preview_service
        self._clock = clock

    def propose(
        self,
        answers_path: Path,
        *,
        leaf_id: str | None = None,
        solver_kind: str = "agent",
    ) -> AnswerProposal:
        selected = solver_kind.strip().lower()
        if selected not in {"agent", "manual"}:
            raise ConfigError("主观题 --solver 只能是 agent 或 manual")
        preview = self._preview.preview(
            answers_path,
            leaf_id=leaf_id,
            persist_attachments=True,
        )
        if preview.state is not ProblemStateStatus.OPEN:
            raise ConfigError(f"当前题目状态为 {preview.state.value}，不能生成待提交提案")
        if preview.remaining is not None and preview.remaining <= 0:
            raise ConfigError("当前没有剩余作答机会，不能生成待提交提案")
        subjective = SubjectiveProposalData(
            content_html=preview.content_html,
            attachments=tuple(
                SubjectiveAttachment(
                    sha256=item.sha256,
                    file_name=item.file_name,
                    media_type=item.media_type,
                    size=item.size,
                    source_path=item.source_path,
                )
                for item in preview.attachments
            ),
            answer_hash=preview.answer_hash,
            fingerprint=preview.fingerprint,
            preview_path=preview.preview_path,
        )
        proposal = AnswerProposal(
            id=str(uuid4()),
            problem_id=preview.problem_id,
            snapshot_id=preview.snapshot_id,
            status=ProposalStatus.READY,
            answers=None,
            kind="subjective",
            subjective=subjective,
            confidence=None,
            explanation=preview.explanation,
            failure_reason=None,
            validation_issues=[],
            solver=SolverInfo(kind=selected, name=f"subjective-{selected}"),
            evidence_refs=[],
            created_at=self._clock.now(),
        )
        self._store.save_proposal(proposal)
        return proposal


class SubjectiveReviewService:
    """Record a human approval bound to the exact subjective answer hash."""

    def __init__(
        self,
        store: StateStore,
        blob_store: BlobStore,
        clock: Clock,
    ) -> None:
        self._store = store
        self._blobs = blob_store
        self._clock = clock

    def approve(self, proposal_id: str) -> Confirmation:
        proposal = self._require_proposal(proposal_id)
        data = self._require_data(proposal)
        problem, snapshot = self._require_current(proposal.problem_id)
        if problem.fingerprint != data.fingerprint:
            raise ConfigError("题目指纹已变化；请重新运行 subjective propose")
        _verify_answer_hash(problem.problem_id, data)
        self._verify_attachments(data.attachments)
        if data.preview_path is None or not Path(data.preview_path).is_file():
            raise ConfigError("预览文件不存在；请重新运行 subjective propose 生成预览")
        state = snapshot.derive_subjective_status()
        if state is not ProblemStateStatus.OPEN:
            raise ConfigError(f"当前题目状态为 {state.value}，不能确认")
        if snapshot.remaining is not None and snapshot.remaining <= 0:
            raise ConfigError("当前没有剩余作答机会，不能确认")
        existing = self._store.find_confirmation(problem.problem_id, data.answer_hash)
        if existing is not None:
            return existing
        confirmation = Confirmation(
            id=str(uuid4()),
            problem_id=problem.problem_id,
            proposal_id=proposal.id,
            answers_hash=data.answer_hash,
            created_at=self._clock.now(),
        )
        self._store.save_confirmation(confirmation)
        return confirmation

    def _require_proposal(self, proposal_id: str) -> AnswerProposal:
        proposal = self._store.get_proposal(proposal_id)
        if proposal is None:
            raise ConfigError(f"找不到提案 {proposal_id}")
        if proposal.kind != "subjective":
            raise ConfigError("该提案不是主观题提案")
        if proposal.status is not ProposalStatus.READY:
            raise ConfigError("只有 ready 状态的主观题提案可以确认")
        if proposal.validation_issues:
            raise ConfigError("该提案有校验问题，不能确认")
        return proposal

    @staticmethod
    def _require_data(proposal: AnswerProposal) -> SubjectiveProposalData:
        if proposal.subjective is None:
            raise ConfigError("主观题提案缺少答案数据")
        return proposal.subjective

    def _require_current(self, problem_id: str) -> tuple[Problem, ProblemSnapshot]:
        problem = self._store.get_problem(problem_id)
        snapshot = self._store.latest_snapshot(problem_id)
        if problem is None or snapshot is None:
            raise ConfigError("本机缺少该题的题目或状态快照，请先运行 subjective questions")
        if problem.type is not QuestionType.SUBJECTIVE:
            raise ConfigError("该题不是主观题")
        return problem, snapshot

    def _verify_attachments(self, attachments: tuple[SubjectiveAttachment, ...]) -> None:
        for item in attachments:
            try:
                data = self._blobs.get(item.sha256)
            except KeyError as exc:
                raise ConfigError(f"缺少附件 blob {item.sha256[:12]}…") from exc
            if len(data) != item.size:
                raise ConfigError(f"附件 blob 大小不一致: {item.file_name}")


class SubjectiveSubmitService:
    """Upload approved attachments, pre-write intent, POST once and reconcile by GET."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        blob_store: BlobStore,
        clock: Clock,
        sleeper: Sleeper,
        *,
        state_poll_attempts: int = 3,
        state_poll_delay_s: float = 1.0,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._blobs = blob_store
        self._clock = clock
        self._sleeper = sleeper
        self._state_poll_attempts = state_poll_attempts
        self._state_poll_delay_s = state_poll_delay_s

    def submit(
        self,
        course: CourseSummary,
        leaf_id: str,
        proposal_id: str,
    ) -> SubmissionResult:
        proposal = self._require_proposal(proposal_id)
        data = proposal.subjective
        if data is None:
            raise ConfigError("主观题提案缺少答案数据")
        if self._store.list_unsettled_attempts():
            return SubmissionResult(
                disposition="unknown",
                message="存在未复核的提交记录；请先运行 yt-hw sync，本轮不发送新的提交",
            )
        local_problem = self._store.get_problem(proposal.problem_id)
        local_snapshot = self._store.latest_snapshot(proposal.problem_id)
        if local_problem is None or local_snapshot is None:
            raise ConfigError("本机缺少该题的题目或状态快照，请先运行 subjective questions")
        if local_problem.type is not QuestionType.SUBJECTIVE:
            raise ConfigError("该题不是主观题")
        if local_problem.fingerprint != data.fingerprint:
            return SubmissionResult(disposition="denied", message="题目指纹已变化，请重新 propose")
        if local_snapshot.derive_subjective_status() is not ProblemStateStatus.OPEN:
            return SubmissionResult(
                disposition="denied",
                message=f"本地状态为 {local_snapshot.derive_subjective_status().value}，不能提交",
            )
        _verify_answer_hash(local_problem.problem_id, data)
        confirmation = self._store.find_confirmation(local_problem.problem_id, data.answer_hash)
        if confirmation is None:
            return SubmissionResult(
                disposition="held",
                message="缺少用户确认；请先预览并运行 yt-hw subjective approve <提案 ID>",
            )
        self._verify_blobs(data.attachments)
        uploaded: tuple[UploadedAttachment, ...] = ()
        if data.attachments:
            try:
                uploaded = self._gateway.upload_subjective_attachments(
                    course,
                    local_problem.ref.exercise_id,
                    local_problem.problem_id,
                    data.attachments,
                )
            except (LoginExpired, SessionUnavailable):
                raise
            except RateLimited as exc:
                return SubmissionResult(
                    disposition="held",
                    message=f"附件上传凭据被限流，尚未提交；稍后可重试: {exc}",
                )
            except YtHwError as exc:
                return SubmissionResult(
                    disposition="held",
                    message=f"附件上传失败，尚未提交: {exc}",
                )
            if len(uploaded) != len(data.attachments):
                return SubmissionResult(
                    disposition="held",
                    message="附件上传结果数量不匹配，尚未提交",
                )

        try:
            fresh = self._gateway.fetch_exercise(course, leaf_id)
            self._store.save_exercise_bundle(fresh)
        except (LoginExpired, SessionUnavailable):
            raise
        except YtHwError as exc:
            return SubmissionResult(
                disposition="held",
                message=f"读取最新状态失败，尚未提交: {exc}",
                sent=False,
            )
        problem = _problem_for(fresh, proposal.problem_id)
        snapshot = _snapshot_for(fresh, proposal.problem_id)
        if problem is None or snapshot is None:
            return SubmissionResult(
                disposition="denied",
                message="最新题目列表中没有该提案对应的问题",
            )
        if problem.type is not QuestionType.SUBJECTIVE:
            return SubmissionResult(disposition="denied", message="最新题目不再是主观题")
        if problem.fingerprint != data.fingerprint:
            return SubmissionResult(disposition="denied", message="题目已变化，请重新 propose")
        state = snapshot.derive_subjective_status()
        if state is not ProblemStateStatus.OPEN:
            return SubmissionResult(
                disposition="denied",
                message=f"当前题目状态为 {state.value}，不能提交",
            )
        if snapshot.remaining is not None and snapshot.remaining <= 0:
            return SubmissionResult(disposition="denied", message="当前没有剩余作答机会")
        _verify_answer_hash(problem.problem_id, data)
        if self._store.find_confirmation(problem.problem_id, data.answer_hash) is None:
            return SubmissionResult(
                disposition="held",
                message="确认已失效；请重新预览并运行 yt-hw subjective approve",
            )

        payload = _attempt_payload(problem, data.content_html, uploaded)
        payload_hash = _payload_hash(payload)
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
        self._store.create_attempt(attempt)
        try:
            receipt = self._gateway.submit_subjective(
                course,
                problem,
                data.content_html,
                uploaded,
            )
        except SubmissionNotSent as exc:
            return self._finish_not_applied(attempt, snapshot, f"请求未发出：{exc}")
        except RateLimited as exc:
            now = self._clock.now()
            attempt = attempt.with_changes(
                status=AttemptStatus.RESPONDED,
                responded_at=now,
                http_status=exc.http_status,
                response_blob_sha=exc.response_hash,
                error=f"rate limited: {exc.retry_after_s:.1f}s",
            )
            self._store.update_attempt(attempt)
            outcome = derive_subjective_outcome(
                attempt.id,
                snapshot,
                snapshot,
                accepted=False,
                created_at=now,
            )
            self._store.save_outcome(outcome)
            return SubmissionResult(
                disposition="settled",
                attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
                outcome=outcome,
                message="平台返回 429；未自动重试，本轮视为未接受",
                sent=True,
            )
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
            return self._try_reconcile_after_uncertain(course, leaf_id, attempt, snapshot)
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
            polled_outcome = self._poll_outcome(course, leaf_id, attempt, snapshot, receipt)
            if polled_outcome is None:
                return self._mark_unknown(
                    attempt,
                    "POST 已响应，但后续 GET 尚未证明结果；已保留未决状态",
                )
            if polled_outcome.classification is OutcomeClassification.UNKNOWN:
                return self._mark_unknown(
                    attempt,
                    "服务端状态与提交前相比没有可判定的变化，已保留未决状态",
                )
            self._store.save_outcome(polled_outcome)
            return SubmissionResult(
                disposition="settled",
                attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
                outcome=polled_outcome,
                message=_outcome_message(polled_outcome),
                sent=True,
            )

    def _require_proposal(self, proposal_id: str) -> AnswerProposal:
        proposal = self._store.get_proposal(proposal_id)
        if proposal is None:
            raise ConfigError(f"找不到提案 {proposal_id}")
        if proposal.kind != "subjective":
            raise ConfigError("该提案不是主观题提案")
        if proposal.status is not ProposalStatus.READY:
            raise ConfigError("只有 ready 状态的主观题提案可以提交")
        if proposal.validation_issues:
            raise ConfigError("该提案有校验问题，不能提交")
        return proposal

    def _verify_blobs(self, attachments: tuple[SubjectiveAttachment, ...]) -> None:
        for item in attachments:
            try:
                data = self._blobs.get(item.sha256)
            except KeyError as exc:
                raise ConfigError(f"缺少附件 blob {item.sha256[:12]}…") from exc
            if len(data) != item.size:
                raise ConfigError(f"附件 blob 大小不一致: {item.file_name}")

    def _finish_not_applied(
        self,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
        message: str,
    ) -> SubmissionResult:
        now = self._clock.now()
        attempt = attempt.with_changes(
            status=AttemptStatus.RESPONDED,
            responded_at=now,
            error=message,
        )
        self._store.update_attempt(attempt)
        outcome = derive_subjective_outcome(
            attempt.id,
            before,
            before,
            accepted=False,
            created_at=now,
        )
        self._store.save_outcome(outcome)
        return SubmissionResult(
            disposition="settled",
            attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
            outcome=outcome,
            message=message,
        )

    def _poll_outcome(
        self,
        course: CourseSummary,
        leaf_id: str,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
        receipt: SubmitReceipt,
    ) -> Outcome | None:
        accepted = receipt.accepted
        for poll_index in range(self._state_poll_attempts):
            if poll_index > 0:
                self._sleeper.sleep(self._state_poll_delay_s)
            try:
                state_bundle = self._gateway.fetch_states(course, leaf_id)
                self._store.save_state_bundle(state_bundle)
            except (LoginExpired, SessionUnavailable):
                raise
            except YtHwError:
                return None
            after = _snapshot_for_bundle(state_bundle.snapshots, attempt.problem_id)
            if after is None:
                return None
            outcome = derive_subjective_outcome(
                attempt.id,
                before,
                after,
                accepted=accepted,
                created_at=self._clock.now(),
            )
            if outcome.classification is not OutcomeClassification.UNKNOWN:
                return outcome
            if not accepted:
                return outcome
        return None

    def _try_reconcile_after_uncertain(
        self,
        course: CourseSummary,
        leaf_id: str,
        attempt: AttemptRecord,
        before: ProblemSnapshot,
    ) -> SubmissionResult:
        try:
            state_bundle = self._gateway.fetch_states(course, leaf_id)
            self._store.save_state_bundle(state_bundle)
        except (LoginExpired, SessionUnavailable):
            raise
        except YtHwError as exc:
            return SubmissionResult(
                disposition="unknown",
                attempt=attempt,
                message=f"提交响应不确定，随后复核读取也失败: {exc}",
                sent=True,
            )
        after = _snapshot_for_bundle(state_bundle.snapshots, attempt.problem_id)
        if after is None:
            return SubmissionResult(
                disposition="unknown",
                attempt=attempt,
                message="提交已发出且结果不确定；复核响应没有该题",
                sent=True,
            )
        outcome = derive_subjective_outcome(
            attempt.id,
            before,
            after,
            accepted=None,
            created_at=self._clock.now(),
        )
        if outcome.classification is OutcomeClassification.UNKNOWN:
            return SubmissionResult(
                disposition="unknown",
                attempt=attempt,
                message="提交结果不确定；已保留 UNKNOWN，先运行 yt-hw sync 复核，绝不自动重发",
                sent=True,
            )
        self._store.save_outcome(outcome)
        return SubmissionResult(
            disposition="settled",
            attempt=attempt.with_changes(status=AttemptStatus.SETTLED),
            outcome=outcome,
            message=_outcome_message(outcome) + "（由紧接其后的 GET 复核确认）",
            sent=True,
        )

    def _mark_unknown(self, attempt: AttemptRecord, message: str) -> SubmissionResult:
        updated = attempt.with_changes(status=AttemptStatus.UNKNOWN, error=message)
        self._store.update_attempt(updated)
        return SubmissionResult(
            disposition="unknown",
            attempt=updated,
            message=message,
            sent=True,
        )


def _problem_for(bundle: ExerciseBundle, problem_id: str) -> Problem | None:
    return next((item for item in bundle.problems if item.problem_id == problem_id), None)


def _snapshot_for(bundle: ExerciseBundle, problem_id: str) -> ProblemSnapshot | None:
    return _snapshot_for_bundle(bundle.snapshots, problem_id)


def _snapshot_for_bundle(
    snapshots: tuple[ProblemSnapshot, ...],
    problem_id: str,
) -> ProblemSnapshot | None:
    return next((item for item in snapshots if item.problem_id == problem_id), None)


def _attempt_payload(
    problem: Problem,
    content_html: str,
    uploaded: tuple[UploadedAttachment, ...],
) -> dict[str, JsonValue]:
    filelist: list[JsonValue] = [
        {
            "fileName": item.file_name,
            "fileUrl": item.file_url,
            "fileType": item.file_type,
            "fileSize": item.file_size,
            "_fileSize": item.size_bytes,
        }
        for item in uploaded
    ]
    return {
        "kind": "subjective",
        "problem_id": problem.problem_id,
        "content_html": content_html,
        "attachments": filelist,
    }


def _payload_hash(payload: dict[str, JsonValue]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _verify_answer_hash(problem_id: str, data: SubjectiveProposalData) -> None:
    expected = subjective_answer_hash(
        problem_id,
        data.content_html,
        tuple(item.sha256 for item in data.attachments),
    )
    if expected != data.answer_hash:
        raise ConfigError("主观题提案哈希不一致，拒绝提交")


def _outcome_message(outcome: Outcome) -> str:
    mapping = {
        OutcomeClassification.SUBMITTED: "已提交，等待批改",
        OutcomeClassification.GRADED: "已批改",
        OutcomeClassification.NOT_APPLIED: "平台未接受请求，次数未变化",
        OutcomeClassification.UNKNOWN: "结果未知",
    }
    return mapping.get(outcome.classification, outcome.classification.value)
