import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core.export.epub.headings import is_chapter_heading, is_non_heading_sentence_text, is_printed_toc_page, is_section_heading, is_toc_like_line, is_toc_title_text
from core.export.epub.patterns import ROMAN_ALONE_RE, SYMBOL_CHAPTER_RE, TOC_TITLE_RE
from core.export.epub.text_utils import _clean_ruby, _copy_spans, _plain_key, _toc_text
from core.ocr import OCRParagraph, TextSpan

PREFIX_STRIP_RE = re.compile(
    r"^(?:(?:[IVXLCDM]{1,7}|[Ⅰ-Ⅻⅰ-ⅻ]{1,4})\s*[・◆◇■□●○◎★☆\-－―─:.：]?\s*)?[◆◇■□●○◎★☆・\-－―─:.：\s]+"
)


@dataclass
class EpubChapter:
    title: str
    items: List[Dict] = field(default_factory=list)
    hide_heading: bool = False


def _ordered_paragraphs(paragraphs: List[OCRParagraph]) -> List[OCRParagraph]:
    indexed = list(enumerate(paragraphs))
    if any(paragraph.reading_order >= 0 for _, paragraph in indexed):
        indexed.sort(key=lambda pair: (pair[1].reading_order if pair[1].reading_order >= 0 else pair[0], pair[0]))
    return [paragraph for _, paragraph in indexed if paragraph.plain_text.strip()]


def deduplicate_entries(entries: List[Dict]) -> List[Dict]:
    indexed = sorted(enumerate(entries), key=lambda pair: (int(pair[1].get("page_no", pair[0] + 1)), pair[0]))
    result = []
    seen_page_numbers = set()
    seen_fingerprints = set()
    seen_source_keys = set()
    seen_text_hashes = set()
    for original_index, entry in indexed:
        page_no = int(entry.get("page_no", original_index + 1))
        if page_no in seen_page_numbers:
            continue
        is_illust = entry.get("type") == "illustration"
        fingerprint = str(entry.get("page_fingerprint", "") or "")
        source_key = str(entry.get("source_key", "") or "")
        if not is_illust:
            if fingerprint and fingerprint in seen_fingerprints:
                continue
            if source_key and source_key in seen_source_keys:
                continue
        text_hash = ""
        if entry.get("type") == "text":
            paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
            normalized = "".join(re.sub(r"\s+", "", paragraph.plain_text) for paragraph in paragraphs)
            if len(normalized) >= 140:
                text_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
                if text_hash in seen_text_hashes:
                    continue
        seen_page_numbers.add(page_no)
        if not is_illust:
            if fingerprint:
                seen_fingerprints.add(fingerprint)
            if source_key:
                seen_source_keys.add(source_key)
        if text_hash:
            seen_text_hashes.add(text_hash)
        result.append(entry)
    return result


def _scene_text(text: str, scene_break_style: str) -> str:
    if scene_break_style == "stars":
        return "＊　＊　＊"
    if scene_break_style == "dots":
        return "・　・　・"
    if scene_break_style == "diamonds":
        return "◆　◆　◆"
    if scene_break_style == "space":
        return "__space__"
    if scene_break_style == "original":
        return text
    return "__hr__"


_KANJI_NUM_MAP = str.maketrans("〇一二三四五六七八九", "0123456789")


def _toc_norm_key(text: str) -> str:
    norm = unicodedata.normalize("NFKC", _clean_ruby(text or ""))
    norm = re.sub(r"第([〇一二三四五六七八九十百]+)([章話部節編回])", lambda m: "第" + m.group(1).translate(_KANJI_NUM_MAP).replace("十", "") + m.group(2), norm)
    return _plain_key(norm)


_TOC_PAGE_NUM_RE = re.compile(r"(?:\.{2,}|…+|⋯+|・{2,}|[　 \t]+)\s*([0-9０-９]{1,4})\s*$")


def _extract_printed_page_from_toc_text(raw_text: str) -> Optional[int]:
    norm = unicodedata.normalize("NFKC", _clean_ruby(raw_text or "")).strip()
    if not norm:
        return None
    m = _TOC_PAGE_NUM_RE.search(norm)
    if not m:
        return None
    try:
        val = int(m.group(1))
        return val if 1 <= val <= 9999 else None
    except ValueError:
        return None


