from pathlib import Path

from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from core.export.epub.styles import EpubDesignConfig
from core.export.exporters import export_light_novel, load_ocr_backup, save_ocr_backup
from core.gemini import parse_api_keys
from core.config.paths import DIR_BACK_OCR, DIR_EPUB, DIR_OUT
from ui.workers.entries import EntryMixin
from ui.dialogs.correction_preview_dialog import CorrectionPreviewDialog
from ui.dialogs.fail_dialog import FailureReviewDialog
from ui.dialogs.live_progress_dialog import LiveProgressDialog
from ui.workers import EpubOnlyOptions, EpubOnlyWorker, ProcessOptions, ProcessWorker


class RunMixin():
    def _set_button_running(self, running: bool):
        if running:
            self.btn_action.setText("중지")
            self.btn_action.setObjectName("dangerBtn")
            if hasattr(self, "btn_pause"):
                self.btn_pause.setText("일시정지")
                self.btn_pause.setEnabled(True)
                self.btn_pause.setVisible(self._is_novel())
        else:
            self.btn_action.setText("변환 시작")
            self.btn_action.setObjectName("primaryBtn")
            if hasattr(self, "btn_pause"):
                if getattr(self, "_paused_state", False):
                    self.btn_pause.setText("다시 시작")
                    self.btn_pause.setEnabled(True)
                    self.btn_pause.setVisible(True)
                else:
                    self.btn_pause.setVisible(False)
        self.btn_action.style().unpolish(self.btn_action)
        self.btn_action.style().polish(self.btn_action)

    def _toggle_pause_action(self):
        if self.worker and self.worker.isRunning():
            self._paused_state = True
            self.btn_pause.setEnabled(False)
            self.btn_action.setEnabled(False)
            self.progress_bar.setFormat("일시정지 요청 중...")
            self.worker.pause()
        elif getattr(self, "_paused_state", False):
            self._paused_state = False
            self._start_process(force_resume=True)

    def _set_backup_status(self, text, tooltip="", state="neutral"):
        self.lbl_backup_status.setText(text)
        self.lbl_backup_status.setToolTip(tooltip or text)
        self.lbl_backup_status.setProperty("available", state == "ok")
        self.lbl_backup_status.setProperty("warning", state == "warning")
        self.lbl_backup_status.style().unpolish(self.lbl_backup_status)
        self.lbl_backup_status.style().polish(self.lbl_backup_status)

    def _update_backup_status(self, *_):
        if not self._is_novel():
            self._set_backup_status("백업: 라노벨 모드에서 사용", "백업 이어하기는 라노벨 EPUB 변환에서 사용합니다.")
            if hasattr(self, "btn_epub_only"):
                self.btn_epub_only.setVisible(False)
            return
        input_text = self.input_edit.text().strip()
        input_dir = Path(input_text) if input_text else None
        title = self.book_title_edit.text().strip() or (input_dir.name if input_dir else "")
        if not title:
            self._set_backup_status("백업 없음", "책 제목 또는 원본 폴더를 지정하세요.")
            if hasattr(self, "btn_epub_only"):
                self.btn_epub_only.setVisible(False)
            return
        backup_json = DIR_BACK_OCR / title / "ocr_backup.json"
        has_backup = backup_json.is_file()
        if has_backup:
            self._set_backup_status("백업 있음", str(backup_json), "ok")
        else:
            self._set_backup_status("백업 없음", f"백업 파일이 없습니다.\n{backup_json}")
        if hasattr(self, "btn_epub_only"):
            self.btn_epub_only.setVisible(has_backup)

    def _toggle_run_action(self):
        if self.worker and self.worker.isRunning():
            self._stop_process()
        else:
            self._start_process()

    def _start_epub_only(self):
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.warning(self, "작업 중", "현재 작업이 끝난 뒤 실행하세요.")
            return
        title = self.book_title_edit.text().strip() or Path(self.input_edit.text().strip()).name
        if not title:
            QMessageBox.warning(self, "안내", "책 제목 또는 원본 폴더를 지정하세요.")
            return
        backup_json = DIR_BACK_OCR / title / "ocr_backup.json"
        if not backup_json.is_file():
            QMessageBox.warning(self, "백업 없음", f"OCR 백업 파일을 찾을 수 없습니다.\n{backup_json}")
            return
        self.settingsChanged.emit()
        opts = EpubOnlyOptions(
            source_path=backup_json,
            epub_path=DIR_EPUB / f"{title}.epub",
            book_title=title,
            writing_mode=str(self.adv.get("epub_writing_mode", "horizontal")),
            scene_break_style=str(self.adv.get("scene_break_style", "stars")),
            epub_design=dict(self.adv),
        )
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("EPUB 재생성 준비 중 · %p%")
        self.btn_action.setEnabled(False)
        self.btn_epub_only.setEnabled(False)
        self.worker = EpubOnlyWorker(opts)
        self.worker.progress.connect(self._on_progress)
        self.worker.progress_stage.connect(self._on_progress_stage)
        self.worker.finished_ok.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _start_process(self, force_resume: bool = False):
        in_text = self.input_edit.text().strip()
        if not in_text or not Path(in_text).is_dir():
            QMessageBox.warning(self, "경고", "원본 이미지 폴더를 선택하세요.")
            return

        is_novel = self._is_novel()
        title = self.book_title_edit.text().strip() or Path(in_text).name

        if is_novel:
            out_target = DIR_EPUB / f"{title}.epub"
        else:
            fmt = "pdf" if self._manga_format() == "pdf" else "zip"
            out_target = DIR_OUT / f"{title}.{fmt}"

        if is_novel:
            keys = parse_api_keys(str(self.adv.get("gemini_api_keys", "")))
            if not keys:
                QMessageBox.warning(self, "안내", "'이미지 to EPUB 설정' → [Gemini 키] 탭에서 API 키를 입력하세요.")
                return

        self.settingsChanged.emit()
        if not force_resume:
            self._paused_state = False
        cached_preview = None
        if getattr(self, "_analysis_cache_key", None) == self._params_key() and getattr(self, "_analysis_cache", None):
            cached_preview = dict(self._analysis_cache)
        opts = ProcessOptions(
            input_dir=Path(in_text), output_path=out_target, mode="novel" if is_novel else "manga", text_extractor="gemini",
            parallel_workers=int(self.adv.get("parallel_workers", 4)), split_enabled=self.chk_split.isChecked(),
            split_skip_first=self.chk_split_skip_first.isChecked(), split_only_wide=bool(self.adv.get("split_only_wide", True)),
            split_large_images=self._effective_split_large_images(), read_direction="RTL", trim_enabled=is_novel and self.chk_trim.isChecked(), trim_auto_guard=is_novel and self.chk_trim_auto_guard.isChecked(),
            trim_top=bool(self.adv.get("trim_top", True)), trim_bottom=bool(self.adv.get("trim_bottom", True)),
            trim_left=bool(self.adv.get("trim_left", True)), trim_right=bool(self.adv.get("trim_right", True)),
            white_threshold=int(self.adv.get("white_threshold", 240)), trim_padding=int(self.adv.get("trim_padding", 1)), trim_extra_px=int(self.adv.get("trim_extra_px", 0)),
            small_illust_enabled=is_novel and self.chk_small_illust.isChecked(), trim_before_illust_detect=is_novel and self.chk_trim_before_illust.isChecked(),
            remove_text_header=is_novel and self.chk_remove_header.isChecked(), crop_illustrations=is_novel and self.chk_crop_illust.isChecked(),
            header_top_pct=self.spin_header_top.value(), header_cut_mode=str(self.combo_header_cut.currentData()), footer_bottom_pct=0.0,
            gemini_api_keys=str(self.adv.get("gemini_api_keys", "")), gemini_model=str(self.adv.get("gemini_model", "gemini-3.1-flash-lite")),
            gemini_rpm=int(self.adv.get("gemini_rpm", 10)), gemini_batch_size=max(1, min(30, int(self.adv.get("gemini_batch_size", 4)))),
            gemini_max_concurrent=int(self.adv.get("gemini_max_concurrent", 4)), gemini_thinking_level=str(self.adv.get("gemini_thinking_level", "HIGH")), gemini_temperature=float(self.adv.get("gemini_temperature", 0.1)),
            gemini_temp_step=float(self.adv.get("gemini_temp_step", 0.4)), gemini_max_retries=int(self.adv.get("gemini_max_retries", 3)),
            gemini_timeout_sec=max(10, int(self.adv.get("gemini_timeout_sec", 300))),
            gemini_z_threshold=float(self.adv.get("gemini_z_threshold", 2.5)), gemini_z_retry=bool(self.adv.get("gemini_z_retry", False)), gemini_retry_line_mismatch=bool(self.adv.get("gemini_retry_line_mismatch", False)), gemini_line_mismatch_batch_size=max(1, min(20, int(self.adv.get("gemini_line_mismatch_batch_size", 1)))),
            gemini_on_fail_action=str(self.adv.get("gemini_on_fail_action", "ask")), gemini_final_review=bool(self.adv.get("gemini_final_review", True)),
            gemini_review_ocr=bool(self.adv.get("gemini_review_ocr", True)), gemini_review_paragraphs=bool(self.adv.get("gemini_review_paragraphs", True)),
            gemini_review_headings=bool(self.adv.get("gemini_review_headings", True)), gemini_review_toc=bool(self.adv.get("gemini_review_toc", True)),
            gemini_review_illust_toc=bool(self.adv.get("gemini_review_illust_toc", True)), gemini_review_duplicates=bool(self.adv.get("gemini_review_duplicates", True)),
            gemini_review_illustrations=bool(self.adv.get("gemini_review_illustrations", True)),
            gemini_review_page_check=bool(self.adv.get("gemini_review_page_check", True)),
            gemini_page_check_batch_size=max(1, min(30, int(self.adv.get("gemini_page_check_batch_size", 15)))), gemini_review_passes=max(1, min(3, int(self.adv.get("gemini_review_passes", 2)))),
            gemini_review_batch_size=max(1, min(30, int(self.adv.get("gemini_review_batch_size", 15)))),
            gemini_illust_toc_batch_size=max(1, min(20, int(self.adv.get("gemini_illust_toc_batch_size", 5)))),
            gemini_missing_toc_batch_size=max(1, min(20, int(self.adv.get("gemini_missing_toc_batch_size", 8)))),
            extra_prompts={k: str(self.adv.get(k, "") or "").strip() for k in ("prompt_extra_ocr", "prompt_extra_content_review", "prompt_extra_verify_commands", "prompt_extra_plus_verify", "prompt_extra_page_check", "prompt_extra_toc_reconcile", "prompt_extra_illust_toc", "prompt_extra_missing_toc", "prompt_extra_structure_audit")},
            ocr_image_quality=str(self.adv.get("ocr_image_quality", "lossless")),
            ocr_enable_ruby=bool(self.adv.get("ocr_enable_ruby", True)),
            ocr_enable_strong=bool(self.adv.get("ocr_enable_strong", True)),
            illust_sensitivity=str(self.adv.get("illust_sensitivity", "normal")), scene_break_style=str(self.adv.get("scene_break_style", "stars")),
            resume_from_backup=True if force_resume else bool(self.adv.get("resume_from_backup", True)), book_title=title, make_epub=bool(self.adv.get("make_epub", True)),
            epub_writing_mode=str(self.adv.get("epub_writing_mode", "horizontal")), epub_design=dict(self.adv), save_txt_folder=bool(self.adv.get("save_txt_folder", True)),
            cover_crop_enabled=bool(self.chk_cover_crop.isChecked() and not is_novel and self._cover_crop_rect), cover_crop_rect=self._cover_crop_rect,
            classification_overrides=dict(self._classification_overrides), illust_trim_overrides=dict(self._illust_trim_overrides),
            illust_side_crops=dict(self._illust_side_crops), illust_no_merge=dict(self._illust_no_merge), no_auto_separate=dict(self._no_auto_separate), force_spread_merge=dict(getattr(self, "_force_spread_merge", {})),
            preview_analysis_cache=cached_preview,
        )

        self.progress_bar.setVisible(True)
        self.progress_bar.setFormat("준비 중 · %p%")
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self._set_button_running(True)
        self._live_dlg = None
        if is_novel:
            self._live_dlg = LiveProgressDialog(f"진행 현황 · {title}", parent=self)
            self._live_dlg.show()
        self.worker = ProcessWorker(opts)
        self.worker.progress.connect(self._on_progress)
        self.worker.progress_stage.connect(self._on_progress_stage)
        self.worker.token_usage.connect(self._on_token_usage)
        self._last_novel_export_ctx = {
            "book_title": title,
            "backup_dir": DIR_BACK_OCR / title,
            "epub_path": out_target if out_target.suffix.lower() == ".epub" else DIR_EPUB / f"{title}.epub",
            "save_txt_folder": bool(self.adv.get("save_txt_folder", True)),
            "make_epub": bool(self.adv.get("make_epub", True)),
            "writing_mode": str(self.adv.get("epub_writing_mode", "horizontal")),
            "scene_break_style": str(self.adv.get("scene_break_style", "stars")),
            "epub_design": dict(self.adv),
        } if is_novel else None
        if self._live_dlg is not None:
            self._live_dlg.retryPageRequested.connect(self.worker.enqueue_page_retry)
            self._live_dlg.manualEditRequested.connect(self._on_manual_page_edit)
            self.worker.pages_initialized.connect(self._live_dlg.init_pages)
            self.worker.page_status.connect(self._live_dlg.update_page_status)
            self.worker.page_commands.connect(self._live_dlg.add_page_commands)
            self.worker.page_image_updated.connect(self._live_dlg.update_page_image)
            self.worker.chapters_updated.connect(self._live_dlg.update_chapters)
            self.worker.progress.connect(self._live_dlg.set_progress)
            self.worker.progress_stage.connect(self._live_dlg.set_stage)
            self.worker.token_usage.connect(self._live_dlg.update_tokens)
            self.worker.log.connect(self._live_dlg.append_log)
            self.worker.run_tmp_ready.connect(self._live_dlg.set_run_tmp_dir)
        self.worker.review_needed.connect(self._on_review_needed)
        self.worker.correction_preview_needed.connect(self._on_correction_preview_needed)
        self.worker.finished_ok.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_manual_page_edit(self, page_no: int, edited_text: str):
        ctx = getattr(self, "_last_novel_export_ctx", None)
        if not ctx:
            return
        backup_dir = ctx["backup_dir"]
        backup_json = backup_dir / "ocr_backup.json"
        if not backup_json.is_file():
            QMessageBox.warning(self, "백업 없음", f"OCR 백업 파일을 찾을 수 없습니다.\n{backup_json}")
            return
        try:
            entries = load_ocr_backup(backup_json)
            target = next((e for e in entries if int(e.get("page_no", 0)) == int(page_no) and e.get("type") == "text"), None)
            if target is None:
                return
            new_paras = EntryMixin._editable_text_to_paragraphs(edited_text)
            target["paragraphs"] = new_paras
            target["ocr_error"] = ""
            save_ocr_backup(backup_dir, entries)
            design = EpubDesignConfig.from_dict(ctx["epub_design"] or {})
            design.writing_mode = ctx["writing_mode"]
            design.scene_break_style = ctx["scene_break_style"]
            _, chapters = export_light_novel(
                DIR_OUT,
                ctx["book_title"],
                entries,
                ctx["epub_path"],
                ctx["save_txt_folder"],
                ctx["make_epub"],
                design,
            )
            dlg = getattr(self, "_live_dlg", None)
            if dlg is not None:
                dlg.update_page_status(page_no, "성공", "사용자 직접 수정 반영", EntryMixin._paragraphs_to_editable_text(new_paras))
                dlg.update_chapters([c.title for c in chapters if c.title])
                dlg.append_log(f"[직접 수정 반영] p{page_no}: 백업 및 EPUB 즉시 반영 완료")
        except Exception as exc:
            QMessageBox.critical(self, "수정 반영 오류", str(exc))

    def _on_review_needed(self, payload: dict):
        dlg = FailureReviewDialog(payload, self.adv, parent=self)
        dlg.exec()
        if self.worker:
            self.worker.set_review_decision(dlg.get_decision())

    def _on_correction_preview_needed(self, payload: dict):
        dlg = CorrectionPreviewDialog(payload, parent=self)
        dlg.exec()
        if self.worker:
            self.worker.set_review_decision(dlg.get_decision())

    def _stop_process(self):
        if self.worker:
            self._paused_state = False
            self.btn_action.setEnabled(False)
            if hasattr(self, "btn_pause"):
                self.btn_pause.setEnabled(False)
            self.progress_bar.setFormat("중지 요청 중...")
            self.worker.cancel()

    def _on_progress_stage(self, stage: str):
        self.progress_bar.setFormat(f"{stage} · %p%")

    def _on_token_usage(self, input_tokens: int, output_tokens: int, total_tokens: int, requests: int = 0):
        pass

    def _on_progress(self, current: int, total: int):
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(max(0, current), total))

    def shutdown_live_progress(self):
        w = getattr(self, "worker", None)
        if w is not None:
            try:
                w.cancel()
            except Exception:
                pass
            try:
                if isValid(w) and w.isRunning():
                    w.safe_stop(2000)
            except Exception:
                pass
            self._cleanup_worker()
        dlg = getattr(self, "_live_dlg", None)
        if dlg is not None:
            try:
                dlg.force_close()
            except Exception:
                pass
            self._live_dlg = None

    def _cleanup_worker(self):
        w = getattr(self, "worker", None)
        if w is not None:
            self._bg_workers.add(w)
            def _release(worker=w):
                self._bg_workers.discard(worker)
            try:
                if w.isFinished():
                    _release()
                else:
                    w.finished.connect(_release)
            except RuntimeError:
                self._bg_workers.discard(w)
            self.worker = None
        self.btn_action.setEnabled(True)
        if hasattr(self, "btn_epub_only"):
            self.btn_epub_only.setEnabled(True)

    def _on_finished(self, msg: str):
        if getattr(self, "_live_dlg", None) is not None:
            self._live_dlg.set_running(False)
            self._live_dlg.set_stage("완료")
        self._cleanup_worker()
        is_paused = bool(getattr(self, "_paused_state", False)) or ("일시정지됨" in str(msg or ""))
        self._paused_state = is_paused
        self._set_button_running(False)
        if is_paused:
            self.progress_bar.setFormat("일시정지됨 · 다시 시작으로 이어하기")
        else:
            self.progress_bar.setValue(self.progress_bar.maximum())
            self.progress_bar.setFormat("완료 · %p%")
        if getattr(self, "_live_dlg", None) is not None:
            self._live_dlg.append_log(msg)
        self._update_backup_status()
        QMessageBox.information(self, "완료", msg)

    def _on_failed(self, err: str):
        if getattr(self, "_live_dlg", None) is not None:
            self._live_dlg.set_running(False)
            self._live_dlg.set_stage("오류 중단")
        self._paused_state = False
        self._cleanup_worker()
        self._set_button_running(False)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("오류 중단")
        if getattr(self, "_live_dlg", None) is not None:
            self._live_dlg.append_log(f"[오류] {err}")
        self._update_backup_status()
        QMessageBox.critical(self, "오류", err)