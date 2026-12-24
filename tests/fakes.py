"""In-memory gateway/solver fakes for deterministic application-layer tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from tests.factories import T0, make_problem, make_snapshot
from yt_hw.application.ports.gateway import SubmitReceipt
from yt_hw.domain.model.course import (
    AssignmentPlan,
    CourseSummary,
    ProblemPlan,
    TodoItem,
)
from yt_hw.domain.model.enums import ProposalStatus, QuestionType
from yt_hw.domain.model.problem import (
    ExerciseBundle,
    ExerciseStateBundle,
    LeafInfo,
    Problem,
)
from yt_hw.domain.model.proposal import ProposalDraft, SolveRequest, SolverInfo
from yt_hw.domain.model.snapshot import BlankFeedback, ProblemSnapshot

COURSE_A = CourseSummary(
    classroom_id="900001",
    classroom_name="测试课程-01班",
    course_name="测试课程",
    university_id="100",
    sku_id="200002",
    teacher_name="测试教师",
)
COURSE_B = CourseSummary(
    classroom_id="900009",
    classroom_name="另一门课-01班",
    course_name="另一门课",
    university_id="100",
    sku_id="200009",
    teacher_name="测试教师",
)


@dataclass
class FakeState:
    count: int | None = 3
    my_count: int | None = 0
    is_right: bool | None = None
    my_score: float | None = None
    per_blank: dict[int, BlankFeedback] = field(default_factory=dict)
    revealed: dict[str, list[str]] | list[str] | None = None


class FakeGateway:
    def __init__(self, store: object | None = None) -> None:
        self.store = store
        self.courses: list[CourseSummary] = [COURSE_A]
        self.course = COURSE_A
        self.assignments: dict[str, tuple[Problem, ...]] = {}
        self.titles: dict[str, str] = {}
        self.todos: list[TodoItem] = []
        self.states: dict[str, FakeState] = {}
        self.leaf_locked: dict[str, bool] = {}
        self.submit_calls: list[dict[str, object]] = []
        self.saw_prepared_before_submit = False
        self.on_submit: (
            Callable[[FakeGateway, CourseSummary, Problem, Sequence[str]], SubmitReceipt] | None
        ) = None
        self.exercise_calls: list[str] = []
        self.state_calls: list[str] = []
        self._seq = 0
        self._submitted_answer: dict[str, list[str]] = {}

    # ---- setup helpers ----
    def add_assignment(
        self,
        leaf_id: str,
        problems: Sequence[Problem],
        *,
        title: str | None = None,
        todo: bool = True,
    ) -> None:
        self.assignments[leaf_id] = tuple(problems)
        self.titles[leaf_id] = title or f"测试作业 {leaf_id}"
        for problem in problems:
            self.states.setdefault(problem.problem_id, FakeState())
        if todo:
            self.todos.append(
                TodoItem(leaf_id=leaf_id, title=self.titles[leaf_id], kind="assignment")
            )

    def set_state(self, problem_id: str, **changes: object) -> None:
        current = self.states[problem_id]
        for name, value in changes.items():
            setattr(current, name, value)

    def mark_correct(self, problem: Problem, answers: Sequence[str]) -> None:
        state = self.states[problem.problem_id]
        state.my_count = (state.my_count or 0) + 1
        state.is_right = True
        state.my_score = problem.score
        if problem.type is QuestionType.FILL:
            state.revealed = {str(index + 1): [answer] for index, answer in enumerate(answers)}
        else:
            state.revealed = list(answers)

    def mark_wrong(
        self,
        problem: Problem,
        answers: Sequence[str],
        *,
        partial: bool = False,
    ) -> None:
        state = self.states[problem.problem_id]
        state.my_count = (state.my_count or 0) + 1
        state.is_right = False
        state.my_score = 0.5 if partial else 0.0
        if problem.type is QuestionType.FILL:
            state.per_blank = {
                index: BlankFeedback(
                    blank=index,
                    answer=answer,
                    is_right=partial and index == 1,
                )
                for index, answer in enumerate(answers, start=1)
            }
            state.revealed = None
        else:
            state.per_blank = {}

    def default_accept_handler(
        self,
        *,
        correct: bool = True,
        mutate: bool = True,
    ) -> Callable[[FakeGateway, CourseSummary, Problem, Sequence[str]], SubmitReceipt]:
        def handler(
            gateway: FakeGateway,
            course: CourseSummary,
            problem: Problem,
            answers: Sequence[str],
        ) -> SubmitReceipt:
            gateway._submitted_answer[problem.problem_id] = list(answers)
            if mutate:
                if correct:
                    gateway.mark_correct(problem, answers)
                else:
                    gateway.mark_wrong(problem, answers)
            return SubmitReceipt(http_status=200, accepted=True, response_blob_sha="a" * 64)

        return handler

    # ---- snapshot helpers ----
    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _leaf(self, leaf_id: str) -> LeafInfo:
        problems = self.assignments[leaf_id]
        return LeafInfo(
            leaf_id=leaf_id,
            exercise_id=problems[0].exercise_id,
            sku_id="200002",
            title=self.titles.get(leaf_id, f"测试作业 {leaf_id}"),
            locked=self.leaf_locked.get(leaf_id, False),
        )

    def _snapshot(self, problem: Problem, seq: int) -> ProblemSnapshot:
        state = self.states[problem.problem_id]
        return make_snapshot(
            problem.problem_id,
            snapshot_id=f"fake-snap-{seq}",
            count=state.count,
            my_count=state.my_count,
            is_right=state.is_right,
            my_score=state.my_score,
            per_blank=dict(state.per_blank),
            revealed=state.revealed,
            raw_hash=f"fake-raw-{seq}",
            observed_at=T0 + timedelta(seconds=seq),
            leaf_id=problem.ref.leaf_id,
            exercise_id=problem.ref.exercise_id,
        )

    def _bundle(self, leaf_id: str) -> ExerciseBundle:
        problems = self.assignments[leaf_id]
        seq = self._next_seq()
        snapshots = tuple(
            self._snapshot(problem, seq + index) for index, problem in enumerate(problems)
        )
        self._seq += len(problems)
        return ExerciseBundle(
            leaf=self._leaf(leaf_id),
            problems=problems,
            snapshots=snapshots,
            raw_hash=f"fake-raw-{seq}",
            font_hash=None,
            decode_version="test-v1",
        )

    # ---- gateway protocol ----
    def check_session(self) -> bool:
        return True

    def list_courses(self) -> list[CourseSummary]:
        return list(self.courses)

    def get_course(self, classroom_id: str) -> CourseSummary:
        for course in self.courses:
            if course.classroom_id == classroom_id:
                return course
        raise AssertionError(f"unknown course {classroom_id}")

    def list_todo(self, course: CourseSummary) -> list[TodoItem]:
        return list(self.todos)

    def plan_assignment(
        self,
        course: CourseSummary,
        leaf_id: str,
        *,
        todo: TodoItem | None = None,
    ) -> AssignmentPlan:
        leaf = self._leaf(leaf_id)
        plan_problems = []
        for index, problem in enumerate(self.assignments[leaf_id], start=1):
            state = self.states[problem.problem_id]
            snapshot = make_snapshot(
                problem.problem_id,
                count=state.count,
                my_count=state.my_count,
                is_right=state.is_right,
                observed_at=T0,
            )
            remaining = snapshot.remaining
            problem_state = snapshot.derive_status()
            plan_problems.append(
                ProblemPlan(
                    index=index,
                    problem_id=problem.problem_id,
                    type=problem.type,
                    type_text=problem.type_text,
                    score=problem.score,
                    count=state.count,
                    my_count=state.my_count,
                    is_right=state.is_right,
                    remaining=remaining,
                    state=problem_state,
                )
            )
        return AssignmentPlan(
            leaf_id=leaf.leaf_id,
            exercise_id=leaf.exercise_id,
            sku_id=leaf.sku_id,
            title=leaf.title,
            deadline=None,
            locked=leaf.locked or (todo.expired if todo else False),
            problems=tuple(plan_problems),
        )

    def fetch_exercise(self, course: CourseSummary, leaf_id: str) -> ExerciseBundle:
        self.exercise_calls.append(leaf_id)
        return self._bundle(leaf_id)

    def fetch_states(self, course: CourseSummary, leaf_id: str) -> ExerciseStateBundle:
        self.state_calls.append(leaf_id)
        leaf = self._leaf(leaf_id)
        problems = self.assignments[leaf_id]
        seq = self._next_seq()
        snapshots = tuple(
            self._snapshot(problem, seq + index) for index, problem in enumerate(problems)
        )
        self._seq += len(problems)
        return ExerciseStateBundle(
            leaf=leaf,
            snapshots=snapshots,
            raw_hash=f"fake-raw-{seq}",
        )

    def submit(
        self,
        course: CourseSummary,
        problem: Problem,
        answers: Sequence[str],
    ) -> SubmitReceipt:
        self.submit_calls.append(
            {
                "problem_id": problem.problem_id,
                "answers": list(answers),
                "type": problem.type,
            }
        )
        if self.store is not None:
            unsettled = self.store.list_unsettled_attempts()  # type: ignore[attr-defined]
            self.saw_prepared_before_submit = (
                len(unsettled) == 1 and unsettled[0].status.value == "prepared"
            )
        if self.on_submit is not None:
            return self.on_submit(self, course, problem, answers)
        raise AssertionError("FakeGateway.on_submit was not configured")


class StaticSolver:
    """Return configured answers by problem_id and record every request."""

    def __init__(
        self,
        answers: dict[str, list[str]],
        *,
        confidence: float = 0.99,
        statuses: dict[str, ProposalStatus] | None = None,
    ) -> None:
        self._answers = answers
        self._confidence = confidence
        self._statuses = statuses or {}
        self.requests: list[SolveRequest] = []
        self.info = SolverInfo(kind="test", name="static-solver")

    def propose(self, request: SolveRequest) -> ProposalDraft:
        self.requests.append(request)
        problem_id = request.problem.problem_id
        status = self._statuses.get(problem_id, ProposalStatus.READY)
        if status is not ProposalStatus.READY:
            return ProposalDraft(
                status=status,
                failure_reason="synthetic refusal",
                confidence=None,
            )
        return ProposalDraft(
            status=status,
            answers=list(self._answers.get(problem_id, ["true"])),
            confidence=self._confidence,
            explanation="synthetic answer",
        )


def three_problem_set() -> tuple[Problem, Problem, Problem]:
    judge = make_problem(QuestionType.JUDGE, problem_id="p-1001", index=1)
    single = make_problem(QuestionType.SINGLE, problem_id="p-1002", index=2)
    fill = make_problem(QuestionType.FILL, problem_id="p-1003", index=3)
    return judge, single, fill


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or T0

    def now(self) -> datetime:
        self._now = self._now + timedelta(seconds=1)
        return self._now

    def advance(self, delta: timedelta) -> None:
        """Move the fake clock forward for time-bound task tests."""

        self._now = self._now + delta


class FakeSleeper:
    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
