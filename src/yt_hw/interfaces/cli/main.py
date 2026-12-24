"""The ``yt-hw`` command-line entry point."""

from __future__ import annotations

import json
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn

import typer
from pydantic import BaseModel

from yt_hw import __version__
from yt_hw.application.results import (
    AgentSubmitResult,
    AgentTaskView,
    DoctorReport,
    IngestResult,
    ReconcileReport,
    ReportData,
    ReviewItem,
    RunReport,
)
from yt_hw.application.usecases.propose import ProposeService
from yt_hw.application.usecases.review import ReviewService
from yt_hw.bootstrap import build_context
from yt_hw.config import load_config
from yt_hw.domain.errors import (
    ConfigError,
    HumanInterventionRequired,
    LoginExpired,
    SessionUnavailable,
    YtHwError,
)
from yt_hw.domain.model.agent_task import AgentTaskStatus
from yt_hw.domain.model.course import CourseSummary, PlanReport
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    ProblemStateStatus,
    ProposalStatus,
    RunMode,
)
from yt_hw.domain.model.proposal import AnswerProposal

app = typer.Typer(
    name="yt-hw",
    help=(
        "雨课堂客观作业自动答题：本地单用户、可审计、默认逐题自动提交，"
        "但在最后机会/低置信/未知状态前必须停下。"
    ),
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
review_app = typer.Typer(help="人工复核提案（批准只记录确认，不会立即提交）", no_args_is_help=True)
app.add_typer(review_app, name="review")
agent_app = typer.Typer(
    help="外部 agent 任务交接：导出题目、导入答案；只生成提案，不提交",
    no_args_is_help=True,
)
app.add_typer(agent_app, name="agent")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="显示版本并退出",
    ),
) -> None:
    """雨课堂客观作业自动答题。"""
    _ = version


def _exit_code_for_error(exc: BaseException) -> int:
    if isinstance(exc, (LoginExpired, SessionUnavailable, HumanInterventionRequired)):
        return 2
    return 1


