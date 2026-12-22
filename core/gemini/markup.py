import json
import re
from typing import List, Tuple

from core.ocr import TextSpan

_BOLD_TAG_RE = re.compile(r"(<b>.*?</b>)", re.IGNORECASE | re.DOTALL)
_MD_BOLD_RE = re.compile(r"(\*\*.*?\*\*)")
_BOLD_TAG_TOKEN_RE = re.compile(r"(</?b>)", re.IGNORECASE)
_TAG_BLOCK_RE = re.compile(r"<(title|bic|ft|toc_title|toc_entry)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_STRAY_STRUCT_RE = re.compile(r"</?(?:title|bic|ft|toc_title|toc_entry|font|span)\b[^>]*>", re.IGNORECASE)
_RUBY_BLOCK_RE = re.compile(r"<ruby\b[^>]*>(.*?)</ruby>", re.IGNORECASE | re.DOTALL)
_RT_RP_RE = re.compile(r"<(?:rt|rp)\b[^>]*>.*?</(?:rt|rp)>", re.IGNORECASE | re.DOTALL)
_STRAY_RUBY_TAG_RE = re.compile(r"</?(?:ruby|rt|rp|font|span)\b[^>]*>", re.IGNORECASE)
_CUSTOM_RUBY_RE = re.compile(r"<r>([^<>]+)<p>([^<>]+)</p></r>", re.IGNORECASE)
_CUSTOM_RUBY_BOLD_INNER_RE = re.compile(r"<r>\s*<b>([^<>]+)</b>\s*<p>([^<>]+)</p>\s*</r>", re.IGNORECASE)
_CUSTOM_RUBY_P_BLOCK_RE = re.compile(r"<p\b[^>]*>[^<>]*</p>", re.IGNORECASE)
_STRAY_CUSTOM_RUBY_RE = re.compile(r"</?(?:r|p)\b[^>]*>", re.IGNORECASE)


def sanitize_custom_ruby_tags(text: str) -> str:
    if not text or "<" not in text:
        return text
    text = _CUSTOM_RUBY_BOLD_INNER_RE.sub(r"<b><r>\1<p>\2</p></r></b>", text)
    placeholders = []

    def _keep(m):
        base = m.group(1)
        ruby = m.group(2)
        if not base.strip() or not ruby.strip():
            return base
        idx = len(placeholders)
        placeholders.append(f"<r>{base}<p>{ruby}</p></r>")
        return f"\x00RUBY{idx}\x00"

    cleaned = _CUSTOM_RUBY_RE.sub(_keep, text)
    cleaned = _CUSTOM_RUBY_P_BLOCK_RE.sub("", cleaned)
    cleaned = _STRAY_CUSTOM_RUBY_RE.sub("", cleaned)
    for idx, val in enumerate(placeholders):
        cleaned = cleaned.replace(f"\x00RUBY{idx}\x00", val)
    return cleaned


def strip_structure_tags(text: str) -> str:
    if not text or "<" not in text:
        return text
    return _STRAY_STRUCT_RE.sub("", text)


def strip_ft_tags(text: str) -> str:
    return strip_structure_tags(text)


def parse_inline_bold_spans(text: str, whole_bold: bool = False) -> List[TextSpan]:
    text = sanitize_custom_ruby_tags(strip_structure_tags(text))
    if "<b>" in text.lower():
        parts = _BOLD_TAG_RE.split(text)
        spans: List[TextSpan] = []
        for p in parts:
            if not p:
                continue
            low = p.lower()
            if low.startswith("<b>") and low.endswith("</b>"):
                inner = p[3:-4]
                if inner:
                    spans.append(TextSpan(inner, True))
            else:
                spans.append(TextSpan(p, False))
        return spans or [TextSpan(text, whole_bold)]

    if "**" in text:
        parts = _MD_BOLD_RE.split(text)
        spans = []
        for p in parts:
            if not p:
                continue
            if p.startswith("**") and p.endswith("**") and len(p) > 4:
                spans.append(TextSpan(p[2:-2], True))
            else:
                spans.append(TextSpan(p, False))
        return spans or [TextSpan(text, whole_bold)]

    return [TextSpan(text, whole_bold)]


def split_merged_paragraph_lines(raw_text: str) -> List[str]:
    result: List[str] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        out: List[str] = []
        depth = 0
        in_bold = False
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "<":
                m = _BOLD_TAG_TOKEN_RE.match(line, i)
                if m:
                    tag = m.group(1)
                    in_bold = not tag.lower().startswith("</")
                    out.append(tag)
                    i = m.end()
                    continue
            ch = line[i]
            out.append(ch)
            if ch in ("「", "『"):
                depth += 1
                i += 1
                continue
            if ch in ("」", "』"):
                if depth > 0:
                    depth -= 1
                if depth == 0:
                    j = i + 1
                    while j < n and line[j] in (" ", "\t", "\u3000"):
                        j += 1
                    next_ch = line[j] if j < n else ""
                    if next_ch in ("「", "『"):
                        if in_bold:
                            out.append("</b>")
                        out.append("\n")
                        if in_bold:
                            out.append("<b>")
                        i = j
                        continue
                i += 1
                continue
            if ch in ("。", "！", "？", "!", "?") and depth == 0:
                j = i + 1
                if j < n and line[j] == "\u3000":
                    while j < n and line[j] in (" ", "\t", "\u3000"):
                        j += 1
                    if j < n:
                        if in_bold:
                            out.append("</b>")
                        out.append("\n")
                        if in_bold:
                            out.append("<b>")
                        i = j
                        continue
                k = i + 1
                while k < n and line[k] in (" ", "\t", "\u3000"):
                    k += 1
                if k < n and line[k] in ("「", "『"):
                    if in_bold:
                        out.append("</b>")
                    out.append("\n")
                    if in_bold:
                        out.append("<b>")
                    i = k
                    continue
            i += 1
        joined = "".join(out)
        for sub in joined.splitlines():
            cleaned = sub.strip()
            if cleaned and cleaned not in ("<b></b>", "<b>", "</b>"):
                result.append(cleaned)
    return result


def _split_physical_lines(raw_text: str) -> List[str]:
    out: List[str] = []
    for raw_line in raw_text.splitlines():
        cleaned = raw_line.strip()
        if cleaned and cleaned not in ("<b></b>", "<b>", "</b>"):
            out.append(cleaned)
    return out


def extract_tagged_segments(raw_text: str, split_inline: bool = False) -> List[Tuple[str, str]]:
    if not raw_text:
        return []
    low = raw_text.lower()
    if "<title" not in low and "<bic" not in low and "<ft" not in low and "<toc_title" not in low and "<toc_entry" not in low:
        lines = split_merged_paragraph_lines(raw_text) if split_inline else _split_physical_lines(raw_text)
        return [(line, "") for line in lines]
    segments: List[Tuple[str, str]] = []
    pos = 0
    in_bold = False
    for match in _TAG_BLOCK_RE.finditer(raw_text):
        before = raw_text[pos:match.start()]
        if before:
            clean_before = strip_structure_tags(before)
            for tag_m in _BOLD_TAG_TOKEN_RE.finditer(clean_before):
                in_bold = not tag_m.group(1).lower().startswith("</")
            for line in (split_merged_paragraph_lines(clean_before) if split_inline else _split_physical_lines(clean_before)):
                segments.append((line, ""))
        raw_tag = match.group(1).lower()
        seg_tag = raw_tag if raw_tag in ("bic", "toc_title", "toc_entry") else "title"
        inner = strip_structure_tags(match.group(2)).strip()
        if inner:
            if in_bold and "<b" not in inner.lower():
                inner = f"<b>{inner}</b>"
            for tag_m in _BOLD_TAG_TOKEN_RE.finditer(match.group(2)):
                in_bold = not tag_m.group(1).lower().startswith("</")
            for sub in inner.splitlines():
                s = sub.strip()
                if s and s not in ("<b></b>", "<b>", "</b>"):
                    segments.append((s, seg_tag))
        pos = match.end()
    tail = raw_text[pos:]
    if tail:
        clean_tail = strip_structure_tags(tail)
        for line in (split_merged_paragraph_lines(clean_tail) if split_inline else _split_physical_lines(clean_tail)):
            segments.append((line, ""))
    return segments


def _is_rate_limit_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(tok in s for tok in ("429", "resource_exhausted", "rate limit", "quota", "too many requests"))


def _is_json_parse_error(exc: Exception) -> bool:
    if isinstance(exc, json.JSONDecodeError):
        return True
    s = str(exc).lower()
    return any(
        tok in s
        for tok in (
            "unterminated",
            "expecting value",
            "expecting ','",
            "expecting ':'",
            "delimiter",
            "control character",
            "extra data",
            "invalid \\escape",
            "jsondecodeerror",
        )
    )


def _is_empty_response_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return "empty" in s or "비어" in s


def _is_transient_gemini_error(exc: Exception) -> bool:
    if _is_rate_limit_error(exc):
        return True
    s = str(exc).lower()
    return any(
        tok in s
        for tok in (
            "503", "unavailable", "high demand", "overloaded",
            "500", "502", "504", "internal",
            "timeout", "timed out", "connection", "reset", "temporarily", "broken pipe", "remoteprotocol", "eof", "ssl", "closed", "disconnect", "aborted",
            "empty", "비어",
        )
    )


def _has_repetition_loop(text: str) -> bool:
    if len(text) < 80:
        return False
    return bool(re.search(r"(.{12,40})\1{4,}", text))


def strip_custom_ruby_to_base(text: str) -> str:
    if not text or "<" not in text:
        return text
    cleaned = _CUSTOM_RUBY_BOLD_INNER_RE.sub(r"<b>\1</b>", text)
    cleaned = _CUSTOM_RUBY_RE.sub(r"\1", cleaned)
    cleaned = _CUSTOM_RUBY_P_BLOCK_RE.sub("", cleaned)
    return _STRAY_CUSTOM_RUBY_RE.sub("", cleaned)


def strip_ruby_tags(text: str) -> str:
    if not text or "<" not in text:
        return text

    def _repl(m):
        inner = _RT_RP_RE.sub("", m.group(1))
        return _STRAY_RUBY_TAG_RE.sub("", inner)

    cleaned = _RUBY_BLOCK_RE.sub(_repl, text)
    cleaned = _RT_RP_RE.sub("", cleaned)
    cleaned = _STRAY_RUBY_TAG_RE.sub("", cleaned)
    return cleaned


def _loads_json_relaxed(raw_text: str):
    text = (raw_text or "").strip()
    m = re.search(r"\{[\s\S]*\}", text)
    candidate = m.group(0) if m else text
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as orig_exc:
        repaired = re.sub(r",(\s*[}\]])", r"\1", candidate)
        repaired = re.sub(r'([}\]0-9]|true|false|null)\s+(?=["{\[])', r"\1, ", repaired)
        repaired = re.sub(r'"\s+(?="[^"]+"\s*:)', '", ', repaired)
        repaired = re.sub(r'"\s+(?=["{\[])', '", ', repaired)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            try:
                obj, _ = json.JSONDecoder().raw_decode(repaired)
                return obj
            except Exception:
                raise orig_exc

def validate_inline_markup_tags(text: str) -> List[str]:
    if not text or "<" not in text:
        return []
    errors: List[str] = []
    if re.search(r"<r>\s*<b>", text, re.IGNORECASE):
        errors.append("nested_bold_in_ruby")
    b_depth = 0
    for m in _BOLD_TAG_TOKEN_RE.finditer(text):
        tok = m.group(1).lower()
        if tok == "<b>":
            b_depth += 1
        else:
            b_depth -= 1
            if b_depth < 0:
                errors.append("unmatched_close_b")
                break
    if b_depth > 0:
        errors.append("unclosed_b")
    if re.search(r"<b>\s*</b>", text, re.IGNORECASE):
        errors.append("empty_b")
    if re.search(r"<p\b[^>]*>\s*</p>", text, re.IGNORECASE):
        errors.append("empty_p")
    placeholders = []

    def _mask(m):
        base = m.group(1)
        ruby = m.group(2)
        if not base.strip() or not ruby.strip():
            errors.append("empty_ruby_part")
            return ""
        idx = len(placeholders)
        placeholders.append(m.group(0))
        return f"\x00R{idx}\x00"

    masked = _CUSTOM_RUBY_RE.sub(_mask, text)
    if _STRAY_CUSTOM_RUBY_RE.search(masked):
        errors.append("malformed_ruby_tag")
    return errors


def strip_unbalanced_bold_tags(text: str) -> str:
    if not text or "<" not in text:
        return text
    if not re.search(r"</?b>", text, re.IGNORECASE):
        return text
    b_depth = 0
    bad = False
    for m in _BOLD_TAG_TOKEN_RE.finditer(text):
        if m.group(1).lower() == "<b>":
            b_depth += 1
        else:
            b_depth -= 1
            if b_depth < 0:
                bad = True
                break
    if bad or b_depth != 0:
        return _BOLD_TAG_TOKEN_RE.sub("", text)
    return re.sub(r"<b>\s*</b>", "", text, flags=re.IGNORECASE)

