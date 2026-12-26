from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.factories import T0
from tests.fakes import COURSE_A
from tests.library_exercise_samples import exercise_raw
from tests.library_samples import build_pptx_bytes
from typer.testing import CliRunner

from yt_hw.adapters.library_extract import OfflineLibraryExtractor
from yt_hw.adapters.storage import FileBlobStore, SqliteLibraryStore, SqliteStateStore
from yt_hw.domain.model.library import (
    LibraryAsset,
    LibraryAssetKind,
    LibraryAssetStatus,
    LibraryChapter,
    LibraryMaterial,
    LibraryMaterialKind,
    LibraryNode,
    LibraryNodeKind,
)
from yt_hw.interfaces.cli.main import app

runner = CliRunner()


def test_help_lists_public_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "login",
        "doctor",
        "courses",
        "use",
        "plan",
        "ingest",
        "questions",
        "propose",
        "run",
        "sync",
        "report",
        "skill",
        "library",
        "free",
    ):
        assert command in result.stdout
    assert "review" in result.stdout
    assert "不绕过" not in result.stdout  # help stays concise


def test_version_is_printed() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "0.2.0"


def test_report_json_is_pure_json_in_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    result = runner.invoke(app, ["report", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["selected_course"] is None
    assert payload["attempted"] == 0
    assert payload["unsettled_attempts"] == []
    assert (home / "state.db").exists()


def test_review_list_json_empty_in_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["review", "list", "--json"])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout) == []


