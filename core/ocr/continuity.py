import re
from typing import Dict, List

from core.ocr.local_fix import merge_consecutive_special_paragraphs
from core.ocr.models import OCRParagraph, TextSpan
from core.ocr.rules import is_heading_like_text, is_scene_break_text


_HARD_ENDINGS = (
    "。", "！", "？", "!", "?",
    "」", "』", "】", "）", ")", "》", "〉", "〕", "”", '"', "’", "'",
    "…", "……", "：", ":", "─", "━", "―", "—",
)
_CLOSING_QUOTE_ENDINGS = ("」", "』", "】", "）", ")", "》", "〉", "〕", "”", '"')
_POST_QUOTE_CONTINUATIONS = (
    "、", "。", "！", "？", "!", "?",
    "って", "という", "といった", "と、", "と。",
    "と言", "と思", "と聞", "と見", "と叫", "と呟", "と笑", "と答", "と尋", "と返", "と続", "と頷", "と苦", "と呆",
    "など", "なんか", "なんて", "だけ", "ばかり", "ほど", "くらい", "ぐらい", "まで", "より", "です", "だった",
)
_SINGLE_PARTICLES_AFTER_INLINE_QUOTE = ("と", "は", "が", "を", "に", "で", "の", "も", "へ", "や", "か")
_INLINE_QUOTE_OPENERS = ("「", "『", "（", "(", "【", "《", "〈", "〔")
_QUOTE_PAIRS = {
    "「": "」",
    "『": "』",
    "（": "）",
    "(": ")",
    "【": "】",
    "《": "》",
    "〈": "〉",
    "〔": "〕",
}
_SYMBOL_LINE_PREFIXES = (
    "◆", "◇", "＊", "*", "※", "・", "●", "○", "■", "□", "★", "☆", "▲", "▼",
    "─", "━", "―", "—", "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩",
)
_BULLET_START_RE = re.compile(r"^(?:[0-9０-９]{1,2}[.．、)）]|[・●○■□◆◇★☆※\-－])")
_KEY_VALUE_LINE_RE = re.compile(r"^[^\s。、「」『』]{1,14}[:：]\s*\S+")
_JA_CONTINUATION_END_RE = re.compile(r"[、，っッーをはがにへとでのもやかてしばないうくすつぬふむるれだた]$")


def _has_unclosed_quote_or_paren(text: str) -> bool:
    for op, cl in (("「", "」"), ("『", "』"), ("（", "）"), ("(", ")"), ("【", "】"), ("《", "》"), ("〈", "〉")):
        if text.count(op) > text.count(cl):
            return True
    return False


def _starts_with_inline_quote_continuation(right: str) -> bool:
    if not right or not right.startswith(_INLINE_QUOTE_OPENERS):
        return False
    op = right[0]
    cl = _QUOTE_PAIRS.get(op)
    if not cl:
        return False
    close_idx = right.find(cl, 1)
    if close_idx == -1:
        return False
    after = right[close_idx + 1 :].lstrip()
    if not after:
        return False
    return after.startswith(_POST_QUOTE_CONTINUATIONS) or after.startswith(_SINGLE_PARTICLES_AFTER_INLINE_QUOTE)


def _is_inline_quote_narrative(left: str) -> bool:
    if not left or not left.endswith(_CLOSING_QUOTE_ENDINGS):
        return False
    return not left.lstrip().startswith(_INLINE_QUOTE_OPENERS)


def _can_join(previous: OCRParagraph, following: OCRParagraph) -> bool:
    if previous.is_scene_break or following.is_scene_break:
        return False
    if previous.is_heading or following.is_heading or previous.is_toc_entry or following.is_toc_entry:
        return False
    if previous.is_bic_candidate or following.is_bic_candidate or previous.is_toc_candidate or following.is_toc_candidate:
        return False
    if previous.block_type in {"toc_title", "chapter_heading", "section_heading", "divider", "scene_break", "toc_entry"}:
        return False
    if following.block_type in {"toc_title", "chapter_heading", "section_heading", "divider", "scene_break", "toc_entry"}:
        return False

    raw_right = following.plain_text
    left = previous.plain_text.rstrip()
    right = raw_right.lstrip()
    if not left or not right:
        return False

    if right.startswith(_SYMBOL_LINE_PREFIXES) or _BULLET_START_RE.match(right):
        return False

    left_compact = "".join(left.split())
    right_compact = "".join(right.split())
    if is_heading_like_text(left_compact) or is_heading_like_text(right_compact):
        return False
    if _KEY_VALUE_LINE_RE.match(left) or _KEY_VALUE_LINE_RE.match(right):
        return False

    has_indent = raw_right.startswith(("　", "  ", "	"))

    if _has_unclosed_quote_or_paren(left):
        if not has_indent or not left.endswith(_HARD_ENDINGS):
            return True
        return False

    if has_indent:
        return False

    if right.startswith(_INLINE_QUOTE_OPENERS):
        if not left.endswith(_HARD_ENDINGS):
            return True
        if _is_inline_quote_narrative(left) and _starts_with_inline_quote_continuation(right):
            return True
        return False

    if previous.ends_open:
        return True

    if left.endswith(_CLOSING_QUOTE_ENDINGS):
        if right.startswith(_POST_QUOTE_CONTINUATIONS):
            return True
        if _is_inline_quote_narrative(left) and right.startswith(_SINGLE_PARTICLES_AFTER_INLINE_QUOTE):
            return True
        return False
    if left.endswith(_HARD_ENDINGS):
        return False

    if len(left_compact) <= 12 and not _JA_CONTINUATION_END_RE.search(left_compact) and not right.startswith(_POST_QUOTE_CONTINUATIONS):
        return False

    return True


