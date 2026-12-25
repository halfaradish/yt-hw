from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from tests.factories import T0
from tests.fakes import COURSE_A
from tests.library_exercise_samples import exercise_problems, exercise_raw

from yt_hw.adapters.library_extract import OfflineLibraryExtractor
from yt_hw.adapters.storage import SqliteLibraryStore, SqliteStateStore
from yt_hw.adapters.storage.sqlite import migrations
from yt_hw.application.ports.library import ExerciseExtraction
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryAsset,
    LibraryAssetKind,
    LibraryAssetStatus,
    LibraryChapter,
    LibraryDocument,
    LibraryExerciseAsset,
    LibraryExerciseSnapshot,
    LibraryExtractionStatus,
    LibraryMaterial,
    LibraryMaterialKind,
    LibraryNode,
    LibraryNodeKind,
    LibraryProblemType,
    LibraryRecallAttempt,
    LibrarySnapshotProblem,
    LibrarySyncRecord,
)


def _nodes() -> tuple[LibraryNode, ...]:
    return (
        LibraryNode(
            node_id="93000002",
            parent_id="93000001",
            chapter_id="92000001",
            chapter_title="合成章一",
            chapter_position=1,
            position=2,
            position_path=(1, 2),
            depth=2,
            title="合成叶子",
            leaf_type=3,
            kind=LibraryNodeKind.ATTACHMENT,
            source={"id": 93000002, "leaf_type": 3, "raw_marker": "保留"},
        ),
        LibraryNode(
            node_id="93000001",
            chapter_id="92000001",
            chapter_title="合成章一",
            chapter_position=1,
            position=1,
            position_path=(1,),
            depth=1,
            title="合成分组",
            kind=LibraryNodeKind.GROUP,
            source={"id": 93000001, "leaf_list": ["raw"]},
        ),
        LibraryNode(
            node_id="93000003",
            chapter_id="92000002",
            chapter_title="合成章二",
            chapter_position=2,
            position=1,
            position_path=(1,),
            depth=1,
            title="未知活动",
            leaf_type=99,
            kind=LibraryNodeKind.UNKNOWN,
            source={"id": 93000003, "leaf_type": 99},
        ),
    )


