from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import io
import json
from typing import Callable, Dict, List, Optional

from PIL import Image

from core.gemini.markup import _is_empty_response_error, _is_json_parse_error
from core.gemini.images import annotate_line_numbers, draw_grid_on_numbered_image
from core.gemini.prompts import CONTENT_REVIEW_PROMPT_TEMPLATE, MINUS_VOTE_PROMPT, PAGE_CHECK_PROMPT, PLUS_POSITION_VERIFY_PROMPT, VERIFY_REVIEW_COMMANDS_PROMPT
from core.gemini.review.base import _HANGUL_RE, is_retryable_review_error


class ContentReviewMixin:
    def review_epub_content(
        self,
        pages: List[Dict],
        checks: List[str],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_concurrent: int = 4,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        batch_size: int = 15,
        on_batch_done: Optional[Callable[[Dict], None]] = None,
        printed_toc: Optional[List[str]] = None,
        order_linebreak_only: bool = False,
    ) -> Dict:
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "corrections": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "page_no": {"type": "INTEGER"},
                            "corrected_text": {"type": "STRING"},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["page_no", "corrected_text", "reason"],
                    },
                },
                "issues": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["corrections", "issues"],
        }
        check_names = {
            "ocr": "明らかなOCR誤字・脱字の修正",
            "paragraphs": "画像上の物理的な1行＝1IDの順序・改行位置一致確認（複数行の連結・統合は絶対禁止）",
            "headings": "章見出しと小見出しの確認",
            "toc": "目次項目と本文見出しの一致確認",
            "duplicates": "同一page_no内部のみの明らかな重複出力削除",
            "illustrations": "挿絵順序・周辺文脈の確認",
            "ruby": "ルビ（ふりがな）の付与・修正（ruby / del_ruby コマンド使用）",
            "strong": "太字（強調）の付与・修正（strong / del_strong コマンド使用）",
        }
        checks_text = " / ".join(check_names.get(item, item) for item in checks)
        extra_tag_rules = []
        if "ruby" in checks:
            extra_tag_rules.append("※ 【ルビコマンド有効】既存の <r>...<p>...</p></r> タグは絶対に削除・解除（del_ruby）しないでください。未付与で漢字に小さく振られた読み・当て字・カタカナルビがある場合のみ ruby コマンド({\"func\": \"ruby\", \"A\": \"親文字\", \"B\": \"ルビ\", \"C\": 1})で付与してください。")
        else:
            extra_tag_rules.append("※ 【ルビコマンド無効】ruby / del_ruby コマンドは出力しないでください。既存の <r>...<p>...</p></r> タグはそのまま維持してください。")
        if "strong" in checks:
            extra_tag_rules.append("※ 【太字コマンド有効】既存の <b>...</b> タグは絶対に削除・解除（del_strong）しないでください。未付与で周囲の本文より線幅・濃度が明らかに太い強調フレーズ全体がある場合のみ strong コマンド({\"func\": \"strong\", \"A\": \"対象文字列\", \"C\": 1})で付与してください。")
        else:
            extra_tag_rules.append("※ 【太字コマンド無効】strong / del_strong コマンドは出力しないでください。既存の <b>...</b> タグはそのまま維持してください。")
        prompt = self._extra_prompt("prompt_extra_content_review") + CONTENT_REVIEW_PROMPT_TEMPLATE.format(checks_text=checks_text) + "\n" + "\n".join(extra_tag_rules) + "\nDATA: "
        batches: List[List[Dict]] = []
        cur_batch: List[Dict] = []
        cur_chars = 0
        max_per_batch = max(1, int(batch_size))
        max_chars = max_per_batch * 1800
        for page in pages:
            p_len = len(str(page.get("text", "")))
            if cur_batch and (len(cur_batch) >= max_per_batch or cur_chars + p_len > max_chars):
                batches.append(cur_batch)
                cur_batch = []
                cur_chars = 0
            cur_batch.append(page)
            cur_chars += p_len
        if cur_batch:
            batches.append(cur_batch)

        if not batches:
            return {"corrections": [], "issues": []}
        total_batches = len(batches)
        results_by_idx: List[Optional[Dict]] = [None] * total_batches
        failed_indices: List[int] = []
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), total_batches))
        done_count = 0

        def run_payload_resilient(payload: List[Dict], label: str) -> Dict:
            contents = ["DATA:"]
            if printed_toc:
                contents.append("PRINTED_TOC: " + json.dumps(printed_toc, ensure_ascii=False))
            for page in payload:
                p_no = int(page.get("page_no", 0))
                page_obj = {"lines": page.get("lines", {})}
                if page.get("needs_paragraph_split"):
                    page_obj["needs_paragraph_split"] = True
                if page.get("previous_error"):
                    page_obj["previous_error"] = page["previous_error"]
                if page.get("previous_commands"):
                    page_obj["previous_commands"] = page["previous_commands"]
                if page.get("verification_feedback"):
                    page_obj["verification_feedback"] = page["verification_feedback"]
                img = original_loader(p_no) if (original_loader is not None and p_no > 0) else None
                hdr_str = f"### PAGE {p_no} ###"
                wrapped = {f"page{p_no}": page_obj}
                contents.append(hdr_str + "\n" + json.dumps(wrapped, ensure_ascii=False, separators=(",", ":")))
                if img is not None:
                    if img is not None:
                        num_loader = getattr(self, "_numbered_loader", None)
                        pre_num = num_loader(p_no) if callable(num_loader) else None
                        is_vert = (str(getattr(self, "orientation", "vertical")).lower() == "vertical")
                        if pre_num is not None:
                            thumb = draw_grid_on_numbered_image(pre_num, img, vertical_text=is_vert)
                        else:
                            thumb = annotate_line_numbers(img.convert("RGB"), vertical_text=is_vert, draw_grid=True)
                        if thumb.width > thumb.height * 1.3:
                            if thumb.height > 1400:
                                r = 1400.0 / thumb.height
                                thumb = thumb.resize((max(1, int(round(thumb.width * r))), 1400), Image.Resampling.LANCZOS)
                        else:
                            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            cfg_kwargs = {
                "system_instruction": prompt,
                "temperature": 0.2,
                "max_output_tokens": 32768,
                "response_mime_type": "application/json",
            }
            safety = self._unrestricted_safety_settings(types)
            if safety:
                cfg_kwargs["safety_settings"] = safety
            if hasattr(types, "ThinkingConfig"):
                try:
                    ml = (self.model_name or "").lower()
                    if "gemini-3" in ml:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="HIGH")
                    elif "gemini-2.5" in ml:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=8192)
                except Exception:
                    pass
            config = types.GenerateContentConfig(**cfg_kwargs)
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    fast_fail_on_json_error=len(payload) > 1,
                    fast_fail_on_empty_streak=1 if len(payload) > 1 else 2,
                )
                if not isinstance(data, dict):
                    return {"corrections": [], "issues": []}
                if "corrections" in data and isinstance(data["corrections"], list):
                    data["_batch_pages"] = [int(p.get("page_no", 0)) for p in payload]
                    return data
                import re as _re
                parsed_corrs = []
                explain_raw = data.get("explain") if isinstance(data.get("explain"), dict) else {}
                explain_by_page = {}
                for ek, ev in explain_raw.items():
                    em = _re.search(r"(\d+)", str(ek))
                    if em and str(ev or "").strip():
                        explain_by_page[int(em.group(1))] = str(ev).strip()
                src_map = data.get("pages") if isinstance(data.get("pages"), dict) else data
                for k, v in (src_map or {}).items():
                    if str(k) in ("explain", "issues"):
                        continue
                    cmds = v.get("commands") if isinstance(v, dict) else (v if isinstance(v, list) else None)
                    if not isinstance(cmds, list) or not cmds:
                        continue
                    m_p = _re.search(r"(\d+)", str(k))
                    if not m_p:
                        continue
                    p_num = int(m_p.group(1))
                    parsed_corrs.append({"page_no": p_num, "commands": cmds, "reason": explain_by_page.get(p_num, "")})
                return {"corrections": parsed_corrs, "issues": list(data.get("issues", []) or []), "_batch_pages": [int(p.get("page_no", 0)) for p in payload]}
            except InterruptedError:
                raise
            except Exception as exc:
                if len(payload) > 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(payload) // 2
                    if log_cb:
                        reason_lbl = "응답 없음으로 분할 재시도" if _is_empty_response_error(exc) else "문자열/변환 오류로 분할 재시도"
                        log_cb(f"[{label}] {reason_lbl} ({len(payload)} -> {mid} + {len(payload) - mid}): {exc}")
                    left = run_payload_resilient(payload[:mid], f"{label}-1")
                    right = run_payload_resilient(payload[mid:], f"{label}-2")
                    return {
                        "corrections": list(left.get("corrections", []) or []) + list(right.get("corrections", []) or []),
                        "issues": list(left.get("issues", []) or []) + list(right.get("issues", []) or []),
                    }
                if len(payload) == 1 and (_is_json_parse_error(exc) or _is_empty_response_error(exc)):
                    p_no = payload[0].get("page_no", "?")
                    if log_cb:
                        log_cb(f"[내용 검수 건너뜀] p{p_no}: 빈 응답/파싱 오류로 원문 유지 ({exc})")
                    return {"corrections": [], "issues": []}
                raise

        def run_batch(batch_idx: int, payload: List[Dict]):
            data = run_payload_resilient(payload, f"내용 검수 {batch_idx + 1}/{total_batches}")
            return batch_idx, data

        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            future_to_idx = {ex.submit(run_batch, idx, batch): idx for idx, batch in enumerate(batches)}
            pending = set(future_to_idx.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    b_idx = future_to_idx[fut]
                    try:
                        batch_idx, data = fut.result()
                        results_by_idx[batch_idx] = data if isinstance(data, dict) else {}
                        if on_batch_done is not None and isinstance(data, dict):
                            on_batch_done(data)
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        failed_indices.append(b_idx)
                        if log_cb:
                            log_cb(f"[내용 검수 {b_idx + 1}/{total_batches} 실패 · 추후 재시도 예정] {exc}")
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, total_batches)
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)

        if failed_indices and not (cancelled_fn and cancelled_fn()):
            if log_cb:
                log_cb(f"[내용 검수 실패 배치 복구 재시도] {len(failed_indices)}개 배치 재시도")
            for b_idx in failed_indices:
                if cancelled_fn and cancelled_fn():
                    break
                try:
                    _, data = run_batch(b_idx, batches[b_idx])
                    results_by_idx[b_idx] = data if isinstance(data, dict) else {}
                    if on_batch_done is not None and isinstance(data, dict):
                        on_batch_done(data)
                    if log_cb:
                        log_cb(f"[내용 검수 {b_idx + 1}/{total_batches} 복구 성공]")
                except InterruptedError:
                    raise
                except Exception as exc:
                    if log_cb:
                        log_cb(f"[내용 검수 {b_idx + 1}/{total_batches} 최종 실패] {exc}")

        all_corrections = []
        all_issues = []
        for data in results_by_idx:
            if isinstance(data, dict):
                all_corrections.extend(data.get("corrections", []) or [])
                all_issues.extend(str(issue).strip() for issue in data.get("issues", []) or [] if str(issue).strip())

        page_orig_map = {int(page.get("page_no", 0)): str(page.get("text", "")) for page in pages}
        corrections = []
        seen = set()
        for item in all_corrections:
            if not isinstance(item, dict):
                continue
            try:
                page_no = int(item.get("page_no", 0))
            except (TypeError, ValueError):
                continue
            if page_no not in page_orig_map or page_no in seen:
                continue
            cmds = item.get("commands")
            if isinstance(cmds, list) and cmds:
                corrections.append({"page_no": page_no, "commands": cmds, "reason": str(item.get("reason", "")).strip()})
                seen.add(page_no)
                continue
            corrected = str(item.get("corrected_text", "")).strip()
            if corrected:
                orig_txt = page_orig_map[page_no]
                if not _HANGUL_RE.search(orig_txt) and _HANGUL_RE.search(corrected):
                    continue
                corrections.append({"page_no": page_no, "corrected_text": corrected, "reason": str(item.get("reason", "")).strip()})
                seen.add(page_no)
        return {"corrections": corrections, "issues": list(dict.fromkeys(all_issues))[:30]}


    def verify_review_commands(
        self,
        verify_items: List[Dict],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_concurrent: int = 4,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        batch_size: int = 10,
    ) -> set:
        if not verify_items:
            return set()
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "result": {"type": "STRING"},
                "rejected": {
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
            "required": ["result", "rejected"],
        }
        prompt = self._extra_prompt("prompt_extra_verify_commands") + VERIFY_REVIEW_COMMANDS_PROMPT
        bs = max(1, int(batch_size))
        batches = [verify_items[i:i + bs] for i in range(0, len(verify_items), bs)]
        rejected_reasons = {}
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), len(batches)))

        def run_verify_resilient(sub_batch: List[Dict], label: str) -> Dict[str, str]:
            contents = ["DATA:"]
            for item in sub_batch:
                p_no = int(item["page_no"])
                cmd_lines = [
                    f"<{c['id']}> func={c['func']} A={json.dumps(c.get('A',''), ensure_ascii=False)} B={json.dumps(c.get('B',''), ensure_ascii=False)} T={json.dumps(c.get('T',''), ensure_ascii=False)} D={json.dumps(c.get('D',''), ensure_ascii=False)} C={c.get('C',1)}"
                    for c in item["commands"]
                ]
                contents.append(
                    f"### PAGE {p_no} ###\nTEXT:\n{item['text']}\nCOMMANDS:\n" + "\n".join(cmd_lines)
                )
                if original_loader is not None and p_no > 0:
                    img = original_loader(p_no)
                    if img is not None:
                        num_loader = getattr(self, "_numbered_loader", None)
                        pre_num = num_loader(p_no) if callable(num_loader) else None
                        is_vert = (str(getattr(self, "orientation", "vertical")).lower() == "vertical")
                        if pre_num is not None:
                            thumb = draw_grid_on_numbered_image(pre_num, img, vertical_text=is_vert)
                        else:
                            thumb = annotate_line_numbers(img.convert("RGB"), vertical_text=is_vert, draw_grid=True)
                        if thumb.width > thumb.height * 1.3:
                            if thumb.height > 1400:
                                r = 1400.0 / thumb.height
                                thumb = thumb.resize((max(1, int(round(thumb.width * r))), 1400), Image.Resampling.LANCZOS)
                        else:
                            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            config = self._make_config(types, 0.2, 8192, schema, "HIGH")
            if hasattr(config, "model_copy"):
                config = config.model_copy(update={"system_instruction": prompt})
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    max_attempts=5,
                    fast_fail_on_json_error=len(sub_batch) > 1,
                    fast_fail_on_empty_streak=1 if len(sub_batch) > 1 else 2,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_batch) > 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_batch) // 2
                    if log_cb:
                        log_cb(f"[{label}] 응답 오류로 분할 재시도 ({len(sub_batch)} -> {mid} + {len(sub_batch) - mid}): {exc}")
                    merged_r = run_verify_resilient(sub_batch[:mid], f"{label}-1")
                    merged_r.update(run_verify_resilient(sub_batch[mid:], f"{label}-2"))
                    return merged_r
                if len(sub_batch) == 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc)):
                    return {}
                raise
            if not isinstance(data, dict):
                return {}
            if str(data.get("result", "")).strip().lower() == "none":
                return {}
            out_rej = {}
            for item in (data.get("rejected") or data.get("reject") or []):
                if isinstance(item, dict):
                    rid = str(item.get("id", "") or "").strip().lstrip("<").rstrip(">")
                    if rid:
                        out_rej[rid] = str(item.get("reason", "") or "").strip()
                elif str(item or "").strip():
                    rid = str(item).strip().lstrip("<").rstrip(">")
                    out_rej[rid] = "이미지 대조 불일치"
            return out_rej

        def run_verify_batch(b_idx: int, batch: List[Dict]) -> Dict[str, str]:
            return run_verify_resilient(batch, f"수정 명령 체크 {b_idx + 1}/{len(batches)}")

        done_count = 0
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(run_verify_batch, idx, b): idx for idx, b in enumerate(batches)}
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    try:
                        rejected_reasons.update(fut.result())
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if log_cb:
                            log_cb(f"[수정 명령 체크 오류 · 통과 처리] {exc}")
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, len(batches))
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)
        return rejected_reasons


    def verify_plus_positions(
        self,
        plus_items: List[Dict],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_concurrent: int = 4,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        batch_size: int = 1,
        temperature: float = 0.2,
        label_prefix: str = "plus 위치 재확인",
    ) -> Dict[str, Dict]:
        if not plus_items:
            return {}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "choices": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "id": {"type": "STRING"},
                            "anchor_line": {"type": "INTEGER"},
                            "position": {"type": "STRING", "enum": ["before", "after"]},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["id", "anchor_line", "position", "reason"],
                    },
                }
            },
            "required": ["choices"],
        }
        bs = max(1, int(batch_size))
        batches = [plus_items[i:i + bs] for i in range(0, len(plus_items), bs)]
        total_batches = len(batches)
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), total_batches))
        choices_by_id: Dict[str, Dict] = {}
        done_count = 0

        def run_plus_resilient(sub_batch: List[Dict], label: str) -> List[Dict]:
            contents = ["DATA:"]
            for item in sub_batch:
                p_no = int(item["page_no"])
                contents.append(
                    f"### PAGE {p_no} ###\n" + json.dumps(item["candidates"], ensure_ascii=False)
                )
                if original_loader is not None and p_no > 0:
                    img = original_loader(p_no)
                    if img is not None:
                        num_loader = getattr(self, "_numbered_loader", None)
                        pre_num = num_loader(p_no) if callable(num_loader) else None
                        is_vert = (str(getattr(self, "orientation", "vertical")).lower() == "vertical")
                        if pre_num is not None:
                            thumb = draw_grid_on_numbered_image(pre_num, img, vertical_text=is_vert)
                        else:
                            thumb = annotate_line_numbers(img.convert("RGB"), vertical_text=is_vert, draw_grid=True)
                        if thumb.width > thumb.height * 1.3:
                            if thumb.height > 1400:
                                r = 1400.0 / thumb.height
                                thumb = thumb.resize((max(1, int(round(thumb.width * r))), 1400), Image.Resampling.LANCZOS)
                        else:
                            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            config = self._make_config(types, float(temperature), 8192, schema, "HIGH")
            if hasattr(config, "model_copy"):
                config = config.model_copy(update={"system_instruction": self._extra_prompt("prompt_extra_plus_verify") + PLUS_POSITION_VERIFY_PROMPT})
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    max_attempts=5,
                    fast_fail_on_json_error=len(sub_batch) > 1,
                    fast_fail_on_empty_streak=1 if len(sub_batch) > 1 else 2,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_batch) > 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_batch) // 2
                    if log_cb:
                        log_cb(f"[{label}] 응답 오류로 분할 재시도 ({len(sub_batch)} -> {mid} + {len(sub_batch) - mid}): {exc}")
                    return run_plus_resilient(sub_batch[:mid], f"{label}-1") + run_plus_resilient(sub_batch[mid:], f"{label}-2")
                if len(sub_batch) == 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc)):
                    return []
                raise
            if not isinstance(data, dict):
                return []
            return list(data.get("choices", []) or [])

        def run_plus_batch(b_idx: int, batch: List[Dict]) -> List[Dict]:
            return run_plus_resilient(batch, f"{label_prefix} {b_idx + 1}/{total_batches}")

        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(run_plus_batch, idx, b): idx for idx, b in enumerate(batches)}
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    try:
                        for ch in fut.result():
                            if not isinstance(ch, dict):
                                continue
                            cid = str(ch.get("id", "") or "").strip()
                            try:
                                a_ln = int(ch.get("anchor_line", 0))
                            except (TypeError, ValueError):
                                a_ln = 0
                            pos = str(ch.get("position", "") or "").strip().lower()
                            if pos in ("right", "up", "prev"):
                                pos = "before"
                            elif pos in ("left", "down", "next"):
                                pos = "after"
                            if cid and a_ln >= 1 and pos in ("before", "after"):
                                choices_by_id[cid] = {
                                    "anchor_line": a_ln,
                                    "position": pos,
                                    "reason": str(ch.get("reason", "") or "").strip(),
                                }
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if log_cb:
                            log_cb(f"[plus 위치 재확인 오류 · 넘어감] {exc}")
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, total_batches)
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)
        return choices_by_id

    def verify_minus_deletions(
        self,
        minus_items: List[Dict],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_concurrent: int = 4,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        batch_size: int = 1,
        temperature: float = 0.2,
        label_prefix: str = "minus 삭제 투표",
    ) -> Dict[str, Dict]:
        if not minus_items:
            return {}
        from google.genai import types
        schema = {
            "type": "OBJECT",
            "properties": {
                "votes": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "id": {"type": "STRING"},
                            "decision": {"type": "STRING", "enum": ["delete", "cancel"]},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["id", "decision", "reason"],
                    },
                }
            },
            "required": ["votes"],
        }
        bs = max(1, int(batch_size))
        batches = [minus_items[i:i + bs] for i in range(0, len(minus_items), bs)]
        total_batches = len(batches)
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), total_batches))
        votes_by_id: Dict[str, Dict] = {}
        done_count = 0

        def run_minus_resilient(sub_batch: List[Dict], label: str) -> List[Dict]:
            contents = ["DATA:"]
            for item in sub_batch:
                p_no = int(item["page_no"])
                payload_obj = {
                    "page_no": p_no,
                    "lines": item.get("lines", {}),
                    "targets": item.get("targets", []),
                }
                contents.append(
                    f"### PAGE {p_no} ###\n" + json.dumps(payload_obj, ensure_ascii=False)
                )
                if original_loader is not None and p_no > 0:
                    img = original_loader(p_no)
                    if img is not None:
                        num_loader = getattr(self, "_numbered_loader", None)
                        pre_num = num_loader(p_no) if callable(num_loader) else None
                        is_vert = (str(getattr(self, "orientation", "vertical")).lower() == "vertical")
                        if pre_num is not None:
                            thumb = draw_grid_on_numbered_image(pre_num, img, vertical_text=is_vert)
                        else:
                            thumb = annotate_line_numbers(img.convert("RGB"), vertical_text=is_vert, draw_grid=True)
                        if thumb.width > thumb.height * 1.3:
                            if thumb.height > 1400:
                                r = 1400.0 / thumb.height
                                thumb = thumb.resize((max(1, int(round(thumb.width * r))), 1400), Image.Resampling.LANCZOS)
                        else:
                            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            config = self._make_config(types, float(temperature), 8192, schema, "HIGH")
            if hasattr(config, "model_copy"):
                config = config.model_copy(update={"system_instruction": self._extra_prompt("prompt_extra_verify_commands") + MINUS_VOTE_PROMPT})
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=label,
                    max_attempts=5,
                    fast_fail_on_json_error=len(sub_batch) > 1,
                    fast_fail_on_empty_streak=1 if len(sub_batch) > 1 else 2,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                if len(sub_batch) > 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc) or is_retryable_review_error(exc)):
                    mid = len(sub_batch) // 2
                    if log_cb:
                        log_cb(f"[{label}] 응답 오류로 분할 재시도 ({len(sub_batch)} -> {mid} + {len(sub_batch) - mid}): {exc}")
                    return run_minus_resilient(sub_batch[:mid], f"{label}-1") + run_minus_resilient(sub_batch[mid:], f"{label}-2")
                if len(sub_batch) == 1 and (_is_empty_response_error(exc) or _is_json_parse_error(exc)):
                    return []
                raise
            if not isinstance(data, dict):
                return []
            return list(data.get("votes", []) or [])

        def run_minus_batch(b_idx: int, batch: List[Dict]) -> List[Dict]:
            return run_minus_resilient(batch, f"{label_prefix} {b_idx + 1}/{total_batches}")

        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(run_minus_batch, idx, b): idx for idx, b in enumerate(batches)}
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    try:
                        for v in fut.result():
                            if not isinstance(v, dict):
                                continue
                            cid = str(v.get("id", "") or "").strip()
                            dec = str(v.get("decision", "") or "").strip().lower()
                            if dec not in ("delete", "cancel"):
                                dec = "cancel"
                            if cid:
                                votes_by_id[cid] = {
                                    "decision": dec,
                                    "reason": str(v.get("reason", "") or "").strip(),
                                }
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if log_cb:
                            log_cb(f"[minus 삭제 투표 오류 · 취소 안전 처리] {exc}")
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, total_batches)
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)
        return votes_by_id

    def check_pages_after_review(
        self,
        pages: List[Dict],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_concurrent: int = 4,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        original_loader: Optional[Callable[[int], Optional[Image.Image]]] = None,
        batch_size: int = 15,
    ) -> Dict[int, str]:
        if not pages:
            return {}
        from google.genai import types
        import re as _re

        bs = max(1, int(batch_size))
        batches = [pages[i:i + bs] for i in range(0, len(pages), bs)]
        total_batches = len(batches)
        key_cap = max(1, self.pool.slot_count() * 2) if hasattr(self.pool, "slot_count") else 2
        workers = max(1, min(key_cap, int(max_concurrent), total_batches))

        prompt = self._extra_prompt("prompt_extra_page_check") + PAGE_CHECK_PROMPT

        failed_map: Dict[int, str] = {}
        done_count = 0

        def run_check_batch(b_idx: int, batch: List[Dict]) -> Dict[int, str]:
            contents = ["DATA:"]
            valid_pages = set()
            for page in batch:
                p_no = int(page.get("page_no", 0))
                valid_pages.add(p_no)
                contents.append(f"### PAGE p{p_no} ###\n{page.get('text', '')}")
                if original_loader is not None and p_no > 0:
                    img = original_loader(p_no)
                    if img is not None:
                        num_loader = getattr(self, "_numbered_loader", None)
                        pre_num = num_loader(p_no) if callable(num_loader) else None
                        is_vert = (str(getattr(self, "orientation", "vertical")).lower() == "vertical")
                        if pre_num is not None:
                            thumb = draw_grid_on_numbered_image(pre_num, img, vertical_text=is_vert)
                        else:
                            thumb = annotate_line_numbers(img.convert("RGB"), vertical_text=is_vert, draw_grid=True)
                        if thumb.width > thumb.height * 1.3:
                            if thumb.height > 1400:
                                r = 1400.0 / thumb.height
                                thumb = thumb.resize((max(1, int(round(thumb.width * r))), 1400), Image.Resampling.LANCZOS)
                        else:
                            thumb.thumbnail((1100, 1400), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="JPEG", quality=85, optimize=True)
                        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))
            cfg_kwargs = {
                "system_instruction": prompt,
                "temperature": 0.2,
                "max_output_tokens": 8192,
                "response_mime_type": "application/json",
            }
            safety = self._unrestricted_safety_settings(types)
            if safety:
                cfg_kwargs["safety_settings"] = safety
            if hasattr(types, "ThinkingConfig"):
                try:
                    ml = (self.model_name or "").lower()
                    if "gemini-3" in ml:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="HIGH")
                    elif "gemini-2.5" in ml:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=8192)
                except Exception:
                    pass
            config = types.GenerateContentConfig(**cfg_kwargs)
            try:
                data = self._generate_json_with_retry(
                    contents=contents,
                    config=config,
                    cancelled_fn=cancelled_fn,
                    log_cb=log_cb,
                    label=f"페이지 체크 {b_idx + 1}/{total_batches}",
                    max_attempts=5,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                if log_cb:
                    log_cb(f"[페이지 체크 {b_idx + 1}/{total_batches} 오류 · 전체 True 처리] {exc}")
                return {}

            out: Dict[int, str] = {}
            if not isinstance(data, dict):
                return out
            for k, v in data.items():
                m = _re.search(r"(\d+)", str(k))
                if not m:
                    continue
                p_num = int(m.group(1))
                if p_num not in valid_pages:
                    continue
                st = v.get("state", True) if isinstance(v, dict) else v
                if isinstance(st, str):
                    is_ok = st.strip().lower() != "false"
                else:
                    is_ok = bool(st)
                if not is_ok:
                    out[p_num] = ""
            return out

        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(run_check_batch, idx, b): idx for idx, b in enumerate(batches)}
            pending = set(futs.keys())
            while pending:
                if cancelled_fn and cancelled_fn():
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    try:
                        failed_map.update(fut.result())
                    except InterruptedError:
                        raise
                    except Exception:
                        pass
                    done_count += 1
                    if progress_cb:
                        progress_cb(done_count, total_batches)
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)
        return failed_map
