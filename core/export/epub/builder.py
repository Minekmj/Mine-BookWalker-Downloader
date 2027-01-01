import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from core.export.epub.chapter_render import ImageRegistry, render_chapter_xhtml
from core.export.epub.chapters import EpubChapter
from core.export.epub.packaging import (
    build_cover_xhtml,
    build_nav_xhtml,
    build_navigation_points,
    build_ncx,
    build_package_documents,
    write_epub_archive,
)
from core.export.epub.patterns import TOC_TITLE_RE
from core.export.epub.styles import EpubDesignConfig, generate_epub_css
from core.export.epub.text_utils import _plain_key, _xml_safe
from core.export.epub.validator import validate_epub_package
from core.vision.image_utils import load_entry_image


def _extract_cover(chapters: List[EpubChapter], cfg: EpubDesignConfig):
    has_cover = bool(chapters and cfg.cover_enabled and chapters[0].items and chapters[0].items[0].get("type") == "illustration" and chapters[0].items[0].get("is_cover", False))
    cover_item = None
    if has_cover:
        cover_item = chapters[0].items.pop(0)
        if not chapters[0].items:
            chapters = chapters[1:]
    return has_cover, cover_item, chapters


def _split_chapters_by_illustration(chapters: List[EpubChapter]) -> List[EpubChapter]:
    result: List[EpubChapter] = []
    for chapter in chapters:
        items = chapter.items
        if not any(item.get("type") == "illustration" for item in items):
            result.append(chapter)
            continue
        buf: List = []
        used_title = False
        for item in items:
            if item.get("type") == "illustration":
                if buf:
                    if not used_title:
                        result.append(EpubChapter(chapter.title, buf, hide_heading=chapter.hide_heading))
                        used_title = True
                    else:
                        result.append(EpubChapter("", buf, hide_heading=True))
                    buf = []
                if not used_title and chapter.hide_heading:
                    result.append(EpubChapter(chapter.title, [item], hide_heading=True))
                    used_title = True
                else:
                    result.append(EpubChapter("", [item], hide_heading=True))
            else:
                buf.append(item)
        if buf:
            if not used_title:
                result.append(EpubChapter(chapter.title, buf, hide_heading=chapter.hide_heading))
            else:
                result.append(EpubChapter("", buf, hide_heading=True))
    return result


def build_epub(epub_path: Path, book_title: str, chapters: List[EpubChapter], design: Optional[EpubDesignConfig] = None):
    epub_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = design or EpubDesignConfig()
    book_uuid = str(uuid.uuid4())
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe_title = _xml_safe(book_title or "Novel")
    chapters = [EpubChapter(chapter.title or "", list(chapter.items), hide_heading=chapter.hide_heading) for chapter in chapters]
    chapters = [chapter for chapter in chapters if chapter.items]
    has_cover, cover_item, chapters = _extract_cover(chapters, cfg)
    if cfg.illust_separate_page:
        chapters = _split_chapters_by_illustration(chapters)

    chapter_info = []
    title_targets = {}
    for index, chapter in enumerate(chapters, start=1):
        filename = f"chap_{index:03d}.xhtml"
        chapter_info.append((filename, chapter))
        key = _plain_key(chapter.title)
        if key and key not in title_targets:
            title_targets[key] = f"{filename}#chapter-title"

    registry = ImageRegistry()
    if has_cover and cover_item is not None:
        cover_image = load_entry_image(cover_item)
        if cover_image is not None:
            registry.add_cover(cover_image)

    chapter_xhtml = []
    chapter_subsections = {}
    for chapter_index, (filename, chapter) in enumerate(chapter_info, start=1):
        xhtml, subsections = render_chapter_xhtml(
            chapter,
            chapter_index,
            title_targets,
            registry,
            register_dividers=cfg.register_dividers_in_toc,
            no_indent_dash_dialogue=cfg.no_indent_dash_dialogue,
            extra_dialogue_openers=cfg.extra_dialogue_openers,
            extra_dialogue_pairs=cfg.extra_dialogue_pairs,
        )
        if xhtml is None:
            continue
        chapter_xhtml.append((filename, str(chapter.title or "").strip(), xhtml))
        chapter_subsections[filename] = subsections

    body_start = next((filename for filename, title, _ in chapter_xhtml if title and not TOC_TITLE_RE.match(title)), chapter_xhtml[0][0] if chapter_xhtml else "")
    nav_items, ncx_points = build_navigation_points(chapter_xhtml, chapter_subsections)
    cover_file = ("Text/cover.xhtml", "Cover", build_cover_xhtml()) if has_cover else None

    toc_ch_title = next((title for _, title, _ in chapter_xhtml if title and TOC_TITLE_RE.match(title)), "目次")
    nav_xhtml = build_nav_xhtml(nav_items, has_cover, body_start, toc_title=toc_ch_title)
    ncx = build_ncx(book_uuid, safe_title, ncx_points)
    opf = build_package_documents(book_uuid, safe_title, modified, has_cover, cover_file, chapter_xhtml, registry.order)
    write_epub_archive(epub_path, opf, ncx, nav_xhtml, generate_epub_css(cfg), cover_file, chapter_xhtml, registry.order)
    validate_epub_package(epub_path)
