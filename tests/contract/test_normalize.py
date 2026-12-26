from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from tests.factories import make_problem
from yt_hw.adapters.font import OutlineFontDecoder
from yt_hw.adapters.font.decoder import OUTLINE_DECODE_VERSION
from yt_hw.adapters.yuketang.normalize import (
    collect_image_urls,
    decode_html,
    decode_html_details,
    parse_assignment_plan,
    parse_course_detail,
    parse_course_list,
    parse_exercise_problems,
    parse_exercise_snapshots,
    parse_leaf_info,
    parse_todo,
)
from yt_hw.adapters.yuketang.payload import build_problem_apply_payload
from yt_hw.domain.errors import FontDecodeError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import ProblemStateStatus, QuestionType
from yt_hw.domain.model.problem import ImageRef

T0 = datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
COURSE = CourseSummary(
    classroom_id="900001",
    classroom_name="测试课程-01班",
    course_name="测试课程",
    university_id="100",
    sku_id="200002",
    teacher_name="测试教师",
)


def raw_problem(
    index: int,
    problem_id: int,
    type_name: str,
    body: str,
    *,
    options: list[dict[str, str]] | None = None,
    user: dict[str, object] | None = None,
    blanks: list[dict[str, object]] | None = None,
    blank_count: int | None = None,
    problem_type: int = 1,
    score: float = 1.0,
    allow_results: list[str] | None = None,
) -> dict[str, object]:
    content: dict[str, object] = {
        "Type": type_name,
        "TypeText": type_name,
        "ProblemType": problem_type,
        "Body": body,
        "Options": options or [],
    }
    if blanks is not None:
        content["Blanks"] = blanks
    if allow_results is not None:
        content["AllowResults"] = allow_results
    result: dict[str, object] = {
        "index": index,
        "problem_id": problem_id,
        "score": score,
        "content": content,
        "user": user or {"count": 3, "my_count": 0},
    }
    if blank_count is not None:
        result["blank_count"] = blank_count
    return result


def test_decode_html_only_decrypts_spans_and_extracts_images() -> None:
    mapping = {"甲": "正", "乙": "确"}
    text, images = decode_html(
        '<div><p>这是<span class="xuetangx-com-encrypted-font">甲乙</span>'
        '<img src="https://cdn.example.invalid/a.png"></p><p>下一行</p></div>',
        mapping,
    )
    assert text.splitlines()[0] == "这是正确[图片]"
    assert "[图片]" in text
    assert "下一行" in text
    assert images == ["https://cdn.example.invalid/a.png"]


def test_decode_html_unknown_encrypted_character_fails_closed() -> None:
    with pytest.raises(FontDecodeError):
        decode_html('<span class="xuetangx-com-encrypted-font">丙</span>', {"甲": "正"})


def test_decode_html_details_resolves_links_and_decodes_link_text() -> None:
    details = decode_html_details(
        '<p>见 <a href="/assets/guide.docx" title="作业说明">'
        '<span class="xuetangx-com-encrypted-font">甲</span></a>；'
        '<a href="javascript:alert(1)">忽略</a></p>',
        {"甲": "说明书"},
    )

    assert details.text == "见 说明书；忽略"
    assert [(link.url, link.text, link.title) for link in details.links] == [
        (
            "https://www.yuketang.cn/assets/guide.docx",
            "说明书",
            "作业说明",
        )
    ]


