import hashlib
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from core.config.paths import DIR_FI_BACKUP
from core.vision.fast_detector import (
    fast_detect_header_cut,
    fast_detect_illustration_bounds,
    fast_find_vertical_split,
    fast_has_center_gutter,
    fast_trim_bounds,
)
from core.vision.image_utils import (
    is_blank_image,
    list_images_in_folder,
    load_image_rgb,
)
from core.vision.mode_detector import detect_folder_mode

TARGET_COVER_RATIO = 0.70
CACHE_VERSION = 11

Box = Tuple[int, int, int, int]


def _clamp_box(box: Box, max_w: int, max_h: int) -> Box:
    x1, y1, x2, y2 = box
    x1 = max(0, min(max_w - 1, int(x1)))
    y1 = max(0, min(max_h - 1, int(y1)))
    x2 = max(x1 + 1, min(max_w, int(x2)))
    y2 = max(y1 + 1, min(max_h, int(y2)))
    return (x1, y1, x2, y2)


def _sub_box(parent: Box, local: Box) -> Box:
    px1, py1, _, _ = parent
    lx1, ly1, lx2, ly2 = local
    return (px1 + lx1, py1 + ly1, px1 + lx2, py1 + ly2)


def _strip_outer_uniform_bars_box(img: Image.Image, max_ratio: float = 0.42) -> Box:
    w, h = img.size
    if w < 30 or h < 30:
        return (0, 0, w, h)
    arr = np.asarray(img if img.mode == "RGB" else img.convert("RGB"), dtype=np.int16)

    def _matches_ref(line_pixels: np.ndarray, ref_rgb: np.ndarray) -> bool:
        diff = np.max(np.abs(line_pixels - ref_rgb), axis=1)
        return float(np.mean(diff <= 16)) >= 0.96

    def _is_outer_bar(line_pixels: np.ndarray) -> Optional[np.ndarray]:
        med = np.median(line_pixels, axis=0)
        if _matches_ref(line_pixels, med):
            return med
        return None

    x1, y1, x2, y2 = 0, 0, w, h
    max_x = int(w * max_ratio)
    max_y = int(h * max_ratio)

    top_ref = _is_outer_bar(arr[0, :])
    if top_ref is not None:
        while y1 < max_y and (y2 - y1) > 40 and _matches_ref(arr[y1, x1:x2], top_ref):
            y1 += 1

    bot_ref = _is_outer_bar(arr[h - 1, :])
    if bot_ref is not None:
        while (h - y2) < max_y and (y2 - y1) > 40 and _matches_ref(arr[y2 - 1, x1:x2], bot_ref):
            y2 -= 1

    left_ref = _is_outer_bar(arr[y1:y2, 0])
    if left_ref is not None:
        while x1 < max_x and (x2 - x1) > 40 and _matches_ref(arr[y1:y2, x1], left_ref):
            x1 += 1

    right_ref = _is_outer_bar(arr[y1:y2, w - 1])
    if right_ref is not None:
        while (w - x2) < max_x and (x2 - x1) > 40 and _matches_ref(arr[y1:y2, x2 - 1], right_ref):
            x2 -= 1

    if x2 - x1 < 40 or y2 - y1 < 40:
        return (0, 0, w, h)
    return (x1, y1, x2, y2)


