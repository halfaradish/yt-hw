from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from tests.fakes import FakeClock, FakeGateway, FakeSleeper, three_problem_set

from yt_hw.adapters.solver import (
    AgentAnswerSolver,
    AgentSheetError,
    ManualSolver,
)
from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.application.usecases.course import CourseService
from yt_hw.application.usecases.run import RunService
from yt_hw.bootstrap import build_context
from yt_hw.config import load_config
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import PolicyReason, ProposalStatus, RunMode
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.proposal import PolicySettings, SolveRequest, SolverInfo

LEAF = "leaf-1"
SETTINGS = PolicySettings(min_confidence=0.75, max_submissions_per_run=20)
JUDGE, SINGLE, FILL = three_problem_set()


def _sheet() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "answers": [
            {
                "problem_id": "p-1001",
                "fingerprint": JUDGE.fingerprint,
                "answers": ["true"],
                "confidence": 0.95,
                "explanation": "合成解释",
            },
            {
                "problem_id": "p-1002",
                "fingerprint": SINGLE.fingerprint,
                "answers": ["A"],
                "confidence": 0.90,
                "explanation": "合成解释",
            },
            {
                "problem_id": "p-1003",
                "fingerprint": FILL.fingerprint,
                "answers": ["12H", "34H"],
                "confidence": 0.80,
                "explanation": "合成解释",
            },
        ],
        "refusals": [],
    }


def _request(problem: Problem) -> SolveRequest:
    return SolveRequest(problem=problem)


def test_valid_agent_sheet_returns_ready_answers_and_solver_info() -> None:
    solver = AgentAnswerSolver(_sheet())

    assert solver.info == SolverInfo(kind="agent", name="agent-answer-sheet")
    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY
    draft = solver.propose(_request(FILL))
    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["12H", "34H"]
    assert draft.confidence == pytest.approx(0.80)
    assert draft.explanation == "合成解释"
    assert draft.evidence_refs and draft.evidence_refs[0].startswith("answer-file:")


def test_missing_or_null_confidence_is_preserved_as_unknown() -> None:
    sheet = _sheet()
    del sheet["answers"][0]["confidence"]
    sheet["answers"][1]["confidence"] = None

    solver = AgentAnswerSolver(sheet)

    assert solver.propose(_request(JUDGE)).confidence is None
    assert solver.propose(_request(SINGLE)).confidence is None
    assert solver.propose(_request(FILL)).confidence == pytest.approx(0.80)


def test_refusal_and_uncovered_question_never_become_ready() -> None:
    sheet: dict[str, Any] = {
        "schema_version": 1,
        "answers": [
            {
                "problem_id": "p-1001",
                "fingerprint": JUDGE.fingerprint,
                "answers": ["true"],
                "confidence": 0.9,
            }
        ],
        "refusals": [{"problem_id": "p-1002", "reason": "题干信息不足"}],
    }
    solver = AgentAnswerSolver(sheet)

    refused = solver.propose(_request(SINGLE))
    assert refused.status is ProposalStatus.REFUSED
    assert refused.answers is None
    assert refused.failure_reason is not None
    assert "题干信息不足" in refused.failure_reason

    uncovered = solver.propose(_request(FILL))
    assert uncovered.status is ProposalStatus.FAILED
    assert uncovered.failure_reason is not None
    assert "未覆盖" in uncovered.failure_reason


def test_fingerprint_mismatch_affects_only_that_question() -> None:
    sheet = _sheet()
    sheet["answers"][1]["fingerprint"] = "stale-fingerprint"

    solver = AgentAnswerSolver(sheet)

    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY
    mismatch = solver.propose(_request(SINGLE))
    assert mismatch.status is ProposalStatus.FAILED
    assert mismatch.failure_reason is not None
    assert "fingerprint" in mismatch.failure_reason
    assert solver.propose(_request(FILL)).status is ProposalStatus.READY


