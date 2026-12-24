"""Manual answer-sheet solver with strict, validated JSON input shapes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProposalStatus
from yt_hw.domain.model.proposal import ProposalDraft, SolveRequest, SolverInfo

MANUAL_SOLVER_KIND = "manual"
MANUAL_SOLVER_NAME = "manual-answer-sheet"

_ENTRY_KEYS = frozenset({"answers", "confidence", "explanation"})


class ManualSheetError(ConfigError, ValueError):
    """The answer sheet cannot be read or does not match a supported shape."""


class _SheetEntry(BaseModel):
    """One validated answer-sheet entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    answers: list[StrictStr] = Field(min_length=1)
    # Omitted confidence keeps the historic manual-sheet default of 1.0. An
    # explicit null is different: it preserves "unknown" for agent handoff so
    # policy treats the entry as low confidence instead of auto-submitting it.
    confidence: float | None = Field(default=1.0, ge=0.0, le=1.0)
    explanation: StrictStr = "manual"


def _describe_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"]
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts) or "字段校验失败"


def _parse_entries(raw_entries: Mapping[object, object]) -> dict[str, _SheetEntry]:
    entries: dict[str, _SheetEntry] = {}
    for problem_id, value in raw_entries.items():
        if not isinstance(problem_id, str) or not problem_id:
            raise ManualSheetError("人工答案表的题目 ID 必须是非空字符串")
        raw_entry: object
        if isinstance(value, Mapping):
            raw_entry = dict(value)
        elif isinstance(value, list):
            raw_entry = {"answers": value}
        else:
            raise ManualSheetError(
                f"题目 {problem_id!r} 的答案必须是字符串列表或包含 answers 的条目对象"
            )
        try:
            entries[problem_id] = _SheetEntry.model_validate(raw_entry)
        except ValidationError as exc:
            raise ManualSheetError(
                f"题目 {problem_id!r} 的答案条目无效：{_describe_validation_error(exc)}"
            ) from exc
    return entries


def _is_direct_entry_for_answers_id(document: Mapping[object, object]) -> bool:
    """Disambiguate ``{"answers": {...}}`` wrapper vs an entry for an id named "answers"."""

    inner = document.get("answers")
    return (
        isinstance(inner, dict)
        and isinstance(inner.get("answers"), list)
        and set(inner) <= _ENTRY_KEYS
    )


def _parse_document(document: object) -> dict[str, _SheetEntry]:
    if not isinstance(document, dict):
        raise ManualSheetError("人工答案表顶层必须是 JSON 对象")
    if set(document) == {"answers"} and isinstance(document["answers"], dict):
        if _is_direct_entry_for_answers_id(document):
            return _parse_entries(document)
        return _parse_entries(document["answers"])
    return _parse_entries(document)


def _canonical_bytes(document: object) -> bytes:
    try:
        rendered = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ManualSheetError(f"人工答案表无法序列化为 JSON：{exc}") from exc
    return rendered.encode("utf-8")


def _load_sheet(sheet: str | Path | Mapping[str, object]) -> tuple[dict[str, _SheetEntry], bytes]:
    if isinstance(sheet, Mapping):
        digest_source = _canonical_bytes(sheet)
        try:
            entries = _parse_document(sheet)
        except ManualSheetError as exc:
            raise ManualSheetError(f"人工答案表格式无效：{exc}") from exc
        return entries, digest_source

    path = Path(sheet).expanduser()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ManualSheetError(f"无法读取人工答案表 {path}: {exc}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ManualSheetError(f"人工答案表 {path} 不是有效的 UTF-8 文本: {exc}") from exc
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManualSheetError(
            f"人工答案表 {path} 不是合法 JSON: {exc.msg} (第 {exc.lineno} 行第 {exc.colno} 列)"
        ) from exc
    try:
        entries = _parse_document(document)
    except ManualSheetError as exc:
        raise ManualSheetError(f"人工答案表 {path} 格式无效：{exc}") from exc
    return entries, raw


class ManualSolver:
    """Answer questions from a local JSON answer sheet.

    Accepted shapes:

    - ``{"answers": {"<problem_id>": ["A"]}}``
    - ``{"<problem_id>": ["A"]}``
    - ``{"<problem_id>": {"answers": ["A"], "confidence": 0.99, "explanation": "..."}}``

    The short list form may also be used inside the ``answers`` wrapper. Answers are
    returned exactly as written; type-specific validation belongs to the application.
    Omitting ``confidence`` defaults to 1.0 for a hand-written sheet; explicitly setting
    it to ``null`` preserves an unknown confidence and triggers the low-confidence gate.
    """

    def __init__(self, sheet: str | Path | Mapping[str, object]) -> None:
        entries, digest_source = _load_sheet(sheet)
        self._entries = entries
        self._evidence_ref = f"answer-file:{hashlib.sha256(digest_source).hexdigest()[:12]}"
        self._info = SolverInfo(kind=MANUAL_SOLVER_KIND, name=MANUAL_SOLVER_NAME)

    @property
    def info(self) -> SolverInfo:
        """Identity recorded on proposals produced by this solver."""

        return self._info

    def propose(self, request: SolveRequest) -> ProposalDraft:
        """Return the sheet entry for the problem, or a REFUSED draft when absent."""

        problem_id = request.problem.problem_id
        entry = self._entries.get(problem_id)
        if entry is None:
            return ProposalDraft(
                status=ProposalStatus.REFUSED,
                failure_reason=f"人工答案表中没有题目 {problem_id} 的答案",
                evidence_refs=[self._evidence_ref],
            )
        return ProposalDraft(
            status=ProposalStatus.READY,
            answers=list(entry.answers),
            confidence=entry.confidence,
            explanation=entry.explanation,
            evidence_refs=[self._evidence_ref],
        )
