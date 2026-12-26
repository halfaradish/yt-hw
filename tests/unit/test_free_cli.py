from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from yt_hw.adapters.free.server import FreeControlServer
from yt_hw.adapters.free.state import (
    FreeSessionState,
    clear_session_state,
    read_session_state,
    write_session_state,
)
from yt_hw.adapters.profile_lock import acquire_profile_lock
from yt_hw.config import DataPaths
from yt_hw.interfaces.cli.main import app

runner = CliRunner()
_TOKEN = "cli-test-token"
_SESSION_ID = "sid-cli"


class FakeOps:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def dispatch(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append((op, dict(args)))
        if op == "status":
            return {
                "ok": True,
                "open": True,
                "session_id": _SESSION_ID,
                "url": "https://example.invalid/page",
            }
        if op == "snapshot":
            result: dict[str, Any] = {
                "ok": True,
                "url": "https://example.invalid/page",
                "title": "示例页面",
                "text": "hello 页面",
                "text_truncated": False,
                "elements": [
                    {"ref": "e1", "role": "button", "name": "提交"},
                    {"ref": "e2", "role": "textbox", "name": "姓名", "value": "小明"},
                ],
                "elements_truncated": False,
            }
            if args:
                result["filters"] = {
                    "selector": args.get("selector"),
                    "grep": args.get("grep"),
                    "max_chars": args.get("max_chars", 12000),
                    "max_elements": args.get("max_elements", 300),
                }
                if args.get("grep") is not None:
                    result["grep_matches"] = 1
            if args.get("selector") == "#attention":
                result["needs_human"] = True
                result["attention"] = [
                    {
                        "kind": "verification",
                        "message": "检测到可能需要人工完成的安全验证或验证码",
                        "evidence": ["请完成安全验证"],
                    }
                ]
                result["attention_hint"] = "请立即暂停自动操作，由用户处理。"
            return result
        if op == "tabs":
            return {
                "ok": True,
                "tabs": [
                    {
                        "tab_id": "t1",
                        "title": "示例页面",
                        "url": "https://example.invalid/page",
                        "active": True,
                    },
                    {
                        "tab_id": "t2",
                        "title": "公告",
                        "url": "https://example.invalid/notice",
                        "active": False,
                    },
                ],
                "active_tab_id": "t1",
            }
        if op == "tab":
            return {
                "ok": True,
                "switched": True,
                "tab_id": args.get("tab_id"),
                "title": "公告",
                "url": "https://example.invalid/notice",
            }
        if op == "frames":
            return {
                "ok": True,
                "frames": [
                    {
                        "frame_id": "f0",
                        "url": "https://example.invalid/page",
                        "name": "",
                        "parent_frame_id": None,
                        "is_main": True,
                        "accessible": True,
                        "visible": True,
                        "in_viewport": True,
                    },
                    {
                        "frame_id": "f1",
                        "url": "https://example.invalid/lesson",
                        "name": "lesson",
                        "parent_frame_id": "f0",
                        "is_main": False,
                        "accessible": True,
                        "visible": True,
                        "in_viewport": True,
                    },
                ],
                "active_frame_id": "f0",
                "tab_id": "t1",
            }
        if op == "frame":
            return {
                "ok": True,
                "switched": True,
                "frame_id": args.get("frame_id"),
                "frame_url": "https://example.invalid/lesson",
                "tab_id": "t1",
            }
        return {"ok": True, "op": op, "args": dict(args)}

    def is_alive(self) -> bool:
        return True


def _write_state(paths: DataPaths, port: int) -> None:
    write_session_state(
        paths,
        FreeSessionState(
            session_id=_SESSION_ID,
            pid=os.getpid(),
            port=port,
            token=_TOKEN,
            started_at="2026-12-26T00:00:00.000Z",
            session_dir=str(paths.free_sessions_dir / _SESSION_ID),
            profile_dir=str(paths.browser_profile_dir),
            base_url="https://www.yuketang.cn",
        ),
    )


def test_free_help_lists_all_public_primitives() -> None:
    result = runner.invoke(app, ["free", "--help"])
    assert result.exit_code == 0, result.stdout
    for command in (
        "open",
        "close",
        "status",
        "tabs",
        "tab",
        "frames",
        "frame",
        "snapshot",
        "shot",
        "click",
        "fill",
        "type",
        "press",
        "scroll",
        "wait",
        "goto",
        "eval",
    ):
        assert command in result.stdout


def test_root_help_lists_free_command_group() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "free" in result.stdout
    assert "自由模式" in result.stdout


def test_free_open_reports_default_profile_lock_conflict_in_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    paths = DataPaths(home=home)
    lock = acquire_profile_lock(paths.browser_profile_dir, owner="default")
    try:
        result = runner.invoke(app, ["free", "open", "--json"])
        assert result.exit_code == 1, result.stdout
        payload = json.loads(result.stdout)
        assert payload["ok"] is False
        assert payload["error"]["type"] == "FreeModeError"
        assert "默认模式" in payload["error"]["message"]
        assert "等待该命令结束" in payload["error"]["message"]
        assert read_session_state(paths) is None
    finally:
        lock.release()


def test_free_status_and_close_without_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))

    status = runner.invoke(app, ["free", "status", "--json"])
    assert status.exit_code == 0, status.stdout
    assert json.loads(status.stdout) == {"ok": True, "open": False}

    human = runner.invoke(app, ["free", "status"])
    assert human.exit_code == 0
    assert "没有活动的自由模式会话" in human.stdout

    closed = runner.invoke(app, ["free", "close", "--json"])
    assert closed.exit_code == 0
    assert json.loads(closed.stdout) == {"ok": True, "open": False, "closed": False}


