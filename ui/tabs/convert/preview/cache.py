from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import shutil
from typing import Dict, List, Optional

from PySide6.QtCore import QTimer
from shiboken6 import isValid

from core.config.paths import SESSION_TMP
from core.vision.cache_store import clear_other_cache_prefixes
from core.vision.novel_detector import SplitPart
from ui.workers.analysis_worker import PageAnalysisWorker
from PIL import Image
from ui.workers.preview_worker import (
    GalleryItemBuildWorker,
    PreviewPreloadWorker,
    PreviewRenderWorker,
    PreviewSearchWorker,
    part_image,
    part_is_blank,
    resolve_parts_for_file,
)


class PreviewCacheMixin:
    def _preview_cache_root(self) -> Path:
        return SESSION_TMP / "preview"

    def _preview_cache_dir(self, params_key: str) -> Path:
        digest = hashlib.sha1(params_key.encode("utf-8")).hexdigest()[:12]
        cache_dir = self._preview_cache_root() / digest
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    def _cleanup_preview_cache(self, keep_dir: Optional[Path] = None):
        clear_other_cache_prefixes(keep_dir)
        root = self._preview_cache_root()
        if not root.is_dir():
            return
        for child in root.iterdir():
            if keep_dir is not None and child == keep_dir:
                continue
            if child.name.startswith("vision_cache.db"):
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    @staticmethod
    def _part_image(part: SplitPart):
        return part_image(part)

    def _part_is_blank(self, part: SplitPart) -> bool:
        return part_is_blank(part)

    def _ensure_analysis_cache(self, params_key: str) -> Path:
        cache_dir = self._preview_cache_dir(params_key)
        if not hasattr(self, "_analysis_cache_by_key"):
            self._analysis_cache_by_key = OrderedDict()
        if not hasattr(self, "_preview_qimg_cache"):
            self._preview_qimg_cache = OrderedDict()
        if not hasattr(self, "_analysis_cache") or getattr(self, "_analysis_cache_key", None) != params_key:
            prev_key = getattr(self, "_analysis_cache_key", None)
            if prev_key is not None and hasattr(self, "_analysis_cache"):
                self._analysis_cache_by_key[prev_key] = self._analysis_cache
                self._analysis_cache_by_key.move_to_end(prev_key)
                while len(self._analysis_cache_by_key) > 6:
                    self._analysis_cache_by_key.popitem(last=False)
            restored = self._analysis_cache_by_key.get(params_key)
            self._analysis_cache = dict(restored) if restored is not None else {}
            self._resolved_page_cache = {}
            self._preview_pages = []
            self._analysis_cache_key = params_key
        return cache_dir

    def _preview_qimg_key(self, file_idx: int, sub_idx: int, group_sub_indices=None) -> tuple:
        params_key = self._params_key()
        render_sig = json.dumps(self._render_params(), sort_keys=True)
        fname = self._preview_files[file_idx].name if 0 <= file_idx < len(self._preview_files) else ""
        prefix = f"{fname}::"
        trim_ov = tuple(sorted((k, v) for k, v in self._illust_trim_overrides.items() if k.startswith(prefix)))
        cls_ov = tuple(sorted((k, v) for k, v in self._classification_overrides.items() if k.startswith(prefix)))
        sc_ov = tuple(sorted((k, tuple(v)) for k, v in self._illust_side_crops.items() if k.startswith(prefix)))
        grp = tuple(group_sub_indices) if group_sub_indices else (sub_idx,)
        return (params_key, render_sig, file_idx, sub_idx, grp, bool(self._illust_no_merge.get(fname, False)), bool(self._no_auto_separate.get(fname, False)), bool(getattr(self, "_force_spread_merge", {}).get(fname, False)), trim_ov, cls_ov, sc_ov, bool(self._side_crop_editing))

    def _store_preview_qimg(self, key: tuple, payload: dict):
        if not hasattr(self, "_preview_qimg_cache"):
            self._preview_qimg_cache = OrderedDict()
        self._preview_qimg_cache[key] = payload
        self._preview_qimg_cache.move_to_end(key)
        while len(self._preview_qimg_cache) > 40:
            self._preview_qimg_cache.popitem(last=False)

    def _invalidate_preview_qimg_file(self, file_idx: int):
        cache = getattr(self, "_preview_qimg_cache", None)
        if not cache:
            return
        for k in [k for k in cache.keys() if len(k) > 2 and k[2] == file_idx]:
            cache.pop(k, None)

    def _preload_surrounding_pages(self, pos: int, pages: List[Dict], radius: int = 5):
        if not pages or getattr(self, "_side_crop_editing", False):
            return
        self._cancel_worker_attr("_preview_preload_worker")
        if not hasattr(self, "_preview_qimg_cache"):
            self._preview_qimg_cache = OrderedDict()
        order = []
        for dist in range(1, radius + 1):
            if pos + dist < len(pages):
                order.append(pos + dist)
            if pos - dist >= 0:
                order.append(pos - dist)
        jobs = []
        for idx in order:
            pg = pages[idx]
            f_idx = int(pg["file_idx"])
            s_idx = int(pg["sub_idx"])
            grp = pg.get("group_sub_indices") or [s_idx]
            key = self._preview_qimg_key(f_idx, s_idx, group_sub_indices=grp)
            if key in self._preview_qimg_cache:
                continue
            snap = self._build_preview_snapshot(f_idx, s_idx, group_sub_indices=grp)
            jobs.append((key, snap))
        if not jobs:
            return
        worker = PreviewPreloadWorker(jobs, self)
        worker.preloaded.connect(self._on_preview_preloaded)
        self._track_bg_worker(worker)
        self._preview_preload_worker = worker
        worker.start()

    def _on_preview_preloaded(self, key: tuple, payload: dict):
        params_key = payload.get("params_key")
        base_parts = payload.get("base_parts")
        f_idx = payload.get("file_idx")
        if base_parts is not None and f_idx is not None and getattr(self, "_analysis_cache_key", None) == params_key:
            self._analysis_cache[f_idx] = base_parts
            if hasattr(self, "_resolved_page_cache"):
                self._resolved_page_cache.pop(f_idx, None)
        self._store_preview_qimg(key, payload)

    def _file_override_sig(self, file_idx: int) -> str:
        fname = self._preview_files[file_idx].name
        prefix = f"{fname}::"
        cls_ov = sorted((k, v) for k, v in self._classification_overrides.items() if k.startswith(prefix))
        sc_ov = sorted((k, v) for k, v in self._illust_side_crops.items() if k.startswith(prefix))
        return repr((
            self._is_novel(),
            self._effective_split_large_images(),
            bool(self._illust_no_merge.get(fname, False)),
            bool(self._no_auto_separate.get(fname, False)),
            bool(getattr(self, "_force_spread_merge", {}).get(fname, False)),
            cls_ov,
            sc_ov,
        ))

    def _resolved_non_blank_sub_groups(self, file_idx: int) -> Optional[List[List[int]]]:
        analysis_cache = getattr(self, "_analysis_cache", {})
        if file_idx not in analysis_cache:
            return None
        base_parts = analysis_cache[file_idx]
        if not hasattr(self, "_resolved_page_cache"):
            self._resolved_page_cache = {}
        sig = self._file_override_sig(file_idx)
        cached = self._resolved_page_cache.get(file_idx)
        if cached is not None and cached[0] == sig:
            return cached[1]
        parts = resolve_parts_for_file(
            base_parts=base_parts,
            file_path=self._preview_files[file_idx],
            file_idx=file_idx,
            is_novel=self._is_novel(),
            split_large_images=self._effective_split_large_images(),
            classification_overrides=self._classification_overrides,
            illust_no_merge=self._illust_no_merge,
            illust_side_crops=self._illust_side_crops,
            side_crop_editing=False,
            cur_file_idx=-1,
            no_auto_separate=self._no_auto_separate,
            force_spread_merge=getattr(self, "_force_spread_merge", {}),
        )
        units: List[Dict] = []
        origin_to_unit: Dict[str, int] = {}
        for idx, p in enumerate(parts):
            is_b = part_is_blank(p)
            origin_key = str(getattr(p, "side_crop_origin_key", "") or "")
            split_note = str(getattr(p, "split_note", "") or "")
            is_auto_sep = (not is_b) and split_note.startswith("본문·삽화 분할")
            if origin_key:
                if origin_key in origin_to_unit:
                    u = units[origin_to_unit[origin_key]]
                    u["indices"].append(idx)
                    u["is_blank"] = u["is_blank"] and is_b
                    if is_auto_sep:
                        u["is_auto_sep"] = True
                else:
                    origin_to_unit[origin_key] = len(units)
                    units.append({"indices": [idx], "is_auto_sep": is_auto_sep, "is_blank": is_b})
            else:
                units.append({"indices": [idx], "is_auto_sep": is_auto_sep, "is_blank": is_b})

        groups: List[tuple] = []
        i_u = 0
        while i_u < len(units):
            u = units[i_u]
            if u["is_auto_sep"] and i_u + 1 < len(units) and units[i_u + 1]["is_auto_sep"]:
                groups.append((u["indices"] + units[i_u + 1]["indices"], False))
                i_u += 2
            else:
                groups.append((u["indices"], bool(u["is_blank"])))
                i_u += 1
        self._resolved_page_cache[file_idx] = (sig, groups)
        return groups

    def _estimate_unanalyzed_page_count(self, file_idx: int) -> int:
        if not self.chk_split.isChecked():
            return 1
        if file_idx == 0 and self.chk_split_skip_first.isChecked():
            return 1
        if not bool(self.adv.get("split_only_wide", True)):
            return 2
        if not hasattr(self, "_dim_cache"):
            self._dim_cache = {}
        fpath = self._preview_files[file_idx]
        key = str(fpath)
        dims = self._dim_cache.get(key)
        if dims is None:
            try:
                with Image.open(fpath) as im:
                    dims = im.size
            except Exception:
                dims = (0, 0)
            self._dim_cache[key] = dims
        w, h = dims
        return 2 if (w > 0 and h > 0 and w > h * 1.15) else 1

    def _rebuild_preview_pages(self) -> List[Dict]:
        pages: List[Dict] = []
        for file_idx in range(len(self._preview_files)):
            sub_groups = self._resolved_non_blank_sub_groups(file_idx)
            if sub_groups is not None:
                for grp, is_blank_grp in sub_groups:
                    if is_blank_grp:
                        continue
                    pages.append({
                        "page_no": len(pages) + 1,
                        "file_idx": file_idx,
                        "sub_idx": grp[0],
                        "group_sub_indices": list(grp),
                        "estimated": False,
                    })
            else:
                est = self._estimate_unanalyzed_page_count(file_idx)
                for sub_idx in range(est):
                    pages.append({
                        "page_no": len(pages) + 1,
                        "file_idx": file_idx,
                        "sub_idx": sub_idx,
                        "group_sub_indices": [sub_idx],
                        "estimated": True,
                    })
        self._preview_pages = pages
        return pages

    def _first_non_blank_file_idx(self) -> int:
        pages = self._rebuild_preview_pages()
        if pages:
            return int(pages[0]["file_idx"])
        return 0

    def _gallery_cache_key(self) -> str:
        return f"{self._params_key()}::{json.dumps(self._render_params(), sort_keys=True)}"

    def _ensure_gallery_cache(self):
        gkey = self._gallery_cache_key()
        cache = getattr(self, "_gallery_cache", None)
        if cache is None or cache.get("key") != gkey:
            cache = {"key": gkey, "by_file": {}, "scanned": set()}
            self._gallery_cache = cache
        return cache["by_file"], cache["scanned"]

    def _track_bg_worker(self, worker):
        if not hasattr(self, "_bg_workers"):
            self._bg_workers = set()
        self._bg_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._untrack_bg_worker(w))

    def _untrack_bg_worker(self, worker):
        if hasattr(self, "_bg_workers"):
            self._bg_workers.discard(worker)
        if getattr(self, "_preview_worker", None) is worker:
            self._preview_worker = None
        if getattr(self, "_preview_preload_worker", None) is worker:
            self._preview_preload_worker = None
        if getattr(self, "_preview_search_worker", None) is worker:
            self._preview_search_worker = None
        if getattr(self, "_folder_mode_worker", None) is worker:
            self._folder_mode_worker = None
        if getattr(self, "_cover_crop_worker", None) is worker:
            self._cover_crop_worker = None

    def _cancel_worker_attr(self, attr_name: str, wait_ms: int = 0):
        old = getattr(self, attr_name, None)
        if old is not None:
            try:
                if isValid(old):
                    old.cancel()
                    if wait_ms > 0 and old.isRunning():
                        old.safe_stop(wait_ms)
            except RuntimeError:
                pass
            setattr(self, attr_name, None)

    def shutdown_preview_workers(self):
        for timer_attr in ("_analysis_timer", "_preview_render_timer", "_gallery_refresh_timer"):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except RuntimeError:
                    pass
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is not None:
            try:
                if isValid(dlg):
                    dlg._stop_worker()
                    dlg.close()
            except RuntimeError:
                pass
        workers_to_stop = []
        for attr in ("_analysis_worker", "_preview_worker", "_preview_preload_worker", "_preview_search_worker", "_folder_mode_worker", "_cover_crop_worker"):
            w = getattr(self, attr, None)
            setattr(self, attr, None)
            if w is not None:
                workers_to_stop.append(w)
        workers_to_stop.extend(list(getattr(self, "_bg_workers", ())))
        for worker in workers_to_stop:
            try:
                if isValid(worker):
                    worker.cancel()
                    worker.requestInterruption()
            except RuntimeError:
                pass
        for worker in workers_to_stop:
            try:
                if isValid(worker) and worker.isRunning():
                    worker.safe_stop(1500)
            except RuntimeError:
                pass

    def _build_preview_snapshot(self, file_idx: int, sub_idx: int, group_sub_indices: Optional[List[int]] = None) -> Dict:
        params_key = self._params_key()
        cache_dir = self._ensure_analysis_cache(params_key)
        return {
            "file_idx": file_idx,
            "sub_idx": sub_idx,
            "group_sub_indices": list(group_sub_indices) if group_sub_indices else [sub_idx],
            "file_path": self._preview_files[file_idx],
            "is_novel": self._is_novel(),
            "params_key": params_key,
            "cache_dir": cache_dir,
            "cached_base_parts": self._analysis_cache.get(file_idx),
            "analysis_params": self._analysis_params(),
            "render_params": self._render_params(),
            "split_large_images": self._effective_split_large_images(),
            "cover_crop_enabled": self.chk_cover_crop.isChecked(),
            "cover_crop_rect": self._cover_crop_rect,
            "classification_overrides": dict(self._classification_overrides),
            "illust_trim_overrides": dict(self._illust_trim_overrides),
            "illust_side_crops": dict(self._illust_side_crops),
            "illust_no_merge": dict(self._illust_no_merge),
            "no_auto_separate": dict(self._no_auto_separate),
            "force_spread_merge": dict(getattr(self, "_force_spread_merge", {})),
            "side_crop_editing": bool(self._side_crop_editing),
        }

    def _schedule_preview_render(self, file_idx: int, sub_idx: int, group_sub_indices: Optional[List[int]] = None):
        self._preview_req_id = getattr(self, "_preview_req_id", 0) + 1
        self._cancel_worker_attr("_preview_worker")
        self._pending_preview_req = (self._preview_req_id, self._build_preview_snapshot(file_idx, sub_idx, group_sub_indices=group_sub_indices))
        if not hasattr(self, "_preview_render_timer"):
            self._preview_render_timer = QTimer(self)
            self._preview_render_timer.setSingleShot(True)
            self._preview_render_timer.timeout.connect(self._start_preview_render)
        self._preview_render_timer.start(20)

    def _start_preview_render(self):
        pending = getattr(self, "_pending_preview_req", None)
        if not pending:
            return
        req_id, snapshot = pending
        if req_id != getattr(self, "_preview_req_id", 0):
            return
        worker = PreviewRenderWorker(req_id, snapshot, self)
        worker.rendered.connect(self._on_preview_rendered)
        self._track_bg_worker(worker)
        self._preview_worker = worker
        worker.start()

    def _start_preview_search(self, target_is_illustration: bool):
        if not self._preview_files:
            return
        self._preview_search_req_id = getattr(self, "_preview_search_req_id", 0) + 1
        req_id = self._preview_search_req_id
        self._cancel_worker_attr("_preview_search_worker")

        params_key = self._params_key()
        cache_dir = self._ensure_analysis_cache(params_key)
        snapshot = {
            "params_key": params_key,
            "cache_dir": cache_dir,
            "cached_base_map": dict(self._analysis_cache),
            "is_novel": self._is_novel(),
            "analysis_params": self._analysis_params(),
            "split_large_images": self._effective_split_large_images(),
            "cover_crop_enabled": self.chk_cover_crop.isChecked(),
            "cover_crop_rect": self._cover_crop_rect,
            "classification_overrides": dict(self._classification_overrides),
            "illust_no_merge": dict(self._illust_no_merge),
            "illust_side_crops": dict(self._illust_side_crops),
            "no_auto_separate": dict(self._no_auto_separate),
            "force_spread_merge": dict(getattr(self, "_force_spread_merge", {})),
        }
        label_text = "다음 삽화 찾는 중…" if target_is_illustration else "본문 텍스트 페이지 찾는 중…"
        self._set_status_label(self.lbl_preview_type, "statusMute", label_text)

        worker = PreviewSearchWorker(
            req_id,
            self._preview_files,
            self._cur_file_idx,
            max(0, self._cur_sub_idx),
            target_is_illustration,
            snapshot,
            self,
        )
        worker.page_analyzed.connect(self._on_search_page_analyzed)
        worker.found.connect(self._on_preview_search_found)
        worker.not_found.connect(self._on_preview_search_not_found)
        self._track_bg_worker(worker)
        self._preview_search_worker = worker
        worker.start()

    def _on_search_page_analyzed(self, index: int, parts, params_key: str):
        if getattr(self, "_analysis_cache_key", None) != params_key:
            return
        if index not in self._analysis_cache:
            self._analysis_cache[index] = parts
            if hasattr(self, "_resolved_page_cache"):
                self._resolved_page_cache.pop(index, None)
            if hasattr(self, "_update_preview_page_counter"):
                self._update_preview_page_counter()

    def _restart_analysis(self):
        if not self._preview_files or not self._is_novel():
            return
        self._cancel_worker_attr("_analysis_worker")
        params_key = self._params_key()
        cache_dir = self._ensure_analysis_cache(params_key)
        skip_indices = set(self._analysis_cache.keys())
        if len(skip_indices) >= len(self._preview_files):
            return
        worker = PageAnalysisWorker(
            self._preview_files,
            self._analysis_params(),
            True,
            self._cur_file_idx,
            self,
            max_workers=int(self.adv.get("preview_workers", 1)),
            cache_dir=cache_dir,
            skip_indices=skip_indices,
        )
        worker.page_ready.connect(self._on_page_analyzed)
        worker.finished.connect(lambda w=worker: self._on_analysis_worker_finished(w))
        self._analysis_worker = worker
        worker.start()

    def _on_analysis_worker_finished(self, worker):
        if getattr(self, "_analysis_worker", None) is worker:
            self._analysis_worker = None

    def _schedule_analysis(self):
        if not hasattr(self, "_analysis_timer"):
            self._analysis_timer = QTimer(self)
            self._analysis_timer.setSingleShot(True)
            self._analysis_timer.timeout.connect(self._restart_analysis)
        self._analysis_timer.start(250)

    def _on_page_analyzed(self, index: int, parts):
        if getattr(self, "_analysis_cache_key", None) != self._params_key():
            return
        already_cached = index in self._analysis_cache
        self._analysis_cache[index] = parts
        if hasattr(self, "_resolved_page_cache"):
            self._resolved_page_cache.pop(index, None)
        pages = self._rebuild_preview_pages()
        if index == self._cur_file_idx and not already_cached:
            self._refresh_preview()
        elif index == 0 and self._cur_file_idx == 0 and pages and pages[0]["file_idx"] != 0:
            self._cur_file_idx = pages[0]["file_idx"]
            self._cur_sub_idx = pages[0]["sub_idx"]
            self._refresh_preview()
        elif hasattr(self, "_update_preview_page_counter"):
            self._update_preview_page_counter(pages)
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is not None and isValid(dlg) and dlg.isVisible() and self._is_novel():
            by_file, scanned = self._ensure_gallery_cache()
            if index not in scanned:
                worker = GalleryItemBuildWorker(
                    file_idx=index,
                    file_path=self._preview_files[index],
                    base_parts=list(parts),
                    resolve_kwargs={
                        "is_novel": True,
                        "split_large_images": self._effective_split_large_images(),
                        "classification_overrides": dict(self._classification_overrides),
                        "illust_no_merge": dict(self._illust_no_merge),
                        "illust_side_crops": dict(self._illust_side_crops),
                        "side_crop_editing": False,
                        "cur_file_idx": -1,
                    },
                    r_params=self._render_params(),
                    trim_overrides=dict(self._illust_trim_overrides),
                    parent=self,
                )
                def _on_ready(f_idx: int, items: list):
                    bf, sc = self._ensure_gallery_cache()
                    bf[f_idx] = items
                    sc.add(f_idx)
                    d = getattr(self, "_gallery_dialog", None)
                    if d is not None and isValid(d) and d.isVisible():
                        d.sync_file_items(f_idx, items)
                worker.items_ready.connect(_on_ready)
                self._track_bg_worker(worker)
                worker.start()