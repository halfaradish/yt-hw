"""Offline text extraction for archived PPT/PPTX files and online cards JSON."""

from __future__ import annotations

import io
import json
import posixpath
import re
import struct
import zipfile
from datetime import datetime
from xml.etree import ElementTree

from yt_hw.adapters.library_exercise import parse_exercise_response
from yt_hw.adapters.yuketang.library_payload import parse_cards_payload
from yt_hw.application.ports.library import (
    ExerciseExtraction,
    ExtractionDocument,
    ExtractionOutcome,
)
from yt_hw.domain.errors import GatewayError
from yt_hw.domain.model.library import LibraryExtractionStatus

PPTX_EXTRACTOR = "pptx-xml-text-v1"
PPT_EXTRACTOR = "ppt-binary-text-v1"
CARDS_EXTRACTOR = "student-cards-json-text-v1"

_CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
_ZIP_MAGIC = b"PK\x03\x04"
_MAX_ZIP_ENTRIES = 20_000
_MAX_XML_BYTES = 16 * 1024 * 1024
_MAX_TOTAL_XML_BYTES = 128 * 1024 * 1024
_MAX_SLIDES = 5_000

_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


class _ExtractionProblem(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _outcome(
    status: LibraryExtractionStatus,
    extractor: str,
    documents: list[ExtractionDocument] | None = None,
    error: str | None = None,
) -> ExtractionOutcome:
    return ExtractionOutcome(
        status=status,
        extractor=extractor,
        documents=tuple(documents or ()),
        error=error,
    )


class OfflineLibraryExtractor:
    """Pure deterministic extractors with bounded XML/archive reads."""

    def extract_attachment(self, data: bytes, file_type: str) -> ExtractionOutcome:
        declared = file_type.strip().lower().lstrip(".")
        if declared not in {"ppt", "pptx", ""}:
            return _outcome(
                LibraryExtractionStatus.UNSUPPORTED,
                "unsupported",
                error=f"unsupported_attachment_type_{declared[:16]}",
            )
        try:
            if data.startswith(_ZIP_MAGIC):
                return self._extract_pptx(data)
            if data.startswith(_CFB_MAGIC):
                return self._extract_ppt(data)
        except _ExtractionProblem as exc:
            extractor = PPTX_EXTRACTOR if data.startswith(_ZIP_MAGIC) else PPT_EXTRACTOR
            return _outcome(LibraryExtractionStatus.FAILED, extractor, error=exc.code)
        if not data:
            return _outcome(
                LibraryExtractionStatus.FAILED,
                "attachment-format-v1",
                error="empty_attachment",
            )
        return _outcome(
            LibraryExtractionStatus.UNSUPPORTED,
            "attachment-format-v1",
            error="unrecognized_attachment_format",
        )

    def extract_cards(self, data: bytes) -> ExtractionOutcome:
        try:
            text = data.decode("utf-8")
            payload: object = json.loads(text)
            if not isinstance(payload, dict):
                raise _ExtractionProblem("invalid_cards_json")
            cards = parse_cards_payload(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _outcome(
                LibraryExtractionStatus.FAILED,
                CARDS_EXTRACTOR,
                error="invalid_cards_json",
            )
        except _ExtractionProblem as exc:
            return _outcome(LibraryExtractionStatus.FAILED, CARDS_EXTRACTOR, error=exc.code)
        except GatewayError:
            return _outcome(
                LibraryExtractionStatus.FAILED,
                CARDS_EXTRACTOR,
                error="invalid_cards_structure",
            )
        documents = [
            ExtractionDocument(
                locator=f"page:{page.page_number}",
                page_number=page.page_number,
                text=page.text,
            )
            for page in cards.pages
        ]
        return _outcome(LibraryExtractionStatus.EXTRACTED, CARDS_EXTRACTOR, documents)

    def parse_exercise(
        self,
        data: bytes,
        *,
        classroom_id: str,
        node_id: str,
        exercise_id: str,
        sku_id: str,
        title: str,
        raw_sha: str,
        observed_at: datetime,
        font_bytes: bytes | None = None,
    ) -> ExerciseExtraction:
        """Normalize an archived exercise response without network access."""

        return parse_exercise_response(
            data,
            classroom_id=classroom_id,
            node_id=node_id,
            exercise_id=exercise_id,
            sku_id=sku_id,
            title=title,
            raw_sha=raw_sha,
            observed_at=observed_at,
            font_bytes=font_bytes,
        )

    # ------------------------------------------------------------------ PPTX

    def _extract_pptx(self, data: bytes) -> ExtractionOutcome:
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, OSError) as exc:
            raise _ExtractionProblem("invalid_pptx_zip") from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise _ExtractionProblem("pptx_too_many_entries")
            names = {info.filename: info for info in infos}
            if "ppt/presentation.xml" not in names:
                raise _ExtractionProblem("pptx_missing_presentation")
            total_xml = 0

            def read_xml(name: str) -> bytes:
                nonlocal total_xml
                info = names.get(name)
                if info is None or info.is_dir():
                    raise _ExtractionProblem("pptx_missing_part")
                if info.file_size > _MAX_XML_BYTES:
                    raise _ExtractionProblem("pptx_part_too_large")
                total_xml += info.file_size
                if total_xml > _MAX_TOTAL_XML_BYTES:
                    raise _ExtractionProblem("pptx_xml_budget_exceeded")
                try:
                    with archive.open(info) as handle:
                        chunk = handle.read(_MAX_XML_BYTES + 1)
                except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                    raise _ExtractionProblem("pptx_part_read_failed") from exc
                if len(chunk) > _MAX_XML_BYTES:
                    raise _ExtractionProblem("pptx_part_too_large")
                return chunk

            presentation = _parse_xml(read_xml("ppt/presentation.xml"), "pptx_presentation_xml")
            rels_name = "ppt/_rels/presentation.xml.rels"
            if rels_name not in names:
                raise _ExtractionProblem("pptx_missing_relationships")
            rels_root = _parse_xml(read_xml(rels_name), "pptx_relationships_xml")
            relationships: dict[str, str] = {}
            for rel in rels_root.findall(f"{{{_REL_NS}}}Relationship"):
                rel_id = rel.attrib.get("Id")
                target = rel.attrib.get("Target")
                if rel_id and target:
                    relationships[rel_id] = target
            slide_ids = presentation.findall(f".//{{{_P_NS}}}sldIdLst/{{{_P_NS}}}sldId")
            if len(slide_ids) > _MAX_SLIDES:
                raise _ExtractionProblem("pptx_too_many_slides")
            slide_parts: list[str] = []
            for slide_id in slide_ids:
                rel_id = slide_id.attrib.get(f"{{{_R_NS}}}id")
                if rel_id is None or rel_id not in relationships:
                    raise _ExtractionProblem("pptx_slide_relationship_missing")
                target = relationships[rel_id].replace("\\", "/")
                part = (
                    target.lstrip("/")
                    if target.startswith("/")
                    else posixpath.normpath(posixpath.join("ppt", target))
                )
                if not part.startswith("ppt/") or part not in names:
                    raise _ExtractionProblem("pptx_slide_part_missing")
                slide_parts.append(part)
            documents: list[ExtractionDocument] = []
            for page_number, part in enumerate(slide_parts, start=1):
                root = _parse_xml(read_xml(part), "pptx_slide_xml")
                paragraphs: list[str] = []
                for paragraph in root.iter(f"{{{_A_NS}}}p"):
                    runs: list[str] = []
                    for node in paragraph.iter():
                        if node.tag == f"{{{_A_NS}}}t" and node.text:
                            runs.append(node.text)
                        elif node.tag == f"{{{_A_NS}}}br":
                            runs.append("\n")
                    value = "".join(runs).strip("\r\n")
                    if value:
                        paragraphs.append(value)
                documents.append(
                    ExtractionDocument(
                        locator=f"slide:{page_number}",
                        page_number=page_number,
                        text="\n".join(paragraphs),
                    )
                )
        return _outcome(LibraryExtractionStatus.EXTRACTED, PPTX_EXTRACTOR, documents)

    # --------------------------------------------------------- legacy binary PPT

    def _extract_ppt(self, data: bytes) -> ExtractionOutcome:
        container = _CompoundFile(data)
        stream = container.open_stream("PowerPoint Document")
        slide_texts = _ppt_slide_texts(stream)
        if slide_texts is None:
            raise _ExtractionProblem("ppt_missing_slide_records")
        documents = [
            ExtractionDocument(
                locator=f"slide:{number}",
                page_number=number,
                text=text,
            )
            for number, text in enumerate(slide_texts, start=1)
        ]
        return _outcome(LibraryExtractionStatus.EXTRACTED, PPT_EXTRACTOR, documents)


def _parse_xml(data: bytes, code: str) -> ElementTree.Element:
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise _ExtractionProblem(code) from exc


_END = 0xFFFFFFFE
_FREE = 0xFFFFFFFF
_FAT_SECTOR = 0xFFFFFFFD
_DIFAT_SECTOR = 0xFFFFFFFC
_MAX_REGULAR_SECTOR = 0xFFFFFFFA


class _CompoundFile:
    """Small bounded reader for the OLE compound-file stream used by .ppt."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        if len(data) < 512 or data[:8] != _CFB_MAGIC:
            raise _ExtractionProblem("invalid_ppt_compound_file")
        if _u16(data, 28) != 0xFFFE:
            raise _ExtractionProblem("invalid_ppt_byte_order")
        self._major = _u16(data, 26)
        sector_shift = _u16(data, 30)
        mini_shift = _u16(data, 32)
        if not 9 <= sector_shift <= 12 or not 0 <= mini_shift <= sector_shift:
            raise _ExtractionProblem("invalid_ppt_sector_size")
        self._sector_size = 1 << sector_shift
        self._mini_sector_size = 1 << mini_shift
        self._num_fat = _u32(data, 44)
        self._first_dir = _u32(data, 48)
        self._cutoff = _u32(data, 56)
        self._first_mini_fat = _u32(data, 60)
        self._num_mini_fat = _u32(data, 64)
        self._first_difat = _u32(data, 68)
        self._num_difat = _u32(data, 72)
        if self._num_fat > 100_000 or self._num_difat > 10_000:
            raise _ExtractionProblem("ppt_compound_file_too_large")
        self._fat = self._load_fat()
        root, entries = self._load_directory()
        self._root = root
        self._entries = entries
        self._mini_stream = self._read_fat_chain(root[0], root[1], "ppt_root_stream")
        self._mini_fat = self._load_mini_fat()

    def _sector(self, sector_id: int) -> bytes:
        if sector_id >= _MAX_REGULAR_SECTOR:
            raise _ExtractionProblem("ppt_invalid_sector")
        offset = (sector_id + 1) * self._sector_size
        end = offset + self._sector_size
        if end > len(self._data):
            raise _ExtractionProblem("ppt_truncated_compound_file")
        return self._data[offset:end]

    def _load_fat(self) -> list[int]:
        difat = [_u32(self._data, 76 + index * 4) for index in range(109)]
        next_difat = self._first_difat
        remaining = self._num_difat
        seen: set[int] = set()
        while next_difat != _END:
            if remaining == 0 or next_difat in seen or len(seen) > self._num_difat:
                raise _ExtractionProblem("ppt_invalid_difat_chain")
            seen.add(next_difat)
            sector = self._sector(next_difat)
            entries = len(sector) // 4
            if entries < 2:
                raise _ExtractionProblem("ppt_invalid_difat_sector")
            difat.extend(struct.unpack_from(f"<{entries - 1}I", sector, 0))
            next_difat = struct.unpack_from("<I", sector, (entries - 1) * 4)[0]
            remaining -= 1
        fat_sector_ids = difat[: self._num_fat]
        if len(fat_sector_ids) != self._num_fat:
            raise _ExtractionProblem("ppt_truncated_fat")
        fat: list[int] = []
        for sector_id in fat_sector_ids:
            if sector_id in {_FREE, _END, _FAT_SECTOR, _DIFAT_SECTOR}:
                raise _ExtractionProblem("ppt_invalid_fat_sector")
            sector = self._sector(sector_id)
            fat.extend(struct.unpack(f"<{len(sector) // 4}I", sector))
        return fat

    def _chain(self, start: int, table: list[int], label: str) -> list[int]:
        if start == _END:
            return []
        result: list[int] = []
        seen: set[int] = set()
        current = start
        while current != _END:
            if (
                current in seen
                or current >= len(table)
                or current >= _MAX_REGULAR_SECTOR
                or len(result) > len(table)
            ):
                raise _ExtractionProblem(f"ppt_invalid_{label}_chain")
            seen.add(current)
            result.append(current)
            current = table[current]
        return result

    def _read_fat_chain(self, start: int, size: int, label: str) -> bytes:
        if size == 0:
            return b""
        wanted = size if size < 0x80000000 else size & 0xFFFFFFFF
        parts = [self._sector(sector_id) for sector_id in self._chain(start, self._fat, label)]
        data = b"".join(parts)
        if len(data) < wanted:
            raise _ExtractionProblem(f"ppt_truncated_{label}")
        return data[:wanted]

    def _load_directory(self) -> tuple[tuple[int, int], dict[str, tuple[int, int]]]:
        parts = [
            self._sector(sector_id)
            for sector_id in self._chain(self._first_dir, self._fat, "directory")
        ]
        directory = b"".join(parts)
        root: tuple[str, int, int] | None = None
        entries: dict[str, tuple[int, int]] = {}
        for offset in range(0, len(directory) - 127, 128):
            entry = directory[offset : offset + 128]
            object_type = entry[66]
            if object_type == 0:
                continue
            name_length = _u16(entry, 64)
            if name_length < 2 or name_length > 64 or name_length % 2:
                raise _ExtractionProblem("ppt_invalid_directory_name")
            try:
                name = entry[: name_length - 2].decode("utf-16le")
            except UnicodeDecodeError as exc:
                raise _ExtractionProblem("ppt_invalid_directory_name") from exc
            start = _u32(entry, 116)
            size = _u64(entry, 120)
            if size > len(self._data) * 1024:
                raise _ExtractionProblem("ppt_invalid_stream_size")
            if object_type == 5:
                root = (name, start, size)
            elif object_type == 2:
                entries[name] = (start, size)
        if root is None:
            raise _ExtractionProblem("ppt_missing_root_entry")
        return (root[1], root[2]), entries

    def _load_mini_fat(self) -> list[int]:
        if self._num_mini_fat == 0 or self._first_mini_fat == _END:
            return []
        data = self._read_fat_chain(
            self._first_mini_fat,
            self._num_mini_fat * self._sector_size,
            "mini_fat",
        )
        return list(struct.unpack(f"<{len(data) // 4}I", data))

    def _read_mini_chain(self, start: int, size: int) -> bytes:
        chunks: list[bytes] = []
        current = start
        seen: set[int] = set()
        while current != _END and len(b"".join(chunks)) < size:
            if current in seen or current >= len(self._mini_fat):
                raise _ExtractionProblem("ppt_invalid_mini_stream_chain")
            seen.add(current)
            offset = current * self._mini_sector_size
            end = offset + self._mini_sector_size
            if end > len(self._mini_stream):
                raise _ExtractionProblem("ppt_truncated_mini_stream")
            chunks.append(self._mini_stream[offset:end])
            current = self._mini_fat[current]
        data = b"".join(chunks)
        if len(data) < size:
            raise _ExtractionProblem("ppt_truncated_mini_stream")
        return data[:size]

    def open_stream(self, name: str) -> bytes:
        found = self._entries.get(name)
        if found is None:
            raise _ExtractionProblem("ppt_missing_powerpoint_stream")
        start, size = found
        if size < self._cutoff:
            return self._read_mini_chain(start, size)
        return self._read_fat_chain(start, size, "powerpoint_stream")


def _u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise _ExtractionProblem("ppt_truncated_header")
    return int(struct.unpack_from("<H", data, offset)[0])


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise _ExtractionProblem("ppt_truncated_header")
    return int(struct.unpack_from("<I", data, offset)[0])


def _u64(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 8 > len(data):
        raise _ExtractionProblem("ppt_truncated_header")
    return int(struct.unpack_from("<Q", data, offset)[0])


_RT_SLIDE = 1006
_RT_TEXT_CHARS = 4000
_RT_TEXT_BYTES = 4008
_CONTROL_RUN = re.compile(r"[\x00-\x08\x0c\x0e-\x1f]")


def _clean_ppt_text(text: str) -> str:
    value = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n")
    value = _CONTROL_RUN.sub("", value)
    lines = [line.rstrip() for line in value.split("\n")]
    return "\n".join(line for line in lines if line.strip())


def _decode_text_atom(rec_type: int, payload: bytes) -> str:
    if rec_type == _RT_TEXT_CHARS:
        raw = payload[: len(payload) - (len(payload) % 2)]
        return raw.decode("utf-16le", errors="replace")
    if all(byte < 0x80 for byte in payload):
        return payload.decode("ascii", errors="strict")
    try:
        return payload.decode("gb18030")
    except UnicodeDecodeError:
        return payload.decode("cp1252", errors="replace")


def _record_bounds(data: bytes, start: int, end: int) -> tuple[int, int, int] | None:
    if end - start < 8 or start < 0 or end > len(data):
        return None
    rec_ver_instance, rec_type, rec_len = struct.unpack_from("<HHI", data, start)
    payload_start = start + 8
    payload_end = payload_start + rec_len
    if payload_end > end:
        return None
    return rec_ver_instance, rec_type, payload_end


def _collect_atoms(data: bytes, start: int, end: int, depth: int = 0) -> list[str]:
    if depth > 64:
        return []
    found: list[str] = []
    position = start
    while position + 8 <= end:
        bounds = _record_bounds(data, position, end)
        if bounds is None:
            break
        rec_ver_instance, rec_type, payload_end = bounds
        payload_start = position + 8
        if rec_type in {_RT_TEXT_CHARS, _RT_TEXT_BYTES}:
            value = _clean_ppt_text(_decode_text_atom(rec_type, data[payload_start:payload_end]))
            if value:
                found.append(value)
        elif rec_ver_instance & 0xF == 0xF:
            found.extend(_collect_atoms(data, payload_start, payload_end, depth + 1))
        position = payload_end
    return found


def _ppt_slide_texts(data: bytes) -> list[str] | None:
    slides: list[str] = []

    def walk(start: int, end: int, depth: int) -> None:
        if depth > 64:
            return
        position = start
        while position + 8 <= end:
            bounds = _record_bounds(data, position, end)
            if bounds is None:
                return
            rec_ver_instance, rec_type, payload_end = bounds
            payload_start = position + 8
            is_container = rec_ver_instance & 0xF == 0xF
            if is_container and rec_type == _RT_SLIDE:
                slides.append("\n".join(_collect_atoms(data, payload_start, payload_end)))
            elif is_container:
                walk(payload_start, payload_end, depth + 1)
            position = payload_end

    walk(0, len(data), 0)
    return slides if slides else None
