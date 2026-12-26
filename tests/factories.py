"""Synthetic, de-identified domain factories used across tests."""

from __future__ import annotations

from datetime import UTC, datetime

from yt_hw.domain.model.enums import (
    ProblemStateStatus,
    ProposalStatus,
    QuestionType,
)
from yt_hw.domain.model.problem import (
    Blank,
    ExerciseBundle,
    LeafInfo,
    Option,
    Problem,
    ProblemRef,
    QuestionLink,
)
from yt_hw.domain.model.proposal import AnswerProposal, SolverInfo
from yt_hw.domain.model.snapshot import (
    BlankFeedback,
    ProblemSnapshot,
    SubjectiveAnswerSnapshot,
)
from yt_hw.domain.rules.fingerprint import problem_fingerprint

T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def make_problem(
    qtype: QuestionType = QuestionType.JUDGE,
    *,
    problem_id: str = "p-1001",
    leaf_id: str = "leaf-1",
    exercise_id: str = "ex-1",
    index: int = 1,
    stem: str = "测试题干",
    options: list[Option] | None = None,
    blanks: list[Blank] | None = None,
    score: float = 2.0,
    allow_results: tuple[str, ...] = (),
    links: tuple[QuestionLink, ...] = (),
) -> Problem:
    if options is None:
        if qtype is QuestionType.SINGLE:
            options = [Option(key="A", text="正确项"), Option(key="B", text="干扰项")]
        elif qtype is QuestionType.MULTIPLE:
            options = [
                Option(key="A", text="甲"),
                Option(key="B", text="乙"),
                Option(key="C", text="丙"),
            ]
        elif qtype is QuestionType.JUDGE:
            options = [Option(key="true", text="正确"), Option(key="false", text="错误")]
        else:
            options = []
    if blanks is None:
        blanks = (
            [Blank(number=1, score=score / 2), Blank(number=2, score=score / 2)]
            if qtype is QuestionType.FILL
            else []
        )
    ref = ProblemRef(
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        problem_id=problem_id,
        index=index,
    )
    return Problem(
        ref=ref,
        type=qtype,
        type_text=qtype.value,
        score=score,
        stem=stem,
        options=tuple(options),
        blanks=tuple(blanks),
        allow_results=allow_results,
        links=links,
        fingerprint=problem_fingerprint(
            qtype,
            stem,
            tuple(options),
            tuple(blanks),
            allow_results=allow_results,
            links=links,
        ),
        decode_version="test-v1",
    )


def make_snapshot(
    problem_id: str = "p-1001",
    *,
    snapshot_id: str = "s-1",
    count: int | None = 3,
    my_count: int | None = 0,
    is_right: bool | None = None,
    my_score: float | None = None,
    status: int | None = None,
    submit_time: str | None = None,
    subjective_answer: SubjectiveAnswerSnapshot | None = None,
    per_blank: dict[int, BlankFeedback] | None = None,
    revealed: dict[str, list[str]] | list[str] | None = None,
    raw_hash: str = "raw-hash",
    observed_at: datetime = T0,
    leaf_id: str = "leaf-1",
    exercise_id: str = "ex-1",
) -> ProblemSnapshot:
    return ProblemSnapshot(
        id=snapshot_id,
        problem_id=problem_id,
        leaf_id=leaf_id,
        exercise_id=exercise_id,
        observed_at=observed_at,
        count=count,
        my_count=my_count,
        is_right=is_right,
        my_score=my_score,
        status=status,
        my_answers=None,
        subjective_answer=subjective_answer,
        per_blank=per_blank or {},
        submit_time=submit_time,
        revealed_answers=revealed,
        raw_hash=raw_hash,
    )


def make_proposal(
    problem: Problem | None = None,
    snapshot: ProblemSnapshot | None = None,
    answers: list[str] | None = None,
    *,
    proposal_id: str = "prop-1",
    confidence: float | None = 0.95,
    status: ProposalStatus = ProposalStatus.READY,
    validation_issues: list[str] | None = None,
    created_at: datetime = T0,
) -> AnswerProposal:
    problem = problem or make_problem()
    snapshot = snapshot or make_snapshot(problem_id=problem.problem_id)
    return AnswerProposal(
        id=proposal_id,
        problem_id=problem.problem_id,
        snapshot_id=snapshot.id,
        status=status,
        answers=answers if answers is not None else ["true"],
        confidence=confidence,
        explanation="synthetic",
        validation_issues=validation_issues or [],
        solver=SolverInfo(kind="test", name="factory"),
        created_at=created_at,
    )


def make_bundle(
    *,
    leaf_id: str = "leaf-1",
    exercise_id: str = "ex-1",
    problem: Problem | None = None,
    snapshot: ProblemSnapshot | None = None,
    title: str = "测试作业",
) -> ExerciseBundle:
    problem = problem or make_problem()
    snapshot = snapshot or make_snapshot(problem_id=problem.problem_id)
    return ExerciseBundle(
        leaf=LeafInfo(
            leaf_id=leaf_id,
            exercise_id=exercise_id,
            sku_id="sku-1",
            title=title,
        ),
        problems=(problem,),
        snapshots=(snapshot,),
        raw_hash="raw-hash",
        font_hash=None,
        decode_version="test-v1",
    )


def assert_state(problem_id: str = "p-1001") -> None:
    """Placeholder hook for readability in tests that derive state."""

    assert problem_id
    assert ProblemStateStatus.OPEN.value == "open"
