"""Client-side lifecycle and loopback RPC for free-mode sessions."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from yt_hw.adapters.free.state import (
    FreeSessionState,
    clear_session_state,
    discard_invalid_session_state,
    new_session_id,
    read_session_state,
    utc_now_iso,
)
from yt_hw.adapters.profile_lock import (
    inspect_profile_lock,
    process_exists,
    profile_in_use_message,
)
from yt_hw.config import AppConfig, DataPaths, ensure_writable_state_dir
from yt_hw.domain.errors import FreeModeError

_TOKEN_HEADER = "X-YT-HW-Free-Token"
_STATUS_TIMEOUT_S = 2.0
_ACTION_TIMEOUT_S = 150.0
_OPEN_TIMEOUT_S = 60.0
_CLOSE_WAIT_S = 15.0
_LOG_TAIL_CHARS = 1200
_FAILURE_SCAN_BYTES = 65536


def _post_rpc(
    port: int,
    token: str,
    op: str,
    args: Mapping[str, Any],
    *,
    timeout_s: float,
) -> dict[str, Any]:
    body = json.dumps({"op": op, "args": dict(args)}, ensure_ascii=False).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        connection.request(
            "POST",
            "/rpc",
            body=body,
            headers={
                "Content-Type": "application/json",
                _TOKEN_HEADER: token,
            },
        )
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()
    try:
        payload: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FreeModeError(
            f"自由模式控制通道返回了无法解析的响应（HTTP {response.status}）"
        ) from exc
    if not isinstance(payload, dict):
        raise FreeModeError("自由模式控制通道返回了非对象响应")
    if response.status != 200 and payload.get("ok") is not False:
        raise FreeModeError(f"自由模式控制通道返回 HTTP {response.status}")
    return payload


def _error_message(payload: Mapping[str, Any]) -> str:
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message:
            return message
    return "未知错误"


def _summary(state: FreeSessionState, *, already_open: bool) -> dict[str, Any]:
    return {
        "ok": True,
        "open": True,
        "already_open": already_open,
        "session_id": state.session_id,
        "started_at": state.started_at,
        "session_dir": state.session_dir,
        "profile_dir": state.profile_dir,
    }


def _log_tail(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            offset = max(0, size - _LOG_TAIL_CHARS)
            handle.seek(offset)
            raw = handle.read(_LOG_TAIL_CHARS)
    except OSError:
        return "（无法读取会话日志）"
    if offset > 0:
        # The tail is sliced by bytes; never start decoding in the middle of a
        # multi-byte UTF-8 character (that produced garbled Chinese log lines).
        while raw and (raw[0] & 0xC0) == 0x80:
            raw = raw[1:]
    text = raw.decode("utf-8", errors="replace").rstrip("\ufffd").strip()
    text = " ".join(text.split())
    return text[-_LOG_TAIL_CHARS:] or "（日志为空）"


def _failure_summary(path: Path, session_id: str) -> str:
    """Return the broker's concise failure line instead of a raw traceback."""

    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            offset = max(0, size - _FAILURE_SCAN_BYTES)
            handle.seek(offset)
            raw = handle.read()
    except OSError:
        return "（无法读取会话日志）"
    if offset > 0:
        while raw and (raw[0] & 0xC0) == 0x80:
            raw = raw[1:]
    text = raw.decode("utf-8", errors="replace").rstrip("\ufffd")
    marker = f"session {session_id} failed: "
    summary = ""
    for line in text.splitlines():
        stripped = line.strip()
        if marker in stripped:
            summary = stripped.split(marker, 1)[1].strip()
    if not summary:
        return _log_tail(path)
    return " ".join(summary.split())[-_LOG_TAIL_CHARS:] or "（日志为空）"


def _make_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)


def _spawn_broker(config: AppConfig, session_id: str) -> subprocess.Popen[bytes]:
    paths = config.paths
    command = [
        sys.executable,
        "-m",
        "yt_hw.adapters.free.broker",
        "--home",
        str(paths.home),
        "--session-id",
        session_id,
        "--base-url",
        config.base_url,
        "--channel",
        config.browser_channel,
    ]
    log_path = paths.free_broker_log
    with log_path.open("ab") as log_handle:
        log_handle.write(
            f"\n--- free session {session_id} requested at {utc_now_iso()} ---\n".encode()
        )
        log_handle.flush()
        try:
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
                return subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    cwd=str(paths.home),
                    creationflags=creationflags,
                )
            return subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                cwd=str(paths.home),
                start_new_session=True,
            )
        except OSError as exc:
            raise FreeModeError(f"无法启动自由模式会话进程：{exc}；完整日志：{log_path}") from exc


