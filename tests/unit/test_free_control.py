from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from yt_hw.adapters.free import broker as free_broker
from yt_hw.adapters.free import client as free_client
from yt_hw.adapters.free.client import (
    call_free_operation,
    close_free_session,
    free_session_status,
    open_free_session,
)
from yt_hw.adapters.free.server import FreeControlServer
from yt_hw.adapters.free.state import (
    FreeSessionState,
    clear_session_state,
    read_session_state,
    write_session_state,
)
from yt_hw.adapters.profile_lock import acquire_profile_lock
from yt_hw.config import AppConfig, DataPaths, load_config
from yt_hw.domain.errors import FreeModeError

_TOKEN = "test-session-token"
_SESSION_ID = "sid-fake"


class FakeOps:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.alive = True

    def dispatch(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append((op, dict(args)))
        if op == "status":
            return {
                "ok": True,
                "open": True,
                "session_id": _SESSION_ID,
                "url": "https://example.invalid/page",
            }
        if op == "fail":
            return {"ok": False, "error": {"type": "FreeModeError", "message": "boom"}}
        return {"ok": True, "op": op, "args": dict(args)}

    def is_alive(self) -> bool:
        return self.alive


class RunningServer:
    def __init__(self, ops: FakeOps, *, token: str = _TOKEN, session_id: str = _SESSION_ID) -> None:
        self.ops = ops
        self.server = FreeControlServer(ops, token=token, session_id=session_id)
        self.thread = threading.Thread(target=self.server.serve, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server.port

    def stop(self) -> None:
        self.server.request_stop()
        self.thread.join(timeout=3)
        self.server.close()


def _raw_post(
    port: int,
    payload: object,
    *,
    token: str | None = _TOKEN,
    origin: str | None = None,
    path: str = "/rpc",
    raw_body: bytes | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-YT-HW-Free-Token"] = token
    if origin is not None:
        headers["Origin"] = origin
    body = raw_body if raw_body is not None else json.dumps(payload).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()
    return response.status, json.loads(raw.decode("utf-8"))


def _write_state(
    paths: DataPaths,
    port: int,
    *,
    token: str = _TOKEN,
    session_id: str = _SESSION_ID,
    pid: int | None = None,
) -> FreeSessionState:
    state = FreeSessionState(
        session_id=session_id,
        pid=pid if pid is not None else os.getpid(),
        port=port,
        token=token,
        started_at="2026-12-26T00:00:00.000Z",
        session_dir=str(paths.free_sessions_dir / session_id),
        profile_dir=str(paths.browser_profile_dir),
        base_url="https://www.yuketang.cn",
    )
    write_session_state(paths, state)
    return state


def test_control_server_requires_token_and_rejects_web_origins() -> None:
    running = RunningServer(FakeOps())
    try:
        status, body = _raw_post(running.port, {"op": "snapshot", "args": {}})
        assert status == 200
        assert body["ok"] is True
        assert running.ops.calls == [("snapshot", {})]

        status, body = _raw_post(running.port, {"op": "snapshot", "args": {}}, token=None)
        assert status == 403
        assert body["ok"] is False
        assert body["error"]["type"] == "AuthError"

        status, body = _raw_post(running.port, {"op": "snapshot", "args": {}}, token="wrong")
        assert status == 403
        assert running.ops.calls == [("snapshot", {})]

        status, body = _raw_post(
            running.port,
            {"op": "snapshot", "args": {}},
            origin="https://evil.example",
        )
        assert status == 403
        assert body["error"]["type"] == "AuthError"
        assert running.ops.calls == [("snapshot", {})]
    finally:
        running.stop()


def test_control_server_rejects_bad_requests() -> None:
    running = RunningServer(FakeOps())
    try:
        status, body = _raw_post(running.port, {}, raw_body=b"{not json")
        assert status == 400
        assert body["ok"] is False

        status, body = _raw_post(running.port, ["not", "an", "object"])
        assert status == 400
        assert body["ok"] is False

        status, body = _raw_post(running.port, {"op": "snapshot", "args": []})
        assert status == 400
        assert body["ok"] is False

        status, body = _raw_post(running.port, {"op": "", "args": {}})
        assert status == 400

        status, body = _raw_post(running.port, {"op": "snapshot", "args": {}}, path="/other")
        assert status == 404
        assert running.ops.calls == []
    finally:
        running.stop()


def test_control_server_close_stops_serving_without_dispatch() -> None:
    running = RunningServer(FakeOps())
    try:
        status, body = _raw_post(running.port, {"op": "close", "args": {}})
        assert status == 200
        assert body == {"ok": True, "closing": True, "session_id": _SESSION_ID}
        running.thread.join(timeout=3)
        assert not running.thread.is_alive()
        assert running.ops.calls == []
    finally:
        running.stop()


def test_control_server_stops_when_driver_is_no_longer_alive() -> None:
    ops = FakeOps()
    running = RunningServer(ops)
    try:
        ops.alive = False
        deadline = time.monotonic() + 3
        while running.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not running.thread.is_alive()
    finally:
        running.stop()


def test_open_matches_launcher_and_broker_pids_by_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config: AppConfig = load_config({}, home_override=tmp_path)
    spawned: list[str] = []

    class FakeLauncher:
        # On Windows a venv python.exe launcher can have a different PID than
        # the actual broker process that writes session.json.
        pid = 999_999

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            raise AssertionError("successful open must not terminate the broker")

        def wait(self, timeout: float | None = None) -> int:
            raise AssertionError("successful open must not wait on the broker")

    def fake_spawn(config: AppConfig, session_id: str) -> Any:
        spawned.append(session_id)
        paths = config.paths
        write_session_state(
            paths,
            FreeSessionState(
                session_id=session_id,
                pid=os.getpid(),  # differs from FakeLauncher.pid on purpose
                port=12345,
                token="not-printed-token",
                started_at="2026-12-26T00:00:00.000Z",
                session_dir=str(paths.free_sessions_dir / session_id),
                profile_dir=str(paths.browser_profile_dir),
                base_url=config.base_url,
            ),
        )
        return FakeLauncher()

    monkeypatch.setattr(free_client, "_spawn_broker", fake_spawn)
    try:
        first = open_free_session(config, timeout_s=2)
        assert first["ok"] is True
        assert first["open"] is True
        assert first["already_open"] is False
        assert first["session_id"] == spawned[0]
        assert "token" not in json.dumps(first)
        assert "not-printed-token" not in json.dumps(first)

        second = open_free_session(config, timeout_s=2)
        assert second["ok"] is True
        assert second["already_open"] is True
        assert second["session_id"] == first["session_id"]
        assert spawned == [first["session_id"]]
    finally:
        clear_session_state(config.paths)


def test_open_reports_default_mode_profile_conflict_before_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config: AppConfig = load_config({}, home_override=tmp_path)
    lock = acquire_profile_lock(config.paths.browser_profile_dir, owner="default")

    def fail_spawn(config: AppConfig, session_id: str) -> Any:
        raise AssertionError("open must not spawn a broker while profile is locked")

    monkeypatch.setattr(free_client, "_spawn_broker", fail_spawn)
    try:
        with pytest.raises(FreeModeError, match="默认模式") as exc_info:
            open_free_session(config, timeout_s=0.2)
        assert "等待该命令结束" in str(exc_info.value)
        assert "yt-hw free open" in str(exc_info.value)
        assert read_session_state(config.paths) is None
    finally:
        lock.release()


def test_broker_uses_shared_default_profile_and_free_lock_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    class FakeBrowser:
        def __init__(
            self,
            profile_dir: Path,
            base_url: str,
            *,
            headless: bool,
            channel: str,
            lock_owner: str = "default",
            lock_session_id: str | None = None,
        ) -> None:
            calls.append(
                {
                    "profile_dir": profile_dir,
                    "base_url": base_url,
                    "headless": headless,
                    "channel": channel,
                    "lock_owner": lock_owner,
                    "lock_session_id": lock_session_id,
                }
            )

        def start(self) -> None:
            raise RuntimeError("stop before launching Chrome in this unit test")

        def close(self) -> None:
            return None

    monkeypatch.setattr(free_broker, "BrowserSession", FakeBrowser)
    exit_code = free_broker.run_broker(
        home=tmp_path,
        session_id="sid-broker-unit",
        base_url="https://www.yuketang.cn",
        channel="chrome",
    )
    assert exit_code == 1
    assert calls == [
        {
            "profile_dir": tmp_path / "chrome-profile",
            "base_url": "https://www.yuketang.cn",
            "headless": False,
            "channel": "chrome",
            "lock_owner": "free",
            "lock_session_id": "sid-broker-unit",
        }
    ]
    assert read_session_state(DataPaths(home=tmp_path)) is None


def test_open_reports_unmanaged_free_lock_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config: AppConfig = load_config({}, home_override=tmp_path)
    lock = acquire_profile_lock(
        config.paths.browser_profile_dir, owner="free", session_id="sid-ghost"
    )

    def fail_spawn(config: AppConfig, session_id: str) -> Any:
        raise AssertionError("open must not spawn a broker while profile is locked")

    monkeypatch.setattr(free_client, "_spawn_broker", fail_spawn)
    try:
        with pytest.raises(FreeModeError, match="自由模式") as exc_info:
            open_free_session(config, timeout_s=0.2)
        assert "sid-ghost" in str(exc_info.value)
        assert "yt-hw free close" in str(exc_info.value)
    finally:
        lock.release()


def test_call_free_operation_without_session_is_actionable(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    with pytest.raises(FreeModeError, match="没有活动的自由模式会话"):
        call_free_operation(paths, "snapshot", {})

    status = free_session_status(paths)
    assert status == {"ok": True, "open": False}
    closed = close_free_session(paths)
    assert closed == {"ok": True, "open": False, "closed": False}


def test_client_round_trip_status_operation_and_error(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    running = RunningServer(FakeOps())
    _write_state(paths, running.port)
    try:
        status = free_session_status(paths)
        assert status["open"] is True
        assert status["session_id"] == _SESSION_ID
        assert status["url"] == "https://example.invalid/page"

        result = call_free_operation(paths, "snapshot", {})
        assert result == {"ok": True, "op": "snapshot", "args": {}}

        with pytest.raises(FreeModeError, match="boom"):
            call_free_operation(paths, "fail", {})
    finally:
        running.stop()


def test_client_reports_busy_when_status_times_out(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    gate = threading.Event()

    class BlockingOps(FakeOps):
        def dispatch(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
            if op == "slow":
                gate.wait(timeout=10)
                return {"ok": True, "done": True}
            return super().dispatch(op, args)

    running = RunningServer(BlockingOps())
    _write_state(paths, running.port)
    try:
        slow_result: list[dict[str, Any]] = []
        worker = threading.Thread(
            target=lambda: slow_result.append(call_free_operation(paths, "slow", {})),
            daemon=True,
        )
        worker.start()
        time.sleep(0.1)
        status = free_session_status(paths)
        assert status["open"] is True
        assert status.get("busy") is True
        gate.set()
        worker.join(timeout=5)
        assert slow_result == [{"ok": True, "done": True}]
    finally:
        gate.set()
        running.stop()


def test_close_session_waits_for_pointer_cleanup(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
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
        result = close_free_session(paths)
        assert result == {
            "ok": True,
            "open": False,
            "closed": True,
            "session_id": _SESSION_ID,
        }
        assert read_session_state(paths) is None
        assert ops.calls == []
        watcher.join(timeout=5)
        assert thread.is_alive() is False
    finally:
        server.request_stop()
        thread.join(timeout=3)
        server.close()


def test_stale_state_is_detected_using_process_liveness(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    paths.free_session_file.parent.mkdir(parents=True, exist_ok=True)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    _write_state(paths, 9, pid=child.pid)

    status = free_session_status(paths)
    assert status == {"ok": True, "open": False, "stale": True}
    assert read_session_state(paths) is None

    _write_state(paths, 9, pid=child.pid)
    with pytest.raises(FreeModeError, match="已结束"):
        call_free_operation(paths, "snapshot", {})
    assert read_session_state(paths) is None


def test_log_tail_does_not_start_mid_utf8_character(tmp_path: Path) -> None:
    path = tmp_path / "free-broker.log"
    prefix = b"a" * 1199
    suffix = b"x" * 1189
    payload = prefix + "启动失败".encode() + suffix
    assert len(payload) == 2400
    path.write_bytes(payload)

    tail = free_client._log_tail(path)

    assert "\ufffd" not in tail
    assert tail.startswith("动失败")


def test_failure_summary_prefers_concise_broker_line(tmp_path: Path) -> None:
    path = tmp_path / "free-broker.log"
    path.write_text(
        "--- free session old requested at 2026-01-01T00:00:00Z ---\n"
        "Traceback (most recent call last):\n"
        '  File "broker.py", line 51, in run_broker\n'
        "[yt-hw free] session old failed: RuntimeError: old failure\n"
        "--- free session new requested at 2026-01-01T00:01:00Z ---\n"
        "Traceback (most recent call last):\n"
        '  File "broker.py", line 51, in run_broker\n'
        "[yt-hw free] session new failed: "
        "BrowserResolutionError: 无法启动专用浏览器会话；已设置 YT_HW_BROWSER_CHANNEL=chrome。\n",
        encoding="utf-8",
    )

    summary = free_client._failure_summary(path, "new")

    assert summary == (
        "BrowserResolutionError: 无法启动专用浏览器会话；已设置 YT_HW_BROWSER_CHANNEL=chrome。"
    )
    assert "Traceback" not in summary
    assert "old failure" not in summary