def _collect_printed_toc_items(entries: List[Dict]) -> List[Tuple[str, str, str, Optional[int]]]:
    toc_items: List[Tuple[str, str, str, Optional[int]]] = []
    seen = set()
    for entry in entries:
        if entry.get("type") == "illustration":
            for raw_t in entry.get("toc_entries", []) or []:
                raw_str = str(raw_t)
                clean_title = _toc_text([TextSpan(raw_str)])
                if not clean_title:
                    continue
                printed_p = _extract_printed_page_from_toc_text(raw_str)
                full_key = _toc_norm_key(clean_title)
                stripped = PREFIX_STRIP_RE.sub("", clean_title).strip()
                suffix_key = _toc_norm_key(stripped) if len(_toc_norm_key(stripped)) >= 2 else ""
                if full_key and full_key not in seen:
                    seen.add(full_key)
                    toc_items.append((clean_title, full_key, suffix_key, printed_p))
            continue
        if entry.get("type") != "text":
            continue
        paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
        if not is_printed_toc_page(paragraphs):
            continue
        for paragraph in paragraphs:
            text = _clean_ruby(paragraph.plain_text).strip()
            if not text or is_toc_title_text(text) or paragraph.block_type == "toc_title" or paragraph.is_scene_break:
                continue
            clean_title = _toc_text(_copy_spans(paragraph))
            if not clean_title:
                continue
            printed_p = _extract_printed_page_from_toc_text(text)
            full_key = _toc_norm_key(clean_title)
            stripped = PREFIX_STRIP_RE.sub("", clean_title).strip()
            suffix_key = _toc_norm_key(stripped) if len(_toc_norm_key(stripped)) >= 2 else ""
            if full_key and full_key not in seen:
                seen.add(full_key)
                toc_items.append((clean_title, full_key, suffix_key, printed_p))
    return toc_items


def _collect_printed_toc_titles(entries: List[Dict]) -> List[Tuple[str, str, str]]:
    return [(t, fk, sk) for t, fk, sk, _ in _collect_printed_toc_items(entries)]


def _match_printed_toc(text: str, para: OCRParagraph, para_idx: int, toc_titles: List[Tuple[str, str, str]]) -> Optional[str]:
    if not toc_titles or para.is_scene_break or para.is_toc_entry:
        return None
    if len(text) > 70 or text.startswith(("「", "『", "【", "（", "(")) or text.endswith(("、", "」", "』")):
        return None
    para_key = _toc_norm_key(text)
    if len(para_key) < 2:
        return None
    stripped_para = PREFIX_STRIP_RE.sub("", text).strip()
    para_suffix = _toc_norm_key(stripped_para)
    looks_like_title = (
        para_idx <= 4
        or para.is_heading
        or para.is_all_bold
        or bool(SYMBOL_CHAPTER_RE.match(text))
        or para.block_type in {"chapter_heading", "section_heading", "subheading"}
    )
    for full_title, full_key, suffix_key in toc_titles:
        if para_key == full_key:
            return full_title
        if looks_like_title and suffix_key and len(suffix_key) >= 3 and (para_key == suffix_key or para_suffix == suffix_key):
            return full_title
    return None


def _merge_roman_headings(paragraphs: List[OCRParagraph]) -> List[OCRParagraph]:
    if len(paragraphs) < 2:
        return paragraphs
    merged: List[OCRParagraph] = []
    idx = 0
    while idx < len(paragraphs):
        cur = paragraphs[idx]
        cur_text = _clean_ruby(cur.plain_text).strip()
        if idx + 1 < len(paragraphs) and ROMAN_ALONE_RE.match(cur_text):
            nxt = paragraphs[idx + 1]
            nxt_text = _clean_ruby(nxt.plain_text).strip()
            if nxt_text and len(nxt_text) <= 60 and not nxt.is_scene_break and (nxt.is_heading or nxt.is_all_bold or SYMBOL_CHAPTER_RE.match(nxt_text)):
                spans = _copy_spans(cur)
                if spans:
                    spans[-1].text = spans[-1].text.rstrip() + " "
                spans.extend(_copy_spans(nxt))
                combined = OCRParagraph(
                    spans=spans,
                    ends_open=nxt.ends_open,
                    is_scene_break=False,
                    is_heading=True,
                    heading_level=1,
                    block_type="chapter_heading",
                    reading_order=cur.reading_order,
                    is_toc_entry=False,
                    is_toc_candidate=True,
                )
                merged.append(combined)
                idx += 2
                continue
        merged.append(cur)
        idx += 1
    return merged


