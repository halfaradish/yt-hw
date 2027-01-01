from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from tests.factories import make_problem
from tests.fakes import COURSE_A, FakeClock, FakeGateway, FakeSleeper
from typer.testing import CliRunner

from yt_hw.adapters.storage import FileBlobStore, SqliteStateStore
from yt_hw.adapters.yuketang.payload import build_problem_apply_subjective_payload
from yt_hw.adapters.yuketang.upload import (
    OssUploader,
    decrypt_upload_token,
    make_object_name,
)
from yt_hw.application.ports.gateway import SubmitReceipt
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.propose import build_review_item
from yt_hw.application.usecases.reconcile import ReconcileService
from yt_hw.application.usecases.review import ReviewService
from yt_hw.application.usecases.subjective import (
    SubjectivePreviewService,
    SubjectiveQuestionsService,
)
from yt_hw.application.usecases.subjective_workflow import (
    SubjectiveProposeService,
    SubjectiveReviewService,
    SubjectiveSubmitService,
)
from yt_hw.domain.errors import ConfigError, GatewayError, SubmissionUncertain
from yt_hw.domain.model.enums import (
    AttemptStatus,
    OutcomeClassification,
    ProblemStateStatus,
    QuestionType,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import AnswerProposal, PolicySettings
from yt_hw.domain.model.snapshot import ProblemSnapshot, SubjectiveAnswerSnapshot
from yt_hw.domain.model.subjective import UploadedAttachment
from yt_hw.domain.rules.outcome import classify_subjective_outcome
from yt_hw.domain.rules.subjective import format_upload_size, subjective_answer_hash
from yt_hw.interfaces.cli import main as cli_main

runner = CliRunner()


def _subjective_problem(*, problem_id: str = "p-2101") -> Problem:
    return make_problem(
        QuestionType.SUBJECTIVE,
        problem_id=problem_id,
        leaf_id="leaf-subj",
        exercise_id="ex-subj",
        stem="请提交正文或附件。",
        score=10.0,
        allow_results=("text", "file"),
    )


def _setup(
    tmp_path: Path,
    problem: Problem,
) -> tuple[
    SqliteStateStore,
    FileBlobStore,
    FakeGateway,
    FakeClock,
    SubjectivePreviewService,
    SubjectiveQuestionsService,
]:
    store = SqliteStateStore(tmp_path / "state.db")
    blobs = FileBlobStore(tmp_path / "blobs")
    gateway = FakeGateway(store)
    gateway.add_assignment(problem.ref.leaf_id, [problem], title="合成主观题作业")
    gateway.set_state(problem.problem_id, count=1, my_count=0)
    CourseService(gateway, store).select_course("900001")
    clock = FakeClock()
    preview = SubjectivePreviewService(store, blobs, clock, tmp_path / "previews")
    questions = SubjectiveQuestionsService(gateway, store, blobs, clock)
    questions.pending(COURSE_A)
    return store, blobs, gateway, clock, preview, questions


def _write_sheet(
    tmp_path: Path,
    problem: Problem,
    **overrides: object,
) -> Path:
    payload: dict[str, object] = {
        "problem_id": problem.problem_id,
        "fingerprint": problem.fingerprint,
    }
    payload.update(overrides)
    path = tmp_path / "subjective-answers.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _propose(
    tmp_path: Path,
    problem: Problem,
    *,
    content_text: str | None = "正文答案",
    attachment: bytes | None = None,
) -> tuple[
    SqliteStateStore,
    FileBlobStore,
    FakeGateway,
    FakeClock,
    AnswerProposal,
]:
    store, blobs, gateway, clock, preview, _questions = _setup(tmp_path, problem)
    overrides: dict[str, object] = {}
    if content_text is not None:
        overrides["content_text"] = content_text
    if attachment is not None:
        path = tmp_path / "answer.pdf"
        path.write_bytes(attachment)
        overrides["attachments"] = [{"path": "answer.pdf"}]
    sheet = _write_sheet(tmp_path, problem, **overrides)
    proposal = SubjectiveProposeService(store, preview, clock).propose(sheet)
    return store, blobs, gateway, clock, proposal


