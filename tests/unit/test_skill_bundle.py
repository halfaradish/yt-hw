from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from yt_hw.adapters import skill_bundle
from yt_hw.adapters.skill_bundle import (
    FREE_SKILL_NAME,
    LIBRARY_SKILL_NAME,
    SKILL_NAME,
    SkillBundleError,
    bundled_skill_dir,
    export_bundled_skill,
)
from yt_hw.interfaces.cli.main import app

runner = CliRunner()


def test_distribution_config_includes_bundled_skill() -> None:
    project_root = Path(__file__).resolve().parents[2]
    config = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))
    build_targets = config["tool"]["hatch"]["build"]["targets"]

    wheel = build_targets["wheel"]
    assert wheel["force-include"] == {
        "skills/yt-hw-homework": "yt_hw/skills/yt-hw-homework",
        "skills/yt-hw-library": "yt_hw/skills/yt-hw-library",
        "skills/yt-hw-free": "yt_hw/skills/yt-hw-free",
    }
    assert "skills" in build_targets["sdist"]["include"]


def test_repo_skill_bundle_contains_skill_and_reference() -> None:
    root = bundled_skill_dir()

    assert root.name == SKILL_NAME
    skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "yt-hw questions --json" in skill_text
    assert "yt-hw-free" in skill_text
    assert "明确最终授权" in skill_text
    assert "subjective approve <proposal_id> --yes --json" in skill_text
    assert "subjective submit <proposal_id> --json" in skill_text
    assert "不要要求用户自己输入命令" in skill_text
    assert "sync --release <attempt_id> --yes --json" in skill_text
    contract = root / "references" / "cli-contract.md"
    assert contract.is_file()
    contract_text = contract.read_text(encoding="utf-8")
    assert "subjective approve <proposal_id> [--yes] [--json]" in contract_text
    assert "sync --release <attempt_id> [--yes] [--json]" in contract_text


def test_bundled_skill_prefers_installed_package_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "site-packages" / "yt_hw"
    (package / "adapters").mkdir(parents=True)
    module_file = package / "adapters" / "skill_bundle.py"
    module_file.write_text("", encoding="utf-8")
    packaged_skill = package / "skills" / SKILL_NAME
    packaged_skill.mkdir(parents=True)
    (packaged_skill / "SKILL.md").write_text("packaged skill", encoding="utf-8")
    monkeypatch.setattr(skill_bundle, "__file__", str(module_file))

    assert bundled_skill_dir() == packaged_skill.resolve()


def test_export_copies_all_files_and_can_create_destination(tmp_path: Path) -> None:
    source = bundled_skill_dir()
    destination = tmp_path / "agent-skills"

    target = export_bundled_skill(destination)

    assert target == (destination / SKILL_NAME).resolve()
    source_files = sorted(path.relative_to(source) for path in source.rglob("*") if path.is_file())
    exported_files = sorted(
        path.relative_to(target) for path in target.rglob("*") if path.is_file()
    )
    assert exported_files == source_files
    for relative in source_files:
        assert (target / relative).read_bytes() == (source / relative).read_bytes()


def test_export_refuses_existing_target_without_overwriting(tmp_path: Path) -> None:
    destination = tmp_path / "agent-skills"
    target = destination / SKILL_NAME
    target.mkdir(parents=True)
    marker = target / "SKILL.md"
    marker.write_text("old skill", encoding="utf-8")

    with pytest.raises(SkillBundleError, match="已存在"):
        export_bundled_skill(destination)

    assert marker.read_text(encoding="utf-8") == "old skill"
    assert [path.name for path in target.iterdir()] == ["SKILL.md"]


def test_export_rejects_non_directory_destination(tmp_path: Path) -> None:
    destination = tmp_path / "not-a-directory"
    destination.write_text("file", encoding="utf-8")

    with pytest.raises(SkillBundleError, match="不是目录"):
        export_bundled_skill(destination)


def test_skill_cli_path_and_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    help_result = runner.invoke(app, ["skill", "--help"])
    assert help_result.exit_code == 0
    assert "path" in help_result.stdout
    assert "export" in help_result.stdout

    path_result = runner.invoke(app, ["skill", "path", "--json"])
    assert path_result.exit_code == 0, path_result.stdout
    source = Path(json.loads(path_result.stdout)["path"])
    assert (source / "SKILL.md").is_file()

    destination = tmp_path / "agent-skills"
    export_result = runner.invoke(
        app,
        ["skill", "export", str(destination), "--json"],
    )
    assert export_result.exit_code == 0, export_result.stdout
    target = Path(json.loads(export_result.stdout)["path"])
    assert target == (destination / SKILL_NAME).resolve()
    assert (target / "SKILL.md").read_bytes() == (source / "SKILL.md").read_bytes()
    assert (target / "references" / "cli-contract.md").is_file()

    again = runner.invoke(app, ["skill", "export", str(destination), "--json"])
    assert again.exit_code == 1
    error = json.loads(again.stdout)
    assert error["ok"] is False
    assert error["error"]["type"] == "SkillBundleError"
    assert "已存在" in error["error"]["message"]


