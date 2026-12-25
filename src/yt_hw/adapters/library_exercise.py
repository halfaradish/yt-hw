"""Offline normalization of archived traditional-exercise responses.

Only ``user.answer`` / ``user.answers`` under an explicit revealing state may
become official answer evidence. Personal ``my_answer`` / ``my_answers`` fields
are normalized separately as attempt history and never feed key classification.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

from yt_hw.adapters.font.decoder import OutlineFontDecoder
from yt_hw.application.ports.library import ExerciseExtraction, ExerciseResourcePlan
from yt_hw.domain.errors import FontDecodeError, GatewayError
from yt_hw.domain.model.library import (
    LibraryAnswerEvidence,
    LibraryAnswerKeyStatus,
    LibraryAssetKind,
    LibraryAttemptHistory,
    LibraryBlankAttempt,
    LibraryExercise,
    LibraryExerciseBlank,
    LibraryExerciseImageRef,
    LibraryExerciseOption,
    LibraryExerciseProblem,
    LibraryProblemType,
)
from yt_hw.domain.rules.library import (
    LIBRARY_EXERCISE_VERSION,
    classify_official_key,
    classify_problem_type,
    exercise_asset_id,
    host_allowed,
    official_evidence_id,
)

_ENCRYPTED_MARKER = "xuetangx-com-encrypted-font"
_BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
_MAX_PREVIEW_CHARS = 4000
_BASE_URL = "https://www.yuketang.cn"
_MISSING = object()


class _ReviewHtml(HTMLParser):
    """Render safe review text, optional glyph decoding, and image occurrences."""

    def __init__(self, mapping: dict[str, str] | None) -> None:
        super().__init__(convert_charrefs=True)
        self._mapping = mapping
        self._parts: list[str] = []
        self._encrypted_depth = 0
        self._span_stack: list[bool] = []
        self.images: list[tuple[str | None, str]] = []
        self.had_encrypted = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: value or "" for key, value in attrs}
        if tag == "span":
            encrypted = _ENCRYPTED_MARKER in attr.get("class", "").split()
            self._span_stack.append(encrypted)
            if encrypted:
                self.had_encrypted = True
                if self._encrypted_depth == 0 and self._mapping is None:
                    self._parts.append("[动态字体]")
                self._encrypted_depth += 1
        elif tag == "img":
            source = attr.get("src", "").strip()
            resolved = urljoin(_BASE_URL, source) if source else None
            self.images.append((resolved, attr.get("alt", "").strip()))
            self._parts.append("[图片]")
        elif tag in {"br"} or tag in _BLOCK_TAGS:
            self._parts.append("\n")
        elif tag in {"td", "th"}:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "span":
            if self._span_stack:
                was_encrypted = self._span_stack.pop()
                if was_encrypted:
                    self._encrypted_depth = max(0, self._encrypted_depth - 1)
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._encrypted_depth > 0:
            if self._mapping is not None:
                self._parts.append(OutlineFontDecoder.decode_encrypted_text(data, self._mapping))
        else:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts).replace("\xa0", " ").replace("\u200b", "")
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line).strip()


def _render_fragment(
    value: object,
    mapping: dict[str, str] | None,
    *,
    font_was_attempted: bool,
) -> tuple[str, tuple[tuple[str | None, str], ...], bool, bool]:
    """Return text, image occurrences, whether text is decoded, decode failure."""

    if not isinstance(value, str) or not value:
        return "", (), True, False
    decoded = True
    failed = False
    images: tuple[tuple[str | None, str], ...] = ()
    parser = _ReviewHtml(mapping)
    try:
        parser.feed(value)
        parser.close()
    except FontDecodeError:
        failed = True
        decoded = False
        parser = _ReviewHtml(None)
        try:
            parser.feed(value)
            parser.close()
        except Exception:
            return "[无法规范化文本]", (), False, failed
        images = tuple(parser.images)
    except Exception:
        # Do not echo malformed raw HTML/attributes: return a bounded marker;
        # raw bytes remain archived for future re-extraction.
        return "[无法规范化文本]", (), False, failed
    else:
        images = tuple(parser.images)
        if parser.had_encrypted and mapping is None:
            decoded = False
            failed = font_was_attempted
    return parser.text(), images, decoded, failed


@dataclass
class _RenderState:
    problem_decoded: bool = True
    image_occurrence: int = 0
    image_refs: list[LibraryExerciseImageRef] = field(default_factory=list)


def _strict_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _strict_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _identifier(value: object, label: str) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return str(int(value))
    raise GatewayError(f"{label}缺少有效数字 ID，已拒绝生成复习记录")


def _parse_blanks(content: dict[str, Any]) -> tuple[LibraryExerciseBlank, ...]:
    raw_blanks = content.get("Blanks")
    if not isinstance(raw_blanks, list):
        return ()
    result: list[LibraryExerciseBlank] = []
    seen: set[int] = set()
    for position, raw in enumerate(raw_blanks, start=1):
        if not isinstance(raw, dict):
            continue
        number = _strict_int(raw.get("Num")) or position
        if number < 1 or number in seen:
            number = position
        if number in seen:
            continue
        seen.add(number)
        result.append(
            LibraryExerciseBlank(
                number=number,
                score=_strict_float(raw.get("Score")),
                case_sensitive=raw.get("CaseSensitive") is True,
            )
        )
    result.sort(key=lambda blank: blank.number)
    return tuple(result)


def _parse_options(
    content: dict[str, Any],
    render_text: Callable[[object, int], str],
) -> tuple[LibraryExerciseOption, ...]:
    raw_options = content.get("Options")
    if not isinstance(raw_options, list):
        return ()
    result: list[LibraryExerciseOption] = []
    for raw in raw_options:
        if not isinstance(raw, dict):
            continue
        key = raw.get("key")
        if not isinstance(key, str):
            if isinstance(key, (int, float)) and not isinstance(key, bool):
                key = str(key)
            else:
                continue
        result.append(
            LibraryExerciseOption(
                key=key.strip()[:200],
                text=render_text(raw.get("value"), 1200),
            )
        )
    return tuple(result)


def _parse_attempt_history(user: dict[str, Any]) -> LibraryAttemptHistory:
    """Normalize only personal history fields, never official answer fields."""

    selected: tuple[str, ...] = ()
    subjective: str | None = None
    my_answer = user.get("my_answer")
    if isinstance(my_answer, list):
        selected = tuple(item[:1200] for item in my_answer if isinstance(item, str))
    elif isinstance(my_answer, dict):
        content = my_answer.get("content")
        if isinstance(content, str):
            subjective = content[:_MAX_PREVIEW_CHARS]
    blanks: list[LibraryBlankAttempt] = []
    raw_my_answers = user.get("my_answers")
    if isinstance(raw_my_answers, dict):
        seen: set[int] = set()
        for raw_key in sorted(
            raw_my_answers,
            key=lambda item: int(item) if str(item).isdecimal() else 10**9,
        ):
            if not isinstance(raw_key, str) or not raw_key.isdecimal():
                continue
            number = int(raw_key)
            if number < 1 or number in seen:
                continue
            raw_feedback = raw_my_answers[raw_key]
            if not isinstance(raw_feedback, dict):
                continue
            seen.add(number)
            raw_value = raw_feedback.get("answer")
            if isinstance(raw_value, str):
                answer = raw_value[:1200]
            elif isinstance(raw_value, list):
                answer = " ".join(item[:300] for item in raw_value if isinstance(item, str))[:1200]
            elif raw_value is None:
                answer = ""
            else:
                # Unknown personal structures are not copied into history.
                continue
            right = raw_feedback.get("is_right")
            blanks.append(
                LibraryBlankAttempt(
                    number=number,
                    answer=answer,
                    is_right=right if isinstance(right, bool) else None,
                )
            )
        blanks.sort(key=lambda item: item.number)
    return LibraryAttemptHistory(
        selected_answers=selected,
        blank_answers=tuple(blanks),
        subjective_answer=subjective,
    )


def parse_exercise_response(
    data: bytes,
    *,
    classroom_id: str,
    node_id: str,
    exercise_id: str,
    sku_id: str,
    title: str,
    raw_sha: str,
    observed_at: datetime,
    font_bytes: bytes | None = None,
) -> ExerciseExtraction:
    """Classify one archived response and render its readable review text."""

    try:
        payload: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GatewayError("传统练习响应不是有效的 UTF-8 JSON") from exc
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise GatewayError("传统练习响应缺少 success=true")
    body = payload.get("data")
    if not isinstance(body, dict):
        raise GatewayError("传统练习响应缺少 data 对象")
    raw_problems = body.get("problems")
    if not isinstance(raw_problems, list):
        raise GatewayError("传统练习响应缺少 problems 列表")
    exercise_key = f"{classroom_id}:{node_id}"
    resources: dict[str, ExerciseResourcePlan] = {}
    font_url = body.get("font")
    if (
        isinstance(font_url, str)
        and font_url.strip()
        and host_allowed(LibraryAssetKind.EXERCISE_FONT, font_url)
    ):
        font_id = exercise_asset_id(exercise_key, LibraryAssetKind.EXERCISE_FONT, font_url)
        resources[font_id] = ExerciseResourcePlan(
            asset_id=font_id,
            kind=LibraryAssetKind.EXERCISE_FONT,
            ordinal=1,
            url=font_url,
        )
    mapping: dict[str, str] | None = None
    font_was_attempted = isinstance(font_bytes, (bytes, bytearray))
    if isinstance(font_bytes, (bytes, bytearray)) and font_bytes:
        try:
            mapping = OutlineFontDecoder().mapping_from_bytes(bytes(font_bytes))
        except FontDecodeError:
            mapping = None
    readability_issues: set[str] = set()
    problems: list[LibraryExerciseProblem] = []
    evidence: list[LibraryAnswerEvidence] = []
    seen_ids: set[str] = set()
    evidence_ids: set[str] = set()
    render_state = _RenderState()

    def render_text(value: object, max_chars: int) -> str:
        text, images, decoded, decode_failed = _render_fragment(
            value,
            mapping,
            font_was_attempted=font_was_attempted,
        )
        render_state.problem_decoded = render_state.problem_decoded and decoded
        if decode_failed:
            readability_issues.add("exercise_font_decode_failed")
        for source, alt in images:
            render_state.image_occurrence += 1
            if source is None or not host_allowed(LibraryAssetKind.EXERCISE_IMAGE, source):
                continue
            image_asset_id = exercise_asset_id(
                exercise_key,
                LibraryAssetKind.EXERCISE_IMAGE,
                source,
            )
            if image_asset_id not in resources:
                resources[image_asset_id] = ExerciseResourcePlan(
                    asset_id=image_asset_id,
                    kind=LibraryAssetKind.EXERCISE_IMAGE,
                    ordinal=len(resources) + 1,
                    url=source,
                )
            render_state.image_refs.append(
                LibraryExerciseImageRef(
                    ordinal=render_state.image_occurrence,
                    asset_id=image_asset_id,
                    label=alt[:200] or None,
                )
            )
        return text[:max_chars]

    for ordinal, raw in enumerate(raw_problems, start=1):
        if not isinstance(raw, dict):
            raise GatewayError(f"传统练习第 {ordinal} 题不是对象")
        problem_id = _identifier(raw.get("problem_id"), f"第 {ordinal} 题")
        if problem_id in seen_ids:
            raise GatewayError(f"传统练习题目 ID {problem_id} 重复")
        seen_ids.add(problem_id)
        raw_index = _strict_int(raw.get("index"))
        problem_index = raw_index if raw_index is not None and raw_index >= 1 else ordinal
        content = raw.get("content")
        if not isinstance(content, dict):
            content = {}
        user = raw.get("user")
        if not isinstance(user, dict):
            user = {}
        raw_type_obj = content.get("Type")
        raw_type = (
            str(raw_type_obj)
            if isinstance(raw_type_obj, (str, int, float)) and not isinstance(raw_type_obj, bool)
            else None
        )
        problem_type = classify_problem_type(raw_type_obj)
        blanks = _parse_blanks(content) if problem_type is LibraryProblemType.FILL_BLANK else ()
        render_state.problem_decoded = True
        render_state.image_occurrence = 0
        render_state.image_refs.clear()

        raw_blank_count = _strict_int(raw.get("blank_count"))
        expected_blanks = (
            raw_blank_count if raw_blank_count is not None and raw_blank_count > 0 else len(blanks)
        )
        count = _strict_int(user.get("count"))
        attempts = _strict_int(user.get("my_count"))
        finite_max = count if count is not None and count > 0 else None
        right = user.get("is_right") if isinstance(user.get("is_right"), bool) else None
        show = user.get("is_show_answer") if isinstance(user.get("is_show_answer"), bool) else None
        decision = classify_official_key(
            problem_type,
            count=count,
            my_count=attempts,
            is_right=right,
            is_show_answer=show,
            official_answer=user.get("answer", _MISSING),
            official_fill_answers=user.get("answers", _MISSING),
            expected_blanks=expected_blanks,
        )
        evidence_id: str | None = None
        if decision.key is not None:
            evidence_id = official_evidence_id(
                exercise_key=exercise_key,
                problem_id=problem_id,
                answer_status=decision.status,
                official_key=decision.key,
                extractor_version=LIBRARY_EXERCISE_VERSION,
            )
            if evidence_id not in evidence_ids:
                evidence_ids.add(evidence_id)
                evidence.append(
                    LibraryAnswerEvidence(
                        evidence_id=evidence_id,
                        exercise_key=exercise_key,
                        problem_id=problem_id,
                        answer_status=decision.status,
                        official_key=decision.key,
                        raw_sha=raw_sha,
                        extractor_version=LIBRARY_EXERCISE_VERSION,
                        observed_at=observed_at,
                    )
                )
        type_text_obj = content.get("TypeText")
        type_text = (
            str(type_text_obj)[:200]
            if isinstance(type_text_obj, str) and type_text_obj
            else (raw_type or "unknown")
        )
        problems.append(
            LibraryExerciseProblem(
                exercise_key=exercise_key,
                problem_id=problem_id,
                ordinal=ordinal,
                problem_index=problem_index,
                problem_type=problem_type,
                raw_type=raw_type[:80] if raw_type else None,
                type_text=type_text,
                score=_strict_float(raw.get("score")),
                prompt=render_text(content.get("Body"), _MAX_PREVIEW_CHARS),
                options=_parse_options(content, render_text),
                blanks=blanks,
                max_attempts=finite_max,
                attempts_used=attempts if attempts is not None and attempts >= 0 else None,
                is_right=right,
                is_show_answer=show,
                answer_status=decision.status,
                official_key=decision.key,
                official_evidence_id=evidence_id,
                attempt_history=_parse_attempt_history(user),
                images=tuple(render_state.image_refs),
                text_decoded=render_state.problem_decoded,
            )
        )
    objective_count = sum(1 for problem in problems if problem.problem_type.is_supported_objective)
    key_count = sum(1 for problem in problems if problem.official_key is not None)
    revealed_count = sum(
        1 for problem in problems if problem.answer_status.is_revealed_after_exhaustion
    )
    exercise = LibraryExercise(
        exercise_key=exercise_key,
        classroom_id=classroom_id,
        node_id=node_id,
        exercise_id=exercise_id,
        sku_id=sku_id,
        title=title,
        raw_sha=raw_sha,
        problem_count=len(problems),
        objective_count=objective_count,
        official_key_count=key_count,
        revealed_key_count=revealed_count,
        missing_key_count=sum(
            1
            for problem in problems
            if problem.problem_type.is_supported_objective and problem.official_key is None
        ),
        subjective_count=sum(
            1 for problem in problems if problem.problem_type is LibraryProblemType.SUBJECTIVE
        ),
        unknown_count=sum(
            1 for problem in problems if problem.problem_type is LibraryProblemType.UNKNOWN
        ),
        malformed_key_count=sum(
            1
            for problem in problems
            if problem.answer_status is LibraryAnswerKeyStatus.MALFORMED_OFFICIAL_KEY
        ),
        extractor_version=LIBRARY_EXERCISE_VERSION,
        observed_at=observed_at,
    )
    return ExerciseExtraction(
        exercise=exercise,
        problems=tuple(problems),
        evidence=tuple(evidence),
        resources=tuple(resources.values()),
        readability_issues=tuple(sorted(readability_issues)),
    )
