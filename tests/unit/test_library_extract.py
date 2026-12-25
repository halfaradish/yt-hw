from __future__ import annotations

import copy
import io
import json
import zipfile
from typing import Any, cast

import pytest
from tests.library_samples import (
    build_ppt_bytes,
    build_pptx_bytes,
    load_library_fixture,
)

from yt_hw.adapters.library_extract import (
    CARDS_EXTRACTOR,
    PPT_EXTRACTOR,
    PPTX_EXTRACTOR,
    OfflineLibraryExtractor,
)
from yt_hw.domain.model.library import LibraryExtractionStatus


def test_pptx_follows_presentation_order_and_joins_runs() -> None:
    data = build_pptx_bytes(
        [
            [["合成", "标题"], "第二段"],
            ["Synthetic End"],
        ],
        order=[2, 1],
    )
    outcome = OfflineLibraryExtractor().extract_attachment(data, ".PPTX")

    assert outcome.status is LibraryExtractionStatus.EXTRACTED
    assert outcome.extractor == PPTX_EXTRACTOR and outcome.error is None
    assert [(doc.locator, doc.page_number, doc.text) for doc in outcome.documents] == [
        ("slide:1", 1, "Synthetic End"),
        ("slide:2", 2, "合成标题\n第二段"),
    ]


def test_pptx_rejects_bad_or_escaping_package_parts() -> None:
    extractor = OfflineLibraryExtractor()
    bad_zip = extractor.extract_attachment(b"PK\x03\x04not a zip", "pptx")
    assert bad_zip.status is LibraryExtractionStatus.FAILED
    assert bad_zip.error == "invalid_pptx_zip"
    assert bad_zip.extractor == PPTX_EXTRACTOR

    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as archive:
        archive.writestr("readme.txt", "synthetic")
    missing = extractor.extract_attachment(empty.getvalue(), "pptx")
    assert missing.status is LibraryExtractionStatus.FAILED
    assert missing.error == "pptx_missing_presentation"

    escaped = io.BytesIO()
    with zipfile.ZipFile(escaped, "w") as archive:
        archive.writestr("ppt/presentation.xml", _presentation())
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            _rels("../outside.xml"),
        )
        archive.writestr("outside.xml", "<p:sld/>")
    blocked = extractor.extract_attachment(escaped.getvalue(), "pptx")
    assert blocked.status is LibraryExtractionStatus.FAILED
    assert blocked.error == "pptx_slide_part_missing"


def _presentation() -> str:
    return (
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/'
        'presentationml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>'
    )


def _rels(target: str) -> str:
    return (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships"><Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        f'relationships/slide" Target="{target}"/></Relationships>'
    )


def test_legacy_ppt_reads_compound_stream_and_text_atoms() -> None:
    data = build_ppt_bytes(
        [
            [("chars", "第一页合成文本"), ("bytes", "第一页第二行")],
            [("bytes", "第二页 GBK 文本")],
        ]
    )
    outcome = OfflineLibraryExtractor().extract_attachment(data, "ppt")

    assert outcome.status is LibraryExtractionStatus.EXTRACTED
    assert outcome.extractor == PPT_EXTRACTOR and outcome.error is None
    assert [(doc.locator, doc.page_number, doc.text) for doc in outcome.documents] == [
        ("slide:1", 1, "第一页合成文本\n第一页第二行"),
        ("slide:2", 2, "第二页 GBK 文本"),
    ]


def test_attachment_rejects_unsupported_unknown_and_malformed_files() -> None:
    extractor = OfflineLibraryExtractor()
    unsupported = extractor.extract_attachment(b"%PDF synthetic", "pdf")
    assert unsupported.status is LibraryExtractionStatus.UNSUPPORTED
    assert unsupported.error == "unsupported_attachment_type_pdf"
    unknown = extractor.extract_attachment(b"just synthetic bytes", "")
    assert unknown.status is LibraryExtractionStatus.UNSUPPORTED
    assert unknown.error == "unrecognized_attachment_format"
    empty = extractor.extract_attachment(b"", "")
    assert empty.status is LibraryExtractionStatus.FAILED
    assert empty.error == "empty_attachment"
    corrupt_ole = extractor.extract_attachment(
        bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 600, "ppt"
    )
    assert corrupt_ole.status is LibraryExtractionStatus.FAILED
    assert corrupt_ole.error == "invalid_ppt_byte_order"


def test_cards_extractor_uses_fixture_pages_and_reports_invalid_json() -> None:
    sample = load_library_fixture("student_cards_sample.json")
    raw = json.dumps(sample["detlist"], ensure_ascii=False).encode("utf-8")
    extractor = OfflineLibraryExtractor()
    outcome = extractor.extract_cards(raw)

    assert outcome.status is LibraryExtractionStatus.EXTRACTED
    assert outcome.extractor == CARDS_EXTRACTOR and outcome.error is None
    assert [(doc.locator, doc.page_number) for doc in outcome.documents] == [
        ("page:1", 1),
        ("page:2", 2),
    ]
    assert outcome.documents[0].text == "合成示例标题\n这是用于契约测试的合成段落。"
    assert outcome.documents[1].text == "含内嵌媒体的合成页"

    broken = extractor.extract_cards(b"{not json")
    assert broken.status is LibraryExtractionStatus.FAILED
    assert broken.error == "invalid_cards_json"

    missing_slides = copy.deepcopy(cast("dict[str, Any]", sample["detlist"]))
    missing_slides["data"].pop("Slides")
    malformed = extractor.extract_cards(
        json.dumps(missing_slides, ensure_ascii=False).encode("utf-8")
    )
    assert malformed.status is LibraryExtractionStatus.FAILED
    assert malformed.error == "invalid_cards_structure"


@pytest.mark.parametrize("declared", ["ppt", "pptx"])
def test_binary_archive_does_not_follow_declared_type_over_magic(declared: str) -> None:
    extractor = OfflineLibraryExtractor()
    data = build_pptx_bytes([["Synthetic slide"]])
    outcome = extractor.extract_attachment(data, declared)
    assert outcome.status is LibraryExtractionStatus.EXTRACTED
    assert outcome.extractor == PPTX_EXTRACTOR