def _find_color_cover_x_box(img: Image.Image) -> Optional[Box]:
    w, h = img.size
    if w < 120 or h < 80:
        return None
    tw = min(320, w)
    th = max(40, int(round(h * (tw / float(w)))))
    small = img.resize((tw, th), Image.Resampling.BILINEAR)
    arr = np.asarray(small if small.mode == "RGB" else small.convert("RGB"), dtype=np.int16)
    max_ch = np.max(arr, axis=2)
    min_ch = np.min(arr, axis=2)
    sat = max_ch - min_ch
    is_color = sat > 20
    is_dark = min_ch < 225
    col_color = np.mean(is_color, axis=0)
    col_dark = np.mean(is_dark, axis=0)
    col_rich = (col_color >= 0.14) | (col_dark >= 0.55)
    if float(np.mean(col_rich)) < 0.25 or float(np.mean(col_rich)) > 0.96:
        return None
    best_len = 0
    best_span = None
    i = 0
    while i < tw:
        if not col_rich[i]:
            i += 1
            continue
        start = i
        gap = 0
        while i < tw:
            if col_rich[i]:
                gap = 0
            else:
                gap += 1
                if gap > 3:
                    break
            i += 1
        end = i - gap
        if end - start > best_len:
            best_len = end - start
            best_span = (start, end)
    if best_span is None:
        return None
    sx, ex = best_span
    span_ratio = (ex - sx) / float(tw)
    if span_ratio < 0.28 or span_ratio > 0.92:
        return None
    x1 = int(round((sx / float(tw)) * w))
    x2 = int(round((ex / float(tw)) * w))
    if x2 - x1 < 60:
        return None
    span_color = float(np.mean(col_color[sx:ex]))
    span_dark = float(np.mean(col_dark[sx:ex]))
    if span_color < 0.08 and span_dark < 0.45:
        return None
    return (x1, 0, x2, h)


def _side_text_page_penalty(arr: np.ndarray) -> float:
    h, w = arr.shape[:2]
    if w < 40 or h < 40:
        return 0.0
    max_ch = np.max(arr, axis=2).astype(np.int16)
    min_ch = np.min(arr, axis=2).astype(np.int16)
    sat = max_ch - min_ch
    col_white = np.mean(min_ch >= 236, axis=0)
    col_sat = np.mean(sat > 20, axis=0)
    col_low_art = (col_white >= 0.72) & (col_sat <= 0.04)
    left_run = 0
    while left_run < w // 2 and col_low_art[left_run]:
        left_run += 1
    right_run = 0
    while right_run < w // 2 and col_low_art[w - 1 - right_run]:
        right_run += 1
    frac = (left_run + right_run) / float(w)
    if frac >= 0.10:
        return min(1.2, frac * 2.2)
    return 0.0


def _edge_uniformity_penalty(arr: np.ndarray) -> float:
    h, w = arr.shape[:2]
    if w < 20 or h < 20:
        return 0.0
    bw = max(2, int(w * 0.025))
    bh = max(2, int(h * 0.025))
    strips = [
        arr[:bh, :, :],
        arr[-bh:, :, :],
        arr[:, :bw, :],
        arr[:, -bw:, :],
    ]
    penalty = 0.0
    for s in strips:
        flat = s.reshape(-1, 3)
        white_frac = float(np.mean(np.min(flat, axis=1) >= 245))
        if white_frac >= 0.97:
            penalty += 0.08 * white_frac
    return penalty


def _score_cover_candidate(
    cand: Image.Image,
    orig_area: int,
    source_tag: str,
) -> Optional[float]:
    w, h = cand.size
    if w < 60 or h < 80:
        return None
    if (w * h) < orig_area * 0.12:
        return None
    if is_blank_image(cand):
        return None

    ratio = w / float(h)
    if ratio < 0.35 or ratio > 1.85:
        return None

    ratio_err = abs(math.log(ratio / TARGET_COVER_RATIO))
    if ratio > 1.0:
        ratio_err += 0.70

    thumb = cand.copy()
    thumb.thumbnail((140, 200), Image.Resampling.BILINEAR)
    arr = np.asarray(thumb, dtype=np.uint8)
    non_white = float(np.mean(np.min(arr, axis=2) < 238))
    if non_white < 0.08:
        return None

    max_ch = np.max(arr, axis=2).astype(np.int16)
    min_ch = np.min(arr, axis=2).astype(np.int16)
    color_ratio = float(np.mean((max_ch - min_ch) > 26))
    edge_pen = _edge_uniformity_penalty(arr)
    side_pen = _side_text_page_penalty(arr)

    score = ratio_err + edge_pen + side_pen - 0.18 * non_white - 0.28 * color_ratio
    if "spread_right" in source_tag:
        score -= 0.55
    elif "vsplit" in source_tag:
        score -= 0.58
    elif "artbox" in source_tag:
        score -= 0.56
    elif "centered_cover" in source_tag:
        score -= 0.50
    elif "spread_left" in source_tag or "_left" in source_tag:
        score += 0.35
    elif "_right" in source_tag:
        score -= 0.25
    if "strip" in source_tag or "trim" in source_tag or "bounds" in source_tag:
        score -= 0.015

    return score