def test_propose_snapshots_blob_and_keeps_upload_and_submit_local(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, _clock, proposal = _propose(
        tmp_path,
        problem,
        content_text="正文及答案",
        attachment=b"%PDF-1.4 original",
    )
    try:
        data = proposal.subjective
        assert proposal.kind == "subjective"
        assert proposal.answers is None
        assert data is not None
        assert data.fingerprint == problem.fingerprint
        assert data.answer_hash == subjective_answer_hash(
            problem.problem_id,
            data.content_html,
            tuple(item.sha256 for item in data.attachments),
        )
        assert len(data.attachments) == 1
        attachment = data.attachments[0]
        assert blobs.get(attachment.sha256) == b"%PDF-1.4 original"
        assert Path(data.preview_path or "").is_file()
        assert store.get_proposal(proposal.id) == proposal
        assert store.list_unsettled_attempts() == []
        assert gateway.upload_calls == []
        assert gateway.subjective_submit_calls == []

        (tmp_path / "answer.pdf").write_bytes(b"changed after proposal")
        assert blobs.get(attachment.sha256) == b"%PDF-1.4 original"
        assert (
            subjective_answer_hash(
                problem.problem_id,
                data.content_html,
                (attachment.sha256,),
            )
            == data.answer_hash
        )
    finally:
        store.close()


def test_propose_rejects_stale_or_invalid_solver(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, _blobs, _gateway, _clock, preview, _questions = _setup(tmp_path, problem)
    try:
        service = SubjectiveProposeService(store, preview, FakeClock())
        sheet = _write_sheet(tmp_path, problem, content_text="正文")
        with pytest.raises(ConfigError, match="agent 或 manual"):
            service.propose(sheet, solver_kind="robot")
        assert store.list_proposals(limit=30) == []
    finally:
        store.close()


def test_approve_requires_current_open_question_and_binds_exact_hash(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, _gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        data = proposal.subjective
        assert data is not None
        review_service = ReviewService(store, clock)
        with pytest.raises(ConfigError, match="subjective approve"):
            review_service.approve(proposal.id, PolicySettings())
        assert store.find_confirmation(problem.problem_id, data.answer_hash) is None

        confirmation = SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        assert confirmation.problem_id == problem.problem_id
        assert confirmation.proposal_id == proposal.id
        assert confirmation.answers_hash == data.answer_hash
        assert store.find_confirmation(problem.problem_id, data.answer_hash) == confirmation
        item = build_review_item(store, proposal, PolicySettings())
        assert item.approved is True
        assert item.decision is None
    finally:
        store.close()


def test_submit_without_confirmation_is_held_and_posts_nothing(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, _blobs, gateway, _clock, proposal = _propose(tmp_path, problem)
    try:
        service = SubjectiveSubmitService(
            gateway,
            store,
            FileBlobStore(tmp_path / "blobs"),
            FakeClock(),
            FakeSleeper(),
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "held"
        assert result.sent is False
        assert gateway.subjective_submit_calls == []
        assert gateway.upload_calls == []
        assert store.list_unsettled_attempts() == []
    finally:
        store.close()


def test_text_only_submit_posts_once_reconciles_and_blocks_resubmit(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.on_subjective_submit = gateway.default_subjective_accept_handler()
        service = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
            state_poll_attempts=2,
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        data = proposal.subjective
        assert data is not None

        assert result.disposition == "settled", result.message
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.SUBMITTED
        assert result.sent is True
        assert len(gateway.subjective_submit_calls) == 1
        assert gateway.saw_prepared_before_submit is True
        assert gateway.upload_calls == []
        call = cast(dict[str, Any], gateway.subjective_submit_calls[0])
        assert call["content_html"] == data.content_html
        attempts = store.list_outcome_rows(limit=10)
        assert len(attempts) == 1
        assert attempts[0].outcome.classification is OutcomeClassification.SUBMITTED
        attempt = attempts[0].attempt
        assert attempt.payload_json["kind"] == "subjective"
        assert attempt.payload_json["attachments"] == []
        snapshot = store.latest_snapshot(problem.problem_id)
        assert snapshot is not None
        assert snapshot.derive_subjective_status() is ProblemStateStatus.SUBMITTED

        again = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert again.disposition == "denied"
        assert len(gateway.subjective_submit_calls) == 1
    finally:
        store.close()


def test_attachment_submit_uploads_filelist_and_records_it_before_post(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(
        tmp_path,
        problem,
        content_text=None,
        attachment=b"%PDF-1.4 attachment body",
    )
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.on_subjective_submit = gateway.default_subjective_accept_handler()
        service = SubjectiveSubmitService(gateway, store, blobs, clock, FakeSleeper())
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)

        assert result.disposition == "settled", result.message
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.SUBMITTED
        assert len(gateway.upload_calls) == 1
        assert len(gateway.subjective_submit_calls) == 1
        call = cast(dict[str, Any], gateway.subjective_submit_calls[0])
        uploaded = cast(list[UploadedAttachment], call["attachments"])
        assert len(uploaded) == 1
        assert uploaded[0].file_name == "answer.pdf"
        assert uploaded[0].file_type == "pdf"
        assert uploaded[0].size_bytes == len(b"%PDF-1.4 attachment body")
        assert uploaded[0].file_url.startswith("https://cdn.example.invalid/")

        rows = store.list_outcome_rows(limit=10)
        assert len(rows) == 1
        payload = rows[0].attempt.payload_json
        assert payload["kind"] == "subjective"
        assert payload["content_html"] == ""
        files = payload["attachments"]
        assert isinstance(files, list)
        first_file = files[0]
        assert isinstance(first_file, dict)
        item = cast(dict[str, object], first_file)
        assert item["fileName"] == "answer.pdf"
        assert item["fileType"] == "pdf"
        assert item["_fileSize"] == len(b"%PDF-1.4 attachment body")
        assert item["fileSize"] == uploaded[0].file_size
        assert item["fileUrl"] == uploaded[0].file_url
    finally:
        store.close()


def test_uncertain_post_stays_unknown_and_reconcile_can_resolve_it(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)

        def uncertain(*_args: object) -> SubmitReceipt:
            raise SubmissionUncertain("timeout after send")

        gateway.on_subjective_submit = uncertain
        service = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
            state_poll_attempts=1,
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "unknown"
        assert result.outcome is None
        assert len(gateway.subjective_submit_calls) == 1
        unsettled = store.list_unsettled_attempts()
        assert len(unsettled) == 1
        assert unsettled[0].status is AttemptStatus.UNKNOWN

        again = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert again.disposition == "unknown"
        assert len(gateway.subjective_submit_calls) == 1

        gateway.mark_subjective_submitted(problem.problem_id, "", ())
        report = ReconcileService(gateway, store, clock).reconcile(COURSE_A)
        assert report.unresolved == ()
        assert len(report.resolved) == 1
        assert report.resolved[0].classification is OutcomeClassification.SUBMITTED
        assert store.list_unsettled_attempts() == []
    finally:
        store.close()


def test_manual_release_of_uncertain_5xx_requires_explicit_call_and_unblocks(
    tmp_path: Path,
) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)

        def uncertain(*_args: object) -> SubmitReceipt:
            raise SubmissionUncertain(
                "提交收到 HTTP 500，结果不确定",
                http_status=500,
                response_hash="e" * 64,
            )

        gateway.on_subjective_submit = uncertain
        service = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
            state_poll_attempts=1,
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "unknown"
        attempt = result.attempt
        assert attempt is not None
        assert attempt.http_status == 500

        reconcile = ReconcileService(gateway, store, clock)
        still = reconcile.reconcile(COURSE_A)
        assert len(still.unresolved) == 1
        assert still.unresolved[0].attempt_id == attempt.id

        released = reconcile.release_subjective_not_applied(COURSE_A, attempt.id)
        assert released.resolution == "resolved"
        assert released.classification is OutcomeClassification.NOT_APPLIED
        assert store.list_unsettled_attempts() == []
        rows = store.list_outcome_rows(limit=10)
        assert len(rows) == 1
        assert rows[0].outcome.classification is OutcomeClassification.NOT_APPLIED
        assert "人工核对" in rows[0].outcome.note
        assert len(gateway.subjective_submit_calls) == 1

        gateway.on_subjective_submit = gateway.default_subjective_accept_handler()
        retried = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert retried.disposition == "settled"
        assert retried.outcome is not None
        assert retried.outcome.classification is OutcomeClassification.SUBMITTED
        assert len(gateway.subjective_submit_calls) == 2
    finally:
        store.close()


def test_manual_release_uses_server_submitted_evidence_instead_of_manual_not_applied(
    tmp_path: Path,
) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)

        def uncertain(*_args: object) -> SubmitReceipt:
            raise SubmissionUncertain("timeout after send", http_status=500, response_hash="f" * 64)

        gateway.on_subjective_submit = uncertain
        result = SubjectiveSubmitService(
            gateway, store, blobs, clock, FakeSleeper(), state_poll_attempts=1
        ).submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.attempt is not None

        gateway.mark_subjective_submitted(problem.problem_id, "正文答案", ())
        item = ReconcileService(gateway, store, clock).release_subjective_not_applied(
            COURSE_A, result.attempt.id
        )
        assert item.resolution == "resolved"
        assert item.classification is OutcomeClassification.SUBMITTED
        rows = store.list_outcome_rows(limit=10)
        assert len(rows) == 1
        assert rows[0].outcome.classification is OutcomeClassification.SUBMITTED
        assert rows[0].outcome.note == ""
    finally:
        store.close()


def test_manual_release_refuses_unknown_created_by_accepted_2xx(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.on_subjective_submit = lambda *_args: SubmitReceipt(
            http_status=200,
            accepted=True,
            response_blob_sha=None,
        )
        result = SubjectiveSubmitService(
            gateway, store, blobs, clock, FakeSleeper(), state_poll_attempts=2
        ).submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "unknown"
        assert result.attempt is not None
        with pytest.raises(ConfigError, match="2xx"):
            ReconcileService(gateway, store, clock).release_subjective_not_applied(
                COURSE_A, result.attempt.id
            )
        assert len(store.list_unsettled_attempts()) == 1
        assert store.list_outcome_rows(limit=10) == []
    finally:
        store.close()


def test_upload_failure_is_held_without_attempt_or_post(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(
        tmp_path,
        problem,
        content_text=None,
        attachment=b"%PDF-1.4 upload failure",
    )
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)

        def fail_upload(*_args: object) -> tuple[UploadedAttachment, ...]:
            raise GatewayError("synthetic upload failure")

        gateway.on_upload = fail_upload
        result = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
        ).submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "held"
        assert result.sent is False
        assert len(gateway.upload_calls) == 1
        assert gateway.subjective_submit_calls == []
        assert store.list_unsettled_attempts() == []
        assert store.list_outcome_rows(limit=10) == []
    finally:
        store.close()


def test_state_changed_after_approval_blocks_before_post(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.set_state(problem.problem_id, my_count=1, submit_time="2026-12-25 12:00:00")
        result = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
        ).submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "denied"
        assert result.sent is False
        assert gateway.subjective_submit_calls == []
        assert store.list_unsettled_attempts() == []
    finally:
        store.close()


def test_definite_4xx_is_recorded_not_applied_and_never_retried(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.on_subjective_submit = lambda *_args: SubmitReceipt(
            http_status=400,
            accepted=False,
            response_blob_sha=None,
        )
        service = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
            state_poll_attempts=1,
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.NOT_APPLIED
        assert len(gateway.subjective_submit_calls) == 1
        assert store.list_unsettled_attempts() == []
    finally:
        store.close()


def test_accepted_2xx_without_get_evidence_stays_unknown_across_sync(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, proposal = _propose(tmp_path, problem)
    try:
        SubjectiveReviewService(store, blobs, clock).approve(proposal.id)
        gateway.on_subjective_submit = lambda *_args: SubmitReceipt(
            http_status=200,
            accepted=True,
            response_blob_sha=None,
        )
        service = SubjectiveSubmitService(
            gateway,
            store,
            blobs,
            clock,
            FakeSleeper(),
            state_poll_attempts=2,
        )
        result = service.submit(COURSE_A, problem.ref.leaf_id, proposal.id)
        assert result.disposition == "unknown"
        assert len(gateway.subjective_submit_calls) == 1
        unresolved = ReconcileService(gateway, store, clock).reconcile(COURSE_A)
        assert unresolved.resolved == ()
        assert len(unresolved.unresolved) == 1
        assert unresolved.unresolved[0].classification is OutcomeClassification.UNKNOWN
        assert len(gateway.subjective_submit_calls) == 1

        gateway.mark_subjective_submitted(problem.problem_id, "<p>已提交</p>", ())
        resolved = ReconcileService(gateway, store, clock).reconcile(COURSE_A)
        assert resolved.unresolved == ()
        assert resolved.resolved[0].classification is OutcomeClassification.SUBMITTED
    finally:
        store.close()


def test_subjective_graded_snapshot_and_outcome() -> None:
    before = _make_subjective_snapshot(my_count=0)
    after = _make_subjective_snapshot(
        my_count=1,
        status=4,
        my_score=9.5,
        is_right=False,
        submitted=True,
    )
    assert after.derive_subjective_status() is ProblemStateStatus.GRADED
    assert before.derive_subjective_status() is ProblemStateStatus.OPEN
    assert classify_subjective_outcome(before, after, accepted=True) is OutcomeClassification.GRADED
    assert after.is_right is False


def _make_subjective_snapshot(
    *,
    my_count: int = 0,
    status: int | None = None,
    my_score: float | None = None,
    is_right: bool | None = None,
    submitted: bool = False,
) -> ProblemSnapshot:
    from tests.factories import make_snapshot

    return make_snapshot(
        "p-2101",
        count=1,
        my_count=my_count,
        is_right=is_right,
        my_score=my_score,
        status=status,
        submit_time="2026-12-25 12:00:00" if submitted else None,
        subjective_answer=SubjectiveAnswerSnapshot(content="<p>ok</p>") if submitted else None,
    )


def test_subjective_payload_shape_contains_filelist() -> None:
    problem = make_problem(
        QuestionType.SUBJECTIVE,
        problem_id="2001",
        leaf_id="leaf-subj",
        exercise_id="ex-subj",
    )
    uploaded = UploadedAttachment(
        file_name="answer.pdf",
        file_url="https://cdn.example.invalid/exercise_attachment/0/answer.pdf",
        file_type="pdf",
        file_size="20B",
        size_bytes=20,
    )
    payload = build_problem_apply_subjective_payload(
        "900001",
        problem,
        "<p>正文</p>",
        (uploaded,),
    )
    assert payload["classroom_id"] == 900001
    assert payload["problem_id"] == 2001
    assert set(payload) == {"classroom_id", "problem_id", "answer"}
    answer = payload["answer"]
    assert isinstance(answer, dict)
    assert answer["content"] == "<p>正文</p>"
    assert answer["time"] == "0"
    assert answer["oSubject"] == {
        "attachments": {
            "filelist": [
                {
                    "fileName": "answer.pdf",
                    "fileUrl": "https://cdn.example.invalid/exercise_attachment/0/answer.pdf",
                    "fileType": "pdf",
                    "fileSize": "20B",
                    "_fileSize": 20,
                }
            ]
        },
        "isuploading": False,
    }


def test_subjective_payload_with_only_attachment_still_uses_answer_object() -> None:
    problem = make_problem(
        QuestionType.SUBJECTIVE,
        problem_id="2001",
        leaf_id="leaf-subj",
        exercise_id="ex-subj",
    )
    uploaded = UploadedAttachment(
        file_name="第8次作业.pdf",
        file_url="https://cdn.example.invalid/exercise_attachment/0/answer.pdf",
        file_type="pdf",
        file_size="350.75KB",
        size_bytes=359166,
    )
    payload = build_problem_apply_subjective_payload("900001", problem, "", (uploaded,))
    assert set(payload) == {"classroom_id", "problem_id", "answer"}
    answer = cast(dict[str, Any], payload["answer"])
    assert answer["content"] == ""
    assert answer["time"] == "0"
    assert answer["oSubject"]["attachments"]["filelist"][0]["fileName"] == "第8次作业.pdf"


def _key_material() -> bytes:
    seed = "xuetangX2014"
    pad = 43 - len(seed)
    key_text = seed + "RainClassroom"[pad % len("RainClassroom")] * pad
    return base64.b64decode(key_text + "=")


def _encrypt_token(payload: dict[str, object]) -> str:
    inner = base64.b64encode(json.dumps(payload).encode("utf-8"))
    pad = 16 - (len(inner) % 16)
    padded = inner + bytes([pad]) * pad
    material = _key_material()
    encryptor = Cipher(
        algorithms.AES(material[:32]),
        modes.CBC(material[:16]),
    ).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext).decode("ascii")


def test_decrypt_upload_token_and_oss_put_signature() -> None:
    token = _encrypt_token(
        {
            "credentials": {
                "AccessKeyId": "AKID",
                "AccessKeySecret": "SECRET",
                "SecurityToken": "STS",
                "BucketName": "bucket-test",
                "UploadDir": "exercise_attachment/0/day/1/2/3",
                "Expiration": "2099-01-01T00:00:00Z",
            },
            "cdn_host": "https://cdn.example.invalid",
        }
    )
    credentials = decrypt_upload_token(token)
    assert credentials.bucket_name == "bucket-test"
    assert credentials.upload_dir == "exercise_attachment/0/day/1/2/3"
    assert credentials.expiration is not None
    assert "SECRET" not in repr(credentials)
    assert "STS" not in repr(credentials)

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200)

    uploader = OssUploader(transport=httpx.MockTransport(handler), retries=0)
    url = uploader.upload(
        credentials,
        "exercise_attachment/0/day/1/2/3/test.pdf",
        b"%PDF-1.4 test",
        "application/pdf",
    )
    assert url == "https://cdn.example.invalid/exercise_attachment/0/day/1/2/3/test.pdf"
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "PUT"
    assert str(request.url) == (
        "https://bucket-test.oss-cn-beijing.aliyuncs.com/exercise_attachment/0/day/1/2/3/test.pdf"
    )
    assert request.headers["x-oss-security-token"] == "STS"
    assert request.headers["authorization"].startswith("OSS AKID:")
    assert "cookie" not in request.headers
    assert request.content == b"%PDF-1.4 test"


def test_make_object_name_is_unique_and_keeps_safe_suffix() -> None:
    first = make_object_name("exercise_attachment/0/day/1/2/3", "第7次作业.PDF")
    second = make_object_name("exercise_attachment/0/day/1/2/3", "第7次作业.PDF")
    assert first.startswith("exercise_attachment/0/day/1/2/3/")
    assert first.endswith(".pdf")
    assert first != second
    assert "第7次作业" not in first


def test_upload_size_formatting_matches_web_client() -> None:
    assert format_upload_size(20) == "20B"
    assert format_upload_size(179862) == "175.65KB"
    assert format_upload_size(1024 * 1024) == "1MB"


class _WorkflowContext:
    def __init__(
        self,
        store: SqliteStateStore,
        courses: CourseService,
        propose: SubjectiveProposeService,
        review: SubjectiveReviewService,
        submit: SubjectiveSubmitService,
        gateway: FakeGateway,
    ) -> None:
        self.store = store
        self._courses = courses
        self._propose = propose
        self._review = review
        self._submit = submit
        self._reconcile = ReconcileService(gateway, store, FakeClock())

    def __enter__(self) -> _WorkflowContext:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def course_service(self) -> CourseService:
        return self._courses

    def subjective_propose_service(self) -> SubjectiveProposeService:
        return self._propose

    def subjective_review_service(self) -> SubjectiveReviewService:
        return self._review

    def subjective_submit_service(self) -> SubjectiveSubmitService:
        return self._submit

    def reconcile_service(self) -> ReconcileService:
        return self._reconcile


def test_cli_propose_approve_and_submit_requires_explicit_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, preview, _questions = _setup(tmp_path, problem)
    try:
        courses = CourseService(gateway, store)
        fake_context = _WorkflowContext(
            store,
            courses,
            SubjectiveProposeService(store, preview, clock),
            SubjectiveReviewService(store, blobs, clock),
            SubjectiveSubmitService(gateway, store, blobs, clock, FakeSleeper()),
            gateway,
        )
        monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(cli_main, "build_context", lambda _config: fake_context)
        sheet = _write_sheet(tmp_path, problem, content_text="只提交一次的答案")

        proposed = runner.invoke(
            cli_main.app,
            ["subjective", "propose", "--answers", str(sheet), "--json"],
        )
        assert proposed.exit_code == 0, proposed.stdout
        payload = json.loads(proposed.stdout)
        proposal_id = payload["id"]
        assert payload["kind"] == "subjective"
        assert Path(payload["subjective"]["preview_path"]).is_file()
        assert gateway.upload_calls == []
        assert gateway.subjective_submit_calls == []

        declined = runner.invoke(
            cli_main.app,
            ["subjective", "approve", proposal_id],
            input="n\n",
        )
        assert declined.exit_code == 2
        assert "已取消" in declined.stdout
        assert store.list_outcome_rows(limit=10) == []
        data = payload["subjective"]
        assert store.find_confirmation(problem.problem_id, data["answer_hash"]) is None

        approved = runner.invoke(
            cli_main.app,
            ["subjective", "approve", proposal_id],
            input="y\n",
        )
        assert approved.exit_code == 0, approved.stdout
        assert store.find_confirmation(problem.problem_id, data["answer_hash"]) is not None
        assert gateway.subjective_submit_calls == []

        gateway.on_subjective_submit = gateway.default_subjective_accept_handler()
        submitted = runner.invoke(
            cli_main.app,
            ["subjective", "submit", proposal_id, "--json"],
        )
        assert submitted.exit_code == 0, submitted.stdout
        result = json.loads(submitted.stdout)
        assert result["disposition"] == "settled"
        assert result["outcome"]["classification"] == "submitted"
        assert len(gateway.subjective_submit_calls) == 1
    finally:
        store.close()


def test_cli_agent_approve_yes_json_and_manual_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock, preview, _questions = _setup(tmp_path, problem)
    try:
        courses = CourseService(gateway, store)
        fake_context = _WorkflowContext(
            store,
            courses,
            SubjectiveProposeService(store, preview, clock),
            SubjectiveReviewService(store, blobs, clock),
            SubjectiveSubmitService(
                gateway, store, blobs, clock, FakeSleeper(), state_poll_attempts=1
            ),
            gateway,
        )
        monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(cli_main, "build_context", lambda _config: fake_context)
        sheet = _write_sheet(tmp_path, problem, content_text="授权后由 Agent 提交")
        proposed = runner.invoke(
            cli_main.app,
            ["subjective", "propose", "--answers", str(sheet), "--json"],
        )
        assert proposed.exit_code == 0, proposed.stdout
        payload = json.loads(proposed.stdout)
        proposal_id = payload["id"]
        answer_hash = payload["subjective"]["answer_hash"]

        refused = runner.invoke(
            cli_main.app,
            ["subjective", "approve", proposal_id, "--json"],
        )
        assert refused.exit_code == 1
        error = json.loads(refused.stdout)
        assert error["ok"] is False
        assert error["error"]["type"] == "ConfigError"
        assert store.find_confirmation(problem.problem_id, answer_hash) is None

        approved = runner.invoke(
            cli_main.app,
            ["subjective", "approve", proposal_id, "--yes", "--json"],
        )
        assert approved.exit_code == 0, approved.stdout
        confirmation = json.loads(approved.stdout)
        assert confirmation["proposal_id"] == proposal_id
        assert confirmation["answers_hash"] == answer_hash
        assert store.find_confirmation(problem.problem_id, answer_hash) is not None

        def uncertain(*_args: object) -> SubmitReceipt:
            raise SubmissionUncertain(
                "提交收到 HTTP 500，结果不确定",
                http_status=500,
                response_hash="a" * 64,
            )

        gateway.on_subjective_submit = uncertain
        submitted = runner.invoke(
            cli_main.app,
            ["subjective", "submit", proposal_id, "--json"],
        )
        assert submitted.exit_code == 3, submitted.stdout
        attempt_id = json.loads(submitted.stdout)["attempt"]["id"]

        still = runner.invoke(cli_main.app, ["sync", "--json"])
        assert still.exit_code == 3, still.stdout
        assert len(json.loads(still.stdout)["unresolved"]) == 1

        release_without_yes = runner.invoke(
            cli_main.app,
            ["sync", "--release", attempt_id, "--json"],
        )
        assert release_without_yes.exit_code == 1
        assert json.loads(release_without_yes.stdout)["error"]["type"] == "ConfigError"
        assert len(store.list_unsettled_attempts()) == 1

        released = runner.invoke(
            cli_main.app,
            ["sync", "--release", attempt_id, "--yes", "--json"],
        )
        assert released.exit_code == 0, released.stdout
        report = json.loads(released.stdout)
        assert report["unresolved"] == []
        assert report["resolved"][0]["classification"] == "not_applied"
        assert store.list_unsettled_attempts() == []

        gateway.on_subjective_submit = gateway.default_subjective_accept_handler()
        retried = runner.invoke(
            cli_main.app,
            ["subjective", "submit", proposal_id, "--json"],
        )
        assert retried.exit_code == 0, retried.stdout
        assert json.loads(retried.stdout)["outcome"]["classification"] == "submitted"
    finally:
        store.close()
