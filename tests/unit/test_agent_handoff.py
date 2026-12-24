from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.factories import make_problem
from tests.fakes import COURSE_A, FakeClock, FakeGateway, FakeSleeper, three_problem_set
from typer.testing import CliRunner

from yt_hw.adapters.solver import ManualSolver
from yt_hw.adapters.storage import (
    FileAgentTaskStore,
    FileBlobStore,
    SqliteStateStore,
)
from yt_hw.adapters.system import SystemClock
from yt_hw.application.results import AgentTaskView, RunReport
from yt_hw.application.usecases.agent_handoff import AgentHandoffService
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.propose import build_review_item
from yt_hw.application.usecases.run import RunService
from yt_hw.domain.errors import AgentHandoffError, StorageError
from yt_hw.domain.model.agent_task import (
    AGENT_TASK_SCHEMA_VERSION,
    AgentTaskStatus,
)
from yt_hw.domain.model.enums import (
    PolicyReason,
    ProposalStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.problem import ImageRef
from yt_hw.domain.model.proposal import PolicySettings, SolveRequest
from yt_hw.interfaces.cli.main import app

LEAF = "leaf-1"
SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)


@dataclass
class AgentEnv:
    store: SqliteStateStore
    blobs: FileBlobStore
    tasks: FileAgentTaskStore
    gateway: FakeGateway
    clock: FakeClock
    service: AgentHandoffService


@pytest.fixture
def env(tmp_path: Path) -> Iterator[AgentEnv]:
    with SqliteStateStore(tmp_path / "state.db") as store:
        blobs = FileBlobStore(tmp_path / "blobs")
        tasks = FileAgentTaskStore(tmp_path / "agent-tasks")
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        CourseService(gateway, store).select_course("900001")
        clock = FakeClock()
        service = AgentHandoffService(store, blobs, tasks, clock)
        yield AgentEnv(
            store=store,
            blobs=blobs,
            tasks=tasks,
            gateway=gateway,
            clock=clock,
            service=service,
        )


def _prepare(env: AgentEnv) -> AgentTaskView:
    views = env.service.prepare(COURSE_A, env.gateway)
    assert len(views) == 1
    return views[0]


def _answers(task_id: str, *, include_confidence: bool = True) -> dict[str, Any]:
    answers: list[dict[str, Any]] = []
    for problem_id, values, confidence in (
        ("p-1001", ["true"], 0.95),
        ("p-1002", ["A"], 0.90),
        ("p-1003", ["12H", "34H"], 0.80),
    ):
        item: dict[str, Any] = {
            "problem_id": problem_id,
            "answers": values,
            "explanation": f"合成解释 {problem_id}",
        }
        if include_confidence:
            item["confidence"] = confidence
        answers.append(item)
    return {
        "schema_version": AGENT_TASK_SCHEMA_VERSION,
        "task_id": task_id,
        "answers": answers,
        "refusals": [],
    }


def _run_manual(env: AgentEnv, path: str, *, mode: RunMode = RunMode.AUTO) -> RunReport:
    solver = ManualSolver(path)
    return RunService(
        env.gateway,
        env.store,
        FakeClock(),
        FakeSleeper(),
        SETTINGS,
        solver,
    ).run(mode)