def open_free_session(config: AppConfig, *, timeout_s: float = _OPEN_TIMEOUT_S) -> dict[str, Any]:
    """Start (or reuse) the dedicated visible browser session for free mode."""

    paths = config.paths
    # Fail fast before creating any free-mode files or spawning a browser when
    # the state directory cannot be written (read-only/not a directory).
    ensure_writable_state_dir(paths)
    _make_private_dir(paths.free_dir)
    _make_private_dir(paths.free_sessions_dir)

    existing = read_session_state(paths)
    if existing is not None:
        if process_exists(existing.pid):
            return _summary(existing, already_open=True)
        clear_session_state(paths, existing.session_id)
    else:
        discard_invalid_session_state(paths)

    # Free mode shares the default Chrome profile. Fail before spawning a
    # broker if a live default-mode command (or another free session) already
    # holds its lock; the broker would repeat this check defensively.
    conflict = inspect_profile_lock(paths.browser_profile_dir)
    if conflict is not None:
        raise FreeModeError(profile_in_use_message(conflict))

    session_id = new_session_id()
    session_dir = paths.free_sessions_dir / session_id
    _make_private_dir(session_dir)
    process = _spawn_broker(config, session_id)

    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            state = read_session_state(paths)
            # Do not compare state.pid with process.pid: on Windows a venv
            # python.exe can be a launcher whose child runs the broker.
            if state is not None and state.session_id == session_id:
                return _summary(state, already_open=False)
            return_code = process.poll()
            if return_code is not None:
                summary = _failure_summary(paths.free_broker_log, session_id).rstrip("。；; ")
                raise FreeModeError(
                    f"自由模式会话启动失败（退出码 {return_code}）：{summary}；"
                    f"完整日志：{paths.free_broker_log}"
                )
            time.sleep(0.2)
        raise FreeModeError(
            f"启动自由模式会话超时（{timeout_s:.0f} 秒）；完整日志：{paths.free_broker_log}"
        )
    except BaseException:
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.terminate()
            with contextlib.suppress(Exception):
                process.wait(timeout=5)
        clear_session_state(paths, session_id)
        raise


def call_free_operation(paths: DataPaths, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """Send one page operation to the live session and return its envelope."""

    state = read_session_state(paths)
    if state is None:
        discard_invalid_session_state(paths)
        raise FreeModeError("没有活动的自由模式会话；请先运行 yt-hw free open")
    if not process_exists(state.pid):
        clear_session_state(paths, state.session_id)
        raise FreeModeError("自由模式会话已结束；请重新运行 yt-hw free open")
    try:
        payload = _post_rpc(state.port, state.token, op, args, timeout_s=_ACTION_TIMEOUT_S)
    except FreeModeError:
        raise
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise FreeModeError(
            "无法连接自由模式会话（可能已关闭或正在启动）；"
            "请运行 yt-hw free status 或重新运行 yt-hw free open"
        ) from exc
    if payload.get("ok") is not True:
        raise FreeModeError(_error_message(payload))
    return payload


def free_session_status(paths: DataPaths) -> dict[str, Any]:
    """Report whether a session is live without letting a busy page look closed."""

    state = read_session_state(paths)
    if state is None:
        discard_invalid_session_state(paths)
        return {"ok": True, "open": False}
    if not process_exists(state.pid):
        clear_session_state(paths, state.session_id)
        return {"ok": True, "open": False, "stale": True}
    live: dict[str, Any] = {
        "ok": True,
        "open": True,
        "session_id": state.session_id,
        "started_at": state.started_at,
    }
    try:
        payload = _post_rpc(state.port, state.token, "status", {}, timeout_s=_STATUS_TIMEOUT_S)
    except (OSError, http.client.HTTPException, TimeoutError, FreeModeError):
        return {**live, "busy": True}
    if payload.get("ok") is not True:
        return {**live, "busy": True}
    url = payload.get("url")
    if isinstance(url, str) and url:
        live["url"] = url
    return live


def close_free_session(paths: DataPaths) -> dict[str, Any]:
    """Ask a live session to close, then wait until its pointer disappears."""

    state = read_session_state(paths)
    if state is None:
        discard_invalid_session_state(paths)
        return {"ok": True, "open": False, "closed": False}
    if not process_exists(state.pid):
        clear_session_state(paths, state.session_id)
        return {"ok": True, "open": False, "closed": False, "stale": True}
    try:
        payload = _post_rpc(state.port, state.token, "close", {}, timeout_s=_ACTION_TIMEOUT_S)
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise FreeModeError(
            "关闭自由模式会话失败：无法连接会话进程；"
            "请稍后运行 yt-hw free status，或在浏览器窗口手动关闭它"
        ) from exc
    if payload.get("ok") is not True:
        raise FreeModeError(f"关闭自由模式会话失败：{_error_message(payload)}")

    deadline = time.monotonic() + _CLOSE_WAIT_S
    while time.monotonic() < deadline:
        current = read_session_state(paths)
        if current is None or current.session_id != state.session_id:
            return {
                "ok": True,
                "open": False,
                "closed": True,
                "session_id": state.session_id,
            }
        time.sleep(0.1)
    raise FreeModeError(
        f"已发送关闭请求，但会话 {state.session_id} 未在 {_CLOSE_WAIT_S:.0f} 秒内结束；"
        "请稍后运行 yt-hw free status，或手动关闭浏览器窗口"
    )
