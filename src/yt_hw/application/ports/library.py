"""Read-only course-library boundaries.

The gateway exposes only GET-derived reads. It shares the verified browser
session but cannot submit homework, sit exams or mutate course progress.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from pydantic import JsonValue

from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.library import (
    LibraryAnswerEvidence,
    LibraryAsset,
    LibraryAssetKind,
    LibraryCards,
    LibraryChapter,
    LibraryDocument,
    LibraryExercise,
    LibraryExerciseAsset,
    LibraryExerciseProblem,
    LibraryExerciseSnapshot,
    LibraryExtractionStatus,
    LibraryLeaf,
    LibraryMaterial,
    LibraryNode,
    LibraryRecallAttempt,
    LibrarySyncRecord,
)


@dataclass(frozen=True, slots=True)
class ChapterFetch:
    raw: bytes
    chapters: tuple[LibraryChapter, ...]
    nodes: tuple[LibraryNode, ...]


@dataclass(frozen=True, slots=True)
class LeafFetch:
    raw: bytes
    leaf: LibraryLeaf


@dataclass(frozen=True, slots=True)
class CardsFetch:
    raw: bytes
    cards: LibraryCards


@dataclass(frozen=True, slots=True)
class ExerciseFetch:
    """Exact raw response from the exercise GET; parsing stays offline."""

    raw: bytes


class LibraryGateway(Protocol):
    """GET-only metadata and manifest reads on the verified deployment."""

    def assert_ready(self) -> None: ...

    def list_courses(self) -> list[CourseSummary]: ...

    def get_course(self, classroom_id: str) -> CourseSummary: ...

    def fetch_chapter_tree(self, course: CourseSummary) -> ChapterFetch: ...

    def fetch_leaf(
        self,
        course: CourseSummary,
        node_id: str,
        *,
        title: str,
        leaf_type: int,
    ) -> LeafFetch: ...

    def fetch_cards_cover(self, course: CourseSummary, cards_id: str) -> bytes: ...

    def fetch_cards(self, course: CourseSummary, cards_id: str) -> CardsFetch: ...

    def fetch_exercise(
        self,
        course: CourseSummary,
        exercise_id: str,
        sku_id: str,
    ) -> ExerciseFetch: ...


@dataclass(frozen=True, slots=True)
class FetchReceipt:
    sha256: str
    size_bytes: int
    media_type: str


class ResourceFetcher(Protocol):
    """Public-resource GET with host allowlists, no cookies and bounded streaming."""

    def fetch(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        max_bytes: int,
    ) -> FetchReceipt: ...


@dataclass(frozen=True, slots=True)
class ExtractionDocument:
    locator: str
    page_number: int | None
    text: str


@dataclass(frozen=True, slots=True)
class ExtractionOutcome:
    status: LibraryExtractionStatus
    extractor: str
    documents: tuple[ExtractionDocument, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ExerciseExtraction:
    """Normalized review view and immutable official-key evidence."""

    exercise: LibraryExercise
    problems: tuple[LibraryExerciseProblem, ...]
    evidence: tuple[LibraryAnswerEvidence, ...]
    resources: tuple[ExerciseResourcePlan, ...] = ()
    readability_issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExerciseResourcePlan:
    """In-memory URL-bearing plan; never persisted or rendered as JSON."""

    asset_id: str
    kind: LibraryAssetKind
    ordinal: int
    url: str = field(repr=False)


class ContentExtractor(Protocol):
    """Pure offline extractors for archived attachment bytes and card JSON."""

    def extract_attachment(self, data: bytes, file_type: str) -> ExtractionOutcome: ...

    def extract_cards(self, data: bytes) -> ExtractionOutcome: ...

    def parse_exercise(
        self,
        data: bytes,
        *,
        classroom_id: str,
        node_id: str,
        exercise_id: str,
        sku_id: str,
        title: str,
        raw_sha: str,
        observed_at: datetime,
        font_bytes: bytes | None = None,
    ) -> ExerciseExtraction: ...


class LibraryStore(Protocol):
    """Local normalized read-only archive state (no homework/attempt tables)."""

    def get_setting(self, key: str) -> dict[str, JsonValue] | None: ...

    def save_course(self, course: CourseSummary, now: datetime) -> None: ...

    def get_course(self, classroom_id: str) -> CourseSummary | None: ...

    def replace_tree(
        self,
        classroom_id: str,
        chapters: tuple[LibraryChapter, ...],
        nodes: tuple[LibraryNode, ...],
        now: datetime,
    ) -> None: ...

    def get_chapters(self, classroom_id: str) -> list[LibraryChapter]: ...

    def get_last_synced_at(self, classroom_id: str) -> datetime | None: ...

    def list_nodes(self, classroom_id: str) -> list[LibraryNode]: ...

    def update_node_leaf(
        self,
        classroom_id: str,
        node_id: str,
        *,
        leaf_raw_sha: str | None,
        leaf_info_error: str | None,
        now: datetime,
    ) -> None: ...

    def save_material_plan(
        self,
        material: LibraryMaterial,
        assets: list[LibraryAsset],
    ) -> None: ...

    def list_materials(self, classroom_id: str) -> list[LibraryMaterial]: ...

    def list_assets(self, material_id: str) -> list[LibraryAsset]: ...

    def update_asset(self, asset: LibraryAsset) -> None: ...

    def replace_documents(
        self,
        material_id: str,
        documents: list[LibraryDocument],
        *,
        status: LibraryExtractionStatus,
        error: str | None,
        version: str,
        now: datetime,
    ) -> None: ...

    def invalidate_extraction(
        self,
        material_id: str,
        *,
        now: datetime,
    ) -> None: ...

    def list_documents(self, material_id: str) -> list[LibraryDocument]: ...

    def list_course_documents(self, classroom_id: str) -> list[LibraryDocument]: ...

    def replace_exercise(
        self,
        exercise: LibraryExercise,
        problems: list[LibraryExerciseProblem],
        evidence: list[LibraryAnswerEvidence],
    ) -> None: ...

    def list_exercises(self, classroom_id: str) -> list[LibraryExercise]: ...

    def list_exercise_problems(self, exercise_key: str) -> list[LibraryExerciseProblem]: ...

    def list_answer_evidence(self, exercise_key: str) -> list[LibraryAnswerEvidence]: ...

    def list_exercise_assets(self, exercise_key: str) -> list[LibraryExerciseAsset]: ...

    def replace_exercise_assets(
        self,
        exercise_key: str,
        assets: list[LibraryExerciseAsset],
    ) -> None: ...

    def update_exercise_asset(self, asset: LibraryExerciseAsset) -> None: ...

    def save_exercise_snapshot(self, snapshot: LibraryExerciseSnapshot) -> bool: ...

    def list_exercise_snapshots(
        self,
        classroom_id: str,
        *,
        exercise_key: str | None = None,
    ) -> list[LibraryExerciseSnapshot]: ...

    def save_recall_attempt(self, attempt: LibraryRecallAttempt) -> None: ...

    def list_recall_attempts(
        self,
        classroom_id: str,
        *,
        review_id: str | None = None,
    ) -> list[LibraryRecallAttempt]: ...

    def save_sync(self, record: LibrarySyncRecord) -> None: ...
