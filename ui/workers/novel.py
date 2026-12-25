import time
from ui.workers.entries import compute_logical_page_labels, lookup_page_override
from pathlib import Path
import threading
from typing import Dict, List

from core.export.epub import deduplicate_entries
from core.export.epub.styles import EpubDesignConfig
from core.export.exporters import export_light_novel, load_ocr_backup, save_ocr_backup
from concurrent.futures import ThreadPoolExecutor
from core.gemini import GeminiTranscriber, parse_api_keys
from core.gemini.images import annotate_line_numbers, detect_visual_line_spans
from core.vision.image_utils import load_entry_image, load_image_rgb
from core.vision.novel_detector import SplitPart
from core.vision.page_pipeline import prepare_text_ocr_image
from core.config.paths import DIR_BACK_OCR, DIR_EPUB, DIR_OUT
from core.ocr import apply_local_pre_corrections, merge_consecutive_title_entries


class NovelMixin():
    def _emit_token_usage(self, transcriber):
        if transcriber is None:
            return
        usage = transcriber.get_token_usage()
        self.token_usage.emit(usage["input_tokens"], usage["output_tokens"], usage["total_tokens"], usage.get("requests", 0))

    def _run_novel(self, expanded_parts: List[tuple], workers: int):
        book_name = self.opts.book_title.strip() or self.opts.input_dir.name or "output_novel"
        backup_dir = DIR_BACK_OCR / book_name
        backup_json = backup_dir / "ocr_backup.json"
        total = len(expanded_parts)
        entries_map = {}
        source_keys = {}
        trim_overrides = self.opts.illust_trim_overrides or {}
        side_crops = self.opts.illust_side_crops or {}
        pipeline_params = self._pipeline_params()
        path_by_page: Dict[int, Path] = {}
        part_meta_by_page: Dict[int, tuple] = {}
        run_tmp = getattr(self, "_run_tmp_dir", None)

        raw_label_map = compute_logical_page_labels([item[2] for item in expanded_parts], source_names=[item[0] for item in expanded_parts])
        page_labels = {
            page_no: raw_label_map.get(page_no - 1, str(page_no))
            for page_no in range(1, len(expanded_parts) + 1)
        }
        self._page_labels = dict(page_labels)
        init_meta = [
            (page_no, bool(part.is_illustration), str(part_path or ""), page_labels.get(page_no, str(page_no)))
            for page_no, (_, _, part, part_path, _, blank) in enumerate(expanded_parts, start=1)
            if part_path is not None
        ]
        self.pages_initialized.emit(init_meta)
        for page_no, (source_name, part_index, part, part_path, fp, blank) in enumerate(expanded_parts, start=1):
            if part_path is not None:
                path_by_page[page_no] = part_path
            part_meta_by_page[page_no] = (source_name, part_index, part, fp)
            override_key = f"{source_name}::{part_index}::{fp}"
            source_keys[page_no] = self._source_key(
                source_name,
                part_index,
                part,
                trim_override=lookup_page_override(trim_overrides, source_name, part_index, fp)[0],
                fingerprint=fp,
                side_crop=side_crops.get(override_key),
            )

        if self.opts.resume_from_backup and backup_json.is_file():
            try:
                old_entries = load_ocr_backup(backup_json)
                old_by_page = {entry["page_no"]: entry for entry in old_entries}
                reused = 0
                for page_no, entry in old_by_page.items():
                    if page_no <= total and entry.get("ocr_version", 0) >= 4 and entry.get("source_key") == source_keys.get(page_no):
                        if not entry.get("source_config"):
                            _src_n = str(entry.get("source_name", ""))
                            _p_idx = int(entry.get("source_part_index", 0))
                            _fp_v = str(entry.get("page_fingerprint", ""))
                            entry["source_config"] = self._source_config(source_name=_src_n, override_key=f"{_src_n}::{_p_idx}::{_fp_v}")
                        entries_map[page_no] = entry
                        reused += 1
                        if entry.get("type") == "illustration":
                            if entry.get("image_path"):
                                self.page_image_updated.emit(page_no, str(entry["image_path"]))
                            self.page_status.emit(page_no, "성공", "백업 재사용 (삽화)", "")
                        else:
                            from core.ocr.local_fix import split_lumped_toc_paragraphs
                            entry["paragraphs"] = split_lumped_toc_paragraphs(entry.get("paragraphs", []))
                            t_prev = self._paragraphs_to_editable_text(entry.get("paragraphs", []))
                            self.page_status.emit(page_no, "성공", f"백업 재사용 ({sum(len(p.plain_text) for p in entry.get('paragraphs', []))}자)", t_prev)
                self.log.emit(f"백업 확인: {reused}/{total}페이지 재사용")
            except Exception as exc:
                self.log.emit(f"백업을 읽지 못해 새로 인식합니다: {exc}")

        text_targets = []
        all_text_targets = []
        text_meta = {}
        illust_items = []
        backup_failed_pages = {}
        for page_no, (source_name, part_index, part, part_path, fp, blank) in enumerate(expanded_parts, start=1):
            if part_path is None:
                continue
            source_key = source_keys[page_no]
            in_backup = page_no in entries_map
            if in_backup and entries_map[page_no].get("type") == "illustration":
                continue
            if not in_backup and part.is_illustration:
                illust_items.append((page_no, source_name, part_index, part, part_path, fp, source_key))
            elif not part.is_illustration or in_backup:
                def make_loader(p_path=part_path, meta_p=part):
                    raw = load_image_rgb(p_path)
                    if meta_p.header_cut_applied:
                        return raw
                    temp_part = SplitPart(
                        raw,
                        meta_p.split_note,
                        meta_p.is_illustration,
                        meta_p.analysis_reason,
                        header_cut_applied=meta_p.header_cut_applied,
                        detected_header_cut_y=meta_p.detected_header_cut_y,
                        is_mini_illust=meta_p.is_mini_illust,
                    )
                    return prepare_text_ocr_image(temp_part, pipeline_params)

                all_text_targets.append((page_no, make_loader))
                text_meta[page_no] = (source_name, part_index, part, source_key, make_loader, fp)
                if not in_backup:
                    text_targets.append((page_no, make_loader))
                elif entries_map[page_no].get("ocr_error"):
                    backup_failed_pages[page_no] = str(entries_map[page_no].get("ocr_error", ""))

        if illust_items:
            ill_total = len(illust_items)
            self.progress_stage.emit(f"2/5 삽화 정리 (0/{ill_total})")
            self.progress.emit(0, ill_total)
            for idx, (page_no, source_name, part_index, part, part_path, fp, source_key) in enumerate(illust_items, start=1):
                if self._cancelled:
                    if entries_map:
                        save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                        self.log.emit(f"중단됨 · 백업 저장 완료 ({backup_json})")
                    msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                    self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                    return
                override_key = f"{source_name}::{part_index}::{fp}"
                raw_img = load_image_rgb(part_path)
                entries_map[page_no] = self._make_illustration_entry(
                    page_no,
                    source_name,
                    part_index,
                    part,
                    source_key,
                    f"로컬 이미지 분석: {part.analysis_reason}",
                    trim_override=lookup_page_override(trim_overrides, source_name, part_index, fp)[0],
                    raw_image=raw_img,
                    fingerprint=fp,
                    save_dir=run_tmp,
                    side_crop=None if getattr(part, "side_crop_applied", False) else side_crops.get(override_key),
                    side_crop_applied=bool(getattr(part, "side_crop_applied", False)),
                )
                self.log.emit(f"[{page_no}/{total}] 로컬 삽화 판정: {part.analysis_reason}")
                ill_ent = entries_map.get(page_no, {})
                if ill_ent.get("image_path"):
                    self.page_image_updated.emit(page_no, str(ill_ent["image_path"]))
                self.page_status.emit(page_no, "성공", f"로컬 삽화 판정: {part.analysis_reason}", "")
                self.progress_stage.emit(f"2/5 삽화 정리 ({idx}/{ill_total})")
                self.progress.emit(idx, ill_total)

        api_keys = parse_api_keys(self.opts.gemini_api_keys)
        if not api_keys:
            raise RuntimeError("Gemini API 키가 입력되지 않았습니다.")
        transcriber = GeminiTranscriber(api_keys=api_keys, model_name=self.opts.gemini_model, rpm_per_key=self.opts.gemini_rpm, temperature=self.opts.gemini_temperature, temp_step=self.opts.gemini_temp_step, max_retries=self.opts.gemini_max_retries, language=self.opts.ocr_language, orientation=self.opts.ocr_orientation, extra_prompts=self.opts.extra_prompts, image_quality=str(getattr(self.opts, "ocr_image_quality", "lossless")), enable_ruby=bool(getattr(self.opts, "ocr_enable_ruby", True)), enable_strong=bool(getattr(self.opts, "ocr_enable_strong", True)), thinking_level=str(getattr(self.opts, "gemini_thinking_level", "HIGH")), timeout_sec=int(getattr(self.opts, "gemini_timeout_sec", 300)))
        eff_batch_size = max(1, int(self.opts.gemini_batch_size))
        eff_concurrent = max(1, int(self.opts.gemini_max_concurrent))
        engine_label = "Gemini"
        num_dir = (run_tmp if run_tmp is not None else backup_dir) / "_numbered_pages"
        num_dir.mkdir(parents=True, exist_ok=True)
        is_vert = (str(getattr(self.opts, "ocr_orientation", "vertical")).lower() == "vertical")
        if all_text_targets:
            from concurrent.futures import as_completed
            num_total = len(all_text_targets)
            self.progress_stage.emit(f"2/5 줄 번호 매기는 중 (0/{num_total})")
            self.progress.emit(0, num_total)
            def _build_num_png(item_t):
                p_n, fn_l = item_t
                out_np = num_dir / f"p{p_n:04d}.png"
                if not out_np.is_file():
                    im_raw = fn_l() if callable(fn_l) else fn_l
                    if im_raw is not None:
                        annotate_line_numbers(im_raw, vertical_text=is_vert).save(out_np, format="PNG")
                if out_np.is_file():
                    self.page_image_updated.emit(p_n, str(out_np))
            with ThreadPoolExecutor(max_workers=max(1, min(8, workers))) as ex_num:
                futs_n = [ex_num.submit(_build_num_png, it) for it in all_text_targets]
                for done_n, fut_n in enumerate(as_completed(futs_n), start=1):
                    fut_n.result()
                    self.progress_stage.emit(f"2/5 줄 번호 매기는 중 ({done_n}/{num_total})")
                    self.progress.emit(done_n, num_total)

        def _numbered_loader(p_no: int):
            p_np = num_dir / f"p{p_no:04d}.png"
            if p_np.is_file():
                return load_image_rgb(p_np)
            return None

        transcriber._numbered_loader = _numbered_loader
        self._active_transcriber = transcriber
        transcriber.pool._on_usage_change = lambda u: self.token_usage.emit(u['input_tokens'], u['output_tokens'], u['total_tokens'], u.get('requests', 0))
        self._pre_toc_detected = {}
        self._pre_toc_scanned_pages = set()
        if text_targets and not self._cancelled:
            pre_toc_pages = []
            seen_pre_pages = set()
            for p_no_i in sorted(entries_map):
                ent_i = entries_map[p_no_i]
                if ent_i.get("type") != "illustration":
                    continue
                if p_no_i <= 0 or (p_no_i == 1 and ent_i.get("is_cover", False)):
                    continue
                im_i = load_entry_image(ent_i)
                if im_i is None:
                    p_raw = path_by_page.get(p_no_i)
                    if p_raw is not None and p_raw.is_file():
                        im_i = load_image_rgb(p_raw)
                if im_i is not None:
                    pre_toc_pages.append((p_no_i, im_i))
                    seen_pre_pages.add(p_no_i)
            for p_no_t, fn_t in all_text_targets:
                if p_no_t > 20 or p_no_t in seen_pre_pages:
                    continue
                im_t = fn_t() if callable(fn_t) else fn_t
                if im_t is not None:
                    pre_toc_pages.append((p_no_t, im_t))
                    seen_pre_pages.add(p_no_t)
            import json as _json_pt
            pre_toc_cache_path = backup_dir / "pre_toc_cache.json"
            pre_toc_lock = threading.Lock()
            pre_toc_done_pages: Dict[str, Dict] = {}
            if self.opts.resume_from_backup and pre_toc_cache_path.is_file():
                try:
                    cached_pt = _json_pt.loads(pre_toc_cache_path.read_text(encoding="utf-8"))
                    if isinstance(cached_pt, dict) and isinstance(cached_pt.get("done_pages"), dict):
                        pre_toc_done_pages = dict(cached_pt["done_pages"])
                except Exception:
                    pre_toc_done_pages = {}
            if not hasattr(self, "_pre_toc_scanned_pages") or self._pre_toc_scanned_pages is None:
                self._pre_toc_scanned_pages = set()
            if not hasattr(self, "_pre_toc_detected") or self._pre_toc_detected is None:
                self._pre_toc_detected = {}
            if not hasattr(self, "_pre_chapter_title_detected") or self._pre_chapter_title_detected is None:
                self._pre_chapter_title_detected = {}

            pre_printed_toc_restored: List[str] = []
            seen_restored_toc = set()
            remaining_pre_toc_pages = []
            reused_pre_cnt = 0
            for p_no_t, im_t in pre_toc_pages:
                rec = pre_toc_done_pages.get(str(p_no_t))
                cur_sk = str(source_keys.get(p_no_t, ""))
                if isinstance(rec, dict) and rec.get("source_key") == cur_sk:
                    reused_pre_cnt += 1
                    self._pre_toc_scanned_pages.add(int(p_no_t))
                    for item_r in (rec.get("items") or []):
                        if not isinstance(item_r, dict):
                            continue
                        kind_r = str(item_r.get("kind", "") or "").lower()
                        if kind_r == "toc_list":
                            self._pre_toc_detected[int(p_no_t)] = item_r
                            for et_r in (item_r.get("entries") or []):
                                s_r = str(et_r).strip()
                                if s_r and s_r not in seen_restored_toc:
                                    seen_restored_toc.add(s_r)
                                    pre_printed_toc_restored.append(s_r)
                        elif kind_r == "chapter_title":
                            self._pre_toc_detected[int(p_no_t)] = item_r
                            t_r = str(item_r.get("title", "")).strip()
                            if t_r:
                                self._pre_chapter_title_detected[int(p_no_t)] = t_r
                else:
                    remaining_pre_toc_pages.append((p_no_t, im_t))
            if reused_pre_cnt > 0:
                if pre_printed_toc_restored:
                    transcriber._pre_printed_toc = list(pre_printed_toc_restored)
                self.log.emit(f"사전 목차 캐시 재사용: {reused_pre_cnt}/{len(pre_toc_pages)}장 (남은 {len(remaining_pre_toc_pages)}장 검색)")
            pre_toc_pages = remaining_pre_toc_pages

            def _save_pre_toc_batch(batch_items, batch_rows):
                by_p_rows = {}
                for row_item in (batch_rows or []):
                    if not isinstance(row_item, dict):
                        continue
                    try:
                        rp_no = int(row_item.get("page_no", 0))
                    except (TypeError, ValueError):
                        continue
                    kind_b = str(row_item.get("kind", "") or "").strip().lower()
                    if kind_b in ("toc_list", "chapter_title"):
                        by_p_rows.setdefault(rp_no, []).append(row_item)
                with pre_toc_lock:
                    for bp_no, _ in batch_items:
                        bp_int = int(bp_no)
                        rows_for_p = by_p_rows.get(bp_int, [])
                        pre_toc_done_pages[str(bp_int)] = {
                            "source_key": str(source_keys.get(bp_int, "")),
                            "items": rows_for_p,
                        }
                        self._pre_toc_scanned_pages.add(bp_int)
                        for r_p in rows_for_p:
                            self._pre_toc_detected[bp_int] = r_p
                            if str(r_p.get("kind", "")).lower() == "chapter_title":
                                t_b = str(r_p.get("title", "")).strip()
                                if t_b:
                                    self._pre_chapter_title_detected[bp_int] = t_b
                    try:
                        backup_dir.mkdir(parents=True, exist_ok=True)
                        pre_toc_cache_path.write_text(
                            _json_pt.dumps({"done_pages": pre_toc_done_pages}, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    except Exception:
                        pass

            self._pre_toc_cache_path = pre_toc_cache_path
            self._pre_toc_done_pages = pre_toc_done_pages
            self._pre_toc_source_keys = source_keys
            self._pre_toc_save_batch = _save_pre_toc_batch

            if pre_toc_pages:
                pre_bs = max(1, int(getattr(self.opts, "gemini_illust_toc_batch_size", 5)))
                total_pre_b = max(1, (len(pre_toc_pages) + pre_bs - 1) // pre_bs)
                self.progress_stage.emit(f"2/5 사전 목차 검색 (0/{total_pre_b})")
                self.progress.emit(0, total_pre_b)
                self.log.emit(f"초기 OCR 전 사전 목차 검색 시작: {len(pre_toc_pages)}장 ({pre_bs}장씩 묶음)")
                def _on_pre_toc_progress(done_b: int, total_b: int):
                    self.progress_stage.emit(f"2/5 사전 목차 검색 ({done_b}/{total_b})")
                    self.progress.emit(done_b, total_b)
                    self._emit_token_usage(transcriber)
                try:
                    pre_detected = transcriber.detect_toc_from_illustrations(
                        pre_toc_pages,
                        cancelled_fn=lambda: self._cancelled,
                        log_cb=self._log_and_track,
                        progress_cb=_on_pre_toc_progress,
                        batch_size=pre_bs,
                        max_concurrent=eff_concurrent,
                        on_batch_done=_save_pre_toc_batch,
                    )
                    self._emit_token_usage(transcriber)
                    self._pre_toc_scanned_pages = set(seen_pre_pages)
                    self._pre_chapter_title_detected = {}
                    pre_printed_toc = []
                    seen_toc_str = set()
                    for item in pre_detected:
                        p_det = int(item.get("page_no", 0))
                        kind_det = str(item.get("kind", "")).strip().lower()
                        if p_det > 0:
                            self._pre_toc_detected[p_det] = item
                        if kind_det == "chapter_title":
                            ch_title_det = str(item.get("title", "")).strip()
                            if ch_title_det and p_det > 0:
                                self._pre_chapter_title_detected[p_det] = ch_title_det
                                ent_ch = entries_map.get(p_det)
                                if ent_ch is not None:
                                    ent_ch["pre_chapter_title"] = ch_title_det
                        if kind_det == "toc_list":
                            raw_entries = [str(e).strip() for e in (item.get("entries", []) or []) if str(e).strip()]
                            if raw_entries:
                                ent_det = entries_map.get(p_det)
                                if ent_det is not None and ent_det.get("type") == "illustration":
                                    ent_det["toc_entries"] = raw_entries
                                    toc_title_det = str(item.get("title", "")).strip() or "目次"
                                    ent_det["toc_title"] = toc_title_det
                                for re_item in raw_entries:
                                    if re_item not in seen_toc_str:
                                        seen_toc_str.add(re_item)
                                        pre_printed_toc.append(re_item)
                    if pre_printed_toc:
                        transcriber._pre_printed_toc = pre_printed_toc
                        preview_toc = " / ".join(pre_printed_toc[:10]) + (" ..." if len(pre_printed_toc) > 10 else "")
                        self.log.emit(f"사전 목차 검색 완료: {len(pre_printed_toc)}개 항목 ({preview_toc})")
                        save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                    else:
                        self.log.emit("사전 목차 검색 완료: 목차 목록 없음")
                    if getattr(self, "_pre_chapter_title_detected", None):
                        ch_preview = ", ".join(f"p{k}:{v}" for k, v in sorted(self._pre_chapter_title_detected.items())[:8])
                        self.log.emit(f"1차 이미지 소제목 후보 발견: {len(self._pre_chapter_title_detected)}개 ({ch_preview})")

                except InterruptedError:
                    save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                    self._emit_token_usage(transcriber)
                    self.log.emit(f"사전 목차 검색 중단됨 · 백업 저장 완료 ({backup_json})")
                    msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                    self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                    return
                except Exception as exc:
                    self.log.emit(f"[사전 목차 검색 실패] {exc}")
        failed_pages = {}
        ocr_ink_ratios: Dict[int, float] = {}
        ocr_used_temps: Dict[int, float] = {}
        ocr_total = len(text_targets)
        if text_targets:
            self.log.emit(f"{engine_label} OCR 시작: 본문 {ocr_total}페이지 | 묶음 {eff_batch_size}장 | 동시 요청 {eff_concurrent}")
            self.progress_stage.emit(f"2/5 {engine_label} OCR (0/{ocr_total})")
            self.progress.emit(0, ocr_total)
            lock = threading.Lock()
            ocr_done = 0

            def save_batch(batch_results):
                nonlocal ocr_done
                verified_results = {}
                for page_no, result in batch_results.items():
                    if any("<" in (s.text or "") for p in result.paragraphs for s in p.spans):
                        _, _, _, _, img_or_fn, _ = text_meta[page_no]
                        result = transcriber.verify_and_repair_page_markup(
                            page_no,
                            result,
                            img_or_fn,
                            cancelled_fn=lambda: self._cancelled,
                            log_cb=self._log_and_track,
                        )
                    verified_results[page_no] = result
                with lock:
                    for page_no, result in verified_results.items():
                        source_name, part_index, part, source_key, _, fp = text_meta[page_no]
                        if result.ink_ratio >= 0:
                            ocr_ink_ratios[page_no] = result.ink_ratio
                        ocr_used_temps[page_no] = result.used_temp
                        entries_map[page_no] = self._make_text_entry(
                            page_no,
                            source_name,
                            part_index,
                            part,
                            source_key,
                            result.paragraphs,
                            fingerprint=fp,
                        )
                        ocr_done += 1
                        char_count = sum(len(paragraph.plain_text) for paragraph in result.paragraphs)
                        log_msg = f"OCR {char_count}자"
                        self.log.emit(f"[{page_no}/{total}] {log_msg}")
                        self.page_status.emit(page_no, "성공", log_msg, self._paragraphs_to_editable_text(result.paragraphs))
                        self.progress_stage.emit(f"2/5 {engine_label} OCR ({ocr_done}/{ocr_total})")
                        self.progress.emit(min(ocr_total, ocr_done), ocr_total)
                    save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                    self._emit_token_usage(transcriber)

            try:
                _, failed_pages = transcriber.transcribe_pages_parallel(text_targets, batch_size=eff_batch_size, max_concurrent=eff_concurrent, on_batch_done=save_batch, log_cb=self._log_and_track, cancelled_fn=lambda: self._cancelled)
            except InterruptedError:
                with lock:
                    save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                self._emit_token_usage(transcriber)
                self.log.emit(f"OCR 중단됨 · 백업 저장 완료 ({backup_json})")
                msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                return
            if self._cancelled:
                with lock:
                    save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                self._emit_token_usage(transcriber)
                self.log.emit(f"OCR 중단됨 · 백업 저장 완료 ({backup_json})")
                msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                return
            retryable_tokens = ("503", "unavailable", "high demand", "overloaded", "429", "resource_exhausted", "rate limit", "timeout", "timed out", "500", "502", "504")
            transient_failed = [
                p_no for p_no, err in sorted(failed_pages.items())
                if any(tok in str(err or "").lower() for tok in retryable_tokens) and p_no in text_meta
            ]
            if transient_failed and not self._cancelled:
                p_preview = ", ".join(f"p{x}" for x in transient_failed[:10]) + (" ..." if len(transient_failed) > 10 else "")
                self.log.emit(f"일시적 오류(503 등) 페이지 자동 재시도 시작: {len(transient_failed)}장 ({p_preview})")
                time.sleep(5.0)
                t_retry_targets = [(p_no, text_meta[p_no][4]) for p_no in transient_failed]
                try:
                    t_res, t_fail = transcriber.transcribe_pages_parallel(
                        t_retry_targets,
                        batch_size=1,
                        max_concurrent=min(4, max(1, eff_concurrent)),
                        on_batch_done=save_batch,
                        log_cb=self._log_and_track,
                        cancelled_fn=lambda: self._cancelled,
                        max_attempts=max(3, int(self.opts.gemini_max_retries)),
                    )
                    for p_no in t_res:
                        failed_pages.pop(p_no, None)
                    for p_no, err in t_fail.items():
                        failed_pages[p_no] = err
                except InterruptedError:
                    with lock:
                        save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                    self._emit_token_usage(transcriber)
                    msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                    self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                    return
                except Exception as exc_tr:
                    self.log.emit(f"[일시적 오류 재시도 실패] {exc_tr}")
            for page_no, error in failed_pages.items():
                source_name, part_index, part, source_key, _, fp = text_meta[page_no]
                entries_map[page_no] = self._make_text_entry(
                    page_no,
                    source_name,
                    part_index,
                    part,
                    source_key,
                    [],
                    error,
                    fingerprint=fp,
                )
                ocr_done += 1
                self.log.emit(f"[OCR 실패] p{page_no}: 원본은 본문 분류로 유지 ({error})")
                self.page_status.emit(page_no, "실패", f"OCR 실패: {error}", "")
            self.progress_stage.emit(f"2/5 {engine_label} OCR ({ocr_total}/{ocr_total})")
            self.progress.emit(ocr_total, ocr_total)
            if bool(getattr(self.opts, "gemini_retry_line_mismatch", False)) and not self._cancelled:
                mismatch_targets = []
                mismatch_expected = {}
                for p_no, fn_l in text_targets:
                    ent_m = entries_map.get(p_no)
                    if not ent_m or ent_m.get("type") != "text" or p_no in failed_pages:
                        continue
                    raw_im = fn_l() if callable(fn_l) else fn_l
                    if raw_im is None:
                        continue
                    exp_cnt = len(detect_visual_line_spans(raw_im, vertical_text=is_vert))
                    act_cnt = len([pr for pr in ent_m.get("paragraphs", []) if pr.plain_text.strip()])
                    if exp_cnt > 0 and act_cnt != exp_cnt:
                        mismatch_targets.append((p_no, fn_l))
                        mismatch_expected[p_no] = (exp_cnt, act_cnt)
                if mismatch_targets and not self._cancelled:
                    mm_bs = max(1, int(getattr(self.opts, "gemini_line_mismatch_batch_size", 1)))
                    self.log.emit(f"줄 수 불일치 재OCR 시작: {len(mismatch_targets)}페이지 (묶음 {mm_bs}장)")
                    self.progress_stage.emit(f"2/5 줄 수 불일치 개별 재OCR (0/{len(mismatch_targets)})")
                    self.progress.emit(0, len(mismatch_targets))
                    mm_done = 0
                    mm_handled = set()
                    def _save_mm(mm_res):
                        nonlocal mm_done
                        with lock:
                            for p_no_m, res_m in mm_res.items():
                                mm_handled.add(p_no_m)
                                exp_c, old_c = mismatch_expected.get(p_no_m, (0, 0))
                                new_c = len([pr for pr in res_m.paragraphs if pr.plain_text.strip()])
                                mm_done += 1
                                new_diff = abs(new_c - exp_c)
                                old_diff = abs(old_c - exp_c)
                                if exp_c > 0 and (new_c == old_c or new_diff >= old_diff):
                                    self.log.emit(f"[줄 수 불일치 재OCR 미반영] p{p_no_m}: 타겟 {exp_c}줄 / 재OCR {new_c}줄 (기존 {old_c}줄 유지)")
                                    self.page_status.emit(p_no_m, "성공", f"줄 수 재OCR 미반영 · 기존 {old_c}줄 유지", "")
                                else:
                                    source_name, part_index, part, source_key, _, fp = text_meta[p_no_m]
                                    if res_m.ink_ratio >= 0:
                                        ocr_ink_ratios[p_no_m] = res_m.ink_ratio
                                    ocr_used_temps[p_no_m] = res_m.used_temp
                                    entries_map[p_no_m] = self._make_text_entry(
                                        p_no_m, source_name, part_index, part, source_key, res_m.paragraphs, fingerprint=fp
                                    )
                                    mm_msg = f"줄 수 재OCR ({new_c}줄)"
                                    self.log.emit(f"[줄 수 불일치 재OCR 반영] p{p_no_m}: 이미지 {exp_c}줄 / 기존 {old_c}줄 → {new_c}줄")
                                    self.page_status.emit(p_no_m, "성공", mm_msg, self._paragraphs_to_editable_text(res_m.paragraphs))
                                self.progress_stage.emit(f"2/5 줄 수 불일치 개별 재OCR ({mm_done}/{len(mismatch_targets)})")
                                self.progress.emit(min(len(mismatch_targets), mm_done), len(mismatch_targets))
                            save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                            self._emit_token_usage(transcriber)
                    try:
                        transcriber.transcribe_pages_parallel(
                            mismatch_targets, batch_size=mm_bs, max_concurrent=self.opts.gemini_max_concurrent,
                            on_batch_done=_save_mm, log_cb=self.log.emit, cancelled_fn=lambda: self._cancelled,
                            skip_on_empty=True,
                        )
                    except InterruptedError:
                        return
                    for p_no_m, _ in mismatch_targets:
                        if p_no_m not in mm_handled and not self._cancelled:
                            self.log.emit(f"[줄 수 불일치 재OCR 미반영] p{p_no_m}: 재OCR 실패로 기존 결과 유지")
                            self.page_status.emit(p_no_m, "성공", "줄 수 재OCR 실패 · 기존 OCR 유지", "")
            ocr_usage = transcriber.get_token_usage()
            self._emit_token_usage(transcriber)
            self.log.emit(f"OCR 토큰 사용량 · 입력 {ocr_usage['input_tokens']:,} / 출력 {ocr_usage['output_tokens']:,} (합계 {ocr_usage['total_tokens']:,})")
        else:
            self.progress_stage.emit("2/5 OCR 백업 재사용")
            self.progress.emit(1, 1)

        failed_pages.update(backup_failed_pages)
        if all_text_targets and not self._cancelled:
            self._review_ocr_anomalies(transcriber, all_text_targets, text_meta, entries_map, failed_pages, ocr_ink_ratios=ocr_ink_ratios, ocr_used_temps=ocr_used_temps)

        queued_ocr_retries = self._pop_queued_retry_pages() if (not self._cancelled and hasattr(self, "_pop_queued_retry_pages")) else []
        if queued_ocr_retries and not self._cancelled:
            target_lookup = {p_n: fn_l for p_n, fn_l in all_text_targets}
            retry_ocr_targets = [(p_n, target_lookup[p_n]) for p_n in queued_ocr_retries if p_n in target_lookup]
            if retry_ocr_targets:
                self.log.emit(f"[재시도 대기열 실행 (OCR)] 대상 페이지: {[p_n for p_n, _ in retry_ocr_targets]}")
                self.progress_stage.emit(f"2/5 재시도 OCR (0/{len(retry_ocr_targets)})")
                self.progress.emit(0, len(retry_ocr_targets))
                rq_done = 0
                def _save_rq_ocr(rq_res):
                    nonlocal rq_done
                    for p_no_r, res_r in rq_res.items():
                        source_name, part_index, part, source_key, _, fp = text_meta[p_no_r]
                        entries_map[p_no_r] = self._make_text_entry(
                            p_no_r, source_name, part_index, part, source_key, res_r.paragraphs, fingerprint=fp
                        )
                        failed_pages.pop(p_no_r, None)
                        rq_done += 1
                        char_cnt = sum(len(pr.plain_text) for pr in res_r.paragraphs)
                        msg_r = f"재시도 OCR 반영 ({char_cnt}자)"
                        self.log.emit(f"[재시도 OCR 반영] p{p_no_r}: {char_cnt}자")
                        self.page_status.emit(p_no_r, "성공", msg_r, self._paragraphs_to_editable_text(res_r.paragraphs))
                        self.progress_stage.emit(f"2/5 재시도 OCR ({rq_done}/{len(retry_ocr_targets)})")
                        self.progress.emit(min(len(retry_ocr_targets), rq_done), len(retry_ocr_targets))
                    save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
                    self._emit_token_usage(transcriber)
                try:
                    _, rq_failed = transcriber.transcribe_pages_parallel(
                        retry_ocr_targets,
                        batch_size=1,
                        max_concurrent=eff_concurrent,
                        on_batch_done=_save_rq_ocr,
                        log_cb=self._log_and_track,
                        cancelled_fn=lambda: self._cancelled,
                        skip_on_empty=False,
                    )
                    for p_no_f, err_f in rq_failed.items():
                        self.log.emit(f"[재시도 OCR 실패] p{p_no_f}: {err_f}")
                        self.page_status.emit(p_no_f, "실패", f"재시도 OCR 실패: {err_f}", "")
                except InterruptedError:
                    pass

        text_targets.clear()
        all_text_targets.clear()
        text_meta.clear()

        if self._cancelled:
            save_ocr_backup(backup_dir, [entries_map[index] for index in sorted(entries_map)])
            self._emit_token_usage(transcriber)
            msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
            self.finished_ok.emit(f"{msg_stop} ({backup_json})")
            return

        self.progress_stage.emit("4/5 EPUB·파일 생성 중")
        self.progress.emit(0, 2)
        entries = deduplicate_entries([entries_map[index] for index in sorted(entries_map)])
        title_merge_events = merge_consecutive_title_entries(entries) if not self.opts.gemini_final_review else []
        if title_merge_events:
            by_p_tm = {int(e.get("page_no", 0)): e for e in entries if e.get("type") == "text"}
            for p_a, p_b, desc_tm in title_merge_events:
                self.log.emit(f"[명령어: title 병합] p{p_a}" + (f"+p{p_b}" if p_b != p_a else "") + f": {desc_tm}")
                for p_upd in ({p_a, p_b}):
                    ent_upd = by_p_tm.get(p_upd)
                    if ent_upd is not None:
                        self.page_status.emit(p_upd, "성공", f"명령어: title 병합 ({desc_tm})", self._paragraphs_to_editable_text(ent_upd.get("paragraphs", [])))
        local_fixed = apply_local_pre_corrections(entries)
        if local_fixed:
            self.log.emit(f"로컬 선행 교정 완료: {local_fixed}건 (연속 기호·태그 병합 / 인접 페이지 중복 제거)")
        save_ocr_backup(backup_dir, entries)
        self.progress.emit(1, 2)
        self.log.emit(f"백업 저장 완료: {backup_json}")
        design = EpubDesignConfig.from_dict(self.opts.epub_design or {})
        design.writing_mode = self.opts.epub_writing_mode
        design.scene_break_style = self.opts.scene_break_style
        epub_target = self.opts.output_path if self.opts.output_path.suffix.lower() == ".epub" else DIR_EPUB / f"{book_name}.epub"
        epub_out, chapters = export_light_novel(DIR_OUT, book_name, entries, epub_target, self.opts.save_txt_folder, self.opts.make_epub, design)
        self.progress.emit(2, 2)
        self.log.emit(f"생성된 장 {len(chapters)}개: " + " / ".join(chapter.title for chapter in chapters))
        self.chapters_updated.emit([c.title for c in chapters if c.title])

        def original_loader(p_no: int):
            p = path_by_page.get(p_no)
            if p is None or not p.is_file():
                return None
            raw = load_image_rgb(p)
            meta = part_meta_by_page.get(p_no)
            if meta is not None:
                meta_p = meta[2]
                if not meta_p.is_illustration:
                    if meta_p.header_cut_applied:
                        return raw
                    temp_part = SplitPart(
                        raw,
                        meta_p.split_note,
                        meta_p.is_illustration,
                        meta_p.analysis_reason,
                        header_cut_applied=meta_p.header_cut_applied,
                        detected_header_cut_y=meta_p.detected_header_cut_y,
                        is_mini_illust=meta_p.is_mini_illust,
                    )
                    return prepare_text_ocr_image(temp_part, pipeline_params)
            return raw

        def header_loader(p_no: int):
            p = path_by_page.get(p_no)
            if p is None:
                return None
            hp = p.with_name(p.name.replace("part_", "header_", 1))
            if hp.is_file():
                return load_image_rgb(hp)
            return None

        if transcriber is not None:
            transcriber._header_loader = header_loader
        self._transcriber_ref = transcriber
        self._text_meta_ref = text_meta
        if transcriber is not None and epub_out is not None:
            self._run_final_gemini_check(
                transcriber,
                entries,
                chapters,
                epub_out,
                part_meta_by_page,
                original_loader,
                backup_dir,
            )
            if self._cancelled:
                save_ocr_backup(backup_dir, entries)
                self._emit_token_usage(transcriber)
                msg_stop = "일시정지됨 · 백업 저장 완료" if getattr(self, "_paused", False) else "중지됨 · 백업 저장 완료"
                self.finished_ok.emit(f"{msg_stop} ({backup_json})")
                return
            epub_out, chapters = export_light_novel(DIR_OUT, book_name, entries, epub_target, self.opts.save_txt_folder, self.opts.make_epub, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])

        try:
            st_file = backup_dir / "pipeline_state.json"
            if st_file.is_file():
                st_file.unlink()
        except Exception:
            pass

        total_usage = transcriber.get_token_usage()
        self._emit_token_usage(transcriber)
        usage_line = (
            f"총 토큰 사용량 · 입력 {total_usage['input_tokens']:,} / "
            f"출력 {total_usage['output_tokens']:,} "
            f"(합계 {total_usage['total_tokens']:,}, 요청 {total_usage['requests']:,}회)"
        )
        self.log.emit(usage_line)
        self.progress_stage.emit("완료")
        self.progress.emit(1, 1)
        message = (
            f"라노벨 변환 완료\nEPUB: {epub_out}\n{usage_line}"
            if epub_out
            else f"라노벨 TXT 변환 완료\n백업: {backup_json}\n{usage_line}"
        )
        self.finished_ok.emit(message)