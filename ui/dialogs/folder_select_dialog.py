from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
import re
from typing import Dict, List, Optional, Set, Tuple
import unicodedata

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from core.config.paths import DIR_EPUB, DIR_OUT, OUT_ROOT
from core.vision.cover_extractor import optimize_folder_preset
from core.vision.image_utils import list_images_in_folder, natural_sort_key

_ACTIVE_WORKERS: Set[QThread] = set()


def _track_worker(worker: QThread):
    _ACTIVE_WORKERS.add(worker)

    def _release(w=worker):
        _ACTIVE_WORKERS.discard(w)
        try:
            if isValid(w):
                w.deleteLater()
        except RuntimeError:
            pass

    worker.finished.connect(_release)
_BRACKET_TAG_RE = re.compile(r"[\[\(【（][^\]\)】）]{0,48}[\]\)】）]")
_SUBTITLE_SPLIT_RE = re.compile(r"[\s\u3000]+|(?:[:：―─━~～|]+)")
_VOL_TOKEN_RE = re.compile(
    r"(?:第\s*\d+\s*[巻話部章編]?|\bvol\.?\s*\d+|\bvolume\s*\d+|\bv\s*\d+|\bpart\s*\d+|\bch\.?\s*\d+|\d+\s*[巻권화부편]|\s+[上下中前後完結完]$)",
    re.IGNORECASE,
)
_TRAILING_NUM_RE = re.compile(r"[\s\u3000\-_.]*\d+(?:\.\d+)?$")
_NUM_EDGE_RE = re.compile(r"(?:^|\s|[-_~～])\d+(?:\.\d+)?(?=\s|[-_~～]|$)")
_STRIP_PUNCT_RE = re.compile(r"[\s\u3000\-_~～:：;；!！?？.,。、·・/\\|\"'「」『』\[\]()（）【】]+")


def _pil_to_qimage(img) -> Optional[QImage]:
    if img is None:
        return None
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def _make_rounded_cover_qimage(qimg: Optional[QImage], target_w: int, target_h: int, radius: int = 8) -> QImage:
    canvas = QImage(target_w, target_h, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    clip_path = QPainterPath()
    clip_path.addRoundedRect(0.0, 0.0, float(target_w), float(target_h), float(radius), float(radius))
    painter.setClipPath(clip_path)
    painter.fillRect(0, 0, target_w, target_h, QColor("#181920"))

    if qimg is not None and not qimg.isNull():
        scaled = qimg.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        dx = (target_w - scaled.width()) // 2
        dy = (target_h - scaled.height()) // 2
        painter.drawImage(dx, dy, scaled)

    painter.end()
    return canvas


def _compose_cover_pixmap(
    base_qimg: Optional[QImage],
    target_w: int,
    target_h: int,
    done_state: str = "none",
    series_count: int = 0,
    done_count: int = 0,
    radius: int = 8,
) -> QPixmap:
    canvas = QImage(target_w, target_h, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    clip_path = QPainterPath()
    clip_path.addRoundedRect(0.0, 0.0, float(target_w), float(target_h), float(radius), float(radius))
    painter.setClipPath(clip_path)
    painter.fillRect(0, 0, target_w, target_h, QColor("#181920"))

    if base_qimg is not None and not base_qimg.isNull():
        painter.drawImage(0, 0, base_qimg)

    if series_count >= 2:
        pill_text = f"{series_count}권"
        f = QFont()
        f.setPixelSize(11)
        f.setBold(True)
        painter.setFont(f)
        fm = QFontMetrics(f)
        pw = fm.horizontalAdvance(pill_text) + 12
        ph = 20
        px = 7
        py = 7
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(17, 24, 39, 215))
        painter.drawRoundedRect(px, py, pw, ph, 5, 5)
        painter.setPen(QColor("#f3f4f6"))
        painter.drawText(px, py, pw, ph, Qt.AlignmentFlag.AlignCenter, pill_text)

    if done_state != "none":
        if done_state == "epub":
            ribbon_color = QColor("#10b981")
        elif done_state in ("pdf", "zip", "manga"):
            ribbon_color = QColor("#38bdf8")
        elif done_state == "partial":
            ribbon_color = QColor("#f59e0b")
        else:
            ribbon_color = QColor("#10b981")

        rw = 22
        rh = 32
        rx = float(target_w - rw - 8)
        ry = 0.0
        notch = 8.0
        poly = QPolygonF([
            QPointF(rx, ry),
            QPointF(rx + rw, ry),
            QPointF(rx + rw, ry + rh),
            QPointF(rx + rw / 2.0, ry + rh - notch),
            QPointF(rx, ry + rh),
        ])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 110))
        shadow = QPolygonF([QPointF(pt.x(), pt.y() + 2.0) for pt in poly])
        painter.drawPolygon(shadow)
        painter.setBrush(ribbon_color)
        painter.drawPolygon(poly)

        f2 = QFont()
        if series_count >= 2 and done_state == "partial":
            f2.setPixelSize(9)
            f2.setBold(True)
            painter.setFont(f2)
            painter.setPen(QColor("#111827"))
            painter.drawText(int(rx), 2, rw, 20, Qt.AlignmentFlag.AlignCenter, f"{done_count}")
        else:
            f2.setPixelSize(11)
            f2.setBold(True)
            painter.setFont(f2)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(int(rx), 2, rw, 20, Qt.AlignmentFlag.AlignCenter, "✓")

    painter.end()
    return QPixmap.fromImage(canvas)


