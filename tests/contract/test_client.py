from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from tests.factories import make_problem
from yt_hw.adapters.font import OutlineFontDecoder
from yt_hw.adapters.http import DownloadedResource
from yt_hw.adapters.yuketang.browser_session import HttpResponse
from yt_hw.adapters.yuketang.client import YuketangClient
from yt_hw.adapters.yuketang.normalize import parse_course_detail, parse_todo
from yt_hw.adapters.yuketang.upload import OssUploader
from yt_hw.domain.errors import RateLimited, SubmissionNotSent, SubmissionUncertain
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.subjective import SubjectiveAttachment

FIXTURE_FONT = Path(__file__).parents[1] / "fixtures" / "fonts" / "obfuscated_sample.ttf"
T0 = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
COURSE_JSON = {
    "errcode": 0,
    "data": {
        "id": 900001,
        "name": "测试课程-0001",
        "course_name": "测试课程",
        "uv_id": 100,
        "free_sku_id": 200002,
        "teacher_name": "测试教师",
        "user_role": 5,
    },
}
COURSE = parse_course_detail(COURSE_JSON)
LEAF_JSON = {
    "success": True,
    "data": {
        "name": "测试作业一",
        "sku_id": 200002,
        "score_deadline": 1798761600000,
        "is_locked": False,
        "content_info": {"leaf_type_id": 500005},
    },
}
TODO = parse_todo(
    {
        "success": True,
        "data": {
            "result": [
                {
                    "leaf_id": 40001,
                    "name": "测试作业一",
                    "type": 6,
                    "score_deadline_ts": 1798761600000,
                }
            ]
        },
    }
)[0]
POST_PATH = "/mooc-api/v1/lms/exercise/problem_apply/"
LEAF_PATH = "/mooc-api/v1/lms/learn/leaf_info/900001/40001/"
EXERCISE_PATH = "/mooc-api/v1/lms/exercise/get_exercise_list/500005/200002/"


class FakeSession:
    base_url = "https://www.yuketang.cn"

    def __init__(self, routes: dict[tuple[str, str], HttpResponse]) -> None:
        self.routes = routes
        self.requests: list[dict[str, Any]] = []
        self.csrf: str | None = "fake-csrf"
        self.ready_calls = 0
        self.authenticated = True

    def assert_ready(self) -> None:
        self.ready_calls += 1

    def check_authenticated(self) -> bool:
        return self.authenticated

    def csrf_token(self) -> str | None:
        return self.csrf

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        json_body: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        self.requests.append(
            {
                "method": method,
                "path": path,
                "params": params,
                "json_body": json_body,
                "headers": headers or {},
            }
        )
        try:
            return self.routes[(method, path)]
        except KeyError as exc:
            raise AssertionError(f"unexpected request {method} {path}") from exc


class DictBlobs:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self.data[digest] = data
        return digest

    def put_stream(self, chunks: Iterable[bytes]) -> str:
        return self.put(b"".join(chunks))

    def get(self, sha256: str) -> bytes:
        return self.data[sha256]

    def path(self, sha256: str) -> Path:
        raise AssertionError("not used in contract test")


class FakeDownloader:
    def __init__(self, resources: dict[str, DownloadedResource]) -> None:
        self.resources = resources
        self.calls: list[str] = []

    def get(self, url: str) -> DownloadedResource:
        self.calls.append(url)
        return self.resources[url]


class FixedClock:
    def now(self) -> datetime:
        return T0


def _json_response(payload: object) -> HttpResponse:
    return HttpResponse(
        status=200,
        text=json.dumps(payload, ensure_ascii=False),
        url="https://www.yuketang.cn/fake",
    )


def _exercise(*, attempts: dict[str, object] | None = None) -> dict[str, Any]:
    user = attempts or {"count": 3, "my_count": 0}
    return {
        "success": True,
        "data": {
            "name": "测试作业一",
            "font": "https://fonts.example.invalid/exam.ttf",
            "problems": [
                {
                    "index": 1,
                    "problem_id": 700001,
                    "score": 2,
                    "content": {
                        "Type": "Judgement",
                        "TypeText": "判断题",
                        "ProblemType": 6,
                        "Body": (
                            '<div><p><span class="xuetangx-com-encrypted-font">'
                            "甲乙</span>!</p></div>"
                        ),
                        "Options": [
                            {"key": "true", "value": ""},
                            {"key": "false", "value": ""},
                        ],
                    },
                    "user": user,
                }
            ],
        },
    }


