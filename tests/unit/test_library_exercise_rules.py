from __future__ import annotations

from typing import Any, cast

import pytest
from tests.library_samples import load_library_fixture

from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryOfficialKey,
    LibraryOfficialKeyKind,
    LibraryProblemType,
)
from yt_hw.domain.rules.library import classify_official_key, classify_problem_type


def _decide(
    raw_type: object,
    user: dict[str, Any],
    *,
    expected_blanks: int = 1,
) -> tuple[LibraryProblemType, LibraryAnswerKeyStatus, LibraryOfficialKey | None]:
    ptype = classify_problem_type(raw_type)
    kwargs: dict[str, Any] = {
        "count": user.get("count"),
        "my_count": user.get("my_count"),
        "is_right": user.get("is_right"),
        "is_show_answer": user.get("is_show_answer"),
        "expected_blanks": expected_blanks,
    }
    if "answer" in user:
        kwargs["official_answer"] = user["answer"]
    if "answers" in user:
        kwargs["official_fill_answers"] = user["answers"]
    decision = classify_official_key(ptype, **kwargs)
    return ptype, decision.status, decision.key


def test_problem_type_names_are_conservative() -> None:
    assert classify_problem_type("Judgement") is LibraryProblemType.JUDGEMENT
    assert classify_problem_type("judgment") is LibraryProblemType.JUDGEMENT
    assert classify_problem_type("SingleChoice") is LibraryProblemType.SINGLE_CHOICE
    assert classify_problem_type("FillBlank") is LibraryProblemType.FILL_BLANK
    assert classify_problem_type("ShortAnswer") is LibraryProblemType.SUBJECTIVE
    assert classify_problem_type("MultipleChoice") is LibraryProblemType.UNKNOWN
    assert classify_problem_type(None) is LibraryProblemType.UNKNOWN
    assert classify_problem_type(4) is LibraryProblemType.UNKNOWN


def test_m0_matrix_separates_official_fields_from_personal_attempts() -> None:
    fixture = load_library_fixture("exercise_answer_fields.json")
    cases = {
        cast("dict[str, Any]", case)["case"]: cast("dict[str, Any]", case)
        for case in cast("list[object]", fixture["cases"])
    }
    judgement = cases["judgement_correct"]
    _, status, key = _decide(judgement["content"]["Type"], judgement["user"])
    assert status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert key is not None
    assert key.kind is LibraryOfficialKeyKind.SELECTION_VALUES
    assert key.values == ("true",)

    single = cases["singlechoice_correct"]
    _, status, key = _decide(single["content"]["Type"], single["user"])
    assert status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert key is not None
    assert key.kind is LibraryOfficialKeyKind.SELECTION_VALUES
    assert key.values == ("B",)

    fill_correct = cases["fillblank_correct"]
    _, status, key = _decide(
        fill_correct["content"]["Type"], fill_correct["user"], expected_blanks=2
    )
    assert status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert key is not None
    assert key.kind is LibraryOfficialKeyKind.FILL_BLANKS
    assert [blank.number for blank in key.blanks] == [1, 2]
    assert [blank.accepted for blank in key.blanks] == [
        ("SELECT",),
        ("FROM",),
    ]

    revealed = cases["fillblank_wrong_exhausted_revealed"]
    _, status, key = _decide(revealed["content"]["Type"], revealed["user"], expected_blanks=1)
    assert status is LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED
    assert key is not None
    assert status.is_revealed_after_exhaustion
    assert status.has_official_key
    assert key.blanks[0].accepted == (
        "SYNTHETIC_OFFICIAL",
        "ACCEPTED_ALTERNATIVE",
    )
    assert all("SYNTHETIC_WRONG_ATTEMPT" not in value for value in key.blanks[0].accepted)

    remaining = cases["fillblank_wrong_remaining_no_reveal"]
    _, status, key = _decide(remaining["content"]["Type"], remaining["user"], expected_blanks=1)
    assert status is LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING
    assert key is None

    subjective = cases["shortanswer_wrong_has_no_key"]
    _, status, key = _decide(subjective["content"]["Type"], subjective["user"])
    assert status is LibraryAnswerKeyStatus.UNSUPPORTED_SUBJECTIVE
    assert key is None

    unattempted = cases["unattempted"]
    _, status, key = _decide(unattempted["content"]["Type"], unattempted["user"], expected_blanks=1)
    assert status is LibraryAnswerKeyStatus.MISSING_UNATTEMPTED
    assert key is None


def test_missing_show_flag_never_exposes_answer_bearing_fields() -> None:
    absent: dict[str, Any] = {
        "count": 1,
        "my_count": 1,
        "is_right": True,
        "answer": ["A"],
    }
    _, status, key = _decide("SingleChoice", absent)
    assert status is LibraryAnswerKeyStatus.MISSING_NOT_REVEALED and key is None

    hidden = {**absent, "is_show_answer": False}
    _, status, key = _decide("SingleChoice", hidden)
    assert status is LibraryAnswerKeyStatus.MISSING_NOT_REVEALED and key is None

    wrong_exhausted_hidden: dict[str, Any] = {
        "count": 2,
        "my_count": 2,
        "is_right": False,
        "is_show_answer": False,
        "answers": {"1": ["HIDDEN_KEY"]},
    }
    _, status, key = _decide("FillBlank", wrong_exhausted_hidden)
    assert status is LibraryAnswerKeyStatus.MISSING_EXHAUSTED_UNREVEALED
    assert key is None


