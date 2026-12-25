from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import io
import re
from core.gemini.prompts import ILLUST_TOC_DETECT_PROMPT, ILLUST_TOC_VALIDATE_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image

from core.gemini.markup import _is_empty_response_error, _is_json_parse_error
from core.gemini.review.base import is_retryable_review_error


class IllustTocMixin:
    def detect_toc_from_illustrations(
        self,
        illust_pages: List[Tuple[int, Image.Image]],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        batch_size: int = 5,
        max_concurrent: int = 4,
        on_batch_done: Optional[Callable[[List[Tuple[int, Image.Image]], List[Dict]], None]] = None,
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
        prompt = self._extra_prompt("prompt_extra_illust_toc") + ILLUST_TOC_DETECT_PROMPT

        def run_batch_resilient(sub_batch: List[Tuple[int, Image.Image]], label: str) -> List[Dict]:
            config = self._make_config(types, 0.2, 8192, schema, "HIGH")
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
                    fast_fail_on_empty_streak=1 if len(sub_batch) > 1 else 2,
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
                if len(sub_batch) == 1 and _is_empty_response_error(exc):
                    if log_cb:
                        log_cb(f"[{label}] p{sub_batch[0][0]} 빈 응답 반복으로 건너뜀")
                    return []
                raise

        valid_pages = {int(p) for p, _ in illust_pages}
        bs = max(1, int(batch_size))
        batches = [illust_pages[i:i + bs] for i in range(0, len(illust_pages), bs)]
        detected: List[Dict] = []
        seen_pages = set()
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), len(batches)))
        rows_by_idx: List[List[Dict]] = [[] for _ in range(len(batches))]
        done_count = 0
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {
                ex.submit(run_batch_resilient, batch, f"삽화 목차 후보 판별 {idx + 1}/{len(batches)}"): idx
                for idx, batch in enumerate(batches)
            }
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    for fut in list(pending):
                        if fut.done() and not fut.cancelled():
                            try:
                                b_i = futs[fut]
                                rows_by_idx[b_i] = fut.result()
                                if on_batch_done:
                                    on_batch_done(batches[b_i], rows_by_idx[b_i])
                            except Exception:
                                pass
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    b_i = futs[fut]
                    rows_by_idx[b_i] = fut.result()
                    if on_batch_done:
                        on_batch_done(batches[b_i], rows_by_idx[b_i])
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, len(batches))
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)

        for rows in rows_by_idx:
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
        prompt = self._extra_prompt("prompt_extra_illust_toc") + ILLUST_TOC_VALIDATE_PROMPT + "DATA: "
        payload = {"existing_chapters": existing_chapters, "candidates": candidates}
        config = self._make_config(types, 0.2, 4096, schema, "HIGH")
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
