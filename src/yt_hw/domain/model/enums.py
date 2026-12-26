"""Enumerations shared by domain rules, use cases and adapters."""

from __future__ import annotations

from enum import StrEnum


class QuestionType(StrEnum):
    SINGLE = "single"
    MULTIPLE = "multiple"
    JUDGE = "judge"
    FILL = "fill"
    SUBJECTIVE = "subjective"
    UNKNOWN = "unknown"

    @property
    def is_objective(self) -> bool:
        return self in {
            QuestionType.SINGLE,
            QuestionType.MULTIPLE,
            QuestionType.JUDGE,
            QuestionType.FILL,
        }


class ProposalStatus(StrEnum):
    READY = "ready"
    FAILED = "failed"
    REFUSED = "refused"


class ProblemStateStatus(StrEnum):
    OPEN = "open"
    CORRECT = "correct"
    SUBMITTED = "submitted"
    GRADED = "graded"
    EXHAUSTED = "exhausted"
    UNKNOWN = "unknown"


class RunMode(StrEnum):
    AUTO = "auto"
    DRY_RUN = "dry-run"
    REVIEW = "review"


class PolicyReason(StrEnum):
    READY = "ready"
    DRY_RUN = "dry_run"
    REVIEW_REQUIRED = "review_required"
    UNSUPPORTED_TYPE = "unsupported_type"
    NOT_READY = "not_ready"
    INVALID_ANSWER = "invalid_answer"
    STATE_UNKNOWN = "state_unknown"
    ALREADY_CORRECT = "already_correct"
    NO_ATTEMPTS = "no_attempts"
    LOW_CONFIDENCE = "low_confidence"
    LAST_CHANCE_REQUIRES_CONFIRM = "last_chance_requires_confirm"


class AttemptStatus(StrEnum):
    PREPARED = "prepared"
    RESPONDED = "responded"
    UNKNOWN = "unknown"
    SETTLED = "settled"


class OutcomeClassification(StrEnum):
    CORRECT = "correct"
    PARTIAL_REMAINING = "partial_remaining"
    WRONG_REMAINING = "wrong_remaining"
    SUBMITTED = "submitted"
    GRADED = "graded"
    EXHAUSTED = "exhausted"
    UNKNOWN = "unknown"
    NOT_APPLIED = "not_applied"