def organize_entries_to_chapters(entries: List[Dict], scene_break_style: str = "stars") -> List[EpubChapter]:
    deduped = deduplicate_entries(entries)
    has_explicit_tags = any(
        p.is_toc_candidate or p.is_bic_candidate or p.block_type in {"chapter_heading", "divider"}
        for e in deduped if e.get("type") == "text"
        for p in (e.get("paragraphs", []) or [])
    )
    printed_toc_titles = _collect_printed_toc_titles(deduped)
    end_matter_keys = {"あとがき", "後書き", "解説", "奥付", "後記", "후기"}
    chapters: List[EpubChapter] = []
    current = EpubChapter("")
    current_is_toc = False

    def flush():
        nonlocal current, current_is_toc
        if current.items:
            chapters.append(current)
        current = EpubChapter("")
        current_is_toc = False

    if has_explicit_tags:
        for entry in deduped:
            page_no = int(entry.get("page_no", 0))
            if entry.get("type") == "illustration":
                illust_title = str(entry.get("chapter_title", "") or "").strip()
                if illust_title:
                    flush()
                    current = EpubChapter(illust_title, hide_heading=True)
                current.items.append({
                    "type": "illustration",
                    "image": entry.get("image"),
                    "image_path": entry.get("image_path"),
                    "image_size": entry.get("image_size"),
                    "page_no": page_no,
                    "source_name": entry.get("source_name", ""),
                    "reason": entry.get("reason", ""),
                    "page_fingerprint": entry.get("page_fingerprint", ""),
                    "is_cover": bool(entry.get("is_cover", page_no == 1 and not chapters and not current.items)),
                })
                continue

            paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
            if not paragraphs:
                continue

            for para_idx, paragraph in enumerate(paragraphs):
                text = _clean_ruby(paragraph.plain_text).strip()
                if not text:
                    continue
                if paragraph.block_type == "toc_title":
                    if not current_is_toc:
                        flush()
                        current = EpubChapter(text)
                        current_is_toc = True
                        current.items.append({"type": "heading", "text": text, "level": 1, "page_no": page_no})
                    continue
                if paragraph.is_toc_entry or paragraph.block_type == "toc_entry":
                    if not current_is_toc:
                        flush()
                        has_ja = bool(re.search(r"[\u3040-\u30FF\u4E00-\u9FFF]", text))
                        toc_t = "目次" if has_ja else "Table of Contents"
                        current = EpubChapter(toc_t)
                        current_is_toc = True
                        current.items.append({"type": "heading", "text": toc_t, "level": 1, "page_no": page_no})
                    current.items.append({"type": "toc_entry", "spans": _copy_spans(paragraph), "page_no": page_no})
                    continue

                if current_is_toc:
                    flush()

                if (paragraph.is_toc_candidate or paragraph.block_type == "chapter_heading") and not paragraph.is_bic_candidate:
                    if current.title and len(current.items) == 1 and current.items[0].get("type") == "heading":
                        combined_title = f"{current.title} {text}".strip()
                        comb_match = _match_printed_toc(combined_title, paragraph, para_idx, printed_toc_titles)
                        final_comb = comb_match or combined_title
                        current.title = final_comb
                        current.items[0]["text"] = final_comb
                    else:
                        toc_matched = _match_printed_toc(text, paragraph, para_idx, printed_toc_titles)
                        flush()
                        chap_title = toc_matched or text
                        current = EpubChapter(chap_title, [{"type": "heading", "text": chap_title, "level": 1, "page_no": page_no}])
                elif paragraph.is_scene_break:
                    current.items.append({"type": "scene_break", "text": _scene_text(text, scene_break_style), "page_no": page_no})
                elif paragraph.is_bic_candidate or paragraph.block_type in {"divider", "section_heading", "subheading"}:
                    if is_non_heading_sentence_text(text):
                        current.items.append({"type": "paragraph", "spans": _copy_spans(paragraph), "page_no": page_no})
                    else:
                        item_type = "divider" if (paragraph.is_bic_candidate or paragraph.block_type == "divider" or len(text) <= 12) else "subheading"
                        current.items.append({"type": item_type, "text": text, "level": max(2, min(3, paragraph.heading_level or 2)), "page_no": page_no})
                else:
                    current.items.append({"type": "paragraph", "spans": _copy_spans(paragraph), "page_no": page_no})
        flush()
        return chapters

    last_chapter_page = -10
    recent_chapter_pages: Dict[str, int] = {}
    for entry in deduped:
        page_no = int(entry.get("page_no", 0))
        if entry.get("type") == "illustration":
            illust_title = str(entry.get("chapter_title", "") or "").strip()
            if illust_title:
                flush()
                current = EpubChapter(illust_title, hide_heading=True)
                last_chapter_page = page_no
            current.items.append({
                "type": "illustration",
                "image": entry.get("image"),
                "image_path": entry.get("image_path"),
                "image_size": entry.get("image_size"),
                "page_no": page_no,
                "source_name": entry.get("source_name", ""),
                "reason": entry.get("reason", ""),
                "page_fingerprint": entry.get("page_fingerprint", ""),
                "is_cover": bool(entry.get("is_cover", page_no == 1 and not chapters and not current.items)),
            })
            continue
        paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
        if not paragraphs:
            continue
        is_toc = is_printed_toc_page(paragraphs)
        if is_toc and not current_is_toc:
            flush()
            toc_title = "目次" if any(re.search(r"[\u3040-\u30FF\u4E00-\u9FFF]", _clean_ruby(p.plain_text)) for p in paragraphs) else "Table of Contents"
            current = EpubChapter(toc_title)
            current_is_toc = True
            current.items.append({"type": "heading", "text": toc_title, "level": 1, "page_no": page_no})
        elif current_is_toc and not is_toc:
            flush()
        if is_toc:
            for paragraph in paragraphs:
                text = _clean_ruby(paragraph.plain_text).strip()
                if not text or is_toc_title_text(text) or paragraph.block_type == "toc_title":
                    continue
                if paragraph.is_scene_break:
                    current.items.append({"type": "scene_break", "text": _scene_text(text, scene_break_style), "page_no": page_no})
                else:
                    current.items.append({"type": "toc_entry", "spans": _copy_spans(paragraph), "page_no": page_no})
            continue
        paragraphs = _merge_roman_headings(paragraphs)
        for para_idx, paragraph in enumerate(paragraphs):
            text = _clean_ruby(paragraph.plain_text).strip()
            if not text:
                continue
            if paragraph.is_scene_break:
                current.items.append({"type": "scene_break", "text": _scene_text(text, scene_break_style), "page_no": page_no})
            else:
                toc_matched_title = _match_printed_toc(text, paragraph, para_idx, printed_toc_titles)
                if toc_matched_title or is_chapter_heading(paragraph, strict_tags=False):
                    title = toc_matched_title or text
                    t_key = _plain_key(title)
                    if t_key and len(t_key) >= 2 and t_key in recent_chapter_pages:
                        current.items.append({"type": "paragraph", "spans": _copy_spans(paragraph), "page_no": page_no})
                        continue
                    flush()
                    current = EpubChapter(title, [{"type": "heading", "text": title, "level": 1, "page_no": page_no}])
                    last_chapter_page = page_no
                    if t_key:
                        recent_chapter_pages[t_key] = page_no
                elif is_section_heading(paragraph, strict_tags=False):
                    item_type = "divider" if len(text) <= 12 else "subheading"
                    current.items.append({"type": item_type, "text": text, "level": max(2, min(3, paragraph.heading_level or 2)), "page_no": page_no})
                else:
                    current.items.append({"type": "paragraph", "spans": _copy_spans(paragraph), "page_no": page_no})
    flush()
    return chapters
