from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image
from PySide6.QtCore import Signal
from ui.workers.safe_thread import SafeQThread
from PySide6.QtGui import QImage

from core.vision.image_utils import (
    crop_normalized_rect,
    detect_cover_crop_bounds,
    image_fingerprint,
    is_blank_image,
    list_images_in_folder,
    load_image_rgb,
)
from core.vision.cache_store import cache_ref_exists, get_cached_image, is_sqlite_ref, put_cached_part
from core.vision.cover_extractor import optimize_folder_preset
from core.vision.novel_detector import SplitPart
from ui.workers.entries import lookup_page_override
from core.vision.page_pipeline import (
    compute_base_parts,
    default_illust_trim_enabled,
    render_illustration_image,
    split_illustration_side_crop,
)


def pil_to_qimage(img: Optional[Image.Image]) -> Optional[QImage]:
    if img is None:
        return None
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def part_image(part: SplitPart) -> Optional[Image.Image]:
    if part.image is not None:
        return part.image
    if part.image_path is not None:
        if is_sqlite_ref(part.image_path):
            return get_cached_image(part.image_path)
        if Path(part.image_path).is_file():
            return load_image_rgb(Path(part.image_path))
    return None


def part_is_blank(part: SplitPart) -> bool:
    if part.is_blank is not None:
        return bool(part.is_blank)
    img = part_image(part)
    if img is None:
        return True
    blank = is_blank_image(img)
    part.is_blank = blank
    return blank


def classification_key_for_part(filename: str, part_idx: int, part: SplitPart) -> str:
    fp = part.fingerprint
    if not fp:
        img = part_image(part)
        fp = image_fingerprint(img) if img is not None else ""
        part.fingerprint = fp
    return f"{filename}::{part_idx}::{fp}"


def compute_and_cache_base_parts(
    file_path: Path,
    file_idx: int,
    is_novel: bool,
    analysis_params: Dict,
    cache_dir: Path,
    cover_crop_enabled: bool = False,
    cover_crop_rect: Optional[Tuple[float, float, float, float]] = None,
    no_auto_separate: Optional[Dict] = None,
) -> List[SplitPart]:
    img = load_image_rgb(file_path)
    if not is_novel and file_idx == 0 and cover_crop_enabled and cover_crop_rect:
        cropped = crop_normalized_rect(img, cover_crop_rect)
        parts = [SplitPart(cropped, "첫 장 표지 영역 자르기", True, "사용자 지정 표지 영역")]
    else:
        params = dict(analysis_params)
        params["auto_separate_disabled"] = bool((no_auto_separate or {}).get(file_path.name, False))
        parts = compute_base_parts(img, file_idx == 0, is_novel, params)

    blank_th = max(245, min(252, int(analysis_params.get("white_threshold", 240))))
    cached_parts: List[SplitPart] = []
    for part_idx, part in enumerate(parts):
        fp = part.fingerprint or image_fingerprint(part.image)
        blank = part.is_blank if part.is_blank is not None else is_blank_image(part.image, white_threshold=blank_th)
        out_path = put_cached_part(cache_dir, f"{file_idx:05d}_{part_idx:02d}", part.image)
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
    return cached_parts


def _apply_side_crops(
    file_path: Path,
    file_idx: int,
    parts: List[SplitPart],
    is_novel: bool,
    illust_side_crops: Dict,
    side_crop_editing: bool,
    cur_file_idx: int,
    read_direction: str = "RTL",
) -> List[SplitPart]:
    if not is_novel:
        return parts
    if side_crop_editing and file_idx == cur_file_idx:
        return parts
    fname = file_path.name
    expanded: List[SplitPart] = []
    for idx, part in enumerate(parts):
        key = classification_key_for_part(fname, idx, part)
        sc, sc_ok = lookup_page_override(illust_side_crops, fname, idx, part.fingerprint or '')
        if not sc_ok:
            sc = None
        if part.is_illustration and sc and len(sc) == 2 and (float(sc[0]) > 0.0 or float(sc[1]) > 0.0):
            p_img = part_image(part)
            if p_img is not None and not part_is_blank(part):
                src_part = SplitPart(
                    p_img,
                    part.split_note,
                    part.is_illustration,
                    part.analysis_reason,
                    header_cut_applied=part.header_cut_applied,
                    detected_header_cut_y=part.detected_header_cut_y,
                    is_mini_illust=part.is_mini_illust,
                    split_left=part.split_left,
                    split_right=part.split_right,
                )
                split_parts = split_illustration_side_crop(
                    src_part,
                    side_crop=(float(sc[0]), float(sc[1])),
                    origin_key=key,
                    read_direction=read_direction,
                )
                for sp in split_parts:
                    sp.fingerprint = image_fingerprint(sp.image)
                    sp.is_blank = is_blank_image(sp.image)
                expanded.extend(split_parts)
                continue
        expanded.append(part)
    return expanded