def _normalize_output_key(name: str) -> str:
    s = unicodedata.normalize("NFKC", str(name or "")).strip().casefold()
    return re.sub(r"[\s\u3000]+", "", s)


def _extract_title_parts(name: str) -> Tuple[str, str, List[str]]:
    raw = unicodedata.normalize("NFKC", str(name or "")).strip().casefold()
    no_brackets = _BRACKET_TAG_RE.sub(" ", raw)
    no_vol = _VOL_TOKEN_RE.sub(" ", no_brackets)
    no_vol = _NUM_EDGE_RE.sub(" ", no_vol).strip()

    tokens = []
    for tok in _SUBTITLE_SPLIT_RE.split(no_brackets):
        cleaned = _STRIP_PUNCT_RE.sub("", _TRAILING_NUM_RE.sub("", tok))
        if len(cleaned) >= 2:
            tokens.append(cleaned)
    raw_head_toks = []
    for tok in _SUBTITLE_SPLIT_RE.split(no_brackets):
        cleaned = _STRIP_PUNCT_RE.sub("", tok)
        if len(cleaned) >= 2:
            raw_head_toks.append(cleaned)

    core = _STRIP_PUNCT_RE.sub("", no_vol)
    if not core:
        core = _STRIP_PUNCT_RE.sub("", no_brackets)
    head = raw_head_toks[0] if raw_head_toks else ""
    if not head and tokens:
        head = tokens[0]
    return core, head, raw_head_toks


def _split_three_slices(core: str) -> Tuple[str, str, str]:
    length = len(core)
    if length == 0:
        return "", "", ""
    if length <= 3:
        return core, core, core
    front_end = max(2, round(length * 0.43))
    mid_start = max(0, int(length * 0.21))
    mid_end = min(length, max(mid_start + 2, round(length * 0.79)))
    back_len = max(2, round(length * 0.50))
    back_start = max(0, length - back_len)
    return core[:front_end], core[mid_start:mid_end], core[back_start:]


def _longest_common_substring(a: str, b: str) -> str:
    if not a or not b:
        return ""
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    best_len = 0
    best_end = 0
    for i, ca in enumerate(a, 1):
        curr = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                val = prev[j - 1] + 1
                curr[j] = val
                if val > best_len:
                    best_len = val
                    best_end = i
        prev = curr
    return a[best_end - best_len : best_end]


