import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QProgressDialog, QPushButton, QVBoxLayout

from path_clean import get_app_dir, resource_path

URL = "https://github.com/Minekmj/Mine-BookWalker-Downloader/tags"

_USER_AGENT = "Mine-BookWalker-Downloader-Updater"
_TIMEOUT_SEC = 6


def _parse_repo_info(url: str):
    match = re.search(r"github\.com/([^/]+)/([^/?#]+)", url or "")
    if not match:
        return None, None
    owner = match.group(1).strip()
    repo = match.group(2).strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    return owner, repo


def get_releases_url(tag: str = "") -> str:
    owner, repo = _parse_repo_info(URL)
    if owner and repo:
        if tag:
            return f"https://github.com/{owner}/{repo}/releases/tag/{tag}"
        return f"https://github.com/{owner}/{repo}/releases"
    return URL


def get_current_version() -> str:
    try:
        md_path = resource_path("MD", "update.md")
        if not md_path.is_file():
            return ""
        data = md_path.read_text(encoding="utf-8")
        lines = data.splitlines()
        if not lines:
            return ""
        first = lines[0]
        v_idx = first.find("v")
        end_idx = first.rfind("__")
        if v_idx != -1 and end_idx > v_idx:
            return first[v_idx:end_idx].strip()
        return first.strip()
    except Exception:
        return ""


def normalize_version(ver: str) -> str:
    text = (ver or "").strip()
    if text.lower().startswith("v"):
        return text[1:].strip()
    return text


def _http_get_bytes(url: str, timeout: int = _TIMEOUT_SEC) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_latest_tag() -> str:
    owner, repo = _parse_repo_info(URL)
    if owner and repo:
        api_url = f"https://api.github.com/repos/{owner}/{repo}/tags?per_page=10"
        try:
            raw = _http_get_bytes(api_url)
            items = json.loads(raw.decode("utf-8"))
            if isinstance(items, list) and items:
                name = str(items[0].get("name", "")).strip()
                if name:
                    return name
        except Exception:
            pass
    try:
        html = _http_get_bytes(URL).decode("utf-8", errors="ignore")
        matches = re.findall(r'/releases/tag/([^"\'/?#]+)', html)
        if matches:
            return matches[0].strip()
    except Exception:
        pass
    return ""


def find_release_exe_asset(tag: str):
    owner, repo = _parse_repo_info(URL)
    if not owner or not repo:
        return "", ""
    urls_to_try = []
    if tag:
        urls_to_try.append(f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}")
    urls_to_try.append(f"https://api.github.com/repos/{owner}/{repo}/releases/latest")
    for api_url in urls_to_try:
        try:
            raw = _http_get_bytes(api_url)
            data = json.loads(raw.decode("utf-8"))
            assets = data.get("assets", []) if isinstance(data, dict) else []
            for asset in assets:
                name = str(asset.get("name", "")).strip()
                dl_url = str(asset.get("browser_download_url", "")).strip()
                if name.lower().endswith(".exe") and dl_url:
                    return name, dl_url
        except Exception:
            continue
    return "", ""


def cleanup_old_exe():
    if not getattr(sys, "frozen", False):
        return
    try:
        exe_path = Path(sys.executable).resolve()
        parent_dir = exe_path.parent
        candidates = [
            exe_path.with_name(exe_path.name + ".old"),
            exe_path.with_suffix(".old"),
        ]
        try:
            for item in parent_dir.glob("*.old"):
                if item.is_file():
                    candidates.append(item)
        except Exception:
            pass
        seen = set()
        for target in candidates:
            key = str(target).lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                if target.exists() and target.is_file():
                    target.unlink()
            except Exception:
                pass
    except Exception:
        pass


class _UpdateCheckWorker(QThread):
    updateFound = Signal(str, str, str)

    def run(self):
        current = get_current_version()
        if not current:
            return
        latest = fetch_latest_tag()
        if not latest:
            return
        if normalize_version(latest) != normalize_version(current):
            self.updateFound.emit(current, latest, get_releases_url(latest))


