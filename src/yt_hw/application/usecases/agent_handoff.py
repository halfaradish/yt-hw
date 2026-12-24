"""Hand a fresh objective assignment to any external agent without an API key.

The agent exchange is file based: a task directory holds sanitized questions,
local image copies and a prompt; the agent writes an ``answer.json``; this service
validates that untrusted document and turns it into ordinary proposals. No method
here can send a submission.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from uuid import uuid4

from pydantic import ValidationError

from yt_hw.application.ports.agent_task_store import AgentTaskStore
from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import AgentSubmitResult, AgentTaskView
from yt_hw.application.usecases.ingest import IngestService
from yt_hw.application.usecases.propose import materialize_proposal
from yt_hw.domain.errors import AgentHandoffError, StorageError
from yt_hw.domain.model.agent_task import (
    AGENT_TASK_SCHEMA_VERSION,
    AgentAnswerDocument,
    AgentAnswerEntry,
    AgentRefusal,
    AgentTask,
    AgentTaskImage,
    AgentTaskProblem,
    AgentTaskStatus,
)
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import ProblemStateStatus, ProposalStatus
from yt_hw.domain.model.problem import ExerciseBundle, Problem
from yt_hw.domain.model.proposal import ProposalDraft, SolverInfo
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.rules.answer_format import check_answer_format
from yt_hw.prompts import AGENT_HANDOFF_PROMPT_VERSION, load_agent_handoff_prompt

_DEFAULT_AGENT_NAME = "external-agent"
_AGENT_SOLVER_KIND = "agent"
_DEFAULT_TASK_TTL_HOURS = 24
_MAX_TASK_TTL_HOURS = 168
_IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


class AgentHandoffService:
    """Create task packets, list them, and import validated agent answers."""

    def __init__(
        self,
        store: StateStore,
        blob_store: BlobStore,
        task_store: AgentTaskStore,
        clock: Clock,
    ) -> None:
        self._store = store
        self._blobs = blob_store
        self._tasks = task_store
        self._clock = clock

    # --------------------------------------------------------------- task export

    def prepare(
        self,
        course: CourseSummary,
        gateway: YuketangGateway,
        leaf_ids: Sequence[str] | None = None,
        *,
        ttl_hours: int = _DEFAULT_TASK_TTL_HOURS,
    ) -> list[AgentTaskView]:
        """Fetch pending objective assignments read-only and export open questions."""

        if not 1 <= ttl_hours <= _MAX_TASK_TTL_HOURS:
            raise AgentHandoffError(f"agent 任务有效期必须在 1 到 {_MAX_TASK_TTL_HOURS} 小时之间")
        ingest = IngestService(gateway, self._store, self._clock)
        results = ingest.ingest_pending(course, leaf_ids)
        views: list[AgentTaskView] = []
        for result in results:
            bundle = self._store.get_latest_exercise(result.leaf_id)
            if bundle is None:
                continue
            pairs = _open_pairs(bundle)
            if not pairs:
                continue
            views.append(self._prepare_leaf(bundle, pairs, ttl_hours=ttl_hours))
        return views

    def list_tasks(self, *, limit: int = 30) -> list[AgentTaskView]:
        """List local tasks without opening a browser or touching the network."""

        return [self._view(task, reused=False) for task in self._tasks.list(limit=limit)]

    def _prepare_leaf(
        self,
        bundle: ExerciseBundle,
        pairs: Sequence[tuple[Problem, ProblemSnapshot]],
        *,
        ttl_hours: int,
    ) -> AgentTaskView:
        now = self._clock.now()
        candidates = [
            task
            for task in self._tasks.list(limit=1000)
            if task.leaf_id == bundle.leaf.leaf_id and task.status is AgentTaskStatus.OPEN
        ]
        open_tasks: list[AgentTask] = []
        for task in candidates:
            if task.expires_at <= now:
                self._expire(task, "超过任务有效期")
            else:
                open_tasks.append(task)
        reusable = next(
            (task for task in open_tasks if _task_matches(task, bundle, pairs)),
            None,
        )
        if reusable is not None:
            for other in open_tasks:
                if other.task_id != reusable.task_id:
                    self._expire(other, "同作业已有更新的待作答任务")
            return self._view(reusable, reused=True)

        for task in open_tasks:
            self._expire(task, "题目或作答状态已变化，此任务失效")

        images, image_paths = self._collect_images(pairs)
        task_id = uuid4().hex
        created_at = self._clock.now()
        task = AgentTask(
            task_id=task_id,
            leaf_id=bundle.leaf.leaf_id,
            exercise_id=bundle.leaf.exercise_id,
            title=bundle.leaf.title,
            deadline=bundle.leaf.deadline,
            created_at=created_at,
            expires_at=created_at + timedelta(hours=ttl_hours),
            problems=tuple(_task_problem(problem, image_paths) for problem, _snapshot in pairs),
        )
        template = json.dumps(
            {
                "schema_version": AGENT_TASK_SCHEMA_VERSION,
                "task_id": task.task_id,
                "answers": [],
                "refusals": [],
            },
            ensure_ascii=False,
            indent=2,
        )
        self._tasks.create(
            task,
            prompt=_render_prompt(task),
            answer_template=template + "\n",
            images=images,
        )
        return self._view(task, reused=False)

    def _collect_images(
        self,
        pairs: Sequence[tuple[Problem, ProblemSnapshot]],
    ) -> tuple[dict[str, bytes], dict[str, str]]:
        images: dict[str, bytes] = {}
        image_paths: dict[str, str] = {}
        for problem, _snapshot in pairs:
            for image in problem.images:
                if image.sha256 in image_paths:
                    continue
                try:
                    data = self._blobs.get(image.sha256)
                except KeyError as exc:
                    raise StorageError(
                        f"缺少题目图片 blob {image.sha256[:12]}…，请重新 ingest 该作业"
                    ) from exc
                extension = _IMAGE_EXTENSIONS.get(
                    image.media_type.split(";", 1)[0].strip().lower(), ".bin"
                )
                relative_path = f"images/{image.sha256}{extension}"
                images[relative_path] = data
                image_paths[image.sha256] = relative_path
        return images, image_paths

    # -------------------------------------------------------------- answer import

    def submit(
        self,
        task_id: str,
        raw_text: str,
        *,
        agent_name: str | None = None,
    ) -> AgentSubmitResult:
        """Validate an untrusted answer document and persist proposals only."""

        task = self._get_open_task(task_id)
        name = _validated_agent_name(agent_name)
        document = _parse_answer_document(raw_text, task)
        current, snapshots = self._assert_current(task)
        problems = {problem.problem_id: problem for problem in current.problems}
        answered, refused = _validate_entries(task, document, problems)
        answer_digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:12]
        evidence_refs = [f"agent-task:{task.task_id}", f"agent-answer:{answer_digest}"]
        solver = SolverInfo(
            kind=_AGENT_SOLVER_KIND,
            name=name,
            prompt_version=AGENT_HANDOFF_PROMPT_VERSION,
        )

        drafts: list[tuple[Problem, ProblemSnapshot, ProposalDraft]] = []
        for task_problem in task.problems:
            problem = problems[task_problem.problem_id]
            snapshot = snapshots[task_problem.problem_id]
            if task_problem.problem_id in answered:
                entry = answered[task_problem.problem_id]
                draft = ProposalDraft(
                    status=ProposalStatus.READY,
                    answers=list(entry.answers),
                    confidence=entry.confidence,
                    explanation=entry.explanation,
                    evidence_refs=evidence_refs,
                )
            else:
                refusal = refused[task_problem.problem_id]
                draft = ProposalDraft(
                    status=ProposalStatus.REFUSED,
                    confidence=None,
                    failure_reason=refusal.reason.strip(),
                    evidence_refs=evidence_refs,
                )
            drafts.append((problem, snapshot, draft))

        # All entries were validated above; materialize everything before saving.
        now = self._clock.now()
        proposals = [
            materialize_proposal(
                problem=problem,
                snapshot=snapshot,
                draft=draft,
                solver=solver,
                now=now,
            )
            for problem, snapshot, draft in drafts
        ]
        for proposal in proposals:
            self._store.save_proposal(proposal)

        sheet: dict[str, object] = {"answers": {}}
        sheet_answers: dict[str, object] = {}
        by_problem = {proposal.problem_id: proposal for proposal in proposals}
        for task_problem in task.problems:
            if task_problem.problem_id not in answered:
                continue
            entry = answered[task_problem.problem_id]
            proposal = by_problem[task_problem.problem_id]
            sheet_answers[task_problem.problem_id] = {
                "answers": proposal.answers,
                "confidence": entry.confidence,
                "explanation": entry.explanation or "来自外部 agent 的提案",
            }
        sheet["answers"] = sheet_answers
        manual_path = self._tasks.write_manual_answers(task.task_id, sheet)

        submitted = task.model_copy(
            update={
                "status": AgentTaskStatus.SUBMITTED,
                "submitted_at": self._clock.now(),
                "agent_name": name,
                "proposal_ids": tuple(proposal.id for proposal in proposals),
            }
        )
        self._tasks.save(submitted)
        return AgentSubmitResult(
            task=submitted,
            proposals=tuple(proposals),
            directory=str(self._tasks.task_dir(task_id)),
            manual_answers_path=str(manual_path),
        )

    def _get_open_task(self, task_id: str) -> AgentTask:
        task = self._tasks.get(task_id)
        if task is None:
            raise AgentHandoffError(f"找不到 agent 任务 {task_id}")
        if task.status is AgentTaskStatus.SUBMITTED:
            raise AgentHandoffError(
                f"agent 任务 {task_id} 已导入过答案；拒绝重复导入。"
                "如需继续作答请运行 yt-hw agent next 获取新任务"
            )
        if task.status is AgentTaskStatus.EXPIRED:
            raise AgentHandoffError(
                f"agent 任务 {task_id} 已失效：{task.expired_reason or '题目或状态已变化'}；"
                "请重新运行 yt-hw agent next"
            )
        if task.expires_at <= self._clock.now():
            self._expire(task, "超过任务有效期")
            raise AgentHandoffError(
                f"agent 任务 {task_id} 已过期；请重新运行 yt-hw agent next 获取新任务"
            )
        return task

    def _assert_current(self, task: AgentTask) -> tuple[ExerciseBundle, dict[str, ProblemSnapshot]]:
        bundle = self._store.get_latest_exercise(task.leaf_id)
        if bundle is None:
            self._expire(task, "本机没有该作业的题库")
            raise AgentHandoffError(
                f"agent 任务 {task.task_id} 已失效：本机没有作业题库，请重新运行 yt-hw agent next"
            )
        pairs = _open_pairs(bundle)
        current_keys = [(problem.problem_id, problem.fingerprint) for problem, _ in pairs]
        task_keys = [(problem.problem_id, problem.fingerprint) for problem in task.problems]
        problem_set_changed = current_keys != task_keys
        exercise_changed = bundle.leaf.exercise_id != task.exercise_id
        if problem_set_changed or exercise_changed:
            reason = "题目内容或待答题目集已变化"
            self._expire(task, reason)
            raise AgentHandoffError(
                f"agent 任务 {task.task_id} 已失效：{reason}；请重新运行 yt-hw agent next"
            )
        return bundle, {snapshot.problem_id: snapshot for snapshot in bundle.snapshots}

    # ---------------------------------------------------------------- helpers

    def _expire(self, task: AgentTask, reason: str) -> AgentTask:
        expired = task.model_copy(
            update={
                "status": AgentTaskStatus.EXPIRED,
                "expired_reason": reason,
            }
        )
        self._tasks.save(expired)
        return expired

    def _view(self, task: AgentTask, *, reused: bool) -> AgentTaskView:
        directory = self._tasks.task_dir(task.task_id)
        return AgentTaskView(
            task=task,
            directory=str(directory),
            prompt_path=str(directory / "prompt.md"),
            answer_path=str(directory / "answer.json"),
            manual_answers_path=str(directory / "manual_answers.json"),
            reused=reused,
        )


def _open_pairs(bundle: ExerciseBundle) -> list[tuple[Problem, ProblemSnapshot]]:
    snapshots = {snapshot.problem_id: snapshot for snapshot in bundle.snapshots}
    pairs: list[tuple[Problem, ProblemSnapshot]] = []
    for problem in bundle.problems:
        snapshot = snapshots.get(problem.problem_id)
        if (
            snapshot is not None
            and problem.type.is_objective
            and snapshot.derive_status() is ProblemStateStatus.OPEN
        ):
            pairs.append((problem, snapshot))
    return pairs


def _task_matches(
    task: AgentTask,
    bundle: ExerciseBundle,
    pairs: Sequence[tuple[Problem, ProblemSnapshot]],
) -> bool:
    if task.exercise_id != bundle.leaf.exercise_id:
        return False
    return [(problem.problem_id, problem.fingerprint) for problem, _ in pairs] == [
        (problem.problem_id, problem.fingerprint) for problem in task.problems
    ]


def _task_problem(
    problem: Problem,
    image_paths: Mapping[str, str],
) -> AgentTaskProblem:
    return AgentTaskProblem(
        problem_id=problem.problem_id,
        index=problem.ref.index,
        type=problem.type,
        type_text=problem.type_text,
        score=problem.score,
        stem=problem.stem,
        options=problem.options,
        blanks=problem.blanks,
        images=tuple(
            AgentTaskImage(
                sha256=image.sha256,
                media_type=image.media_type,
                alt=image.alt,
                path=image_paths[image.sha256],
            )
            for image in problem.images
        ),
        fingerprint=problem.fingerprint,
    )


def _render_prompt(task: AgentTask) -> str:
    title = " ".join(task.title.split())[:200] or "未命名作业"
    template = load_agent_handoff_prompt()
    return (
        template.replace("{{TASK_ID}}", task.task_id)
        .replace("{{TITLE}}", title)
        .replace("{{PROBLEM_COUNT}}", str(len(task.problems)))
    )


def _validated_agent_name(value: str | None) -> str:
    name = (value or "").strip() or _DEFAULT_AGENT_NAME
    if len(name) > 80 or any(ord(character) < 32 for character in name):
        raise AgentHandoffError("--agent-name 必须是 80 个字符以内的单行文本")
    return name


def _describe_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"]
        parts.append(f"{location}: {message}" if location else message)
    return "；".join(parts) or "字段校验失败"


def _parse_answer_document(raw_text: str, task: AgentTask) -> AgentAnswerDocument:
    try:
        raw = json.loads(raw_text.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise AgentHandoffError(
            f"answer.json 不是合法 JSON：{exc.msg}（第 {exc.lineno} 行第 {exc.colno} 列）"
        ) from exc
    try:
        document = AgentAnswerDocument.model_validate(raw)
    except ValidationError as exc:
        raise AgentHandoffError("answer.json 结构无效：" + _describe_validation_error(exc)) from exc
    if document.schema_version != AGENT_TASK_SCHEMA_VERSION:
        raise AgentHandoffError(
            f"answer.json 的 schema_version 不受支持（仅支持 {AGENT_TASK_SCHEMA_VERSION}）"
        )
    if document.task_id != task.task_id:
        raise AgentHandoffError("answer.json 的 task_id 与任务不一致")
    return document


def _validate_entries(
    task: AgentTask,
    document: AgentAnswerDocument,
    problems: Mapping[str, Problem],
) -> tuple[dict[str, AgentAnswerEntry], dict[str, AgentRefusal]]:
    answered: dict[str, AgentAnswerEntry] = {}
    refused: dict[str, AgentRefusal] = {}
    seen: set[str] = set()
    errors: list[str] = []

    for entry in document.answers:
        problem_id = entry.problem_id
        if problem_id not in problems:
            errors.append(f"未知题目 ID {problem_id!r}（不在本任务中）")
            continue
        if problem_id in seen:
            errors.append(f"题目 {problem_id} 重复出现")
            continue
        seen.add(problem_id)
        problem = problems[problem_id]
        check = check_answer_format(problem, entry.answers)
        if not check.ok:
            errors.append(
                f"题目 {problem_id} 的答案格式无效：{'；'.join(check.issues) or '未知格式问题'}"
            )
            continue
        answered[problem_id] = entry

    for refusal in document.refusals:
        problem_id = refusal.problem_id
        if problem_id not in problems:
            errors.append(f"未知题目 ID {problem_id!r}（不在本任务中）")
            continue
        if problem_id in seen:
            errors.append(f"题目 {problem_id} 重复出现")
            continue
        seen.add(problem_id)
        if not refusal.reason.strip():
            errors.append(f"题目 {problem_id} 的 refusal.reason 不能为空")
            continue
        refused[problem_id] = refusal

    missing = [problem.problem_id for problem in task.problems if problem.problem_id not in seen]
    if missing:
        errors.append("遗漏题目：" + ", ".join(missing))
    if errors:
        raise AgentHandoffError("answer.json 未通过校验：" + "；".join(errors))
    return answered, refused
