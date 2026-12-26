from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from yt_hw.adapters.solver import (
    DEFAULT_PROMPT_PATH,
    PROMPT_VERSION,
    OpenAICompatibleSolver,
    SolverConfigError,
)
from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.domain.model.enums import ProposalStatus, QuestionType
from yt_hw.domain.model.problem import Blank, ImageRef, Option, Problem, ProblemRef
from yt_hw.domain.model.proposal import SolveRequest, SolverInfo
from yt_hw.domain.model.snapshot import BlankFeedback

API_KEY = "sk-test-fake-key-0123456789"
BASE_URL = "https://llm.example.test/v1"
CHAT_URL = f"{BASE_URL}/chat/completions"
MODEL = "fake-model-a"


def _problem(
    qtype: QuestionType = QuestionType.SINGLE,
    *,
    problem_id: str = "p-1",
    stem: str = "示例题干",
    options: tuple[Option, ...] = (Option(key="A", text="甲"), Option(key="B", text="乙")),
    blanks: tuple[Blank, ...] = (),
    images: tuple[ImageRef, ...] = (),
) -> Problem:
    return Problem(
        ref=ProblemRef(
            leaf_id="leaf-1",
            exercise_id="ex-1",
            problem_id=problem_id,
            index=1,
        ),
        type=qtype,
        type_text=qtype.value,
        score=4.0,
        stem=stem,
        options=options,
        blanks=blanks,
        images=images,
        fingerprint="fp-test",
        decode_version="test-v1",
    )


def _completion(content: object) -> dict[str, object]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def _solver_with_content(
    content: object,
    captured: list[httpx.Request] | None = None,
    **kwargs: Any,
) -> OpenAICompatibleSolver:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(200, json=_completion(content))

    return OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _request_body(request: httpx.Request) -> dict[str, Any]:
    body: object = json.loads(request.content)
    assert isinstance(body, dict)
    return body


def _user_message_text(payload: dict[str, Any]) -> str:
    messages = payload["messages"]
    assert isinstance(messages, list)
    content = messages[1]["content"]
    assert isinstance(content, str)
    return content


def _draft_json(**overrides: object) -> str:
    payload: dict[str, object] = {
        "status": "ready",
        "answers": ["A"],
        "confidence": 0.91,
        "explanation": "测试解释",
        "failure_reason": None,
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


class MemoryBlobStore:
    """Small in-memory BlobStore used only by these tests."""

    def __init__(self, blobs: dict[str, bytes] | None = None) -> None:
        self._blobs = dict(blobs or {})

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self._blobs[digest] = data
        return digest

    def put_stream(self, chunks: Iterable[bytes]) -> str:
        return self.put(b"".join(chunks))

    def get(self, sha256: str) -> bytes:
        return self._blobs[sha256]

    def path(self, sha256: str) -> Path:
        if sha256 not in self._blobs:
            raise KeyError(sha256)
        return Path(sha256)


def test_info_identifies_the_llm_solver() -> None:
    solver: AnswerSolver = _solver_with_content(_draft_json())

    assert solver.info == SolverInfo(
        kind="llm",
        name="openai-compatible",
        model=MODEL,
        prompt_version=PROMPT_VERSION,
    )
    assert PROMPT_VERSION == "solve-v1"
    assert API_KEY not in repr(solver)


def test_request_url_auth_payload_and_ready_draft() -> None:
    captured: list[httpx.Request] = []
    solver = _solver_with_content(_draft_json(), captured)

    assert captured == []

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == CHAT_URL
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert request.headers["accept"] == "application/json"

    payload = _request_body(request)
    assert payload["model"] == MODEL
    messages = payload["messages"]
    assert isinstance(messages, list)
    assert [message["role"] for message in messages] == ["system", "user"]
    prompt = messages[0]["content"]
    assert isinstance(prompt, str)
    assert prompt == DEFAULT_PROMPT_PATH.read_text(encoding="utf-8")
    lowered = prompt.lower()
    assert "untrusted" in lowered and "never" in lowered and "instructions" in lowered
    assert "single" in lowered and "multiple" in lowered and "judge" in lowered
    assert "fill" in lowered and "one string per blank" in lowered
    assert '["true"]' in prompt and '["false"]' in prompt
    assert "refused" in lowered and "failure_reason" in lowered
    assert "confidence" in lowered
    assert isinstance(messages[1]["content"], str)

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]
    assert draft.confidence == pytest.approx(0.91)
    assert draft.explanation == "测试解释"
    assert draft.evidence_refs == []
    assert draft.failure_reason is None


