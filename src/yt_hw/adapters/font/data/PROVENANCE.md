# Outline index provenance

`outline_index.json.gz` is generated only from the open-source **Noto Sans SC**
variable font distributed in the Google Fonts repository. The font itself is not
redistributed here; only the derived hash-to-character index and the OFL license
are included.

- Source directory: <https://github.com/google/fonts/tree/main/ofl/notosanssc>
- Source font file: `NotoSansSC[wght].ttf` at the commit used on 2026-12-24
- Source font SHA-256: `a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da`
- Font name/version: `NotoSansSC-Thin`, `Version 2.004-H2;hotconv 1.0.118;makeotfexe 2.5.65603`
- Variable axis: `wght` default 100 (the default instance is used without instancing)
- Index: `outline_index.json.gz`, SHA-256
  `b32f3d32fe26e154cabf40d05cd62642b4203e4d44ffe84d90952aa0bcaef1ee`
- `OFL.txt` SHA-256: `1c05c68c34f9708415aada51f17e1b0092d2cea709bf4a94cd38114f9e73d7d9`
- License: SIL Open Font License 1.1; full text is in `OFL.txt` in this directory.

Algorithm (`outline-sha1-v1`):

1. Iterate the font's cmap for code points in ASCII `0x21..0x7E`, CJK punctuation
   `0x3000..0x303F`, CJK unified ideographs `0x4E00..0x9FFF`, and full-width forms
   `0xFF00..0xFFEF`.
2. Draw each glyph to a `fontTools.pens.recordingPen.RecordingPen`; SHA-1 the UTF-8
   bytes of `repr(recording_pen.value)`. If several code points share one outline,
   prefer ASCII, then CJK unified, then punctuation, then full-width order.
3. Store the sorted map `signature -> one-character string` as deterministic gzip JSON.

Rebuild with:

```powershell
uv run python scripts/build_outline_index.py --font .\NotoSansSC[wght].ttf
```

The platform-generated exam fonts are decoded at runtime by computing the same
signature for each glyph in the fetched font and looking it up in this bundled
index. No platform font is included in this repository.
