from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from tests.factories import T0, make_problem
from tests.fakes import COURSE_A, FakeClock, FakeGateway
from typer.testing import CliRunner

from yt_hw.adapters.storage import FileBlobStore, SqliteStateStore
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.subjective import (
    SubjectivePreviewService,
    SubjectiveQuestionsService,
)
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProblemStateStatus, QuestionType
from yt_hw.domain.model.problem import Problem, QuestionLink
from yt_hw.domain.rules.subjective import (
    sanitize_answer_html,
    subjective_answer_hash,
    text_to_answer_html,
)
from yt_hw.interfaces.cli import main as cli_main

runner = CliRunner()


def _subjective_problem(
    *,
    problem_id: str = "p-2001",
    leaf_id: str = "leaf-subj",
    exercise_id: str = "ex-subj",
    allow_results: tuple[str, ...] = ("text", "file"),
    links: tuple[QuestionLink, ...] = (),
) -> Problem:
    return make_problem(
        QuestionType.SUBJECTIVE,
        problem_id=problem_id,
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        stem="请提交包含完整代码和运行截图的 PDF。",
        score=10.0,
        allow_results=allow_results,
        links=links,
    )


def _setup(
    tmp_path: Path,
    problem: Problem,
) -> tuple[SqliteStateStore, FileBlobStore, FakeGateway, FakeClock]:
    store = SqliteStateStore(tmp_path / "state.db")
    blobs = FileBlobStore(tmp_path / "blobs")
    gateway = FakeGateway(store)
    gateway.add_assignment(problem.ref.leaf_id, [problem], title="合成主观题作业")
    gateway.set_state(problem.problem_id, count=1, my_count=0)
    CourseService(gateway, store).select_course("900001")
    return store, blobs, gateway, FakeClock()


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


def test_subjective_questions_returns_open_subjective_with_modes_and_links(
    tmp_path: Path,
) -> None:
    link = QuestionLink(
        url="https://files.example.invalid/lesson.docx",
        text="作业说明",
        title="第7次作业",
    )
    problem = _subjective_problem(
        allow_results=("text", "pic", "file"),
        links=(link,),
    )
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        gateway.todos[-1] = gateway.todos[-1].model_copy(update={"deadline": T0})
        assignments = SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)

        assert len(assignments) == 1
        assignment = assignments[0]
        assert assignment.leaf_id == "leaf-subj"
        assert assignment.title == "合成主观题作业"
        assert assignment.deadline == T0
        question = assignment.questions[0]
        assert question.problem_id == "p-2001"
        assert question.type is QuestionType.SUBJECTIVE
        assert question.allow_results == ("text", "pic", "file")
        assert question.links == (link,)
        assert question.remaining == 1
        assert question.state is ProblemStateStatus.OPEN
        assert question.fingerprint
        assert store.list_proposals(limit=30) == []
        assert store.list_unsettled_attempts() == []
        assert gateway.submit_calls == []
    finally:
        store.close()


def test_subjective_questions_skips_objective_locked_and_submitted(
    tmp_path: Path,
) -> None:
    objective = make_problem(QuestionType.SINGLE, problem_id="p-obj", leaf_id="leaf-obj")
    open_problem = _subjective_problem(problem_id="p-open", leaf_id="leaf-open")
    locked_problem = _subjective_problem(problem_id="p-locked", leaf_id="leaf-locked")
    submitted_problem = _subjective_problem(problem_id="p-sent", leaf_id="leaf-sent")
    store, blobs, gateway, clock = _setup(tmp_path, open_problem)
    try:
        gateway.add_assignment("leaf-obj", [objective], title="客观题")
        gateway.add_assignment("leaf-locked", [locked_problem], title="锁定")
        gateway.add_assignment("leaf-sent", [submitted_problem], title="已提交")
        gateway.leaf_locked["leaf-locked"] = True
        gateway.set_state("p-sent", count=1, my_count=1, is_right=False)

        assignments = SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)

        assert [item.leaf_id for item in assignments] == ["leaf-open"]
        assert [q.problem_id for q in assignments[0].questions] == ["p-open"]
        assert gateway.submit_calls == []
    finally:
        store.close()


