from typing import Dict, List, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ui.dialogs.merge_example_dialog import MergeExampleDialog


_MERGE_CHECK_SPECS: List[Tuple[str, str, bool]] = [
    ("epub_merge_stop_at_dialogue_close", "닫는 괄호 뒤 연결 금지", True),
    ("epub_merge_stop_before_dialogue_open", "여는 괄호 앞 연결 금지", True),
    ("epub_merge_stop_before_dash_dialogue", "대시 대화 앞 연결 금지", True),
    ("epub_merge_dash_only_with_prev_dash", "이전 줄 줄표 있을 때만 줄표 연결", True),
    ("epub_merge_dash_exclude_dialogue", "줄표 연결에서 대화문 제외", True),
    ("epub_merge_on_ellipsis_end", "말줄임표 끝 연결 허용", False),
    ("epub_merge_on_dash_end", "줄표 끝 연결 허용", False),
    ("epub_merge_on_comma_end", "쉼표·구두점 끝 연결 허용", True),
    ("epub_merge_on_unclosed_bracket", "닫히지 않은 괄호 연결 허용", True),
    ("epub_merge_on_ends_open", "열린 끝 표시 연결 허용", True),
    ("epub_merge_on_post_quote_cont", "닫는 괄호 뒤 조사·이어말 연결 허용", True),
    ("epub_merge_on_inline_quote_cont", "서술문 인용 괄호 연결 허용", False),
    ("epub_merge_stop_at_indent", "들여쓰기 줄 앞 연결 금지", True),
    ("epub_merge_stop_at_sentence_end", "문장 종결 부호 뒤 연결 금지", True),
    ("epub_merge_stop_at_symbol_prefix", "기호·번호 시작 줄 앞 연결 금지", True),
    ("epub_merge_allow_cross_page", "페이지 넘어갈 때 연결 허용", True),
    ("epub_merge_smart_strong_start", "어미·조사 시작 줄 연결 허용", False),
    ("epub_merge_smart_short_line", "짧은 줄 연결 금지", True),
]


