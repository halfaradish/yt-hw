"""Normalize Yuketang DTOs into domain objects; this is the only DTO boundary."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from yt_hw.adapters.font.decoder import OUTLINE_DECODE_VERSION, OutlineFontDecoder
from yt_hw.domain.errors import FontDecodeError, GatewayError
from yt_hw.domain.model.course import (
    AssignmentPlan,
    CourseSummary,
    ProblemPlan,
    TodoItem,
)
from yt_hw.domain.model.enums import (
    ProblemStateStatus,
    QuestionType,
)
from yt_hw.domain.model.problem import (
    Blank,
    ImageRef,
    LeafInfo,
    Option,
    Problem,
    ProblemRef,
    QuestionLink,
)
from yt_hw.domain.model.snapshot import (
    BlankFeedback,
    ProblemSnapshot,
    SubjectiveAnswerSnapshot,
    SubjectiveFileSnapshot,
)
from yt_hw.domain.rules.fingerprint import problem_fingerprint

_IMG_RE = re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", re.IGNORECASE)
_BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
_ENCRYPTED_MARKER = "xuetangx-com-encrypted-font"
_BASE_URL = "https://www.yuketang.cn"


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _opt_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return None


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def parse_deadline_ms(value: object) -> datetime | None:
    """Convert platform millisecond timestamps (or seconds) to UTC datetime."""

    numeric = _opt_int(value)
    if numeric is None or numeric <= 0:
        return None
    if numeric < 100_000_000_000:
        numeric *= 1000
    return datetime.fromtimestamp(numeric / 1000, tz=UTC)


def parse_question_type(content: dict[str, Any]) -> QuestionType:
    """Map platform ProblemType/Type strings to the domain enum."""

    raw_type = str(content.get("Type") or "").strip().lower()
    if raw_type in {"singlechoice", "single_choice", "single"}:
        return QuestionType.SINGLE
    if raw_type in {"multiplechoice", "multiple_choice", "multichoice", "multiple"}:
        return QuestionType.MULTIPLE
    if raw_type in {"judgement", "judgment", "judge"}:
        return QuestionType.JUDGE
    if raw_type in {"fillblank", "fill_blank", "fill"}:
        return QuestionType.FILL
    if raw_type in {"shortanswer", "short_answer", "subjective", "essay"}:
        return QuestionType.SUBJECTIVE
    problem_type = _opt_int(content.get("ProblemType"))
    if problem_type == 1:
        return QuestionType.SINGLE
    if problem_type == 2:
        return QuestionType.MULTIPLE
    if problem_type == 4:
        return QuestionType.FILL
    if problem_type == 6:
        return QuestionType.JUDGE
    if problem_type == 5:
        return QuestionType.SUBJECTIVE
    return QuestionType.UNKNOWN


def _resolve_image_url(src: str) -> str:
    return urljoin(_BASE_URL, html.unescape(src.strip()))


def _resolve_link_url(href: str) -> str:
    raw = html.unescape(href.strip())
    if not raw:
        return ""
    try:
        url = urljoin(_BASE_URL, raw)
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return url


def collect_image_urls(raw_exercise: dict[str, Any]) -> list[str]:
    """Return unique image URLs referenced by stems/options, in first-seen order."""

    data = _as_dict(raw_exercise.get("data"))
    urls: list[str] = []
    for raw_problem in data.get("problems") or []:
        if not isinstance(raw_problem, dict):
            continue
        content = _as_dict(raw_problem.get("content"))
        fields: list[str] = [str(content.get("Body") or "")]
        fields.extend(
            str(option.get("value") or "")
            for option in content.get("Options") or []
            if isinstance(option, dict)
        )
        for field in fields:
            for match in _IMG_RE.findall(field):
                url = _resolve_image_url(match)
                if url not in urls:
                    urls.append(url)
    return urls


@dataclass(slots=True)
class _LinkBuilder:
    url: str
    title: str
    parts: list[str] = dataclass_field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DecodedHtml:
    """Readable stem text with resolved image URLs and external links."""

    text: str
    images: tuple[str, ...]
    links: tuple[QuestionLink, ...]


class _DecodedHtml(HTMLParser):
    """Extract readable text and image URLs from a question HTML fragment."""

    def __init__(self, mapping: dict[str, str]) -> None:
        super().__init__(convert_charrefs=True)
        self._mapping = mapping
        self._parts: list[str] = []
        self._encrypted_depth = 0
        self._span_stack: list[bool] = []
        self.images: list[str] = []
        self.links: list[QuestionLink] = []
        self._link_stack: list[_LinkBuilder | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: value or "" for key, value in attrs}
        if tag == "span":
            is_encrypted = _ENCRYPTED_MARKER in attr.get("class", "").split()
            self._span_stack.append(is_encrypted)
            if is_encrypted:
                self._encrypted_depth += 1
        elif tag == "a":
            url = _resolve_link_url(attr.get("href", ""))
            if url:
                self._link_stack.append(_LinkBuilder(url=url, title=attr.get("title", "").strip()))
            else:
                self._link_stack.append(None)
        elif tag == "img":
            src = attr.get("src", "").strip()
            if src:
                self.images.append(_resolve_image_url(src))
                self._parts.append("[图片]")
        elif tag == "br" or tag in _BLOCK_TAGS:
            self._parts.append("\n")
            self._append_link_text(" ")
        elif tag in {"td", "th"}:
            self._parts.append(" ")
            self._append_link_text(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "span":
            if self._span_stack:
                was_encrypted = self._span_stack.pop()
                if was_encrypted:
                    self._encrypted_depth = max(0, self._encrypted_depth - 1)
        elif tag == "a":
            builder = self._link_stack.pop() if self._link_stack else None
            if builder is not None:
                text = re.sub(r"\s+", " ", "".join(builder.parts)).strip()
                if not text:
                    text = builder.title or builder.url
                link = QuestionLink(url=builder.url, text=text, title=builder.title)
                if link not in self.links:
                    self.links.append(link)
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")
            self._append_link_text(" ")

    def handle_data(self, data: str) -> None:
        if self._encrypted_depth > 0:
            data = OutlineFontDecoder.decode_encrypted_text(data, self._mapping)
        self._parts.append(data)
        self._append_link_text(data)

    def _append_link_text(self, text: str) -> None:
        if self._link_stack and self._link_stack[-1] is not None:
            self._link_stack[-1].parts.append(text)

    def text(self) -> str:
        raw = "".join(self._parts).replace("\xa0", " ").replace("\u200b", "")
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line).strip()


def decode_html_details(fragment: str, mapping: dict[str, str]) -> DecodedHtml:
    """Decode encrypted-font spans and retain bounded stem links."""

    parser = _DecodedHtml(mapping)
    try:
        parser.feed(fragment or "")
        parser.close()
    except FontDecodeError:
        raise
    except Exception as exc:  # HTMLParser can fail on severely malformed fragments.
        raise GatewayError(f"无法解析题目 HTML: {exc}") from exc
    return DecodedHtml(
        text=parser.text(),
        images=tuple(parser.images),
        links=tuple(parser.links),
    )


def decode_html(fragment: str, mapping: dict[str, str]) -> tuple[str, list[str]]:
    """Decode encrypted-font spans only; plain text outside spans is left untouched."""

    details = decode_html_details(fragment, mapping)
    return details.text, list(details.images)


def _allow_results(content: dict[str, Any]) -> tuple[str, ...]:
    raw = content.get("AllowResults")
    if not isinstance(raw, list):
        return ()
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        value = item.strip().lower()
        if value and value not in values:
            values.append(value)
    return tuple(values)


def parse_course_list(payload: dict[str, Any]) -> list[CourseSummary]:
    """Normalize ``/v2/api/web/courses/list?identity=2``."""

    data = payload.get("data")
    if isinstance(data, dict):
        data = data.get("list")
    if not isinstance(data, list):
        raise GatewayError("课程列表响应缺少 data 数组")
    result: list[CourseSummary] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        course = _as_dict(raw.get("course"))
        teacher = _as_dict(raw.get("teacher"))
        classroom_id = _opt_int(raw.get("classroom_id"))
        if classroom_id is None:
            continue
        result.append(
            CourseSummary(
                classroom_id=str(classroom_id),
                classroom_name=str(raw.get("name") or ""),
                course_name=str(course.get("name") or raw.get("name") or ""),
                university_id=str(course.get("university_id") or raw.get("university_id") or ""),
                teacher_name=str(teacher.get("name") or "") or None,
                university_name=str(course.get("university_name") or "") or None,
                role=_opt_int(raw.get("role")),
            )
        )
    return result


def parse_course_detail(payload: dict[str, Any]) -> CourseSummary:
    """Normalize ``/v2/api/web/classrooms/{id}``."""

    data = _as_dict(payload.get("data"))
    classroom_id = _opt_int(data.get("id"))
    if classroom_id is None:
        raise GatewayError("课程详情响应缺少 id")
    sku = _opt_int(data.get("free_sku_id"))
    return CourseSummary(
        classroom_id=str(classroom_id),
        classroom_name=str(data.get("name") or ""),
        course_name=str(data.get("course_name") or data.get("name") or ""),
        university_id=str(data.get("uv_id") or data.get("university_id") or ""),
        sku_id=str(sku) if sku is not None else None,
        teacher_name=str(data.get("teacher_name") or "") or None,
        role=_opt_int(data.get("user_role")),
    )


def parse_todo(payload: dict[str, Any]) -> list[TodoItem]:
    """Normalize the pending todo list, keeping only homework activities."""

    data = payload.get("data")
    container = data if isinstance(data, dict) else payload
    items = container.get("result")
    if not isinstance(items, list):
        return []
    result: list[TodoItem] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        type_code = _opt_int(raw.get("type"))
        leaf_id = _opt_int(raw.get("leaf_id"))
        if leaf_id is None:
            continue
        kind = "assignment" if type_code == 6 else f"type_{type_code}"
        result.append(
            TodoItem(
                leaf_id=str(leaf_id),
                title=str(raw.get("name") or "未命名作业"),
                kind=kind,
                deadline=parse_deadline_ms(raw.get("score_deadline_ts")),
                expired=bool(raw.get("is_expired", False)),
                scored=bool(raw.get("is_score", True)),
            )
        )
    return result


def parse_leaf_info(
    classroom_id: str,
    leaf_id: str,
    payload: dict[str, Any],
) -> LeafInfo:
    """Normalize ``leaf_info`` into assignment metadata."""

    data = _as_dict(payload.get("data"))
    content = _as_dict(data.get("content_info"))
    exercise_id = _opt_int(content.get("leaf_type_id"))
    sku_id = _opt_int(data.get("sku_id"))
    if exercise_id is None or sku_id is None:
        # Some platform versions put the exercise id at top level; support that fallback.
        exercise_id = exercise_id if exercise_id is not None else _opt_int(data.get("exercise_id"))
        sku_id = sku_id if sku_id is not None else _opt_int(data.get("sku_id"))
    if exercise_id is None:
        raise GatewayError(f"作业 {leaf_id} 的 leaf_info 缺少 exercise id")
    if sku_id is None:
        raise GatewayError(f"作业 {leaf_id} 的 leaf_info 缺少 sku_id")
    return LeafInfo(
        leaf_id=str(_opt_int(data.get("id")) or leaf_id),
        exercise_id=str(exercise_id),
        sku_id=str(sku_id),
        title=str(data.get("name") or f"作业 {leaf_id}"),
        deadline=parse_deadline_ms(data.get("score_deadline")),
        locked=bool(data.get("is_locked", False)),
    )


def _raw_exercise_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = _as_dict(payload.get("data"))
    if not data:
        raise GatewayError("作业响应缺少 data")
    return data


def _preview_state(
    count: int | None,
    my_count: int | None,
    is_right: bool | None,
) -> tuple[ProblemStateStatus, int | None]:
    if is_right is True:
        return ProblemStateStatus.CORRECT, (
            count - my_count if count is not None and count >= 0 and my_count is not None else None
        )
    if count is None or my_count is None or count < 0 or my_count > count:
        return ProblemStateStatus.UNKNOWN, None
    remaining = count - my_count
    if remaining <= 0:
        return ProblemStateStatus.EXHAUSTED, remaining
    if is_right is None and my_count > 0:
        return ProblemStateStatus.UNKNOWN, remaining
    return ProblemStateStatus.OPEN, remaining


def parse_assignment_plan(
    course: CourseSummary,
    leaf: LeafInfo,
    raw_exercise: dict[str, Any],
) -> AssignmentPlan:
    """Build the read-only plan from an exercise DTO without decrypting text."""

    data = _raw_exercise_data(raw_exercise)
    raw_problems = data.get("problems")
    if not isinstance(raw_problems, list):
        raise GatewayError("作业响应缺少 problems 列表")
    problems: list[ProblemPlan] = []
    for raw in raw_problems:
        if not isinstance(raw, dict):
            continue
        content = _as_dict(raw.get("content"))
        user = _as_dict(raw.get("user"))
        qtype = parse_question_type(content)
        count = _opt_int(user.get("count"))
        my_count = _opt_int(user.get("my_count"))
        is_right = user.get("is_right") if isinstance(user.get("is_right"), bool) else None
        state, remaining = _preview_state(count, my_count, is_right)
        index = _opt_int(raw.get("index"))
        problem_id = _opt_int(raw.get("problem_id"))
        if index is None or problem_id is None:
            continue
        problems.append(
            ProblemPlan(
                index=index,
                problem_id=str(problem_id),
                type=qtype,
                type_text=str(content.get("TypeText") or qtype.value),
                score=_opt_float(raw.get("score")) or 0.0,
                count=count,
                my_count=my_count,
                is_right=is_right,
                remaining=remaining,
                state=state,
            )
        )
    return AssignmentPlan(
        leaf_id=leaf.leaf_id,
        exercise_id=leaf.exercise_id,
        sku_id=leaf.sku_id,
        title=leaf.title,
        deadline=leaf.deadline,
        locked=leaf.locked,
        problems=tuple(problems),
    )


def parse_exercise_problems(
    raw_exercise: dict[str, Any],
    *,
    leaf_id: str,
    exercise_id: str,
    mapping: dict[str, str],
    image_refs: dict[str, ImageRef],
    decode_version: str = OUTLINE_DECODE_VERSION,
) -> list[Problem]:
    """Decode stems/options into normalized :class:`Problem` objects."""

    data = _raw_exercise_data(raw_exercise)
    raw_problems = data.get("problems")
    if not isinstance(raw_problems, list):
        raise GatewayError("作业响应缺少 problems 列表")
    problems: list[Problem] = []
    for raw in raw_problems:
        if not isinstance(raw, dict):
            continue
        content = _as_dict(raw.get("content"))
        index = _opt_int(raw.get("index"))
        problem_id = _opt_int(raw.get("problem_id"))
        if index is None or problem_id is None:
            continue
        qtype = parse_question_type(content)
        body = decode_html_details(str(content.get("Body") or ""), mapping)
        stem = body.text
        body_images = list(body.images)
        allow_results = _allow_results(content)
        links = body.links

        options: list[Option] = []
        option_images: list[str] = []
        for raw_option in content.get("Options") or []:
            if not isinstance(raw_option, dict):
                continue
            key = str(raw_option.get("key") or "").strip()
            text, option_image_urls = decode_html(str(raw_option.get("value") or ""), mapping)
            option_images.extend(option_image_urls)
            if not text:
                if qtype is QuestionType.JUDGE and key.lower() == "true":
                    text = "正确"
                elif qtype is QuestionType.JUDGE and key.lower() == "false":
                    text = "错误"
                else:
                    text = key
            options.append(Option(key=key, text=text))

        blanks: list[Blank] = []
        if qtype is QuestionType.FILL:
            raw_blanks = content.get("Blanks")
            if isinstance(raw_blanks, list):
                for position, raw_blank in enumerate(raw_blanks, start=1):
                    item = _as_dict(raw_blank)
                    number = _opt_int(item.get("Num")) or position
                    blanks.append(Blank(number=number, score=_opt_float(item.get("Score"))))
            if not blanks:
                blank_count = _opt_int(raw.get("blank_count")) or 0
                blanks = [Blank(number=number) for number in range(1, blank_count + 1)]
            blanks.sort(key=lambda blank: blank.number)

        problem_images: list[ImageRef] = []
        for url in [*body_images, *option_images]:
            ref = image_refs.get(url)
            if ref is not None and ref not in problem_images:
                problem_images.append(ref)
        problems.append(
            Problem(
                ref=ProblemRef(
                    leaf_id=leaf_id,
                    exercise_id=exercise_id,
                    problem_id=str(problem_id),
                    index=index,
                ),
                type=qtype,
                type_text=str(content.get("TypeText") or qtype.value),
                score=_opt_float(raw.get("score")) or 0.0,
                stem=stem,
                options=tuple(options),
                blanks=tuple(blanks),
                images=tuple(problem_images),
                allow_results=allow_results,
                links=links,
                fingerprint=problem_fingerprint(
                    qtype,
                    stem,
                    tuple(options),
                    tuple(blanks),
                    allow_results=allow_results,
                    links=links,
                ),
                decode_version=decode_version,
            )
        )
    return problems


def parse_problem_snapshot(
    raw_problem: dict[str, Any],
    *,
    leaf_id: str,
    exercise_id: str,
    snapshot_id: str,
    observed_at: datetime,
    raw_hash: str,
) -> ProblemSnapshot:
    """Normalize one problem's ``user`` state into an immutable snapshot."""

    problem_id = _opt_int(raw_problem.get("problem_id"))
    if problem_id is None:
        raise GatewayError("problem 缺少 problem_id")
    user = _as_dict(raw_problem.get("user"))
    count = _opt_int(user.get("count"))
    my_count = _opt_int(user.get("my_count"))
    is_right = user.get("is_right") if isinstance(user.get("is_right"), bool) else None
    my_score = _opt_float(user.get("my_score"))
    status = _opt_int(user.get("status"))

    my_answer = user.get("my_answer")
    selected_answers = [str(item) for item in my_answer] if isinstance(my_answer, list) else None
    subjective_answer = _parse_subjective_answer(my_answer)

    per_blank: dict[int, BlankFeedback] = {}
    raw_my_answers = user.get("my_answers")
    if isinstance(raw_my_answers, dict):
        for raw_key, raw_feedback in raw_my_answers.items():
            if not isinstance(raw_feedback, dict):
                continue
            key_text = str(raw_key)
            if not key_text.isdigit():
                continue
            raw_value = raw_feedback.get("answer")
            if isinstance(raw_value, list):
                value = " ".join(str(item) for item in raw_value)
            elif raw_value is None:
                value = ""
            else:
                value = str(raw_value)
            feedback_right = (
                raw_feedback.get("is_right")
                if isinstance(raw_feedback.get("is_right"), bool)
                else None
            )
            number = int(key_text)
            per_blank[number] = BlankFeedback(blank=number, answer=value, is_right=feedback_right)

    revealed: dict[str, list[str]] | list[str] | None = None
    raw_revealed = user.get("answers")
    if isinstance(raw_revealed, dict):
        converted: dict[str, list[str]] = {}
        for key, value in raw_revealed.items():
            if isinstance(value, list):
                converted[str(key)] = [str(item) for item in value]
            elif value is not None:
                converted[str(key)] = [str(value)]
        revealed = converted or None
    elif isinstance(raw_revealed, list):
        revealed = [str(item) for item in raw_revealed]
    elif isinstance(user.get("answer"), list):
        revealed = [str(item) for item in user["answer"]]

    submit_time = user.get("submit_time")
    return ProblemSnapshot(
        id=snapshot_id,
        problem_id=str(problem_id),
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        observed_at=observed_at,
        count=count,
        my_count=my_count,
        is_right=is_right,
        my_score=my_score,
        status=status,
        my_answers=selected_answers,
        subjective_answer=subjective_answer,
        per_blank=per_blank,
        revealed_answers=revealed,
        submit_time=str(submit_time) if submit_time is not None else None,
        raw_hash=raw_hash,
    )


