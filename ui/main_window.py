from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMainWindow, QTabWidget

from core.config.paths import cleanup_session_tmp, cleanup_stale_tmp, ensure_app_dirs
from core.config.settings import load_app_settings, save_app_settings
from core.vision.cache_store import close_cache_db
from ui.tabs.convert import ConvertTab
from ui.tabs.web_script import WebScriptTab
from ui.tabs.info import InfoTab
from load_update import start_update_check


class MainWindow(QMainWindow):
    def __init__(self, settings_path: Path):
        super().__init__()
        self.settings_path = settings_path
        self.setWindowTitle("Mine BookWalker Downloader")
        self.resize(1140, 780)

        ensure_app_dirs()
        cleanup_stale_tmp()
        self.app_settings = load_app_settings(self.settings_path)

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.tab_convert = ConvertTab(self.app_settings)
        self.tab_web = WebScriptTab(self.app_settings)
        self.tab_info = InfoTab(self.app_settings)

        self.tab_convert.settingsChanged.connect(self._save_settings)
        self.tab_web.settingsChanged.connect(self._save_settings)

        self.tabs.addTab(self.tab_convert, "변환")
        self.tabs.addTab(self.tab_web, "다운로더")
        self.tabs.addTab(self.tab_info, "정보")
        QTimer.singleShot(400, lambda: start_update_check(self))

    def _save_settings(self):
        self.app_settings.update(self.tab_convert.collect_settings())
        self.app_settings.update(self.tab_web.collect_settings())
        save_app_settings(self.settings_path, self.app_settings)

    def closeEvent(self, event):
        from ui.workers.safe_thread import shutdown_all_safe_threads
        if hasattr(self, "tab_web") and hasattr(self.tab_web, "shutdown"):
            self.tab_web.shutdown()
        if hasattr(self.tab_convert, "shutdown_preview_workers"):
            self.tab_convert.shutdown_preview_workers()
        if hasattr(self.tab_convert, "shutdown_live_progress"):
            self.tab_convert.shutdown_live_progress()
        shutdown_all_safe_threads(3000)
        close_cache_db()
        cleanup_session_tmp()
        self._save_settings()
        super().closeEvent(event)