def test_schema_v1_upgrades_to_current_without_touching_existing_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    conn = sqlite3.connect(db_path)
    try:
        for statement in migrations._SCHEMA_V1:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO settings (setting_key, value_json, updated_at) VALUES (?, ?, ?)",
            ("legacy_probe", '{"kept": true}', "2026-01-01T00:00:00+00:00"),
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()

    with SqliteStateStore(db_path) as state:
        assert state.get_setting("legacy_probe") == {"kept": True}
    with sqlite3.connect(db_path) as verify:
        assert verify.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION
        assert verify.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 1
        tables = {
            row[0] for row in verify.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert {
        "library_courses",
        "library_chapters",
        "library_nodes",
        "library_materials",
        "library_assets",
        "library_documents",
        "library_syncs",
        "library_exercises",
        "library_exercise_problems",
        "library_answer_evidence",
    } <= tables


def test_schema_v2_upgrades_to_v3_preserving_course_and_settings(tmp_path: Path) -> None:
    db_path = tmp_path / "state-v2.db"
    conn = sqlite3.connect(db_path)
    try:
        for statement in (*migrations._SCHEMA_V1, *migrations._SCHEMA_V2):
            conn.execute(statement)
        conn.execute(
            "INSERT INTO settings (setting_key, value_json, updated_at) VALUES (?, ?, ?)",
            ("v2_probe", '{"kept": "yes"}', "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO library_courses (classroom_id, course_json, updated_at) VALUES (?, ?, ?)",
            (
                COURSE_A.classroom_id,
                json.dumps(COURSE_A.model_dump(mode="json"), ensure_ascii=False),
                T0.isoformat(),
            ),
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()

    with SqliteLibraryStore(db_path) as store:
        assert store.get_course(COURSE_A.classroom_id) == COURSE_A
        assert store.list_exercises(COURSE_A.classroom_id) == []
        assert store.get_setting("v2_probe") == {"kept": "yes"}
    with sqlite3.connect(db_path) as verify:
        assert verify.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION
        assert verify.execute("SELECT COUNT(*) FROM library_courses").fetchone()[0] == 1
        assert verify.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 1
        assert (
            verify.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='library_answer_evidence'"
            ).fetchone()
            is not None
        )


def test_tree_replacement_preserves_raw_sources_and_hides_retired_nodes(tmp_path: Path) -> None:
    with SqliteLibraryStore(tmp_path / "state.db") as store:
        store.save_course(COURSE_A, T0)
        assert store.get_course(COURSE_A.classroom_id) == COURSE_A
        assert store.get_setting("selected_course") is None

        chapters = (
            LibraryChapter(chapter_id="92000001", title="合成章一", position=1),
            LibraryChapter(chapter_id="92000002", title="合成章二", position=2),
        )
        store.replace_tree(COURSE_A.classroom_id, chapters, _nodes(), T0)
        assert store.get_chapters(COURSE_A.classroom_id) == list(chapters)
        nodes = store.list_nodes(COURSE_A.classroom_id)
        assert [node.node_id for node in nodes] == [
            "93000001",
            "93000002",
            "93000003",
        ]
        leaf = next(node for node in nodes if node.node_id == "93000002")
        assert leaf.source == {"id": 93000002, "leaf_type": 3, "raw_marker": "保留"}
        assert leaf.parent_id == "93000001" and leaf.depth == 2
        assert leaf.position_path == (1, 2)
        assert store.get_last_synced_at(COURSE_A.classroom_id) == T0

        stamp = T0 + timedelta(days=1)
        store.update_node_leaf(
            COURSE_A.classroom_id,
            "93000002",
            leaf_raw_sha="a" * 64,
            leaf_info_error=None,
            now=stamp,
        )
        updated = next(
            node for node in store.list_nodes(COURSE_A.classroom_id) if node.node_id == "93000002"
        )
        assert updated.leaf_raw_sha == "a" * 64
        assert store.get_last_synced_at(COURSE_A.classroom_id) == stamp
        with pytest.raises(StorageError, match="no current node"):
            store.update_node_leaf(
                COURSE_A.classroom_id,
                "missing",
                leaf_raw_sha=None,
                leaf_info_error="x",
                now=stamp,
            )

        # A later sync drops the unknown node and one chapter; historic rows stay
        # but normalized reads expose only current records.
        material = LibraryMaterial(
            material_id=f"{COURSE_A.classroom_id}:93000003",
            classroom_id=COURSE_A.classroom_id,
            node_id="93000003",
            kind=LibraryMaterialKind.ATTACHMENT,
            title="旧资料",
            raw_sha="b" * 64,
            updated_at=stamp,
        )
        store.save_material_plan(material, [])
        assert len(store.list_materials(COURSE_A.classroom_id)) == 1
        store.replace_tree(
            COURSE_A.classroom_id,
            (LibraryChapter(chapter_id="92000001", title="合成章一（更新）", position=1),),
            tuple(node for node in _nodes() if node.node_id != "93000003"),
            stamp,
        )
        assert [node.node_id for node in store.list_nodes(COURSE_A.classroom_id)] == [
            "93000001",
            "93000002",
        ]
        assert store.list_materials(COURSE_A.classroom_id) == []
        assert store.get_chapters(COURSE_A.classroom_id)[0].title == "合成章一（更新）"


def _material(*, raw_sha: str = "a" * 64, content: str = "v1") -> LibraryMaterial:
    return LibraryMaterial(
        material_id=f"{COURSE_A.classroom_id}:93000002",
        classroom_id=COURSE_A.classroom_id,
        node_id="93000002",
        kind=LibraryMaterialKind.ATTACHMENT,
        title="合成资料",
        raw_sha=raw_sha,
        metadata={"content_sha": content},
        updated_at=T0,
    )


def _asset(asset_id: str = "asset-1", *, fingerprint: str = "f" * 64) -> LibraryAsset:
    return LibraryAsset(
        asset_id=asset_id,
        material_id=f"{COURSE_A.classroom_id}:93000002",
        classroom_id=COURSE_A.classroom_id,
        node_id="93000002",
        kind=LibraryAssetKind.ATTACHMENT_FILE,
        ordinal=int(asset_id[-1]),
        label="合成课件.pptx",
        declared_type="pptx",
        source_host="assets.example.invalid",
        source_fingerprint=fingerprint,
        expected_size=5,
        updated_at=T0,
    )


def _doc(identifier: str = "doc-1", text: str = "合成文本") -> LibraryDocument:
    return LibraryDocument(
        document_id=identifier,
        material_id=f"{COURSE_A.classroom_id}:93000002",
        classroom_id=COURSE_A.classroom_id,
        asset_id="asset-1",
        ordinal=1,
        locator="slide:1",
        title="合成资料",
        page_number=1,
        text=text,
        text_sha=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        extractor="test-extractor",
        created_at=T0,
    )


def test_material_plan_preserves_ready_assets_and_invalidates_stale_documents(
    tmp_path: Path,
) -> None:
    cid = COURSE_A.classroom_id
    with SqliteLibraryStore(tmp_path / "state.db") as store:
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            tuple(node for node in _nodes() if node.node_id != "93000003"),
            T0,
        )
        first = _asset("asset-1")
        second = _asset("asset-2")
        store.save_material_plan(_material(), [first, second])
        assert [asset.status for asset in store.list_assets(first.material_id)] == [
            LibraryAssetStatus.PENDING,
            LibraryAssetStatus.PENDING,
        ]

        ready = first.model_copy(
            update={
                "status": LibraryAssetStatus.READY,
                "blob_sha": "c" * 64,
                "media_type": "application/vnd.openxmlformats-presentation",
                "size_bytes": 5,
                "updated_at": T0,
            }
        )
        store.update_asset(ready)
        store.replace_documents(
            first.material_id,
            [_doc()],
            status=LibraryExtractionStatus.EXTRACTED,
            error=None,
            version="test-v1",
            now=T0,
        )
        assert store.list_documents(first.material_id) == [_doc()]

        # Exact raw bytes changed (e.g. signed token timestamps), but normalized
        # content is unchanged: reuse the ready asset, extracted status and docs.
        plan_two = _material(raw_sha="b" * 64, content="v1")
        response = first.model_copy(update={"status": LibraryAssetStatus.PENDING})
        other = _asset("asset-2")
        store.save_material_plan(plan_two, [response, other])
        material = store.list_materials(cid)[0]
        assert material.raw_sha == "b" * 64
        assert material.extraction_status is LibraryExtractionStatus.EXTRACTED
        assert material.extraction_version == "test-v1"
        assets = store.list_assets(material.material_id)
        assert [asset.asset_id for asset in assets] == ["asset-1", "asset-2"]
        assert assets[0].status is LibraryAssetStatus.READY
        assert assets[0].blob_sha == "c" * 64
        assert assets[0].media_type == ready.media_type
        assert assets[1].status is LibraryAssetStatus.PENDING
        assert store.list_documents(material.material_id) == [_doc()]

        # A changed source fingerprint resets only that asset to pending.
        response_replaced = first.model_copy(
            update={"status": LibraryAssetStatus.PENDING, "source_fingerprint": "e" * 64}
        )
        store.save_material_plan(
            _material(raw_sha="b" * 64, content="v1"),
            [response_replaced],
        )
        assets = store.list_assets(first.material_id)
        assert len(assets) == 1
        assert assets[0].status is LibraryAssetStatus.PENDING
        assert assets[0].blob_sha is None and assets[0].error_code is None
        assert store.list_documents(first.material_id) == [_doc()]

        # Restore readiness then change normalized content. Old extraction and
        # searchable documents must be invalidated immediately, while an
        # unchanged source can still reuse its immutable local blob.
        store.update_asset(
            response_replaced.model_copy(
                update={
                    "status": LibraryAssetStatus.READY,
                    "blob_sha": "c" * 64,
                    "size_bytes": 5,
                }
            )
        )
        plan_changed = _material(raw_sha="d" * 64, content="v2")
        store.save_material_plan(plan_changed, [response_replaced])
        material = store.list_materials(cid)[0]
        assert material.metadata["content_sha"] == "v2"
        assert material.extraction_status is LibraryExtractionStatus.NOT_RUN
        assert material.extraction_version is None
        assert store.list_documents(first.material_id) == []
        assert store.list_course_documents(cid) == []
        assert store.list_assets(first.material_id)[0].status is LibraryAssetStatus.READY

        # A second extraction replaces documents transactionally.
        store.replace_documents(
            first.material_id,
            [_doc("doc-2", "第二版")],
            status=LibraryExtractionStatus.EXTRACTED,
            error=None,
            version="test-v2",
            now=T0,
        )
        store.replace_documents(
            first.material_id,
            [_doc("doc-3", "第三版")],
            status=LibraryExtractionStatus.PARTIAL,
            error="partial_probe",
            version="test-v3",
            now=T0,
        )
        material = store.list_materials(cid)[0]
        assert material.extraction_status is LibraryExtractionStatus.PARTIAL
        assert material.extraction_error == "partial_probe"
        assert material.extraction_version == "test-v3"
        docs = store.list_course_documents(cid)
        assert [doc.document_id for doc in docs] == ["doc-3"]
        assert docs[0].text == "第三版"
        with pytest.raises(StorageError, match="unknown material"):
            store.replace_documents(
                "missing",
                [],
                status=LibraryExtractionStatus.FAILED,
                error="x",
                version="v",
                now=T0,
            )


def test_course_documents_hide_retired_nodes_and_sync_records_persist(tmp_path: Path) -> None:
    cid = COURSE_A.classroom_id
    db_path = tmp_path / "state.db"
    with SqliteLibraryStore(db_path) as store:
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            tuple(node for node in _nodes() if node.node_id != "93000003"),
            T0,
        )
        store.save_material_plan(_material(), [_asset("asset-1")])
        store.replace_documents(
            _material().material_id,
            [_doc()],
            status=LibraryExtractionStatus.EXTRACTED,
            error=None,
            version="v1",
            now=T0,
        )
        assert len(store.list_course_documents(cid)) == 1
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            tuple(node for node in _nodes() if node.node_id != "93000002"),
            T0,
        )
        assert store.list_course_documents(cid) == []

        record = LibrarySyncRecord(
            sync_id="run-1",
            classroom_id=cid,
            started_at=T0,
            finished_at=T0,
            status="partial",
            chapter_raw_sha="d" * 64,
            metrics={"materials": 2},
            error="synthetic_resource_failure",
        )
        store.save_sync(record)
    with sqlite3.connect(db_path) as verify:
        row = verify.execute(
            "SELECT status, chapter_raw_sha, error FROM library_syncs WHERE sync_id = 'run-1'"
        ).fetchone()
        assert tuple(row) == ("partial", "d" * 64, "synthetic_resource_failure")
        # Raw old node rows remain for schema history, explicitly non-current.
        current = verify.execute(
            "SELECT COUNT(*) FROM library_nodes WHERE classroom_id = ? AND is_current = 1",
            (cid,),
        ).fetchone()[0]
        total = verify.execute(
            "SELECT COUNT(*) FROM library_nodes WHERE classroom_id = ?", (cid,)
        ).fetchone()[0]
        assert (current, total) == (2, 3)


