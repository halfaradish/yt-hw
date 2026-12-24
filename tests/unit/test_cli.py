from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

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
        "run",
        "sync",
        "report",
        "agent",
    ):
        assert command in result.stdout
    assert "review" in result.stdout
    assert "不绕过" not in result.stdout  # help stays concise


def test_version_is_printed() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "0.1.0"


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


def test_agent_list_json_empty_in_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["agent", "list", "--json"])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout) == []
    agent_help = runner.invoke(app, ["agent", "--help"])
    assert agent_help.exit_code == 0
    for command in ("next", "list", "submit"):
        assert command in agent_help.stdout


def test_agent_submit_unknown_task_is_clean_json_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    answer = '{"schema_version": 1, "task_id": "missing", "answers": [], "refusals": []}'
    result = runner.invoke(
        app,
        ["agent", "submit", "a" * 32, "--json"],
        input=answer,
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "AgentHandoffError"
    assert "找不到 agent 任务" in payload["error"]["message"]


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


def test_invalid_mode_fails_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["run", "--mode", "yolo", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "--mode" in payload["error"]["message"]
