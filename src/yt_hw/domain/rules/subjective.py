"""Pure validation and hashing helpers for subjective answer previews."""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Sequence
from html.parser import HTMLParser
from urllib.parse import urlsplit

MAX_SUBJECTIVE_ATTACHMENTS = 10
MAX_SUBJECTIVE_ATTACHMENT_TOTAL_BYTES = 1024 * 1024 * 1024

_ALLOWED_TAGS = frozenset(
    {
        "a",
        "b",
        "blockquote",
        "br",
        "code",
        "div",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "i",
        "li",
        "ol",
        "p",
        "pre",
        "s",
        "span",
        "strong",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "u",
        "ul",
    }
)
_VOID_TAGS = frozenset({"br"})
_SKIP_CONTENT_TAGS = frozenset(
    {"embed", "iframe", "noscript", "object", "script", "style", "template"}
)


def text_to_answer_html(text: str) -> str:
    """Escape plain text and turn blank lines into paragraphs."""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return ""
    paragraphs = re.split(r"\n\s*\n", normalized)
    parts: list[str] = []
    for paragraph in paragraphs:
        escaped = html.escape(paragraph.strip(), quote=False)
        parts.append("<p>" + escaped.replace("\n", "<br>") + "</p>")
    return "".join(parts)


def _safe_href(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


class _AnswerHtmlSanitizer(HTMLParser):
    """Keep a small formatting allowlist; drop scripts, styles and event handlers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "img":
            self._parts.append("[图片]")
            return
        if tag not in _ALLOWED_TAGS:
            return
        if tag in _VOID_TAGS:
            self._parts.append(f"<{tag}>")
            return
        attr_map = {key.lower(): (value or "") for key, value in attrs}
        rendered = [tag]
        if tag == "a":
            href = attr_map.get("href", "").strip()
            if _safe_href(href):
                rendered.append(f'href="{html.escape(href, quote=True)}"')
                rendered.append('rel="noopener noreferrer"')
            title = attr_map.get("title", "").strip()
            if title:
                rendered.append(f'title="{html.escape(title, quote=True)}"')
        self._parts.append("<" + " ".join(rendered) + ">")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        lowered = tag.lower()
        if (
            lowered in _ALLOWED_TAGS
            and lowered not in _VOID_TAGS
            and lowered not in _SKIP_CONTENT_TAGS
        ):
            self.handle_endtag(lowered)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_CONTENT_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in _ALLOWED_TAGS and tag not in _VOID_TAGS:
            self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._parts.append(html.escape(data, quote=False))

    def html(self) -> str:
        return "".join(self._parts).strip()


def sanitize_answer_html(fragment: str) -> str:
    """Return a safe subset of answer HTML for local preview."""

    parser = _AnswerHtmlSanitizer()
    parser.feed(fragment or "")
    parser.close()
    return parser.html()


def subjective_answer_hash(
    problem_id: str,
    content_html: str,
    attachment_hashes: Sequence[str],
) -> str:
    """Bind a preview to the exact answer body and ordered attachment hashes."""

    payload = {
        "problem_id": problem_id,
        "content_html": content_html,
        "attachments": list(attachment_hashes),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def format_upload_size(size_bytes: int) -> str:
    """Match the web client's attachment display-size convention."""

    def trimmed(value: float) -> str:
        return f"{value:.2f}".rstrip("0").rstrip(".")

    if size_bytes < 1024:
        return f"{size_bytes}B"
    if size_bytes < 1024 * 1024:
        return f"{trimmed(size_bytes / 1024)}KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{trimmed(size_bytes / (1024 * 1024))}MB"
    return f"{trimmed(size_bytes / (1024 * 1024 * 1024))}GB"
