"""Decode Yuketang's per-response scrambled font using the bundled outline index."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from io import BytesIO

from fontTools.ttLib import TTFont

from yt_hw.adapters.font.index import cached_outline_index, outline_signature
from yt_hw.domain.errors import FontDecodeError

OUTLINE_DECODE_VERSION = "outline-sha1-v1"


class OutlineFontDecoder:
    """Map scrambled cmap characters to real characters by glyph outline."""

    def __init__(self, index: Mapping[str, str] | None = None) -> None:
        self._index: Mapping[str, str] = (
            dict(index) if index is not None else cached_outline_index()
        )
        self._cache: dict[str, dict[str, str]] = {}

    def mapping_from_bytes(self, font_bytes: bytes) -> dict[str, str]:
        """Build ``scrambled character -> real character`` for one font blob."""

        cache_key = hashlib.sha256(font_bytes).hexdigest()
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            font = TTFont(BytesIO(font_bytes))
            glyph_set = font.getGlyphSet()
            cmap = font.getBestCmap() or {}
        except Exception as exc:  # fontTools raises several TTF/struct exception types.
            raise FontDecodeError(f"无法解析动态字体: {exc}") from exc

        mapping: dict[str, str] = {}
        for cp, glyph_name in cmap.items():
            try:
                signature = outline_signature(glyph_set, glyph_name)
            except (KeyError, TypeError, ValueError):
                continue
            real = self._index.get(signature)
            if real is not None:
                mapping[chr(cp)] = real
        if not mapping:
            raise FontDecodeError("动态字体中没有任何字形命中轮廓索引")
        self._cache[cache_key] = mapping
        return mapping

    @staticmethod
    def decode_encrypted_text(text: str, mapping: Mapping[str, str]) -> str:
        """Decode text known to be inside an encrypted-font span."""

        output: list[str] = []
        unknown: list[str] = []
        for char in text:
            real = mapping.get(char)
            if real is not None:
                output.append(real)
            elif char.isspace() or ord(char) < 128:
                output.append(char)
            else:
                unknown.append(char)
        if unknown:
            sample = "".join(dict.fromkeys(unknown))[:16]
            raise FontDecodeError(
                f"动态字体中有 {len(set(unknown))} 个密文字符未命中索引: {sample!r}"
            )
        return "".join(output)
