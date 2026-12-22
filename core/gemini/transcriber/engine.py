from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Dict, List, Optional, Tuple

import json
from core.gemini.images import _make_labeled_png_bytes
from core.gemini.markup import (
    _is_empty_response_error,
    _is_json_parse_error,
    _is_rate_limit_error,
    _is_transient_gemini_error,
    _loads_json_relaxed,
    sanitize_custom_ruby_tags,
    strip_custom_ruby_to_base,
    strip_unbalanced_bold_tags,
    validate_inline_markup_tags,
)
from core.gemini.page_stats import compute_page_ink_ratio
from core.gemini.pool import GeminiKeyPool
from core.gemini.prompts import build_transcribe_system_prompt
from core.gemini.review import ReviewMixin
from core.gemini.schema import TRANSCRIBE_SCHEMA
from core.gemini.transcriber.models import GeminiPageResult, ImageOrLoader
import re
from core.gemini.transcriber.parser import parse_line_dict_paragraphs, parse_line_list_paragraphs, parse_page_paragraphs
from core.gemini.transcriber.split_helper import split_page_image_safe


class GeminiTranscriber(ReviewMixin):
    def __init__(
        self,
        api_keys: List[str],
        model_name: str = "gemini-3.1-flash-lite",
        rpm_per_key: int = 10,
        temperature: float = 0.1,
        temp_step: float = 0.25,
        max_retries: int = 3,
        language: str = "ja",
        orientation: str = "vertical",
        extra_prompts: Optional[Dict[str, str]] = None,
        image_quality: str = "lossless",
        enable_ruby: bool = True,
        enable_strong: bool = True,
        thinking_level: str = "HIGH",
    ):
        self.pool = GeminiKeyPool(api_keys=api_keys, rpm_per_key=rpm_per_key)
        self.model_name = model_name.strip() or "gemini-3.1-flash-lite"
        self.temperature = max(0.0, min(1.5, float(temperature)))
        self.temp_step = max(0.0, float(temp_step))
        self.max_retries = max(1, int(max_retries))
        self.language = language.lower()
        self.orientation = orientation.lower()
        self.extra_prompts = dict(extra_prompts or {})
        iq = str(image_quality or "lossless").strip().lower()
        self.image_quality = iq if iq in ("lossless", "high", "fast") else "lossless"
        self.enable_ruby = bool(enable_ruby)
        self.enable_strong = bool(enable_strong)
        th = str(thinking_level or "HIGH").strip().upper()
        self.thinking_level = th if th in ("OFF", "LOW", "MEDIUM", "HIGH") else "HIGH"

    def get_token_usage(self) -> Dict[str, int]:
        return self.pool.get_usage()

    def _build_transcribe_config(self, types_mod, temperature: float, model_to_use: str):
        safety = [
            types_mod.SafetySetting(category=cat, threshold=types_mod.HarmBlockThreshold.BLOCK_NONE)
            for cat in (
                types_mod.HarmCategory.HARM_CATEGORY_HARASSMENT,
                types_mod.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                types_mod.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                types_mod.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
            )
        ]
        kwargs = {
            "system_instruction": self._extra_prompt("prompt_extra_ocr") + build_transcribe_system_prompt(self.language, self.orientation, enable_ruby=self.enable_ruby, enable_strong=self.enable_strong),
            "temperature": float(max(0.0, min(1.5, temperature))),
            "max_output_tokens": 32768,
            "response_mime_type": "application/json",
            "safety_settings": safety,
        }
        model_l = (model_to_use or "").lower()
        if hasattr(types_mod, "ThinkingConfig"):
            try:
                th = getattr(self, "thinking_level", "HIGH")
                if "gemini-3" in model_l:
                    g3_map = {"OFF": "MINIMAL", "LOW": "LOW", "MEDIUM": "MEDIUM", "HIGH": "HIGH"}
                    kwargs["thinking_config"] = types_mod.ThinkingConfig(thinking_level=g3_map.get(th, "HIGH"))
                elif "gemini-2.5" in model_l:
                    b_map = {"OFF": 0, "LOW": 1024, "MEDIUM": 8192, "HIGH": 24576}
                    kwargs["thinking_config"] = types_mod.ThinkingConfig(thinking_budget=b_map.get(th, 24576))
            except Exception:
                pass
        return types_mod.GenerateContentConfig(**kwargs)

    def _call_batch_once(
        self,
        batch: List[Tuple[int, ImageOrLoader]],
        temperature: float,
        model_override: Optional[str] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        use_numbered_cache: bool = True,
    ) -> Dict[int, GeminiPageResult]:
        from google.genai import types

        model_to_use = (model_override or self.model_name).strip()
        contents = []
        pre_toc = getattr(self, "_pre_printed_toc", None)
        if pre_toc:
            contents.append("PRINTED_TOC: " + json.dumps(pre_toc, ensure_ascii=False))
        mapping_desc = []
        ink_ratios: Dict[int, float] = {}
        num_loader = getattr(self, "_numbered_loader", None)
        for seq_idx, (page_no, img_or_fn) in enumerate(batch, start=1):
            img = img_or_fn() if callable(img_or_fn) else img_or_fn
            ink_r = compute_page_ink_ratio(img)
            ink_ratios[page_no] = ink_r
            num_img = num_loader(page_no) if (use_numbered_cache and callable(num_loader)) else None
            use_img = num_img if num_img is not None else img
            contents.append(
                f"### IMAGE {seq_idx} (page_no={page_no}) ###"
            )
            contents.append(
                types.Part.from_bytes(
                    data=_make_labeled_png_bytes(use_img, seq_idx, page_no, total_count=len(batch), vertical_text=(self.orientation == 'vertical'), already_numbered=(num_img is not None), raw_img=img, quality_mode=self.image_quality),
                    mime_type="image/png" if self.image_quality == "lossless" else "image/jpeg",
                )
            )
            mapping_desc.append(f"IMAGE {seq_idx} -> page_no={page_no}")

        if self.language == "ja":
            contents.append(
                "各画像を1枚ずつ完全に独立して文字起こしし、{\"page<page_no>\": {\"1\": \"...\", \"2\": \"...\"}} 形式のJSON辞書のみで返してください（他画像との連結禁止）：\n"
                + "\n".join(mapping_desc)
            )
        else:
            contents.append(
                "Transcribe each image independently into {\"page<page_no>\": {\"1\": \"...\", \"2\": \"...\"}} JSON:\n"
                + "\n".join(mapping_desc)
            )

        config = self._build_transcribe_config(types, temperature, model_to_use)
        resp = self.pool.generate(
            cancelled_fn=cancelled_fn,
            model=model_to_use,
            contents=contents,
            config=config,
        )

        raw_text = (getattr(resp, "text", None) or "").strip()
        if not raw_text:
            raise ValueError("Gemini 응답이 비어 있습니다 (안전 필터 또는 빈 출력).")

        data = _loads_json_relaxed(raw_text)
        seq_to_pno = {seq_idx: p_no for seq_idx, (p_no, _) in enumerate(batch, start=1)}
        expected_set = {p for p, _ in batch}
        parsed_map: Dict[int, GeminiPageResult] = {}

        if isinstance(data, dict) and isinstance(data.get("pages"), list):
            for p_item in data.get("pages", []):
                p_no = int(p_item.get("page_no", -1))
                img_idx = int(p_item.get("image_index", -1))
                if img_idx in seq_to_pno:
                    p_no = seq_to_pno[img_idx]
                elif p_no not in expected_set:
                    continue
                ends_open = bool(p_item.get("ends_open", False))
                raw_paras = p_item.get("paragraphs", [])
                para_objs = parse_page_paragraphs(raw_paras, ends_open, p_no, self.language)
                parsed_map[p_no] = GeminiPageResult(
                    page_no=p_no,
                    paragraphs=para_objs,
                    used_temp=temperature,
                    used_model=model_to_use,
                    ink_ratio=ink_ratios.get(p_no, -1.0),
                )
        elif isinstance(data, dict):
            for key, val in data.items():
                if not isinstance(val, (dict, list)):
                    continue
                k_str = str(key).strip()
                m_page = re.fullmatch(r"page\s*(\d+)", k_str, re.IGNORECASE)
                m_img = re.fullmatch(r"(?:image|img)\s*#?\s*(\d+)", k_str, re.IGNORECASE)
                if m_page:
                    p_no = int(m_page.group(1))
                elif m_img:
                    p_no = seq_to_pno.get(int(m_img.group(1)), -1)
                elif k_str.isdigit():
                    p_no = int(k_str)
                else:
                    continue
                if p_no not in expected_set or p_no in parsed_map:
                    continue
                para_objs = parse_line_list_paragraphs(val, p_no, self.language) if isinstance(val, list) else parse_line_dict_paragraphs(val, p_no, self.language)
                parsed_map[p_no] = GeminiPageResult(
                    page_no=p_no,
                    paragraphs=para_objs,
                    used_temp=temperature,
                    used_model=model_to_use,
                    ink_ratio=ink_ratios.get(p_no, -1.0),
                )

        if len(parsed_map) >= 2:
            seen_norm = {}
            dup_pages = set()
            for p_no in sorted(parsed_map):
                norm = "".join("".join(pr.plain_text.split()) for pr in parsed_map[p_no].paragraphs)
                if len(norm) >= 40:
                    if norm in seen_norm:
                        dup_pages.add(p_no)
                        dup_pages.add(seen_norm[norm])
                    else:
                        seen_norm[norm] = p_no
            for dp in dup_pages:
                parsed_map.pop(dp, None)

        return parsed_map

    def transcribe_batch_resilient(
        self,
        batch: List[Tuple[int, ImageOrLoader]],
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        start_temp: Optional[float] = None,
        model_override: Optional[str] = None,
        max_attempts: Optional[int] = None,
        split_depth: int = 0,
        on_partial_done: Optional[Callable[[Dict[int, GeminiPageResult]], None]] = None,
        skip_on_empty: bool = False,
    ) -> Tuple[Dict[int, GeminiPageResult], Dict[int, str]]:
        results: Dict[int, GeminiPageResult] = {}
        failures: Dict[int, str] = {}
        pending = list(batch)
        base_temp = self.temperature if start_temp is None else float(start_temp)
        attempts = max(1, int(max_attempts if max_attempts is not None else self.max_retries))
        consecutive_empty = 0

        for attempt in range(1, attempts + 1):
            if not pending or (cancelled_fn and cancelled_fn()):
                break
            step = self.temp_step if self.temp_step > 0 else 0.2
            cur_temp = round(max(0.0, min(1.5, base_temp + step * (attempt - 1))), 4)
            try:
                got = self._call_batch_once(
                    pending,
                    temperature=cur_temp,
                    model_override=model_override,
                    cancelled_fn=cancelled_fn,
                    use_numbered_cache=(split_depth == 0),
                )
                consecutive_empty = 0
                if got and on_partial_done is not None:
                    on_partial_done(got)
                results.update(got)
                pending = [(p, img) for p, img in pending if p not in results]
                if not pending:
                    return results, {}
                if log_cb:
                    log_cb(f"누락 페이지 {[p for p, _ in pending]} 누적 재시도 ({attempt}/{attempts}, temp={cur_temp})")
            except InterruptedError:
                raise
            except Exception as exc:
                err_str = str(exc) or type(exc).__name__
                for p, _ in pending:
                    failures[p] = err_str
                if _is_empty_response_error(exc):
                    consecutive_empty += 1
                    if skip_on_empty:
                        if log_cb:
                            log_cb(f"[재OCR 건너뜀] {[p for p, _ in pending]}: 응답 없음(필터)으로 기존 결과 유지")
                        return results, {p: "빈 응답(필터)으로 건너뜀" for p, _ in pending if p not in results}
                else:
                    consecutive_empty = 0
                if log_cb:
                    log_cb(f"요청 오류 {[p for p, _ in pending]} (시도 {attempt}/{attempts}, temp={cur_temp}): {err_str}")
                empty_split = consecutive_empty >= 2
                if empty_split and log_cb:
                    log_cb(f"응답이 2회 연속 비어 있어 즉시 분할 재시도 {[p for p, _ in pending]}")
                if len(pending) > 1 and (empty_split or _is_json_parse_error(exc) or (not _is_transient_gemini_error(exc) and attempt >= 2)):
                    mid = len(pending) // 2
                    l_res, l_fail = self.transcribe_batch_resilient(
                        pending[:mid], cancelled_fn, log_cb, start_temp=cur_temp, model_override=model_override, max_attempts=3, on_partial_done=on_partial_done
                    )
                    r_res, r_fail = self.transcribe_batch_resilient(
                        pending[mid:], cancelled_fn, log_cb, start_temp=cur_temp, model_override=model_override, max_attempts=3, on_partial_done=on_partial_done
                    )
                    results.update(l_res)
                    results.update(r_res)
                    failures.update(l_fail)
                    failures.update(r_fail)
                    return results, {p: f for p, f in failures.items() if p not in results}
                if len(pending) == 1 and split_depth < 3 and (empty_split or _is_json_parse_error(exc) or (not _is_transient_gemini_error(exc) and attempt >= 2)):
                    p_no, img_or_fn = pending[0]
                    raw_img = img_or_fn() if callable(img_or_fn) else img_or_fn
                    halves = split_page_image_safe(raw_img, vertical_text=(self.orientation == "vertical"))
                    if halves is not None:
                        first_img, second_img = halves
                        if log_cb:
                            log_cb(f"p{p_no} JSON/반복 오류로 여백 기준 반분할 재시도 (깊이 {split_depth + 1})")
                        res1, fail1 = self.transcribe_batch_resilient(
                            [(p_no, first_img)], cancelled_fn, log_cb, start_temp=cur_temp, model_override=model_override, max_attempts=2, split_depth=split_depth + 1
                        )
                        res2, fail2 = self.transcribe_batch_resilient(
                            [(p_no, second_img)], cancelled_fn, log_cb, start_temp=cur_temp, model_override=model_override, max_attempts=2, split_depth=split_depth + 1
                        )
                        if p_no in res1 and p_no in res2:
                            combined_paras = list(res1[p_no].paragraphs) + list(res2[p_no].paragraphs)
                            for r_idx, para_obj in enumerate(combined_paras):
                                para_obj.reading_order = r_idx
                            combined_res = {
                                p_no: GeminiPageResult(
                                    page_no=p_no,
                                    paragraphs=combined_paras,
                                    used_temp=res2[p_no].used_temp,
                                    used_model=res2[p_no].used_model,
                                    ink_ratio=compute_page_ink_ratio(raw_img),
                                )
                            }
                            if on_partial_done is not None:
                                on_partial_done(combined_res)
                            return combined_res, {}
                        err_msg = fail1.get(p_no) or fail2.get(p_no) or err_str
                        return {}, {p_no: err_msg}
                if _is_rate_limit_error(exc) or "503" in err_str or "UNAVAILABLE" in err_str.upper():
                    self._sleep_cancelable(1.0, cancelled_fn=cancelled_fn)

        for p, _ in pending:
            if p not in results and p not in failures:
                failures[p] = "응답에서 해당 페이지가 누락되었습니다."
        return results, {p: f for p, f in failures.items() if p not in results}

    def transcribe_pages_parallel(
        self,
        pages: List[Tuple[int, ImageOrLoader]],
        batch_size: int = 4,
        max_concurrent: int = 4,
        on_batch_done: Optional[Callable[[Dict[int, GeminiPageResult]], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        max_attempts: Optional[int] = None,
        skip_on_empty: bool = False,
    ) -> Tuple[Dict[int, GeminiPageResult], Dict[int, str]]:
        if not pages:
            return {}, {}

        bs = max(1, int(batch_size))
        batches = [pages[i:i + bs] for i in range(0, len(pages), bs)]
        all_results: Dict[int, GeminiPageResult] = {}
        all_failures: Dict[int, str] = {}

        ex = ThreadPoolExecutor(max_workers=max(1, int(max_concurrent)))
        try:
            pending = {ex.submit(self.transcribe_batch_resilient, b, cancelled_fn, log_cb, None, None, max_attempts, 0, on_batch_done, skip_on_empty) for b in batches}
            while pending:
                if cancelled_fn and cancelled_fn():
                    for fut in list(pending):
                        if fut.done() and not fut.cancelled():
                            try:
                                res_map, fail_map = fut.result()
                                all_results.update(res_map)
                                all_failures.update(fail_map)
                                if on_batch_done and res_map:
                                    on_batch_done(res_map)
                            except Exception:
                                pass
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise InterruptedError("취소됨")
                done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    res_map, fail_map = fut.result()
                    all_results.update(res_map)
                    all_failures.update(fail_map)
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown(wait=True)
        return all_results, all_failures

    def vote_remove_broken_markup(
        self,
        bad_lines: List[str],
        cancelled_fn: Optional[Callable[[], bool]] = None,
    ) -> List[bool]:
        if not bad_lines:
            return []
        try:
            from google.genai import types
            prompt = (
                "次の各行には破損したルビ(<r>,<p>)または太字(<b>)タグが残っています。"
                "各行について、壊れたルビ/タグを完全に削除して親文字・本文のみに戻すべきなら true を、"
                "そのまま維持すべきなら false を JSON 配列で返してください。"
                "必ず {\"remove\": [true, ...]} 形式のみで出力してください。\n"
                + json.dumps(bad_lines, ensure_ascii=False)
            )
            cfg = types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=1024,
                response_mime_type="application/json",
            )
            resp = self.pool.generate(
                cancelled_fn=cancelled_fn,
                model=self.model_name,
                contents=[prompt],
                config=cfg,
            )
            data = _loads_json_relaxed((getattr(resp, "text", None) or "").strip())
            flags = data.get("remove", []) if isinstance(data, dict) else []
            if isinstance(flags, list) and len(flags) == len(bad_lines):
                return [bool(x) for x in flags]
        except InterruptedError:
            raise
        except Exception:
            pass
        return [True] * len(bad_lines)

    def _page_result_markup_errors(self, page_result: GeminiPageResult) -> List[Tuple[int, str, List[str]]]:
        found = []
        for idx, para in enumerate(page_result.paragraphs):
            raw = "".join(f"<b>{sp.text}</b>" if sp.is_bold else sp.text for sp in para.spans)
            if "<" not in raw:
                continue
            errs = validate_inline_markup_tags(raw)
            if errs:
                found.append((idx, raw, errs))
        return found

    def verify_and_repair_page_markup(
        self,
        page_no: int,
        page_result: GeminiPageResult,
        img_or_fn: ImageOrLoader,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> GeminiPageResult:
        errs = self._page_result_markup_errors(page_result)
        if not errs:
            return page_result
        if log_cb:
            log_cb(f"[태그 검증 오류] {page_no}p에서 잘못된 루비/볼드 태그 {len(errs)}건 감지 → 1회 재OCR 실행")
        try:
            retry_map = self._call_batch_once(
                [(page_no, img_or_fn)],
                temperature=min(1.5, self.temperature + (self.temp_step if self.temp_step > 0 else 0.15)),
                cancelled_fn=cancelled_fn,
                use_numbered_cache=False,
            )
            retry_res = retry_map.get(page_no)
            if retry_res is not None:
                retry_errs = self._page_result_markup_errors(retry_res)
                if not retry_errs:
                    if log_cb:
                        log_cb(f"[태그 재OCR 복구 성공] {page_no}p")
                    return retry_res
                page_result = retry_res
                errs = retry_errs
        except InterruptedError:
            raise
        except Exception:
            pass
        if log_cb:
            log_cb(f"[태그 AI 제거 투표] {page_no}p 잔여 오류 {len(errs)}건")
        bad_lines = [raw for _, raw, _ in errs]
        remove_flags = self.vote_remove_broken_markup(bad_lines, cancelled_fn=cancelled_fn)
        from core.gemini.markup import parse_inline_bold_spans
        for (p_idx, raw, _), do_remove in zip(errs, remove_flags):
            if do_remove:
                cleaned = strip_unbalanced_bold_tags(strip_custom_ruby_to_base(raw))
            else:
                cleaned = strip_unbalanced_bold_tags(sanitize_custom_ruby_tags(raw))
            page_result.paragraphs[p_idx].spans = parse_inline_bold_spans(cleaned, False)
        return page_result