def make_client(
    routes: dict[tuple[str, str], HttpResponse],
    resources: dict[str, DownloadedResource] | None = None,
) -> tuple[YuketangClient, FakeSession, DictBlobs]:
    session = FakeSession(routes)
    blobs = DictBlobs()
    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"snap-{counter}"

    client = YuketangClient(
        session=session,  # type: ignore[arg-type]
        downloader=FakeDownloader(resources or {}),  # type: ignore[arg-type]
        blob_store=blobs,
        decoder=OutlineFontDecoder(),
        clock=FixedClock(),
        id_factory=next_id,
    )
    return client, session, blobs


def client_with_problem() -> tuple[YuketangClient, FakeSession, DictBlobs, Problem]:
    routes: dict[tuple[str, str], HttpResponse] = {
        ("GET", LEAF_PATH): _json_response(LEAF_JSON),
        ("GET", EXERCISE_PATH): _json_response(_exercise()),
        ("POST", POST_PATH): _json_response({"success": True, "data": {}}),
    }
    resources = {
        "https://fonts.example.invalid/exam.ttf": DownloadedResource(
            data=FIXTURE_FONT.read_bytes(), content_type="font/ttf"
        )
    }
    client, session, blobs = make_client(routes, resources)
    problem = client.fetch_exercise(COURSE, "40001").problems[0]
    return client, session, blobs, problem


def test_course_and_todo_endpoints_and_headers() -> None:
    routes = {
        ("GET", "/v2/api/web/courses/list"): _json_response(
            {
                "errcode": 0,
                "data": [
                    {
                        "classroom_id": 900001,
                        "name": "测试课程-0001",
                        "role": 5,
                        "course": {"name": "测试课程", "university_id": 100},
                    }
                ],
            }
        ),
        ("GET", "/v2/api/web/classrooms/900001"): _json_response(COURSE_JSON),
        (
            "GET",
            "/c27/online_courseware/course/classroom/900001/200002/todo_list/",
        ): _json_response(
            {
                "success": True,
                "data": {
                    "count": {"total": 1},
                    "result": [
                        {
                            "leaf_id": 40001,
                            "name": "测试作业一",
                            "type": 6,
                            "score_deadline_ts": 1798761600000,
                            "is_expired": False,
                            "is_score": True,
                        }
                    ],
                },
            }
        ),
    }
    client, session, _ = make_client(routes)
    client.ensure_ready()
    assert session.ready_calls == 1
    courses = client.list_courses()
    assert courses[0].classroom_id == "900001"
    course = client.get_course("900001")
    assert course.sku_id == "200002"
    assert session.requests[0]["params"] == {"identity": 2}

    todos = client.list_todo(course)
    assert len(todos) == 1
    todo_req = session.requests[-1]
    assert todo_req["headers"] == {"classroom-id": "900001", "university-id": "100"}


def test_plan_is_read_only_and_preserves_counts() -> None:
    routes = {
        ("GET", LEAF_PATH): _json_response(LEAF_JSON),
        ("GET", EXERCISE_PATH): _json_response(_exercise()),
    }
    client, session, _ = make_client(routes)
    plan = client.plan_assignment(COURSE, "40001", todo=TODO)
    assert plan.objective
    assert plan.problems[0].remaining == 3
    assert not any(req["method"] == "POST" for req in session.requests)
    leaf_req = next(req for req in session.requests if "leaf_info" in req["path"])
    assert leaf_req["params"] == {"classroom_id": "900001"}
    assert leaf_req["headers"]["classroom-id"] == "900001"