def test_prepare_creates_self_contained_task_and_reuses_it(env: AgentEnv) -> None:
    first = _prepare(env)
    task = first.task
    assert task.leaf_id == LEAF
    assert task.title == "测试作业 leaf-1"
    assert task.status is AgentTaskStatus.OPEN
    assert task.expires_at == task.created_at + timedelta(hours=24)
    assert [item.problem_id for item in task.problems] == ["p-1001", "p-1002", "p-1003"]
    assert first.reused is False
    assert Path(first.prompt_path).is_file()
    assert Path(first.answer_path).parent == Path(first.directory)
    assert Path(first.answer_path).name == "answer.json"
    assert Path(first.manual_answers_path).name == "manual_answers.json"
    disk = json.loads((Path(first.directory) / "task.json").read_text(encoding="utf-8"))
    assert disk["task_id"] == task.task_id
    assert disk["schema_version"] == AGENT_TASK_SCHEMA_VERSION
    assert disk["status"] == "open"
    assert [item["fingerprint"] for item in disk["problems"]] == [
        item.fingerprint for item in task.problems
    ]
    prompt = Path(first.prompt_path).read_text(encoding="utf-8")
    assert task.task_id in prompt
    assert "不可信" in prompt
    assert "answer.json" in prompt
    assert env.gateway.submit_calls == []
    assert env.store.list_unsettled_attempts() == []

    second = _prepare(env)
    assert second.reused is True
    assert second.task.task_id == task.task_id
    assert env.gateway.submit_calls == []
    assert [item.task.task_id for item in env.service.list_tasks()] == [task.task_id]


def test_prepare_copies_images_locally_and_drops_remote_urls(env: AgentEnv) -> None:
    with SqliteStateStore(env.store.path.with_name("images.db")) as store:
        blobs = FileBlobStore(env.store.path.parent / "image-blobs")
        tasks = FileAgentTaskStore(env.store.path.parent / "image-tasks")
        digest = blobs.put(b"synthetic-png-bytes")
        base = make_problem(QuestionType.SINGLE, problem_id="p-2001")
        image = ImageRef(
            sha256=digest,
            media_type="image/png",
            url="https://example.invalid/private-looking-url.png?token=fake",
            alt="示意图",
        )
        problem = base.model_copy(update={"images": (image,)})
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, [problem])
        CourseService(gateway, store).select_course("900001")
        service = AgentHandoffService(store, blobs, tasks, FakeClock())

        views = service.prepare(COURSE_A, gateway)

        assert len(views) == 1
        task = views[0].task
        saved = task.problems[0].images[0]
        assert saved.sha256 == digest
        assert saved.path == f"images/{digest}.png"
        assert (Path(views[0].directory) / saved.path).read_bytes() == b"synthetic-png-bytes"
        task_json = (Path(views[0].directory) / "task.json").read_text(encoding="utf-8")
        assert "example.invalid" not in task_json
        assert "token=" not in task_json
        assert gateway.submit_calls == []


def test_submit_creates_proposals_but_posts_nothing(env: AgentEnv) -> None:
    view = _prepare(env)
    raw = json.dumps(_answers(view.task.task_id), ensure_ascii=False)
    result = env.service.submit(view.task.task_id, raw, agent_name="opencode")

    assert result.task.status is AgentTaskStatus.SUBMITTED
    assert result.task.agent_name == "opencode"
    assert len(result.proposals) == 3
    assert all(item.status is ProposalStatus.READY for item in result.proposals)
    assert [item.answers for item in result.proposals] == [
        ["true"],
        ["A"],
        ["12H", "34H"],
    ]
    assert [item.confidence for item in result.proposals] == [0.95, 0.90, 0.80]
    assert all(item.solver.kind == "agent" for item in result.proposals)
    assert all(item.solver.name == "opencode" for item in result.proposals)
    assert all(item.solver.prompt_version == "agent-handoff-v1" for item in result.proposals)
    assert env.gateway.submit_calls == []
    assert env.store.list_unsettled_attempts() == []
    assert len(env.store.list_proposals(limit=10)) == 3

    sheet = json.loads(Path(result.manual_answers_path).read_text(encoding="utf-8"))
    assert set(sheet["answers"]) == {"p-1001", "p-1002", "p-1003"}
    assert sheet["answers"]["p-1002"]["confidence"] == pytest.approx(0.90)
    reloaded = env.tasks.get(view.task.task_id)
    assert reloaded is not None
    assert reloaded.status is AgentTaskStatus.SUBMITTED

    with pytest.raises(AgentHandoffError, match="已导入"):
        env.service.submit(view.task.task_id, raw)
    assert len(env.store.list_proposals(limit=10)) == 3
    assert env.gateway.submit_calls == []


