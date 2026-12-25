"""Read-only course-library records.

Source URLs (which may carry temporary signatures) are excluded from model dumps.
Only normalized, displayable identifiers and content hashes leave this layer.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from yt_hw.domain.model.common import DomainModel


class LibraryNodeKind(StrEnum):
    GROUP = "group"
    ATTACHMENT = "attachment"
    ONLINE_CARDS = "online_cards"
    EXERCISE = "exercise"
    LEGACY_EXAM = "legacy_exam"
    CLASSROOM = "classroom"
    UNKNOWN = "unknown"

    @property
    def is_leaf(self) -> bool:
        return self is not LibraryNodeKind.GROUP


class LibraryMaterialKind(StrEnum):
    ATTACHMENT = "attachment"
    ONLINE_CARDS = "online_cards"


class LibraryAssetKind(StrEnum):
    ATTACHMENT_FILE = "attachment_file"
    PAGE_COVER = "page_cover"
    IMAGE = "image"
    MEDIA = "media"
    EXERCISE_FONT = "exercise_font"
    EXERCISE_IMAGE = "exercise_image"

    @property
    def is_image(self) -> bool:
        return self in {
            LibraryAssetKind.PAGE_COVER,
            LibraryAssetKind.IMAGE,
            LibraryAssetKind.EXERCISE_IMAGE,
        }


class LibraryAssetStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    DEFERRED = "deferred"
    FAILED = "failed"


class LibraryExtractionStatus(StrEnum):
    NOT_RUN = "not_run"
    EXTRACTED = "extracted"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class LibraryChapter(DomainModel):
    chapter_id: str
    title: str
    position: int = Field(ge=1)


class LibraryNode(DomainModel):
    node_id: str
    parent_id: str | None = None
    chapter_id: str
    chapter_title: str
    chapter_position: int = Field(ge=1)
    position: int = Field(ge=1)
    position_path: tuple[int, ...] = ()
    depth: int = Field(ge=1)
    title: str
    leaf_type: int | None = None
    leafinfo_id: str | None = None
    kind: LibraryNodeKind
    leaf_raw_sha: str | None = None
    leaf_info_error: str | None = None
    is_current: bool = True
    source: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)


class LibraryAttachmentSource(DomainModel):
    file_name: str
    file_type: str
    size_bytes: int | None = None
    url: str = Field(exclude=True, repr=False)


class LibraryLeaf(DomainModel):
    node_id: str
    title: str
    leaf_type: int
    exercise_id: str | None = None
    sku_id: str | None = None
    cards_id: str | None = None
    attachments: tuple[LibraryAttachmentSource, ...] = ()


class LibraryCardImage(DomainModel):
    page_number: int = Field(ge=1)
    ordinal: int = Field(ge=1)
    label: str | None = None
    url: str = Field(exclude=True, repr=False)


class LibraryCardMedia(DomainModel):
    page_number: int = Field(ge=1)
    ordinal: int = Field(ge=1)
    label: str | None = None
    qualities: tuple[str, ...] = ()
    host: str


class LibraryCardPage(DomainModel):
    page_number: int = Field(ge=1)
    text: str = ""
    cover_url: str | None = Field(default=None, exclude=True, repr=False)
    images: tuple[LibraryCardImage, ...] = ()
    media: tuple[LibraryCardMedia, ...] = ()


class LibraryCards(DomainModel):
    cards_id: str
    title: str
    width: int | None = None
    height: int | None = None
    page_count: int = Field(ge=0)
    pages: tuple[LibraryCardPage, ...] = ()


class LibraryMaterial(DomainModel):
    material_id: str
    classroom_id: str
    node_id: str
    kind: LibraryMaterialKind
    title: str
    raw_sha: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    extraction_status: LibraryExtractionStatus = LibraryExtractionStatus.NOT_RUN
    extraction_error: str | None = None
    extraction_version: str | None = None
    updated_at: datetime


class LibraryAsset(DomainModel):
    asset_id: str
    material_id: str
    classroom_id: str
    node_id: str
    kind: LibraryAssetKind
    ordinal: int = Field(ge=0)
    page_number: int | None = Field(default=None, ge=1)
    label: str | None = None
    declared_type: str | None = None
    source_host: str
    source_fingerprint: str
    expected_size: int | None = Field(default=None, ge=0)
    status: LibraryAssetStatus = LibraryAssetStatus.PENDING
    blob_sha: str | None = None
    media_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    error_code: str | None = None
    updated_at: datetime


class LibraryDocument(DomainModel):
    document_id: str
    material_id: str
    classroom_id: str
    asset_id: str | None = None
    ordinal: int = Field(ge=1)
    locator: str
    title: str
    page_number: int | None = Field(default=None, ge=1)
    text: str
    text_sha: str
    extractor: str
    created_at: datetime


class LibrarySyncRecord(DomainModel):
    sync_id: str
    classroom_id: str
    started_at: datetime
    finished_at: datetime
    status: str
    chapter_raw_sha: str | None = None
    metrics: dict[str, int] = Field(default_factory=dict)
    error: str | None = None


class LibraryProblemType(StrEnum):
    """Normalized exercise problem type used only for offline review."""

    JUDGEMENT = "judgement"
    SINGLE_CHOICE = "single_choice"
    FILL_BLANK = "fill_blank"
    SUBJECTIVE = "subjective"
    UNKNOWN = "unknown"

    @property
    def is_supported_objective(self) -> bool:
        return self in {
            LibraryProblemType.JUDGEMENT,
            LibraryProblemType.SINGLE_CHOICE,
            LibraryProblemType.FILL_BLANK,
        }


class LibraryAnswerKeyStatus(StrEnum):
    """Why an official answer key is or is not available for one problem."""

    AVAILABLE_CORRECT = "available_correct"
    AVAILABLE_REVEALED_EXHAUSTED = "available_revealed_exhausted"
    MISSING_UNATTEMPTED = "missing_unattempted"
    MISSING_NOT_REVEALED = "missing_not_revealed"
    MISSING_WRONG_REMAINING = "missing_wrong_remaining"
    MISSING_RIGHT_NO_KEY = "missing_right_no_key"
    MISSING_REVEALED_NO_KEY = "missing_revealed_no_key"
    MISSING_EXHAUSTED_UNREVEALED = "missing_exhausted_unrevealed"
    MISSING_STATUS_UNKNOWN = "missing_status_unknown"
    MALFORMED_OFFICIAL_KEY = "malformed_official_key"
    UNSUPPORTED_SUBJECTIVE = "unsupported_subjective"
    UNSUPPORTED_TYPE = "unsupported_type"

    @property
    def has_official_key(self) -> bool:
        return self in {
            LibraryAnswerKeyStatus.AVAILABLE_CORRECT,
            LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED,
        }

    @property
    def is_revealed_after_exhaustion(self) -> bool:
        return self is LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED


class LibraryOfficialKeyKind(StrEnum):
    SELECTION_VALUES = "selection_values"
    FILL_BLANKS = "fill_blanks"


class LibraryAcceptedBlank(DomainModel):
    """Accepted official values for one numbered fill-in-the-blank position."""

    number: int = Field(ge=1)
    accepted: tuple[str, ...] = Field(min_length=1)


class LibraryOfficialKey(DomainModel):
    """Only values taken from an explicitly revealed official payload field."""

    kind: LibraryOfficialKeyKind
    values: tuple[str, ...] = ()
    blanks: tuple[LibraryAcceptedBlank, ...] = ()


class LibraryExerciseOption(DomainModel):
    key: str
    text: str = ""


class LibraryExerciseBlank(DomainModel):
    number: int = Field(ge=1)
    score: float | None = None
    case_sensitive: bool = False


class LibraryExerciseImageRef(DomainModel):
    """One display occurrence in a problem; the archived asset is shared separately."""

    ordinal: int = Field(ge=1)
    asset_id: str
    label: str | None = None


class LibraryBlankAttempt(DomainModel):
    """One historical personal fill-blank entry; never an official answer."""

    number: int = Field(ge=1)
    answer: str = ""
    is_right: bool | None = None


class LibraryAttemptHistory(DomainModel):
    """User attempt data kept separate from official answer evidence."""

    selected_answers: tuple[str, ...] = ()
    blank_answers: tuple[LibraryBlankAttempt, ...] = ()
    subjective_answer: str | None = None


class LibraryExerciseProblem(DomainModel):
    exercise_key: str
    problem_id: str
    ordinal: int = Field(ge=1)
    problem_index: int = Field(ge=1)
    problem_type: LibraryProblemType
    raw_type: str | None = None
    type_text: str
    score: float | None = None
    prompt: str = ""
    options: tuple[LibraryExerciseOption, ...] = ()
    blanks: tuple[LibraryExerciseBlank, ...] = ()
    max_attempts: int | None = None
    attempts_used: int | None = None
    is_right: bool | None = None
    is_show_answer: bool | None = None
    answer_status: LibraryAnswerKeyStatus
    official_key: LibraryOfficialKey | None = None
    official_evidence_id: str | None = None
    attempt_history: LibraryAttemptHistory = Field(default_factory=LibraryAttemptHistory)
    images: tuple[LibraryExerciseImageRef, ...] = ()
    text_decoded: bool = True


class LibraryAnswerEvidence(DomainModel):
    """Immutable official-key evidence derived from one fetched response."""

    evidence_id: str
    exercise_key: str
    problem_id: str
    answer_status: LibraryAnswerKeyStatus
    official_key: LibraryOfficialKey
    raw_sha: str
    extractor_version: str
    observed_at: datetime


class LibraryExercise(DomainModel):
    """Summary of one archived traditional exercise for offline review."""

    exercise_key: str
    classroom_id: str
    node_id: str
    exercise_id: str
    sku_id: str
    title: str
    raw_sha: str
    problem_count: int = 0
    objective_count: int = 0
    official_key_count: int = 0
    revealed_key_count: int = 0
    missing_key_count: int = 0
    subjective_count: int = 0
    unknown_count: int = 0
    malformed_key_count: int = 0
    extractor_version: str
    observed_at: datetime


class LibraryExerciseAsset(DomainModel):
    """Archived exercise font or image; source URLs never enter this model."""

    asset_id: str
    exercise_key: str
    kind: LibraryAssetKind
    ordinal: int = Field(ge=1)
    source_host: str
    source_fingerprint: str
    status: LibraryAssetStatus = LibraryAssetStatus.PENDING
    blob_sha: str | None = None
    media_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    error_code: str | None = None
    updated_at: datetime


class LibrarySnapshotProblem(DomainModel):
    """Normalized problem state at one observation, including personal history."""

    problem_id: str
    ordinal: int = Field(ge=1)
    problem_index: int = Field(ge=1)
    problem_type: LibraryProblemType
    raw_type: str | None = None
    type_text: str
    score: float | None = None
    prompt: str = ""
    options: tuple[LibraryExerciseOption, ...] = ()
    blanks: tuple[LibraryExerciseBlank, ...] = ()
    images: tuple[LibraryExerciseImageRef, ...] = ()
    text_decoded: bool = True
    answer_status: LibraryAnswerKeyStatus
    official_evidence_id: str | None = None
    official_key: LibraryOfficialKey | None = None
    attempts_used: int | None = None
    max_attempts: int | None = None
    is_right: bool | None = None
    is_show_answer: bool | None = None
    attempt_history: LibraryAttemptHistory = Field(default_factory=LibraryAttemptHistory)


class LibraryExerciseSnapshot(DomainModel):
    """Append-only observation of one exercise's platform and personal state."""

    snapshot_id: str
    snapshot_sha: str
    exercise_key: str
    classroom_id: str
    node_id: str
    exercise_title: str
    raw_sha: str
    observed_at: datetime
    extractor_version: str
    problem_count: int = Field(ge=0)
    right_count: int = Field(ge=0)
    wrong_count: int = Field(ge=0)
    unresolved_count: int = Field(ge=0)
    problems: tuple[LibrarySnapshotProblem, ...] = ()


class LibraryRecallAttempt(DomainModel):
    """Append-only graded recall attempt bound to one official evidence row."""

    attempt_id: str
    review_id: str
    classroom_id: str
    exercise_key: str
    problem_id: str
    answered_at: datetime
    response: tuple[str, ...] = ()
    is_correct: bool
    official_evidence_id: str
    grader_version: str