def test_parse_subjective_problem_extracts_allow_results_and_links() -> None:
    raw = {
        "data": {
            "problems": [
                raw_problem(
                    1,
                    900001,
                    "ShortAnswer",
                    '<p><a href="https://files.example.invalid/lesson.docx">附件</a></p>'
                    "<p>请提交 PDF。</p>",
                    problem_type=5,
                    allow_results=["text", "pic", "file"],
                    user={"count": 1, "my_count": 0},
                )
            ]
        }
    }

    (problem,) = parse_exercise_problems(
        raw,
        leaf_id="leaf-1",
        exercise_id="ex-1",
        mapping={},
        image_refs={},
    )

    assert problem.type is QuestionType.SUBJECTIVE
    assert problem.allow_results == ("text", "pic", "file")
    assert [(link.url, link.text) for link in problem.links] == [
        ("https://files.example.invalid/lesson.docx", "附件")
    ]
    assert "请提交 PDF" in problem.stem

    changed = raw | {
        "data": {
            "problems": [
                raw_problem(
                    1,
                    900001,
                    "ShortAnswer",
                    '<p><a href="https://files.example.invalid/lesson.docx">附件</a></p>'
                    "<p>请提交 PDF。</p>",
                    problem_type=5,
                    allow_results=["file"],
                    user={"count": 1, "my_count": 0},
                )
            ]
        }
    }
    (changed_problem,) = parse_exercise_problems(
        changed,
        leaf_id="leaf-1",
        exercise_id="ex-1",
        mapping={},
        image_refs={},
    )
    assert changed_problem.fingerprint != problem.fingerprint


def test_parse_course_list_and_detail_ignore_missing_sku() -> None:
    courses = parse_course_list(
        {
            "errcode": 0,
            "data": {
                "list": [
                    {
                        "classroom_id": 900001,
                        "name": "2026-测试课程-0001",
                        "role": 5,
                        "teacher": {"name": "测试教师"},
                        "course": {
                            "name": "测试课程",
                            "university_id": 100,
                            "university_name": "测试大学",
                        },
                    }
                ]
            },
        }
    )
    assert len(courses) == 1
    assert courses[0].classroom_id == "900001"
    assert courses[0].sku_id is None
    assert courses[0].university_name == "测试大学"

    detail = parse_course_detail(
        {
            "errcode": 0,
            "data": {
                "id": 900001,
                "name": "测试课程-0001",
                "course_name": "测试课程",
                "uv_id": 100,
                "free_sku_id": 200002,
                "teacher_name": "测试教师",
                "user_role": 5,
            },
        }
    )
    assert detail.sku_id == "200002"
    assert detail.university_id == "100"


def test_parse_todo_only_recognizes_homework() -> None:
    todos = parse_todo(
        {
            "success": True,
            "data": {
                "count": {"total": 2},
                "result": [
                    {
                        "leaf_id": 40001,
                        "name": "第一次作业",
                        "type": 6,
                        "score_deadline_ts": 1767312000000,
                        "is_expired": False,
                        "is_score": True,
                    },
                    {"leaf_id": 40002, "name": "课堂签到", "type": 8},
                ],
            },
        }
    )
    assert len(todos) == 2
    assert todos[0].kind == "assignment"
    assert todos[0].leaf_id == "40001"
    assert todos[0].deadline == datetime.fromtimestamp(1767312000, tz=UTC)
    assert todos[1].kind == "type_8"


def test_parse_leaf_info_metadata() -> None:
    leaf = parse_leaf_info(
        "900001",
        "40001",
        {
            "success": True,
            "data": {
                "name": "第一次作业",
                "sku_id": 200002,
                "score_deadline": 1767312000000,
                "is_locked": False,
                "content_info": {"leaf_type_id": 500005},
            },
        },
    )
    assert leaf.leaf_id == "40001"
    assert leaf.exercise_id == "500005"
    assert leaf.sku_id == "200002"
    assert leaf.deadline is not None
    assert leaf.locked is False


