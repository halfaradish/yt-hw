from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from playwright.sync_api import Error as PlaywrightError

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.adapters.free.journal import FreeJournal, sha256_text
from yt_hw.adapters.free.ops import FreeOperations
from yt_hw.domain.errors import FreeModeError


class FakeDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.url = "https://example.invalid/page?token=secret"
        self.next_error: BaseException | None = None
        self.frame_count = 1
        self.pending_new_tabs: list[dict[str, Any]] = []
        self.frame_reset = False
        self.attention = False

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if self.next_error is not None:
            error, self.next_error = self.next_error, None
            raise error

    def current_url(self) -> str | None:
        return self.url

    def is_alive(self) -> bool:
        return True

    def snapshot(
        self,
        *,
        selector: str | None = None,
        grep: str | None = None,
        max_chars: int | None = None,
        max_elements: int | None = None,
    ) -> dict[str, Any]:
        options = {
            key: value
            for key, value in {
                "selector": selector,
                "grep": grep,
                "max_chars": max_chars,
                "max_elements": max_elements,
            }.items()
            if value is not None
        }
        self._record("snapshot", **options)
        result: dict[str, Any] = {
            "url": self.url,
            "tab_id": "t1",
            "frame_id": "f0",
            "frame_url": self.url,
            "frame_count": self.frame_count,
            "title": "Example",
            "text": "secret page text",
            "text_truncated": False,
            "elements": [{"ref": "e1", "role": "button", "name": "提交"}],
            "elements_truncated": False,
        }
        if options:
            result["filters"] = {
                "selector": selector,
                "grep": grep,
                "max_chars": max_chars,
                "max_elements": max_elements,
            }
        if self.attention:
            result["needs_human"] = True
            result["attention"] = [
                {
                    "kind": "verification",
                    "message": "检测到可能需要人工完成的安全验证或验证码",
                    "evidence": ["请完成安全验证"],
                }
            ]
            result["attention_hint"] = "请立即暂停自动操作，由用户处理。"
        return result

    def shot(self, *, full_page: bool = False) -> dict[str, Any]:
        self._record("shot", full_page=full_page)
        return {
            "path": "/tmp/x.png",
            "sha256": "a" * 64,
            "bytes": 123,
            "full_page": full_page,
            "url": self.url,
        }

    def click(
        self,
        *,
        ref: str | None = None,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        count: int = 1,
        text: str | None = None,
    ) -> dict[str, Any]:
        self._record("click", ref=ref, text=text, x=x, y=y, button=button, count=count)
        if text is not None:
            result: dict[str, Any] = {
                "clicked": True,
                "text": text,
                "target_name": text,
                "target_role": "clickable",
            }
        elif ref is not None:
            result = {"clicked": True, "ref": ref}
        else:
            result = {"clicked": True, "x": x, "y": y}
        if self.frame_reset:
            result["frame_reset"] = True
            self.frame_reset = False
        return result

    def fill(self, ref: str, text: str) -> dict[str, Any]:
        self._record("fill", ref=ref, text=text)
        return {"filled": True, "ref": ref, "text_length": len(text)}

    def type_text(self, ref: str, text: str) -> dict[str, Any]:
        self._record("type", ref=ref, text=text)
        return {"typed": True, "ref": ref, "text_length": len(text)}

    def press(self, key: str, *, ref: str | None = None) -> dict[str, Any]:
        self._record("press", key=key, ref=ref)
        return {"pressed": True, "key": key, "ref": ref}

    def scroll(self, *, direction: str, amount: int, ref: str | None = None) -> dict[str, Any]:
        self._record("scroll", direction=direction, amount=amount, ref=ref)
        return {"scrolled": True, "direction": direction, "amount": amount, "ref": ref}

    def wait(
        self,
        *,
        text: str | None = None,
        selector: str | None = None,
        url: str | None = None,
        ms: int | None = None,
        ready: bool | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        self._record(
            "wait",
            text=text,
            selector=selector,
            url=url,
            ms=ms,
            ready=ready,
            timeout_ms=timeout_ms,
        )
        if ready is True:
            return {
                "waited": True,
                "condition": "ready",
                "matched": True,
                "ready": True,
                "ready_state": "complete",
            }
        return {"waited": True, "condition": "text", "text_length": len(text or "")}

    def goto(self, url: str) -> dict[str, Any]:
        self._record("goto", url=url)
        self.url = url
        return {"navigated": True, "url": url, "title": "New"}

    def evaluate(self, script: str) -> dict[str, Any]:
        self._record("eval", script=script)
        return {"result": {"deep": "x" * 5000}}

    def tabs(self) -> dict[str, Any]:
        self._record("tabs")
        return {
            "tabs": [
                {
                    "tab_id": "t1",
                    "title": "Example",
                    "url": self.url,
                    "active": True,
                }
            ],
            "active_tab_id": "t1",
        }

    def switch_tab(self, tab_id: str) -> dict[str, Any]:
        self._record("tab", tab_id=tab_id)
        return {"switched": True, "tab_id": tab_id, "url": self.url, "title": "Example"}

    def frames(self) -> dict[str, Any]:
        self._record("frames")
        return {
            "frames": [
                {
                    "frame_id": "f0",
                    "url": self.url,
                    "name": "",
                    "parent_frame_id": None,
                    "is_main": True,
                    "accessible": True,
                    "visible": True,
                    "in_viewport": True,
                }
            ],
            "active_frame_id": "f0",
            "tab_id": "t1",
        }

    def switch_frame(self, frame_id: str) -> dict[str, Any]:
        self._record("frame", frame_id=frame_id)
        return {
            "switched": True,
            "frame_id": frame_id,
            "frame_url": self.url,
            "tab_id": "t1",
        }

    def drain_new_tabs(self) -> list[dict[str, Any]]:
        pending, self.pending_new_tabs = self.pending_new_tabs, []
        return pending


def _operations(tmp_path: Path) -> tuple[FreeOperations, FakeDriver, Path]:
    driver = FakeDriver()
    journal = FreeJournal(tmp_path / "session", "sid-ops")
    ops = FreeOperations(cast(FreeBrowserDriver, driver), journal, session_id="sid-ops")
    return ops, driver, journal.path


def _records(journal_path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines()]


def test_dispatch_snapshot_adds_envelope_url_and_safe_summary(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    payload = ops.dispatch("snapshot", {})

    assert payload["ok"] is True
    assert payload["url"] == driver.url
    assert payload["elements"][0]["name"] == "提交"
    assert driver.calls == [("snapshot", {})]
    record = _records(journal_path)[-1]
    assert record["op"] == "snapshot"
    assert record["ok"] is True
    assert record["url"] == "https://example.invalid/page"
    assert record["summary"] == {
        "elements": 1,
        "elements_truncated": False,
        "text_chars": len("secret page text"),
        "text_truncated": False,
    }
    assert "secret page text" not in journal_path.read_text(encoding="utf-8")
    assert "token=secret" not in journal_path.read_text(encoding="utf-8")


def test_dispatch_fill_never_journals_typed_text(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    payload = ops.dispatch("fill", {"ref": "e2", "text": "超级秘密答案"})

    assert payload == {
        "ok": True,
        "filled": True,
        "ref": "e2",
        "text_length": 6,
        "url": driver.url,
    }
    raw = journal_path.read_text(encoding="utf-8")
    assert "超级秘密答案" not in raw
    record = _records(journal_path)[-1]
    assert record["args"] == {
        "ref": "e2",
        "text_chars": 6,
        "text_sha256": sha256_text("超级秘密答案"),
    }


def test_dispatch_eval_summary_does_not_store_script_or_result(tmp_path: Path) -> None:
    ops, _, journal_path = _operations(tmp_path)
    payload = ops.dispatch("eval", {"script": "document.cookie"})
    assert payload["ok"] is True
    assert payload["result"] == {"deep": "x" * 5000}
    raw = journal_path.read_text(encoding="utf-8")
    assert "document.cookie" not in raw
    assert "x" * 100 not in raw
    record = _records(journal_path)[-1]
    assert record["args"]["script_chars"] == len("document.cookie")
    assert record["summary"]["result_chars"] > 5000


def test_dispatch_status_does_not_write_a_call_record(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    assert ops.dispatch("status", {}) == {
        "ok": True,
        "open": True,
        "session_id": "sid-ops",
        "url": driver.url,
    }
    assert not journal_path.exists()


def test_dispatch_wraps_domain_and_playwright_errors_and_journals_failure(
    tmp_path: Path,
) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    driver.next_error = FreeModeError("元素引用过期")
    payload = ops.dispatch("click", {"ref": "e99"})
    assert payload == {
        "ok": False,
        "error": {"type": "FreeModeError", "message": "元素引用过期"},
    }

    driver.next_error = PlaywrightError("locator.click: Timeout 10000ms exceeded")
    payload = ops.dispatch("click", {"ref": "e1"})
    assert payload["ok"] is False
    assert payload["error"]["type"] == "FreeModeError"
    assert "页面操作失败" in payload["error"]["message"]
    assert "Timeout 10000ms exceeded" in payload["error"]["message"]

    records = _records(journal_path)
    assert [record["ok"] for record in records] == [False, False]
    assert records[0]["error"] == "元素引用过期"
    assert "Timeout" in records[1]["error"]


def test_dispatch_validates_arguments_and_unknown_operations(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    assert ops.dispatch("nope", {})["ok"] is False
    assert "未知的自由模式操作" in ops.dispatch("nope", {})["error"]["message"]
    assert ops.dispatch("fill", {"ref": "e1"})["ok"] is False
    assert ops.dispatch("click", {"x": True, "y": 1})["ok"] is False
    assert ops.dispatch("shot", {"full_page": "yes"})["ok"] is False
    assert ops.dispatch("eval", {"script": 5})["ok"] is False
    assert ops.dispatch("press", {})["ok"] is False
    assert not [call for call in driver.calls if call[0] == "fill"]
    assert not [call for call in driver.calls if call[0] == "shot"]
    # Validation failures are journaled as failed calls, never as successes.
    assert all(record["ok"] is False for record in _records(journal_path)[:1])


def test_dispatch_routes_every_primitive_to_driver(tmp_path: Path) -> None:
    ops, driver, _ = _operations(tmp_path)
    assert ops.dispatch("shot", {"full_page": True})["ok"] is True
    assert ops.dispatch("click", {"ref": "e2", "button": "right", "count": 2})["ok"] is True
    assert ops.dispatch("click", {"x": 10, "y": 20})["ok"] is True
    assert ops.dispatch("click", {"text": "查看课程公告"})["ok"] is True
    assert ops.dispatch("fill", {"ref": "e2", "text": "答"})["ok"] is True
    assert ops.dispatch("type", {"ref": "e2", "text": "题"})["ok"] is True
    assert ops.dispatch("press", {"key": "Enter", "ref": "e2"})["ok"] is True
    assert ops.dispatch("scroll", {"direction": "down", "amount": 300})["ok"] is True
    assert ops.dispatch("wait", {"text": "完成", "timeout_ms": 5000})["ok"] is True
    assert ops.dispatch("wait", {"ready": True, "timeout_ms": 5000})["ok"] is True
    assert ops.dispatch("goto", {"url": "https://example.invalid/next"})["ok"] is True
    assert ops.dispatch("eval", {"script": "1 + 1"})["ok"] is True
    assert [call[0] for call in driver.calls] == [
        "shot",
        "click",
        "click",
        "click",
        "fill",
        "type",
        "press",
        "scroll",
        "wait",
        "wait",
        "goto",
        "eval",
    ]
    assert driver.calls[0] == ("shot", {"full_page": True})
    assert driver.calls[1][1]["button"] == "right"
    assert driver.calls[1][1]["count"] == 2
    assert driver.calls[3][1]["text"] == "查看课程公告"
    assert driver.calls[9][1]["ready"] is True
    assert driver.calls[10] == ("goto", {"url": "https://example.invalid/next"})


def test_dispatch_routes_tabs_and_frames_and_requires_ids(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)

    tabs = ops.dispatch("tabs", {})
    assert tabs["ok"] is True
    assert tabs["tabs"][0]["tab_id"] == "t1"
    assert ops.dispatch("tab", {"tab_id": "t2"})["tab_id"] == "t2"
    assert ops.dispatch("frames", {})["frames"][0]["frame_id"] == "f0"
    assert ops.dispatch("frame", {"frame_id": "f1"})["frame_id"] == "f1"
    assert [call[0] for call in driver.calls] == ["tabs", "tab", "frames", "frame"]
    records = _records(journal_path)
    assert records[0]["summary"] == {"tabs": 1, "active_tab_id": "t1"}
    assert records[2]["summary"] == {
        "frames": 1,
        "active_frame_id": "f0",
        "tab_id": "t1",
    }

    assert ops.dispatch("tab", {})["ok"] is False
    assert "tab_id" in ops.dispatch("tab", {})["error"]["message"]
    assert ops.dispatch("frame", {"frame_id": 7})["ok"] is False
    assert "frame_id" in ops.dispatch("frame", {"frame_id": 7})["error"]["message"]


def test_dispatch_reports_new_tabs_and_frames_hint_without_journaling_urls(
    tmp_path: Path,
) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    driver.frame_count = 2
    driver.pending_new_tabs = [
        {
            "tab_id": "t2",
            "url": "https://example.invalid/notice?token=secret",
            "title": "公告",
        }
    ]

    payload = ops.dispatch("snapshot", {})

    assert payload["ok"] is True
    assert payload["new_tabs"] == [
        {
            "tab_id": "t2",
            "url": "https://example.invalid/notice?token=secret",
            "title": "公告",
        }
    ]
    assert "t2" in payload["new_tabs_hint"]
    assert "free tab" in payload["new_tabs_hint"]
    assert payload["frame_count"] == 2
    assert "free frames" in payload["frames_hint"]
    record = _records(journal_path)[-1]
    assert record["summary"]["new_tabs"] == ["t2"]
    assert "secret" not in journal_path.read_text(encoding="utf-8")

    plain = ops.dispatch("snapshot", {})
    assert "new_tabs" not in plain
    assert "new_tabs_hint" not in plain


def test_dispatch_forwards_snapshot_filters_without_journaling_patterns(
    tmp_path: Path,
) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    selector = "#secret-list"
    grep = "final answer"

    payload = ops.dispatch(
        "snapshot",
        {"selector": selector, "grep": grep, "max_chars": 500, "max_elements": 12},
    )

    assert payload["ok"] is True
    assert payload["filters"] == {
        "selector": selector,
        "grep": grep,
        "max_chars": 500,
        "max_elements": 12,
    }
    assert driver.calls[-1] == (
        "snapshot",
        {"selector": selector, "grep": grep, "max_chars": 500, "max_elements": 12},
    )
    record = _records(journal_path)[-1]
    assert record["args"] == {
        "selector_chars": len(selector),
        "selector_sha256": sha256_text(selector),
        "grep_chars": len(grep),
        "grep_sha256": sha256_text(grep),
        "max_chars": 500,
        "max_elements": 12,
    }
    raw = journal_path.read_text(encoding="utf-8")
    assert selector not in raw
    assert grep not in raw

    assert ops.dispatch("snapshot", {"selector": 7})["ok"] is False
    assert ops.dispatch("snapshot", {"grep": 7})["ok"] is False
    assert ops.dispatch("snapshot", {"max_chars": "500"})["ok"] is False
    assert ops.dispatch("snapshot", {"max_elements": True})["ok"] is False
    assert ops.dispatch("click", {"text": 7})["ok"] is False
    assert ops.dispatch("wait", {"ready": "yes"})["ok"] is False


def test_dispatch_surfaces_attention_and_frame_reset_hints(tmp_path: Path) -> None:
    ops, driver, journal_path = _operations(tmp_path)
    driver.attention = True

    snapshot = ops.dispatch("snapshot", {})

    assert snapshot["needs_human"] is True
    assert snapshot["attention"][0]["kind"] == "verification"
    assert "暂停" in snapshot["attention_hint"]
    assert _records(journal_path)[-1]["summary"]["attention"] == ["verification"]

    driver.frame_reset = True
    click = ops.dispatch("click", {"ref": "e1"})

    assert click["clicked"] is True
    assert click["frame_reset"] is True
    assert "f0" in click["frame_reset_hint"]
    assert "重新运行" in click["frame_reset_hint"]
    assert "frame_reset_hint" not in ops.dispatch("click", {"ref": "e1"})
