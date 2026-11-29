import io
from core.gemini.prompts import TOC_RECONCILE_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image

from core.gemini.markup import _is_json_parse_error
from core.gemini.review.base import _HANGUL_RE, is_retryable_review_error


class TocReconcileMixin:
    def reconcile_chapters_and_toc(
        self,
        printed_toc: List[str],
        current_chapters: List[Dict],
        candidates: List[Dict],
        toc_images: Optional[List[Tuple[int, Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        if not candidates:
            return {"promotions": [], "demotions": []}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "promotions": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "para_index": {"type": "INTEGER"},
                            "chapter_title": {"type": "STRING"},
                            "heading_level": {"type": "INTEGER"},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "para_index", "chapter_title", "heading_level", "reason"],
                    },
                },
                "demotions": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "para_index": {"type": "INTEGER"},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "para_index", "reason"],
                    },
                },
            },
            "required": ["promotions", "demotions"],
        }
        prompt = TOC_RECONCILE_PROMPT + self._extra_prompt("prompt_extra_toc_reconcile") + "DATA: "
        chunks = [candidates[i:i + 50] for i in range(0, len(candidates), 50)]
        has_hangul_source = any(_HANGUL_RE.search(t) for t in printed_toc) or any(_HANGUL_RE.search(str(c.get("text", ""))) for c in candidates)
        all_promotions: List[Dict] = []
        all_demotions: List[Dict] = []
        seen_promo = set()
        seen_demo = set()

        def run_chunk_resilient(sub_chunk: List[Dict], label: str, include_toc_images: bool) -> Dict:
            payload = {
                "printed_toc": printed_toc,
                "current_chapters": current_chapters,
                "candidates": sub_chunk,
            }
            config = self._make_config(types, 0.0, 8192, schema, "HIGH")
            contents = [prompt + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
            if include_toc_images:
                for page_no, image in (toc_images or [])[:4]:
                    buffer = io.BytesIO()
                    image.convert("RGB").save(buffer, format="JPEG", quality=82, optimize=True)
                    contents.append(f"PRINTED TOC SOURCE PAGE {page_no}")
                    contents.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"))
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    fast_fail_on_json_error=len(sub_chunk) > 1,
                    fast_fail_on_empty_streak=2 if len(sub_chunk) > 1 else 0,
                )
                return data if isinstance(data, dict) else {"promotions": [], "demotions": []}
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_chunk) > 1 and (_is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_chunk) // 2
                    if log_cb:
                        log_cb(f"[{label}] 문자열/변환 오류로 분할 재시도 ({len(sub_chunk)} -> {mid} + {len(sub_chunk) - mid}): {exc}")
                    left = run_chunk_resilient(sub_chunk[:mid], f"{label}-1", include_toc_images)
                    right = run_chunk_resilient(sub_chunk[mid:], f"{label}-2", include_toc_images)
                    return {
                        "promotions": list(left.get("promotions", []) or []) + list(right.get("promotions", []) or []),
                        "demotions": list(left.get("demotions", []) or []) + list(right.get("demotions", []) or []),
                    }
                raise

        for chunk_idx, chunk in enumerate(chunks, start=1):
            if cancelled_fn and cancelled_fn():
                break
            data = run_chunk_resilient(chunk, f"목차·구분자 문맥 판별 {chunk_idx}/{len(chunks)}", chunk_idx == 1)
            if not isinstance(data, dict):
                continue
            for item in data.get("promotions", []) or []:
                if not isinstance(item, dict):
                    continue
                try:
                    page_no = int(item.get("page_no", 0))
                    para_index = int(item.get("para_index", -1))
                    heading_level = max(1, min(2, int(item.get("heading_level", 1) or 1)))
                except (TypeError, ValueError):
                    continue
                title = str(item.get("chapter_title", "")).strip()
                if not has_hangul_source and _HANGUL_RE.search(title):
                    continue
                if page_no > 0 and para_index >= 0 and title and (page_no, para_index) not in seen_promo:
                    seen_promo.add((page_no, para_index))
                    all_promotions.append({
                        "page_no": page_no,
                        "para_index": para_index,
                        "chapter_title": title,
                        "heading_level": heading_level,
                        "reason": str(item.get("reason", "")).strip(),
                    })
            for item in data.get("demotions", []) or []:
                if not isinstance(item, dict):
                    continue
                try:
                    page_no = int(item.get("page_no", 0))
                    para_index = int(item.get("para_index", -1))
                except (TypeError, ValueError):
                    continue
                if page_no > 0 and para_index >= 0 and (page_no, para_index) not in seen_demo and (page_no, para_index) not in seen_promo:
                    seen_demo.add((page_no, para_index))
                    all_demotions.append({
                        "page_no": page_no,
                        "para_index": para_index,
                        "reason": str(item.get("reason", "")).strip(),
                    })
        return {"promotions": all_promotions, "demotions": all_demotions}


    def unify_dividers_and_scene_breaks(
        self,
        items: List[Dict],
        sample_images: Optional[List[Tuple[int, str, Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        if len(items) < 2:
            return {"select": []}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "select": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "select": {"type": "STRING"},
                            "target": {"type": "ARRAY", "items": {"type": "STRING"}},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["select", "target", "reason"],
                    },
                }
            },
            "required": ["select"],
        }
        lines = [
            f"<{it['id']}> [{it['kind']}] p{it['page_no']}: {it['text']}"
            for it in items
        ]
        prompt = (
            "あなたは電子書籍の場面転換記号（scene_break）および区分者（bic）の表記統一担当者です。\n"
            "以下は書籍全体から抽出された <id1>, <id2>, ... 付きの場面転換記号・区分者の一覧です。\n"
            "同じ役割・同じ系列の記号なのにOCRの揺れで表記がバラバラになっているもの（例：◆◆◆、◆、◇◆◇ が混在、または ＊、＊　＊　＊、*** が混在、あるいは同じ装飾記号の崩れなど）があれば、統一後の正しい表記を \"select\" に、統一対象となるID配列（例：[\"id1\", \"id2\", \"id3\"]）を \"target\" に入れて返してください。\n"
            "規則：\n"
            "1. 1, 2, 3 や 一, 二, 三 のような連番や、互いに明確に異なる意味・役割の区分者まで無理に同じ記号に統一しないでください。\n"
            "2. 統一が不要なIDや、すでに表記が揃っているグループはselect配列に含めないでください。\n"
            "3. selectには原本の日本語・記号のみを入れ、reasonは簡潔な韓国語（한국어）で記述してください。\n"
            "DATA:\n" + "\n".join(lines)
        )
        config = self._make_config(types, 0.0, 8192, schema, "HIGH")
        contents = [prompt]
        for p_no, sample_txt, image in (sample_images or [])[:5]:
            thumb = image.convert("RGB")
            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            thumb.save(buf, format="JPEG", quality=82, optimize=True)
            contents.append(f"SAMPLE PAGE {p_no} (contains: {sample_txt})")
            contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
        data = self._generate_json_with_retry(
            contents=contents,
            config=config,
            cancelled_fn=cancelled_fn,
            log_cb=log_cb,
            label="구분자·전환기호 규격 통일",
        )
        if not isinstance(data, dict):
            return {"select": []}
        return {"select": list(data.get("select", []) or [])}
