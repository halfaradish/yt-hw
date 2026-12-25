"""Small synthetic builders for library tests (no real course material)."""

from __future__ import annotations

import io
import json
import struct
import zipfile
from collections.abc import Sequence
from pathlib import Path
from xml.sax.saxutils import escape

FIXTURES = Path(__file__).parent / "fixtures" / "library"


def load_library_fixture(name: str) -> dict[str, object]:
    value = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def build_pptx_bytes(
    slides: Sequence[Sequence[str | Sequence[str]]],
    *,
    order: Sequence[int] | None = None,
) -> bytes:
    """Build minimal OOXML slides with caller-selected presentation order."""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        rids = [f"rId{index + 1}" for index in range(len(slides))]
        presentation_order = list(order) if order is not None else list(range(1, len(slides) + 1))
        slide_list = "".join(
            f'<p:sldId id="{255 + original}" r:id="{rids[original - 1]}"/>'
            for original in presentation_order
        )
        archive.writestr(
            "ppt/presentation.xml",
            (
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/'
                'presentationml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                f'2006/relationships"><p:sldIdLst>{slide_list}</p:sldIdLst></p:presentation>'
            ),
        )
        relationships = "".join(
            "<Relationship "
            f'Id="{rids[index]}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/slide" '
            f'Target="slides/slide{index + 1}.xml"/>'
            for index in range(len(slides))
        )
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                f'2006/relationships">{relationships}</Relationships>'
            ),
        )
        for index, paragraphs in enumerate(slides, start=1):
            rendered: list[str] = []
            for paragraph in paragraphs:
                runs = [paragraph] if isinstance(paragraph, str) else list(paragraph)
                content = "".join(f"<a:r><a:t>{escape(run)}</a:t></a:r>" for run in runs)
                rendered.append(f"<a:p>{content}</a:p>")
            archive.writestr(
                f"ppt/slides/slide{index}.xml",
                (
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/'
                    'presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/'
                    f'2006/main"><p:cSld><p:spTree>{"".join(rendered)}'
                    "</p:spTree></p:cSld></p:sld>"
                ),
            )
    return buffer.getvalue()


def _ppt_record(rec_type: int, payload: bytes, *, container: bool = False) -> bytes:
    version_instance = 0x000F if container else 0
    return struct.pack("<HHI", version_instance, rec_type, len(payload)) + payload


def build_ppt_bytes(slides: Sequence[Sequence[tuple[str, str]]]) -> bytes:
    """Build a compound file whose PowerPoint stream has synthetic slide text atoms.

    Each slide is a sequence of ``("chars", text)`` or ``("bytes", text)`` atoms.
    """

    slide_records: list[bytes] = []
    for atoms in slides:
        children: list[bytes] = []
        for encoding, text in atoms:
            if encoding == "chars":
                children.append(_ppt_record(4000, text.encode("utf-16le")))
            elif encoding == "bytes":
                children.append(_ppt_record(4008, text.encode("gb18030")))
            else:
                raise ValueError(f"unsupported synthetic atom encoding {encoding!r}")
        slide_records.append(_ppt_record(1006, b"".join(children), container=True))
    document = _ppt_record(1000, b"".join(slide_records), container=True)
    # Keep the stream above the 4096-byte cutoff so it lives in regular FAT sectors.
    stream = document.ljust(4608, b"\0")
    return _build_compound_file(stream)


def _build_compound_file(stream: bytes) -> bytes:
    sector_size = 512
    end = 0xFFFFFFFE
    free = 0xFFFFFFFF
    fat_sector = 0xFFFFFFFD
    data_sectors = (len(stream) + sector_size - 1) // sector_size
    assert data_sectors >= 9
    header = bytearray(sector_size)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<HHHHH", header, 24, 0x003E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<I", header, 44, 1)
    struct.pack_into("<I", header, 48, 0)
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<I", header, 60, end)
    struct.pack_into("<I", header, 64, 0)
    struct.pack_into("<I", header, 68, end)
    struct.pack_into("<I", header, 72, 0)
    for index in range(109):
        struct.pack_into("<I", header, 76 + index * 4, 1 if index == 0 else free)

    def directory_entry(
        name: str,
        object_type: int,
        *,
        left: int = free,
        right: int = free,
        child: int = free,
        start: int = end,
        size: int = 0,
    ) -> bytes:
        entry = bytearray(128)
        encoded = (name + "\0").encode("utf-16le")
        assert len(encoded) <= 64
        entry[: len(encoded)] = encoded
        struct.pack_into("<H", entry, 64, len(encoded))
        entry[66] = object_type
        entry[67] = 1
        struct.pack_into("<III", entry, 68, left, right, child)
        struct.pack_into("<II", entry, 116, start, size)
        return bytes(entry)

    directory = bytearray(sector_size)
    root = directory_entry("Root Entry", 5, child=1, start=end, size=0)
    document = directory_entry("PowerPoint Document", 2, start=2, size=len(stream))
    directory[0:128] = root
    directory[128:256] = document

    fat = [free] * (sector_size // 4)
    fat[0] = end
    fat[1] = fat_sector
    for index in range(data_sectors):
        sector_id = 2 + index
        fat[sector_id] = end if index == data_sectors - 1 else sector_id + 1
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    padded_stream = stream.ljust(data_sectors * sector_size, b"\0")
    return bytes(header) + bytes(directory) + fat_bytes + padded_stream
