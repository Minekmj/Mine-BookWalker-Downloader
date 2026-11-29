import re
from typing import Dict, List

from core.ocr.models import OCRParagraph, TextSpan
from core.ocr.rules import is_scene_break_text

_SINGLE_SB_CHAR_RE = re.compile(r"^[\*\＊・◆◇■□●○◎★☆※─━\-－―]{1,2}$")


def _plain_compact(text: str) -> str:
    return "".join((text or "").split())


def merge_consecutive_special_paragraphs(paragraphs: List[OCRParagraph]) -> List[OCRParagraph]:
    if not paragraphs:
        return []
    merged: List[OCRParagraph] = []
    idx = 0
    n = len(paragraphs)
    while idx < n:
        cur = paragraphs[idx]
        cur_txt = cur.plain_text.strip()
        if not cur_txt:
            idx += 1
            continue

        if not cur.is_bic_candidate and not cur.is_toc_candidate and (cur.is_scene_break or is_scene_break_text(cur_txt)) and _SINGLE_SB_CHAR_RE.match(cur_txt):
            group = [cur_txt]
            j = idx + 1
            while j < n:
                nxt_txt = paragraphs[j].plain_text.strip()
                if not paragraphs[j].is_bic_candidate and not paragraphs[j].is_toc_candidate and (paragraphs[j].is_scene_break or is_scene_break_text(nxt_txt)) and _SINGLE_SB_CHAR_RE.match(nxt_txt):
                    group.append(nxt_txt)
                    j += 1
                else:
                    break
            if len(group) >= 2:
                combined = "***" if all(g == "*" for g in group) else "＊　＊　＊"
                merged.append(
                    OCRParagraph(
                        spans=[TextSpan(combined, False)],
                        is_scene_break=True,
                        block_type="scene_break",
                        reading_order=len(merged),
                    )
                )
                idx = j
                continue

        if cur.is_bic_candidate and not cur.is_scene_break:
            parts = [cur_txt]
            bold = cur.is_all_bold
            j = idx + 1
            while j < n:
                nxt = paragraphs[j]
                nxt_txt = nxt.plain_text.strip()
                if nxt.is_bic_candidate and not nxt.is_scene_break and nxt_txt:
                    parts.append(nxt_txt)
                    bold = bold or nxt.is_all_bold
                    j += 1
                else:
                    break
            if len(parts) >= 2:
                merged.append(
                    OCRParagraph(
                        spans=[TextSpan(" ".join(parts), bold)],
                        is_heading=True,
                        heading_level=2,
                        block_type="divider",
                        reading_order=len(merged),
                        is_bic_candidate=True,
                    )
                )
                idx = j
                continue

        if cur.is_toc_candidate and not cur.is_scene_break:
            parts = [cur_txt]
            bold = cur.is_all_bold
            j = idx + 1
            while j < n:
                nxt = paragraphs[j]
                nxt_txt = nxt.plain_text.strip()
                if nxt.is_toc_candidate and not nxt.is_scene_break and nxt_txt:
                    parts.append(nxt_txt)
                    bold = bold or nxt.is_all_bold
                    j += 1
                else:
                    break
            if len(parts) >= 2:
                merged.append(
                    OCRParagraph(
                        spans=[TextSpan(" ".join(parts), bold)],
                        is_heading=True,
                        heading_level=1,
                        block_type="chapter_heading",
                        reading_order=len(merged),
                        is_toc_candidate=True,
                    )
                )
                idx = j
                continue

        cur.reading_order = len(merged)
        merged.append(cur)
        idx += 1
    return merged


def apply_local_pre_corrections(entries: List[Dict]) -> int:
    fixed = 0
    ordered = sorted(entries, key=lambda item: int(item.get("page_no", 0)))
    for entry in ordered:
        if entry.get("type") != "text":
            continue
        paras = entry.get("paragraphs", [])
        if not paras:
            continue
        new_paras = merge_consecutive_special_paragraphs(paras)
        if len(new_paras) != len(paras):
            fixed += 1
        entry["paragraphs"] = new_paras

    prev_entry = None
    for entry in ordered:
        if entry.get("type") != "text":
            prev_entry = entry
            continue
        if prev_entry is None or prev_entry.get("type") != "text":
            prev_entry = entry
            continue
        prev_paras = prev_entry.get("paragraphs", [])
        cur_paras = entry.get("paragraphs", [])
        if not prev_paras or not cur_paras:
            prev_entry = entry
            continue
        last_prev = _plain_compact(prev_paras[-1].plain_text)
        first_cur = _plain_compact(cur_paras[0].plain_text)
        if len(first_cur) >= 8 and not cur_paras[0].is_scene_break and not cur_paras[0].is_heading:
            if first_cur == last_prev or (len(last_prev) > len(first_cur) and last_prev.endswith(first_cur)):
                cur_paras.pop(0)
                for i, p in enumerate(cur_paras):
                    p.reading_order = i
                entry["paragraphs"] = cur_paras
                fixed += 1
        prev_entry = entry
    return fixed


def _sb_family(text: str) -> str:
    t = "".join((text or "").split())
    if any(c in t for c in "◆◇"):
        return "diamond"
    if any(c in t for c in "＊*★☆"):
        return "star"
    if any(c in t for c in "─━―-"):
        return "dash"
    if "・" in t:
        return "dot"
    return "other"


def normalize_scene_breaks_in_entries(entries: List[Dict]) -> int:
    from collections import Counter
    family_counts = Counter()
    family_forms = {}
    for entry in entries:
        if entry.get("type") != "text":
            continue
        for p in entry.get("paragraphs", []):
            if p.is_scene_break:
                t = p.plain_text.strip()
                if not t:
                    continue
                fam = _sb_family(t)
                family_counts[fam] += 1
                family_forms.setdefault(fam, Counter())[t] += 1
    if not family_counts:
        return 0
    canonical_by_fam = {}
    for fam, forms in family_forms.items():
        if fam == "diamond":
            multi = [f for f in forms if len("".join(f.split())) >= 2]
            canonical_by_fam[fam] = "◆　◆　◆" if not multi else max(multi, key=lambda x: (forms[x], len(x)))
        elif fam == "star":
            canonical_by_fam[fam] = "＊　＊　＊"
        elif fam == "dash":
            canonical_by_fam[fam] = "───"
        elif fam == "dot":
            canonical_by_fam[fam] = "・　・　・"
        else:
            canonical_by_fam[fam] = forms.most_common(1)[0][0]

    changed = 0
    for entry in entries:
        if entry.get("type") != "text":
            continue
        for p in entry.get("paragraphs", []):
            if p.is_scene_break:
                t = p.plain_text.strip()
                fam = _sb_family(t)
                target = canonical_by_fam.get(fam)
                if target and t != target:
                    p.spans = [TextSpan(target, False)]
                    changed += 1
    return changed
