from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from yt_hw.adapters.solver import ManualSheetError, ManualSolver
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.enums import ProposalStatus, QuestionType
from yt_hw.domain.model.problem import Option, Problem, ProblemRef
from yt_hw.domain.model.proposal import ProposalDraft, SolveRequest, SolverInfo


def _problem(problem_id: str = "p-1") -> Problem:
    return Problem(
        ref=ProblemRef(
            leaf_id="leaf-1",
            exercise_id="ex-1",
            problem_id=problem_id,
            index=1,
        ),
        type=QuestionType.SINGLE,
        type_text="单选题",
        score=2.0,
        stem="示例题干",
        options=(Option(key="A", text="甲"), Option(key="B", text="乙")),
        blanks=(),
        images=(),
        fingerprint="fp-test",
        decode_version="test-v1",
    )


def _request(problem_id: str = "p-1") -> SolveRequest:
    return SolveRequest(problem=_problem(problem_id))


def _canonical_digest12(document: object) -> str:
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def test_info_identifies_the_manual_answer_sheet_solver() -> None:
    solver: AnswerSolver = ManualSolver({"p-1": ["A"]})

    assert solver.info == SolverInfo(kind="manual", name="manual-answer-sheet")
    assert solver.info.model is None
    assert solver.info.prompt_version is None


def test_wrapper_shape_returns_ready_with_defaults_and_evidence() -> None:
    sheet: dict[str, object] = {
        "answers": {
            "p-1": ["B"],
            "p-2": {
                "answers": ["A", "C"],
                "confidence": 0.8,
                "explanation": "排除法",
            },
        }
    }
    solver: AnswerSolver = ManualSolver(sheet)

    first = solver.propose(_request("p-1"))

    assert first == ProposalDraft(
        status=ProposalStatus.READY,
        answers=["B"],
        confidence=1.0,
        explanation="manual",
        evidence_refs=[f"answer-file:{_canonical_digest12(sheet)}"],
    )
    second = solver.propose(_request("p-2"))
    assert second.status is ProposalStatus.READY
    assert second.answers == ["A", "C"]
    assert second.confidence == pytest.approx(0.8)
    assert second.explanation == "排除法"
    assert second.evidence_refs == first.evidence_refs
    assert second.failure_reason is None


def test_direct_mapping_with_short_entries_is_supported() -> None:
    sheet: dict[str, object] = {"p-1": ["A"], "p-2": ["true"]}
    solver = ManualSolver(sheet)

    first = solver.propose(_request("p-1"))
    second = solver.propose(_request("p-2"))

    assert first.status is ProposalStatus.READY
    assert first.answers == ["A"]
    assert first.evidence_refs == [f"answer-file:{_canonical_digest12(sheet)}"]
    assert second.status is ProposalStatus.READY
    assert second.answers == ["true"]


def test_direct_mapping_with_entry_objects_is_supported() -> None:
    sheet: dict[str, object] = {
        "p-1": {
            "answers": [" 12 ", "abc"],
            "confidence": 0.99,
            "explanation": "按空位顺序填写",
        },
        "p-2": ["B"],
    }
    solver = ManualSolver(sheet)

    filled = solver.propose(_request("p-1"))
    short = solver.propose(_request("p-2"))

    assert filled.status is ProposalStatus.READY
    assert filled.answers == [" 12 ", "abc"]
    assert filled.confidence == pytest.approx(0.99)
    assert filled.explanation == "按空位顺序填写"
    assert short.status is ProposalStatus.READY
    assert short.answers == ["B"]
    assert short.confidence == 1.0
    assert short.explanation == "manual"


def test_wrapper_accepts_mixed_short_and_entry_objects() -> None:
    sheet: dict[str, object] = {
        "answers": {
            "p-1": ["A"],
            "p-2": {"answers": ["false"], "confidence": 0.5},
        }
    }
    solver = ManualSolver(sheet)

    assert solver.propose(_request("p-1")).answers == ["A"]
    second = solver.propose(_request("p-2"))
    assert second.status is ProposalStatus.READY
    assert second.answers == ["false"]
    assert second.confidence == pytest.approx(0.5)
    assert second.explanation == "manual"


def test_answers_are_returned_verbatim_without_answer_validation() -> None:
    solver = ManualSolver({"p-1": [" b "], "p-2": ["NOT-A-KEY"]})

    assert solver.propose(_request("p-1")).answers == [" b "]
    invalid = solver.propose(_request("p-2"))
    assert invalid.status is ProposalStatus.READY
    assert invalid.answers == ["NOT-A-KEY"]


def test_problem_id_named_answers_can_use_entry_shape() -> None:
    sheet: dict[str, object] = {
        "answers": {
            "answers": ["A"],
            "confidence": 0.6,
            "explanation": "问题 ID 恰好叫 answers",
        }
    }
    solver = ManualSolver(sheet)

    draft = solver.propose(_request("answers"))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]
    assert draft.confidence == pytest.approx(0.6)
    assert draft.explanation == "问题 ID 恰好叫 answers"


def test_wrapper_can_contain_a_problem_id_named_answers() -> None:
    solver = ManualSolver({"answers": {"answers": ["A"]}})

    draft = solver.propose(_request("answers"))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]


