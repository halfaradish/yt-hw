from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.factories import make_problem
from tests.fakes import (
    COURSE_A,
    FakeClock,
    FakeGateway,
    FakeSleeper,
    StaticSolver,
    three_problem_set,
)

from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.application.ports.gateway import SubmitReceipt
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.review import ReviewService
from yt_hw.application.usecases.run import RunService
from yt_hw.domain.errors import ConfigError, SubmissionUncertain
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    PolicyReason,
    ProposalStatus,
    QuestionType,
    RunMode,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import PolicySettings

LEAF = "leaf-1"
SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)


def build(
    gateway: FakeGateway,
    store: SqliteStateStore,
    solver: StaticSolver,
    settings: PolicySettings = SETTINGS,
) -> RunService:
    return RunService(gateway, store, FakeClock(), FakeSleeper(), settings, solver)


def test_auto_run_solves_all_objective_questions_in_one_round(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver(
            {
                "p-1001": ["true"],
                "p-1002": ["A"],
                "p-1003": ["12H", "34H"],
            }
        )
        report = build(gateway, store, solver).run(RunMode.AUTO)
        assert report.exit_code == 0
        assert report.submissions == 3
        assert report.correct == 3
        assert report.wrong == 0
        assert report.held == 0
        assert report.errors == 0
        assert len(report.actions) == 3
        assert all(action.kind == "submitted" for action in report.actions)
        assert all(action.outcome is OutcomeClassification.CORRECT for action in report.actions)
        assert [call["problem_id"] for call in gateway.submit_calls] == [
            "p-1001",
            "p-1002",
            "p-1003",
        ]
        assert len(solver.requests) == 3
        assert len(store.list_outcome_rows(limit=10)) == 3
        assert store.list_unsettled_attempts() == []
        assert all(row.attempt.status.value == "settled" for row in store.list_outcome_rows(10))


def test_max_submissions_limit_pauses_with_exit_two(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver({"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]})
        settings = PolicySettings(min_confidence=0.75, max_submissions_per_run=1)
        report = build(gateway, store, solver, settings).run(RunMode.AUTO)
        assert report.exit_code == 2
        assert report.limit_reached
        assert report.submissions == 1
        assert report.correct == 1
        assert len(gateway.submit_calls) == 1
        assert len(store.list_outcome_rows(limit=10)) == 1


def test_low_confidence_holds_everything_without_posting(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver(
            {"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]},
            confidence=0.2,
        )
        report = build(gateway, store, solver).run(RunMode.AUTO)
        assert report.exit_code == 2
        assert report.held == 3
        assert report.submissions == 0
        assert gateway.submit_calls == []
        assert all(
            action.decision is not None
            and action.decision.reason is PolicyReason.LOW_CONFIDENCE
            and action.kind == "held"
            for action in report.actions
        )
        assert store.list_unsettled_attempts() == []


def test_last_chance_held_then_confirmed_reuses_proposal_without_resolving_twice(
    tmp_path: Path,
) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        gateway.set_state("p-1001", count=2, my_count=1, is_right=False, my_score=0.0)
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver({"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]})
        first = build(gateway, store, solver).run(RunMode.AUTO)
        assert first.exit_code == 2
        assert first.held == 1
        assert first.submissions == 2
        assert first.correct == 2
        assert "p-1001" not in [call["problem_id"] for call in gateway.submit_calls]
        proposals_before = len(solver.requests)
        assert proposals_before == 3

        latest = store.latest_proposal("p-1001")
        assert latest is not None
        confirmation = ReviewService(store, FakeClock()).approve(latest.id, SETTINGS)
        assert confirmation.answers_hash

        second = build(gateway, store, solver).run(RunMode.AUTO)
        assert second.exit_code == 0
        assert second.submissions == 1
        assert second.correct == 1
        assert second.held == 0
        assert len(solver.requests) == proposals_before
        assert second.actions[0].proposal_id == latest.id
        assert gateway.submit_calls[-1]["problem_id"] == "p-1001"
        assert store.list_unsettled_attempts() == []


def test_unknown_submission_stops_round_and_blocks_until_reconciled(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))

        def handler(
            g: FakeGateway,
            course: CourseSummary,
            problem: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            if problem.problem_id == "p-1001":
                raise SubmissionUncertain("network lost")
            g.mark_correct(problem, answers)
            return SubmitReceipt(http_status=200, accepted=True, response_blob_sha="a" * 64)

        gateway.on_submit = handler
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver({"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]})
        first = build(gateway, store, solver).run(RunMode.AUTO)
        assert first.exit_code == 3
        assert first.unknown == 1
        assert first.submissions == 1
        assert [call["problem_id"] for call in gateway.submit_calls] == ["p-1001"]
        assert first.actions[-1].kind == "blocked"
        assert store.list_unsettled_attempts()

        blocked = build(gateway, store, solver).run(RunMode.AUTO)
        assert blocked.exit_code == 3
        assert blocked.submissions == 0
        assert len(gateway.submit_calls) == 1
        assert blocked.actions[0].kind == "blocked"

        gateway.mark_correct(gateway.assignments[LEAF][0], ["true"])
        recovered = build(gateway, store, solver).run(RunMode.AUTO)
        assert recovered.exit_code == 0
        assert recovered.submissions == 2
        assert recovered.correct == 2
        assert store.list_unsettled_attempts() == []
        assert [call["problem_id"] for call in gateway.submit_calls] == [
            "p-1001",
            "p-1002",
            "p-1003",
        ]


def test_dry_run_and_review_never_post_and_show_proposals(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver({"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]})
        for mode in (RunMode.DRY_RUN, RunMode.REVIEW):
            before = len(solver.requests)
            report = build(gateway, store, solver).run(mode)
            assert report.exit_code == 0
            assert len(report.actions) == 3
            assert len(solver.requests) == before + 3
            assert all(action.kind == "proposal" for action in report.actions)
            assert gateway.submit_calls == []
            assert store.list_unsettled_attempts() == []
            assert provider_count(store) == 0


def provider_count(store: SqliteStateStore) -> int:
    """No outcomes should exist after preview modes."""

    return len(store.list_outcome_rows(limit=50))


def test_assignment_with_subjective_question_is_skipped_entirely(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        essay = make_problem(QuestionType.SUBJECTIVE, problem_id="p-9001", index=2, stem="请论述")
        objective = make_problem(QuestionType.SINGLE, problem_id="p-9002", index=1)
        gateway.add_assignment(LEAF, [objective, essay])
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver({"p-9002": ["A"]})
        report = build(gateway, store, solver).run(RunMode.AUTO)
        assert report.exit_code == 0
        assert report.actions == ()
        assert gateway.submit_calls == []
        assert solver.requests == []
        assert gateway.exercise_calls == []


def test_refused_solver_is_skipped_while_other_questions_still_run(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        gateway.on_submit = gateway.default_accept_handler(correct=True)
        CourseService(gateway, store).select_course("900001")
        solver = StaticSolver(
            {"p-1001": ["true"], "p-1002": ["A"], "p-1003": ["12H", "34H"]},
            statuses={"p-1001": ProposalStatus.REFUSED},
        )
        report = build(gateway, store, solver).run(RunMode.AUTO)
        assert report.exit_code == 0
        assert report.correct == 2
        assert report.submissions == 2
        assert report.skipped == 1
        assert "p-1001" not in [call["problem_id"] for call in gateway.submit_calls]


def test_run_without_selected_course_fails_before_network(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.add_assignment(LEAF, list(three_problem_set()))
        solver = StaticSolver({})
        with pytest.raises(ConfigError, match="尚未选择课程"):
            build(gateway, store, solver).run(RunMode.AUTO)
        assert gateway.exercise_calls == []
        assert gateway.submit_calls == []
        assert COURSE_A.classroom_id == "900001"
