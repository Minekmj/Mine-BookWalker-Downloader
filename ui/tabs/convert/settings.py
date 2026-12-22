from shiboken6 import isValid
from pathlib import Path
from typing import Dict

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QLabel

from core.vision.image_utils import image_fingerprint, list_images_in_folder
from core.vision.novel_detector import SplitPart
from core.config.paths import DIR_EPUB, DIR_OUT, OUT_IMG
from ui.dialogs.folder_select_dialog import FolderSelectDialog
from ui.dialogs.settings_dialog import AdvancedSettingsDialog
from ui.workers.preview_worker import FolderModeWorker


class SettingsMixin():
    def _set_status_label(self, label: QLabel, obj_name: str, text: str):
        label.setObjectName(obj_name)
        label.setText(text)
        label.style().unpolish(label)
        label.style().polish(label)

    def _browse_input(self):
        dlg = FolderSelectDialog(
            OUT_IMG,
            sensitivity=str(self.adv.get("illust_sensitivity", "normal")),
            adv=self.adv,
            epub_dir=DIR_EPUB,
            parent=self,
        )
        if not dlg.exec() or not dlg.selected_folder:
            return
        folder = dlg.selected_folder
        self.input_edit.setText(folder)
        in_path = Path(folder)
        self.book_title_edit.setText(in_path.name)
        for timer_attr in ("_analysis_timer", "_preview_render_timer"):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                timer.stop()
        self._cancel_worker_attr("_analysis_worker", wait_ms=3000)
        self._cancel_worker_attr("_preview_worker", wait_ms=3000)
        self._cancel_worker_attr("_preview_search_worker", wait_ms=3000)
        self._cancel_worker_attr("_folder_mode_worker", wait_ms=3000)
        self._cancel_worker_attr("_cover_crop_worker", wait_ms=3000)
        self._analysis_cache = {}
        self._resolved_page_cache = {}
        self._preview_pages = []
        self._dim_cache = {}
        self._analysis_cache_key = None
        self._last_resolved_file_idx = -1
        self._last_resolved_parts = []
        self._cur_file_idx = 0
        self._cur_sub_idx = 0
        self._folder_mode_req_id = getattr(self, "_folder_mode_req_id", 0) + 1
        req_id = self._folder_mode_req_id
        self._set_status_label(self.lbl_preview_type, "statusMute", "폴더 이미지 및 형식 분석 중…")
        worker = FolderModeWorker(
            req_id,
            in_path,
            str(self.adv.get("illust_sensitivity", "normal")),
            adv=self.adv,
            preset=dlg.selected_preset,
            parent=self,
        )
        worker.completed.connect(self._on_folder_mode_detected)
        self._track_bg_worker(worker)
        self._folder_mode_worker = worker
        worker.start()

    def _apply_optimal_folder_preset(self, preset: dict):
        if not preset:
            return
        widgets = (
            self.chk_split,
            self.chk_split_skip_first,
            self.chk_split_large,
            self.chk_trim,
            self.chk_trim_auto_guard,
            self.chk_remove_header,
            self.combo_header_cut,
            self.spin_header_top,
            self.chk_crop_illust,
            self.chk_cover_crop,
        )
        for w in widgets:
            w.blockSignals(True)
        try:
            if "split_enabled" in preset:
                self.chk_split.setChecked(bool(preset["split_enabled"]))
            if "split_skip_first" in preset:
                self.chk_split_skip_first.setChecked(bool(preset["split_skip_first"]))
            if "split_large_images" in preset:
                self.chk_split_large.setChecked(bool(preset["split_large_images"]))
            if "trim_enabled" in preset:
                self.chk_trim.setChecked(bool(preset["trim_enabled"]))
            if "white_threshold" in preset:
                self.adv["white_threshold"] = int(preset["white_threshold"])
            if "remove_text_header" in preset:
                self.chk_remove_header.setChecked(bool(preset["remove_text_header"]))
            if "header_cut_mode" in preset:
                hidx = self.combo_header_cut.findData(str(preset["header_cut_mode"]))
                if hidx >= 0:
                    self.combo_header_cut.setCurrentIndex(hidx)
            if "header_top_pct" in preset:
                top_pct = float(preset["header_top_pct"])
                self.spin_header_top.setValue(top_pct)
                self.preview_widget.set_top_pct(top_pct)
            if "crop_illustrations" in preset:
                self.chk_crop_illust.setChecked(bool(preset["crop_illustrations"]))

            rect = preset.get("cover_crop_rect")
            if isinstance(rect, list) and len(rect) == 4:
                self._cover_crop_rect = tuple(float(v) for v in rect)
                self.adv["cover_crop_rect"] = list(self._cover_crop_rect)
            cover_on = bool(preset.get("cover_crop_enabled", False) and self._cover_crop_rect)
            self.chk_cover_crop.setChecked(cover_on)
            self.adv["cover_crop_enabled"] = cover_on
        finally:
            for w in widgets:
                w.blockSignals(False)

        on = self.chk_split.isChecked()
        self.chk_split_skip_first.setEnabled(on)
        self.chk_split_large.setEnabled(on)
        is_novel = self._is_novel()
        self.chk_split_large.setVisible(is_novel)
        self.btn_cover_crop.setEnabled(not is_novel and self.chk_cover_crop.isChecked())
        header_on = is_novel and self.chk_remove_header.isChecked()
        self.combo_header_cut.setEnabled(header_on)
        self.spin_header_top.setEnabled(header_on)
        self.chk_crop_illust.setEnabled(header_on)
        self.preview_widget.set_cutline_enabled(header_on and str(self.combo_header_cut.currentData()) != "off")
        self.settingsChanged.emit()

    def _on_folder_mode_detected(self, req_id: int, folder_str: str, files: list, mode: str, preset=None):
        if req_id != getattr(self, "_folder_mode_req_id", 0):
            return
        cur_input = self.input_edit.text().strip()
        if not cur_input or Path(cur_input) != Path(folder_str):
            return
        self._preview_files = list(files)
        self._cur_file_idx = 0
        self._cur_sub_idx = 0
        self._last_resolved_file_idx = -1
        self._last_resolved_parts = []
        self._analysis_cache = {}
        self._resolved_page_cache = {}
        self._preview_pages = []
        self._dim_cache = {}
        self._analysis_cache_key = None
        if self._preview_files:
            if mode == "novel":
                target = "novel"
            else:
                current = str(self.format_combo.currentData())
                target = current if current.startswith("manga") else "manga_pdf"
            idx = self.format_combo.findData(target)
            if idx >= 0 and idx != self.format_combo.currentIndex():
                self.format_combo.setCurrentIndex(idx)
                return
        self._restart_analysis()
        self._refresh_preview()

    def _open_advanced_settings(self, initial_tab: int = 1):
        dlg = AdvancedSettingsDialog(self.collect_settings(), parent=self, initial_tab=initial_tab)
        if dlg.exec():
            self.adv.update(dlg.get_values())
            self.settingsChanged.emit()
            self._schedule_analysis()
            self._refresh_preview()

    def _open_gemini_settings(self):
        self._open_advanced_settings(initial_tab=1)

    def _open_out_folder(self):
        DIR_OUT.mkdir(parents=True, exist_ok=True)
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "out 폴더 열기",
            str(DIR_OUT),
            "PDF / ZIP 파일 (*.pdf *.zip)",
        )
        if selected:
            QDesktopServices.openUrl(QUrl.fromLocalFile(selected))


    def _is_novel(self) -> bool:
        return self.format_combo.currentData() == "novel"

    def _effective_split_large_images(self) -> bool:
        if not self._is_novel():
            return True
        return self.chk_split_large.isChecked()

    def _manga_format(self) -> str:
        return "zip" if self.format_combo.currentData() == "manga_zip" else "pdf"

    def _on_mode_changed(self, *_):
        is_novel = self._is_novel()
        self.novel_box.setVisible(is_novel)
        self.chk_split_large.setVisible(is_novel)
        self.preview_toolbar.setVisible(is_novel)
        self.manga_box.setVisible(not is_novel)
        self.btn_cover_crop.setEnabled(not is_novel and self.chk_cover_crop.isChecked())
        self.btn_cover_auto.setEnabled(not is_novel)
        if hasattr(self, "_update_backup_status"):
            self._update_backup_status()
        else:
            self.btn_epub_only.setVisible(False)
        self.btn_find_text.setVisible(is_novel)
        self.btn_next_illustration.setVisible(is_novel)
        self.btn_all_illustrations.setEnabled(is_novel)
        self.chk_preview_illustration.setVisible(is_novel)
        self.chk_preview_illust_trim.setVisible(False)
        self.btn_preview_unmerge.setVisible(False)
        self.btn_preview_merge.setVisible(False)
        self.chk_preview_side_crop.setVisible(False)
        self.btn_side_crop_apply.setVisible(False)
        self.btn_side_crop_cancel.setVisible(False)
        self.chk_trim.setEnabled(is_novel)
        self.chk_trim_auto_guard.setEnabled(is_novel)
        self.chk_small_illust.setEnabled(is_novel)
        self.chk_trim_before_illust.setEnabled(is_novel)
        self.chk_remove_header.setEnabled(is_novel)
        header_on = is_novel and self.chk_remove_header.isChecked()
        self.combo_header_cut.setEnabled(header_on)
        self.spin_header_top.setEnabled(header_on)
        self.chk_crop_illust.setEnabled(header_on)
        self.preview_widget.set_cutline_enabled(header_on and str(self.combo_header_cut.currentData()) != "off")
        self.settingsChanged.emit()
        self._schedule_analysis()
        self._refresh_preview()

    def _schedule_gallery_refresh_if_open(self):
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is None or not isValid(dlg) or not dlg.isVisible():
            return
        if not hasattr(self, "_gallery_refresh_timer"):
            from PySide6.QtCore import QTimer
            self._gallery_refresh_timer = QTimer(self)
            self._gallery_refresh_timer.setSingleShot(True)
            self._gallery_refresh_timer.timeout.connect(self._refresh_open_gallery)
        self._gallery_refresh_timer.start(180)

    def _refresh_open_gallery(self):
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is not None and isValid(dlg) and dlg.isVisible() and self._is_novel() and self._preview_files:
            self._open_illustration_gallery()

    def _on_preprocess_changed(self):
        on = self.chk_split.isChecked()
        self.chk_split_skip_first.setEnabled(on)
        self.chk_split_large.setEnabled(on)
        self.settingsChanged.emit()
        self._schedule_analysis()
        self._refresh_preview()
        self._schedule_gallery_refresh_if_open()

    def _on_header_opts_changed(self):
        on = self._is_novel() and self.chk_remove_header.isChecked()
        self.combo_header_cut.setEnabled(on)
        self.spin_header_top.setEnabled(on)
        self.chk_crop_illust.setEnabled(on)
        self.preview_widget.set_top_pct(self.spin_header_top.value())
        self.preview_widget.set_cutline_enabled(on and str(self.combo_header_cut.currentData()) != "off")
        self.settingsChanged.emit()
        self._schedule_analysis()
        self._refresh_preview()
        self._schedule_gallery_refresh_if_open()

    def _on_header_spin_changed(self):
        self.preview_widget.set_top_pct(self.spin_header_top.value())
        self.settingsChanged.emit()
        self._schedule_analysis()
        self._refresh_preview()

    def _classification_key(self, file_idx: int, part_idx: int, part: SplitPart) -> str:
        fp = part.fingerprint
        if not fp:
            img = self._part_image(part)
            fp = image_fingerprint(img) if img is not None else ""
            part.fingerprint = fp
        return f"{self._preview_files[file_idx].name}::{part_idx}::{fp}"

    def collect_settings(self) -> Dict:
        return {
            **self.adv,
            "input_dir": self.input_edit.text().strip(),
            "mode": "novel" if self._is_novel() else "manga",
            "manga_format": "pdf" if self._manga_format() == "pdf" else "zip",
            "book_title": self.book_title_edit.text().strip(),
            "split_enabled": self.chk_split.isChecked(),
            "split_skip_first": self.chk_split_skip_first.isChecked(),
            "split_large_images": self.chk_split_large.isChecked(),
            "trim_enabled": self.chk_trim.isChecked(),
            "trim_auto_guard": self.chk_trim_auto_guard.isChecked(),
            "small_illust_enabled": self.chk_small_illust.isChecked(),
            "trim_before_illust_detect": self.chk_trim_before_illust.isChecked(),
            "remove_text_header": self.chk_remove_header.isChecked(),
            "header_cut_mode": str(self.combo_header_cut.currentData()),
            "crop_illustrations": self.chk_crop_illust.isChecked(),
            "header_top_pct": self.spin_header_top.value(),
            "cover_crop_enabled": self.chk_cover_crop.isChecked(),
            "cover_crop_rect": list(self._cover_crop_rect) if self._cover_crop_rect else None,
            "classification_overrides": dict(self._classification_overrides),
            "illust_trim_overrides": dict(self._illust_trim_overrides),
            "illust_side_crops": dict(self._illust_side_crops),
            "illust_no_merge": dict(self._illust_no_merge),
            "no_auto_separate": dict(self._no_auto_separate),
            "force_spread_merge": dict(getattr(self, "_force_spread_merge", {})),
        }

    def apply_settings(self, s: Dict):
        saved_input = str(s.get("input_dir", "")).strip()
        if saved_input:
            self.input_edit.setText(saved_input)
            saved_path = Path(saved_input)
            if saved_path.is_dir():
                self._preview_files = list_images_in_folder(saved_path)
                self.book_title_edit.setText(str(s.get("book_title", "")).strip() or saved_path.name)
        if s.get("mode") == "manga":
            self.format_combo.setCurrentIndex(2 if s.get("manga_format") == "zip" else 1)
        else:
            self.format_combo.setCurrentIndex(0)

        self.chk_split.setChecked(bool(s.get("split_enabled", True)))
        self.chk_split_skip_first.setChecked(bool(s.get("split_skip_first", True)))
        self.chk_split_large.setChecked(bool(s.get("split_large_images", False)))
        self.chk_trim.setChecked(bool(s.get("trim_enabled", True)))
        self.chk_trim_auto_guard.setChecked(bool(s.get("trim_auto_guard", True)))
        self.chk_small_illust.setChecked(bool(s.get("small_illust_enabled", True)))
        self.chk_trim_before_illust.setChecked(bool(s.get("trim_before_illust_detect", True)))

        self.chk_remove_header.setChecked(bool(s.get("remove_text_header", True)))
        idx = self.combo_header_cut.findData(s.get("header_cut_mode", "auto"))
        if idx >= 0:
            self.combo_header_cut.setCurrentIndex(idx)
        self.chk_crop_illust.setChecked(bool(s.get("crop_illustrations", False)))
        self.spin_header_top.setValue(float(s.get("header_top_pct", 3.0)))
        saved_crop = s.get("cover_crop_rect")
        self._cover_crop_rect = tuple(saved_crop) if saved_crop and len(saved_crop) == 4 else None
        self.chk_cover_crop.setChecked(bool(s.get("cover_crop_enabled", False) and self._cover_crop_rect))
        self._classification_overrides = dict(s.get("classification_overrides", {}) or {})
        self._illust_trim_overrides = dict(s.get("illust_trim_overrides", {}) or {})
        self._illust_side_crops = dict(s.get("illust_side_crops", {}) or {})
        self._illust_no_merge = dict(s.get("illust_no_merge", {}) or {})
        self._no_auto_separate = dict(s.get("no_auto_separate", {}) or {})
        self._force_spread_merge = dict(s.get("force_spread_merge", {}) or {})
        self._refresh_preview()