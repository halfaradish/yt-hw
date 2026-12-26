"""Generic page primitives for free mode, built on Playwright.

Nothing in this module knows about Yuketang, homework, submissions or policy.
It only observes and acts on the current page of a browser context. Callers are
responsible for using it within the user's authorization.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page

from yt_hw.domain.errors import FreeModeError

ACTION_TIMEOUT_MS = 10_000
MAX_WAIT_MS = 120_000
MAX_SCROLL_PIXELS = 20_000

_ClickButton = Literal["left", "right", "middle"]
_REF_PATTERN = re.compile(r"^e[1-9][0-9]*$")

_SNAPSHOT_JS = r"""
() => {
  const refAttr = 'data-yt-hw-free-ref';
  const maxElements = 300;
  const maxText = 12000;
  const maxName = 200;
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
  const accessibleName = (el) => {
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
  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select', 'summary',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]', '[role="tab"]',
    '[role="menuitem"]', '[role="option"]', '[role="switch"]', '[role="textbox"]',
    '[role="searchbox"]', '[role="combobox"]', '[role="slider"]', '[role="spinbutton"]',
    '[contenteditable="true"]', '[contenteditable=""]',
    '[tabindex]:not([tabindex="-1"])', '[onclick]',
  ].join(',');
  const seen = new Set();
  const elements = [];
  let elementsTruncated = false;
  for (const el of Array.from(document.querySelectorAll(selector))) {
    if (seen.has(el)) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    const role = roleOf(el);
    if (role === 'hidden') continue;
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


class FreeBrowserDriver:
    """Page-agnostic operations over the active page of one browser context."""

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

    def _page(self) -> Page:
        try:
            pages = [page for page in self._context.pages if not page.is_closed()]
        except Exception as exc:  # Playwright raises when the context is gone
            raise FreeModeError("浏览器会话已关闭；请重新运行 yt-hw free open") from exc
        if not pages:
            raise FreeModeError("浏览器中没有可用页面；请重新运行 yt-hw free open")
        return pages[-1]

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

    def _locator(self, page: Page, ref: str) -> Any:
        if not isinstance(ref, str) or _REF_PATTERN.match(ref) is None:
            raise FreeModeError(f"无效的元素引用：{ref!r}；请先运行 snapshot 获取 eN 引用")
        return page.locator(f'[data-yt-hw-free-ref="{ref}"]')

    def snapshot(self) -> dict[str, Any]:
        page = self._page()
        raw: Any = page.evaluate(_SNAPSHOT_JS)
        if not isinstance(raw, dict):
            raise FreeModeError("读取页面快照失败：页面返回了无法识别的结构")
        raw_elements = raw.get("elements")
        elements = raw_elements if isinstance(raw_elements, list) else []
        return {
            "url": page.url,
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
            self._locator(page, ref).click(
                button=cast(_ClickButton, button),
                click_count=count,
                timeout=self._timeout_ms,
            )
            return {"clicked": True, "ref": ref}
        if x is None or y is None:
            raise FreeModeError("click 需要 --ref，或同时给出 --x 与 --y")
        if x < 0 or y < 0:
            raise FreeModeError("--x 与 --y 不能为负数")
        page.mouse.click(x, y, button=cast(_ClickButton, button), click_count=count)
        return {"clicked": True, "x": x, "y": y}

    def fill(self, ref: str, text: str) -> dict[str, Any]:
        page = self._page()
        self._locator(page, ref).fill(text, timeout=self._timeout_ms)
        return {"filled": True, "ref": ref, "text_length": len(text)}

    def type_text(self, ref: str, text: str) -> dict[str, Any]:
        page = self._page()
        self._locator(page, ref).press_sequentially(text, timeout=self._timeout_ms)
        return {"typed": True, "ref": ref, "text_length": len(text)}

    def press(self, key: str, *, ref: str | None = None) -> dict[str, Any]:
        page = self._page()
        if not key:
            raise FreeModeError("--key 不能为空")
        if ref is not None:
            self._locator(page, ref).press(key, timeout=self._timeout_ms)
        else:
            page.keyboard.press(key)
        return {"pressed": True, "key": key, "ref": ref}

    def scroll(
        self,
        *,
        direction: str,
        amount: int,
        ref: str | None = None,
    ) -> dict[str, Any]:
        page = self._page()
        if direction not in {"up", "down", "left", "right"}:
            raise FreeModeError("--direction 只能是 up、down、left 或 right")
        if amount < 1 or amount > MAX_SCROLL_PIXELS:
            raise FreeModeError(f"--amount 必须在 1 到 {MAX_SCROLL_PIXELS} 之间")
        dx = amount if direction == "right" else -amount if direction == "left" else 0
        dy = amount if direction == "down" else -amount if direction == "up" else 0
        if ref is not None:
            self._locator(page, ref).evaluate(
                "(el, delta) => el.scrollBy(delta[0], delta[1])",
                [dx, dy],
            )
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
            page.locator(selector).first.wait_for(state="visible", timeout=timeout)
            return {"waited": True, "condition": "selector"}
        if text is not None:
            page.wait_for_function(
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
        return {"navigated": True, "url": page.url, "title": page.title()}

    def evaluate(self, script: str) -> dict[str, Any]:
        page = self._page()
        if not isinstance(script, str) or not script.strip():
            raise FreeModeError("--script 不能为空")
        result: Any = page.evaluate(script)
        try:
            json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise FreeModeError("eval 的返回值不是可序列化为 JSON 的值") from exc
        return {"result": result}
