from difflib import SequenceMatcher
from pathlib import Path
import re
import shutil
from typing import Dict, List

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QPropertyAnimation, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor, QTransform
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.line_number_edit import LineNumberPlainTextEdit
from ui.widgets.log_box import ColorLogBox
from ui.widgets.vertical_text_view import VerticalTextView

_TITLE_BIC_TAG_RE = re.compile(r"<(title|bic)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_INNER_TAG_RE = re.compile(r"</?[^>]+>")

_STATUS_COLORS = {
    "대기": "#8e92a4",
    "진행중": "#60a5fa",
    "재시도 대기": "#facc15",
    "건너뜀": "#8e92a4",
    "에러": "#fb923c",
    "실패": "#f87171",
}


def _derive_stage_name(stage_hint: str, log_line: str) -> str:
    txt = str(log_line or "")
    if "직접 수정" in txt:
        return "직접 수정"
    if "재시도 검수" in txt:
        return "재시도 검수"
    if "줄 수 불일치" in txt:
        return "줄 수 재OCR"
    if "OCR 재시도" in txt:
        return "OCR 재시도"
    if "plus 위치" in txt:
        return "plus 위치 재확인"
    if "최종 구조 검수" in txt:
        return "최종 구조 검수"
    if "title 병합" in txt or "목차" in txt or "구분자" in txt or "전환기호" in txt:
        return "목차·제목 조정"
    if stage_hint:
        cleaned = re.sub(r"^\d+/\d+\s*", "", str(stage_hint)).strip()
        cleaned = re.sub(r"\s*\(\d+/\d+\)\s*$", "", cleaned).strip()
        m = re.search(r"최종 내용 검수\s*(\d+)/\d+", cleaned)
        if m:
            return f"내용 검수 {m.group(1)}차"
        if cleaned:
            return cleaned
    if "Gemini 수정 반영" in txt:
        return "내용 검수"
    return "수정"


class _SmoothWheelFilter(QObject):
    def __init__(self, scroll_widget, parent=None):
        super().__init__(parent or scroll_widget)
        self._widget = scroll_widget
        self._target = 0
        self._anim = QPropertyAnimation(scroll_widget.verticalScrollBar(), b"value", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        scroll_widget.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and obj is self._widget.viewport():
            delta = event.angleDelta().y()
            if delta == 0:
                return False
            bar = self._widget.verticalScrollBar()
            cur = self._target if self._anim.state() == QPropertyAnimation.State.Running else bar.value()
            if isinstance(self._widget, (QPlainTextEdit, QListWidget)) or bar.singleStep() <= 4:
                step = -int(round((delta / 120.0) * 3))
                if step == 0:
                    step = -1 if delta > 0 else 1
            else:
                step = -int(round((delta / 120.0) * 90))
            nxt = max(bar.minimum(), min(bar.maximum(), cur + step))
            self._target = nxt
            self._anim.stop()
            self._anim.setStartValue(bar.value())
            self._anim.setEndValue(nxt)
            self._anim.start()
            return True
        return super().eventFilter(obj, event)


def _clean_reason_line(line: str) -> str:
    txt = str(line or "").strip()
    for prefix in (
        "[Gemini 수정 반영]",
        "[페이지 체크 재검수 반영]",
        "[Gemini 검수 의견]",
        "[최종 구조 검수 자동 수정]",
        "[최종 구조 검수 줄 수정]",
        "[최종 구조 검수 제목 수정]",
    ):
        if txt.startswith(prefix):
            txt = txt[len(prefix):].strip()
            break
    txt = re.sub(r"^p\d+\s*:\s*", "", txt)
    return txt.strip()


class _ZoomableImageView(QGraphicsView):
    def __init__(self, parent=None, on_zoom_changed=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pix_item = QGraphicsPixmapItem()
        self._scene.addItem(self._pix_item)
        self._zoom = 1.0
        self._fitted = True
        self._on_zoom_changed = on_zoom_changed
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def set_pixmap(self, pm: QPixmap):
        self._pix_item.setPixmap(pm)
        self._scene.setSceneRect(self._pix_item.boundingRect())
        self.fit_to_view()

    def fit_to_view(self):
        if self._pix_item.pixmap().isNull():
            return
        self._fitted = True
        self.resetTransform()
        self.fitInView(self._pix_item, Qt.AspectRatioMode.KeepAspectRatio)
        self.centerOn(self._pix_item)
        self._zoom = self.transform().m11()
        self._notify_zoom()

    def reset_actual_size(self):
        if self._pix_item.pixmap().isNull():
            return
        self._fitted = False
        self.resetTransform()
        self.centerOn(self._pix_item)
        self._zoom = 1.0
        self._notify_zoom()

    def zoom_by(self, factor: float, anchor_mouse: bool = False):
        if self._pix_item.pixmap().isNull():
            return
        new_zoom = self._zoom * factor
        if factor < 1.0 and new_zoom < 0.02:
            return
        if factor > 1.0 and new_zoom > 10.0:
            return
        self._fitted = False
        self.setTransformationAnchor(
            QGraphicsView.ViewportAnchor.AnchorUnderMouse
            if anchor_mouse
            else QGraphicsView.ViewportAnchor.AnchorViewCenter
        )
        self.scale(factor, factor)
        self._zoom = self.transform().m11()
        self._notify_zoom()

    def _notify_zoom(self):
        if self._on_zoom_changed:
            self._on_zoom_changed(self._zoom)

    def wheelEvent(self, event):
        if self._pix_item.pixmap().isNull():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta > 0:
            self.zoom_by(1.15, anchor_mouse=True)
        elif delta < 0:
            self.zoom_by(1.0 / 1.15, anchor_mouse=True)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.fit_to_view()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fitted and not self._pix_item.pixmap().isNull():
            self.fit_to_view()


class _DiffTextEdit(LineNumberPlainTextEdit):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._box_ranges = []
        self._on_scroll_cb = None
        self.verticalScrollBar().valueChanged.connect(self._handle_scroll)
        self.horizontalScrollBar().valueChanged.connect(self._handle_scroll)

    def _handle_scroll(self, *_):
        self.viewport().update()
        if self._on_scroll_cb:
            self._on_scroll_cb()

    def set_box_ranges(self, ranges):
        self._box_ranges = list(ranges or [])
        self.viewport().update()

    def line_y_center_in(self, line_no_1based: int, target_widget):
        doc = self.document()
        blk = doc.findBlockByNumber(max(0, line_no_1based - 1))
        if not blk.isValid():
            return None
        cur = QTextCursor(blk)
        r = self.cursorRect(cur)
        pt = self.viewport().mapTo(target_widget, r.center())
        return QPointF(pt)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._box_ranges:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        doc = self.document()
        vp_rect = self.viewport().rect()
        offset = self.contentOffset()
        for start_p, end_p, color in self._box_ranges:
            if start_p >= end_p:
                continue
            painter.setPen(QPen(color, 1.8))
            
            segments = []
            blk = doc.findBlock(start_p)
            while blk.isValid() and blk.position() < end_p:
                b_start = blk.position()
                b_len = blk.length()
                layout = blk.layout()
                if layout is None:
                    blk = blk.next()
                    continue
                b_pos = self.blockBoundingGeometry(blk).translated(offset).topLeft()
                local_s = max(0, start_p - b_start)
                local_e = min(max(0, b_len - 1), end_p - b_start)
                for li in range(layout.lineCount()):
                    tl = layout.lineAt(li)
                    tl_s = tl.textStart()
                    tl_e = tl_s + tl.textLength()
                    seg_s = max(local_s, tl_s)
                    seg_e = min(local_e, tl_e)
                    if seg_s < seg_e or (local_s == tl_s and tl.textLength() == 0 and start_p <= b_start < end_p):
                        x1 = b_pos.x() + tl.cursorToX(seg_s)[0]
                        x2 = b_pos.x() + tl.cursorToX(seg_e)[0]
                        y1 = b_pos.y() + tl.y() + 1
                        y2 = b_pos.y() + tl.y() + tl.height() - 1
                        if y2 >= 0 and y1 <= vp_rect.height():
                            segments.append((x1, y1, max(x1 + 4, x2), y2))
                blk = blk.next()
            n_seg = len(segments)
            for idx_s, (x1, y1, x2, y2) in enumerate(segments):
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y1))
                painter.drawLine(QPointF(x1, y2), QPointF(x2, y2))
                if idx_s == 0:
                    painter.drawLine(QPointF(x1, y1), QPointF(x1, y2))
                if idx_s == n_seg - 1:
                    painter.drawLine(QPointF(x2, y1), QPointF(x2, y2))
        painter.end()


class _ConnectorOverlay(QWidget):
    def __init__(self, parent, edit_old: _DiffTextEdit, edit_new: _DiffTextEdit):
        super().__init__(parent)
        self.edit_old = edit_old
        self.edit_new = edit_new
        self._pairs = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_pairs(self, pairs):
        self._pairs = list(pairs or [])
        self.update()

    def paintEvent(self, event):
        if not self._pairs or not self.edit_old.isVisible() or not self.edit_new.isVisible():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor("#3b82f6"), 2.0))
        old_right = self.edit_old.viewport().mapTo(self, self.edit_old.viewport().rect().topRight()).x()
        new_left = self.edit_new.viewport().mapTo(self, self.edit_new.viewport().rect().topLeft()).x()
        for l_old, l_new in self._pairs:
            p1 = self.edit_old.line_y_center_in(l_old, self)
            p2 = self.edit_new.line_y_center_in(l_new, self)
            if p1 is None or p2 is None:
                continue
            start_pt = QPointF(old_right, p1.y())
            end_pt = QPointF(new_left, p2.y())
            painter.drawLine(start_pt, end_pt)
            painter.drawEllipse(start_pt, 3.0, 3.0)
            painter.drawEllipse(end_pt, 3.0, 3.0)
        painter.end()


