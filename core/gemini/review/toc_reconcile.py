from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import io
from core.gemini.prompts import DUPLICATE_TOC_JUDGE_PROMPT, TOC_RECONCILE_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image

from core.gemini.markup import _is_empty_response_error, _is_json_parse_error, strip_structure_tags
from core.gemini.review.base import _HANGUL_RE, is_retryable_review_error


class TocReconcileMixin:
    def reconcile_chapters_and_toc(
        self,
        printed_toc: List[str],
        current_chapters: List[Dict],
        candidates: List[Dict],
        toc_images: Optional[List[Tuple[int, Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        on_chunk_done: Optional[Callable[[Dict], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        max_concurrent: int = 4,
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
        prompt = self._extra_prompt("prompt_extra_toc_reconcile") + TOC_RECONCILE_PROMPT + "DATA: "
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
            config = self._make_config(types, 0.2, 8192, schema, "HIGH")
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
                    fast_fail_on_empty_streak=1 if len(sub_chunk) > 1 else 2,
                )
                return data if isinstance(data, dict) else {"promotions": [], "demotions": []}
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_chunk) == 1 and _is_empty_response_error(exc):
                    if log_cb:
                        log_cb(f"[{label}] 빈 응답 반복으로 건너뜀")
                    return {"promotions": [], "demotions": []}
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

        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), len(chunks)))
        results_by_idx: List[Optional[Dict]] = [None] * len(chunks)
        done_count = 0
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {
                ex.submit(run_chunk_resilient, chunk, f"목차·구분자 문맥 판별 {idx + 1}/{len(chunks)}", idx == 0): idx
                for idx, chunk in enumerate(chunks)
            }
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    c_idx = futs[fut]
                    data = fut.result()
                    results_by_idx[c_idx] = data if isinstance(data, dict) else {"promotions": [], "demotions": []}
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, len(chunks))
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)

        for data in results_by_idx:
            chunk_promos = []
            chunk_demos = []
            if isinstance(data, dict):
                for item in data.get("promotions", []) or []:
                    if not isinstance(item, dict):
                        continue
                    try:
                        page_no = int(item.get("page_no", 0))
                        para_index = int(item.get("para_index", -1))
                        heading_level = max(1, min(2, int(item.get("heading_level", 1) or 1)))
                    except (TypeError, ValueError):
                        continue
                    title = strip_structure_tags(str(item.get("chapter_title", ""))).strip()
                    if not has_hangul_source and _HANGUL_RE.search(title):
                        continue
                    if page_no > 0 and para_index >= 0 and title and (page_no, para_index) not in seen_promo:
                        seen_promo.add((page_no, para_index))
                        p_obj = {
                            "page_no": page_no,
                            "para_index": para_index,
                            "chapter_title": title,
                            "heading_level": heading_level,
                            "reason": str(item.get("reason", "")).strip(),
                        }
                        all_promotions.append(p_obj)
                        chunk_promos.append(p_obj)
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
                        d_obj = {
                            "page_no": page_no,
                            "para_index": para_index,
                            "reason": str(item.get("reason", "")).strip(),
                        }
                        all_demotions.append(d_obj)
                        chunk_demos.append(d_obj)
            if on_chunk_done and (chunk_promos or chunk_demos):
                on_chunk_done({"promotions": chunk_promos, "demotions": chunk_demos})
        return {"promotions": all_promotions, "demotions": all_demotions}


    def unify_dividers_and_scene_breaks(
        self,
        items: List[Dict],
        sample_images: Optional[List[Tuple[int, str, Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        temperature: float = 0.2,
        label: str = "구분자·전환기호 규격 통일",
    ) -> Dict:
        if not items:
            return {"select": [], "demote": []}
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
                },
                "demote": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "id": {"type": "STRING"},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["id", "reason"],
                    },
                },
            },
            "required": ["select", "demote"],
        }
        prompt_header = (
            self._extra_prompt("prompt_extra_toc_reconcile")
            + "あなたは電子書籍の場面転換記号（scene_break）および区分者（bic）の判定・表記統一担当者です。\n"
            "以下は書籍全体から抽出された <id1>, <id2>, ... 付きの場面転換記号・区分者候補と、その前後2文の文脈（prev_2, next_2）、および各ページ原本画像（PAGE <page_no>）です。\n"
            "【絶対最優先・画像至上主義】\n"
            "- OCRテキストの表記（例：◇◆、◇、◇ ◆ ◇ 等）は誤認識が多いため絶対に信用しないでください。必ず添付されたページ原本画像（PAGE <page_no>）に実際に印刷されている記号の形・個数・色（白◇/黒◆）だけを100%基準にして判定してください！\n"
            "- 縦書きの小説では、◇◆◇ や ◇◇◇ のような3連記号も縦1列に並んで印刷されます。OCRが2個（◇◆）や1個（◇）に見落としているだけでも、画像上に3個印刷されていれば同じ ◇◆◇ グループとして統一してください（縦並びだからといって2個の ◇◆ と別グループに分けたりしないでください）。\n"
            "【重要手順】\n"
            "1. まず各IDについて、前後2文（prev_2, next_2）とページ原本画像を確認し、それが本当に場面転換・区分記号かどうか判定してください。「───」「――」「―――」のようなダッシュ・줄표、セリフの一部、または通常の本文・文中の数字・記号である場合は、統一対象から外し必ず \"demote\" 配列（id, reason）に入れて通常段落へ戻してください。\n"
            "2. 本当の場面転換・区分記号であるIDについては、必ずページ原本画像（PAGE <page_no>）を見て、画像上で同じ見た目・同じ種類の記号をすべて1つのグループにまとめてください。\n"
            "3. 書籍内に画像上明らかに別種類の記号（例：◇◇◇グループ、＊＊＊グループ、☆☆☆グループ等）が複数存在する場合は、種類ごとに複数のグループを配列として返してください（複数グループ出力可）。\n"
            "4. 各グループの \"select\" には、不要な半角スペースを勝手に入れず画像どおりの正しい記号表記（例：◇◆◇、◇◇◇、＊＊＊）を入れ、\"target\" にそのグループに属する全ID配列を入れてください。\n"
            "規則：\n"
            "1. 1, 2, 3 や 一, 二, 三 のような連番や、画像上で明らかに異なる種類の記号まで無理に同じグループに混ぜないでください。\n"
            "2. すでにグループ内の全IDが完全に同じ表記で統一されているグループや、単独で統一不要なIDはselect配列に含めないでください。\n"
            "3. selectには原本の記号のみを入れ（<bic>等のタグは絶対に入れないこと）、各IDは記号種別ごとの代表（同じ表記のグループ代表1件）なので、どの代表IDを同じ記号に統一するかまとめて選択してください。reasonは簡潔な韓国語（한국어）で記述してください。\n"
            + "DATA:\n"
        )

        def run_chunk_resilient(sub_items: List[Dict], sub_imgs: List[Tuple[int, str, Image.Image]], chunk_label: str) -> Dict:
            lines = []
            for it in sub_items:
                prev_s = it.get("prev_context", "")
                next_s = it.get("next_context", "")
                lines.append(
                    f"<{it['id']}> [{it['kind']}] p{it['page_no']}: {it['text']} | prev_2: {json.dumps(prev_s, ensure_ascii=False)} | next_2: {json.dumps(next_s, ensure_ascii=False)}"
                )
            config = self._make_config(types, float(temperature), 8192, schema, "HIGH")
            contents = [prompt_header + "\n".join(lines)]
            for p_no, sample_txt, image in sub_imgs[:30]:
                thumb = image.convert("RGB")
                thumb.thumbnail((900, 1200), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                thumb.save(buf, format="JPEG", quality=80, optimize=True)
                contents.append(f"PAGE {p_no} ({sample_txt})")
                contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            can_split = len(sub_items) > 1
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=chunk_label,
                    fast_fail_on_json_error=can_split,
                    fast_fail_on_empty_streak=1 if can_split else 2,
                )
                if not isinstance(data, dict):
                    return {"select": [], "demote": []}
                return {
                    "select": list(data.get("select", []) or []),
                    "demote": list(data.get("demote", []) or []),
                }
            except InterruptedError:
                raise
            except Exception as exc:
                if can_split and (_is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_items) // 2
                    l_items, r_items = sub_items[:mid], sub_items[mid:]
                    l_pages = {int(it["page_no"]) for it in l_items}
                    r_pages = {int(it["page_no"]) for it in r_items}
                    l_imgs = [im for im in sub_imgs if int(im[0]) in l_pages]
                    r_imgs = [im for im in sub_imgs if int(im[0]) in r_pages]
                    if log_cb:
                        log_cb(f"[{chunk_label}] 문자열/변환 오류로 분할 재시도 ({len(sub_items)} -> {mid} + {len(sub_items) - mid}): {exc}")
                    l_res = run_chunk_resilient(l_items, l_imgs, f"{chunk_label}-1")
                    r_res = run_chunk_resilient(r_items, r_imgs, f"{chunk_label}-2")
                    merged_select = list(l_res.get("select", []))
                    by_sym = {str(g.get("select", "")): g for g in merged_select if g.get("select")}
                    for g in r_res.get("select", []):
                        sym = str(g.get("select", ""))
                        if sym and sym in by_sym:
                            existing_t = list(by_sym[sym].get("target", []) or [])
                            for tid in (g.get("target", []) or []):
                                if tid not in existing_t:
                                    existing_t.append(tid)
                            by_sym[sym]["target"] = existing_t
                        else:
                            merged_select.append(g)
                            if sym:
                                by_sym[sym] = g
                    return {
                        "select": merged_select,
                        "demote": list(l_res.get("demote", [])) + list(r_res.get("demote", [])),
                    }
                if not can_split and (_is_empty_response_error(exc) or _is_json_parse_error(exc)):
                    if log_cb:
                        log_cb(f"[{chunk_label}] 단일 항목 오류 반복으로 건너뜀: {exc}")
                    return {"select": [], "demote": []}
                raise

        return run_chunk_resilient(list(items), list(sample_images or []), label)

    def judge_duplicate_chapters(
        self,
        groups: List[Dict],
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> List[Dict]:
        if not groups:
            return []
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "decisions": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "para_index": {"type": "INTEGER"},
                            "action": {"type": "STRING", "enum": ["keep", "demote", "delete"]},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "para_index", "action", "reason"],
                    },
                }
            },
            "required": ["decisions"],
        }
        prompt = self._extra_prompt("prompt_extra_toc_reconcile") + DUPLICATE_TOC_JUDGE_PROMPT
        payload = {"groups": groups}
        contents = [prompt + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
        seen_imgs = set()
        if original_loader is not None:
            for grp in groups:
                for cand in grp.get("candidates", []) or []:
                    p_no = int(cand.get("page_no", 0) or 0)
                    if p_no <= 0 or p_no in seen_imgs:
                        continue
                    img = original_loader(p_no)
                    if img is not None:
                        seen_imgs.add(p_no)
                        thumb = img.convert("RGB")
                        thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(f"PAGE {p_no}")
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
        config = self._make_config(types, 0.1, 8192, schema, "HIGH")
        data = self._generate_json_with_retry(
            contents=contents,
            config=config,
            cancelled_fn=cancelled_fn,
            log_cb=log_cb,
            label="중복 목차 AI 판정",
            max_attempts=4,
        )
        if not isinstance(data, dict):
            return []
        out = []
        for item in data.get("decisions", []) or []:
            if not isinstance(item, dict):
                continue
            try:
                p_no = int(item.get("page_no", 0))
                p_idx = int(item.get("para_index", 0))
            except (TypeError, ValueError):
                continue
            act = str(item.get("action", "") or "").strip().lower()
            if act not in ("keep", "demote", "delete"):
                continue
            out.append({
                "page_no": p_no,
                "para_index": p_idx,
                "action": act,
                "reason": str(item.get("reason", "") or "").strip(),
            })
        return out