def test_text_to_answer_html_escapes_and_preserves_paragraphs() -> None:
    rendered = text_to_answer_html("第一段 <汇编>\n换行\n\n第二段 & 结束")

    assert rendered == "<p>第一段 &lt;汇编&gt;<br>换行</p><p>第二段 &amp; 结束</p>"


def test_sanitize_answer_html_drops_active_content() -> None:
    rendered = sanitize_answer_html(
        '<p onclick="alert(1)">OK</p><script>alert(2)</script>'
        '<a href="javascript:alert(3)" title="链接">bad</a>'
        '<a href="https://example.invalid/x">good</a><img src="x">'
    )

    assert rendered == (
        '<p>OK</p><a title="链接">bad</a>'
        '<a href="https://example.invalid/x" rel="noopener noreferrer">good</a>[图片]'
    )


def test_subjective_answer_hash_binds_content_and_attachment_order() -> None:
    first = subjective_answer_hash("p-1", "<p>A</p>", ("a" * 64, "b" * 64))
    second = subjective_answer_hash("p-1", "<p>B</p>", ("a" * 64, "b" * 64))
    reordered = subjective_answer_hash("p-1", "<p>A</p>", ("b" * 64, "a" * 64))

    assert first == subjective_answer_hash("p-1", "<p>A</p>", ("a" * 64, "b" * 64))
    assert first != second
    assert first != reordered


def test_preview_accepts_attachment_only_and_writes_local_html(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        gateway.todos[-1] = gateway.todos[-1].model_copy(update={"deadline": T0})
        SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)
        attachment = tmp_path / "第7次作业.pdf"
        attachment.write_bytes(b"%PDF-1.4 synthetic answer")
        sheet = _write_sheet(tmp_path, problem, attachments=[{"path": "第7次作业.pdf"}])

        preview = SubjectivePreviewService(
            store,
            blobs,
            clock,
            tmp_path / "previews",
        ).preview(sheet)

        assert preview.content_html == ""
        assert len(preview.attachments) == 1
        item = preview.attachments[0]
        assert item.file_name == "第7次作业.pdf"
        assert item.size == len(b"%PDF-1.4 synthetic answer")
        assert item.sha256 == hashlib.sha256(b"%PDF-1.4 synthetic answer").hexdigest()
        assert preview.attachment_total_bytes == item.size
        assert preview.deadline == T0
        assert preview.answer_hash == subjective_answer_hash(
            problem.problem_id,
            "",
            (item.sha256,),
        )
        assert Path(preview.preview_path).is_file()
        html_text = Path(preview.preview_path).read_text(encoding="utf-8")
        assert "第7次作业.pdf" in html_text
        assert preview.answer_hash in html_text
        assert "正文为空，仅提交附件" in preview.warnings
        assert "<script" not in html_text
        assert store.list_proposals(limit=30) == []
        assert store.list_unsettled_attempts() == []
        assert gateway.submit_calls == []
    finally:
        store.close()


def test_preview_sanitizes_html_and_warns_about_inline_images(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)
        sheet = _write_sheet(
            tmp_path,
            problem,
            content_html=(
                '<p onclick="alert(1)">正文</p>'
                "<script>alert(2)</script>"
                '<img src="https://example.invalid/inline.png">'
            ),
        )

        preview = SubjectivePreviewService(
            store,
            blobs,
            clock,
            tmp_path / "previews",
        ).preview(sheet)

        assert preview.content_html == "<p>正文</p>[图片]"
        assert any("已移除 img 标签" in warning for warning in preview.warnings)
        html_text = Path(preview.preview_path).read_text(encoding="utf-8")
        assert "<script" not in html_text
        assert "onclick" not in html_text
        assert "https://example.invalid/inline.png" not in html_text
    finally:
        store.close()


def test_preview_rejects_missing_attachment_and_fingerprint_mismatch(tmp_path: Path) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)
        service = SubjectivePreviewService(store, blobs, clock, tmp_path / "previews")

        missing = _write_sheet(tmp_path, problem, attachments=[{"path": "missing.pdf"}])
        with pytest.raises(ConfigError, match="附件不存在"):
            service.preview(missing)

        stale = _write_sheet(
            tmp_path,
            problem,
            fingerprint="0" * 64,
            content_text="正文",
        )
        with pytest.raises(ConfigError, match="题目指纹不匹配"):
            service.preview(stale)
    finally:
        store.close()


