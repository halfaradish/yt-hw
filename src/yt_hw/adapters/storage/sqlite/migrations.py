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

SCHEMA_VERSION = 4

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


_SCHEMA_V2: tuple[str, ...] = (
    """
    CREATE TABLE library_courses (
        classroom_id TEXT PRIMARY KEY,
        course_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE library_chapters (
        classroom_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        title TEXT NOT NULL,
        position INTEGER NOT NULL CHECK (position >= 1),
        is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (classroom_id, chapter_id)
    )
    """,
    """
    CREATE INDEX idx_library_chapters_current
        ON library_chapters (classroom_id, is_current, position)
    """,
    """
    CREATE TABLE library_nodes (
        classroom_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        parent_id TEXT,
        chapter_id TEXT NOT NULL,
        chapter_title TEXT NOT NULL,
        chapter_position INTEGER NOT NULL CHECK (chapter_position >= 1),
        position INTEGER NOT NULL CHECK (position >= 1),
        position_path TEXT NOT NULL,
        depth INTEGER NOT NULL CHECK (depth >= 1),
        title TEXT NOT NULL,
        leaf_type INTEGER,
        leafinfo_id TEXT,
        kind TEXT NOT NULL,
        node_json TEXT NOT NULL,
        leaf_raw_sha TEXT,
        leaf_info_error TEXT,
        is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
        synced_at TEXT NOT NULL,
        PRIMARY KEY (classroom_id, node_id)
    )
    """,
    """
    CREATE INDEX idx_library_nodes_current
        ON library_nodes (classroom_id, is_current, chapter_position, position_path)
    """,
    """
    CREATE TABLE library_materials (
        material_id TEXT PRIMARY KEY,
        classroom_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        raw_sha TEXT NOT NULL,
        metadata_json TEXT NOT NULL,
        extraction_status TEXT NOT NULL,
        extraction_error TEXT,
        extraction_version TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_materials_course
        ON library_materials (classroom_id, node_id)
    """,
    """
    CREATE TABLE library_assets (
        asset_id TEXT PRIMARY KEY,
        material_id TEXT NOT NULL REFERENCES library_materials(material_id) ON DELETE CASCADE,
        classroom_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
        page_number INTEGER,
        label TEXT,
        declared_type TEXT,
        source_host TEXT NOT NULL,
        source_fingerprint TEXT NOT NULL,
        expected_size INTEGER,
        status TEXT NOT NULL,
        blob_sha TEXT,
        media_type TEXT,
        size_bytes INTEGER,
        error_code TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_assets_material
        ON library_assets (material_id, kind, ordinal)
    """,
    """
    CREATE TABLE library_documents (
        document_id TEXT PRIMARY KEY,
        material_id TEXT NOT NULL REFERENCES library_materials(material_id) ON DELETE CASCADE,
        classroom_id TEXT NOT NULL,
        asset_id TEXT,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
        locator TEXT NOT NULL,
        title TEXT NOT NULL,
        page_number INTEGER,
        text_content TEXT NOT NULL,
        text_sha TEXT NOT NULL,
        extractor TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_documents_material
        ON library_documents (material_id, asset_id, ordinal)
    """,
    """
    CREATE INDEX idx_library_documents_course
        ON library_documents (classroom_id, material_id, ordinal)
    """,
    """
    CREATE TABLE library_syncs (
        sync_id TEXT PRIMARY KEY,
        classroom_id TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL,
        status TEXT NOT NULL,
        chapter_raw_sha TEXT,
        metrics_json TEXT NOT NULL,
        error TEXT
    )
    """,
    """
    CREATE INDEX idx_library_syncs_course
        ON library_syncs (classroom_id, finished_at)
    """,
)