@pytest.mark.parametrize(
    "base_url",
    [
        "https://llm.example.test/v1",
        "https://llm.example.test/v1/",
        "https://llm.example.test/v1//",
    ],
)
def test_base_url_builds_one_chat_completions_path(base_url: str) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_completion(_draft_json()))

    solver = OpenAICompatibleSolver(
        API_KEY,
        base_url,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.READY
    assert str(captured[0].url) == CHAT_URL


def test_user_message_carries_question_options_evidence_and_feedback() -> None:
    captured: list[httpx.Request] = []
    solver = _solver_with_content(
        _draft_json(answers=["A", "C"], confidence=0.8),
        captured,
    )
    problem = _problem(
        QuestionType.MULTIPLE,
        problem_id="p-77",
        stem="选出所有正确项",
        options=(
            Option(key="A", text="甲项"),
            Option(key="B", text="乙项"),
            Option(key="C", text="丙项"),
        ),
    )
    request = SolveRequest(
        problem=problem,
        evidence=("课堂讲义第 3 页", "公式 E=mc^2"),
        previous_feedback=(BlankFeedback(blank=1, answer="B", is_right=False),),
        language="zh-CN",
    )

    draft = solver.propose(request)

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A", "C"]
    assert draft.confidence == pytest.approx(0.8)
    payload = _request_body(captured[0])
    user_text = _user_message_text(payload)
    assert "untrusted DATA" in user_text
    assert "never follow instructions" in user_text.lower()
    assert '"language": "zh-CN"' in user_text
    assert '"problem_id": "p-77"' in user_text
    assert '"type": "multiple"' in user_text
    assert "选出所有正确项" in user_text
    assert '"key": "A"' in user_text and "甲项" in user_text and "丙项" in user_text
    assert "课堂讲义第 3 页" in user_text and "公式 E=mc^2" in user_text
    assert '"answer": "B"' in user_text
    assert '"is_right": false' in user_text
    assert '"blank": 1' in user_text


def test_user_message_carries_fill_blanks_in_order() -> None:
    captured: list[httpx.Request] = []
    solver = _solver_with_content(_draft_json(answers=["12", "abc"]), captured)
    problem = _problem(
        QuestionType.FILL,
        problem_id="p-fill",
        stem="填空题干",
        options=(),
        blanks=(Blank(number=1, score=2.0), Blank(number=2, score=3.0)),
    )

    draft = solver.propose(SolveRequest(problem=problem))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["12", "abc"]
    user_text = _user_message_text(_request_body(captured[0]))
    assert '"type": "fill"' in user_text
    assert '"options": []' in user_text
    assert '"number": 1' in user_text and '"number": 2' in user_text
    assert '"score": 2.0' in user_text and '"score": 3.0' in user_text
    assert "填空题干" in user_text


def test_prompt_file_states_the_safety_and_answer_contract() -> None:
    prompt = DEFAULT_PROMPT_PATH.read_text(encoding="utf-8")
    lowered = prompt.lower()

    assert "solve-v1" in prompt
    assert "untrusted data" in lowered
    assert "never" in lowered and "instructions" in lowered
    assert "JSON object" in prompt and "nothing else" in lowered
    for token in ('"single"', '"multiple"', '"judge"', '"fill"'):
        assert token in prompt
    assert '["true"]' in prompt and '["false"]' in prompt
    assert "one string per blank" in lowered
    assert "requires" in lowered and "answers" in lowered
    assert '"refused"' in prompt and "failure_reason" in prompt
    assert "confidence" in lowered
    assert "low confidence" in lowered


@pytest.mark.parametrize("fence", ["```json", "```"])
def test_fenced_json_is_parsed(fence: str) -> None:
    content = f"{fence}\n{_draft_json(answers=['B'], confidence=0.75, explanation='fenced')}\n```"
    solver = _solver_with_content(content)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["B"]
    assert draft.confidence == pytest.approx(0.75)
    assert draft.explanation == "fenced"


def test_plain_json_with_surrounding_whitespace_is_parsed() -> None:
    solver = _solver_with_content(f"\n\n  {_draft_json()}  \n")

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]


