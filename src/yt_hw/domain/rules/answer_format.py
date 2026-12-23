"""Answer normalization and strict local validation before any network write."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass

from yt_hw.domain.errors import AnswerValidationError
from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Problem


@dataclass(frozen=True, slots=True)
class AnswerFormatResult:
    """Canonical answers when valid, otherwise a list of human-readable issues."""

    normalized: list[str] | None
    issues: list[str]

    @property
    def ok(self) -> bool:
        return not self.issues and self.normalized is not None


def _result(issues: list[str], normalized: list[str] | None = None) -> AnswerFormatResult:
    return AnswerFormatResult(normalized=normalized if not issues else None, issues=issues)


def check_answer_format(problem: Problem, answers: Sequence[str] | None) -> AnswerFormatResult:
    """Validate answer shape, count, option range and canonical spelling."""

    qtype = problem.type
    if not qtype.is_objective:
        return _result([f"不支持的题型: {qtype.value}"])
    if answers is None:
        return _result(["缺少答案"])
    if any(not isinstance(item, str) for item in answers):
        return _result(["答案必须全部是字符串"])

    if qtype is QuestionType.SINGLE:
        if len(answers) != 1:
            return _result(["单选题必须且只能有 1 个选项"])
        value = answers[0].strip().upper()
        valid_keys = {option.key.strip().upper() for option in problem.options}
        if not value:
            return _result(["答案不能为空"])
        if value not in valid_keys:
            return _result([f"选项 {value!r} 不在本题候选中"])
        return _result([], [value])

    if qtype is QuestionType.MULTIPLE:
        if not answers:
            return _result(["多选题至少需要 1 个选项"])
        values = [item.strip().upper() for item in answers]
        if any(not item for item in values):
            return _result(["选项不能为空"])
        valid_keys = {option.key.strip().upper() for option in problem.options}
        invalid = sorted(set(values) - valid_keys)
        if invalid:
            return _result([f"选项 {', '.join(invalid)} 不在本题候选中"])
        if len(set(values)) != len(values):
            return _result(["多选题选项不能重复"])
        return _result([], sorted(values))

    if qtype is QuestionType.JUDGE:
        if len(answers) != 1:
            return _result(["判断题必须且只能有 1 个答案"])
        value = answers[0].strip().lower()
        if value not in {"true", "false"}:
            return _result(["判断题答案必须是 'true' 或 'false'"])
        return _result([], [value])

    if qtype is QuestionType.FILL:
        if not problem.blanks:
            return _result(["填空题元数据缺少空位信息"])
        if len(answers) != len(problem.blanks):
            return _result([f"填空题需要 {len(problem.blanks)} 个答案，实际得到 {len(answers)} 个"])
        values = [item.strip() for item in answers]
        if any(not item for item in values):
            return _result(["填空题答案不能为空"])
        return _result([], values)

    return _result([f"不支持的题型: {qtype.value}"])


def normalize_answers(problem: Problem, answers: Sequence[str] | None) -> list[str]:
    """Return canonical answers or raise :class:`AnswerValidationError`."""

    result = check_answer_format(problem, answers)
    if not result.ok or result.normalized is None:
        raise AnswerValidationError("；".join(result.issues))
    return result.normalized


def answers_hash(problem_id: str, answers: Sequence[str]) -> str:
    """Hash the exact normalized answer tuple; a human approval binds to this."""

    payload = {"problem_id": problem_id, "answers": list(answers)}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
