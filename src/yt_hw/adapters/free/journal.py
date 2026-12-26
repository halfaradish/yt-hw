"""Append-only working record for one free-mode session.

This is a best-effort activity journal, not a trusted evidence ledger: it only
sees calls that go through the free-mode driver and it never proves what the
page actually did. It is deliberately kept away from ``state.db`` and blobs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from yt_hw.adapters.free.state import free_session_artifacts, utc_now_iso

_ARTIFACT_EXTENSION = "png"
_MAX_ERROR_CHARS = 600
_URL_IN_TEXT = re.compile(r"https?://[^\s<>'\"]+")


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def redact_url(url: str | None) -> str | None:
    """Drop query, fragment and userinfo before putting a URL in the journal."""

    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme in {"http", "https"} and parts.hostname:
        host = parts.hostname
        if parts.port is not None:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    if parts.scheme:
        return urlunsplit((parts.scheme, "", parts.path, "", ""))
    return None


def redact_urls_in_text(text: str) -> str:
    """Strip query/fragment from any http(s) URL embedded in an error message."""

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        candidate = raw.rstrip(".,;:)]}")
        suffix = raw[len(candidate) :]
        redacted = redact_url(candidate)
        return (redacted if redacted is not None else candidate) + suffix

    return _URL_IN_TEXT.sub(replace, text)


def summarize_args(op: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """Return a journal-safe argument summary.

    Typed text, eval scripts, selectors and grep patterns are represented by
    length and digest; only non-content arguments are copied verbatim. Url
    arguments are redacted.
    """

    _ = op
    summary: dict[str, Any] = {}
    for key, value in args.items():
        if value is None:
            continue
        if key in {"text", "script", "selector", "grep"} and isinstance(value, str):
            summary[f"{key}_chars"] = len(value)
            summary[f"{key}_sha256"] = sha256_text(value)
        elif key == "url" and isinstance(value, str):
            summary["url"] = redact_url(value)
        else:
            summary[key] = value
    return summary


def summarize_result(op: str, result: Mapping[str, Any]) -> dict[str, Any]:
    """Return a small, non-content summary of a successful operation result."""

    if op == "snapshot":
        elements = result.get("elements")
        text = result.get("text")
        summary: dict[str, Any] = {
            "elements": len(elements) if isinstance(elements, list) else 0,
            "elements_truncated": bool(result.get("elements_truncated")),
            "text_chars": len(text) if isinstance(text, str) else 0,
            "text_truncated": bool(result.get("text_truncated")),
        }
        attention = result.get("attention")
        if isinstance(attention, list) and attention:
            summary["attention"] = [
                item["kind"]
                for item in attention
                if isinstance(item, dict) and isinstance(item.get("kind"), str)
            ]
        return summary
    if op == "shot":
        return {
            "sha256": result.get("sha256"),
            "bytes": result.get("bytes"),
            "full_page": bool(result.get("full_page")),
        }
    if op == "goto":
        title = result.get("title")
        return {"title_chars": len(title) if isinstance(title, str) else 0}
    if op == "tabs":
        tabs = result.get("tabs")
        return {
            "tabs": len(tabs) if isinstance(tabs, list) else 0,
            "active_tab_id": result.get("active_tab_id"),
        }
    if op == "frames":
        frames = result.get("frames")
        return {
            "frames": len(frames) if isinstance(frames, list) else 0,
            "active_frame_id": result.get("active_frame_id"),
            "tab_id": result.get("tab_id"),
        }
    if op == "eval":
        try:
            encoded = json.dumps(result.get("result"), ensure_ascii=False)
        except (TypeError, ValueError):
            encoded = ""
        return {"result_chars": len(encoded)}
    return {}


class FreeJournal:
    """Append-only JSONL journal plus content-addressed session screenshots."""

    def __init__(self, session_dir: Path, session_id: str) -> None:
        self.session_dir = session_dir
        self.session_id = session_id
        self.path = session_dir / "journal.jsonl"
        self.artifacts_dir = free_session_artifacts(session_dir)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def _append(self, record: Mapping[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def record_event(self, event: str, **fields: Any) -> None:
        self._append(
            {
                "time": utc_now_iso(),
                "session_id": self.session_id,
                "event": event,
                **fields,
            }
        )

    def record_call(
        self,
        *,
        op: str,
        args: Mapping[str, Any],
        ok: bool,
        url: str | None,
        duration_ms: int,
        summary: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "time": utc_now_iso(),
            "session_id": self.session_id,
            "op": op,
            "args": summarize_args(op, args),
            "ok": ok,
            "url": redact_url(url),
            "duration_ms": duration_ms,
        }
        if summary:
            record["summary"] = dict(summary)
        if error:
            record["error"] = redact_urls_in_text(error)[:_MAX_ERROR_CHARS]
        self._append(record)

    def store_screenshot(self, data: bytes) -> tuple[Path, str]:
        """Store screenshot bytes under their digest and return (path, sha256)."""

        digest = hashlib.sha256(data).hexdigest()
        target = self.artifacts_dir / f"{digest}.{_ARTIFACT_EXTENSION}"
        if not target.exists():
            temporary = target.with_name(f".{digest}.{os.getpid()}.tmp")
            temporary.write_bytes(data)
            os.replace(temporary, target)
        return target, digest
