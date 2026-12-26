from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from tests.factories import T0, make_problem, make_proposal
from tests.fakes import COURSE_A, FakeClock, FakeGateway, FakeSleeper

from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.application.ports.gateway import SubmitReceipt
from yt_hw.application.results import SubmissionResult
from yt_hw.application.usecases.reconcile import ReconcileService
from yt_hw.application.usecases.submit import SubmitAttemptService
from yt_hw.domain.errors import RateLimited, StateUnknown, SubmissionUncertain
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    PolicyReason,
    ProblemStateStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import AnswerProposal, Confirmation, PolicySettings
from yt_hw.domain.rules.answer_format import answers_hash

SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)
LEAF = "leaf-1"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteStateStore]:
    with SqliteStateStore(tmp_path / "state.db") as opened:
        yield opened


def prepare(
    store: SqliteStateStore,
    gateway: FakeGateway,
    problem: Problem | None = None,
    *,
    answers: list[str] | None = None,
    confidence: float = 0.95,
    count: int | None = 3,
    my_count: int | None = 0,
    is_right: bool | None = None,
    my_score: float | None = None,
) -> tuple[Problem, AnswerProposal]:
    problem = problem or make_problem(QuestionType.JUDGE, problem_id="p-1001")
    gateway.add_assignment(LEAF, [problem])
    gateway.set_state(
        problem.problem_id,
        count=count,
        my_count=my_count,
        is_right=is_right,
        my_score=my_score,
    )
    bundle = gateway.fetch_exercise(COURSE_A, LEAF)
    store.save_exercise_bundle(bundle)
    snapshot = bundle.snapshots[0]
    proposal = make_proposal(
        problem,
        snapshot,
        answers if answers is not None else ["true"],
        proposal_id="prop-1",
        confidence=confidence,
    )
    store.save_proposal(proposal)
    return problem, proposal


def submit(
    store: SqliteStateStore,
    gateway: FakeGateway,
    *,
    state_poll_attempts: int = 3,
    state_poll_delay_s: float = 1.0,
    max_rate_limit_retries: int = 8,
) -> SubmissionResult:
    return SubmitAttemptService(
        gateway,
        store,
        FakeClock(),
        FakeSleeper(),
        SETTINGS,
        state_poll_attempts=state_poll_attempts,
        state_poll_delay_s=state_poll_delay_s,
        max_rate_limit_retries=max_rate_limit_retries,
    ).submit(COURSE_A, LEAF, "prop-1")


def test_happy_path_commits_prepared_intent_and_reconciles() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        result = submit(
            store,
            gateway,
            state_poll_attempts=3,
            state_poll_delay_s=0.1,
        )
        assert result.disposition == "settled"
        assert result.sent
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.CORRECT
        assert gateway.saw_prepared_before_submit
        assert len(gateway.submit_calls) == 1
        assert gateway.submit_calls[0]["answers"] == ["true"]
        assert store.list_unsettled_attempts() == []
        rows = store.list_outcome_rows(limit=10)
        assert len(rows) == 1
        assert rows[0].attempt.status.value == "settled"
        assert rows[0].attempt.http_status == 200
        assert rows[0].attempt.responded_at is not None
        assert rows[0].proposal is not None
        latest = store.latest_snapshot(problem.problem_id)
        assert latest is not None
        assert latest.derive_status() is ProblemStateStatus.CORRECT


def test_fresh_state_already_correct_is_not_submitted() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)
        gateway.mark_correct(problem, ["true"])
        result = submit(store, gateway)
        assert result.disposition == "denied"
        assert result.decision is not None
        assert result.decision.reason is PolicyReason.ALREADY_CORRECT
        assert gateway.submit_calls == []
        assert store.list_unsettled_attempts() == []


def test_last_chance_requires_exact_confirmation_then_allows() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, proposal = prepare(
            store, gateway, count=2, my_count=1, is_right=False, my_score=0.0
        )
        held = submit(store, gateway)
        assert held.disposition == "held"
        assert held.decision is not None
        assert held.decision.requires_confirmation
        assert held.decision.reason is PolicyReason.LAST_CHANCE_REQUIRES_CONFIRM
        assert gateway.submit_calls == []

        answers = ["true"]
        assert proposal.answers == answers
        digest = answers_hash(problem.problem_id, answers)
        old_confirmation = Confirmation(
            id="conf-old",
            problem_id=problem.problem_id,
            proposal_id=proposal.id,
            answers_hash=answers_hash(problem.problem_id, ["false"]),
            created_at=T0,
        )
        store.save_confirmation(old_confirmation)
        still_held = submit(store, gateway)
        assert still_held.disposition == "held"
        assert gateway.submit_calls == []

        store.save_confirmation(
            Confirmation(
                id="conf-good",
                problem_id=problem.problem_id,
                proposal_id=proposal.id,
                answers_hash=digest,
                created_at=T0,
            )
        )
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        allowed = submit(store, gateway)
        assert allowed.disposition == "settled"
        assert allowed.outcome is not None
        assert allowed.outcome.classification is OutcomeClassification.CORRECT
        assert len(gateway.submit_calls) == 1


