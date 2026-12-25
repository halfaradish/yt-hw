from __future__ import annotations

import json
from collections import deque
from typing import cast

import pytest
from tests.fakes import COURSE_A
from tests.library_samples import load_library_fixture

from yt_hw.adapters.yuketang.browser_session import BrowserSession, HttpResponse
from yt_hw.adapters.yuketang.library_gateway import (
    LazyLibraryGateway,
    YuketangLibraryGateway,
)
from yt_hw.domain.errors import (
    GatewayError,
    LoginExpired,
    SessionUnavailable,
)


def _json_response(payload: dict[str, object], status: int = 200) -> HttpResponse:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return HttpResponse(status=status, text=text, url="https://www.yuketang.cn/synthetic")


class FakeBrowserSession:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = deque(responses)
        self.ready_checks = 0
        self.calls: list[tuple[str, str, dict[str, object] | None]] = []
        self.headers_seen: list[dict[str, str] | None] = []

    def assert_ready(self) -> None:
        self.ready_checks += 1

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, object] | None = None,
        json_body: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        assert method == "GET"
        assert json_body is None
        self.headers_seen.append(headers)
        self.calls.append((method, path, params))
        return self.responses.popleft()


def _gateway(
    responses: list[HttpResponse],
) -> tuple[YuketangLibraryGateway, FakeBrowserSession]:
    session = FakeBrowserSession(responses)
    return YuketangLibraryGateway(cast(BrowserSession, session)), session


def test_gateway_asserts_readiness_and_has_no_submission_surface() -> None:
    gateway, session = _gateway([])
    gateway.assert_ready()
    assert session.ready_checks == 1
    assert not hasattr(gateway, "submit")
    assert not hasattr(gateway, "submit_answers")


def test_lazy_gateway_defers_provider_and_reuses_it_for_network_methods() -> None:
    inner, session = _gateway(
        [
            _json_response(
                {
                    "errcode": 0,
                    "data": [
                        {
                            "classroom_id": 900001,
                            "name": "测试课程-01班",
                            "course": {"name": "测试课程", "university_id": 100},
                        }
                    ],
                }
            ),
            _json_response({"errcode": 0, "data": {"id": 900001, "name": "测试课程"}}),
        ]
    )
    provided: list[int] = []

    def provider() -> YuketangLibraryGateway:
        provided.append(1)
        return inner

    lazy = LazyLibraryGateway(provider)
    assert provided == []
    assert lazy.list_courses()[0].classroom_id == "900001"
    assert provided == [1]
    assert lazy.get_course("900001").classroom_id == "900001"
    assert provided == [1]
    assert len(session.calls) == 2


def test_gateway_lists_and_reads_courses_with_get_only() -> None:
    course_list = {
        "errcode": 0,
        "data": [
            {
                "classroom_id": 900001,
                "name": "测试课程-01班",
                "course": {"name": "测试课程", "university_id": 100},
                "teacher": {"name": "测试教师"},
            }
        ],
    }
    detail = {
        "errcode": 0,
        "data": {
            "id": 900001,
            "name": "测试课程-01班",
            "course_name": "测试课程",
            "uv_id": 100,
            "free_sku_id": 200002,
            "teacher_name": "测试教师",
        },
    }
    gateway, session = _gateway([_json_response(course_list), _json_response(detail)])
    courses = gateway.list_courses()
    assert [(course.classroom_id, course.course_name) for course in courses] == [
        ("900001", "测试课程")
    ]
    assert gateway.get_course("900001") == COURSE_A
    assert session.calls == [
        ("GET", "/v2/api/web/courses/list", {"identity": 2}),
        ("GET", "/v2/api/web/classrooms/900001", {"role": 5}),
    ]
    with pytest.raises(GatewayError, match="有效数字标识"):
        gateway.get_course("../other")
    assert len(session.calls) == 2