def resolve_parts_for_file(
    base_parts: List[SplitPart],
    file_path: Path,
    file_idx: int,
    is_novel: bool,
    split_large_images: bool,
    classification_overrides: Dict,
    illust_no_merge: Dict,
    illust_side_crops: Dict,
    side_crop_editing: bool = False,
    cur_file_idx: int = -1,
    no_auto_separate: Optional[Dict] = None,
    force_spread_merge: Optional[Dict] = None,
    read_direction: str = "RTL",
) -> List[SplitPart]:
    fname = file_path.name
    overrides: List[SplitPart] = []
    for part_index, part in enumerate(base_parts):
        ov_val, ov_ok = lookup_page_override(classification_overrides, fname, part_index, part.fingerprint or "")
        if ov_ok:
            value = bool(ov_val)
            part = SplitPart(
                part.image,
                part.split_note,
                value,
                "사용자 지정 삽화" if value else "사용자 지정 본문",
                header_cut_applied=part.header_cut_applied,
                detected_header_cut_y=part.detected_header_cut_y,
                is_mini_illust=part.is_mini_illust,
                image_path=part.image_path,
                fingerprint=part.fingerprint,
                is_blank=part.is_blank,
                split_left=part.split_left,
                split_right=part.split_right,
            )
        overrides.append(part)

    if is_novel and not split_large_images and len(overrides) > 1:
        non_blank = [p for p in overrides if not part_is_blank(p)]
        all_illust_merge = not illust_no_merge.get(fname, False) and len(non_blank) >= 2 and all(p.is_illustration for p in non_blank)
        manual_body_merge = len(non_blank) >= 2 and bool((force_spread_merge or {}).get(fname, False))
        if all_illust_merge or manual_body_merge:
            raw_img = load_image_rgb(file_path)
            if all_illust_merge and not manual_body_merge:
                from core.vision.novel_detector import _has_clear_page_gutter
                if _has_clear_page_gutter(raw_img, white_threshold=240):
                    all_illust_merge = False
        if all_illust_merge or manual_body_merge:
            fp = image_fingerprint(raw_img)
            blank = is_blank_image(raw_img)
            merged_note = "양면 삽화 병합" if all_illust_merge else "양면 본문 병합"
            merged_reason = "분리된 양면 삽화 자동 병합" if all_illust_merge else "사용자 양면 본문 병합"
            merged = SplitPart(
                raw_img,
                merged_note,
                all_illust_merge,
                merged_reason,
                header_cut_applied=False,
                fingerprint=fp,
                is_blank=blank,
                split_left=False,
                split_right=False,
            )
            m_val, m_ok = lookup_page_override(classification_overrides, fname, 0, fp)
            if m_ok:
                val = bool(m_val)
                merged.is_illustration = val
                merged.analysis_reason = "사용자 지정 삽화" if val else "사용자 지정 본문"
            expanded = _apply_side_crops(
                file_path,
                file_idx,
                [merged],
                is_novel,
                illust_side_crops,
                side_crop_editing,
                cur_file_idx,
                read_direction=read_direction,
            )
            return _apply_post_side_crop_overrides(expanded, fname, classification_overrides)

    expanded = _apply_side_crops(
        file_path,
        file_idx,
        overrides,
        is_novel,
        illust_side_crops,
        side_crop_editing,
        cur_file_idx,
        read_direction=read_direction,
    )
    return _apply_post_side_crop_overrides(expanded, fname, classification_overrides)


def _apply_post_side_crop_overrides(parts: List[SplitPart], fname: str, classification_overrides: Dict) -> List[SplitPart]:
    if not classification_overrides:
        return parts
    out: List[SplitPart] = []
    for idx, p in enumerate(parts):
        if getattr(p, "side_crop_origin_key", ""):
            ov_val, ov_ok = lookup_page_override(classification_overrides, fname, idx, p.fingerprint or "")
            if ov_ok:
                val = bool(ov_val)
                p = SplitPart(
                    p.image,
                    p.split_note,
                    val,
                    "사용자 지정 삽화" if val else "사용자 지정 본문",
                    header_cut_applied=p.header_cut_applied,
                    detected_header_cut_y=p.detected_header_cut_y,
                    is_mini_illust=p.is_mini_illust,
                    image_path=p.image_path,
                    fingerprint=p.fingerprint,
                    is_blank=p.is_blank,
                    side_crop_origin_key=p.side_crop_origin_key,
                    side_crop_applied=p.side_crop_applied,
                    split_left=p.split_left,
                    split_right=p.split_right,
                )
        out.append(p)
    return out


