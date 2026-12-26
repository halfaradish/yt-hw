"""Local answer-sheet input for the read-only subjective preview."""

from __future__ import annotations

from pydantic import Field

from yt_hw.domain.model.common import DomainModel


class SubjectiveAttachmentInput(DomainModel):
    """One local file referenced by a subjective answer sheet."""

    path: str


class SubjectiveAnswerSheet(DomainModel):
    """Agent-authored local answer sheet; it is never a submission by itself."""

    problem_id: str
    fingerprint: str
    content_text: str = ""
    content_html: str = ""
    attachments: tuple[SubjectiveAttachmentInput, ...] = ()
    explanation: str = ""


class SubjectiveAttachment(DomainModel):
    """An immutable, content-addressed attachment stored locally for a proposal."""

    sha256: str
    file_name: str
    media_type: str
    size: int = Field(ge=0)
    source_path: str | None = None


class SubjectiveProposalData(DomainModel):
    """Subject-specific proposal content. Confirmation binds ``answer_hash``."""

    content_html: str = ""
    attachments: tuple[SubjectiveAttachment, ...] = ()
    answer_hash: str
    fingerprint: str
    preview_path: str | None = None


class UploadedAttachment(DomainModel):
    """One attachment uploaded to OSS, in the exact ``filelist`` shape."""

    file_name: str
    file_url: str
    file_type: str
    file_size: str
    size_bytes: int = Field(ge=0)