def test_chapter_fetch_derives_fresh_sign_and_never_persists_it() -> None:
    chapter_payload = load_library_fixture("chapter_tree_attachment.json")
    detail = {
        "errcode": 0,
        "data": {
            "id": 900001,
            "name": "测试课程-01班",
            "course_name": "测试课程",
            "uv_id": 100,
            "course_sign": "ephemeral-sign-value",
        },
    }
    gateway, session = _gateway([_json_response(detail), _json_response(chapter_payload)])
    fetched = gateway.fetch_chapter_tree(COURSE_A)

    assert len(fetched.chapters) == 2
    assert len(fetched.nodes) == 8
    assert fetched.raw == json.dumps(
        chapter_payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert b"ephemeral-sign-value" not in fetched.raw
    assert "ephemeral-sign-value" not in fetched.nodes[0].model_dump_json()
    assert session.calls[0] == (
        "GET",
        "/v2/api/web/classrooms/900001",
        {"role": 5},
    )
    assert session.calls[1] == (
        "GET",
        "/mooc-api/v1/lms/learn/course/chapter",
        {
            "cid": "900001",
            "sign": "ephemeral-sign-value",
            "term": "latest",
            "uv_id": "100",
            "classroom_id": "900001",
        },
    )


def test_chapter_fetch_refuses_missing_sign_or_failed_envelope() -> None:
    missing_sign = {"errcode": 0, "data": {"id": 900001, "uv_id": 100}}
    gateway, session = _gateway([_json_response(missing_sign)])
    with pytest.raises(GatewayError, match="course_sign"):
        gateway.fetch_chapter_tree(COURSE_A)
    assert len(session.calls) == 1

    detail = {"errcode": 0, "data": {"id": 900001, "course_sign": "synthetic"}}
    failed = {"success": False, "msg": "synthetic chapter failure"}
    gateway, session = _gateway([_json_response(detail), _json_response(failed)])
    with pytest.raises(GatewayError, match="synthetic chapter failure"):
        gateway.fetch_chapter_tree(COURSE_A)
    assert len(session.calls) == 2


def test_gateway_leaf_cover_and_detlist_are_exact_get_responses() -> None:
    samples = load_library_fixture("leaf_info_samples.json")
    detlist = load_library_fixture("student_cards_sample.json")["detlist"]
    attachment_payload = cast("dict[str, object]", samples["attachments"])
    cover_payload = {"errcode": 0, "data": {"count": 2, "title": "合成课件标题"}}
    gateway, session = _gateway(
        [
            _json_response(attachment_payload),
            _json_response(cover_payload),
            _json_response(cast("dict[str, object]", detlist)),
        ]
    )

    leaf_fetch = gateway.fetch_leaf(COURSE_A, "93000001", title="回退标题", leaf_type=3)
    assert leaf_fetch.raw == json.dumps(
        attachment_payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert len(leaf_fetch.leaf.attachments) == 2
    assert leaf_fetch.leaf.attachments[0].url.startswith("https://attachments.example.invalid/")
    assert "attachments.example.invalid" not in leaf_fetch.leaf.model_dump_json()

    cover_raw = gateway.fetch_cards_cover(COURSE_A, "96000001")
    assert json.loads(cover_raw)["data"]["count"] == 2
    cards_fetch = gateway.fetch_cards(COURSE_A, "96000001")
    assert cards_fetch.cards.title == "合成在线课件"
    assert cards_fetch.cards.page_count == 2
    assert len(cards_fetch.cards.pages[0].images) == 1
    assert "REDACTED" not in cards_fetch.cards.model_dump_json()

    assert session.calls == [
        (
            "GET",
            "/mooc-api/v1/lms/learn/leaf_info/900001/93000001/",
            {"classroom_id": "900001"},
        ),
        (
            "GET",
            "/v2/api/web/cards/cover",
            {"cards_id": "96000001", "classroom_id": "900001"},
        ),
        (
            "GET",
            "/v2/api/web/cards/detlist/96000001",
            {"classroom_id": "900001"},
        ),
    ]

    with pytest.raises(GatewayError, match="数字标识"):
        gateway.fetch_leaf(COURSE_A, "../93000001", title="x", leaf_type=3)
    with pytest.raises(GatewayError, match="数字标识"):
        gateway.fetch_cards(COURSE_A, "not-a-number")


@pytest.mark.parametrize(
    ("response", "error_type", "message"),
    [
        (HttpResponse(401, "{}", "https://www.yuketang.cn"), LoginExpired, "登录"),
        (HttpResponse(403, "{}", "https://www.yuketang.cn"), LoginExpired, "登录"),
        (HttpResponse(503, "{}", "https://www.yuketang.cn"), GatewayError, "HTTP 503"),
        (HttpResponse(200, "not-json", "https://www.yuketang.cn"), GatewayError, "JSON"),
        (
            HttpResponse(0, "", "https://www.yuketang.cn", "network down"),
            SessionUnavailable,
            "network down",
        ),
    ],
)
def test_gateway_maps_transport_auth_and_payload_errors(
    response: HttpResponse,
    error_type: type[Exception],
    message: str,
) -> None:
    gateway, _session = _gateway([response])
    with pytest.raises(error_type, match=message):
        gateway.list_courses()


def test_gateway_rejects_failed_cards_envelopes() -> None:
    gateway, session = _gateway(
        [
            _json_response({"errcode": 1001, "data": {}}),
            _json_response({"errcode": 0, "data": {"Title": "缺少页面"}}),
        ]
    )
    with pytest.raises(GatewayError, match="errcode=1001"):
        gateway.fetch_cards_cover(COURSE_A, "96000001")
    with pytest.raises(GatewayError, match="Slides"):
        gateway.fetch_cards(COURSE_A, "96000001")
    assert len(session.calls) == 2


def test_gateway_fetches_exercise_raw_with_get_headers_and_never_submit() -> None:
    payload = {"success": True, "msg": "", "data": {"problems": []}}
    raw_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    gateway, session = _gateway(
        [
            HttpResponse(200, raw_text, "https://www.yuketang.cn/synthetic"),
            _json_response({"success": False, "msg": "合成失败"}),
        ]
    )
    fetched = gateway.fetch_exercise(COURSE_A, "95000001", "200002")
    assert fetched.raw == raw_text.encode("utf-8")
    assert session.calls == [
        (
            "GET",
            "/mooc-api/v1/lms/exercise/get_exercise_list/95000001/200002/",
            None,
        )
    ]
    assert session.headers_seen == [
        {
            "classroom-id": COURSE_A.classroom_id,
            "university-id": COURSE_A.university_id,
        }
    ]
    with pytest.raises(GatewayError, match="合成失败"):
        gateway.fetch_exercise(COURSE_A, "95000001", "200002")
    with pytest.raises(GatewayError, match="数字标识"):
        gateway.fetch_exercise(COURSE_A, "../95000001", "200002")
    with pytest.raises(GatewayError, match="数字标识"):
        gateway.fetch_exercise(COURSE_A, "95000001", "sku?token=x")
    assert len(session.calls) == 2
    assert not hasattr(gateway, "submit")


def test_lazy_gateway_delegates_fetch_exercise_without_eager_launch() -> None:
    payload = {"success": True, "msg": "", "data": {"problems": []}}
    inner, _session = _gateway([_json_response(payload)])
    providers: list[int] = []

    def provider() -> YuketangLibraryGateway:
        providers.append(1)
        return inner

    lazy = LazyLibraryGateway(provider)
    assert providers == []
    fetched = lazy.fetch_exercise(COURSE_A, "95000001", "200002")
    assert json.loads(fetched.raw) == payload
    assert providers == [1]
