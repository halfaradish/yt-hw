from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.library_exercise_samples import (
    FONT_URL,
    IMAGE_URL_ONE,
    IMAGE_URL_TWO,
    READABLE_TEXT,
    exercise_problems,
    exercise_raw,
    readable_exercise_raw,
)

from yt_hw.adapters.library_extract import OfflineLibraryExtractor
from yt_hw.application.ports.library import ExerciseExtraction
from yt_hw.domain.errors import GatewayError
from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryOfficialKeyKind,
    LibraryProblemType,
)
from yt_hw.domain.rules.library import LIBRARY_EXERCISE_VERSION

_OBSERVED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
_FONT_BYTES = (
    Path(__file__).parents[1] / "fixtures" / "fonts" / "obfuscated_sample.ttf"
).read_bytes()


def _parse(
    raw: bytes | None = None,
    *,
    raw_sha: str = "a" * 64,
    observed_at: datetime = _OBSERVED,
    font_bytes: bytes | None = None,
) -> ExerciseExtraction:
    extractor = OfflineLibraryExtractor()
    return extractor.parse_exercise(
        raw if raw is not None else exercise_raw(),
        classroom_id="900001",
        node_id="91100004",
        exercise_id="95000001",
        sku_id="200002",
        title="合成传统练习",
        raw_sha=raw_sha,
        observed_at=observed_at,
        font_bytes=font_bytes,
    )


def test_exercise_parser_separates_official_keys_history_and_counts() -> None:
    parsed = _parse()
    exercise = parsed.exercise
    assert exercise.exercise_key == "900001:91100004"
    assert exercise.title == "合成传统练习"
    assert exercise.raw_sha == "a" * 64
    assert exercise.extractor_version == LIBRARY_EXERCISE_VERSION
    assert exercise.observed_at == _OBSERVED
    assert (
        exercise.problem_count,
        exercise.objective_count,
        exercise.official_key_count,
        exercise.revealed_key_count,
        exercise.missing_key_count,
        exercise.subjective_count,
        exercise.unknown_count,
        exercise.malformed_key_count,
    ) == (5, 4, 3, 1, 1, 1, 0, 0)
    assert len(parsed.problems) == 5
    assert len(parsed.evidence) == 3

    judgement, single, revealed_fill, missing_fill, subjective = parsed.problems
    assert judgement.problem_id == "97000101"
    assert judgement.problem_type is LibraryProblemType.JUDGEMENT
    assert judgement.answer_status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert judgement.official_key is not None
    assert judgement.official_key.kind is LibraryOfficialKeyKind.SELECTION_VALUES
    assert judgement.official_key.values == ("true",)
    assert judgement.is_right is True and judgement.is_show_answer is True
    assert judgement.max_attempts == 3 and judgement.attempts_used == 1
    assert judgement.attempt_history.selected_answers == ("true",)
    assert [option.key for option in judgement.options] == ["true", "false"]
    assert judgement.prompt == "合成判断 [图片]\n[动态字体]"
    dumped_problem = judgement.model_dump_json()
    assert "secret-signed-image" not in dumped_problem
    assert "CIPHER_SECRET" not in dumped_problem
    assert "images.example.invalid" not in dumped_problem

    assert single.problem_id == "97000102"
    assert single.problem_type is LibraryProblemType.SINGLE_CHOICE
    assert single.official_key is not None and single.official_key.values == ("B",)
    assert single.attempt_history.selected_answers == ("B",)

    assert revealed_fill.problem_id == "97000103"
    assert revealed_fill.problem_type is LibraryProblemType.FILL_BLANK
    assert revealed_fill.answer_status is LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED
    assert revealed_fill.official_key is not None
    assert revealed_fill.official_key.kind is LibraryOfficialKeyKind.FILL_BLANKS
    assert [blank.number for blank in revealed_fill.blanks] == [1, 2]
    assert [blank.accepted for blank in revealed_fill.official_key.blanks] == [
        ("SYNTHETIC_OFFICIAL_ONE", "ACCEPTED_ALT_ONE"),
        ("SYNTHETIC_OFFICIAL_TWO",),
    ]
    assert revealed_fill.official_evidence_id is not None
    official_json = revealed_fill.official_key.model_dump_json()
    assert "SYNTHETIC_WRONG_ATTEMPT" not in official_json
    assert revealed_fill.attempt_history.blank_answers[0].number == 1
    assert revealed_fill.attempt_history.blank_answers[0].answer == "SYNTHETIC_WRONG_ATTEMPT"
    assert revealed_fill.attempt_history.blank_answers[0].is_right is False
    assert revealed_fill.attempt_history.blank_answers[1].is_right is True
    assert "ACCEPTED_ALT_ONE" not in revealed_fill.attempt_history.model_dump_json()

    assert missing_fill.problem_id == "97000104"
    assert missing_fill.answer_status is LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING
    assert missing_fill.official_key is None
    assert missing_fill.official_evidence_id is None
    assert missing_fill.attempt_history.blank_answers[0].answer == ("SYNTHETIC_WRONG_REMAINING")

    assert subjective.problem_id == "97000105"
    assert subjective.problem_type is LibraryProblemType.SUBJECTIVE
    assert subjective.answer_status is LibraryAnswerKeyStatus.UNSUPPORTED_SUBJECTIVE
    assert subjective.official_key is None
    assert subjective.attempt_history.subjective_answer == ("SYNTHETIC_SUBJECTIVE_ATTEMPT")
    history_json = subjective.attempt_history.model_dump_json()
    assert "SHOULD_NOT_BE_COPIED" not in history_json
    assert "oSubject" not in history_json


