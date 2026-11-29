from difflib import SequenceMatcher
from pathlib import Path
import re
import shutil
from typing import Dict, List

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt
from PySide6.QtGui import QColor, QFont, QPixmap, QTextCharFormat, QTextCursor, QTransform
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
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

from ui.widgets.log_box import ColorLogBox
from ui.widgets.vertical_text_view import VerticalTextView

_TITLE_BIC_TAG_RE = re.compile(r"<(title|bic)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_INNER_TAG_RE = re.compile(r"</?[^>]+>")

_STATUS_COLORS = {
    "대기": "#8e92a4",
    "진행중": "#60a5fa",
    "에러": "#fb923c",
    "실패": "#f87171",
}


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


class _PageCompareDialog(QDialog):
    def __init__(self, page_no: int, image_path: str, initial_text: str, current_text: str, logs: List[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"페이지 {page_no} 비교")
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
        ctrl_row.addStretch()
        root.addLayout(ctrl_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)
        root.addWidget(splitter, 1)

        img_box = QGroupBox("페이지 이미지")
        img_lay = QVBoxLayout(img_box)
        img_lay.setContentsMargins(12, 16, 12, 12)
        self.img_scroll = QScrollArea()
        self.img_scroll.setWidgetResizable(True)
        self.img_scroll.setFrameShape(QFrame.Shape.NoFrame)
        _SmoothWheelFilter(self.img_scroll, self)
        self.lbl_img = QLabel()
        self.lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_scroll.setWidget(self.lbl_img)
        img_lay.addWidget(self.img_scroll, 1)
        self._render_image()

        old_text = (initial_text or "").replace("\r\n", "\n")
        new_text = (current_text or "").replace("\r\n", "\n")

        old_box = QGroupBox("초기 OCR 텍스트 (삭제 빨간색)")
        old_lay = QVBoxLayout(old_box)
        old_lay.setContentsMargins(12, 16, 12, 12)
        self.old_stack = QStackedWidget()
        self.edit_old = QPlainTextEdit(old_text or "(없음)")
        self.edit_old.setReadOnly(True)
        _SmoothWheelFilter(self.edit_old, self)
        self.vert_old = VerticalTextView()
        self.old_stack.addWidget(self.edit_old)
        self.old_stack.addWidget(self.vert_old)
        old_lay.addWidget(self.old_stack)

        new_box = QGroupBox("현재(수정 후) 텍스트 (추가 노란색)")
        new_lay = QVBoxLayout(new_box)
        new_lay.setContentsMargins(12, 16, 12, 12)
        self.new_stack = QStackedWidget()
        self.edit_new = QPlainTextEdit(new_text or "(없음)")
        self.edit_new.setReadOnly(True)
        _SmoothWheelFilter(self.edit_new, self)
        self.vert_new = VerticalTextView()
        self.new_stack.addWidget(self.edit_new)
        self.new_stack.addWidget(self.vert_new)
        new_lay.addWidget(self.new_stack)

        if old_text and new_text:
            self._apply_diff_highlights(old_text, new_text)

        splitter.addWidget(img_box)
        splitter.addWidget(old_box)
        splitter.addWidget(new_box)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 1)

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

        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        root.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignRight)

    def _render_image(self):
        if self._image_path and Path(self._image_path).is_file():
            pm = QPixmap(self._image_path)
            if not pm.isNull():
                if self.chk_rotate_ccw.isChecked():
                    pm = pm.transformed(QTransform().rotate(-90), Qt.TransformationMode.SmoothTransformation)
                self.lbl_img.setPixmap(
                    pm.scaled(360, 560, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                return
        self.lbl_img.setText("이미지를 불러올 수 없습니다.")

    def _toggle_vertical_text(self, checked: bool):
        if checked:
            old_t = self.edit_old.toPlainText()
            new_t = self.edit_new.toPlainText()
            self._apply_diff_highlights(old_t, new_t)
            self.vert_old.set_text(old_t, self._old_highlights)
            self.vert_new.set_text(new_t, self._new_highlights)
            self.old_stack.setCurrentWidget(self.vert_old)
            self.new_stack.setCurrentWidget(self.vert_new)
        else:
            self.old_stack.setCurrentWidget(self.edit_old)
            self.new_stack.setCurrentWidget(self.edit_new)

    def _apply_diff_highlights(self, old_text: str, new_text: str):
        del_fg, del_bg = QColor("#b91c1c"), QColor("#fee2e2")
        add_fg, add_bg = QColor("#92400e"), QColor("#fef08a")

        del_fmt = QTextCharFormat()
        del_fmt.setForeground(del_fg)
        del_fmt.setBackground(del_bg)
        del_fmt.setFontWeight(QFont.Weight.Bold)

        add_fmt = QTextCharFormat()
        add_fmt.setForeground(add_fg)
        add_fmt.setBackground(add_bg)
        add_fmt.setFontWeight(QFont.Weight.Bold)

        old_selections = []
        new_selections = []
        self._old_highlights = []
        self._new_highlights = []
        matcher = SequenceMatcher(None, old_text, new_text, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if tag in ("delete", "replace") and i2 > i1:
                self._old_highlights.append((i1, i2, del_fg, del_bg))
                cur_old = self.edit_old.textCursor()
                cur_old.setPosition(i1)
                cur_old.setPosition(i2, QTextCursor.MoveMode.KeepAnchor)
                sel_old = QTextEdit.ExtraSelection()
                sel_old.cursor = cur_old
                sel_old.format = del_fmt
                old_selections.append(sel_old)
            if tag in ("insert", "replace") and j2 > j1:
                self._new_highlights.append((j1, j2, add_fg, add_bg))
                cur_new = self.edit_new.textCursor()
                cur_new.setPosition(j1)
                cur_new.setPosition(j2, QTextCursor.MoveMode.KeepAnchor)
                sel_new = QTextEdit.ExtraSelection()
                sel_new.cursor = cur_new
                sel_new.format = add_fmt
                new_selections.append(sel_new)

        self.edit_old.setExtraSelections(old_selections)
        self.edit_new.setExtraSelections(new_selections)


class _PageLogDialog(QDialog):
    def __init__(self, page_no: int, logs: List[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"페이지 {page_no} 로그")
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
    def __init__(self, page_no: int, is_illustration: bool, image_path: str, parent=None):
        super().__init__(parent)
        self.page_no = page_no
        self.is_illustration = is_illustration
        self.image_path = image_path
        self.status = "대기"
        self.has_modified = False
        self.initial_text = ""
        self.current_text = ""
        self.logs: List[str] = []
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
        self.lbl_title = QLabel(f"페이지 {page_no}{kind}")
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
                self.lbl_status.setText("")
                self.lbl_status.setVisible(False)
                self._visible_logs = [
                    l for l in self._visible_logs
                    if not any(tok in l for tok in ("요청 오류", "오류", "503", "504", "429", "UNAVAILABLE", "DEADLINE_EXCEEDED"))
                ]
            else:
                color = _STATUS_COLORS.get(status, "#e4e6eb")
                self.lbl_status.setText(status)
                self.lbl_status.setStyleSheet(f"color:{color}; font-weight:600; font-size:12px;")
                self.lbl_status.setVisible(True)
        if current_text:
            if not self.initial_text:
                self.initial_text = current_text
            elif current_text != self.initial_text:
                self.has_modified = True
                self.lbl_mod_badge.setVisible(True)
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

    def _open_compare(self):
        dlg = _PageCompareDialog(self.page_no, self.image_path, self.initial_text, self.current_text, self.logs, self)
        dlg.exec()

    def _open_log(self):
        dlg = _PageLogDialog(self.page_no, self.logs, self)
        dlg.exec()


class LiveProgressDialog(QDialog):
    def __init__(self, title: str = "진행 현황", parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(title)
        self.resize(640, 840)
        self._running = True
        self._run_tmp_dir = ""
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
            card = _PageCardWidget(p_no, is_ill, img_path, self.cards_container)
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
        clean = [t for t in titles if str(t).strip()]
        self.tabs.setTabText(1, f"목차 ({len(clean)})")
        for idx, t in enumerate(clean, start=1):
            self.toc_list.addItem(f"{idx}. {t}")

    def update_tokens(self, input_t: int, output_t: int, total_t: int, calls: int = 0):
        self.lbl_tokens.setText(
            f"입력 토큰: {input_t:,}  |  출력 토큰: {output_t:,}  |  총 토큰: {total_t:,}  |  호출 수: {calls:,}"
        )

    def append_log(self, line: str):
        self.full_log_edit.appendPlainText(line)