def test_fetch_exercise_decodes_font_caches_blobs_and_parses_state() -> None:
    font_bytes = FIXTURE_FONT.read_bytes()
    image_url = "https://cdn.example.invalid/q.png"
    exercise = _exercise()
    body = exercise["data"]["problems"][0]["content"]["Body"]
    exercise["data"]["problems"][0]["content"]["Body"] = f'{body}<img src="{image_url}">'
    routes = {
        ("GET", LEAF_PATH): _json_response(LEAF_JSON),
        ("GET", EXERCISE_PATH): _json_response(exercise),
    }
    resources = {
        "https://fonts.example.invalid/exam.ttf": DownloadedResource(
            data=font_bytes, content_type="font/ttf"
        ),
        image_url: DownloadedResource(data=b"fake-png-bytes", content_type="image/png"),
    }
    client, _, blobs = make_client(routes, resources)
    bundle = client.fetch_exercise(COURSE, "40001")
    assert bundle.font_hash == hashlib.sha256(font_bytes).hexdigest()
    assert bundle.decode_version == "outline-sha1-v1"
    assert bundle.leaf.exercise_id == "500005"
    assert bundle.problems[0].type is QuestionType.JUDGE
    assert bundle.problems[0].stem == "乙丙!\n[图片]"
    assert bundle.problems[0].images[0].sha256 == hashlib.sha256(b"fake-png-bytes").hexdigest()
    assert bundle.snapshots[0].id == "snap-1"
    assert bundle.snapshots[0].raw_hash in blobs.data
    raw_response_text = routes[("GET", EXERCISE_PATH)].text
    assert bundle.raw_hash == hashlib.sha256(raw_response_text.encode("utf-8")).hexdigest()


def test_fetch_states_refreshes_snapshot_without_downloading_font() -> None:
    routes = {
        ("GET", LEAF_PATH): _json_response(LEAF_JSON),
        ("GET", EXERCISE_PATH): _json_response(
            _exercise(attempts={"count": 2, "my_count": 1, "is_right": False})
        ),
    }
    client, _, _ = make_client(routes)
    state = client.fetch_states(COURSE, "40001")
    assert state.snapshots[0].remaining == 1
    assert state.snapshots[0].is_right is False
    assert state.snapshots[0].id == "snap-1"


def test_submit_builds_exact_payload_and_headers() -> None:
    client, session, blobs, problem = client_with_problem()
    receipt = client.submit(COURSE, problem, ["true"])
    assert receipt.accepted and receipt.http_status == 200
    req = session.requests[-1]
    assert req["json_body"] == {
        "classroom_id": 900001,
        "problem_id": 700001,
        "answer": ["true"],
    }
    assert req["headers"]["X-CSRFToken"] == "fake-csrf"
    assert req["headers"]["classroom-id"] == "900001"
    assert receipt.response_blob_sha is not None
    assert receipt.response_blob_sha in blobs.data


def test_submit_rate_limit_and_uncertain_errors() -> None:
    client, session, _, problem = client_with_problem()
    session.routes[("POST", POST_PATH)] = HttpResponse(
        status=429,
        text=json.dumps({"detail": "请求超过了限速。 Expected available in 7.5 seconds."}),
        url="https://www.yuketang.cn/mooc-api/v1/lms/exercise/problem_apply/",
    )
    with pytest.raises(RateLimited) as limited:
        client.submit(COURSE, problem, ["true"])
    assert limited.value.retry_after_s == 7.5
    assert limited.value.response_hash is not None

    session.routes[("POST", POST_PATH)] = HttpResponse(
        status=502,
        text="bad gateway",
        url="https://www.yuketang.cn/mooc-api/v1/lms/exercise/problem_apply/",
    )
    with pytest.raises(SubmissionUncertain) as uncertain:
        client.submit(COURSE, problem, ["true"])
    assert uncertain.value.http_status == 502
    assert uncertain.value.response_hash is not None

    session.routes[("POST", POST_PATH)] = HttpResponse(
        status=0, text="", url="", error="AbortError: signal is aborted"
    )
    with pytest.raises(SubmissionUncertain):
        client.submit(COURSE, problem, ["true"])


def test_missing_csrf_fails_before_sending() -> None:
    client, session, _, problem = client_with_problem()
    session.csrf = None
    before = len(session.requests)
    with pytest.raises(SubmissionNotSent):
        client.submit(COURSE, problem, ["true"])
    assert len(session.requests) == before


def test_shortcut_course_fixture_is_complete() -> None:
    assert isinstance(COURSE, CourseSummary)
    assert COURSE.course_name == "测试课程"


