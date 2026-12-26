"""Yuketang HTTP gateway built on the dedicated browser session."""

from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from yt_hw.adapters.font.decoder import OUTLINE_DECODE_VERSION, OutlineFontDecoder
from yt_hw.adapters.http import HttpxDownloader
from yt_hw.adapters.yuketang.browser_session import BrowserSession, HttpResponse
from yt_hw.adapters.yuketang.normalize import (
    collect_image_urls,
    parse_assignment_plan,
    parse_course_detail,
    parse_course_list,
    parse_exercise_problems,
    parse_exercise_snapshots,
    parse_leaf_info,
    parse_todo,
)
from yt_hw.adapters.yuketang.payload import (
    build_problem_apply_payload,
    build_problem_apply_subjective_payload,
)
from yt_hw.adapters.yuketang.upload import (
    OssUploader,
    decrypt_upload_token,
    make_object_name,
)
from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import SubmitReceipt
from yt_hw.domain.errors import (
    ConfigError,
    GatewayError,
    LoginExpired,
    RateLimited,
    StorageError,
    SubmissionNotSent,
    SubmissionUncertain,
)
from yt_hw.domain.model.course import AssignmentPlan, CourseSummary, TodoItem
from yt_hw.domain.model.problem import (
    ExerciseBundle,
    ExerciseStateBundle,
    ImageRef,
    LeafInfo,
    Problem,
)
from yt_hw.domain.model.subjective import SubjectiveAttachment, UploadedAttachment
from yt_hw.domain.rules.subjective import format_upload_size

_RETRY_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*seconds", re.IGNORECASE)