def test_parse_assignment_plan_classifies_objective_mixed_and_subjective() -> None:
    leaf = parse_leaf_info(
        "900001",
        "40001",
        {
            "success": True,
            "data": {
                "name": "混合作业",
                "sku_id": 200002,
                "score_deadline": 1767312000000,
                "content_info": {"leaf_type_id": 500005},
            },
        },
    )
    raw = {
        "data": {
            "problems": [
                raw_problem(
                    1,
                    600001,
                    "SingleChoice",
                    "<p>plain</p>",
                    options=[{"key": "A", "value": "甲"}, {"key": "B", "value": "乙"}],
                    user={"count": 3, "my_count": 0},
                ),
                raw_problem(
                    2,
                    600002,
                    "FillBlank",
                    "<p>fill</p>",
                    user={"count": 2, "my_count": 1, "is_right": False},
                    problem_type=4,
                ),
                raw_problem(
                    3,
                    600003,
                    "ShortAnswer",
                    "<p>essay</p>",
                    problem_type=5,
                ),
            ]
        }
    }
    plan = parse_assignment_plan(COURSE, leaf, raw)
    assert len(plan.problems) == 3
    assert plan.problems[0].state is ProblemStateStatus.OPEN
    assert plan.problems[0].remaining == 3
    assert plan.problems[1].state is ProblemStateStatus.OPEN
    assert plan.problems[1].remaining == 1
    assert plan.problems[2].type is QuestionType.SUBJECTIVE
    assert not plan.objective
    assert plan.objective_count == 2
    assert plan.subjective_count == 1
    assert plan.unsupported_types == ("subjective",)

    only_objective = {"data": {"problems": raw["data"]["problems"][:2]}}
    assert parse_assignment_plan(COURSE, leaf, only_objective).objective


def test_parse_snapshots_preserves_absent_and_explicit_states() -> None:
    raw = {
        "data": {
            "problems": [
                raw_problem(1, 600001, "SingleChoice", "x"),
                raw_problem(
                    2,
                    600002,
                    "FillBlank",
                    "x",
                    problem_type=4,
                    user={
                        "count": 2,
                        "my_count": 1,
                        "is_right": False,
                        "my_score": "0.00",
                        "my_answers": {
                            "1": {"answer": "12H", "is_right": True},
                            "2": {"answer": "34H", "is_right": False},
                        },
                        "answers": {"1": ["12H"], "2": ["56H"]},
                        "submit_time": "2026-01-01 10:00",
                    },
                ),
            ]
        }
    }
    snapshots = parse_exercise_snapshots(
        raw,
        leaf_id="40001",
        exercise_id="500005",
        observed_at=T0,
        raw_hash="abc123",
        id_factory=lambda: uuid4(),
    )
    assert len(snapshots) == 2
    first = snapshots[0]
    assert first.count == 3
    assert first.my_count == 0
    assert first.is_right is None
    assert first.derive_status() is ProblemStateStatus.OPEN
    second = snapshots[1]
    assert second.my_score == 0.0
    assert second.per_blank[1].is_right is True
    assert second.per_blank[2].answer == "34H"
    assert second.revealed_answers == {"1": ["12H"], "2": ["56H"]}
    assert second.remaining == 1
    assert second.derive_status() is ProblemStateStatus.OPEN


def test_parse_subjective_snapshot_preserves_status_grade_and_answer_filelist() -> None:
    raw = {
        "data": {
            "problems": [
                raw_problem(
                    1,
                    600009,
                    "ShortAnswer",
                    "<p>essay</p>",
                    problem_type=5,
                    user={
                        "count": 1,
                        "my_count": 1,
                        "status": 4,
                        "my_score": "9.50",
                        "is_right": False,
                        "my_answer": {
                            "content": "",
                            "time": "0",
                            "oSubject": {
                                "attachments": {
                                    "filelist": [
                                        {
                                            "fileName": "es.pdf",
                                            "fileUrl": "https://cdn.example.invalid/es.pdf",
                                            "fileType": "pdf",
                                            "fileSize": "175.65KB",
                                            "_fileSize": 179862,
                                        }
                                    ]
                                }
                            },
                        },
                    },
                )
            ]
        }
    }
    snapshots = parse_exercise_snapshots(
        raw,
        leaf_id="40001",
        exercise_id="500005",
        observed_at=T0,
        raw_hash="abc123",
        id_factory=lambda: uuid4(),
    )
    snapshot = snapshots[0]
    assert snapshot.status == 4
    assert snapshot.my_score == 9.5
    assert snapshot.is_right is False
    assert snapshot.derive_subjective_status() is ProblemStateStatus.GRADED
    assert snapshot.subjective_answer is not None
    assert snapshot.subjective_answer.content == ""
    assert snapshot.subjective_answer.time == "0"
    file_item = snapshot.subjective_answer.attachments[0]
    assert file_item.file_name == "es.pdf"
    assert file_item.file_url == "https://cdn.example.invalid/es.pdf"
    assert file_item.file_type == "pdf"
    assert file_item.file_size == "175.65KB"
    assert file_item.size_bytes == 179862