def _synthetic_upload_token() -> str:
    seed = "xuetangX2014"
    pad = 43 - len(seed)
    key_text = seed + "RainClassroom"[pad % len("RainClassroom")] * pad
    material = base64.b64decode(key_text + "=")
    payload = {
        "credentials": {
            "AccessKeyId": "AKID",
            "AccessKeySecret": "SECRET",
            "SecurityToken": "STS",
            "BucketName": "bucket-test",
            "UploadDir": "exercise_attachment/0/day/1/2/3",
            "Expiration": "2099-01-01T00:00:00Z",
        },
        "cdn_host": "https://cdn.example.invalid",
    }
    inner = base64.b64encode(json.dumps(payload).encode("utf-8"))
    padding = 16 - (len(inner) % 16)
    padded = inner + bytes([padding]) * padding
    encryptor = Cipher(
        algorithms.AES(material[:32]),
        modes.CBC(material[:16]),
    ).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext).decode("ascii")


def test_subjective_upload_uses_encrypted_sts_and_submit_builds_answer_object() -> None:
    token = _synthetic_upload_token()
    session = FakeSession(
        {
            (
                "GET",
                "/pc/upload_info/exercise_attachment/",
            ): _json_response({"success": True, "data": {"upload": token}}),
            ("POST", POST_PATH): _json_response({"success": True, "data": {}}),
        }
    )
    blobs = DictBlobs()
    attachment_bytes = b"%PDF-1.4 synthetic"
    digest = blobs.put(attachment_bytes)
    oss_requests: list[httpx.Request] = []

    def oss_handler(request: httpx.Request) -> httpx.Response:
        oss_requests.append(request)
        return httpx.Response(200)

    client = YuketangClient(
        session=session,  # type: ignore[arg-type]
        downloader=FakeDownloader({}),  # type: ignore[arg-type]
        blob_store=blobs,
        decoder=OutlineFontDecoder(),
        clock=FixedClock(),
        oss_uploader=OssUploader(transport=httpx.MockTransport(oss_handler), retries=0),
    )
    attachment = SubjectiveAttachment(
        sha256=digest,
        file_name="answer.pdf",
        media_type="application/pdf",
        size=len(attachment_bytes),
    )
    uploaded = client.upload_subjective_attachments(COURSE, "500005", "700001", (attachment,))
    assert len(uploaded) == 1
    assert uploaded[0].file_name == "answer.pdf"
    assert uploaded[0].file_type == "pdf"
    assert uploaded[0].file_size == f"{len(attachment_bytes)}B"
    assert uploaded[0].size_bytes == len(attachment_bytes)
    assert uploaded[0].file_url.startswith(
        "https://cdn.example.invalid/exercise_attachment/0/day/1/2/3/"
    )
    assert session.requests[-1]["path"] == "/pc/upload_info/exercise_attachment/"
    assert session.requests[-1]["params"] == {"exercise_id": "500005", "problem_id": "700001"}
    assert len(oss_requests) == 1
    assert oss_requests[0].content == attachment_bytes
    assert oss_requests[0].headers["x-oss-security-token"] == "STS"

    problem = make_problem(
        QuestionType.SUBJECTIVE,
        problem_id="700001",
        leaf_id="40001",
        exercise_id="500005",
    )
    receipt = client.submit_subjective(COURSE, problem, "<p>正文</p>", uploaded)
    assert receipt.accepted is True
    payload = session.requests[-1]["json_body"]
    assert payload["classroom_id"] == 900001
    assert payload["problem_id"] == 700001
    assert "content" not in payload
    assert "time" not in payload
    assert "oSubject" not in payload
    answer = payload["answer"]
    assert answer["content"] == "<p>正文</p>"
    assert answer["time"] == "0"
    assert answer["oSubject"]["isuploading"] is False
    file_item = answer["oSubject"]["attachments"]["filelist"][0]
    assert file_item == {
        "fileName": "answer.pdf",
        "fileUrl": uploaded[0].file_url,
        "fileType": "pdf",
        "fileSize": f"{len(attachment_bytes)}B",
        "_fileSize": len(attachment_bytes),
    }
    assert "X-CSRFToken" in session.requests[-1]["headers"]
