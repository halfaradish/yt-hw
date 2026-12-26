"""RPC dispatcher for generic free-mode page operations.

Every call is journaled (with argument digests instead of typed text or eval
source) and every failure is turned into an ``ok: false`` payload. There is no
policy decision, no retry and no interpretation of what a click means.
"""

from __future__ import annotations

import sys
import time
import traceback
from collections.abc import Mapping
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.adapters.free.journal import FreeJournal, summarize_result
from yt_hw.domain.errors import FreeModeError

_MAX_MESSAGE_CHARS = 600
_JOURNALED_OPS = {
    "tabs",
    "tab",
    "frames",
    "frame",
    "snapshot",
    "shot",
    "click",
    "fill",
    "type",
    "press",
    "scroll",
    "wait",
    "goto",
    "eval",
}


def _short_message(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    if not text:
        text = type(exc).__name__
    return text[:_MAX_MESSAGE_CHARS]


def _required_str(args: Mapping[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str):
        raise FreeModeError(f"参数 {key} 必须是字符串")
    return value


def _optional_str(args: Mapping[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise FreeModeError(f"参数 {key} 必须是字符串")
    return value


def _optional_int(args: Mapping[str, Any], key: str) -> int | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise FreeModeError(f"参数 {key} 必须是整数")
    return int(value)


def _optional_bool(args: Mapping[str, Any], key: str) -> bool | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise FreeModeError(f"参数 {key} 必须是布尔值")
    return value


def _int_or(args: Mapping[str, Any], key: str, default: int) -> int:
    value = _optional_int(args, key)
    return default if value is None else value


def _str_or(args: Mapping[str, Any], key: str, default: str) -> str:
    value = _optional_str(args, key)
    return default if value is None else value


class FreeOperations:
    """Turn RPC operations into generic page driver calls."""

    def __init__(
        self,
        driver: FreeBrowserDriver,
        journal: FreeJournal,
        *,
        session_id: str,
    ) -> None:
        self._driver = driver
        self._journal = journal
        self._session_id = session_id

    def is_alive(self) -> bool:
        return self._driver.is_alive()

    def dispatch(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """Execute one op and return an envelope the CLI can print directly."""

        if op == "status":
            return {
                "ok": True,
                "open": True,
                "session_id": self._session_id,
                "url": self._driver.current_url(),
            }
        if op not in _JOURNALED_OPS:
            return _error("FreeModeError", f"未知的自由模式操作：{op}")

        started = time.monotonic()
        before = self._driver.current_url()
        result: dict[str, Any] | None = None
        failure: BaseException | None = None
        try:
            result = self._call(op, args)
        except FreeModeError as exc:
            failure = exc
        except PlaywrightError as exc:
            failure = FreeModeError(f"页面操作失败：{_short_message(exc)}")
        except Exception as exc:  # defensive: never leave the client without an envelope
            traceback.print_exc(file=sys.stderr)
            failure = FreeModeError(f"页面操作失败：{type(exc).__name__}: {_short_message(exc)}")
        duration_ms = int((time.monotonic() - started) * 1000)
        after = self._driver.current_url()
        url = after or before
        new_tabs = self._driver.drain_new_tabs()

        if failure is not None:
            message = str(failure) or type(failure).__name__
            self._record(
                op,
                args,
                ok=False,
                url=url,
                duration_ms=duration_ms,
                summary=None,
                error=message,
            )
            error_payload = _error(type(failure).__name__, message)
            _attach_new_tabs(error_payload, new_tabs)
            return error_payload
        assert result is not None
        summary = summarize_result(op, result)
        if new_tabs:
            summary["new_tabs"] = [
                item["tab_id"] for item in new_tabs if isinstance(item.get("tab_id"), str)
            ]
        self._record(
            op,
            args,
            ok=True,
            url=url,
            duration_ms=duration_ms,
            summary=summary,
            error=None,
        )
        payload: dict[str, Any] = {"ok": True, **result}
        if "url" not in payload and after is not None:
            payload["url"] = after
        _attach_new_tabs(payload, new_tabs)
        if result.get("frame_reset") is True:
            payload["frame_reset_hint"] = (
                "标签页 URL 已变化，当前 frame 已自动重置为主文档 f0；"
                "请重新运行 `yt-hw free snapshot` 并核对 frame_id。"
            )
        if (
            op == "snapshot"
            and isinstance(result.get("frame_count"), int)
            and result["frame_count"] > 1
        ):
            payload["frames_hint"] = (
                "当前页面包含多个 frame；如果正文不在当前 frame，运行 `yt-hw free frames` 查看，"
                "再用 `yt-hw free frame <frame_id>` 切换"
                "（snapshot/eval/click --ref 作用于当前 frame）。"
            )
        return payload

    def _call(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
        if op == "tabs":
            return self._driver.tabs()
        if op == "tab":
            return self._driver.switch_tab(_required_str(args, "tab_id"))
        if op == "frames":
            return self._driver.frames()
        if op == "frame":
            return self._driver.switch_frame(_required_str(args, "frame_id"))
        if op == "snapshot":
            return self._driver.snapshot(
                selector=_optional_str(args, "selector"),
                grep=_optional_str(args, "grep"),
                max_chars=_optional_int(args, "max_chars"),
                max_elements=_optional_int(args, "max_elements"),
            )
        if op == "shot":
            full_page = args.get("full_page", False)
            if not isinstance(full_page, bool):
                raise FreeModeError("参数 full_page 必须是布尔值")
            return self._driver.shot(full_page=full_page)
        if op == "click":
            return self._driver.click(
                ref=_optional_str(args, "ref"),
                x=_optional_int(args, "x"),
                y=_optional_int(args, "y"),
                button=_str_or(args, "button", "left"),
                count=_int_or(args, "count", 1),
                text=_optional_str(args, "text"),
            )
        if op == "fill":
            text = _required_str(args, "text")
            return self._driver.fill(_required_str(args, "ref"), text)
        if op == "type":
            text = _required_str(args, "text")
            return self._driver.type_text(_required_str(args, "ref"), text)
        if op == "press":
            return self._driver.press(
                _required_str(args, "key"),
                ref=_optional_str(args, "ref"),
            )
        if op == "scroll":
            return self._driver.scroll(
                direction=_str_or(args, "direction", "down"),
                amount=_int_or(args, "amount", 600),
                ref=_optional_str(args, "ref"),
            )
        if op == "wait":
            return self._driver.wait(
                text=_optional_str(args, "text"),
                selector=_optional_str(args, "selector"),
                url=_optional_str(args, "url"),
                ms=_optional_int(args, "ms"),
                ready=_optional_bool(args, "ready"),
                timeout_ms=_optional_int(args, "timeout_ms"),
            )
        if op == "goto":
            return self._driver.goto(_required_str(args, "url"))
        if op == "eval":
            return self._driver.evaluate(_required_str(args, "script"))
        raise FreeModeError(f"未知的自由模式操作：{op}")

    def _record(
        self,
        op: str,
        args: Mapping[str, Any],
        *,
        ok: bool,
        url: str | None,
        duration_ms: int,
        summary: Mapping[str, Any] | None,
        error: str | None,
    ) -> None:
        try:
            self._journal.record_call(
                op=op,
                args=args,
                ok=ok,
                url=url,
                duration_ms=duration_ms,
                summary=summary,
                error=error,
            )
        except OSError as exc:  # the journal is best effort and never authorizes an action
            print(f"[free] journal write failed: {exc}", file=sys.stderr)


def _error(error_type: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"type": error_type, "message": message}}


def _attach_new_tabs(payload: dict[str, Any], new_tabs: list[dict[str, Any]]) -> None:
    if not new_tabs:
        return
    payload["new_tabs"] = new_tabs
    ids = "、".join(item["tab_id"] for item in new_tabs if isinstance(item.get("tab_id"), str))
    payload["new_tabs_hint"] = (
        f"检测到新标签页：{ids}；当前不会自动切换。"
        "请运行 `yt-hw free tabs` 查看，再用 `yt-hw free tab <tab_id>` 切换。"
    )