def _are_same_series_info(info_a: Tuple[str, str, List[str]], info_b: Tuple[str, str, List[str]]) -> bool:
    core_a, head_a, toks_a = info_a
    core_b, head_b, toks_b = info_b
    if not core_a or not core_b:
        return False
    if core_a == core_b:
        return len(core_a) >= 2

    if head_a and head_b and len(head_a) >= 4 and head_a == head_b:
        return True
    if head_a and head_b and len(head_a) >= 4 and len(head_b) >= 4:
        ha_nt = _TRAILING_NUM_RE.sub("", head_a)
        hb_nt = _TRAILING_NUM_RE.sub("", head_b)
        if len(ha_nt) >= 4 and ha_nt == hb_nt:
            return True

    short_c, long_c = (core_a, core_b) if len(core_a) <= len(core_b) else (core_b, core_a)
    if len(short_c) < 5:
        return False

    lcs = _longest_common_substring(core_a, core_b)
    if len(lcs) >= 8:
        return True

    if len(toks_a) >= 2 and len(toks_b) >= 2:
        shared_head = _longest_common_substring(toks_a[0], toks_b[0])
        if len(shared_head) >= 5 and shared_head in (toks_a[0], toks_b[0]):
            return True

    ratio = len(short_c) / float(len(long_c))
    if ratio < 0.60:
        return False

    s_slices = _split_three_slices(short_c)
    s_matches = sum(1 for sl in s_slices if len(sl) >= 2 and sl in long_c)
    if s_matches >= 2:
        return True

    l_slices = _split_three_slices(long_c)
    l_matches = sum(1 for sl in l_slices if len(sl) >= 2 and sl in short_c)
    if l_matches >= 2:
        return True

    return False


def _pick_group_label(paths: List[str]) -> str:
    names = [Path(p).name for p in paths]
    if len(names) == 1:
        return names[0]
    cleaned = []
    for nm in names:
        c = unicodedata.normalize("NFKC", nm).strip()
        c = _BRACKET_TAG_RE.sub(" ", c)
        c = _VOL_TOKEN_RE.sub(" ", c)
        c = _NUM_EDGE_RE.sub(" ", c)
        c = re.sub(r"\s+", " ", c).strip(" -_~～:：·・")
        cleaned.append(c or nm)
    base = cleaned[0]
    for other in cleaned[1:]:
        lcs = _longest_common_substring(base.casefold(), other.casefold())
        if len(lcs) >= 3:
            idx = base.casefold().find(lcs)
            if idx >= 0:
                base = base[idx : idx + len(lcs)].strip(" -_~～:：·・")
    if len(base) >= 3:
        return base
    return min(cleaned, key=len)


def compute_series_entries(folder_paths: List[str]) -> List[Dict]:
    n = len(folder_paths)
    if n == 0:
        return []
    infos = [_extract_title_parts(Path(p).name) for p in folder_paths]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(n):
        for j in range(i + 1, n):
            if _are_same_series_info(infos[i], infos[j]):
                union(i, j)

    buckets: Dict[int, List[str]] = {}
    for i, path_str in enumerate(folder_paths):
        buckets.setdefault(find(i), []).append(path_str)

    entries: List[Dict] = []
    for members in buckets.values():
        members.sort(key=lambda p: natural_sort_key(Path(p).name))
        if len(members) >= 2:
            label = _pick_group_label(members)
            latest = members[-1]
            entries.append({
                "key": f"series::{label}::{latest}",
                "is_series": True,
                "label": label,
                "members": members,
                "cover_path": latest,
            })
        else:
            p_only = members[0]
            entries.append({
                "key": p_only,
                "is_series": False,
                "label": Path(p_only).name,
                "members": members,
                "cover_path": p_only,
            })
    entries.sort(key=lambda e: natural_sort_key(e["label"]))
    return entries


def _collect_output_map(search_dirs: List[Path]) -> Dict[str, Set[str]]:
    found: Dict[str, Set[str]] = {}
    for base_dir in search_dirs:
        if not base_dir or not base_dir.exists() or not base_dir.is_dir():
            continue
        try:
            for ext in ("epub", "pdf", "zip"):
                for p in base_dir.rglob(f"*.{ext}"):
                    if p.is_file():
                        found.setdefault(_normalize_output_key(p.stem), set()).add(ext)
        except Exception:
            pass
    return found


