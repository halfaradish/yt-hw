"""The ``yt-hw`` command-line entry point."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import typer

from yt_hw import __version__
from yt_hw.adapters.skill_bundle import (
    FREE_SKILL_NAME,
    LIBRARY_SKILL_NAME,
    SKILL_NAME,
    bundled_skill_dir,
    export_bundled_skill,
)
from yt_hw.application.results import (
    DoctorReport,
    IngestResult,
    LibraryCatalog,
    LibraryExportReport,
    LibraryExtractionReport,
    LibraryPracticeReport,
    LibraryRecallOutcome,
    LibraryRecallQueueReport,
    LibraryReviewReport,
    LibrarySearchReport,
    LibrarySnapshotReport,
    LibrarySyncReport,
    QuestionAssignment,
    ReconcileReport,
    ReportData,
    ReviewItem,
    RunReport,
    SubjectivePreview,
    SubjectiveQuestionAssignment,
    SubmissionResult,
)
from yt_hw.application.usecases.propose import ProposeService
from yt_hw.application.usecases.review import ReviewService
from yt_hw.bootstrap import build_context, collect_doctor_report
from yt_hw.config import load_config
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.course import CourseSummary, PlanReport
from yt_hw.domain.model.enums import (
    OutcomeClassification,
    ProblemStateStatus,
    RunMode,
)
from yt_hw.domain.model.library import (
    LibraryAnswerKeyStatus,
    LibraryAssetStatus,
    LibraryExtractionStatus,
    LibraryNodeKind,
    LibraryOfficialKey,
    LibraryProblemType,
)
from yt_hw.domain.model.proposal import AnswerProposal
from yt_hw.interfaces.cli.free import free_app
from yt_hw.interfaces.cli.support import echo_json as _echo_json
from yt_hw.interfaces.cli.support import execute as _execute

app = typer.Typer(
    name="yt-hw",
    help=(
        "雨课堂客观题自动答题 + 主观题用户确认后单次提交：本地单用户、可审计、"
        "默认逐题自动提交客观题，但在最后机会/低置信/未知状态前必须停下；"
        "主观题不提供自动模式，必须预览并取得用户明确授权。另有独立的自由模式 `yt-hw free`"
        "（可见浏览器 + 通用页面原语，没有策略闸门与自动对账）。"
    ),
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
review_app = typer.Typer(help="人工复核提案（批准只记录确认，不会立即提交）", no_args_is_help=True)
app.add_typer(review_app, name="review")
skill_app = typer.Typer(help="查看或导出随安装包分发的 Agent skill（不联网）", no_args_is_help=True)
app.add_typer(skill_app, name="skill")
library_app = typer.Typer(
    help="只读课程资料库：章节清单、原件归档、离线文本检索与导出（不会提交作业）",
    no_args_is_help=True,
)
app.add_typer(library_app, name="library")
subjective_app = typer.Typer(
    help="主观题受控提交：读题、预览、用户确认、上传附件、单次提交（无 auto）",
    no_args_is_help=True,
)
app.add_typer(subjective_app, name="subjective")
app.add_typer(free_app, name="free")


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
    """雨课堂客观题自动答题与主观题受控提交。"""
    _ = version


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
    if proposal.kind == "subjective":
        data = proposal.subjective
        if data is None:
            typer.echo(f"- {proposal.id}｜题 {proposal.problem_id}｜主观题｜缺少答案数据")
            return
        typer.echo(
            f"- {proposal.id}｜题 {proposal.problem_id}｜{proposal.status.value}｜主观题｜"
            f"答案哈希 {data.answer_hash[:16]}…｜附件 {len(data.attachments)} 个"
        )
        if data.preview_path:
            typer.echo(f"  预览：{data.preview_path}")
        if proposal.explanation:
            typer.echo(f"  说明：{proposal.explanation[:300]}")
        return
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
        state = (
            item.snapshot.derive_subjective_status()
            if proposal.kind == "subjective"
            else item.snapshot.derive_status()
        )
        typer.echo(f"  当前状态：{state.value}｜剩余机会 {item.snapshot.remaining}")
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


def _render_questions(assignments: Sequence[QuestionAssignment]) -> None:
    if not assignments:
        typer.echo("没有待作答的全客观题。")
        return
    for assignment in assignments:
        typer.echo(
            f"\n{assignment.title}｜leaf={assignment.leaf_id}｜待答 {len(assignment.questions)} 题"
        )
        if assignment.deadline is not None:
            typer.echo(f"截止时间：{assignment.deadline.isoformat()}")
        for question in assignment.questions:
            typer.echo(
                f"\n第 {question.index} 题｜{question.type.value}｜{question.problem_id}｜"
                f"剩余 {question.remaining} 次"
            )
            typer.echo("  " + question.stem.replace("\n", " ")[:800])
            if question.options:
                typer.echo(
                    "  选项："
                    + "；".join(f"{option.key}={option.text}" for option in question.options)[:800]
                )
            if question.images:
                for image in question.images:
                    typer.echo(f"  图片：{image.local_path}")
    typer.echo(
        "\n让 Agent 使用 `yt-hw questions --json` 获取完整题面、fingerprint 与本地图片路径。"
    )


def _render_subjective_questions(assignments: Sequence[SubjectiveQuestionAssignment]) -> None:
    if not assignments:
        typer.echo("没有待作答的主观题。")
        return
    for assignment in assignments:
        typer.echo(
            f"\n{assignment.title}｜leaf={assignment.leaf_id}｜待答 {len(assignment.questions)} 题"
        )
        if assignment.deadline is not None:
            typer.echo(f"截止时间：{assignment.deadline.isoformat()}")
        for question in assignment.questions:
            allow = "、".join(question.allow_results) or "未返回"
            remaining = "未知" if question.remaining is None else str(question.remaining)
            typer.echo(
                f"\n第 {question.index} 题｜{question.type_text}｜{question.problem_id}｜"
                f"剩余 {remaining} 次｜允许 {allow}"
            )
            typer.echo("  " + question.stem.replace("\n", " ")[:800])
            for link in question.links:
                typer.echo(f"  链接：{link.text}｜{link.url}")
            for image in question.images:
                typer.echo(f"  图片：{image.local_path}")
    typer.echo(
        "\n待答主观题读取完成，未生成提案、未提交。"
        "让 Agent 使用 `yt-hw subjective propose --solver agent --answers <答案单.json>` "
        "生成可审阅提案；向用户展示预览、说明风险并取得明确授权后，"
        "Agent 可代为运行 `subjective approve --yes --json` 与 `subjective submit --json`。"
    )


def _render_subjective_preview(preview: SubjectivePreview) -> None:
    remaining = "未知" if preview.remaining is None else str(preview.remaining)
    typer.echo(
        f"{preview.title}｜第 {preview.index} 题｜{preview.type_text}｜"
        f"{preview.problem_id}｜状态 {preview.state.value}｜剩余 {remaining}"
    )
    typer.echo("允许方式：" + ("、".join(preview.allow_results) or "未返回"))
    typer.echo("题干：" + preview.stem.replace("\n", " ")[:800])
    if preview.links:
        for link in preview.links:
            typer.echo(f"题干链接：{link.text}｜{link.url}")
    typer.echo(
        f"答案正文：{len(preview.content_html)} 字符｜附件 {len(preview.attachments)} 个"
        f"｜合计 {preview.attachment_total_bytes} 字节"
    )
    for attachment in preview.attachments:
        typer.echo(
            f"  附件：{attachment.file_name}｜{attachment.size} 字节｜SHA-256 {attachment.sha256}"
        )
    typer.echo(f"答案哈希：{preview.answer_hash}")
    for warning in preview.warnings:
        typer.echo("注意：" + warning)
    typer.echo(f"预览文件：{preview.preview_path}")
    typer.echo("仅本地预览；未生成提案、未上传附件、未提交。")


def _outcome_label(value: OutcomeClassification | None) -> str:
    if value is None:
        return "未提交"
    labels = {
        OutcomeClassification.CORRECT: "已答对",
        OutcomeClassification.PARTIAL_REMAINING: "部分正确，还有机会",
        OutcomeClassification.WRONG_REMAINING: "判错，还有机会",
        OutcomeClassification.SUBMITTED: "已提交，待批改",
        OutcomeClassification.GRADED: "已批改",
        OutcomeClassification.EXHAUSTED: "次数耗尽，未全对",
        OutcomeClassification.NOT_APPLIED: "平台未接受（次数未变）",
        OutcomeClassification.UNKNOWN: "结果未知",
    }
    return labels[value]


def _render_submission_result(result: SubmissionResult) -> None:
    typer.echo(result.message or f"提交状态：{result.disposition}")
    if result.outcome is not None:
        typer.echo("结果：" + _outcome_label(result.outcome.classification))
    if result.attempt is not None:
        http_status = result.attempt.http_status
        suffix = f"｜HTTP {http_status}" if http_status is not None else ""
        typer.echo(f"attempt：{result.attempt.id}{suffix}")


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
        if action.failure_reason:
            typer.echo(f"    原因：{action.failure_reason}")
        if action.validation_issues:
            typer.echo("    校验：" + "；".join(action.validation_issues))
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
    typer.echo(f"状态目录可写：{'是' if report.state_dir_writable else '否'}")
    if report.state_dir_error:
        typer.echo(f"状态目录说明：{report.state_dir_error}")
        typer.echo("修复建议：将 YT_HW_HOME 设置为可写目录后重试。")
    typer.echo(f"SQLite：{'正常' if report.database_ok else '异常'}")
    typer.echo(f"浏览器：{'可用' if report.browser_ok else '不可用'}")
    resolved = report.browser_channel_resolved or "未解析"
    typer.echo(f"浏览器通道：请求 {report.browser_channel_requested}｜解析 {resolved}")
    if report.browser_executable:
        version = f"（版本 {report.browser_version}）" if report.browser_version else ""
        typer.echo(f"浏览器可执行文件：{report.browser_executable}{version}")
    else:
        typer.echo("浏览器可执行文件：未找到")
    bundled = "可用" if report.playwright_chromium_available else "不可用"
    bundled_path = report.playwright_chromium_path or "未知路径"
    typer.echo(f"Playwright 自带 Chromium：{bundled}（{bundled_path}）")
    display = report.display or "未设置"
    wayland = report.wayland_display or "未设置"
    typer.echo(f"图形显示：DISPLAY={display}｜WAYLAND_DISPLAY={wayland}")
    if report.profile_lock is not None:
        lock = report.profile_lock
        session = f"，会话 {lock.session_id}" if lock.session_id else ""
        typer.echo(f"登录 profile 锁：{lock.owner}（PID {lock.pid}{session}）")
    else:
        typer.echo("登录 profile 锁：无")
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
    """打开可见浏览器窗口，由本人扫码登录；本工具不处理验证码。"""

    def action() -> int:
        config = load_config()
        with build_context(config) as ctx:
            if not json_mode:
                typer.echo(
                    "即将打开可见浏览器窗口，请扫码登录雨课堂。登录成功后会自动检测并关闭窗口。"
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
        report = collect_doctor_report(load_config())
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
def questions(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """读取当前待答的全客观题（GET 刷新题目，只读，不生成提案）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            assignments = ctx.questions_service().pending(course, leaf)
        if json_mode:
            _echo_json(assignments)
        else:
            _render_questions(assignments)
        return 0

    _execute(json_mode, action)


