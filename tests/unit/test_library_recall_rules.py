from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.library import (
    LibraryAcceptedBlank,
    LibraryAnswerKeyStatus,
    LibraryExerciseBlank,
    LibraryExerciseOption,
    LibraryExerciseProblem,
    LibraryOfficialKey,
    LibraryOfficialKeyKind,
    LibraryProblemType,
    LibraryRecallAttempt,
)
from yt_hw.domain.rules.library import (
    LIBRARY_RECALL_GRADER_VERSION,
    grade_recall_response,
    recall_schedule,
)

T0 = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


def _judgement(*, key: bool = True) -> LibraryExerciseProblem:
    return LibraryExerciseProblem(
        exercise_key="900001:91100004",
        problem_id="97000101",
        ordinal=1,
        problem_index=1,
        problem_type=LibraryProblemType.JUDGEMENT,
        type_text="判断题",
        options=(
            LibraryExerciseOption(key="true", text="正确"),
            LibraryExerciseOption(key="false", text="错误"),
        ),
        answer_status=LibraryAnswerKeyStatus.AVAILABLE_CORRECT,
        official_key=(
            LibraryOfficialKey(
                kind=LibraryOfficialKeyKind.SELECTION_VALUES,
                values=("true",),
            )
            if key
            else None
        ),
    )


def _single() -> LibraryExerciseProblem:
    return LibraryExerciseProblem(
        exercise_key="900001:91100004",
        problem_id="97000102",
        ordinal=2,
        problem_index=2,
        problem_type=LibraryProblemType.SINGLE_CHOICE,
        type_text="单选题",
        options=(
            LibraryExerciseOption(key="A", text="甲"),
            LibraryExerciseOption(key="B", text="乙"),
        ),
        answer_status=LibraryAnswerKeyStatus.AVAILABLE_CORRECT,
        official_key=LibraryOfficialKey(
            kind=LibraryOfficialKeyKind.SELECTION_VALUES,
            values=("B",),
        ),
    )


def _fill() -> LibraryExerciseProblem:
    return LibraryExerciseProblem(
        exercise_key="900001:91100004",
        problem_id="97000103",
        ordinal=3,
        problem_index=3,
        problem_type=LibraryProblemType.FILL_BLANK,
        type_text="填空题",
        blanks=(
            LibraryExerciseBlank(number=1, case_sensitive=True),
            LibraryExerciseBlank(number=2, case_sensitive=False),
        ),
        answer_status=LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED,
        official_key=LibraryOfficialKey(
            kind=LibraryOfficialKeyKind.FILL_BLANKS,
            blanks=(
                LibraryAcceptedBlank(number=1, accepted=("Case", "ALT")),
                LibraryAcceptedBlank(number=2, accepted=("MiXeD",)),
            ),
        ),
    )


def test_recall_grades_judgement_and_choice_only_from_official_alternatives() -> None:
    judgement = _judgement()
    for response in ("true", "TRUE", "正确", "对", "是", "1"):
        assert grade_recall_response(judgement, [response]) is True
    for response in ("false", "错误", "错", "否", "0", "", "maybe"):
        assert grade_recall_response(judgement, [response]) is False

    single = _single()
    for response in ("B", "b", "乙"):
        assert grade_recall_response(single, [response]) is True
    for response in ("A", "甲", "C", "", "maybe"):
        assert grade_recall_response(single, [response]) is False
    assert grade_recall_response(single, [" 乙 "]) is True
    with pytest.raises(ConfigError, match="一个 --answer"):
        grade_recall_response(single, ["B", "B"])
    with pytest.raises(ConfigError, match="没有可评分"):
        grade_recall_response(_judgement(key=False), ["true"])


def test_recall_fill_grades_blank_order_case_and_space_rules() -> None:
    fill = _fill()
    assert grade_recall_response(fill, ["Case", "mixed"]) is True
    assert grade_recall_response(fill, ["ALT", "  MIXED  "]) is True
    assert grade_recall_response(fill, ["case", "mixed"]) is False
    assert grade_recall_response(fill, ["Case", "wrong"]) is False
    assert grade_recall_response(fill, ["Case", ""]) is False
    with pytest.raises(ConfigError, match="需要 2 个 --answer"):
        grade_recall_response(fill, ["Case"])
    with pytest.raises(ConfigError, match="需要 2 个 --answer"):
        grade_recall_response(fill, ["Case", "mixed", "extra"])


def _attempt(number: int, answered_at: datetime, is_correct: bool) -> LibraryRecallAttempt:
    return LibraryRecallAttempt(
        attempt_id=f"attempt-{number}",
        review_id="900001:91100004#97000101",
        classroom_id="900001",
        exercise_key="900001:91100004",
        problem_id="97000101",
        answered_at=answered_at,
        response=("true",),
        is_correct=is_correct,
        official_evidence_id="evidence",
        grader_version=LIBRARY_RECALL_GRADER_VERSION,
    )


def test_recall_schedule_is_derived_from_append_only_attempts() -> None:
    assert recall_schedule([]).next_due_at is None
    assert recall_schedule([]).is_due(T0) is True

    wrong = _attempt(1, T0, False)
    schedule = recall_schedule([wrong])
    assert schedule.attempt_count == 1 and schedule.streak == 0
    assert schedule.last_answered_at == T0 and schedule.last_correct is False
    assert schedule.next_due_at == T0 + timedelta(minutes=10)
    assert schedule.is_due(T0 + timedelta(minutes=9)) is False
    assert schedule.is_due(T0 + timedelta(minutes=10)) is True

    attempts: list[LibraryRecallAttempt] = []
    at = T0
    for index, days in enumerate((1, 3, 7, 14, 30, 60, 90, 90), start=1):
        attempts.append(_attempt(index, at, True))
        schedule = recall_schedule(attempts)
        assert schedule.streak == index
        assert schedule.next_due_at == at + timedelta(days=days)
        at = at + timedelta(days=days)

    reset = _attempt(99, at + timedelta(days=1), False)
    after_reset = recall_schedule([*attempts, reset])
    assert after_reset.streak == 0 and after_reset.last_correct is False
    assert after_reset.next_due_at == reset.answered_at + timedelta(minutes=10)

    # Input order from storage is not trusted; the schedule sorts by answer time.
    assert recall_schedule([reset, *reversed(attempts)]).next_due_at == (
        reset.answered_at + timedelta(minutes=10)
    )