def _exercise_extraction(
    *,
    raw: bytes | None = None,
    raw_sha: str = "a" * 64,
    observed_at: datetime = T0,
) -> ExerciseExtraction:
    return OfflineLibraryExtractor().parse_exercise(
        raw if raw is not None else exercise_raw(),
        classroom_id=COURSE_A.classroom_id,
        node_id="93000004",
        exercise_id="95000001",
        sku_id="200002",
        title="合成传统练习",
        raw_sha=raw_sha,
        observed_at=observed_at,
    )


def test_exercise_review_tables_are_separate_and_evidence_append_only(tmp_path: Path) -> None:
    cid = COURSE_A.classroom_id
    db_path = tmp_path / "state.db"
    node = LibraryNode(
        node_id="93000004",
        chapter_id="92000001",
        chapter_title="合成章一",
        chapter_position=1,
        position=1,
        position_path=(1,),
        depth=1,
        title="合成传统练习",
        leaf_type=6,
        kind=LibraryNodeKind.EXERCISE,
        source={"id": 93000004, "leaf_type": 6},
    )
    with SqliteLibraryStore(db_path) as store:
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            (node,),
            T0,
        )
        parsed = _exercise_extraction()
        store.replace_exercise(
            parsed.exercise,
            list(parsed.problems),
            list(parsed.evidence),
        )
        exercises = store.list_exercises(cid)
        assert exercises == [parsed.exercise]
        problems = store.list_exercise_problems(parsed.exercise.exercise_key)
        assert problems == list(parsed.problems)
        assert problems[2].official_key is not None
        assert problems[2].attempt_history.blank_answers[0].answer == ("SYNTHETIC_WRONG_ATTEMPT")
        evidence = store.list_answer_evidence(parsed.exercise.exercise_key)
        assert len(evidence) == 3
        assert {item.answer_status for item in evidence} == {
            LibraryAnswerKeyStatus.AVAILABLE_CORRECT,
            LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED,
        }
        # Separate storage: no M3 records were written to homework tables.
        with sqlite3.connect(db_path) as verify:
            for old_table in ("exercises", "problems", "proposals", "attempts"):
                assert verify.execute(f"SELECT COUNT(*) FROM {old_table}").fetchone()[0] == 0
            assert verify.execute("SELECT COUNT(*) FROM library_materials").fetchone()[0] == 0

        # Changing only personal history updates current history/raw provenance
        # but reuses the same immutable official answer evidence rows.
        history_changed = copy.deepcopy(exercise_problems())
        first_user = history_changed[0]["user"]
        assert isinstance(first_user, dict)
        first_user["my_answer"] = ["false"]
        first_user["my_count"] = 2
        second = _exercise_extraction(
            raw=exercise_raw(history_changed),
            raw_sha="b" * 64,
            observed_at=T0 + timedelta(days=1),
        )
        store.replace_exercise(second.exercise, list(second.problems), list(second.evidence))
        assert store.list_exercises(cid)[0].raw_sha == "b" * 64
        assert store.list_exercise_problems(second.exercise.exercise_key)[
            0
        ].attempt_history.selected_answers == ("false",)
        evidence_after_history = store.list_answer_evidence(second.exercise.exercise_key)
        assert len(evidence_after_history) == 3
        assert all(item.raw_sha == "a" * 64 for item in evidence_after_history)

        # A newly revealed key value creates a new evidence row; old evidence
        # is retained (never updated or deleted) while the current view points
        # at the newly observed key.
        key_changed = copy.deepcopy(exercise_problems())
        key_user = key_changed[0]["user"]
        assert isinstance(key_user, dict)
        key_user["answer"] = ["false"]
        third = _exercise_extraction(
            raw=exercise_raw(key_changed),
            raw_sha="c" * 64,
            observed_at=T0 + timedelta(days=2),
        )
        store.replace_exercise(third.exercise, list(third.problems), list(third.evidence))
        evidence_current = store.list_answer_evidence(third.exercise.exercise_key)
        assert len(evidence_current) == 4
        current_problem = store.list_exercise_problems(third.exercise.exercise_key)[0]
        assert current_problem.problem_type is LibraryProblemType.JUDGEMENT
        assert current_problem.official_key is not None
        assert current_problem.official_key.values == ("false",)
        assert current_problem.official_evidence_id == third.problems[0].official_evidence_id
        assert len({item.evidence_id for item in evidence_current}) == 4

        # Retiring the node hides review rows offline without deleting the
        # archived append-only evidence.
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            (),
            T0 + timedelta(days=3),
        )
        assert store.list_exercises(cid) == []
        assert len(store.list_answer_evidence(third.exercise.exercise_key)) == 4

    with sqlite3.connect(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE library_answer_evidence SET raw_sha = ? WHERE evidence_id = ?",
                ("d" * 64, evidence_current[0].evidence_id),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM library_answer_evidence WHERE evidence_id = ?",
                (evidence_current[0].evidence_id,),
            )