def _migrate_to_v2(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_V2:
        conn.execute(statement)


_SCHEMA_V3: tuple[str, ...] = (
    """
    CREATE TABLE library_exercises (
        exercise_key TEXT PRIMARY KEY,
        classroom_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        exercise_id TEXT NOT NULL,
        sku_id TEXT NOT NULL,
        title TEXT NOT NULL,
        raw_sha TEXT NOT NULL,
        problem_count INTEGER NOT NULL CHECK (problem_count >= 0),
        objective_count INTEGER NOT NULL CHECK (objective_count >= 0),
        official_key_count INTEGER NOT NULL CHECK (official_key_count >= 0),
        revealed_key_count INTEGER NOT NULL CHECK (revealed_key_count >= 0),
        missing_key_count INTEGER NOT NULL CHECK (missing_key_count >= 0),
        subjective_count INTEGER NOT NULL CHECK (subjective_count >= 0),
        unknown_count INTEGER NOT NULL CHECK (unknown_count >= 0),
        malformed_key_count INTEGER NOT NULL CHECK (malformed_key_count >= 0),
        extractor_version TEXT NOT NULL,
        observed_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_exercises_course
        ON library_exercises (classroom_id, node_id)
    """,
    """
    CREATE TABLE library_answer_evidence (
        evidence_id TEXT PRIMARY KEY,
        exercise_key TEXT NOT NULL,
        problem_id TEXT NOT NULL,
        answer_status TEXT NOT NULL,
        official_key_json TEXT NOT NULL,
        raw_sha TEXT NOT NULL,
        extractor_version TEXT NOT NULL,
        observed_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_answer_evidence_exercise
        ON library_answer_evidence (exercise_key, problem_id, evidence_id)
    """,
    """
    CREATE TRIGGER library_answer_evidence_append_only_update
        BEFORE UPDATE ON library_answer_evidence
        BEGIN
            SELECT RAISE(ABORT, 'library answer evidence is append-only');
        END
    """,
    """
    CREATE TRIGGER library_answer_evidence_append_only_delete
        BEFORE DELETE ON library_answer_evidence
        BEGIN
            SELECT RAISE(ABORT, 'library answer evidence is append-only');
        END
    """,
    """
    CREATE TABLE library_exercise_problems (
        exercise_key TEXT NOT NULL REFERENCES library_exercises(exercise_key) ON DELETE CASCADE,
        problem_id TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
        problem_index INTEGER NOT NULL CHECK (problem_index >= 1),
        problem_type TEXT NOT NULL,
        raw_type TEXT,
        type_text TEXT NOT NULL,
        score REAL,
        prompt TEXT NOT NULL,
        options_json TEXT NOT NULL,
        blanks_json TEXT NOT NULL,
        max_attempts INTEGER,
        attempts_used INTEGER,
        is_right INTEGER CHECK (is_right IN (0, 1)),
        is_show_answer INTEGER CHECK (is_show_answer IN (0, 1)),
        answer_status TEXT NOT NULL,
        official_key_kind TEXT,
        official_key_json TEXT,
        official_evidence_id TEXT REFERENCES library_answer_evidence(evidence_id),
        history_json TEXT NOT NULL,
        PRIMARY KEY (exercise_key, problem_id)
    )
    """,
    """
    CREATE INDEX idx_library_exercise_problems_order
        ON library_exercise_problems (exercise_key, ordinal, problem_id)
    """,
)


def _migrate_to_v3(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_V3:
        conn.execute(statement)


_SCHEMA_V4: tuple[str, ...] = (
    """
    ALTER TABLE library_exercise_problems
        ADD COLUMN text_decoded INTEGER NOT NULL DEFAULT 0 CHECK (text_decoded IN (0, 1))
    """,
    """
    ALTER TABLE library_exercise_problems
        ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]'
    """,
    """
    CREATE TABLE library_exercise_assets (
        asset_id TEXT PRIMARY KEY,
        exercise_key TEXT NOT NULL REFERENCES library_exercises(exercise_key) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
        source_host TEXT NOT NULL,
        source_fingerprint TEXT NOT NULL,
        status TEXT NOT NULL,
        blob_sha TEXT,
        media_type TEXT,
        size_bytes INTEGER CHECK (size_bytes IS NULL OR size_bytes >= 0),
        error_code TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_exercise_assets_exercise
        ON library_exercise_assets (exercise_key, kind, ordinal, asset_id)
    """,
    """
    CREATE TABLE library_exercise_snapshots (
        snapshot_id TEXT PRIMARY KEY,
        snapshot_sha TEXT NOT NULL,
        exercise_key TEXT NOT NULL REFERENCES library_exercises(exercise_key),
        classroom_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        exercise_title TEXT NOT NULL,
        raw_sha TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        extractor_version TEXT NOT NULL,
        problem_count INTEGER NOT NULL CHECK (problem_count >= 0),
        right_count INTEGER NOT NULL CHECK (right_count >= 0),
        wrong_count INTEGER NOT NULL CHECK (wrong_count >= 0),
        unresolved_count INTEGER NOT NULL CHECK (unresolved_count >= 0),
        problems_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_exercise_snapshots_exercise
        ON library_exercise_snapshots (exercise_key, observed_at, snapshot_id)
    """,
    """
    CREATE INDEX idx_library_exercise_snapshots_course
        ON library_exercise_snapshots (classroom_id, observed_at, snapshot_id)
    """,
    """
    CREATE TRIGGER library_exercise_snapshots_append_only_update
        BEFORE UPDATE ON library_exercise_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'library exercise snapshots are append-only');
        END
    """,
    """
    CREATE TRIGGER library_exercise_snapshots_append_only_delete
        BEFORE DELETE ON library_exercise_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'library exercise snapshots are append-only');
        END
    """,
    """
    CREATE TABLE library_recall_attempts (
        attempt_id TEXT PRIMARY KEY,
        review_id TEXT NOT NULL,
        classroom_id TEXT NOT NULL,
        exercise_key TEXT NOT NULL REFERENCES library_exercises(exercise_key),
        problem_id TEXT NOT NULL,
        answered_at TEXT NOT NULL,
        response_json TEXT NOT NULL,
        is_correct INTEGER NOT NULL CHECK (is_correct IN (0, 1)),
        official_evidence_id TEXT NOT NULL REFERENCES library_answer_evidence(evidence_id),
        grader_version TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX idx_library_recall_attempts_review
        ON library_recall_attempts (review_id, answered_at, attempt_id)
    """,
    """
    CREATE INDEX idx_library_recall_attempts_course
        ON library_recall_attempts (classroom_id, answered_at, attempt_id)
    """,
    """
    CREATE TRIGGER library_recall_attempts_append_only_update
        BEFORE UPDATE ON library_recall_attempts
        BEGIN
            SELECT RAISE(ABORT, 'library recall attempts are append-only');
        END
    """,
    """
    CREATE TRIGGER library_recall_attempts_append_only_delete
        BEFORE DELETE ON library_recall_attempts
        BEGIN
            SELECT RAISE(ABORT, 'library recall attempts are append-only');
        END
    """,
)


def _migrate_to_v4(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_V4:
        conn.execute(statement)


# Forward-only registry: key N upgrades a database from N-1 to N. Append new
# entries when the schema evolves; never edit or remove a released migration.
MIGRATIONS: Mapping[int, Migration] = {
    1: _migrate_to_v1,
    2: _migrate_to_v2,
    3: _migrate_to_v3,
    4: _migrate_to_v4,
}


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
