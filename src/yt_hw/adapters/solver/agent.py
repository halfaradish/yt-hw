"""Strict local answer-sheet solver for an agent that drives the CLI itself.

The agent writes this file; it is not a provider driver and makes no network
calls. A question is only proposed as READY when the answer's fingerprint still
matches the freshly fetched problem. Issues in one entry stay local to that
question instead of blocking other questions in the same run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
)

from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProposalStatus
from yt_hw.domain.model.proposal import ProposalDraft, SolveRequest, SolverInfo

AGENT_SOLVER_KIND = "agent"
AGENT_SOLVER_NAME = "agent-answer-sheet"
_SCHEMA_VERSION = 1
_TOP_LEVEL_KEYS = frozenset({"schema_version", "answers", "refusals"})


class AgentSheetError(ConfigError, ValueError):
    """The agent answer sheet is unreadable or its top-level shape is invalid."""


class _AnswerEntry(BaseModel):
    """One per-question entry. Validation problems are attributed to this ID."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    problem_id: StrictStr
    fingerprint: StrictStr
    answers: list[StrictStr]
    confidence: StrictFloat | StrictInt | None = Field(default=None, ge=0.0, le=1.0)
    explanation: StrictStr = ""


class _RefusalEntry(BaseModel):
    """One refusal. Validation problems are attributed to this ID."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    problem_id: StrictStr
    reason: StrictStr


def _describe_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"]
        parts.append(f"{location}: {message}" if location else message)
    return "；".join(parts) or "字段校验失败"


def _canonical_bytes(document: Mapping[str, object]) -> bytes:
    try:
        rendered = json.dumps(
            dict(document),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise AgentSheetError(f"agent 答案单无法序列化为 JSON：{exc}") from exc
    return rendered.encode("utf-8")


def _load_document(sheet: str | Path | Mapping[str, object]) -> tuple[object, bytes, str]:
    if isinstance(sheet, Mapping):
        raw = _canonical_bytes(sheet)
        try:
            return json.loads(raw.decode("utf-8")), raw, "agent 答案单"
        except json.JSONDecodeError as exc:
            raise AgentSheetError(f"agent 答案单不是合法 JSON：{exc.msg}") from exc

    path = Path(sheet).expanduser()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AgentSheetError(f"无法读取 agent 答案单 {path}: {exc}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AgentSheetError(f"agent 答案单 {path} 不是有效的 UTF-8 文本: {exc}") from exc
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AgentSheetError(
            f"agent 答案单 {path} 不是合法 JSON: {exc.msg}（第 {exc.lineno} 行第 {exc.colno} 列）"
        ) from exc
    return document, raw, str(path)


def _parse_entries(
    document: object,
) -> tuple[
    dict[str, _AnswerEntry],
    dict[str, _RefusalEntry],
    dict[str, str],
]:
    if not isinstance(document, dict):
        raise AgentSheetError("agent 答案单顶层必须是 JSON 对象")
    unknown = sorted(str(key) for key in document if key not in _TOP_LEVEL_KEYS)
    if unknown:
        raise AgentSheetError("agent 答案单顶层包含未知字段：" + ", ".join(unknown))
    if "schema_version" not in document:
        raise AgentSheetError("agent 答案单缺少 schema_version")
    version = document["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise AgentSheetError("agent 答案单的 schema_version 必须是整数")
    if version != _SCHEMA_VERSION:
        raise AgentSheetError(f"agent 答案单的 schema_version 不受支持（仅支持 {_SCHEMA_VERSION}）")
    raw_answers = document.get("answers", [])
    raw_refusals = document.get("refusals", [])
    if not isinstance(raw_answers, list):
        raise AgentSheetError("agent 答案单的 answers 必须是数组")
    if not isinstance(raw_refusals, list):
        raise AgentSheetError("agent 答案单的 refusals 必须是数组")

    answers: dict[str, _AnswerEntry] = {}
    refusals: dict[str, _RefusalEntry] = {}
    invalid: dict[str, str] = {}
    seen: set[str] = set()
    for group, raw_items in (("answers", raw_answers), ("refusals", raw_refusals)):
        for index, raw_item in enumerate(raw_items):
            if not isinstance(raw_item, dict):
                raise AgentSheetError(f"agent 答案单的 {group}[{index}] 必须是对象")
            problem_id = raw_item.get("problem_id")
            if not isinstance(problem_id, str) or not problem_id.strip():
                raise AgentSheetError(
                    f"agent 答案单的 {group}[{index}].problem_id 必须是非空字符串"
                )
            if problem_id in seen:
                raise AgentSheetError(f"题目 {problem_id!r} 在 agent 答案单中重复出现")
            seen.add(problem_id)
            try:
                if group == "answers":
                    entry = _AnswerEntry.model_validate(raw_item)
                    if not entry.fingerprint.strip():
                        invalid[problem_id] = "fingerprint 不能为空"
                    else:
                        answers[problem_id] = entry
                else:
                    refusal = _RefusalEntry.model_validate(raw_item)
                    if not refusal.reason.strip():
                        invalid[problem_id] = "refusal.reason 不能为空"
                    else:
                        refusals[problem_id] = refusal
            except ValidationError as exc:
                invalid[problem_id] = _describe_validation_error(exc)
    return answers, refusals, invalid


class AgentAnswerSolver:
    """Read the agent's strict answer file and expose it through ``AnswerSolver``."""

    def __init__(self, sheet: str | Path | Mapping[str, object]) -> None:
        document, raw, source = _load_document(sheet)
        try:
            answers, refusals, invalid = _parse_entries(document)
        except AgentSheetError as exc:
            raise AgentSheetError(f"{source} 格式无效：{exc}") from exc
        self._answers = answers
        self._refusals = refusals
        self._invalid = invalid
        self._evidence_ref = f"answer-file:{hashlib.sha256(raw).hexdigest()[:12]}"
        self._info = SolverInfo(kind=AGENT_SOLVER_KIND, name=AGENT_SOLVER_NAME)

    @property
    def info(self) -> SolverInfo:
        """Identity recorded on proposals produced from this answer file."""

        return self._info

    def propose(self, request: SolveRequest) -> ProposalDraft:
        """Answer one problem, refusing stale, invalid or uncovered entries."""

        problem = request.problem
        problem_id = problem.problem_id
        evidence = [self._evidence_ref]
        invalid = self._invalid.get(problem_id)
        if invalid is not None:
            return ProposalDraft(
                status=ProposalStatus.FAILED,
                failure_reason=f"题目 {problem_id} 的 agent 答案条目无效：{invalid}",
                evidence_refs=evidence,
            )
        entry = self._answers.get(problem_id)
        if entry is not None:
            if entry.fingerprint != problem.fingerprint:
                return ProposalDraft(
                    status=ProposalStatus.FAILED,
                    failure_reason=(
                        f"题目 {problem_id} 的 fingerprint 与当前题目不一致（题目可能已更新），"
                        "请重新运行 yt-hw questions 后作答"
                    ),
                    evidence_refs=evidence,
                )
            return ProposalDraft(
                status=ProposalStatus.READY,
                answers=list(entry.answers),
                confidence=(float(entry.confidence) if entry.confidence is not None else None),
                explanation=entry.explanation,
                evidence_refs=evidence,
            )
        refusal = self._refusals.get(problem_id)
        if refusal is not None:
            return ProposalDraft(
                status=ProposalStatus.REFUSED,
                failure_reason=f"agent 拒答：{refusal.reason.strip()}",
                evidence_refs=evidence,
            )
        return ProposalDraft(
            status=ProposalStatus.FAILED,
            failure_reason=(f"agent 答案单未覆盖题目 {problem_id}；请回答或明确写入 refusals"),
            evidence_refs=evidence,
        )
