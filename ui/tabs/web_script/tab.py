from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import base64
import json
import os
import platform
import re
import subprocess
import threading
from PySide6.QtCore import Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget
from core.config.paths import OUT_IMG, ROOT_DIR
from ui.tabs.web_script.template import render_web_script

DEFAULT_CROP_SETTINGS = {
    "horizontal": {"top": 0, "bottom": 0, "left": 0, "right": 0},
    "vertical": {"top": 0, "bottom": 0, "left": 0, "right": 0},
}


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip())
    return cleaned.strip(". ") or "untitled"


def _open_folder_in_explorer(folder_path: Path) -> None:
    system = platform.system()
    if system == "Windows":
        os.startfile(str(folder_path))
    elif system == "Darwin":
        subprocess.Popen(["open", str(folder_path)])
    else:
        subprocess.Popen(["xdg-open", str(folder_path)])


class WebScriptTab(QWidget):
    settingsChanged = Signal()

    def __init__(self, initial_settings=None, parent=None):
        super().__init__(parent)
        initial_settings = initial_settings or {}
        self._http_server = None
        self._write_pool = None
        self._server_thread = None
        self._server_port = self._start_save_server()
        root = QVBoxLayout(self)
        root.setSpacing(16)
        self.combo_dpr = QComboBox()

        self.combo_dpr.hide()

        self.combo_dpr.addItem("4x 최고화질", 6)
        self.combo_dpr.addItem("3x 초고화질", 5)
        self.combo_dpr.addItem("2x 고화질", 4)
        self.combo_dpr.addItem("1x 원본", 3)

        self.combo_dpr.setCurrentIndex(3)

        self.spin_idle = QSpinBox()
        self.spin_idle.setRange(5, 10000)
        self.spin_idle.setSingleStep(50)
        self.spin_idle.setValue(int(initial_settings.get("web_idle_ms", 2000)))
        self.spin_idle.setSuffix(" ms")
        self.spin_min_wait = QSpinBox()
        self.spin_min_wait.setRange(5, 5000)
        self.spin_min_wait.setSingleStep(50)
        self.spin_min_wait.setValue(int(initial_settings.get("web_min_wait_ms", 600)))
        self.spin_min_wait.setSuffix(" ms")
        self.spin_start_page = QSpinBox()
        self.spin_start_page.setRange(1, 999999)
        self.spin_start_page.setValue(max(1, int(initial_settings.get("web_start_page", 1))))
        self.spin_start_page.setSuffix(" 페이지부터")
        self.chk_wide_illust = QCheckBox("가로로 긴 삽화 찍기")
        self.chk_wide_illust.setChecked(bool(initial_settings.get("web_wide_illust", False)))
        self.chk_wide_illust.setToolTip("좌우 커트라인 경계에서 흰색이 아닌 픽셀이 20px 이상 연속 검출되면 가로 크롭을 0px로 해제해 전체 폭으로 캡처합니다.")
        init_auto_fit = bool(initial_settings.get("web_auto_fit_on_start", True))
        init_load_prev = bool(initial_settings.get("web_load_prev_crop", False))
        if init_auto_fit and init_load_prev:
            init_load_prev = False
        self.chk_auto_fit_on_start = QCheckBox("시작시 자동 여백 맞춤")
        self.chk_auto_fit_on_start.setChecked(init_auto_fit)
        self.chk_load_prev_crop = QCheckBox("이전 여백 불러오기")
        self.chk_load_prev_crop.setChecked(init_load_prev)
        self.chk_resume_page = QCheckBox("페이지 이어서 하기")
        self.chk_resume_page.setChecked(bool(initial_settings.get("web_resume_page", False)))
        self.chk_resume_auto = QCheckBox("자동으로 페이지 이어서 하기")
        self.chk_resume_auto.setChecked(bool(initial_settings.get("web_resume_auto", False)))
        self.chk_resume_jump_to_page = QCheckBox("이어서 할 시 해당 페이지 부터 찍기")
        self.chk_resume_jump_to_page.setChecked(bool(initial_settings.get("web_resume_jump_to_page", True)))
        resume_auto_wrap = QWidget()
        resume_auto_layout = QHBoxLayout(resume_auto_wrap)
        resume_auto_layout.setContentsMargins(20, 0, 0, 0)
        resume_auto_layout.setSpacing(0)
        resume_auto_layout.addWidget(self.chk_resume_auto)
        resume_sub_wrap = QWidget()
        resume_sub_layout = QHBoxLayout(resume_sub_wrap)
        resume_sub_layout.setContentsMargins(20, 0, 0, 0)
        resume_sub_layout.setSpacing(0)
        resume_sub_layout.addWidget(self.chk_resume_jump_to_page)
        for widget in (self.combo_dpr, self.spin_idle, self.spin_min_wait, self.spin_start_page):
            widget.setMinimumHeight(32)
        cfg_box = QGroupBox("스크립트 설정")
        form = QFormLayout(cfg_box)
        form.setContentsMargins(18, 22, 18, 16)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)
        form.addRow("", self.combo_dpr)
        form.addRow("네트워크 대기", self.spin_idle)
        form.addRow("최소 대기 시간", self.spin_min_wait)
        form.addRow("여백", self.chk_auto_fit_on_start)
        form.addRow("", self.chk_load_prev_crop)
        form.addRow("이어하기", self.chk_resume_page)
        form.addRow("", resume_auto_wrap)
        form.addRow("", resume_sub_wrap)
        form.addRow("이어하기 시작 번호", self.spin_start_page)
        form.addRow("가로 긴 삽화", self.chk_wide_illust)
        root.addWidget(cfg_box)
        script_box = QGroupBox("생성된 자바스크립트 코드")
        sv = QVBoxLayout(script_box)
        sv.setContentsMargins(18, 22, 18, 16)
        sv.setSpacing(12)
        self.script_edit = QPlainTextEdit()
        self.script_edit.setReadOnly(True)
        script_font = QFont("Consolas")
        script_font.setStyleHint(QFont.StyleHint.Monospace)
        self.script_edit.setFont(script_font)
        self.script_edit.setMinimumHeight(180)
        sv.addWidget(self.script_edit, 1)
        self.btn_copy = QPushButton("클립보드에 복사")
        self.btn_copy.setObjectName("primaryBtn")
        self.btn_copy.setMinimumHeight(38)
        self.btn_copy.clicked.connect(self._copy_to_clipboard)
        sv.addWidget(self.btn_copy)
        hint = QLabel("붙여넣기가 막히면 뷰어 콘솔에 allow pasting 을 입력하고 Enter 후 다시 붙여넣으세요.")
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        sv.addWidget(hint)
        root.addWidget(script_box, 1)
        self.combo_dpr.currentIndexChanged.connect(self._on_config_changed)
        self.spin_idle.valueChanged.connect(self._on_config_changed)
        self.spin_min_wait.valueChanged.connect(self._on_config_changed)
        self.spin_start_page.valueChanged.connect(self._on_config_changed)
        self.chk_wide_illust.toggled.connect(self._on_config_changed)
        self.chk_auto_fit_on_start.toggled.connect(self._on_auto_fit_toggled)
        self.chk_load_prev_crop.toggled.connect(self._on_load_prev_crop_toggled)
        self.chk_resume_page.toggled.connect(self._on_resume_toggled)
        self.chk_resume_auto.toggled.connect(self._on_resume_toggled)
        self.chk_resume_jump_to_page.toggled.connect(self._on_config_changed)
        self._update_resume_controls()
        self._regenerate_script()

    def _on_auto_fit_toggled(self, checked):
        if checked and self.chk_load_prev_crop.isChecked():
            self.chk_load_prev_crop.blockSignals(True)
            self.chk_load_prev_crop.setChecked(False)
            self.chk_load_prev_crop.blockSignals(False)
        self._on_config_changed()

    def _on_load_prev_crop_toggled(self, checked):
        if checked and self.chk_auto_fit_on_start.isChecked():
            self.chk_auto_fit_on_start.blockSignals(True)
            self.chk_auto_fit_on_start.setChecked(False)
            self.chk_auto_fit_on_start.blockSignals(False)
        self._on_config_changed()

    def _update_resume_controls(self):
        resume_on = self.chk_resume_page.isChecked()
        auto_on = self.chk_resume_auto.isChecked()
        self.chk_resume_auto.setEnabled(resume_on)
        self.chk_resume_jump_to_page.setEnabled(resume_on)
        self.spin_start_page.setEnabled(resume_on and not auto_on)

    def _on_resume_toggled(self, *args):
        self._update_resume_controls()
        self._on_config_changed()

    def _on_config_changed(self, *args):
        self._regenerate_script()
        self.settingsChanged.emit()

    def collect_settings(self):
        auto_fit = self.chk_auto_fit_on_start.isChecked()
        load_prev = self.chk_load_prev_crop.isChecked() and not auto_fit
        return {
            "web_dpr_scale": int(self.combo_dpr.currentData()),
            "web_idle_ms": self.spin_idle.value(),
            "web_min_wait_ms": self.spin_min_wait.value(),
            "web_start_page": self.spin_start_page.value(),
            "web_wide_illust": self.chk_wide_illust.isChecked(),
            "web_auto_fit_on_start": auto_fit,
            "web_load_prev_crop": load_prev,
            "web_resume_page": self.chk_resume_page.isChecked(),
            "web_resume_auto": self.chk_resume_auto.isChecked(),
            "web_resume_jump_to_page": self.chk_resume_jump_to_page.isChecked(),
        }

    def shutdown(self):
        srv = getattr(self, "_http_server", None)
        if srv is not None:
            self._http_server = None
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        pool = getattr(self, "_write_pool", None)
        if pool is not None:
            self._write_pool = None
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _start_save_server(self) -> int:
        base_dir = Path(OUT_IMG)
        setting_path = Path(ROOT_DIR) / "web_crop_settings.json"
        setting_lock = threading.Lock()
        write_pool = ThreadPoolExecutor(max_workers=8)
        self._write_pool = write_pool
        created_dirs = set()
        dirs_lock = threading.Lock()

        def _cleanup_old_files(out_dir: Path):
            try:
                for old_file in out_dir.glob("*.old"):
                    if old_file.is_file():
                        try:
                            old_file.unlink()
                        except OSError:
                            pass
            except OSError:
                pass

        def _ensure_dir(out_dir: Path):
            key = str(out_dir)
            if key in created_dirs:
                return
            with dirs_lock:
                if key not in created_dirs:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    _cleanup_old_files(out_dir)
                    created_dirs.add(key)

        def _write_image_task(out_dir: Path, filename: str, raw: bytes):
            _ensure_dir(out_dir)
            target = out_dir / filename
            if target.exists():
                old_target = target.with_name(target.name + ".old")
                try:
                    if old_target.exists():
                        old_target.unlink()
                    target.replace(old_target)
                except OSError:
                    pass
            try:
                target.write_bytes(raw)
            except OSError:
                old_target = target.with_name(target.name + ".old")
                try:
                    if old_target.exists():
                        old_target.unlink()
                    if target.exists():
                        target.replace(old_target)
                except OSError:
                    pass
                target.write_bytes(raw)

        def _read_crop_settings() -> dict:
            with setting_lock:
                if not setting_path.is_file():
                    return {k: dict(v) for k, v in DEFAULT_CROP_SETTINGS.items()}
                try:
                    loaded = json.loads(setting_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        return loaded
                except Exception:
                    pass
                return {k: dict(v) for k, v in DEFAULT_CROP_SETTINGS.items()}

        def _write_crop_settings(payload: dict):
            data = payload.get("setting", payload) if isinstance(payload, dict) else {}
            if not isinstance(data, dict):
                data = {}
            with setting_lock:
                setting_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = setting_path.with_suffix(".json.tmp")
                tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp_path.replace(setting_path)

        class SaveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Title, X-Filename")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def _send_bytes(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8"):
                self.send_response(status)
                self._send_cors()
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(204)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                parsed_url = urlparse(self.path)
                route = parsed_url.path
                if route == "/setting":
                    try:
                        body = json.dumps(_read_crop_settings(), ensure_ascii=False).encode("utf-8")
                        self._send_bytes(200, body, "application/json; charset=utf-8")
                    except Exception as e:
                        self._send_bytes(500, str(e).encode("utf-8"))
                    return
                if route == "/last-page":
                    try:
                        params = parse_qs(parsed_url.query)
                        raw_title = params.get("title", ["untitled"])[0]
                        title = _sanitize_name(raw_title)
                        out_dir = base_dir / title
                        last_page = 0
                        count = 0
                        if out_dir.is_dir():
                            for item in out_dir.iterdir():
                                if not item.is_file():
                                    continue
                                m = re.fullmatch(r"p(\d+)\.(?:png|jpe?g|webp)", item.name, re.IGNORECASE)
                                if not m:
                                    continue
                                num = int(m.group(1))
                                count += 1
                                if num > last_page:
                                    last_page = num
                        payload = {"title": title, "last_page": last_page, "next_page": last_page + 1, "count": count}
                        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                        self._send_bytes(200, body, "application/json; charset=utf-8")
                    except Exception as e:
                        self._send_bytes(500, str(e).encode("utf-8"))
                    return
                self._send_bytes(404, b"not found")

            def do_POST(self):
                route = self.path.split("?", 1)[0]
                if route == "/open-folder":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
                        payload = json.loads(raw_body or "{}")
                        title = _sanitize_name(payload.get("title", ""))
                        out_dir = base_dir / title
                        _ensure_dir(out_dir)
                        _open_folder_in_explorer(out_dir)
                        self._send_bytes(200, b"ok")
                    except Exception as e:
                        self._send_bytes(500, str(e).encode("utf-8"))
                    return

                if route == "/setting":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
                        payload = json.loads(raw_body or "{}")
                        _write_crop_settings(payload)
                        self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
                    except Exception as e:
                        self._send_bytes(500, str(e).encode("utf-8"))
                    return

                if route != "/save":
                    self._send_bytes(404, b"not found")
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    ctype = (self.headers.get("Content-Type") or "").lower()
                    raw_body = self.rfile.read(length) if length > 0 else b""
                    if "image/" in ctype or "application/octet-stream" in ctype:
                        title = _sanitize_name(unquote(self.headers.get("X-Title", "untitled")))
                        filename = Path(unquote(self.headers.get("X-Filename", "page.png"))).name
                        out_dir = base_dir / title
                        write_pool.submit(_write_image_task, out_dir, filename, raw_body)
                        self._send_bytes(200, b"ok")
                        return
                    payload = json.loads(raw_body.decode("utf-8") if raw_body else "{}")
                    if isinstance(payload, dict) and "data" not in payload:
                        _write_crop_settings(payload)
                        self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
                        return
                    title = _sanitize_name(payload.get("title", ""))
                    filename = Path(payload.get("filename", "page.png")).name
                    raw = base64.b64decode(payload["data"])
                    out_dir = base_dir / title
                    write_pool.submit(_write_image_task, out_dir, filename, raw)
                    self._send_bytes(200, b"ok")
                except Exception as e:
                    self._send_bytes(500, str(e).encode("utf-8"))

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), SaveHandler)
        server.daemon_threads = True
        self._http_server = server
        self._server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._server_thread.start()
        return server.server_address[1]

    def _regenerate_script(self):
        code = render_web_script(
            dpr=self.combo_dpr.currentData() - 2,
            idle_ms=self.spin_idle.value(),
            min_wait_ms=self.spin_min_wait.value(),
            start_page=self.spin_start_page.value(),
            port=self._server_port,
            wide_illust=self.chk_wide_illust.isChecked(),
            auto_fit_on_start=self.chk_auto_fit_on_start.isChecked(),
            load_prev_crop=self.chk_load_prev_crop.isChecked(),
            resume_page=self.chk_resume_page.isChecked(),
            resume_auto=self.chk_resume_auto.isChecked(),
            resume_jump_to_page=self.chk_resume_jump_to_page.isChecked(),
        )
        self.script_edit.setPlainText(code)

    def _copy_to_clipboard(self):
        text = self.script_edit.toPlainText()
        if not text:
            return
        QApplication.clipboard().setText(text)
        QMessageBox.information(
            self,
            "복사 완료",
            "자바스크립트 코드가 클립보드에 복사되었습니다.\n\n원하는 작품의 뷰어 창에서 시작할 페이지로 이동한 뒤 F12(개발자 도구)를 열고 Console 탭에 붙여넣고(Ctrl+V) 엔터.\n(※ 만약 붙여넣기가 막히면 콘솔 창에 'allow pasting'을 입력 후 엔터.)",
        )