def test_schema_v3_exercise_rows_migrate_to_v4_with_fail_closed_text_defaults(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "v3.db"
    conn = sqlite3.connect(db_path)
    try:
        for statement in (
            *migrations._SCHEMA_V1,
            *migrations._SCHEMA_V2,
            *migrations._SCHEMA_V3,
        ):
            conn.execute(statement)
        conn.execute(
            """
            INSERT INTO library_exercises (
                exercise_key, classroom_id, node_id, exercise_id, sku_id, title,
                raw_sha, problem_count, objective_count, official_key_count,
                revealed_key_count, missing_key_count, subjective_count,
                unknown_count, malformed_key_count, extractor_version, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "900001:93000004",
                COURSE_A.classroom_id,
                "93000004",
                "95000001",
                "200002",
                "合成旧练习",
                "a" * 64,
                1,
                1,
                0,
                0,
                0,
                1,
                0,
                0,
                "library-exercises-v1",
                T0.isoformat(),
            ),
        )
        conn.execute(
            """
            INSERT INTO library_exercise_problems (
                exercise_key, problem_id, ordinal, problem_index, problem_type,
                raw_type, type_text, score, prompt, options_json, blanks_json,
                max_attempts, attempts_used, is_right, is_show_answer,
                answer_status, official_key_kind, official_key_json,
                official_evidence_id, history_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "900001:93000004",
                "97000101",
                1,
                1,
                "judgement",
                "Judgement",
                "判断题",
                2.0,
                "旧预览 [动态字体]",
                "[]",
                "[]",
                3,
                1,
                1,
                1,
                "available_correct",
                "selection_values",
                '{"kind":"selection_values","values":["true"],"blanks":[]}',
                None,
                '{"selected_answers":["true"],"blank_answers":[],"subjective_answer":null}',
            ),
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    finally:
        conn.close()

    with SqliteLibraryStore(db_path) as store:
        problems = store.list_exercise_problems("900001:93000004")
        assert len(problems) == 1
        migrated = problems[0]
        assert migrated.prompt == "旧预览 [动态字体]"
        assert migrated.text_decoded is False
        assert migrated.images == ()
        assert migrated.attempt_history.selected_answers == ("true",)
    with sqlite3.connect(db_path) as verify:
        assert verify.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION
        for table in (
            "library_exercise_assets",
            "library_exercise_snapshots",
            "library_recall_attempts",
        ):
            assert (
                verify.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                is not None
            )
        columns = {row[1] for row in verify.execute("PRAGMA table_info(library_exercise_problems)")}
        assert {"text_decoded", "images_json"} <= columns


def test_v4_exercise_assets_snapshots_and_recall_attempts_are_bounded_and_append_only(
    tmp_path: Path,
) -> None:
    cid = COURSE_A.classroom_id
    db_path = tmp_path / "state.db"
    node = LibraryNode(
        node_id="93000004",
        chapter_id="92000001",
        chapter_title="合成章一",
        chapter_position=1,
        position=1,
        position_path=(1,),
        depth=1,
        title="合成传统练习",
        leaf_type=6,
        kind=LibraryNodeKind.EXERCISE,
        source={"id": 93000004, "leaf_type": 6},
    )
    with SqliteLibraryStore(db_path) as store:
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            (node,),
            T0,
        )
        parsed = _exercise_extraction()
        store.replace_exercise(
            parsed.exercise,
            list(parsed.problems),
            list(parsed.evidence),
        )
        font = LibraryExerciseAsset(
            asset_id="exa_font",
            exercise_key=parsed.exercise.exercise_key,
            kind=LibraryAssetKind.EXERCISE_FONT,
            ordinal=1,
            source_host="fe-static-yuketang.yuketang.cn",
            source_fingerprint="f" * 64,
            updated_at=T0,
        )
        image = LibraryExerciseAsset(
            asset_id="exa_image",
            exercise_key=parsed.exercise.exercise_key,
            kind=LibraryAssetKind.EXERCISE_IMAGE,
            ordinal=2,
            source_host="rain-oplat.xuetangx.com",
            source_fingerprint="1" * 64,
            updated_at=T0,
        )
        store.replace_exercise_assets(parsed.exercise.exercise_key, [font, image])
        listed = store.list_exercise_assets(parsed.exercise.exercise_key)
        assert [asset.asset_id for asset in listed] == ["exa_font", "exa_image"]
        assert all(asset.status is LibraryAssetStatus.PENDING for asset in listed)

        ready_font = font.model_copy(
            update={
                "status": LibraryAssetStatus.READY,
                "blob_sha": "b" * 64,
                "media_type": "application/octet-stream",
                "size_bytes": 10,
            }
        )
        store.update_exercise_asset(ready_font)
        replaced = store.list_exercise_assets(parsed.exercise.exercise_key)
        assert [asset.asset_id for asset in replaced] == ["exa_font", "exa_image"]
        assert replaced[0].blob_sha == "b" * 64

        # Replanning preserves a compatible READY font, removes images no
        # longer referenced, and resets a changed fingerprint to PENDING.
        changed_image = image.model_copy(
            update={
                "asset_id": "exa_image_new",
                "source_fingerprint": "2" * 64,
                "ordinal": 2,
            }
        )
        store.replace_exercise_assets(
            parsed.exercise.exercise_key,
            [font.model_copy(update={"source_fingerprint": "f" * 64}), changed_image],
        )
        preserved = store.list_exercise_assets(parsed.exercise.exercise_key)
        assert [asset.asset_id for asset in preserved] == ["exa_font", "exa_image_new"]
        assert preserved[0].status is LibraryAssetStatus.READY
        assert preserved[0].blob_sha == "b" * 64
        assert preserved[1].status is LibraryAssetStatus.PENDING
        changed_font = font.model_copy(update={"source_fingerprint": "e" * 64})
        store.replace_exercise_assets(
            parsed.exercise.exercise_key,
            [changed_font, changed_image],
        )
        assert (
            store.list_exercise_assets(parsed.exercise.exercise_key)[0].status
            is LibraryAssetStatus.PENDING
        )
        with pytest.raises(StorageError, match="does not exist"):
            store.update_exercise_asset(font.model_copy(update={"asset_id": "exa_other"}))

        problem = parsed.problems[0]
        snapshot_problem = LibrarySnapshotProblem(
            problem_id=problem.problem_id,
            ordinal=problem.ordinal,
            problem_index=problem.problem_index,
            problem_type=problem.problem_type,
            raw_type=problem.raw_type,
            type_text=problem.type_text,
            score=problem.score,
            prompt=problem.prompt,
            options=problem.options,
            blanks=problem.blanks,
            images=problem.images,
            text_decoded=problem.text_decoded,
            answer_status=problem.answer_status,
            official_evidence_id=problem.official_evidence_id,
            official_key=problem.official_key,
            attempts_used=problem.attempts_used,
            max_attempts=problem.max_attempts,
            is_right=problem.is_right,
            is_show_answer=problem.is_show_answer,
            attempt_history=problem.attempt_history,
        )
        snapshot = LibraryExerciseSnapshot(
            snapshot_id="lsnap_one",
            snapshot_sha="a" * 64,
            exercise_key=parsed.exercise.exercise_key,
            classroom_id=cid,
            node_id=node.node_id,
            exercise_title=parsed.exercise.title,
            raw_sha=parsed.exercise.raw_sha,
            observed_at=T0,
            extractor_version=parsed.exercise.extractor_version,
            problem_count=1,
            right_count=1,
            wrong_count=0,
            unresolved_count=0,
            problems=(snapshot_problem,),
        )
        assert store.save_exercise_snapshot(snapshot) is True
        assert store.save_exercise_snapshot(snapshot) is False
        later = snapshot.model_copy(
            update={
                "snapshot_id": "lsnap_two",
                "snapshot_sha": "b" * 64,
                "observed_at": T0 + timedelta(days=1),
                "wrong_count": 1,
                "right_count": 0,
            }
        )
        assert store.save_exercise_snapshot(later) is True
        snapshots = store.list_exercise_snapshots(
            cid,
            exercise_key=parsed.exercise.exercise_key,
        )
        assert [item.snapshot_id for item in snapshots] == ["lsnap_two", "lsnap_one"]
        assert snapshots[1].problems[0].prompt == snapshot_problem.prompt
        assert snapshots[0].problems[0].official_key == snapshot_problem.official_key

        evidence_id = parsed.evidence[0].evidence_id
        attempt = LibraryRecallAttempt(
            attempt_id="lra_one",
            review_id=f"{parsed.exercise.exercise_key}#{problem.problem_id}",
            classroom_id=cid,
            exercise_key=parsed.exercise.exercise_key,
            problem_id=problem.problem_id,
            answered_at=T0,
            response=("true",),
            is_correct=True,
            official_evidence_id=evidence_id,
            grader_version="library-recall-v1",
        )
        store.save_recall_attempt(attempt)
        assert store.list_recall_attempts(cid) == [attempt]
        assert store.list_recall_attempts(cid, review_id=attempt.review_id) == [attempt]
        assert store.list_recall_attempts(cid, review_id="missing#id") == []
        with pytest.raises(StorageError):
            store.save_recall_attempt(attempt)
        bad_evidence = attempt.model_copy(
            update={"attempt_id": "lra_bad", "official_evidence_id": "missing"}
        )
        with pytest.raises(StorageError):
            store.save_recall_attempt(bad_evidence)

    with sqlite3.connect(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE library_exercise_snapshots SET wrong_count = 99 WHERE snapshot_id = ?",
                ("lsnap_one",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM library_exercise_snapshots WHERE snapshot_id = ?",
                ("lsnap_one",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE library_recall_attempts SET is_correct = 0 WHERE attempt_id = ?",
                ("lra_one",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM library_recall_attempts WHERE attempt_id = ?",
                ("lra_one",),
            )