def _generate_cover_candidates(
    work: Image.Image,
    mode: str,
    adv: Optional[Dict] = None,
) -> List[Tuple[str, Box, Image.Image]]:
    adv = adv or {}
    W, H = work.size
    cover_crop_rect = adv.get("cover_crop_rect")

    pre_variants: List[Tuple[str, Box, Image.Image]] = [("raw", (0, 0, W, H), work)]

    for pct in (2.5, 3.5, 5.0):
        y_cut = fast_detect_header_cut(work, pct)
        if y_cut > 0 and H - y_cut >= 60:
            box = (0, y_cut, W, H)
            pre_variants.append((f"hauto_{pct}", box, work.crop(box)))
        y_pct = int(round(H * pct / 100.0))
        if y_pct > 2 and H - y_pct >= 60:
            box = (0, y_pct, W, H)
            pre_variants.append((f"hpct_{pct}", box, work.crop(box)))

    def _body_has_center_gutter(im: Image.Image) -> bool:
        iw, ih = im.size
        if iw < 40 or ih < 40:
            return False
        body = im.crop((0, int(ih * 0.08), iw, max(int(ih * 0.08) + 10, int(ih * 0.92))))
        return fast_has_center_gutter(body, white_threshold=235)

    split_variants: List[Tuple[str, Box, Image.Image]] = []
    for tag, pbox, base in pre_variants:
        bw, bh = base.size
        if bw > bh * 0.95 and bw >= 120:
            mid = bw // 2
            r_local = (mid, 0, bw, bh)
            l_local = (0, 0, mid, bh)
            r_img = base.crop(r_local)
            l_img = base.crop(l_local)
            has_gutter = _body_has_center_gutter(base)

            t_lr = fast_trim_bounds(base, white_threshold=238, noise_ratio=0.002, padding=0)
            s_lr = _strip_outer_uniform_bars_box(base, max_ratio=0.42)
            
            lx = max(t_lr[0], s_lr[0])
            rx = min(t_lr[2], s_lr[2])
            removed_x_ratio = (lx + (bw - rx)) / float(max(1, bw))
            is_centered_margin_cover = (
                removed_x_ratio >= 0.40
                and lx >= bw * 0.10
                and (bw - rx) >= bw * 0.10
                and (rx - lx) >= 60
            )

            art_box = _find_color_cover_x_box(base)
            if is_centered_margin_cover:
                c_box = (lx, max(t_lr[1], s_lr[1]), rx, min(t_lr[3], s_lr[3]))
                if c_box[3] - c_box[1] >= 60:
                    split_variants.append((f"{tag}_centered_cover", _sub_box(pbox, c_box), base.crop(c_box)))
                else:
                    split_variants.append((f"{tag}_whole", pbox, base))
            elif has_gutter and not is_blank_image(r_img):
                split_variants.append((f"{tag}_spread_right", _sub_box(pbox, r_local), r_img))
            elif bw >= bh * 1.20 and not is_blank_image(r_img):
                split_variants.append((f"{tag}_spread_right", _sub_box(pbox, r_local), r_img))
                if art_box is not None:
                    ax1, _, ax2, _ = art_box
                    art_w = ax2 - ax1
                    if art_w <= bw * 0.85 and (ax1 >= bw * 0.05 or (bw - ax2) >= bw * 0.05) and ax2 >= mid:
                        split_variants.append((f"{tag}_artbox", _sub_box(pbox, art_box), base.crop(art_box)))
                separated = fast_find_vertical_split(base, read_direction="RTL")
                if separated is not None:
                    ill_box, _ = separated
                    if ill_box[2] - ill_box[0] >= 60 and ill_box[2] >= mid:
                        v_local = (ill_box[0], 0, ill_box[2], bh)
                        split_variants.append((f"{tag}_vsplit", _sub_box(pbox, v_local), base.crop(v_local)))
            else:
                has_split_cand = False
                if art_box is not None:
                    ax1, _, ax2, _ = art_box
                    art_w = ax2 - ax1
                    if art_w <= bw * 0.90 and (ax1 >= bw * 0.05 or (bw - ax2) >= bw * 0.05):
                        split_variants.append((f"{tag}_artbox", _sub_box(pbox, art_box), base.crop(art_box)))
                        has_split_cand = True
                separated = fast_find_vertical_split(base, read_direction="RTL")
                if separated is not None:
                    ill_box, _ = separated
                    if ill_box[2] - ill_box[0] >= 60:
                        v_local = (ill_box[0], 0, ill_box[2], bh)
                        split_variants.append((f"{tag}_vsplit", _sub_box(pbox, v_local), base.crop(v_local)))
                        has_split_cand = True
                if not is_blank_image(r_img):
                    split_variants.append((f"{tag}_spread_right", _sub_box(pbox, r_local), r_img))
                    has_split_cand = True
                elif not is_blank_image(l_img):
                    split_variants.append((f"{tag}_left", _sub_box(pbox, l_local), l_img))
                    has_split_cand = True

                if not has_split_cand:
                    split_variants.append((f"{tag}_whole", pbox, base))

                if cover_crop_rect and len(cover_crop_rect) == 4:
                    rx, ry, rw, rh = [float(v) for v in cover_crop_rect]
                    rc_local = _clamp_box(
                        (int(round(rx * bw)), int(round(ry * bh)), int(round((rx + rw) * bw)), int(round((ry + rh) * bh))),
                        bw,
                        bh,
                    )
                    if rc_local != (0, 0, bw, bh) and rc_local[2] - rc_local[0] >= 60:
                        split_variants.append((f"{tag}_rect", _sub_box(pbox, rc_local), base.crop(rc_local)))
        else:
            split_variants.append((f"{tag}_whole", pbox, base))

    candidates: List[Tuple[str, Box, Image.Image]] = []
    seen_boxes = set()

    def _add(t: str, b: Box, im: Image.Image):
        b = _clamp_box(b, W, H)
        if b not in seen_boxes:
            seen_boxes.add(b)
            candidates.append((t, b, im))

    for tag, sbox, cand in split_variants:
        _add(tag, sbox, cand)

        ubox = _strip_outer_uniform_bars_box(cand)
        if ubox != (0, 0, cand.width, cand.height):
            u_img = cand.crop(ubox)
            _add(f"{tag}_strip", _sub_box(sbox, ubox), u_img)
        else:
            u_img = cand
            ubox = (0, 0, cand.width, cand.height)

        for wt in (235, 242):
            tbox = fast_trim_bounds(u_img, white_threshold=wt, noise_ratio=0.002, padding=0)
            if tbox != (0, 0, u_img.width, u_img.height):
                _add(
                    f"{tag}_trim{wt}",
                    _sub_box(_sub_box(sbox, ubox), tbox),
                    u_img.crop(tbox),
                )

        ibox = fast_detect_illustration_bounds(u_img, padding_ratio=0.002)
        if ibox != (0, 0, u_img.width, u_img.height):
            i_img = u_img.crop(ibox)
            i_abs = _sub_box(_sub_box(sbox, ubox), ibox)
            _add(f"{tag}_bounds", i_abs, i_img)
            ubox2 = _strip_outer_uniform_bars_box(i_img)
            if ubox2 != (0, 0, i_img.width, i_img.height):
                _add(f"{tag}_bounds_strip", _sub_box(i_abs, ubox2), i_img.crop(ubox2))

    return candidates