def test_official_evidence_is_bound_to_key_and_ignores_history_changes() -> None:
    first = _parse()
    changed = copy.deepcopy(exercise_problems())
    changed_users = changed[0]["user"]
    assert isinstance(changed_users, dict)
    changed_users["my_answer"] = ["false"]
    changed_users["my_count"] = 2
    changed_users["is_right"] = True
    second = _parse(
        exercise_raw(changed),
        raw_sha="b" * 64,
        observed_at=datetime(2026, 2, 3, tzinfo=UTC),
    )
    first_ids = [item.evidence_id for item in first.evidence]
    second_ids = [item.evidence_id for item in second.evidence]
    assert first_ids == second_ids
    assert len(set(first_ids)) == 3
    assert first.evidence[0].raw_sha == "a" * 64
    assert second.evidence[0].raw_sha == "b" * 64
    assert first.evidence[0].official_key.values == ("true",)

    changed_key = copy.deepcopy(exercise_problems())
    changed_key_user = changed_key[0]["user"]
    assert isinstance(changed_key_user, dict)
    changed_key_user["answer"] = ["false"]
    third = _parse(exercise_raw(changed_key))
    assert third.evidence[0].evidence_id != first.evidence[0].evidence_id
    assert third.evidence[0].official_key.values == ("false",)


def test_unlimited_attempt_marker_preserves_official_key_without_fake_quota() -> None:
    problems = copy.deepcopy(exercise_problems())
    user = problems[0]["user"]
    assert isinstance(user, dict)
    user["count"] = -1
    user["my_count"] = 4
    parsed = _parse(exercise_raw(problems))
    problem = parsed.problems[0]
    assert problem.answer_status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
    assert problem.max_attempts is None
    assert problem.attempts_used == 4
    assert problem.official_key is not None
    assert problem.official_key.values == ("true",)


def test_unknown_personal_feedback_structures_are_not_copied_to_history() -> None:
    problems = copy.deepcopy(exercise_problems())
    fill_user = problems[2]["user"]
    assert isinstance(fill_user, dict)
    my_answers = fill_user["my_answers"]
    assert isinstance(my_answers, dict)
    my_answers["1"] = {
        "answer": {"nested": "PRIVATE_MUST_NOT_COPY"},
        "is_right": False,
    }
    parsed = _parse(exercise_raw(problems))
    history = parsed.problems[2].attempt_history
    assert [item.number for item in history.blank_answers] == [2]
    assert "PRIVATE_MUST_NOT_COPY" not in history.model_dump_json()
    assert parsed.problems[2].official_key is not None


def test_unknown_or_malformed_entries_are_explicit_and_missing_ids_fail_closed() -> None:
    problems = exercise_problems()
    problems.append(
        {
            "problem_id": 97000106,
            "index": 6,
            "content": {
                "Type": "MultipleChoice",
                "TypeText": "多选（未验证）",
                "Body": "<p>合成未验证题型</p>",
            },
            "user": {
                "count": 1,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answer": ["A", "B"],
            },
        }
    )
    parsed = _parse(exercise_raw(problems))
    unknown = parsed.problems[-1]
    assert unknown.problem_type is LibraryProblemType.UNKNOWN
    assert unknown.raw_type == "MultipleChoice"
    assert unknown.answer_status is LibraryAnswerKeyStatus.UNSUPPORTED_TYPE
    assert unknown.official_key is None
    assert parsed.exercise.unknown_count == 1
    assert parsed.exercise.official_key_count == 3

    bad_problem = copy.deepcopy(exercise_problems()[0])
    bad_problem.pop("problem_id")
    with pytest.raises(GatewayError, match="数字 ID"):
        _parse(exercise_raw([bad_problem]))

    duplicate = [copy.deepcopy(exercise_problems()[0]), copy.deepcopy(exercise_problems()[0])]
    with pytest.raises(GatewayError, match="重复"):
        _parse(exercise_raw(duplicate))


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe",
        b"{not json",
        json.dumps({"success": False, "msg": "合成失败"}).encode(),
        json.dumps({"success": True, "data": {}}).encode(),
        json.dumps({"success": True, "data": {"problems": [1]}}).encode(),
    ],
)
def test_invalid_exercise_payloads_raise_gateway_error(raw: bytes) -> None:
    with pytest.raises(GatewayError):
        _parse(raw)


