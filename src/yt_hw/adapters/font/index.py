"""Build and load the independently generated Noto Sans SC outline index."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterable
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

INDEX_FORMAT = "outline-sha1-v1"


def outline_signature(glyph_set: Any, glyph_name: str) -> str:
    """Hash the exact RecordingPen operation/coordinate sequence of one glyph."""

    pen = RecordingPen()
    glyph_set[glyph_name].draw(pen)
    payload = repr(pen.value).encode("utf-8")
    return hashlib.sha1(payload).hexdigest()


def _allowed_codepoint(cp: int) -> bool:
    """Limit the index to characters realistically used by question text."""

    return (
        0x21 <= cp <= 0x7E
        or 0x3000 <= cp <= 0x303F
        or 0x4E00 <= cp <= 0x9FFF
        or 0xFF00 <= cp <= 0xFFEF
    )


def _preference(cp: int) -> tuple[int, int]:
    """Prefer regular ASCII/CJK-unified forms over compatibility glyph aliases."""

    if 0x21 <= cp <= 0x7E:
        return (0, cp)
    if 0x4E00 <= cp <= 0x9FFF:
        return (1, cp)
    if 0x3000 <= cp <= 0x303F:
        return (2, cp)
    return (3, cp)


def build_index_from_font(font: TTFont) -> dict[str, str]:
    """Return ``outline hash -> preferred Unicode character`` for one reference font."""

    glyph_set = font.getGlyphSet()
    candidates: dict[str, list[str]] = {}
    for cp, glyph_name in sorted((font.getBestCmap() or {}).items()):
        if not _allowed_codepoint(cp):
            continue
        try:
            signature = outline_signature(glyph_set, glyph_name)
        except (KeyError, TypeError, ValueError):
            continue
        candidates.setdefault(signature, []).append(chr(cp))

    result: dict[str, str] = {}
    for signature, chars in candidates.items():
        chosen = min(chars, key=lambda ch: _preference(ord(ch)))
        result[signature] = chosen
    return result


def build_index_from_file(font_path: Path) -> dict[str, str]:
    """Read a reference TTF/OTF and build its outline index."""

    return build_index_from_font(TTFont(font_path))


def write_index_gzip(index: dict[str, str], output_path: Path) -> None:
    """Write a deterministic gzip-compressed JSON mapping."""

    raw = json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename="", mode="wb", fileobj=output_path.open("wb"), mtime=0) as handle:
        handle.write(raw)


def load_bundled_index() -> dict[str, str]:
    """Load the package's precomputed index without network or external fonts."""

    data = (
        resources.files("yt_hw.adapters.font").joinpath("data/outline_index.json.gz").read_bytes()
    )
    parsed: dict[str, str] = json.loads(gzip.decompress(data).decode("utf-8"))
    return parsed


@lru_cache(maxsize=1)
def cached_outline_index() -> dict[str, str]:
    """Return the immutable bundled index, read once per process."""

    return load_bundled_index()


def missing_from_index(index: dict[str, str], glyph_hashes: Iterable[str]) -> list[str]:
    """Return hashes absent from an index (diagnostic helper for tests/scripts)."""

    return [signature for signature in glyph_hashes if signature not in index]
