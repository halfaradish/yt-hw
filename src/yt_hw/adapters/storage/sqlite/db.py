"""SQLite connection setup, explicit transactions and value helpers."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from yt_hw.adapters.storage.sqlite.migrations import migrate
from yt_hw.domain.errors import StorageError


def time_key(value: datetime) -> str:
    """Return a UTC timestamp text key that sorts chronologically.

    Naive timestamps are interpreted as UTC. Stored domain payloads keep their
    original representation; this helper is only for SQL ordering columns.
    """

    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def encode_json(payload: object) -> str:
    """Serialize a JSON-compatible value deterministically."""

    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def connect(path: Path) -> sqlite3.Connection:
    """Open ``path`` in WAL mode with foreign keys enforced and schema migrated."""

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        # Check and migrate before switching journal mode so a newer,
        # unsupported database is rejected without being touched.
        migrate(conn)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a write transaction with explicit commit and rollback."""

    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as exc:
        raise StorageError(f"cannot start SQLite transaction: {exc}") from exc
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise
    else:
        try:
            conn.execute("COMMIT")
        except sqlite3.Error:
            if conn.in_transaction:
                with suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
            raise
