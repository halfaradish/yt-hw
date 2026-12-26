"""Generic page primitives for free mode, built on Playwright.

Nothing in this module knows about Yuketang, homework, submissions or policy.
It only observes and acts on the current page of a browser context. Callers are
responsible for using it within the user's authorization.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Frame, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from yt_hw.adapters.free.snapshot_script import (
    CLICK_TEXT_JS,
    PAGE_READY_JS,
    PAGE_STATE_JS,
    SNAPSHOT_JS,
)
from yt_hw.domain.errors import FreeModeError

ACTION_TIMEOUT_MS = 10_000
MAX_WAIT_MS = 120_000
MAX_SCROLL_PIXELS = 20_000
SNAPSHOT_MIN_CHARS = 100
SNAPSHOT_MAX_CHARS = 12_000
SNAPSHOT_MIN_ELEMENTS = 1
SNAPSHOT_MAX_ELEMENTS = 300

ATTENTION_HINT = (
    "检测到需要人工处理的页面状态；请立即暂停自动操作，由用户在当前可见浏览器窗口中"
    "完成登录/验证后再重新 snapshot 确认。不要绕过验证、不要自动重试或重复提交。"
)
_ATTENTION_MESSAGES = {
    "verification": "检测到可能需要人工完成的安全验证或验证码",
    "login": "页面看起来需要重新登录或账号登录",
    "risk_control": "页面提示访问受限、操作频繁或风控限制",
}
REFS_HINT = (
    "页面已变化，旧的元素引用可能已失效；请重新运行 `yt-hw free snapshot` 获取最新引用后再操作。"
)
READY_HINT = (
    "页面尚未就绪（document.readyState={state}，可能存在加载遮罩或异步内容）；"
    "请运行 `yt-hw free wait --ready` 等待加载完成，或稍后重新 `yt-hw free snapshot`。"
)
CANVAS_HINT = (
    "检测到 canvas/画布内容，文本快照可能不包含画布内信息；"
    "请用 `yt-hw free shot` 查看截图，必要时按坐标点击（`--x/--y`）。"
)

_ReadClick = Literal["left", "right", "middle"]
_REF_PATTERN = re.compile(r"^e[1-9][0-9]*$")
_TAB_PATTERN = re.compile(r"^t[1-9][0-9]*$")
_FRAME_PATTERN = re.compile(r"^f[0-9]+$")
_PAGE_EVENT_WAIT_MS = 120
_FRAME_NAV_PROBE_MS = 300
_TEXT_TARGET_ATTR = "data-yt-hw-free-text-target"


@dataclass(slots=True)
class _TabEntry:
    tab_id: str
    page: Page


@dataclass(slots=True)
class _RefRecord:
    epoch: int
    page: Page
    frame: Frame


@dataclass(slots=True)
class _ActionBefore:
    page: Page
    tab_id: str
    url: str
    frame: Frame
    frame_id: str
    frame_url: str
    epoch: int
    known_tab_ids: frozenset[str]
    page_frame_count: int


class FreeBrowserDriver:
    """Page-agnostic operations over the active tab and frame of one browser context."""

    def __init__(
        self,
        context: BrowserContext,
        session_dir: Path,
        *,
        timeout_ms: int = ACTION_TIMEOUT_MS,
    ) -> None:
        self._context = context
        self._session_dir = session_dir
        self._timeout_ms = timeout_ms
        self._tabs: list[_TabEntry] = []
        self._active_tab: _TabEntry | None = None
        self._active_frame: Frame | None = None
        self._next_tab_number = 1
        self._pending_new_tabs: list[dict[str, Any]] = []
        self._tabs_initialized = False
        self._attached_pages: set[Page] = set()
        self._nav_events: list[tuple[Page, Frame]] = []
        self._context_new_pages: list[Page] = []
        self._frame_ids: dict[Frame, str] = {}
        self._frame_pages: dict[Frame, Page] = {}
        self._next_frame_number = 1
        self._page_epoch = 0
        self._ref_records: dict[str, _RefRecord] = {}
        self._current_refs: set[str] = set()
        self._next_ref_number = 1
        with contextlib.suppress(Exception):
            context.on("page", self._on_context_page)

    def _on_context_page(self, page: Page) -> None:
        self._context_new_pages.append(page)

    @staticmethod
    def _safe_url(page: Page) -> str:
        try:
            return page.url
        except Exception:
            return ""

    @staticmethod
    def _safe_title(page: Page) -> str:
        try:
            return page.title()
        except Exception:
            return ""

    @staticmethod
    def _safe_frame_url(frame: Frame) -> str:
        try:
            return frame.url
        except Exception:
            return ""

    @staticmethod
    def _safe_frame_name(frame: Frame) -> str:
        try:
            return frame.name
        except Exception:
            return ""

    def _attach_page(self, page: Page) -> None:
        if page in self._attached_pages:
            return
        self._attached_pages.add(page)

        def on_framenavigated(frame: Frame, *, target: Page = page) -> None:
            self._nav_events.append((target, frame))

        def on_popup(popup: Page, *, target: Page = page) -> None:
            self._context_new_pages.append(popup)

        with contextlib.suppress(Exception):
            page.on("framenavigated", on_framenavigated)
        with contextlib.suppress(Exception):
            page.on("popup", on_popup)

    def _sync_tabs(self) -> None:
        try:
            pages = [page for page in self._context.pages if not page.is_closed()]
        except Exception as exc:  # Playwright raises when the context is gone
            raise FreeModeError("浏览器会话已关闭；请重新运行 yt-hw free open") from exc
        for page in pages:
            if any(entry.page is page for entry in self._tabs):
                continue
            entry = _TabEntry(f"t{self._next_tab_number}", page)
            self._next_tab_number += 1
            self._tabs.append(entry)
            self._attach_page(page)
            if self._tabs_initialized:
                self._pending_new_tabs.append(
                    {
                        "tab_id": entry.tab_id,
                        "url": self._safe_url(page),
                        # Reading title can wait for a still-loading popup; the
                        # action settle step fills it in once the page loads.
                        "title": "",
                    }
                )
        if pages:
            self._tabs_initialized = True
        self._tabs = [entry for entry in self._tabs if not entry.page.is_closed()]
        if self._active_tab is not None and all(
            entry is not self._active_tab for entry in self._tabs
        ):
            self._active_tab = None
            self._active_frame = None
        if self._active_tab is None and self._tabs:
            self._active_tab = self._tabs[-1]
            self._active_frame = None

    def _page(self) -> Page:
        self._sync_tabs()
        if self._active_tab is None or self._active_tab.page.is_closed():
            raise FreeModeError("浏览器中没有可用页面；请重新运行 yt-hw free open")
        return self._active_tab.page

    def current_url(self) -> str | None:
        try:
            return self._page().url
        except Exception:
            return None

    def is_alive(self) -> bool:
        try:
            return any(not page.is_closed() for page in self._context.pages)
        except Exception:
            return False

    def _tab_info(self, entry: _TabEntry) -> dict[str, Any]:
        return {
            "tab_id": entry.tab_id,
            "title": self._safe_title(entry.page),
            "url": self._safe_url(entry.page),
            "active": entry is self._active_tab,
        }

    def _active_tab_info(self) -> dict[str, Any] | None:
        entry = self._active_tab
        if entry is None:
            return None
        return {
            "tab_id": entry.tab_id,
            "url": self._safe_url(entry.page),
            "title": self._safe_title(entry.page),
        }

    def drain_new_tabs(self) -> list[dict[str, Any]]:
        """Return tabs discovered since the previous drain and clear the buffer."""

        pending, self._pending_new_tabs = self._pending_new_tabs, []
        return pending

    def tabs(self) -> dict[str, Any]:
        self._sync_tabs()
        if not self._tabs:
            raise FreeModeError("浏览器中没有可用页面；请重新运行 yt-hw free open")
        return {
            "tabs": [self._tab_info(entry) for entry in self._tabs],
            "active_tab_id": self._active_tab.tab_id if self._active_tab is not None else None,
        }

    def switch_tab(self, tab_id: str) -> dict[str, Any]:
        self._sync_tabs()
        if not isinstance(tab_id, str) or _TAB_PATTERN.match(tab_id) is None:
            raise FreeModeError(f"无效的标签页 ID：{tab_id!r}；请先运行 yt-hw free tabs")
        entry = next((item for item in self._tabs if item.tab_id == tab_id), None)
        if entry is None or entry.page.is_closed():
            available = "、".join(item.tab_id for item in self._tabs)
            raise FreeModeError(
                f"找不到标签页 {tab_id}；当前可用：{available or '无'}（请先运行 yt-hw free tabs）"
            )
        self._active_tab = entry
        self._active_frame = None
        self._bump_epoch()
        with contextlib.suppress(Exception):
            entry.page.bring_to_front()
        return {
            "switched": True,
            "tab_id": entry.tab_id,
            "title": self._safe_title(entry.page),
            "url": self._safe_url(entry.page),
        }

    @staticmethod
    def _frame_list(page: Page) -> list[Frame]:
        try:
            frames = list(page.frames)
        except Exception as exc:
            raise FreeModeError("读取页面 frame 列表失败；请重新运行 yt-hw free snapshot") from exc
        main = page.main_frame
        return [main] + [frame for frame in frames if frame is not main]

    def _bump_epoch(self) -> None:
        self._page_epoch += 1
        self._current_refs = set()

    def _assign_frame_ids(self, page: Page) -> list[Frame]:
        frames = self._frame_list(page)
        frames_set = set(frames)
        for frame in list(self._frame_ids):
            if self._frame_pages.get(frame) is page and frame not in frames_set:
                self._frame_ids.pop(frame, None)
                self._frame_pages.pop(frame, None)
        main = page.main_frame
        self._frame_ids[main] = "f0"
        self._frame_pages[main] = page
        for frame in frames:
            if frame is main:
                continue
            if frame not in self._frame_ids:
                self._frame_ids[frame] = f"f{self._next_frame_number}"
                self._frame_pages[frame] = page
                self._next_frame_number += 1
        return frames

    def _frame_id_in(self, frames: list[Frame], frame: Frame) -> str:
        found = self._frame_ids.get(frame)
        if found is not None:
            return found
        for index, candidate in enumerate(frames):
            if candidate is frame:
                return f"f{index}"
        return "f0"

    def _current_frame(self, page: Page) -> Frame:
        if self._active_frame is not None:
            frames = self._frame_list(page)
            if any(candidate is self._active_frame for candidate in frames):
                return self._active_frame
            self._active_frame = None
            self._bump_epoch()
        return page.main_frame

    def _frame_visibility(self, page: Page, frame: Frame) -> tuple[bool, bool]:
        if frame is page.main_frame:
            return True, True
        try:
            handle = frame.frame_element()
            style_visible = bool(
                handle.evaluate(
                    "el => { const style = window.getComputedStyle(el);"
                    " const rect = el.getBoundingClientRect();"
                    " return !!style && style.display !== 'none'"
                    " && style.visibility !== 'hidden' && style.visibility !== 'collapse'"
                    " && rect.width > 0 && rect.height > 0; }"
                )
            )
            box = handle.bounding_box()
        except Exception:
            return False, False
        if not style_visible or box is None:
            return style_visible, False
        viewport = page.viewport_size or {"width": 1280, "height": 900}
        in_viewport = bool(
            box["width"] > 0
            and box["height"] > 0
            and box["x"] < viewport["width"]
            and box["y"] < viewport["height"]
            and box["x"] + box["width"] > 0
            and box["y"] + box["height"] > 0
        )
        return style_visible, in_viewport

    def _frame_entries(self, page: Page) -> list[dict[str, Any]]:
        frames = self._assign_frame_ids(page)
        entries: list[dict[str, Any]] = []
        for frame in frames:
            accessible = True
            try:
                url = frame.url
            except Exception:
                accessible = False
                url = ""
            name = ""
            if accessible:
                try:
                    name = frame.name
                except Exception:
                    name = ""
            visible, in_viewport = (
                self._frame_visibility(page, frame) if accessible else (False, False)
            )
            parent = frame.parent_frame
            parent_id = self._frame_ids.get(parent) if parent is not None else None
            depth = 0
            node = frame
            while node.parent_frame is not None and depth < 16:
                depth += 1
                node = node.parent_frame
            entries.append(
                {
                    "frame_id": self._frame_ids.get(frame, "f0"),
                    "url": url,
                    "name": name,
                    "parent_frame_id": parent_id,
                    "depth": depth,
                    "is_main": frame is page.main_frame,
                    "accessible": accessible,
                    "visible": visible,
                    "in_viewport": in_viewport,
                }
            )
        return entries

    def frames(self) -> dict[str, Any]:
        page = self._page()
        active = self._current_frame(page)
        entries = self._frame_entries(page)
        frames = self._frame_list(page)
        return {
            "frames": entries,
            "active_frame_id": self._frame_id_in(frames, active),
            "tab_id": self._active_tab.tab_id if self._active_tab is not None else None,
        }

    def switch_frame(self, frame_id: str) -> dict[str, Any]:
        page = self._page()
        if not isinstance(frame_id, str) or not frame_id:
            raise FreeModeError(f"无效的 frame ID：{frame_id!r}；请先运行 yt-hw free frames")
        frames = self._assign_frame_ids(page)
        match: Frame | None = None
        if _FRAME_PATTERN.match(frame_id) is not None:
            for frame in frames:
                if self._frame_ids.get(frame) == frame_id:
                    match = frame
                    break
            if match is None:
                raise FreeModeError(
                    f"找不到 frame {frame_id}；请先运行 yt-hw free frames 查看可用 ID"
                )
        else:
            name_matches = [frame for frame in frames if self._safe_frame_name(frame) == frame_id]
            if len(name_matches) > 1:
                raise FreeModeError(
                    f"frame 名称 {frame_id!r} 匹配到多个 frame；请改用 yt-hw free frames 中的 fN ID"
                )
            if len(name_matches) == 1:
                match = name_matches[0]
            else:
                url_matches = [frame for frame in frames if frame_id in self._safe_frame_url(frame)]
                if len(url_matches) > 1:
                    raise FreeModeError(
                        f"frame URL 片段 {frame_id!r} 匹配到多个 frame；"
                        "请改用 yt-hw free frames 中的 fN ID"
                    )
                if len(url_matches) == 1:
                    match = url_matches[0]
            if match is None:
                raise FreeModeError(
                    f"无效的 frame ID / 找不到 frame：{frame_id!r}；"
                    "请先运行 yt-hw free frames 查看可用 ID"
                )
        try:
            frame_url = match.url
        except Exception as exc:
            raise FreeModeError(
                f"无法切换到 frame {frame_id}：frame 不可访问；请重新运行 yt-hw free frames"
            ) from exc
        self._active_frame = match
        self._bump_epoch()
        active_id = self._frame_ids.get(match, frame_id if _FRAME_PATTERN.match(frame_id) else "f0")
        return {
            "switched": True,
            "frame_id": active_id,
            "frame_url": frame_url,
            "tab_id": self._active_tab.tab_id if self._active_tab is not None else None,
        }

    # -- shared action settlement -------------------------------------------------

    def _begin_action(self) -> _ActionBefore:
        page = self._page()
        self._nav_events.clear()
        self._context_new_pages.clear()
        self._sync_tabs()
        frame = self._current_frame(page)
        frames = self._assign_frame_ids(page)
        if self._active_tab is None:
            raise FreeModeError("浏览器中没有可用页面；请重新运行 yt-hw free open")
        return _ActionBefore(
            page=page,
            tab_id=self._active_tab.tab_id,
            url=self._safe_url(page),
            frame=frame,
            frame_id=self._frame_id_in(frames, frame),
            frame_url=self._safe_frame_url(frame),
            epoch=self._page_epoch,
            known_tab_ids=frozenset(entry.tab_id for entry in self._tabs),
            page_frame_count=len(frames),
        )

    def _prepare_new_tab(self, entry: _TabEntry) -> None:
        page = entry.page
        with contextlib.suppress(Exception):
            page.wait_for_load_state(
                "domcontentloaded", timeout=min(max(self._timeout_ms, 500), 2000)
            )
        pending = next(
            (item for item in self._pending_new_tabs if item.get("tab_id") == entry.tab_id),
            None,
        )
        if pending is None:
            pending = {"tab_id": entry.tab_id, "url": self._safe_url(page), "title": ""}
            self._pending_new_tabs.append(pending)
        url = self._safe_url(page)
        if url:
            pending["url"] = url
        title = self._safe_title(page)
        if title:
            pending["title"] = title

    def _settle_frame_navigation(self, before: _ActionBefore) -> None:
        deadline = time.monotonic() + _FRAME_NAV_PROBE_MS / 1000
        page = before.page
        while time.monotonic() < deadline:
            if page.is_closed():
                return
            frames = self._frame_list(page)
            if before.frame not in frames:
                return
            if self._safe_frame_url(before.frame) != before.frame_url:
                return
            if any(p is page and f is before.frame for p, f in self._nav_events):
                return
            with contextlib.suppress(Exception):
                page.wait_for_timeout(50)

    def _find_frame_replacement(
        self,
        page: Page,
        before: _ActionBefore,
        frames: list[Frame],
    ) -> Frame | None:
        """Find a freshly created frame that replaces a detached active iframe."""

        old_name = self._safe_frame_name(before.frame)
        if not old_name:
            return None
        old_depth = 0
        node = before.frame
        with contextlib.suppress(Exception):
            while node.parent_frame is not None and old_depth < 16:
                old_depth += 1
                node = node.parent_frame
        candidates: list[Frame] = []
        for frame in frames:
            if frame is page.main_frame:
                continue
            if self._frame_ids.get(frame) is not None:
                continue
            if self._safe_frame_name(frame) != old_name:
                continue
            depth = 0
            parent = frame.parent_frame
            while parent is not None and depth < 16:
                depth += 1
                parent = parent.parent_frame
            if depth == old_depth:
                candidates.append(frame)
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _finish_action(
        self,
        before: _ActionBefore,
        *,
        settle_ms: int = 0,
        force_navigated: bool = False,
        probe_frame_nav: bool = False,
    ) -> dict[str, Any]:
        page = before.page
        if settle_ms > 0 and not page.is_closed():
            with contextlib.suppress(Exception):
                page.wait_for_timeout(settle_ms)
        with contextlib.suppress(FreeModeError):
            self._sync_tabs()
        if probe_frame_nav and before.frame is not page.main_frame and not page.is_closed():
            self._settle_frame_navigation(before)
        new_entries = [
            entry
            for entry in self._tabs
            if entry.tab_id not in before.known_tab_ids and not entry.page.is_closed()
        ]
        for entry in new_entries:
            self._prepare_new_tab(entry)
        with contextlib.suppress(FreeModeError):
            self._sync_tabs()

        nav_events = [(p, f) for p, f in self._nav_events if p is page]
        top_nav_event = any(f is page.main_frame for p, f in nav_events)
        after_url = self._safe_url(page)
        top_navigated = force_navigated or after_url != before.url or top_nav_event
        if top_navigated and not page.is_closed():
            with contextlib.suppress(Exception):
                page.wait_for_load_state(
                    "domcontentloaded", timeout=min(max(self._timeout_ms, 500), 5000)
                )
            after_url = self._safe_url(page)

        frames = self._frame_list(page)
        frame_reset = False
        remapped = False
        if top_navigated:
            frames_set = set(frames)
            for frame in list(self._frame_ids):
                if self._frame_pages.get(frame) is page and frame not in frames_set:
                    self._frame_ids.pop(frame, None)
                    self._frame_pages.pop(frame, None)
            self._active_frame = None
            frame_reset = before.frame is not page.main_frame
            active_frame = page.main_frame
        elif before.frame is page.main_frame:
            active_frame = page.main_frame
            if self._active_frame is not None:
                active_frame = self._current_frame(page)
        elif before.frame in frames:
            active_frame = before.frame
            self._active_frame = before.frame
        else:
            replacement = self._find_frame_replacement(page, before, frames)
            if replacement is not None:
                self._frame_ids[replacement] = before.frame_id
                self._frame_pages[replacement] = page
                self._active_frame = replacement
                active_frame = replacement
                remapped = True
            else:
                self._active_frame = None
                active_frame = page.main_frame
                frame_reset = True
        frames = self._assign_frame_ids(page)
        nav_events = [(p, f) for p, f in self._nav_events if p is page]
        any_frame_nav = any(f is not page.main_frame for p, f in nav_events)
        if top_navigated:
            any_frame_nav = False
        active_frame_url = self._safe_frame_url(active_frame)
        frame_navigated = False
        if not top_navigated and not frame_reset and active_frame is not page.main_frame:
            active_event = any(f is active_frame for p, f in nav_events)
            before_active_url = before.frame_url
            frame_navigated = (
                active_event
                or active_frame_url != before_active_url
                or (remapped and active_frame_url != before.frame_url)
            )

        new_tab_ids = {entry.tab_id for entry in new_entries}
        new_tabs: list[dict[str, Any]] = [
            pending for pending in self._pending_new_tabs if pending.get("tab_id") in new_tab_ids
        ]

        tab_changed = self._active_tab is not None and self._active_tab.tab_id != before.tab_id
        page_changed = bool(
            top_navigated or frame_reset or frame_navigated or any_frame_nav or tab_changed
        )
        epoch_changed = bool(
            self._page_epoch != before.epoch
            or top_navigated
            or frame_reset
            or frame_navigated
            or any_frame_nav
            or tab_changed
        )
        if epoch_changed and self._page_epoch == before.epoch:
            self._bump_epoch()
        active_info = self._active_tab_info()
        metadata: dict[str, Any] = {
            "url_before": before.url,
            "url_after": after_url,
            "navigated": bool(top_navigated),
            "page_changed": page_changed,
            "new_tabs": new_tabs,
            "active_tab": active_info,
            "active_tab_id": active_info["tab_id"] if active_info is not None else None,
            "active_frame_id": self._frame_id_in(frames, active_frame),
            "frame_count": len(frames),
        }
        if frame_reset:
            metadata["frame_reset"] = True
        if frame_navigated:
            metadata["frame_navigated"] = True
        if self._page_epoch != before.epoch or epoch_changed:
            metadata["refs_hint"] = REFS_HINT
        return metadata

    # -- element references -------------------------------------------------------

    def _prepare_ref(self, ref: str) -> tuple[Frame, Any]:
        if not isinstance(ref, str) or _REF_PATTERN.match(ref) is None:
            raise FreeModeError(f"无效的元素引用：{ref!r}；请先运行 snapshot 获取 eN 引用")
        page = self._page()
        record = self._ref_records.get(ref)
        if record is None:
            raise FreeModeError(
                f"元素 {ref} 不存在或已失效；请重新运行 `yt-hw free snapshot` 获取最新引用"
            )
        if record.epoch != self._page_epoch or record.page is not page:
            raise FreeModeError("页面已变化，请重新运行 `yt-hw free snapshot` 获取最新引用")
        current = self._current_frame(page)
        if record.frame is not current:
            raise FreeModeError("页面已变化，请重新运行 `yt-hw free snapshot` 获取最新引用")
        if ref not in self._current_refs:
            raise FreeModeError(
                f"元素 {ref} 不在当前快照中或已失效；请重新运行 `yt-hw free snapshot` 获取最新引用"
            )
        try:
            detached = record.frame.is_detached()
        except Exception:
            detached = True
        if detached:
            raise FreeModeError(
                f"元素 {ref} 不存在或已失效；请重新运行 `yt-hw free snapshot` 获取最新引用"
            )
        locator = current.locator(f'[data-yt-hw-free-ref="{ref}"]')
        try:
            count = locator.count()
        except Exception as exc:
            raise FreeModeError(
                f"元素 {ref} 不存在或已失效；请重新运行 `yt-hw free snapshot` 获取最新引用"
            ) from exc
        if count < 1:
            raise FreeModeError(
                f"元素 {ref} 不存在或已失效；请重新运行 `yt-hw free snapshot` 获取最新引用"
            )
        return current, locator

    def _locator(self, ref: str) -> Any:
        _, locator = self._prepare_ref(ref)
        return locator

    # -- operations ---------------------------------------------------------------

    def snapshot(
        self,
        *,
        selector: str | None = None,
        grep: str | None = None,
        max_chars: int | None = None,
        max_elements: int | None = None,
    ) -> dict[str, Any]:
        if selector is not None:
            if not isinstance(selector, str) or not selector.strip():
                raise FreeModeError("--selector 不能为空")
            selector = selector.strip()
        if grep is not None:
            if not isinstance(grep, str) or not grep.strip():
                raise FreeModeError("--grep 不能为空")
            grep = grep.strip()
        effective_chars = SNAPSHOT_MAX_CHARS if max_chars is None else max_chars
        if (
            isinstance(effective_chars, bool)
            or not isinstance(effective_chars, int)
            or not SNAPSHOT_MIN_CHARS <= effective_chars <= SNAPSHOT_MAX_CHARS
        ):
            raise FreeModeError(
                f"--max-chars 必须在 {SNAPSHOT_MIN_CHARS} 到 {SNAPSHOT_MAX_CHARS} 之间"
            )
        effective_elements = SNAPSHOT_MAX_ELEMENTS if max_elements is None else max_elements
        if (
            isinstance(effective_elements, bool)
            or not isinstance(effective_elements, int)
            or not SNAPSHOT_MIN_ELEMENTS <= effective_elements <= SNAPSHOT_MAX_ELEMENTS
        ):
            raise FreeModeError(
                f"--max-elements 必须在 {SNAPSHOT_MIN_ELEMENTS} 到 {SNAPSHOT_MAX_ELEMENTS} 之间"
            )
        page = self._page()
        frame = self._current_frame(page)
        ref_start = self._next_ref_number
        options = {
            "selector": selector,
            "grep": grep,
            "max_chars": effective_chars,
            "max_elements": effective_elements,
            "ref_start": ref_start,
        }
        raw: Any = frame.evaluate(SNAPSHOT_JS, options)
        if not isinstance(raw, dict):
            raise FreeModeError("读取页面快照失败：页面返回了无法识别的结构")
        if raw.get("error") == "invalid_selector":
            raise FreeModeError("--selector 不是有效的 CSS 选择器")
        if raw.get("error") == "selector_not_found":
            raise FreeModeError("--selector 没有匹配到任何元素")
        if raw.get("error"):
            raise FreeModeError("读取页面快照失败：页面返回了无法识别的结构")
        raw_elements = raw.get("elements")
        elements = raw_elements if isinstance(raw_elements, list) else []
        refs_seen: list[str] = []
        highest_ref = ref_start - 1
        for element in elements:
            if not isinstance(element, dict):
                continue
            ref_value = element.get("ref")
            if isinstance(ref_value, str) and _REF_PATTERN.match(ref_value) is not None:
                refs_seen.append(ref_value)
                highest_ref = max(highest_ref, int(ref_value[1:]))
        if refs_seen:
            self._next_ref_number = max(ref_start + len(refs_seen), highest_ref + 1)
        self._current_refs = set(refs_seen)
        for ref_value in refs_seen:
            self._ref_records[ref_value] = _RefRecord(self._page_epoch, page, frame)
        frames = self._assign_frame_ids(page)
        active_tab_id = self._active_tab.tab_id if self._active_tab is not None else None
        frame_visible, frame_in_viewport = self._frame_visibility(page, frame)
        attention: list[dict[str, Any]] = []
        if frame is page.main_frame or (frame_visible and frame_in_viewport):
            raw_attention = raw.get("attention")
            if isinstance(raw_attention, list):
                seen_kinds: set[str] = set()
                for entry in raw_attention:
                    if not isinstance(entry, dict):
                        continue
                    kind = entry.get("kind")
                    if (
                        not isinstance(kind, str)
                        or kind not in _ATTENTION_MESSAGES
                        or kind in seen_kinds
                    ):
                        continue
                    raw_evidence = entry.get("evidence")
                    evidence = (
                        [item[:120] for item in raw_evidence if isinstance(item, str)][:4]
                        if isinstance(raw_evidence, list)
                        else []
                    )
                    attention.append(
                        {
                            "kind": kind,
                            "message": _ATTENTION_MESSAGES[kind],
                            "evidence": evidence,
                        }
                    )
                    seen_kinds.add(kind)
        raw_ready_state = raw.get("ready_state")
        ready = bool(raw.get("ready"))
        ready_state = (
            raw_ready_state
            if isinstance(raw_ready_state, str) and raw_ready_state
            else ("complete" if ready else "loading")
        )
        loading = bool(raw.get("loading"))
        raw_canvas_count = raw.get("canvas_count")
        canvas_count = (
            raw_canvas_count
            if isinstance(raw_canvas_count, int) and not isinstance(raw_canvas_count, bool)
            else 0
        )
        canvas_detected = bool(raw.get("canvas_detected")) or canvas_count > 0
        result: dict[str, Any] = {
            "url": page.url,
            "tab_id": active_tab_id,
            "frame_id": self._frame_id_in(frames, frame),
            "frame_url": self._safe_frame_url(frame),
            "frame_count": len(frames),
            "frame_visible": frame_visible,
            "frame_in_viewport": frame_in_viewport,
            "title": str(raw.get("title") or ""),
            "text": str(raw.get("text") or ""),
            "text_truncated": bool(raw.get("text_truncated")),
            "elements": elements,
            "elements_truncated": bool(raw.get("elements_truncated")),
            "ready": ready,
            "ready_state": ready_state,
            "document_state": ready_state,
            "loading": loading,
            "canvas_count": canvas_count,
            "canvas_detected": canvas_detected,
            "filters": {
                "selector": selector,
                "grep": grep,
                "max_chars": effective_chars,
                "max_elements": effective_elements,
            },
        }
        if not ready:
            result["ready_hint"] = READY_HINT.format(state=ready_state)
        if canvas_detected:
            result["canvas_hint"] = CANVAS_HINT
        if grep is not None:
            grep_matches = raw.get("grep_matches")
            result["grep_matches"] = (
                grep_matches
                if isinstance(grep_matches, int) and not isinstance(grep_matches, bool)
                else 0
            )
            raw_hits = raw.get("text_hits")
            result["text_hits"] = raw_hits if isinstance(raw_hits, list) else []
            result["grep_hint"] = str(raw.get("grep_hint") or "")
        if attention:
            result["needs_human"] = True
            result["attention"] = attention
            result["attention_hint"] = ATTENTION_HINT
        return result

    def shot(self, *, full_page: bool = False) -> dict[str, Any]:
        page = self._page()
        data = page.screenshot(type="png", full_page=full_page, timeout=self._timeout_ms)
        digest = hashlib.sha256(data).hexdigest()
        directory = self._session_dir / "screenshots"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{digest}.png"
        if not target.exists():
            temporary = target.with_name(f".{digest}.{os.getpid()}.tmp")
            temporary.write_bytes(data)
            os.replace(temporary, target)
        return {
            "path": str(target.resolve()),
            "sha256": digest,
            "bytes": len(data),
            "full_page": full_page,
            "url": page.url,
        }

    def _click_text(
        self,
        before: _ActionBefore,
        text: str,
        *,
        button: str,
        count: int,
    ) -> dict[str, Any]:
        needle = text.strip()
        if not needle:
            raise FreeModeError("--text 不能为空")
        try:
            raw: Any = before.frame.evaluate(CLICK_TEXT_JS, {"text": needle})
        except Exception as exc:
            raise FreeModeError(f"查找可点击文本失败：{exc}") from exc
        if not isinstance(raw, dict):
            raise FreeModeError("查找可点击文本失败：页面返回了无法识别的结构")
        if raw.get("error"):
            raise FreeModeError("查找可点击文本失败：页面结构无法解析")
        if not raw.get("found"):
            if raw.get("disabled") is True:
                raise FreeModeError(
                    f"文本「{needle}」对应的可点击元素当前不可用（disabled）；"
                    "请重新运行 `yt-hw free snapshot` 确认页面状态。"
                )
            if raw.get("text_present") is True:
                raise FreeModeError(
                    f"找到文本「{needle}」，但它不在可点击元素或卡片中，不可点击；"
                    "请先运行 `yt-hw free shot` 查看页面，再改用 "
                    "`yt-hw free click --x X --y Y` 按坐标点击，或检查内容是否在 iframe 中"
                    "（`yt-hw free frames`）。"
                )
            raise FreeModeError(
                f"未找到文本「{needle}」对应的可点击元素；"
                "请先运行 `yt-hw free snapshot` 或 `yt-hw free snapshot --grep …` 核对页面文本。"
            )
        locator = before.frame.locator(f'[{_TEXT_TARGET_ATTR}="1"]')
        locator.click(
            button=cast(_ReadClick, button),
            click_count=count,
            timeout=self._timeout_ms,
        )
        metadata = self._finish_action(
            before,
            settle_ms=_PAGE_EVENT_WAIT_MS,
            probe_frame_nav=True,
        )
        payload: dict[str, Any] = {
            "clicked": True,
            "text": needle,
            "target_name": str(raw.get("name") or ""),
            "target_role": str(raw.get("role") or ""),
        }
        if isinstance(raw.get("kind"), str) and raw["kind"]:
            payload["target_kind"] = raw["kind"]
        payload.update(metadata)
        return payload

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
        if button not in {"left", "right", "middle"}:
            raise FreeModeError("--button 只能是 left、right 或 middle")
        if count < 1 or count > 3:
            raise FreeModeError("--count 必须在 1 到 3 之间")
        if text is not None:
            if ref is not None or x is not None or y is not None:
                raise FreeModeError("click 只能二选一：--text，或 --ref/--x/--y")
            if not isinstance(text, str) or not text.strip():
                raise FreeModeError("--text 不能为空")
        if ref is not None and (x is not None or y is not None):
            raise FreeModeError("click 只能二选一：--ref，或同时给出 --x 与 --y")
        if text is None and ref is None and (x is None or y is None):
            raise FreeModeError("click 需要 --ref、--text，或同时给出 --x 与 --y")
        if (x is not None and x < 0) or (y is not None and y < 0):
            raise FreeModeError("--x 与 --y 不能为负数")

        before = self._begin_action()
        if text is not None:
            return self._click_text(before, text, button=button, count=count)
        if ref is not None:
            _, locator = self._prepare_ref(ref)
            locator.click(
                button=cast(_ReadClick, button),
                click_count=count,
                timeout=self._timeout_ms,
            )
            metadata = self._finish_action(
                before,
                settle_ms=_PAGE_EVENT_WAIT_MS,
                probe_frame_nav=True,
            )
            payload: dict[str, Any] = {"clicked": True, "ref": ref}
            payload.update(metadata)
            return payload
        assert x is not None and y is not None
        before.page.mouse.click(x, y, button=cast(_ReadClick, button), click_count=count)
        metadata = self._finish_action(
            before,
            settle_ms=_PAGE_EVENT_WAIT_MS,
            probe_frame_nav=True,
        )
        payload = {"clicked": True, "x": x, "y": y}
        payload.update(metadata)
        return payload

    def fill(self, ref: str, text: str) -> dict[str, Any]:
        before = self._begin_action()
        _, locator = self._prepare_ref(ref)
        locator.fill(text, timeout=self._timeout_ms)
        metadata = self._finish_action(before)
        payload: dict[str, Any] = {"filled": True, "ref": ref, "text_length": len(text)}
        payload.update(metadata)
        return payload

    def type_text(self, ref: str, text: str) -> dict[str, Any]:
        before = self._begin_action()
        _, locator = self._prepare_ref(ref)
        locator.press_sequentially(text, timeout=self._timeout_ms)
        metadata = self._finish_action(before)
        payload: dict[str, Any] = {"typed": True, "ref": ref, "text_length": len(text)}
        payload.update(metadata)
        return payload

    def press(self, key: str, *, ref: str | None = None) -> dict[str, Any]:
        if not key:
            raise FreeModeError("--key 不能为空")
        before = self._begin_action()
        if ref is not None:
            _, locator = self._prepare_ref(ref)
            locator.press(key, timeout=self._timeout_ms)
        else:
            before.page.keyboard.press(key)
        metadata = self._finish_action(
            before,
            settle_ms=_PAGE_EVENT_WAIT_MS,
            probe_frame_nav=True,
        )
        payload: dict[str, Any] = {"pressed": True, "key": key, "ref": ref}
        payload.update(metadata)
        return payload

    def scroll(
        self,
        *,
        direction: str,
        amount: int,
        ref: str | None = None,
    ) -> dict[str, Any]:
        if direction not in {"up", "down", "left", "right"}:
            raise FreeModeError("--direction 只能是 up、down、left 或 right")
        if amount < 1 or amount > MAX_SCROLL_PIXELS:
            raise FreeModeError(f"--amount 必须在 1 到 {MAX_SCROLL_PIXELS} 之间")
        before = self._begin_action()
        page = before.page
        frame = before.frame
        dx = amount if direction == "right" else -amount if direction == "left" else 0
        dy = amount if direction == "down" else -amount if direction == "up" else 0
        if ref is not None:
            _, locator = self._prepare_ref(ref)
            locator.evaluate(
                "(el, delta) => el.scrollBy(delta[0], delta[1])",
                [dx, dy],
            )
        elif frame is not page.main_frame:
            frame.evaluate("(delta) => window.scrollBy(delta[0], delta[1])", [dx, dy])
        else:
            viewport = page.viewport_size or {"width": 1280, "height": 900}
            page.mouse.move(viewport["width"] / 2, viewport["height"] / 2)
            page.mouse.wheel(dx, dy)
        metadata = self._finish_action(before)
        payload: dict[str, Any] = {
            "scrolled": True,
            "direction": direction,
            "amount": amount,
            "ref": ref,
        }
        payload.update(metadata)
        return payload

    def _wait_for_ready(self, frame: Frame, timeout: int) -> tuple[bool, str]:
        try:
            frame.wait_for_function(PAGE_READY_JS, timeout=timeout)
            state: Any = frame.evaluate(PAGE_STATE_JS)
        except PlaywrightTimeoutError as exc:
            raise FreeModeError(
                f"等待页面就绪超时（{timeout} ms）；"
                "请重新运行 `yt-hw free snapshot` 查看页面加载状态。"
            ) from exc
        if not isinstance(state, dict):
            raise FreeModeError("读取页面就绪状态失败：页面返回了无法识别的结构")
        return bool(state.get("ready")), str(state.get("ready_state") or "")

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
        ready_condition = ready is True
        provided = [
            text is not None,
            selector is not None,
            url is not None,
            ms is not None,
            ready_condition,
        ]
        if sum(provided) != 1:
            raise FreeModeError("wait 需要且只能给出 --ready、--text、--selector、--url、--ms 之一")
        timeout = self._timeout_ms if timeout_ms is None else timeout_ms
        if timeout < 100 or timeout > MAX_WAIT_MS:
            raise FreeModeError(f"--timeout-ms 必须在 100 到 {MAX_WAIT_MS} 之间")
        if ms is not None and (ms < 0 or ms > MAX_WAIT_MS):
            raise FreeModeError(f"--ms 必须在 0 到 {MAX_WAIT_MS} 之间")
        before = self._begin_action()
        page = before.page
        frame = before.frame
        extra: dict[str, Any] = {}
        if ready_condition:
            condition = "ready"
            try:
                ready_now, ready_state = self._wait_for_ready(frame, timeout)
            except PlaywrightTimeoutError as exc:
                raise FreeModeError(
                    f"等待页面就绪超时（{timeout} ms）；请重新运行 `yt-hw free snapshot`。"
                ) from exc
            extra = {"matched": True, "ready": ready_now, "ready_state": ready_state}
        elif ms is not None:
            condition = "time"
            page.wait_for_timeout(ms)
            extra = {"ms": ms, "matched": True}
        elif selector is not None:
            condition = "selector"
            try:
                frame.locator(selector).first.wait_for(state="visible", timeout=timeout)
            except PlaywrightTimeoutError as exc:
                raise FreeModeError(
                    f"等待元素 {selector!r} 超时（{timeout} ms）；"
                    "请重新运行 `yt-hw free snapshot` 确认页面内容。"
                ) from exc
            extra = {"matched": selector}
        elif text is not None:
            condition = "text"
            try:
                frame.wait_for_function(
                    "(needle) => !!document.body && "
                    "(document.body.innerText || '').includes(needle)",
                    arg=text,
                    timeout=timeout,
                )
            except PlaywrightTimeoutError as exc:
                raise FreeModeError(
                    f"等待文本 {text!r} 超时（{timeout} ms）；"
                    "请重新运行 `yt-hw free snapshot` 确认页面内容。"
                ) from exc
            extra = {"text_length": len(text), "matched": text}
        else:
            condition = "url"
            assert url is not None
            deadline = time.monotonic() + timeout / 1000
            while url not in page.url:
                if time.monotonic() >= deadline:
                    raise FreeModeError(
                        f"等待 URL 包含 {url!r} 超时（{timeout} ms）；当前 URL：{page.url}"
                    )
                page.wait_for_timeout(100)
            extra = {"matched": url}
        metadata = self._finish_action(before)
        payload: dict[str, Any] = {"waited": True, "condition": condition, **extra}
        payload.update(metadata)
        return payload

    def goto(self, url: str) -> dict[str, Any]:
        candidate = url.strip()
        try:
            parts = urlsplit(candidate)
        except ValueError as exc:
            raise FreeModeError("goto 的 URL 无法解析") from exc
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise FreeModeError("goto 只接受 http/https URL")
        before = self._begin_action()
        page = before.page
        page.goto(
            candidate,
            wait_until="domcontentloaded",
            timeout=max(self._timeout_ms * 3, 30_000),
        )
        metadata = self._finish_action(before, force_navigated=True)
        payload: dict[str, Any] = {
            "navigated": True,
            "url": self._safe_url(page),
            "title": self._safe_title(page),
            **metadata,
        }
        return payload

    def evaluate(self, script: str) -> dict[str, Any]:
        if not isinstance(script, str) or not script.strip():
            raise FreeModeError("--script 不能为空")
        before = self._begin_action()
        frame = before.frame
        result: Any = frame.evaluate(script)
        try:
            json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise FreeModeError("eval 的返回值不是可序列化为 JSON 的值") from exc
        metadata = self._finish_action(before, probe_frame_nav=True)
        payload: dict[str, Any] = {"result": result}
        payload.update(metadata)
        return payload