class EpubDesignPanel(QWidget):

    def __init__(self, initial_settings: Dict, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setSpacing(6)
        root.setContentsMargins(0, 0, 0, 0)

        top_bar = QHBoxLayout()
        top_bar.addStretch()
        self.btn_toggle_advanced = QPushButton("추가 설정 열기")
        self.btn_toggle_advanced.setCheckable(True)
        self.btn_toggle_advanced.toggled.connect(self._toggle_advanced_tab)
        top_bar.addWidget(self.btn_toggle_advanced)
        root.addLayout(top_bar)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.addTab(self._build_font_tab(), "글꼴 · 정렬")
        self.sub_tabs.addTab(self._build_para_heading_tab(), "문단 · 제목 · 여백")
        self.sub_tabs.addTab(self._build_page_illust_tab(), "페이지 · 삽화")
        self.sub_tabs.addTab(self._build_merge_tab(), "줄 연결 상세")
        self.advanced_tab = self._build_advanced_tab()
        root.addWidget(self.sub_tabs, 1)

        self.set_config(initial_settings)

    def _toggle_advanced_tab(self, checked: bool):
        idx = self.sub_tabs.indexOf(self.advanced_tab)
        if checked:
            if idx < 0:
                idx = self.sub_tabs.addTab(self.advanced_tab, "추가 설정")
            self.sub_tabs.setCurrentIndex(idx)
            self.btn_toggle_advanced.setText("추가 설정 닫기")
        else:
            if idx >= 0:
                self.sub_tabs.removeTab(idx)
            self.btn_toggle_advanced.setText("추가 설정 열기")

    def _make_example_btn(self, key: str) -> QPushButton:
        btn = QPushButton("예시")
        btn.setFixedWidth(52)
        btn.clicked.connect(lambda _=False, k=key: self._show_example(k))
        return btn

    def _make_color_row(self, edit: QLineEdit) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        edit.setPlaceholderText("#RRGGBB")
        btn_pick = QPushButton("선택")
        btn_pick.setFixedWidth(52)
        btn_clear = QPushButton("초기화")
        btn_clear.setFixedWidth(60)
        btn_pick.clicked.connect(lambda _=False, e=edit: self._pick_color(e))
        btn_clear.clicked.connect(edit.clear)
        row.addWidget(edit, 1)
        row.addWidget(btn_pick)
        row.addWidget(btn_clear)
        return row

    def _pick_color(self, edit: QLineEdit):
        initial = QColor(edit.text().strip()) if edit.text().strip() else QColor("#808080")
        color = QColorDialog.getColor(initial, self, "색상 선택")
        if color.isValid():
            edit.setText(color.name())

    def _show_example(self, key: str):
        if key == "epub_merge_mode":
            dlg = MergeExampleDialog(key, self, initial_mode=str(self.combo_merge_mode.currentData() or "end_only"))
        elif key == "epub_extra_dialogue_pairs":
            dlg = MergeExampleDialog(key, self, initial_enabled=bool(self._get_bracket_pairs()))
        elif key in self.merge_checks:
            dlg = MergeExampleDialog(key, self, initial_enabled=self.merge_checks[key].isChecked())
        else:
            dlg = MergeExampleDialog(key, self)
        dlg.exec()

    def _build_font_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(10)

        g1 = QGroupBox("방향 · 글꼴")
        l1 = QGridLayout(g1)
        l1.setSpacing(6)

        self.combo_writing = QComboBox()
        self.combo_writing.addItem("가로쓰기", "horizontal")
        self.combo_writing.addItem("세로쓰기", "vertical")

        self.combo_font = QComboBox()
        self.combo_font.addItem("명조체", "serif")
        self.combo_font.addItem("고딕체", "sans")
        self.combo_font.addItem("리더기 기본 글꼴", "inherit")

        self.combo_text_align = QComboBox()
        self.combo_text_align.addItem("리더기 기본", "inherit")
        self.combo_text_align.addItem("양쪽 정렬", "justify")
        self.combo_text_align.addItem("왼쪽 정렬", "left")

        l1.addWidget(QLabel("방향"), 0, 0)
        l1.addWidget(self.combo_writing, 0, 1)
        l1.addWidget(QLabel("글꼴"), 1, 0)
        l1.addWidget(self.combo_font, 1, 1)
        l1.addWidget(QLabel("정렬"), 2, 0)
        l1.addWidget(self.combo_text_align, 2, 1)
        l1.setRowStretch(l1.rowCount(), 1)
        layout.addWidget(g1, 1)

        g2 = QGroupBox("크기 · 간격")
        l2 = QGridLayout(g2)
        l2.setSpacing(6)

        self.spin_font_size = QSpinBox()
        self.spin_font_size.setRange(70, 160)
        self.spin_font_size.setSingleStep(5)
        self.spin_font_size.setSuffix("%")

        self.spin_line_height = QDoubleSpinBox()
        self.spin_line_height.setRange(1.2, 2.6)
        self.spin_line_height.setSingleStep(0.05)
        self.spin_line_height.setDecimals(2)

        l2.addWidget(QLabel("글자 크기"), 0, 0)
        l2.addWidget(self.spin_font_size, 0, 1)
        l2.addWidget(QLabel("줄간격"), 1, 0)
        l2.addWidget(self.spin_line_height, 1, 1)
        l2.setRowStretch(l2.rowCount(), 1)
        layout.addWidget(g2, 1)
        return page

    def _build_para_heading_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(10)

        g1 = QGroupBox("문단 · 여백")
        l1 = QGridLayout(g1)
        l1.setSpacing(6)

        self.spin_body_margin = QDoubleSpinBox()
        self.spin_body_margin.setRange(0.2, 3.0)
        self.spin_body_margin.setSingleStep(0.1)
        self.spin_body_margin.setDecimals(1)
        self.spin_body_margin.setSuffix("em")

        self.spin_body_margin_h = QDoubleSpinBox()
        self.spin_body_margin_h.setRange(0.0, 4.0)
        self.spin_body_margin_h.setSingleStep(0.1)
        self.spin_body_margin_h.setDecimals(1)
        self.spin_body_margin_h.setSuffix("em")

        self.spin_indent = QDoubleSpinBox()
        self.spin_indent.setRange(0.0, 2.5)
        self.spin_indent.setSingleStep(0.25)
        self.spin_indent.setDecimals(2)
        self.spin_indent.setSuffix("em")

        self.spin_para_top = QDoubleSpinBox()
        self.spin_para_top.setRange(0.0, 1.5)
        self.spin_para_top.setSingleStep(0.05)
        self.spin_para_top.setDecimals(2)
        self.spin_para_top.setSuffix("em")

        self.spin_para_bottom = QDoubleSpinBox()
        self.spin_para_bottom.setRange(0.0, 1.5)
        self.spin_para_bottom.setSingleStep(0.05)
        self.spin_para_bottom.setDecimals(2)
        self.spin_para_bottom.setSuffix("em")

        self.chk_no_indent_dlg = QCheckBox("대화문 들여쓰기 제외")
        self.chk_no_indent_dash = QCheckBox("대시 대화 들여쓰기 제외")

        l1.addWidget(QLabel("상하 여백"), 0, 0)
        l1.addWidget(self.spin_body_margin, 0, 1)
        l1.addWidget(QLabel("좌우 여백"), 0, 2)
        l1.addWidget(self.spin_body_margin_h, 0, 3)
        l1.addWidget(QLabel("문단 위 간격"), 1, 0)
        l1.addWidget(self.spin_para_top, 1, 1)
        l1.addWidget(QLabel("문단 아래 간격"), 1, 2)
        l1.addWidget(self.spin_para_bottom, 1, 3)
        l1.addWidget(QLabel("들여쓰기"), 2, 0)
        l1.addWidget(self.spin_indent, 2, 1)
        l1.addWidget(self.chk_no_indent_dlg, 3, 0, 1, 2)
        l1.addWidget(self.chk_no_indent_dash, 3, 2, 1, 2)
        l1.setRowStretch(l1.rowCount(), 1)
        layout.addWidget(g1, 1)

        g2 = QGroupBox("제목 · 장면 전환")
        l2 = QGridLayout(g2)
        l2.setSpacing(6)

        self.combo_heading = QComboBox()
        self.combo_heading.addItem("밑줄 제목", "underline")
        self.combo_heading.addItem("가운데 제목", "centered")
        self.combo_heading.addItem("단순 굵은 제목", "simple")
        self.combo_heading.addItem("박스 제목", "box")
        self.combo_heading.addItem("왼쪽 막대 제목", "bar")
        self.combo_heading.addItem("상하 선 제목", "double_line")

        self.combo_subheading = QComboBox()
        self.combo_subheading.addItem("기본", "simple")
        self.combo_subheading.addItem("밑줄", "underline")
        self.combo_subheading.addItem("가운데", "centered")
        self.combo_subheading.addItem("왼쪽 막대", "bar")

        self.combo_scene = QComboBox()
        self.combo_scene.addItem("＊　＊　＊", "stars")
        self.combo_scene.addItem("・　・　・", "dots")
        self.combo_scene.addItem("◆　◆　◆", "diamonds")
        self.combo_scene.addItem("원본 기호 유지", "original")
        self.combo_scene.addItem("가로 구분선", "hr")
        self.combo_scene.addItem("빈 여백", "space")

        l2.addWidget(QLabel("제목 스타일"), 0, 0)
        l2.addWidget(self.combo_heading, 0, 1)
        l2.addWidget(QLabel("소제목 스타일"), 1, 0)
        l2.addWidget(self.combo_subheading, 1, 1)
        l2.addWidget(QLabel("장면 기호"), 2, 0)
        l2.addWidget(self.combo_scene, 2, 1)
        l2.setRowStretch(l2.rowCount(), 1)
        layout.addWidget(g2, 1)
        return page

    def _build_page_illust_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(10)

        g1 = QGroupBox("페이지 나누기")
        l1 = QVBoxLayout(g1)
        l1.setSpacing(8)
        self.chk_chap_break = QCheckBox("새 장마다 페이지 나누기")
        self.chk_illust_break = QCheckBox("삽화 다음 페이지 나누기")
        self.chk_cover = QCheckBox("첫 삽화를 표지로 사용")
        self.chk_illust_separate = QCheckBox("삽화를 별도 페이지로 분리")
        l1.addWidget(self.chk_chap_break)
        l1.addWidget(self.chk_illust_break)
        l1.addWidget(self.chk_cover)
        l1.addWidget(self.chk_illust_separate)
        l1.addStretch()
        layout.addWidget(g1, 1)

        g2 = QGroupBox("삽화 배치")
        l2 = QGridLayout(g2)
        l2.setSpacing(6)

        self.spin_illust_w = QSpinBox()
        self.spin_illust_w.setRange(30, 100)
        self.spin_illust_w.setSingleStep(5)
        self.spin_illust_w.setSuffix("%")

        self.spin_illust_h = QSpinBox()
        self.spin_illust_h.setRange(30, 100)
        self.spin_illust_h.setSingleStep(2)
        self.spin_illust_h.setSuffix("vh")

        self.spin_illust_margin = QDoubleSpinBox()
        self.spin_illust_margin.setRange(0.0, 3.0)
        self.spin_illust_margin.setSingleStep(0.1)
        self.spin_illust_margin.setDecimals(1)
        self.spin_illust_margin.setSuffix("em")

        self.combo_illust_align = QComboBox()
        self.combo_illust_align.addItem("가운데", "center")
        self.combo_illust_align.addItem("왼쪽", "left")
        self.combo_illust_align.addItem("오른쪽", "right")

        l2.addWidget(QLabel("삽화 최대 너비"), 0, 0)
        l2.addWidget(self.spin_illust_w, 0, 1)
        l2.addWidget(QLabel("삽화 최대 높이"), 1, 0)
        l2.addWidget(self.spin_illust_h, 1, 1)
        l2.addWidget(QLabel("삽화 상하 여백"), 2, 0)
        l2.addWidget(self.spin_illust_margin, 2, 1)
        l2.addWidget(QLabel("삽화 정렬"), 3, 0)
        l2.addWidget(self.combo_illust_align, 3, 1)
        l2.setRowStretch(l2.rowCount(), 1)
        layout.addWidget(g2, 1)
        return page

    def _build_advanced_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(10)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_body = QWidget()
        left_grid = QGridLayout(left_body)
        left_grid.setSpacing(6)

        self.edit_custom_font = QLineEdit()
        self.edit_custom_font.setPlaceholderText("글꼴 이름 직접 입력")

        self.combo_font_weight = QComboBox()
        self.combo_font_weight.addItem("기본", "normal")
        self.combo_font_weight.addItem("약간 굵게", "500")
        self.combo_font_weight.addItem("굵게", "600")

        self.spin_letter_spacing = QDoubleSpinBox()
        self.spin_letter_spacing.setRange(-0.05, 0.20)
        self.spin_letter_spacing.setSingleStep(0.01)
        self.spin_letter_spacing.setDecimals(2)
        self.spin_letter_spacing.setSuffix("em")

        self.spin_word_spacing = QDoubleSpinBox()
        self.spin_word_spacing.setRange(-0.05, 0.30)
        self.spin_word_spacing.setSingleStep(0.01)
        self.spin_word_spacing.setDecimals(2)
        self.spin_word_spacing.setSuffix("em")

        self.combo_word_break = QComboBox()
        self.combo_word_break.addItem("기본", "normal")
        self.combo_word_break.addItem("어절 유지", "keep-all")
        self.combo_word_break.addItem("글자 단위", "break-all")

        self.spin_dlg_indent = QDoubleSpinBox()
        self.spin_dlg_indent.setRange(0.0, 2.0)
        self.spin_dlg_indent.setSingleStep(0.25)
        self.spin_dlg_indent.setDecimals(2)
        self.spin_dlg_indent.setSuffix("em")

        self.spin_dlg_margin = QDoubleSpinBox()
        self.spin_dlg_margin.setRange(0.0, 1.5)
        self.spin_dlg_margin.setSingleStep(0.05)
        self.spin_dlg_margin.setDecimals(2)
        self.spin_dlg_margin.setSuffix("em")

        self.chk_dlg_hanging = QCheckBox("대화문 내어쓰기 적용")

        self.spin_heading_size = QDoubleSpinBox()
        self.spin_heading_size.setRange(1.0, 2.4)
        self.spin_heading_size.setSingleStep(0.05)
        self.spin_heading_size.setDecimals(2)
        self.spin_heading_size.setSuffix("em")

        self.combo_heading_align = QComboBox()
        self.combo_heading_align.addItem("기본", "inherit")
        self.combo_heading_align.addItem("왼쪽", "left")
        self.combo_heading_align.addItem("가운데", "center")
        self.combo_heading_align.addItem("오른쪽", "right")

        self.spin_heading_top = QDoubleSpinBox()
        self.spin_heading_top.setRange(0.0, 5.0)
        self.spin_heading_top.setSingleStep(0.2)
        self.spin_heading_top.setDecimals(1)
        self.spin_heading_top.setSuffix("em")

        self.spin_heading_bottom = QDoubleSpinBox()
        self.spin_heading_bottom.setRange(0.0, 4.0)
        self.spin_heading_bottom.setSingleStep(0.2)
        self.spin_heading_bottom.setDecimals(1)
        self.spin_heading_bottom.setSuffix("em")

        self.spin_ruby_size = QDoubleSpinBox()
        self.spin_ruby_size.setRange(0.40, 0.90)
        self.spin_ruby_size.setSingleStep(0.05)
        self.spin_ruby_size.setDecimals(2)
        self.spin_ruby_size.setSuffix("em")

        self.edit_ruby_color = QLineEdit()

        self.spin_scene_margin = QDoubleSpinBox()
        self.spin_scene_margin.setRange(0.4, 4.0)
        self.spin_scene_margin.setSingleStep(0.2)
        self.spin_scene_margin.setDecimals(1)
        self.spin_scene_margin.setSuffix("em")

        self.spin_scene_spacing = QDoubleSpinBox()
        self.spin_scene_spacing.setRange(0.0, 1.0)
        self.spin_scene_spacing.setSingleStep(0.05)
        self.spin_scene_spacing.setDecimals(2)
        self.spin_scene_spacing.setSuffix("em")

        self.spin_illust_radius = QSpinBox()
        self.spin_illust_radius.setRange(0, 24)
        self.spin_illust_radius.setSuffix("px")

        self.chk_illust_border = QCheckBox("삽화 테두리 표시")
        self.chk_heading_keep = QCheckBox("제목 다음 문단 분리 방지")
        self.chk_widows = QCheckBox("외톨이 줄 방지")
        self.chk_line_strict = QCheckBox("엄격한 줄바꿈 규칙")
        self.chk_text_shadow = QCheckBox("부드러운 텍스트 명암")

        left_grid.addWidget(QLabel("사용자 글꼴"), 0, 0)
        left_grid.addWidget(self.edit_custom_font, 0, 1, 1, 3)
        left_grid.addWidget(QLabel("글자 굵기"), 1, 0)
        left_grid.addWidget(self.combo_font_weight, 1, 1)
        left_grid.addWidget(QLabel("줄바꿈 기준"), 1, 2)
        left_grid.addWidget(self.combo_word_break, 1, 3)
        left_grid.addWidget(QLabel("자간"), 2, 0)
        left_grid.addWidget(self.spin_letter_spacing, 2, 1)
        left_grid.addWidget(QLabel("어간"), 2, 2)
        left_grid.addWidget(self.spin_word_spacing, 2, 3)
        left_grid.addWidget(QLabel("대화문 들여쓰기"), 3, 0)
        left_grid.addWidget(self.spin_dlg_indent, 3, 1)
        left_grid.addWidget(QLabel("대화문 간격"), 3, 2)
        left_grid.addWidget(self.spin_dlg_margin, 3, 3)
        left_grid.addWidget(self.chk_dlg_hanging, 4, 0, 1, 2)
        left_grid.addWidget(self.chk_illust_border, 4, 2, 1, 2)
        left_grid.addWidget(QLabel("제목 크기"), 5, 0)
        left_grid.addWidget(self.spin_heading_size, 5, 1)
        left_grid.addWidget(QLabel("제목 정렬"), 5, 2)
        left_grid.addWidget(self.combo_heading_align, 5, 3)
        left_grid.addWidget(QLabel("제목 위 여백"), 6, 0)
        left_grid.addWidget(self.spin_heading_top, 6, 1)
        left_grid.addWidget(QLabel("제목 아래 여백"), 6, 2)
        left_grid.addWidget(self.spin_heading_bottom, 6, 3)
        left_grid.addWidget(QLabel("루비 크기"), 7, 0)
        left_grid.addWidget(self.spin_ruby_size, 7, 1)
        left_grid.addWidget(QLabel("루비 색상"), 7, 2)
        left_grid.addLayout(self._make_color_row(self.edit_ruby_color), 7, 3)
        left_grid.addWidget(QLabel("장면 여백"), 8, 0)
        left_grid.addWidget(self.spin_scene_margin, 8, 1)
        left_grid.addWidget(QLabel("장면 자간"), 8, 2)
        left_grid.addWidget(self.spin_scene_spacing, 8, 3)
        left_grid.addWidget(QLabel("모서리 둥글기"), 9, 0)
        left_grid.addWidget(self.spin_illust_radius, 9, 1)
        left_grid.addWidget(self.chk_heading_keep, 10, 0, 1, 2)
        left_grid.addWidget(self.chk_widows, 10, 2, 1, 2)
        left_grid.addWidget(self.chk_line_strict, 11, 0, 1, 2)
        left_grid.addWidget(self.chk_text_shadow, 11, 2, 1, 2)
        left_grid.setRowStretch(left_grid.rowCount(), 1)
        left_scroll.setWidget(left_body)
        layout.addWidget(left_scroll, 3)

        css_group = QGroupBox("사용자 정의 CSS")
        css_layout = QVBoxLayout(css_group)
        self.edit_custom_css = QPlainTextEdit()
        self.edit_custom_css.setPlaceholderText("p { text-align: justify; }")
        css_layout.addWidget(self.edit_custom_css, 1)
        layout.addWidget(css_group, 2)
        return page

    def _build_merge_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(10)

        left_group = QGroupBox("이어짐 옵션")
        left_layout = QVBoxLayout(left_group)
        left_layout.setSpacing(6)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("줄 연결 방식"))
        self.combo_merge_mode = QComboBox()
        self.combo_merge_mode.addItem("줄 끝 이어짐만", "end_only")
        self.combo_merge_mode.addItem("기본", "smart")
        self.combo_merge_mode.addItem("연결 안 함", "off")
        mode_row.addWidget(self.combo_merge_mode, 1)
        mode_row.addWidget(self._make_example_btn("epub_merge_mode"))
        left_layout.addLayout(mode_row)

        bulk_row = QHBoxLayout()
        btn_all_on = QPushButton("전체 선택")
        btn_all_off = QPushButton("전체 해제")
        btn_all_on.clicked.connect(lambda: self._set_all_merge_checks(True))
        btn_all_off.clicked.connect(lambda: self._set_all_merge_checks(False))
        bulk_row.addWidget(btn_all_on)
        bulk_row.addWidget(btn_all_off)
        bulk_row.addStretch()
        left_layout.addLayout(bulk_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_body = QWidget()
        grid = QGridLayout(scroll_body)
        grid.setSpacing(4)
        self.merge_checks: Dict[str, QCheckBox] = {}
        for row, (key, label, _default) in enumerate(_MERGE_CHECK_SPECS):
            chk = QCheckBox(label)
            self.merge_checks[key] = chk
            grid.addWidget(chk, row, 0)
            grid.addWidget(self._make_example_btn(key), row, 1)
        grid.setColumnStretch(0, 1)
        grid.setRowStretch(len(_MERGE_CHECK_SPECS), 1)
        scroll.setWidget(scroll_body)
        left_layout.addWidget(scroll, 1)
        layout.addWidget(left_group, 3)

        right_group = QGroupBox("추가 대화 괄호 목록")
        right_layout = QVBoxLayout(right_group)
        right_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.addWidget(QLabel("등록된 괄호 쌍"))
        header_row.addStretch()
        header_row.addWidget(self._make_example_btn("epub_extra_dialogue_pairs"))
        right_layout.addLayout(header_row)

        self.list_bracket_pairs = QListWidget()
        right_layout.addWidget(self.list_bracket_pairs, 1)

        input_row = QHBoxLayout()
        self.edit_pair_open = QLineEdit()
        self.edit_pair_open.setPlaceholderText("여는 기호")
        self.edit_pair_close = QLineEdit()
        self.edit_pair_close.setPlaceholderText("닫는 기호")
        input_row.addWidget(self.edit_pair_open)
        input_row.addWidget(self.edit_pair_close)
        right_layout.addLayout(input_row)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("추가")
        btn_remove = QPushButton("삭제")
        btn_add.clicked.connect(self._add_bracket_pair)
        btn_remove.clicked.connect(self._remove_selected_pair)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_remove)
        right_layout.addLayout(btn_row)
        layout.addWidget(right_group, 2)

        return page

    def _set_all_merge_checks(self, checked: bool):
        for chk in self.merge_checks.values():
            chk.setChecked(checked)

    def _pair_display(self, op: str, cl: str) -> str:
        return f"{op}  {cl}".strip()

    def _add_pair_item(self, op: str, cl: str):
        op = (op or "").strip()
        cl = (cl or "").strip()
        if not op and not cl:
            return
        for i in range(self.list_bracket_pairs.count()):
            data = self.list_bracket_pairs.item(i).data(Qt.ItemDataRole.UserRole)
            if data == [op, cl]:
                return
        item = QListWidgetItem(self._pair_display(op, cl))
        item.setData(Qt.ItemDataRole.UserRole, [op, cl])
        self.list_bracket_pairs.addItem(item)

    def _add_bracket_pair(self):
        op = self.edit_pair_open.text().strip()
        cl = self.edit_pair_close.text().strip()
        if not op and not cl:
            return
        self._add_pair_item(op, cl)
        self.edit_pair_open.clear()
        self.edit_pair_close.clear()

    def _remove_selected_pair(self):
        row = self.list_bracket_pairs.currentRow()
        if row >= 0:
            self.list_bracket_pairs.takeItem(row)

    def _get_bracket_pairs(self) -> List[List[str]]:
        pairs: List[List[str]] = []
        for i in range(self.list_bracket_pairs.count()):
            data = self.list_bracket_pairs.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, list) and len(data) >= 2:
                pairs.append([str(data[0]), str(data[1])])
        return pairs

    def get_config(self) -> Dict:
        pairs = self._get_bracket_pairs()
        result = {
            "epub_writing_mode": self.combo_writing.currentData(),
            "epub_font_family": self.combo_font.currentData(),
            "epub_custom_font_name": self.edit_custom_font.text().strip(),
            "epub_font_size_pct": self.spin_font_size.value(),
            "epub_font_weight": self.combo_font_weight.currentData(),
            "epub_line_height": self.spin_line_height.value(),
            "epub_letter_spacing_em": self.spin_letter_spacing.value(),
            "epub_word_spacing_em": self.spin_word_spacing.value(),
            "epub_text_align": self.combo_text_align.currentData(),
            "epub_word_break": self.combo_word_break.currentData(),
            "epub_heading_style": self.combo_heading.currentData(),
            "epub_heading_size_em": self.spin_heading_size.value(),
            "epub_heading_align": self.combo_heading_align.currentData(),
            "epub_heading_margin_top_em": self.spin_heading_top.value(),
            "epub_heading_margin_bottom_em": self.spin_heading_bottom.value(),
            "epub_subheading_style": self.combo_subheading.currentData(),
            "epub_ruby_size_em": self.spin_ruby_size.value(),
            "epub_ruby_color": self.edit_ruby_color.text().strip(),
            "scene_break_style": self.combo_scene.currentData(),
            "epub_scene_break_margin_em": self.spin_scene_margin.value(),
            "epub_scene_break_spacing_em": self.spin_scene_spacing.value(),
            "epub_text_indent_em": self.spin_indent.value(),
            "epub_para_margin_em": self.spin_para_bottom.value(),
            "epub_para_margin_top_em": self.spin_para_top.value(),
            "epub_para_margin_bottom_em": self.spin_para_bottom.value(),
            "epub_body_margin_em": self.spin_body_margin.value(),
            "epub_body_margin_h_em": self.spin_body_margin_h.value(),
            "epub_no_indent_dialogue": self.chk_no_indent_dlg.isChecked(),
            "epub_no_indent_dash_dialogue": self.chk_no_indent_dash.isChecked(),
            "epub_dialogue_indent_em": self.spin_dlg_indent.value(),
            "epub_dialogue_hanging_indent": self.chk_dlg_hanging.isChecked(),
            "epub_dialogue_margin_em": self.spin_dlg_margin.value(),
            "epub_chapter_page_break": self.chk_chap_break.isChecked(),
            "epub_illust_page_break": self.chk_illust_break.isChecked(),
            "epub_cover_enabled": self.chk_cover.isChecked(),
            "epub_illust_separate_page": self.chk_illust_separate.isChecked(),
            "epub_illust_max_width_pct": self.spin_illust_w.value(),
            "epub_illust_max_height_vh": self.spin_illust_h.value(),
            "epub_illust_margin_em": self.spin_illust_margin.value(),
            "epub_illust_align": self.combo_illust_align.currentData(),
            "epub_illust_border_radius_px": self.spin_illust_radius.value(),
            "epub_illust_border_enabled": self.chk_illust_border.isChecked(),
            "epub_heading_keep_with_next": self.chk_heading_keep.isChecked(),
            "epub_widows_orphans": self.chk_widows.isChecked(),
            "epub_line_break_strict": self.chk_line_strict.isChecked(),
            "epub_text_shadow_soft": self.chk_text_shadow.isChecked(),
            "epub_custom_css": self.edit_custom_css.toPlainText(),
            "epub_merge_mode": self.combo_merge_mode.currentData(),
            "epub_extra_dialogue_pairs": pairs,
            "epub_extra_dialogue_openers": "".join(op for op, _ in pairs if op),
            "epub_extra_dialogue_closers": "".join(cl for _, cl in pairs if cl),
        }
        for key, chk in self.merge_checks.items():
            result[key] = chk.isChecked()
        return result

    def set_config(self, s: Dict):
        for combo, key, default in [
            (self.combo_writing, "epub_writing_mode", "horizontal"),
            (self.combo_font, "epub_font_family", "serif"),
            (self.combo_font_weight, "epub_font_weight", "normal"),
            (self.combo_text_align, "epub_text_align", "inherit"),
            (self.combo_word_break, "epub_word_break", "normal"),
            (self.combo_heading, "epub_heading_style", "underline"),
            (self.combo_heading_align, "epub_heading_align", "inherit"),
            (self.combo_subheading, "epub_subheading_style", "simple"),
            (self.combo_scene, "scene_break_style", "stars"),
            (self.combo_illust_align, "epub_illust_align", "center"),
            (self.combo_merge_mode, "epub_merge_mode", "end_only"),
        ]:
            idx = combo.findData(s.get(key, default))
            if idx >= 0:
                combo.setCurrentIndex(idx)

        base_para = float(s.get("epub_para_margin_em", 0.30))
        base_body = float(s.get("epub_body_margin_em", 1.2))
        self.edit_custom_font.setText(str(s.get("epub_custom_font_name", "") or ""))
        self.edit_ruby_color.setText(str(s.get("epub_ruby_color", "") or ""))
        self.edit_custom_css.setPlainText(str(s.get("epub_custom_css", "") or ""))

        self.spin_font_size.setValue(int(s.get("epub_font_size_pct", 100)))
        self.spin_line_height.setValue(float(s.get("epub_line_height", 1.85)))
        self.spin_letter_spacing.setValue(float(s.get("epub_letter_spacing_em", 0.0)))
        self.spin_word_spacing.setValue(float(s.get("epub_word_spacing_em", 0.0)))
        self.spin_indent.setValue(float(s.get("epub_text_indent_em", 1.0)))
        self.spin_para_top.setValue(float(s.get("epub_para_margin_top_em", base_para)))
        self.spin_para_bottom.setValue(float(s.get("epub_para_margin_bottom_em", base_para)))
        self.spin_body_margin.setValue(base_body)
        self.spin_body_margin_h.setValue(float(s.get("epub_body_margin_h_em", base_body)))
        self.spin_dlg_indent.setValue(float(s.get("epub_dialogue_indent_em", 0.0)))
        self.spin_dlg_margin.setValue(float(s.get("epub_dialogue_margin_em", base_para)))
        self.spin_heading_size.setValue(float(s.get("epub_heading_size_em", 1.45)))
        self.spin_heading_top.setValue(float(s.get("epub_heading_margin_top_em", 1.6)))
        self.spin_heading_bottom.setValue(float(s.get("epub_heading_margin_bottom_em", 1.4)))
        self.spin_ruby_size.setValue(float(s.get("epub_ruby_size_em", 0.55)))
        self.spin_scene_margin.setValue(float(s.get("epub_scene_break_margin_em", 1.6)))
        self.spin_scene_spacing.setValue(float(s.get("epub_scene_break_spacing_em", 0.35)))
        self.spin_illust_w.setValue(int(s.get("epub_illust_max_width_pct", 100)))
        self.spin_illust_h.setValue(int(s.get("epub_illust_max_height_vh", 94)))
        self.spin_illust_margin.setValue(float(s.get("epub_illust_margin_em", 1.0)))
        self.spin_illust_radius.setValue(int(s.get("epub_illust_border_radius_px", 0)))

        self.chk_no_indent_dlg.setChecked(bool(s.get("epub_no_indent_dialogue", True)))
        self.chk_no_indent_dash.setChecked(bool(s.get("epub_no_indent_dash_dialogue", False)))
        self.chk_dlg_hanging.setChecked(bool(s.get("epub_dialogue_hanging_indent", False)))
        self.chk_chap_break.setChecked(bool(s.get("epub_chapter_page_break", True)))
        self.chk_illust_break.setChecked(bool(s.get("epub_illust_page_break", True)))
        self.chk_cover.setChecked(bool(s.get("epub_cover_enabled", True)))
        self.chk_illust_separate.setChecked(bool(s.get("epub_illust_separate_page", False)))
        self.chk_illust_border.setChecked(bool(s.get("epub_illust_border_enabled", False)))
        self.chk_heading_keep.setChecked(bool(s.get("epub_heading_keep_with_next", True)))
        self.chk_widows.setChecked(bool(s.get("epub_widows_orphans", False)))
        self.chk_line_strict.setChecked(bool(s.get("epub_line_break_strict", False)))
        self.chk_text_shadow.setChecked(bool(s.get("epub_text_shadow_soft", False)))

        for key, _label, default in _MERGE_CHECK_SPECS:
            self.merge_checks[key].setChecked(bool(s.get(key, default)))

        self.list_bracket_pairs.clear()
        raw_pairs = s.get("epub_extra_dialogue_pairs", [])
        if isinstance(raw_pairs, list) and raw_pairs:
            for item in raw_pairs:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    self._add_pair_item(str(item[0]), str(item[1]))
        else:
            eo = str(s.get("epub_extra_dialogue_openers", "") or "")
            ec = str(s.get("epub_extra_dialogue_closers", "") or "")
            max_len = max(len(eo), len(ec))
            for i in range(max_len):
                op = eo[i] if i < len(eo) else ""
                cl = ec[i] if i < len(ec) else ""
                self._add_pair_item(op, cl)