def test_low_confidence_is_held_without_post() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway, confidence=0.2)
        result = submit(store, gateway)
        assert result.disposition == "held"
        assert result.decision is not None
        assert result.decision.reason is PolicyReason.LOW_CONFIDENCE
        assert result.decision.requires_confirmation
        assert gateway.submit_calls == []
        assert store.list_unsettled_attempts() == []


def test_rate_limit_reuses_same_attempt_and_waits() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)
        calls: list[list[str]] = []

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            calls.append(list(answers))
            if len(calls) == 1:
                raise RateLimited(2.5, http_status=429, response_hash="r" * 64)
            g.mark_correct(p, answers)
            return SubmitReceipt(http_status=200, accepted=True, response_blob_sha="b" * 64)

        gateway.on_submit = handler
        sleeper = FakeSleeper()
        service = SubmitAttemptService(
            gateway, store, FakeClock(), sleeper, SETTINGS, state_poll_attempts=2
        )
        result = service.submit(COURSE_A, LEAF, "prop-1")
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.CORRECT
        assert len(gateway.submit_calls) == 2
        assert sleeper.sleeps == [2.5]
        attempts = store.list_outcome_rows(limit=10)
        assert len(attempts) == 1
        attempt = attempts[0].attempt
        assert attempt.retry_count == 1
        assert attempt.status.value == "settled"
        assert attempt.http_status == 200
        assert problem.problem_id == attempt.problem_id


def test_rate_limit_then_state_already_changed_does_not_repost() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)
        calls: list[int] = []

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            calls.append(1)
            g.mark_correct(p, answers)
            raise RateLimited(1.0, http_status=429, response_hash="r" * 64)

        gateway.on_submit = handler
        sleeper = FakeSleeper()
        service = SubmitAttemptService(gateway, store, FakeClock(), sleeper, SETTINGS)
        result = service.submit(COURSE_A, LEAF, "prop-1")
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.CORRECT
        assert len(calls) == 1
        assert sleeper.sleeps == [1.0]
        rows = store.list_outcome_rows(limit=10)
        assert rows[0].attempt.retry_count == 1
        assert problem.problem_id == rows[0].attempt.problem_id


def test_rate_limit_exhaustion_settles_as_not_applied() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway)

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            raise RateLimited(1.0, http_status=429, response_hash="r" * 64)

        gateway.on_submit = handler
        sleeper = FakeSleeper()
        service = SubmitAttemptService(
            gateway,
            store,
            FakeClock(),
            sleeper,
            SETTINGS,
            max_rate_limit_retries=1,
        )
        result = service.submit(COURSE_A, LEAF, "prop-1")
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.NOT_APPLIED
        assert len(gateway.submit_calls) == 2
        assert sleeper.sleeps == [1.0]
        rows = store.list_outcome_rows(limit=10)
        assert rows[0].attempt.retry_count == 2
        assert rows[0].attempt.status.value == "settled"


def test_timeout_without_state_change_stays_unknown_and_blocks() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            raise SubmissionUncertain("read timed out", http_status=504, response_hash="u" * 64)

        gateway.on_submit = handler
        result = submit(store, gateway)
        assert result.disposition == "unknown"
        assert result.sent
        assert result.outcome is None
        assert result.attempt is not None
        assert result.attempt.status.value == "unknown"
        assert result.attempt.http_status == 504
        assert len(gateway.submit_calls) == 1
        unresolved = store.list_unsettled_attempts()
        assert len(unresolved) == 1
        assert unresolved[0].status.value == "unknown"

        with pytest.raises(StateUnknown):
            submit(store, gateway)
        assert len(gateway.submit_calls) == 1

        reconcile = ReconcileService(gateway, store, FakeClock())
        still = reconcile.reconcile(COURSE_A)
        assert len(still.unresolved) == 1
        assert still.resolved == ()
        assert len(gateway.submit_calls) == 1

        gateway.mark_correct(problem, ["true"])
        resolved = reconcile.reconcile(COURSE_A)
        assert resolved.resolved[0].classification is OutcomeClassification.CORRECT
        assert resolved.unresolved == ()
        assert store.list_unsettled_attempts() == []
        assert len(gateway.submit_calls) == 1
        assert store.list_outcome_rows(limit=5)[0].outcome.classification is (
            OutcomeClassification.CORRECT
        )


