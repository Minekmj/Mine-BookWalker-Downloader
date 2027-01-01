import re
from typing import Dict, List, Optional, Tuple

from core.ocr.local_fix import merge_consecutive_special_paragraphs
from core.ocr.models import OCRParagraph
from core.ocr.rules import is_heading_like_text, is_scene_break_text

_CUSTOM_RUBY_RE = re.compile(r"<r>([^<>]+)<p>([^<>]+)</p></r>", re.IGNORECASE)


def _strip_ruby_base(text: str) -> str:
    if not text or "<" not in text:
        return text
    return _CUSTOM_RUBY_RE.sub(r"\1", text)


_SENTENCE_ENDINGS = ("。", "！", "？", "!", "?", ".")
_SIGN_OFF_END_RE = re.compile(r"(?:一同|各位|敬具|以上)$")
_CLOSING_QUOTE_ENDINGS = (
    "」", "』", "】", "）", ")", "〕", "”", '"', "’", "'",
    "》", "〉", "＞", ">", "»", "›",
)
_HARD_ENDINGS = _SENTENCE_ENDINGS + _CLOSING_QUOTE_ENDINGS + ("♡", "♥", "♪", "♫")
_BASE_CONTINUATION_END_CHARS = ("~", "〜", "～", ",", "，", "、", ";", "；", ":", "：")
_DASH_END_CHARS = ("-", "－", "―", "─", "━", "—", "–", "−")
_ELLIPSIS_END_CHARS = ("…", "⋯", "‥")
_CONTINUATION_START_DASHES = ("-", "－", "―", "─", "━", "—", "–", "−", "…", "⋯", "‥")
_DASH_DIALOGUE_PREFIXES = ("――", "——", "──", "━━", "--", "－－")
_POST_QUOTE_CONTINUATIONS = (
    "、", "。", "！", "？", "!", "?", ".",
    "って", "という", "といった", "と、", "と。",
    "と言", "と思", "と聞", "と見", "と叫", "と呟", "と笑", "と答", "と尋", "と返", "と続", "と頷", "と苦", "と呆",
    "など", "なんか", "なんて", "だけ", "ばかり", "ほど", "くらい", "ぐらい", "まで", "より", "です", "だった",
)
_SINGLE_PARTICLES_AFTER_INLINE_QUOTE = ("と", "は", "が", "を", "に", "で", "の", "も", "へ", "や", "か")
_INLINE_QUOTE_OPENERS = (
    "「", "『", "（", "(", "【", "《", "〈", "〔", "“", "‘", '"', "'",
    "＜", "<", "«", "‹",
)
_QUOTE_PAIRS = {
    "「": "」",
    "『": "』",
    "（": "）",
    "(": ")",
    "【": "】",
    "《": "》",
    "〈": "〉",
    "〔": "〕",
    "“": "”",
    "‘": "’",
    "＜": "＞",
    "<": ">",
    "«": "»",
    "‹": "›",
}
_SYMBOL_LINE_PREFIXES = (
    "◆", "◇", "＊", "*", "※", "・", "●", "○", "■", "□", "★", "☆", "▲", "▼",
    "─", "━", "―", "—", "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩",
)
_BULLET_START_RE = re.compile(r"^(?:[0-9０-９]{1,2}[.．、)）]|[・●○■□◆◇★☆※\-－])")
_KEY_VALUE_LINE_RE = re.compile(r"^[^\s。、「」『』《》〈〉]{1,14}[:：]\s*\S+")
_DATE_HEADER_RE = re.compile(
    r"^(?:[0-9０-９]{2,4}[年/.\-]\s*)?(?:[〇一二三四五六七八九十0-9０-９]{1,2}月[〇一二三四五六七八九十0-9０-９]{1,2}日|[0-9]{1,2}월\s*[0-9]{1,2}일)"
    r"(?:\s*[（(][月火水木金土日월화수목금토일][）)])?(?:[\s\u3000]+\S{0,20})?$"
)
_JA_CONTINUATION_END_RE = re.compile(
    r"[、，っッーをはがにへとでのもやかてしばないうくすつぬふむるれだたずりきぎびぴみべけげせぜねめえおさざわ]$"
)
_JA_TAIL_START_RE = re.compile(
    r"^(?:[。、，,！？!?\.…』」》〉）)\]]|(?:だった|でした|ます|です|ない|った|いた|えた|せた|れた|めた|ねた|べた|けた|げた|た|だ|る|う|く|す|つ|ぬ|ふ|む|れ|て|で|に|を|は|が|も|の|へ|や|か|と))"
)
_KO_TAIL_START_RE = re.compile(
    r"^(?:니다|습니다|읍니다|ㅂ니다|였다|었다|았다|됐다|했다|졌다|겠다|이다|이었다|였어요|었어요|았어요|해요|어요|아요|네요|군요|나요|가요|죠|요|다|까|네|지|고|며|서|면|지만|는데|은|는|이|가|을|를|의|에|에서|로|으로|와|과|도|만)"
    r"(?:[\s.!?…,、。!?'\"”’」』》〉）)]|$)"
)
_TINY_PUNCT_TAIL_RE = re.compile(r"^.{1,3}[.。!！?？]$")
_LEADING_PUNCT_CONTINUATION = (".", "。", "、", "，", ",", "!", "?", "！", "？", "」", "』", "》", "〉", "）", ")", "】", "〕", "＞", ">")