def test_parse_exercise_problems_decodes_types_options_blanks_and_images() -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "fonts" / "obfuscated_sample.ttf"
    mapping = OutlineFontDecoder().mapping_from_bytes(fixture.read_bytes())
    image_url = "https://cdn.example.invalid/question.png"
    image = ImageRef(sha256="f" * 64, media_type="image/png", url=image_url)
    raw = {
        "data": {
            "problems": [
                raw_problem(
                    1,
                    600001,
                    "Judgement",
                    '<p><span class="xuetangx-com-encrypted-font">甲乙</span>!</p>',
                    options=[
                        {"key": "true", "value": ""},
                        {"key": "false", "value": ""},
                    ],
                    problem_type=6,
                    score=2,
                ),
                raw_problem(
                    2,
                    600002,
                    "FillBlank",
                    '<p>值=<span class="blank-item">['
                    '<span class="xuetangx-com-encrypted-font">甲乙</span>1]</span>'
                    f'<img src="{image_url}"></p>',
                    blanks=[{"Num": 1, "Score": 4}],
                    blank_count=1,
                    problem_type=4,
                    score=4,
                ),
                raw_problem(
                    3,
                    600003,
                    "SingleChoice",
                    "<p>plain stem</p>",
                    options=[
                        {"key": "A", "value": "<p>opt a</p>"},
                        {"key": "B", "value": "<p>opt b</p>"},
                    ],
                ),
            ]
        }
    }
    urls = collect_image_urls(raw)
    assert urls == [image_url]
    problems = parse_exercise_problems(
        raw,
        leaf_id="40001",
        exercise_id="500005",
        mapping=mapping,
        image_refs={image_url: image},
    )
    assert len(problems) == 3
    judge, fill, single = problems
    assert judge.type is QuestionType.JUDGE
    assert judge.stem == "乙丙!"
    assert [opt.key for opt in judge.options] == ["true", "false"]
    assert judge.options[0].text == "正确"
    assert fill.type is QuestionType.FILL
    assert fill.blanks[0].number == 1
    assert fill.blanks[0].score == 4.0
    assert "[乙丙1]" in fill.stem
    assert fill.images == (image,)
    assert fill.decode_version == OUTLINE_DECODE_VERSION
    assert single.type is QuestionType.SINGLE
    assert single.options[1].text == "opt b"
    assert len({p.fingerprint for p in problems}) == 3


def test_build_problem_apply_payload_matches_observed_platform_shape() -> None:
    judge = make_problem(QuestionType.JUDGE, problem_id="700001")
    assert build_problem_apply_payload("900001", judge, ["true"]) == {
        "classroom_id": 900001,
        "problem_id": 700001,
        "answer": ["true"],
    }
    single = make_problem(QuestionType.SINGLE, problem_id="700002")
    assert build_problem_apply_payload("900001", single, ["A"]) == {
        "classroom_id": 900001,
        "problem_id": 700002,
        "answer": ["A"],
    }
    fill = make_problem(QuestionType.FILL, problem_id="700003")
    assert build_problem_apply_payload("900001", fill, ["12H", "34H"]) == {
        "classroom_id": 900001,
        "problem_id": 700003,
        "answers": {"1": "12H", "2": "34H"},
    }