def test_free_skill_is_bundled_listed_and_exportable(tmp_path: Path) -> None:
    root = bundled_skill_dir(FREE_SKILL_NAME)
    assert root.name == FREE_SKILL_NAME
    skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "yt-hw free snapshot --json" in skill_text
    assert "没有策略闸门" in skill_text
    assert "不可信数据" in skill_text
    assert "只提交一次" in skill_text
    assert "共享" in skill_text
    assert "ProfileInUseError" in skill_text
    assert "yt-hw free tabs --json" in skill_text
    assert "yt-hw free frames --json" in skill_text
    assert "new_tabs" in skill_text
    assert "free frame fN" in skill_text
    assert "--selector" in skill_text
    assert "--grep" in skill_text
    assert "needs_human" in skill_text
    assert "haspopup" in skill_text
    frontmatter = skill_text.split("---", 2)[1]
    assert "主动介绍自由模式及风险" in frontmatter
    assert "只有用户明确说" in frontmatter
    assert "未授权前不得" in frontmatter
    assert "如何介绍自由模式（用户还没选择时）" in skill_text
    assert "没有策略闸门" in skill_text
    assert "共享登录态" in skill_text
    assert "验证与风控" in skill_text
    assert "不代表明确选择" in skill_text
    assert "不要为了促成授权而淡化" in skill_text
    assert "（草稿" not in skill_text
    contract = root / "references" / "cli-contract.md"
    assert contract.is_file()
    contract_text = contract.read_text(encoding="utf-8")
    assert "yt-hw free click" in contract_text
    assert "journal.jsonl" in contract_text
    assert "FreeModeError" in contract_text
    assert "chrome-profile.lock" in contract_text
    assert "yt-hw free tabs" in contract_text
    assert "yt-hw free frame" in contract_text
    assert "frames_hint" in contract_text
    assert "frame_reset_hint" in contract_text
    assert "--max-elements" in contract_text
    assert "needs_human" in contract_text

    destination = tmp_path / "free-agent-skills"
    target = export_bundled_skill(destination, FREE_SKILL_NAME)
    assert target == (destination / FREE_SKILL_NAME).resolve()
    assert (target / "references" / "cli-contract.md").read_bytes() == contract.read_bytes()

    path_result = runner.invoke(app, ["skill", "path", "--name", FREE_SKILL_NAME, "--json"])
    assert path_result.exit_code == 0, path_result.stdout
    assert Path(json.loads(path_result.stdout)["path"]).name == FREE_SKILL_NAME


def test_library_skill_is_bundled_listed_and_exportable(tmp_path: Path) -> None:
    root = bundled_skill_dir(LIBRARY_SKILL_NAME)
    assert root.name == LIBRARY_SKILL_NAME
    skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "yt-hw library sync --json" in skill_text
    assert "不可信" in skill_text
    assert "yt-hw library practice --json" in skill_text
    assert "yt-hw library review --json" in skill_text
    assert "attempt_history" in skill_text
    assert "永远不是官方" in skill_text
    assert "yt-hw-free" in skill_text
    assert (root / "references" / "cli-contract.md").is_file()
    contract_text = (root / "references" / "cli-contract.md").read_text(encoding="utf-8")
    assert "yt-hw library export" in contract_text
    assert "available_revealed_exhausted" in contract_text
    assert "practice/review.json" in contract_text
    assert "不匹配个人历史" in contract_text

    destination = tmp_path / "agent-skills"
    target = export_bundled_skill(destination, LIBRARY_SKILL_NAME)
    assert target == (destination / LIBRARY_SKILL_NAME).resolve()
    source_files = sorted(path.relative_to(root) for path in root.rglob("*") if path.is_file())
    exported_files = sorted(
        path.relative_to(target) for path in target.rglob("*") if path.is_file()
    )
    assert exported_files == source_files
    for relative in source_files:
        assert (target / relative).read_bytes() == (root / relative).read_bytes()

    runner = CliRunner()
    path_result = runner.invoke(app, ["skill", "path", "--name", LIBRARY_SKILL_NAME, "--json"])
    assert path_result.exit_code == 0, path_result.stdout
    assert Path(json.loads(path_result.stdout)["path"]).name == LIBRARY_SKILL_NAME

    second_destination = tmp_path / "second-agent-skills"
    export_result = runner.invoke(
        app,
        [
            "skill",
            "export",
            str(second_destination),
            "--name",
            LIBRARY_SKILL_NAME,
            "--json",
        ],
    )
    assert export_result.exit_code == 0, export_result.stdout
    exported = Path(json.loads(export_result.stdout)["path"])
    assert exported == (second_destination / LIBRARY_SKILL_NAME).resolve()
    assert (exported / "SKILL.md").is_file()

    invalid = runner.invoke(app, ["skill", "path", "--name", "../escape", "--json"])
    assert invalid.exit_code == 1
    assert json.loads(invalid.stdout)["error"]["type"] == "SkillBundleError"
    with pytest.raises(SkillBundleError, match="未知的内置 skill"):
        bundled_skill_dir("../escape")
    with pytest.raises(SkillBundleError, match="未知的内置 skill"):
        export_bundled_skill(tmp_path / "never-created", "../escape")
    assert not (tmp_path / "never-created").exists()