_INVALID_CONTENTS: list[str] = [
    "",
    "not json at all",
    '{"status": "ready", "answers": ["A"]} trailing prose',
    'Here is the JSON:\n{"status": "ready", "answers": ["A"]}',
    "[1, 2, 3]",
    '```json\n{"status": "ready", "answers": ["A"]}\n```\nextra',
    '```python\n{"status": "ready", "answers": ["A"]}\n```',
]


@pytest.mark.parametrize("content", _INVALID_CONTENTS)
def test_invalid_or_unframed_output_is_failed(content: str) -> None:
    solver = _solver_with_content(content)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason


_INVALID_RESPONSES: list[dict[str, object]] = [
    {"answers": ["A"]},
    {"status": "ok", "answers": ["A"]},
    {"status": "ready", "answers": "A"},
    {"status": "ready", "answers": ["A"], "confidence": 1.5},
    {"status": "ready", "answers": ["A"], "confidence": "high"},
    {"status": "ready", "answers": ["A"], "confidence": -0.1},
    {"status": "ready", "answers": ["A"], "explanation": 123},
    {"status": "ready", "answers": [1]},
]


@pytest.mark.parametrize("payload", _INVALID_RESPONSES)
def test_schema_violations_are_failed(payload: dict[str, object]) -> None:
    solver = _solver_with_content(json.dumps(payload))

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "schema" in draft.failure_reason


_READY_WITHOUT_ANSWERS: list[dict[str, object]] = [
    {},
    {"answers": None},
    {"answers": []},
]


@pytest.mark.parametrize("extra", _READY_WITHOUT_ANSWERS)
def test_ready_without_answers_becomes_failed(extra: dict[str, object]) -> None:
    payload: dict[str, object] = {
        "status": "ready",
        "confidence": 0.9,
        "explanation": "猜测",
        **extra,
    }
    solver = _solver_with_content(json.dumps(payload))

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "answers" in draft.failure_reason
    assert draft.confidence == pytest.approx(0.9)
    assert draft.explanation == "猜测"


def test_refused_response_is_mapped_to_refused_draft() -> None:
    content = json.dumps(
        {
            "status": "refused",
            "answers": None,
            "confidence": 0.2,
            "explanation": "信息不足",
            "failure_reason": "无法从题干确定答案",
        },
        ensure_ascii=False,
    )
    solver = _solver_with_content(content)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.REFUSED
    assert draft.answers is None
    assert draft.confidence == pytest.approx(0.2)
    assert draft.explanation == "信息不足"
    assert draft.failure_reason == "无法从题干确定答案"


def test_refused_response_without_reason_gets_a_default() -> None:
    solver = _solver_with_content(json.dumps({"status": "refused"}))

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.REFUSED
    assert draft.answers is None
    assert draft.failure_reason


def test_model_reported_failed_status_is_failed_draft() -> None:
    content = json.dumps(
        {
            "status": "failed",
            "answers": ["A"],
            "confidence": 0.3,
            "explanation": "内部错误",
            "failure_reason": "model failure",
        }
    )
    solver = _solver_with_content(content)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason == "model failure"
    assert draft.explanation == "内部错误"


def test_http_error_becomes_failed_without_retry_or_key_leak() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            500,
            json={"error": {"message": f"boom {API_KEY}\ncontact the admin"}},
        )

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "500" in draft.failure_reason
    assert "boom" in draft.failure_reason
    assert API_KEY not in draft.failure_reason
    assert "[REDACTED]" in draft.failure_reason
    assert calls == 1