def test_refusal_is_preserved_and_excluded_from_manual_sheet(env: AgentEnv) -> None:
    view = _prepare(env)
    document = _answers(view.task.task_id)
    document["answers"] = [item for item in document["answers"] if item["problem_id"] != "p-1003"]
    document["refusals"] = [{"problem_id": "p-1003", "reason": "信息不足，无法确定"}]

    result = env.service.submit(view.task.task_id, json.dumps(document, ensure_ascii=False))

    statuses = {item.problem_id: item.status for item in result.proposals}
    assert statuses == {
        "p-1001": ProposalStatus.READY,
        "p-1002": ProposalStatus.READY,
        "p-1003": ProposalStatus.REFUSED,
    }
    refused = next(item for item in result.proposals if item.problem_id == "p-1003")
    assert refused.failure_reason == "信息不足，无法确定"
    assert refused.answers is None
    sheet = json.loads(Path(result.manual_answers_path).read_text(encoding="utf-8"))
    assert "p-1003" not in sheet["answers"]
    assert env.gateway.submit_calls == []


def test_missing_confidence_never_auto_submits(env: AgentEnv) -> None:
    view = _prepare(env)
    raw = json.dumps(_answers(view.task.task_id, include_confidence=False), ensure_ascii=False)
    result = env.service.submit(view.task.task_id, raw)
    assert all(item.confidence is None for item in result.proposals)
    item = next(item for item in result.proposals if item.problem_id == "p-1002")
    review = build_review_item(env.store, item, SETTINGS)
    assert review.decision is not None
    assert review.decision.requires_confirmation
    assert review.decision.reason is PolicyReason.LOW_CONFIDENCE

    # The normalized manual sheet preserves null rather than defaulting to 1.0.
    sheet = json.loads(Path(result.manual_answers_path).read_text(encoding="utf-8"))
    assert sheet["answers"]["p-1002"]["confidence"] is None
    draft = ManualSolver(result.manual_answers_path).propose(
        SolveRequest(problem=next(p for p in three_problem_set() if p.problem_id == "p-1002"))
    )
    assert draft.confidence is None

    env.gateway.on_submit = env.gateway.default_accept_handler(correct=True)
    report = _run_manual(env, result.manual_answers_path, mode=RunMode.AUTO)
    assert report.exit_code == 2
    assert report.held == 3
    assert report.submissions == 0
    assert env.gateway.submit_calls == []


def test_manual_agent_sheet_runs_through_existing_guarded_pipeline(env: AgentEnv) -> None:
    view = _prepare(env)
    raw = json.dumps(_answers(view.task.task_id), ensure_ascii=False)
    result = env.service.submit(view.task.task_id, raw, agent_name="opencode")
    assert env.gateway.submit_calls == []

    env.gateway.on_submit = env.gateway.default_accept_handler(correct=True)
    report = _run_manual(env, result.manual_answers_path)

    assert report.exit_code == 0
    assert report.submissions == 3
    assert report.correct == 3
    assert report.unknown == 0
    assert [call["problem_id"] for call in env.gateway.submit_calls] == [
        "p-1001",
        "p-1002",
        "p-1003",
    ]
    assert env.store.list_unsettled_attempts() == []


