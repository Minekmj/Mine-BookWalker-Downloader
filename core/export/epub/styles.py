from dataclasses import dataclass, field
from typing import List


@dataclass
class EpubDesignConfig:
    writing_mode: str = "horizontal"
    font_family: str = "serif"
    custom_font_name: str = ""
    font_size_pct: int = 100
    font_weight: str = "normal"
    line_height: float = 1.85
    letter_spacing_em: float = 0.0
    word_spacing_em: float = 0.0
    text_align: str = "inherit"
    word_break: str = "normal"
    text_indent_em: float = 1.0
    no_indent_dialogue: bool = True
    no_indent_dash_dialogue: bool = False
    dialogue_indent_em: float = 0.0
    dialogue_hanging_indent: bool = False
    dialogue_margin_em: float = 0.30
    para_margin_em: float = 0.30
    para_margin_top_em: float = 0.30
    para_margin_bottom_em: float = 0.30
    body_margin_em: float = 1.2
    body_margin_h_em: float = 1.2
    heading_style: str = "underline"
    heading_size_em: float = 1.45
    heading_align: str = "inherit"
    heading_margin_top_em: float = 1.6
    heading_margin_bottom_em: float = 1.4
    subheading_style: str = "simple"
    ruby_size_em: float = 0.55
    ruby_color: str = ""
    scene_break_style: str = "stars"
    scene_break_margin_em: float = 1.6
    scene_break_spacing_em: float = 0.35
    register_dividers_in_toc: bool = False
    chapter_page_break: bool = True
    illust_page_break: bool = True
    illust_separate_page: bool = False
    cover_enabled: bool = True
    illust_max_width_pct: int = 100
    illust_max_height_vh: int = 94
    illust_margin_em: float = 1.0
    illust_align: str = "center"
    illust_border_radius_px: int = 0
    illust_border_enabled: bool = False
    heading_keep_with_next: bool = True
    widows_orphans: bool = False
    line_break_strict: bool = False
    text_shadow_soft: bool = False
    custom_css: str = ""
    merge_mode: str = "end_only"
    merge_stop_at_dialogue_close: bool = True
    merge_stop_before_dialogue_open: bool = True
    merge_stop_before_dash_dialogue: bool = True
    merge_dash_only_with_prev_dash: bool = True
    merge_dash_exclude_dialogue: bool = True
    merge_on_ellipsis_end: bool = False
    merge_on_dash_end: bool = False
    merge_on_comma_end: bool = True
    merge_on_unclosed_bracket: bool = True
    merge_on_ends_open: bool = True
    merge_on_post_quote_cont: bool = True
    merge_on_inline_quote_cont: bool = False
    merge_stop_at_indent: bool = True
    merge_stop_at_sentence_end: bool = True
    merge_stop_at_symbol_prefix: bool = True
    merge_allow_cross_page: bool = True
    merge_smart_strong_start: bool = False
    merge_smart_short_line: bool = True
    extra_dialogue_openers: str = ""
    extra_dialogue_closers: str = ""
    extra_dialogue_pairs: List[List[str]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "EpubDesignConfig":
        raw_pairs = d.get("epub_extra_dialogue_pairs", [])
        pairs: List[List[str]] = []
        if isinstance(raw_pairs, list):
            for item in raw_pairs:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    op = str(item[0] or "").strip()
                    cl = str(item[1] or "").strip()
                    if op or cl:
                        pairs.append([op, cl])
        base_para = float(d.get("epub_para_margin_em", 0.30))
        base_body = float(d.get("epub_body_margin_em", 1.2))
        return cls(
            writing_mode=str(d.get("epub_writing_mode", "horizontal")),
            font_family=str(d.get("epub_font_family", "serif")),
            custom_font_name=str(d.get("epub_custom_font_name", "") or "").strip(),
            font_size_pct=int(d.get("epub_font_size_pct", 100)),
            font_weight=str(d.get("epub_font_weight", "normal")),
            line_height=float(d.get("epub_line_height", 1.85)),
            letter_spacing_em=float(d.get("epub_letter_spacing_em", 0.0)),
            word_spacing_em=float(d.get("epub_word_spacing_em", 0.0)),
            text_align=str(d.get("epub_text_align", "inherit")),
            word_break=str(d.get("epub_word_break", "normal")),
            text_indent_em=float(d.get("epub_text_indent_em", 1.0)),
            no_indent_dialogue=bool(d.get("epub_no_indent_dialogue", True)),
            no_indent_dash_dialogue=bool(d.get("epub_no_indent_dash_dialogue", False)),
            dialogue_indent_em=float(d.get("epub_dialogue_indent_em", 0.0)),
            dialogue_hanging_indent=bool(d.get("epub_dialogue_hanging_indent", False)),
            dialogue_margin_em=float(d.get("epub_dialogue_margin_em", base_para)),
            para_margin_em=base_para,
            para_margin_top_em=float(d.get("epub_para_margin_top_em", base_para)),
            para_margin_bottom_em=float(d.get("epub_para_margin_bottom_em", base_para)),
            body_margin_em=base_body,
            body_margin_h_em=float(d.get("epub_body_margin_h_em", base_body)),
            heading_style=str(d.get("epub_heading_style", "underline")),
            heading_size_em=float(d.get("epub_heading_size_em", 1.45)),
            heading_align=str(d.get("epub_heading_align", "inherit")),
            heading_margin_top_em=float(d.get("epub_heading_margin_top_em", 1.6)),
            heading_margin_bottom_em=float(d.get("epub_heading_margin_bottom_em", 1.4)),
            subheading_style=str(d.get("epub_subheading_style", "simple")),
            ruby_size_em=float(d.get("epub_ruby_size_em", 0.55)),
            ruby_color=str(d.get("epub_ruby_color", "") or "").strip(),
            scene_break_style=str(d.get("scene_break_style", "stars")),
            scene_break_margin_em=float(d.get("epub_scene_break_margin_em", 1.6)),
            scene_break_spacing_em=float(d.get("epub_scene_break_spacing_em", 0.35)),
            register_dividers_in_toc=bool(d.get("epub_register_dividers_in_toc", False)),
            chapter_page_break=bool(d.get("epub_chapter_page_break", True)),
            illust_page_break=bool(d.get("epub_illust_page_break", True)),
            illust_separate_page=bool(d.get("epub_illust_separate_page", False)),
            cover_enabled=bool(d.get("epub_cover_enabled", True)),
            illust_max_width_pct=int(d.get("epub_illust_max_width_pct", 100)),
            illust_max_height_vh=int(d.get("epub_illust_max_height_vh", 94)),
            illust_margin_em=float(d.get("epub_illust_margin_em", 1.0)),
            illust_align=str(d.get("epub_illust_align", "center")),
            illust_border_radius_px=int(d.get("epub_illust_border_radius_px", 0)),
            illust_border_enabled=bool(d.get("epub_illust_border_enabled", False)),
            heading_keep_with_next=bool(d.get("epub_heading_keep_with_next", True)),
            widows_orphans=bool(d.get("epub_widows_orphans", False)),
            line_break_strict=bool(d.get("epub_line_break_strict", False)),
            text_shadow_soft=bool(d.get("epub_text_shadow_soft", False)),
            custom_css=str(d.get("epub_custom_css", "") or ""),
            merge_mode=str(d.get("epub_merge_mode", "end_only")),
            merge_stop_at_dialogue_close=bool(d.get("epub_merge_stop_at_dialogue_close", True)),
            merge_stop_before_dialogue_open=bool(d.get("epub_merge_stop_before_dialogue_open", True)),
            merge_stop_before_dash_dialogue=bool(d.get("epub_merge_stop_before_dash_dialogue", True)),
            merge_dash_only_with_prev_dash=bool(d.get("epub_merge_dash_only_with_prev_dash", True)),
            merge_dash_exclude_dialogue=bool(d.get("epub_merge_dash_exclude_dialogue", True)),
            merge_on_ellipsis_end=bool(d.get("epub_merge_on_ellipsis_end", False)),
            merge_on_dash_end=bool(d.get("epub_merge_on_dash_end", False)),
            merge_on_comma_end=bool(d.get("epub_merge_on_comma_end", True)),
            merge_on_unclosed_bracket=bool(d.get("epub_merge_on_unclosed_bracket", True)),
            merge_on_ends_open=bool(d.get("epub_merge_on_ends_open", True)),
            merge_on_post_quote_cont=bool(d.get("epub_merge_on_post_quote_cont", True)),
            merge_on_inline_quote_cont=bool(d.get("epub_merge_on_inline_quote_cont", False)),
            merge_stop_at_indent=bool(d.get("epub_merge_stop_at_indent", True)),
            merge_stop_at_sentence_end=bool(d.get("epub_merge_stop_at_sentence_end", True)),
            merge_stop_at_symbol_prefix=bool(d.get("epub_merge_stop_at_symbol_prefix", True)),
            merge_allow_cross_page=bool(d.get("epub_merge_allow_cross_page", True)),
            merge_smart_strong_start=bool(d.get("epub_merge_smart_strong_start", False)),
            merge_smart_short_line=bool(d.get("epub_merge_smart_short_line", True)),
            extra_dialogue_openers=str(d.get("epub_extra_dialogue_openers", "") or ""),
            extra_dialogue_closers=str(d.get("epub_extra_dialogue_closers", "") or ""),
            extra_dialogue_pairs=pairs,
        )

    def to_merge_options(self) -> dict:
        return {
            "merge_mode": self.merge_mode,
            "stop_at_dialogue_close": self.merge_stop_at_dialogue_close,
            "stop_before_dialogue_open": self.merge_stop_before_dialogue_open,
            "stop_before_dash_dialogue": self.merge_stop_before_dash_dialogue,
            "dash_only_with_prev_dash": self.merge_dash_only_with_prev_dash,
            "dash_exclude_dialogue": self.merge_dash_exclude_dialogue,
            "merge_on_ellipsis_end": self.merge_on_ellipsis_end,
            "merge_on_dash_end": self.merge_on_dash_end,
            "merge_on_comma_end": self.merge_on_comma_end,
            "merge_on_unclosed_bracket": self.merge_on_unclosed_bracket,
            "merge_on_ends_open": self.merge_on_ends_open,
            "merge_on_post_quote_cont": self.merge_on_post_quote_cont,
            "merge_on_inline_quote_cont": self.merge_on_inline_quote_cont,
            "stop_at_indent": self.merge_stop_at_indent,
            "stop_at_sentence_end": self.merge_stop_at_sentence_end,
            "stop_at_symbol_prefix": self.merge_stop_at_symbol_prefix,
            "allow_cross_page": self.merge_allow_cross_page,
            "smart_strong_start": self.merge_smart_strong_start,
            "smart_short_line": self.merge_smart_short_line,
            "extra_dialogue_openers": self.extra_dialogue_openers,
            "extra_dialogue_closers": self.extra_dialogue_closers,
            "extra_dialogue_pairs": self.extra_dialogue_pairs,
        }


def _safe_color(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if s.startswith("#") and len(s) in (4, 7) and all(c in "0123456789abcdefABCDEF" for c in s[1:]):
        return s
    return ""


def generate_epub_css(cfg: EpubDesignConfig) -> str:
    wm_css = ""
    if cfg.writing_mode == "vertical":
        wm_css = (
            "html {\n"
            "  writing-mode: vertical-rl;\n"
            "  -webkit-writing-mode: vertical-rl;\n"
            "  -epub-writing-mode: vertical-rl;\n"
            "}\n"
        )

    if cfg.font_family == "serif":
        font_stack = '"Hiragino Mincho ProN", "Yu Mincho", "Noto Serif CJK JP", "Noto Serif KR", "Batang", serif'
    elif cfg.font_family == "sans":
        font_stack = '"Hiragino Kaku Gothic ProN", "Yu Gothic", "Noto Sans CJK JP", "Noto Sans KR", "Malgun Gothic", sans-serif'
    else:
        font_stack = "inherit"

    custom_font = (cfg.custom_font_name or "").replace('"', "").replace("'", "").strip()
    if custom_font:
        font_css = f'"{custom_font}", {font_stack}' if font_stack != "inherit" else f'"{custom_font}", serif'
    else:
        font_css = font_stack

    border_col = "#9ca3af"

    body_extra = ""
    if cfg.font_weight in ("500", "600"):
        body_extra += f"  font-weight: {cfg.font_weight};\n"
    if abs(cfg.letter_spacing_em) > 1e-6:
        body_extra += f"  letter-spacing: {cfg.letter_spacing_em:.3f}em;\n"
    if abs(cfg.word_spacing_em) > 1e-6:
        body_extra += f"  word-spacing: {cfg.word_spacing_em:.3f}em;\n"
    if cfg.text_align in ("justify", "left"):
        body_extra += f"  text-align: {cfg.text_align};\n"
    if cfg.word_break in ("keep-all", "break-all"):
        body_extra += f"  word-break: {cfg.word_break};\n"
    if cfg.line_break_strict:
        body_extra += "  line-break: strict;\n"
    if cfg.text_shadow_soft:
        body_extra += "  text-shadow: 0 0 1px rgba(0,0,0,0.08);\n"

    chap_break = "  page-break-before: always;\n" if cfg.chapter_page_break else ""
    keep_next = "  page-break-after: avoid;\n  break-after: avoid;\n" if cfg.heading_keep_with_next else ""
    heading_align_line = f"  text-align: {cfg.heading_align};\n" if cfg.heading_align in ("left", "center", "right") else ""
    h_margin = f"{cfg.heading_margin_top_em:.2f}em 0 {cfg.heading_margin_bottom_em:.2f}em 0"

    if cfg.heading_style == "centered":
        align_line = heading_align_line or "  text-align: center;\n"
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"{align_line}"
            f"  margin: {h_margin};\n"
            "}\n"
        )
    elif cfg.heading_style == "simple":
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}{heading_align_line}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"  margin: {h_margin};\n"
            "}\n"
        )
    elif cfg.heading_style == "box":
        align_line = heading_align_line or "  text-align: center;\n"
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"{align_line}"
            f"  margin: {h_margin};\n"
            "  padding: 0.6em 0.8em;\n"
            f"  border: 1px solid {border_col};\n"
            "}\n"
        )
    elif cfg.heading_style == "bar":
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}{heading_align_line}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"  margin: {h_margin};\n"
            "  padding-left: 0.55em;\n"
            f"  border-left: 4px solid {border_col};\n"
            "}\n"
        )
    elif cfg.heading_style == "double_line":
        align_line = heading_align_line or "  text-align: center;\n"
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"{align_line}"
            f"  margin: {h_margin};\n"
            "  padding: 0.5em 0;\n"
            f"  border-top: 1px solid {border_col};\n"
            f"  border-bottom: 1px solid {border_col};\n"
            "}\n"
        )
    else:
        heading_css = (
            "h1.chapter-title {\n"
            f"{chap_break}{keep_next}{heading_align_line}"
            f"  font-size: {cfg.heading_size_em:.2f}em;\n"
            "  font-weight: bold;\n"
            f"  margin: {h_margin};\n"
            "  padding-bottom: 0.45em;\n"
            f"  border-bottom: 1px solid {border_col};\n"
            "}\n"
        )

    if cfg.subheading_style == "underline":
        subheading_css = (
            f"h2.section-title {{ font-size: 1.18em; font-weight: bold; margin: 1.5em 0 0.8em 0; padding-bottom: 0.25em; border-bottom: 1px solid {border_col}; {keep_next.strip()} }}\n"
        )
    elif cfg.subheading_style == "centered":
        subheading_css = (
            f"h2.section-title {{ font-size: 1.18em; font-weight: bold; text-align: center; margin: 1.5em 0 0.8em 0; {keep_next.strip()} }}\n"
        )
    elif cfg.subheading_style == "bar":
        subheading_css = (
            f"h2.section-title {{ font-size: 1.18em; font-weight: bold; margin: 1.5em 0 0.8em 0; padding-left: 0.45em; border-left: 3px solid {border_col}; {keep_next.strip()} }}\n"
        )
    else:
        subheading_css = (
            f"h2.section-title {{ font-size: 1.18em; font-weight: bold; margin: 1.5em 0 0.8em 0; {keep_next.strip()} }}\n"
        )

    para_extra = "  widows: 2;\n  orphans: 2;\n" if cfg.widows_orphans else ""

    dialogue_rules = []
    if cfg.dialogue_hanging_indent:
        dialogue_rules.append("  text-indent: -1em;\n  padding-left: 1em;\n")
    elif cfg.no_indent_dialogue:
        dialogue_rules.append(f"  text-indent: {cfg.dialogue_indent_em:.2f}em;\n")
    if abs(cfg.dialogue_margin_em - cfg.para_margin_top_em) > 1e-6 or abs(cfg.dialogue_margin_em - cfg.para_margin_bottom_em) > 1e-6:
        dialogue_rules.append(f"  margin-top: {cfg.dialogue_margin_em:.2f}em;\n  margin-bottom: {cfg.dialogue_margin_em:.2f}em;\n")
    dialogue_css = f"p.dialogue {{\n{''.join(dialogue_rules)}}}\n" if dialogue_rules else ""

    ruby_color = _safe_color(cfg.ruby_color)
    ruby_color_line = f" color: {ruby_color};" if ruby_color else ""
    ruby_css = f"rt {{ font-size: {cfg.ruby_size_em:.2f}em;{ruby_color_line} }}\n"

    illust_break = "  page-break-after: always;\n" if cfg.illust_page_break else ""
    illust_align = cfg.illust_align if cfg.illust_align in ("left", "center", "right") else "center"
    img_extra = ""
    if cfg.illust_border_radius_px > 0:
        img_extra += f" border-radius: {cfg.illust_border_radius_px}px;"
    if cfg.illust_border_enabled:
        img_extra += f" border: 1px solid {border_col};"

    extra_css = (cfg.custom_css or "").strip()
    extra_block = f"\n{extra_css}\n" if extra_css else ""

    return (
        f"{wm_css}"
        "body {\n"
        f"  font-family: {font_css};\n"
        f"  font-size: {cfg.font_size_pct}%;\n"
        f"  line-height: {cfg.line_height:.2f};\n"
        f"  margin: {cfg.body_margin_em:.2f}em {cfg.body_margin_h_em:.2f}em;\n"
        f"{body_extra}"
        "}\n"
        "body.cover-page { margin: 0; padding: 0; text-align: center; }\n"
        ".cover-wrap { text-align: center; page-break-after: always; }\n"
        ".cover-wrap img { max-width: 100%; max-height: 98vh; width: auto; height: auto; }\n"
        f"{heading_css}"
        f"{subheading_css}"
        ".section-divider { text-align: center; font-weight: bold; font-size: 1.1em; margin: 1.6em 0 1.2em 0; text-indent: 0; }\n"
        "h3.section-title { font-size: 1.05em; font-weight: bold; margin: 1.2em 0 0.6em 0; }\n"
        "p {\n"
        f"  margin-top: {cfg.para_margin_top_em:.2f}em;\n"
        f"  margin-bottom: {cfg.para_margin_bottom_em:.2f}em;\n"
        f"  text-indent: {cfg.text_indent_em:.2f}em;\n"
        f"{para_extra}"
        "}\n"
        f"{dialogue_css}"
        f"{ruby_css}"
        "strong, b { font-weight: bold; }\n"
        f".scene-break {{ text-align: center; margin: {cfg.scene_break_margin_em:.2f}em 0; letter-spacing: {cfg.scene_break_spacing_em:.2f}em; text-indent: 0; }}\n"
        f".scene-space {{ height: {cfg.scene_break_margin_em:.2f}em; }}\n"
        f"hr.scene-hr {{ border: none; border-top: 1px solid {border_col}; width: 40%; margin: {cfg.scene_break_margin_em:.2f}em auto; }}\n"
        ".illust-wrap {\n"
        f"  text-align: {illust_align};\n"
        f"  margin: {cfg.illust_margin_em:.2f}em 0;\n"
        "  page-break-inside: avoid;\n"
        f"{illust_break}"
        "}\n"
        f".illust-wrap img {{ max-width: {cfg.illust_max_width_pct}%; max-height: {cfg.illust_max_height_vh}vh; width: auto; height: auto;{img_extra} }}\n"
        ".illust-wrap.inline-illust { margin: 0.65em auto; page-break-inside: avoid; page-break-after: auto; }\n"
        ".illust-wrap.inline-illust img { max-height: 68vh; }\n"
        f"{extra_block}"
    )
