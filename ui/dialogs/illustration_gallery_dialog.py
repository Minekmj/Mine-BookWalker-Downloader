from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ui.dialogs.folder_select_dialog import SmoothScrollArea
from ui.workers.preview_worker import IllustrationGalleryWorker


def _rounded_pixmap(source: QPixmap, target_w: int, target_h: int, radius: int = 10) -> QPixmap:
    canvas = QPixmap(target_w, target_h)
    canvas.fill(Qt.GlobalColor.transparent)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    clip_path = QPainterPath()
    clip_path.addRoundedRect(0.0, 0.0, float(target_w), float(target_h), float(radius), float(radius))
    painter.setClipPath(clip_path)
    painter.fillRect(0, 0, target_w, target_h, QColor("#181920"))

    if not source.isNull():
        scaled = source.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        dx = (target_w - scaled.width()) // 2
        dy = (target_h - scaled.height()) // 2
        painter.drawPixmap(dx, dy, scaled)

    painter.end()
    return canvas



class _ModeSlideSwitch(QWidget):
    toggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._checked = False
        self.setFixedSize(112, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, val: bool):
        val = bool(val)
        if self._checked == val:
            return
        self._checked = val
        self.update()
        self.toggled.emit(self._checked)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        r = 7.0
        painter.setPen(QColor("#353947"))
        painter.setBrush(QColor("#21232c"))
        painter.drawRoundedRect(0.5, 0.5, w - 1.0, h - 1.0, r, r)
        knob_w = (w // 2) - 3
        knob_x = (w // 2 + 1) if self._checked else 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#a89ef0"))
        painter.drawRoundedRect(knob_x, 2, knob_w, h - 4, 5.0, 5.0)
        base_font = painter.font()
        active_font = painter.font()
        active_font.setBold(True)
        painter.setFont(active_font if not self._checked else base_font)
        painter.setPen(QColor("#181920") if not self._checked else QColor("#c4c7d4"))
        painter.drawText(0, 0, w // 2, h, Qt.AlignmentFlag.AlignCenter, "삽화")
        painter.setFont(active_font if self._checked else base_font)
        painter.setPen(QColor("#181920") if self._checked else QColor("#c4c7d4"))
        painter.drawText(w // 2, 0, w - w // 2, h, Qt.AlignmentFlag.AlignCenter, "본문")
        painter.end()


class IllustrationCard(QFrame):
    clicked = Signal(int, int)

    CARD_W = 204
    CARD_H = 198
    THUMB_W = 184
    THUMB_H = 148

    def __init__(self, item: dict, parent=None):
        super().__init__(parent)
        self._file_idx = int(item["file_idx"])
        self._sub_idx = int(item["sub_idx"])

        self.setObjectName("illustrationCard")
        self.setProperty("active", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.CARD_W, self.CARD_H)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)

        self._lbl_img = QLabel()
        self._lbl_img.setObjectName("illustrationThumb")
        self._lbl_img.setFixedSize(self.THUMB_W, self.THUMB_H)
        self._lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lbl_img, 0, Qt.AlignmentFlag.AlignCenter)

        self._lbl_cap = QLabel()
        self._lbl_cap.setObjectName("illustrationCaption")
        self._lbl_cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lbl_cap)

        self.update_item(item)

    def update_item(self, item: dict):
        qimg = item.get("qimage")
        if qimg is not None and not qimg.isNull():
            if qimg.width() == self.THUMB_W and qimg.height() == self.THUMB_H:
                self._lbl_img.setPixmap(QPixmap.fromImage(qimg))
            else:
                self._lbl_img.setPixmap(_rounded_pixmap(QPixmap.fromImage(qimg), self.THUMB_W, self.THUMB_H, radius=9))
        else:
            self._lbl_img.setPixmap(_rounded_pixmap(QPixmap(), self.THUMB_W, self.THUMB_H, radius=9))

        total_parts = int(item.get("total_parts", 1))
        sub_tag = f" [{self._sub_idx + 1}/{total_parts}]" if total_parts > 1 else ""
        fname = str(item.get("filename", ""))
        caption_text = f"p.{self._file_idx + 1}{sub_tag} · {fname}"
        if len(caption_text) > 24:
            caption_text = caption_text[:23] + "…"
        self._lbl_cap.setText(caption_text)
        self._lbl_cap.setToolTip(f"p.{self._file_idx + 1}{sub_tag} · {fname}")

    def set_active(self, active: bool):
        if bool(self.property("active")) == bool(active):
            return
        self.setProperty("active", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._file_idx, self._sub_idx)
            event.accept()
            return
        super().mousePressEvent(event)


class IllustrationGalleryDialog(QDialog):
    pageAnalyzed = Signal(int, object, str)
    fileScanned = Signal(int, list)
    jumpRequested = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._files: List[Path] = []
        self._worker: Optional[IllustrationGalleryWorker] = None
        self._req_id = 0
        self._all_items_by_key: Dict[Tuple[int, int], dict] = {}
        self._cards_by_key: Dict[Tuple[int, int], IllustrationCard] = {}
        self._ordered_keys: List[Tuple[int, int]] = []
        self._current_cols = 0
        self._active_page: Tuple[int, int] = (-1, -1)
        self._scanning = False
        self._show_body = False
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.timeout.connect(lambda: self._relayout_grid(force=True))

        self.setWindowTitle("한번에 보기")
        self.resize(910, 690)
        self.setMinimumSize(260, 320)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        top_bar = QHBoxLayout()
        self.lbl_status = QLabel("삽화 준비 중…")
        self.lbl_status.setObjectName("galleryStatusLabel")
        top_bar.addWidget(self.lbl_status)
        top_bar.addStretch()

        self.mode_switch = _ModeSlideSwitch(self)
        self.mode_switch.toggled.connect(self._on_mode_toggled)
        top_bar.addWidget(self.mode_switch)

        self.btn_close = QPushButton("닫기")
        self.btn_close.clicked.connect(self.hide)
        top_bar.addWidget(self.btn_close)
        root.addLayout(top_bar)

        self.scroll_area = SmoothScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.grid_container = QWidget()
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setContentsMargins(4, 4, 4, 4)
        self.grid_layout.setHorizontalSpacing(12)
        self.grid_layout.setVerticalSpacing(12)
        self.grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.scroll_area.setWidget(self.grid_container)
        root.addWidget(self.scroll_area, 1)

        self.lbl_empty = QLabel("삽화로 판정된 페이지가 없습니다.")
        self.lbl_empty.setObjectName("statusMute")
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setVisible(False)
        root.addWidget(self.lbl_empty)

    def load_and_scan(
        self,
        files: List[Path],
        snapshot: Dict,
        cached_by_file: Dict[int, List[dict]],
        scanned_files: set,
        active_page: Tuple[int, int],
    ):
        self._stop_worker()
        self._req_id += 1
        req_id = self._req_id
        self._files = list(files)
        self._active_page = active_page

        self._clear_cards()
        for f_idx in sorted(cached_by_file.keys()):
            for item in cached_by_file[f_idx]:
                self._upsert_card(item)
        self._relayout_grid(force=True)

        total = len(self._files)
        remaining = sum(1 for i in range(total) if i not in scanned_files)
        if remaining <= 0:
            self._scanning = False
            self._update_status_text()
            return

        self._scanning = True
        self.lbl_empty.setVisible(False)
        self.scroll_area.setVisible(True)
        self.lbl_status.setText(f"삽화 스캔 중… 현재 {len(self._ordered_keys)}개")

        worker = IllustrationGalleryWorker(
            req_id,
            self._files,
            snapshot,
            skip_files=scanned_files,
            parent=self,
        )
        worker.page_analyzed.connect(self.pageAnalyzed)
        worker.progress.connect(lambda done, tot, rid=req_id: self._on_scan_progress(rid, done, tot))
        worker.file_scanned.connect(self._on_file_scanned)
        worker.scan_finished.connect(self._on_scan_finished)
        self._worker = worker
        worker.start()

    def sync_file_items(self, file_idx: int, items: List[dict]):
        old_keys = [k for k in self._ordered_keys if k[0] == file_idx]
        new_map = {(int(it["file_idx"]), int(it["sub_idx"])): it for it in items}

        changed = False
        for k in list(self._all_items_by_key.keys()):
            if k[0] == file_idx and k not in new_map:
                self._all_items_by_key.pop(k, None)
        for k in old_keys:
            if k not in new_map:
                card = self._cards_by_key.pop(k, None)
                if card is not None:
                    self.grid_layout.removeWidget(card)
                    card.deleteLater()
                self._ordered_keys.remove(k)
                changed = True

        for k, it in new_map.items():
            existed = k in self._cards_by_key
            self._upsert_card(it)
            if not existed:
                changed = True

        if changed:
            self._relayout_grid(force=True)
        if not self._scanning:
            self._update_status_text()

    def set_active_page(self, file_idx: int, sub_idx: int):
        self._active_page = (file_idx, sub_idx)
        for k, card in self._cards_by_key.items():
            card.set_active(k == self._active_page)

    def _clear_cards(self):
        for card in self._cards_by_key.values():
            self.grid_layout.removeWidget(card)
            card.deleteLater()
        self._all_items_by_key.clear()
        self._cards_by_key.clear()
        self._ordered_keys.clear()
        self._current_cols = 0

    def _item_matches_mode(self, item: dict) -> bool:
        is_ill = bool(item.get("is_illustration", True))
        return (not is_ill) if self._show_body else is_ill

    def _on_mode_toggled(self, show_body: bool):
        self._show_body = bool(show_body)
        for card in self._cards_by_key.values():
            self.grid_layout.removeWidget(card)
            card.deleteLater()
        self._cards_by_key.clear()
        self._ordered_keys.clear()
        self._current_cols = 0
        for key in sorted(self._all_items_by_key.keys()):
            item = self._all_items_by_key[key]
            if self._item_matches_mode(item):
                card = IllustrationCard(item, self.grid_container)
                card.set_active(key == self._active_page)
                card.clicked.connect(self._on_card_clicked)
                card.show()
                self._cards_by_key[key] = card
                self._ordered_keys.append(key)
        self._relayout_grid(force=True)
        self._update_status_text()

    def _upsert_card(self, item: dict):
        key = (int(item["file_idx"]), int(item["sub_idx"]))
        self._all_items_by_key[key] = item
        if not self._item_matches_mode(item):
            old_card = self._cards_by_key.pop(key, None)
            if old_card is not None:
                self.grid_layout.removeWidget(old_card)
                old_card.deleteLater()
                if key in self._ordered_keys:
                    self._ordered_keys.remove(key)
            return
        if key in self._cards_by_key:
            self._cards_by_key[key].update_item(item)
            self._cards_by_key[key].set_active(key == self._active_page)
            return
        card = IllustrationCard(item, self.grid_container)
        card.set_active(key == self._active_page)
        card.clicked.connect(self._on_card_clicked)
        card.show()
        self._cards_by_key[key] = card
        self._ordered_keys.append(key)
        self._ordered_keys.sort()

    def _compute_columns(self) -> int:
        viewport_w = self.scroll_area.viewport().width()
        margins = self.grid_layout.contentsMargins()
        avail_w = max(1, viewport_w - margins.left() - margins.right())
        spacing = max(0, self.grid_layout.horizontalSpacing())
        return max(1, (avail_w + spacing) // (IllustrationCard.CARD_W + spacing))

    def _relayout_grid(self, force: bool = False):
        cols = self._compute_columns()
        if not force and cols == self._current_cols:
            return
        self._current_cols = cols
        self.grid_container.setUpdatesEnabled(False)
        try:
            while self.grid_layout.count():
                self.grid_layout.takeAt(0)
            for idx, key in enumerate(self._ordered_keys):
                card = self._cards_by_key.get(key)
                if card is not None:
                    self.grid_layout.addWidget(card, idx // cols, idx % cols)
        finally:
            self.grid_container.setUpdatesEnabled(True)

    def _update_status_text(self):
        kind_lbl = "본문" if self._show_body else "삽화"
        count = len(self._ordered_keys)
        if count == 0:
            self.lbl_status.setText(f"{kind_lbl} 0개")
            self.lbl_empty.setText(f"{kind_lbl} 페이지가 없습니다.")
            self.scroll_area.setVisible(False)
            self.lbl_empty.setVisible(True)
        else:
            self.lbl_empty.setVisible(False)
            self.scroll_area.setVisible(True)
            self.lbl_status.setText(f"{kind_lbl} 총 {count}개 · 클릭하면 해당 페이지로 이동합니다")

    def _on_scan_progress(self, req_id: int, done: int, total: int):
        if req_id != self._req_id or not self._scanning:
            return
        self.lbl_status.setText(f"삽화 스캔 중… 현재 {len(self._ordered_keys)}개")

    def _on_file_scanned(self, req_id: int, file_idx: int, items: list):
        if req_id != self._req_id:
            return
        self.fileScanned.emit(file_idx, items)
        if items:
            for item in items:
                self._upsert_card(item)
            if not self._relayout_timer.isActive():
                self._relayout_timer.start(60)

    def _on_scan_finished(self, req_id: int):
        if req_id != self._req_id:
            return
        self._worker = None
        self._scanning = False
        if self._relayout_timer.isActive():
            self._relayout_timer.stop()
        self._relayout_grid(force=True)
        self._update_status_text()

    def _on_card_clicked(self, file_idx: int, sub_idx: int):
        self.set_active_page(file_idx, sub_idx)
        self.jumpRequested.emit(file_idx, sub_idx)

    def _stop_worker(self):
        worker = self._worker
        self._worker = None
        self._scanning = False
        if worker is not None:
            try:
                if isValid(worker):
                    worker.safe_stop(0)
            except RuntimeError:
                pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_grid(force=False)

    def showEvent(self, event):
        super().showEvent(event)
        self._relayout_grid(force=True)

    def reject(self):
        self._stop_worker()
        self.hide()

    def closeEvent(self, event):
        self._stop_worker()
        event.ignore()
        self.hide()
