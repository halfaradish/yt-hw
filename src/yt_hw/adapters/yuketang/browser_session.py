"""Dedicated persistent browser session for login and same-origin fetches."""

from __future__ import annotations

import contextlib
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import (
    BrowserContext,
    Page,
    Playwright,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError

from yt_hw.adapters.browser_env import (
    BrowserResolution,
    ensure_headed_display,
    resolve_browser,
)
from yt_hw.adapters.profile_lock import (
    ProfileLock,
    ProfileOwner,
    acquire_profile_lock,
)
from yt_hw.domain.errors import (
    HumanInterventionRequired,
    LoginExpired,
    SessionUnavailable,
)

_CHALLENGE_MARKERS = (
    "请完成安全验证",
    "拖动下方滑块",
    "拖动滑块",
    "滑动拼图",
    "请按住滑块",
)

BrowserResolver = Callable[..., BrowserResolution]


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Raw response from a same-origin page fetch."""

    status: int
    text: str
    url: str
    error: str | None = None

    @property
    def transport_ok(self) -> bool:
        return self.status != 0 and self.error is None


class BrowserSession:
    """A persistent browser profile plus a same-origin ``fetch`` bridge."""

    def __init__(
        self,
        profile_dir: Path,
        base_url: str = "https://www.yuketang.cn",
        *,
        headless: bool = True,
        channel: str = "auto",
        timeout_ms: int = 45_000,
        lock_owner: ProfileOwner = "default",
        lock_session_id: str | None = None,
        resolver: BrowserResolver | None = None,
    ) -> None:
        self._profile_dir = profile_dir
        self.base_url = base_url.rstrip("/")
        self._headless = headless
        self._channel = channel
        self._timeout_ms = timeout_ms
        self._lock_owner = lock_owner
        self._lock_session_id = lock_session_id
        self._resolver: BrowserResolver = resolver or resolve_browser
        self._resolution: BrowserResolution | None = None
        self._profile_lock: ProfileLock | None = None
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise SessionUnavailable("浏览器会话尚未启动")
        return self._page

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise SessionUnavailable("浏览器会话尚未启动")
        return self._context

    @property
    def resolution(self) -> BrowserResolution | None:
        """Browser actually selected for this session, once resolved."""

        return self._resolution

    def start(self) -> None:
        if self._playwright is not None:
            return
        if not self._headless:
            ensure_headed_display()
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        # Default mode and free mode share this Chrome profile. Hold an
        # exclusive cross-process lock for the whole browser lifetime: Chrome
        # cannot open one user-data-dir from two live persistent contexts.
        self._profile_lock = acquire_profile_lock(
            self._profile_dir,
            owner=self._lock_owner,
            session_id=self._lock_session_id,
        )
        try:
            self._playwright = sync_playwright().start()
            resolution = self._resolver(self._channel, playwright=self._playwright)
            self._resolution = resolution
            launch: dict[str, Any] = {
                "user_data_dir": str(self._profile_dir),
                "headless": self._headless,
                "viewport": {"width": 1280, "height": 900},
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
                "args": ["--no-first-run", "--no-default-browser-check"],
            }
            if resolution.launch_channel is not None:
                launch["channel"] = resolution.launch_channel
            elif resolution.launch_executable is not None:
                launch["executable_path"] = resolution.launch_executable
            self._context = self._playwright.chromium.launch_persistent_context(**launch)
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._page.set_default_timeout(self._timeout_ms)
            self._page.goto(
                f"{self.base_url}/v2/web/index",
                wait_until="domcontentloaded",
                timeout=self._timeout_ms,
            )
        except PlaywrightError as exc:
            self.close()
            raise SessionUnavailable(
                "无法启动专用浏览器会话；浏览器窗口未能启动或已退出。"
                "请确认所配置的浏览器可正常打开，或检查 YT_HW_BROWSER_CHANNEL 设置。"
                f"原始错误: {self._short_error(exc)}"
            ) from exc
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        context = self._context
        playwright = self._playwright
        profile_lock = self._profile_lock
        self._page = None
        self._context = None
        self._playwright = None
        self._resolution = None
        self._profile_lock = None
        try:
            if context is not None:
                with contextlib.suppress(PlaywrightError):
                    context.close()
            if playwright is not None:
                with contextlib.suppress(PlaywrightError):
                    playwright.stop()
        finally:
            if profile_lock is not None:
                profile_lock.release()

    @staticmethod
    def _short_error(exc: BaseException) -> str:
        text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return text[:300]

    def csrf_token(self) -> str | None:
        try:
            token = self.page.evaluate(
                """() => {
                    const m = document.cookie.match(/(?:^|;\\s*)csrftoken=([^;]+)/);
                    return m ? decodeURIComponent(m[1]) : null;
                }"""
            )
        except PlaywrightError:
            return None
        return str(token) if token else None

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        json_body: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        """Issue a same-origin fetch from the page context; never throws for fetch errors."""

        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("path must be a same-origin absolute path")
        if params:
            query = urllib.parse.urlencode(params)
            path = f"{path}?{query}" if "?" not in path else f"{path}&{query}"
        request_headers: dict[str, str] = {
            "xtbz": "ykt",
            "Xt-Agent": "web",
        }
        if headers:
            request_headers.update(headers)
        if method.upper() not in {"GET", "HEAD"}:
            request_headers.setdefault("Content-Type", "application/json")
            csrf = self.csrf_token()
            if csrf:
                request_headers["X-CSRFToken"] = csrf

        script = """
        async ({method, url, headers, body, timeoutMs}) => {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), timeoutMs);
            try {
                const response = await fetch(url, {
                    method,
                    headers,
                    credentials: 'include',
                    body: body === null ? undefined : JSON.stringify(body),
                    signal: controller.signal,
                });
                const text = await response.text();
                return {status: response.status, text, url: response.url, error: null};
            } catch (error) {
                return {status: 0, text: '', url: '', error: String(error)};
            } finally {
                clearTimeout(timer);
            }
        }
        """
        try:
            result: Any = self.page.evaluate(
                script,
                {
                    "method": method.upper(),
                    "url": path,
                    "headers": request_headers,
                    "body": json_body,
                    "timeoutMs": min(self._timeout_ms, 60_000),
                },
            )
        except PlaywrightError as exc:
            return HttpResponse(status=0, text="", url="", error=self._short_error(exc))
        if not isinstance(result, dict):
            return HttpResponse(
                status=0, text="", url="", error="page fetch returned an invalid shape"
            )
        return HttpResponse(
            status=int(result.get("status") or 0),
            text=str(result.get("text") or ""),
            url=str(result.get("url") or ""),
            error=str(result["error"]) if result.get("error") else None,
        )

    def check_authenticated(self) -> bool:
        """Check the current page's session by reading the userinfo endpoint."""

        response = self.request("GET", "/v2/api/web/userinfo")
        if response.status != 200 or not response.text:
            return False
        try:
            payload = self._json(response.text)
        except ValueError:
            return False
        if isinstance(payload, list):
            return len(payload) > 0
        return isinstance(payload, dict) and bool(payload.get("user_id") or payload.get("data"))

    @staticmethod
    def _json(text: str) -> object:
        import json

        return json.loads(text)

    def challenge_detected(self) -> bool:
        """Detect a visible human-verification wall without attempting to solve it."""

        try:
            current_url = self.page.url.lower()
            body = self.page.locator("body").inner_text(timeout=2000)
        except PlaywrightError:
            return False
        if any(token in current_url for token in ("captcha", "challenge", "verify")):
            # Only treat URL as evidence when the page also mentions verification.
            return any(marker in body for marker in _CHALLENGE_MARKERS) or "验证" in body
        return any(marker in body for marker in _CHALLENGE_MARKERS)

    def assert_ready(self) -> None:
        """Fail closed when the saved session is absent or a challenge is showing."""

        if not self.check_authenticated():
            raise LoginExpired("登录态缺失或已失效；请在可见窗口运行 yt-hw login 重新扫码")
        if self.challenge_detected():
            raise HumanInterventionRequired(
                "检测到人机安全验证；本工具不会绕过，请在可见浏览器中由本人完成后再重试"
            )

    @classmethod
    def interactive_login(
        cls,
        profile_dir: Path,
        base_url: str = "https://www.yuketang.cn",
        *,
        timeout_s: int = 900,
        channel: str = "auto",
    ) -> bool:
        """Open a headed profile and poll until the human has completed login."""

        import time

        session = cls(
            profile_dir,
            base_url,
            headless=False,
            channel=channel,
        )
        session.start()
        try:
            deadline = time.monotonic() + max(10, timeout_s)
            while time.monotonic() < deadline:
                try:
                    if session.page.is_closed() or not session.context.pages:
                        return False
                except PlaywrightError:
                    return False
                if session.check_authenticated():
                    # Give the web client a moment to finish writing persistent cookies.
                    with contextlib.suppress(PlaywrightError):
                        session.page.wait_for_timeout(1500)
                    return True
                try:
                    session.page.wait_for_timeout(1500)
                except PlaywrightError:
                    return False
            return False
        finally:
            session.close()
