"""Pure domain-to-Yuketang submission payload construction."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.rules.answer_format import normalize_answers


def _platform_id(value: str) -> int | str:
    """The web client sends numeric IDs as JSON numbers; keep non-numeric IDs intact."""

    return int(value) if value.isdigit() else value


def build_problem_apply_payload(
    classroom_id: str,
    problem: Problem,
    answers: Sequence[str],
) -> dict[str, Any]:
    """Build the exact JSON body for ``problem_apply`` from canonical answers."""

    canonical = normalize_answers(problem, answers)
    base: dict[str, Any] = {
        "classroom_id": _platform_id(classroom_id),
        "problem_id": _platform_id(problem.problem_id),
    }
    if problem.type is QuestionType.FILL:
        base["answers"] = {str(index): value for index, value in enumerate(canonical, start=1)}
    else:
        base["answer"] = list(canonical)
    return base