class SmoothScrollArea(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._target_y = 0
        self._scroll_anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.setDuration(220)
        self.verticalScrollBar().setSingleStep(16)

    def stop_smooth_scroll(self):
        if self._scroll_anim.state() == QPropertyAnimation.State.Running:
            self._scroll_anim.stop()
        self._target_y = self.verticalScrollBar().value()

    def scroll_to_instant(self, y: int):
        bar = self.verticalScrollBar()
        self._scroll_anim.stop()
        clamped = max(bar.minimum(), min(bar.maximum(), int(y)))
        bar.setValue(clamped)
        self._target_y = clamped

    def wheelEvent(self, event):
        bar = self.verticalScrollBar()
        if bar.maximum() <= bar.minimum():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        if self._scroll_anim.state() != QPropertyAnimation.State.Running:
            self._target_y = bar.value()
        step = int(delta * 0.9)
        self._target_y = max(bar.minimum(), min(bar.maximum(), self._target_y - step))
        self._scroll_anim.stop()
        self._scroll_anim.setStartValue(bar.value())
        self._scroll_anim.setEndValue(self._target_y)
        self._scroll_anim.start()
        event.accept()


class FolderDiscoverWorker(QThread):
    discovered = Signal(int, list, dict, list)

    def __init__(self, request_id: int, download_dir: Path, epub_dir: Optional[Path], parent=None):
        super().__init__(parent)
        self._request_id = request_id
        self._download_dir = Path(download_dir)
        self._epub_dir = Path(epub_dir) if epub_dir is not None else DIR_EPUB
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        folders: List[Path] = []
        if self._download_dir.exists() and self._download_dir.is_dir():
            try:
                for p in self._download_dir.iterdir():
                    if self._cancelled:
                        return
                    if p.is_dir() and list_images_in_folder(p):
                        folders.append(p)
            except Exception:
                pass
        folders.sort(key=lambda p: natural_sort_key(p.name))
        if self._cancelled:
            return
        search_dirs = [self._epub_dir, DIR_OUT, OUT_ROOT]
        uniq_dirs: List[Path] = []
        seen_dirs: Set[str] = set()
        for d in search_dirs:
            s = str(d)
            if s not in seen_dirs:
                seen_dirs.add(s)
                uniq_dirs.append(d)
        out_idx = _collect_output_map(uniq_dirs)
        if self._cancelled:
            return
        output_map: Dict[str, List[str]] = {}
        for p in folders:
            exts = sorted(out_idx.get(_normalize_output_key(p.name), set()))
            output_map[str(p)] = exts
        series_entries = compute_series_entries([str(p) for p in folders])
        if not self._cancelled:
            self.discovered.emit(self._request_id, folders, output_map, series_entries)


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
        max_workers: int = 2,
        thumb_w: int = 150,
        thumb_h: int = 214,
        parent=None,
    ):
        super().__init__(parent)
        self._request_id = request_id
        self._folders = list(folders)
        self._sensitivity = sensitivity
        self._adv = dict(adv or {})
        self._max_workers = max(1, min(16, int(max_workers)))
        self._thumb_w = thumb_w
        self._thumb_h = thumb_h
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
            raw_qimg = _pil_to_qimage(cover_img)
            qimg = _make_rounded_cover_qimage(raw_qimg, self._thumb_w, self._thumb_h, radius=8) if raw_qimg is not None else None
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
            executor = ThreadPoolExecutor(max_workers=self._max_workers)
            cancelled = False
            try:
                pending = {executor.submit(self._process_one, folder) for folder in self._folders}
                while pending:
                    if self._cancelled:
                        cancelled = True
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    done_set, pending = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                    for future in done_set:
                        if self._cancelled:
                            cancelled = True
                            executor.shutdown(wait=False, cancel_futures=True)
                            return
                        f_str, qimg, preset = future.result()
                        if self._cancelled:
                            cancelled = True
                            executor.shutdown(wait=False, cancel_futures=True)
                            return
                        done += 1
                        self.cover_ready.emit(self._request_id, f_str, qimg, preset)
                        self.progress.emit(self._request_id, done, total)
            finally:
                if not cancelled:
                    executor.shutdown(wait=True)

        if not self._cancelled:
            self.scan_finished.emit(self._request_id)


