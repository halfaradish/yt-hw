"""SQLite persistence for the read-only course-library archive."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Self, cast

from pydantic import BaseModel, JsonValue, ValidationError

from yt_hw.adapters.storage.sqlite.db import connect, encode_json, time_key, transaction
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.library import (
    LibraryAnswerEvidence,
    LibraryAnswerKeyStatus,
    LibraryAsset,
    LibraryAssetKind,
    LibraryAssetStatus,
    LibraryChapter,
    LibraryDocument,
    LibraryExercise,
    LibraryExerciseAsset,
    LibraryExerciseProblem,
    LibraryExerciseSnapshot,
    LibraryExtractionStatus,
    LibraryMaterial,
    LibraryMaterialKind,
    LibraryNode,
    LibraryNodeKind,
    LibraryOfficialKey,
    LibraryProblemType,
    LibraryRecallAttempt,
    LibrarySyncRecord,
)


def _dump(model: BaseModel) -> str:
    return encode_json(model.model_dump(mode="json"))


def _load[ModelT: BaseModel](model_type: type[ModelT], text: str, label: str) -> ModelT:
    try:
        raw: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StorageError(f"corrupt SQLite row for {label}: invalid JSON") from exc
    try:
        return model_type.model_validate(raw)
    except ValidationError as exc:
        raise StorageError(f"corrupt SQLite row for {label}: {exc}") from exc


@contextmanager
def _errors(action: str) -> Iterator[None]:
    try:
        yield
    except StorageError:
        raise
    except sqlite3.Error as exc:
        raise StorageError(f"{action}: {exc}") from exc


@contextmanager
def _write(conn: sqlite3.Connection, action: str) -> Iterator[sqlite3.Connection]:
    try:
        with transaction(conn) as tx:
            yield tx
    except StorageError:
        raise
    except sqlite3.Error as exc:
        raise StorageError(f"{action}: {exc}") from exc


class SqliteLibraryStore:
    """Local normalized library views backed by the shared SQLite file."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._conn = connect(self._path)

    @property
    def path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def get_setting(self, key: str) -> dict[str, JsonValue] | None:
        with _errors("load setting"):
            row = self._conn.execute(
                "SELECT value_json FROM settings WHERE setting_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        try:
            value: object = json.loads(cast(str, row["value_json"]))
        except json.JSONDecodeError as exc:
            raise StorageError(f"corrupt SQLite row for setting {key!r}: invalid JSON") from exc
        if not isinstance(value, dict):
            raise StorageError(f"corrupt SQLite row for setting {key!r}: expected a JSON object")
        return cast("dict[str, JsonValue]", value)

    # ------------------------------------------------------------------ courses

    def save_course(self, course: CourseSummary, now: datetime) -> None:
        with _write(self._conn, "save library course") as conn:
            conn.execute(
                """
                INSERT INTO library_courses (classroom_id, course_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(classroom_id) DO UPDATE SET
                    course_json = excluded.course_json,
                    updated_at = excluded.updated_at
                """,
                (course.classroom_id, _dump(course), time_key(now)),
            )

    def get_course(self, classroom_id: str) -> CourseSummary | None:
        with _errors("load library course"):
            row = self._conn.execute(
                "SELECT course_json FROM library_courses WHERE classroom_id = ?",
                (classroom_id,),
            ).fetchone()
        if row is None:
            return None
        return _load(CourseSummary, cast(str, row["course_json"]), "library course")

    # ----------------------------------------------------------------- Learntree

    def replace_tree(
        self,
        classroom_id: str,
        chapters: tuple[LibraryChapter, ...],
        nodes: tuple[LibraryNode, ...],
        now: datetime,
    ) -> None:
        stamp = time_key(now)
        with _write(self._conn, "replace library tree") as conn:
            conn.execute(
                "UPDATE library_chapters SET is_current = 0 WHERE classroom_id = ?",
                (classroom_id,),
            )
            conn.execute(
                "UPDATE library_nodes SET is_current = 0 WHERE classroom_id = ?",
                (classroom_id,),
            )
            for chapter in chapters:
                conn.execute(
                    """
                    INSERT INTO library_chapters
                        (classroom_id, chapter_id, title, position, is_current, updated_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(classroom_id, chapter_id) DO UPDATE SET
                        title = excluded.title,
                        position = excluded.position,
                        is_current = 1,
                        updated_at = excluded.updated_at
                    """,
                    (
                        classroom_id,
                        chapter.chapter_id,
                        chapter.title,
                        chapter.position,
                        stamp,
                    ),
                )
            for node in nodes:
                path_key = ".".join(f"{step:08d}" for step in node.position_path)
                conn.execute(
                    """
                    INSERT INTO library_nodes (
                        classroom_id, node_id, parent_id, chapter_id, chapter_title,
                        chapter_position, position, position_path, depth, title,
                        leaf_type, leafinfo_id, kind, node_json, leaf_raw_sha,
                        leaf_info_error, is_current, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(classroom_id, node_id) DO UPDATE SET
                        parent_id = excluded.parent_id,
                        chapter_id = excluded.chapter_id,
                        chapter_title = excluded.chapter_title,
                        chapter_position = excluded.chapter_position,
                        position = excluded.position,
                        position_path = excluded.position_path,
                        depth = excluded.depth,
                        title = excluded.title,
                        leaf_type = excluded.leaf_type,
                        leafinfo_id = excluded.leafinfo_id,
                        kind = excluded.kind,
                        node_json = excluded.node_json,
                        leaf_raw_sha = NULL,
                        leaf_info_error = NULL,
                        is_current = 1,
                        synced_at = excluded.synced_at
                    """,
                    (
                        classroom_id,
                        node.node_id,
                        node.parent_id,
                        node.chapter_id,
                        node.chapter_title,
                        node.chapter_position,
                        node.position,
                        path_key,
                        node.depth,
                        node.title,
                        node.leaf_type,
                        node.leafinfo_id,
                        node.kind.value,
                        encode_json(node.source),
                        node.leaf_raw_sha,
                        node.leaf_info_error,
                        stamp,
                    ),
                )

    def get_chapters(self, classroom_id: str) -> list[LibraryChapter]:
        with _errors("list library chapters"):
            rows = self._conn.execute(
                """
                SELECT chapter_id, title, position
                FROM library_chapters
                WHERE classroom_id = ? AND is_current = 1
                ORDER BY position, chapter_id
                """,
                (classroom_id,),
            ).fetchall()
        return [
            LibraryChapter(
                chapter_id=str(row["chapter_id"]),
                title=str(row["title"]),
                position=int(row["position"]),
            )
            for row in rows
        ]

    def get_last_synced_at(self, classroom_id: str) -> datetime | None:
        with _errors("read library sync time"):
            row = self._conn.execute(
                """
                SELECT MAX(stamp) AS stamp FROM (
                    SELECT MAX(updated_at) AS stamp FROM library_chapters
                    WHERE classroom_id = ? AND is_current = 1
                    UNION ALL
                    SELECT MAX(synced_at) AS stamp FROM library_nodes
                    WHERE classroom_id = ? AND is_current = 1
                    UNION ALL
                    SELECT MAX(finished_at) AS stamp FROM library_syncs
                    WHERE classroom_id = ? AND status IN ('completed', 'partial')
                )
                """,
                (classroom_id, classroom_id, classroom_id),
            ).fetchone()
        if row is None or row["stamp"] is None:
            return None
        try:
            return datetime.fromisoformat(str(row["stamp"]))
        except ValueError as exc:
            raise StorageError("corrupt library sync timestamp") from exc

    @staticmethod
    def _node_from_row(row: sqlite3.Row) -> LibraryNode:
        try:
            source: object = json.loads(str(row["node_json"]))
        except json.JSONDecodeError as exc:
            raise StorageError("corrupt SQLite row for library node: invalid source JSON") from exc
        if not isinstance(source, dict):
            raise StorageError("corrupt SQLite row for library node: source must be an object")
        path = tuple(int(part) for part in str(row["position_path"]).split(".") if part)
        try:
            return LibraryNode(
                node_id=str(row["node_id"]),
                parent_id=cast("str | None", row["parent_id"]),
                chapter_id=str(row["chapter_id"]),
                chapter_title=str(row["chapter_title"]),
                chapter_position=int(row["chapter_position"]),
                position=int(row["position"]),
                position_path=path,
                depth=int(row["depth"]),
                title=str(row["title"]),
                leaf_type=cast("int | None", row["leaf_type"]),
                leafinfo_id=cast("str | None", row["leafinfo_id"]),
                kind=LibraryNodeKind(str(row["kind"])),
                leaf_raw_sha=cast("str | None", row["leaf_raw_sha"]),
                leaf_info_error=cast("str | None", row["leaf_info_error"]),
                is_current=bool(row["is_current"]),
                source=source,
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library node: {exc}") from exc

    def list_nodes(self, classroom_id: str) -> list[LibraryNode]:
        with _errors("list library nodes"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_nodes
                WHERE classroom_id = ? AND is_current = 1
                ORDER BY chapter_position, position_path, node_id
                """,
                (classroom_id,),
            ).fetchall()
        return [self._node_from_row(row) for row in rows]

    def update_node_leaf(
        self,
        classroom_id: str,
        node_id: str,
        *,
        leaf_raw_sha: str | None,
        leaf_info_error: str | None,
        now: datetime,
    ) -> None:
        with _write(self._conn, "update library leaf metadata") as conn:
            cursor = conn.execute(
                """
                UPDATE library_nodes
                SET leaf_raw_sha = ?, leaf_info_error = ?, synced_at = ?
                WHERE classroom_id = ? AND node_id = ? AND is_current = 1
                """,
                (leaf_raw_sha, leaf_info_error, time_key(now), classroom_id, node_id),
            )
            if cursor.rowcount != 1:
                raise StorageError(
                    f"cannot update library leaf {node_id!r}: no current node in course"
                )

    # ---------------------------------------------------------------- materials

    def save_material_plan(
        self,
        material: LibraryMaterial,
        assets: list[LibraryAsset],
    ) -> None:
        with _write(self._conn, "save library material plan") as conn:
            existing_row = conn.execute(
                "SELECT * FROM library_materials WHERE material_id = ?",
                (material.material_id,),
            ).fetchone()
            existing = self._material_from_row(existing_row) if existing_row is not None else None
            keep_extraction = (
                existing is not None
                and existing.kind is material.kind
                and existing.metadata.get("content_sha", existing.raw_sha)
                == material.metadata.get("content_sha", material.raw_sha)
            )
            if keep_extraction and existing is not None:
                material = material.model_copy(
                    update={
                        "extraction_status": existing.extraction_status,
                        "extraction_error": existing.extraction_error,
                        "extraction_version": existing.extraction_version,
                    }
                )
            elif existing is not None:
                # The normalized content changed: stale search hits must not
                # outlive the extraction version they were derived from.
                conn.execute(
                    "DELETE FROM library_documents WHERE material_id = ?",
                    (material.material_id,),
                )
            conn.execute(
                """
                INSERT INTO library_materials (
                    material_id, classroom_id, node_id, kind, title, raw_sha,
                    metadata_json, extraction_status, extraction_error,
                    extraction_version, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(material_id) DO UPDATE SET
                    classroom_id = excluded.classroom_id,
                    node_id = excluded.node_id,
                    kind = excluded.kind,
                    title = excluded.title,
                    raw_sha = excluded.raw_sha,
                    metadata_json = excluded.metadata_json,
                    extraction_status = excluded.extraction_status,
                    extraction_error = excluded.extraction_error,
                    extraction_version = excluded.extraction_version,
                    updated_at = excluded.updated_at
                """,
                (
                    material.material_id,
                    material.classroom_id,
                    material.node_id,
                    material.kind.value,
                    material.title,
                    material.raw_sha,
                    encode_json(material.metadata),
                    material.extraction_status.value,
                    material.extraction_error,
                    material.extraction_version,
                    time_key(material.updated_at),
                ),
            )
            old_assets = {
                str(row["asset_id"]): self._asset_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM library_assets WHERE material_id = ?",
                    (material.material_id,),
                ).fetchall()
            }
            keep_ids: list[str] = []
            for asset in assets:
                keep_ids.append(asset.asset_id)
                old = old_assets.get(asset.asset_id)
                if (
                    old is not None
                    and old.source_fingerprint == asset.source_fingerprint
                    and old.status is LibraryAssetStatus.READY
                    and old.blob_sha is not None
                ):
                    asset = asset.model_copy(
                        update={
                            "status": old.status,
                            "blob_sha": old.blob_sha,
                            "media_type": old.media_type,
                            "size_bytes": old.size_bytes,
                            "error_code": None,
                        }
                    )
                self._upsert_asset(conn, asset)
            placeholders = ",".join("?" for _ in keep_ids)
            if keep_ids:
                conn.execute(
                    f"""
                    DELETE FROM library_assets
                    WHERE material_id = ? AND asset_id NOT IN ({placeholders})
                    """,
                    (material.material_id, *keep_ids),
                )
            else:
                conn.execute(
                    "DELETE FROM library_assets WHERE material_id = ?",
                    (material.material_id,),
                )

    def _upsert_asset(self, conn: sqlite3.Connection, asset: LibraryAsset) -> None:
        conn.execute(
            """
            INSERT INTO library_assets (
                asset_id, material_id, classroom_id, node_id, kind, ordinal,
                page_number, label, declared_type, source_host, source_fingerprint,
                expected_size, status, blob_sha, media_type, size_bytes, error_code,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(asset_id) DO UPDATE SET
                material_id = excluded.material_id,
                classroom_id = excluded.classroom_id,
                node_id = excluded.node_id,
                kind = excluded.kind,
                ordinal = excluded.ordinal,
                page_number = excluded.page_number,
                label = excluded.label,
                declared_type = excluded.declared_type,
                source_host = excluded.source_host,
                source_fingerprint = excluded.source_fingerprint,
                expected_size = excluded.expected_size,
                status = excluded.status,
                blob_sha = excluded.blob_sha,
                media_type = excluded.media_type,
                size_bytes = excluded.size_bytes,
                error_code = excluded.error_code,
                updated_at = excluded.updated_at
            """,
            (
                asset.asset_id,
                asset.material_id,
                asset.classroom_id,
                asset.node_id,
                asset.kind.value,
                asset.ordinal,
                asset.page_number,
                asset.label,
                asset.declared_type,
                asset.source_host,
                asset.source_fingerprint,
                asset.expected_size,
                asset.status.value,
                asset.blob_sha,
                asset.media_type,
                asset.size_bytes,
                asset.error_code,
                time_key(asset.updated_at),
            ),
        )

    @staticmethod
    def _material_from_row(row: sqlite3.Row) -> LibraryMaterial:
        try:
            metadata: object = json.loads(str(row["metadata_json"]))
        except json.JSONDecodeError as exc:
            raise StorageError("corrupt SQLite row for library material: invalid metadata") from exc
        if not isinstance(metadata, dict):
            raise StorageError("corrupt SQLite row for library material: metadata must be object")
        try:
            return LibraryMaterial(
                material_id=str(row["material_id"]),
                classroom_id=str(row["classroom_id"]),
                node_id=str(row["node_id"]),
                kind=LibraryMaterialKind(str(row["kind"])),
                title=str(row["title"]),
                raw_sha=str(row["raw_sha"]),
                metadata=metadata,
                extraction_status=LibraryExtractionStatus(str(row["extraction_status"])),
                extraction_error=cast("str | None", row["extraction_error"]),
                extraction_version=cast("str | None", row["extraction_version"]),
                updated_at=datetime.fromisoformat(str(row["updated_at"])),
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library material: {exc}") from exc

    @staticmethod
    def _asset_from_row(row: sqlite3.Row) -> LibraryAsset:
        try:
            return LibraryAsset(
                asset_id=str(row["asset_id"]),
                material_id=str(row["material_id"]),
                classroom_id=str(row["classroom_id"]),
                node_id=str(row["node_id"]),
                kind=LibraryAssetKind(str(row["kind"])),
                ordinal=int(row["ordinal"]),
                page_number=cast("int | None", row["page_number"]),
                label=cast("str | None", row["label"]),
                declared_type=cast("str | None", row["declared_type"]),
                source_host=str(row["source_host"]),
                source_fingerprint=str(row["source_fingerprint"]),
                expected_size=cast("int | None", row["expected_size"]),
                status=LibraryAssetStatus(str(row["status"])),
                blob_sha=cast("str | None", row["blob_sha"]),
                media_type=cast("str | None", row["media_type"]),
                size_bytes=cast("int | None", row["size_bytes"]),
                error_code=cast("str | None", row["error_code"]),
                updated_at=datetime.fromisoformat(str(row["updated_at"])),
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library asset: {exc}") from exc

    def list_materials(self, classroom_id: str) -> list[LibraryMaterial]:
        with _errors("list library materials"):
            rows = self._conn.execute(
                """
                SELECT m.* FROM library_materials m
                JOIN library_nodes n
                  ON n.classroom_id = m.classroom_id AND n.node_id = m.node_id
                WHERE m.classroom_id = ? AND n.is_current = 1
                ORDER BY n.chapter_position, n.position_path, m.material_id
                """,
                (classroom_id,),
            ).fetchall()
        return [self._material_from_row(row) for row in rows]

    def list_assets(self, material_id: str) -> list[LibraryAsset]:
        with _errors("list library assets"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_assets
                WHERE material_id = ?
                ORDER BY kind, ordinal, page_number, asset_id
                """,
                (material_id,),
            ).fetchall()
        return [self._asset_from_row(row) for row in rows]

    def update_asset(self, asset: LibraryAsset) -> None:
        with _write(self._conn, "update library asset") as conn:
            self._upsert_asset(conn, asset)

    # ---------------------------------------------------------------- documents

    @staticmethod
    def _document_from_row(row: sqlite3.Row) -> LibraryDocument:
        try:
            return LibraryDocument(
                document_id=str(row["document_id"]),
                material_id=str(row["material_id"]),
                classroom_id=str(row["classroom_id"]),
                asset_id=cast("str | None", row["asset_id"]),
                ordinal=int(row["ordinal"]),
                locator=str(row["locator"]),
                title=str(row["title"]),
                page_number=cast("int | None", row["page_number"]),
                text=str(row["text_content"]),
                text_sha=str(row["text_sha"]),
                extractor=str(row["extractor"]),
                created_at=datetime.fromisoformat(str(row["created_at"])),
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library document: {exc}") from exc

    def replace_documents(
        self,
        material_id: str,
        documents: list[LibraryDocument],
        *,
        status: LibraryExtractionStatus,
        error: str | None,
        version: str,
        now: datetime,
    ) -> None:
        stamp = time_key(now)
        with _write(self._conn, "replace library documents") as conn:
            cursor = conn.execute(
                """
                UPDATE library_materials
                SET extraction_status = ?, extraction_error = ?,
                    extraction_version = ?, updated_at = ?
                WHERE material_id = ?
                """,
                (status.value, error, version, stamp, material_id),
            )
            if cursor.rowcount != 1:
                raise StorageError(f"cannot save documents: unknown material {material_id!r}")
            conn.execute("DELETE FROM library_documents WHERE material_id = ?", (material_id,))
            for document in documents:
                conn.execute(
                    """
                    INSERT INTO library_documents (
                        document_id, material_id, classroom_id, asset_id, ordinal,
                        locator, title, page_number, text_content, text_sha,
                        extractor, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document.document_id,
                        document.material_id,
                        document.classroom_id,
                        document.asset_id,
                        document.ordinal,
                        document.locator,
                        document.title,
                        document.page_number,
                        document.text,
                        document.text_sha,
                        document.extractor,
                        stamp,
                    ),
                )

    def list_documents(self, material_id: str) -> list[LibraryDocument]:
        with _errors("list library documents"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_documents
                WHERE material_id = ?
                ORDER BY COALESCE(asset_id, ''), ordinal, document_id
                """,
                (material_id,),
            ).fetchall()
        return [self._document_from_row(row) for row in rows]

    def invalidate_extraction(
        self,
        material_id: str,
        *,
        now: datetime,
    ) -> None:
        """Drop derived text when a newly fetched resource changes the inputs."""

        stamp = time_key(now)
        with _write(self._conn, "invalidate library extraction") as conn:
            cursor = conn.execute(
                """
                UPDATE library_materials
                SET extraction_status = ?, extraction_error = NULL,
                    extraction_version = NULL, updated_at = ?
                WHERE material_id = ?
                """,
                (LibraryExtractionStatus.NOT_RUN.value, stamp, material_id),
            )
            if cursor.rowcount != 1:
                raise StorageError(
                    f"cannot invalidate extraction: unknown material {material_id!r}"
                )
            conn.execute(
                "DELETE FROM library_documents WHERE material_id = ?",
                (material_id,),
            )

    def list_course_documents(self, classroom_id: str) -> list[LibraryDocument]:
        with _errors("list course library documents"):
            rows = self._conn.execute(
                """
                SELECT d.* FROM library_documents d
                JOIN library_nodes n
                  ON n.classroom_id = d.classroom_id
                 AND n.node_id = (SELECT node_id FROM library_materials m
                                  WHERE m.material_id = d.material_id)
                WHERE d.classroom_id = ? AND n.is_current = 1
                ORDER BY n.chapter_position, n.position_path, d.material_id, d.ordinal
                """,
                (classroom_id,),
            ).fetchall()
        return [self._document_from_row(row) for row in rows]

    # --------------------------------------------------------- traditional exercises

    @staticmethod
    def _exercise_from_row(row: sqlite3.Row) -> LibraryExercise:
        try:
            return LibraryExercise(
                exercise_key=str(row["exercise_key"]),
                classroom_id=str(row["classroom_id"]),
                node_id=str(row["node_id"]),
                exercise_id=str(row["exercise_id"]),
                sku_id=str(row["sku_id"]),
                title=str(row["title"]),
                raw_sha=str(row["raw_sha"]),
                problem_count=int(row["problem_count"]),
                objective_count=int(row["objective_count"]),
                official_key_count=int(row["official_key_count"]),
                revealed_key_count=int(row["revealed_key_count"]),
                missing_key_count=int(row["missing_key_count"]),
                subjective_count=int(row["subjective_count"]),
                unknown_count=int(row["unknown_count"]),
                malformed_key_count=int(row["malformed_key_count"]),
                extractor_version=str(row["extractor_version"]),
                observed_at=datetime.fromisoformat(str(row["observed_at"])),
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library exercise: {exc}") from exc

    @staticmethod
    def _problem_from_row(row: sqlite3.Row) -> LibraryExerciseProblem:
        try:
            options_raw: object = json.loads(str(row["options_json"]))
            blanks_raw: object = json.loads(str(row["blanks_json"]))
            history_raw: object = json.loads(str(row["history_json"]))
            official_raw: object | None = (
                json.loads(str(row["official_key_json"]))
                if row["official_key_json"] is not None
                else None
            )
            return LibraryExerciseProblem.model_validate(
                {
                    "exercise_key": str(row["exercise_key"]),
                    "problem_id": str(row["problem_id"]),
                    "ordinal": int(row["ordinal"]),
                    "problem_index": int(row["problem_index"]),
                    "problem_type": LibraryProblemType(str(row["problem_type"])),
                    "raw_type": row["raw_type"],
                    "type_text": str(row["type_text"]),
                    "score": row["score"],
                    "prompt": str(row["prompt"]),
                    "options": options_raw,
                    "blanks": blanks_raw,
                    "max_attempts": row["max_attempts"],
                    "attempts_used": row["attempts_used"],
                    "is_right": (bool(row["is_right"]) if row["is_right"] is not None else None),
                    "is_show_answer": (
                        bool(row["is_show_answer"]) if row["is_show_answer"] is not None else None
                    ),
                    "answer_status": str(row["answer_status"]),
                    "official_key": official_raw,
                    "official_evidence_id": row["official_evidence_id"],
                    "attempt_history": history_raw,
                    "images": json.loads(str(row["images_json"])),
                    "text_decoded": bool(row["text_decoded"]),
                }
            )
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library exercise problem: {exc}") from exc

    @staticmethod
    def _evidence_from_row(row: sqlite3.Row) -> LibraryAnswerEvidence:
        try:
            key_raw: object = json.loads(str(row["official_key_json"]))
            key = LibraryOfficialKey.model_validate(key_raw)
            return LibraryAnswerEvidence(
                evidence_id=str(row["evidence_id"]),
                exercise_key=str(row["exercise_key"]),
                problem_id=str(row["problem_id"]),
                answer_status=LibraryAnswerKeyStatus(str(row["answer_status"])),
                official_key=key,
                raw_sha=str(row["raw_sha"]),
                extractor_version=str(row["extractor_version"]),
                observed_at=datetime.fromisoformat(str(row["observed_at"])),
            )
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library answer evidence: {exc}") from exc

    def replace_exercise(
        self,
        exercise: LibraryExercise,
        problems: list[LibraryExerciseProblem],
        evidence: list[LibraryAnswerEvidence],
    ) -> None:
        """Upsert the current review view; official evidence is append-only."""

        stamp = time_key(exercise.observed_at)
        with _write(self._conn, "replace library exercise") as conn:
            conn.execute(
                """
                INSERT INTO library_exercises (
                    exercise_key, classroom_id, node_id, exercise_id, sku_id, title,
                    raw_sha, problem_count, objective_count, official_key_count,
                    revealed_key_count, missing_key_count, subjective_count,
                    unknown_count, malformed_key_count, extractor_version, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exercise_key) DO UPDATE SET
                    classroom_id = excluded.classroom_id,
                    node_id = excluded.node_id,
                    exercise_id = excluded.exercise_id,
                    sku_id = excluded.sku_id,
                    title = excluded.title,
                    raw_sha = excluded.raw_sha,
                    problem_count = excluded.problem_count,
                    objective_count = excluded.objective_count,
                    official_key_count = excluded.official_key_count,
                    revealed_key_count = excluded.revealed_key_count,
                    missing_key_count = excluded.missing_key_count,
                    subjective_count = excluded.subjective_count,
                    unknown_count = excluded.unknown_count,
                    malformed_key_count = excluded.malformed_key_count,
                    extractor_version = excluded.extractor_version,
                    observed_at = excluded.observed_at
                """,
                (
                    exercise.exercise_key,
                    exercise.classroom_id,
                    exercise.node_id,
                    exercise.exercise_id,
                    exercise.sku_id,
                    exercise.title,
                    exercise.raw_sha,
                    exercise.problem_count,
                    exercise.objective_count,
                    exercise.official_key_count,
                    exercise.revealed_key_count,
                    exercise.missing_key_count,
                    exercise.subjective_count,
                    exercise.unknown_count,
                    exercise.malformed_key_count,
                    exercise.extractor_version,
                    stamp,
                ),
            )
            for item in evidence:
                conn.execute(
                    """
                    INSERT INTO library_answer_evidence (
                        evidence_id, exercise_key, problem_id, answer_status,
                        official_key_json, raw_sha, extractor_version, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(evidence_id) DO NOTHING
                    """,
                    (
                        item.evidence_id,
                        item.exercise_key,
                        item.problem_id,
                        item.answer_status.value,
                        _dump(item.official_key),
                        item.raw_sha,
                        item.extractor_version,
                        time_key(item.observed_at),
                    ),
                )
            conn.execute(
                "DELETE FROM library_exercise_problems WHERE exercise_key = ?",
                (exercise.exercise_key,),
            )
            for problem in problems:
                options = [option.model_dump(mode="json") for option in problem.options]
                blanks = [blank.model_dump(mode="json") for blank in problem.blanks]
                official = _dump(problem.official_key) if problem.official_key is not None else None
                conn.execute(
                    """
                    INSERT INTO library_exercise_problems (
                        exercise_key, problem_id, ordinal, problem_index, problem_type,
                        raw_type, type_text, score, prompt, options_json, blanks_json,
                        max_attempts, attempts_used, is_right, is_show_answer,
                        answer_status, official_key_kind, official_key_json,
                        official_evidence_id, history_json, text_decoded, images_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        problem.exercise_key,
                        problem.problem_id,
                        problem.ordinal,
                        problem.problem_index,
                        problem.problem_type.value,
                        problem.raw_type,
                        problem.type_text,
                        problem.score,
                        problem.prompt,
                        encode_json(options),
                        encode_json(blanks),
                        problem.max_attempts,
                        problem.attempts_used,
                        None if problem.is_right is None else int(problem.is_right),
                        (None if problem.is_show_answer is None else int(problem.is_show_answer)),
                        problem.answer_status.value,
                        (
                            problem.official_key.kind.value
                            if problem.official_key is not None
                            else None
                        ),
                        official,
                        problem.official_evidence_id,
                        _dump(problem.attempt_history),
                        int(problem.text_decoded),
                        encode_json([image.model_dump(mode="json") for image in problem.images]),
                    ),
                )

    def list_exercises(self, classroom_id: str) -> list[LibraryExercise]:
        with _errors("list library exercises"):
            rows = self._conn.execute(
                """
                SELECT e.* FROM library_exercises e
                JOIN library_nodes n
                  ON n.classroom_id = e.classroom_id AND n.node_id = e.node_id
                WHERE e.classroom_id = ? AND n.is_current = 1 AND n.kind = 'exercise'
                ORDER BY n.chapter_position, n.position_path, e.exercise_key
                """,
                (classroom_id,),
            ).fetchall()
        return [self._exercise_from_row(row) for row in rows]

    def list_exercise_problems(self, exercise_key: str) -> list[LibraryExerciseProblem]:
        with _errors("list library exercise problems"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_exercise_problems
                WHERE exercise_key = ?
                ORDER BY ordinal, problem_index, problem_id
                """,
                (exercise_key,),
            ).fetchall()
        return [self._problem_from_row(row) for row in rows]

    def list_answer_evidence(self, exercise_key: str) -> list[LibraryAnswerEvidence]:
        with _errors("list library answer evidence"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_answer_evidence
                WHERE exercise_key = ?
                ORDER BY problem_id, observed_at, evidence_id
                """,
                (exercise_key,),
            ).fetchall()
        return [self._evidence_from_row(row) for row in rows]

    @staticmethod
    def _exercise_asset_from_row(row: sqlite3.Row) -> LibraryExerciseAsset:
        try:
            return LibraryExerciseAsset(
                asset_id=str(row["asset_id"]),
                exercise_key=str(row["exercise_key"]),
                kind=LibraryAssetKind(str(row["kind"])),
                ordinal=int(row["ordinal"]),
                source_host=str(row["source_host"]),
                source_fingerprint=str(row["source_fingerprint"]),
                status=LibraryAssetStatus(str(row["status"])),
                blob_sha=row["blob_sha"],
                media_type=row["media_type"],
                size_bytes=row["size_bytes"],
                error_code=row["error_code"],
                updated_at=datetime.fromisoformat(str(row["updated_at"])),
            )
        except (ValueError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library exercise asset: {exc}") from exc

    def replace_exercise_assets(
        self,
        exercise_key: str,
        assets: list[LibraryExerciseAsset],
    ) -> None:
        """Replace one exercise's resource plan, preserving compatible ready blobs."""

        with _write(self._conn, "replace library exercise assets") as conn:
            old = {
                str(row["asset_id"]): self._exercise_asset_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM library_exercise_assets WHERE exercise_key = ?",
                    (exercise_key,),
                ).fetchall()
            }
            keep: list[str] = []
            for asset in assets:
                if asset.exercise_key != exercise_key:
                    raise StorageError("exercise asset does not belong to the exercise plan")
                keep.append(asset.asset_id)
                previous = old.get(asset.asset_id)
                if (
                    previous is not None
                    and previous.source_fingerprint == asset.source_fingerprint
                    and previous.status is LibraryAssetStatus.READY
                    and previous.blob_sha is not None
                ):
                    asset = asset.model_copy(
                        update={
                            "status": previous.status,
                            "blob_sha": previous.blob_sha,
                            "media_type": previous.media_type,
                            "size_bytes": previous.size_bytes,
                            "error_code": None,
                        }
                    )
                conn.execute(
                    """
                    INSERT INTO library_exercise_assets (
                        asset_id, exercise_key, kind, ordinal, source_host,
                        source_fingerprint, status, blob_sha, media_type,
                        size_bytes, error_code, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(asset_id) DO UPDATE SET
                        exercise_key = excluded.exercise_key,
                        kind = excluded.kind,
                        ordinal = excluded.ordinal,
                        source_host = excluded.source_host,
                        source_fingerprint = excluded.source_fingerprint,
                        status = excluded.status,
                        blob_sha = excluded.blob_sha,
                        media_type = excluded.media_type,
                        size_bytes = excluded.size_bytes,
                        error_code = excluded.error_code,
                        updated_at = excluded.updated_at
                    """,
                    (
                        asset.asset_id,
                        asset.exercise_key,
                        asset.kind.value,
                        asset.ordinal,
                        asset.source_host,
                        asset.source_fingerprint,
                        asset.status.value,
                        asset.blob_sha,
                        asset.media_type,
                        asset.size_bytes,
                        asset.error_code,
                        time_key(asset.updated_at),
                    ),
                )
            placeholders = ",".join("?" for _ in keep)
            if keep:
                conn.execute(
                    f"""
                    DELETE FROM library_exercise_assets
                    WHERE exercise_key = ? AND asset_id NOT IN ({placeholders})
                    """,
                    (exercise_key, *keep),
                )
            else:
                conn.execute(
                    "DELETE FROM library_exercise_assets WHERE exercise_key = ?",
                    (exercise_key,),
                )

    def list_exercise_assets(self, exercise_key: str) -> list[LibraryExerciseAsset]:
        with _errors("list library exercise assets"):
            rows = self._conn.execute(
                """
                SELECT * FROM library_exercise_assets
                WHERE exercise_key = ?
                ORDER BY ordinal, kind, asset_id
                """,
                (exercise_key,),
            ).fetchall()
        return [self._exercise_asset_from_row(row) for row in rows]

    def update_exercise_asset(self, asset: LibraryExerciseAsset) -> None:
        with _write(self._conn, "update library exercise asset") as conn:
            cursor = conn.execute(
                """
                UPDATE library_exercise_assets SET
                    status = ?, blob_sha = ?, media_type = ?, size_bytes = ?,
                    error_code = ?, updated_at = ?
                WHERE asset_id = ? AND exercise_key = ?
                """,
                (
                    asset.status.value,
                    asset.blob_sha,
                    asset.media_type,
                    asset.size_bytes,
                    asset.error_code,
                    time_key(asset.updated_at),
                    asset.asset_id,
                    asset.exercise_key,
                ),
            )
            if cursor.rowcount != 1:
                raise StorageError(f"library exercise asset {asset.asset_id!r} does not exist")

    @staticmethod
    def _snapshot_from_row(row: sqlite3.Row) -> LibraryExerciseSnapshot:
        try:
            problems_raw = json.loads(str(row["problems_json"]))
            return LibraryExerciseSnapshot.model_validate(
                {
                    "snapshot_id": str(row["snapshot_id"]),
                    "snapshot_sha": str(row["snapshot_sha"]),
                    "exercise_key": str(row["exercise_key"]),
                    "classroom_id": str(row["classroom_id"]),
                    "node_id": str(row["node_id"]),
                    "exercise_title": str(row["exercise_title"]),
                    "raw_sha": str(row["raw_sha"]),
                    "observed_at": datetime.fromisoformat(str(row["observed_at"])),
                    "extractor_version": str(row["extractor_version"]),
                    "problem_count": int(row["problem_count"]),
                    "right_count": int(row["right_count"]),
                    "wrong_count": int(row["wrong_count"]),
                    "unresolved_count": int(row["unresolved_count"]),
                    "problems": problems_raw,
                }
            )
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library exercise snapshot: {exc}") from exc

    def save_exercise_snapshot(self, snapshot: LibraryExerciseSnapshot) -> bool:
        """Append one distinct observation; return whether a new row was written."""

        with _write(self._conn, "save library exercise snapshot") as conn:
            cursor = conn.execute(
                """
                INSERT INTO library_exercise_snapshots (
                    snapshot_id, snapshot_sha, exercise_key, classroom_id, node_id,
                    exercise_title, raw_sha, observed_at, extractor_version,
                    problem_count, right_count, wrong_count, unresolved_count,
                    problems_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_id) DO NOTHING
                """,
                (
                    snapshot.snapshot_id,
                    snapshot.snapshot_sha,
                    snapshot.exercise_key,
                    snapshot.classroom_id,
                    snapshot.node_id,
                    snapshot.exercise_title,
                    snapshot.raw_sha,
                    time_key(snapshot.observed_at),
                    snapshot.extractor_version,
                    snapshot.problem_count,
                    snapshot.right_count,
                    snapshot.wrong_count,
                    snapshot.unresolved_count,
                    encode_json([problem.model_dump(mode="json") for problem in snapshot.problems]),
                ),
            )
            return bool(cursor.rowcount)

    def list_exercise_snapshots(
        self,
        classroom_id: str,
        *,
        exercise_key: str | None = None,
    ) -> list[LibraryExerciseSnapshot]:
        with _errors("list library exercise snapshots"):
            if exercise_key is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM library_exercise_snapshots
                    WHERE classroom_id = ? AND exercise_key = ?
                    ORDER BY observed_at DESC, snapshot_id DESC
                    """,
                    (classroom_id, exercise_key),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM library_exercise_snapshots
                    WHERE classroom_id = ?
                    ORDER BY observed_at DESC, snapshot_id DESC
                    """,
                    (classroom_id,),
                ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    @staticmethod
    def _recall_attempt_from_row(row: sqlite3.Row) -> LibraryRecallAttempt:
        try:
            return LibraryRecallAttempt.model_validate(
                {
                    "attempt_id": str(row["attempt_id"]),
                    "review_id": str(row["review_id"]),
                    "classroom_id": str(row["classroom_id"]),
                    "exercise_key": str(row["exercise_key"]),
                    "problem_id": str(row["problem_id"]),
                    "answered_at": datetime.fromisoformat(str(row["answered_at"])),
                    "response": json.loads(str(row["response_json"])),
                    "is_correct": bool(row["is_correct"]),
                    "official_evidence_id": str(row["official_evidence_id"]),
                    "grader_version": str(row["grader_version"]),
                }
            )
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise StorageError(f"corrupt SQLite row for library recall attempt: {exc}") from exc

    def save_recall_attempt(self, attempt: LibraryRecallAttempt) -> None:
        with _write(self._conn, "save library recall attempt") as conn:
            conn.execute(
                """
                INSERT INTO library_recall_attempts (
                    attempt_id, review_id, classroom_id, exercise_key, problem_id,
                    answered_at, response_json, is_correct, official_evidence_id,
                    grader_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.attempt_id,
                    attempt.review_id,
                    attempt.classroom_id,
                    attempt.exercise_key,
                    attempt.problem_id,
                    time_key(attempt.answered_at),
                    encode_json(list(attempt.response)),
                    int(attempt.is_correct),
                    attempt.official_evidence_id,
                    attempt.grader_version,
                ),
            )

    def list_recall_attempts(
        self,
        classroom_id: str,
        *,
        review_id: str | None = None,
    ) -> list[LibraryRecallAttempt]:
        with _errors("list library recall attempts"):
            if review_id is None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM library_recall_attempts
                    WHERE classroom_id = ?
                    ORDER BY answered_at, attempt_id
                    """,
                    (classroom_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM library_recall_attempts
                    WHERE classroom_id = ? AND review_id = ?
                    ORDER BY answered_at, attempt_id
                    """,
                    (classroom_id, review_id),
                ).fetchall()
        return [self._recall_attempt_from_row(row) for row in rows]

    def save_sync(self, record: LibrarySyncRecord) -> None:
        with _write(self._conn, "save library sync record") as conn:
            conn.execute(
                """
                INSERT INTO library_syncs (
                    sync_id, classroom_id, started_at, finished_at, status,
                    chapter_raw_sha, metrics_json, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.sync_id,
                    record.classroom_id,
                    time_key(record.started_at),
                    time_key(record.finished_at),
                    record.status,
                    record.chapter_raw_sha,
                    encode_json(record.metrics),
                    record.error,
                ),
            )