def _build_bracket_sets(
    extra_openers: str = "",
    extra_closers: str = "",
    extra_pairs: Optional[List] = None,
) -> Tuple[Tuple[str, ...], Tuple[str, ...], Dict[str, str]]:
    eo = [ch for ch in (extra_openers or "") if not ch.isspace()]
    ec = [ch for ch in (extra_closers or "") if not ch.isspace()]
    pair_openers: List[str] = []
    pair_closers: List[str] = []
    pairs = dict(_QUOTE_PAIRS)
    for item in (extra_pairs or []):
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            op = str(item[0] or "").strip()
            cl = str(item[1] or "").strip()
            if op:
                pair_openers.append(op)
            if cl:
                pair_closers.append(cl)
            if op and cl and op != cl:
                pairs[op] = cl
    for op, cl in zip(eo, ec):
        if op != cl:
            pairs[op] = cl
    all_eo = eo + pair_openers
    all_ec = ec + pair_closers
    openers = _INLINE_QUOTE_OPENERS + tuple(ch for ch in all_eo if ch not in _INLINE_QUOTE_OPENERS)
    closers = _CLOSING_QUOTE_ENDINGS + tuple(ch for ch in all_ec if ch not in _CLOSING_QUOTE_ENDINGS)
    return openers, closers, pairs


def _starts_with_dash(text: str) -> bool:
    return bool(text) and text.startswith(_DASH_END_CHARS)


def _has_dash(text: str) -> bool:
    return any(ch in text for ch in _DASH_END_CHARS)


def _is_dialogue_line(text: str, openers: Tuple[str, ...]) -> bool:
    t = (text or "").lstrip()
    return t.startswith(openers) or t.startswith(_DASH_DIALOGUE_PREFIXES)


def _ends_with_continuation_punct(
    text: str,
    merge_on_comma_end: bool = True,
    merge_on_ellipsis: bool = False,
    merge_on_dash_end: bool = False,
) -> bool:
    t = (text or "").rstrip()
    if not t:
        return False
    chars: Tuple[str, ...] = ()
    if merge_on_comma_end:
        chars = chars + _BASE_CONTINUATION_END_CHARS
    if merge_on_ellipsis:
        chars = chars + _ELLIPSIS_END_CHARS
    if merge_on_dash_end:
        chars = chars + _DASH_END_CHARS
    return bool(chars) and t.endswith(chars)