class YuketangClient:
    """Implements :class:`YuketangGateway` for the verified ``www.yuketang.cn`` deployment."""

    def __init__(
        self,
        *,
        session: BrowserSession,
        downloader: HttpxDownloader,
        blob_store: BlobStore,
        decoder: OutlineFontDecoder,
        clock: Clock,
        id_factory: Callable[[], object] = uuid4,
        oss_uploader: OssUploader | None = None,
    ) -> None:
        self._session = session
        self._downloader = downloader
        self._blobs = blob_store
        self._decoder = decoder
        self._clock = clock
        self._id_factory = id_factory
        self._oss = oss_uploader or OssUploader()

    def ensure_ready(self) -> None:
        """Fail closed before a command if login is missing or a challenge is visible."""

        self._session.assert_ready()

    def check_session(self) -> bool:
        return self._session.check_authenticated()

    def list_courses(self) -> list[CourseSummary]:
        response = self._session.request("GET", "/v2/api/web/courses/list", params={"identity": 2})
        payload = self._expect_json(response, "读取课程列表")
        self._expect_errcode_zero(payload, "读取课程列表")
        return parse_course_list(payload)

    def get_course(self, classroom_id: str) -> CourseSummary:
        response = self._session.request(
            "GET", f"/v2/api/web/classrooms/{classroom_id}", params={"role": 5}
        )
        payload = self._expect_json(response, "读取课程详情")
        self._expect_errcode_zero(payload, "读取课程详情")
        return parse_course_detail(payload)

    def list_todo(self, course: CourseSummary) -> list[TodoItem]:
        if course.sku_id is None:
            raise ConfigError("所选课程缺少 SKU，请重新运行 yt-hw use")
        response = self._session.request(
            "GET",
            f"/c27/online_courseware/course/classroom/{course.classroom_id}/{course.sku_id}/todo_list/",
            params={"client_type": "web"},
            headers=self._headers_for(course),
        )
        payload = self._expect_json(response, "读取待办列表")
        if payload.get("success") is False:
            raise GatewayError(f"读取待办列表失败: {payload.get('msg') or 'unknown error'}")
        return parse_todo(payload)

    def plan_assignment(
        self,
        course: CourseSummary,
        leaf_id: str,
        *,
        todo: TodoItem | None = None,
    ) -> AssignmentPlan:
        leaf = self._leaf_info(course, leaf_id)
        payload, _raw_hash = self._exercise_raw(course, leaf)
        if todo is not None:
            expired = todo.expired or (
                todo.deadline is not None and todo.deadline < self._clock.now()
            )
            leaf = leaf.model_copy(
                update={
                    "deadline": leaf.deadline or todo.deadline,
                    "locked": leaf.locked or expired,
                }
            )
        if leaf.deadline is not None and leaf.deadline < self._clock.now():
            leaf = leaf.model_copy(update={"locked": True})
        return parse_assignment_plan(course, leaf, payload)

    def fetch_exercise(self, course: CourseSummary, leaf_id: str) -> ExerciseBundle:
        leaf = self._leaf_info(course, leaf_id)
        payload, raw_hash = self._exercise_raw(course, leaf)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise GatewayError("作业响应缺少 data")

        mapping: dict[str, str] = {}
        font_hash: str | None = None
        font_url = data.get("font")
        if isinstance(font_url, str) and font_url:
            font_bytes = self._download(font_url, "动态字体")
            font_hash = self._blobs.put(font_bytes)
            mapping = self._decoder.mapping_from_bytes(font_bytes)

        image_refs: dict[str, ImageRef] = {}
        for url in collect_image_urls(payload):
            data_bytes, content_type = self._download_with_type(url, "题目图片")
            image_hash = self._blobs.put(data_bytes)
            media_type = content_type
            if not media_type.startswith("image/"):
                guessed = mimetypes.guess_type(urlparse(url).path)[0]
                media_type = guessed if guessed and guessed.startswith("image/") else "image/png"
            image_refs[url] = ImageRef(sha256=image_hash, media_type=media_type, url=url)

        problems = parse_exercise_problems(
            payload,
            leaf_id=leaf.leaf_id,
            exercise_id=leaf.exercise_id,
            mapping=mapping,
            image_refs=image_refs,
        )
        observed_at = self._clock.now()
        snapshots = parse_exercise_snapshots(
            payload,
            leaf_id=leaf.leaf_id,
            exercise_id=leaf.exercise_id,
            observed_at=observed_at,
            raw_hash=raw_hash,
            id_factory=self._id_factory,
        )
        return ExerciseBundle(
            leaf=leaf,
            problems=tuple(problems),
            snapshots=tuple(snapshots),
            raw_hash=raw_hash,
            font_hash=font_hash,
            decode_version=OUTLINE_DECODE_VERSION,
        )

    def fetch_states(self, course: CourseSummary, leaf_id: str) -> ExerciseStateBundle:
        leaf = self._leaf_info(course, leaf_id)
        payload, raw_hash = self._exercise_raw(course, leaf)
        observed_at = self._clock.now()
        snapshots = parse_exercise_snapshots(
            payload,
            leaf_id=leaf.leaf_id,
            exercise_id=leaf.exercise_id,
            observed_at=observed_at,
            raw_hash=raw_hash,
            id_factory=self._id_factory,
        )
        return ExerciseStateBundle(leaf=leaf, snapshots=tuple(snapshots), raw_hash=raw_hash)

    def submit(
        self,
        course: CourseSummary,
        problem: Problem,
        answers: Sequence[str],
    ) -> SubmitReceipt:
        payload = build_problem_apply_payload(course.classroom_id, problem, answers)
        return self._post_problem_apply(course, payload)

    def submit_subjective(
        self,
        course: CourseSummary,
        problem: Problem,
        content_html: str,
        attachments: Sequence[UploadedAttachment],
    ) -> SubmitReceipt:
        payload = build_problem_apply_subjective_payload(
            course.classroom_id,
            problem,
            content_html,
            attachments,
        )
        return self._post_problem_apply(course, payload)

    def upload_subjective_attachments(
        self,
        course: CourseSummary,
        exercise_id: str,
        problem_id: str,
        attachments: Sequence[SubjectiveAttachment],
    ) -> tuple[UploadedAttachment, ...]:
        if not attachments:
            return ()
        response = self._session.request(
            "GET",
            "/pc/upload_info/exercise_attachment/",
            params={"exercise_id": exercise_id, "problem_id": problem_id},
            headers=self._headers_for(course),
        )
        payload = self._expect_json(response, "读取附件上传凭据")
        if payload.get("success") is False:
            raise GatewayError(f"读取附件上传凭据失败: {payload.get('msg') or 'unknown error'}")
        data = payload.get("data")
        encrypted = data.get("upload") if isinstance(data, dict) else None
        if not isinstance(encrypted, str) or not encrypted:
            raise GatewayError("附件上传凭据响应缺少 data.upload")
        credentials = decrypt_upload_token(encrypted)
        if credentials.expiration is not None and credentials.expiration <= self._clock.now():
            raise GatewayError("附件上传凭据已过期，请重新运行")
        uploaded: list[UploadedAttachment] = []
        for attachment in attachments:
            try:
                data_bytes = self._blobs.get(attachment.sha256)
            except KeyError as exc:
                raise StorageError(f"缺少附件 blob {attachment.sha256[:12]}…") from exc
            if len(data_bytes) != attachment.size:
                raise StorageError(f"附件 blob 大小不一致: {attachment.file_name}")
            object_name = make_object_name(credentials.upload_dir, attachment.file_name)
            file_url = self._oss.upload(
                credentials,
                object_name,
                data_bytes,
                attachment.media_type or "application/octet-stream",
            )
            uploaded.append(
                UploadedAttachment(
                    file_name=attachment.file_name,
                    file_url=file_url,
                    file_type=Path(attachment.file_name).suffix.lower().lstrip("."),
                    file_size=format_upload_size(attachment.size),
                    size_bytes=attachment.size,
                )
            )
        return tuple(uploaded)

    def _post_problem_apply(
        self,
        course: CourseSummary,
        payload: dict[str, Any],
    ) -> SubmitReceipt:
        csrf = self._session.csrf_token()
        if not csrf:
            raise SubmissionNotSent("缺少 CSRF cookie；请重新运行 yt-hw login")
        headers = {
            **self._headers_for(course),
            "Content-Type": "application/json",
            "X-CSRFToken": csrf,
        }
        response = self._session.request(
            "POST",
            "/mooc-api/v1/lms/exercise/problem_apply/",
            json_body=payload,
            headers=headers,
        )
        return self._interpret_submit_response(response)

    def _interpret_submit_response(self, response: HttpResponse) -> SubmitReceipt:
        if response.status == 0:
            raise SubmissionUncertain(
                "提交请求超时或连接中断，结果不确定: " + (response.error or "network error")[:200]
            )
        response_hash = self._blobs.put(response.text.encode("utf-8")) if response.text else None
        if response.status == 429:
            raise RateLimited(
                self._retry_after(response.text),
                http_status=429,
                response_hash=response_hash,
            )
        if response.status >= 500:
            raise SubmissionUncertain(
                f"提交收到 HTTP {response.status}，结果不确定",
                http_status=response.status,
                response_hash=response_hash,
            )
        return SubmitReceipt(
            http_status=response.status,
            accepted=200 <= response.status < 300,
            response_blob_sha=response_hash,
        )

    def _expect_json(self, response: HttpResponse, context: str) -> dict[str, Any]:
        if response.status == 0 or response.error:
            raise GatewayError(f"{context}失败: {response.error or 'network error'}")
        if response.status in {401, 403}:
            raise LoginExpired(f"{context}被拒绝（HTTP {response.status}），请重新登录")
        if response.status == 429:
            raise RateLimited(self._retry_after(response.text), response_hash=None)
        if response.status >= 400:
            raise GatewayError(f"{context}失败: HTTP {response.status}")
        try:
            parsed = json.loads(response.text)
        except json.JSONDecodeError as exc:
            lowered = response.text[:2000].lower()
            if "登录" in response.text[:2000] or "login" in lowered:
                raise LoginExpired(f"{context}返回了登录页，请重新运行 yt-hw login") from exc
            raise GatewayError(f"{context}返回了无法解析的 JSON") from exc
        if not isinstance(parsed, dict):
            raise GatewayError(f"{context}返回了非对象 JSON")
        return parsed

    @staticmethod
    def _expect_errcode_zero(payload: dict[str, Any], context: str) -> None:
        errcode = payload.get("errcode")
        if errcode not in (None, 0):
            raise GatewayError(f"{context}失败: {payload.get('errmsg') or errcode}")

    def _leaf_info(self, course: CourseSummary, leaf_id: str) -> LeafInfo:
        header = self._headers_for(course)
        response = self._session.request(
            "GET",
            f"/mooc-api/v1/lms/learn/leaf_info/{course.classroom_id}/{leaf_id}/",
            params={"classroom_id": course.classroom_id},
            headers=header,
        )
        payload = self._expect_json(response, "读取作业元数据")
        if payload.get("success") is not True:
            raise GatewayError(f"读取作业元数据失败: {payload.get('msg') or 'unknown error'}")
        return parse_leaf_info(course.classroom_id, leaf_id, payload)

    def _exercise_raw(
        self,
        course: CourseSummary,
        leaf: LeafInfo,
    ) -> tuple[dict[str, Any], str]:
        response = self._session.request(
            "GET",
            f"/mooc-api/v1/lms/exercise/get_exercise_list/{leaf.exercise_id}/{leaf.sku_id}/",
            headers=self._headers_for(course),
        )
        payload = self._expect_json(response, "读取作业题目")
        if payload.get("success") is not True:
            raise GatewayError(f"读取作业题目失败: {payload.get('msg') or 'unknown error'}")
        raw_hash = self._blobs.put(response.text.encode("utf-8"))
        return payload, raw_hash

    def _headers_for(self, course: CourseSummary) -> dict[str, str]:
        headers = {"classroom-id": course.classroom_id}
        if course.university_id:
            headers["university-id"] = course.university_id
        return headers

    def _download(self, url: str, label: str) -> bytes:
        return self._download_with_type(url, label)[0]

    def _download_with_type(self, url: str, label: str) -> tuple[bytes, str]:
        try:
            resource = self._downloader.get(url)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise GatewayError(f"下载{label}失败: {type(exc).__name__}") from exc
        return resource.data, resource.content_type

    @staticmethod
    def _retry_after(text: str) -> float:
        match = _RETRY_RE.search(text)
        seconds = float(match.group(1)) if match else 20.0
        return min(180.0, max(1.0, seconds))