def _emit_error(json_mode: bool, exc: BaseException) -> None:
    if json_mode:
        typer.echo(
            json.dumps(
                {
                    "ok": False,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        typer.echo(f"错误：{exc}", err=True)


def _execute(json_mode: bool, action: Callable[[], int | None]) -> None:
    """Run one command body and convert errors to CLI messages and exit codes."""

    try:
        code = action()
    except typer.Exit:
        raise
    except YtHwError as exc:
        _emit_error(json_mode, exc)
        raise typer.Exit(_exit_code_for_error(exc)) from None
    except KeyboardInterrupt:
        _emit_error(json_mode, ConfigError("已中断"))
        raise typer.Exit(130) from None
    except Exception as exc:
        if os.environ.get("YT_HW_DEBUG"):
            traceback.print_exc()
        _emit_error(json_mode, exc)
        raise typer.Exit(1) from None
    if code:
        raise typer.Exit(code)


def _echo_json(payload: BaseModel | Sequence[BaseModel] | dict[str, Any]) -> None:
    if isinstance(payload, BaseModel):
        typer.echo(payload.model_dump_json(indent=2))
    elif isinstance(payload, dict):
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(
            json.dumps(
                [item.model_dump(mode="json") for item in payload],
                ensure_ascii=False,
                indent=2,
            )
        )


def _short_time(value: object | None) -> str:
    if value is None:
        return "无截止时间"
    text = str(value)
    return text[:16].replace("T", " ")


def _render_course(course: CourseSummary) -> str:
    teacher = f"｜{course.teacher_name}" if course.teacher_name else ""
    sku = f"｜SKU {course.sku_id}" if course.sku_id else ""
    return (
        f"{course.classroom_name}（课堂 {course.classroom_id}）｜{course.course_name}{teacher}{sku}"
    )


def _render_plan(report: PlanReport) -> None:
    typer.echo(f"课程：{_render_course(report.course)}")
    typer.echo(f"未完成作业：{len(report.assignments)} 项")
    if not report.assignments:
        typer.echo("没有未完成的作业。")
        return
    for assignment in report.assignments:
        if assignment.locked:
            tag = "已锁定/过期，跳过"
        elif assignment.objective:
            tag = "全客观题，可自动"
        elif assignment.subjective_count:
            tag = "含主观题，不自动提交"
        else:
            tag = "题型未识别，不自动提交"
        states = dict.fromkeys(ProblemStateStatus, 0)
        for problem in assignment.problems:
            states[problem.state] += 1
        typer.echo(
            f"\n[{tag}] {assignment.title}  leaf={assignment.leaf_id}  "
            f"exercise={assignment.exercise_id} 截止 {_short_time(assignment.deadline)}"
        )
        typer.echo(
            f"  题数 {len(assignment.problems)}｜待作答 {states[ProblemStateStatus.OPEN]}｜"
            f"已答对 {states[ProblemStateStatus.CORRECT]}｜"
            f"次数耗尽 {states[ProblemStateStatus.EXHAUSTED]}｜"
            f"未知 {states[ProblemStateStatus.UNKNOWN]}"
        )
        for problem in assignment.problems:
            budget = (
                f"剩余 {problem.remaining}/{problem.count}"
                if problem.remaining is not None
                else "机会/状态未知"
            )
            typer.echo(
                f"    {problem.index}. [{problem.type_text}] id={problem.problem_id} "
                f"分值 {problem.score:g}｜{problem.state.value}｜{budget}"
            )
        if assignment.unsupported_types:
            typer.echo("  不支持的题型：" + "、".join(assignment.unsupported_types))


def _render_proposal(proposal: AnswerProposal) -> None:
    answers = " / ".join(proposal.answers or []) or "（无答案）"
    confidence = "n/a" if proposal.confidence is None else f"{proposal.confidence:.2f}"
    typer.echo(
        f"- {proposal.id}｜题 {proposal.problem_id}｜{proposal.status.value}｜"
        f"置信度 {confidence}｜答案：{answers}"
    )
    if proposal.failure_reason:
        typer.echo(f"  原因：{proposal.failure_reason}")
    if proposal.validation_issues:
        typer.echo("  校验：" + "；".join(proposal.validation_issues))
    if proposal.explanation:
        typer.echo(f"  说明：{proposal.explanation[:300]}")


def _agent_status_label(status: AgentTaskStatus) -> str:
    return {
        AgentTaskStatus.OPEN: "待作答",
        AgentTaskStatus.SUBMITTED: "已导入",
        AgentTaskStatus.EXPIRED: "已失效",
    }[status]


def _render_agent_task(view: AgentTaskView) -> None:
    task = view.task
    typer.echo(
        f"\n- {task.task_id}｜{_agent_status_label(task.status)}｜{task.title}｜"
        f"{len(task.problems)} 题｜leaf={task.leaf_id}"
    )
    if task.status is AgentTaskStatus.OPEN:
        typer.echo(f"  任务目录：{view.directory}")
        typer.echo(f"  给 agent：{view.prompt_path}")
        typer.echo(f"  答案写入：{view.answer_path}")
        typer.echo(f"  有效期至：{task.expires_at.isoformat()}")
        typer.echo(f'  导入：yt-hw agent submit {task.task_id} --file "{view.answer_path}"')
    elif task.status is AgentTaskStatus.SUBMITTED:
        submitted = task.submitted_at.isoformat() if task.submitted_at else "未知时间"
        typer.echo(
            f"  已导入 {len(task.proposal_ids)} 个提案｜{submitted}｜agent={task.agent_name}"
        )
        typer.echo(f"  标准化答案单：{view.manual_answers_path}")
    else:
        typer.echo(f"  失效原因：{task.expired_reason or '题目或状态已变化'}")


def _render_agent_submit(result: AgentSubmitResult) -> None:
    answered = sum(1 for item in result.proposals if item.status is ProposalStatus.READY)
    refused = len(result.proposals) - answered
    typer.echo(
        f"已导入 {len(result.proposals)} 个提案（作答 {answered}，拒答 {refused}）；"
        "尚未提交任何内容。"
    )
    for proposal in result.proposals:
        _render_proposal(proposal)
    typer.echo(f"\n任务目录：{result.directory}")
    typer.echo(f"标准化人工答案单：{result.manual_answers_path}")
    typer.echo("下一步只预览、不提交：")
    typer.echo(
        f'  yt-hw run --mode dry-run --solver manual --answers "{result.manual_answers_path}"'
    )
    typer.echo("确认后再运行去掉 --mode dry-run 的同一命令；最后机会仍需 yt-hw review approve。")


def _render_review_item(item: ReviewItem) -> None:
    proposal = item.proposal
    problem = item.problem
    title = f"第{problem.ref.index}题" if problem is not None else "题目"
    if problem is not None:
        typer.echo(f"\n{title}｜{[problem.type.value]}｜{proposal.problem_id}")
        typer.echo("  " + problem.stem.replace("\n", " ")[:500])
        if problem.options:
            typer.echo(
                "  选项：" + "；".join(f"{opt.key}={opt.text}" for opt in problem.options)[:600]
            )
    else:
        typer.echo(f"\n{title}｜{proposal.problem_id}")
    _render_proposal(proposal)
    if item.snapshot is not None:
        typer.echo(
            f"  当前状态：{item.snapshot.derive_status().value}｜剩余机会 {item.snapshot.remaining}"
        )
    if item.approved:
        typer.echo("  已确认：是")
    if item.decision is not None:
        typer.echo(f"  自动决策：{item.decision.reason.value}｜{item.decision.message}")


def _render_ingest(results: Sequence[IngestResult]) -> None:
    if not results:
        typer.echo("没有可 ingest 的全客观题作业。")
        return
    for result in results:
        typer.echo(
            f"- {result.title} leaf={result.leaf_id}｜题目 {result.problem_count}｜"
            f"待作答 {result.open_count}｜raw {result.raw_hash[:12]}…｜{result.decode_version}"
        )


def _outcome_label(value: OutcomeClassification | None) -> str:
    if value is None:
        return "未提交"
    labels = {
        OutcomeClassification.CORRECT: "已答对",
        OutcomeClassification.PARTIAL_REMAINING: "部分正确，还有机会",
        OutcomeClassification.WRONG_REMAINING: "判错，还有机会",
        OutcomeClassification.EXHAUSTED: "次数耗尽，未全对",
        OutcomeClassification.NOT_APPLIED: "平台未接受（次数未变）",
        OutcomeClassification.UNKNOWN: "结果未知",
    }
    return labels[value]


def _render_run_report(report: RunReport) -> None:
    typer.echo(f"模式：{report.mode.value}｜课程：{_render_course(report.course)}")
    if not report.actions:
        typer.echo("没有待处理的客观题提案。")
    for action in report.actions:
        tag = {
            "submitted": "提交",
            "held": "待确认",
            "blocked": "阻断",
            "proposal": "提案",
            "error": "错误",
            "skipped": "跳过",
        }.get(action.kind, action.kind)
        answers = " / ".join(action.answers or [])
        line = f"[{tag}] {action.title}｜题 {action.problem_id}"
        if answers:
            line += f"｜答案：{answers}"
        if action.outcome is not None:
            line += f"｜{_outcome_label(action.outcome)}"
        typer.echo(line)
        if action.message:
            typer.echo(f"    {action.message}")
        if action.proposal_id:
            typer.echo(f"    proposal={action.proposal_id}")
    typer.echo(f"\n{report.summary}")


def _render_reconcile(report: ReconcileReport) -> None:
    if not report.resolved and not report.unresolved:
        typer.echo("没有需要复核的未决提交。")
        return
    for item in report.resolved:
        typer.echo(f"[已复核] attempt={item.attempt_id}｜{item.message}")
    for item in report.unresolved:
        typer.echo(f"[仍未知] attempt={item.attempt_id}｜{item.message}")


def _render_report(report: ReportData) -> None:
    typer.echo(f"生成时间：{report.generated_at.isoformat()}")
    if report.selected_course is not None:
        typer.echo(f"课程：{_render_course(report.selected_course)}")
    else:
        typer.echo("课程：尚未选择")
    typer.echo(
        f"已记录结果：{report.attempted}｜提案总数：{report.proposals_total}｜"
        f"未决提交：{len(report.unsettled_attempts)}"
    )
    if report.classifications:
        typer.echo(
            "分类统计："
            + "，".join(f"{key}={value}" for key, value in report.classifications.items())
        )
    if not report.recent:
        typer.echo("还没有提交结果。")
        return
    typer.echo("\n最近结果：")
    for row in report.recent:
        typer.echo(
            f"- {row.outcome.created_at.isoformat()}｜题 {row.attempt.problem_id}｜"
            f"{_outcome_label(row.outcome.classification)}｜attempt {row.attempt.id[:8]}"
        )
        if row.problem is not None:
            typer.echo(f"    {row.problem.stem.replace(chr(10), ' ')[:200]}")


def _render_doctor(report: DoctorReport) -> None:
    typer.echo(f"状态目录：{report.home}")
    typer.echo(f"SQLite：{'正常' if report.database_ok else '异常'}")
    typer.echo(f"浏览器：{'可用' if report.browser_ok else '不可用'}")
    typer.echo(f"登录态：{'有效' if report.session_ok else '无效'}")
    if report.session_error:
        typer.echo(f"会话说明：{report.session_error}")
    if report.selected_course is not None:
        typer.echo(f"已选课程：{_render_course(report.selected_course)}")
    else:
        typer.echo("已选课程：未选择")
    typer.echo(
        f"待人工确认提案：{report.pending_confirmations}｜未决提交：{report.unresolved_attempts}"
    )


def _parse_mode(value: str) -> RunMode:
    normalized = value.strip().lower().replace("_", "-")
    if normalized == "auto":
        return RunMode.AUTO
    if normalized == "dry-run":
        return RunMode.DRY_RUN
    if normalized == "review":
        return RunMode.REVIEW
    raise ConfigError("--mode 只能是 auto、dry-run 或 review")


@app.command()
def login(
    timeout: int = typer.Option(900, "--timeout", min=10, help="等待扫码登录的秒数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """打开可见 Chrome 窗口，由本人扫码登录；本工具不处理验证码。"""

    def action() -> int:
        config = load_config()
        with build_context(config) as ctx:
            if not json_mode:
                typer.echo(
                    "即将打开 Chrome 窗口，请扫码登录雨课堂。登录成功后会自动检测并关闭窗口。"
                )
                typer.echo("本工具不会绕过滑块或验证码；若出现验证，请在窗口内手动完成。")
            ok = ctx.login(timeout_s=timeout)
            if json_mode:
                _echo_json({"ok": ok, "logged_in": ok})
            elif ok:
                typer.echo("登录成功，已保存专用浏览器资料。")
            else:
                typer.echo("登录未完成或超时；请重新运行 yt-hw login。", err=True)
            return 0 if ok else 2

    _execute(json_mode, action)


@app.command()
def doctor(json_mode: bool = typer.Option(False, "--json", help="输出 JSON")) -> None:
    """检查本机数据库、浏览器与登录态；不会提交任何内容。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.doctor_report()
        if json_mode:
            _echo_json(report)
        else:
            _render_doctor(report)
        if report.database_ok and report.browser_ok and report.session_ok:
            return 0
        if report.database_ok and report.browser_ok:
            return 2
        return 1

    _execute(json_mode, action)


@app.command()
def courses(json_mode: bool = typer.Option(False, "--json", help="输出 JSON")) -> None:
    """列出当前学生账号的课程。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            items = ctx.course_service().list_courses()
        if json_mode:
            _echo_json(items)
        elif not items:
            typer.echo("当前账号没有可见课程。")
        else:
            for item in items:
                typer.echo("- " + _render_course(item))
            typer.echo("\n使用 yt-hw use <课堂 ID 或课程名片段> 选择一门课程。")
        return 0

    _execute(json_mode, action)


@app.command()
def use(
    query: str = typer.Argument(..., help="课堂 ID，或唯一的课程名片段"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """选择本机唯一课程（仅保存课程配置，不提交）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().select_course(query)
        if json_mode:
            _echo_json(course)
        else:
            typer.echo("已选择课程：" + _render_course(course))
        return 0

    _execute(json_mode, action)


@app.command()
def plan(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只查看指定 leaf id，可重复"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """读取待办与每道题的作答状态（只读）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            report = ctx.plan_service().build(course, leaf)
        if json_mode:
            _echo_json(report)
        else:
            _render_plan(report)
        return 0

    _execute(json_mode, action)


@app.command()
def ingest(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """下载并解码全客观题作业，写入本机原始快照（只读网络）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            results = ctx.ingest_service().ingest_pending(course, leaf)
        if json_mode:
            _echo_json(results)
        else:
            _render_ingest(results)
        return 0

    _execute(json_mode, action)


@app.command()
def propose(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="使用本机已 ingest 的指定 leaf"),
    solver: str = typer.Option("auto", "--solver", help="auto、llm 或 manual"),
    answers: Path | None = typer.Option(None, "--answers", help="人工答案单 JSON 路径"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """为待作答题目生成提案；只写本机提案，不提交。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            answer_solver = ctx.build_solver(solver, answers_path=answers)
            propose_service = ProposeService(ctx.store, answer_solver, ctx.clock)
            proposals: list[AnswerProposal] = []
            if leaf:
                for leaf_id in dict.fromkeys(leaf):
                    proposals.extend(propose_service.propose_latest(leaf_id))
            else:
                course = ctx.course_service().get_selected_course()
                for result in ctx.ingest_service().ingest_pending(course):
                    proposals.extend(propose_service.propose_latest(result.leaf_id))
        if json_mode:
            _echo_json(proposals)
        elif not proposals:
            typer.echo("没有待作答题目，未生成提案。")
        else:
            typer.echo(f"已生成 {len(proposals)} 个提案：")
            for item in proposals:
                _render_proposal(item)
            typer.echo("\n查看/修改：yt-hw review list")
        return 0

    _execute(json_mode, action)


@review_app.command("list")
def review_list(
    limit: int = typer.Option(30, "--limit", min=1, max=500, help="最多显示多少个提案"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查看最近提案、当前状态与自动决策（不联网）。"""

    def action() -> int:
        config = load_config()
        with build_context(config) as ctx:
            service = ReviewService(ctx.store, ctx.clock)
            items = service.list_items(config.policy, limit=limit)
        if json_mode:
            _echo_json(items)
        elif not items:
            typer.echo("暂无提案。先运行 yt-hw propose 或 yt-hw run --mode dry-run。")
        else:
            for item in items:
                _render_review_item(item)
        return 0

    _execute(json_mode, action)


@review_app.command("approve")
def review_approve(
    proposal_id: str = typer.Argument(..., help="提案 ID"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """把该提案的精确答案登记为人工确认；不会触发提交。"""

    def action() -> int:
        config = load_config()
        with build_context(config) as ctx:
            confirmation = ReviewService(ctx.store, ctx.clock).approve(proposal_id, config.policy)
        if json_mode:
            _echo_json(confirmation)
        else:
            typer.echo(
                f"已确认提案 {proposal_id}（确认记录 {confirmation.id}）。"
                "确认仅绑定当前答案，不会自己提交；下一次 yt-hw run 才会按策略发送。"
            )
        return 0

    _execute(json_mode, action)


@review_app.command("edit")
def review_edit(
    proposal_id: str = typer.Argument(..., help="要修改的提案 ID"),
    answers: str = typer.Option(..., "--answers", help="完整答案 JSON 数组，例如 '[\"A\"]'"),
    confidence: float = typer.Option(1.0, "--confidence", min=0.0, max=1.0),
    explanation: str = typer.Option("人工复核修改", "--explanation"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """用人工答案创建一个新提案；旧的确认不会匹配新答案。"""

    def action() -> int:
        config = load_config()
        with build_context(config) as ctx:
            edited = ReviewService(ctx.store, ctx.clock).edit(
                proposal_id,
                answers,
                confidence=confidence,
                explanation=explanation,
            )
        if json_mode:
            _echo_json(edited)
        else:
            _render_proposal(edited)
            typer.echo("新提案已保存；如需在最后机会提交，请再运行 review approve <新提案ID>。")
        return 0

    _execute(json_mode, action)


@agent_app.command("next")
def agent_next(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    expires_hours: int = typer.Option(
        24,
        "--expires-hours",
        min=1,
        max=168,
        help="任务有效期（小时，1–168）",
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """读取当前客观待办，导出待答题面给外部 agent（只读网络，不提交）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            views = ctx.agent_service().prepare(
                course,
                ctx.open_gateway(),
                leaf,
                ttl_hours=expires_hours,
            )
        if json_mode:
            _echo_json(views)
        elif not views:
            typer.echo("没有可导出的全客观待答题；请确认已 use 选课且作业仍待作答。")
            return 0
        else:
            typer.echo(f"已准备 {len(views)} 个 agent 任务（均未提交）：")
            for view in views:
                _render_agent_task(view)
            typer.echo(
                "\n也可以在 agent 中运行 `yt-hw agent next --json` 拉取任务；"
                "它只读取题目并生成本地任务包，绝不提交任何东西。"
            )
        return 0

    _execute(json_mode, action)


@agent_app.command("list")
def agent_list(
    limit: int = typer.Option(30, "--limit", min=1, max=500, help="最多显示多少个任务"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查看本机导出的 agent 任务（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            views = ctx.agent_service().list_tasks(limit=limit)
        if json_mode:
            _echo_json(views)
        elif not views:
            typer.echo("暂无 agent 任务。先运行 yt-hw agent next。")
        else:
            for view in views:
                _render_agent_task(view)
        return 0

    _execute(json_mode, action)


@agent_app.command("submit")
def agent_submit(
    task_id: str = typer.Argument(..., help="agent next 生成的任务 ID"),
    file: Path | None = typer.Option(
        None,
        "--file",
        "-f",
        help="agent 写出的 answer.json；省略时从标准输入读取",
    ),
    agent_name: str | None = typer.Option(
        None,
        "--agent-name",
        help="记录在提案中的 agent 名称（如 opencode、workbuddy）",
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """校验 agent 的 answer.json 并生成提案；绝不发送提交。"""

    def action() -> int:
        if file is None:
            raw_text = sys.stdin.read()
            if not raw_text.strip():
                raise ConfigError("没有从标准输入读到 answer JSON；请用 --file 或通过管道传入")
        else:
            try:
                raw_text = file.read_text(encoding="utf-8-sig")
            except OSError as exc:
                raise ConfigError(f"无法读取答案文件 {file}: {exc}") from exc
        with build_context(load_config()) as ctx:
            result = ctx.agent_service().submit(
                task_id,
                raw_text,
                agent_name=agent_name,
            )
        if json_mode:
            _echo_json(result)
        else:
            _render_agent_submit(result)
        return 0

    _execute(json_mode, action)


@app.command()
def run(
    mode: str = typer.Option("auto", "--mode", help="auto、dry-run 或 review"),
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    solver: str = typer.Option("auto", "--solver", help="auto、llm 或 manual"),
    answers: Path | None = typer.Option(None, "--answers", help="人工答案单 JSON 路径"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """计划→做题→硬闸门→提交→复核；默认 auto 会逐题自动提交。"""

    def action() -> int:
        selected_mode = _parse_mode(mode)
        with build_context(load_config()) as ctx:
            answer_solver = ctx.build_solver(solver, answers_path=answers)
            report = ctx.run_service(answer_solver).run(selected_mode, leaf)
        if json_mode:
            _echo_json(report)
        else:
            _render_run_report(report)
        return report.exit_code

    _execute(json_mode, action)


@app.command()
def sync(json_mode: bool = typer.Option(False, "--json", help="输出 JSON")) -> None:
    """用只读 GET 复核未决提交；绝不重发。仍有未决时退出码为 3。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            report = ctx.reconcile_service().reconcile(course)
        if json_mode:
            _echo_json(report)
        else:
            _render_reconcile(report)
        return 3 if report.has_unresolved else 0

    _execute(json_mode, action)


@app.command()
def report(
    limit: int = typer.Option(30, "--limit", min=1, max=500, help="最近结果条数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查看本机账本结果、未决提交与最近提案统计（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            data = ctx.report_service().build(limit=limit)
        if json_mode:
            _echo_json(data)
        else:
            _render_report(data)
        return 0

    _execute(json_mode, action)


def main() -> NoReturn:
    app()
    raise SystemExit(0)


if __name__ == "__main__":
    main()
