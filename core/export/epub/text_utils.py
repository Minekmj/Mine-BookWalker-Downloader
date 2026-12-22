import hashlib
import html
import io
import re
from typing import List

from core.export.epub.patterns import INVALID_XML_RE, PAGE_SUFFIX_RE
from core.ocr import OCRParagraph, TextSpan

RUBY_BLOCK_RE = re.compile(r"<ruby\b[^>]*>(.*?)</ruby>", re.I | re.S)
RT_RP_RE = re.compile(r"<(?:rt|rp)\b[^>]*>.*?</(?:rt|rp)>", re.I | re.S)
STRAY_RUBY_RE = re.compile(r"</?(?:ruby|rt|rp|r|p|ft|bic|title|toc_title|toc_entry)\b[^>]*>", re.I)
CUSTOM_RUBY_RE = re.compile(r"<r>([^<>]+)<p>([^<>]+)</p></r>", re.I)
CUSTOM_P_BLOCK_RE = re.compile(r"<p\b[^>]*>[^<>]*</p>", re.I)


def _clean_ruby(text: str) -> str:
    if not text or "<" not in text:
        return text
    value = CUSTOM_RUBY_RE.sub(r"\1", text)
    value = CUSTOM_P_BLOCK_RE.sub("", value)
    value = RUBY_BLOCK_RE.sub(lambda match: STRAY_RUBY_RE.sub("", RT_RP_RE.sub("", match.group(1))), value)
    return STRAY_RUBY_RE.sub("", RT_RP_RE.sub("", value))


def _render_text_with_ruby_html(text: str) -> str:
    if not text or "<" not in text:
        return _xml_safe(text)
    parts = []
    pos = 0
    for m in CUSTOM_RUBY_RE.finditer(text):
        if m.start() > pos:
            parts.append(_xml_safe(text[pos:m.start()]))
        raw_base = m.group(1)
        raw_ruby = m.group(2)
        base = html.escape(INVALID_XML_RE.sub("", raw_base), quote=True)
        if not raw_ruby.strip():
            parts.append(base)
        else:
            ruby = html.escape(INVALID_XML_RE.sub("", raw_ruby), quote=True)
            parts.append(f"<ruby>{base}<rt>{ruby}</rt></ruby>")
        pos = m.end()
    if pos < len(text):
        parts.append(_xml_safe(text[pos:]))
    return "".join(parts)


def _xml_safe(text: str) -> str:
    return html.escape(INVALID_XML_RE.sub("", _clean_ruby(text or "")), quote=True)


def _plain_key(text: str) -> str:
    return re.sub(r"[\s　\\-‐‑‒–—:：,，.。・…⋯]+", "", _clean_ruby(text or "")).casefold()


def _image_bytes(image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


def _image_digest(image) -> str:
    return hashlib.sha256(_image_bytes(image)).hexdigest()


def _copy_spans(paragraph: OCRParagraph) -> List[TextSpan]:
    out = []
    for span in paragraph.spans:
        raw = span.text or ""
        if "<" in raw:
            from core.gemini.markup import sanitize_custom_ruby_tags
            raw = sanitize_custom_ruby_tags(raw)
            saved = []
            def _mask(match):
                idx = len(saved)
                saved.append(match.group(0))
                return f"\x00RUBY{idx}\x00"
            raw = CUSTOM_RUBY_RE.sub(_mask, raw)
            raw = RUBY_BLOCK_RE.sub(lambda match: STRAY_RUBY_RE.sub("", RT_RP_RE.sub("", match.group(1))), raw)
            raw = STRAY_RUBY_RE.sub("", RT_RP_RE.sub("", raw))
            for idx, orig in enumerate(saved):
                raw = raw.replace(f"\x00RUBY{idx}\x00", orig)
        out.append(TextSpan(raw, span.is_bold))
    return out


def _render_spans_html(spans: List[TextSpan]) -> str:
    return "".join(
        f"<strong>{_render_text_with_ruby_html(span.text)}</strong>" if span.is_bold else _render_text_with_ruby_html(span.text)
        for span in spans
    )


def _toc_text(spans: List[TextSpan]) -> str:
    value = _clean_ruby("".join(span.text for span in spans)).strip()
    return PAGE_SUFFIX_RE.sub("", value).strip(" .…⋯・\t　")