def test_timeout_with_changed_state_is_immediately_reconciled() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway)

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            g.mark_correct(p, answers)
            raise SubmissionUncertain("connection reset after send")

        gateway.on_submit = handler
        result = submit(store, gateway)
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.CORRECT
        assert len(gateway.submit_calls) == 1
        assert store.list_unsettled_attempts() == []


def test_4xx_rejection_settles_not_applied() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway)

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            p: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            return SubmitReceipt(http_status=400, accepted=False, response_blob_sha="e" * 64)

        gateway.on_submit = handler
        result = submit(store, gateway)
        assert result.disposition == "settled"
        assert result.outcome is not None
        assert result.outcome.classification is OutcomeClassification.NOT_APPLIED
        assert len(gateway.submit_calls) == 1
        assert store.list_unsettled_attempts() == []


def test_2xx_without_observed_state_change_becomes_unknown() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway)
        gateway.on_submit = gateway.default_accept_handler(correct=True, mutate=False)
        sleeper = FakeSleeper()
        service = SubmitAttemptService(
            gateway,
            store,
            FakeClock(),
            sleeper,
            SETTINGS,
            state_poll_attempts=2,
            state_poll_delay_s=0.5,
        )
        result = service.submit(COURSE_A, LEAF, "prop-1")
        assert result.disposition == "unknown"
        assert result.outcome is None
        assert result.attempt is not None
        assert result.attempt.status.value == "unknown"
        assert len(gateway.submit_calls) == 1
        assert sleeper.sleeps == [0.5]
        assert len(store.list_unsettled_attempts()) == 1


def test_reconcile_settles_responded_attempt_from_matching_state() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        problem, _proposal = prepare(store, gateway)
        gateway.on_submit = gateway.default_accept_handler(correct=True, mutate=False)
        service = SubmitAttemptService(
            gateway, store, FakeClock(), FakeSleeper(), SETTINGS, state_poll_attempts=1
        )
        first = service.submit(COURSE_A, LEAF, "prop-1")
        assert first.disposition == "unknown"
        gateway.mark_correct(problem, ["true"])
        report = ReconcileService(gateway, store, FakeClock()).reconcile(COURSE_A)
        assert len(report.resolved) == 1
        assert report.unresolved == ()
        assert report.resolved[0].classification is OutcomeClassification.CORRECT
        assert len(gateway.submit_calls) == 1
        assert store.list_unsettled_attempts() == []


def test_reconcile_keeps_unresolved_2xx_without_state_change_as_unknown(
    store: SqliteStateStore,
) -> None:
    gateway = FakeGateway(store)
    prepare(store, gateway)
    gateway.on_submit = gateway.default_accept_handler(correct=True, mutate=False)
    service = SubmitAttemptService(
        gateway, store, FakeClock(), FakeSleeper(), SETTINGS, state_poll_attempts=1
    )
    first = service.submit(COURSE_A, LEAF, "prop-1")
    assert first.disposition == "unknown"

    report = ReconcileService(gateway, store, FakeClock()).reconcile(COURSE_A)
    assert report.resolved == ()
    assert len(report.unresolved) == 1
    assert report.unresolved[0].classification is OutcomeClassification.UNKNOWN
    assert len(gateway.submit_calls) == 1


def test_policy_rejects_dry_run_without_sending() -> None:
    with SqliteStateStore(":memory:") as store:
        gateway = FakeGateway(store)
        prepare(store, gateway)
        service = SubmitAttemptService(gateway, store, FakeClock(), FakeSleeper(), SETTINGS)
        result = service.submit(COURSE_A, LEAF, "prop-1", mode=RunMode.DRY_RUN)
        assert result.disposition == "denied"
        assert result.decision is not None
        assert result.decision.reason is PolicyReason.DRY_RUN
        assert gateway.submit_calls == []
        assert store.list_unsettled_attempts() == []