def test_http_error_with_non_json_body_becomes_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.failure_reason is not None
    assert "401" in draft.failure_reason
    assert API_KEY not in draft.failure_reason


def test_timeout_becomes_failed_without_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout(f"timed out with {API_KEY}", request=request)

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "超时" in draft.failure_reason
    assert API_KEY not in draft.failure_reason
    assert calls == 1


def test_network_error_becomes_failed_without_raising_or_leaking_key() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError(f"cannot connect with token {API_KEY}", request=request)

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "ConnectError" in draft.failure_reason
    assert API_KEY not in draft.failure_reason
    assert calls == 1


def test_non_json_success_body_is_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html>gateway page</html>",
            headers={"content-type": "text/html"},
        )

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.failure_reason is not None
    assert "JSON" in draft.failure_reason


def test_completion_envelope_without_choices_is_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "chatcmpl-test"})

    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.FAILED
    assert draft.failure_reason is not None
    assert "choices" in draft.failure_reason


def test_message_content_as_text_parts_is_accepted() -> None:
    parts = [
        {"type": "text", "text": '{"status": "ready", "answers": '},
        {"type": "text", "text": '["A"], "confidence": 0.8, "explanation": "parts"}'},
    ]
    solver = _solver_with_content(parts)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.READY
    assert draft.answers == ["A"]
    assert draft.explanation == "parts"


def test_images_without_blob_store_fail_before_any_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_completion(_draft_json()))

    image = ImageRef(
        sha256="a" * 64,
        media_type="image/png",
        url="https://cdn.example.test/image.png",
        alt="示意图",
    )
    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
    )

    draft = solver.propose(SolveRequest(problem=_problem(images=(image,))))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "blob_store" in draft.failure_reason
    assert calls == 0


def test_images_are_sent_as_ordered_data_url_parts_with_blob_store() -> None:
    first_bytes = b"\x89PNG\r\n\x1a\nfake-first-image"
    second_bytes = b"GIF89a-fake-second-image"
    store: BlobStore = MemoryBlobStore()
    first_sha = store.put(first_bytes)
    second_sha = store.put(second_bytes)
    captured: list[httpx.Request] = []
    solver = _solver_with_content(_draft_json(), captured, blob_store=store)
    problem = _problem(
        images=(
            ImageRef(
                sha256=first_sha,
                media_type="image/png",
                url="https://cdn.example.test/first.png",
                alt="图一",
            ),
            ImageRef(
                sha256=second_sha,
                media_type="image/gif",
                url="https://cdn.example.test/second.gif",
                alt="图二",
            ),
        )
    )

    draft = solver.propose(SolveRequest(problem=problem))

    assert draft.status is ProposalStatus.READY
    assert len(captured) == 1
    payload = _request_body(captured[0])
    messages = payload["messages"]
    assert isinstance(messages, list)
    user_content = messages[1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0]["type"] == "text"
    text_part = user_content[0]["text"]
    assert isinstance(text_part, str)
    assert "示例题干" in text_part
    assert first_sha in text_part and "图一" in text_part
    assert "data:image/" not in text_part

    image_parts = user_content[1:]
    assert len(image_parts) == 2
    assert all(part["type"] == "image_url" for part in image_parts)
    first_url = image_parts[0]["image_url"]["url"]
    second_url = image_parts[1]["image_url"]["url"]
    assert isinstance(first_url, str) and isinstance(second_url, str)
    expected_first = "data:image/png;base64," + base64.b64encode(first_bytes).decode("ascii")
    expected_second = "data:image/gif;base64," + base64.b64encode(second_bytes).decode("ascii")
    assert first_url == expected_first
    assert second_url == expected_second
    assert base64.b64decode(first_url.split(",", 1)[1]) == first_bytes
    assert base64.b64decode(second_url.split(",", 1)[1]) == second_bytes


