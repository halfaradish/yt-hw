from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from tests.fakes import COURSE_A, COURSE_B, FakeClock
from tests.library_exercise_samples import exercise_problems, exercise_raw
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
from yt_hw.adapters.storage import FileBlobStore, SqliteLibraryStore, SqliteStateStore
from yt_hw.adapters.yuketang.library_payload import (
    parse_cards_payload,
    parse_chapter_payload,
)
from yt_hw.application.ports.library import (
    CardsFetch,
    ChapterFetch,
    ExerciseFetch,
    FetchReceipt,
    LeafFetch,
)
from yt_hw.application.usecases import library as library_usecase
from yt_hw.application.usecases.library import LibraryService
from yt_hw.domain.errors import ConfigError, GatewayError, LibraryResourceError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryAssetKind,
    LibraryAssetStatus,
    LibraryAttachmentSource,
    LibraryExtractionStatus,
    LibraryLeaf,
    LibraryMaterialKind,
    LibraryNodeKind,
    LibraryProblemType,
)
from yt_hw.domain.rules.library import public_host

PPTX_DATA = build_pptx_bytes(
    [
        ["合成讲义第一页", ["合成", "讲义", "第二段"]],
        ["Synthetic Slide Two"],
    ]
)
PPT_DATA = build_ppt_bytes(
    [
        [("chars", "第一页合成文本"), ("bytes", "第一页第二行")],
        [("bytes", "第二页 GBK 文本")],
    ]
)
ATTACHMENT_URL_1 = "https://attachments.example.invalid/synthetic/deck.pptx"
ATTACHMENT_URL_2 = "https://attachments.example.invalid/synthetic/legacy.ppt"

COVER_RAW = b'{"errcode":0,"data":{"count":2,"title":"synthetic cover"}}'
CARDS_FIXTURE = load_library_fixture("student_cards_sample.json")


def _chapter_payload() -> dict[str, object]:
    return {
        "success": True,
        "data": {
            "course_id": "88000001",
            "course_name": "合成在线课程",
            "course_chapter": [
                {
                    "id": 91000101,
                    "name": "合成第一章",
                    "order": 1,
                    "section_leaf_list": [
                        {"id": 91100001, "name": "合成附件节点", "leaf_type": 3},
                        {
                            "id": 91100002,
                            "name": "合成专题分组",
                            "order": 2,
                            "leaf_list": [
                                {
                                    "id": 91100003,
                                    "name": "合成在线课件节点",
                                    "leaf_type": 7,
                                }
                            ],
                        },
                        {"id": 91100004, "name": "合成练习节点", "leaf_type": 6},
                        {"id": 91100005, "name": "合成旧考试节点", "leaf_type": 5},
                    ],
                },
                {"id": 91000102, "name": "合成空章", "order": 2, "section_leaf_list": []},
            ],
        },
    }


def _cards_payload() -> dict[str, Any]:
    return cast("dict[str, Any]", copy.deepcopy(CARDS_FIXTURE["detlist"]))


def _cards_raw(payload: dict[str, Any], *, compact: bool) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":") if compact else None,
    ).encode("utf-8")


def _mutate_signed_media(payload: dict[str, Any]) -> None:
    for slide in payload["data"]["Slides"]:
        for shape in slide["Shapes"]:
            if isinstance(shape.get("playurl"), str):
                shape["playurl"] = shape["playurl"].replace("REDACTED", "ROTATED")
            variants = shape.get("playurls")
            if isinstance(variants, dict):
                for name, values in variants.items():
                    variants[name] = [
                        value.replace("REDACTED", "ROTATED") if isinstance(value, str) else value
                        for value in values
                    ]