def _has_unclosed_quote_or_paren(text: str, pairs: Dict[str, str]) -> bool:
    for op, cl in pairs.items():
        if text.count(op) > text.count(cl):
            return True
    if text.count('"') % 2 == 1:
        return True
    return False


def _starts_with_inline_quote_continuation(right: str, openers: Tuple[str, ...], pairs: Dict[str, str]) -> bool:
    if not right or not right.startswith(openers):
        return False
    op = right[0]
    cl = pairs.get(op)
    if not cl:
        return False
    close_idx = right.find(cl, 1)
    if close_idx == -1:
        return False
    after = right[close_idx + 1 :].lstrip()
    if not after:
        return False
    return after.startswith(_POST_QUOTE_CONTINUATIONS) or after.startswith(_SINGLE_PARTICLES_AFTER_INLINE_QUOTE)


def _is_inline_quote_narrative(left: str, openers: Tuple[str, ...], closers: Tuple[str, ...]) -> bool:
    if not left or not left.endswith(closers):
        return False
    return not left.lstrip().startswith(openers)


def _is_date_header(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > 32:
        return False
    if t.endswith(("。", "、", ".")):
        return False
    return bool(_DATE_HEADER_RE.match(t))


def _is_strong_continuation_start(right: str) -> bool:
    if right.startswith(_LEADING_PUNCT_CONTINUATION):
        return True
    if right.startswith(_POST_QUOTE_CONTINUATIONS):
        return True
    if _KO_TAIL_START_RE.match(right):
        return True
    if _JA_TAIL_START_RE.match(right):
        return True
    if _TINY_PUNCT_TAIL_RE.match(right):
        return True
    return False


def _can_join(
    previous: OCRParagraph,
    following: OCRParagraph,
    merge_mode: str = "end_only",
    stop_at_dialogue_close: bool = True,
    stop_before_dialogue_open: bool = True,
    stop_before_dash_dialogue: bool = True,
    dash_only_with_prev_dash: bool = True,
    dash_exclude_dialogue: bool = True,
    merge_on_ellipsis_end: bool = False,
    merge_on_dash_end: bool = False,
    merge_on_comma_end: bool = True,
    merge_on_unclosed_bracket: bool = True,
    merge_on_ends_open: bool = True,
    merge_on_post_quote_cont: bool = True,
    merge_on_inline_quote_cont: bool = False,
    stop_at_indent: bool = True,
    stop_at_sentence_end: bool = True,
    stop_at_symbol_prefix: bool = True,
    smart_strong_start: bool = False,
    smart_short_line: bool = True,
    extra_dialogue_openers: str = "",
    extra_dialogue_closers: str = "",
    extra_dialogue_pairs: Optional[List] = None,
) -> bool:
    if merge_mode == "off":
        return False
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

    raw_right = _strip_ruby_base(following.plain_text)
    left = _strip_ruby_base(previous.plain_text).rstrip()
    right = raw_right.lstrip()
    if not left or not right:
        return False

    openers, closers, pairs = _build_bracket_sets(extra_dialogue_openers, extra_dialogue_closers, extra_dialogue_pairs)
    hard_endings = (_SENTENCE_ENDINGS + ("♡", "♥", "♪", "♫") if stop_at_sentence_end else ()) + closers

    right_starts_dash = _starts_with_dash(right)
    is_dash_dialogue = right.startswith(_DASH_DIALOGUE_PREFIXES)
    prev_is_dialogue = _is_dialogue_line(left, openers)
    prev_ends_dash = left.endswith(_DASH_END_CHARS)
    prev_has_dash = _has_dash(left)
    unclosed = _has_unclosed_quote_or_paren(left, pairs)
    ends_cont = _ends_with_continuation_punct(
        left,
        merge_on_comma_end=merge_on_comma_end,
        merge_on_ellipsis=merge_on_ellipsis_end,
        merge_on_dash_end=merge_on_dash_end,
    )

    if right_starts_dash:
        if dash_exclude_dialogue and prev_is_dialogue:
            return False
        if stop_at_sentence_end and left.endswith(hard_endings):
            return False
        if dash_only_with_prev_dash and not prev_ends_dash and not prev_has_dash:
            return False
        if stop_before_dash_dialogue and is_dash_dialogue and not prev_ends_dash:
            return False

    is_dash_cont = (
        right_starts_dash
        and (not dash_exclude_dialogue or not prev_is_dialogue)
        and (prev_ends_dash or (prev_has_dash and not is_dash_dialogue))
        and (merge_on_dash_end or not is_dash_dialogue)
    )
    if stop_at_symbol_prefix and not is_dash_cont and (right.startswith(_SYMBOL_LINE_PREFIXES) or _BULLET_START_RE.match(right)):
        return False

    left_compact = "".join(left.split())
    right_compact = "".join(right.split())
    if is_heading_like_text(left_compact) or is_heading_like_text(right_compact):
        return False
    if _is_date_header(left) or _is_date_header(right):
        return False
    if _KEY_VALUE_LINE_RE.match(left) or _KEY_VALUE_LINE_RE.match(right):
        return False

    has_indent = raw_right.startswith(("　", "  ", "\t"))

    if _SIGN_OFF_END_RE.search(left):
        return False

    if left.endswith(closers):
        if merge_on_post_quote_cont:
            if right.startswith(_POST_QUOTE_CONTINUATIONS):
                return True
            if _is_inline_quote_narrative(left, openers, closers) and right.startswith(_SINGLE_PARTICLES_AFTER_INLINE_QUOTE):
                return True
        if stop_at_dialogue_close:
            return False

    if right.startswith(openers):
        if merge_on_inline_quote_cont and _is_inline_quote_narrative(left, openers, closers) and _starts_with_inline_quote_continuation(right, openers, pairs):
            return True
        if stop_before_dialogue_open and not (merge_on_unclosed_bracket and unclosed):
            if stop_at_sentence_end and left.endswith(hard_endings):
                return False
            if left.endswith(_ELLIPSIS_END_CHARS) and not merge_on_ellipsis_end:
                return False
            if left.endswith(_DASH_END_CHARS) and not merge_on_dash_end:
                return False
            if merge_mode == "end_only":
                return False
            return False

    if ends_cont:
        if not stop_before_dialogue_open or not right.startswith(openers) or (merge_on_unclosed_bracket and unclosed):
            return True
        return False

    if merge_on_unclosed_bracket and unclosed:
        if stop_at_sentence_end and left.endswith(_SENTENCE_ENDINGS):
            is_short_quote_tail = (
                len(right_compact) <= 20
                and not right.startswith(openers)
                and right.endswith(closers)
            )
            if (stop_before_dialogue_open and right.startswith(openers)) or (len(left_compact) >= 180 and not is_short_quote_tail):
                return False
        if not (stop_at_indent and has_indent) or not left.endswith(hard_endings):
            return True
        return False

    if stop_at_indent and has_indent:
        return False

    if stop_at_sentence_end and left.endswith(hard_endings):
        return False

    if left.endswith(_ELLIPSIS_END_CHARS) and not merge_on_ellipsis_end:
        return False

    if left.endswith(_DASH_END_CHARS) and not merge_on_dash_end:
        return False

    if merge_on_ends_open and previous.ends_open:
        return True

    if smart_strong_start and _is_strong_continuation_start(right):
        return True

    if merge_mode == "end_only":
        return False

    if smart_short_line and len(left_compact) <= 12 and not _JA_CONTINUATION_END_RE.search(left_compact):
        return False

    return True


def _merge_pair(left: OCRParagraph, right: OCRParagraph) -> None:
    left.spans.extend(right.spans)
    left.ends_open = bool(right.ends_open)


def _repair_unmatched_closing_quotes(ordered: List[Dict]) -> None:
    return


def merge_page_continuations(entries: List[Dict], merge_options: Optional[Dict] = None) -> List[Dict]:
    opts = merge_options or {}
    merge_mode = str(opts.get("merge_mode", "end_only") or "end_only")
    allow_cross_page = bool(opts.get("allow_cross_page", True))
    can_join_kwargs = {
        "merge_mode": merge_mode,
        "stop_at_dialogue_close": bool(opts.get("stop_at_dialogue_close", True)),
        "stop_before_dialogue_open": bool(opts.get("stop_before_dialogue_open", True)),
        "stop_before_dash_dialogue": bool(opts.get("stop_before_dash_dialogue", True)),
        "dash_only_with_prev_dash": bool(opts.get("dash_only_with_prev_dash", True)),
        "dash_exclude_dialogue": bool(opts.get("dash_exclude_dialogue", True)),
        "merge_on_ellipsis_end": bool(opts.get("merge_on_ellipsis_end", False)),
        "merge_on_dash_end": bool(opts.get("merge_on_dash_end", False)),
        "merge_on_comma_end": bool(opts.get("merge_on_comma_end", True)),
        "merge_on_unclosed_bracket": bool(opts.get("merge_on_unclosed_bracket", True)),
        "merge_on_ends_open": bool(opts.get("merge_on_ends_open", True)),
        "merge_on_post_quote_cont": bool(opts.get("merge_on_post_quote_cont", True)),
        "merge_on_inline_quote_cont": bool(opts.get("merge_on_inline_quote_cont", False)),
        "stop_at_indent": bool(opts.get("stop_at_indent", True)),
        "stop_at_sentence_end": bool(opts.get("stop_at_sentence_end", True)),
        "stop_at_symbol_prefix": bool(opts.get("stop_at_symbol_prefix", True)),
        "smart_strong_start": bool(opts.get("smart_strong_start", False)),
        "smart_short_line": bool(opts.get("smart_short_line", True)),
        "extra_dialogue_openers": str(opts.get("extra_dialogue_openers", "") or ""),
        "extra_dialogue_closers": str(opts.get("extra_dialogue_closers", "") or ""),
        "extra_dialogue_pairs": list(opts.get("extra_dialogue_pairs", []) or []),
    }

    def can_join_pair(prev_p: OCRParagraph, next_p: OCRParagraph) -> bool:
        return _can_join(prev_p, next_p, **can_join_kwargs)

    ordered = sorted(entries, key=lambda item: int(item.get("page_no", 0)))
    for entry in ordered:
        if entry.get("type") != "text":
            continue
        raw_paras = list(entry.get("paragraphs", []))
        if any(p.reading_order >= 0 for p in raw_paras):
            raw_paras = [
                p for _, p in sorted(
                    enumerate(raw_paras),
                    key=lambda pair: (pair[1].reading_order if pair[1].reading_order >= 0 else pair[0], pair[0]),
                )
            ]
        paragraphs = merge_consecutive_special_paragraphs(raw_paras)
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
            if can_join_pair(paragraphs[index], paragraphs[index + 1]):
                _merge_pair(paragraphs[index], paragraphs[index + 1])
                paragraphs.pop(index + 1)
            else:
                index += 1
        for index, paragraph in enumerate(paragraphs):
            paragraph.reading_order = index
    if allow_cross_page:
        previous_entry = None
        for entry in ordered:
            if entry.get("type") != "text":
                continue
            current_paragraphs = entry.get("paragraphs", [])
            if not current_paragraphs:
                continue
            if previous_entry is not None:
                previous_paragraphs = previous_entry.get("paragraphs", [])
                if previous_paragraphs and can_join_pair(previous_paragraphs[-1], current_paragraphs[0]):
                    _merge_pair(previous_paragraphs[-1], current_paragraphs[0])
                    current_paragraphs.pop(0)
                    for index, paragraph in enumerate(current_paragraphs):
                        paragraph.reading_order = index
                    if not current_paragraphs:
                        continue
            previous_entry = entry
    _repair_unmatched_closing_quotes(ordered)
    return ordered
