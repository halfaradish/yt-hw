"""Course discovery and local selection."""

from __future__ import annotations

from typing import cast

from pydantic import JsonValue, ValidationError

from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.domain.errors import ConfigError
from yt_hw.domain.model.course import CourseSummary

SETTING_SELECTED_COURSE = "selected_course"


class CourseService:
    """Resolve and persist which classroom the local user selected."""

    def __init__(self, gateway: YuketangGateway, store: StateStore) -> None:
        self._gateway = gateway
        self._store = store

    def list_courses(self) -> list[CourseSummary]:
        return self._gateway.list_courses()

    def try_get_selected_course(self) -> CourseSummary | None:
        raw = self._store.get_setting(SETTING_SELECTED_COURSE)
        if raw is None:
            return None
        try:
            course = CourseSummary.model_validate(raw)
        except ValidationError as exc:
            raise ConfigError("本机保存的课程配置无效，请重新运行 yt-hw use") from exc
        if course.sku_id is None:
            course = self._gateway.get_course(course.classroom_id)
            self._save_course(course)
        return course

    def get_selected_course(self) -> CourseSummary:
        course = self.try_get_selected_course()
        if course is None:
            raise ConfigError("尚未选择课程，请先运行 yt-hw use <课堂 ID 或课程名>")
        if course.sku_id is None:
            raise ConfigError("所选课程缺少 SKU 信息，请重新运行 yt-hw use 选择课程")
        return course

    def select_course(self, query: str) -> CourseSummary:
        text = query.strip()
        if not text:
            raise ConfigError("课程查询不能为空")
        courses = self._gateway.list_courses()
        exact = [item for item in courses if item.classroom_id == text]
        if exact:
            matches = exact
        else:
            needle = text.casefold()
            matches = [
                item
                for item in courses
                if needle in item.course_name.casefold() or needle in item.classroom_name.casefold()
            ]
        if not matches:
            raise ConfigError(
                f"当前账号没有匹配 {text!r} 的课程；可先运行 yt-hw courses 查看课堂 ID"
            )
        if len(matches) > 1:
            lines = [
                f"{item.classroom_id}  {item.course_name} / {item.classroom_name}"
                for item in matches[:12]
            ]
            raise ConfigError("课程片段匹配到多项，请改用课堂 ID：\n" + "\n".join(lines))
        detail = self._gateway.get_course(matches[0].classroom_id)
        if detail.sku_id is None:
            raise ConfigError("课程详情没有返回 SKU，已拒绝保存不完整配置")
        self._save_course(detail)
        return detail

    def _save_course(self, course: CourseSummary) -> None:
        payload = cast("dict[str, JsonValue]", course.model_dump(mode="json"))
        self._store.set_setting(SETTING_SELECTED_COURSE, payload)
