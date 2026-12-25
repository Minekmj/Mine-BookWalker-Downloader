import io
from core.gemini.prompts import MISSING_TOC_CHECK_AND_PAGE_PROMPT, MISSING_TOC_PROMPT, TOC_PAGE_NUMBERS_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image

from core.gemini.markup import _is_empty_response_error, _is_json_parse_error
from core.gemini.review.base import _HANGUL_RE, is_retryable_review_error


class MissingTocMixin:
    def locate_missing_chapters_in_range(
        self,
        missing_titles: List[str],
        range_pages_meta: List[Dict],
        range_images: Optional[List[Tuple[int, Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> List[Dict]:
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "found": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "chapter_title": {"type": "STRING"},
                            "para_index": {"type": "INTEGER"},
                            "need_full_reocr": {"type": "BOOLEAN"},
                            "commands": {
                                "type": "ARRAY",
                                "items": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "func": {"type": "STRING"},
                                        "A": {"type": "STRING"},
                                        "B": {"type": "STRING"},
                                        "C": {"type": "INTEGER"},
                                        "T": {"type": "STRING"},
                                        "D": {"type": "STRING"},
                                    },
                                    "required": ["func", "A", "B", "C", "T"],
                                },
                            },
                            "paragraphs": {"type": "ARRAY", "items": {"type": "STRING"}},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "chapter_title", "para_index", "need_full_reocr", "commands", "paragraphs", "reason"],
                    },
                }
            },
            "required": ["found"],
        }
        prompt_prefix = self._extra_prompt("prompt_extra_missing_toc") + MISSING_TOC_PROMPT + "DATA: "

        def run_range_resilient(sub_meta: List[Dict], sub_imgs: List[Tuple[int, Image.Image]], label: str) -> List[Dict]:
            payload = {"missing_titles": missing_titles, "pages": sub_meta}
            config = self._make_config(types, 0.2, 16384, schema, "HIGH")
            contents = [prompt_prefix + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
            for page_no, image in sub_imgs:
                thumb = image.convert("RGB")
                thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                thumb.save(buffer, format="JPEG", quality=82, optimize=True)
                contents.append(f"PAGE {page_no}")
                contents.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"))
            can_split = len(sub_imgs) > 1 or len(sub_meta) > 1
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    fast_fail_on_json_error=can_split,
                    fast_fail_on_empty_streak=1 if can_split else 2,
                )
                return list((data.get("found", []) if isinstance(data, dict) else []) or [])
            except InterruptedError:
                raise
            except Exception as exc:
                if can_split and (_is_empty_response_error(exc) or _is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    if len(sub_imgs) > 1:
                        mid = len(sub_imgs) // 2
                        l_imgs, r_imgs = sub_imgs[:mid], sub_imgs[mid:]
                        l_pages = {p for p, _ in l_imgs}
                        r_pages = {p for p, _ in r_imgs}
                        l_meta = [m for m in sub_meta if int(m.get("page_no", 0)) in l_pages]
                        r_meta = [m for m in sub_meta if int(m.get("page_no", 0)) in r_pages]
                    else:
                        mid = len(sub_meta) // 2
                        l_meta, r_meta = sub_meta[:mid], sub_meta[mid:]
                        l_imgs, r_imgs = sub_imgs, sub_imgs
                    if log_cb:
                        log_cb(f"[{label}] 문자열/변환 오류로 분할 재시도: {exc}")
                    return run_range_resilient(l_meta, l_imgs, f"{label}-1") + run_range_resilient(r_meta, r_imgs, f"{label}-2")
                if not can_split and _is_empty_response_error(exc):
                    if log_cb:
                        log_cb(f"[{label}] 빈 응답 반복으로 건너뜀")
                    return []
                raise

        raw_found = run_range_resilient(range_pages_meta, list(range_images or []), "누락 목차 구간 탐색")
        has_hangul_source = any(_HANGUL_RE.search(t) for t in missing_titles)
        valid_pages = {int(p.get("page_no", 0)) for p in range_pages_meta} | {int(p) for p, _ in (range_images or [])}
        found = []
        seen_titles = set()
        for item in raw_found:
            if not isinstance(item, dict):
                continue
            try:
                page_no = int(item.get("page_no", 0))
                para_index = int(item.get("para_index", 0))
            except (TypeError, ValueError):
                continue
            title = str(item.get("chapter_title", "")).strip()
            if not title or page_no not in valid_pages or title in seen_titles:
                continue
            if not has_hangul_source and _HANGUL_RE.search(title):
                continue
            raw_cmds = [c for c in (item.get("commands", []) or []) if isinstance(c, dict)]
            if not has_hangul_source and any(_HANGUL_RE.search(str(c.get("B", "") or "")) for c in raw_cmds):
                continue
            raw_paras = [str(p).strip() for p in (item.get("paragraphs", []) or []) if str(p).strip()]
            if not has_hangul_source and any(_HANGUL_RE.search(p) for p in raw_paras):
                continue
            seen_titles.add(title)
            found.append({
                "page_no": page_no,
                "chapter_title": title,
                "para_index": max(0, para_index),
                "need_full_reocr": bool(item.get("need_full_reocr", False)),
                "commands": raw_cmds,
                "paragraphs": raw_paras,
                "reason": str(item.get("reason", "")).strip(),
            })
        return found

    def extract_toc_page_numbers(
        self,
        titles: List[str],
        toc_images: List[Tuple[int, Image.Image]],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, int]:
        if not titles or not toc_images:
            return {}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "items": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "title": {"type": "STRING"},
                            "printed_page_no": {"type": "INTEGER", "nullable": True},
                        },
                        "required": ["title", "printed_page_no"],
                    },
                }
            },
            "required": ["items"],
        }
        payload = {"titles": titles}
        config = self._make_config(types, 0.1, 4096, schema, "HIGH")
        contents = [TOC_PAGE_NUMBERS_PROMPT + "DATA: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
        for page_no, image in toc_images[:4]:
            thumb = image.convert("RGB")
            thumb.thumbnail((1300, 1700), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            thumb.save(buf, format="JPEG", quality=85, optimize=True)
            contents.append(f"TOC PAGE {page_no}")
            contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
        try:
            data = self._generate_json_with_retry(
                contents=contents,
                config=config,
                cancelled_fn=cancelled_fn,
                log_cb=log_cb,
                label="목차 페이지 번호 추출",
            )
        except InterruptedError:
            raise
        except Exception:
            return {}
        out: Dict[str, int] = {}
        for row in (data.get("items", []) if isinstance(data, dict) else []) or []:
            if not isinstance(row, dict):
                continue
            t = str(row.get("title", "")).strip()
            p_val = row.get("printed_page_no")
            if not t or p_val is None:
                continue
            try:
                p_int = int(p_val)
            except (TypeError, ValueError):
                continue
            if 1 <= p_int <= 9999:
                out[t] = p_int
        return out

    def check_page_for_missing_chapter(
        self,
        target_title: str,
        page_no: int,
        page_meta: Dict,
        page_image: Optional[Image.Image] = None,
        header_image: Optional[Image.Image] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "found": {"type": "BOOLEAN"},
                "printed_page_no": {"type": "INTEGER", "nullable": True},
                "para_index": {"type": "INTEGER"},
                "need_full_reocr": {"type": "BOOLEAN"},
                "commands": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "func": {"type": "STRING"},
                            "A": {"type": "STRING"},
                            "B": {"type": "STRING"},
                            "C": {"type": "INTEGER"},
                            "T": {"type": "STRING"},
                            "D": {"type": "STRING"},
                        },
                        "required": ["func", "A", "B", "C", "T"],
                    },
                },
                "paragraphs": {"type": "ARRAY", "items": {"type": "STRING"}},
                "reason": {"type": "STRING"},
            },
            "required": ["found", "printed_page_no", "para_index", "need_full_reocr", "commands", "paragraphs", "reason"],
        }
        payload = {"target_title": target_title, "page_no": page_no, "page": page_meta}
        prompt = self._extra_prompt("prompt_extra_missing_toc") + MISSING_TOC_CHECK_AND_PAGE_PROMPT + "DATA: "
        config = self._make_config(types, 0.1, 4096, schema, "HIGH")
        contents = [prompt + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
        if page_image is not None:
            thumb = page_image.convert("RGB")
            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            thumb.save(buf, format="JPEG", quality=82, optimize=True)
            contents.append(f"PAGE {page_no}")
            contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
        if header_image is not None:
            h_img = header_image.convert("RGB")
            if h_img.height < 140:
                scale = 2
                h_img = h_img.resize((max(1, h_img.width * scale), max(1, h_img.height * scale)), Image.Resampling.LANCZOS)
            h_buf = io.BytesIO()
            h_img.save(h_buf, format="PNG")
            contents.append(f"HEADER {page_no}")
            contents.append(types.Part.from_bytes(data=h_buf.getvalue(), mime_type="image/png"))

        data = self._generate_json_with_retry(
            contents=contents,
            config=config,
            cancelled_fn=cancelled_fn,
            log_cb=log_cb,
            label=f"누락 목차 확인 p{page_no}",
        )
        if not isinstance(data, dict):
            data = {}
        has_hangul_source = bool(_HANGUL_RE.search(target_title))
        found = bool(data.get("found", False))
        raw_printed = data.get("printed_page_no")
        printed_page_no: Optional[int] = None
        if raw_printed is not None:
            try:
                p_int = int(raw_printed)
                if 1 <= p_int <= 9999:
                    printed_page_no = p_int
            except (TypeError, ValueError):
                printed_page_no = None
        try:
            para_index = max(0, int(data.get("para_index", 0)))
        except (TypeError, ValueError):
            para_index = 0
        raw_cmds = [c for c in (data.get("commands", []) or []) if isinstance(c, dict)]
        if not has_hangul_source:
            raw_cmds = [c for c in raw_cmds if not _HANGUL_RE.search(str(c.get("B", "") or ""))]
        raw_paras = [str(pr).strip() for pr in (data.get("paragraphs", []) or []) if str(pr).strip()]
        if not has_hangul_source:
            raw_paras = [pr for pr in raw_paras if not _HANGUL_RE.search(pr)]
        return {
            "found": found,
            "printed_page_no": printed_page_no,
            "page_no": page_no,
            "chapter_title": target_title,
            "para_index": para_index,
            "need_full_reocr": bool(data.get("need_full_reocr", False)),
            "commands": raw_cmds,
            "paragraphs": raw_paras,
            "reason": str(data.get("reason", "")).strip(),
        }

    def match_toc_titles_with_chapters(
        self,
        toc_titles: List[str],
        chapter_titles: List[str],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[int, int]:
        if not toc_titles or not chapter_titles:
            return {}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "matches": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "toc_index": {"type": "INTEGER"},
                            "chapter_index": {"type": "INTEGER"},
                        },
                        "required": ["toc_index", "chapter_index"],
                    },
                }
            },
            "required": ["matches"],
        }
        payload = {
            "toc_titles": [{"index": i, "title": t} for i, t in enumerate(toc_titles)],
            "chapter_titles": [{"index": i, "title": t} for i, t in enumerate(chapter_titles)],
        }
        prompt = (
            "Match each printed TOC entry (toc_titles) to the corresponding actual chapter title (chapter_titles). "
            "Treat minor OCR typos, spacing, full-width/half-width differences, punctuation, or missing/extra chapter number prefixes as the SAME chapter. "
            "Only match entries that clearly refer to the same chapter. Return JSON matching the schema. DATA: "
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        config = self._make_config(types, 0.1, 4096, schema, "HIGH")
        try:
            data = self._generate_json_with_retry(
                contents=[prompt],
                config=config,
                cancelled_fn=cancelled_fn,
                log_cb=log_cb,
                label="목차-장 제목 AI 매칭",
            )
        except InterruptedError:
            raise
        except Exception:
            return {}
        out: Dict[int, int] = {}
        used_ch = set()
        for row in (data.get("matches", []) if isinstance(data, dict) else []) or []:
            if not isinstance(row, dict):
                continue
            try:
                ti = int(row.get("toc_index", -1))
                ci = int(row.get("chapter_index", -1))
            except (TypeError, ValueError):
                continue
            if 0 <= ti < len(toc_titles) and 0 <= ci < len(chapter_titles) and ti not in out and ci not in used_ch:
                out[ti] = ci
                used_ch.add(ci)
        return out