def _compose_split_parts_preview(rendered_items: List[Tuple[int, SplitPart, Image.Image]]) -> Tuple[Optional[Image.Image], List[Tuple[int, int, int, int, int]]]:
    if not rendered_items:
        return None, []
    if len(rendered_items) == 1:
        idx0, _, im0 = rendered_items[0]
        if im0 is None:
            return None, []
        return im0, [(0, 0, im0.width, im0.height, idx0)]

    ill_pos = next((i for i, (_, p, _) in enumerate(rendered_items) if p.is_illustration), None)
    if ill_pos is not None:
        sc_lefts = [item for item in rendered_items if item[1].split_note == "삽화 좌측 본문 분리"]
        sc_rights = [item for item in rendered_items if item[1].split_note == "삽화 우측 본문 분리"]
        mids = [rendered_items[ill_pos]]
        used = set(id(x) for x in sc_lefts + sc_rights + mids)
        auto_rights = [item for idx_i, item in enumerate(rendered_items) if id(item) not in used and idx_i < ill_pos]
        auto_lefts = [item for idx_i, item in enumerate(rendered_items) if id(item) not in used and idx_i > ill_pos]
        ordered = auto_lefts + sc_lefts + mids + sc_rights + auto_rights
    else:
        ordered = list(reversed(rendered_items))

    valid_items = [(s_idx, im.convert("RGB")) for s_idx, _, im in ordered if im is not None]
    if not valid_items:
        return None, []
    if len(valid_items) == 1:
        s_idx0, im0 = valid_items[0]
        return im0, [(0, 0, im0.width, im0.height, s_idx0)]

    max_h = max(im.height for _, im in valid_items)
    gap = max(18, int(round(max_h * 0.018)))
    total_w = sum(im.width for _, im in valid_items) + gap * (len(valid_items) - 1)
    canvas = Image.new("RGB", (total_w, max_h), (48, 51, 58))
    part_rects: List[Tuple[int, int, int, int, int]] = []
    x = 0
    for s_idx, im in valid_items:
        canvas.paste(im, (x, 0))
        part_rects.append((x, 0, x + im.width, im.height, s_idx))
        x += im.width + gap
    return canvas, part_rects


