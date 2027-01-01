from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

MERGE_EXAMPLES = {
    "epub_merge_mode": {
        "title": "줄 연결 방식",
        "tabs": [
            (
                "줄 끝 이어짐만",
                "end_only",
                "《이번 전생자도 제 목소리가 들리는 존재는 없는 것 같네요》",
                "응응?",
                "《이번 전생자도 제 목소리가 들리는 존재는 없는 것 같네요》\n응응?",
            ),
            (
                "기본",
                "smart",
                "오른손 안에 든 칩이 희미하게 빛나며",
                "조용히 진동하기 시작했다.",
                "오른손 안에 든 칩이 희미하게 빛나며조용히 진동하기 시작했다.",
            ),
            (
                "연결 안 함",
                "off",
                "아직 문장이 끝나지 않아서,",
                "다음 줄로 계속 이어지는 상황이다.",
                "아직 문장이 끝나지 않아서,\n다음 줄로 계속 이어지는 상황이다.",
            ),
        ],
    },
    "epub_merge_stop_at_dialogue_close": {
        "title": "닫는 괄호 뒤 연결 금지",
        "on": (
            "《당신은…… 제 목소리가 들리는 것입니까?》",
            "『들린다.』",
            "《당신은…… 제 목소리가 들리는 것입니까?》\n『들린다.』",
        ),
        "off": (
            "《당신은…… 제 목소리가 들리는 것입니까?》",
            "『들린다.』",
            "《당신은…… 제 목소리가 들리는 것입니까?》『들린다.』",
        ),
    },
    "epub_merge_stop_before_dialogue_open": {
        "title": "여는 괄호 앞 연결 금지",
        "on": (
            "그는 잠시 망설이다가 입을 열었다",
            "『잠깐만 기다려 줘.』",
            "그는 잠시 망설이다가 입을 열었다\n『잠깐만 기다려 줘.』",
        ),
        "off": (
            "그는 잠시 망설이다가 입을 열었다",
            "『잠깐만 기다려 줘.』",
            "그는 잠시 망설이다가 입을 열었다『잠깐만 기다려 줘.』",
        ),
    },
    "epub_merge_stop_before_dash_dialogue": {
        "title": "대시 대화 앞 연결 금지",
        "on": (
            "어둠 속에서 문득 목소리가 울렸다",
            "——거기 누구 있어?",
            "어둠 속에서 문득 목소리가 울렸다\n——거기 누구 있어?",
        ),
        "off": (
            "어둠 속에서 문득 목소리가 울렸다——",
            "——거기 누구 있어?",
            "어둠 속에서 문득 목소리가 울렸다————거기 누구 있어?",
        ),
    },
    "epub_merge_dash_only_with_prev_dash": {
        "title": "이전 줄 줄표 있을 때만 줄표 연결",
        "on": (
            "평범한 문장이 그대로 끝나지 않은 채",
            "——갑자기 줄표로 시작하는 문장.",
            "평범한 문장이 그대로 끝나지 않은 채\n——갑자기 줄표로 시작하는 문장.",
        ),
        "off": (
            "기기를 수리한 다음 조작해 『릴리스』하는——",
            "——것이 가능했을 것이다.",
            "기기를 수리한 다음 조작해 『릴리스』하는————것이 가능했을 것이다.",
        ),
    },
    "epub_merge_dash_exclude_dialogue": {
        "title": "줄표 연결에서 대화문 제외",
        "on": (
            "——지구권에 충전합니다——멈춰 주세요……!",
            "——유키는 『시간정지』로 붕괴를 멈추었다.",
            "——지구권에 충전합니다——멈춰 주세요……!\n——유키는 『시간정지』로 붕괴를 멈추었다.",
        ),
        "off": (
            "「열린 대사인데",
            "——갑자기 이어지는 줄표」",
            "「열린 대사인데——갑자기 이어지는 줄표」",
        ),
    },
    "epub_merge_on_ellipsis_end": {
        "title": "말줄임표 끝 연결 허용",
        "on": (
            "아뇨! 그러니까, 저를 버리지 마세요……",
            "그 말을 끝으로 정적이 내려앉았다.",
            "아뇨! 그러니까, 저를 버리지 마세요……그 말을 끝으로 정적이 내려앉았다.",
        ),
        "off": (
            "아뇨! 그러니까, 저를 버리지 마세요……",
            "그 말을 끝으로 정적이 내려앉았다.",
            "아뇨! 그러니까, 저를 버리지 마세요……\n그 말을 끝으로 정적이 내려앉았다.",
        ),
    },
    "epub_merge_on_dash_end": {
        "title": "줄표 끝 연결 허용",
        "on": (
            "기기를 수리한 다음 조작해 『릴리스』하는——",
            "것이 가능했을 것이다.",
            "기기를 수리한 다음 조작해 『릴리스』하는——것이 가능했을 것이다.",
        ),
        "off": (
            "기기를 수리한 다음 조작해 『릴리스』하는——",
            "것이 가능했을 것이다.",
            "기기를 수리한 다음 조작해 『릴리스』하는——\n것이 가능했을 것이다.",
        ),
    },
    "epub_merge_on_comma_end": {
        "title": "쉼표·구두점 끝 연결 허용",
        "on": (
            "오른손 안에 든 칩을 바라보며,",
            "나는 천천히 숨을 들이쉬었다.",
            "오른손 안에 든 칩을 바라보며,나는 천천히 숨을 들이쉬었다.",
        ),
        "off": (
            "오른손 안에 든 칩을 바라보며,",
            "나는 천천히 숨을 들이쉬었다.",
            "오른손 안에 든 칩을 바라보며,\n나는 천천히 숨을 들이쉬었다.",
        ),
    },
    "epub_merge_on_unclosed_bracket": {
        "title": "닫히지 않은 괄호 연결 허용",
        "on": (
            "《하지만 만약 이야기할 수 있다면……",
            "필멸의 자여, 라고 불러볼까나》",
            "《하지만 만약 이야기할 수 있다면……필멸의 자여, 라고 불러볼까나》",
        ),
        "off": (
            "《하지만 만약 이야기할 수 있다면……",
            "필멸의 자여, 라고 불러볼까나》",
            "《하지만 만약 이야기할 수 있다면……\n필멸의 자여, 라고 불러볼까나》",
        ),
    },
    "epub_merge_on_ends_open": {
        "title": "열린 끝 표시 연결 허용",
        "on": (
            "이전 줄이 페이지 끝에서 잘린 문장",
            "으로 자연스럽게 이어진다.",
            "이전 줄이 페이지 끝에서 잘린 문장으로 자연스럽게 이어진다.",
        ),
        "off": (
            "이전 줄이 페이지 끝에서 잘린 문장",
            "으로 자연스럽게 이어진다.",
            "이전 줄이 페이지 끝에서 잘린 문장\n으로 자연스럽게 이어진다.",
        ),
    },
    "epub_merge_on_post_quote_cont": {
        "title": "닫는 괄호 뒤 조사·이어말 연결 허용",
        "on": (
            "『괜찮아』",
            "라고 그는 작게 중얼거렸다.",
            "『괜찮아』라고 그는 작게 중얼거렸다.",
        ),
        "off": (
            "『괜찮아』",
            "라고 그는 작게 중얼거렸다.",
            "『괜찮아』\n라고 그는 작게 중얼거렸다.",
        ),
    },
    "epub_merge_on_inline_quote_cont": {
        "title": "서술문 인용 괄호 연결 허용",
        "on": (
            "그것은 분명",
            "『절대공간』이라고 불리는 기술이었다.",
            "그것은 분명『절대공간』이라고 불리는 기술이었다.",
        ),
        "off": (
            "그것은 분명",
            "『절대공간』이라고 불리는 기술이었다.",
            "그것은 분명\n『절대공간』이라고 불리는 기술이었다.",
        ),
    },
    "epub_merge_stop_at_indent": {
        "title": "들여쓰기 줄 앞 연결 금지",
        "on": (
            "잠시 바람이 불어왔다",
            "　그녀는 고개를 들어 하늘을 보았다.",
            "잠시 바람이 불어왔다\n　그녀는 고개를 들어 하늘을 보았다.",
        ),
        "off": (
            "잠시 바람이 불어왔다",
            "　그녀는 고개를 들어 하늘을 보았다.",
            "잠시 바람이 불어왔다　그녀는 고개를 들어 하늘을 보았다.",
        ),
    },
    "epub_merge_stop_at_sentence_end": {
        "title": "문장 종결 부호 뒤 연결 금지",
        "on": (
            "시간 정지가 풀렸다.",
            "하지만 그것은 임시방편에 불과했다.",
            "시간 정지가 풀렸다.\n하지만 그것은 임시방편에 불과했다.",
        ),
        "off": (
            "시간 정지가 풀렸다.",
            "하지만 그것은 임시방편에 불과했다.",
            "시간 정지가 풀렸다.하지만 그것은 임시방편에 불과했다.",
        ),
    },
    "epub_merge_stop_at_symbol_prefix": {
        "title": "기호·번호 시작 줄 앞 연결 금지",
        "on": (
            "다음 항목을 확인하자",
            "◆ 첫 번째 단서",
            "다음 항목을 확인하자\n◆ 첫 번째 단서",
        ),
        "off": (
            "다음 항목을 확인하자",
            "◆ 첫 번째 단서",
            "다음 항목을 확인하자◆ 첫 번째 단서",
        ),
    },
    "epub_merge_allow_cross_page": {
        "title": "페이지 넘어갈 때 연결 허용",
        "on": (
            "오른손 안에는 몇 센티미터짜리 IC 칩",
            "이 담겨 있었다.",
            "오른손 안에는 몇 센티미터짜리 IC 칩이 담겨 있었다.",
        ),
        "off": (
            "오른손 안에는 몇 센티미터짜리 IC 칩",
            "이 담겨 있었다.",
            "오른손 안에는 몇 센티미터짜리 IC 칩\n이 담겨 있었다.",
        ),
    },
    "epub_merge_smart_strong_start": {
        "title": "어미·조사 시작 줄 연결 허용",
        "on": (
            "전자 회로가 괴사해 있었",
            "다.",
            "전자 회로가 괴사해 있었다.",
        ),
        "off": (
            "전자 회로가 괴사해 있었",
            "다.",
            "전자 회로가 괴사해 있었\n다.",
        ),
    },
    "epub_merge_smart_short_line": {
        "title": "짧은 줄 연결 금지",
        "on": (
            "제1장",
            "그날의 시작이었다.",
            "제1장\n그날의 시작이었다.",
        ),
        "off": (
            "제1장",
            "그날의 시작이었다.",
            "제1장그날의 시작이었다.",
        ),
    },
    "epub_extra_dialogue_pairs": {
        "title": "추가 대화 괄호",
        "on": (
            "⟦이건 사용자 지정 대화입니다⟧",
            "다음 문장이 이어진다.",
            "⟦이건 사용자 지정 대화입니다⟧\n다음 문장이 이어진다.",
        ),
        "off": (
            "⟦이건 사용자 지정 대화입니다⟧",
            "다음 문장이 이어진다.",
            "⟦이건 사용자 지정 대화입니다⟧다음 문장이 이어진다.",
        ),
    },
}


