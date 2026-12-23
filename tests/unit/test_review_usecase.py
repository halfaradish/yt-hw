from __future__ import annotations

from pathlib import Path

import pytest
from tests.factories import make_problem, make_proposal
from tests.fakes import COURSE_A, FakeClock, FakeGateway

from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.application.usecases.review import ReviewService
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import (
    ProblemStateStatus,
    ProposalStatus,
    QuestionType,
)
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import AnswerProposal, PolicySettings
from yt_hw.domain.rules.answer_format import answers_hash

SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)
LEAF = "leaf-1"


def setup(
    store: SqliteStateStore,
    gateway: FakeGateway,
    *,
    count: int | None = 2,
    my_count: int | None = 1,
    is_right: bool | None = False,
    answers: list[str] | None = None,
    confidence: float | None = 0.95,
    status: ProposalStatus = ProposalStatus.READY,
) -> tuple[Problem, AnswerProposal]:
    problem = make_problem(QuestionType.JUDGE, problem_id="p-1001")
    gateway.add_assignment(LEAF, [problem])
    gateway.set_state(
        problem.problem_id,
        count=count,
        my_count=my_count,
        is_right=is_right,
        my_score=0.0 if my_count else None,
    )
    bundle = gateway.fetch_exercise(COURSE_A, LEAF)
    store.save_exercise_bundle(bundle)
    proposal = make_proposal(
        problem,
        bundle.snapshots[0],
        answers if answers is not None else ["true"],
        proposal_id="prop-1",
        confidence=confidence,
        status=status,
    )
    store.save_proposal(proposal)
    return problem, proposal


def test_list_items_exposes_last_chance_decision(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        setup(store, gateway)
        service = ReviewService(store, FakeClock())
        items = service.list_items(SETTINGS)
        assert len(items) == 1
        item = items[0]
        assert item.problem is not None
        assert item.snapshot is not None
        assert item.approved is False
        assert item.decision is not None
        assert item.decision.requires_confirmation
        assert item.snapshot.derive_status() is ProblemStateStatus.OPEN


def test_approve_records_exact_hash_and_is_idempotent(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        problem, proposal = setup(store, gateway, answers=["true"])
        service = ReviewService(store, FakeClock())
        confirmation = service.approve(proposal.id, SETTINGS)
        assert confirmation.problem_id == problem.problem_id
        assert confirmation.proposal_id == proposal.id
        assert confirmation.answers_hash == answers_hash(problem.problem_id, ["true"])
        again = service.approve(proposal.id, SETTINGS)
        assert again.id == confirmation.id
        assert gateway.submit_calls == []
        assert store.list_unsettled_attempts() == []
        items = service.list_items(SETTINGS)
        assert items[0].approved is True
        assert items[0].decision is not None
        assert items[0].decision.allowed
        stored = store.find_confirmation(problem.problem_id, confirmation.answers_hash)
        assert stored is not None and stored.id == confirmation.id


def test_approve_rejects_low_confidence_and_not_ready(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        _problem, low = setup(store, gateway, confidence=0.5)
        service = ReviewService(store, FakeClock())
        with pytest.raises(ConfigError, match="置信度"):
            service.approve(low.id, SETTINGS)
        refused = make_proposal(
            status=ProposalStatus.REFUSED, proposal_id="prop-refused", confidence=None
        )
        store.save_proposal(refused)
        with pytest.raises(ConfigError):
            service.approve(refused.id, SETTINGS)
        assert (
            store.find_confirmation(low.problem_id, answers_hash(low.problem_id, ["true"])) is None
        )


def test_approve_rejects_already_correct_or_exhausted_state(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        _problem, proposal = setup(store, gateway, count=2, my_count=2, is_right=True)
        service = ReviewService(store, FakeClock())
        with pytest.raises(ConfigError, match="已答对"):
            service.approve(proposal.id, SETTINGS)
    with SqliteStateStore(tmp_path / "state-2.db") as store:
        gateway = FakeGateway(store)
        _problem, proposal = setup(store, gateway, count=2, my_count=2, is_right=False)
        with pytest.raises(ConfigError, match="不可作答"):
            ReviewService(store, FakeClock()).approve(proposal.id, SETTINGS)


def test_edit_creates_new_manual_proposal_bound_to_new_answers(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        problem, original = setup(store, gateway, answers=["false"], confidence=0.2)
        service = ReviewService(store, FakeClock())
        edited = service.edit(original.id, '["true"]', confidence=1.0, explanation="人工修订")
        assert edited.id != original.id
        assert edited.answers == ["true"]
        assert edited.status is ProposalStatus.READY
        assert edited.solver.kind == "manual"
        assert edited.solver.name == "review-edit"
        assert edited.validation_issues == []
        assert store.get_proposal(edited.id) is not None
        assert (
            store.find_confirmation(problem.problem_id, answers_hash(problem.problem_id, ["true"]))
            is None
        )
        confirmation = service.approve(edited.id, SETTINGS)
        assert confirmation.answers_hash == answers_hash(problem.problem_id, ["true"])
        assert (
            store.find_confirmation(problem.problem_id, answers_hash(problem.problem_id, ["true"]))
            is not None
        )
        assert store.latest_proposal(problem.problem_id).id == edited.id  # type: ignore[union-attr]


def test_edit_rejects_malformed_json_and_invalid_answer_format(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        _problem, original = setup(store, gateway)
        service = ReviewService(store, FakeClock())
        with pytest.raises(ConfigError, match="JSON"):
            service.edit(original.id, "not-json")
        with pytest.raises(ConfigError, match="JSON 字符串数组"):
            service.edit(original.id, '"true"')
        with pytest.raises(ConfigError):
            service.edit(original.id, '["maybe"]')
        with pytest.raises(ConfigError):
            service.edit(original.id, '["true"]', confidence=2.0)


def test_edit_unknown_proposal_is_a_config_error(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        with pytest.raises(ConfigError):
            ReviewService(store, FakeClock()).edit("missing", '["true"]')
        with pytest.raises(ConfigError):
            ReviewService(store, FakeClock()).approve("missing", SETTINGS)