class FakeLibraryGateway:
    def __init__(self, course: CourseSummary) -> None:
        self.courses = [course]
        self.ready_checks = 0
        self.chapter_calls = 0
        self.leaf_calls: list[str] = []
        self.cover_calls: list[str] = []
        self.cards_calls: list[str] = []
        self.exercise_calls: list[tuple[str, str]] = []
        payload = _chapter_payload()
        chapters, nodes = parse_chapter_payload(payload)
        self.chapter_fetch = ChapterFetch(
            raw=b'{"synthetic":"chapter raw response"}',
            chapters=chapters,
            nodes=nodes,
        )
        self.leaf_fetches = {
            "91100001": LeafFetch(
                raw=b'{"synthetic":"attachment leaf raw"}',
                leaf=LibraryLeaf(
                    node_id="91100001",
                    title="合成附件资料",
                    leaf_type=3,
                    attachments=(
                        LibraryAttachmentSource(
                            file_name="合成讲义.pptx",
                            file_type="pptx",
                            size_bytes=len(PPTX_DATA),
                            url=ATTACHMENT_URL_1,
                        ),
                        LibraryAttachmentSource(
                            file_name="旧版合成.ppt",
                            file_type="ppt",
                            size_bytes=len(PPT_DATA),
                            url=ATTACHMENT_URL_2,
                        ),
                    ),
                ),
            ),
            "91100003": LeafFetch(
                raw=b'{"synthetic":"cards leaf raw"}',
                leaf=LibraryLeaf(
                    node_id="91100003",
                    title="合成在线课件节点",
                    leaf_type=7,
                    cards_id="96000001",
                ),
            ),
            "91100004": LeafFetch(
                raw=b'{"synthetic":"exercise leaf raw"}',
                leaf=LibraryLeaf(
                    node_id="91100004",
                    title="合成练习节点",
                    leaf_type=6,
                    exercise_id="95000001",
                    sku_id="200002",
                ),
            ),
            "91100005": LeafFetch(
                raw=b'{"synthetic":"legacy exam leaf raw"}',
                leaf=LibraryLeaf(
                    node_id="91100005",
                    title="合成旧考试节点",
                    leaf_type=5,
                ),
            ),
        }
        self.cover_raw = COVER_RAW
        self.cards_payload = _cards_payload()
        self.cards_raw = _cards_raw(self.cards_payload, compact=True)
        self.exercise_raw = exercise_raw()
        self.exercise_failure: str | None = None

    def assert_ready(self) -> None:
        self.ready_checks += 1

    def list_courses(self) -> list[CourseSummary]:
        return list(self.courses)

    def get_course(self, classroom_id: str) -> CourseSummary:
        for course in self.courses:
            if course.classroom_id == classroom_id:
                return course
        raise AssertionError(f"unknown synthetic course {classroom_id}")

    def fetch_chapter_tree(self, course: CourseSummary) -> ChapterFetch:
        assert course.classroom_id == COURSE_A.classroom_id
        self.chapter_calls += 1
        return self.chapter_fetch

    def fetch_leaf(
        self,
        course: CourseSummary,
        node_id: str,
        *,
        title: str,
        leaf_type: int,
    ) -> LeafFetch:
        assert course.classroom_id == COURSE_A.classroom_id
        assert title
        self.leaf_calls.append(node_id)
        fetch = self.leaf_fetches[node_id]
        assert fetch.leaf.leaf_type == leaf_type
        return fetch

    def fetch_cards_cover(self, course: CourseSummary, cards_id: str) -> bytes:
        assert course.classroom_id == COURSE_A.classroom_id
        self.cover_calls.append(cards_id)
        return self.cover_raw

    def fetch_cards(self, course: CourseSummary, cards_id: str) -> CardsFetch:
        assert course.classroom_id == COURSE_A.classroom_id
        self.cards_calls.append(cards_id)
        return CardsFetch(
            raw=self.cards_raw,
            cards=parse_cards_payload(self.cards_payload),
        )

    def fetch_exercise(
        self,
        course: CourseSummary,
        exercise_id: str,
        sku_id: str,
    ) -> ExerciseFetch:
        assert course.classroom_id == COURSE_A.classroom_id
        self.exercise_calls.append((exercise_id, sku_id))
        if self.exercise_failure is not None:
            raise GatewayError(self.exercise_failure)
        return ExerciseFetch(raw=self.exercise_raw)


@dataclass
class FakeResourceFetcher:
    blobs: FileBlobStore
    payloads: dict[str, tuple[bytes, str]]
    failures: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, frozenset[str], int]] = field(default_factory=list)

    def fetch(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        max_bytes: int,
    ) -> FetchReceipt:
        self.calls.append((url, allowed_hosts, max_bytes))
        host = public_host(url)
        if host is None or host not in allowed_hosts:
            raise LibraryResourceError("host_not_allowed")
        if url in self.failures:
            raise LibraryResourceError(self.failures[url])
        if url not in self.payloads:
            raise LibraryResourceError("http_404")
        data, media_type = self.payloads[url]
        if len(data) > max_bytes:
            raise LibraryResourceError("too_large")
        return FetchReceipt(
            sha256=self.blobs.put(data),
            size_bytes=len(data),
            media_type=media_type,
        )


@dataclass
class LibraryWorld:
    root: Path
    gateway: FakeLibraryGateway
    store: SqliteLibraryStore
    blobs: FileBlobStore
    downloader: FakeResourceFetcher
    clock: FakeClock

    def service(
        self,
        *,
        max_file_bytes: int = 10 * 1024 * 1024,
        max_sync_bytes: int = 10 * 1024 * 1024,
        max_resources: int = 20,
    ) -> LibraryService:
        return LibraryService(
            gateway=self.gateway,
            store=self.store,
            blobs=self.blobs,
            downloader=self.downloader,
            extractor=OfflineLibraryExtractor(),
            clock=self.clock,
            max_file_bytes=max_file_bytes,
            max_sync_bytes=max_sync_bytes,
            max_resources=max_resources,
        )