class _PageCompareDialog(QDialog):
    retryRequested = Signal(int)
    editApplied = Signal(int, str)

    def __init__(
        self,
        page_no: int,
        image_path: str,
        initial_text: str,
        current_text: str,
        logs: List[str],
        parent=None,
        commands: List = None,
        page_label: str = "",
        history: List[dict] = None,
        is_running: bool = False,
        is_illustration: bool = False,
        retry_queued: bool = False,
    ):
        super().__init__(parent)
        disp_label = page_label or str(page_no)
        self._page_no = int(page_no)
        self._page_label = disp_label
        self._is_running = bool(is_running)
        self._is_illustration = bool(is_illustration)
        self._retry_queued = bool(retry_queued)
        self._initial_text = (initial_text or "").replace("\r\n", "\n")
        self._current_text = (current_text or "").replace("\r\n", "\n")
        self._all_commands = list(commands or [])
        self._history = list(history or [])
        self.setWindowTitle(f"페이지 {disp_label} 비교")
        self.resize(1200, 760)
        self._image_path = image_path
        self._old_highlights = []
        self._new_highlights = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        ctrl_row = QHBoxLayout()
        self.chk_rotate_ccw = QCheckBox("이미지 -90° 회전")
        self.chk_rotate_ccw.toggled.connect(self._render_image)
        self.chk_vertical_text = QCheckBox("글자 세로쓰기 (일본어)")
        self.chk_vertical_text.toggled.connect(self._toggle_vertical_text)
        ctrl_row.addWidget(self.chk_rotate_ccw)
        ctrl_row.addWidget(self.chk_vertical_text)
        ctrl_row.addSpacing(12)
        ctrl_row.addWidget(QLabel("단계:"))
        self.combo_stage = QComboBox()
        self.combo_stage.setMinimumWidth(220)
        self.combo_stage.addItem("전체 (초기 OCR → 최종)", -1)
        for idx_h, h_item in enumerate(self._history):
            self.combo_stage.addItem(f"{idx_h + 1}. {h_item.get('stage', '수정')}", idx_h)
        self.combo_stage.currentIndexChanged.connect(self._on_stage_changed)
        ctrl_row.addWidget(self.combo_stage)
        ctrl_row.addStretch()
        root.addLayout(ctrl_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)
        root.addWidget(splitter, 1)

        img_box = QGroupBox("페이지 이미지")
        img_lay = QVBoxLayout(img_box)
        img_lay.setContentsMargins(12, 16, 12, 12)
        img_lay.setSpacing(6)
        zoom_row = QHBoxLayout()
        zoom_row.setSpacing(4)
        btn_style = "padding: 2px 8px;"
        btn_zoom_out = QPushButton("-")
        btn_zoom_out.setFixedSize(28, 24)
        btn_zoom_out.setStyleSheet(btn_style)
        btn_zoom_in = QPushButton("+")
        btn_zoom_in.setFixedSize(28, 24)
        btn_zoom_in.setStyleSheet(btn_style)
        btn_zoom_100 = QPushButton("100%")
        btn_zoom_100.setFixedHeight(24)
        btn_zoom_100.setStyleSheet(btn_style)
        btn_zoom_fit = QPushButton("맞춤")
        btn_zoom_fit.setFixedHeight(24)
        btn_zoom_fit.setStyleSheet(btn_style)
        self.lbl_zoom = QLabel("100%")
        self.lbl_zoom.setMinimumWidth(42)
        zoom_row.addWidget(btn_zoom_out)
        zoom_row.addWidget(btn_zoom_in)
        zoom_row.addWidget(btn_zoom_100)
        zoom_row.addWidget(btn_zoom_fit)
        zoom_row.addWidget(self.lbl_zoom)
        zoom_row.addStretch()
        img_lay.addLayout(zoom_row)

        self.img_view = _ZoomableImageView(
            self,
            on_zoom_changed=lambda z: self.lbl_zoom.setText(f"{int(round(z * 100))}%"),
        )
        self.lbl_img_err = QLabel("이미지를 불러올 수 없습니다.")
        self.lbl_img_err.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_img_err.hide()
        btn_zoom_out.clicked.connect(lambda: self.img_view.zoom_by(1.0 / 1.2))
        btn_zoom_in.clicked.connect(lambda: self.img_view.zoom_by(1.2))
        btn_zoom_100.clicked.connect(self.img_view.reset_actual_size)
        btn_zoom_fit.clicked.connect(self.img_view.fit_to_view)
        img_lay.addWidget(self.img_view, 1)
        img_lay.addWidget(self.lbl_img_err, 1)
        self._render_image()

        old_text = (initial_text or "").replace("\r\n", "\n")
        new_text = (current_text or "").replace("\r\n", "\n")

        self._logs = list(logs or [])
        self._commands = list(commands or [])
        self._splitter = splitter
        old_box = QGroupBox("초기 OCR 텍스트")
        old_lay = QVBoxLayout(old_box)
        old_lay.setContentsMargins(12, 16, 12, 12)
        self.old_stack = QStackedWidget()
        self.edit_old = _DiffTextEdit(old_text or "(없음)")
        self.edit_old.setReadOnly(True)
        _SmoothWheelFilter(self.edit_old, self)
        self.vert_old = VerticalTextView()
        self.old_stack.addWidget(self.edit_old)
        self.old_stack.addWidget(self.vert_old)
        old_lay.addWidget(self.old_stack)

        new_box = QGroupBox("현재(수정 후) 텍스트")
        new_lay = QVBoxLayout(new_box)
        new_lay.setContentsMargins(12, 16, 12, 12)
        self.new_stack = QStackedWidget()
        self.edit_new = _DiffTextEdit(new_text or "(없음)")
        self.edit_new.setReadOnly(self._is_running or self._is_illustration)
        self.edit_new.textChanged.connect(self._on_new_text_changed)
        _SmoothWheelFilter(self.edit_new, self)
        self.vert_new = VerticalTextView()
        self.new_stack.addWidget(self.edit_new)
        self.new_stack.addWidget(self.vert_new)
        new_lay.addWidget(self.new_stack)

        splitter.addWidget(img_box)
        splitter.addWidget(old_box)
        splitter.addWidget(new_box)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([380, 410, 410])

        self._connector = _ConnectorOverlay(self, self.edit_old, self.edit_new)
        self.edit_old._on_scroll_cb = self._connector.update
        self.edit_new._on_scroll_cb = self._connector.update
        splitter.splitterMoved.connect(lambda *_: self._connector.update())

        if old_text and new_text:
            self._apply_diff_highlights(old_text, new_text)

        if logs:
            log_box = QGroupBox("변경 / 오류 로그")
            log_lay = QVBoxLayout(log_box)
            log_lay.setContentsMargins(12, 16, 12, 12)
            ed_log = QPlainTextEdit("\n".join(logs))
            ed_log.setReadOnly(True)
            ed_log.setMaximumHeight(110)
            _SmoothWheelFilter(ed_log, self)
            log_lay.addWidget(ed_log)
            root.addWidget(log_box)

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self.lbl_action_status = QLabel("")
        self.lbl_action_status.setStyleSheet("color:#86efac; font-size:12px;")
        bottom_row.addWidget(self.lbl_action_status)
        bottom_row.addStretch(1)

        self.btn_retry = QPushButton("재시도 예약됨" if self._retry_queued else "다시시도")
        self.btn_retry.setEnabled(self._is_running and not self._is_illustration and not self._retry_queued)
        if not self._is_running:
            self.btn_retry.setToolTip("변환 진행 중에만 예약할 수 있습니다.")
        self.btn_retry.clicked.connect(self._on_retry_clicked)
        bottom_row.addWidget(self.btn_retry)

        self.btn_edit = QPushButton("수정하기")
        self.btn_edit.setObjectName("primaryBtn")
        self.btn_edit.setEnabled((not self._is_running) and (not self._is_illustration))
        if self._is_running:
            self.btn_edit.setToolTip("모든 작업이 완료된 후 사용할 수 있습니다.")
        self.btn_edit.clicked.connect(self._on_edit_clicked)
        bottom_row.addWidget(self.btn_edit)

        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        bottom_row.addWidget(btn_close)
        root.addLayout(bottom_row)


    def _on_stage_changed(self, _idx: int):
        data = self.combo_stage.currentData()
        if data is None or int(data) < 0:
            old_t = self._initial_text
            new_t = self._current_text
            cmds = self._all_commands
            can_edit = (not self._is_running) and (not self._is_illustration)
        else:
            h_item = self._history[int(data)]
            old_t = str(h_item.get("before", "") or "").replace("\r\n", "\n")
            new_t = str(h_item.get("after", "") or "").replace("\r\n", "\n")
            cmds = list(h_item.get("commands") or [])
            can_edit = (not self._is_running) and (not self._is_illustration)
        self._commands = cmds
        self.edit_old.setPlainText(old_t or "(없음)")
        self.edit_new.setPlainText(new_t or "(없음)")
        self.edit_new.setReadOnly(not can_edit)
        if old_t and new_t:
            self._apply_diff_highlights(old_t, new_t)
        else:
            self.edit_old.setExtraSelections([])
            self.edit_new.setExtraSelections([])
            self.edit_old.set_box_ranges([])
            self.edit_new.set_box_ranges([])
            if hasattr(self, "_connector"):
                self._connector.set_pairs([])
        if self.chk_vertical_text.isChecked():
            self.vert_old.set_text(self.edit_old.toPlainText(), self._old_highlights)
            self.vert_new.set_text(self.edit_new.toPlainText(), self._new_highlights)

    def _on_retry_clicked(self):
        if not self._is_running or self._is_illustration or self._retry_queued:
            return
        self._retry_queued = True
        self.btn_retry.setText("재시도 예약됨")
        self.btn_retry.setEnabled(False)
        self.lbl_action_status.setText("현재 작업이 끝나면 재시도 목록에서 실행됩니다.")
        self.retryRequested.emit(self._page_no)

    def set_running(self, running: bool):
        self._is_running = bool(running)
        can_edit = (not self._is_running) and (not self._is_illustration)
        self.edit_new.setReadOnly(not can_edit)
        self.btn_edit.setEnabled(can_edit)
        self.btn_edit.setToolTip("모든 작업이 완료된 후 사용할 수 있습니다." if self._is_running else "")
        self.btn_retry.setEnabled(self._is_running and (not self._is_illustration) and (not self._retry_queued))
        if not self._is_running:
            self.btn_retry.setToolTip("변환 진행 중에만 예약할 수 있습니다.")
        else:
            self.btn_retry.setToolTip("")

    def _on_new_text_changed(self):
        if not hasattr(self, "btn_edit") or self._is_running or self._is_illustration:
            return
        cur = self.edit_new.toPlainText()
        if cur == "(없음)":
            cur = ""
        if cur != self._current_text:
            self.btn_edit.setText("수정 반영")
        else:
            self.btn_edit.setText("수정하기")

    def _on_edit_clicked(self):
        if self._is_running or self._is_illustration:
            return
        if self.chk_vertical_text.isChecked():
            self.chk_vertical_text.setChecked(False)
            self.edit_new.setReadOnly(False)
            self.edit_new.setFocus()
            self.btn_edit.setText("수정 반영")
            self.lbl_action_status.setText("가로 편집 모드로 전환했습니다. 텍스트 수정 후 '수정 반영'을 누르세요.")
            return
        self.edit_new.setReadOnly(False)
        edited = self.edit_new.toPlainText()
        if edited == "(없음)":
            edited = ""
        if edited == self._current_text:
            self.edit_new.setFocus()
            self.btn_edit.setText("수정 반영")
            self.lbl_action_status.setText("우측 텍스트를 직접 수정한 뒤 '수정 반영'을 누르세요.")
            return
        self._history.append({
            "stage": "직접 수정",
            "before": self._current_text,
            "after": edited,
            "commands": [],
            "log": "사용자 직접 수정 반영",
        })
        self._current_text = edited
        self.combo_stage.blockSignals(True)
        self.combo_stage.addItem(f"{len(self._history)}. 직접 수정", len(self._history) - 1)
        self.combo_stage.setCurrentIndex(0)
        self.combo_stage.blockSignals(False)
        self._commands = self._all_commands
        self.edit_old.setPlainText(self._initial_text or "(없음)")
        if self._initial_text and self._current_text:
            self._apply_diff_highlights(self._initial_text, self._current_text)
        self.btn_edit.setText("수정하기")
        self.lbl_action_status.setText("수정 사항이 백업 및 EPUB에 즉시 반영되었습니다.")
        self.editApplied.emit(self._page_no, edited)

    def _render_image(self):
        if self._image_path and Path(self._image_path).is_file():
            pm = QPixmap(self._image_path)
            if not pm.isNull():
                if self.chk_rotate_ccw.isChecked():
                    pm = pm.transformed(QTransform().rotate(-90), Qt.TransformationMode.SmoothTransformation)
                self.lbl_img_err.hide()
                self.img_view.show()
                self.img_view.set_pixmap(pm)
                return
        self.img_view.hide()
        self.lbl_img_err.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_connector"):
            self._connector.setGeometry(self._connector.parentWidget().rect())
            self._connector.raise_()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "img_view") and self.img_view.isVisible() and self.img_view._fitted:
            self.img_view.fit_to_view()
        if hasattr(self, "_connector"):
            self._connector.setGeometry(self._connector.parentWidget().rect())
            self._connector.raise_()

    def _toggle_vertical_text(self, checked: bool):
        if checked:
            old_t = self.edit_old.toPlainText()
            new_t = self.edit_new.toPlainText()
            self._apply_diff_highlights(old_t, new_t)
            self.vert_old.set_text(old_t, self._old_highlights)
            self.vert_new.set_text(new_t, self._new_highlights)
            self.old_stack.setCurrentWidget(self.vert_old)
            self.new_stack.setCurrentWidget(self.vert_new)
            if hasattr(self, "_connector"):
                self._connector.hide()
        else:
            self.old_stack.setCurrentWidget(self.edit_old)
            self.new_stack.setCurrentWidget(self.edit_new)
            if hasattr(self, "_connector"):
                self._connector.show()
                self._connector.update()

    def _apply_diff_highlights(self, old_text: str, new_text: str):
        del_fg, del_bg = QColor("#f87171"), QColor(239, 68, 68, 45)
        add_fg, add_bg = QColor("#86efac"), QColor(34, 197, 94, 70)
        rep_fg, rep_bg = QColor("#fde047"), QColor(250, 204, 21, 35)
        chg_fg, chg_bg = QColor("#93c5fd"), QColor(59, 130, 246, 65)

        del_fmt = QTextCharFormat()
        del_fmt.setForeground(del_fg)
        del_fmt.setBackground(del_bg)
        del_fmt.setFontStrikeOut(True)
        del_fmt.setFontWeight(QFont.Weight.Bold)

        add_fmt = QTextCharFormat()
        add_fmt.setForeground(add_fg)
        add_fmt.setBackground(add_bg)
        add_fmt.setFontWeight(QFont.Weight.Bold)

        rep_fmt = QTextCharFormat()
        rep_fmt.setForeground(rep_fg)
        rep_fmt.setBackground(rep_bg)
        rep_fmt.setFontWeight(QFont.Weight.Bold)

        chg_fmt = QTextCharFormat()
        chg_fmt.setForeground(chg_fg)
        chg_fmt.setBackground(chg_bg)
        chg_fmt.setFontWeight(QFont.Weight.Bold)

        old_selections = []
        new_selections = []
        old_boxes = []
        new_boxes = []
        change_pairs = []
        self._old_highlights = []
        self._new_highlights = []

        def _add_sel(editor, selections, hl_list, s_pos, e_pos, fmt, fg, bg):
            if s_pos < 0 or e_pos <= s_pos:
                return
            sel = QTextEdit.ExtraSelection()
            cur = QTextCursor(editor.document())
            cur.setPosition(s_pos)
            cur.setPosition(e_pos, QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = cur
            sel.format = fmt
            selections.append(sel)
            hl_list.append((s_pos, e_pos, fg, bg))

        def _line_no_from_id(lid: str) -> int:
            m_id = re.fullmatch(r"id(\d+)", str(lid or "").strip(), re.IGNORECASE)
            return int(m_id.group(1)) if m_id else 0

        old_lines = old_text.split("\n")
        new_lines = new_text.split("\n")
        cmds = list(getattr(self, "_commands", []) or [])
        old_covered = []
        new_covered = []

        def _overlaps(ranges, s_p, e_p):
            return any(s_p < re_p and e_p > rs_p for rs_p, re_p in ranges)

        if cmds:
            for act in cmds:
                if not isinstance(act, (list, tuple)) or not act:
                    continue
                kind = act[0]
                if kind == "replace" and len(act) >= 3:
                    a_s, b_s = str(act[1]), str(act[2])
                    p_old = old_text.find(a_s)
                    p_new = new_text.find(b_s)
                    if p_old >= 0:
                        _add_sel(self.edit_old, old_selections, self._old_highlights, p_old, p_old + len(a_s), rep_fmt, rep_fg, rep_bg)
                        old_boxes.append((p_old, p_old + len(a_s), QColor("#facc15")))
                        old_covered.append((p_old, p_old + len(a_s)))
                    if p_new >= 0:
                        _add_sel(self.edit_new, new_selections, self._new_highlights, p_new, p_new + len(b_s), rep_fmt, rep_fg, rep_bg)
                        new_boxes.append((p_new, p_new + len(b_s), QColor("#facc15")))
                        new_covered.append((p_new, p_new + len(b_s)))
                elif kind in ("plus_up", "plus_down") and len(act) >= 2:
                    b_s = str(act[1])
                    p_new = new_text.find(b_s) if kind == "plus_up" else new_text.rfind(b_s)
                    if p_new >= 0:
                        _add_sel(self.edit_new, new_selections, self._new_highlights, p_new, p_new + len(b_s), add_fmt, add_fg, add_bg)
                        new_covered.append((p_new, p_new + len(b_s)))
                elif kind in ("plus_center", "plus_center_up") and len(act) >= 3:
                    b_s = str(act[2])
                    l_anchor = _line_no_from_id(act[1])
                    start_line = max(0, l_anchor - (2 if kind == "plus_center_up" else 1))
                    start_off = sum(len(x) + 1 for x in new_lines[:min(start_line, len(new_lines))])
                    p_new = new_text.find(b_s, start_off)
                    if p_new < 0:
                        p_new = new_text.find(b_s)
                    if p_new >= 0:
                        _add_sel(self.edit_new, new_selections, self._new_highlights, p_new, p_new + len(b_s), add_fmt, add_fg, add_bg)
                        new_covered.append((p_new, p_new + len(b_s)))
                elif kind == "minus" and len(act) >= 3:
                    del_s = str(act[2])
                    l_del = _line_no_from_id(act[1])
                    p_old = -1
                    if 1 <= l_del <= len(old_lines):
                        cand_off = sum(len(x) + 1 for x in old_lines[:l_del - 1])
                        if old_lines[l_del - 1] == del_s or del_s in old_lines[l_del - 1]:
                            p_old = old_text.find(del_s, cand_off)
                    if p_old < 0:
                        p_old = old_text.find(del_s)
                    if p_old >= 0:
                        _add_sel(self.edit_old, old_selections, self._old_highlights, p_old, p_old + len(del_s), del_fmt, del_fg, del_bg)
                        old_covered.append((p_old, p_old + len(del_s)))
                elif kind == "change" and len(act) >= 3:
                    l1 = _line_no_from_id(act[1])
                    l2 = _line_no_from_id(act[2])
                    if l1 > 0 and l2 > 0:
                        change_pairs.append((l1, l2))
                        change_pairs.append((l2, l1))
                        if 1 <= l1 <= len(old_lines):
                            s1 = sum(len(x) + 1 for x in old_lines[:l1 - 1])
                            old_covered.append((s1, s1 + len(old_lines[l1 - 1])))
                        if 1 <= l2 <= len(old_lines):
                            s2 = sum(len(x) + 1 for x in old_lines[:l2 - 1])
                            old_covered.append((s2, s2 + len(old_lines[l2 - 1])))
                        if 1 <= l1 <= len(new_lines):
                            sn1 = sum(len(x) + 1 for x in new_lines[:l1 - 1])
                            new_covered.append((sn1, sn1 + len(new_lines[l1 - 1])))
                        if 1 <= l2 <= len(new_lines):
                            sn2 = sum(len(x) + 1 for x in new_lines[:l2 - 1])
                            new_covered.append((sn2, sn2 + len(new_lines[l2 - 1])))
                elif kind == "sum" and len(act) >= 3:
                    l1 = _line_no_from_id(act[1])
                    l2 = _line_no_from_id(act[2])
                    if 1 <= l1 <= len(old_lines) and 1 <= l2 <= len(old_lines):
                        s1 = sum(len(x) + 1 for x in old_lines[:l1 - 1])
                        e1 = s1 + len(old_lines[l1 - 1])
                        s2 = sum(len(x) + 1 for x in old_lines[:l2 - 1])
                        e2 = s2 + len(old_lines[l2 - 1])
                        _add_sel(self.edit_old, old_selections, self._old_highlights, s1, e1, chg_fmt, chg_fg, chg_bg)
                        _add_sel(self.edit_old, old_selections, self._old_highlights, s2, e2, chg_fmt, chg_fg, chg_bg)
                        old_boxes.append((s1, e1, QColor("#60a5fa")))
                        old_boxes.append((s2, e2, QColor("#60a5fa")))
                        old_covered.append((s1, e2))
                        merged_s = old_lines[l1 - 1] + old_lines[l2 - 1]
                        p_merged = new_text.find(merged_s)
                        if p_merged >= 0:
                            _add_sel(self.edit_new, new_selections, self._new_highlights, p_merged, p_merged + len(merged_s), chg_fmt, chg_fg, chg_bg)
                            new_boxes.append((p_merged, p_merged + len(merged_s), QColor("#60a5fa")))
                            new_covered.append((p_merged, p_merged + len(merged_s)))
                            l_new = new_text[:p_merged].count("\n") + 1
                            change_pairs.append((l1, l_new))
                            change_pairs.append((l2, l_new))

        orig_del_fg, orig_del_bg = QColor("#b91c1c"), QColor("#fee2e2")
        orig_add_fg, orig_add_bg = QColor("#92400e"), QColor("#fef08a")

        orig_del_fmt = QTextCharFormat()
        orig_del_fmt.setForeground(orig_del_fg)
        orig_del_fmt.setBackground(orig_del_bg)
        orig_del_fmt.setFontWeight(QFont.Weight.Bold)

        orig_add_fmt = QTextCharFormat()
        orig_add_fmt.setForeground(orig_add_fg)
        orig_add_fmt.setBackground(orig_add_bg)
        orig_add_fmt.setFontWeight(QFont.Weight.Bold)

        matcher = SequenceMatcher(None, old_text, new_text, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if tag in ("delete", "replace") and i2 > i1 and not _overlaps(old_covered, i1, i2):
                _add_sel(self.edit_old, old_selections, self._old_highlights, i1, i2, orig_del_fmt, orig_del_fg, orig_del_bg)
            if tag in ("insert", "replace") and j2 > j1 and not _overlaps(new_covered, j1, j2):
                _add_sel(self.edit_new, new_selections, self._new_highlights, j1, j2, orig_add_fmt, orig_add_fg, orig_add_bg)

        for l_old, l_new in change_pairs:
            if 1 <= l_old <= len(old_lines):
                s_o = sum(len(x) + 1 for x in old_lines[:l_old - 1])
                e_o = s_o + len(old_lines[l_old - 1])
                _add_sel(self.edit_old, old_selections, self._old_highlights, s_o, e_o, chg_fmt, chg_fg, chg_bg)
            if 1 <= l_new <= len(new_lines):
                s_n = sum(len(x) + 1 for x in new_lines[:l_new - 1])
                e_n = s_n + len(new_lines[l_new - 1])
                _add_sel(self.edit_new, new_selections, self._new_highlights, s_n, e_n, chg_fmt, chg_fg, chg_bg)

        self.edit_old.setExtraSelections(old_selections)
        self.edit_new.setExtraSelections(new_selections)
        self.edit_old.set_box_ranges(old_boxes)
        self.edit_new.set_box_ranges(new_boxes)
        if hasattr(self, "_connector"):
            self._connector.set_pairs(change_pairs)


class _PageLogDialog(QDialog):
    def __init__(self, page_no: int, logs: List[str], parent=None, page_label: str = ""):
        super().__init__(parent)
        self.setWindowTitle(f"페이지 {page_label or page_no} 로그")
        self.resize(660, 440)
        lay = QVBoxLayout(self)
        ed = QPlainTextEdit("\n".join(logs) if logs else "기록된 로그가 없습니다.")
        ed.setReadOnly(True)
        _SmoothWheelFilter(ed, self)
        lay.addWidget(ed, 1)
        btn = QPushButton("닫기")
        btn.clicked.connect(self.accept)
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignRight)


class _PageCardWidget(QFrame):
    retryRequested = Signal(int)
    editApplied = Signal(int, str)

    def __init__(self, page_no: int, is_illustration: bool, image_path: str, parent=None, page_label: str = ""):
        super().__init__(parent)
        self.page_no = page_no
        self.page_label = page_label or str(page_no)
        self.is_illustration = is_illustration
        self.image_path = image_path
        self.status = "대기"
        self.has_modified = False
        self.initial_text = ""
        self.current_text = ""
        self.logs: List[str] = []
        self.commands: List = []
        self.history: List[dict] = []
        self._pending_commands: List = []
        self.retry_queued = False
        self._is_running_ref = lambda: True
        self._current_stage_ref = lambda: ""
        self._visible_logs: List[str] = []

        self.setObjectName("pageCard")
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        left_col = QVBoxLayout()
        left_col.setSpacing(4)
        title_line = QHBoxLayout()
        title_line.setSpacing(6)
        kind = " (삽화)" if is_illustration else ""
        self.lbl_title = QLabel(f"페이지 {self.page_label}{kind}")
        self.lbl_title.setStyleSheet("font-weight:700; font-size:13px;")
        self.lbl_mod_badge = QLabel("수정됨")
        self.lbl_mod_badge.setObjectName("modBadge")
        self.lbl_mod_badge.setVisible(False)
        title_line.addWidget(self.lbl_title)
        title_line.addWidget(self.lbl_mod_badge)
        title_line.addStretch(1)
        left_col.addLayout(title_line)

        self.lbl_status = QLabel("대기")
        self.lbl_status.setStyleSheet(f"color:{_STATUS_COLORS['대기']}; font-weight:600; font-size:12px;")
        left_col.addWidget(self.lbl_status)
        left_col.addStretch(1)

        right_col = QVBoxLayout()
        right_col.setSpacing(4)
        self.btn_compare = QPushButton("비교")
        self.btn_compare.setFixedWidth(84)
        self.btn_compare.clicked.connect(self._open_compare)
        self.btn_log = QPushButton("로그 보기")
        self.btn_log.setFixedWidth(84)
        self.btn_log.clicked.connect(self._open_log)
        
        self.btn_log.hide()
        
        right_col.addWidget(self.btn_compare)
        right_col.addWidget(self.btn_log)

        top_row.addLayout(left_col, 1)
        top_row.addLayout(right_col, 0)
        root.addLayout(top_row)

        self.sep = QFrame()
        self.sep.setObjectName("pageCardSep")
        self.sep.setFixedHeight(1)
        self.sep.setVisible(False)
        root.addWidget(self.sep)

        self.lbl_changelog = QLabel("")
        self.lbl_changelog.setWordWrap(True)
        self.lbl_changelog.setStyleSheet("color:#9da3b4; font-size:11px;")
        self.lbl_changelog.setVisible(False)
        root.addWidget(self.lbl_changelog)

    def update_state(self, status: str = "", log_line: str = "", current_text: str = ""):
        if status:
            self.status = status
            if status == "성공":
                is_retry_done = any(tok in (log_line or "") for tok in ("재시도 OCR", "재시도 검수", "사용자 직접 수정"))
                if self.retry_queued and not is_retry_done:
                    color = _STATUS_COLORS.get("재시도 대기", "#facc15")
                    self.status = "재시도 대기"
                    self.lbl_status.setText("재시도 대기")
                    self.lbl_status.setStyleSheet(f"color:{color}; font-weight:600; font-size:12px;")
                    self.lbl_status.setVisible(True)
                else:
                    self.retry_queued = False
                    self.lbl_status.setText("")
                    self.lbl_status.setVisible(False)
                self._visible_logs = [
                    l for l in self._visible_logs
                    if not any(tok in l for tok in ("요청 오류", "오류", "503", "504", "429", "UNAVAILABLE", "DEADLINE_EXCEEDED"))
                ]
            elif status == "건너뜀":
                self.retry_queued = False
                self._visible_logs = [
                    l for l in self._visible_logs
                    if not any(tok in l for tok in ("요청 오류", "오류", "503", "504", "429", "UNAVAILABLE", "DEADLINE_EXCEEDED"))
                ]
                color = _STATUS_COLORS.get(status, "#8e92a4")
                self.lbl_status.setText(status)
                self.lbl_status.setStyleSheet(f"color:{color}; font-weight:600; font-size:12px;")
                self.lbl_status.setVisible(True)
            else:
                color = _STATUS_COLORS.get(status, "#e4e6eb")
                self.lbl_status.setText(status)
                self.lbl_status.setStyleSheet(f"color:{color}; font-weight:600; font-size:12px;")
                self.lbl_status.setVisible(True)
        if current_text:
            if not self.initial_text:
                self.initial_text = current_text
            else:
                if current_text != self.current_text:
                    stage_name = _derive_stage_name(self._current_stage_ref(), log_line)
                    self.history.append({
                        "stage": stage_name,
                        "before": self.current_text,
                        "after": current_text,
                        "commands": list(self._pending_commands),
                        "log": _clean_reason_line(log_line),
                    })
                if current_text != self.initial_text:
                    self.has_modified = True
                    self.lbl_mod_badge.setVisible(True)
            self._pending_commands.clear()
            self.current_text = current_text
        if log_line:
            clean_l = _clean_reason_line(log_line)
            if clean_l:
                self.logs.append(clean_l)
                if status != "성공" or not any(tok in clean_l for tok in ("요청 오류", "503", "504", "429", "UNAVAILABLE", "DEADLINE_EXCEEDED")):
                    self._visible_logs.append(clean_l)
                if "수정" in log_line or "통일" in log_line or "복구" in log_line or "승격" in log_line:
                    self.has_modified = True
                    self.lbl_mod_badge.setVisible(True)
        if self._visible_logs:
            self.lbl_changelog.setText("\n".join(self._visible_logs[-3:]))
            self.sep.setVisible(True)
            self.lbl_changelog.setVisible(True)
        else:
            self.lbl_changelog.setText("")
            self.sep.setVisible(False)
            self.lbl_changelog.setVisible(False)

    def mark_retry_queued(self):
        self.retry_queued = True
        self.update_state(status="재시도 대기", log_line="재시도 대기열에 추가됨")

    def _open_compare(self):
        dlg = _PageCompareDialog(
            self.page_no,
            self.image_path,
            self.initial_text,
            self.current_text,
            self.logs,
            self,
            commands=self.commands,
            page_label=self.page_label,
            history=self.history,
            is_running=bool(self._is_running_ref()),
            is_illustration=self.is_illustration,
            retry_queued=self.retry_queued,
        )
        dlg.retryRequested.connect(self._on_dlg_retry)
        dlg.editApplied.connect(self._on_dlg_edit)
        if hasattr(self, "_running_changed_signal") and self._running_changed_signal is not None:
            self._running_changed_signal.connect(dlg.set_running)
        dlg.exec()

    def _on_dlg_retry(self, page_no: int):
        self.mark_retry_queued()
        self.retryRequested.emit(page_no)

    def _on_dlg_edit(self, page_no: int, edited_text: str):
        self.editApplied.emit(page_no, edited_text)

    def _open_log(self):
        dlg = _PageLogDialog(self.page_no, self.logs, self, page_label=self.page_label)
        dlg.exec()


class LiveProgressDialog(QDialog):
    retryPageRequested = Signal(int)
    manualEditRequested = Signal(int, str)
    runningChanged = Signal(bool)

    def __init__(self, title: str = "진행 현황", parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(title)
        self.resize(640, 840)
        self._running = True
        self._run_tmp_dir = ""
        self._current_stage = ""
        self._cards: Dict[int, _PageCardWidget] = {}
        self._cur_filter = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(22)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("변환 준비 중...")
        root.addWidget(self.progress_bar)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        tab_pages = QWidget()
        tp_lay = QVBoxLayout(tab_pages)
        tp_lay.setContentsMargins(0, 6, 0, 0)
        tp_lay.setSpacing(8)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self._filter_btns = {}
        for key, label in (
            ("all", "전체"),
            ("modified", "수정 사항 있음"),
            ("illust", "삽화"),
            ("unmodified", "수정 안함"),
            ("error", "에러/실패"),
        ):
            btn = QPushButton(label)
            btn.setObjectName("filterPill")
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            self._filter_btns[key] = btn
            filter_row.addWidget(btn)
        filter_row.addStretch(1)
        tp_lay.addLayout(filter_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        _SmoothWheelFilter(self.scroll, self)
        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 4, 0)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_container)
        tp_lay.addWidget(self.scroll, 1)
        self.tabs.addTab(tab_pages, "페이지 현황")

        tab_toc = QWidget()
        tt_lay = QVBoxLayout(tab_toc)
        tt_lay.setContentsMargins(0, 6, 0, 0)
        self.toc_list = QListWidget()
        self.toc_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.toc_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _SmoothWheelFilter(self.toc_list, self)
        tt_lay.addWidget(self.toc_list, 1)
        self.tabs.addTab(tab_toc, "목차")

        tab_log = QWidget()
        tl_lay = QVBoxLayout(tab_log)
        tl_lay.setContentsMargins(0, 6, 0, 0)
        self.full_log_edit = ColorLogBox()
        _SmoothWheelFilter(self.full_log_edit, self)
        tl_lay.addWidget(self.full_log_edit, 1)
        self.tabs.addTab(tab_log, "전체 로그")

        self.lbl_tokens = QLabel("입력 토큰: 0  |  출력 토큰: 0  |  총 토큰: 0  |  호출 수: 0")
        self.lbl_tokens.setStyleSheet("font-size:12px; color:#c4c7d4;")
        root.addWidget(self.lbl_tokens)

    def set_run_tmp_dir(self, tmp_dir: str):
        self._run_tmp_dir = str(tmp_dir or "")

    def set_running(self, running: bool):
        self._running = bool(running)
        self.runningChanged.emit(self._running)

    def force_close(self):
        self._running = False
        self.close()

    def closeEvent(self, event):
        if self._running:
            event.ignore()
            return
        if self._run_tmp_dir:
            shutil.rmtree(self._run_tmp_dir, ignore_errors=True)
            self._run_tmp_dir = ""
        super().closeEvent(event)

    def _set_filter(self, key: str):
        self._cur_filter = key
        for k, btn in self._filter_btns.items():
            btn.setChecked(k == key)
        self._apply_filter()

    def _card_matches_filter(self, card: _PageCardWidget) -> bool:
        f = self._cur_filter
        if f == "all":
            return True
        if f == "modified":
            return card.has_modified
        if f == "illust":
            return card.is_illustration
        if f == "unmodified":
            return not card.has_modified and not card.is_illustration
        if f == "error":
            return card.status in ("에러", "실패")
        return True

    def _apply_filter(self):
        for card in self._cards.values():
            card.setVisible(self._card_matches_filter(card))

    def set_stage(self, stage: str):
        self._current_stage = str(stage or "")
        self.progress_bar.setFormat(f"{stage} · %p%")

    def set_progress(self, current: int, total: int):
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(max(0, current), total))

    def init_pages(self, pages_meta: list):
        for card in self._cards.values():
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        insert_pos = 0
        for item in pages_meta:
            p_no, is_ill, img_path = int(item[0]), bool(item[1]), str(item[2] or "")
            p_lbl = str(item[3]) if len(item) > 3 and item[3] else str(p_no)
            card = _PageCardWidget(p_no, is_ill, img_path, self.cards_container, page_label=p_lbl)
            card._is_running_ref = lambda: self._running
            card._current_stage_ref = lambda: self._current_stage
            card._running_changed_signal = self.runningChanged
            card.retryRequested.connect(self.retryPageRequested)
            card.editApplied.connect(self.manualEditRequested)
            self._cards[p_no] = card
            self.cards_layout.insertWidget(insert_pos, card)
            insert_pos += 1
        self._apply_filter()
        self.toc_list.clear()
        self.tabs.setTabText(1, "목차 (0)")
        self.set_stage("페이지 목록 초기화 완료")

    def update_page_image(self, page_no: int, image_path: str):
        card = self._cards.get(int(page_no))
        if card is not None and image_path:
            card.image_path = str(image_path)

    def _refresh_toc_from_cards(self) -> bool:
        self.toc_list.clear()
        title_count = 0
        for p_no in sorted(self._cards):
            txt = self._cards[p_no].current_text or ""
            if "<title" not in txt.lower() and "<bic" not in txt.lower():
                continue
            for raw_tag, inner in _TITLE_BIC_TAG_RE.findall(txt):
                clean = " ".join(_INNER_TAG_RE.sub("", inner).split())
                if not clean:
                    continue
                if raw_tag.lower() == "title":
                    title_count += 1
                    self.toc_list.addItem(f"{title_count}. {clean}")
                else:
                    self.toc_list.addItem(f"  - [{clean}]")
        self.tabs.setTabText(1, f"목차 ({title_count})")
        return self.toc_list.count() > 0

    def add_page_commands(self, page_no: int, cmds: list):
        card = self._cards.get(int(page_no))
        if card is not None and cmds:
            card.commands.extend(cmds)
            card._pending_commands.extend(cmds)

    def update_page_status(self, page_no: int, status: str, log_line: str, current_text: str):
        card = self._cards.get(int(page_no))
        if card is not None:
            old_low = (card.current_text or "").lower()
            new_low = (current_text or "").lower()
            had_tag = "<title" in old_low or "<bic" in old_low
            has_tag = "<title" in new_low or "<bic" in new_low
            card.update_state(status=status, log_line=log_line, current_text=current_text)
            card.setVisible(self._card_matches_filter(card))
            if had_tag or has_tag:
                self._refresh_toc_from_cards()

    def update_chapters(self, titles: List[str]):
        if self._refresh_toc_from_cards():
            return
        self.toc_list.clear()
        clean = [str(t).strip() for t in (titles or []) if str(t).strip()]
        self.tabs.setTabText(1, f"목차 ({len(clean)})")
        for idx, t in enumerate(clean, start=1):
            self.toc_list.addItem(f"{idx}. {t}")

    def update_tokens(self, input_t: int, output_t: int, total_t: int, calls: int = 0):
        self.lbl_tokens.setText(
            f"입력 토큰: {input_t:,}  |  출력 토큰: {output_t:,}  |  총 토큰: {total_t:,}  |  호출 수: {calls:,}"
        )

    def append_log(self, line: str):
        self.full_log_edit.appendPlainText(line)
