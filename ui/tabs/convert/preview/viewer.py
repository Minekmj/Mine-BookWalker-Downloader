from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from ui.dialogs.illustration_gallery_dialog import IllustrationGalleryDialog
from ui.workers.preview_worker import GalleryItemBuildWorker


class PreviewViewerMixin:
    def _hide_side_crop_controls(self):
        self.chk_preview_side_crop.setVisible(False)
        self.btn_side_crop_apply.setVisible(False)
        self.btn_side_crop_cancel.setVisible(False)
        self.preview_widget.set_side_crop_enabled(False)

    def _find_preview_page_pos(self, pages, file_idx: int, sub_idx: int) -> int:
        if not pages:
            return 0
        if sub_idx < 0:
            matches = [i for i, p in enumerate(pages) if p["file_idx"] == file_idx]
            if matches:
                return matches[-1]
        for i, p in enumerate(pages):
            if p["file_idx"] == file_idx and (p["sub_idx"] == sub_idx or sub_idx in p.get("group_sub_indices", [])):
                return i
        for i, p in enumerate(pages):
            if p["file_idx"] == file_idx:
                return i
        for i, p in enumerate(pages):
            if p["file_idx"] > file_idx:
                return i
        return max(0, len(pages) - 1)

    def _update_preview_page_counter(self, pages=None):
        if pages is None:
            pages = self._rebuild_preview_pages()
        total_pages = len(pages)
        if total_pages == 0:
            self.spin_page_input.blockSignals(True)
            self.spin_page_input.setRange(0, 0)
            self.spin_page_input.setValue(0)
            self.lbl_total_pages.setText("/ 0")
            self.spin_page_input.blockSignals(False)
            return 0
        pos = self._find_preview_page_pos(pages, self._cur_file_idx, self._cur_sub_idx)
        self.spin_page_input.blockSignals(True)
        self.spin_page_input.setRange(1, total_pages)
        self.spin_page_input.setValue(pos + 1)
        self.lbl_total_pages.setText(f"/ {total_pages}")
        self.spin_page_input.blockSignals(False)
        return pos + 1

    def _refresh_preview(self):
        total_files = len(self._preview_files)
        if total_files == 0:
            self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
            self._cancel_worker_attr("_preview_worker")
            self._last_resolved_file_idx = -1
            self._last_resolved_parts = []
            self._preview_pages = []
            self.spin_page_input.setRange(0, 0)
            self.spin_page_input.setValue(0)
            self.lbl_total_pages.setText("/ 0")
            self.chk_preview_illust_trim.setVisible(False)
            self.btn_preview_unmerge.setVisible(False)
            self.btn_preview_merge.setVisible(False)
            self._hide_side_crop_controls()
            self._set_status_label(self.lbl_preview_type, "statusMute", "폴더를 선택하세요")
            self.preview_widget.set_part_rects([], -1)
            self.preview_widget.set_image(None)
            return

        pages = self._rebuild_preview_pages()
        if not pages:
            self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
            self._cancel_worker_attr("_preview_worker")
            self._last_resolved_file_idx = -1
            self._last_resolved_parts = []
            self._update_preview_page_counter(pages)
            self.chk_preview_illust_trim.setVisible(False)
            self.btn_preview_unmerge.setVisible(False)
            self.btn_preview_merge.setVisible(False)
            self._hide_side_crop_controls()
            self._set_status_label(self.lbl_preview_type, "statusMute", "표시할 페이지가 없습니다 (빈 페이지 제외)")
            self.preview_widget.set_part_rects([], -1)
            self.preview_widget.set_image(None)
            return

        pos = self._find_preview_page_pos(pages, self._cur_file_idx, self._cur_sub_idx)
        target = pages[pos]
        self._cur_file_idx = target["file_idx"]
        grp = target.get("group_sub_indices") or [target["sub_idx"]]
        if self._cur_sub_idx not in grp:
            self._cur_sub_idx = target["sub_idx"]
        page_no = self._update_preview_page_counter(pages)

        grp_indices = target.get("group_sub_indices") or [self._cur_sub_idx]
        if hasattr(self, "_preview_qimg_key") and not getattr(self, "_side_crop_editing", False):
            qkey = self._preview_qimg_key(self._cur_file_idx, self._cur_sub_idx, group_sub_indices=grp_indices)
            cached_payload = getattr(self, "_preview_qimg_cache", {}).get(qkey)
            if cached_payload is not None:
                self._preview_qimg_cache.move_to_end(qkey)
                self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
                self._cancel_worker_attr("_preview_worker")
                self._on_preview_rendered(self._preview_req_id, cached_payload)
                return

        fname = self._preview_files[self._cur_file_idx].name
        self._set_status_label(self.lbl_preview_type, "statusMute", f"{page_no}p · {fname} · 불러오는 중…")
        self._schedule_preview_render(self._cur_file_idx, self._cur_sub_idx, group_sub_indices=grp_indices)

    def _on_preview_rendered(self, req_id: int, payload: dict):
        if req_id != getattr(self, "_preview_req_id", 0):
            return
        total_files = len(self._preview_files)
        if total_files == 0:
            return

        file_idx = payload["file_idx"]
        if file_idx >= total_files:
            return

        params_key = payload["params_key"]
        base_parts = payload.get("base_parts")
        if base_parts is not None and getattr(self, "_analysis_cache_key", None) == params_key:
            self._analysis_cache[file_idx] = base_parts
            if hasattr(self, "_resolved_page_cache"):
                self._resolved_page_cache.pop(file_idx, None)

        parts = payload["resolved_parts"]
        sub_idx = payload["sub_idx"]
        self._cur_file_idx = file_idx
        self._cur_sub_idx = sub_idx
        self._last_resolved_file_idx = file_idx
        self._last_resolved_parts = parts
        pages = self._rebuild_preview_pages()
        if payload.get("is_blank", False) and file_idx == 0 and pages and (pages[0]["file_idx"] != file_idx or pages[0]["sub_idx"] != sub_idx):
            self._cur_file_idx = pages[0]["file_idx"]
            self._cur_sub_idx = pages[0]["sub_idx"]
            self._refresh_preview()
            return
        cur_page_no = self._update_preview_page_counter(pages)
        cover_tag = " (커버)" if cur_page_no == 1 else "" 

        part = parts[sub_idx]
        fname = self._preview_files[file_idx].name
        sub_label = f" [{sub_idx + 1}/{len(parts)}]" if len(parts) > 1 else ""
        group_sub_indices = payload.get("group_sub_indices") or [sub_idx]
        part_rects = payload.get("part_rects") or []
        if len(group_sub_indices) > 1 and sub_idx in group_sub_indices:
            pos_in_grp = group_sub_indices.index(sub_idx) + 1
            page_disp = f"{cur_page_no}-{pos_in_grp}p"
        else:
            page_disp = f"{cur_page_no}p"

        self.chk_preview_illustration.blockSignals(True)
        self.chk_preview_illustration.setChecked(bool(part.is_illustration))
        self.chk_preview_illustration.blockSignals(False)
        self.chk_preview_illustration.setVisible(self._is_novel())

        display_qimg = payload.get("display_qimg")
        edit_qimg = payload.get("edit_qimg")
        is_blank = payload.get("is_blank", False)

        if display_qimg is None or display_qimg.isNull() or (is_blank and not self._is_novel()):
            self.chk_preview_illust_trim.setVisible(False)
            self.btn_preview_unmerge.setVisible(False)
            self.btn_preview_merge.setVisible(False)
            self._hide_side_crop_controls()
            self.preview_widget.set_hover_only(False)
            self.preview_widget.set_cutline_enabled(False)
            self.preview_widget.set_qimage(display_qimg)
            self.preview_widget.set_part_rects([], -1)
            self._set_status_label(self.lbl_preview_type, "statusMute", f"{page_disp} · {fname}{sub_label} · 빈 페이지")
            return

        if not self._is_novel():
            self.chk_preview_illustration.setVisible(False)
            self.chk_preview_illust_trim.setVisible(False)
            self.btn_preview_unmerge.setVisible(False)
            self.btn_preview_merge.setVisible(False)
            self._hide_side_crop_controls()
            self.preview_widget.set_hover_only(False)
            self.preview_widget.set_cutline_enabled(False)
            self.preview_widget.set_qimage(display_qimg)
            manga_note = part.split_note if part.split_note == "첫 장 표지 영역 자르기" else "원본 유지"
            self.preview_widget.set_part_rects([], -1)
            self._set_status_label(self.lbl_preview_type, "statusInfo", f"{page_disp}{cover_tag} · {fname}{sub_label} · 만화 · {manga_note}")
            return

        if part.is_illustration:
            trim_this = bool(payload.get("trim_this", False))
            self.chk_preview_illust_trim.blockSignals(True)
            self.chk_preview_illust_trim.setChecked(trim_this)
            self.chk_preview_illust_trim.blockSignals(False)
            self.chk_preview_illust_trim.setVisible(True)
            self.btn_preview_unmerge.setText("본문 합치지 않기" if part.split_note == "양면 본문 병합" else "삽화 합치지 않기")
            self.btn_preview_unmerge.setVisible(part.split_note in ("양면 삽화 병합", "양면 본문 병합"))
            self.btn_preview_merge.setText("삽화 합치기")
            self.btn_preview_merge.setVisible(part.split_note.startswith("본문·삽화 분할") or (part.split_note == "양면 분할" and len(parts) >= 2))

            key = part.side_crop_origin_key or self._classification_key(file_idx, sub_idx, part)
            saved_crop = self._illust_side_crops.get(key)
            has_saved_crop = bool(saved_crop and len(saved_crop) == 2 and (float(saved_crop[0]) > 0.0 or float(saved_crop[1]) > 0.0))

            self.chk_preview_side_crop.blockSignals(True)
            self.chk_preview_side_crop.setChecked(self._side_crop_editing)
            self.chk_preview_side_crop.blockSignals(False)
            self.chk_preview_side_crop.setVisible(True)
            self.btn_side_crop_apply.setVisible(self._side_crop_editing)
            self.btn_side_crop_cancel.setVisible(self._side_crop_editing or has_saved_crop)

            if self._side_crop_editing:
                self.preview_widget.set_hover_only(False)
                self.preview_widget.set_cutline_enabled(False)
                self.preview_widget.set_side_crop_pcts(self._side_crop_pending[0], self._side_crop_pending[1])
                self.preview_widget.set_side_crop_enabled(True)
                self.preview_widget.set_part_rects([], -1)
                self.preview_widget.set_qimage(display_qimg)
            else:
                r_params = self._render_params()
                show_cut = r_params["remove_text_header"] and r_params["crop_illustrations"] and r_params["header_cut_mode"] != "off" and not part.header_cut_applied
                self.preview_widget.set_side_crop_enabled(False)
                self.preview_widget.set_hover_only(True)
                self.preview_widget.set_cutline_enabled(show_cut)
                self.preview_widget.set_part_rects(part_rects, sub_idx)
                self.preview_widget.set_qimage(display_qimg, edit_qimg=edit_qimg)
            self._set_status_label(self.lbl_preview_type, "statusWarn", f"{page_disp}{cover_tag} · {fname}{sub_label} · 삽화")
        else:
            self.chk_preview_illust_trim.setVisible(False)
            self.btn_preview_unmerge.setText("삽화 합치지 않기" if part.split_note == "양면 삽화 병합" else "본문 합치지 않기")
            self.btn_preview_unmerge.setVisible(part.split_note in ("양면 삽화 병합", "양면 본문 병합"))
            self.btn_preview_merge.setText("본문 합치기")
            self.btn_preview_merge.setVisible(part.split_note.startswith("본문·삽화 분할") or (part.split_note == "양면 분할" and len(parts) >= 2))
            self._hide_side_crop_controls()
            self.preview_widget.set_hover_only(False)
            show_cut = self.chk_remove_header.isChecked() and str(self.combo_header_cut.currentData()) != "off" and not part.header_cut_applied
            self.preview_widget.set_cutline_enabled(show_cut)
            self.preview_widget.set_part_rects(part_rects, sub_idx)
            self.preview_widget.set_qimage(display_qimg)
            self._set_status_label(self.lbl_preview_type, "statusOk", f"{page_disp} · {fname}{sub_label} · 본문 텍스트")

        if hasattr(self, "_preview_qimg_key") and not getattr(self, "_side_crop_editing", False):
            qkey = self._preview_qimg_key(file_idx, sub_idx, group_sub_indices=group_sub_indices)
            self._store_preview_qimg(qkey, payload)
        if hasattr(self, "_preload_surrounding_pages"):
            pos = self._find_preview_page_pos(pages, file_idx, sub_idx)
            self._preload_surrounding_pages(pos, pages, radius=5)
        self._sync_gallery_from_preview(file_idx, sub_idx, parts)

    def _on_page_spin_changed(self, val: int):
        pages = self._rebuild_preview_pages()
        if 1 <= val <= len(pages):
            self._side_crop_editing = False
            target = pages[val - 1]
            self._cur_file_idx = target["file_idx"]
            self._cur_sub_idx = target["sub_idx"]
            self._refresh_preview()

    def _on_preview_wheel(self, direction: int):
        if not self._preview_files:
            return
        if direction < 0:
            self._prev_preview_page()
        else:
            self._next_preview_page()

    def _prev_preview_page(self):
        if not self._preview_files:
            return
        pages = self._rebuild_preview_pages()
        if not pages:
            return
        self._side_crop_editing = False
        pos = self._find_preview_page_pos(pages, self._cur_file_idx, self._cur_sub_idx)
        if pos > 0:
            target = pages[pos - 1]
            self._cur_file_idx = target["file_idx"]
            self._cur_sub_idx = target["sub_idx"]
        self._refresh_preview()

    def _next_preview_page(self):
        if not self._preview_files:
            return
        pages = self._rebuild_preview_pages()
        if not pages:
            return
        self._side_crop_editing = False
        pos = self._find_preview_page_pos(pages, self._cur_file_idx, self._cur_sub_idx)
        if pos + 1 < len(pages):
            target = pages[pos + 1]
            self._cur_file_idx = target["file_idx"]
            self._cur_sub_idx = target["sub_idx"]
        self._refresh_preview()

    def _find_next_text_page(self):
        if not self._preview_files:
            return
        self._last_search_target_illust = False
        self._start_preview_search(target_is_illustration=False)

    def _find_next_illustration(self):
        if not self._preview_files:
            return
        self._last_search_target_illust = True
        self._start_preview_search(target_is_illustration=True)

    def _on_preview_search_found(self, req_id: int, file_idx: int, sub_idx: int):
        if req_id != getattr(self, "_preview_search_req_id", 0):
            return
        self._side_crop_editing = False
        self._cur_file_idx = file_idx
        self._cur_sub_idx = sub_idx
        self._refresh_preview()

    def _on_preview_search_not_found(self, req_id: int):
        if req_id != getattr(self, "_preview_search_req_id", 0):
            return
        self._refresh_preview()
        if getattr(self, "_last_search_target_illust", True):
            QMessageBox.information(self, "안내", "다음 삽화를 찾지 못했습니다.")
        else:
            QMessageBox.information(self, "안내", "본문 텍스트 페이지를 찾지 못했습니다.")

    def _sync_gallery_from_preview(self, file_idx: int, sub_idx: int, parts):
        if not self._is_novel() or getattr(self, "_side_crop_editing", False):
            return
        if file_idx < 0 or file_idx >= len(self._preview_files):
            return
        self._ensure_gallery_cache()
        worker = GalleryItemBuildWorker(
            file_idx=file_idx,
            file_path=self._preview_files[file_idx],
            resolved_parts=list(parts),
            r_params=self._render_params(),
            trim_overrides=dict(self._illust_trim_overrides),
            parent=self,
        )
        def _on_ready(f_idx: int, items: list, s_idx=sub_idx):
            by_file, scanned = self._ensure_gallery_cache()
            by_file[f_idx] = items
            scanned.add(f_idx)
            dlg = getattr(self, "_gallery_dialog", None)
            if dlg is not None and isValid(dlg) and dlg.isVisible():
                dlg.sync_file_items(f_idx, items)
                dlg.set_active_page(f_idx, s_idx)
        worker.items_ready.connect(_on_ready)
        worker.finished.connect(worker.deleteLater)
        self._track_bg_worker(worker)
        worker.start()

    def _on_gallery_file_scanned(self, file_idx: int, items: list):
        by_file, scanned = self._ensure_gallery_cache()
        by_file[file_idx] = items
        scanned.add(file_idx)

    def _open_illustration_gallery(self):
        if not self._preview_files or not self._is_novel():
            return
        params_key = self._params_key()
        cache_dir = self._ensure_analysis_cache(params_key)
        by_file, scanned = self._ensure_gallery_cache()
        snapshot = {
            "params_key": params_key,
            "cache_dir": cache_dir,
            "cached_base_map": dict(self._analysis_cache),
            "is_novel": self._is_novel(),
            "analysis_params": self._analysis_params(),
            "render_params": self._render_params(),
            "split_large_images": self._effective_split_large_images(),
            "cover_crop_enabled": self.chk_cover_crop.isChecked(),
            "cover_crop_rect": self._cover_crop_rect,
            "classification_overrides": dict(self._classification_overrides),
            "illust_trim_overrides": dict(self._illust_trim_overrides),
            "illust_no_merge": dict(self._illust_no_merge),
            "illust_side_crops": dict(self._illust_side_crops),
            "no_auto_separate": dict(self._no_auto_separate),
            "force_spread_merge": dict(getattr(self, "_force_spread_merge", {})),
            "max_workers": int(self.adv.get("preview_workers", 4)),
        }
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is None or not isValid(dlg):
            dlg = IllustrationGalleryDialog(self)
            dlg.pageAnalyzed.connect(self._on_search_page_analyzed)
            dlg.fileScanned.connect(self._on_gallery_file_scanned)
            dlg.jumpRequested.connect(self._jump_to_preview_page)
            self._gallery_dialog = dlg

        dlg.load_and_scan(
            self._preview_files,
            snapshot,
            by_file,
            scanned,
            (self._cur_file_idx, self._cur_sub_idx),
        )
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_preview_part_clicked(self, sub_idx: int):
        if not self._preview_files or self._side_crop_editing:
            return
        self._cur_sub_idx = max(0, int(sub_idx))
        self._refresh_preview()

    def _jump_to_preview_page(self, file_idx: int, sub_idx: int):
        if 0 <= file_idx < len(self._preview_files):
            self._side_crop_editing = False
            self._cur_file_idx = file_idx
            self._cur_sub_idx = max(0, sub_idx)
            self._refresh_preview()