def test_missing_problem_is_refused_with_evidence() -> None:
    sheet: dict[str, object] = {"p-1": ["A"]}
    solver: AnswerSolver = ManualSolver(sheet)

    draft = solver.propose(_request("p-missing"))

    assert draft.status is ProposalStatus.REFUSED
    assert draft.answers is None
    assert draft.confidence is None
    assert draft.failure_reason is not None
    assert "p-missing" in draft.failure_reason
    assert draft.evidence_refs == [f"answer-file:{_canonical_digest12(sheet)}"]


def test_empty_sheet_refuses_every_problem() -> None:
    solver = ManualSolver({})

    draft = solver.propose(_request("p-1"))

    assert draft.status is ProposalStatus.REFUSED
    assert draft.failure_reason is not None
    assert "p-1" in draft.failure_reason


def test_loads_json_file_path_and_hashes_file_bytes(tmp_path: Path) -> None:
    payload = {
        "answers": {
            "p-1": {
                "answers": ["A"],
                "confidence": 0.7,
                "explanation": "来自文件",
            }
        }
    }
    path = tmp_path / "answer-sheet.json"
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(raw)

    solver: AnswerSolver = ManualSolver(path)
    draft = solver.propose(_request("p-1"))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]
    assert draft.confidence == pytest.approx(0.7)
    assert draft.explanation == "来自文件"
    assert draft.evidence_refs == [f"answer-file:{hashlib.sha256(raw).hexdigest()[:12]}"]
    by_string = ManualSolver(str(path))
    assert by_string.propose(_request("p-1")).answers == ["A"]


def test_file_hash_reflects_raw_file_bytes(tmp_path: Path) -> None:
    payload = {"answers": {"p-1": ["A"]}}
    path_a = tmp_path / "compact.json"
    path_b = tmp_path / "pretty.json"
    path_a.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    path_b.write_text(json.dumps(payload, indent=4), encoding="utf-8")

    ref_a = ManualSolver(path_a).propose(_request()).evidence_refs[0]
    ref_b = ManualSolver(path_b).propose(_request()).evidence_refs[0]

    assert ref_a.startswith("answer-file:")
    assert ref_b.startswith("answer-file:")
    assert ref_a != ref_b


def test_missing_file_is_reported_at_construction(tmp_path: Path) -> None:
    missing = tmp_path / "missing-answers.json"

    with pytest.raises(ManualSheetError) as excinfo:
        ManualSolver(missing)

    message = str(excinfo.value)
    assert "无法读取人工答案表" in message
    assert "missing-answers.json" in message
    assert isinstance(excinfo.value, ConfigError)
    assert isinstance(excinfo.value, ValueError)


def test_broken_json_file_is_reported_at_construction(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text('{"answers": {"p-1": ["A"]}', encoding="utf-8")

    with pytest.raises(ManualSheetError, match="不是合法 JSON") as excinfo:
        ManualSolver(path)

    assert "broken.json" in str(excinfo.value)


def test_non_utf8_file_is_reported_at_construction(tmp_path: Path) -> None:
    path = tmp_path / "latin.json"
    path.write_bytes(b'{"p-1": ["\xff"]}')

    with pytest.raises(ManualSheetError, match="UTF-8"):
        ManualSolver(path)


def test_non_object_json_file_is_reported_at_construction(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text('["p-1"]', encoding="utf-8")

    with pytest.raises(ManualSheetError, match="顶层") as excinfo:
        ManualSolver(path)

    assert "list.json" in str(excinfo.value)


def test_invalid_entry_in_file_reports_path_and_problem_id(tmp_path: Path) -> None:
    path = tmp_path / "bad-entry.json"
    payload = {"answers": {"p-9": {"answers": ["A"], "confidence": 2}}}
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ManualSheetError) as excinfo:
        ManualSolver(path)

    message = str(excinfo.value)
    assert "bad-entry.json" in message
    assert "p-9" in message
    assert "confidence" in message


_INVALID_ENTRIES: list[tuple[Mapping[str, object], str]] = [
    ({"p-1": "A"}, "p-1"),
    ({"p-1": []}, "p-1"),
    ({"p-1": None}, "p-1"),
    ({"p-1": {"answers": "A"}}, "p-1"),
    ({"p-1": {"confidence": 0.5}}, "p-1"),
    ({"p-1": {"answers": ["A"], "confidence": 1.5}}, "confidence"),
    ({"p-1": {"answers": ["A"], "confidence": 0.5, "bogus": 1}}, "bogus"),
    ({"p-1": {"answers": [1]}}, "answers"),
    ({"p-1": {"answers": []}}, "p-1"),
    ({"p-1": ["A"], "p-2": {"confidence": 0.5}}, "p-2"),
]


@pytest.mark.parametrize(("sheet", "needle"), _INVALID_ENTRIES)
def test_invalid_entries_are_rejected(sheet: Mapping[str, object], needle: str) -> None:
    with pytest.raises(ManualSheetError) as excinfo:
        ManualSolver(sheet)

    assert needle in str(excinfo.value)
    assert isinstance(excinfo.value, ConfigError)
    assert isinstance(excinfo.value, ValueError)


def test_explicit_null_confidence_is_preserved_for_the_low_confidence_gate() -> None:
    sheet: Mapping[str, object] = {
        "p-1": {"answers": ["A"], "confidence": None, "explanation": "not sure"}
    }
    solver: AnswerSolver = ManualSolver(sheet)

    draft = solver.propose(_request("p-1"))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]
    assert draft.confidence is None
    assert draft.explanation == "not sure"
