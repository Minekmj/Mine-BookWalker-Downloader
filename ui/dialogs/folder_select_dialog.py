from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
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

from core.vision.cover_extractor import optimize_folder_preset
from core.vision.image_utils import list_images_in_folder, natural_sort_key


def _pil_to_qimage(img) -> Optional[QImage]:
    if img is None:
        return None
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def _rounded_cover_pixmap(source: QPixmap, target_w: int, target_h: int, radius: int = 10) -> QPixmap:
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


class FolderCoverScanWorker(QThread):
    cover_ready = Signal(int, str, object, object)
    progress = Signal(int, int, int)
    scan_finished = Signal(int)

    def __init__(
        self,
        request_id: int,
        folders: List[Path],
        sensitivity: str = "normal",
        adv: Optional[Dict] = None,
        max_workers: int = 1,
        parent=None,
    ):
        super().__init__(parent)
        self._request_id = request_id
        self._folders = list(folders)
        self._sensitivity = sensitivity
        self._adv = dict(adv or {})
        self._max_workers = max(1, min(16, int(max_workers)))
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _process_one(self, folder: Path):
        if self._cancelled:
            return str(folder), None, {"mode": "novel"}
        try:
            cover_img, preset = optimize_folder_preset(
                folder,
                sensitivity=self._sensitivity,
                adv=self._adv,
            )
            qimg = _pil_to_qimage(cover_img)
        except Exception:
            qimg = None
            preset = {"mode": "novel"}
        return str(folder), qimg, preset

    def run(self):
        total = len(self._folders)
        if total == 0:
            if not self._cancelled:
                self.scan_finished.emit(self._request_id)
            return

        if self._max_workers <= 1:
            for idx, folder in enumerate(self._folders):
                if self._cancelled:
                    return
                f_str, qimg, preset = self._process_one(folder)
                if self._cancelled:
                    return
                self.cover_ready.emit(self._request_id, f_str, qimg, preset)
                self.progress.emit(self._request_id, idx + 1, total)
        else:
            done = 0
            with ThreadPoolExecutor(max_workers=self._max_workers) as executor:
                futures = [executor.submit(self._process_one, folder) for folder in self._folders]
                for future in as_completed(futures):
                    if self._cancelled:
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    f_str, qimg, preset = future.result()
                    if self._cancelled:
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    done += 1
                    self.cover_ready.emit(self._request_id, f_str, qimg, preset)
                    self.progress.emit(self._request_id, done, total)

        if not self._cancelled:
            self.scan_finished.emit(self._request_id)


