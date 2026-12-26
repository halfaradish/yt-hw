"""Real-browser integration fixtures for Linux free-mode baseline (task-4).

These tests drive the real bundled Playwright Chromium over deterministic local
HTML fixtures served on an ephemeral ``127.0.0.1`` port.  They never touch the
external network, the user's real ``YT_HW_HOME`` or personal classroom data.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, BrowserContext, sync_playwright

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.adapters.free.journal import FreeJournal
from yt_hw.adapters.free.ops import FreeOperations

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "site"
SESSION_ID = "qa-fixture-session"
STALE_LIMIT_SECONDS = 1.5


class _FixtureHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(FIXTURES_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover - environment dependent
            pytest.skip(f"无法启动 Playwright Chromium：{exc}")
        try:
            yield instance
        finally:
            with contextlib.suppress(Exception):
                instance.close()


@pytest.fixture()
def open_ops(
    browser: Browser,
    site: str,
    tmp_path: Path,
) -> Iterator[Callable[..., FreeOperations]]:
    """Open a fresh browser context + driver per test and return a factory."""

    contexts: list[BrowserContext] = []

    def _open(start: str = "/home.html") -> FreeOperations:
        context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="zh-CN")
        contexts.append(context)
        page = context.new_page()
        page.goto(f"{site}{start}", wait_until="load", timeout=15_000)
        session_dir = tmp_path / f"session-{len(contexts)}"
        driver = FreeBrowserDriver(context, session_dir)
        journal = FreeJournal(session_dir, SESSION_ID)
        return FreeOperations(driver, journal, session_id=SESSION_ID)

    try:
        yield _open
    finally:
        for context in contexts:
            with contextlib.suppress(Exception):
                context.close()


def _elements(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("elements")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _find_element(payload: Mapping[str, Any], needle: str) -> dict[str, Any] | None:
    for item in _elements(payload):
        haystack = " ".join(str(item.get(key, "")) for key in ("name", "text"))
        if needle in haystack:
            return item
    return None


def _text(payload: Mapping[str, Any]) -> str:
    return str(payload.get("text", ""))


def _assert_stale_ref(ops: FreeOperations, ref: str, *, page_changed: bool = True) -> None:
    started = time.monotonic()
    payload = ops.dispatch("click", {"ref": ref})
    elapsed = time.monotonic() - started
    assert payload.get("ok") is False, payload
    error = payload.get("error")
    assert isinstance(error, dict), payload
    message = str(error.get("message", ""))
    assert "snapshot" in message, message
    if page_changed:
        assert "页面已变化" in message, message
    else:
        assert any(token in message for token in ("页面已变化", "不存在", "已失效")), message
    assert elapsed < STALE_LIMIT_SECONDS, f"过期引用应立即失败，实际耗时 {elapsed:.2f}s"


def _assert_navigation(
    payload: Mapping[str, Any],
    *,
    before_path: str,
    after_path: str,
    tab_id: str,
) -> None:
    assert payload.get("ok") is True, payload
    assert payload.get("navigated") is True, payload
    assert payload.get("page_changed") is True, payload
    assert str(payload.get("url_before", "")).endswith(before_path), payload
    assert str(payload.get("url_after", "")).endswith(after_path), payload
    assert str(payload.get("url", "")).endswith(after_path), payload
    refs_hint = str(payload.get("refs_hint", ""))
    assert "页面已变化" in refs_hint and "snapshot" in refs_hint, payload
    active_tab = payload.get("active_tab")
    assert isinstance(active_tab, dict), payload
    assert active_tab.get("tab_id") == tab_id, payload
    assert str(active_tab.get("url", "")).endswith(after_path), active_tab
    assert payload.get("active_tab_id") == tab_id, payload
    assert isinstance(payload.get("frame_count"), int), payload
    assert payload.get("new_tabs") == [], payload


def test_js_card_is_discovered_and_click_navigates(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ok") is True, snap

    card = _find_element(snap, "第 1 章")
    assert card is not None, snap.get("elements")
    card_ref = card.get("ref")
    assert isinstance(card_ref, str) and card_ref.startswith("e"), card

    # Plain text and the heading must not be reported as clickable elements.
    for noise in ("本章重点", "自由模式夹具"):
        assert _find_element(snap, noise) is None, snap.get("elements")

    tab_id = ops.dispatch("tabs", {})["active_tab_id"]
    result = ops.dispatch("click", {"ref": card_ref})
    assert result.get("clicked") is True, result
    _assert_navigation(
        result,
        before_path="/home.html",
        after_path="/lesson.html",
        tab_id=str(tab_id),
    )

    # The pre-navigation ref must fail immediately with the Chinese stale hint.
    _assert_stale_ref(ops, card_ref)


def test_home_snapshot_ready_and_no_canvas_false_positive(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ok") is True, snap
    assert snap.get("ready") is True, snap
    assert snap.get("ready_state") == "complete", snap
    assert snap.get("document_state") == "complete", snap
    assert snap.get("loading") is False, snap
    assert not snap.get("ready_hint"), snap
    assert snap.get("canvas_detected") is False, snap
    assert snap.get("canvas_count") == 0, snap
    assert not snap.get("canvas_hint"), snap


def test_click_text_on_js_clickable_container(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    result = ops.dispatch("click", {"text": "查看课程公告"})
    assert result.get("ok") is True, result
    assert result.get("clicked") is True, result
    assert result.get("text") == "查看课程公告", result
    assert "查看课程公告" in str(result.get("target_name", "")), result
    assert isinstance(result.get("target_role"), str) and result["target_role"], result
    for key in ("url_before", "url_after", "navigated", "page_changed", "new_tabs"):
        assert key in result, (key, result)
    assert result.get("navigated") is False, result
    assert str(result.get("url_before", "")).endswith("/home.html"), result
    assert str(result.get("url_after", "")).endswith("/home.html"), result
    assert result.get("new_tabs") == [], result

    status = ops.dispatch("eval", {"script": "document.getElementById('status').textContent"})
    assert status.get("ok") is True, status
    assert status.get("result") == "已点击：查看课程公告", status


def test_plain_text_not_clickable_with_hints_and_click_text_failure(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    assert _find_element(snap, "本章重点") is None, snap.get("elements")

    # grep over plain (non-clickable) text must say it exists but is not clickable.
    grep = ops.dispatch("snapshot", {"grep": "极限的定义"})
    assert grep.get("ok") is True, grep
    assert grep.get("grep_matches", 0) >= 1, grep
    hits = grep.get("text_hits")
    assert isinstance(hits, list) and hits, grep
    plain_hits = [
        hit for hit in hits if isinstance(hit, dict) and "极限的定义" in str(hit.get("text", ""))
    ]
    assert plain_hits, hits
    for hit in plain_hits:
        assert hit.get("clickable") is False, hit
        assert hit.get("ref") is None, hit
    grep_hint = str(grep.get("grep_hint", ""))
    assert grep_hint, grep
    assert "shot" in grep_hint, grep_hint
    assert any(token in grep_hint for token in ("不可点击", "--x", "坐标")), grep_hint

    # grep over clickable text (inside a JS clickable card) must expose its ref.
    clickable_grep = ops.dispatch("snapshot", {"grep": "查看课程公告"})
    assert clickable_grep.get("ok") is True, clickable_grep
    clickable_hits = clickable_grep.get("text_hits")
    assert isinstance(clickable_hits, list), clickable_grep
    matched = [
        hit
        for hit in clickable_hits
        if isinstance(hit, dict)
        and "查看课程公告" in str(hit.get("text", ""))
        and hit.get("clickable") is True
    ]
    assert matched, clickable_hits
    clickable_ref = matched[0].get("ref")
    assert isinstance(clickable_ref, str) and clickable_ref, matched[0]
    assert any(
        item.get("ref") == clickable_ref and "查看课程公告" in str(item.get("name", ""))
        for item in _elements(clickable_grep)
    ), clickable_grep.get("elements")

    # clicking plain text must fail with an actionable Chinese message.
    started = time.monotonic()
    bad = ops.dispatch("click", {"text": "极限的定义与性质"})
    elapsed = time.monotonic() - started
    assert bad.get("ok") is False, bad
    error = bad.get("error")
    assert isinstance(error, dict), bad
    message = str(error.get("message", ""))
    assert "不可点击" in message, message
    assert "yt-hw free shot" in message, message
    assert "--x" in message and "--y" in message, message
    assert elapsed < 2.0, f"不可点击文本错误应快速返回，实际耗时 {elapsed:.2f}s"
    assert ops.dispatch("eval", {"script": "location.pathname"}).get("result") == "/home.html"


def test_click_text_not_found_and_grep_not_found(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    missing = ops.dispatch("click", {"text": "绝对不会出现的文本ZZZ"})
    assert missing.get("ok") is False, missing
    message = str(missing["error"].get("message", ""))
    assert "未找到文本" in message, message
    assert "绝对不会出现的文本ZZZ" in message, message
    assert "snapshot" in message, message

    grep = ops.dispatch("snapshot", {"grep": "绝对不会出现的关键词ZZZ"})
    assert grep.get("ok") is True, grep
    assert grep.get("grep_matches") == 0, grep
    assert grep.get("text_hits") == [], grep
    hint = str(grep.get("grep_hint", ""))
    assert hint, grep
    assert any(token in hint for token in ("未找到", "没有", "无匹配", "不存在")), hint


def test_anchor_click_navigation_metadata_and_stale_ref(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    link = _find_element(snap, "进入课程")
    assert link is not None, snap.get("elements")
    ref = link.get("ref")
    assert isinstance(ref, str) and ref, link
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("click", {"ref": ref})
    assert result.get("clicked") is True, result
    _assert_navigation(result, before_path="/home.html", after_path="/lesson.html", tab_id=tab_id)
    assert not result.get("frame_reset"), result

    after = ops.dispatch("snapshot", {})
    assert "课程详情" in _text(after), after
    _assert_stale_ref(ops, ref)


def test_button_click_navigation_metadata_and_stale_ref(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    button = _find_element(snap, "打开课程详情")
    assert button is not None, snap.get("elements")
    ref = button.get("ref")
    assert isinstance(ref, str) and ref, button
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("click", {"ref": ref})
    assert result.get("clicked") is True, result
    _assert_navigation(result, before_path="/home.html", after_path="/lesson.html", tab_id=tab_id)
    _assert_stale_ref(ops, ref)


def test_goto_navigation_metadata_and_stale_ref(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    link = _find_element(snap, "进入课程")
    assert link is not None, snap.get("elements")
    ref = str(link["ref"])
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("goto", {"url": f"{site}/lesson.html"})
    _assert_navigation(result, before_path="/home.html", after_path="/lesson.html", tab_id=tab_id)
    assert result.get("title") == "课程详情", result
    assert not result.get("frame_reset"), result
    _assert_stale_ref(ops, ref)


def test_target_blank_reports_new_tab_without_switching(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    snap = ops.dispatch("snapshot", {})
    link = _find_element(snap, "在新标签页打开公告")
    assert link is not None, snap.get("elements")
    ref = link.get("ref")
    assert isinstance(ref, str) and ref, link
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("click", {"ref": ref})
    assert result.get("ok") is True, result
    assert result.get("clicked") is True, result
    assert not result.get("navigated"), result
    new_tabs = result.get("new_tabs")
    assert isinstance(new_tabs, list) and len(new_tabs) == 1, result
    new_tab = new_tabs[0]
    assert isinstance(new_tab, dict), new_tabs
    assert str(new_tab.get("url", "")).endswith("/newtab.html"), new_tab
    assert re.fullmatch(r"t[1-9][0-9]*", str(new_tab.get("tab_id", ""))), new_tab
    assert new_tab.get("tab_id") != tab_id, new_tab
    assert new_tab.get("title") == "课程公告", new_tab

    # The active tab stays on the fixture homepage.
    assert result.get("active_tab_id") == tab_id, result
    active_tab = result.get("active_tab")
    assert isinstance(active_tab, dict), result
    assert active_tab.get("tab_id") == tab_id, active_tab
    assert str(active_tab.get("url", "")).endswith("/home.html"), active_tab
    hint = str(result.get("new_tabs_hint", ""))
    assert "新标签页" in hint and "tabs" in hint, hint

    tabs = ops.dispatch("tabs", {})
    entries = tabs.get("tabs")
    assert isinstance(entries, list) and len(entries) == 2, tabs
    new_entry = next(item for item in entries if item.get("tab_id") == new_tab["tab_id"])
    assert new_entry.get("active") is False, new_entry
    assert str(new_entry.get("url", "")).endswith("/newtab.html"), new_entry
    assert new_entry.get("title") == "课程公告", new_entry

    # 同一链接的 click --text 路径同样报告新标签页且不切换当前标签。
    text_click = ops.dispatch("click", {"text": "在新标签页打开公告"})
    assert text_click.get("ok") is True, text_click
    assert text_click.get("clicked") is True, text_click
    assert text_click.get("text") == "在新标签页打开公告", text_click
    assert not text_click.get("navigated"), text_click
    text_tabs = text_click.get("new_tabs")
    assert isinstance(text_tabs, list) and len(text_tabs) == 1, text_click
    text_tab = text_tabs[0]
    assert isinstance(text_tab, dict), text_tabs
    assert str(text_tab.get("url", "")).endswith("/newtab.html"), text_tab
    assert text_tab.get("tab_id") not in (tab_id, new_tab["tab_id"]), text_tab
    assert text_click.get("active_tab_id") == tab_id, text_click
    assert "新标签页" in str(text_click.get("new_tabs_hint", "")), text_click


def test_frames_metadata_and_switch_by_id_name_url(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    listing = ops.dispatch("frames", {})
    assert listing.get("ok") is True, listing
    entries = listing.get("frames")
    assert isinstance(entries, list) and len(entries) == 3, listing
    by_name = {str(item.get("name", "")): item for item in entries}
    main = next(item for item in entries if item.get("is_main") is True)
    lesson = by_name["lessonFrame"]
    inner = by_name["innerFrame"]
    assert main.get("frame_id") == "f0" and main.get("depth") == 0, main
    assert str(main.get("url", "")).endswith("/home.html"), main
    assert str(lesson.get("url", "")).endswith("/iframe_inner.html"), lesson
    assert lesson.get("depth") == 1 and lesson.get("parent_frame_id") == "f0", lesson
    assert str(inner.get("url", "")).endswith("/iframe_deep.html"), inner
    assert inner.get("depth") == 2 and inner.get("parent_frame_id") == lesson["frame_id"], inner
    assert listing.get("active_frame_id") == "f0", listing

    # Switch by stable id.
    by_id = ops.dispatch("frame", {"frame_id": "f2"})
    assert by_id.get("ok") is True and by_id.get("frame_id") == "f2", by_id
    snap_deep = ops.dispatch("snapshot", {})
    assert snap_deep.get("ok") is True, snap_deep
    assert snap_deep.get("frame_id") == "f2", snap_deep
    assert str(snap_deep.get("frame_url", "")).endswith("/iframe_deep.html"), snap_deep
    assert "深层内嵌内容" in _text(snap_deep), snap_deep

    # Switch by unique iframe name.
    by_name_result = ops.dispatch("frame", {"frame_id": "lessonFrame"})
    assert by_name_result.get("ok") is True, by_name_result
    assert by_name_result.get("frame_id") == lesson["frame_id"], by_name_result
    snap_mid = ops.dispatch("snapshot", {})
    assert snap_mid.get("frame_id") == lesson["frame_id"], snap_mid
    assert "内嵌课件正文" in _text(snap_mid), snap_mid

    # Switch by unique URL substring.
    by_url = ops.dispatch("frame", {"frame_id": "iframe_deep"})
    assert by_url.get("ok") is True, by_url
    assert by_url.get("frame_id") == inner["frame_id"], by_url
    snap_back = ops.dispatch("snapshot", {})
    assert snap_back.get("frame_id") == inner["frame_id"], snap_back
    assert "深层内嵌内容" in _text(snap_back), snap_back
    assert ops.dispatch("frames", {}).get("active_frame_id") == inner["frame_id"]

    missing = ops.dispatch("frame", {"frame_id": "不存在的frame"})
    assert missing.get("ok") is False, missing
    missing_message = str(missing["error"].get("message", ""))
    assert "找不到" in missing_message and "frame" in missing_message, missing_message

    ambiguous = ops.dispatch("frame", {"frame_id": "iframe"})
    assert ambiguous.get("ok") is False, ambiguous
    assert "frame" in str(ambiguous["error"].get("message", "")).lower(), ambiguous


def test_nested_iframe_top_navigation_resets_frame_and_stale_ref(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    frames = ops.dispatch("frames", {})["frames"]
    inner = next(item for item in frames if item.get("name") == "innerFrame")
    switched = ops.dispatch("frame", {"frame_id": inner["frame_id"]})
    assert switched.get("ok") is True, switched
    snap = ops.dispatch("snapshot", {})
    assert snap.get("frame_id") == inner["frame_id"], snap

    link = _find_element(snap, "在顶层打开课程")
    assert link is not None, snap.get("elements")
    ref = str(link["ref"])
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("click", {"ref": ref})
    assert result.get("ok") is True, result
    assert result.get("clicked") is True, result
    assert result.get("navigated") is True, result
    assert result.get("page_changed") is True, result
    assert result.get("frame_reset") is True, result
    assert result.get("frame_count") == 1, result
    assert str(result.get("url_before", "")).endswith("/home.html"), result
    assert str(result.get("url_after", "")).endswith("/lesson.html"), result
    assert result.get("active_tab_id") == tab_id, result
    refs_hint = str(result.get("refs_hint", ""))
    assert "页面已变化" in refs_hint and "snapshot" in refs_hint, result
    frame_hint = str(result.get("frame_reset_hint", ""))
    assert "f0" in frame_hint or "主文档" in frame_hint, result

    frames_after = ops.dispatch("frames", {})
    assert len(frames_after.get("frames", [])) == 1, frames_after
    assert frames_after.get("active_frame_id") == "f0", frames_after
    snap_after = ops.dispatch("snapshot", {})
    assert snap_after.get("frame_id") == "f0", snap_after
    assert "课程详情" in _text(snap_after), snap_after
    _assert_stale_ref(ops, ref)


def test_nested_iframe_in_place_navigation_keeps_active_frame(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/home.html")
    frames = ops.dispatch("frames", {})["frames"]
    inner = next(item for item in frames if item.get("name") == "innerFrame")
    assert ops.dispatch("frame", {"frame_id": inner["frame_id"]}).get("ok") is True
    snap = ops.dispatch("snapshot", {})
    assert snap.get("frame_id") == inner["frame_id"], snap

    link = _find_element(snap, "下一节")
    assert link is not None, snap.get("elements")
    ref = str(link["ref"])
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("click", {"ref": ref})
    assert result.get("ok") is True, result
    assert result.get("clicked") is True, result
    assert result.get("navigated") is False, result
    assert str(result.get("url_before", "")).endswith("/home.html"), result
    assert str(result.get("url_after", "")).endswith("/home.html"), result
    assert result.get("page_changed") is True, result
    assert result.get("frame_navigated") is True, result
    assert result.get("frame_reset") in (None, False), result
    assert result.get("frame_count") == 3, result
    assert result.get("active_tab_id") == tab_id, result
    assert "snapshot" in str(result.get("refs_hint", "")), result

    snap_after = ops.dispatch("snapshot", {})
    assert snap_after.get("ok") is True, snap_after
    assert snap_after.get("frame_id") == inner["frame_id"], snap_after
    assert str(snap_after.get("frame_url", "")).endswith("/iframe_deep_next.html"), snap_after
    assert "深层内嵌下一页正文" in _text(snap_after), snap_after
    _assert_stale_ref(ops, ref, page_changed=False)


def test_goto_from_nested_frame_resets_active_frame(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    frames = ops.dispatch("frames", {})["frames"]
    inner = next(item for item in frames if item.get("name") == "innerFrame")
    assert ops.dispatch("frame", {"frame_id": inner["frame_id"]}).get("ok") is True
    snap = ops.dispatch("snapshot", {})
    assert snap.get("frame_id") == inner["frame_id"], snap
    link = _find_element(snap, "下一节")
    assert link is not None, snap.get("elements")
    ref = str(link["ref"])
    tab_id = str(ops.dispatch("tabs", {})["active_tab_id"])

    result = ops.dispatch("goto", {"url": f"{site}/lesson.html"})
    _assert_navigation(result, before_path="/home.html", after_path="/lesson.html", tab_id=tab_id)
    assert result.get("frame_reset") is True, result
    assert result.get("frame_count") == 1, result
    frames_after = ops.dispatch("frames", {})
    assert frames_after.get("active_frame_id") == "f0", frames_after
    _assert_stale_ref(ops, ref)


def _goto_loading(ops: FreeOperations, site: str) -> None:
    nav = ops.dispatch("goto", {"url": f"{site}/loading.html"})
    assert nav.get("ok") is True, nav


def test_loading_overlay_reported_and_wait_ready(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    _goto_loading(ops, site)
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ok") is True, snap
    assert snap.get("ready") is False, snap
    assert snap.get("loading") is True, snap
    assert snap.get("ready_state") in {"loading", "interactive", "complete"}, snap
    assert snap.get("document_state") == snap.get("ready_state"), snap
    ready_hint = str(snap.get("ready_hint", ""))
    assert ready_hint, snap
    assert "wait" in ready_hint and "--ready" in ready_hint, ready_hint
    assert "正在加载课件" in _text(snap), snap

    wait = ops.dispatch("wait", {"ready": True, "timeout_ms": 6000})
    assert wait.get("ok") is True, wait
    assert wait.get("waited") is True and wait.get("condition") == "ready", wait
    assert wait.get("ready") is True, wait
    assert wait.get("ready_state") == "complete", wait

    snap_ready = ops.dispatch("snapshot", {})
    assert snap_ready.get("ready") is True, snap_ready
    assert snap_ready.get("loading") is False, snap_ready
    assert not snap_ready.get("ready_hint"), snap_ready
    text = _text(snap_ready)
    assert "课件加载完成" in text and "正在加载课件" not in text, text


def test_wait_text_and_selector_for_delayed_content(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    _goto_loading(ops, site)
    text_wait = ops.dispatch("wait", {"text": "课件加载完成", "timeout_ms": 6000})
    assert text_wait.get("ok") is True, text_wait
    assert text_wait.get("waited") is True and text_wait.get("condition") == "text", text_wait
    assert text_wait.get("matched") not in (None, False, "", []), text_wait
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ready") is True, snap
    assert "课件加载完成" in _text(snap), snap

    _goto_loading(ops, site)
    selector_wait = ops.dispatch("wait", {"selector": "#loaded-content", "timeout_ms": 6000})
    assert selector_wait.get("ok") is True, selector_wait
    assert selector_wait.get("waited") is True, selector_wait
    assert selector_wait.get("condition") == "selector", selector_wait
    snap_ready = ops.dispatch("snapshot", {})
    assert snap_ready.get("ready") is True, snap_ready
    assert "课件加载完成" in _text(snap_ready), snap_ready


def test_wait_timeout_reports_actionable_error(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    _goto_loading(ops, site)
    started = time.monotonic()
    failed = ops.dispatch("wait", {"text": "永不出现的文本", "timeout_ms": 300})
    elapsed = time.monotonic() - started
    assert failed.get("ok") is False, failed
    message = str(failed["error"].get("message", ""))
    assert "超时" in message, message
    assert elapsed < 3.0, f"等待超时未及时返回，实际耗时 {elapsed:.2f}s"


def test_canvas_page_detected_and_shot_works(
    open_ops: Callable[..., FreeOperations],
    site: str,
) -> None:
    ops = open_ops("/home.html")
    nav = ops.dispatch("goto", {"url": f"{site}/canvas.html"})
    assert nav.get("ok") is True, nav
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ok") is True, snap
    assert snap.get("canvas_detected") is True, snap
    assert snap.get("canvas_count") == 1, snap
    canvas_hint = str(snap.get("canvas_hint", ""))
    assert "shot" in canvas_hint, canvas_hint
    assert "canvas" in canvas_hint.lower() or "画布" in canvas_hint, canvas_hint
    assert _text(snap).strip() == "", snap
    assert _elements(snap) == [], snap
    assert snap.get("ready") is True, snap

    shot = ops.dispatch("shot", {})
    assert shot.get("ok") is True, shot
    shot_path = Path(str(shot.get("path", "")))
    assert shot_path.exists(), shot
    data = shot_path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "shot 输出不是 PNG"
    assert shot.get("bytes") == len(data), shot
    assert shot.get("sha256") == hashlib.sha256(data).hexdigest(), shot


def test_card_heuristic_skips_noise_and_keeps_single_clickable_entries(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/noise.html")
    snap = ops.dispatch("snapshot", {})
    assert snap.get("ok") is True, snap
    assert snap.get("ready") is True, snap
    names = [str(item.get("name", "")) for item in _elements(snap)]

    # 接近整屏的容器和超长文本卡片属于噪声，不应被猜测为可点击卡片。
    assert not any("整屏容器" in name for name in names), names
    assert not any("超过卡片字数上限" in name for name in names), names
    # 含真实按钮的卡片让位给按钮，不能吞掉按钮文本或重复上报。
    assert not any("卡片容器文本" in name for name in names), names
    assert names.count("卡片内按钮") == 1, names
    # 嵌套卡片收敛到最外层卡片，不重复上报内层文本。
    outer_matches = [name for name in names if "外层课程卡片" in name]
    assert outer_matches == ["外层课程卡片 内层课节文本"], names
    assert sum(1 for name in names if "内层课节文本" in name) == 1, names
    # 同时满足 cursor:pointer 与卡片类名的元素只出现一次。
    assert names.count("重复检测卡片") == 1, names
    # 只有普通 JS 监听、没有卡片/语义/指针标记的块不能被猜成可点击。
    assert "未标记的脚本块" not in names, names

    button = _find_element(snap, "卡片内按钮")
    assert button is not None and button.get("role") == "button", snap
    clicked_button = ops.dispatch("click", {"text": "卡片内按钮"})
    assert clicked_button.get("ok") is True, clicked_button
    assert clicked_button.get("clicked") is True, clicked_button

    pointer_card = _find_element(snap, "重复检测卡片")
    assert pointer_card is not None and pointer_card.get("ref"), snap
    clicked_card = ops.dispatch("click", {"ref": str(pointer_card["ref"])})
    assert clicked_card.get("ok") is True, clicked_card
    clicks = ops.dispatch(
        "eval",
        {"script": "document.querySelector('.pointer-card').dataset.clicks"},
    )
    assert clicks.get("result") == "1", clicks

    # 文本存在但不在可点击元素或卡片中时，给出明确的不可点击 + 坐标点击指引。
    started = time.monotonic()
    blocked = ops.dispatch("click", {"text": "卡片容器文本"})
    elapsed = time.monotonic() - started
    assert blocked.get("ok") is False, blocked
    message = str(blocked.get("error", {}).get("message", ""))
    assert "不可点击" in message, message
    assert "yt-hw free shot" in message and "--x" in message and "--y" in message, message
    assert elapsed < STALE_LIMIT_SECONDS, f"不可点击判定应立即失败，实际耗时 {elapsed:.2f}s"


def test_refs_stay_valid_after_click_and_invalidate_after_new_snapshot(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/counter.html")
    first = ops.dispatch("snapshot", {})
    assert first.get("ok") is True, first
    counter = _find_element(first, "点击计数")
    other = _find_element(first, "另一个按钮")
    assert counter is not None and other is not None, first
    counter_ref = str(counter.get("ref", ""))
    other_ref = str(other.get("ref", ""))
    assert re.fullmatch(r"e[1-9][0-9]*", counter_ref), counter
    assert re.fullmatch(r"e[1-9][0-9]*", other_ref), other
    assert counter_ref != other_ref, first

    # 页面未导航时旧引用持续有效：同一引用可连续点击多次。
    for expected in (1, 2):
        clicked = ops.dispatch("click", {"ref": counter_ref})
        assert clicked.get("ok") is True, clicked
        assert clicked.get("clicked") is True, clicked
        assert clicked.get("ref") == counter_ref, clicked
        assert clicked.get("navigated") is False, clicked
        status = ops.dispatch(
            "eval",
            {"script": "document.getElementById('counter-status').textContent"},
        )
        assert status.get("result") == f"点击次数：{expected}", status

    # 新快照的引用单调递增且绝不复用旧编号；旧引用立即失效并提示重新 snapshot。
    second = ops.dispatch("snapshot", {})
    assert second.get("ok") is True, second
    new_counter = _find_element(second, "点击计数")
    assert new_counter is not None and new_counter.get("ref"), second
    new_ref = str(new_counter["ref"])
    assert re.fullmatch(r"e[1-9][0-9]*", new_ref), new_counter
    assert int(new_ref[1:]) > max(int(counter_ref[1:]), int(other_ref[1:])), second
    all_new_refs = {str(item["ref"]) for item in _elements(second) if item.get("ref") is not None}
    assert counter_ref not in all_new_refs and other_ref not in all_new_refs, second

    started = time.monotonic()
    stale = ops.dispatch("click", {"ref": counter_ref})
    elapsed = time.monotonic() - started
    assert stale.get("ok") is False, stale
    message = str(stale.get("error", {}).get("message", ""))
    assert "snapshot" in message and ("不在当前快照" in message or "已失效" in message), message
    assert "页面已变化" not in message, message
    assert elapsed < STALE_LIMIT_SECONDS, f"旧快照引用应立即失效，实际耗时 {elapsed:.2f}s"

    # 新引用仍然可用，且不会把旧引用误判为页面变化。
    clicked_new = ops.dispatch("click", {"ref": new_ref})
    assert clicked_new.get("ok") is True, clicked_new
    assert clicked_new.get("navigated") is False, clicked_new
    status = ops.dispatch(
        "eval",
        {"script": "document.getElementById('counter-status').textContent"},
    )
    assert status.get("result") == "点击次数：3", status


def test_click_text_in_active_frame_probes_frame_navigation_and_stale_refs(
    open_ops: Callable[..., FreeOperations],
) -> None:
    ops = open_ops("/frame_text_nav.html")
    frames = ops.dispatch("frames", {})
    assert frames.get("ok") is True, frames
    entries = frames.get("frames")
    assert isinstance(entries, list), frames
    inner = next(
        (item for item in entries if isinstance(item, dict) and item.get("name") == "lessonFrame"),
        None,
    )
    assert inner is not None, entries
    assert inner.get("depth") == 1, inner
    assert inner.get("frame_id") not in (None, "", "f0"), inner
    switched = ops.dispatch("frame", {"frame_id": inner["frame_id"]})
    assert switched.get("ok") is True, switched
    assert switched.get("frame_id") == inner["frame_id"], switched

    before = ops.dispatch("snapshot", {})
    assert before.get("ok") is True, before
    assert before.get("frame_id") == inner["frame_id"], before
    assert "下一节：导数" in _text(before), before
    old = _find_element(before, "进入下一节")
    assert old is not None, before.get("elements")
    old_ref = old.get("ref")
    assert isinstance(old_ref, str) and re.fullmatch(r"e[1-9][0-9]*", old_ref), old

    # 夹具卡片在 220ms 后才原地导航：超过 _PAGE_EVENT_WAIT_MS(120) 但短于
    # _FRAME_NAV_PROBE_MS(300)。click --text 必须 probe 帧导航，否则收不到
    # frame_navigated/refs_hint，旧引用也不会立即失效。
    started = time.monotonic()
    result = ops.dispatch("click", {"text": "进入下一节"})
    elapsed = time.monotonic() - started
    assert result.get("ok") is True, result
    assert result.get("clicked") is True, result
    assert result.get("text") == "进入下一节", result
    assert not result.get("frame_reset"), result
    assert result.get("frame_navigated") is True, result
    assert result.get("page_changed") is True, result
    assert result.get("refs_hint"), result
    assert result.get("active_frame_id") == inner["frame_id"], result
    assert elapsed < 2.0, f"帧内延迟导航应被 probe 等待，实际耗时 {elapsed:.2f}s"

    # 同一帧原地导航（active_frame 不变）后旧引用必须靠 epoch 立即失效。
    _assert_stale_ref(ops, old_ref)

    after = ops.dispatch("snapshot", {})
    assert after.get("ok") is True, after
    assert after.get("frame_id") == inner["frame_id"], after
    assert str(after.get("frame_url", "")).endswith("/frame_text_next.html"), after
    assert "下一节内容" in _text(after), after

    # 新内容可继续按文本操作：内嵌帧里的 target=_blank 链接报告新标签页。
    tab_click = ops.dispatch("click", {"text": "内嵌页新标签公告"})
    assert tab_click.get("ok") is True, tab_click
    assert tab_click.get("clicked") is True and tab_click.get("text") == "内嵌页新标签公告", (
        tab_click
    )
    assert not tab_click.get("navigated"), tab_click
    new_tabs = tab_click.get("new_tabs")
    assert isinstance(new_tabs, list) and len(new_tabs) == 1, tab_click
    assert str(new_tabs[0].get("url", "")).endswith("/newtab.html"), new_tabs
    assert new_tabs[0].get("tab_id") != "t1", new_tabs