def test_run_without_llm_config_fails_cleanly_before_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    for name in (
        "YT_HW_LLM_API_KEY",
        "YT_HW_LLM_BASE_URL",
        "YT_HW_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    result = runner.invoke(app, ["run", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ConfigError"
    assert "YT_HW_LLM_API_KEY" in payload["error"]["message"]
    assert "Traceback" not in result.stdout
    assert not (home / "chrome-profile").exists()


def test_run_with_missing_manual_sheet_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    missing = tmp_path / "missing-answers.json"
    result = runner.invoke(
        app,
        [
            "run",
            "--mode",
            "auto",
            "--solver",
            "manual",
            "--answers",
            str(missing),
            "--json",
        ],
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ManualSheetError"
    assert not (tmp_path / "home" / "chrome-profile").exists()


def test_run_with_missing_agent_sheet_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    missing = tmp_path / "missing-agent-answers.json"
    result = runner.invoke(
        app,
        [
            "run",
            "--mode",
            "auto",
            "--solver",
            "agent",
            "--answers",
            str(missing),
            "--json",
        ],
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "AgentSheetError"
    assert "无法读取" in payload["error"]["message"]
    assert not (tmp_path / "home" / "chrome-profile").exists()


def test_invalid_mode_fails_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["run", "--mode", "yolo", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "--mode" in payload["error"]["message"]


def _seed_offline_library(home: Path) -> bytes:
    db_path = home / "state.db"
    with SqliteStateStore(db_path) as state:
        state.set_setting("selected_course", COURSE_A.model_dump(mode="json"))
    blobs = FileBlobStore(home / "blobs")
    pptx = build_pptx_bytes([["合成讲义第一页"], ["Synthetic CLI Slide"]])
    asset_sha = blobs.put(pptx)
    exercise_bytes = exercise_raw()
    exercise_sha = blobs.put(exercise_bytes)
    leaf_raw_sha = blobs.put(b'{"synthetic":"leaf"}')
    cid = COURSE_A.classroom_id
    material_id = f"{cid}:93000002"
    with SqliteLibraryStore(db_path) as store:
        store.save_course(COURSE_A, T0)
        store.replace_tree(
            cid,
            (LibraryChapter(chapter_id="92000001", title="合成章一", position=1),),
            (
                LibraryNode(
                    node_id="93000002",
                    chapter_id="92000001",
                    chapter_title="合成章一",
                    chapter_position=1,
                    position=1,
                    position_path=(1,),
                    depth=1,
                    title="合成附件节点",
                    leaf_type=3,
                    kind=LibraryNodeKind.ATTACHMENT,
                    leaf_raw_sha=leaf_raw_sha,
                    source={"id": 93000002, "leaf_type": 3},
                ),
                LibraryNode(
                    node_id="93000003",
                    chapter_id="92000001",
                    chapter_title="合成章一",
                    chapter_position=1,
                    position=2,
                    position_path=(2,),
                    depth=1,
                    title="合成练习节点",
                    leaf_type=6,
                    kind=LibraryNodeKind.EXERCISE,
                    leaf_raw_sha=leaf_raw_sha,
                    source={"id": 93000003, "leaf_type": 6},
                ),
            ),
            T0,
        )
        store.save_material_plan(
            LibraryMaterial(
                material_id=material_id,
                classroom_id=cid,
                node_id="93000002",
                kind=LibraryMaterialKind.ATTACHMENT,
                title="合成讲义.pptx",
                raw_sha=leaf_raw_sha,
                metadata={"content_sha": "synthetic-content-v1"},
                updated_at=T0,
            ),
            [
                LibraryAsset(
                    asset_id=f"{material_id}:file:1",
                    material_id=material_id,
                    classroom_id=cid,
                    node_id="93000002",
                    kind=LibraryAssetKind.ATTACHMENT_FILE,
                    ordinal=1,
                    label="合成讲义.pptx",
                    declared_type="pptx",
                    source_host="attachments.example.invalid",
                    source_fingerprint="f" * 64,
                    expected_size=len(pptx),
                    status=LibraryAssetStatus.READY,
                    blob_sha=asset_sha,
                    media_type=(
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
                    ),
                    size_bytes=len(pptx),
                    updated_at=T0,
                )
            ],
        )
        parsed = OfflineLibraryExtractor().parse_exercise(
            exercise_bytes,
            classroom_id=cid,
            node_id="93000003",
            exercise_id="95000001",
            sku_id="200002",
            title="合成传统练习",
            raw_sha=exercise_sha,
            observed_at=T0,
        )
        store.replace_exercise(
            parsed.exercise,
            list(parsed.problems),
            list(parsed.evidence),
        )
    return pptx


def test_library_offline_commands_use_real_bootstrap_without_launching_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "library-home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    pptx = _seed_offline_library(home)

    listing = runner.invoke(app, ["library", "list", "--json"])
    assert listing.exit_code == 0, listing.stdout
    catalog = json.loads(listing.stdout)
    assert catalog["course"]["classroom_id"] == COURSE_A.classroom_id
    assert catalog["materials"] == 1
    assert catalog["assets_ready"] == 1
    node = catalog["chapters"][0]["nodes"][0]
    assert node["kind"] == "attachment"
    assert node["material_id"] == f"{COURSE_A.classroom_id}:93000002"
    assert node["extraction_status"] == "not_run"
    exercise_node = catalog["chapters"][0]["nodes"][1]
    assert exercise_node["kind"] == "exercise"
    assert exercise_node["exercise_key"] == f"{COURSE_A.classroom_id}:93000003"
    assert exercise_node["practice_problem_count"] == 5
    assert exercise_node["practice_official_keys"] == 3
    assert catalog["practice_exercises"] == 1
    assert catalog["practice_problems"] == 5

    human_listing = runner.invoke(app, ["library", "list"])
    assert human_listing.exit_code == 0, human_listing.stdout
    assert "合成附件节点" in human_listing.stdout
    assert "未运行" in human_listing.stdout
    assert "传统练习" in human_listing.stdout

    practice = runner.invoke(app, ["library", "practice", "--json"])
    assert practice.exit_code == 0, practice.stdout
    practice_payload = json.loads(practice.stdout)
    assert len(practice_payload["exercises"]) == 1
    assert practice_payload["exercises"][0]["title"] == "合成传统练习"
    assert practice_payload["exercises"][0]["official_key_count"] == 3
    human_practice = runner.invoke(app, ["library", "practice"])
    assert human_practice.exit_code == 0, human_practice.stdout
    assert "合成传统练习" in human_practice.stdout
    assert "官方键 3" in human_practice.stdout

    review = runner.invoke(app, ["library", "review", "--json"])
    assert review.exit_code == 0, review.stdout
    review_payload = json.loads(review.stdout)
    assert review_payload["matched_problems"] == 5
    assert review_payload["keys_available"] == 3
    assert review_payload["revealed_keys"] == 1
    assert review_payload["items"][2]["official_key"]["blanks"][0]["accepted"] == [
        "SYNTHETIC_OFFICIAL_ONE",
        "ACCEPTED_ALT_ONE",
    ]
    assert (
        review_payload["items"][2]["attempt_history"]["blank_answers"][0]["answer"]
        == "SYNTHETIC_WRONG_ATTEMPT"
    )
    filtered = runner.invoke(
        app,
        [
            "library",
            "review",
            "--exercise",
            "93000003",
            "--type",
            "fill_blank",
            "--only-with-key",
            "--keyword",
            "accepted_alt_one",
            "--json",
        ],
    )
    assert filtered.exit_code == 0, filtered.stdout
    filtered_payload = json.loads(filtered.stdout)
    assert filtered_payload["matched_problems"] == 1
    assert filtered_payload["problem_type"] == "fill_blank"
    assert filtered_payload["only_with_key"] is True
    assert filtered_payload["keyword"] == "accepted_alt_one"
    assert filtered_payload["items"][0]["answer_status"] == ("available_revealed_exhausted")
    personal_only = runner.invoke(
        app,
        ["library", "review", "--keyword", "SYNTHETIC_WRONG_ATTEMPT", "--json"],
    )
    assert personal_only.exit_code == 0
    assert json.loads(personal_only.stdout)["matched_problems"] == 0
    human_review = runner.invoke(
        app, ["library", "review", "--type", "fill_blank", "--only-with-key"]
    )
    assert human_review.exit_code == 0, human_review.stdout
    assert "官方答案" in human_review.stdout
    assert "个人历史（非答案键）" in human_review.stdout
    assert "ACCEPTED_ALT_ONE" in human_review.stdout
    assert "SYNTHETIC_WRONG_ATTEMPT" in human_review.stdout
    assert "CIPHER_SECRET" not in human_review.stdout
    bad_review = runner.invoke(app, ["library", "review", "--exercise", "missing", "--json"])
    assert bad_review.exit_code == 1
    assert json.loads(bad_review.stdout)["error"]["type"] == "ConfigError"

    recall = runner.invoke(app, ["library", "recall", "--json"])
    assert recall.exit_code == 0, recall.stdout
    recall_payload = json.loads(recall.stdout)
    assert (recall_payload["total_keyed"], recall_payload["total_due"]) == (3, 3)
    assert len(recall_payload["items"]) == 3
    assert all("official_key" not in item for item in recall_payload["items"])
    assert all("attempt_history" not in item for item in recall_payload["items"])
    assert "SYNTHETIC_OFFICIAL_ONE" not in recall.stdout
    review_id = f"{COURSE_A.classroom_id}:93000003#97000101"
    human_recall = runner.invoke(app, ["library", "recall"])
    assert human_recall.exit_code == 0, human_recall.stdout
    assert review_id in human_recall.stdout
    assert "SYNTHETIC_OFFICIAL_ONE" not in human_recall.stdout

    graded = runner.invoke(
        app,
        ["library", "recall", "--review-id", review_id, "--answer", "正确", "--json"],
    )
    assert graded.exit_code == 0, graded.stdout
    graded_payload = json.loads(graded.stdout)
    assert graded_payload["action"] == "graded"
    assert graded_payload["is_correct"] is True
    assert graded_payload["official_key"]["values"] == ["true"]
    assert graded_payload["review_attempts"] == 1
    wrong_fill_id = f"{COURSE_A.classroom_id}:93000003#97000103"
    missing_count = runner.invoke(
        app,
        ["library", "recall", "--review-id", wrong_fill_id, "--answer", "only-one", "--json"],
    )
    assert missing_count.exit_code == 1
    assert json.loads(missing_count.stdout)["error"]["type"] == "ConfigError"
    revealed = runner.invoke(
        app,
        [
            "library",
            "recall",
            "--review-id",
            f"{COURSE_A.classroom_id}:93000003#97000104",
            "--reveal",
            "--json",
        ],
    )
    assert revealed.exit_code == 0, revealed.stdout
    revealed_payload = json.loads(revealed.stdout)
    assert revealed_payload["action"] == "revealed"
    assert revealed_payload["official_key"] is None
    conflict = runner.invoke(
        app,
        [
            "library",
            "recall",
            "--review-id",
            review_id,
            "--answer",
            "正确",
            "--reveal",
            "--json",
        ],
    )
    assert conflict.exit_code == 1
    assert "不能与" in json.loads(conflict.stdout)["error"]["message"]

    history = runner.invoke(app, ["library", "history", "--json"])
    assert history.exit_code == 0, history.stdout
    history_payload = json.loads(history.stdout)
    assert history_payload["total_snapshots"] == 0
    assert history_payload["total_recall_attempts"] == 1
    assert history_payload["recall_attempts"][0]["is_correct"] is True
    human_history = runner.invoke(app, ["library", "history"])
    assert human_history.exit_code == 0, human_history.stdout
    assert "主动回忆作答记录" in human_history.stdout

    extraction = runner.invoke(app, ["library", "extract", "--json"])
    assert extraction.exit_code == 0, extraction.stdout
    report = json.loads(extraction.stdout)
    assert report["extracted"] == 1 and report["documents"] == 2
    assert report["issues"] == []

    human_extract = runner.invoke(app, ["library", "extract"])
    assert human_extract.exit_code == 0, human_extract.stdout
    assert "离线提取" in human_extract.stdout

    search = runner.invoke(app, ["library", "search", "synthetic", "--json"])
    assert search.exit_code == 0, search.stdout
    hits = json.loads(search.stdout)
    assert hits["matched_documents"] == 1
    assert hits["hits"][0]["locator"] == "slide:2"
    assert "Synthetic CLI Slide" in hits["hits"][0]["snippet"]

    human_search = runner.invoke(app, ["library", "search", "合成讲义"])
    assert human_search.exit_code == 0, human_search.stdout
    assert "合成讲义第一页" in human_search.stdout

    destination = tmp_path / "cli-export"
    exported = runner.invoke(app, ["library", "export", str(destination), "--json"])
    assert exported.exit_code == 0, exported.stdout
    exported_payload = json.loads(exported.stdout)
    assert exported_payload["assets_copied"] == 1
    assert exported_payload["documents"] == 2
    assert exported_payload["practice_exercises"] == 1
    assert exported_payload["practice_problems"] == 5
    assert exported_payload["practice_official_keys"] == 3
    assert (destination / "manifest.json").is_file()
    assert (destination / "practice/review.json").is_file()
    assert (destination / "practice/review.md").is_file()
    exported_files = list((destination / "materials").rglob("*.pptx"))
    assert len(exported_files) == 1 and exported_files[0].read_bytes() == pptx

    human_export = runner.invoke(app, ["library", "export", str(tmp_path / "cli-export-human")])
    assert human_export.exit_code == 0, human_export.stdout
    assert "已导出资料到" in human_export.stdout

    again = runner.invoke(app, ["library", "export", str(destination), "--json"])
    assert again.exit_code == 1
    error = json.loads(again.stdout)
    assert error["ok"] is False and error["error"]["type"] == "ConfigError"
    assert "已存在" in error["error"]["message"]

    # All offline commands above must leave the browser profile uncreated.
    assert not (home / "chrome-profile").exists()


def test_library_errors_without_selected_course_are_clean_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "empty-home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    result = runner.invoke(app, ["library", "list", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ConfigError"
    assert "use" in payload["error"]["message"]
    assert not (home / "chrome-profile").exists()

    help_result = runner.invoke(app, ["library", "--help"])
    assert help_result.exit_code == 0
    for command in (
        "sync",
        "list",
        "practice",
        "review",
        "recall",
        "history",
        "extract",
        "search",
        "export",
    ):
        assert command in help_result.stdout
