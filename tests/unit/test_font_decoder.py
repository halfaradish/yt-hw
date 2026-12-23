from __future__ import annotations

from pathlib import Path

import pytest

from yt_hw.adapters.font import OutlineFontDecoder
from yt_hw.adapters.font.index import cached_outline_index
from yt_hw.domain.errors import FontDecodeError

FIXTURE = Path(__file__).parents[1] / "fixtures" / "fonts" / "obfuscated_sample.ttf"
CIPHER = "甲乙丙丁戊己庚辛壬癸"
REAL = "乙丙丁戊己庚辛壬癸甲"


def test_bundled_index_is_loaded_and_nonempty() -> None:
    index = cached_outline_index()
    assert len(index) > 20_000
    assert all(len(sig) == 40 for sig in index)
    assert all(len(char) == 1 for char in index.values())


def test_decoder_recovers_permuted_fixture_font() -> None:
    mapping = OutlineFontDecoder().mapping_from_bytes(FIXTURE.read_bytes())
    for cipher, real in zip(CIPHER, REAL, strict=True):
        assert mapping[cipher] == real
    assert OutlineFontDecoder.decode_encrypted_text(CIPHER, mapping) == REAL


def test_decode_unknown_character_fails_closed() -> None:
    with pytest.raises(FontDecodeError):
        OutlineFontDecoder.decode_encrypted_text("未知", {})


def test_mapping_invalid_font_fails() -> None:
    with pytest.raises(FontDecodeError):
        OutlineFontDecoder().mapping_from_bytes(b"not a font")
