from __future__ import annotations

import pytest
from tests.factories import make_problem, make_proposal, make_snapshot

from yt_hw.domain.errors import AnswerValidationError
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    PolicyReason,
    ProblemStateStatus,
    ProposalStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.proposal import PolicySettings
from yt_hw.domain.model.snapshot import BlankFeedback
from yt_hw.domain.rules.answer_format import (
    answers_hash,
    check_answer_format,
    normalize_answers,
)
from yt_hw.domain.rules.outcome import classify_outcome
from yt_hw.domain.rules.policy import decide_policy

SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)


def test_single_choice_normalizes_and_validates() -> None:
    problem = make_problem(QuestionType.SINGLE)
    assert normalize_answers(problem, [" b "]) == ["B"]
    assert not check_answer_format(problem, ["C"]).ok
    assert not check_answer_format(problem, ["A", "B"]).ok


def test_multiple_choice_sorts_and_deduplicates_rules() -> None:
    problem = make_problem(QuestionType.MULTIPLE)
    assert normalize_answers(problem, ["c", "A"]) == ["A", "C"]
    check = check_answer_format(problem, ["A", "A"])
    assert not check.ok
    assert any("重复" in issue for issue in check.issues)
    assert not check_answer_format(problem, ["Z"]).ok


def test_judge_requires_true_or_false() -> None:
    problem = make_problem(QuestionType.JUDGE)
    assert normalize_answers(problem, [" TRUE "]) == ["true"]
    assert normalize_answers(problem, ["false"]) == ["false"]
    assert not check_answer_format(problem, ["对"]).ok
    assert not check_answer_format(problem, ["true", "false"]).ok


def test_fill_requires_exact_blank_count_and_nonempty_values() -> None:
    problem = make_problem(QuestionType.FILL)
    assert normalize_answers(problem, [" 12H ", " ABCD "]) == ["12H", "ABCD"]
    result = check_answer_format(problem, ["12H"])
    assert not result.ok
    assert any("2 个" in issue for issue in result.issues)
    assert not check_answer_format(problem, ["12H", "   "]).ok


def test_subjective_and_none_are_rejected() -> None:
    problem = make_problem(QuestionType.SUBJECTIVE)
    assert not check_answer_format(problem, ["text"]).ok
    with pytest.raises(AnswerValidationError):
        normalize_answers(problem, ["text"])
    objective = make_problem(QuestionType.JUDGE)
    assert not check_answer_format(objective, None).ok


def test_answers_hash_binds_problem_and_exact_tuple() -> None:
    first = answers_hash("p1", ["A", "B"])
    assert first == answers_hash("p1", ["A", "B"])
    assert first != answers_hash("p1", ["A", "C"])
    assert first != answers_hash("p2", ["A", "B"])


def test_snapshot_budget_unknown_and_status_are_explicit() -> None:
    unattempted = make_snapshot(count=3, my_count=0, is_right=None)
    assert unattempted.remaining == 3
    assert unattempted.derive_status() is ProblemStateStatus.OPEN

    missing = make_snapshot(count=None, my_count=0)
    assert missing.remaining is None
    assert missing.derive_status() is ProblemStateStatus.UNKNOWN

    unlimited_or_closed = make_snapshot(count=-1, my_count=1)
    assert unlimited_or_closed.remaining is None
    assert unlimited_or_closed.derive_status() is ProblemStateStatus.UNKNOWN

    contradictory = make_snapshot(count=2, my_count=1, is_right=None)
    assert contradictory.derive_status() is ProblemStateStatus.UNKNOWN

    exhausted = make_snapshot(count=2, my_count=2, is_right=False)
    assert exhausted.derive_status() is ProblemStateStatus.EXHAUSTED

    correct = make_snapshot(count=2, my_count=1, is_right=True)
    assert correct.derive_status() is ProblemStateStatus.CORRECT


def test_policy_allows_high_confidence_with_spare_attempts() -> None:
    problem = make_problem()
    snapshot = make_snapshot(count=3, my_count=0, is_right=None)
    proposal = make_proposal(problem, snapshot)
    decision = decide_policy(problem, snapshot, proposal, RunMode.AUTO, SETTINGS)
    assert decision.allowed
    assert decision.reason is PolicyReason.READY


def test_policy_holds_last_chance_without_confirmation_then_allows() -> None:
    problem = make_problem()
    snapshot = make_snapshot(count=2, my_count=1, is_right=False)
    proposal = make_proposal(problem, snapshot)
    blocked = decide_policy(problem, snapshot, proposal, RunMode.AUTO, SETTINGS)
    assert not blocked.allowed
    assert blocked.reason is PolicyReason.LAST_CHANCE_REQUIRES_CONFIRM
    assert blocked.requires_confirmation
    allowed = decide_policy(
        problem,
        snapshot,
        proposal,
        RunMode.AUTO,
        SETTINGS,
        last_chance_approved=True,
    )
    assert allowed.allowed


