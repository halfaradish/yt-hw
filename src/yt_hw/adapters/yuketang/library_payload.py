"""Pure parsers for read-only library metadata and online slide documents."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from yt_hw.domain.errors import GatewayError
from yt_hw.domain.model.library import (
    LibraryAttachmentSource,
    LibraryCardImage,
    LibraryCardMedia,
    LibraryCardPage,
    LibraryCards,
    LibraryChapter,
    LibraryLeaf,
    LibraryNode,
)
from yt_hw.domain.rules.library import classify_node


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _id(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def parse_chapter_payload(
    payload: dict[str, Any],
) -> tuple[tuple[LibraryChapter, ...], tuple[LibraryNode, ...]]:
    """Recursively flatten a chapter response without dropping unknown nodes."""

    if payload.get("success") is not True:
        raise GatewayError(f"读取章节失败: {payload.get('msg') or 'unknown error'}")
    data = payload.get("data")
    raw_chapters = _dict(data).get("course_chapter")
    if not isinstance(raw_chapters, list):
        raise GatewayError("章节响应缺少 data.course_chapter 列表")
    chapters: list[LibraryChapter] = []
    nodes: list[LibraryNode] = []
    seen_ids: set[str] = set()

    def walk(
        raw_list: object,
        *,
        parent_id: str | None,
        chapter_id: str,
        chapter_title: str,
        chapter_position: int,
        parent_path: tuple[int, ...],
        depth: int,
    ) -> None:
        if not isinstance(raw_list, list):
            return
        for position, item in enumerate(raw_list, start=1):
            if not isinstance(item, dict):
                raise GatewayError("章节节点必须是对象")
            node_id = _id(item.get("id"))
            if node_id is None:
                raise GatewayError("章节节点缺少 id")
            if node_id in seen_ids:
                raise GatewayError(f"章节节点 id 重复: {node_id}")
            seen_ids.add(node_id)
            title = str(item.get("name") or "").strip() or f"未命名节点 {node_id}"
            leaf_type = _int(item.get("leaf_type"))
            children = item.get("leaf_list")
            has_children = isinstance(children, list) and len(children) > 0
            kind = classify_node(leaf_type, has_children=has_children)
            path = (*parent_path, position)
            nodes.append(
                LibraryNode(
                    node_id=node_id,
                    parent_id=parent_id,
                    chapter_id=chapter_id,
                    chapter_title=chapter_title,
                    chapter_position=chapter_position,
                    position=position,
                    position_path=path,
                    depth=depth,
                    title=title,
                    leaf_type=leaf_type,
                    leafinfo_id=_id(item.get("leafinfo_id")),
                    kind=kind,
                    source=item,
                )
            )
            if has_children:
                if depth >= 64:
                    raise GatewayError("章节树嵌套超过安全深度 64")
                walk(
                    children,
                    parent_id=node_id,
                    chapter_id=chapter_id,
                    chapter_title=chapter_title,
                    chapter_position=chapter_position,
                    parent_path=path,
                    depth=depth + 1,
                )

    for chapter_position, raw_chapter in enumerate(raw_chapters, start=1):
        if not isinstance(raw_chapter, dict):
            raise GatewayError("course_chapter 项必须是对象")
        chapter_id = _id(raw_chapter.get("id"))
        if chapter_id is None:
            raise GatewayError("章节缺少 id")
        title = str(raw_chapter.get("name") or "").strip() or f"未命名章节 {chapter_id}"
        chapters.append(
            LibraryChapter(chapter_id=chapter_id, title=title, position=chapter_position)
        )
        walk(
            raw_chapter.get("section_leaf_list"),
            parent_id=None,
            chapter_id=chapter_id,
            chapter_title=title,
            chapter_position=chapter_position,
            parent_path=(),
            depth=1,
        )
    return tuple(chapters), tuple(nodes)


def parse_leaf_library_payload(
    payload: dict[str, Any],
    *,
    node_id: str,
    title: str,
    leaf_type: int,
) -> LibraryLeaf:
    """Normalize one leaf_info response for library discovery."""

    if payload.get("success") is not True:
        raise GatewayError(f"读取叶子资料失败: {payload.get('msg') or 'unknown error'}")
    data = _dict(payload.get("data"))
    content = _dict(data.get("content_info"))
    leaf_title = str(data.get("name") or title).strip() or title
    content_id = _id(content.get("leaf_type_id")) or _id(data.get("leaf_type_id"))
    sku_id = _id(data.get("sku_id")) or _id(content.get("sku_id"))
    attachments: list[LibraryAttachmentSource] = []
    if leaf_type == 3:
        downloads = content.get("download")
        if isinstance(downloads, list):
            for raw in downloads:
                if not isinstance(raw, dict):
                    continue
                url = str(raw.get("file_url") or "").strip()
                declared = str(raw.get("file_type") or "").strip().lower()
                file_name = str(raw.get("file_name") or "").strip() or "未命名附件"
                attachments.append(
                    LibraryAttachmentSource(
                        file_name=file_name,
                        file_type=declared,
                        size_bytes=_int(raw.get("file_size")),
                        url=url,
                    )
                )
    return LibraryLeaf(
        node_id=node_id,
        title=leaf_title,
        leaf_type=leaf_type,
        exercise_id=content_id if leaf_type == 6 else None,
        sku_id=sku_id if leaf_type == 6 else None,
        cards_id=content_id if leaf_type == 7 else None,
        attachments=tuple(attachments),
    )


def _shape_dicts(value: object) -> list[dict[str, Any]]:
    """Find shape objects at any nesting depth, preserving traversal order."""

    found: list[dict[str, Any]] = []

    def visit(item: object) -> None:
        if isinstance(item, list):
            for child in item:
                visit(child)
            return
        if not isinstance(item, dict):
            return
        if isinstance(item.get("Type"), str) and ("ShapeType" in item or "ID" in item):
            found.append(item)
        for child in item.values():
            if isinstance(child, (dict, list)):
                visit(child)

    visit(value)
    return found


def _paragraph_text(paragraph: object) -> str:
    if not isinstance(paragraph, dict):
        return ""
    paragraph_lines: list[str] = []
    lines = paragraph.get("Lines")
    if isinstance(lines, list):
        for line in lines:
            if not isinstance(line, dict):
                continue
            texts = line.get("Texts")
            if not isinstance(texts, list):
                continue
            runs = [
                str(run.get("Text"))
                for run in texts
                if isinstance(run, dict) and isinstance(run.get("Text"), str)
            ]
            if runs:
                paragraph_lines.append("".join(runs))
    return "".join(paragraph_lines)


def _shape_text(shape: dict[str, Any]) -> str:
    paragraphs = shape.get("Paragraphs")
    if not isinstance(paragraphs, list):
        return ""
    rendered: list[str] = []
    for paragraph in paragraphs:
        text = _paragraph_text(paragraph).strip("\r")
        if text:
            rendered.append(text)
    return "\n".join(rendered)


def _host_or_unknown(url: str) -> str:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    return host or "unknown"


def _parse_slide(slide: object, fallback_page: int) -> LibraryCardPage:
    raw = _dict(slide)
    page_number = _int(raw.get("PageIndex"))
    if page_number is None or page_number < 1:
        page_number = _int(raw.get("SlideIndex"))
    if page_number is None or page_number < 1:
        page_number = fallback_page
    texts: list[str] = []
    images: list[LibraryCardImage] = []
    media: list[LibraryCardMedia] = []
    seen_images: set[str] = set()
    shapes = _shape_dicts(raw.get("Shapes"))
    for shape in shapes:
        text = _shape_text(shape)
        if text:
            texts.append(text)
        url = shape.get("URL")
        if (
            isinstance(url, str)
            and url.startswith(("https://", "http://"))
            and url not in seen_images
        ):
            seen_images.add(url)
            images.append(
                LibraryCardImage(
                    page_number=page_number,
                    ordinal=len(images) + 1,
                    label=str(shape.get("file_title") or "").strip() or None,
                    url=url,
                )
            )
        variants = _dict(shape.get("playurls"))
        playurl = shape.get("playurl")
        if (isinstance(playurl, str) and playurl) or variants:
            media_urls: list[str] = []
            if isinstance(playurl, str) and playurl:
                media_urls.append(playurl)
            for value in variants.values():
                if isinstance(value, list):
                    media_urls.extend(str(item) for item in value if isinstance(item, str))
            host_url = next((item for item in media_urls if item), "")
            media.append(
                LibraryCardMedia(
                    page_number=page_number,
                    ordinal=len(media) + 1,
                    label=str(shape.get("file_title") or "").strip() or None,
                    qualities=tuple(sorted(str(key) for key in variants)),
                    host=_host_or_unknown(host_url),
                )
            )
    cover = raw.get("Cover")
    return LibraryCardPage(
        page_number=page_number,
        text="\n".join(texts),
        cover_url=cover if isinstance(cover, str) and cover else None,
        images=tuple(images),
        media=tuple(media),
    )


def parse_cards_payload(payload: dict[str, Any]) -> LibraryCards:
    """Parse a slides document and extract page text, image refs and media refs."""

    data = payload.get("data")
    if not isinstance(data, dict):
        raise GatewayError("在线课件响应缺少 data")
    slides = data.get("Slides")
    if not isinstance(slides, list):
        raise GatewayError("在线课件响应缺少 Slides 列表")
    pages = tuple(_parse_slide(slide, index) for index, slide in enumerate(slides, start=1))
    return LibraryCards(
        cards_id=str(_id(data.get("ID")) or _id(data.get("id")) or ""),
        title=str(data.get("Title") or data.get("title") or "").strip(),
        width=_int(data.get("Width")),
        height=_int(data.get("Height")),
        page_count=len(pages),
        pages=pages,
    )