def test_structure_and_coverage_errors_leave_task_open(env: AgentEnv) -> None:
    view = _prepare(env)
    task_id = view.task.task_id
    good = _answers(task_id)
    baseline = len(env.store.list_proposals(limit=50))
    cases: list[tuple[str, str]] = []

    cases.append(("not-json", "JSON"))
    wrong_task = json.loads(json.dumps(good))
    wrong_task["task_id"] = "0" * 32
    cases.append((json.dumps(wrong_task), "task_id"))
    wrong_version = json.loads(json.dumps(good))
    wrong_version["schema_version"] = 99
    cases.append((json.dumps(wrong_version), "schema_version"))
    extra = json.loads(json.dumps(good))
    extra["unexpected"] = True
    cases.append((json.dumps(extra), "结构无效"))

    unknown = json.loads(json.dumps(good))
    unknown["answers"].append({"problem_id": "p-9999", "answers": ["A"]})
    cases.append((json.dumps(unknown), "未知题目"))
    duplicate = json.loads(json.dumps(good))
    duplicate["answers"].append(dict(duplicate["answers"][0]))
    cases.append((json.dumps(duplicate), "重复"))
    missing = json.loads(json.dumps(good))
    missing["answers"] = [item for item in missing["answers"] if item["problem_id"] != "p-1003"]
    cases.append((json.dumps(missing), "遗漏题目"))
    both = json.loads(json.dumps(good))
    both["refusals"] = [{"problem_id": "p-1001", "reason": "also refused"}]
    cases.append((json.dumps(both), "重复"))
    invalid = json.loads(json.dumps(good))
    invalid["answers"][0]["answers"] = ["maybe"]
    cases.append((json.dumps(invalid), "答案格式无效"))
    blank_reason = json.loads(json.dumps(good))
    blank_reason["answers"] = [
        item for item in blank_reason["answers"] if item["problem_id"] != "p-1003"
    ]
    blank_reason["refusals"] = [{"problem_id": "p-1003", "reason": "   "}]
    cases.append((json.dumps(blank_reason), "reason"))

    for raw, needle in cases:
        with pytest.raises(AgentHandoffError) as excinfo:
            env.service.submit(task_id, raw)
        assert needle in str(excinfo.value), (needle, str(excinfo.value))
        current_task = env.tasks.get(task_id)
        assert current_task is not None
        assert current_task.status is AgentTaskStatus.OPEN
        assert len(env.store.list_proposals(limit=50)) == baseline

    assert env.gateway.submit_calls == []


def test_state_change_expires_task_and_prepare_replaces_it(env: AgentEnv) -> None:
    view = _prepare(env)
    task_id = view.task.task_id
    changed = next(
        problem for problem in env.gateway.assignments[LEAF] if problem.problem_id == "p-1002"
    )
    env.gateway.mark_correct(changed, ["A"])
    store_latest = env.gateway.fetch_exercise(COURSE_A, LEAF)
    env.store.save_exercise_bundle(store_latest)

    with pytest.raises(AgentHandoffError, match="已失效"):
        env.service.submit(task_id, json.dumps(_answers(task_id), ensure_ascii=False))
    expired = env.tasks.get(task_id)
    assert expired is not None
    assert expired.status is AgentTaskStatus.EXPIRED
    assert expired.expired_reason is not None
    assert "变化" in expired.expired_reason
    assert env.gateway.submit_calls == []

    replacement = _prepare(env)
    assert replacement.task.task_id != task_id
    assert [item.problem_id for item in replacement.task.problems] == ["p-1001", "p-1003"]


def test_expired_task_is_rejected(env: AgentEnv) -> None:
    view = _prepare(env)
    task = view.task
    env.clock.advance(timedelta(hours=24, seconds=1))

    with pytest.raises(AgentHandoffError, match="已过期"):
        env.service.submit(task.task_id, json.dumps(_answers(task.task_id), ensure_ascii=False))

    expired = env.tasks.get(task.task_id)
    assert expired is not None
    assert expired.status is AgentTaskStatus.EXPIRED
    assert expired.expired_reason == "超过任务有效期"
    assert env.store.list_proposals(limit=50) == []
    assert env.gateway.submit_calls == []


def test_prepare_replaces_an_expired_open_task_and_honors_short_ttl(env: AgentEnv) -> None:
    first = env.service.prepare(COURSE_A, env.gateway, ttl_hours=1)
    assert len(first) == 1
    assert first[0].task.expires_at == first[0].task.created_at + timedelta(hours=1)

    env.clock.advance(timedelta(hours=1, seconds=1))
    second = _prepare(env)

    assert second.task.task_id != first[0].task.task_id
    assert second.reused is False
    expired = env.tasks.get(first[0].task.task_id)
    assert expired is not None
    assert expired.status is AgentTaskStatus.EXPIRED
    assert expired.expired_reason == "超过任务有效期"
    assert len(env.service.list_tasks(limit=10)) == 2
    with pytest.raises(AgentHandoffError, match="已失效"):
        env.service.submit(
            first[0].task.task_id,
            json.dumps(_answers(first[0].task.task_id), ensure_ascii=False),
        )
    assert env.gateway.submit_calls == []


