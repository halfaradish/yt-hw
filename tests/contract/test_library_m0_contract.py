from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FIXTURES = Path(__file__).parents[1] / "fixtures" / "library"


def load_fixture(name: str) -> dict[str, Any]:
    value = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def iter_urls(value: object) -> Iterator[str]:
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_urls(item)


def iter_nodes(leaves: list[dict[str, Any]]) -> Iterator[tuple[int, dict[str, Any]]]:
    for leaf in leaves:
        yield 1, leaf
        children = leaf.get("leaf_list")
        if isinstance(children, list):
            for depth, child in iter_nodes(children):
                yield depth + 1, child


def tree_nodes(payload: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    nodes: list[tuple[int, dict[str, Any]]] = []
    for chapter in payload["data"]["course_chapter"]:
        for depth, node in iter_nodes(chapter["section_leaf_list"]):
            nodes.append((depth, node))
    return nodes


def test_library_fixtures_are_synthetic_and_contain_no_real_hosts() -> None:
    files = sorted(FIXTURES.glob("*.json"))
    assert len(files) == 6
    for path in files:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
        urls = list(iter_urls(payload))
        for url in urls:
            hostname = urlsplit(url).hostname
            assert hostname is not None and hostname.endswith(".invalid"), (path.name, url)
            if "REDACTED" in url:
                assert "auth_key=REDACTED" in url or "signature=REDACTED" in url


def test_chapter_contract_preserves_groups_depth_and_unknown_types() -> None:
    attachment = load_fixture("chapter_tree_attachment.json")
    nodes = tree_nodes(attachment)
    groups = [node for _, node in nodes if "leaf_type" not in node and node.get("leaf_list")]
    unknown = [node for _, node in nodes if node.get("leaf_type") == 99]

    assert len(attachment["data"]["course_chapter"]) == 2
    assert groups and all("leaf_type" not in group for group in groups)
    assert unknown and unknown[0]["id"] == 93000007
    assert max(depth for depth, _ in nodes) == 3
    assert {node["leaf_type"] for _, node in nodes if "leaf_type" in node} == {3, 6, 8, 99}

    cards = load_fixture("chapter_tree_cards.json")
    card_nodes = [node for _, node in tree_nodes(cards)]
    assert {node["leaf_type"] for node in card_nodes} == {5, 7, 8}
    exam = next(node for node in card_nodes if node["leaf_type"] == 5)
    assert set(exam["exam"]) == {"online_proctor", "is_offline", "is_partial_participation"}


def test_leaf_info_contract_distinguishes_attachments_from_cards_and_exams() -> None:
    samples = load_fixture("leaf_info_samples.json")
    attachments = samples["attachments"]["data"]["content_info"]
    assert [item["file_type"] for item in attachments["download"]] == ["ppt", "pptx"]
    assert all(
        item["file_url"].startswith("https://attachments.example.invalid/")
        for item in attachments["download"]
    )

    cards = samples["cards"]["data"]
    assert cards["leaf_type"] == 7
    assert cards["content_info"]["leaf_type_id"] == 96000001
    assert cards["content_info"]["download"] == []
    assert samples["exercise"]["data"]["content_info"]["leaf_type_id"] == 95000001
    assert samples["exam"]["data"]["content_info"]["leaf_type_id"] == 97000001


def test_student_cards_contract_keeps_text_media_cover_and_unanswered_problem() -> None:
    sample = load_fixture("student_cards_sample.json")
    cover = sample["cover"]["data"]
    cards = sample["detlist"]["data"]
    slides = cards["Slides"]
    shapes = [shape for slide in slides for shape in slide["Shapes"]]
    texts = [
        run["Text"]
        for shape in shapes
        for paragraph in shape.get("Paragraphs", [])
        for line in paragraph.get("Lines", [])
        for run in line.get("Texts", [])
        if "Text" in run
    ]
    media = next(shape for shape in shapes if shape.get("playurl"))

    assert cover["count"] == len(slides) == 2
    assert cards["Title"] == cover["title"]
    assert (cards["Width"], cards["Height"]) == (780, 540)
    assert "合成示例标题" in texts and "含内嵌媒体的合成页" in texts
    assert all(slide["Cover"].startswith("https://covers.example.invalid/") for slide in slides)
    assert {"msoTextBox", "msoPicture", "msoAutoShape"} <= {shape["Type"] for shape in shapes}
    assert set(media["playurls"]) == {"quality20", "quality10"}
    assert media["playurl"] not in media["playurls"]["quality20"]
    embedded = cards["problem_results"][0]
    assert embedded["answer"] is None and embedded["problem_result"] is None


def test_answer_field_matrix_separates_authoritative_keys_from_user_feedback() -> None:
    cases = {item["case"]: item for item in load_fixture("exercise_answer_fields.json")["cases"]}
    assert cases["judgement_correct"]["user"]["answer"] == ["true"]
    assert cases["singlechoice_correct"]["user"]["answer"] == ["B"]
    assert cases["fillblank_correct"]["user"]["answers"]["1"] == ["SELECT"]
    assert "answer" not in cases["fillblank_correct"]["user"]

    revealed = cases["fillblank_wrong_exhausted_revealed"]["user"]
    assert revealed["is_right"] is False
    assert revealed["my_count"] == revealed["count"] and revealed["is_show_answer"] is True
    assert revealed["answers"]["1"] == ["SYNTHETIC_OFFICIAL", "ACCEPTED_ALTERNATIVE"]
    assert revealed["my_answers"]["1"]["answer"] == "SYNTHETIC_WRONG_ATTEMPT"

    remaining = cases["fillblank_wrong_remaining_no_reveal"]["user"]
    assert remaining["is_show_answer"] is False
    assert "answers" not in remaining and "answer" not in remaining
    assert remaining["my_answers"]["1"]["is_right"] is False

    subjective = cases["shortanswer_wrong_has_no_key"]["user"]
    assert subjective["is_show_answer"] is True and "answers" not in subjective
    assert "answers" not in cases["unattempted"]["user"]


def test_legacy_exam_contract_keeps_attempts_apart_from_official_answers() -> None:
    sample = load_fixture("legacy_exam_review.json")
    assert sample["main_cover"]["data"]["show_answer"] is True
    paper = sample["show_paper"]["data"]["problems"]
    by_type = {item["Type"]: item for item in paper}
    assert by_type["SingleChoice"]["Answer"] == ["B"]
    assert by_type["ShortAnswer"]["Answer"] == ""
    assert all(set(option) == {"key", "value"} for option in by_type["SingleChoice"]["Options"])

    results = {
        item["problem_id"]: item for item in sample["problem_results"]["data"]["problem_results"]
    }
    single = results[98100001]
    assert single["result"] == ["A"] and single["correct"] is False
    assert single["answer"] == single["result"] != by_type["SingleChoice"]["Answer"]
