from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.factories import make_problem
from tests.fakes import COURSE_A, FakeClock, FakeGateway, three_problem_set
from typer.testing import CliRunner

from yt_hw.adapters.storage import FileBlobStore, SqliteStateStore
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.questions import QuestionsService
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import ImageRef
from yt_hw.interfaces.cli import main as cli_main

runner = CliRunner()


def _questions_service(
    store: SqliteStateStore,
    gateway: FakeGateway,
    blobs: FileBlobStore,
) -> QuestionsService:
    return QuestionsService(gateway, store, blobs, FakeClock())


def test_pending_returns_open_questions_without_proposals_or_posts(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-1", list(three_problem_set()), title="合成作业")
        CourseService(gateway, store).select_course("900001")

        assignments = _questions_service(store, gateway, blobs).pending(COURSE_A)

        assert len(assignments) == 1
        assignment = assignments[0]
        assert assignment.leaf_id == "leaf-1"
        assert assignment.title == "合成作业"
        assert [question.problem_id for question in assignment.questions] == [
            "p-1001",
            "p-1002",
            "p-1003",
        ]
        judge, single, fill = assignment.questions
        assert judge.type is QuestionType.JUDGE
        assert judge.remaining == 3
        assert judge.fingerprint == three_problem_set()[0].fingerprint
        assert judge.options[0].key == "true"
        assert single.type is QuestionType.SINGLE
        assert single.stem == "测试题干"
        assert fill.type is QuestionType.FILL
        assert [blank.number for blank in fill.blanks] == [1, 2]
        assert store.list_proposals(limit=50) == []
        assert store.list_unsettled_attempts() == []
        assert gateway.submit_calls == []


def test_pending_returns_empty_when_all_questions_are_correct_exhausted_or_unknown(
    tmp_path: Path,
) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-1", list(three_problem_set()))
        gateway.set_state("p-1001", count=3, my_count=1, is_right=True)
        gateway.set_state("p-1002", count=1, my_count=1, is_right=False)
        gateway.set_state("p-1003", count=None, my_count=0)
        CourseService(gateway, store).select_course("900001")

        assignments = _questions_service(store, gateway, blobs).pending(COURSE_A)

        assert assignments == []


def test_pending_keeps_open_question_after_skipping_correct_and_exhausted(
    tmp_path: Path,
) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-1", list(three_problem_set()))
        gateway.set_state("p-1001", count=3, my_count=1, is_right=True)
        gateway.set_state("p-1002", count=1, my_count=1, is_right=False)
        CourseService(gateway, store).select_course("900001")

        assignments = _questions_service(store, gateway, blobs).pending(COURSE_A)

        assert [q.problem_id for q in assignments[0].questions] == ["p-1003"]
        assert assignments[0].questions[0].remaining == 3


def test_pending_skips_subjective_and_locked_assignments(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-1", list(three_problem_set()))
        subjective = make_problem(
            QuestionType.SUBJECTIVE,
            problem_id="p-2001",
            leaf_id="leaf-subj",
            exercise_id="ex-subj",
        )
        locked = make_problem(
            QuestionType.JUDGE,
            problem_id="p-2002",
            leaf_id="leaf-locked",
            exercise_id="ex-locked",
            stem="锁定作业",
        )
        gateway.add_assignment("leaf-subj", [subjective])
        gateway.add_assignment("leaf-locked", [locked])
        gateway.leaf_locked["leaf-locked"] = True
        CourseService(gateway, store).select_course("900001")

        assignments = _questions_service(store, gateway, blobs).pending(COURSE_A)

        assert [assignment.leaf_id for assignment in assignments] == ["leaf-1"]
        assert all(q.type.is_objective for q in assignments[0].questions)
        assert gateway.submit_calls == []


def test_pending_exposes_local_image_paths_only(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        digest = blobs.put(b"synthetic image bytes")
        base = make_problem(
            QuestionType.SINGLE,
            problem_id="p-2001",
            leaf_id="leaf-img",
            exercise_id="ex-img",
        )
        image = ImageRef(
            sha256=digest,
            media_type="image/png",
            url="https://example.invalid/private-looking-url.png?token=fake",
            alt="示意图",
        )
        problem = base.model_copy(update={"images": (image,)})
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-img", [problem])
        CourseService(gateway, store).select_course("900001")

        assignments = _questions_service(store, gateway, blobs).pending(COURSE_A)

        question = assignments[0].questions[0]
        assert question.images[0].sha256 == digest
        assert question.images[0].alt == "示意图"
        local_path = Path(question.images[0].local_path)
        assert local_path.is_absolute()
        assert local_path.read_bytes() == b"synthetic image bytes"
        rendered = json.dumps(
            assignments[0].model_dump(mode="json"),
            ensure_ascii=False,
        )
        assert "example.invalid" not in rendered
        assert "token=" not in rendered
        assert gateway.submit_calls == []


def test_pending_fails_closed_when_image_blob_is_missing(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        base = make_problem(
            QuestionType.SINGLE,
            problem_id="p-2001",
            leaf_id="leaf-img",
            exercise_id="ex-img",
        )
        missing_image = ImageRef(
            sha256="a" * 64,
            media_type="image/png",
            url="https://example.invalid/missing.png",
        )
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-img", [base.model_copy(update={"images": (missing_image,)})])
        CourseService(gateway, store).select_course("900001")

        with pytest.raises(StorageError, match="缺少题目图片"):
            _questions_service(store, gateway, blobs).pending(COURSE_A)
        assert gateway.submit_calls == []


class _FakeQuestionsContext:
    def __init__(
        self,
        courses: CourseService,
        questions: QuestionsService,
    ) -> None:
        self._courses = courses
        self._questions = questions

    def __enter__(self) -> _FakeQuestionsContext:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def course_service(self) -> CourseService:
        return self._courses

    def questions_service(self) -> QuestionsService:
        return self._questions


def test_questions_cli_json_returns_contract_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        gateway = FakeGateway(store)
        gateway.add_assignment("leaf-1", list(three_problem_set()), title="合成作业")
        courses = CourseService(gateway, store)
        courses.select_course("900001")
        questions = _questions_service(store, gateway, blobs)
        fake_context = _FakeQuestionsContext(courses, questions)
        monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))

        def _fake_build_context(_config: object) -> _FakeQuestionsContext:
            return fake_context

        monkeypatch.setattr(cli_main, "build_context", _fake_build_context)
        result = runner.invoke(cli_main.app, ["questions", "--json", "--leaf", "leaf-1"])

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert len(payload) == 1
        assert payload[0]["leaf_id"] == "leaf-1"
        assert payload[0]["title"] == "合成作业"
        assert [question["problem_id"] for question in payload[0]["questions"]] == [
            "p-1001",
            "p-1002",
            "p-1003",
        ]
        first = payload[0]["questions"][0]
        assert first["type"] == "judge"
        assert first["fingerprint"]
        assert first["remaining"] == 3
        assert gateway.submit_calls == []
        assert store.list_proposals(limit=30) == []
