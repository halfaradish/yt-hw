from __future__ import annotations

import copy
from typing import Any, cast

import pytest
from tests.library_samples import load_library_fixture

from yt_hw.adapters.yuketang.library_payload import (
    parse_cards_payload,
    parse_chapter_payload,
    parse_leaf_library_payload,
)
from yt_hw.domain.errors import GatewayError
from yt_hw.domain.model.library import (
    LibraryAssetKind,
    LibraryNodeKind,
)
from yt_hw.domain.rules.library import (
    PUBLIC_HOSTS,
    classify_node,
    host_allowed,
    public_host,
    source_fingerprint,
)


def _data(payload: dict[str, object]) -> dict[str, Any]:
    return cast("dict[str, Any]", payload["data"])


def test_unknown_leaf_types_remain_explicit_and_never_become_groups() -> None:
    assert classify_node(3, has_children=False) is LibraryNodeKind.ATTACHMENT
    assert classify_node(7, has_children=False) is LibraryNodeKind.ONLINE_CARDS
    assert classify_node(6, has_children=False) is LibraryNodeKind.EXERCISE
    assert classify_node(5, has_children=False) is LibraryNodeKind.LEGACY_EXAM
    assert classify_node(8, has_children=False) is LibraryNodeKind.CLASSROOM
    assert classify_node(99, has_children=False) is LibraryNodeKind.UNKNOWN
    assert classify_node(None, has_children=False) is LibraryNodeKind.UNKNOWN
    # Structural evidence wins over a missing or unexpected leaf_type value.
    assert classify_node(None, has_children=True) is LibraryNodeKind.GROUP
    assert classify_node(3, has_children=True) is LibraryNodeKind.GROUP


def test_public_host_only_accepts_plain_https_origin_and_exact_allowlists() -> None:
    assert public_host("https://Assets.Example.Invalid/a?x=1") == "assets.example.invalid"
    assert public_host("https://assets.example.invalid:443/a") == "assets.example.invalid"
    for bad in (
        "http://assets.example.invalid/a",
        "https://user@assets.example.invalid/a",
        "https://user:pass@assets.example.invalid/a",
        "https://assets.example.invalid:8443/a",
        "https://assets.example.invalid:notaport/a",
        "https:///missing-host",
        "https://assets.example.invalid.",
        "javascript:alert(1)",
        "",
    ):
        assert public_host(bad) is None, bad

    attachment_host = next(iter(PUBLIC_HOSTS[LibraryAssetKind.ATTACHMENT_FILE]))
    allowed = f"https://{attachment_host}/file.pptx"
    assert host_allowed(LibraryAssetKind.ATTACHMENT_FILE, allowed)
    assert not host_allowed(
        LibraryAssetKind.PAGE_COVER, allowed
    )  # an allowlist is scoped to one asset role
    assert not host_allowed(
        LibraryAssetKind.ATTACHMENT_FILE,
        f"http://{attachment_host}/file.pptx",
    )
    assert not host_allowed(
        LibraryAssetKind.ATTACHMENT_FILE,
        f"https://sub.{attachment_host}/file.pptx",
    )
    assert not host_allowed(
        LibraryAssetKind.ATTACHMENT_FILE,
        f"https://{attachment_host}.example.invalid/file.pptx",
    )
    assert source_fingerprint(allowed) == source_fingerprint(allowed)
    assert source_fingerprint(allowed) != source_fingerprint(allowed + "?v=2")
    assert len(source_fingerprint(allowed)) == 64


def test_chapter_parser_preserves_order_depth_unknowns_and_raw_sources() -> None:
    payload = load_library_fixture("chapter_tree_attachment.json")
    chapters, nodes = parse_chapter_payload(payload)

    assert [(chapter.chapter_id, chapter.position) for chapter in chapters] == [
        ("92000001", 1),
        ("92000002", 2),
    ]
    assert [node.node_id for node in nodes] == [
        "93000001",
        "93000002",
        "93000003",
        "93000004",
        "93000005",
        "93000006",
        "93000007",
        "93000008",
    ]
    assert [node.depth for node in nodes] == [1, 1, 1, 1, 2, 2, 3, 1]
    assert [node.kind for node in nodes] == [
        LibraryNodeKind.ATTACHMENT,
        LibraryNodeKind.EXERCISE,
        LibraryNodeKind.CLASSROOM,
        LibraryNodeKind.GROUP,
        LibraryNodeKind.ATTACHMENT,
        LibraryNodeKind.GROUP,
        LibraryNodeKind.UNKNOWN,
        LibraryNodeKind.ATTACHMENT,
    ]
    by_id = {node.node_id: node for node in nodes}
    assert by_id["93000001"].parent_id is None
    assert by_id["93000005"].parent_id == "93000004"
    assert by_id["93000007"].parent_id == "93000006"
    assert by_id["93000007"].position_path == (4, 2, 1)
    assert by_id["93000007"].leaf_type == 99
    assert by_id["93000004"].leaf_type is None
    assert by_id["93000004"].chapter_id == "92000001"
    assert by_id["93000008"].chapter_position == 2
    # Exact original node dictionaries remain available to persistence.
    assert by_id["93000007"].source["leaf_type"] == 99
    assert by_id["93000007"].source["id"] == 93000007
    # Raw source is retained on the model but excluded from serialization.
    assert "source" not in by_id["93000007"].model_dump()
    assert "raw_marker" not in by_id["93000007"].model_dump_json()