class _UpdateDownloadWorker(QThread):
    progress = Signal(int)
    finishedOk = Signal(str, bool)
    failed = Signal(str)

    def __init__(self, tag: str, parent=None):
        super().__init__(parent)
        self.tag = tag

    def run(self):
        asset_name, dl_url = find_release_exe_asset(self.tag)
        if not dl_url:
            self.failed.emit("다운로드할 실행 파일을 찾지 못했습니다.")
            return

        is_exe = bool(getattr(sys, "frozen", False)) and sys.executable.lower().endswith(".exe")
        if is_exe:
            exe_path = Path(sys.executable).resolve()
            dest_path = exe_path
            tmp_path = exe_path.with_name(exe_path.name + ".new")
            old_path = exe_path.with_name(exe_path.name + ".old")
        else:
            exe_path = None
            dest_path = Path(get_app_dir()) / (asset_name or "Mine-BookWalker-Downloader.exe")
            tmp_path = dest_path.with_name(dest_path.name + ".new")
            old_path = None

        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(dl_url, headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get("Content-Length", "0") or 0)
                downloaded = 0
                with open(tmp_path, "wb") as out:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            self.progress.emit(min(100, int(downloaded * 100 / total)))
            if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                raise OSError("다운로드된 파일이 비어 있습니다.")

            if is_exe and exe_path is not None and old_path is not None:
                try:
                    if old_path.exists():
                        old_path.unlink()
                except Exception:
                    pass
                exe_path.replace(old_path)
                try:
                    tmp_path.replace(exe_path)
                except Exception:
                    try:
                        if not exe_path.exists() and old_path.exists():
                            old_path.replace(exe_path)
                    except Exception:
                        pass
                    raise
                self.finishedOk.emit(str(exe_path), True)
            else:
                if dest_path.exists():
                    try:
                        dest_path.unlink()
                    except Exception:
                        pass
                tmp_path.replace(dest_path)
                self.finishedOk.emit(str(dest_path), False)
        except Exception as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            self.failed.emit(str(exc))


class UpdateDialog(QDialog):
    def __init__(self, current_version: str, latest_version: str, release_url: str, parent=None):
        super().__init__(parent)
        self.release_url = release_url
        self.latest_version = latest_version
        self._download_worker = None
        self._progress_dialog = None
        self.setWindowTitle("업데이트 알림")
        self.setMinimumWidth(340)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 16)
        root.setSpacing(12)

        title = QLabel("새 버전이 있습니다.")
        title.setStyleSheet("font-size: 14px; font-weight: bold;")
        root.addWidget(title)

        info = QLabel(f"현재 버전: {current_version}\n최신 버전: {latest_version}")
        root.addWidget(info)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_open = QPushButton("직접 확인하기")
        self.btn_download = QPushButton("지금 다운로드")
        self.btn_download.setObjectName("primaryBtn")
        btn_row.addWidget(self.btn_open)
        btn_row.addWidget(self.btn_download)
        root.addLayout(btn_row)

        self.btn_open.clicked.connect(self._open_release)
        self.btn_download.clicked.connect(self._start_download)

    def _open_release(self):
        QDesktopServices.openUrl(QUrl(self.release_url))
        self.accept()

    def _start_download(self):
        self.btn_open.setEnabled(False)
        self.btn_download.setEnabled(False)
        self._progress_dialog = QProgressDialog("업데이트 다운로드 중...", None, 0, 100, self)
        self._progress_dialog.setWindowTitle("업데이트")
        self._progress_dialog.setCancelButton(None)
        self._progress_dialog.setMinimumDuration(0)
        self._progress_dialog.setValue(0)
        self._progress_dialog.show()

        self._download_worker = _UpdateDownloadWorker(self.latest_version, self)
        self._download_worker.progress.connect(self._progress_dialog.setValue)
        self._download_worker.finishedOk.connect(self._on_download_ok)
        self._download_worker.failed.connect(self._on_download_failed)
        self._download_worker.start()

    def _on_download_ok(self, file_path: str, replaced_exe: bool):
        if self._progress_dialog is not None:
            self._progress_dialog.close()
            self._progress_dialog = None
        if replaced_exe:
            os._exit(0)
        self.accept()

    def _on_download_failed(self, err_msg: str):
        if self._progress_dialog is not None:
            self._progress_dialog.close()
            self._progress_dialog = None
        QMessageBox.warning(self, "다운로드 실패", f"업데이트 다운로드에 실패했습니다.\n{err_msg}")
        self.btn_open.setEnabled(True)
        self.btn_download.setEnabled(True)


def start_update_check(parent=None):
    worker = _UpdateCheckWorker(parent)

    def _on_found(current_ver: str, latest_ver: str, release_url: str):
        dlg = UpdateDialog(current_ver, latest_ver, release_url, parent)
        dlg.exec()

    worker.updateFound.connect(_on_found)
    if parent is not None:
        parent._update_check_worker = worker
    worker.start()
    return worker