class PreviewRenderWorker(SafeQThread):
    rendered = Signal(int, dict)

    def __init__(self, request_id: int, snapshot: Dict, parent=None):
        super().__init__(parent)
        self._request_id = request_id
        self._snapshot = snapshot
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        s = self._snapshot
        file_idx: int = s["file_idx"]
        sub_idx: int = s["sub_idx"]
        file_path: Path = s["file_path"]
        is_novel: bool = s["is_novel"]
        params_key: str = s["params_key"]
        cache_dir: Path = s["cache_dir"]

        base_parts = s["cached_base_parts"]
        newly_computed_base: Optional[List[SplitPart]] = None
        if base_parts is None:
            base_parts = compute_and_cache_base_parts(
                file_path=file_path,
                file_idx=file_idx,
                is_novel=is_novel,
                analysis_params=s["analysis_params"],
                cache_dir=cache_dir,
                cover_crop_enabled=s["cover_crop_enabled"],
                cover_crop_rect=s["cover_crop_rect"],
                no_auto_separate=s["no_auto_separate"],
            )
            newly_computed_base = base_parts

        if self._cancelled:
            return

        resolved_parts = resolve_parts_for_file(
            base_parts=base_parts,
            file_path=file_path,
            file_idx=file_idx,
            is_novel=is_novel,
            split_large_images=s["split_large_images"],
            classification_overrides=s["classification_overrides"],
            illust_no_merge=s["illust_no_merge"],
            illust_side_crops=s["illust_side_crops"],
            side_crop_editing=s["side_crop_editing"],
            cur_file_idx=file_idx,
            no_auto_separate=s["no_auto_separate"],
            force_spread_merge=s.get("force_spread_merge"),
        )
        if self._cancelled:
            return

        if sub_idx < 0:
            sub_idx = max(0, len(resolved_parts) - 1)
        else:
            sub_idx = max(0, min(sub_idx, len(resolved_parts) - 1))

        raw_group = s.get("group_sub_indices") or [sub_idx]
        group_indices = [idx for idx in raw_group if 0 <= idx < len(resolved_parts)]
        if not group_indices:
            group_indices = [sub_idx]

        if not s["side_crop_editing"] and len(group_indices) > 1 and sub_idx not in group_indices:
            illust_idx = next((idx for idx in group_indices if resolved_parts[idx].is_illustration), None)
            if illust_idx is not None:
                sub_idx = illust_idx

        part = resolved_parts[sub_idx]
        p_img = part_image(part)
        if self._cancelled:
            return

        is_blank = True if p_img is None else part_is_blank(part)
        if self._cancelled:
            return

        display_qimg: Optional[QImage] = None
        edit_qimg: Optional[QImage] = None
        trim_this = False
        part_rects: List[Tuple[int, int, int, int, int]] = []

        if p_img is None or is_blank:
            display_qimg = pil_to_qimage(p_img)
        elif not is_novel:
            display_qimg = pil_to_qimage(p_img)
        elif not s["side_crop_editing"] and len(group_indices) > 1:
            r_params = s["render_params"]
            trim_overrides = s["illust_trim_overrides"]
            rendered_items: List[Tuple[int, SplitPart, Image.Image]] = []
            for g_idx in group_indices:
                g_part = resolved_parts[g_idx]
                g_img = part_image(g_part)
                if g_img is None or part_is_blank(g_part):
                    continue
                if g_part.is_illustration:
                    g_tv, g_tok = lookup_page_override(trim_overrides, file_path.name, g_idx, g_part.fingerprint or '')
                    if g_tok:
                        g_trim = bool(g_tv)
                    else:
                        g_trim = default_illust_trim_enabled(g_part, r_params)
                    if g_idx == sub_idx:
                        trim_this = g_trim
                    render_part = SplitPart(
                        g_img,
                        g_part.split_note,
                        True,
                        g_part.analysis_reason,
                        header_cut_applied=g_part.header_cut_applied,
                        detected_header_cut_y=g_part.detected_header_cut_y,
                        is_mini_illust=g_part.is_mini_illust,
                        split_left=g_part.split_left,
                        split_right=g_part.split_right,
                    )
                    g_disp = render_illustration_image(render_part, r_params, trim_override=g_trim, side_crop=None)
                    rendered_items.append((g_idx, g_part, g_disp))
                else:
                    rendered_items.append((g_idx, g_part, g_img))
                if self._cancelled:
                    return
            composed, part_rects = _compose_split_parts_preview(rendered_items)
            display_qimg = pil_to_qimage(composed if composed is not None else p_img)
            if part.is_illustration:
                edit_qimg = pil_to_qimage(p_img)
        elif part.is_illustration:
            r_params = s["render_params"]
            trim_overrides = s["illust_trim_overrides"]
            t_v, t_ok = lookup_page_override(trim_overrides, file_path.name, sub_idx, part.fingerprint or '')
            if t_ok:
                trim_this = bool(t_v)
            else:
                trim_this = default_illust_trim_enabled(part, r_params)

            if s["side_crop_editing"]:
                display_qimg = pil_to_qimage(p_img)
            else:
                render_part = SplitPart(
                    p_img,
                    part.split_note,
                    part.is_illustration,
                    part.analysis_reason,
                    header_cut_applied=part.header_cut_applied,
                    detected_header_cut_y=part.detected_header_cut_y,
                    is_mini_illust=part.is_mini_illust,
                    split_left=part.split_left,
                    split_right=part.split_right,
                )
                display_img = render_illustration_image(
                    render_part,
                    r_params,
                    trim_override=trim_this,
                    side_crop=None,
                )
                if self._cancelled:
                    return
                display_qimg = pil_to_qimage(display_img)
                edit_qimg = pil_to_qimage(p_img)
        else:
            display_qimg = pil_to_qimage(p_img)

        if self._cancelled:
            return

        self.rendered.emit(
            self._request_id,
            {
                "file_idx": file_idx,
                "sub_idx": sub_idx,
                "params_key": params_key,
                "base_parts": newly_computed_base,
                "resolved_parts": resolved_parts,
                "is_blank": is_blank,
                "trim_this": trim_this,
                "display_qimg": display_qimg,
                "edit_qimg": edit_qimg,
                "part_rects": part_rects,
                "group_sub_indices": group_indices,
            },
        )