def test_wrong_with_remaining_attempts_ignores_answer_like_payloads() -> None:
    user: dict[str, Any] = {
        "count": 3,
        "my_count": 1,
        "is_right": False,
        "is_show_answer": True,
        "answers": {"1": ["SHOULD_NOT_BE_USED"]},
        "my_answers": {"1": {"answer": "PERSONAL", "is_right": False}},
    }
    _, status, key = _decide("FillBlank", user)
    assert status is LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING
    assert key is None


@pytest.mark.parametrize(
    ("raw_type", "user"),
    [
        (
            "Judgement",
            {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answer": [],
            },
        ),
        (
            "SingleChoice",
            {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answer": ["A", 2],
            },
        ),
        (
            "FillBlank",
            {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answers": {"1": ["ok"], "2": ["extra"]},
            },
        ),
        (
            "FillBlank",
            {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answers": {"1": []},
            },
        ),
        (
            "FillBlank",
            {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answers": {"01": ["bad-key"]},
            },
        ),
    ],
)
def test_malformed_official_payloads_are_recorded_without_key(
    raw_type: str, user: dict[str, Any]
) -> None:
    _, status, key = _decide(raw_type, user)
    assert status is LibraryAnswerKeyStatus.MALFORMED_OFFICIAL_KEY
    assert key is None


def test_fields_for_other_problem_types_are_never_fallbacks() -> None:
    user: dict[str, Any] = {
        "count": 1,
        "my_count": 1,
        "is_right": True,
        "is_show_answer": True,
        "answer": ["A"],
        "answers": "wrong-field-must-not-be-read",
    }
    _, status, key = _decide("SingleChoice", user)
    assert status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert key is not None and key.values == ("A",)

    fill_user = {key: value for key, value in user.items() if key != "answers"}
    _, status, key = _decide("FillBlank", fill_user)
    assert status is LibraryAnswerKeyStatus.MISSING_RIGHT_NO_KEY
    assert key is None


@pytest.mark.parametrize(
    "user",
    [
        {"count": 0, "my_count": 0, "is_right": True, "is_show_answer": True, "answer": ["A"]},
        {"count": 2, "my_count": 3, "is_right": True, "is_show_answer": True, "answer": ["A"]},
        {"count": "2", "my_count": 1, "is_right": True, "is_show_answer": True, "answer": ["A"]},
        {"count": 2, "my_count": 0, "is_right": True, "is_show_answer": True, "answer": ["A"]},
        {"count": 2, "my_count": 1, "is_right": None, "is_show_answer": True, "answer": ["A"]},
    ],
)
def test_invalid_or_inconsistent_status_does_not_produce_key(
    user: dict[str, Any],
) -> None:
    _, status, key = _decide("SingleChoice", user)
    assert status is LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN
    assert key is None


def test_missing_official_fields_get_specific_missing_statuses() -> None:
    right_no_key: dict[str, Any] = {
        "count": 2,
        "my_count": 1,
        "is_right": True,
        "is_show_answer": True,
        "my_answer": ["A"],
    }
    _, status, key = _decide("SingleChoice", right_no_key)
    assert status is LibraryAnswerKeyStatus.MISSING_RIGHT_NO_KEY and key is None

    exhausted_no_key: dict[str, Any] = {
        "count": 2,
        "my_count": 2,
        "is_right": False,
        "is_show_answer": True,
        "my_answers": {"1": {"answer": "PERSONAL", "is_right": False}},
    }
    _, status, key = _decide("FillBlank", exhausted_no_key)
    assert status is LibraryAnswerKeyStatus.MISSING_REVEALED_NO_KEY and key is None


def test_unknown_problem_types_never_get_keys_even_with_answer_fields() -> None:
    for raw_type in ("MultipleChoice", "Matching", None, 99):
        ptype = classify_problem_type(raw_type)
        decision = classify_official_key(
            ptype,
            count=1,
            my_count=1,
            is_right=True,
            is_show_answer=True,
            official_answer=["A"],
        )
        assert ptype is LibraryProblemType.UNKNOWN
        assert decision.status is LibraryAnswerKeyStatus.UNSUPPORTED_TYPE
        assert decision.key is None


def test_platform_unlimited_attempt_marker_is_not_invalid_or_exhausted() -> None:
    right_user: dict[str, Any] = {
        "count": -1,
        "my_count": 4,
        "is_right": True,
        "is_show_answer": True,
        "answer": ["A"],
        "my_answer": ["A"],
    }
    _, status, key = _decide("SingleChoice", right_user)
    assert status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert key is not None and key.values == ("A",)

    wrong_revealed_flag: dict[str, Any] = {
        "count": -1,
        "my_count": 4,
        "is_right": False,
        "is_show_answer": True,
        "answers": {"1": ["MUST_NOT_BECOME_KEY"]},
    }
    _, status, key = _decide("FillBlank", wrong_revealed_flag)
    assert status is LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING
    assert key is None

    invalid_negative: dict[str, Any] = {**right_user, "count": -2}
    _, status, key = _decide("SingleChoice", invalid_negative)
    assert status is LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN
    assert key is None
