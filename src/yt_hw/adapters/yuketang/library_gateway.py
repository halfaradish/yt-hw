"""GET-only Yuketang library gateway over the verified browser session."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from yt_hw.adapters.yuketang.browser_session import BrowserSession, HttpResponse
from yt_hw.adapters.yuketang.library_payload import (
    parse_cards_payload,
    parse_chapter_payload,
    parse_leaf_library_payload,
)
from yt_hw.adapters.yuketang.normalize import parse_course_detail, parse_course_list
from yt_hw.application.ports.library import (
    CardsFetch,
    ChapterFetch,
    ExerciseFetch,
    LeafFetch,
    LibraryGateway,
)
from yt_hw.domain.errors import GatewayError, LoginExpired, SessionUnavailable
from yt_hw.domain.model.course import CourseSummary


class YuketangLibraryGateway:
    """Read-only metadata adapter; it deliberately has no submission method."""

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def assert_ready(self) -> None:
        self._session.assert_ready()

    def _get_json(
        self,
        path: str,
        *,
        label: str,
        params: dict[str, str | int] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        """Perform the only permitted verb, GET, and preserve exact response text."""

        response = self._session.request("GET", path, params=params, headers=headers)
        raw, payload = self._decode(response, label)
        return raw, payload

    @staticmethod
    def _decode(response: HttpResponse, label: str) -> tuple[bytes, dict[str, Any]]:
        if response.error or response.status == 0:
            raise SessionUnavailable(
                f"{label}时浏览器请求失败: {response.error or 'network error'}"
            )
        if response.status in {401, 403}:
            raise LoginExpired(f"{label}失败（HTTP {response.status}）；请重新登录后再试")
        if response.status != 200:
            raise GatewayError(f"{label}失败（HTTP {response.status}）")
        try:
            value: object = json.loads(response.text)
        except json.JSONDecodeError as exc:
            raise GatewayError(f"{label}失败：响应不是有效 JSON") from exc
        if not isinstance(value, dict):
            raise GatewayError(f"{label}失败：响应顶层不是对象")
        return response.text.encode("utf-8"), value

    @staticmethod
    def _check_success(payload: dict[str, Any], label: str) -> None:
        if payload.get("success") is not True:
            message = payload.get("msg") or "unknown error"
            raise GatewayError(f"{label}失败: {message}")

    @staticmethod
    def _check_errcode(payload: dict[str, Any], label: str) -> None:
        code = payload.get("errcode")
        if code not in (None, 0):
            raise GatewayError(f"{label}失败: errcode={code}")

    @staticmethod
    def _numeric(value: str, label: str) -> str:
        if not value.isdecimal():
            raise GatewayError(f"{label}不是有效数字标识")
        return value

    def list_courses(self) -> list[CourseSummary]:
        _raw, payload = self._get_json(
            "/v2/api/web/courses/list",
            params={"identity": 2},
            label="读取课程列表",
        )
        self._check_errcode(payload, "读取课程列表")
        return parse_course_list(payload)

    def get_course(self, classroom_id: str) -> CourseSummary:
        cid = self._numeric(classroom_id, "课堂 ID")
        _raw, payload = self._get_json(
            f"/v2/api/web/classrooms/{cid}",
            params={"role": 5},
            label="读取课程详情",
        )
        self._check_errcode(payload, "读取课程详情")
        return parse_course_detail(payload)

    def fetch_chapter_tree(self, course: CourseSummary) -> ChapterFetch:
        cid = self._numeric(course.classroom_id, "课堂 ID")
        detail_raw, detail = self._get_json(
            f"/v2/api/web/classrooms/{cid}",
            params={"role": 5},
            label="读取课程签名",
        )
        self._check_errcode(detail, "读取课程签名")
        data = detail.get("data")
        sign = data.get("course_sign") if isinstance(data, dict) else None
        university_id = course.university_id
        if not isinstance(sign, str) or not sign:
            raise GatewayError("课程详情缺少动态 course_sign，已拒绝猜测章节参数")
        if not university_id:
            raise GatewayError("课程详情缺少 university_id")
        _raw, payload = self._get_json(
            "/mooc-api/v1/lms/learn/course/chapter",
            params={
                "cid": cid,
                "sign": sign,
                "term": "latest",
                "uv_id": university_id,
                "classroom_id": cid,
            },
            label="读取课程章节",
        )
        self._check_success(payload, "读取课程章节")
        chapters, nodes = parse_chapter_payload(payload)
        # The detail fetch above is intentionally re-read every sync; its raw
        # bytes never need to be persisted because they carry the live sign.
        del detail_raw
        return ChapterFetch(raw=_raw, chapters=chapters, nodes=nodes)

    def fetch_leaf(
        self,
        course: CourseSummary,
        node_id: str,
        *,
        title: str,
        leaf_type: int,
    ) -> LeafFetch:
        cid = self._numeric(course.classroom_id, "课堂 ID")
        leaf_id = self._numeric(node_id, "叶子 ID")
        raw, payload = self._get_json(
            f"/mooc-api/v1/lms/learn/leaf_info/{cid}/{leaf_id}/",
            params={"classroom_id": cid},
            label="读取叶子资料",
        )
        self._check_success(payload, "读取叶子资料")
        leaf = parse_leaf_library_payload(
            payload,
            node_id=leaf_id,
            title=title,
            leaf_type=leaf_type,
        )
        return LeafFetch(raw=raw, leaf=leaf)

    def fetch_cards_cover(self, course: CourseSummary, cards_id: str) -> bytes:
        cid = self._numeric(course.classroom_id, "课堂 ID")
        cards = self._numeric(cards_id, "课件 ID")
        raw, payload = self._get_json(
            "/v2/api/web/cards/cover",
            params={"cards_id": cards, "classroom_id": cid},
            label="读取在线课件封面元数据",
        )
        self._check_errcode(payload, "读取在线课件封面元数据")
        return raw

    def fetch_cards(self, course: CourseSummary, cards_id: str) -> CardsFetch:
        cid = self._numeric(course.classroom_id, "课堂 ID")
        cards = self._numeric(cards_id, "课件 ID")
        raw, payload = self._get_json(
            f"/v2/api/web/cards/detlist/{cards}",
            params={"classroom_id": cid},
            label="读取在线课件",
        )
        self._check_errcode(payload, "读取在线课件")
        parsed = parse_cards_payload(payload)
        parsed = parsed.model_copy(update={"cards_id": cards})
        return CardsFetch(raw=raw, cards=parsed)

    def fetch_exercise(
        self,
        course: CourseSummary,
        exercise_id: str,
        sku_id: str,
    ) -> ExerciseFetch:
        cid = self._numeric(course.classroom_id, "课堂 ID")
        exercise = self._numeric(exercise_id, "练习 ID")
        sku = self._numeric(sku_id, "SKU ID")
        headers = {"classroom-id": cid}
        if course.university_id:
            headers["university-id"] = course.university_id
        raw, payload = self._get_json(
            f"/mooc-api/v1/lms/exercise/get_exercise_list/{exercise}/{sku}/",
            label="读取传统练习",
            headers=headers,
        )
        self._check_success(payload, "读取传统练习")
        return ExerciseFetch(raw=raw)


class LazyLibraryGateway:
    """Create the browser-backed gateway only when a network method is used.

    This keeps library list/extract/search/export entirely offline and ensures
    they never launch Chrome. A first real metadata call still goes through
    the shared, verified browser session.
    """

    def __init__(self, provider: Callable[[], LibraryGateway]) -> None:
        self._provider = provider
        self._inner: LibraryGateway | None = None

    def _gateway(self) -> LibraryGateway:
        if self._inner is None:
            self._inner = self._provider()
        return self._inner

    def assert_ready(self) -> None:
        self._gateway().assert_ready()

    def list_courses(self) -> list[CourseSummary]:
        return self._gateway().list_courses()

    def get_course(self, classroom_id: str) -> CourseSummary:
        return self._gateway().get_course(classroom_id)

    def fetch_chapter_tree(self, course: CourseSummary) -> ChapterFetch:
        return self._gateway().fetch_chapter_tree(course)

    def fetch_leaf(
        self,
        course: CourseSummary,
        node_id: str,
        *,
        title: str,
        leaf_type: int,
    ) -> LeafFetch:
        return self._gateway().fetch_leaf(
            course,
            node_id,
            title=title,
            leaf_type=leaf_type,
        )

    def fetch_cards_cover(self, course: CourseSummary, cards_id: str) -> bytes:
        return self._gateway().fetch_cards_cover(course, cards_id)

    def fetch_cards(self, course: CourseSummary, cards_id: str) -> CardsFetch:
        return self._gateway().fetch_cards(course, cards_id)

    def fetch_exercise(
        self,
        course: CourseSummary,
        exercise_id: str,
        sku_id: str,
    ) -> ExerciseFetch:
        return self._gateway().fetch_exercise(course, exercise_id, sku_id)
