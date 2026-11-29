import io
import re
from core.gemini.prompts import ILLUST_TOC_DETECT_PROMPT, ILLUST_TOC_VALIDATE_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image

from core.gemini.markup import _is_json_parse_error
from core.gemini.review.base import is_retryable_review_error


class IllustTocMixin:
    def detect_toc_from_illustrations(
        self,
        illust_pages: List[Tuple[int, Image.Image]],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        batch_size: int = 5,
    ) -> List[Dict]:
        if not illust_pages:
            return []
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "pages": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "kind": {"type": "STRING"},
                            "title": {"type": "STRING"},
                            "entries": {"type": "ARRAY", "items": {"type": "STRING"}},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "kind", "title", "entries", "reason"],
                    },
                }
            },
            "required": ["pages"],
        }
        prompt = ILLUST_TOC_DETECT_PROMPT + self._extra_prompt("prompt_extra_illust_toc")

        def run_batch_resilient(sub_batch: List[Tuple[int, Image.Image]], label: str) -> List[Dict]:
            config = self._make_config(types, 0.0, 8192, schema, "HIGH")
            contents = [prompt]
            for page_no, image in sub_batch:
                thumb = image.convert("RGB")
                thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                thumb.save(buffer, format="JPEG", quality=82, optimize=True)
                contents.append(f"PAGE {page_no}")
                contents.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"))
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    fast_fail_on_json_error=len(sub_batch) > 1,
                    fast_fail_on_empty_streak=2 if len(sub_batch) > 1 else 0,
                )
                return list((data.get("pages", []) if isinstance(data, dict) else []) or [])
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_batch) > 1 and (_is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_batch) // 2
                    if log_cb:
                        log_cb(f"[{label}] 문자열/변환 오류로 분할 재시도 ({len(sub_batch)} -> {mid} + {len(sub_batch) - mid}): {exc}")
                    return run_batch_resilient(sub_batch[:mid], f"{label}-1") + run_batch_resilient(sub_batch[mid:], f"{label}-2")
                raise

        valid_pages = {int(p) for p, _ in illust_pages}
        bs = max(1, int(batch_size))
        batches = [illust_pages[i:i + bs] for i in range(0, len(illust_pages), bs)]
        detected: List[Dict] = []
        seen_pages = set()
        for b_idx, batch in enumerate(batches, start=1):
            if cancelled_fn and cancelled_fn():
                break
            rows = run_batch_resilient(batch, f"삽화 목차 후보 판별 {b_idx}/{len(batches)}")
            if progress_cb:
                progress_cb(b_idx, len(batches))
            for item in rows:
                if not isinstance(item, dict):
                    continue
                try:
                    page_no = int(item.get("page_no", 0))
                except (TypeError, ValueError):
                    continue
                if page_no not in valid_pages or page_no in seen_pages:
                    continue
                kind = str(item.get("kind", "none") or "none").strip().lower()
                title = str(item.get("title", "")).strip()
                entries = [re.sub(r"\s+\d{1,4}$", "", str(e).strip()).strip() for e in (item.get("entries", []) or []) if str(e).strip()]
                if kind == "toc_list" and entries:
                    seen_pages.add(page_no)
                    detected.append({
                        "page_no": page_no,
                        "kind": "toc_list",
                        "toc_title": title or "目次",
                        "entries": entries,
                        "reason": str(item.get("reason", "")).strip(),
                    })
                elif kind == "chapter_title" and title:
                    seen_pages.add(page_no)
                    detected.append({
                        "page_no": page_no,
                        "kind": "chapter_title",
                        "title": title,
                        "entries": [],
                        "reason": str(item.get("reason", "")).strip(),
                    })
        return detected

    def validate_illustration_chapter_titles(
        self,
        candidates: List[Dict],
        existing_chapters: List[Dict],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> List[Dict]:
        if not candidates:
            return []
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "approved": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "chapter_title": {"type": "STRING"},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "chapter_title", "reason"],
                    },
                }
            },
            "required": ["approved"],
        }
        prompt = ILLUST_TOC_VALIDATE_PROMPT + self._extra_prompt("prompt_extra_illust_toc") + "DATA: "
        payload = {"existing_chapters": existing_chapters, "candidates": candidates}
        config = self._make_config(types, 0.0, 4096, schema, "HIGH")
        data = self._generate_json_with_retry(
            contents=prompt + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            config=config,
            cancelled_fn=cancelled_fn,
            log_cb=log_cb,
            label="삽화 목차 후보 문맥 검증",
        )
        valid_pages = {int(c.get("page_no", 0)) for c in candidates}
        approved = []
        seen = set()
        for item in (data.get("approved", []) if isinstance(data, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            try:
                p_no = int(item.get("page_no", 0))
            except (TypeError, ValueError):
                continue
            title = str(item.get("chapter_title", "")).strip()
            if p_no in valid_pages and p_no not in seen and title:
                seen.add(p_no)
                approved.append({"page_no": p_no, "chapter_title": title, "reason": str(item.get("reason", "")).strip()})
        return approved