def _merge_pair(left: OCRParagraph, right: OCRParagraph) -> None:
    left.spans.extend(right.spans)
    left.ends_open = bool(right.ends_open)


def _repair_unmatched_closing_quotes(ordered: List[Dict]) -> None:
    open_kagi = 0
    open_niju = 0
    for entry in ordered:
        if entry.get("type") != "text":
            continue
        for paragraph in entry.get("paragraphs", []):
            if (
                paragraph.is_scene_break
                or paragraph.is_heading
                or paragraph.is_toc_entry
                or paragraph.is_bic_candidate
                or paragraph.is_toc_candidate
                or paragraph.block_type in {"toc_title", "chapter_heading", "section_heading", "divider", "scene_break", "toc_entry"}
            ):
                open_kagi = 0
                open_niju = 0
                continue
            txt = paragraph.plain_text.strip()
            if not txt:
                continue
            k_open = txt.count("「")
            k_close = txt.count("」")
            n_open = txt.count("『")
            n_close = txt.count("』")
            if open_kagi == 0 and k_open == 0 and k_close == 1 and txt.endswith("」") and paragraph.spans:
                first_span = paragraph.spans[0]
                leading = len(first_span.text) - len(first_span.text.lstrip())
                first_span.text = first_span.text[:leading] + "「" + first_span.text[leading:]
                k_open = 1
            elif open_niju == 0 and n_open == 0 and n_close == 1 and txt.endswith("』") and paragraph.spans:
                first_span = paragraph.spans[0]
                leading = len(first_span.text) - len(first_span.text.lstrip())
                first_span.text = first_span.text[:leading] + "『" + first_span.text[leading:]
                n_open = 1
            open_kagi = max(0, open_kagi + k_open - k_close)
            open_niju = max(0, open_niju + n_open - n_close)


def merge_page_continuations(entries: List[Dict]) -> List[Dict]:
    ordered = sorted(entries, key=lambda item: int(item.get("page_no", 0)))
    for entry in ordered:
        if entry.get("type") != "text":
            continue
        paragraphs = merge_consecutive_special_paragraphs(entry.get("paragraphs", []))
        entry["paragraphs"] = paragraphs
        for paragraph in paragraphs:
            actual_scene_break = is_scene_break_text(paragraph.plain_text)
            paragraph.is_scene_break = actual_scene_break
            if paragraph.block_type == "scene_break" and not actual_scene_break:
                paragraph.block_type = "paragraph"
                paragraph.is_heading = False
                paragraph.heading_level = 0
        index = 0
        while index + 1 < len(paragraphs):
            if _can_join(paragraphs[index], paragraphs[index + 1]):
                _merge_pair(paragraphs[index], paragraphs[index + 1])
                paragraphs.pop(index + 1)
            else:
                index += 1
        for index, paragraph in enumerate(paragraphs):
            paragraph.reading_order = index
    previous_entry = None
    for entry in ordered:
        if entry.get("type") != "text" or previous_entry is None or previous_entry.get("type") != "text":
            previous_entry = entry
            continue
        if int(entry.get("page_no", 0)) != int(previous_entry.get("page_no", 0)) + 1:
            previous_entry = entry
            continue
        previous_paragraphs = previous_entry.get("paragraphs", [])
        current_paragraphs = entry.get("paragraphs", [])
        if not previous_paragraphs or not current_paragraphs:
            previous_entry = entry
            continue
        left = previous_paragraphs[-1]
        right = current_paragraphs[0]
        if _can_join(left, right):
            _merge_pair(left, right)
            current_paragraphs.pop(0)
            left.reading_order = max(0, int(left.reading_order))
            for index, paragraph in enumerate(current_paragraphs):
                paragraph.reading_order = index
        previous_entry = entry
    _repair_unmatched_closing_quotes(ordered)
    return ordered