def test_chapter_parser_keeps_exam_fields_and_detects_duplicate_ids() -> None:
    cards_payload = load_library_fixture("chapter_tree_cards.json")
    _chapters, nodes = parse_chapter_payload(cards_payload)
    exam = next(node for node in nodes if node.leaf_type == 5)
    assert exam.kind is LibraryNodeKind.LEGACY_EXAM
    assert set(exam.source["exam"]) == {
        "online_proctor",
        "is_offline",
        "is_partial_participation",
    }

    duplicate = copy.deepcopy(cards_payload)
    leaves = _data(duplicate)["course_chapter"][0]["section_leaf_list"]
    leaves.append(copy.deepcopy(leaves[0]))
    with pytest.raises(GatewayError, match="重复"):
        parse_chapter_payload(duplicate)

    failed = {"success": False, "msg": "synthetic failure"}
    with pytest.raises(GatewayError, match="synthetic failure"):
        parse_chapter_payload(failed)
    with pytest.raises(GatewayError, match="course_chapter"):
        parse_chapter_payload({"success": True, "data": {}})


def test_leaf_parser_keeps_attachment_metadata_and_separates_ids_by_type() -> None:
    samples = load_library_fixture("leaf_info_samples.json")
    attachment_payload = cast("dict[str, Any]", samples["attachments"])
    attachment = parse_leaf_library_payload(
        attachment_payload,
        node_id="93000001",
        title="合成课件一",
        leaf_type=3,
    )
    assert attachment.title == "合成课件一"
    assert [item.file_type for item in attachment.attachments] == ["ppt", "pptx"]
    assert all(
        item.url.startswith("https://attachments.example.invalid/")
        for item in attachment.attachments
    )
    assert attachment.cards_id is None and attachment.exercise_id is None
    assert "attachments.example.invalid" not in attachment.model_dump_json()
    assert "file_url" not in attachment.model_dump_json()

    cards_payload = cast("dict[str, Any]", samples["cards"])
    cards = parse_leaf_library_payload(
        cards_payload,
        node_id="93100001",
        title="合成在线课件",
        leaf_type=7,
    )
    assert cards.cards_id == "96000001"
    assert cards.attachments == ()

    exercise_payload = cast("dict[str, Any]", samples["exercise"])
    exercise = parse_leaf_library_payload(
        exercise_payload,
        node_id="93000002",
        title="合成练习一",
        leaf_type=6,
    )
    assert exercise.exercise_id == "95000001"
    assert exercise.sku_id == "200002"
    assert exercise.cards_id is None and exercise.attachments == ()
    missing_sku_payload = copy.deepcopy(exercise_payload)
    missing_sku_payload["data"].pop("sku_id")
    missing_sku = parse_leaf_library_payload(
        missing_sku_payload,
        node_id="93000002",
        title="合成练习一",
        leaf_type=6,
    )
    assert missing_sku.exercise_id == "95000001"
    assert missing_sku.sku_id is None

    # The leaf parser does not turn legacy exams or classroom activities into materials.
    exam = parse_leaf_library_payload(
        cast("dict[str, Any]", samples["exam"]),
        node_id="93100002",
        title="合成旧式考试",
        leaf_type=5,
    )
    assert exam.exercise_id is None and exam.cards_id is None


def test_cards_parser_extracts_page_text_media_and_redacts_urls() -> None:
    payload = load_library_fixture("student_cards_sample.json")
    detlist = cast("dict[str, Any]", payload["detlist"])
    cards = parse_cards_payload(detlist)

    assert cards.title == "合成在线课件"
    assert (cards.page_count, cards.width, cards.height) == (2, 780, 540)
    assert [page.page_number for page in cards.pages] == [1, 2]
    assert cards.pages[0].text == "合成示例标题\n这是用于契约测试的合成段落。"
    assert cards.pages[1].text == "含内嵌媒体的合成页"
    assert len(cards.pages[0].images) == 1
    assert cards.pages[0].images[0].label is None
    assert cards.pages[0].images[0].url == (
        "https://images.example.invalid/synthetic/diagram-a.png"
    )
    assert cards.pages[0].media == ()
    media = cards.pages[1].media[0]
    assert media.label == "合成片段（00:30）"
    assert media.qualities == ("quality10", "quality20")
    assert media.host == "media.example.invalid"
    dumped = cards.model_dump_json()
    assert "auth_key" not in dumped
    assert "REDACTED" not in dumped
    assert "media.example.invalid" in dumped  # non-secret host classification remains visible
    assert "/synthetic/clip-a" not in dumped
    assert "covers.example.invalid" not in dumped
    assert "images.example.invalid" not in dumped


def test_cards_parser_recurses_groups_tables_and_joins_text_runs() -> None:
    payload = load_library_fixture("student_cards_sample.json")
    detlist = copy.deepcopy(payload["detlist"])
    assert isinstance(detlist, dict)
    slides = _data(detlist)["Slides"]
    slides[0]["Shapes"].append(
        {
            "Type": "msoGroup",
            "ShapeType": 6,
            "ID": 900,
            "Children": {
                "Rows": [
                    {
                        "Cells": [
                            {
                                "Type": "msoTextBox",
                                "ShapeType": 17,
                                "ID": 901,
                                "Paragraphs": [
                                    {
                                        "Lines": [
                                            {
                                                "Texts": [
                                                    {"Text": "嵌套"},
                                                    {"Text": "合并文本"},
                                                ]
                                            }
                                        ]
                                    }
                                ],
                            },
                            {
                                "Type": "msoPicture",
                                "ShapeType": 13,
                                "ID": 902,
                                "URL": "https://images.example.invalid/nested.png",
                            },
                        ]
                    }
                ]
            },
        }
    )
    cards = parse_cards_payload(detlist)
    assert cards.pages[0].text.endswith("嵌套合并文本")
    assert len(cards.pages[0].images) == 2
    assert cards.pages[0].images[1].url.endswith("/nested.png")

    with pytest.raises(GatewayError, match="Slides"):
        parse_cards_payload({"errcode": 0, "data": {"ID": "96000001"}})