class PreviewPreloadWorker(SafeQThread):
    preloaded = Signal(tuple, dict)

    def __init__(self, jobs: List[Tuple[tuple, Dict]], parent=None):
        super().__init__(parent)
        self._jobs = list(jobs)
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        for cache_key, s in self._jobs:
            if self._cancelled:
                return
            try:
                file_idx: int = s["file_idx"]
                sub_idx: int = s["sub_idx"]
                file_path: Path = s["file_path"]
                is_novel: bool = s["is_novel"]
                params_key: str = s["params_key"]
                cache_dir: Path = s["cache_dir"]
                base_parts = s["cached_base_parts"]
                newly_computed_base: Optional[List[SplitPart]] = None
                if base_parts is None:
                    base_parts = compute_and_cache_base_parts(
                        file_path=file_path,
                        file_idx=file_idx,
                        is_novel=is_novel,
                        analysis_params=s["analysis_params"],
                        cache_dir=cache_dir,
                        cover_crop_enabled=s["cover_crop_enabled"],
                        cover_crop_rect=s["cover_crop_rect"],
                        no_auto_separate=s["no_auto_separate"],
                    )
                    newly_computed_base = base_parts
                if self._cancelled:
                    return
                resolved_parts = resolve_parts_for_file(
                    base_parts=base_parts,
                    file_path=file_path,
                    file_idx=file_idx,
                    is_novel=is_novel,
                    split_large_images=s["split_large_images"],
                    classification_overrides=s["classification_overrides"],
                    illust_no_merge=s["illust_no_merge"],
                    illust_side_crops=s["illust_side_crops"],
                    side_crop_editing=False,
                    cur_file_idx=file_idx,
                    no_auto_separate=s["no_auto_separate"],
                    force_spread_merge=s.get("force_spread_merge"),
                )
                if self._cancelled:
                    return
                if sub_idx < 0:
                    sub_idx = max(0, len(resolved_parts) - 1)
                else:
                    sub_idx = max(0, min(sub_idx, len(resolved_parts) - 1))
                raw_group = s.get("group_sub_indices") or [sub_idx]
                group_indices = [idx for idx in raw_group if 0 <= idx < len(resolved_parts)]
                if not group_indices:
                    group_indices = [sub_idx]
                if len(group_indices) > 1 and sub_idx not in group_indices:
                    illust_idx = next((idx for idx in group_indices if resolved_parts[idx].is_illustration), None)
                    if illust_idx is not None:
                        sub_idx = illust_idx
                part = resolved_parts[sub_idx]
                p_img = part_image(part)
                if self._cancelled:
                    return
                is_blank = True if p_img is None else part_is_blank(part)
                display_qimg: Optional[QImage] = None
                edit_qimg: Optional[QImage] = None
                trim_this = False
                part_rects: List[Tuple[int, int, int, int, int]] = []
                if p_img is None or is_blank or not is_novel:
                    display_qimg = pil_to_qimage(p_img)
                elif len(group_indices) > 1:
                    r_params = s["render_params"]
                    trim_overrides = s["illust_trim_overrides"]
                    rendered_items: List[Tuple[int, SplitPart, Image.Image]] = []
                    for g_idx in group_indices:
                        g_part = resolved_parts[g_idx]
                        g_img = part_image(g_part)
                        if g_img is None or part_is_blank(g_part):
                            continue
                        if g_part.is_illustration:
                            g_tv, g_tok = lookup_page_override(trim_overrides, file_path.name, g_idx, g_part.fingerprint or "")
                            g_trim = bool(g_tv) if g_tok else default_illust_trim_enabled(g_part, r_params)
                            if g_idx == sub_idx:
                                trim_this = g_trim
                            rp = SplitPart(
                                g_img,
                                g_part.split_note,
                                True,
                                g_part.analysis_reason,
                                header_cut_applied=g_part.header_cut_applied,
                                detected_header_cut_y=g_part.detected_header_cut_y,
                                is_mini_illust=g_part.is_mini_illust,
                                split_left=g_part.split_left,
                                split_right=g_part.split_right,
                            )
                            rendered_items.append((g_idx, g_part, render_illustration_image(rp, r_params, trim_override=g_trim, side_crop=None)))
                        else:
                            rendered_items.append((g_idx, g_part, g_img))
                        if self._cancelled:
                            return
                    composed, part_rects = _compose_split_parts_preview(rendered_items)
                    display_qimg = pil_to_qimage(composed if composed is not None else p_img)
                    if part.is_illustration:
                        edit_qimg = pil_to_qimage(p_img)
                elif part.is_illustration:
                    r_params = s["render_params"]
                    trim_overrides = s["illust_trim_overrides"]
                    t_v, t_ok = lookup_page_override(trim_overrides, file_path.name, sub_idx, part.fingerprint or "")
                    trim_this = bool(t_v) if t_ok else default_illust_trim_enabled(part, r_params)
                    rp = SplitPart(
                        p_img,
                        part.split_note,
                        part.is_illustration,
                        part.analysis_reason,
                        header_cut_applied=part.header_cut_applied,
                        detected_header_cut_y=part.detected_header_cut_y,
                        is_mini_illust=part.is_mini_illust,
                        split_left=part.split_left,
                        split_right=part.split_right,
                    )
                    display_img = render_illustration_image(rp, r_params, trim_override=trim_this, side_crop=None)
                    if self._cancelled:
                        return
                    display_qimg = pil_to_qimage(display_img)
                    edit_qimg = pil_to_qimage(p_img)
                else:
                    display_qimg = pil_to_qimage(p_img)
                if self._cancelled:
                    return
                self.preloaded.emit(
                    cache_key,
                    {
                        "file_idx": file_idx,
                        "sub_idx": sub_idx,
                        "params_key": params_key,
                        "base_parts": newly_computed_base,
                        "resolved_parts": resolved_parts,
                        "is_blank": is_blank,
                        "trim_this": trim_this,
                        "display_qimg": display_qimg,
                        "edit_qimg": edit_qimg,
                        "part_rects": part_rects,
                        "group_sub_indices": group_indices,
                    },
                )
            except Exception:
                continue


