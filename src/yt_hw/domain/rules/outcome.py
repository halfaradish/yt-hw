"""Outcome classification from server-grounded before/after observations."""

from __future__ import annotations

from datetime import datetime

from yt_hw.domain.model.enums import OutcomeClassification, ProblemStateStatus
from yt_hw.domain.model.outcome import Outcome
from yt_hw.domain.model.snapshot import ProblemSnapshot


def _score_delta(before: ProblemSnapshot, after: ProblemSnapshot) -> float | None:
    if before.my_score is None or after.my_score is None:
        return None
    return round(after.my_score - before.my_score, 4)


def classify_outcome(
    before: ProblemSnapshot,
    after: ProblemSnapshot,
    *,
    accepted: bool | None = None,
) -> OutcomeClassification:
    """Classify the attempt strictly from the fresh post-GET state."""

    if after.is_right is True:
        return OutcomeClassification.CORRECT
    after_state = after.derive_status()
    if after_state is ProblemStateStatus.UNKNOWN:
        return OutcomeClassification.UNKNOWN

    if before.my_count is None or after.my_count is None:
        return OutcomeClassification.UNKNOWN
    if after.my_count <= before.my_count:
        # A definite pre-transmission rejection plus an unchanged state is safe
        # to retry. Accepted/unknown requests stay UNKNOWN and are reconciled.
        if accepted is False:
            return OutcomeClassification.NOT_APPLIED
        return OutcomeClassification.UNKNOWN

    if after_state is ProblemStateStatus.EXHAUSTED:
        return OutcomeClassification.EXHAUSTED
    if after_state is ProblemStateStatus.CORRECT:
        return OutcomeClassification.CORRECT

    delta = _score_delta(before, after)
    any_blank_right = any(item.is_right is True for item in after.per_blank.values())
    gained_score = delta is not None and delta > 0
    has_positive = (
        any_blank_right or gained_score or (after.my_score is not None and after.my_score > 0)
    )
    if has_positive:
        return OutcomeClassification.PARTIAL_REMAINING
    return OutcomeClassification.WRONG_REMAINING


def derive_outcome(
    attempt_id: str,
    before: ProblemSnapshot,
    after: ProblemSnapshot,
    *,
    accepted: bool | None,
    created_at: datetime,
) -> Outcome:
    """Build the persisted outcome record from two immutable snapshots."""

    classification = classify_outcome(before, after, accepted=accepted)
    return Outcome(
        attempt_id=attempt_id,
        snapshot_after_id=after.id,
        classification=classification,
        per_blank=tuple(after.per_blank[key] for key in sorted(after.per_blank)),
        score_delta=_score_delta(before, after),
        revealed_key=after.revealed_answers,
        created_at=created_at,
    )


def _submission_advanced(before: ProblemSnapshot, after: ProblemSnapshot) -> bool:
    if (
        before.my_count is not None
        and after.my_count is not None
        and after.my_count > before.my_count
    ):
        return True
    if not before.submit_time and after.submit_time:
        return True
    return before.subjective_answer is None and after.subjective_answer is not None


def classify_subjective_outcome(
    before: ProblemSnapshot,
    after: ProblemSnapshot,
    *,
    accepted: bool | None = None,
) -> OutcomeClassification:
    """Classify a subjective submission without treating ``is_right`` as a verdict."""

    before_state = before.derive_subjective_status()
    after_state = after.derive_subjective_status()
    if after_state in {ProblemStateStatus.SUBMITTED, ProblemStateStatus.GRADED}:
        if _submission_advanced(before, after):
            if after_state is ProblemStateStatus.GRADED:
                return OutcomeClassification.GRADED
            return OutcomeClassification.SUBMITTED
        if (
            after_state is ProblemStateStatus.GRADED
            and before_state is not ProblemStateStatus.GRADED
            and accepted is not False
        ):
            return OutcomeClassification.GRADED
    if accepted is False:
        return OutcomeClassification.NOT_APPLIED
    return OutcomeClassification.UNKNOWN


def derive_subjective_outcome(
    attempt_id: str,
    before: ProblemSnapshot,
    after: ProblemSnapshot,
    *,
    accepted: bool | None,
    created_at: datetime,
) -> Outcome:
    """Build the persisted outcome for a subjective submission."""

    return Outcome(
        attempt_id=attempt_id,
        snapshot_after_id=after.id,
        classification=classify_subjective_outcome(before, after, accepted=accepted),
        per_blank=(),
        score_delta=_score_delta(before, after),
        revealed_key=None,
        created_at=created_at,
    )
