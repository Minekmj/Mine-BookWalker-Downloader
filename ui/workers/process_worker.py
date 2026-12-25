from concurrent.futures import ThreadPoolExecutor, as_completed
import gc
from pathlib import Path
import shutil
import threading
import time
import traceback
from typing import Dict, List, Optional

from PySide6.QtCore import Signal
from ui.workers.safe_thread import SafeQThread

from core.export.exporters import export_manga_pdf, export_manga_zip
from core.vision.image_utils import (
    crop_normalized_rect,
    image_fingerprint,
    is_blank_image,
    list_images_in_folder,
    load_image_rgb,
    save_tmp_image,
)
from core.vision.novel_detector import SplitPart
from core.vision.page_pipeline import compute_base_parts, prepare_text_ocr_image, render_illustration_image, split_illustration_side_crop
from core.config.paths import SESSION_TMP
from ui.workers.entries import EntryMixin, lookup_page_override
from ui.workers.novel import NovelMixin
from ui.workers.options import ProcessOptions
from ui.workers.review import ReviewMixin


class ProcessWorker(EntryMixin, NovelMixin, ReviewMixin, SafeQThread):
    progress = Signal(int, int)
    progress_stage = Signal(str)
    token_usage = Signal(int, int, int, int)
    pages_initialized = Signal(list)
    page_status = Signal(int, str, str, str)
    page_commands = Signal(int, list)
    page_image_updated = Signal(int, str)
    chapters_updated = Signal(list)
    run_tmp_ready = Signal(str)
    log = Signal(str)
    review_needed = Signal(object)
    correction_preview_needed = Signal(object)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, opts: ProcessOptions):
        super().__init__()
        self.opts = opts
        self._cancelled = False
        self._paused = False
        self._review_event = threading.Event()
        self._review_decision = {}
        self._run_tmp_dir: Optional[Path] = None
        self._retry_lock = threading.Lock()
        self._retry_queue: List[int] = []
        self._active_transcriber = None

    def _log_and_track(self, msg: str):
        self.log.emit(msg)
        import re
        is_err = any(tok in msg for tok in ("오류", "실패", "에러", "503", "504", "429", "UNAVAILABLE", "DEADLINE_EXCEEDED"))
        if is_err:
            m_list = re.search(r"\[([0-9,\s]+)\]", msg)
            if m_list:
                for tok in m_list.group(1).split(","):
                    tok = tok.strip()
                    if tok.isdigit():
                        self.page_status.emit(int(tok), "에러", msg, "")
            for m_p in re.finditer(r"\bp(\d+)\b", msg):
                self.page_status.emit(int(m_p.group(1)), "에러", msg, "")

    def enqueue_page_retry(self, page_no: int):
        p_no = int(page_no)
        if p_no <= 0:
            return
        with self._retry_lock:
            if p_no not in self._retry_queue:
                self._retry_queue.append(p_no)

    def _pop_queued_retry_pages(self) -> List[int]:
        with self._retry_lock:
            items = list(self._retry_queue)
            self._retry_queue.clear()
            return items

    def _abort_active_pool(self):
        tr = getattr(self, "_active_transcriber", None)
        if tr is not None and hasattr(tr, "pool"):
            try:
                tr.pool.close_all()
            except Exception:
                pass

    def cancel(self):
        self._paused = False
        self._cancelled = True
        self._review_decision = {"action": "cancel"}
        self._review_event.set()
        self._abort_active_pool()

    def pause(self):
        self._paused = True
        self._cancelled = True
        self._review_decision = {"action": "cancel"}
        self._review_event.set()
        self._abort_active_pool()

    def set_review_decision(self, decision: Dict):
        self._review_decision = decision or {"action": "keep_edited"}
        self._review_event.set()

    def _ask_user_review(self, payload: Dict) -> Dict:
        self._review_event.clear()
        self.review_needed.emit(payload)
        self._review_event.wait()
        return self._review_decision

    def _ask_user_correction_preview(self, payload: Dict) -> Dict:
        self._review_event.clear()
        self.correction_preview_needed.emit(payload)
        self._review_event.wait()
        return self._review_decision

    def _pipeline_params(self) -> Dict:
        return {
            "split_enabled": self.opts.split_enabled,
            "split_skip_first": self.opts.split_skip_first,
            "split_only_wide": self.opts.split_only_wide,
            "split_large_images": self.opts.split_large_images,
            "read_direction": self.opts.read_direction,
            "illust_sensitivity": self.opts.illust_sensitivity,
            "remove_text_header": self.opts.remove_text_header,
            "crop_illustrations": self.opts.crop_illustrations,
            "header_top_pct": self.opts.header_top_pct,
            "footer_bottom_pct": self.opts.footer_bottom_pct,
            "header_cut_mode": self.opts.header_cut_mode,
            "small_illust_enabled": self.opts.small_illust_enabled,
            "trim_before_illust_detect": self.opts.trim_before_illust_detect,
            "trim_enabled": self.opts.trim_enabled,
            "trim_auto_guard": self.opts.trim_auto_guard,
            "trim_top": self.opts.trim_top,
            "trim_bottom": self.opts.trim_bottom,
            "trim_left": self.opts.trim_left,
            "trim_right": self.opts.trim_right,
            "white_threshold": self.opts.white_threshold,
            "trim_padding": self.opts.trim_padding,
            "trim_extra_px": self.opts.trim_extra_px,
        }

    def run(self):
        run_tmp = SESSION_TMP / f"run_{int(time.time() * 1000)}"
        run_tmp.mkdir(parents=True, exist_ok=True)
        self._run_tmp_dir = run_tmp
        self.run_tmp_ready.emit(str(run_tmp))
        try:
            files = list_images_in_folder(self.opts.input_dir)
            if not files:
                raise RuntimeError("선택한 폴더에 이미지 파일이 없습니다.")
            workers = max(1, min(64, int(self.opts.parallel_workers)))
            self.log.emit(f"총 {len(files)}개 이미지")
            self.progress_stage.emit(f"1/5 이미지 분할·분석 (0/{len(files)})")
            self.progress.emit(0, len(files))
            results_by_index = [[] for _ in files]
            completed = 0
            pipeline_params = self._pipeline_params()
            blank_th = max(245, min(252, int(self.opts.white_threshold)))

            preview_cache = dict(self.opts.preview_analysis_cache or {})
            reused_preview_count = 0

            def _hydrate_cached_parts(cached_list):
                if not cached_list:
                    return None
                hydrated = []
                for bp in cached_list:
                    im = bp.image
                    if im is None:
                        ip = getattr(bp, "image_path", None)
                        if ip is None:
                            return None
                        try:
                            from core.vision.cache_store import get_cached_image, is_sqlite_ref
                            im = get_cached_image(ip) if is_sqlite_ref(ip) else load_image_rgb(Path(ip))
                        except Exception:
                            return None
                        if im is None:
                            return None
                    hydrated.append(
                        SplitPart(
                            im,
                            bp.split_note,
                            bp.is_illustration,
                            bp.analysis_reason,
                            header_cut_applied=bp.header_cut_applied,
                            detected_header_cut_y=bp.detected_header_cut_y,
                            is_mini_illust=bp.is_mini_illust,
                            fingerprint=bp.fingerprint,
                            is_blank=bp.is_blank,
                            side_crop_origin_key=getattr(bp, "side_crop_origin_key", ""),
                            side_crop_applied=getattr(bp, "side_crop_applied", False),
                            split_left=getattr(bp, "split_left", False),
                            split_right=getattr(bp, "split_right", False),
                        )
                    )
                return hydrated

            def split_one(index: int, path: Path):
                nonlocal reused_preview_count
                source = None
                cached_raw = preview_cache.get(index)
                parts = _hydrate_cached_parts(cached_raw) if cached_raw is not None else None
                if parts is not None:
                    reused_preview_count += 1
                elif self.opts.mode == "manga" and index == 0 and self.opts.cover_crop_enabled and self.opts.cover_crop_rect:
                    source = load_image_rgb(path)
                    cropped = crop_normalized_rect(source, self.opts.cover_crop_rect)
                    parts = [SplitPart(cropped, "첫 장 표지 영역 자르기", True, "사용자 지정 표지 영역")]
                else:
                    source = load_image_rgb(path)
                    file_params = dict(pipeline_params)
                    file_params["auto_separate_disabled"] = bool((self.opts.no_auto_separate or {}).get(path.name, False))
                    parts = compute_base_parts(source, index == 0, self.opts.mode != "manga", file_params)
                overrides = self.opts.classification_overrides or {}
                resolved_items = []
                for part_index, part in enumerate(parts):
                    fp = image_fingerprint(part.image)
                    blank = bool(part.is_blank) if part.is_blank is not None else is_blank_image(part.image, white_threshold=blank_th)
                    is_illustration = part.is_illustration
                    analysis_reason = part.analysis_reason
                    ov_val, ov_ok = lookup_page_override(overrides, path.name, part_index, fp)
                    if ov_ok:
                        is_illustration = bool(ov_val)
                        analysis_reason = "사용자 지정 삽화" if is_illustration else "사용자 지정 본문"
                    resolved_items.append((part_index, part, fp, blank, is_illustration, analysis_reason))

                no_merge = self.opts.illust_no_merge or {}
                if self.opts.mode == "novel" and not self.opts.split_large_images and len(resolved_items) > 1:
                    non_blank = [item for item in resolved_items if not item[3]]
                    all_illust_merge = not no_merge.get(path.name, False) and len(non_blank) >= 2 and all(item[4] for item in non_blank)
                    manual_body_merge = len(non_blank) >= 2 and bool((self.opts.force_spread_merge or {}).get(path.name, False))
                    if all_illust_merge and not manual_body_merge:
                        if source is None:
                            source = load_image_rgb(path)
                        from core.vision.novel_detector import _has_clear_page_gutter
                        if _has_clear_page_gutter(source, white_threshold=int(pipeline_params.get("white_threshold", 240))):
                            all_illust_merge = False
                    if all_illust_merge or manual_body_merge:
                        if source is None:
                            source = load_image_rgb(path)
                        fp = image_fingerprint(source)
                        blank = is_blank_image(source, white_threshold=blank_th)
                        is_illustration = bool(all_illust_merge)
                        merged_note = "양면 삽화 병합" if all_illust_merge else "양면 본문 병합"
                        analysis_reason = "분리된 양면 삽화 자동 병합" if all_illust_merge else "사용자 양면 본문 병합"
                        ov_val2, ov_ok2 = lookup_page_override(overrides, path.name, 0, fp)
                        if ov_ok2:
                            is_illustration = bool(ov_val2)
                            analysis_reason = "사용자 지정 삽화" if is_illustration else "사용자 지정 본문"
                        merged_part = SplitPart(
                            source,
                            merged_note,
                            is_illustration,
                            analysis_reason,
                            header_cut_applied=False,
                            split_left=False,
                            split_right=False,
                        )
                        resolved_items = [(0, merged_part, fp, blank, is_illustration, analysis_reason)]

                side_crops = self.opts.illust_side_crops or {}
                top_pct_hdr = max(6.0, float(pipeline_params.get("header_top_pct", 6.0)) + 2.0)

                def _crop_top_header(im):
                    if im is None or im.height < 20:
                        return None
                    h_px = max(1, min(im.height, int(round(im.height * top_pct_hdr / 100.0))))
                    return im.crop((0, 0, im.width, h_px))

                expanded_items = []
                for part_index, part, fp, blank, is_illustration, analysis_reason in resolved_items:
                    orig_hdr = _crop_top_header(part.image) if self.opts.mode == "novel" else None
                    key = f"{path.name}::{part_index}::{fp}"
                    sc, sc_ok = lookup_page_override(side_crops, path.name, part_index, fp)
                    if not sc_ok:
                        sc = None
                    if self.opts.mode == "novel" and is_illustration and not blank and sc and len(sc) == 2 and (float(sc[0]) > 0.0 or float(sc[1]) > 0.0):
                        src_part = SplitPart(
                            part.image,
                            part.split_note,
                            True,
                            analysis_reason,
                            header_cut_applied=part.header_cut_applied,
                            detected_header_cut_y=part.detected_header_cut_y,
                            is_mini_illust=part.is_mini_illust,
                            split_left=part.split_left,
                            split_right=part.split_right,
                        )
                        split_parts = split_illustration_side_crop(
                            src_part,
                            side_crop=(float(sc[0]), float(sc[1])),
                            origin_key=key,
                            read_direction=pipeline_params.get("read_direction", "RTL"),
                        )
                        for sp in split_parts:
                            sp_fp = image_fingerprint(sp.image)
                            sp_blank = is_blank_image(sp.image, white_threshold=blank_th)
                            expanded_items.append((sp, sp_fp, sp_blank, sp.is_illustration, sp.analysis_reason, orig_hdr))
                    else:
                        expanded_items.append((part, fp, blank, is_illustration, analysis_reason, orig_hdr))

                part_entries = []
                for part_index, (part, fp, blank, is_illustration, analysis_reason, orig_hdr) in enumerate(expanded_items):
                    if getattr(part, "side_crop_origin_key", ""):
                        ov_val_sc, ov_ok_sc = lookup_page_override(overrides, path.name, part_index, fp)
                        if ov_ok_sc:
                            is_illustration = bool(ov_val_sc)
                            analysis_reason = "사용자 지정 삽화" if is_illustration else "사용자 지정 본문"
                    part_path = None
                    img_to_save = part.image
                    hcut_done = bool(part.header_cut_applied)
                    if self.opts.mode == "novel" and orig_hdr is not None:
                        save_tmp_image(orig_hdr, run_tmp / f"header_{index:05d}_{part_index:02d}.png")
                    if self.opts.mode == "novel" and not is_illustration:
                        img_to_save = prepare_text_ocr_image(part, pipeline_params)
                        hcut_done = True
                    part_path = save_tmp_image(img_to_save, run_tmp / f"part_{index:05d}_{part_index:02d}.png")
                    meta = SplitPart(
                        None,
                        part.split_note,
                        is_illustration,
                        analysis_reason,
                        header_cut_applied=hcut_done,
                        detected_header_cut_y=part.detected_header_cut_y,
                        is_mini_illust=part.is_mini_illust,
                        image_path=part_path,
                        fingerprint=fp,
                        is_blank=blank,
                        side_crop_origin_key=part.side_crop_origin_key,
                        side_crop_applied=part.side_crop_applied,
                        split_left=part.split_left,
                        split_right=part.split_right,
                    )
                    part_entries.append((part_index, meta, part_path, fp, blank))
                return index, part_entries

            executor = ThreadPoolExecutor(max_workers=workers)
            try:
                futures = [executor.submit(split_one, index, path) for index, path in enumerate(files)]
                for future in as_completed(futures):
                    if self._cancelled:
                        executor.shutdown(wait=False, cancel_futures=True)
                        msg_stop = "일시정지됨 · 다시 시작하면 이어서 진행합니다." if getattr(self, "_paused", False) else "사용자에 의해 중지되었습니다."
                        self.finished_ok.emit(msg_stop)
                        return
                    index, part_entries = future.result()
                    results_by_index[index] = part_entries
                    completed += 1
                    self.progress_stage.emit(f"1/5 이미지 분할·분석 ({completed}/{len(files)})")
                    self.progress.emit(completed, len(files))
            finally:
                executor.shutdown(wait=not self._cancelled, cancel_futures=self._cancelled)

            if reused_preview_count > 0:
                self.log.emit(f"미리보기 분석 캐시 재사용: {reused_preview_count}/{len(files)}페이지")

            if results_by_index and all(b for _, _, _, _, b in results_by_index[0]):
                first_non_blank_idx = next(
                    (i for i in range(1, len(results_by_index)) if any(not b for _, _, _, _, b in results_by_index[i])),
                    None,
                )
                if first_non_blank_idx is not None and (
                    (self.opts.mode == "manga" and self.opts.cover_crop_enabled and self.opts.cover_crop_rect)
                    or (self.opts.split_enabled and self.opts.split_skip_first)
                ):
                    src_fb = load_image_rgb(files[first_non_blank_idx])
                    if self.opts.mode == "manga" and self.opts.cover_crop_enabled and self.opts.cover_crop_rect:
                        cropped_fb = crop_normalized_rect(src_fb, self.opts.cover_crop_rect)
                        fb_parts = [SplitPart(cropped_fb, "첫 장 표지 영역 자르기", True, "사용자 지정 표지 영역")]
                        fb_path = save_tmp_image(cropped_fb, run_tmp / f"part_{first_non_blank_idx:05d}_00.png")
                        fb_fp = image_fingerprint(cropped_fb)
                        fb_blank = is_blank_image(cropped_fb, white_threshold=blank_th)
                        fb_meta = SplitPart(None, fb_parts[0].split_note, True, fb_parts[0].analysis_reason, image_path=fb_path, fingerprint=fb_fp, is_blank=fb_blank)
                        results_by_index[first_non_blank_idx] = [(0, fb_meta, fb_path, fb_fp, fb_blank)]
                    elif self.opts.split_enabled and self.opts.split_skip_first:
                        fb_params = dict(pipeline_params)
                        fb_params["auto_separate_disabled"] = bool((self.opts.no_auto_separate or {}).get(files[first_non_blank_idx].name, False))
                        fb_parts = compute_base_parts(src_fb, True, self.opts.mode != "manga", fb_params)
                        if len(fb_parts) == 1:
                            p0 = fb_parts[0]
                            fp0 = image_fingerprint(p0.image)
                            b0 = is_blank_image(p0.image, white_threshold=blank_th)
                            ov0 = (self.opts.classification_overrides or {}).get(f"{files[first_non_blank_idx].name}::0::{fp0}")
                            is_ill0 = bool(ov0) if ov0 is not None else p0.is_illustration
                            img0 = prepare_text_ocr_image(p0, pipeline_params) if (self.opts.mode == "novel" and not b0 and not is_ill0) else p0.image
                            path0 = save_tmp_image(img0, run_tmp / f"part_{first_non_blank_idx:05d}_00.png") if not b0 else None
                            meta0 = SplitPart(None, p0.split_note, is_ill0, p0.analysis_reason, header_cut_applied=(self.opts.mode == "novel" and not b0 and not is_ill0), image_path=path0, fingerprint=fp0, is_blank=b0, split_left=p0.split_left, split_right=p0.split_right)
                            results_by_index[first_non_blank_idx] = [(0, meta0, path0, fp0, b0)]

            raw_expanded_parts = [
                (path.name, part_index, meta, part_path, fp, blank)
                for path, part_entries in zip(files, results_by_index)
                for part_index, meta, part_path, fp, blank in part_entries
            ]
            expanded_parts = [item for item in raw_expanded_parts if not item[5]]
            blank_excluded = len(raw_expanded_parts) - len(expanded_parts)
            if blank_excluded:
                self.log.emit(f"빈 페이지 {blank_excluded}장 제외")
            results_by_index.clear()
            gc.collect()
            if self.opts.mode == "novel":
                seen = set()
                unique = []
                duplicates = 0
                for item in expanded_parts:
                    _, _, meta, _, fp, _ = item
                    if meta.is_illustration:
                        unique.append(item)
                        continue
                    if fp in seen:
                        duplicates += 1
                        continue
                    seen.add(fp)
                    unique.append(item)
                expanded_parts = unique
                if duplicates:
                    self.log.emit(f"픽셀이 완전히 동일한 중복 본문 페이지 {duplicates}장 제외")
            if reused_preview_count:
                self.log.emit(f"미리보기 검출 결과 재사용: {reused_preview_count}/{len(files)}장")
            self.log.emit(f"분할 판정 후 총 {len(expanded_parts)}장")
            if self.opts.mode == "manga":
                self._run_manga(expanded_parts, workers)
            else:
                self._run_novel(expanded_parts, workers)
        except InterruptedError:
            self.finished_ok.emit("사용자에 의해 중지되었습니다.")
        except Exception as exc:
            detail = traceback.format_exc()
            self.log.emit(detail)
            err_msg = str(exc).strip() or type(exc).__name__
            self.failed.emit(err_msg)
        finally:
            self._active_transcriber = None
            self._run_tmp_dir = None
            if self.opts.mode != "novel":
                shutil.rmtree(run_tmp, ignore_errors=True)
            gc.collect()

    def _prepare_illustration(
        self,
        raw_image,
        header_cut_applied: bool = False,
        trim_override: Optional[bool] = None,
        is_mini_illust: bool = False,
        side_crop=None,
        side_crop_applied: bool = False,
        split_left: bool = False,
        split_right: bool = False,
    ):
        if self.opts.mode == "manga":
            return raw_image.convert("RGB")
        part = SplitPart(
            raw_image,
            "",
            True,
            "",
            header_cut_applied=header_cut_applied,
            is_mini_illust=is_mini_illust,
            side_crop_applied=side_crop_applied,
            split_left=split_left,
            split_right=split_right,
        )
        return render_illustration_image(part, self._pipeline_params(), trim_override=trim_override, side_crop=(None if side_crop_applied else side_crop))

    def _run_manga(self, expanded_parts: List[tuple], workers: int):
        page_paths = [
            part_path
            for (_, _, _, part_path, _, blank) in expanded_parts
            if not blank and part_path is not None
        ]
        if not page_paths:
            raise RuntimeError("저장할 만화 페이지가 없습니다.")
        total = len(page_paths)
        self.log.emit(f"만화 모드: 파일 내보내기 중 ({total}장)")
        self.progress_stage.emit(f"만화 파일 내보내기 (0/{total})")
        self.progress.emit(0, total)
        self.opts.output_path.parent.mkdir(parents=True, exist_ok=True)

        def on_export_progress(done: int, count: int):
            if self._cancelled:
                raise InterruptedError("취소됨")
            self.progress_stage.emit(f"만화 파일 내보내기 ({done}/{count})")
            self.progress.emit(done, count)

        if self.opts.output_path.suffix.lower() == ".pdf":
            export_manga_pdf(page_paths, self.opts.output_path, progress_cb=on_export_progress)
            output_format = "PDF"
        else:
            export_manga_zip(page_paths, self.opts.output_path, progress_cb=on_export_progress)
            output_format = "ZIP"
        self.progress_stage.emit("완료")
        self.progress.emit(1, 1)
        self.finished_ok.emit(f"만화 {output_format} 생성 완료 ({total}장): {self.opts.output_path}")