class FolderCoverCard(QFrame):
    clicked = Signal(str)
    doubleClicked = Signal(str)

    CARD_W = 172
    CARD_H = 262
    THUMB_W = 150
    THUMB_H = 214

    def __init__(
        self,
        key: str,
        title: str,
        is_series: bool = False,
        series_count: int = 0,
        done_state: str = "none",
        done_count: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self._key = key
        self._title = title
        self._is_series = bool(is_series)
        self._series_count = int(series_count)
        self._done_state = done_state
        self._done_count = int(done_count)
        self._base_qimg: Optional[QImage] = None
        self._mode = "novel"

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
        elided = metrics.elidedText(self._title, Qt.TextElideMode.ElideRight, self.THUMB_W)
        self._lbl_title.setText(elided)
        self._lbl_title.setToolTip(self._title)
        layout.addWidget(self._lbl_title)

        self._refresh_tooltip()

    def _refresh_tooltip(self):
        mode_label = "만화" if self._mode == "manga" else "라노벨"
        if self._is_series:
            self.setToolTip(f"{self._title} ({self._series_count}권 시리즈 · 완료 {self._done_count}/{self._series_count})")
        else:
            status_map = {
                "epub": "EPUB 완료",
                "pdf": "PDF 완료",
                "zip": "ZIP 완료",
                "manga": "PDF/ZIP 완료",
                "none": "미생성",
            }
            self.setToolTip(f"{self._title} ({mode_label} · {status_map.get(self._done_state, '미생성')})")

    def _render_cover(self):
        if self._base_qimg is not None and not self._base_qimg.isNull():
            self._lbl_img.setText("")
            pm = _compose_cover_pixmap(
                self._base_qimg,
                self.THUMB_W,
                self.THUMB_H,
                done_state=self._done_state,
                series_count=self._series_count if self._is_series else 0,
                done_count=self._done_count,
                radius=8,
            )
            self._lbl_img.setPixmap(pm)
        elif self._done_state != "none" or self._is_series:
            pm = _compose_cover_pixmap(
                None,
                self.THUMB_W,
                self.THUMB_H,
                done_state=self._done_state,
                series_count=self._series_count if self._is_series else 0,
                done_count=self._done_count,
                radius=8,
            )
            self._lbl_img.setPixmap(pm)
            self._lbl_img.setText("")

    def set_cover(self, qimage: Optional[QImage], mode: str):
        self._mode = mode or "novel"
        self._base_qimg = qimage
        if qimage is not None and not qimage.isNull():
            self._render_cover()
        else:
            self._lbl_img.setPixmap(QPixmap())
            self._lbl_img.setText("표지 없음")
            if self._done_state != "none" or self._is_series:
                self._render_cover()
        self._refresh_tooltip()

    def set_done_state(self, done_state: str, done_count: int = 0):
        self._done_state = done_state
        self._done_count = int(done_count)
        self._render_cover()
        self._refresh_tooltip()

    def set_active(self, active: bool):
        if bool(self.property("active")) == bool(active):
            return
        self.setProperty("active", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._key)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit(self._key)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class FolderSelectDialog(QDialog):
    def __init__(
        self,
        download_dir: Path,
        sensitivity: str = "normal",
        adv: Optional[Dict] = None,
        epub_dir: Optional[Path] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._download_dir = Path(download_dir)
        self._epub_dir = Path(epub_dir) if epub_dir is not None else DIR_EPUB
        self._sensitivity = sensitivity
        self._adv = dict(adv or {})
        self._worker: Optional[FolderCoverScanWorker] = None
        self._discover_worker: Optional[FolderDiscoverWorker] = None
        self._req_id = 0

        self._output_map: Dict[str, List[str]] = {}
        self._presets: Dict[str, Dict] = {}
        self._covers: Dict[str, Optional[QImage]] = {}
        self._series_entries: List[Dict] = []
        self._entry_by_key: Dict[str, Dict] = {}
        self._active_series: Optional[Dict] = None
        self._saved_list_scroll = 0

        self._cards: Dict[str, FolderCoverCard] = {}
        self._card_order: List[str] = []
        self._filter_mode = "all"
        self._current_cols = 0
        self._scan_done = 0
        self._scan_total = 0

        self.selected_folder: str = ""
        self.selected_preset: Optional[Dict] = None

        self.setWindowTitle("원본 폴더 선택")
        self.resize(800, 720)
        self.setMinimumSize(460, 400)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        self.top_bar_frame = QFrame()
        self.top_bar_frame.setStyleSheet(
            "QFrame { background-color: #1f222b; border: 1px solid #303442; border-radius: 8px; }"
        )
        bar = QHBoxLayout(self.top_bar_frame)
        bar.setContentsMargins(10, 6, 10, 6)
        bar.setSpacing(10)

        self.btn_back = QPushButton("← 목록")
        self.btn_back.setMinimumHeight(28)
        self.btn_back.setVisible(False)
        self.btn_back.clicked.connect(self._on_back_to_all)
        bar.addWidget(self.btn_back)

        self.lbl_status = QLabel("폴더 목록을 불러오는 중…")
        self.lbl_status.setStyleSheet("border: none; background: transparent; color: #e5e7eb;")
        bar.addWidget(self.lbl_status, 1)

        self.combo_filter = QComboBox()
        self.combo_filter.setMinimumHeight(28)
        self.combo_filter.setMinimumWidth(145)
        self.combo_filter.addItem("모두", "all")
        self.combo_filter.addItem("완료됨", "done")
        self.combo_filter.addItem("미생성", "todo")
        self.combo_filter.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(self.combo_filter)

        self.btn_direct_open = QPushButton("직접 열기")
        self.btn_direct_open.setMinimumHeight(28)
        self.btn_direct_open.clicked.connect(self._on_direct_open)
        bar.addWidget(self.btn_direct_open)
        root.addWidget(self.top_bar_frame)

        self.scroll_area = SmoothScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.grid_container = QWidget()
        self._fade_effect = QGraphicsOpacityEffect(self.grid_container)
        self._fade_effect.setOpacity(1.0)
        self.grid_container.setGraphicsEffect(self._fade_effect)
        self._fade_anim = QPropertyAnimation(self._fade_effect, b"opacity", self)
        self._fade_anim.setDuration(190)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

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

        self.finished.connect(self._stop_worker)
        self._populate_folders()

    def _play_fade_transition(self):
        self._fade_anim.stop()
        self._fade_effect.setOpacity(0.08)
        self._fade_anim.setStartValue(0.08)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def _folder_done_state(self, folder_str: str) -> str:
        exts = set(self._output_map.get(folder_str, []))
        mode = str(self._presets.get(folder_str, {}).get("mode", "novel"))
        if mode == "manga":
            if "pdf" in exts:
                return "pdf"
            if "zip" in exts:
                return "zip"
            if "epub" in exts:
                return "epub"
            return "none"
        if "epub" in exts:
            return "epub"
        if "pdf" in exts:
            return "pdf"
        if "zip" in exts:
            return "zip"
        return "none"

    def _series_done_info(self, entry: Dict) -> Tuple[str, int]:
        members = entry.get("members", [])
        if not members:
            return "none", 0
        states = [self._folder_done_state(m) for m in members]
        done_cnt = sum(1 for st in states if st != "none")
        if done_cnt == 0:
            return "none", 0
        if done_cnt < len(members):
            return "partial", done_cnt
        cover_state = self._folder_done_state(entry["cover_path"])
        return (cover_state if cover_state != "none" else states[-1]), done_cnt

    def _populate_folders(self):
        self._stop_worker()
        self._req_id += 1
        req_id = self._req_id
        self.lbl_status.setText("폴더 및 완료 상태 확인 중…")

        dw = FolderDiscoverWorker(req_id, self._download_dir, self._epub_dir, parent=None)
        dw.discovered.connect(self._on_folders_discovered)
        _track_worker(dw)
        self._discover_worker = dw
        dw.start()

    def _on_folders_discovered(self, req_id: int, folders: list, output_map: dict, series_entries: list):
        if req_id != self._req_id:
            return
        self._discover_worker = None
        self._output_map = dict(output_map or {})
        self._series_entries = list(series_entries or [])
        self._entry_by_key = {e["key"]: e for e in self._series_entries}

        if not folders:
            self.scroll_area.setVisible(False)
            self.lbl_empty.setVisible(True)
            self.lbl_status.setText("다운로드 폴더 없음")
            return

        self.lbl_empty.setVisible(False)
        self.scroll_area.setVisible(True)
        self._scan_done = 0
        self._scan_total = len(folders)

        self._rebuild_view_cards(animate=False)

        cover_priority = [Path(e["cover_path"]) for e in self._series_entries]
        prio_set = {str(p) for p in cover_priority}
        rest = [p for p in folders if str(p) not in prio_set]
        ordered_scan = cover_priority + rest

        worker = FolderCoverScanWorker(
            req_id,
            ordered_scan,
            sensitivity=self._sensitivity,
            adv=self._adv,
            max_workers=max(1, int(self._adv.get("preview_workers", 2))),
            thumb_w=FolderCoverCard.THUMB_W,
            thumb_h=FolderCoverCard.THUMB_H,
            parent=None,
        )
        worker.cover_ready.connect(self._on_cover_ready)
        worker.progress.connect(self._on_scan_progress)
        worker.scan_finished.connect(self._on_scan_finished)
        _track_worker(worker)
        self._worker = worker
        worker.start()

    def _clear_cards(self):
        self.grid_container.setUpdatesEnabled(False)
        try:
            while self.grid_layout.count():
                item = self.grid_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            self._cards.clear()
            self._card_order.clear()
            self._current_cols = 0
        finally:
            self.grid_container.setUpdatesEnabled(True)

    def _matches_filter(self, done_state: str) -> bool:
        if self._filter_mode == "done":
            return done_state not in ("none", "partial")
        if self._filter_mode == "todo":
            return done_state in ("none", "partial")
        return True

    def _rebuild_view_cards(self, animate: bool = False, restore_scroll: Optional[int] = None):
        self._clear_cards()
        self.selected_folder = ""
        self.selected_preset = None
        self.btn_select.setEnabled(False)

        if self._active_series is not None:
            self.btn_back.setVisible(True)
            members = self._active_series.get("members", [])
            for folder_str in members:
                st = self._folder_done_state(folder_str)
                if not self._matches_filter(st):
                    continue
                card = FolderCoverCard(
                    key=folder_str,
                    title=Path(folder_str).name,
                    is_series=False,
                    done_state=st,
                    parent=self.grid_container,
                )
                card.clicked.connect(self._on_card_clicked)
                card.doubleClicked.connect(self._on_card_double_clicked)
                if folder_str in self._covers:
                    mode = str(self._presets.get(folder_str, {}).get("mode", "novel"))
                    card.set_cover(self._covers[folder_str], mode)
                self._cards[folder_str] = card
                self._card_order.append(folder_str)
        else:
            self.btn_back.setVisible(False)
            for entry in self._series_entries:
                if entry["is_series"]:
                    st, done_cnt = self._series_done_info(entry)
                else:
                    st = self._folder_done_state(entry["cover_path"])
                    done_cnt = 1 if st != "none" else 0
                if not self._matches_filter(st):
                    continue
                card = FolderCoverCard(
                    key=entry["key"],
                    title=entry["label"],
                    is_series=entry["is_series"],
                    series_count=len(entry["members"]),
                    done_state=st,
                    done_count=done_cnt,
                    parent=self.grid_container,
                )
                card.clicked.connect(self._on_card_clicked)
                card.doubleClicked.connect(self._on_card_double_clicked)
                cover_path = entry["cover_path"]
                if cover_path in self._covers:
                    mode = str(self._presets.get(cover_path, {}).get("mode", "novel"))
                    card.set_cover(self._covers[cover_path], mode)
                self._cards[entry["key"]] = card
                self._card_order.append(entry["key"])

        self._relayout_grid(force=True)
        self._update_status_summary()
        if restore_scroll is not None:
            self.scroll_area.scroll_to_instant(restore_scroll)
        else:
            self.scroll_area.scroll_to_instant(0)
        if animate:
            self._play_fade_transition()

    def _update_status_summary(self):
        vis = len(self._card_order)
        progress_suffix = f" · 표지 {self._scan_done}/{self._scan_total}" if self._scan_done < self._scan_total else ""
        if self._active_series is not None:
            self.lbl_status.setText(f"{self._active_series['label']}{progress_suffix}")
        else:
            self.lbl_status.setText(f"총 {vis}개{progress_suffix}")

    def _on_filter_changed(self):
        self._filter_mode = str(self.combo_filter.currentData() or "all")
        self._rebuild_view_cards(animate=True)

    def _on_back_to_all(self):
        self._active_series = None
        self._rebuild_view_cards(animate=True, restore_scroll=self._saved_list_scroll)

    def _on_cover_ready(self, req_id: int, folder_str: str, qimage, preset):
        if req_id != self._req_id:
            return
        preset_dict = dict(preset or {})
        self._presets[folder_str] = preset_dict
        self._covers[folder_str] = qimage
        mode = str(preset_dict.get("mode", "novel"))

        if self._active_series is not None:
            card = self._cards.get(folder_str)
            if card is not None and isValid(card):
                st = self._folder_done_state(folder_str)
                card.set_done_state(st)
                card.set_cover(qimage, mode)
            return

        for entry in self._series_entries:
            if entry["cover_path"] == folder_str or folder_str in entry.get("members", ()):
                card = self._cards.get(entry["key"])
                if card is not None and isValid(card):
                    if entry["is_series"]:
                        st, done_cnt = self._series_done_info(entry)
                    else:
                        st = self._folder_done_state(folder_str)
                        done_cnt = 1 if st != "none" else 0
                    card.set_done_state(st, done_cnt)
                    if entry["cover_path"] == folder_str:
                        card.set_cover(qimage, mode)

    def _on_scan_progress(self, req_id: int, done: int, total: int):
        if req_id != self._req_id:
            return
        self._scan_done = done
        self._scan_total = total
        self._update_status_summary()

    def _on_scan_finished(self, req_id: int):
        if req_id != self._req_id:
            return
        self._worker = None
        self._scan_done = self._scan_total
        self._update_status_summary()

    def _on_card_clicked(self, key: str):
        if self._active_series is None:
            entry = self._entry_by_key.get(key)
            if entry is not None and entry["is_series"]:
                self._saved_list_scroll = self.scroll_area.verticalScrollBar().value()
                self._active_series = entry
                self._rebuild_view_cards(animate=True, restore_scroll=0)
                return
        self.selected_folder = key
        self.selected_preset = self._presets.get(key)
        for k, card in self._cards.items():
            card.set_active(k == key)
        self.btn_select.setEnabled(True)

    def _on_card_double_clicked(self, key: str):
        if self._active_series is None:
            entry = self._entry_by_key.get(key)
            if entry is not None and entry["is_series"]:
                self._saved_list_scroll = self.scroll_area.verticalScrollBar().value()
                self._active_series = entry
                self._rebuild_view_cards(animate=True, restore_scroll=0)
                return
        self._on_card_clicked(key)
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
        self.grid_container.setUpdatesEnabled(False)
        try:
            while self.grid_layout.count():
                self.grid_layout.takeAt(0)
            for idx, key in enumerate(self._card_order):
                card = self._cards.get(key)
                if card is not None:
                    self.grid_layout.addWidget(card, idx // cols, idx % cols)
        finally:
            self.grid_container.setUpdatesEnabled(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_grid(force=False)

    def _stop_worker(self, *args):
        self._req_id += 1
        try:
            self.scroll_area.stop_smooth_scroll()
        except RuntimeError:
            pass
        try:
            self._fade_anim.stop()
        except RuntimeError:
            pass
        for attr in ("_discover_worker", "_worker"):
            w = getattr(self, attr, None)
            setattr(self, attr, None)
            if w is None:
                continue
            try:
                if not isValid(w):
                    continue
                for sig_name in ("discovered", "cover_ready", "progress", "scan_finished"):
                    sig = getattr(w, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except (TypeError, RuntimeError):
                            pass
                if hasattr(w, "cancel"):
                    w.cancel()
                w.quit()
                w.wait(500)
            except RuntimeError:
                pass

    def accept(self):
        self._stop_worker()
        super().accept()

    def reject(self):
        self._stop_worker()
        super().reject()

    def closeEvent(self, event):
        self._stop_worker()
        super().closeEvent(event)