def test_invalid_entry_fields_are_local_to_the_question() -> None:
    sheet = _sheet()
    sheet["answers"][1]["confidence"] = 2.0
    sheet["answers"][2]["extra"] = "not allowed"

    solver = AgentAnswerSolver(sheet)

    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY
    assert solver.propose(_request(SINGLE)).status is ProposalStatus.FAILED
    assert solver.propose(_request(FILL)).status is ProposalStatus.FAILED
    for problem in (SINGLE, FILL):
        draft = solver.propose(_request(problem))
        assert draft.failure_reason is not None
        assert "条目无效" in draft.failure_reason


@pytest.mark.parametrize("bad_confidence", [True, "0.8", 2.0])
def test_invalid_confidence_value_only_invalidates_that_entry(bad_confidence: object) -> None:
    sheet = _sheet()
    sheet["answers"][1]["confidence"] = bad_confidence

    solver = AgentAnswerSolver(sheet)

    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY
    invalid = solver.propose(_request(SINGLE))
    assert invalid.status is ProposalStatus.FAILED
    assert invalid.failure_reason is not None
    assert "条目无效" in invalid.failure_reason
    assert solver.propose(_request(FILL)).status is ProposalStatus.READY


def test_missing_fingerprint_and_empty_refusal_reason_are_per_question() -> None:
    sheet = _sheet()
    del sheet["answers"][1]["fingerprint"]
    sheet["answers"].pop(2)
    sheet["refusals"].append({"problem_id": "p-1003", "reason": "   "})

    solver = AgentAnswerSolver(sheet)

    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY
    missing_fp = solver.propose(_request(SINGLE))
    assert missing_fp.status is ProposalStatus.FAILED
    assert missing_fp.failure_reason is not None
    assert "fingerprint" in missing_fp.failure_reason
    empty_reason = solver.propose(_request(FILL))
    assert empty_reason.status is ProposalStatus.FAILED
    assert empty_reason.failure_reason is not None
    assert "refusal.reason" in empty_reason.failure_reason


@pytest.mark.parametrize(
    ("sheet", "needle"),
    [
        ({"answers": [], "refusals": []}, "schema_version"),
        ({"schema_version": 2, "answers": [], "refusals": []}, "schema_version"),
        ({"schema_version": "1", "answers": [], "refusals": []}, "schema_version"),
        ({"schema_version": 1, "answers": [], "refusals": [], "extra": 1}, "未知字段"),
        ({"schema_version": 1, "answers": {}, "refusals": []}, "answers"),
        ({"schema_version": 1, "answers": [], "refusals": {}}, "refusals"),
        (
            {
                "schema_version": 1,
                "answers": [
                    {"problem_id": "p-1", "fingerprint": "f", "answers": ["A"]},
                    {"problem_id": "p-1", "fingerprint": "f", "answers": ["B"]},
                ],
                "refusals": [],
            },
            "重复",
        ),
        (
            {
                "schema_version": 1,
                "answers": [{"problem_id": "p-1", "fingerprint": "f", "answers": ["A"]}],
                "refusals": [{"problem_id": "p-1", "reason": "no"}],
            },
            "重复",
        ),
        (
            {"schema_version": 1, "answers": [{"answers": ["A"]}], "refusals": []},
            "problem_id",
        ),
        ({"schema_version": 1, "answers": ["p-1"], "refusals": []}, "必须是对象"),
    ],
)
def test_structural_errors_reject_the_sheet(sheet: Mapping[str, object], needle: str) -> None:
    with pytest.raises(AgentSheetError) as excinfo:
        AgentAnswerSolver(sheet)

    assert isinstance(excinfo.value, ConfigError)
    assert isinstance(excinfo.value, ValueError)
    assert needle in str(excinfo.value)