def test_readable_exercise_plans_font_and_images_without_exposing_urls() -> None:
    raw = readable_exercise_raw()
    parsed = _parse(raw)
    assert [resource.kind.value for resource in parsed.resources] == [
        "exercise_font",
        "exercise_image",
        "exercise_image",
    ]
    assert [resource.ordinal for resource in parsed.resources] == [1, 2, 3]
    assert parsed.readability_issues == ()
    judgement, single, *_ = parsed.problems
    assert judgement.prompt == "合成判断 [图片]\n[动态字体]"
    assert judgement.text_decoded is False
    assert single.text_decoded is False
    assert [image.ordinal for image in judgement.images] == [1]
    assert [image.ordinal for image in single.images] == [1]
    assert judgement.images[0].label == "合成图一"
    assert judgement.images[0].asset_id == parsed.resources[1].asset_id
    assert single.images[0].asset_id == parsed.resources[2].asset_id
    assert all(problem.text_decoded for problem in parsed.problems[2:])

    # URLs live only in the in-memory resource plan (field repr=False) and
    # never enter the normalized models that are serialized to storage/JSON.
    assert FONT_URL not in repr(parsed)
    assert IMAGE_URL_ONE not in repr(parsed)
    assert IMAGE_URL_TWO not in repr(parsed)
    serialized = repr(parsed.problems) + parsed.exercise.model_dump_json()
    assert "SYNTHETIC_FONT_SECRET" not in serialized
    assert "SYNTHETIC_IMAGE_ONE_SECRET" not in serialized
    assert "SYNTHETIC_IMAGE_TWO_SECRET" not in serialized


def test_font_bytes_decode_body_and_options_even_when_plain_text_has_no_font() -> None:
    parsed = _parse(readable_exercise_raw(), font_bytes=_FONT_BYTES)
    judgement, single, *_ = parsed.problems
    assert parsed.readability_issues == ()
    assert judgement.text_decoded is True and single.text_decoded is True
    assert judgement.prompt == f"合成判断 [图片]\n{READABLE_TEXT}"
    assert single.options[0].text == READABLE_TEXT
    assert single.options[1].text == "乙"
    assert READABLE_TEXT not in _parse().problems[0].prompt


def test_rotating_font_url_token_is_a_new_encryption_variant_identity() -> None:
    first = _parse(readable_exercise_raw())
    rotated_raw = readable_exercise_raw().replace(
        b"exam_font_0123456789abcdef.ttf",
        b"exam_font_abcdef0123456789.ttf",
    )
    second = _parse(rotated_raw)
    first_font, second_font = first.resources[0], second.resources[0]
    assert first_font.url != second_font.url
    assert first_font.asset_id != second_font.asset_id
    assert first_font.url not in repr(first)
    assert second_font.asset_id not in repr(first.problems)


def test_invalid_or_undecodable_font_falls_back_to_safe_marker() -> None:
    invalid = _parse(readable_exercise_raw(), font_bytes=b"not-a-font")
    assert invalid.readability_issues == ("exercise_font_decode_failed",)
    assert invalid.problems[0].text_decoded is False
    assert invalid.problems[0].prompt == "合成判断 [图片]\n[动态字体]"
    assert "not-a-font" not in invalid.problems[0].prompt

    # Valid font with an unrelated non-ASCII cipher character must fail closed.
    unknown_payload = json.loads(exercise_raw())
    unknown_payload["data"]["problems"][0]["content"]["Body"] = (
        '<span class="xuetangx-com-encrypted-font">龘</span>'
    )
    unknown_raw = json.dumps(unknown_payload, ensure_ascii=False).encode("utf-8")
    unknown = _parse(unknown_raw, font_bytes=_FONT_BYTES)
    assert unknown.readability_issues == ("exercise_font_decode_failed",)
    assert unknown.problems[0].prompt == "[动态字体]"
    assert "龘" not in unknown.problems[0].prompt
