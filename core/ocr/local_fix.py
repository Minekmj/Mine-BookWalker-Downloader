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


def merge_consecutive_title_paragraphs(paragraphs: List[OCRParagraph]):
    if not paragraphs:
        return [], []
    merged: List[OCRParagraph] = []
    logs: List[str] = []
    idx = 0
    n = len(paragraphs)
    while idx < n:
        cur = paragraphs[idx]
        cur_txt = cur.plain_text.strip()
        if not cur_txt:
            idx += 1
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
                joined = " ".join(parts)
                merged.append(
                    OCRParagraph(
                        spans=[TextSpan(joined, bold)],
                        is_heading=True,
                        heading_level=1,
                        block_type="chapter_heading",
                        reading_order=len(merged),
                        is_toc_candidate=True,
                    )
                )
                logs.append(f"{' + '.join(repr(p) for p in parts)} -> {joined!r}")
                idx = j
                continue
        cur.reading_order = len(merged)
        merged.append(cur)
        idx += 1
    return merged, logs


def merge_consecutive_title_entries(entries: List[Dict]):
    ordered = sorted(entries, key=lambda item: int(item.get("page_no", 0)))
    events = []
    for ent in ordered:
        if ent.get("type") != "text":
            continue
        m_paras, m_logs = merge_consecutive_title_paragraphs(ent.get("paragraphs", []))
        if m_logs:
            ent["paragraphs"] = m_paras
            p_no = int(ent.get("page_no", 0))
            for d in m_logs:
                events.append((p_no, p_no, d))
    prev_ent = None
    for ent in ordered:
        if ent.get("type") != "text":
            prev_ent = ent
            continue
        cur_paras = [p for p in ent.get("paragraphs", []) if p.plain_text.strip() or p.is_scene_break]
        if not cur_paras:
            continue
        if prev_ent is not None and prev_ent.get("type") == "text":
            prev_paras = [p for p in prev_ent.get("paragraphs", []) if p.plain_text.strip() or p.is_scene_break]
            if prev_paras and prev_paras[-1].is_toc_candidate and not prev_paras[-1].is_scene_break:
                while cur_paras and cur_paras[0].is_toc_candidate and not cur_paras[0].is_scene_break:
                    a_txt = prev_paras[-1].plain_text.strip()
                    b_txt = cur_paras[0].plain_text.strip()
                    joined = f"{a_txt} {b_txt}".strip()
                    bold = prev_paras[-1].is_all_bold or cur_paras[0].is_all_bold
                    prev_paras[-1] = OCRParagraph(
                        spans=[TextSpan(joined, bold)],
                        is_heading=True,
                        heading_level=1,
                        block_type="chapter_heading",
                        reading_order=len(prev_paras) - 1,
                        is_toc_candidate=True,
                    )
                    cur_paras.pop(0)
                    for i_u, p_u in enumerate(cur_paras):
                        p_u.reading_order = i_u
                    prev_ent["paragraphs"] = prev_paras
                    ent["paragraphs"] = cur_paras
                    events.append((int(prev_ent.get("page_no", 0)), int(ent.get("page_no", 0)), f"{a_txt!r} + {b_txt!r} -> {joined!r}"))
        prev_ent = ent
    return events


def apply_local_pre_corrections(entries: List[Dict]) -> int:
    fixed = 0
    ordered = sorted(entries, key=lambda item: int(item.get("page_no", 0)))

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


_LUMPED_TOC_HEAD_RE = re.compile(
    r"^(目次|もくじ|목차|차례|Table\s+of\s+Contents|Contents)[\s\u3000:：]+(.+)$",
    re.IGNORECASE,
)
_LUMPED_TOC_SPLIT_RE = re.compile(
    r"[\s\u3000]+(?=(?:第[一二三四五六七八九十百千0-9０-９]+[章話部節編]|プロローグ|エピローグ|序章|終章|番外編|外伝|あとがき|幕間|Interlude|Prologue|Epilogue|프롤로그|에필로그|제\s*\d+\s*[장화부절]))",
    re.IGNORECASE,
)


def split_lumped_toc_text(plain: str) -> List[tuple]:
    s = (plain or "").strip()
    m = _LUMPED_TOC_HEAD_RE.match(s)
    if not m:
        return []
    toc_head = m.group(1).strip()
    rest = m.group(2).strip()
    parts = [p.strip() for p in _LUMPED_TOC_SPLIT_RE.split(rest) if p.strip()]
    if len(parts) < 2:
        return []
    out = [(toc_head, "toc_title")]
    for part in parts:
        out.append((part, "toc_entry"))
    return out


def split_lumped_toc_paragraphs(paragraphs: List[OCRParagraph]) -> List[OCRParagraph]:
    if not paragraphs:
        return paragraphs
    out: List[OCRParagraph] = []
    changed = False
    for p in paragraphs:
        parts = split_lumped_toc_text(p.plain_text)
        if parts:
            changed = True
            for txt_part, role in parts:
                out.append(
                    OCRParagraph(
                        spans=[TextSpan(txt_part, False)],
                        is_scene_break=False,
                        is_heading=False,
                        heading_level=0,
                        block_type=role,
                        reading_order=len(out),
                        is_toc_entry=(role == "toc_entry"),
                        is_toc_candidate=False,
                        is_bic_candidate=False,
                    )
                )
        else:
            p.reading_order = len(out)
            out.append(p)
    return out if changed else paragraphs
