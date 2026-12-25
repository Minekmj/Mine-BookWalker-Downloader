from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Signal
from ui.workers.safe_thread import SafeQThread

from core.vision.cache_store import put_cached_part
from core.vision.image_utils import image_fingerprint, is_blank_image, load_image_rgb
from core.vision.novel_detector import SplitPart
from core.vision.page_pipeline import compute_base_parts


class PageAnalysisWorker(SafeQThread):
    page_ready = Signal(int, object)

    def __init__(
        self,
        files: List,
        params: dict,
        is_novel: bool,
        start_index: int = 0,
        parent=None,
        max_workers: int = 4,
        cache_dir: Optional[Path] = None,
        skip_indices: Optional[set] = None,
    ):
        super().__init__(parent)
        self._files = list(files)
        self._params = dict(params)
        self._is_novel = is_novel
        self._start = max(0, min(start_index, len(self._files) - 1)) if self._files else 0
        self._max_workers = max(1, min(16, int(max_workers)))
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._skip_indices = set(skip_indices) if skip_indices else set()
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _analyze_one(self, index: int):
        if self._cancelled:
            return index, None
        image = load_image_rgb(self._files[index])
        if self._cancelled:
            return index, None
        params = dict(self._params)
        params["auto_separate_disabled"] = bool((params.get("no_auto_separate") or {}).get(Path(self._files[index]).name, False))
        parts = compute_base_parts(image, index == 0, self._is_novel, params)
        if self._cache_dir is None:
            return index, parts
        blank_th = max(245, min(252, int(params.get("white_threshold", 240))))
        cached_parts = []
        for part_idx, part in enumerate(parts):
            if self._cancelled:
                return index, None
            fp = part.fingerprint or image_fingerprint(part.image)
            blank = part.is_blank if part.is_blank is not None else is_blank_image(part.image, white_threshold=blank_th)
            out_path = put_cached_part(self._cache_dir, f"{index:05d}_{part_idx:02d}", part.image)
            cached_parts.append(
                SplitPart(
                    None,
                    part.split_note,
                    part.is_illustration,
                    part.analysis_reason,
                    header_cut_applied=part.header_cut_applied,
                    detected_header_cut_y=part.detected_header_cut_y,
                    is_mini_illust=part.is_mini_illust,
                    image_path=out_path,
                    fingerprint=fp,
                    is_blank=blank,
                    split_left=part.split_left,
                    split_right=part.split_right,
                )
            )
        return index, cached_parts

    def run(self):
        total = len(self._files)
        if total == 0:
            return
        if self._start not in self._skip_indices:
            idx0, parts0 = self._analyze_one(self._start)
            if self._cancelled:
                return
            if parts0 is not None:
                self.page_ready.emit(idx0, parts0)
        rest = [i for i in (list(range(self._start + 1, total)) + list(range(0, self._start))) if i not in self._skip_indices]
        if not rest:
            return
        executor = ThreadPoolExecutor(max_workers=self._max_workers)
        try:
            futures = [executor.submit(self._analyze_one, index) for index in rest]
            for future in as_completed(futures):
                if self._cancelled:
                    executor.shutdown(wait=False, cancel_futures=True)
                    return
                index, parts = future.result()
                if self._cancelled:
                    executor.shutdown(wait=False, cancel_futures=True)
                    return
                if parts is not None:
                    self.page_ready.emit(index, parts)
        finally:
            executor.shutdown(wait=not self._cancelled, cancel_futures=self._cancelled)