def _measure_trimmed_cover(img: Image.Image) -> Tuple[Image.Image, Box, float, float, bool]:
    w, h = img.size
    orig_area = max(1, w * h)
    if w < 20 or h < 20 or is_blank_image(img):
        return img, (0, 0, w, h), 1.0, 1.0, True

    cur_box: Box = (0, 0, w, h)
    cur_img = img

    ubox = _strip_outer_uniform_bars_box(cur_img, max_ratio=0.42)
    if ubox != (0, 0, cur_img.width, cur_img.height):
        cur_box = _sub_box(cur_box, ubox)
        cur_img = cur_img.crop(ubox)

    tbox = fast_trim_bounds(cur_img, white_threshold=238, noise_ratio=0.002, padding=0)
    if tbox != (0, 0, cur_img.width, cur_img.height):
        cur_box = _sub_box(cur_box, tbox)
        cur_img = cur_img.crop(tbox)

    ibox = fast_detect_illustration_bounds(cur_img, padding_ratio=0.002)
    if ibox != (0, 0, cur_img.width, cur_img.height):
        cur_box = _sub_box(cur_box, ibox)
        cur_img = cur_img.crop(ibox)

    ubox2 = _strip_outer_uniform_bars_box(cur_img, max_ratio=0.42)
    if ubox2 != (0, 0, cur_img.width, cur_img.height):
        cur_box = _sub_box(cur_box, ubox2)
        cur_img = cur_img.crop(ubox2)

    cur_box = _clamp_box(cur_box, w, h)
    kept_area = max(1, cur_img.width * cur_img.height)
    margin_ratio = max(0.0, min(1.0, 1.0 - (kept_area / float(orig_area))))

    thumb = cur_img.copy()
    thumb.thumbnail((140, 200), Image.Resampling.BILINEAR)
    arr = np.asarray(thumb, dtype=np.uint8)
    white_ratio = float(np.mean(np.min(arr, axis=2) >= 235)) if arr.size else 1.0
    blank = is_blank_image(cur_img) or white_ratio >= 0.96
    return cur_img, cur_box, margin_ratio, white_ratio, blank