@pytest.mark.parametrize(
    ("snapshot_kwargs", "confidence", "mode", "reason"),
    [
        ({"count": 3, "my_count": 0}, 0.2, RunMode.AUTO, PolicyReason.LOW_CONFIDENCE),
        ({"count": 3, "my_count": 0}, None, RunMode.AUTO, PolicyReason.LOW_CONFIDENCE),
        ({"count": None, "my_count": 0}, 0.99, RunMode.AUTO, PolicyReason.STATE_UNKNOWN),
        (
            {"count": 2, "my_count": 2, "is_right": False},
            0.99,
            RunMode.AUTO,
            PolicyReason.NO_ATTEMPTS,
        ),
        (
            {"count": 2, "my_count": 1, "is_right": True},
            0.99,
            RunMode.AUTO,
            PolicyReason.ALREADY_CORRECT,
        ),
        ({"count": 3, "my_count": 0}, 0.99, RunMode.DRY_RUN, PolicyReason.DRY_RUN),
        ({"count": 3, "my_count": 0}, 0.99, RunMode.REVIEW, PolicyReason.REVIEW_REQUIRED),
    ],
)
def test_policy_hard_gates(
    snapshot_kwargs: dict[str, object],
    confidence: float | None,
    mode: RunMode,
    reason: PolicyReason,
) -> None:
    problem = make_problem()
    snapshot = make_snapshot(**snapshot_kwargs)  # type: ignore[arg-type]
    proposal = make_proposal(problem, snapshot, confidence=confidence)
    decision = decide_policy(problem, snapshot, proposal, mode, SETTINGS)
    assert not decision.allowed
    assert decision.reason is reason


def test_policy_rejects_validation_issues_and_not_ready() -> None:
    problem = make_problem()
    snapshot = make_snapshot()
    invalid = make_proposal(problem, snapshot, validation_issues=["bad"])
    assert decide_policy(problem, snapshot, invalid, RunMode.AUTO, SETTINGS).reason is (
        PolicyReason.INVALID_ANSWER
    )
    failed = make_proposal(problem, snapshot, status=ProposalStatus.FAILED)
    assert decide_policy(problem, snapshot, failed, RunMode.AUTO, SETTINGS).reason is (
        PolicyReason.NOT_READY
    )
    unsupported = make_proposal(make_problem(QuestionType.SUBJECTIVE), snapshot)
    assert (
        decide_policy(
            make_problem(QuestionType.SUBJECTIVE), snapshot, unsupported, RunMode.AUTO, SETTINGS
        ).reason
        is PolicyReason.UNSUPPORTED_TYPE
    )


def test_outcome_correct_wins_even_with_odd_counts() -> None:
    before = make_snapshot(count=3, my_count=0)
    after = make_snapshot(snapshot_id="s2", count=-1, my_count=1, is_right=True)
    assert classify_outcome(before, after) is OutcomeClassification.CORRECT


def test_outcome_wrong_and_partial_remaining() -> None:
    before = make_snapshot(count=3, my_count=0, my_score=0.0)
    wrong = make_snapshot(snapshot_id="s2", count=3, my_count=1, is_right=False, my_score=0.0)
    assert classify_outcome(before, wrong, accepted=True) is OutcomeClassification.WRONG_REMAINING

    partial = make_snapshot(
        snapshot_id="s3",
        count=3,
        my_count=1,
        is_right=False,
        my_score=1.0,
        per_blank={
            1: BlankFeedback(blank=1, answer="ok", is_right=True),
            2: BlankFeedback(blank=2, answer="no", is_right=False),
        },
    )
    assert classify_outcome(before, partial, accepted=True) is (
        OutcomeClassification.PARTIAL_REMAINING
    )


def test_outcome_exhausted_not_applied_and_unknown() -> None:
    before = make_snapshot(count=2, my_count=1, is_right=False, my_score=0.0)
    exhausted = make_snapshot(snapshot_id="s2", count=2, my_count=2, is_right=False, my_score=0.0)
    assert classify_outcome(before, exhausted, accepted=True) is (OutcomeClassification.EXHAUSTED)
    unchanged = make_snapshot(snapshot_id="s3", count=2, my_count=1, is_right=False)
    assert classify_outcome(before, unchanged, accepted=False) is (
        OutcomeClassification.NOT_APPLIED
    )
    assert classify_outcome(before, unchanged, accepted=True) is OutcomeClassification.UNKNOWN
    assert classify_outcome(before, unchanged, accepted=None) is OutcomeClassification.UNKNOWN
    assert classify_outcome(before, make_snapshot(snapshot_id="s4", count=None), accepted=True) is (
        OutcomeClassification.UNKNOWN
    )
