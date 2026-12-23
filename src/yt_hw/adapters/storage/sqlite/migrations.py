"""Versioned SQLite schema and forward-only migration registry.

The schema version lives in ``PRAGMA user_version``. A brand-new database starts
at version 0 and receives every migration up to :data:`SCHEMA_VERSION`; an
existing database with a version newer than this build supports is rejected
without being modified.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import suppress

from yt_hw.domain.errors import StorageError

Migration = Callable[[sqlite3.Connection], None]

SCHEMA_VERSION = 1

_SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE settings (
        setting_key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE exercises (
        leaf_id TEXT PRIMARY KEY,
        leaf_json TEXT NOT NULL,
        raw_hash TEXT NOT NULL,
        font_hash TEXT,
        decode_version TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE problems (
        problem_id TEXT PRIMARY KEY,
        leaf_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
        problem_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_problems_leaf_current
        ON problems (leaf_id, is_current, position)
    """,
    """
    CREATE TABLE snapshots (
        id TEXT PRIMARY KEY,
        problem_id TEXT NOT NULL,
        leaf_id TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        snapshot_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_snapshots_problem_observed
        ON snapshots (problem_id, observed_at)
    """,
    """
    CREATE TABLE proposals (
        id TEXT PRIMARY KEY,
        problem_id TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        proposal_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_proposals_problem_created
        ON proposals (problem_id, created_at)
    """,
    """
    CREATE INDEX idx_proposals_created
        ON proposals (created_at)
    """,
    """
    CREATE TABLE confirmations (
        id TEXT PRIMARY KEY,
        problem_id TEXT NOT NULL,
        proposal_id TEXT NOT NULL,
        answers_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        confirmation_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_confirmations_lookup
        ON confirmations (problem_id, answers_hash, created_at)
    """,
    """
    CREATE TABLE attempts (
        id TEXT PRIMARY KEY,
        problem_id TEXT NOT NULL,
        leaf_id TEXT NOT NULL,
        proposal_id TEXT NOT NULL,
        snapshot_before_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        payload_hash TEXT NOT NULL,
        status TEXT NOT NULL
            CHECK (status IN ('prepared', 'responded', 'unknown', 'settled')),
        started_at TEXT NOT NULL,
        responded_at TEXT,
        http_status INTEGER,
        response_blob_sha TEXT,
        error TEXT,
        retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
        attempt_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_attempts_status_started
        ON attempts (status, started_at)
    """,
    """
    CREATE TABLE outcomes (
        attempt_id TEXT PRIMARY KEY,
        classification TEXT NOT NULL,
        created_at TEXT NOT NULL,
        outcome_json TEXT NOT NULL,
        FOREIGN KEY (attempt_id) REFERENCES attempts (id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE INDEX idx_outcomes_created
        ON outcomes (created_at)
    """,
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        entity_id TEXT,
        problem_id TEXT,
        leaf_id TEXT,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_events_kind
        ON events (kind, id)
    """,
    # Append-only ledger tables: snapshots, proposals and outcomes can only be
    # inserted. Corrections are new rows, never in-place rewrites.
    """
    CREATE TRIGGER snapshots_append_only_update
        BEFORE UPDATE ON snapshots
        BEGIN
            SELECT RAISE(ABORT, 'snapshots are append-only');
        END
    """,
    """
    CREATE TRIGGER snapshots_append_only_delete
        BEFORE DELETE ON snapshots
        BEGIN
            SELECT RAISE(ABORT, 'snapshots are append-only');
        END
    """,
    """
    CREATE TRIGGER proposals_append_only_update
        BEFORE UPDATE ON proposals
        BEGIN
            SELECT RAISE(ABORT, 'proposals are append-only');
        END
    """,
    """
    CREATE TRIGGER proposals_append_only_delete
        BEFORE DELETE ON proposals
        BEGIN
            SELECT RAISE(ABORT, 'proposals are append-only');
        END
    """,
    """
    CREATE TRIGGER outcomes_append_only_update
        BEFORE UPDATE ON outcomes
        BEGIN
            SELECT RAISE(ABORT, 'outcomes are append-only');
        END
    """,
    """
    CREATE TRIGGER outcomes_append_only_delete
        BEFORE DELETE ON outcomes
        BEGIN
            SELECT RAISE(ABORT, 'outcomes are append-only');
        END
    """,
)


def _migrate_to_v1(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_V1:
        conn.execute(statement)


# Forward-only registry: key N upgrades a database from N-1 to N. Append new
# entries when the schema evolves; never edit or remove a released migration.
MIGRATIONS: Mapping[int, Migration] = {1: _migrate_to_v1}


def get_user_version(conn: sqlite3.Connection) -> int:
    """Read ``PRAGMA user_version`` from an open connection."""

    row = conn.execute("PRAGMA user_version").fetchone()
    if row is None:
        raise StorageError("cannot read SQLite schema version")
    return int(row[0])


def _rollback_quietly(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        return
    with suppress(sqlite3.Error):
        conn.execute("ROLLBACK")


def migrate(
    conn: sqlite3.Connection,
    *,
    migrations: Mapping[int, Migration] = MIGRATIONS,
    target: int = SCHEMA_VERSION,
) -> None:
    """Bring ``conn`` up to ``target`` or fail clearly without partial upgrades."""

    version = get_user_version(conn)
    if version > target:
        raise StorageError(
            f"database schema version {version} is newer than supported version {target}; "
            "upgrade yt-hw or use a different database file"
        )
    if version < 0:
        raise StorageError(f"database schema version {version} is invalid")

    for next_version in range(version + 1, target + 1):
        migration = migrations.get(next_version)
        if migration is None:
            raise StorageError(
                f"no migration registered for database schema version {next_version}"
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            migration(conn)
            # PRAGMA values cannot be bound; next_version is a validated int.
            conn.execute(f"PRAGMA user_version = {next_version:d}")
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback_quietly(conn)
            raise StorageError(
                f"failed to migrate database to schema version {next_version}: {exc}"
            ) from exc
        except BaseException:
            _rollback_quietly(conn)
            raise