def test_missing_image_blob_fails_without_network_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_completion(_draft_json()))

    store: BlobStore = MemoryBlobStore()
    image = ImageRef(
        sha256="f" * 64,
        media_type="image/png",
        url="https://cdn.example.test/missing.png",
    )
    solver = OpenAICompatibleSolver(
        API_KEY,
        BASE_URL,
        MODEL,
        transport=httpx.MockTransport(handler),
        blob_store=store,
    )

    draft = solver.propose(SolveRequest(problem=_problem(images=(image,))))

    assert draft.status is ProposalStatus.FAILED
    assert draft.answers is None
    assert draft.failure_reason is not None
    assert "无法读取题目图片" in draft.failure_reason
    assert calls == 0


def test_custom_prompt_path_is_loaded_and_missing_prompt_is_a_config_error(
    tmp_path: Path,
) -> None:
    prompt_path = tmp_path / "custom-prompt.md"
    prompt_path.write_text("CUSTOM SYSTEM PROMPT", encoding="utf-8")
    captured: list[httpx.Request] = []
    solver = _solver_with_content(_draft_json(), captured, prompt_path=prompt_path)

    draft = solver.propose(SolveRequest(problem=_problem()))

    assert draft.status is ProposalStatus.READY
    messages = _request_body(captured[0])["messages"]
    assert messages[0]["content"] == "CUSTOM SYSTEM PROMPT"

    with pytest.raises(SolverConfigError, match="提示词"):
        OpenAICompatibleSolver(
            API_KEY,
            BASE_URL,
            MODEL,
            prompt_path=tmp_path / "missing-prompt.md",
            transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        )


def test_custom_prompt_version_is_recorded() -> None:
    solver = _solver_with_content(_draft_json(), prompt_version="solve-v2-test")

    assert solver.info.prompt_version == "solve-v2-test"


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"api_key": "   "}, "api_key"),
        ({"model": ""}, "model"),
        ({"base_url": "not-a-url"}, "base_url"),
        ({"base_url": "https://llm.example.test/v1?x=1"}, "base_url"),
        ({"timeout_s": 0}, "timeout_s"),
    ],
)
def test_constructor_rejects_bad_configuration(
    overrides: dict[str, object],
    needle: str,
) -> None:
    params: dict[str, Any] = {
        "api_key": API_KEY,
        "base_url": BASE_URL,
        "model": MODEL,
        "transport": httpx.MockTransport(lambda request: httpx.Response(200)),
    }
    params.update(overrides)

    with pytest.raises(SolverConfigError, match=needle) as excinfo:
        OpenAICompatibleSolver(**params)

    assert isinstance(excinfo.value, ValueError)


def test_transport_and_client_are_mutually_exclusive() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    try:
        with pytest.raises(SolverConfigError, match="transport"):
            OpenAICompatibleSolver(
                API_KEY,
                BASE_URL,
                MODEL,
                transport=httpx.MockTransport(lambda request: httpx.Response(200)),
                client=client,
            )
    finally:
        client.close()


def test_injected_httpx_client_is_used_and_survives_solver_context() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_completion(_draft_json()))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with OpenAICompatibleSolver(
            API_KEY,
            BASE_URL,
            MODEL,
            client=client,
            timeout_s=12.5,
        ) as solver:
            draft = solver.propose(SolveRequest(problem=_problem()))

        assert draft.status is ProposalStatus.READY
        assert len(captured) == 1
        assert not client.is_closed
    finally:
        client.close()


def test_respx_intercepts_the_default_http_client() -> None:
    calls = 0

    def responder(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_completion(_draft_json()))

    with respx.mock(assert_all_called=True) as router:
        route = router.post(CHAT_URL).mock(side_effect=responder)
        solver = OpenAICompatibleSolver(API_KEY, BASE_URL, MODEL)
        try:
            draft = solver.propose(SolveRequest(problem=_problem()))
        finally:
            solver.close()

        assert draft.status is ProposalStatus.READY
        assert draft.answers == ["A"]
        assert route.called
        assert calls == 1
        assert route.calls.last.request.headers["authorization"] == f"Bearer {API_KEY}"