class FolderCoverCard(QFrame):
    clicked = Signal(str)
    doubleClicked = Signal(str)

    CARD_W = 172
    CARD_H = 262
    THUMB_W = 150
    THUMB_H = 214

    def __init__(self, folder: Path, parent=None):
        super().__init__(parent)
        self._folder_path = str(folder)
        self._folder_name = folder.name

        self.setObjectName("folderCoverCard")
        self.setProperty("active", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.CARD_W, self.CARD_H)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)

        self._lbl_img = QLabel("불러오는 중…")
        self._lbl_img.setObjectName("folderCoverThumb")
        self._lbl_img.setFixedSize(self.THUMB_W, self.THUMB_H)
        self._lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lbl_img, 0, Qt.AlignmentFlag.AlignCenter)

        self._lbl_title = QLabel()
        self._lbl_title.setObjectName("folderCoverTitle")
        self._lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        metrics = QFontMetrics(self._lbl_title.font())
        elided = metrics.elidedText(self._folder_name, Qt.TextElideMode.ElideRight, self.THUMB_W)
        self._lbl_title.setText(elided)
        self._lbl_title.setToolTip(self._folder_name)
        layout.addWidget(self._lbl_title)

        self.setToolTip(self._folder_name)

    def set_cover(self, qimage: Optional[QImage], mode: str):
        if qimage is not None and not qimage.isNull():
            pm = QPixmap.fromImage(qimage)
            self._lbl_img.setText("")
            self._lbl_img.setPixmap(_rounded_cover_pixmap(pm, self.THUMB_W, self.THUMB_H, radius=8))
        else:
            self._lbl_img.setPixmap(QPixmap())
            self._lbl_img.setText("표지 없음")
        mode_label = "만화" if mode == "manga" else "라노벨"
        self.setToolTip(f"{self._folder_name} ({mode_label})")

    def set_active(self, active: bool):
        if bool(self.property("active")) == bool(active):
            return
        self.setProperty("active", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._folder_path)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit(self._folder_path)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class FolderSelectDialog(QDialog):
    def __init__(
        self,
        download_dir: Path,
        sensitivity: str = "normal",
        adv: Optional[Dict] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._download_dir = Path(download_dir)
        self._sensitivity = sensitivity
        self._adv = dict(adv or {})
        self._worker: Optional[FolderCoverScanWorker] = None
        self._req_id = 0
        self._cards: Dict[str, FolderCoverCard] = {}
        self._ordered_paths: List[str] = []
        self._current_cols = 0
        self.selected_folder: str = ""
        self.selected_preset: Optional[Dict] = None
        self._presets: Dict[str, Dict] = {}

        self.setWindowTitle("원본 폴더 선택")
        self.resize(600, 680)
        self.setMinimumSize(420, 360)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top_bar = QHBoxLayout()
        self.lbl_status = QLabel("다운로드 폴더 목록을 불러오는 중…")
        self.lbl_status.setObjectName("galleryStatusLabel")
        top_bar.addWidget(self.lbl_status, 1)

        self.btn_direct_open = QPushButton("직접 열기")
        self.btn_direct_open.setMinimumHeight(30)
        self.btn_direct_open.clicked.connect(self._on_direct_open)
        top_bar.addWidget(self.btn_direct_open)
        root.addLayout(top_bar)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.grid_container = QWidget()
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setContentsMargins(4, 4, 4, 4)
        self.grid_layout.setHorizontalSpacing(14)
        self.grid_layout.setVerticalSpacing(14)
        self.grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.scroll_area.setWidget(self.grid_container)
        root.addWidget(self.scroll_area, 1)

        self.lbl_empty = QLabel("download 경로에 이미지 폴더가 없습니다.\n우측 상단 '직접 열기'로 폴더를 선택하세요.")
        self.lbl_empty.setObjectName("statusMute")
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setVisible(False)
        root.addWidget(self.lbl_empty, 1)

        bottom_bar = QHBoxLayout()
        bottom_bar.addStretch(1)
        self.btn_select = QPushButton("선택")
        self.btn_select.setObjectName("primaryBtn")
        self.btn_select.setMinimumWidth(96)
        self.btn_select.setMinimumHeight(34)
        self.btn_select.setEnabled(False)
        self.btn_select.clicked.connect(self.accept)
        bottom_bar.addWidget(self.btn_select)
        root.addLayout(bottom_bar)

        self._populate_folders()

    def _discover_folders(self) -> List[Path]:
        if not self._download_dir.exists() or not self._download_dir.is_dir():
            return []
        subdirs = [
            p for p in self._download_dir.iterdir()
            if p.is_dir() and list_images_in_folder(p)
        ]
        subdirs.sort(key=lambda p: natural_sort_key(p.name))
        return subdirs

    def _populate_folders(self):
        self._stop_worker()
        self._req_id += 1
        req_id = self._req_id

        folders = self._discover_folders()
        if not folders:
            self.scroll_area.setVisible(False)
            self.lbl_empty.setVisible(True)
            self.lbl_status.setText("다운로드 폴더 없음")
            return

        self.lbl_empty.setVisible(False)
        self.scroll_area.setVisible(True)
        self.lbl_status.setText(f"표지 불러오는 중… (0 / {len(folders)})")

        for folder in folders:
            key = str(folder)
            card = FolderCoverCard(folder, self.grid_container)
            card.clicked.connect(self._on_card_clicked)
            card.doubleClicked.connect(self._on_card_double_clicked)
            self._cards[key] = card
            self._ordered_paths.append(key)

        self._relayout_grid(force=True)

        worker = FolderCoverScanWorker(
            req_id,
            folders,
            sensitivity=self._sensitivity,
            adv=self._adv,
            max_workers=int(self._adv.get("preview_workers", 1)),
            parent=self,
        )
        worker.cover_ready.connect(self._on_cover_ready)
        worker.progress.connect(self._on_scan_progress)
        worker.scan_finished.connect(self._on_scan_finished)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _on_cover_ready(self, req_id: int, folder_str: str, qimage, preset):
        if req_id != self._req_id:
            return
        preset_dict = dict(preset or {})
        self._presets[folder_str] = preset_dict
        mode = str(preset_dict.get("mode", "novel"))
        card = self._cards.get(folder_str)
        if card is not None and isValid(card):
            card.set_cover(qimage, mode)

    def _on_scan_progress(self, req_id: int, done: int, total: int):
        if req_id != self._req_id:
            return
        self.lbl_status.setText(f"표지 불러오는 중… ({done} / {total})")

    def _on_scan_finished(self, req_id: int):
        if req_id != self._req_id:
            return
        self._worker = None
        self.lbl_status.setText(f"총 {len(self._ordered_paths)}개 폴더")

    def _on_card_clicked(self, folder_str: str):
        self.selected_folder = folder_str
        self.selected_preset = self._presets.get(folder_str)
        for key, card in self._cards.items():
            card.set_active(key == folder_str)
        self.btn_select.setEnabled(True)

    def _on_card_double_clicked(self, folder_str: str):
        self._on_card_clicked(folder_str)
        self.accept()

    def _on_direct_open(self):
        start_dir = str(self._download_dir) if self._download_dir.exists() else ""
        folder = QFileDialog.getExistingDirectory(self, "원본 폴더 선택", start_dir)
        if folder:
            self.selected_folder = folder
            self.selected_preset = self._presets.get(folder)
            self.accept()

    def _calc_cols(self) -> int:
        vw = self.scroll_area.viewport().width()
        if vw <= 0:
            vw = self.width() - 44
        step = FolderCoverCard.CARD_W + self.grid_layout.horizontalSpacing()
        return max(1, (vw + self.grid_layout.horizontalSpacing() - 8) // step)

    def _relayout_grid(self, force: bool = False):
        cols = self._calc_cols()
        if not force and cols == self._current_cols:
            return
        self._current_cols = cols
        for idx, key in enumerate(self._ordered_paths):
            card = self._cards.get(key)
            if card is not None:
                self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_grid(force=False)

    def _stop_worker(self):
        if self._worker is not None:
            if isValid(self._worker):
                self._worker.cancel()
                self._worker.quit()
                self._worker.wait()
            self._worker = None

    def accept(self):
        self._stop_worker()
        super().accept()

    def reject(self):
        self._stop_worker()
        super().reject()

    def closeEvent(self, event):
        self._stop_worker()
        super().closeEvent(event)