def extract_optimal_cover_with_meta(
    img: Image.Image,
    mode: str = "novel",
    adv: Optional[Dict] = None,
) -> Tuple[Image.Image, List[float], str]:
    work = img.convert("RGB")
    if max(work.size) > 1400:
        work.thumbnail((1400, 1400), Image.Resampling.LANCZOS)

    W, H = work.size
    if W <= 0 or H <= 0:
        return work, [0.0, 0.0, 1.0, 1.0], "raw"

    def _to_meta(best_img: Image.Image, best_box: Box, best_tag: str) -> Tuple[Image.Image, List[float], str]:
        x1, y1, x2, y2 = _clamp_box(best_box, W, H)
        norm_rect = [
            round(x1 / float(W), 6),
            round(y1 / float(H), 6),
            round((x2 - x1) / float(W), 6),
            round((y2 - y1) / float(H), 6),
        ]
        return best_img, norm_rect, best_tag

    if W > H * 0.95 and W >= 120:
        base = work
        base_offset_y = 0
        y_cut = fast_detect_header_cut(work, 5.0)
        if y_cut > 0 and H - y_cut >= 60:
            base = work.crop((0, y_cut, W, H))
            base_offset_y = y_cut

        bw, bh = base.size
        w_img, w_box_local, w_margin, w_white, w_blank = _measure_trimmed_cover(base)
        w_box = _sub_box((0, base_offset_y, bw, base_offset_y + bh), w_box_local)
        w_ratio = w_img.width / float(max(1, w_img.height))

        if not w_blank and 0.50 <= w_ratio <= 0.95:
            return _to_meta(w_img, w_box, "whole_trimmed")

        mid = bw // 2
        r_local: Box = (mid, 0, bw, bh)
        l_local: Box = (0, 0, mid, bh)
        r_raw = base.crop(r_local)
        l_raw = base.crop(l_local)

        r_img, r_box_local, r_margin, r_white, r_blank = _measure_trimmed_cover(r_raw)
        l_img, l_box_local, l_margin, l_white, l_blank = _measure_trimmed_cover(l_raw)

        r_box = _sub_box((mid, base_offset_y, bw, base_offset_y + bh), r_box_local)
        l_box = _sub_box((0, base_offset_y, mid, base_offset_y + bh), l_box_local)

        r_eff = 1.0 if r_blank else max(r_margin, r_white * 0.85)
        l_eff = 1.0 if l_blank else max(l_margin, l_white * 0.85)

        if r_blank and not l_blank:
            chosen_side = "left"
        elif l_blank and not r_blank:
            chosen_side = "right"
        elif l_eff * 2.0 <= r_eff:
            chosen_side = "left"
        else:
            chosen_side = "right"

        chosen_img = l_img if chosen_side == "left" else r_img
        chosen_ratio = chosen_img.width / float(max(1, chosen_img.height))
        is_ambiguous = (
            (r_blank and l_blank)
            or chosen_ratio < 0.52
            or (abs(r_eff - l_eff) <= 0.10 and max(r_eff, l_eff) >= 0.25)
        )
        if is_ambiguous and not w_blank and w_ratio <= 1.05:
            return _to_meta(w_img, w_box, "whole_trimmed")

        if chosen_side == "left":
            return _to_meta(l_img, l_box, "spread_left")
        return _to_meta(r_img, r_box, "spread_right")

    w_img, w_box, _, _, w_blank = _measure_trimmed_cover(work)
    if not w_blank:
        return _to_meta(w_img, w_box, "raw_trimmed")
    return work, [0.0, 0.0, 1.0, 1.0], "raw"

