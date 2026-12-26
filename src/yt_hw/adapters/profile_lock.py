"""Cross-process lock for the shared Chrome login profile.

Default mode and free mode now use the same persistent Chrome user-data-dir
(``YT_HW_HOME/chrome-profile``). Chromium cannot safely open that directory from
two processes at once, and letting an unrestricted free-mode page session
overlap a bounded default-mode run would mix cookies and account state. Every
``BrowserSession`` therefore holds this lock for its whole lifetime and reports
a clear, actionable conflict message when another live session owns it.

The lock is an atomically created JSON file next to the profile directory. It
records the owning PID, mode (``default``/``free``), timestamp and a random
token. A dead owner's file is stale and replaced after checking process
liveness; a live owner is never displaced.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from yt_hw.domain.errors import ProfileInUseError

ProfileOwner = Literal["default", "free"]

_LOCK_VERSION = 1
_FRESH_LOCK_GRACE_S = 1.0
_RETRY_DELAY_S = 0.05
_CREATE_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class ProfileLockInfo:
    """Metadata of one acquired browser-profile lock."""

    pid: int
    owner: str
    session_id: str | None
    started_at: str | None
    token: str


def profile_lock_path(profile_dir: Path) -> Path:
    """Return the lock file next to ``profile_dir`` (e.g. chrome-profile.lock)."""

    return profile_dir.with_name(f"{profile_dir.name}.lock")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _windows_process_exists(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE: enough to wait on the
    # process object of a same-user session without any terminate right.
    query_and_synchronize = 0x1000 | 0x00100000
    # ``WinDLL``/``get_last_error`` only exist on Windows; resolving them through
    # ``getattr`` keeps cross-platform type checking working without unused
    # ``type: ignore`` markers on Windows.
    win_dll: Any = getattr(ctypes, "WinDLL")  # noqa: B009 - Windows-only API
    get_last_error: Any = getattr(ctypes, "get_last_error")  # noqa: B009 - Windows-only API
    kernel32: Any = win_dll("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for_single_object.restype = wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    handle: Any = open_process(query_and_synchronize, False, pid)
    if not handle:
        # ERROR_ACCESS_DENIED means the process exists but belongs to a more
        # privileged context; never steal a live owner's lock in that case.
        return bool(get_last_error() == 5)
    try:
        # Only WAIT_OBJECT_0 (0) proves the process object is signaled/exited;
        # a timeout or any unexpected wait result stays conservative (alive).
        # This also avoids confusing a real exit code 259 with STILL_ACTIVE.
        return bool(wait_for_single_object(handle, 0) != 0)
    finally:
        close_handle(handle)


def process_exists(pid: int) -> bool:
    """Return whether a local process with ``pid`` is still running.

    On Windows this uses a query/synchronize handle, never ``os.kill(pid, 0)``
    (which would terminate the process).
    """

    if pid <= 0:
        return False
    if os.name == "nt":
        return _windows_process_exists(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def profile_in_use_message(info: ProfileLockInfo) -> str:
    """Build a user-facing Chinese conflict hint for either mode."""

    if info.owner == "free":
        session = f"（会话 {info.session_id}）" if info.session_id else ""
        return (
            f"登录 profile 正被自由模式{session}占用（PID {info.pid}）。"
            "请先运行 `yt-hw free close`，或关闭自由模式浏览器窗口后再试。"
        )
    if info.owner == "default":
        return (
            f"登录 profile 正被默认模式占用（PID {info.pid}）。"
            "请等待该命令结束或关闭登录窗口后，再运行 `yt-hw free open`。"
        )
    return (
        f"登录 profile 正被另一个 yt-hw 进程占用（PID {info.pid}）。"
        "请等待它结束或关闭对应浏览器窗口后再试。"
    )


def _parse_info(raw: str) -> ProfileLockInfo | None:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    owner = data.get("owner")
    token = data.get("token")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if not isinstance(owner, str) or not owner:
        return None
    if not isinstance(token, str) or not token:
        return None
    session_id = data.get("session_id")
    started_at = data.get("started_at")
    return ProfileLockInfo(
        pid=pid,
        owner=owner,
        session_id=session_id if isinstance(session_id, str) else None,
        started_at=started_at if isinstance(started_at, str) else None,
        token=token,
    )


def inspect_profile_lock(profile_dir: Path) -> ProfileLockInfo | None:
    """Return live lock metadata without modifying the lock file."""

    try:
        raw = profile_lock_path(profile_dir).read_text(encoding="utf-8")
    except OSError:
        return None
    info = _parse_info(raw)
    if info is None or not process_exists(info.pid):
        return None
    return info


def _remove_if_unchanged(path: Path, raw: str) -> None:
    try:
        if path.read_text(encoding="utf-8") != raw:
            return
    except OSError:
        return
    with contextlib.suppress(OSError):
        path.unlink()


def _resolve_existing_lock(path: Path) -> ProfileLockInfo | None:
    """Return live owner info, or remove a stale lock and return None."""

    deadline = time.monotonic() + _FRESH_LOCK_GRACE_S
    while True:
        try:
            raw: str | None = path.read_text(encoding="utf-8")
            stat_result = path.stat()
        except FileNotFoundError:
            return None
        except OSError:
            raw = None
            stat_result = None
        info = _parse_info(raw) if raw is not None else None
        if info is not None:
            if process_exists(info.pid):
                return info
            if raw is not None:
                _remove_if_unchanged(path, raw)
            else:
                with contextlib.suppress(OSError):
                    path.unlink()
            return None
        # A missing/invalid body can be a lock that another process just
        # created and has not finished writing yet. Give it a short grace
        # period before treating it as stale.
        age = time.time() - stat_result.st_mtime if stat_result is not None else _FRESH_LOCK_GRACE_S
        if age < _FRESH_LOCK_GRACE_S and time.monotonic() < deadline:
            time.sleep(_RETRY_DELAY_S)
            continue
        if raw is not None:
            _remove_if_unchanged(path, raw)
        else:
            with contextlib.suppress(OSError):
                path.unlink()
        return None


@dataclass(slots=True)
class ProfileLock:
    """An acquired lock; ``release`` only removes the file if still ours."""

    path: Path
    info: ProfileLockInfo
    _released: bool = False

    @property
    def owner(self) -> str:
        return self.info.owner

    @property
    def pid(self) -> int:
        return self.info.pid

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return
        current = _parse_info(raw)
        if current is None or current.token != self.info.token:
            return
        with contextlib.suppress(OSError):
            self.path.unlink()


def acquire_profile_lock(
    profile_dir: Path,
    *,
    owner: ProfileOwner,
    session_id: str | None = None,
) -> ProfileLock:
    """Acquire the exclusive lock for ``profile_dir`` or raise ProfileInUseError."""

    path = profile_lock_path(profile_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    info = ProfileLockInfo(
        pid=os.getpid(),
        owner=owner,
        session_id=session_id if owner == "free" else None,
        started_at=_utc_now_iso(),
        token=secrets.token_hex(16),
    )
    payload = json.dumps(
        {
            "version": _LOCK_VERSION,
            "pid": info.pid,
            "owner": info.owner,
            "session_id": info.session_id,
            "started_at": info.started_at,
            "token": info.token,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    for _ in range(_CREATE_ATTEMPTS):
        try:
            descriptor = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            conflict = _resolve_existing_lock(path)
            if conflict is not None:
                raise ProfileInUseError(profile_in_use_message(conflict)) from None
            continue
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            with contextlib.suppress(OSError):
                path.unlink()
            raise
        return ProfileLock(path=path, info=info)
    raise ProfileInUseError(
        "登录 profile 正被另一个 yt-hw 进程占用或锁文件暂时不可读；"
        f"请稍后重试，或检查锁文件：{path}"
    )