class PreviewSearchWorker(SafeQThread):
    page_analyzed = Signal(int, object, str)
    found = Signal(int, int, int)
    not_found = Signal(int)

    def __init__(
        self,
        request_id: int,
        files: List[Path],
        start_file: int,
        start_part: int,
        target_is_illustration: bool,
        snapshot: Dict,
        parent=None,
    ):
        super().__init__(parent)
        self._request_id = request_id
        self._files = list(files)
        self._start_file = start_file
        self._start_part = start_part
        self._target_is_illustration = bool(target_is_illustration)
        self._snapshot = snapshot
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total = len(self._files)
        if total == 0:
            self.not_found.emit(self._request_id)
            return

        s = self._snapshot
        cached_map: Dict[int, List[SplitPart]] = s["cached_base_map"]
        params_key: str = s["params_key"]
        cache_dir: Path = s["cache_dir"]
        is_novel: bool = s["is_novel"]

        for file_offset in range(total):
            if self._cancelled:
                return
            file_index = (self._start_file + file_offset) % total
            file_path = self._files[file_index]
            base_parts = cached_map.get(file_index)
            if base_parts is None:
                base_parts = compute_and_cache_base_parts(
                    file_path=file_path,
                    file_idx=file_index,
                    is_novel=is_novel,
                    analysis_params=s["analysis_params"],
                    cache_dir=cache_dir,
                    cover_crop_enabled=s["cover_crop_enabled"],
                    cover_crop_rect=s["cover_crop_rect"],
                    no_auto_separate=s["no_auto_separate"],
                )
                if self._cancelled:
                    return
                self.page_analyzed.emit(file_index, base_parts, params_key)

            parts = resolve_parts_for_file(
                base_parts=base_parts,
                file_path=file_path,
                file_idx=file_index,
                is_novel=is_novel,
                split_large_images=s["split_large_images"],
                classification_overrides=s["classification_overrides"],
                illust_no_merge=s["illust_no_merge"],
                illust_side_crops=s["illust_side_crops"],
                side_crop_editing=False,
                cur_file_idx=-1,
                no_auto_separate=s["no_auto_separate"],
                force_spread_merge=s.get("force_spread_merge"),
            )
            start_sub = (self._start_part + 1) if file_offset == 0 else 0
            for part_index in range(start_sub, len(parts)):
                if self._cancelled:
                    return
                part = parts[part_index]
                if (not part_is_blank(part) or (not self._target_is_illustration and file_index > 0)) and (bool(part.is_illustration) == self._target_is_illustration):
                    self.found.emit(self._request_id, file_index, part_index)
                    return

        if not self._cancelled:
            self.not_found.emit(self._request_id)