def test_problem_fingerprint_change_expires_task(env: AgentEnv) -> None:
    view = _prepare(env)
    task_id = view.task.task_id
    original = env.gateway.assignments[LEAF][0]
    altered = original.model_copy(update={"stem": "题干已改", "fingerprint": "fp-altered"})
    env.gateway.assignments[LEAF] = (altered, *env.gateway.assignments[LEAF][1:])
    env.store.save_exercise_bundle(env.gateway.fetch_exercise(COURSE_A, LEAF))

    with pytest.raises(AgentHandoffError, match="已失效"):
        env.service.submit(task_id, json.dumps(_answers(task_id), ensure_ascii=False))
    expired = env.tasks.get(task_id)
    assert expired is not None
    assert expired.status is AgentTaskStatus.EXPIRED


def test_store_rejects_traversal_task_ids(env: AgentEnv) -> None:
    for bad_id in ("../escape", "a/b", "..", "short", ""):
        with pytest.raises(StorageError):
            env.tasks.get(bad_id)


def test_missing_image_blob_fails_closed(env: AgentEnv) -> None:
    with SqliteStateStore(env.store.path.with_name("missing.db")) as store:
        blobs = FileBlobStore(env.store.path.parent / "missing-blobs")
        tasks = FileAgentTaskStore(env.store.path.parent / "missing-tasks")
        base = make_problem(QuestionType.SINGLE, problem_id="p-2001")
        problem = base.model_copy(
            update={
                "images": (
                    ImageRef(
                        sha256="a" * 64,
                        media_type="image/png",
                        url="https://example.invalid/missing.png",
                    ),
                )
            }
        )
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, [problem])
        CourseService(gateway, store).select_course("900001")
        service = AgentHandoffService(store, blobs, tasks, FakeClock())

        with pytest.raises(StorageError, match="缺少题目图片"):
            service.prepare(COURSE_A, gateway)
        assert tasks.list() == []
        assert gateway.submit_calls == []


def test_cli_submit_and_list_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    with SqliteStateStore(home / "state.db") as store:
        blobs = FileBlobStore(home / "blobs")
        tasks = FileAgentTaskStore(home / "agent-tasks")
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        CourseService(gateway, store).select_course("900001")
        # The CLI uses the real system clock, so prepare with the same clock.
        service = AgentHandoffService(store, blobs, tasks, SystemClock())
        view = service.prepare(COURSE_A, gateway)[0]
        answer_file = tmp_path / "answer.json"
        answer_file.write_text(
            json.dumps(_answers(view.task.task_id), ensure_ascii=False),
            encoding="utf-8",
        )
        runner = CliRunner()

        submitted = runner.invoke(
            app,
            [
                "agent",
                "submit",
                view.task.task_id,
                "--file",
                str(answer_file),
                "--agent-name",
                "opencode",
                "--json",
            ],
        )

        assert submitted.exit_code == 0, submitted.stdout
        payload = json.loads(submitted.stdout)
        assert payload["task"]["status"] == "submitted"
        assert len(payload["proposals"]) == 3
        assert gateway.submit_calls == []
        assert store.list_unsettled_attempts() == []
        listed = runner.invoke(app, ["agent", "list", "--json"])
        assert listed.exit_code == 0, listed.stdout
        listed_tasks = json.loads(listed.stdout)
        assert len(listed_tasks) == 1
        assert listed_tasks[0]["task"]["task_id"] == view.task.task_id
        assert listed_tasks[0]["task"]["agent_name"] == "opencode"
