"""Synthetic traditional-exercise responses; no real course content."""

from __future__ import annotations

import json

FONT_URL = (
    "https://fe-static-yuketang.yuketang.cn/synthetic/"
    "exam_font_0123456789abcdef.ttf?signature=SYNTHETIC_FONT_SECRET"
)
IMAGE_URL_ONE = (
    "https://rain-oplat.xuetangx.com/synthetic/"
    "first-image-0123456789abcdef.png?signature=SYNTHETIC_IMAGE_ONE_SECRET"
)
IMAGE_URL_TWO = (
    "https://rain-oplat.xuetangx.com/synthetic/"
    "second-image-abcdef0123456789.png?signature=SYNTHETIC_IMAGE_TWO_SECRET"
)
READABLE_CIPHER = "甲乙丙丁戊己庚辛壬癸"
READABLE_TEXT = "乙丙丁戊己庚辛壬癸甲"


def exercise_problems() -> list[dict[str, object]]:
    """Five synthetic problems covering keys, revealed keys and missing cases."""

    return [
        {
            "problem_id": 97000101,
            "index": 1,
            "score": 2,
            "content": {
                "Type": "Judgement",
                "TypeText": "判断题",
                "Body": (
                    '<p>合成判断 <img src="https://images.example.invalid/'
                    'secret-signed-image?token=SECRET"></p>'
                    '<span class="xuetangx-com-encrypted-font">CIPHER_SECRET</span>'
                ),
                "Options": [
                    {"key": "true", "value": "正确"},
                    {"key": "false", "value": "错误"},
                ],
            },
            "user": {
                "count": 3,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answer": ["true"],
                "my_answer": ["true"],
            },
        },
        {
            "problem_id": 97000102,
            "index": 2,
            "score": 2,
            "content": {
                "Type": "SingleChoice",
                "TypeText": "单选题",
                "Body": "<p>合成单选</p>",
                "Options": [
                    {"key": "A", "value": "甲"},
                    {"key": "B", "value": "乙"},
                ],
            },
            "user": {
                "count": 2,
                "my_count": 1,
                "is_right": True,
                "is_show_answer": True,
                "answer": ["B"],
                "my_answer": ["B"],
            },
        },
        {
            "problem_id": 97000103,
            "index": 3,
            "score": 4,
            "blank_count": 2,
            "content": {
                "Type": "FillBlank",
                "TypeText": "填空题",
                "Body": "<p>合成填空</p>",
                "Blanks": [
                    {"Num": 1, "Score": 2, "CaseSensitive": True},
                    {"Num": 2, "Score": 2},
                ],
            },
            "user": {
                "count": 2,
                "my_count": 2,
                "is_right": False,
                "is_show_answer": True,
                "answers": {
                    "1": ["SYNTHETIC_OFFICIAL_ONE", "ACCEPTED_ALT_ONE"],
                    "2": ["SYNTHETIC_OFFICIAL_TWO"],
                },
                "my_answers": {
                    "1": {"answer": "SYNTHETIC_WRONG_ATTEMPT", "is_right": False},
                    "2": {"answer": "SYNTHETIC_OFFICIAL_TWO", "is_right": True},
                },
            },
        },
        {
            "problem_id": 97000104,
            "index": 4,
            "score": 4,
            "blank_count": 1,
            "content": {
                "Type": "FillBlank",
                "TypeText": "填空题",
                "Body": "<p>合成未揭示填空</p>",
                "Blanks": [{"Num": 1, "Score": 4}],
            },
            "user": {
                "count": 3,
                "my_count": 1,
                "is_right": False,
                "is_show_answer": False,
                "my_answers": {"1": {"answer": "SYNTHETIC_WRONG_REMAINING", "is_right": False}},
            },
        },
        {
            "problem_id": 97000105,
            "index": 5,
            "score": 10,
            "content": {
                "Type": "ShortAnswer",
                "TypeText": "主观题",
                "Body": "<p>合成主观题</p>",
            },
            "user": {
                "count": 1,
                "my_count": 1,
                "is_right": False,
                "is_show_answer": True,
                "answer": {},
                "my_answer": {
                    "content": "SYNTHETIC_SUBJECTIVE_ATTEMPT",
                    "oSubject": {"internal": "SHOULD_NOT_BE_COPIED"},
                    "time": 1700000000000,
                },
            },
        },
    ]


def exercise_raw(
    problems: list[dict[str, object]] | None = None,
) -> bytes:
    payload = {
        "success": True,
        "msg": "",
        "data": {
            "exercise_id": 95000001,
            "name": "合成传统练习",
            "problems": problems if problems is not None else exercise_problems(),
        },
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def readable_exercise_raw() -> bytes:
    """Synthetic exercise with an allowlisted font URL and two signed image URLs."""

    payload = json.loads(exercise_raw())
    data = payload["data"]
    data["font"] = FONT_URL
    problems = data["problems"]
    problems[0]["content"]["Body"] = (
        f'<p>合成判断 <img src="{IMAGE_URL_ONE}" alt="合成图一"></p>'
        f'<span class="xuetangx-com-encrypted-font">{READABLE_CIPHER}</span>'
    )
    problems[1]["content"]["Body"] = f'<p>合成单选 <img src="{IMAGE_URL_TWO}" alt="合成图二"></p>'
    problems[1]["content"]["Options"][0]["value"] = (
        f'<span class="xuetangx-com-encrypted-font">{READABLE_CIPHER}</span>'
    )
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
