from core.ocr.local_fix import apply_local_pre_corrections, merge_consecutive_special_paragraphs, merge_consecutive_title_entries, merge_consecutive_title_paragraphs, normalize_scene_breaks_in_entries
from core.ocr.models import OCRParagraph, TextSpan
from core.ocr.rules import (
    AMBIGUOUS_SINGLE_SYMBOL,
    DIALOGUE_STARTS,
    HARD_SENTENCE_ENDINGS,
    HEADING_NO_JOIN_RE,
    KATAKANA_DASH_RE,
    SCENE_BREAK_PATTERN,
    clean_japanese_ocr_artifacts,
    is_heading_like_text,
    is_scene_break_text,
)

__all__ = [
    "AMBIGUOUS_SINGLE_SYMBOL",
    "DIALOGUE_STARTS",
    "HARD_SENTENCE_ENDINGS",
    "HEADING_NO_JOIN_RE",
    "KATAKANA_DASH_RE",
    "OCRParagraph",
    "SCENE_BREAK_PATTERN",
    "TextSpan",
    "apply_local_pre_corrections",
    "merge_consecutive_special_paragraphs",
    "merge_consecutive_title_paragraphs",
    "merge_consecutive_title_entries",
    "normalize_scene_breaks_in_entries",
    "clean_japanese_ocr_artifacts",
    "is_heading_like_text",
    "is_scene_break_text",
]
