"""Subjective question feed and local answer preview."""

# The self-contained HTML preview template intentionally keeps long CSS/HTML lines.
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

from pydantic import ValidationError

from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import (
    SubjectiveAttachmentPreview,
    SubjectivePreview,
    SubjectiveQuestionAssignment,
    SubjectiveQuestionView,
)
from yt_hw.application.usecases.ingest import IngestService
from yt_hw.application.usecases.planning import PlanService
from yt_hw.application.usecases.question_views import local_question_images
from yt_hw.domain.errors import ConfigError, StorageError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import ProblemStateStatus, QuestionType
from yt_hw.domain.model.problem import ExerciseBundle, Problem
from yt_hw.domain.model.snapshot import ProblemSnapshot
from yt_hw.domain.model.subjective import SubjectiveAnswerSheet
from yt_hw.domain.rules.subjective import (
    MAX_SUBJECTIVE_ATTACHMENT_TOTAL_BYTES,
    MAX_SUBJECTIVE_ATTACHMENTS,
    sanitize_answer_html,
    subjective_answer_hash,
    text_to_answer_html,
)


class SubjectiveQuestionsService:
    """Refresh pending assignments and return only open subjective questions."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        blob_store: BlobStore,
        clock: Clock,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._blobs = blob_store
        self._clock = clock

    def pending(
        self,
        course: CourseSummary,
        leaf_ids: Sequence[str] | None = None,
    ) -> list[SubjectiveQuestionAssignment]:
        plan = PlanService(self._gateway, self._clock).build(course, leaf_ids)
        ingest = IngestService(self._gateway, self._store, self._clock)
        assignments: list[SubjectiveQuestionAssignment] = []
        for assignment in plan.assignments:
            if assignment.locked or assignment.subjective_count == 0:
                continue
            bundle = ingest.ingest_one(
                course,
                assignment.leaf_id,
                deadline=assignment.deadline,
            )
            snapshots = {snapshot.problem_id: snapshot for snapshot in bundle.snapshots}
            questions: list[SubjectiveQuestionView] = []
            for problem in bundle.problems:
                if problem.type is not QuestionType.SUBJECTIVE:
                    continue
                snapshot = snapshots.get(problem.problem_id)
                if (
                    snapshot is None
                    or snapshot.derive_subjective_status() is not ProblemStateStatus.OPEN
                ):
                    continue
                questions.append(_subjective_question_view(problem, snapshot, self._blobs))
            if questions:
                assignments.append(
                    SubjectiveQuestionAssignment(
                        leaf_id=bundle.leaf.leaf_id,
                        title=bundle.leaf.title,
                        deadline=bundle.leaf.deadline,
                        questions=tuple(questions),
                    )
                )
        return assignments


def _subjective_question_view(
    problem: Problem,
    snapshot: ProblemSnapshot,
    blobs: BlobStore,
) -> SubjectiveQuestionView:
    return SubjectiveQuestionView(
        problem_id=problem.problem_id,
        index=problem.ref.index,
        type=problem.type,
        type_text=problem.type_text,
        score=problem.score,
        stem=problem.stem,
        allow_results=problem.allow_results,
        links=problem.links,
        images=local_question_images(problem, blobs),
        fingerprint=problem.fingerprint,
        remaining=snapshot.remaining,
        state=snapshot.derive_subjective_status(),
    )


class SubjectivePreviewService:
    """Validate a local answer sheet and render a self-contained HTML preview."""

    def __init__(
        self,
        store: StateStore,
        blob_store: BlobStore,
        clock: Clock,
        preview_dir: Path,
    ) -> None:
        self._store = store
        self._blobs = blob_store
        self._clock = clock
        self._preview_dir = preview_dir

    def preview(
        self,
        answers_path: Path,
        *,
        leaf_id: str | None = None,
        persist_attachments: bool = False,
    ) -> SubjectivePreview:
        sheet_path = answers_path.expanduser().resolve()
        sheet = _load_answer_sheet(sheet_path)
        bundle, problem, snapshot = self._find_problem(sheet.problem_id, leaf_id)
        if sheet.fingerprint != problem.fingerprint:
            raise ConfigError(
                "题目指纹不匹配；请重新运行 yt-hw subjective questions 获取最新答案单"
            )
        allow_results = problem.allow_results
        if not allow_results:
            raise ConfigError("平台未返回允许的作答方式，无法预览")

        warnings: list[str] = []
        content_text = sheet.content_text.strip()
        content_html_input = sheet.content_html.strip()
        if content_text and content_html_input:
            raise ConfigError("content_text 与 content_html 只能提供一个")
        if content_text:
            if "text" not in allow_results:
                raise ConfigError("本题不允许文本作答")
            content_html = text_to_answer_html(content_text)
        elif content_html_input:
            if "text" not in allow_results:
                raise ConfigError("本题不允许文本作答")
            content_html = sanitize_answer_html(content_html_input)
            if "<img" in content_html_input.lower():
                warnings.append("预览不渲染内嵌图片，已移除 img 标签")
        else:
            content_html = ""

        attachments: list[SubjectiveAttachmentPreview] = []
        total_bytes = 0
        if sheet.attachments and "file" not in allow_results:
            raise ConfigError("本题不允许附件作答")
        if len(sheet.attachments) > MAX_SUBJECTIVE_ATTACHMENTS:
            raise ConfigError(
                f"附件最多 {MAX_SUBJECTIVE_ATTACHMENTS} 个，实际 {len(sheet.attachments)} 个"
            )
        for item in sheet.attachments:
            path = Path(item.path).expanduser()
            if not path.is_absolute():
                path = (sheet_path.parent / path).resolve()
            else:
                path = path.resolve()
            if not path.exists():
                raise ConfigError(f"附件不存在: {path}")
            if not path.is_file():
                raise ConfigError(f"附件不是普通文件: {path}")
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise ConfigError(f"无法读取附件信息 {path}: {exc}") from exc
            if size == 0:
                raise ConfigError(f"附件为空: {path}")
            total_bytes += size
            if total_bytes > MAX_SUBJECTIVE_ATTACHMENT_TOTAL_BYTES:
                raise ConfigError("附件总大小超过 1GB 限制")
            try:
                digest = _sha256_file(path)
            except OSError as exc:
                raise ConfigError(f"无法读取附件 {path}: {exc}") from exc
            if persist_attachments:
                stored = self._blobs.put_stream(_iter_file_chunks(path))
                if stored != digest:
                    raise StorageError(f"附件 blob 校验失败: {path.name}")
            attachments.append(
                SubjectiveAttachmentPreview(
                    file_name=path.name,
                    media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                    size=size,
                    sha256=digest,
                    source_path=str(path),
                )
            )

        if not content_html and not attachments:
            if (
                "pic" in allow_results
                and "text" not in allow_results
                and "file" not in allow_results
            ):
                raise ConfigError("当前不支持图片 pic 作答；请提供正文或附件")
            raise ConfigError("主观题答案不能为空：至少提供正文或一个附件")
        if attachments and not content_html:
            warnings.append("正文为空，仅提交附件")

        state = snapshot.derive_subjective_status()
        remaining = snapshot.remaining
        if state is not ProblemStateStatus.OPEN:
            warnings.append(f"当前题目状态为 {state.value}，预览仅供查看，不能提交")
        if remaining is not None and remaining <= 0:
            warnings.append("当前没有剩余作答机会")

        answer_hash = subjective_answer_hash(
            problem.problem_id,
            content_html,
            tuple(attachment.sha256 for attachment in attachments),
        )
        safe_problem_id = re.sub(r"[^A-Za-z0-9_.-]", "_", problem.problem_id)
        preview_path = self._preview_dir / f"subjective-{safe_problem_id}-{answer_hash[:12]}.html"
        preview = SubjectivePreview(
            problem_id=problem.problem_id,
            snapshot_id=snapshot.id,
            leaf_id=bundle.leaf.leaf_id,
            title=bundle.leaf.title,
            index=problem.ref.index,
            type=problem.type,
            type_text=problem.type_text,
            score=problem.score,
            stem=problem.stem,
            allow_results=allow_results,
            links=problem.links,
            images=local_question_images(problem, self._blobs),
            fingerprint=problem.fingerprint,
            remaining=remaining,
            state=state,
            deadline=bundle.leaf.deadline,
            content_html=content_html,
            attachments=tuple(attachments),
            attachment_total_bytes=total_bytes,
            answer_hash=answer_hash,
            explanation=sheet.explanation,
            warnings=tuple(warnings),
            preview_path=str(preview_path),
            generated_at=self._clock.now(),
        )
        try:
            self._preview_dir.mkdir(parents=True, exist_ok=True)
            preview_path.write_text(_render_preview_html(preview), encoding="utf-8")
        except OSError as exc:
            raise StorageError(f"无法写入主观题预览 {preview_path}: {exc}") from exc
        return preview

    def _find_problem(
        self,
        problem_id: str,
        leaf_id: str | None,
    ) -> tuple[ExerciseBundle, Problem, ProblemSnapshot]:
        if leaf_id is not None:
            bundle = self._store.get_latest_exercise(leaf_id)
            if bundle is None:
                raise ConfigError(
                    f"本机没有作业 {leaf_id} 的快照；请先运行 "
                    f"yt-hw subjective questions --leaf {leaf_id}"
                )
            problem = next(
                (item for item in bundle.problems if item.problem_id == problem_id),
                None,
            )
        else:
            problem = self._store.get_problem(problem_id)
            if problem is None:
                raise ConfigError("本机没有该主观题；请先运行 yt-hw subjective questions")
            bundle = self._store.get_latest_exercise(problem.ref.leaf_id)
            if bundle is None:
                raise ConfigError("本机缺少该题所在作业的快照；请重新运行 subjective questions")
            problem = next(
                (item for item in bundle.problems if item.problem_id == problem_id),
                None,
            )
        if problem is None:
            raise ConfigError("本机快照中没有该题")
        if problem.type is not QuestionType.SUBJECTIVE:
            raise ConfigError("该题不是主观题")
        snapshot = next(
            (item for item in bundle.snapshots if item.problem_id == problem_id),
            None,
        )
        if snapshot is None:
            raise ConfigError("本机缺少该题的状态快照")
        return bundle, problem, snapshot


def _load_answer_sheet(path: Path) -> SubjectiveAnswerSheet:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"答案单不存在: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"无法读取答案单 {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"答案单不是合法 JSON: {exc}") from exc
    try:
        return SubjectiveAnswerSheet.model_validate(raw)
    except ValidationError as exc:
        details = "；".join(
            f"{'.'.join(str(part) for part in error['loc']) or '答案单'}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(f"主观题答案单格式错误: {details}") from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_file_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            yield chunk


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size}B"
    if size < 1024 * 1024:
        return f"{size / 1024:.2f}KB"
    return f"{size / (1024 * 1024):.2f}MB"


def _render_preview_html(preview: SubjectivePreview) -> str:
    title = html.escape(f"主观题预览 · {preview.title}")
    stem = html.escape(preview.stem).replace("\n", "<br>")
    allow_results = "、".join(html.escape(item) for item in preview.allow_results) or "未返回"
    remaining = "未知" if preview.remaining is None else str(preview.remaining)
    deadline = preview.deadline.isoformat() if preview.deadline is not None else "无"
    links = "".join(
        f"<li><strong>{html.escape(link.text)}</strong><br><code>{html.escape(link.url)}</code></li>"
        for link in preview.links
    )
    links_html = f"<ul>{links}</ul>" if links else '<p class="muted">无题干链接。</p>'
    images_html = (
        "<p>题目图片 "
        + str(len(preview.images))
        + " 张（本地 blob）：</p><ul>"
        + "".join(
            f"<li><code>{html.escape(image.local_path)}</code></li>" for image in preview.images
        )
        + "</ul>"
        if preview.images
        else '<p class="muted">无题目图片。</p>'
    )
    if preview.attachments:
        attachments_html = (
            "<ul>"
            + "".join(
                "<li><strong>"
                + html.escape(attachment.file_name)
                + "</strong>"
                + f"<br>大小 {_format_size(attachment.size)}（{attachment.size} 字节）"
                + f"<br>类型 {html.escape(attachment.media_type)}"
                + f"<br>SHA-256 <code>{attachment.sha256}</code>"
                + f"<br>本地路径 <code>{html.escape(attachment.source_path)}</code></li>"
                for attachment in preview.attachments
            )
            + "</ul>"
        )
    else:
        attachments_html = '<p class="muted">无附件。</p>'
    warnings_html = (
        '<div class="warnings"><strong>注意</strong><ul>'
        + "".join(f"<li>{html.escape(item)}</li>" for item in preview.warnings)
        + "</ul></div>"
        if preview.warnings
        else ""
    )
    answer_html = preview.content_html or '<p class="muted">（正文为空，仅附件）</p>'
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ margin: 0; background: #f5f6f8; color: #1f2937; font: 15px/1.65 system-ui, "Microsoft YaHei", sans-serif; }}
main {{ max-width: 920px; margin: 28px auto; padding: 28px 34px; background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; }}
h1 {{ margin: 0 0 4px; font-size: 24px; }}
h2 {{ margin: 26px 0 10px; font-size: 17px; border-bottom: 1px solid #e5e7eb; padding-bottom: 6px; }}
.subtitle, .muted {{ color: #6b7280; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ text-align: left; padding: 6px 10px; border-bottom: 1px solid #f0f1f3; vertical-align: top; }}
th {{ width: 150px; color: #4b5563; font-weight: 600; }}
.stem, .answer {{ padding: 14px 16px; background: #fafafa; border: 1px solid #e5e7eb; border-radius: 6px; overflow-wrap: anywhere; }}
.answer pre, .answer code {{ white-space: pre-wrap; }}
.warnings {{ margin: 16px 0; padding: 10px 14px; background: #fff7ed; border: 1px solid #fed7aa; border-radius: 6px; }}
.hash {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; word-break: break-all; }}
</style>
</head>
<body>
<main>
<h1>主观题预览</h1>
<p class="subtitle">仅本地预览，不会提交；请核对正文、附件和题目状态后再决定是否继续。</p>
{warnings_html}
<h2>题目</h2>
<table>
<tr><th>作业</th><td>{html.escape(preview.title)}（leaf {html.escape(preview.leaf_id)}）</td></tr>
<tr><th>题目</th><td>第 {preview.index} 题 · {html.escape(preview.type_text)} · {preview.score:g} 分 · problem {html.escape(preview.problem_id)}</td></tr>
<tr><th>状态</th><td>{html.escape(preview.state.value)} · 剩余机会 {remaining} · 截止 {html.escape(deadline)}</td></tr>
<tr><th>允许作答方式</th><td>{allow_results}</td></tr>
<tr><th>题目指纹</th><td class="hash">{html.escape(preview.fingerprint)}</td></tr>
</table>
<div class="stem">{stem}</div>
<h3>题干链接</h3>
{links_html}
<h3>题目图片</h3>
{images_html}
<h2>答案正文</h2>
<div class="answer">{answer_html}</div>
<h2>附件</h2>
{attachments_html}
<p class="muted">附件合计 {_format_size(preview.attachment_total_bytes)}（{preview.attachment_total_bytes} 字节）。</p>
<h2>提交前核对</h2>
<p>答案哈希（正文 + 附件顺序）：</p>
<p class="hash">{html.escape(preview.answer_hash)}</p>
<p class="muted">预览生成时间：{html.escape(preview.generated_at.isoformat())}</p>
<p class="muted">预览文件：<code>{html.escape(preview.preview_path)}</code></p>
</main>
</body>
</html>
"""
