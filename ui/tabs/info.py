from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from path_clean import resource_path

version = ""
update = ""

with open(resource_path("MD", "update.md"), "r", encoding="UTF-8") as F:
    data = F.read()
    F_line = data.splitlines()[0]
    version = F_line[F_line.find("v") : F_line.rfind("__")]
    update = data

github_url = "https://github.com/Minekmj/Mine-BookWalker-Downloader"
releases_url = "https://github.com/Minekmj/Mine-BookWalker-Downloader/releases"

class InfoTab(QWidget):
    settingsChanged = Signal()

    def __init__(self, initial_settings=None, parent=None):
        super().__init__(parent)
        initial_settings = initial_settings or {}
        root = QVBoxLayout(self)
        root.setSpacing(16)

        info_group = QGroupBox("프로그램 정보 및 업데이트")
        info_layout = QVBoxLayout(info_group)

        info_layout.addWidget(QLabel(f"현재 버전: {version}"))
        
        links_layout = QHBoxLayout()
        github_button = QPushButton("GitHub 페이지 바로가기")
        github_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(github_url)))
        releases_button = QPushButton("릴리스 바로가기")
        releases_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(releases_url)))
        links_layout.addWidget(github_button)
        links_layout.addWidget(releases_button)
        info_layout.addLayout(links_layout)

        info_layout.addWidget(QLabel("업데이트 내역"))
        self.update_notes = QPlainTextEdit()
        self.update_notes.setReadOnly(True)
        self.update_notes.setPlainText(update)
        info_layout.addWidget(self.update_notes)
        root.addWidget(info_group)
        