@subjective_app.command("questions")
def subjective_questions(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """只读列出当前待答主观题、允许方式与题干链接（不生成提案、不提交）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            assignments = ctx.subjective_questions_service().pending(course, leaf)
        if json_mode:
            _echo_json(assignments)
        else:
            _render_subjective_questions(assignments)
        return 0

    _execute(json_mode, action)


@subjective_app.command("preview")
def subjective_preview(
    answers: Path = typer.Option(..., "--answers", help="主观题答案单 JSON 路径"),
    leaf: str | None = typer.Option(None, "--leaf", help="限定题目所在的 leaf id"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """校验本地答案单并生成本地 HTML 预览（不联网、不生成提案、不提交）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            preview = ctx.subjective_preview_service().preview(answers, leaf_id=leaf)
        if json_mode:
            _echo_json(preview)
        else:
            _render_subjective_preview(preview)
        return 0

    _execute(json_mode, action)


@subjective_app.command("propose")
def subjective_propose(
    answers: Path = typer.Option(..., "--answers", help="主观题答案单 JSON 路径"),
    solver: str = typer.Option("agent", "--solver", help="agent 或 manual"),
    leaf: str | None = typer.Option(None, "--leaf", help="限定题目所在的 leaf id"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """校验答案单并把附件固化到本地 blob，生成待确认的主观题提案（不上传、不提交）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            proposal = ctx.subjective_propose_service().propose(
                answers,
                leaf_id=leaf,
                solver_kind=solver,
            )
        if json_mode:
            _echo_json(proposal)
        else:
            _render_proposal(proposal)
            typer.echo(
                "\n已生成主观题提案；请先打开预览核对。需要提交时先向用户展示摘要与风险，"
                "取得明确授权后再运行 "
                f"`yt-hw subjective approve {proposal.id} --yes --json` 与 "
                f"`yt-hw subjective submit {proposal.id} --json`。"
                "确认只记录哈希，不会自动提交。"
            )
        return 0

    _execute(json_mode, action)


@subjective_app.command("list")
def subjective_list(
    limit: int = typer.Option(30, "--limit", min=1, max=500, help="最近提案条数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查看最近的主观题提案、预览路径和答案哈希（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            all_items = ctx.store.list_proposals(limit=limit)
            items = [item for item in all_items if item.kind == "subjective"]
        if json_mode:
            _echo_json(items)
        elif not items:
            typer.echo("没有主观题提案。")
        else:
            for item in items:
                _render_proposal(item)
        return 0

    _execute(json_mode, action)


@subjective_app.command("approve")
def subjective_approve(
    proposal_id: str = typer.Argument(..., help="主观题提案 ID"),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="调用方已向用户展示摘要与风险并取得明确授权时直接记录确认，不询问终端",
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON（非交互使用需同时传 --yes）"),
) -> None:
    """显示摘要并记录用户确认；只记录精确答案哈希，不提交。"""

    def action() -> int:
        if json_mode and not yes:
            raise ConfigError(
                "非交互确认需要先向用户展示摘要、说明风险并取得明确授权；确认后传 --yes --json"
            )
        with build_context(load_config()) as ctx:
            proposal = ctx.store.get_proposal(proposal_id)
            if proposal is None:
                raise ConfigError(f"找不到提案 {proposal_id}")
            if proposal.kind != "subjective":
                raise ConfigError("该提案不是主观题提案")
            data = proposal.subjective
            if data is None:
                raise ConfigError("主观题提案缺少答案数据")
            if not json_mode:
                typer.echo(f"提案：{proposal.id}")
                typer.echo(f"题目：{proposal.problem_id}")
                typer.echo(f"答案哈希：{data.answer_hash}")
                typer.echo(f"正文 {len(data.content_html)} 字符；附件 {len(data.attachments)} 个")
                for attachment in data.attachments:
                    typer.echo(
                        f"  - {attachment.file_name}｜{attachment.size} 字节｜"
                        f"SHA-256 {attachment.sha256}"
                    )
                if data.preview_path:
                    typer.echo(f"预览：{data.preview_path}")
                typer.echo(
                    "请先打开预览核对正文、附件、剩余次数，并确认已了解提交会消耗作答机会。"
                    "确认只记录哈希，不会立即提交。"
                )
            if not yes and not typer.confirm("确认记录这份主观题答案？", default=False):
                typer.echo("已取消；未记录确认。")
                return 2
            confirmation = ctx.subjective_review_service().approve(proposal_id)
        if json_mode:
            _echo_json(confirmation)
        else:
            typer.echo(f"已记录确认：{confirmation.id}")
            typer.echo(f"下一步：yt-hw subjective submit {proposal_id} --json")
        return 0

    _execute(json_mode, action)


@subjective_app.command("submit")
def subjective_submit(
    proposal_id: str = typer.Argument(..., help="已确认的主观题提案 ID"),
    leaf: str | None = typer.Option(None, "--leaf", help="限定题目所在的 leaf id"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """上传已确认附件并只提交一次；任何超时/5xx 都进入 unknown 且不重发。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            proposal = ctx.store.get_proposal(proposal_id)
            if proposal is None:
                raise ConfigError(f"找不到提案 {proposal_id}")
            problem = ctx.store.get_problem(proposal.problem_id)
            if problem is None:
                raise ConfigError("本机缺少该题的题目快照，请先运行 subjective questions")
            leaf_id = leaf or problem.ref.leaf_id
            course = ctx.course_service().get_selected_course()
            result = ctx.subjective_submit_service().submit(course, leaf_id, proposal_id)
        if json_mode:
            _echo_json(result)
        else:
            _render_submission_result(result)
        if result.disposition == "settled":
            return 0
        if result.disposition == "unknown":
            return 3
        return 2

    _execute(json_mode, action)


@app.command()
def propose(
    leaf: list[str] | None = typer.Option(None, "--leaf", help="使用本机已 ingest 的指定 leaf"),
    solver: str = typer.Option("auto", "--solver", help="auto、llm、manual 或 agent"),
    answers: Path | None = typer.Option(
        None,
        "--answers",
        help="答案单 JSON 路径（manual）或严格 agent 答案单路径（agent）",
    ),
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


@app.command()
def run(
    mode: str = typer.Option("auto", "--mode", help="auto、dry-run 或 review"),
    leaf: list[str] | None = typer.Option(None, "--leaf", help="只处理指定 leaf id，可重复"),
    solver: str = typer.Option("auto", "--solver", help="auto、llm、manual 或 agent"),
    answers: Path | None = typer.Option(
        None,
        "--answers",
        help="答案单 JSON 路径（manual）或严格 agent 答案单路径（agent）",
    ),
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
def sync(
    release: str | None = typer.Option(
        None,
        "--release",
        help="用户已核对平台页面未提交并授权时，将指定主观题 UNKNOWN 提交释放为 not_applied",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="与 --release 连用：调用方已向用户核对风险并取得明确授权，跳过终端确认",
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """只用 GET 复核未决提交；绝不重发。仍有未决时退出码为 3。

    ``--release`` 不是自动对账：只有用户已在平台页面核对为未提交并明确授权后，
    才把指定主观题 UNKNOWN 记录人工释放为 not_applied，且仍会重新 GET 校验。
    """

    def action() -> int:
        if yes and release is None:
            raise ConfigError("--yes 只能与 --release 一起使用")
        with build_context(load_config()) as ctx:
            course = ctx.course_service().get_selected_course()
            if release is None:
                report = ctx.reconcile_service().reconcile(course)
            else:
                if json_mode and not yes:
                    raise ConfigError(
                        "非交互释放需要用户先核对平台页面为未提交并明确授权；"
                        "确认后传 --release <attempt_id> --yes --json"
                    )
                if not json_mode:
                    attempt = ctx.store.get_attempt(release)
                    if attempt is None:
                        raise ConfigError(f"找不到提交记录 {release}")
                    typer.echo(
                        f"提交记录：{attempt.id}｜题目 {attempt.problem_id}｜"
                        f"HTTP {attempt.http_status if attempt.http_status is not None else '未知'}"
                        f"｜状态 {attempt.status.value}"
                    )
                    typer.echo(
                        "人工释放只会把这次未决提交记为 not_applied，不会重发请求。"
                        "请先确认雨课堂页面显示未提交且仍有作答机会。"
                    )
                    if not yes and not typer.confirm(
                        "已核对平台页面并确认授权释放？", default=False
                    ):
                        typer.echo("已取消；未修改未决记录。")
                        return 2
                item = ctx.reconcile_service().release_subjective_not_applied(course, release)
                unresolved = item.classification is OutcomeClassification.UNKNOWN
                report = ReconcileReport(
                    resolved=() if unresolved else (item,),
                    unresolved=(item,) if unresolved else (),
                )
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


_LIBRARY_KIND_LABELS = {
    LibraryNodeKind.GROUP: "分组",
    LibraryNodeKind.ATTACHMENT: "附件课件",
    LibraryNodeKind.ONLINE_CARDS: "在线课件",
    LibraryNodeKind.EXERCISE: "传统练习",
    LibraryNodeKind.LEGACY_EXAM: "旧式考试（不在资料库范围）",
    LibraryNodeKind.CLASSROOM: "课堂活动（不在资料库范围）",
    LibraryNodeKind.UNKNOWN: "未知类型（原样保留）",
}
_LIBRARY_EXTRACTION_LABELS = {
    LibraryExtractionStatus.NOT_RUN: "未运行",
    LibraryExtractionStatus.EXTRACTED: "已提取",
    LibraryExtractionStatus.PARTIAL: "部分提取",
    LibraryExtractionStatus.UNSUPPORTED: "格式不支持",
    LibraryExtractionStatus.FAILED: "提取失败",
}
_LIBRARY_PROBLEM_TYPE_LABELS = {
    LibraryProblemType.JUDGEMENT: "判断",
    LibraryProblemType.SINGLE_CHOICE: "单选",
    LibraryProblemType.FILL_BLANK: "填空",
    LibraryProblemType.SUBJECTIVE: "主观题（不生成答案键）",
    LibraryProblemType.UNKNOWN: "未知/未支持题型",
}
_LIBRARY_ANSWER_STATUS_LABELS = {
    LibraryAnswerKeyStatus.AVAILABLE_CORRECT: "可复习官方答案（答对时揭示）",
    LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED: "可复习官方答案（机会耗尽后揭示）",
    LibraryAnswerKeyStatus.MISSING_UNATTEMPTED: "未作答，无官方键",
    LibraryAnswerKeyStatus.MISSING_NOT_REVEALED: "未揭示，不读取隐藏字段",
    LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING: "答错且仍有剩余机会，无官方键",
    LibraryAnswerKeyStatus.MISSING_RIGHT_NO_KEY: "答对但官方载荷无答案",
    LibraryAnswerKeyStatus.MISSING_REVEALED_NO_KEY: "已揭示但无官方答案载荷",
    LibraryAnswerKeyStatus.MISSING_EXHAUSTED_UNREVEALED: "机会耗尽但未揭示，不读取隐藏字段",
    LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN: "次数/判分状态不明，不生成官方键",
    LibraryAnswerKeyStatus.MALFORMED_OFFICIAL_KEY: "官方答案载荷格式异常，已拒绝",
    LibraryAnswerKeyStatus.UNSUPPORTED_SUBJECTIVE: "主观题，不支持官方客观键",
    LibraryAnswerKeyStatus.UNSUPPORTED_TYPE: "未验证题型，不猜测答案",
}


def _render_library_sync(report: LibrarySyncReport) -> None:
    typer.echo(
        f"已只读同步：{report.course.course_name} / {report.course.classroom_name}"
        f"（课堂 {report.course.classroom_id}）"
    )
    typer.echo(
        f"章节 {report.chapters}｜节点 {report.nodes}（分组 {report.groups}，叶子 {report.leaves}）"
    )
    typer.echo(f"叶子元数据：成功 {report.leaf_metadata_ok}｜失败 {report.leaf_metadata_failed}")
    typer.echo(
        f"资料：附件型 {report.attachment_materials}｜在线课件 {report.card_materials}"
        f"（共 {report.card_pages} 页）"
    )
    typer.echo(
        f"传统练习：已归档 {report.practice_exercises}｜本次失败 {report.practice_failed}｜"
        f"题目 {report.practice_problems}｜官方键 {report.practice_official_keys}"
        f"（耗尽后揭示 {report.practice_revealed_keys}）｜缺键 {report.practice_missing_keys}｜"
        f"主观 {report.practice_subjective}｜未知 {report.practice_unknown}｜"
        f"载荷异常 {report.practice_malformed_keys}"
    )
    typer.echo(
        f"复习资源：文本已解码 {report.practice_text_readable}｜未解码 "
        f"{report.practice_text_unreadable}｜资源就绪 {report.practice_assets_ready}｜"
        f"失败 {report.practice_assets_failed}｜延期 {report.practice_assets_deferred}"
    )
    typer.echo(
        f"资源：可离线 {report.assets_ready}｜失败 {report.assets_failed}｜"
        f"延期 {report.assets_deferred}｜待下载 {report.assets_pending}"
    )
    typer.echo(
        f"本次下载 {report.downloaded_assets} 个（{report.downloaded_bytes} 字节）｜"
        f"复用 {report.reused_assets} 个"
    )
    if report.issues:
        typer.echo(f"需要注意的问题 {len(report.issues)} 项：")
        for issue in report.issues[:30]:
            target = issue.asset_id or issue.material_id or issue.node_id or "-"
            typer.echo(f"  - {target}：{issue.code}")
        if len(report.issues) > 30:
            typer.echo(f"  …其余 {len(report.issues) - 30} 项见 --json")


def _render_library_catalog(catalog: LibraryCatalog) -> None:
    course = catalog.course
    typer.echo(
        f"课程：{course.course_name} / {course.classroom_name}（课堂 {course.classroom_id}）"
    )
    if catalog.synced_at is None:
        typer.echo("尚未同步资料库；请运行 yt-hw library sync")
        return
    typer.echo(
        f"同步时间：{catalog.synced_at.astimezone().strftime('%Y-%m-%d %H:%M:%S')}｜"
        f"资料 {catalog.materials}｜资源可离线 {catalog.assets_ready}｜"
        f"失败 {catalog.assets_failed}｜延期 {catalog.assets_deferred}"
    )
    if catalog.practice_exercises:
        typer.echo(
            f"传统练习 {catalog.practice_exercises}｜题目 {catalog.practice_problems}｜"
            f"官方答案键 {catalog.practice_official_keys}"
            f"（耗尽后揭示 {catalog.practice_revealed_keys}）"
        )
    for chapter in catalog.chapters:
        typer.echo(f"\n[{chapter.position}] {chapter.title}")
        if not chapter.nodes:
            typer.echo("  （空章节）")
        for node in chapter.nodes:
            indent = "  " * node.depth
            details = f"{node.node_id}｜{_LIBRARY_KIND_LABELS[node.kind]}"
            if node.kind is LibraryNodeKind.GROUP:
                details += f"｜{node.title}"
            else:
                details += f"｜{node.title}"
                if node.leaf_type is not None:
                    details += f"｜leaf_type={node.leaf_type}"
                if node.leaf_info_error:
                    details += f"｜元数据失败：{node.leaf_info_error}"
                if node.material_id is not None:
                    page_text = f"｜{node.page_count} 页" if node.page_count is not None else ""
                    extraction = (
                        _LIBRARY_EXTRACTION_LABELS[node.extraction_status]
                        if node.extraction_status is not None
                        else "未运行"
                    )
                    details += (
                        f"｜资源 可用 {node.assets_ready}/失败 {node.assets_failed}/"
                        f"延期 {node.assets_deferred}{page_text}"
                        f"｜提取 {extraction}"
                    )
                elif node.exercise_key is not None:
                    details += (
                        f"｜题目 {node.practice_problem_count or 0}"
                        f"｜官方键 {node.practice_official_keys or 0}"
                        f"（揭示 {node.practice_revealed_keys or 0}）"
                        f"｜缺键 {node.practice_missing_keys or 0}"
                    )
            typer.echo(f"{indent}- {details}")


def _render_library_extraction(report: LibraryExtractionReport) -> None:
    typer.echo(
        f"离线提取：资料 {report.materials}｜成功 {report.extracted}｜部分 {report.partial}｜"
        f"不支持 {report.unsupported}｜失败 {report.failed}｜跳过 {report.skipped}｜"
        f"未运行 {report.not_run}｜文本片段 {report.documents}"
    )
    for issue in report.issues:
        target = issue.asset_id or issue.material_id or issue.node_id or "-"
        typer.echo(f"  - {target}：{issue.code}")


def _render_library_search(report: LibrarySearchReport) -> None:
    if not report.hits:
        typer.echo(f"未找到包含 {report.query!r} 的已提取文本。")
        return
    typer.echo(f"匹配 {report.matched_documents} 个页面/片段，显示前 {len(report.hits)} 条：")
    for hit in report.hits:
        page = f"｜第 {hit.page_number} 页" if hit.page_number is not None else ""
        typer.echo(f"\n- {hit.title}｜{hit.locator}{page}｜{hit.material_id}")
        typer.echo(f"  {hit.snippet}")


def _render_library_export(report: LibraryExportReport) -> None:
    typer.echo(f"已导出资料到：{report.destination}")
    typer.echo(
        f"资料 {report.materials}｜资源文件 {report.assets_copied}｜"
        f"文本片段 {report.documents}｜复制 {report.bytes_copied} 字节"
    )
    if report.practice_exercises:
        typer.echo(
            f"传统练习 {report.practice_exercises}｜题目 {report.practice_problems}｜"
            f"官方答案键 {report.practice_official_keys}（见 practice/review.md 或 review.json）"
        )
    typer.echo(f"清单：{report.manifest_path}")


def _render_library_practice(report: LibraryPracticeReport) -> None:
    if not report.exercises:
        typer.echo("本机尚无已归档的传统练习；请先运行 yt-hw library sync --json。")
        return
    typer.echo(f"传统练习 {len(report.exercises)} 份（课堂 {report.classroom_id}）：")
    for exercise in report.exercises:
        typer.echo(
            f"- {exercise.title}｜{exercise.exercise_key}｜题目 {exercise.problem_count}｜"
            f"官方键 {exercise.official_key_count}"
            f"（揭示 {exercise.revealed_key_count}）｜缺键 {exercise.missing_key_count}｜"
            f"主观 {exercise.subjective_count}｜未知 {exercise.unknown_count}"
        )


def _official_key_text(key: LibraryOfficialKey) -> str:
    if key.values:
        return " / ".join(key.values)
    return "；".join(
        f"第 {blank.number} 空接受：{' / '.join(blank.accepted)}" for blank in key.blanks
    )


def _render_library_review(report: LibraryReviewReport) -> None:
    typer.echo(
        f"复习查询：命中 {report.matched_problems} 题，显示 {len(report.items)} 条｜"
        f"官方键 {report.keys_available}（耗尽后揭示 {report.revealed_keys}）｜"
        f"客观缺键 {report.missing_keys}｜主观/未知 {report.subjective_or_unknown}"
    )
    if not report.items:
        typer.echo("没有符合条件的题目。")
        return
    for item in report.items:
        typer.echo(
            f"\n- {item.exercise_title}｜第 {item.problem_index} 题"
            f"（{item.problem_id}）｜{_LIBRARY_PROBLEM_TYPE_LABELS[item.problem_type]}"
            f"｜{_LIBRARY_ANSWER_STATUS_LABELS[item.answer_status]}"
        )
        if item.prompt:
            prefix = "题目（已解码）" if item.text_decoded else "题目预览（未解码）"
            for line in item.prompt.splitlines():
                typer.echo(f"  {prefix}：{line}")
        for option in item.options:
            typer.echo(f"  选项 {option.key}：{option.text}")
        for image in item.images:
            status = "已归档" if image.status is LibraryAssetStatus.READY else "未归档"
            typer.echo(
                f"  图片 #{image.ordinal}：{status}（{image.error_code or image.status.value}）"
            )
        if item.official_key is not None:
            typer.echo(f"  官方答案：{_official_key_text(item.official_key)}")
        else:
            typer.echo(f"  官方答案：无（{item.answer_status.value}）")
        history = item.attempt_history
        parts: list[str] = []
        if history.selected_answers:
            parts.append("选择：" + " / ".join(history.selected_answers))
        parts.extend(
            f"第 {blank.number} 空：{blank.answer or '（空）'}" for blank in history.blank_answers
        )
        if history.subjective_answer:
            parts.append("主观作答：" + history.subjective_answer.replace("\n", " "))
        typer.echo(
            "  个人历史（非答案键）："
            + ("；".join(parts) if parts else "（无记录）")
            + f"｜尝试 {item.attempts_used}/"
            + (str(item.max_attempts) if item.max_attempts is not None else "不限")
        )


def _render_library_recall_queue(report: LibraryRecallQueueReport) -> None:
    typer.echo(
        f"主动回忆：可评分 {report.total_keyed} 题｜当前到期 {report.total_due} 题｜"
        f"显示 {len(report.items)} 题（本输出不含官方答案或个人历史）"
    )
    if not report.items:
        typer.echo("当前没有到期的可评分题目；稍后再试或加 --include-not-due 查看全部。")
        return
    for item in report.items:
        typer.echo(
            f"\n- {item.exercise_title}｜第 {item.problem_index} 题"
            f"｜{_LIBRARY_PROBLEM_TYPE_LABELS[item.problem_type]}"
            f"｜复习 ID：{item.review_id}"
        )
        for line in (item.prompt or "（题干未提取）").splitlines():
            typer.echo(f"  {line}")
        for option in item.options:
            typer.echo(f"  选项 {option.key}：{option.text}")
        for blank in item.blanks:
            typer.echo(
                f"  第 {blank.number} 空（分值 {blank.score if blank.score is not None else '?'}）"
            )
        for image in item.images:
            status = "已归档" if image.status is LibraryAssetStatus.READY else "未归档"
            typer.echo(f"  图片 #{image.ordinal}：{status}")
        typer.echo(
            f"  已复习 {item.review_attempts} 次｜连续正确 {item.review_streak}｜"
            + (
                "本次到期"
                if item.is_due
                else f"下次复习 {item.next_due_at.isoformat() if item.next_due_at else '?'}"
            )
        )
        typer.echo(
            f'  作答：yt-hw library recall --review-id "{item.review_id}" --answer "<答案>" '
            "--json；查看官方答案：加 --reveal"
        )


def _render_library_recall_outcome(outcome: LibraryRecallOutcome) -> None:
    if outcome.action == "graded":
        typer.echo(
            f"回忆评分：{'正确' if outcome.is_correct else '错误'}｜"
            f"你的作答：{' / '.join(outcome.response)}"
        )
    else:
        typer.echo("已按 --reveal 显式揭示官方证据：")
    typer.echo(
        f"复习 ID：{outcome.review_id}｜"
        f"状态：{_LIBRARY_ANSWER_STATUS_LABELS[outcome.answer_status]}"
    )
    if outcome.official_key is not None:
        typer.echo(f"官方答案：{_official_key_text(outcome.official_key)}")
    else:
        typer.echo(f"官方答案：无（{outcome.answer_status.value}）")
    for image in outcome.images:
        status = "已归档" if image.status is LibraryAssetStatus.READY else "未归档"
        typer.echo(f"图片 #{image.ordinal}：{status}")
    typer.echo(
        f"累计复习 {outcome.review_attempts} 次｜连续正确 {outcome.review_streak}｜"
        + (
            f"下次复习 {outcome.next_due_at.isoformat()}"
            if outcome.next_due_at
            else "尚未安排下次复习"
        )
    )


def _render_library_history(report: LibrarySnapshotReport) -> None:
    typer.echo(
        f"练习观察快照：匹配 {report.total_snapshots} 条，显示 {report.returned} 条"
        + ("（只看有错误答法的快照）" if report.wrong_only else "")
    )
    if not report.snapshots and not report.recall_attempts:
        typer.echo("没有匹配的观察快照；请先运行 yt-hw library sync。")
        return
    for snapshot in report.snapshots:
        typer.echo(
            f"\n- {snapshot.observed_at.isoformat()}｜{snapshot.exercise_title}"
            f"｜快照 {snapshot.snapshot_id}｜题 {snapshot.problem_count}｜错 {snapshot.wrong_count}"
            f"｜对 {snapshot.right_count}｜未判 {snapshot.unresolved_count}"
        )
        for problem in snapshot.problems:
            typer.echo(
                f"  · 第 {problem.problem_index} 题（{problem.problem_id}）"
                f"｜{problem.answer_status.value}｜个人历史："
                + _snapshot_history_text(problem.attempt_history)
            )
            if problem.prompt:
                first_line = problem.prompt.splitlines()[0]
                if first_line:
                    typer.echo(f"    题面：{first_line[:160]}")
            if problem.official_key is not None:
                typer.echo(f"    官方答案：{_official_key_text(problem.official_key)}")
    typer.echo(f"\n主动回忆作答记录：{report.total_recall_attempts} 条（最新在前）")
    for attempt in report.recall_attempts:
        typer.echo(
            f"- {attempt.answered_at.isoformat()}｜{attempt.review_id}｜"
            f"{'正确' if attempt.is_correct else '错误'}｜作答：{' / '.join(attempt.response)}"
        )


def _snapshot_history_text(history: Any) -> str:
    parts: list[str] = []
    if history.selected_answers:
        parts.append("选择：" + " / ".join(history.selected_answers))
    parts.extend(
        f"第 {blank.number} 空：{blank.answer or '（空）'}" for blank in history.blank_answers
    )
    if history.subjective_answer:
        parts.append("主观：" + history.subjective_answer.replace("\n", " "))
    return "；".join(parts) if parts else "（无记录）"


@library_app.command("sync")
def library_sync(
    course: str | None = typer.Option(
        None, "--course", help="课堂 ID 或课程名片段；默认当前选中课程"
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """只读同步章节、传统练习官方答案证据与课件原件/整页图（不会提交作业）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().sync(course)
        if json_mode:
            _echo_json(report)
        else:
            _render_library_sync(report)
        return 0

    _execute(json_mode, action)


@library_app.command("list")
def library_list(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线查看章节树、资料类型和资源/提取状态。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            catalog = ctx.library_service().catalog(course)
        if json_mode:
            _echo_json(catalog)
        else:
            _render_library_catalog(catalog)
        return 0

    _execute(json_mode, action)


@library_app.command("practice")
def library_practice(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线列出已归档传统练习及官方答案键/缺失统计（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().practice(course)
        if json_mode:
            _echo_json(report)
        else:
            _render_library_practice(report)
        return 0

    _execute(json_mode, action)


@library_app.command("review")
def library_review(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    exercise: str | None = typer.Option(
        None, "--exercise", help="只查看指定练习（exercise_key、节点 ID 或练习 ID）"
    ),
    problem_type: str | None = typer.Option(
        None,
        "--type",
        help="题型筛选：judgement/single_choice/fill_blank/subjective/unknown/all",
    ),
    keyword: str | None = typer.Option(
        None, "--keyword", help="在题干预览、选项与官方答案键中离线过滤（不含个人尝试）"
    ),
    only_with_key: bool = typer.Option(
        False, "--only-with-key", help="只显示有可复习官方答案键的题目"
    ),
    limit: int = typer.Option(50, "--limit", min=1, max=500, help="最多返回题目数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线复习传统练习：官方答案键与个人历史严格分开，不提交、不联网。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().review(
                course,
                exercise=exercise,
                problem_type=problem_type,
                keyword=keyword,
                only_with_key=only_with_key,
                limit=limit,
            )
        if json_mode:
            _echo_json(report)
        else:
            _render_library_review(report)
        return 0

    _execute(json_mode, action)


@library_app.command("recall")
def library_recall(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    exercise: str | None = typer.Option(
        None, "--exercise", help="只复习指定练习（exercise_key、节点 ID 或练习 ID）"
    ),
    problem_type: str | None = typer.Option(
        None,
        "--type",
        help="题型筛选：judgement/single_choice/fill_blank/subjective/unknown/all",
    ),
    keyword: str | None = typer.Option(
        None, "--keyword", help="只按题面/选项/题型筛选，不搜索官方答案与个人历史"
    ),
    include_not_due: bool = typer.Option(
        False, "--include-not-due", help="同时显示尚未到期的已安排题目"
    ),
    limit: int = typer.Option(20, "--limit", min=1, max=200, help="最多返回题目数"),
    review_id: str | None = typer.Option(
        None, "--review-id", help="题目回忆 ID（队列输出的 review_id；配合 --answer/--reveal）"
    ),
    answers: list[str] | None = typer.Option(
        None,
        "--answer",
        help="你的回忆作答；判断/单选一次，多空填空按空位顺序重复。只在 --review-id 下使用",
    ),
    reveal: bool = typer.Option(
        False, "--reveal", help="显式揭示该题官方证据（需要 --review-id；不记录尝试）"
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线主动回忆：默认只显示题目；提交作答后评分，或显式揭示官方答案。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            service = ctx.library_service()
            acting = reveal or answers is not None
            if acting:
                if not review_id:
                    raise ConfigError("--answer 或 --reveal 需要同时提供 --review-id")
                if reveal and answers is not None:
                    raise ConfigError("--reveal 不能与 --answer 同时使用")
                if reveal:
                    outcome = service.recall_reveal(review_id, course)
                else:
                    if not answers:
                        raise ConfigError("--answer 至少需要提供一个答案")
                    outcome = service.recall_answer(review_id, answers, course)
                if json_mode:
                    _echo_json(outcome)
                else:
                    _render_library_recall_outcome(outcome)
                return 0
            if review_id is not None:
                raise ConfigError("--review-id 需要配合 --answer 或 --reveal 使用")
            report = service.recall_queue(
                course,
                exercise=exercise,
                problem_type=problem_type,
                keyword=keyword,
                include_not_due=include_not_due,
                limit=limit,
            )
        if json_mode:
            _echo_json(report)
        else:
            _render_library_recall_queue(report)
        return 0

    _execute(json_mode, action)


@library_app.command("history")
def library_history(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    exercise: str | None = typer.Option(
        None, "--exercise", help="只看指定练习（exercise_key、节点 ID 或练习 ID）"
    ),
    wrong_only: bool = typer.Option(False, "--wrong-only", help="只看含错误/待重答的练习快照"),
    limit: int = typer.Option(50, "--limit", min=1, max=100, help="最多返回快照条数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线查看不可变练习观察快照与个人错题记录（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().history(
                course,
                exercise=exercise,
                wrong_only=wrong_only,
                limit=limit,
            )
        if json_mode:
            _echo_json(report)
        else:
            _render_library_history(report)
        return 0

    _execute(json_mode, action)


@library_app.command("extract")
def library_extract(
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    force: bool = typer.Option(False, "--force", help="忽略已有版本，重新提取全部资料"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线提取已归档 PPT/PPTX 与在线课件文本（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().extract(course, force=force)
        if json_mode:
            _echo_json(report)
        else:
            _render_library_extraction(report)
        return 0

    _execute(json_mode, action)


@library_app.command("search")
def library_search(
    keyword: str = typer.Argument(..., help="要在已提取资料文本中查找的关键词"),
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    limit: int = typer.Option(20, "--limit", min=1, max=100, help="最多返回条数"),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线搜索已提取的课件页面/幻灯片文本（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().search(keyword, course, limit=limit)
        if json_mode:
            _echo_json(report)
        else:
            _render_library_search(report)
        return 0

    _execute(json_mode, action)


@library_app.command("export")
def library_export(
    destination: Path = typer.Argument(..., help="尚不存在的新导出目录；为避免覆盖会拒绝已有路径"),
    course: str | None = typer.Option(
        None, "--course", help="已同步课程的课堂 ID；默认当前选中课程"
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """离线导出原件、整页图、文本、传统练习复习与 manifest.json（不联网）。"""

    def action() -> int:
        with build_context(load_config()) as ctx:
            report = ctx.library_service().export(destination, course)
        if json_mode:
            _echo_json(report)
        else:
            _render_library_export(report)
        return 0

    _execute(json_mode, action)


@skill_app.command("path")
def skill_path(
    name: str = typer.Option(
        SKILL_NAME,
        "--name",
        help=(f"内置 skill 名称：{SKILL_NAME}、{LIBRARY_SKILL_NAME} 或 {FREE_SKILL_NAME}"),
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """显示随安装包分发的 Agent skill 目录路径（不联网）。"""

    def action() -> int:
        path = bundled_skill_dir(name)
        if json_mode:
            _echo_json({"path": str(path)})
        else:
            typer.echo(str(path))
        return 0

    _execute(json_mode, action)


@skill_app.command("export")
def skill_export(
    destination: Path = typer.Argument(
        ...,
        help="Agent 的 skills 目录；会在其中创建所选 skill 的目录",
    ),
    name: str = typer.Option(
        SKILL_NAME,
        "--name",
        help=(f"内置 skill 名称：{SKILL_NAME}、{LIBRARY_SKILL_NAME} 或 {FREE_SKILL_NAME}"),
    ),
    json_mode: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """把随安装包分发的 skill 导出到指定 skills 目录（不联网，不覆盖旧目录）。"""

    def action() -> int:
        target = export_bundled_skill(destination, name)
        if json_mode:
            _echo_json({"path": str(target)})
        else:
            typer.echo(f"已导出 Agent skill：{target}")
        return 0

    _execute(json_mode, action)


def main() -> NoReturn:
    app()
    raise SystemExit(0)


if __name__ == "__main__":
    main()
