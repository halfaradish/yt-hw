from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from yt_hw.adapters.profile_lock import (
    ProfileLockInfo,
    acquire_profile_lock,
    inspect_profile_lock,
    process_exists,
    profile_in_use_message,
    profile_lock_path,
)
from yt_hw.domain.errors import ProfileInUseError, SessionUnavailable


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    assert process_exists(child.pid) is False
    return child.pid


def _write_lock_file(path: Path, *, pid: int, owner: str = "default", token: str = "old") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": pid,
                "owner": owner,
                "session_id": None,
                "started_at": "2026-12-26T00:00:00.000Z",
                "token": token,
            }
        ),
        encoding="utf-8",
    )


def test_acquire_inspect_conflict_and_release(tmp_path: Path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    path = profile_lock_path(profile_dir)
    assert path == tmp_path / "chrome-profile.lock"
    assert inspect_profile_lock(profile_dir) is None

    lock = acquire_profile_lock(profile_dir, owner="default")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == 1
        assert data["pid"] == os.getpid()
        assert data["owner"] == "default"
        assert data["session_id"] is None
        assert data["token"]
        assert data["started_at"].endswith("Z")

        info = inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.pid == os.getpid()
        assert info.owner == "default"
        assert info.token == data["token"]

        with pytest.raises(ProfileInUseError, match="默认模式") as exc_info:
            acquire_profile_lock(profile_dir, owner="free", session_id="sid-next")
        assert "等待该命令结束" in str(exc_info.value)
        assert "yt-hw free open" in str(exc_info.value)
        assert issubclass(ProfileInUseError, SessionUnavailable)
        assert isinstance(exc_info.value, SessionUnavailable)
    finally:
        lock.release()

    assert not path.exists()
    assert inspect_profile_lock(profile_dir) is None

    free_lock = acquire_profile_lock(profile_dir, owner="free", session_id="sid-123")
    try:
        info = inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.owner == "free"
        assert info.session_id == "sid-123"
        with pytest.raises(ProfileInUseError, match="自由模式") as exc_info:
            acquire_profile_lock(profile_dir, owner="default")
        assert "sid-123" in str(exc_info.value)
        assert "yt-hw free close" in str(exc_info.value)
        assert "自由模式 Chrome 窗口" in str(exc_info.value)
    finally:
        free_lock.release()
    assert inspect_profile_lock(profile_dir) is None
    # release is idempotent
    free_lock.release()


def test_release_does_not_remove_a_foreign_lock(tmp_path: Path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    lock = acquire_profile_lock(profile_dir, owner="default")
    path = lock.path
    _write_lock_file(path, pid=os.getpid(), token="someone-else")
    try:
        lock.release()
        assert path.exists()
        info = inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.token == "someone-else"
    finally:
        path.unlink(missing_ok=True)


def test_stale_lock_with_dead_owner_is_replaced(tmp_path: Path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    path = profile_lock_path(profile_dir)
    dead_pid = _dead_pid()
    _write_lock_file(path, pid=dead_pid, owner="free", token="stale-token")

    assert inspect_profile_lock(profile_dir) is None

    lock = acquire_profile_lock(profile_dir, owner="default")
    try:
        info = inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.pid == os.getpid()
        assert info.token != "stale-token"
    finally:
        lock.release()


def test_stale_malformed_lock_is_removed(tmp_path: Path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    path = profile_lock_path(profile_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    old = time.time() - 30
    os.utime(path, (old, old))

    lock = acquire_profile_lock(profile_dir, owner="free", session_id="sid-fresh")
    try:
        info = inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.owner == "free"
        assert info.session_id == "sid-fresh"
    finally:
        lock.release()


def test_invalid_lock_records_are_not_treated_as_live(tmp_path: Path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    path = profile_lock_path(profile_dir)
    for invalid in (
        "[]",
        '{"pid": true, "owner": "default", "token": "x"}',
        '{"pid": 1, "owner": "", "token": "x"}',
        '{"pid": 1, "owner": "default", "token": ""}',
        "not json",
    ):
        path.write_text(invalid, encoding="utf-8")
        assert inspect_profile_lock(profile_dir) is None


def test_conflict_message_for_unknown_owner() -> None:
    info = ProfileLockInfo(
        pid=42,
        owner="future-mode",
        session_id=None,
        started_at=None,
        token="x",
    )
    message = profile_in_use_message(info)
    assert "另一个 yt-hw 进程" in message
    assert "42" in message
