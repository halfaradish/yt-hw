from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from yt_hw.adapters import skill_bundle
from yt_hw.adapters.skill_bundle import (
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
    assert wheel["force-include"] == {"skills/yt-hw-homework": "yt_hw/skills/yt-hw-homework"}
    assert "skills" in build_targets["sdist"]["include"]


def test_repo_skill_bundle_contains_skill_and_reference() -> None:
    root = bundled_skill_dir()

    assert root.name == SKILL_NAME
    skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "yt-hw questions --json" in skill_text
    assert (root / "references" / "cli-contract.md").is_file()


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