def test_free_operation_without_session_is_json_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["free", "snapshot", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "FreeModeError"
    assert "yt-hw free open" in payload["error"]["message"]


def test_free_cli_round_trip_against_fake_control_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    paths = DataPaths(home=(tmp_path / "home").resolve())
    paths.free_dir.mkdir(parents=True, exist_ok=True)
    ops = FakeOps()
    server = FreeControlServer(ops, token=_TOKEN, session_id=_SESSION_ID)
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    _write_state(paths, server.port)

    def cleanup_when_stopped() -> None:
        thread.join(timeout=5)
        clear_session_state(paths, _SESSION_ID)

    watcher = threading.Thread(target=cleanup_when_stopped, daemon=True)
    watcher.start()
    try:
        status = runner.invoke(app, ["free", "status", "--json"])
        assert status.exit_code == 0, status.stdout
        payload = json.loads(status.stdout)
        assert payload["open"] is True
        assert payload["session_id"] == _SESSION_ID
        assert payload["url"] == "https://example.invalid/page"

        snapshot = runner.invoke(app, ["free", "snapshot", "--json"])
        assert snapshot.exit_code == 0, snapshot.stdout
        snap = json.loads(snapshot.stdout)
        assert snap["ok"] is True
        assert snap["title"] == "示例页面"
        assert snap["elements"][0] == {"ref": "e1", "role": "button", "name": "提交"}

        human_snapshot = runner.invoke(app, ["free", "snapshot"])
        assert human_snapshot.exit_code == 0
        assert "示例页面" in human_snapshot.stdout
        assert "e1 [button] 提交" in human_snapshot.stdout

        filtered_snapshot = runner.invoke(
            app,
            [
                "free",
                "snapshot",
                "--selector",
                "#grades",
                "--grep",
                "成绩",
                "--max-chars",
                "500",
                "--max-elements",
                "20",
                "--json",
            ],
        )
        assert filtered_snapshot.exit_code == 0, filtered_snapshot.stdout
        assert ops.calls[-1] == (
            "snapshot",
            {
                "selector": "#grades",
                "grep": "成绩",
                "max_chars": 500,
                "max_elements": 20,
            },
        )
        filtered_payload = json.loads(filtered_snapshot.stdout)
        assert filtered_payload["filters"] == {
            "selector": "#grades",
            "grep": "成绩",
            "max_chars": 500,
            "max_elements": 20,
        }
        human_filtered = runner.invoke(
            app,
            ["free", "snapshot", "--selector", "#grades", "--grep", "成绩", "--max-chars", "500"],
        )
        assert human_filtered.exit_code == 0
        assert "过滤:" in human_filtered.stdout
        assert "grep 匹配行: 1" in human_filtered.stdout

        attention_snapshot = runner.invoke(
            app, ["free", "snapshot", "--selector", "#attention", "--json"]
        )
        assert attention_snapshot.exit_code == 0, attention_snapshot.stdout
        attention_payload = json.loads(attention_snapshot.stdout)
        assert attention_payload["needs_human"] is True
        assert attention_payload["attention"][0]["kind"] == "verification"
        human_attention = runner.invoke(app, ["free", "snapshot", "--selector", "#attention"])
        assert human_attention.exit_code == 0
        assert "需要人工处理" in human_attention.stdout
        assert "暂停" in human_attention.stdout

        bad_chars = runner.invoke(app, ["free", "snapshot", "--max-chars", "99", "--json"])
        assert bad_chars.exit_code == 2
        bad_elements = runner.invoke(app, ["free", "snapshot", "--max-elements", "301", "--json"])
        assert bad_elements.exit_code == 2
        snapshot_help = runner.invoke(app, ["free", "snapshot", "--help"])
        assert snapshot_help.exit_code == 0
        assert "--selector" in snapshot_help.stdout
        assert "--grep" in snapshot_help.stdout
        assert "--max-chars" in snapshot_help.stdout
        assert "--max-elements" in snapshot_help.stdout

        click = runner.invoke(
            app,
            ["free", "click", "--ref", "e1", "--json"],
        )
        assert click.exit_code == 0, click.stdout
        assert json.loads(click.stdout)["ok"] is True
        assert ops.calls[-1] == ("click", {"ref": "e1", "button": "left", "count": 1})

        tabs = runner.invoke(app, ["free", "tabs", "--json"])
        assert tabs.exit_code == 0, tabs.stdout
        assert json.loads(tabs.stdout)["tabs"][1]["tab_id"] == "t2"
        assert ops.calls[-1] == ("tabs", {})
        human_tabs = runner.invoke(app, ["free", "tabs"])
        assert human_tabs.exit_code == 0
        assert "* t1" in human_tabs.stdout
        assert "t2  公告" in human_tabs.stdout

        tab = runner.invoke(app, ["free", "tab", "t2", "--json"])
        assert tab.exit_code == 0, tab.stdout
        assert json.loads(tab.stdout)["tab_id"] == "t2"
        assert ops.calls[-1] == ("tab", {"tab_id": "t2"})

        frames = runner.invoke(app, ["free", "frames", "--json"])
        assert frames.exit_code == 0, frames.stdout
        assert json.loads(frames.stdout)["frames"][1]["name"] == "lesson"
        assert ops.calls[-1] == ("frames", {})
        human_frames = runner.invoke(app, ["free", "frames"])
        assert human_frames.exit_code == 0
        assert "f1" in human_frames.stdout and "lesson" in human_frames.stdout

        frame = runner.invoke(app, ["free", "frame", "f1", "--json"])
        assert frame.exit_code == 0, frame.stdout
        assert json.loads(frame.stdout)["frame_id"] == "f1"
        assert ops.calls[-1] == ("frame", {"frame_id": "f1"})

        fill = runner.invoke(
            app,
            ["free", "fill", "--ref", "e2", "--text", "答案", "--json"],
        )
        assert fill.exit_code == 0, fill.stdout
        assert ops.calls[-1] == ("fill", {"ref": "e2", "text": "答案"})

        press = runner.invoke(app, ["free", "press", "--key", "Enter", "--json"])
        assert press.exit_code == 0, press.stdout
        assert ops.calls[-1] == ("press", {"key": "Enter"})

        wait = runner.invoke(
            app,
            ["free", "wait", "--text", "完成", "--timeout-ms", "500", "--json"],
        )
        assert wait.exit_code == 0, wait.stdout
        assert ops.calls[-1] == (
            "wait",
            {"text": "完成", "timeout_ms": 500},
        )

        closed = runner.invoke(app, ["free", "close", "--json"])
        assert closed.exit_code == 0, closed.stdout
        assert json.loads(closed.stdout) == {
            "ok": True,
            "open": False,
            "closed": True,
            "session_id": _SESSION_ID,
        }
        watcher.join(timeout=5)
        assert read_session_state(paths) is None
    finally:
        server.request_stop()
        thread.join(timeout=3)
        server.close()


def test_free_human_open_close_wording_on_missing_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    closed = runner.invoke(app, ["free", "close"])
    assert closed.exit_code == 0
    assert "没有活动的自由模式会话" in closed.stdout
