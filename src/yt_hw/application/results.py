"""Serializable results returned by application services."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from yt_hw.domain.model.attempt import AttemptRecord
from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    ProblemStateStatus,
    ProposalStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryAssetStatus,
    LibraryAttemptHistory,
    LibraryExercise,
    LibraryExerciseBlank,
    LibraryExerciseOption,
    LibraryExerciseSnapshot,
    LibraryExtractionStatus,
    LibraryMaterialKind,
    LibraryNodeKind,
    LibraryOfficialKey,
    LibraryProblemType,
    LibraryRecallAttempt,
)
from yt_hw.domain.model.outcome import Outcome, OutcomeRow
from yt_hw.domain.model.problem import Blank, Option, Problem, QuestionLink
from yt_hw.domain.model.proposal import AnswerProposal, PolicyDecision
from yt_hw.domain.model.snapshot import ProblemSnapshot


class IngestResult(DomainModel):
    leaf_id: str
    title: str
    problem_count: int
    open_count: int
    raw_hash: str
    decode_version: str


class ReviewItem(DomainModel):
    proposal: AnswerProposal
    problem: Problem | None = None
    snapshot: ProblemSnapshot | None = None
    decision: PolicyDecision | None = None
    approved: bool = False


class SubmissionResult(DomainModel):
    """Outcome of one attempt transaction at the use-case boundary."""

    disposition: str
    decision: PolicyDecision | None = None
    attempt: AttemptRecord | None = None
    outcome: Outcome | None = None
    message: str = ""
    sent: bool = False

    @property
    def was_submitted(self) -> bool:
        return self.sent


class ReconcileItem(DomainModel):
    attempt_id: str
    problem_id: str
    resolution: str
    classification: OutcomeClassification | None = None
    message: str = ""


class ReconcileReport(DomainModel):
    resolved: tuple[ReconcileItem, ...] = ()
    unresolved: tuple[ReconcileItem, ...] = ()

    @property
    def has_unresolved(self) -> bool:
        return bool(self.unresolved)


class RunAction(DomainModel):
    leaf_id: str
    title: str
    problem_id: str
    kind: str
    message: str = ""
    proposal_id: str | None = None
    proposal_status: ProposalStatus | None = None
    failure_reason: str | None = None
    validation_issues: tuple[str, ...] = ()
    answers: list[str] | None = None
    confidence: float | None = None
    decision: PolicyDecision | None = None
    attempt_id: str | None = None
    outcome: OutcomeClassification | None = None


class RunReport(DomainModel):
    mode: RunMode
    course: CourseSummary
    generated_at: datetime
    actions: tuple[RunAction, ...] = ()
    submissions: int = 0
    correct: int = 0
    wrong: int = 0
    exhausted: int = 0
    held: int = 0
    unknown: int = 0
    errors: int = 0
    skipped: int = 0
    limit_reached: bool = False
    exit_code: int = 0
    summary: str = ""


class ReportData(DomainModel):
    generated_at: datetime
    selected_course: CourseSummary | None = None
    attempted: int = 0
    classifications: dict[str, int] = Field(default_factory=dict)
    recent: tuple[OutcomeRow, ...] = ()
    unsettled_attempts: tuple[AttemptRecord, ...] = ()
    proposals_total: int = 0


class ProfileLockReport(DomainModel):
    """Read-only snapshot of the live browser-profile lock, if any."""

    pid: int
    owner: str
    session_id: str | None = None
    started_at: str | None = None


class DoctorReport(DomainModel):
    home: str
    database_ok: bool
    browser_ok: bool
    session_ok: bool
    session_error: str | None = None
    selected_course: CourseSummary | None = None
    pending_confirmations: int = 0
    unresolved_attempts: int = 0
    state_dir_writable: bool = True
    state_dir_error: str | None = None
    browser_channel_requested: str = "auto"
    browser_channel_resolved: str | None = None
    browser_executable: str | None = None
    browser_version: str | None = None
    playwright_chromium_available: bool = False
    playwright_chromium_path: str | None = None
    display: str | None = None
    wayland_display: str | None = None
    profile_lock: ProfileLockReport | None = None


class QuestionImage(DomainModel):
    """One locally readable image referenced by a question."""

    sha256: str
    media_type: str
    alt: str = ""
    local_path: str


class QuestionView(DomainModel):
    """Current open question content for an external agent to solve."""

    problem_id: str
    index: int = Field(ge=1)
    type: QuestionType
    type_text: str
    score: float
    stem: str
    options: tuple[Option, ...] = ()
    blanks: tuple[Blank, ...] = ()
    images: tuple[QuestionImage, ...] = ()
    fingerprint: str
    remaining: int


class QuestionAssignment(DomainModel):
    """One eligible assignment and its currently open objective questions."""

    leaf_id: str
    title: str
    deadline: datetime | None = None
    questions: tuple[QuestionView, ...] = ()


class SubjectiveQuestionView(DomainModel):
    """Read-only subjective question for an agent to draft a local answer."""

    problem_id: str
    index: int = Field(ge=1)
    type: QuestionType
    type_text: str
    score: float
    stem: str
    allow_results: tuple[str, ...] = ()
    links: tuple[QuestionLink, ...] = ()
    images: tuple[QuestionImage, ...] = ()
    fingerprint: str
    remaining: int | None = None
    state: ProblemStateStatus


class SubjectiveQuestionAssignment(DomainModel):
    """One assignment with at least one open subjective question."""

    leaf_id: str
    title: str
    deadline: datetime | None = None
    questions: tuple[SubjectiveQuestionView, ...] = ()


class SubjectiveAttachmentPreview(DomainModel):
    """Metadata for one local file before any upload or submission."""

    file_name: str
    media_type: str
    size: int = Field(ge=0)
    sha256: str
    source_path: str


class SubjectivePreview(DomainModel):
    """Validated local preview; it creates no proposal and sends no request."""

    problem_id: str
    snapshot_id: str
    leaf_id: str
    title: str
    index: int = Field(ge=1)
    type: QuestionType
    type_text: str
    score: float
    stem: str
    allow_results: tuple[str, ...] = ()
    links: tuple[QuestionLink, ...] = ()
    images: tuple[QuestionImage, ...] = ()
    fingerprint: str
    remaining: int | None = None
    state: ProblemStateStatus
    deadline: datetime | None = None
    content_html: str
    attachments: tuple[SubjectiveAttachmentPreview, ...] = ()
    attachment_total_bytes: int = 0
    answer_hash: str
    explanation: str = ""
    warnings: tuple[str, ...] = ()
    preview_path: str
    generated_at: datetime


class LibraryIssue(DomainModel):
    node_id: str | None = None
    material_id: str | None = None
    asset_id: str | None = None
    code: str


class LibrarySyncReport(DomainModel):
    run_id: str
    course: CourseSummary
    synced_at: datetime
    chapters: int = 0
    nodes: int = 0
    groups: int = 0
    leaves: int = 0
    leaf_metadata_ok: int = 0
    leaf_metadata_failed: int = 0
    materials: int = 0
    attachment_materials: int = 0
    card_materials: int = 0
    card_pages: int = 0
    assets_ready: int = 0
    assets_failed: int = 0
    assets_deferred: int = 0
    assets_pending: int = 0
    downloaded_assets: int = 0
    reused_assets: int = 0
    downloaded_bytes: int = 0
    practice_exercises: int = 0
    practice_failed: int = 0
    practice_problems: int = 0
    practice_objective: int = 0
    practice_official_keys: int = 0
    practice_revealed_keys: int = 0
    practice_missing_keys: int = 0
    practice_subjective: int = 0
    practice_unknown: int = 0
    practice_malformed_keys: int = 0
    practice_text_readable: int = 0
    practice_text_unreadable: int = 0
    practice_assets_ready: int = 0
    practice_assets_failed: int = 0
    practice_assets_deferred: int = 0
    issues: tuple[LibraryIssue, ...] = ()


class LibraryNodeView(DomainModel):
    node_id: str
    parent_id: str | None = None
    chapter_id: str
    position: int
    depth: int
    title: str
    kind: LibraryNodeKind
    leaf_type: int | None = None
    leafinfo_id: str | None = None
    leaf_info_error: str | None = None
    material_id: str | None = None
    material_kind: LibraryMaterialKind | None = None
    page_count: int | None = None
    assets_ready: int = 0
    assets_failed: int = 0
    assets_deferred: int = 0
    extraction_status: LibraryExtractionStatus | None = None
    exercise_key: str | None = None
    practice_problem_count: int | None = None
    practice_official_keys: int | None = None
    practice_revealed_keys: int | None = None
    practice_missing_keys: int | None = None


class LibraryChapterView(DomainModel):
    chapter_id: str
    title: str
    position: int
    nodes: tuple[LibraryNodeView, ...] = ()


class LibraryCatalog(DomainModel):
    course: CourseSummary
    synced_at: datetime | None = None
    chapters: tuple[LibraryChapterView, ...] = ()
    materials: int = 0
    assets_ready: int = 0
    assets_failed: int = 0
    assets_deferred: int = 0
    practice_exercises: int = 0
    practice_problems: int = 0
    practice_official_keys: int = 0
    practice_revealed_keys: int = 0


class LibraryExtractionReport(DomainModel):
    classroom_id: str
    materials: int = 0
    extracted: int = 0
    partial: int = 0
    unsupported: int = 0
    failed: int = 0
    skipped: int = 0
    not_run: int = 0
    documents: int = 0
    issues: tuple[LibraryIssue, ...] = ()


class LibrarySearchHit(DomainModel):
    material_id: str
    node_id: str
    title: str
    kind: LibraryMaterialKind
    locator: str
    page_number: int | None = None
    snippet: str
    text_sha: str


class LibrarySearchReport(DomainModel):
    classroom_id: str
    query: str
    matched_documents: int = 0
    hits: tuple[LibrarySearchHit, ...] = ()


class LibraryExportReport(DomainModel):
    classroom_id: str
    destination: str
    manifest_path: str
    materials: int = 0
    assets_copied: int = 0
    documents: int = 0
    bytes_copied: int = 0
    extraction: LibraryExtractionReport | None = None
    practice_exercises: int = 0
    practice_problems: int = 0
    practice_official_keys: int = 0
    practice_images_copied: int = 0


class LibraryPracticeReport(DomainModel):
    """Offline list of archived traditional exercises; no network calls."""

    classroom_id: str
    exercises: tuple[LibraryExercise, ...] = ()


class LibraryReviewImage(DomainModel):
    """An occurrence of an archived exercise image in readable review output."""

    ordinal: int = Field(ge=1)
    asset_id: str
    label: str | None = None
    status: LibraryAssetStatus = LibraryAssetStatus.PENDING
    blob_sha: str | None = None
    media_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    error_code: str | None = None
    export_path: str | None = None


class LibraryReviewItem(DomainModel):
    """One practice problem with official key and personal history kept separate."""

    exercise_key: str
    node_id: str
    exercise_id: str
    exercise_title: str
    problem_id: str
    ordinal: int
    problem_index: int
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
    images: tuple[LibraryReviewImage, ...] = ()
    text_decoded: bool = True


class LibraryReviewReport(DomainModel):
    classroom_id: str
    exercise_filter: str | None = None
    problem_type: LibraryProblemType | None = None
    keyword: str | None = None
    only_with_key: bool = False
    exercises_considered: int = 0
    matched_problems: int = 0
    keys_available: int = 0
    revealed_keys: int = 0
    missing_keys: int = 0
    subjective_or_unknown: int = 0
    decoded_text_problems: int = 0
    undecoded_text_problems: int = 0
    images_ready: int = 0
    images_unavailable: int = 0
    items: tuple[LibraryReviewItem, ...] = ()


class LibraryRecallQueueItem(DomainModel):
    """Question-only active-recall card: never includes official key or history."""

    review_id: str
    exercise_key: str
    node_id: str
    exercise_id: str
    exercise_title: str
    problem_id: str
    ordinal: int
    problem_index: int
    problem_type: LibraryProblemType
    raw_type: str | None = None
    type_text: str
    score: float | None = None
    prompt: str = ""
    options: tuple[LibraryExerciseOption, ...] = ()
    blanks: tuple[LibraryExerciseBlank, ...] = ()
    images: tuple[LibraryReviewImage, ...] = ()
    text_decoded: bool = True
    review_attempts: int = 0
    review_streak: int = 0
    last_reviewed_at: datetime | None = None
    last_is_correct: bool | None = None
    next_due_at: datetime | None = None
    is_due: bool = True


class LibraryRecallQueueReport(DomainModel):
    classroom_id: str
    exercise_filter: str | None = None
    problem_type: LibraryProblemType | None = None
    keyword: str | None = None
    include_not_due: bool = False
    now: datetime
    total_keyed: int = 0
    total_due: int = 0
    returned: int = 0
    items: tuple[LibraryRecallQueueItem, ...] = ()


class LibraryRecallOutcome(DomainModel):
    review_id: str
    exercise_key: str
    node_id: str
    exercise_id: str
    exercise_title: str
    problem_id: str
    action: Literal["graded", "revealed"]
    is_correct: bool | None = None
    response: tuple[str, ...] = ()
    graded_at: datetime | None = None
    official_key: LibraryOfficialKey | None = None
    official_evidence_id: str | None = None
    answer_status: LibraryAnswerKeyStatus
    images: tuple[LibraryReviewImage, ...] = ()
    text_decoded: bool = True
    review_attempts: int = 0
    review_streak: int = 0
    last_reviewed_at: datetime | None = None
    last_is_correct: bool | None = None
    next_due_at: datetime | None = None


class LibrarySnapshotReport(DomainModel):
    classroom_id: str
    exercise_filter: str | None = None
    wrong_only: bool = False
    total_snapshots: int = 0
    returned: int = 0
    snapshots: tuple[LibraryExerciseSnapshot, ...] = ()
    total_recall_attempts: int = 0
    recall_attempts: tuple[LibraryRecallAttempt, ...] = ()
