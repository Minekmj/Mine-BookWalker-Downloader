from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget


class CoverCropCanvas(QWidget):
    _CORNER_HIT_RADIUS = 12.0
    _EDGE_HIT_MARGIN = 8.0
    _MIN_SIZE = 10.0

    def __init__(self, image: Image.Image, parent=None, initial_rect=None):
        super().__init__(parent)
        rgb = image.convert("RGB")
        data = rgb.tobytes("raw", "RGB")
        qimage = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
        self.pixmap = QPixmap.fromImage(qimage.copy())
        self.image_rect = QRectF()
        self.selection = QRectF()
        self._norm_rect = None
        if initial_rect and len(initial_rect) == 4:
            x, y, w, h = [float(v) for v in initial_rect]
            if w > 0.0 and h > 0.0:
                x1 = max(0.0, min(1.0, x))
                y1 = max(0.0, min(1.0, y))
                x2 = max(x1, min(1.0, x + w))
                y2 = max(y1, min(1.0, y + h))
                if x2 - x1 > 0.01 and y2 - y1 > 0.01:
                    self._norm_rect = (x1, y1, x2 - x1, y2 - y1)
        self._drag_mode = None
        self.drag_start = None
        self._drag_origin_rect = QRectF()
        self.setMinimumSize(520, 560)
        self.setMouseTracking(True)

    def _fit_rect(self):
        if self.pixmap.isNull():
            return QRectF()
        available = self.rect().adjusted(12, 12, -12, -12)
        scale = min(available.width() / self.pixmap.width(), available.height() / self.pixmap.height())
        width = self.pixmap.width() * scale
        height = self.pixmap.height() * scale
        return QRectF(available.center().x() - width / 2, available.center().y() - height / 2, width, height)

    def _sync_selection_from_norm(self):
        if self._norm_rect is None or self.image_rect.isEmpty():
            return
        x, y, w, h = self._norm_rect
        self.selection = QRectF(
            self.image_rect.left() + x * self.image_rect.width(),
            self.image_rect.top() + y * self.image_rect.height(),
            w * self.image_rect.width(),
            h * self.image_rect.height(),
        ).intersected(self.image_rect)

    def _save_norm_from_selection(self):
        self._norm_rect = self.normalized_rect()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.image_rect = self._fit_rect()
        if self._norm_rect is not None and not self.image_rect.isEmpty():
            self._sync_selection_from_norm()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#20242b"))
        new_rect = self._fit_rect()
        if new_rect != self.image_rect:
            self.image_rect = new_rect
            if self._norm_rect is not None and not self.image_rect.isEmpty():
                self._sync_selection_from_norm()
        if self.pixmap.isNull() or self.image_rect.isEmpty():
            return
        painter.drawPixmap(self.image_rect.toRect(), self.pixmap)
        if self.selection.isEmpty():
            painter.setPen(QColor("white"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter, "드래그해서 표지로 사용할 영역을 선택하세요")
            return
        selected = self.selection.intersected(self.image_rect)
        shade = QColor(0, 0, 0, 130)
        painter.fillRect(QRectF(self.image_rect.left(), self.image_rect.top(), self.image_rect.width(), max(0, selected.top() - self.image_rect.top())), shade)
        painter.fillRect(QRectF(self.image_rect.left(), selected.bottom(), self.image_rect.width(), max(0, self.image_rect.bottom() - selected.bottom())), shade)
        painter.fillRect(QRectF(self.image_rect.left(), selected.top(), max(0, selected.left() - self.image_rect.left()), selected.height()), shade)
        painter.fillRect(QRectF(selected.right(), selected.top(), max(0, self.image_rect.right() - selected.right()), selected.height()), shade)
        painter.setPen(QPen(QColor("#facc15"), 2))
        painter.drawRect(selected)

        handle_fill = QColor("#facc15")
        handle_border = QPen(QColor("#181b20"), 1.5)
        painter.setPen(handle_border)
        painter.setBrush(handle_fill)
        c_size = 9.0
        half_c = c_size / 2.0
        for pt in (
            selected.topLeft(),
            selected.topRight(),
            selected.bottomLeft(),
            selected.bottomRight(),
        ):
            painter.drawRect(QRectF(pt.x() - half_c, pt.y() - half_c, c_size, c_size))

        e_size = 7.0
        half_e = e_size / 2.0
        cx = (selected.left() + selected.right()) / 2.0
        cy = (selected.top() + selected.bottom()) / 2.0
        for pt in (
            QPointF(cx, selected.top()),
            QPointF(cx, selected.bottom()),
            QPointF(selected.left(), cy),
            QPointF(selected.right(), cy),
        ):
            painter.drawRect(QRectF(pt.x() - half_e, pt.y() - half_e, e_size, e_size))

    def _clamp(self, point: QPointF):
        return QPointF(
            max(self.image_rect.left(), min(self.image_rect.right(), point.x())),
            max(self.image_rect.top(), min(self.image_rect.bottom(), point.y())),
        )

    def _hit_test(self, pos: QPointF):
        if self.selection.isEmpty():
            return "new" if self.image_rect.contains(pos) else None
        s = self.selection.intersected(self.image_rect)
        if s.isEmpty() or s.width() < 2 or s.height() < 2:
            return "new" if self.image_rect.contains(pos) else None

        corners = (
            ("tl", s.topLeft()),
            ("tr", s.topRight()),
            ("bl", s.bottomLeft()),
            ("br", s.bottomRight()),
        )
        for name, pt in corners:
            if abs(pos.x() - pt.x()) <= self._CORNER_HIT_RADIUS and abs(pos.y() - pt.y()) <= self._CORNER_HIT_RADIUS:
                return name

        m = self._EDGE_HIT_MARGIN
        if s.left() - m <= pos.x() <= s.right() + m:
            if abs(pos.y() - s.top()) <= m:
                return "t"
            if abs(pos.y() - s.bottom()) <= m:
                return "b"
        if s.top() - m <= pos.y() <= s.bottom() + m:
            if abs(pos.x() - s.left()) <= m:
                return "l"
            if abs(pos.x() - s.right()) <= m:
                return "r"

        if s.contains(pos):
            return "move"
        if self.image_rect.contains(pos):
            return "new"
        return None

    def _cursor_for_mode(self, mode):
        if mode in ("tl", "br"):
            return Qt.CursorShape.SizeFDiagCursor
        if mode in ("tr", "bl"):
            return Qt.CursorShape.SizeBDiagCursor
        if mode in ("t", "b"):
            return Qt.CursorShape.SizeVerCursor
        if mode in ("l", "r"):
            return Qt.CursorShape.SizeHorCursor
        if mode == "move":
            return Qt.CursorShape.SizeAllCursor
        if mode == "new":
            return Qt.CursorShape.CrossCursor
        return Qt.CursorShape.ArrowCursor

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            mode = self._hit_test(pos)
            if mode is not None:
                self._drag_mode = mode
                self.drag_start = self._clamp(pos)
                self._drag_origin_rect = QRectF(self.selection.intersected(self.image_rect))
                if mode == "new":
                    self.selection = QRectF(self.drag_start, self.drag_start)
                    self._norm_rect = None
                self.setCursor(self._cursor_for_mode(mode))
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._drag_mode is not None and self.drag_start is not None:
            cur = self._clamp(pos)
            mode = self._drag_mode
            if mode == "new":
                self.selection = QRectF(self.drag_start, cur).normalized().intersected(self.image_rect)
            elif mode == "move":
                dx = cur.x() - self.drag_start.x()
                dy = cur.y() - self.drag_start.y()
                r = QRectF(self._drag_origin_rect)
                dx = max(self.image_rect.left() - r.left(), min(self.image_rect.right() - r.right(), dx))
                dy = max(self.image_rect.top() - r.top(), min(self.image_rect.bottom() - r.bottom(), dy))
                r.translate(dx, dy)
                self.selection = r
            else:
                r = QRectF(self._drag_origin_rect)
                min_s = min(self._MIN_SIZE, self.image_rect.width(), self.image_rect.height())
                left, top, right, bottom = r.left(), r.top(), r.right(), r.bottom()
                if "l" in mode:
                    left = max(self.image_rect.left(), min(right - min_s, cur.x()))
                if "r" in mode:
                    right = min(self.image_rect.right(), max(left + min_s, cur.x()))
                if "t" in mode:
                    top = max(self.image_rect.top(), min(bottom - min_s, cur.y()))
                if "b" in mode:
                    bottom = min(self.image_rect.bottom(), max(top + min_s, cur.y()))
                self.selection = QRectF(QPointF(left, top), QPointF(right, bottom))
            self._save_norm_from_selection()
            self.update()
            event.accept()
            return

        hover_mode = self._hit_test(pos)
        self.setCursor(self._cursor_for_mode(hover_mode))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_mode is not None and event.button() == Qt.MouseButton.LeftButton:
            self._save_norm_from_selection()
            self._drag_mode = None
            self.drag_start = None
            hover_mode = self._hit_test(event.position())
            self.setCursor(self._cursor_for_mode(hover_mode))
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def normalized_rect(self):
        selected = self.selection.intersected(self.image_rect)
        if selected.isEmpty() or self.image_rect.isEmpty() or selected.width() < 10 or selected.height() < 10:
            return None
        return (
            (selected.left() - self.image_rect.left()) / self.image_rect.width(),
            (selected.top() - self.image_rect.top()) / self.image_rect.height(),
            selected.width() / self.image_rect.width(),
            selected.height() / self.image_rect.height(),
        )


class CoverCropDialog(QDialog):
    def __init__(self, image: Image.Image, parent=None, initial_rect=None):
        super().__init__(parent)
        self.setWindowTitle("첫 장 표지 영역 자르기")
        self.resize(720, 780)
        self.selected_rect = None
        layout = QVBoxLayout(self)
        label = QLabel("첫 번째 이미지에서 표지로 사용할 부분만 드래그해 선택")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.canvas = CoverCropCanvas(image, self, initial_rect=initial_rect)
        layout.addWidget(self.canvas, 1)
        buttons = QHBoxLayout()
        self.btn_full = QPushButton("전체 이미지 사용")
        self.btn_cancel = QPushButton("취소")
        self.btn_apply = QPushButton("선택 영역 적용")
        self.btn_full.clicked.connect(self._use_full)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_apply.clicked.connect(self._apply_selection)
        buttons.addWidget(self.btn_full)
        buttons.addStretch()
        buttons.addWidget(self.btn_cancel)
        buttons.addWidget(self.btn_apply)
        layout.addLayout(buttons)

    def _use_full(self):
        self.selected_rect = (0.0, 0.0, 1.0, 1.0)
        self.accept()

    def _apply_selection(self):
        rect = self.canvas.normalized_rect()
        if rect is None:
            QMessageBox.warning(self, "영역 선택 필요", "이미지 위에서 표지 영역을 드래그하세요.")
            return
        self.selected_rect = rect
        self.accept()