def extract_optimal_cover_from_image(
    img: Image.Image,
    mode: str = "novel",
    adv: Optional[Dict] = None,
) -> Image.Image:
    cover, _, _ = extract_optimal_cover_with_meta(img, mode=mode, adv=adv)
    return cover


def _sample_interior_paths(files: List[Path], max_samples: int = 6) -> List[Path]:
    if len(files) <= 1:
        return []
    interior = files[1:]
    if len(interior) <= max_samples:
        return list(interior)
    step = (len(interior) - 1) / float(max_samples - 1)
    indices = sorted({int(round(i * step)) for i in range(max_samples)})
    return [interior[i] for i in indices]


def _optimize_settings_from_samples(
    files: List[Path],
    mode: str,
    cover_rect: List[float],
    cover_tag: str,
    adv: Optional[Dict] = None,
) -> Dict:
    adv = adv or {}
    samples = _sample_interior_paths(files, max_samples=6)
    wide_count = 0
    gutter_count = 0
    header_pcts: List[float] = []
    trim_deltas: List[Tuple[int, float]] = []

    for p in samples:
        try:
            im = load_image_rgb(p)
        except Exception:
            continue
        w, h = im.size
        if w > h * 1.05:
            wide_count += 1
        if fast_has_center_gutter(im, white_threshold=235):
            gutter_count += 1

        cut_y = fast_detect_header_cut(im, 5.5)
        if cut_y > 0 and h > 0:
            pct = (cut_y / float(h)) * 100.0
            if 0.8 <= pct <= 7.0:
                header_pcts.append(pct)

        for wt in (235, 240, 245):
            bx1, by1, bx2, by2 = fast_trim_bounds(im, white_threshold=wt, noise_ratio=0.0015, padding=0)
            trimmed_frac = 1.0 - ((bx2 - bx1) * (by2 - by1)) / float(max(1, w * h))
            trim_deltas.append((wt, trimmed_frac))

    n = max(1, len(samples))
    has_wide = wide_count >= max(1, n // 3)
    has_gutter = gutter_count >= max(1, n // 3)

    is_spread_cover = ("spread_right" in cover_tag) or ("_right" in cover_tag) or ("_left" in cover_tag)
    split_enabled = bool(has_wide or has_gutter or is_spread_cover)
    split_skip_first = not is_spread_cover

    if mode == "manga":
        split_large_images = bool(has_wide and not has_gutter)
    else:
        split_large_images = bool(has_wide and not has_gutter)

    if header_pcts:
        header_pcts.sort()
        p75 = header_pcts[min(len(header_pcts) - 1, int(len(header_pcts) * 0.75))]
        best_header_pct = round(max(2.0, min(6.0, p75 + 0.3)), 1)
    else:
        best_header_pct = round(float(adv.get("header_top_pct", 3.0) or 3.0), 1)

    has_top_crop_on_cover = ("hauto_" in cover_tag) or ("hpct_" in cover_tag) or (cover_rect[1] > 0.015)

    best_wt = 240
    if trim_deltas:
        avg_235 = [d for wt, d in trim_deltas if wt == 235]
        avg_240 = [d for wt, d in trim_deltas if wt == 240]
        if avg_235 and avg_240:
            m235 = sum(avg_235) / len(avg_235)
            m240 = sum(avg_240) / len(avg_240)
            if 0.02 <= m235 <= 0.40 and m235 > m240 + 0.03:
                best_wt = 235

    is_cropped_cover = (
        cover_rect[0] > 0.012
        or cover_rect[1] > 0.012
        or cover_rect[2] < 0.985
        or cover_rect[3] < 0.985
    )

    return {
        "mode": mode,
        "split_enabled": split_enabled,
        "split_skip_first": split_skip_first,
        "split_large_images": split_large_images,
        "trim_enabled": True,
        "white_threshold": best_wt,
        "remove_text_header": True,
        "header_cut_mode": "auto",
        "header_top_pct": best_header_pct,
        "crop_illustrations": bool(has_top_crop_on_cover or mode == "novel"),
        "cover_crop_enabled": bool(mode == "manga" and is_cropped_cover),
        "cover_crop_rect": list(cover_rect),
    }


def _folder_cache_key(folder: Path, files: List[Path]) -> Tuple[str, Dict]:
    first = files[0]
    st = first.stat()
    sig = {
        "folder_path": str(folder.resolve()),
        "folder_name": folder.name,
        "file_count": len(files),
        "first_name": first.name,
        "first_size": st.st_size,
        "first_mtime_ns": st.st_mtime_ns,
    }
    raw = f"{sig['folder_path']}|{sig['file_count']}|{sig['first_name']}|{sig['first_size']}|{sig['first_mtime_ns']}"
    key = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return key, sig


def optimize_folder_preset(
    folder: Path,
    sensitivity: str = "normal",
    adv: Optional[Dict] = None,
    backup_dir: Optional[Path] = None,
) -> Tuple[Optional[Image.Image], Dict]:
    files = list_images_in_folder(folder)
    if not files:
        return None, {"mode": "novel"}

    bdir = Path(backup_dir) if backup_dir is not None else DIR_FI_BACKUP
    bdir.mkdir(parents=True, exist_ok=True)
    key, sig = _folder_cache_key(folder, files)
    png_path = bdir / f"{key}.png"
    json_path = bdir / f"{key}.json"

    if png_path.is_file() and json_path.is_file():
        try:
            meta = json.loads(json_path.read_text(encoding="utf-8"))
            if (
                meta.get("cache_version") == CACHE_VERSION
                and meta.get("file_count") == sig["file_count"]
                and meta.get("first_name") == sig["first_name"]
                and meta.get("first_size") == sig["first_size"]
                and meta.get("first_mtime_ns") == sig["first_mtime_ns"]
                and isinstance(meta.get("preset"), dict)
            ):
                with Image.open(png_path) as im:
                    return im.convert("RGB"), meta["preset"]
        except Exception:
            pass

    mode, _, _, _ = detect_folder_mode(files, sensitivity=sensitivity)
    first_img = load_image_rgb(files[0])
    cover_img, cover_rect, cover_tag = extract_optimal_cover_with_meta(first_img, mode=mode, adv=adv)
    preset = _optimize_settings_from_samples(
        files=files,
        mode=mode,
        cover_rect=cover_rect,
        cover_tag=cover_tag,
        adv=adv,
    )

    try:
        cover_img.save(png_path, format="PNG")
        payload = {"cache_version": CACHE_VERSION, **sig, "cover_tag": cover_tag, "preset": preset}
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    return cover_img, preset


def extract_optimal_cover(
    folder: Path,
    sensitivity: str = "normal",
    adv: Optional[Dict] = None,
) -> Tuple[Optional[Image.Image], str]:
    cover_img, preset = optimize_folder_preset(folder, sensitivity=sensitivity, adv=adv)
    return cover_img, str(preset.get("mode", "novel"))
