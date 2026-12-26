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

from yt_hw.domain.errors import FreeModeError

ACTION_TIMEOUT_MS = 10_000
MAX_WAIT_MS = 120_000
MAX_SCROLL_PIXELS = 20_000

_ClickButton = Literal["left", "right", "middle"]
_REF_PATTERN = re.compile(r"^e[1-9][0-9]*$")
_TAB_PATTERN = re.compile(r"^t[1-9][0-9]*$")
_FRAME_PATTERN = re.compile(r"^f[0-9]+$")
_PAGE_EVENT_WAIT_MS = 100

_SNAPSHOT_JS = r"""
() => {
  const refAttr = 'data-yt-hw-free-ref';
  const maxElements = 300;
  const maxText = 12000;
  const maxName = 200;
  const maxAncestorName = 160;
  const norm = (value) => (value || '').replace(/\s+/g, ' ').trim();
  document.querySelectorAll('[' + refAttr + ']').forEach((el) => el.removeAttribute(refAttr));
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden'
        || style.visibility === 'collapse') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const labelText = (el) => {
    if (el.labels && el.labels.length) return norm(el.labels[0].innerText);
    if (el.id) {
      const labels = document.querySelectorAll('label[for]');
      for (const label of labels) {
        if (label.getAttribute('for') === el.id) return norm(label.innerText);
      }
    }
    const closest = typeof el.closest === 'function' ? el.closest('label') : null;
    return closest ? norm(closest.innerText) : '';
  };
  const ownName = (el) => {
    const aria = norm(el.getAttribute('aria-label'));
    if (aria) return aria;
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((node) => norm(node.innerText));
      const joined = norm(parts.join(' '));
      if (joined) return joined;
    }
    const labelled = labelText(el);
    if (labelled) return labelled;
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      const placeholder = norm(el.getAttribute('placeholder'));
      if (placeholder) return placeholder;
      const title = norm(el.getAttribute('title'));
      if (title) return title;
      if (tag === 'input' && ['button', 'submit', 'reset'].includes(el.type)) {
        return norm(el.value);
      }
      return norm(el.getAttribute('name'));
    }
    const text = norm(el.innerText);
    if (text) return text;
    const title = norm(el.getAttribute('title'));
    if (title) return title;
    return norm(el.getAttribute('alt'));
  };
  const ancestorText = (el) => {
    let node = el.parentElement;
    let steps = 0;
    while (node && node !== document.body && node !== document.documentElement && steps < 6) {
      if (isVisible(node)) {
        const text = norm(node.innerText);
        if (text && text.length <= maxAncestorName) return text;
      }
      node = node.parentElement;
      steps += 1;
    }
    return '';
  };
  const roleOf = (el) => {
    const explicit = (el.getAttribute('role') || '').trim().split(/\s+/)[0];
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return el.hasAttribute('href') ? 'link' : 'generic';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset', 'image'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'file') return 'file';
      if (type === 'range') return 'slider';
      if (type === 'number') return 'spinbutton';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return 'generic';
  };
  const accessibleName = (el) => {
    const own = ownName(el);
    if (own) return own;
    const role = roleOf(el);
    const tag = el.tagName.toLowerCase();
    const fallbackRoles = ['button', 'link', 'tab', 'menuitem', 'option', 'checkbox', 'radio',
      'switch', 'clickable'];
    if (tag === 'button' || fallbackRoles.includes(role)) return ancestorText(el);
    return '';
  };
  const interactiveSelector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select', 'summary',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]', '[role="tab"]',
    '[role="menuitem"]', '[role="option"]', '[role="switch"]', '[role="textbox"]',
    '[role="searchbox"]', '[role="combobox"]', '[role="slider"]', '[role="spinbutton"]',
    '[contenteditable="true"]', '[contenteditable=""]',
    '[tabindex]:not([tabindex="-1"])', '[onclick]', '[aria-controls]', '[aria-selected]',
    '[aria-expanded]', '[aria-haspopup]',
  ].join(',');
  const isPointerClickable = (el) => {
    const tag = el.tagName.toLowerCase();
    if (['html', 'body', 'script', 'style', 'noscript', 'option', 'optgroup'].includes(tag)) {
      return false;
    }
    if (!isVisible(el)) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.cursor !== 'pointer') return false;
    const parent = el.parentElement;
    if (parent) {
      const parentStyle = window.getComputedStyle(parent);
      if (parentStyle && parentStyle.cursor === 'pointer') return false;
    }
    if (el.querySelector(interactiveSelector)) return false;
    const text = norm(el.innerText);
    if (!text || text.length > maxAncestorName) return false;
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (vw > 0 && vh > 0 && rect.width > vw * 0.98 && rect.height > vh * 0.6) return false;
    return true;
  };
  const baseNodes = Array.from(document.querySelectorAll(interactiveSelector));
  const baseSet = new Set(baseNodes);
  const allNodes = document.body ? Array.from(document.body.querySelectorAll('*')) : [];
  const seen = new Set();
  const elements = [];
  let elementsTruncated = false;
  for (const el of allNodes) {
    const isBase = baseSet.has(el);
    if (!isBase && !isPointerClickable(el)) continue;
    if (seen.has(el)) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    let role = roleOf(el);
    if (role === 'hidden') continue;
    if (!isBase && role === 'generic') role = 'clickable';
    if (role === 'generic' && (el.hasAttribute('aria-selected') || el.hasAttribute('aria-expanded')
        || el.hasAttribute('aria-controls') || el.hasAttribute('aria-haspopup'))) {
      role = 'clickable';
    }
    if (elements.length >= maxElements) { elementsTruncated = true; break; }
    const ref = 'e' + (elements.length + 1);
    el.setAttribute(refAttr, ref);
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const item = { ref: ref, role: role, name: accessibleName(el).slice(0, maxName) };
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      if (type !== 'checkbox' && type !== 'radio') {
        if (type !== 'password' && type !== 'file') {
          item.value = String(el.value || '').slice(0, 500);
        }
      }
      if (type === 'checkbox' || type === 'radio') item.checked = Boolean(el.checked);
    }
    if (el.disabled === true || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
    if (tag === 'a') {
      const href = el.getAttribute('href');
      if (href && !/^javascript:/i.test(href)) item.href = href.slice(0, 500);
    }
    if (el.getAttribute('aria-selected') === 'true'
        || (el.hasAttribute('aria-current') && el.getAttribute('aria-current') !== 'false')) {
      item.selected = true;
    }
    const expanded = el.getAttribute('aria-expanded');
    if (expanded === 'true' || expanded === 'false') item.expanded = expanded === 'true';
    elements.push(item);
  }
  const bodyText = document.body ? document.body.innerText || '' : '';
  return {
    url: location.href,
    title: document.title || '',
    text: bodyText.slice(0, maxText),
    text_truncated: bodyText.length > maxText,
    elements: elements,
    elements_truncated: elementsTruncated,
  };
}
"""