def _parse_subjective_answer(raw: object) -> SubjectiveAnswerSnapshot | None:
    if not isinstance(raw, dict):
        return None
    content = raw.get("content")
    content_text = str(content) if content is not None else ""
    raw_subject = _as_dict(raw.get("oSubject"))
    raw_attachments = _as_dict(raw_subject.get("attachments"))
    raw_filelist = raw_attachments.get("filelist")
    files: list[SubjectiveFileSnapshot] = []
    if isinstance(raw_filelist, list):
        for item in raw_filelist:
            if not isinstance(item, dict):
                continue
            file_name = item.get("fileName") or item.get("file_name") or ""
            file_url = item.get("fileUrl") or item.get("file_url") or ""
            if not file_name and not file_url:
                continue
            file_type = item.get("fileType") or item.get("file_type") or ""
            file_size = item.get("fileSize") or item.get("file_size") or ""
            size_bytes = _opt_int(
                item.get("_fileSize") or item.get("file_size_bytes") or item.get("_file_size")
            )
            files.append(
                SubjectiveFileSnapshot(
                    file_name=str(file_name),
                    file_url=str(file_url),
                    file_type=str(file_type),
                    file_size=str(file_size),
                    size_bytes=size_bytes,
                )
            )
    time_value = raw.get("time")
    time_text = str(time_value) if time_value is not None else None
    if not content_text and not files and not time_text:
        return None
    return SubjectiveAnswerSnapshot(
        content=content_text,
        attachments=tuple(files),
        time=time_text,
    )


def parse_exercise_snapshots(
    raw_exercise: dict[str, Any],
    *,
    leaf_id: str,
    exercise_id: str,
    observed_at: datetime,
    raw_hash: str,
    id_factory: Any,
) -> list[ProblemSnapshot]:
    """Normalize all ``problems[].user`` records from one GET response."""

    data = _raw_exercise_data(raw_exercise)
    raw_problems = data.get("problems")
    if not isinstance(raw_problems, list):
        raise GatewayError("作业响应缺少 problems 列表")
    snapshots: list[ProblemSnapshot] = []
    for raw in raw_problems:
        if not isinstance(raw, dict):
            continue
        snapshots.append(
            parse_problem_snapshot(
                raw,
                leaf_id=leaf_id,
                exercise_id=exercise_id,
                snapshot_id=str(id_factory()),
                observed_at=observed_at,
                raw_hash=raw_hash,
            )
        )
    return snapshots