def _payload_map() -> dict[str, tuple[bytes, str]]:
    cards = parse_cards_payload(_cards_payload())
    payloads: dict[str, tuple[bytes, str]] = {
        ATTACHMENT_URL_1: (
            PPTX_DATA,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        ATTACHMENT_URL_2: (PPT_DATA, "application/vnd.ms-powerpoint"),
    }
    image_index = 0
    for page in cards.pages:
        assert page.cover_url is not None
        payloads[page.cover_url] = (
            f"\xff\xd8synthetic-cover-{page.page_number}".encode(),
            "image/jpeg",
        )
        for image in page.images:
            image_index += 1
            payloads[image.url] = (
                b"\x89PNG\r\n\x1a\nsynthetic-image-" + str(image_index).encode(),
                "image/png",
            )
    return payloads


def _make_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LibraryWorld:
    # Synthetic tests use .invalid hosts; scope the production role allowlist
    # to these fixture hosts only inside the test process.
    hosts = frozenset(
        {
            "attachments.example.invalid",
            "covers.example.invalid",
            "images.example.invalid",
            "media.example.invalid",
        }
    )
    monkeypatch.setattr(
        library_usecase,
        "PUBLIC_HOSTS",
        dict.fromkeys(LibraryAssetKind, hosts),
    )
    db_path = tmp_path / "state.db"
    with SqliteStateStore(db_path) as state:
        state.set_setting("selected_course", COURSE_A.model_dump(mode="json"))
    blobs = FileBlobStore(tmp_path / "blobs")
    gateway = FakeLibraryGateway(COURSE_A)
    return LibraryWorld(
        root=tmp_path,
        gateway=gateway,
        store=SqliteLibraryStore(db_path),
        blobs=blobs,
        downloader=FakeResourceFetcher(blobs=blobs, payloads=_payload_map()),
        clock=FakeClock(),
    )


def _material_by_node(world: LibraryWorld, classroom_id: str, node_id: str) -> Any:
    return next(
        material
        for material in world.store.list_materials(classroom_id)
        if material.node_id == node_id
    )


def test_sync_extract_search_export_and_idempotent_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        service = world.service()
        unsynced = service.catalog(None)
        assert unsynced.course == COURSE_A
        assert unsynced.synced_at is None and unsynced.chapters == ()
        assert unsynced.materials == 0
        assert world.gateway.ready_checks == 0
        assert world.gateway.leaf_calls == []
        with pytest.raises(ConfigError, match="没有课堂"):
            service.catalog("999999")

        report = service.sync()
        assert report.course == COURSE_A
        assert (report.chapters, report.nodes, report.groups, report.leaves) == (
            2,
            5,
            1,
            4,
        )
        assert (report.leaf_metadata_ok, report.leaf_metadata_failed) == (4, 0)
        assert report.materials == 2
        assert (report.attachment_materials, report.card_materials) == (1, 1)
        assert report.card_pages == 2
        assert report.assets_ready == 6
        assert report.assets_failed == 0 and report.assets_pending == 0
        assert report.assets_deferred == 1  # embedded media only
        assert (report.practice_exercises, report.practice_failed) == (1, 0)
        assert (
            report.practice_problems,
            report.practice_objective,
            report.practice_official_keys,
            report.practice_revealed_keys,
            report.practice_missing_keys,
            report.practice_subjective,
            report.practice_unknown,
            report.practice_malformed_keys,
        ) == (5, 4, 3, 1, 1, 1, 0, 0)
        assert report.downloaded_assets == 6 and report.reused_assets == 0
        expected_downloaded = sum(
            len(data) for url, (data, _media) in world.downloader.payloads.items()
        )
        assert report.downloaded_bytes == expected_downloaded
        assert report.issues == ()
        assert world.gateway.ready_checks == 1
        assert world.gateway.chapter_calls == 1
        assert world.gateway.leaf_calls == [
            "91100001",
            "91100003",
            "91100004",
            "91100005",
        ]
        assert world.gateway.cover_calls == ["96000001"]
        assert world.gateway.cards_calls == ["96000001"]
        assert world.gateway.exercise_calls == [("95000001", "200002")]
        assert len(world.downloader.calls) == 6
        for requested_url, allowed_hosts, max_bytes in world.downloader.calls:
            assert max_bytes > 0 and allowed_hosts
            assert "auth_key" not in requested_url
            assert "media.example.invalid" not in requested_url

        cid = COURSE_A.classroom_id
        attachment = _material_by_node(world, cid, "91100001")
        cards = _material_by_node(world, cid, "91100003")
        assert attachment.kind is LibraryMaterialKind.ATTACHMENT
        assert attachment.extraction_status is LibraryExtractionStatus.NOT_RUN
        assert cards.kind is LibraryMaterialKind.ONLINE_CARDS
        assert cards.metadata["cards_id"] == "96000001"
        assert cards.metadata["page_count"] == 2
        assert cards.metadata["cover_raw_sha"] == hashlib.sha256(COVER_RAW).hexdigest()
        assert world.blobs.get(attachment.raw_sha) == b'{"synthetic":"attachment leaf raw"}'
        assert world.blobs.get(cards.raw_sha) == _cards_raw(_cards_payload(), compact=True)
        assert world.blobs.get(cards.metadata["cover_raw_sha"]) == COVER_RAW

        attachment_assets = world.store.list_assets(attachment.material_id)
        assert [asset.status for asset in attachment_assets] == [
            LibraryAssetStatus.READY,
            LibraryAssetStatus.READY,
        ]
        assert [asset.blob_sha for asset in attachment_assets] == [
            hashlib.sha256(PPTX_DATA).hexdigest(),
            hashlib.sha256(PPT_DATA).hexdigest(),
        ]
        cards_assets = world.store.list_assets(cards.material_id)
        by_kind_status = {(asset.kind, asset.status) for asset in cards_assets}
        assert by_kind_status == {
            (LibraryAssetKind.PAGE_COVER, LibraryAssetStatus.READY),
            (LibraryAssetKind.IMAGE, LibraryAssetStatus.READY),
            (LibraryAssetKind.MEDIA, LibraryAssetStatus.DEFERRED),
        }
        media = [asset for asset in cards_assets if asset.kind is LibraryAssetKind.MEDIA]
        assert len(media) == 1
        assert media[0].status is LibraryAssetStatus.DEFERRED
        assert media[0].error_code == "media_deferred_m4"
        assert media[0].blob_sha is None and media[0].size_bytes is None
        assert media[0].page_number == 2 and media[0].label == "合成片段（00:30）"
        assert media[0].source_host == "media.example.invalid"

        # No persisted record or public model dump contains live source URLs.
        for model in (*world.store.list_materials(cid), *attachment_assets, *cards_assets):
            dumped = model.model_dump_json()
            assert "auth_key" not in dumped
            assert "playurl" not in dumped
            assert "REDACTED" not in dumped
            assert "https://" not in dumped
        assert "https://" not in report.model_dump_json()
        catalog = service.catalog(None)
        assert catalog.synced_at == report.synced_at
        assert [chapter.title for chapter in catalog.chapters] == [
            "合成第一章",
            "合成空章",
        ]
        assert catalog.chapters[1].nodes == ()
        node_views = catalog.chapters[0].nodes
        assert [node.kind for node in node_views] == [
            LibraryNodeKind.ATTACHMENT,
            LibraryNodeKind.GROUP,
            LibraryNodeKind.ONLINE_CARDS,
            LibraryNodeKind.EXERCISE,
            LibraryNodeKind.LEGACY_EXAM,
        ]
        assert [node.depth for node in node_views] == [1, 1, 2, 1, 1]
        assert node_views[2].page_count == 2
        assert node_views[2].assets_ready == 4 and node_views[2].assets_deferred == 1
        assert node_views[3].material_id is None
        assert node_views[3].exercise_key == f"{cid}:91100004"
        assert node_views[3].practice_problem_count == 5
        assert node_views[3].practice_official_keys == 3
        assert node_views[3].practice_revealed_keys == 1
        assert node_views[3].practice_missing_keys == 1
        assert (catalog.practice_exercises, catalog.practice_problems) == (1, 5)
        assert (catalog.practice_official_keys, catalog.practice_revealed_keys) == (3, 1)
        archived = world.store.list_exercises(cid)
        assert len(archived) == 1
        assert archived[0].exercise_key == f"{cid}:91100004"
        assert world.blobs.get(archived[0].raw_sha) == exercise_raw()
        evidence = world.store.list_answer_evidence(archived[0].exercise_key)
        assert len(evidence) == 3
        assert {item.answer_status for item in evidence} == {
            LibraryAnswerKeyStatus.AVAILABLE_CORRECT,
            LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED,
        }
        assert catalog.materials == 2
        assert (catalog.assets_ready, catalog.assets_failed, catalog.assets_deferred) == (
            6,
            0,
            1,
        )
        assert "https://" not in catalog.model_dump_json()

        extraction = service.extract()
        assert extraction.materials == 2
        assert (extraction.extracted, extraction.partial, extraction.failed) == (2, 0, 0)
        assert extraction.unsupported == 0 and extraction.not_run == 0
        assert extraction.skipped == 0 and extraction.documents == 6
        assert extraction.issues == ()
        attachment_docs = world.store.list_documents(attachment.material_id)
        assert [doc.locator for doc in attachment_docs] == [
            "slide:1",
            "slide:2",
            "slide:1",
            "slide:2",
        ]
        assert [doc.asset_id for doc in attachment_docs] == [
            attachment_assets[0].asset_id,
            attachment_assets[0].asset_id,
            attachment_assets[1].asset_id,
            attachment_assets[1].asset_id,
        ]
        assert [doc.extractor for doc in attachment_docs] == [
            PPTX_EXTRACTOR,
            PPTX_EXTRACTOR,
            PPT_EXTRACTOR,
            PPT_EXTRACTOR,
        ]
        assert attachment_docs[0].text == "合成讲义第一页\n合成讲义第二段"
        assert attachment_docs[1].text == "Synthetic Slide Two"
        assert attachment_docs[2].text == "第一页合成文本\n第一页第二行"
        assert attachment_docs[3].text == "第二页 GBK 文本"
        card_docs = world.store.list_documents(cards.material_id)
        assert [doc.locator for doc in card_docs] == ["page:1", "page:2"]
        assert [doc.extractor for doc in card_docs] == [CARDS_EXTRACTOR, CARDS_EXTRACTOR]
        cover_ids = {
            asset.page_number: asset.asset_id
            for asset in cards_assets
            if asset.kind is LibraryAssetKind.PAGE_COVER
        }
        assert [doc.asset_id for doc in card_docs] == [cover_ids[1], cover_ids[2]]
        assert card_docs[0].text == "合成示例标题\n这是用于契约测试的合成段落。"
        assert card_docs[1].text == "含内嵌媒体的合成页"
        for doc in (*attachment_docs, *card_docs):
            assert doc.classroom_id == cid
            assert doc.text_sha == hashlib.sha256(doc.text.encode("utf-8")).hexdigest()

        skipped = service.extract()
        assert skipped.skipped == 2 and skipped.documents == 6
        assert [doc.document_id for doc in world.store.list_documents(cards.material_id)] == [
            doc.document_id for doc in card_docs
        ]

        # Change only volatile signed media URLs/whitespace in the raw JSON.
        # Normalized content is identical: all ready assets and extracted text
        # must be reused, while internal raw_sha still tracks exact new bytes.
        changed = _cards_payload()
        _mutate_signed_media(changed)
        world.gateway.cards_payload = changed
        world.gateway.cards_raw = _cards_raw(changed, compact=False)
        second = service.sync()
        assert second.downloaded_assets == 0
        assert second.reused_assets == 6
        assert (second.assets_ready, second.assets_failed, second.assets_deferred) == (
            6,
            0,
            1,
        )
        assert second.downloaded_bytes == 0 and second.issues == ()
        cards_after = _material_by_node(world, cid, "91100003")
        assert cards_after.raw_sha == hashlib.sha256(world.gateway.cards_raw).hexdigest()
        assert cards_after.raw_sha != cards.raw_sha
        assert cards_after.metadata["content_sha"] == cards.metadata["content_sha"]
        assert cards_after.extraction_status is LibraryExtractionStatus.EXTRACTED
        assert cards_after.extraction_version is not None
        assert [doc.document_id for doc in world.store.list_documents(cards.material_id)] == [
            doc.document_id for doc in card_docs
        ]
        after_second = service.extract()
        assert after_second.skipped == 2 and after_second.documents == 6

        # Offline literal search, with OR-less ASCII case-insensitivity and
        # stable course-relative ordering.
        search = service.search("合成", limit=3)
        assert search.classroom_id == cid and search.query == "合成"
        assert search.matched_documents == 4
        assert len(search.hits) == 3
        assert all("合成" in hit.snippet for hit in search.hits)
        assert search.hits[0].material_id == attachment.material_id
        assert search.hits[0].kind is LibraryMaterialKind.ATTACHMENT
        assert search.hits[0].locator == "slide:1"
        assert search.hits[0].text_sha == attachment_docs[0].text_sha
        casing = service.search("synthetic slide", limit=10)
        assert casing.matched_documents == 1 and len(casing.hits) == 1
        hit = casing.hits[0]
        assert hit.material_id == attachment.material_id
        assert hit.locator == "slide:2" and hit.page_number == 2
        assert "Synthetic Slide Two" in hit.snippet
        none = service.search("完全不存在的检索词")
        assert none.matched_documents == 0 and none.hits == ()
        with pytest.raises(ConfigError, match="不能为空"):
            service.search("   ")
        with pytest.raises(ConfigError, match="1 到 100"):
            service.search("合成", limit=0)
        with pytest.raises(ConfigError, match="1 到 100"):
            service.search("合成", limit=101)

        # Export only into a fresh directory, with offline auto-extract.
        destination = tmp_path / "offline-export"
        exported = service.export(destination)
        assert Path(exported.destination) == destination.resolve()
        assert exported.manifest_path == str(destination.resolve() / "manifest.json")
        assert exported.materials == 2
        assert exported.assets_copied == 6
        assert exported.documents == 6
        assert exported.bytes_copied == expected_downloaded
        assert exported.extraction is not None
        assert exported.extraction.skipped == 2
        assert (
            exported.practice_exercises,
            exported.practice_problems,
            exported.practice_official_keys,
        ) == (1, 5, 3)

        manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema_version"] == 1
        assert manifest["course"]["classroom_id"] == cid
        assert [chapter["title"] for chapter in manifest["chapters"]] == [
            "合成第一章",
            "合成空章",
        ]
        assert len(manifest["nodes"]) == 5
        assert manifest["practice"] == {
            "extractor_version": "library-exercises-v1",
            "json_path": "practice/review.json",
            "markdown_path": "practice/review.md",
            "exercises": 1,
            "problems": 5,
            "official_keys": 3,
            "revealed_keys": 1,
        }
        assert [mat["kind"] for mat in manifest["materials"]] == [
            "attachment",
            "online_cards",
        ]
        manifest_assets = 0
        manifest_documents = 0
        original_bytes: dict[str, bytes] = {}
        for material_entry in manifest["materials"]:
            assert (destination / material_entry["text_path"]).is_file()
            text = (destination / material_entry["text_path"]).read_text(encoding="utf-8")
            assert "不可信" in text
            text_path = destination / material_entry["text_path"]
            for target in re.findall(r"\]\(([^)]+)\)", text):
                assert (text_path.parent / target).resolve().is_file()
            assert material_entry["raw_sha256"] in {
                attachment.raw_sha,
                cards_after.raw_sha,
            }
            for document in material_entry["documents"]:
                assert (destination / document["text_path"]).is_file()
                manifest_documents += 1
            for asset_entry in material_entry["assets"]:
                manifest_assets += 1
                exported_path = asset_entry["export_path"]
                if asset_entry["status"] == "deferred":
                    assert asset_entry["kind"] == "media"
                    assert exported_path is None
                    assert asset_entry["error_code"] == "media_deferred_m4"
                    continue
                assert asset_entry["status"] == "ready"
                file_path = destination / exported_path
                data = file_path.read_bytes()
                assert hashlib.sha256(data).hexdigest() == asset_entry["sha256"]
                if asset_entry["kind"] == "attachment_file":
                    original_bytes[asset_entry["label"]] = data
            if material_entry["kind"] == "online_cards":
                slides_path = destination / material_entry["slides_path"]
                slides = json.loads(slides_path.read_text(encoding="utf-8"))
                assert len(slides["pages"]) == 2
                assert slides["media"][0]["status"] == "deferred"
                assert "note" in slides["media"][0]
                for page in slides["pages"]:
                    assert (
                        page["cover_path"] and (slides_path.parent / page["cover_path"]).is_file()
                    )
                for image in slides["images"]:
                    assert image["path"] and (slides_path.parent / image["path"]).is_file()
        assert manifest_assets == 7 and manifest_documents == 6
        assert original_bytes == {
            "合成讲义.pptx": PPTX_DATA,
            "旧版合成.ppt": PPT_DATA,
        }
        forbidden = re.compile(
            r"https?://|auth_key|playurl|REDACTED|ROTATED|example\.invalid",
            re.IGNORECASE,
        )
        exported_public_texts = [
            path
            for path in destination.rglob("*")
            if path.is_file() and path.suffix.lower() in {".json", ".md"}
        ]
        assert len(exported_public_texts) == 7
        for path in exported_public_texts:
            assert forbidden.search(path.read_text(encoding="utf-8")) is None, path.name
        practice_json = json.loads(
            (destination / "practice/review.json").read_text(encoding="utf-8")
        )
        exported_exercises = practice_json["exercises"]
        assert len(exported_exercises) == 1
        exported_problems = exported_exercises[0]["problems"]
        assert len(exported_problems) == 5
        assert exported_problems[2]["answer_status"] == "available_revealed_exhausted"
        assert exported_problems[2]["official_key"]["blanks"] == [
            {
                "number": 1,
                "accepted": ["SYNTHETIC_OFFICIAL_ONE", "ACCEPTED_ALT_ONE"],
            },
            {"number": 2, "accepted": ["SYNTHETIC_OFFICIAL_TWO"]},
        ]
        assert "SYNTHETIC_WRONG_ATTEMPT" not in json.dumps(exported_problems[2]["official_key"])
        assert (
            exported_problems[2]["attempt_history"]["blank_answers"][0]["answer"]
            == "SYNTHETIC_WRONG_ATTEMPT"
        )
        assert exported_problems[2]["attempt_history"]["blank_answers"][0]["is_right"] is False
        assert exported_problems[3]["official_key"] is None
        assert exported_problems[3]["answer_status"] == "missing_wrong_remaining"
        assert exported_problems[4]["answer_status"] == "unsupported_subjective"
        assert exported_problems[4]["official_key"] is None
        assert exported_problems[4]["attempt_history"]["subjective_answer"] == (
            "SYNTHETIC_SUBJECTIVE_ATTEMPT"
        )
        assert "[动态字体]" in exported_problems[0]["prompt"]
        review_md = (destination / "practice/review.md").read_text(encoding="utf-8")
        assert "官方答案" in review_md and "个人历史（非答案键）" in review_md
        assert "SYNTHETIC_WRONG_ATTEMPT" in review_md
        assert "ACCEPTED_ALT_ONE" in review_md

        marker = destination / "marker.txt"
        marker.write_text("do not replace", encoding="utf-8")
        with pytest.raises(ConfigError, match="已存在"):
            service.export(destination)
        assert marker.read_text(encoding="utf-8") == "do not replace"
        assert manifest["notices"] and "不可信" in manifest["notices"][0]
    finally:
        world.store.close()


def test_online_course_resolution_is_exact_or_unique_and_reports_ambiguity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        service = world.service()
        world.gateway.courses = [COURSE_A, COURSE_B]
        assert service.resolve_course_online(None) == COURSE_A
        assert service.resolve_course_online(COURSE_B.classroom_id) == COURSE_B
        assert service.resolve_course_online("另一门课") == COURSE_B
        assert service.resolve_course_online("测试课程-01班") == COURSE_A
        duplicate = CourseSummary(
            classroom_id="900099",
            classroom_name="重复名称班",
            course_name="测试课程",
            university_id="100",
            sku_id="200099",
            teacher_name="测试教师",
        )
        world.gateway.courses.append(duplicate)
        with pytest.raises(ConfigError) as ambiguous:
            service.resolve_course_online("测试课程")
        assert "900001" in str(ambiguous.value)
        assert "900099" in str(ambiguous.value)
        assert service.resolve_course_online("900099") == duplicate
        with pytest.raises(ConfigError, match="没有匹配"):
            service.resolve_course_online("不存在课程名")
        with pytest.raises(ConfigError, match="不能为空"):
            service.resolve_course_online("  ")
    finally:
        world.store.close()


def test_budget_deferral_then_resync_resumes_without_redownloading_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        cid = COURSE_A.classroom_id
        limited = world.service(
            max_sync_bytes=len(PPTX_DATA),
            max_resources=10,
            max_file_bytes=10 * 1024 * 1024,
        )
        first = limited.sync()
        assert first.downloaded_assets == 1
        assert first.downloaded_bytes == len(PPTX_DATA)
        assert (first.assets_ready, first.assets_failed, first.assets_pending) == (
            1,
            0,
            0,
        )
        assert first.assets_deferred == 6
        assert len(world.downloader.calls) == 1
        budget_issues = [issue for issue in first.issues if issue.code == "bytes_budget_exhausted"]
        assert len(budget_issues) == 5
        assert all(issue.asset_id for issue in budget_issues)
        attachment = _material_by_node(world, cid, "91100001")
        assets = world.store.list_assets(attachment.material_id)
        assert [asset.status for asset in assets] == [
            LibraryAssetStatus.READY,
            LibraryAssetStatus.DEFERRED,
        ]
        assert assets[1].error_code == "bytes_budget_exhausted"

        resumed = world.service(
            max_sync_bytes=10 * 1024 * 1024,
            max_resources=20,
            max_file_bytes=10 * 1024 * 1024,
        ).sync()
        assert resumed.downloaded_assets == 5
        assert resumed.reused_assets == 1
        assert resumed.assets_ready == 6
        assert resumed.assets_failed == 0 and resumed.assets_deferred == 1
        assert resumed.downloaded_bytes == sum(
            len(data) for url, (data, _media) in world.downloader.payloads.items()
        ) - len(PPTX_DATA)
        assert resumed.issues == ()
        assert len(world.downloader.calls) == 6
    finally:
        world.store.close()


def test_failed_asset_is_isolated_and_retry_invalidates_stale_extraction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        cid = COURSE_A.classroom_id
        world.downloader.failures[ATTACHMENT_URL_2] = "http_503"
        service = world.service()
        partial_sync = service.sync()
        assert partial_sync.downloaded_assets == 5
        assert partial_sync.assets_ready == 5
        assert partial_sync.assets_failed == 1
        assert partial_sync.assets_deferred == 1
        attachment = _material_by_node(world, cid, "91100001")
        failed_id = f"{attachment.material_id}:file:2"
        assert any(
            issue.asset_id == failed_id and issue.code == "http_503"
            for issue in partial_sync.issues
        )
        failed_asset = next(
            asset
            for asset in world.store.list_assets(attachment.material_id)
            if asset.asset_id == failed_id
        )
        assert failed_asset.status is LibraryAssetStatus.FAILED
        assert failed_asset.error_code == "http_503" and failed_asset.blob_sha is None

        partial_extract = service.extract()
        assert (partial_extract.extracted, partial_extract.partial) == (1, 1)
        assert partial_extract.failed == 0
        assert partial_extract.documents == 4
        assert [issue.code for issue in partial_extract.issues] == ["some_attachments_not_ready"]
        attachment_after = _material_by_node(world, cid, "91100001")
        cards_after = _material_by_node(world, cid, "91100003")
        assert attachment_after.extraction_status is LibraryExtractionStatus.PARTIAL
        assert attachment_after.extraction_error == "some_attachments_not_ready"
        assert cards_after.extraction_status is LibraryExtractionStatus.EXTRACTED
        assert len(world.store.list_documents(attachment.material_id)) == 2
        assert len(world.store.list_documents(cards_after.material_id)) == 2
        assert "合成讲义第一页" in service.search("合成讲义", limit=5).hits[0].snippet

        # Retry succeeds for the previously failed file while reusing the five
        # ready assets. New inputs invalidate the attachment's partial text.
        world.downloader.failures.clear()
        retried = world.service().sync()
        assert retried.downloaded_assets == 1
        assert retried.reused_assets == 5
        assert retried.assets_ready == 6
        assert retried.assets_failed == 0 and retried.assets_deferred == 1
        assert retried.issues == ()
        attachment_retried = _material_by_node(world, cid, "91100001")
        assert attachment_retried.extraction_status is LibraryExtractionStatus.NOT_RUN
        assert world.store.list_documents(attachment_retried.material_id) == []
        # Cards did not receive new assets, so their extraction remains valid.
        assert world.store.list_documents(cards_after.material_id)
        assert len(world.store.list_documents(cards_after.material_id)) == 2

        reextracted = world.service().extract()
        assert reextracted.extracted == 2
        assert reextracted.partial == 0 and reextracted.failed == 0
        assert reextracted.skipped == 1
        assert reextracted.documents == 6
        assert reextracted.issues == ()
        attachment_final = _material_by_node(world, cid, "91100001")
        assert attachment_final.extraction_status is LibraryExtractionStatus.EXTRACTED
        assert attachment_final.extraction_error is None
        assert len(world.store.list_documents(attachment_final.material_id)) == 4
        docs = world.store.list_documents(attachment_final.material_id)
        assert any(doc.text == "第二页 GBK 文本" for doc in docs)
        assert any("第一页合成文本" in doc.text for doc in docs)
    finally:
        world.store.close()


def test_practice_and_review_queries_keep_official_keys_separate_from_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        service = world.service()
        service.sync()
        practice = service.practice()
        assert practice.classroom_id == COURSE_A.classroom_id
        assert len(practice.exercises) == 1
        assert practice.exercises[0].title == "合成练习节点"
        assert practice.exercises[0].official_key_count == 3

        all_review = service.review()
        assert all_review.matched_problems == 5
        assert all_review.exercises_considered == 1
        assert (
            all_review.keys_available,
            all_review.revealed_keys,
            all_review.missing_keys,
            all_review.subjective_or_unknown,
        ) == (3, 1, 1, 1)
        assert len(all_review.items) == 5
        judge, single, fill, missing_fill, subjective = all_review.items
        assert judge.problem_type is LibraryProblemType.JUDGEMENT
        assert judge.answer_status is LibraryAnswerKeyStatus.AVAILABLE_CORRECT
        assert judge.official_key is not None and judge.official_key.values == ("true",)
        assert judge.attempt_history.selected_answers == ("true",)
        assert single.official_key is not None and single.official_key.values == ("B",)
        assert fill.answer_status is LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED
        assert fill.official_key is not None
        assert fill.official_key.blanks[0].accepted == (
            "SYNTHETIC_OFFICIAL_ONE",
            "ACCEPTED_ALT_ONE",
        )
        assert "SYNTHETIC_WRONG_ATTEMPT" not in fill.official_key.model_dump_json()
        assert fill.attempt_history.blank_answers[0].answer == "SYNTHETIC_WRONG_ATTEMPT"
        assert missing_fill.official_key is None
        assert missing_fill.answer_status is LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING
        assert subjective.problem_type is LibraryProblemType.SUBJECTIVE
        assert subjective.answer_status is LibraryAnswerKeyStatus.UNSUPPORTED_SUBJECTIVE
        assert subjective.attempt_history.subjective_answer == ("SYNTHETIC_SUBJECTIVE_ATTEMPT")
        assert "SHOULD_NOT_BE_COPIED" not in all_review.model_dump_json()
        assert "secret-signed-image" not in all_review.model_dump_json()
        assert "CIPHER_SECRET" not in all_review.model_dump_json()

        limited = service.review(limit=2)
        assert limited.matched_problems == 5 and len(limited.items) == 2
        assert limited.keys_available == 3 and limited.revealed_keys == 1
        fills = service.review(problem_type="fill_blank")
        assert fills.matched_problems == 2
        assert (fills.keys_available, fills.revealed_keys, fills.missing_keys) == (1, 1, 1)
        with_key = service.review(only_with_key=True)
        assert with_key.matched_problems == 3
        assert with_key.keys_available == 3 and with_key.missing_keys == 0
        assert with_key.subjective_or_unknown == 0
        assert all(item.official_key is not None for item in with_key.items)
        all_alias = service.review(problem_type="all")
        assert all_alias.problem_type is None and all_alias.matched_problems == 5

        answer_hit = service.review(keyword="accepted_alt_one")
        assert answer_hit.matched_problems == 1
        assert answer_hit.items[0].problem_id == "97000103"
        prompt_hit = service.review(keyword="合成判断")
        assert prompt_hit.matched_problems == 1
        assert prompt_hit.items[0].problem_id == "97000101"
        # Personal attempt history is deliberately excluded from keyword lookup.
        assert service.review(keyword="SYNTHETIC_WRONG_ATTEMPT").matched_problems == 0
        assert service.review(keyword="CIPHER_SECRET").matched_problems == 0
        assert service.review(keyword="[动态字体]").matched_problems == 1

        key = f"{COURSE_A.classroom_id}:91100004"
        for selector in (key, "91100004", "95000001"):
            selected = service.review(exercise=selector)
            assert selected.matched_problems == 5
            assert selected.exercise_filter == selector
        with pytest.raises(ConfigError, match="没有练习"):
            service.review(exercise="missing")
        with pytest.raises(ConfigError, match="不能为空"):
            service.review(exercise="  ")
        with pytest.raises(ConfigError, match="不能为空"):
            service.review(keyword=" ")
        with pytest.raises(ConfigError, match="未知题型"):
            service.review(problem_type="multiple_choice")
        with pytest.raises(ConfigError, match="1 到 500"):
            service.review(limit=0)

        # Re-sync with a changed official payload: new evidence is added while
        # the old immutable evidence row remains and current review follows new.
        changed = copy.deepcopy(exercise_problems())
        changed_user = changed[0]["user"]
        assert isinstance(changed_user, dict)
        changed_user["answer"] = ["false"]
        changed_user["my_answer"] = ["true"]
        world.gateway.exercise_raw = exercise_raw(changed)
        resynced = service.sync()
        assert resynced.practice_exercises == 1
        assert resynced.practice_official_keys == 3
        assert len(world.store.list_answer_evidence(key)) == 4
        refreshed = service.review(exercise="91100004", problem_type="judgement")
        assert refreshed.items[0].official_key is not None
        assert refreshed.items[0].official_key.values == ("false",)
        assert refreshed.items[0].attempt_history.selected_answers == ("true",)
    finally:
        world.store.close()


def test_exercise_failures_are_isolated_archived_raw_and_recoverable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_world(tmp_path, monkeypatch)
    try:
        service = world.service()
        world.gateway.exercise_failure = "synthetic_exercise_unavailable"
        first = service.sync()
        assert first.materials == 2 and first.assets_ready == 6
        assert first.practice_exercises == 0 and first.practice_failed == 1
        assert [issue.code for issue in first.issues] == ["exercise_fetch_failed"]
        assert all(issue.node_id == "91100004" for issue in first.issues)
        assert world.store.list_exercises(COURSE_A.classroom_id) == []

        world.gateway.exercise_failure = None
        world.gateway.exercise_raw = b"not-json"
        second = service.sync()
        assert second.assets_ready == 6 and second.downloaded_assets == 0
        assert second.practice_exercises == 0 and second.practice_failed == 1
        assert [issue.code for issue in second.issues] == ["exercise_payload_invalid"]
        invalid_sha = hashlib.sha256(b"not-json").hexdigest()
        assert world.blobs.get(invalid_sha) == b"not-json"

        world.gateway.exercise_raw = exercise_raw()
        recovered = service.sync()
        assert recovered.practice_exercises == 1
        assert recovered.practice_failed == 0 and recovered.issues == ()
        original = world.store.list_exercises(COURSE_A.classroom_id)[0]
        assert original.raw_sha == hashlib.sha256(exercise_raw()).hexdigest()

        # A later transient failure does not destroy the previously archived
        # review view; it is reported without replacing immutable evidence.
        world.gateway.exercise_failure = "synthetic_temporary_failure"
        degraded = service.sync()
        assert degraded.practice_exercises == 1 and degraded.practice_failed == 1
        assert [issue.code for issue in degraded.issues] == ["exercise_fetch_failed"]
        assert world.store.list_exercises(COURSE_A.classroom_id) == [original]
        assert len(world.store.list_answer_evidence(original.exercise_key)) == 3

        world.gateway.exercise_failure = None
        original_leaf = world.gateway.leaf_fetches["91100004"]
        world.gateway.leaf_fetches["91100004"] = LeafFetch(
            raw=original_leaf.raw,
            leaf=original_leaf.leaf.model_copy(update={"exercise_id": None, "sku_id": None}),
        )
        before_calls = len(world.gateway.exercise_calls)
        missing = service.sync()
        assert missing.practice_exercises == 1 and missing.practice_failed == 1
        assert [issue.code for issue in missing.issues] == ["missing_exercise_id"]
        assert len(world.gateway.exercise_calls) == before_calls

        world.gateway.leaf_fetches["91100004"] = LeafFetch(
            raw=original_leaf.raw,
            leaf=original_leaf.leaf.model_copy(update={"sku_id": None}),
        )
        missing_sku = service.sync()
        assert missing_sku.practice_failed == 1
        assert [issue.code for issue in missing_sku.issues] == ["missing_exercise_sku"]
        assert len(world.gateway.exercise_calls) == before_calls
    finally:
        world.store.close()