@dataclass(slots=True)
class _TabEntry:
    tab_id: str
    page: Page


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
            if self._tabs_initialized:
                self._pending_new_tabs.append(
                    {
                        "tab_id": entry.tab_id,
                        "url": self._safe_url(page),
                        # Reading title can wait for a still-loading popup; tabs()
                        # fills it in later when the caller explicitly asks.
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

    @staticmethod
    def _frame_id_in(frames: list[Frame], frame: Frame) -> str:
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
        return page.main_frame

    @staticmethod
    def _safe_frame_url(frame: Frame) -> str:
        try:
            return frame.url
        except Exception:
            return ""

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
        frames = self._frame_list(page)
        entries: list[dict[str, Any]] = []
        for index, frame in enumerate(frames):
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
            parent_id = None
            if parent is not None:
                for parent_index, candidate in enumerate(frames):
                    if candidate is parent:
                        parent_id = f"f{parent_index}"
                        break
            entries.append(
                {
                    "frame_id": f"f{index}",
                    "url": url,
                    "name": name,
                    "parent_frame_id": parent_id,
                    "is_main": index == 0,
                    "accessible": accessible,
                    "visible": visible,
                    "in_viewport": in_viewport,
                }
            )
        return entries

    def frames(self) -> dict[str, Any]:
        page = self._page()
        entries = self._frame_entries(page)
        active = self._current_frame(page)
        frames = self._frame_list(page)
        return {
            "frames": entries,
            "active_frame_id": self._frame_id_in(frames, active),
            "tab_id": self._active_tab.tab_id if self._active_tab is not None else None,
        }

    def switch_frame(self, frame_id: str) -> dict[str, Any]:
        page = self._page()
        if not isinstance(frame_id, str) or _FRAME_PATTERN.match(frame_id) is None:
            raise FreeModeError(f"无效的 frame ID：{frame_id!r}；请先运行 yt-hw free frames")
        frames = self._frame_list(page)
        for index, frame in enumerate(frames):
            if f"f{index}" != frame_id:
                continue
            try:
                frame_url = frame.url
            except Exception as exc:
                raise FreeModeError(
                    f"无法切换到 frame {frame_id}：frame 不可访问；请重新运行 yt-hw free frames"
                ) from exc
            self._active_frame = frame
            return {
                "switched": True,
                "frame_id": frame_id,
                "frame_url": frame_url,
                "tab_id": self._active_tab.tab_id if self._active_tab is not None else None,
            }
        raise FreeModeError(f"找不到 frame {frame_id}；请先运行 yt-hw free frames 查看可用 ID")

    def _settle_pages(self, *, wait_ms: int = 0) -> None:
        try:
            page = self._page()
            if wait_ms > 0:
                page.wait_for_timeout(wait_ms)
        except Exception:
            pass
        with contextlib.suppress(FreeModeError):
            self._sync_tabs()

    def _locator(self, ref: str) -> Any:
        if not isinstance(ref, str) or _REF_PATTERN.match(ref) is None:
            raise FreeModeError(f"无效的元素引用：{ref!r}；请先运行 snapshot 获取 eN 引用")
        page = self._page()
        frame = self._current_frame(page)
        return frame.locator(f'[data-yt-hw-free-ref="{ref}"]')

    def snapshot(self) -> dict[str, Any]:
        page = self._page()
        frame = self._current_frame(page)
        raw: Any = frame.evaluate(_SNAPSHOT_JS)
        if not isinstance(raw, dict):
            raise FreeModeError("读取页面快照失败：页面返回了无法识别的结构")
        raw_elements = raw.get("elements")
        elements = raw_elements if isinstance(raw_elements, list) else []
        frames = self._frame_list(page)
        active_tab_id = self._active_tab.tab_id if self._active_tab is not None else None
        return {
            "url": page.url,
            "tab_id": active_tab_id,
            "frame_id": self._frame_id_in(frames, frame),
            "frame_url": self._safe_frame_url(frame),
            "frame_count": len(frames),
            "title": str(raw.get("title") or ""),
            "text": str(raw.get("text") or ""),
            "text_truncated": bool(raw.get("text_truncated")),
            "elements": elements,
            "elements_truncated": bool(raw.get("elements_truncated")),
        }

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

    def click(
        self,
        *,
        ref: str | None = None,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        count: int = 1,
    ) -> dict[str, Any]:
        page = self._page()
        if button not in {"left", "right", "middle"}:
            raise FreeModeError("--button 只能是 left、right 或 middle")
        if count < 1 or count > 3:
            raise FreeModeError("--count 必须在 1 到 3 之间")
        if ref is not None:
            if x is not None or y is not None:
                raise FreeModeError("click 只能二选一：--ref，或同时给出 --x 与 --y")
            self._locator(ref).click(
                button=cast(_ClickButton, button),
                click_count=count,
                timeout=self._timeout_ms,
            )
            self._settle_pages(wait_ms=_PAGE_EVENT_WAIT_MS)
            return {"clicked": True, "ref": ref}
        if x is None or y is None:
            raise FreeModeError("click 需要 --ref，或同时给出 --x 与 --y")
        if x < 0 or y < 0:
            raise FreeModeError("--x 与 --y 不能为负数")
        page.mouse.click(x, y, button=cast(_ClickButton, button), click_count=count)
        self._settle_pages(wait_ms=_PAGE_EVENT_WAIT_MS)
        return {"clicked": True, "x": x, "y": y}

    def fill(self, ref: str, text: str) -> dict[str, Any]:
        self._locator(ref).fill(text, timeout=self._timeout_ms)
        return {"filled": True, "ref": ref, "text_length": len(text)}

    def type_text(self, ref: str, text: str) -> dict[str, Any]:
        self._locator(ref).press_sequentially(text, timeout=self._timeout_ms)
        return {"typed": True, "ref": ref, "text_length": len(text)}

    def press(self, key: str, *, ref: str | None = None) -> dict[str, Any]:
        page = self._page()
        if not key:
            raise FreeModeError("--key 不能为空")
        if ref is not None:
            self._locator(ref).press(key, timeout=self._timeout_ms)
        else:
            page.keyboard.press(key)
        self._settle_pages(wait_ms=_PAGE_EVENT_WAIT_MS)
        return {"pressed": True, "key": key, "ref": ref}

    def scroll(
        self,
        *,
        direction: str,
        amount: int,
        ref: str | None = None,
    ) -> dict[str, Any]:
        page = self._page()
        frame = self._current_frame(page)
        if direction not in {"up", "down", "left", "right"}:
            raise FreeModeError("--direction 只能是 up、down、left 或 right")
        if amount < 1 or amount > MAX_SCROLL_PIXELS:
            raise FreeModeError(f"--amount 必须在 1 到 {MAX_SCROLL_PIXELS} 之间")
        dx = amount if direction == "right" else -amount if direction == "left" else 0
        dy = amount if direction == "down" else -amount if direction == "up" else 0
        if ref is not None:
            self._locator(ref).evaluate(
                "(el, delta) => el.scrollBy(delta[0], delta[1])",
                [dx, dy],
            )
        elif frame is not page.main_frame:
            frame.evaluate("(delta) => window.scrollBy(delta[0], delta[1])", [dx, dy])
        else:
            viewport = page.viewport_size or {"width": 1280, "height": 900}
            page.mouse.move(viewport["width"] / 2, viewport["height"] / 2)
            page.mouse.wheel(dx, dy)
        return {"scrolled": True, "direction": direction, "amount": amount, "ref": ref}

    def wait(
        self,
        *,
        text: str | None = None,
        selector: str | None = None,
        url: str | None = None,
        ms: int | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        page = self._page()
        frame = self._current_frame(page)
        provided = [value is not None for value in (text, selector, url, ms)]
        if sum(provided) != 1:
            raise FreeModeError("wait 需要且只能给出 --text、--selector、--url、--ms 之一")
        timeout = self._timeout_ms if timeout_ms is None else timeout_ms
        if timeout < 100 or timeout > MAX_WAIT_MS:
            raise FreeModeError(f"--timeout-ms 必须在 100 到 {MAX_WAIT_MS} 之间")
        if ms is not None:
            if ms < 0 or ms > MAX_WAIT_MS:
                raise FreeModeError(f"--ms 必须在 0 到 {MAX_WAIT_MS} 之间")
            page.wait_for_timeout(ms)
            return {"waited": True, "condition": "time", "ms": ms}
        if selector is not None:
            frame.locator(selector).first.wait_for(state="visible", timeout=timeout)
            return {"waited": True, "condition": "selector"}
        if text is not None:
            frame.wait_for_function(
                "(needle) => !!document.body && (document.body.innerText || '').includes(needle)",
                arg=text,
                timeout=timeout,
            )
            return {"waited": True, "condition": "text", "text_length": len(text)}
        assert url is not None
        deadline = time.monotonic() + timeout / 1000
        while url not in page.url:
            if time.monotonic() >= deadline:
                raise FreeModeError(
                    f"等待 URL 包含 {url!r} 超时（{timeout} ms）；当前 URL：{page.url}"
                )
            page.wait_for_timeout(100)
        return {"waited": True, "condition": "url"}

    def goto(self, url: str) -> dict[str, Any]:
        page = self._page()
        candidate = url.strip()
        try:
            parts = urlsplit(candidate)
        except ValueError as exc:
            raise FreeModeError("goto 的 URL 无法解析") from exc
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise FreeModeError("goto 只接受 http/https URL")
        page.goto(
            candidate,
            wait_until="domcontentloaded",
            timeout=max(self._timeout_ms * 3, 30_000),
        )
        self._active_frame = None
        return {"navigated": True, "url": page.url, "title": page.title()}

    def evaluate(self, script: str) -> dict[str, Any]:
        page = self._page()
        frame = self._current_frame(page)
        if not isinstance(script, str) or not script.strip():
            raise FreeModeError("--script 不能为空")
        result: Any = frame.evaluate(script)
        try:
            json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise FreeModeError("eval 的返回值不是可序列化为 JSON 的值") from exc
        self._settle_pages()
        return {"result": result}