def test_preview_rejects_empty_disallowed_or_duplicate_content_modes(tmp_path: Path) -> None:
    problem = _subjective_problem(allow_results=("text",))
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        SubjectiveQuestionsService(gateway, store, blobs, clock).pending(COURSE_A)
        service = SubjectivePreviewService(store, blobs, clock, tmp_path / "previews")

        empty = _write_sheet(tmp_path, problem)
        with pytest.raises(ConfigError, match="不能为空"):
            service.preview(empty)

        attachment = tmp_path / "answer.pdf"
        attachment.write_bytes(b"%PDF-1.4")
        disallowed = _write_sheet(tmp_path, problem, attachments=[{"path": "answer.pdf"}])
        with pytest.raises(ConfigError, match="不允许附件"):
            service.preview(disallowed)

        both = _write_sheet(
            tmp_path,
            problem,
            content_text="正文",
            content_html="<p>正文</p>",
        )
        with pytest.raises(ConfigError, match="只能提供一个"):
            service.preview(both)
    finally:
        store.close()


class _FakeSubjectiveContext:
    def __init__(
        self,
        courses: CourseService,
        questions: SubjectiveQuestionsService,
        preview: SubjectivePreviewService,
    ) -> None:
        self._courses = courses
        self._questions = questions
        self._preview = preview

    def __enter__(self) -> _FakeSubjectiveContext:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def course_service(self) -> CourseService:
        return self._courses

    def subjective_questions_service(self) -> SubjectiveQuestionsService:
        return self._questions

    def subjective_preview_service(self) -> SubjectivePreviewService:
        return self._preview


def test_subjective_questions_cli_json_returns_contract_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _subjective_problem(
        allow_results=("text", "file"),
        links=(QuestionLink(url="https://files.example.invalid/a.docx", text="附件"),),
    )
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        courses = CourseService(gateway, store)
        questions = SubjectiveQuestionsService(gateway, store, blobs, clock)
        preview = SubjectivePreviewService(store, blobs, clock, tmp_path / "previews")
        fake_context = _FakeSubjectiveContext(courses, questions, preview)
        monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(cli_main, "build_context", lambda _config: fake_context)

        result = runner.invoke(
            cli_main.app,
            ["subjective", "questions", "--json", "--leaf", "leaf-subj"],
        )

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert payload[0]["leaf_id"] == "leaf-subj"
        question = payload[0]["questions"][0]
        assert question["allow_results"] == ["text", "file"]
        assert question["links"][0]["text"] == "附件"
        assert question["remaining"] == 1
        assert gateway.submit_calls == []
        assert store.list_proposals(limit=30) == []
    finally:
        store.close()


def test_subjective_preview_cli_json_writes_preview_without_submitting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _subjective_problem()
    store, blobs, gateway, clock = _setup(tmp_path, problem)
    try:
        courses = CourseService(gateway, store)
        questions = SubjectiveQuestionsService(gateway, store, blobs, clock)
        questions.pending(COURSE_A)
        preview_service = SubjectivePreviewService(store, blobs, clock, tmp_path / "previews")
        fake_context = _FakeSubjectiveContext(courses, questions, preview_service)
        monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(cli_main, "build_context", lambda _config: fake_context)
        attachment = tmp_path / "answer.pdf"
        attachment.write_bytes(b"%PDF-1.4")
        sheet = _write_sheet(tmp_path, problem, attachments=[{"path": "answer.pdf"}])

        result = runner.invoke(
            cli_main.app,
            ["subjective", "preview", "--answers", str(sheet), "--json"],
        )

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert payload["problem_id"] == "p-2001"
        assert payload["attachments"][0]["file_name"] == "answer.pdf"
        assert Path(payload["preview_path"]).is_file()
        assert gateway.submit_calls == []
        assert store.list_proposals(limit=30) == []
        assert store.list_unsettled_attempts() == []
    finally:
        store.close()