class FolderModeWorker(SafeQThread):
    completed = Signal(int, str, object, str, object)

    def __init__(
        self,
        request_id: int,
        folder: Path,
        sensitivity: str,
        adv: Optional[Dict] = None,
        preset: Optional[Dict] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._request_id = request_id
        self._folder = folder
        self._sensitivity = sensitivity
        self._adv = dict(adv or {})
        self._preset = dict(preset) if isinstance(preset, dict) else None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        files = list_images_in_folder(self._folder)
        if self._cancelled:
            return
        preset = self._preset
        mode = "novel"
        if files:
            if preset is None:
                _, preset = optimize_folder_preset(
                    self._folder,
                    sensitivity=self._sensitivity,
                    adv=self._adv,
                )
            mode = str((preset or {}).get("mode", "novel"))
        if not self._cancelled:
            self.completed.emit(self._request_id, str(self._folder), files, mode, preset or {})


class CoverCropWorker(SafeQThread):
    completed = Signal(int, str, object, object)

    def __init__(self, request_id: int, action_mode: str, file_path: Path, parent=None):
        super().__init__(parent)
        self._request_id = request_id
        self._action_mode = action_mode
        self._file_path = file_path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        image = load_image_rgb(self._file_path)
        if self._cancelled:
            return
        bounds = None
        if self._action_mode == "auto":
            bounds = detect_cover_crop_bounds(image)
        if not self._cancelled:
            self.completed.emit(self._request_id, self._action_mode, image, bounds)


def build_gallery_items_for_parts(
    file_path: Path,
    file_idx: int,
    parts: List[SplitPart],
    r_params: Dict,
    trim_overrides: Dict,
    cancelled_fn=None,
) -> List[Dict]:
    items: List[Dict] = []
    total_parts = len(parts)
    for part_index, part in enumerate(parts):
        if cancelled_fn and cancelled_fn():
            return items
        if part_is_blank(part):
            continue
        p_img = part_image(part)
        if p_img is None:
            continue
        if part.is_illustration:
            tv, tok = lookup_page_override(trim_overrides, file_path.name, part_index, part.fingerprint or '')
            if tok:
                trim_this = bool(tv)
            else:
                trim_this = default_illust_trim_enabled(part, r_params)

            render_part = SplitPart(
                p_img,
                part.split_note,
                part.is_illustration,
                part.analysis_reason,
                header_cut_applied=part.header_cut_applied,
                detected_header_cut_y=part.detected_header_cut_y,
                is_mini_illust=part.is_mini_illust,
                split_left=part.split_left,
                split_right=part.split_right,
            )
            display_img = render_illustration_image(
                render_part,
                r_params,
                trim_override=trim_this,
                side_crop=None,
            )
        else:
            display_img = p_img
        if cancelled_fn and cancelled_fn():
            return items
        thumb = display_img.copy()
        thumb.thumbnail((240, 320), Image.Resampling.BILINEAR)
        qimg = _make_rounded_thumb_qimage(pil_to_qimage(thumb), 184, 148, 9)
        if cancelled_fn and cancelled_fn():
            return items
        items.append(
            {
                "file_idx": file_idx,
                "sub_idx": part_index,
                "total_parts": total_parts,
                "filename": file_path.name,
                "split_note": part.split_note or "",
                "is_illustration": bool(part.is_illustration),
                "qimage": qimg,
            }
        )
    return items


def _make_rounded_thumb_qimage(qimg, target_w: int = 184, target_h: int = 148, radius: int = 9):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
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


class GalleryItemBuildWorker(SafeQThread):
    items_ready = Signal(int, list)

    def __init__(
        self,
        file_idx: int,
        file_path: Path,
        base_parts=None,
        resolved_parts=None,
        resolve_kwargs: Optional[Dict] = None,
        r_params: Optional[Dict] = None,
        trim_overrides: Optional[Dict] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._file_idx = file_idx
        self._file_path = file_path
        self._base_parts = base_parts
        self._resolved_parts = resolved_parts
        self._resolve_kwargs = dict(resolve_kwargs or {})
        self._r_params = dict(r_params or {})
        self._trim_overrides = dict(trim_overrides or {})
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        parts = self._resolved_parts
        if parts is None and self._base_parts is not None:
            parts = resolve_parts_for_file(
                base_parts=self._base_parts,
                file_path=self._file_path,
                file_idx=self._file_idx,
                **self._resolve_kwargs,
            )
        if not parts or self._cancelled:
            return
        items = build_gallery_items_for_parts(
            file_path=self._file_path,
            file_idx=self._file_idx,
            parts=parts,
            r_params=self._r_params,
            trim_overrides=self._trim_overrides,
            cancelled_fn=lambda: self._cancelled,
        )
        if not self._cancelled:
            self.items_ready.emit(self._file_idx, items)


class IllustrationGalleryWorker(SafeQThread):
    page_analyzed = Signal(int, object, str)
    progress = Signal(int, int)
    file_scanned = Signal(int, int, list)
    scan_finished = Signal(int)

    def __init__(
        self,
        request_id: int,
        files: List[Path],
        snapshot: Dict,
        skip_files=None,
        parent=None,
    ):
        super().__init__(parent)
        self._request_id = request_id
        self._files = list(files)
        self._snapshot = snapshot
        self._skip_files = set(skip_files or ())
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total = len(self._files)
        if total == 0:
            self.scan_finished.emit(self._request_id)
            return

        s = self._snapshot
        cached_map: Dict[int, List[SplitPart]] = s["cached_base_map"]
        params_key: str = s["params_key"]
        cache_dir: Path = s["cache_dir"]
        is_novel: bool = s["is_novel"]
        r_params: Dict = s["render_params"]
        trim_overrides: Dict = s["illust_trim_overrides"]
        blank_th = max(245, min(252, int(s["analysis_params"].get("white_threshold", 240))))

        pending_indices = []
        done_count = 0
        for file_index in range(total):
            if file_index in self._skip_files:
                done_count += 1
            else:
                pending_indices.append(file_index)
        if done_count:
            self.progress.emit(done_count, total)

        def _scan_one(file_index: int):
            if self._cancelled:
                return file_index, None, []
            file_path = self._files[file_index]
            base_parts = cached_map.get(file_index)
            if base_parts is not None:
                for bp in base_parts:
                    if bp.image is None and (bp.image_path is None or not cache_ref_exists(bp.image_path)):
                        base_parts = None
                        break
            newly_analyzed = None
            work_base_parts = base_parts
            if base_parts is None:
                img = load_image_rgb(file_path)
                if not is_novel and file_index == 0 and s["cover_crop_enabled"] and s["cover_crop_rect"]:
                    cropped = crop_normalized_rect(img, s["cover_crop_rect"])
                    raw_parts = [SplitPart(cropped, "첫 장 표지 영역 자르기", True, "사용자 지정 표지 영역")]
                else:
                    ap = dict(s["analysis_params"])
                    ap["auto_separate_disabled"] = bool((s["no_auto_separate"] or {}).get(file_path.name, False))
                    raw_parts = compute_base_parts(img, file_index == 0, is_novel, ap)
                cached_parts = []
                mem_parts = []
                for part_idx, part in enumerate(raw_parts):
                    fp = part.fingerprint or image_fingerprint(part.image)
                    blank = part.is_blank if part.is_blank is not None else is_blank_image(part.image, white_threshold=blank_th)
                    out_path = put_cached_part(cache_dir, f"{file_index:05d}_{part_idx:02d}", part.image)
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
                    mem_parts.append(
                        SplitPart(
                            part.image,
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
                newly_analyzed = cached_parts
                work_base_parts = mem_parts
            if self._cancelled:
                return file_index, None, []
            parts = resolve_parts_for_file(
                base_parts=work_base_parts,
                file_path=file_path,
                file_idx=file_index,
                is_novel=is_novel,
                split_large_images=s["split_large_images"],
                classification_overrides=s["classification_overrides"],
                illust_no_merge=s["illust_no_merge"],
                illust_side_crops=s["illust_side_crops"],
                side_crop_editing=False,
                cur_file_idx=-1,
                no_auto_separate=s["no_auto_separate"],
                force_spread_merge=s.get("force_spread_merge"),
            )
            items = build_gallery_items_for_parts(
                file_path=file_path,
                file_idx=file_index,
                parts=parts,
                r_params=r_params,
                trim_overrides=trim_overrides,
                cancelled_fn=lambda: self._cancelled,
            )
            return file_index, newly_analyzed, items

        max_workers = max(2, min(8, int(s.get("max_workers", 4))))
        if pending_indices:
            executor = ThreadPoolExecutor(max_workers=max_workers)
            try:
                futs = [executor.submit(_scan_one, idx) for idx in pending_indices]
                for fut in as_completed(futs):
                    if self._cancelled:
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    file_index, newly_analyzed, items = fut.result()
                    if self._cancelled:
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    if newly_analyzed is not None:
                        self.page_analyzed.emit(file_index, newly_analyzed, params_key)
                    self.file_scanned.emit(self._request_id, file_index, items)
                    done_count += 1
                    self.progress.emit(done_count, total)
            finally:
                executor.shutdown(wait=not self._cancelled, cancel_futures=self._cancelled)

        if not self._cancelled:
            self.scan_finished.emit(self._request_id)