def test_paths_json_reading_reports_missing_and_malformed_files(tmp_path: Path) -> None:
    valid_path = tmp_path / "answers.json"
    valid_path.write_text(json.dumps(_sheet(), ensure_ascii=False), encoding="utf-8")
    solver = AgentAnswerSolver(valid_path)
    assert solver.propose(_request(JUDGE)).status is ProposalStatus.READY

    with pytest.raises(AgentSheetError, match="无法读取"):
        AgentAnswerSolver(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    with pytest.raises(AgentSheetError, match="JSON"):
        AgentAnswerSolver(broken)
    non_utf8 = tmp_path / "latin.json"
    non_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(AgentSheetError, match="UTF-8"):
        AgentAnswerSolver(non_utf8)


def _run_agent_sheet(
    tmp_path: Path,
    sheet: Mapping[str, object],
) -> tuple[FakeGateway, SqliteStateStore, RunService]:
    store = SqliteStateStore(tmp_path / "state.db")
    gateway = FakeGateway(store)
    gateway.add_assignment(LEAF, list(three_problem_set()))
    gateway.on_submit = gateway.default_accept_handler(correct=True)
    CourseService(gateway, store).select_course("900001")
    run_service = RunService(
        gateway,
        store,
        FakeClock(),
        FakeSleeper(),
        SETTINGS,
        AgentAnswerSolver(sheet),
    )
    return gateway, store, run_service


def test_agent_sheet_runs_through_existing_submit_pipeline(tmp_path: Path) -> None:
    gateway, store, run_service = _run_agent_sheet(tmp_path, _sheet())
    try:
        report = run_service.run(RunMode.AUTO)
        assert report.exit_code == 0
        assert report.submissions == 3
        assert report.correct == 3
        assert report.skipped == 0
        assert report.errors == 0
        assert [call["problem_id"] for call in gateway.submit_calls] == [
            "p-1001",
            "p-1002",
            "p-1003",
        ]
        assert store.list_unsettled_attempts() == []
        proposals = {proposal.problem_id: proposal for proposal in store.list_proposals(30)}
        assert {proposal.solver.kind for proposal in proposals.values()} == {"agent"}
        assert all(proposal.status is ProposalStatus.READY for proposal in proposals.values())
    finally:
        store.close()


def test_mixed_agent_sheet_holds_low_confidence_and_blocks_stale_only(tmp_path: Path) -> None:
    sheet = _sheet()
    del sheet["answers"][1]["confidence"]
    sheet["answers"][2]["fingerprint"] = "stale-fingerprint"
    gateway, store, run_service = _run_agent_sheet(tmp_path, sheet)
    try:
        report = run_service.run(RunMode.AUTO)
        assert [call["problem_id"] for call in gateway.submit_calls] == ["p-1001"]
        assert report.submissions == 1
        assert report.held == 1
        assert report.skipped == 1
        assert report.errors == 0
        assert report.exit_code == 2
        assert "未提交 1" in report.summary
        actions = {action.problem_id: action for action in report.actions}
        assert actions["p-1002"].kind == "held"
        assert actions["p-1002"].proposal_status is ProposalStatus.READY
        assert actions["p-1003"].kind == "skipped"
        assert actions["p-1003"].proposal_status is ProposalStatus.FAILED
        assert actions["p-1003"].decision is not None
        assert actions["p-1003"].decision.reason is PolicyReason.NOT_READY
        assert actions["p-1003"].failure_reason is not None
        assert "fingerprint" in actions["p-1003"].failure_reason
        assert store.list_unsettled_attempts() == []
        latest = {proposal.problem_id: proposal for proposal in store.list_proposals(30)}
        assert latest["p-1001"].status is ProposalStatus.READY
        assert latest["p-1002"].status is ProposalStatus.READY
        assert latest["p-1002"].confidence is None
        assert latest["p-1003"].status is ProposalStatus.FAILED
    finally:
        store.close()


def test_invalid_answer_format_blocks_only_that_question(tmp_path: Path) -> None:
    sheet = _sheet()
    sheet["answers"][1]["answers"] = ["Z"]
    gateway, store, run_service = _run_agent_sheet(tmp_path, sheet)
    try:
        report = run_service.run(RunMode.AUTO)
        assert [call["problem_id"] for call in gateway.submit_calls] == ["p-1001", "p-1003"]
        assert report.submissions == 2
        assert report.correct == 2
        assert report.errors == 0
        assert report.skipped == 1
        assert report.exit_code == 0
        assert "未提交 1" in report.summary
        actions = {action.problem_id: action for action in report.actions}
        assert actions["p-1001"].kind == "submitted"
        assert actions["p-1002"].kind == "skipped"
        assert actions["p-1002"].proposal_status is ProposalStatus.FAILED
        assert actions["p-1002"].decision is not None
        assert actions["p-1002"].decision.reason is PolicyReason.NOT_READY
        assert actions["p-1002"].validation_issues
        assert actions["p-1003"].kind == "submitted"
        latest = {proposal.problem_id: proposal for proposal in store.list_proposals(30)}
        assert latest["p-1002"].status is ProposalStatus.FAILED
        assert latest["p-1002"].validation_issues
        assert latest["p-1003"].status is ProposalStatus.READY
    finally:
        store.close()


def test_all_per_question_failures_exit_zero_with_skipped_actions(tmp_path: Path) -> None:
    sheet = _sheet()
    for index, entry in enumerate(sheet["answers"]):
        entry["fingerprint"] = f"stale-{index}"
    gateway, store, run_service = _run_agent_sheet(tmp_path, sheet)
    try:
        report = run_service.run(RunMode.AUTO)
        assert report.exit_code == 0
        assert report.submissions == 0
        assert report.skipped == 3
        assert report.errors == 0
        assert report.held == 0
        assert gateway.submit_calls == []
        assert all(action.kind == "skipped" for action in report.actions)
        assert all(action.proposal_status is ProposalStatus.FAILED for action in report.actions)
        assert all(action.failure_reason for action in report.actions)
        assert "未提交 3" in report.summary
    finally:
        store.close()


def test_dry_run_reports_per_question_failure_as_not_ready_proposal(tmp_path: Path) -> None:
    sheet = _sheet()
    sheet["answers"][1]["answers"] = ["Z"]
    gateway, store, run_service = _run_agent_sheet(tmp_path, sheet)
    try:
        report = run_service.run(RunMode.DRY_RUN)
        assert report.exit_code == 0
        assert report.submissions == 0
        assert report.held == 0
        assert report.skipped == 1
        assert report.errors == 0
        assert gateway.submit_calls == []
        assert "跳过 1" in report.summary
        actions = {action.problem_id: action for action in report.actions}
        assert actions["p-1001"].kind == "proposal"
        assert actions["p-1001"].decision is not None
        assert actions["p-1001"].decision.reason is PolicyReason.READY
        assert actions["p-1002"].kind == "proposal"
        assert actions["p-1002"].decision is not None
        assert actions["p-1002"].decision.reason is PolicyReason.NOT_READY
        assert actions["p-1002"].proposal_status is ProposalStatus.FAILED
        assert actions["p-1002"].validation_issues
    finally:
        store.close()


def test_build_solver_agent_needs_no_llm_configuration(tmp_path: Path) -> None:
    answer_path = tmp_path / "answers.json"
    answer_path.write_text(json.dumps(_sheet(), ensure_ascii=False), encoding="utf-8")
    config = load_config({}, home_override=tmp_path / "home")
    with build_context(config) as ctx:
        solver = ctx.build_solver("agent", answers_path=answer_path)
        assert isinstance(solver, AgentAnswerSolver)
        with pytest.raises(ConfigError, match="--answers"):
            ctx.build_solver("agent")
        # The manual solver remains the default for an explicit sheet path.
        manual_path = tmp_path / "manual.json"
        manual_path.write_text('{"p-1001": ["true"]}', encoding="utf-8")
        assert isinstance(ctx.build_solver("auto", answers_path=manual_path), ManualSolver)