class MergeExampleDialog(QDialog):

    def __init__(self, option_key: str, parent=None, initial_enabled: bool = True, initial_mode: str = "end_only"):
        super().__init__(parent)
        info = MERGE_EXAMPLES.get(option_key) or {
            "title": "예시",
            "on": ("첫 번째 줄 예시", "두 번째 줄 예시", "첫 번째 줄 예시\n두 번째 줄 예시"),
            "off": ("첫 번째 줄 예시", "두 번째 줄 예시", "첫 번째 줄 예시두 번째 줄 예시"),
        }
        self.setWindowTitle(f"예시 - {info['title']}")
        self.resize(540, 320)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        tabs = QTabWidget()
        if "tabs" in info:
            selected_idx = 0
            for idx, (label, mode_val, l1, l2, res) in enumerate(info["tabs"]):
                tabs.addTab(self._build_case_tab(l1, l2, res), label)
                if mode_val == initial_mode:
                    selected_idx = idx
            tabs.setCurrentIndex(selected_idx)
        else:
            tabs.addTab(self._build_case_tab(*info["on"]), "켬")
            tabs.addTab(self._build_case_tab(*info["off"]), "끔")
            tabs.setCurrentIndex(0 if initial_enabled else 1)

        root.addWidget(tabs, 1)

        close_btn = QPushButton("닫기")
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn)

    def _build_case_tab(self, line1: str, line2: str, result: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(8)

        layout.addWidget(QLabel("이전 줄"))
        layout.addWidget(self._make_box(line1))

        layout.addWidget(QLabel("다음 줄"))
        layout.addWidget(self._make_box(line2))

        layout.addWidget(QLabel("결과"))
        layout.addWidget(self._make_box(result))
        layout.addStretch()
        return page

    def _make_box(self, text: str) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        box_layout = QVBoxLayout(frame)
        box_layout.setContentsMargins(10, 8, 10, 8)
        label = QLabel(text)
        label.setWordWrap(True)
        box_layout.addWidget(label)
        return frame
