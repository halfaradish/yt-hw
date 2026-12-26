"""On-disk state for the free-mode session sharing the default login profile.

The state file is a local control-plane file only: it is never part of the
default attempt ledger and it holds the per-session loopback token which is
not printed to stdout.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from yt_hw.config import DataPaths

PRIVATE_FILE_MODE = 0o600


class FreeSessionState(BaseModel):
    """Identity and control endpoint of one live free-mode session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str
    pid: int
    port: int
    token: str
    started_at: str
    session_dir: str
    profile_dir: str
    base_url: str


def utc_now_iso() -> str:
    """Return a UTC timestamp with millisecond precision and a trailing Z."""

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_session_id() -> str:
    """Return a sortable, filesystem-safe session identifier."""

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(4)}"


def read_session_state(paths: DataPaths) -> FreeSessionState | None:
    """Read the active-session pointer, or ``None`` when absent or unreadable."""

    path = paths.free_session_file
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return None
    try:
        return FreeSessionState.model_validate_json(raw)
    except ValueError:
        return None


def write_session_state(paths: DataPaths, state: FreeSessionState) -> None:
    """Atomically publish the session pointer with a user-private file mode."""

    target = paths.free_session_file
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{state.session_id}.tmp")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        PRIVATE_FILE_MODE,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(state.model_dump_json())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        with contextlib.suppress(OSError):
            os.chmod(target, PRIVATE_FILE_MODE)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def clear_session_state(paths: DataPaths, session_id: str | None = None) -> bool:
    """Remove the pointer when it belongs to ``session_id`` (or any session)."""

    state = read_session_state(paths)
    if state is None:
        return False
    if session_id is not None and state.session_id != session_id:
        return False
    try:
        paths.free_session_file.unlink()
    except FileNotFoundError:
        return False
    return True


def discard_invalid_session_state(paths: DataPaths) -> None:
    """Remove an unparsable pointer file; live state is left alone."""

    path = paths.free_session_file
    if not path.exists():
        return
    if read_session_state(paths) is None:
        with contextlib.suppress(OSError):
            path.unlink()


def free_session_artifacts(session_dir: Path) -> Path:
    """Return the screenshot directory inside a session workspace."""

    return session_dir / "screenshots"
