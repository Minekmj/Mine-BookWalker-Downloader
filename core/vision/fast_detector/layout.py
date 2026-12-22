from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from core.vision.fast_detector.c_bridge import c_layout, ensure_rgb, rgb_buffer


def _detect_pale_illustration(
    rgb: Image.Image,
    sensitivity: str,
    orig_size: Optional[Tuple[int, int]] = None,
) -> Tuple[bool, str, float, float]:
    w, h = rgb.size
    orig_w, orig_h = orig_size if orig_size else (w, h)
    if w < orig_w * 0.15 or h < orig_h * 0.15:
        return False, "", 0.0, 0.0
    scale = min(1.0, 320.0 / max(w, h))
    small = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR) if scale < 1.0 else rgb
    arr = np.asarray(small)
    sh, sw = arr.shape[:2]
    if sh < 12 or sw < 12:
        return False, "", 0.0, 0.0
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY).astype(np.float32)
    diff = np.max(arr, axis=2).astype(np.int16) - np.min(arr, axis=2).astype(np.int16)
    bg = float(np.percentile(gray, 92))
    if bg < 180.0:
        bg = 255.0
    tone = bg - gray
    soft_mask = (tone >= 12.0) & (tone < 120.0)
    dark_mask = tone >= 120.0
    soft_ratio = float(np.mean(soft_mask))
    dark_ratio = float(np.mean(dark_mask))
    any_fg = ((tone >= 12.0) | (diff > 18)).astype(np.uint8)
    fg_ratio = float(np.mean(any_fg))
    if soft_ratio < 0.06:
        return False, "", soft_ratio, fg_ratio
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(any_fg, connectivity=8)
    if num_labels <= 1:
        return False, "", soft_ratio, fg_ratio
    total_px = float(sw * sh)
    max_area_ratio = 0.0
    has_soft_box = False
    has_large_soft_box = False
    for idx in range(1, num_labels):
        cw, ch, carea = int(stats[idx, 2]), int(stats[idx, 3]), int(stats[idx, 4])
        ar = carea / total_px
        if ar > max_area_ratio:
            max_area_ratio = ar
        if cw >= sw * 0.30 and ch >= sh * 0.25 and ar >= 0.05:
            has_soft_box = True
        if cw >= sw * 0.40 and ch >= sh * 0.35 and ar >= 0.12:
            has_large_soft_box = True
    th_soft_map = {"conservative": 0.20, "normal": 0.14, "sensitive": 0.09}
    th_soft = th_soft_map.get(sensitivity, 0.14)
    if has_soft_box and soft_ratio >= th_soft and soft_ratio >= dark_ratio * 1.8:
        return True, f"연한 흑백/음영 삽화 ({soft_ratio*100:.1f}%)", soft_ratio, max_area_ratio
    if has_large_soft_box and soft_ratio >= 0.06 and soft_ratio >= dark_ratio * 1.1:
        return True, f"연한 흑백/음영 삽화 ({soft_ratio*100:.1f}%)", soft_ratio, max_area_ratio
    return False, "", soft_ratio, max_area_ratio



def _is_monochrome_colored_text_page(
    rgb: Image.Image,
    orig_size: Optional[Tuple[int, int]] = None,
) -> bool:
    w, h = rgb.size
    if w < 20 or h < 20:
        return False
    orig_w, orig_h = orig_size if orig_size else (w, h)
    scale = min(1.0, 600.0 / max(w, h, orig_w, orig_h))
    if scale < 1.0:
        small = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR)
        s_orig_w = max(1, int(orig_w * scale))
        s_orig_h = max(1, int(orig_h * scale))
    else:
        small = rgb
        s_orig_w, s_orig_h = orig_w, orig_h

    arr = np.asarray(small)
    sh, sw = arr.shape[:2]
    total_px = float(max(1, sh * sw))
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    white_ratio = float(np.mean(gray >= 225))
    if white_ratio < 0.55:
        return False

    diff = np.max(arr, axis=2).astype(np.int16) - np.min(arr, axis=2).astype(np.int16)
    color_mask = diff > 24
    color_count = int(np.sum(color_mask))
    if color_count == 0:
        return False

    hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
    sat_mask = color_mask & (hsv[:, :, 1] > 28) & (hsv[:, :, 2] > 28)
    sat_count = int(np.sum(sat_mask))
    if sat_count >= 16:
        hues = hsv[:, :, 0][sat_mask].astype(np.int16)
        hist = np.bincount(hues, minlength=180)
        dom_h = int(np.argmax(hist))
        dist = np.abs(hues - dom_h)
        dist = np.minimum(dist, 180 - dist)
        uniform_ratio = float(np.mean(dist <= 18))
        if uniform_ratio < 0.78:
            return False

    fg = ((gray < 215) | color_mask).astype(np.uint8)
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    for idx in range(1, num_labels):
        cw, ch, carea = int(stats[idx, 2]), int(stats[idx, 3]), int(stats[idx, 4])
        area_ratio = carea / total_px
        if area_ratio >= 0.03:
            return False
        if cw >= s_orig_w * 0.25 and ch >= s_orig_h * 0.25 and area_ratio >= 0.015:
            return False

    col_mask = (np.sum(fg, axis=0) >= max(2, int(s_orig_h * 0.025))).astype(np.int8)
    max_narrow_w = max(4, int(max(sw, s_orig_w) * 0.12))
    c_diff = np.diff(np.concatenate(([0], col_mask, [0])))
    c_starts = np.flatnonzero(c_diff == 1)
    c_ends = np.flatnonzero(c_diff == -1)
    text_col_groups = int(np.sum((c_ends - c_starts) <= max_narrow_w))

    row_mask = (np.sum(fg, axis=1) >= max(2, int(s_orig_w * 0.025))).astype(np.int8)
    max_narrow_h = max(4, int(max(sh, s_orig_h) * 0.12))
    r_diff = np.diff(np.concatenate(([0], row_mask, [0])))
    r_starts = np.flatnonzero(r_diff == 1)
    r_ends = np.flatnonzero(r_diff == -1)
    text_row_groups = int(np.sum((r_ends - r_starts) <= max_narrow_h))

    return (text_col_groups >= 2) or (text_row_groups >= 2)


def fast_analyze_page(
    img: Image.Image,
    sensitivity: str = "normal",
    small_illust: bool = False,
    orig_size: Optional[Tuple[int, int]] = None,
) -> Tuple[bool, str, float, float, float, float]:
    w, h = img.size
    if w < 10 or h < 10:
        return False, "텍스트 추정", 0.0, 0.0, 0.0, 0.0
    orig_w, orig_h = orig_size if orig_size else (w, h)
    sens_map = {"conservative": 0, "normal": 1, "sensitive": 2}
    sens_idx = sens_map.get(sensitivity, 1)
    rgb = ensure_rgb(img)
    if c_layout is not None:
        try:
            is_ill, code, ink_r, col_r, mid_r, blob_r, _ = c_layout.analyze_page_fast(
                rgb_buffer(rgb), w, h, sens_idx, 1 if small_illust else 0, int(orig_w), int(orig_h)
            )
            reasons = {
                0: "본문 텍스트",
                1: "컬러 이미지",
                2: "큰 그림 영역 감지",
                3: "단독 소형 삽화 감지",
                4: "흑백 삽화",
                5: "배경이 흰색이 아님",
            }
            if is_ill and code != 5 and col_r < 0.06 and _is_chapter_banner_only_page(rgb, orig_size=(orig_w, orig_h)):
                return False, "본문 텍스트", col_r, ink_r, blob_r, mid_r
            if is_ill and code == 1 and _is_monochrome_colored_text_page(rgb, orig_size=(orig_w, orig_h)):
                return False, "본문 텍스트", col_r, ink_r, blob_r, mid_r
            return bool(is_ill), reasons.get(code, "텍스트 추정"), col_r, ink_r, blob_r, mid_r
        except Exception:
            pass

    scale = min(1.0, 800.0 / max(w, h, orig_w, orig_h))
    if scale < 1.0:
        resized = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR)
        s_orig_w, s_orig_h = max(1, int(orig_w * scale)), max(1, int(orig_h * scale))
    else:
        resized = rgb
        s_orig_w, s_orig_h = orig_w, orig_h
    arr = np.asarray(resized)
    sh, sw = arr.shape[:2]
    total_pixels = float(sw * sh)
    orig_pixels = float(max(1, s_orig_w * s_orig_h))
    diff = np.max(arr, axis=2).astype(np.int16) - np.min(arr, axis=2).astype(np.int16)
    color_mask = diff > 24
    color_ratio = float(np.mean(color_mask))
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    fg = ((gray < 215) | color_mask).astype(np.uint8)
    ink_ratio = float(np.mean(fg))
    midtone_ratio = float(np.mean((gray >= 55) & (gray <= 200)))
    col_ink = np.sum(fg, axis=0)
    col_col = np.sum(color_mask, axis=0)
    col_th = max(2, int(s_orig_h * 0.03))
    max_narrow_w = max(3, int(s_orig_w * 0.075))
    text_col_groups = 0
    in_grp = False
    grp_start = 0
    grp_ink = 0
    grp_col = 0
    for sx in range(sw):
        if col_ink[sx] >= col_th:
            if not in_grp:
                in_grp = True
                grp_start = sx
                grp_ink = 0
                grp_col = 0
            grp_ink += int(col_ink[sx])
            grp_col += int(col_col[sx])
        else:
            if in_grp:
                if sx - grp_start <= max_narrow_w and grp_col * 100 <= grp_ink * 35:
                    text_col_groups += 1
                in_grp = False
    if in_grp and (sw - grp_start <= max_narrow_w) and grp_col * 100 <= grp_ink * 35:
        text_col_groups += 1
    c_labels, _, c_stats, _ = cv2.connectedComponentsWithStats(color_mask.astype(np.uint8), connectivity=8)
    max_c_area = float(np.max(c_stats[1:, cv2.CC_STAT_AREA])) if c_labels > 1 else 0.0
    largest_color_blob = max_c_area / total_pixels
    max_color_orig = max_c_area / orig_pixels
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    max_fg_blob = float(np.max(stats[1:, cv2.CC_STAT_AREA])) if num_labels > 1 else 0.0
    largest_blob_ratio = max_fg_blob / total_pixels
    max_blob_orig_ratio = max_fg_blob / orig_pixels
    dominant_art_box = False
    large_drawing_box = False
    small_drawing_box = False
    for idx in range(1, num_labels):
        cw, ch, carea = int(stats[idx, 2]), int(stats[idx, 3]), int(stats[idx, 4])
        area_orig = carea / orig_pixels
        if cw >= s_orig_w * 0.40 and ch >= s_orig_h * 0.35 and area_orig >= 0.12:
            dominant_art_box = True
        if cw >= s_orig_w * 0.30 and ch >= s_orig_h * 0.25 and area_orig >= 0.08:
            large_drawing_box = True
        if small_illust and carea >= 4 and cw >= s_orig_w * 0.065 and ch >= s_orig_h * 0.045:
            small_drawing_box = True
    presets = {
        "conservative": {"color": 0.05, "color_full": 0.22, "color_blob": 0.008, "blob": 0.025, "ink": 0.36, "mid": 0.18},
        "normal": {"color": 0.025, "color_full": 0.16, "color_blob": 0.0045, "blob": 0.012, "ink": 0.28, "mid": 0.12},
        "sensitive": {"color": 0.015, "color_full": 0.10, "color_blob": 0.003, "blob": 0.006, "ink": 0.22, "mid": 0.08},
    }
    th = presets.get(sensitivity, presets["normal"])
    is_thin_text_strip = (sw < s_orig_w * 0.065) or (sh < s_orig_h * 0.045)
    has_any_text = text_col_groups >= 1
    has_substantive_text = text_col_groups >= 3
    is_compact = (small_illust and not has_substantive_text and not is_thin_text_strip and sw <= s_orig_w * 0.42 and sh <= s_orig_h * 0.45 and sw >= s_orig_w * 0.09 and sh >= s_orig_h * 0.08 and ink_ratio >= 0.16)
    if is_thin_text_strip and color_ratio < 0.08 and max_blob_orig_ratio < 0.006 and not small_drawing_box:
        return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if is_compact and small_drawing_box and not has_substantive_text:
        return True, f"단독 소형 삽화 감지 ({largest_blob_ratio*100:.2f}%)", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if has_substantive_text and not dominant_art_box and color_ratio < 0.12:
        return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if has_any_text and not dominant_art_box and not large_drawing_box and max_blob_orig_ratio < 0.10 and color_ratio < th["color"] and not (ink_ratio >= 0.30 and midtone_ratio >= 0.12):
        return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if color_ratio >= th["color_full"] or (color_ratio >= th["color"] and (not has_substantive_text or ((largest_color_blob >= th["color_blob"] or max_color_orig >= 0.005) and color_ratio >= 0.10))):
        if _is_monochrome_colored_text_page(rgb, orig_size=(orig_w, orig_h)):
            return False, "본문 텍스트 (컬러 글자)", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
        return True, f"컬러 이미지 ({color_ratio*100:.1f}%)", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if dominant_art_box or large_drawing_box or (not has_any_text and not is_thin_text_strip and largest_blob_ratio >= th["blob"] and max_blob_orig_ratio >= 0.006):
        if color_ratio < 0.06 and _is_chapter_banner_only_page(rgb, orig_size=(orig_w, orig_h)):
            return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
        return True, f"큰 그림 영역 감지 ({largest_blob_ratio*100:.2f}%)", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if small_illust and not has_any_text and not is_thin_text_strip and small_drawing_box:
        if color_ratio < 0.06 and _is_chapter_banner_only_page(rgb, orig_size=(orig_w, orig_h)):
            return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
        return True, f"단독 소형 삽화 감지 ({largest_blob_ratio*100:.2f}%)", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    if not has_substantive_text and not is_thin_text_strip and ink_ratio >= th["ink"] and midtone_ratio >= th["mid"]:
        if color_ratio < 0.06 and _is_chapter_banner_only_page(rgb, orig_size=(orig_w, orig_h)):
            return False, "본문 텍스트", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
        return True, "흑백 삽화/음영 밀도 높음", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio
    pale_ill, pale_reason, pale_mid, pale_blob = _detect_pale_illustration(rgb, sensitivity, orig_size=(orig_w, orig_h))
    if pale_ill:
        return True, pale_reason, color_ratio, max(ink_ratio, pale_mid), max(largest_blob_ratio, pale_blob), max(midtone_ratio, pale_mid)
    return False, "텍스트 추정", color_ratio, ink_ratio, largest_blob_ratio, midtone_ratio


def _is_repeating_banner(rgb_arr: np.ndarray, total_w: int, total_h: int, step_y: int = 1) -> bool:
    bh, bw = rgb_arr.shape[:2]
    if bw < 6 or bh < 20 or total_w <= 0 or total_h <= 0:
        return False
    diff = np.max(rgb_arr, axis=2).astype(np.int16) - np.min(rgb_arr, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.06:
        return False
    gray = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
    col_ink = np.mean((gray < 210) | (diff > 24), axis=0)
    dense = col_ink > 0.25
    best_s, best_e = 0, 0
    cur_s = -1
    for ix in range(len(dense)):
        if dense[ix]:
            if cur_s < 0:
                cur_s = ix
        else:
            if cur_s >= 0:
                if ix - cur_s > best_e - best_s:
                    best_s, best_e = cur_s, ix
                cur_s = -1
    if cur_s >= 0 and len(dense) - cur_s > best_e - best_s:
        best_s, best_e = cur_s, len(dense)
    if best_e - best_s < 6:
        return False
    x1, x2 = best_s, best_e
    bw = x2 - x1
    real_bh = bh * max(1, int(step_y))
    if bw < 6 or bw > total_w * 0.45 or real_bh < total_h * 0.55:
        return False
    min_aspect = 4.0 if bw > total_w * 0.30 else 2.5
    if real_bh / float(bw) < min_aspect:
        return False
    other_dense = int(np.sum(dense)) - bw
    if other_dense > max(int(bw * 1.5), int(total_w * 0.25)):
        return False
    gray = gray[:, x1:x2]
    if float(np.mean(gray >= 200)) >= 0.25:
        return False
    p10, p20, p80, p90 = np.percentile(gray, [10, 20, 80, 90])
    span = float(p90) - float(p10)
    if span < 12.0:
        return False
    thresholds = (
        0.5 * (float(p10) + float(p90)),
        float(p20) + max(6.0, span * 0.25),
        float(p80) - max(6.0, span * 0.25),
    )
    for thresh in thresholds:
        b = (gray >= thresh).astype(np.int8)
        row_trans = np.sum(np.abs(np.diff(b, axis=1)), axis=1)
        if float(np.mean(row_trans >= 2)) >= 0.50:
            return True
        col_trans = np.sum(np.abs(np.diff(b, axis=0)), axis=0)
        if float(np.mean(col_trans >= 24)) >= 0.50:
            return True
    return False


def _check_30pct_repeating_widths(widths) -> bool:
    vals = [int(v) for v in widths if int(v) >= 3]
    if len(vals) < 3:
        vals = [int(v) for v in widths if int(v) >= 2]
    if len(vals) < 3:
        return False
    arr = np.asarray(vals, dtype=np.float32)
    med0 = float(np.median(arr))
    q25, q75 = np.percentile(arr, [25, 75])
    iqr = max(2.0, float(q75) - float(q25))
    lo = max(1.0, float(q25) - 1.5 * iqr)
    hi = min(med0 * 2.2 + 2.0, float(q75) + 1.5 * iqr)
    trimmed = [v for v in vals if lo <= v <= hi]
    if len(trimmed) >= 5:
        s_trim = sorted(trimmed)
        if s_trim[-1] > med0 * 1.5:
            s_trim = s_trim[:-1]
        if len(s_trim) >= 4 and s_trim[0] < med0 * 0.5:
            s_trim = s_trim[1:]
        trimmed = s_trim
    if len(trimmed) < 3:
        return False
    avg = float(np.mean(trimmed))
    tol = max(2.0, avg * 0.30)
    match_cnt = sum(1 for v in trimmed if abs(v - avg) <= tol)
    return match_cnt >= 3 and match_cnt >= len(trimmed) * 0.50


def _has_regular_text_line_pattern(
    rgb_arr: np.ndarray,
    total_w: int,
    total_h: int,
    step_y: int = 1,
) -> bool:
    rh, rw = rgb_arr.shape[:2]
    if rw < 24 or rh < 20 or total_w <= 0 or total_h <= 0:
        return False
    diff = np.max(rgb_arr, axis=2).astype(np.int16) - np.min(rgb_arr, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.06:
        return False
    y1 = int(rh * 0.08)
    y2 = int(rh * 0.86)
    if y2 - y1 < 20:
        y1, y2 = 0, rh
    band = rgb_arr[y1:y2, :, :]
    bdiff = np.max(band, axis=2).astype(np.int16) - np.min(band, axis=2).astype(np.int16)
    bgray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    col_ink = np.mean((bgray < 210) | (bdiff > 24), axis=0)

    has_black = col_ink >= 0.025
    runs = []
    cur = bool(has_black[0])
    rs = 0
    for x in range(1, rw):
        nxt = bool(has_black[x])
        if nxt != cur:
            runs.append((cur, rs, x))
            cur = nxt
            rs = x
    runs.append((cur, rs, rw))

    black_runs = [(s, e) for is_b, s, e in runs if is_b]
    white_runs = [(s, e) for is_b, s, e in runs if not is_b]
    black_widths = [e - s for s, e in black_runs]
    white_widths = [e - s for s, e in white_runs]

    min_nw = max(3, int(total_w * 0.008))
    max_nw = max(6, int(total_w * 0.085))
    major_runs = [(s, e) for s, e in black_runs if min_nw <= (e - s) <= max_nw]
    if len(major_runs) < 3:
        return False

    centers = [0.5 * (s + e) for s, e in major_runs]
    min_pitch = max(6.0, float(total_w) * 0.020)
    pitches = [centers[i + 1] - centers[i] for i in range(len(centers) - 1) if (centers[i + 1] - centers[i]) >= min_pitch]
    pitch_regular = False
    if len(pitches) >= 2:
        avg_p = float(np.mean(pitches))
        tol_p = max(4.0, avg_p * 0.30)
        reg_cnt = sum(1 for p in pitches if abs(p - avg_p) <= tol_p)
        pitch_regular = reg_cnt >= 2 and reg_cnt >= len(pitches) * 0.5

    bw_regular = _check_30pct_repeating_widths(black_widths)
    ww_regular = _check_30pct_repeating_widths(white_widths)
    if not ((bw_regular and ww_regular) or (bw_regular and pitch_regular)):
        return False

    wide_runs = [(s, e) for s, e in black_runs if (e - s) > max_nw]
    if not wide_runs:
        return True

    text_span = major_runs[-1][1] - major_runs[0][0]
    for s, e in wide_runs:
        sub = rgb_arr[:, s:e, :]
        if _is_repeating_banner(sub, total_w, total_h, step_y=step_y):
            continue
        if (e - s) <= total_w * 0.30 and (e - s) < text_span:
            continue
        if (e - s) < text_span and not _check_is_illust_region(sub, total_w, total_h, step_y=step_y):
            continue
        return False
    return True


def _is_chapter_banner_only_page(
    rgb: Image.Image,
    orig_size: Optional[Tuple[int, int]] = None,
) -> bool:
    w, h = rgb.size
    if w < 20 or h < 40:
        return False
    orig_w, orig_h = orig_size if orig_size else (w, h)
    scale = min(1.0, 600.0 / max(w, h))
    small = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR) if scale < 1.0 else rgb
    arr = np.asarray(small)
    sh, sw = arr.shape[:2]
    s_orig_w = max(sw, int(round(orig_w * scale)))
    s_orig_h = max(sh, int(round(orig_h * scale)))

    _gray_chk = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    _dark_col = np.sum(_gray_chk < 100, axis=0)
    _bar_th = int(sh * 0.55)
    _lx = max(1, sw // 4)
    _rx = min(sw - 1, (sw * 3) // 4)
    if np.any(_dark_col[:_lx] >= _bar_th) and np.any(_dark_col[_rx:] >= _bar_th):
        return False
    if _is_repeating_banner(arr, s_orig_w, s_orig_h):
        return True
    if _has_regular_text_line_pattern(arr, s_orig_w, s_orig_h):
        return True

    diff = np.max(arr, axis=2).astype(np.int16) - np.min(arr, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.06:
        return False
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    col_ink = np.mean((gray < 210) | (diff > 24), axis=0)

    def _count_text_cols(sub_col_ink: np.ndarray) -> int:
        cnt = 0
        in_g = False
        gs = 0
        max_nw = max(3, int(s_orig_w * 0.075))
        for ix, val in enumerate(sub_col_ink):
            if val >= 0.03:
                if not in_g:
                    in_g = True
                    gs = ix
            else:
                if in_g:
                    if ix - gs <= max_nw:
                        cnt += 1
                    in_g = False
        if in_g and (len(sub_col_ink) - gs <= max_nw):
            cnt += 1
        return cnt

    rx = sw - 1
    while rx >= 0 and col_ink[rx] <= 0.015:
        rx -= 1
    if rx >= int(sw * 0.5):
        r_end = rx + 1
        while rx >= 0 and col_ink[rx] > 0.05:
            rx -= 1
        r_start = rx + 1
        bw_side = r_end - r_start
        if 6 <= bw_side <= sw * 0.38:
            is_rep = _is_repeating_banner(arr[:, r_start:r_end, :], s_orig_w, s_orig_h)
            rest_not_ill = r_start <= 6 or not _check_is_illust_region(arr[:, :r_start, :], s_orig_w, s_orig_h)
            text_larger = r_start > bw_side and _count_text_cols(col_ink[:r_start]) >= 3
            if rest_not_ill and (is_rep or text_larger):
                return True

    lx = 0
    while lx < sw and col_ink[lx] <= 0.015:
        lx += 1
    if lx < int(sw * 0.5):
        l_start = lx
        while lx < sw and col_ink[lx] > 0.05:
            lx += 1
        l_end = lx
        bw_side = l_end - l_start
        if 6 <= bw_side <= sw * 0.38:
            is_rep = _is_repeating_banner(arr[:, l_start:l_end, :], s_orig_w, s_orig_h)
            rest_not_ill = (sw - l_end) <= 6 or not _check_is_illust_region(arr[:, l_end:, :], s_orig_w, s_orig_h)
            text_larger = (sw - l_end) > bw_side and _count_text_cols(col_ink[l_end:]) >= 3
            if rest_not_ill and (is_rep or text_larger):
                return True

    return False


def _check_is_text_strip(band_rgb: np.ndarray) -> bool:
    bh, bw = band_rgb.shape[:2]
    if bw < 4 or bh < 20:
        return False
    diff = np.max(band_rgb, axis=2).astype(np.int16) - np.min(band_rgb, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.02:
        return False
    gray = cv2.cvtColor(band_rgb, cv2.COLOR_RGB2GRAY)
    dark_ratio = float(np.mean(gray < 180))
    pale_ratio = float(np.mean((gray >= 180) & (gray < 245)))
    if pale_ratio >= 0.05 and pale_ratio > dark_ratio * 2.5:
        return False
    fg = ((gray < 210) | (diff > 24)).astype(np.uint8)
    ink_ratio = float(np.mean(fg))
    if ink_ratio < 0.003 or ink_ratio > 0.65:
        return False
    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n_labels <= 1:
        return False
    areas = stats[1:, cv2.CC_STAT_AREA]
    heights = stats[1:, cv2.CC_STAT_HEIGHT]
    valid = areas >= 2
    if int(np.sum(valid)) < 3:
        return False
    max_bh = int(np.max(heights[valid]))
    max_area = int(np.max(areas[valid]))
    if max_bh > bh * 0.14 or max_area > (bw * bh) * 0.15:
        return False
    return True


def _is_valid_text_region(band_rgb: np.ndarray) -> bool:
    bh, bw = band_rgb.shape[:2]
    if bw < 4 or bh < 20:
        return False
    diff = np.max(band_rgb, axis=2).astype(np.int16) - np.min(band_rgb, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.02:
        return False
    gray = cv2.cvtColor(band_rgb, cv2.COLOR_RGB2GRAY)
    dark_ratio = float(np.mean(gray < 180))
    pale_ratio = float(np.mean((gray >= 180) & (gray < 245)))
    if pale_ratio >= 0.05 and pale_ratio > dark_ratio * 2.5:
        return False
    fg = ((gray < 210) | (diff > 24)).astype(np.uint8)
    ink_ratio = float(np.mean(fg))
    if ink_ratio < 0.003 or ink_ratio > 0.65:
        return False
    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n_labels <= 1:
        return False
    areas = stats[1:, cv2.CC_STAT_AREA]
    heights = stats[1:, cv2.CC_STAT_HEIGHT]
    valid = areas >= 2
    if int(np.sum(valid)) < 3:
        return False
    max_bh = int(np.max(heights[valid]))
    max_area = int(np.max(areas[valid]))
    if max_bh > bh * 0.14 or max_area > (bw * bh) * 0.15:
        return False
    return True


def _check_is_illust_region(rgb_arr: np.ndarray, total_w: int, total_h: int, step_y: int = 1) -> bool:
    rh, rw = rgb_arr.shape[:2]
    sy = max(1, int(step_y))
    if _is_repeating_banner(rgb_arr, total_w, total_h, step_y=sy):
        return False
    if rw < total_w * 0.12 or (rh * sy) < total_h * 0.25:
        return False
    diff = np.max(rgb_arr, axis=2).astype(np.int16) - np.min(rgb_arr, axis=2).astype(np.int16)
    if float(np.mean(diff > 24)) >= 0.02:
        return True
    gray = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
    fg = ((gray < 210) | (diff > 24)).astype(np.uint8)
    ink_ratio = float(np.mean(fg))
    pale_ratio = float(np.mean((gray >= 180) & (gray < 245)))
    if ink_ratio < 0.025 and pale_ratio < 0.05:
        return False
    mid_ratio = float(np.mean((gray >= 55) & (gray <= 200)))
    if ink_ratio >= 0.28 and mid_ratio >= 0.12:
        return True
    if pale_ratio >= 0.10 and ink_ratio + pale_ratio >= 0.14:
        return True
    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n_labels > 1:
        min_box_w = max(8, int(total_w * 0.04))
        min_box_area = (total_w * total_h) * 0.005
        for idx in range(1, n_labels):
            cw = int(stats[idx, cv2.CC_STAT_WIDTH])
            ch = int(stats[idx, cv2.CC_STAT_HEIGHT])
            carea = int(stats[idx, cv2.CC_STAT_AREA])
            if (carea * sy) >= (total_w * total_h) * 0.015:
                return True
            if (ch * sy) >= total_h * 0.15 and cw >= min_box_w and (carea * sy) >= min_box_area:
                return True
    return False


def _peel_side_text(arr: np.ndarray, rx1: int, rx2: int, side: str, orig_h: int = 0, step_y: int = 1) -> int:
    sh, total_w = arr.shape[:2]
    y1 = int(sh * 0.02)
    y2 = int(sh * 0.94)
    if y2 - y1 < 20:
        y1, y2 = 0, sh
    band = arr[y1:y2, :, :]
    gray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    diff = np.max(band, axis=2).astype(np.int16) - np.min(band, axis=2).astype(np.int16)
    col_ratio = np.mean((gray < 210) | (diff > 24), axis=0)

    min_text_w = max(4, total_w // 150)
    max_text_w = int(total_w * 0.16)
    max_furi_w = max(10, int(total_w * 0.025))
    max_total_peel = int(total_w * 0.80)

    cur_x = rx1 if side == "left" else rx2
    peeled = 0
    while peeled < max_total_peel:
        rw = (rx2 - cur_x) if side == "left" else (cur_x - rx1)
        if rw < int(total_w * 0.12):
            break
        if side == "left":
            x = cur_x
            while x < rx2 and col_ratio[x] <= 0.015:
                x += 1
            if x >= rx2:
                break
            text_start = x
            while x < rx2 and col_ratio[x] > 0.015 and (x - text_start) <= max_text_w:
                x += 1
            if x - text_start < min_text_w or x - text_start > max_text_w:
                break
            gap_start = x
            best_split = -1
            gx = gap_start
            while gx < rx2 and col_ratio[gx] <= 0.015:
                gx += 1
            if gx > gap_start:
                if gx < rx2 and col_ratio[gx] <= 0.045:
                    fx = gx
                    while fx < rx2 and col_ratio[fx] <= 0.045 and (fx - gx) <= max_furi_w:
                        fx += 1
                    if fx < rx2 and col_ratio[fx] <= 0.02:
                        fx2 = fx
                        while fx2 < rx2 and col_ratio[fx2] <= 0.02:
                            fx2 += 1
                        best_split = (fx + fx2) // 2
                    elif fx < rx2 and col_ratio[fx] >= 0.12 and col_ratio[fx - 1] <= 0.02:
                        best_split = fx - 1
                if best_split < 0:
                    best_split = (gap_start + gx) // 2
            if best_split <= text_start or best_split >= rx2:
                break
            if not _check_is_text_strip(band[:, cur_x:best_split, :]):
                break
            if not _check_is_illust_region(arr[:, best_split:rx2, :], total_w, orig_h or sh, step_y=step_y):
                break
            peeled += best_split - cur_x
            cur_x = best_split
        else:
            x = cur_x - 1
            while x >= rx1 and col_ratio[x] <= 0.015:
                x -= 1
            if x < rx1:
                break
            text_end = x + 1
            while x >= rx1 and col_ratio[x] > 0.015 and (text_end - x) <= max_text_w:
                x -= 1
            if text_end - (x + 1) < min_text_w or text_end - (x + 1) > max_text_w:
                break
            gap_end = x + 1
            best_split = -1
            gx = gap_end - 1
            while gx >= rx1 and col_ratio[gx] <= 0.015:
                gx -= 1
            if gx < gap_end - 1:
                if gx >= rx1 and col_ratio[gx] <= 0.045:
                    fx = gx
                    while fx >= rx1 and col_ratio[fx] <= 0.045 and (gx - fx) <= max_furi_w:
                        fx -= 1
                    if fx >= rx1 and col_ratio[fx] <= 0.02:
                        fx2 = fx
                        while fx2 >= rx1 and col_ratio[fx2] <= 0.02:
                            fx2 -= 1
                        best_split = (fx + fx2 + 1) // 2
                    elif fx >= rx1 and col_ratio[fx] >= 0.12 and col_ratio[fx + 1] <= 0.02:
                        best_split = fx + 1
                if best_split < 0:
                    best_split = (gap_end + gx + 1) // 2
            if best_split >= text_end or best_split <= rx1:
                break
            if not _check_is_text_strip(band[:, best_split:cur_x, :]):
                break
            if not _check_is_illust_region(arr[:, rx1:best_split, :], total_w, orig_h or sh, step_y=step_y):
                break
            peeled += cur_x - best_split
            cur_x = best_split
    return cur_x


def _peel_edge_ruby(
    arr: np.ndarray,
    ix1: int,
    ix2: int,
    side: str,
    orig_h: int = 0,
) -> int:
    sh, total_w = arr.shape[:2]
    if ix2 - ix1 < max(40, int(total_w * 0.25)):
        return ix1 if side == "left" else ix2
    by1 = int(sh * 0.02)
    by2 = int(sh * 0.98)
    if by2 - by1 < 20:
        by1, by2 = 0, sh
    band = arr[by1:by2, :, :]
    max_ruby_w = max(8, int(total_w * 0.028))
    min_gap_w = max(2, int(total_w * 0.004))
    max_scan = min(ix2 - ix1 - 20, max_ruby_w + max(10, int(total_w * 0.04)))
    if max_scan <= min_gap_w:
        return ix1 if side == "left" else ix2
    if side == "left":
        sub = band[:, ix1:ix1 + max_scan, :]
        ink = (sub[:, :, 0] < 225) | (sub[:, :, 1] < 225) | (sub[:, :, 2] < 225)
        col_ratio = np.mean(ink, axis=0)
        x = 0
        while x < len(col_ratio) and col_ratio[x] <= 0.003:
            x += 1
        if x >= len(col_ratio):
            return ix1
        r_start = x
        while x < len(col_ratio) and col_ratio[x] > 0.003:
            x += 1
        r_w = x - r_start
        if r_w < 1 or r_w > max_ruby_w:
            return ix1
        if float(np.max(col_ratio[r_start:x])) > 0.22:
            return ix1
        gap_start = x
        while x < len(col_ratio) and col_ratio[x] <= 0.012:
            x += 1
        if x - gap_start >= 1 and x < len(col_ratio) and col_ratio[x] >= 0.08:
            return ix1 + (gap_start + x) // 2
        return ix1
    sub = band[:, ix2 - max_scan:ix2, :]
    ink = (sub[:, :, 0] < 225) | (sub[:, :, 1] < 225) | (sub[:, :, 2] < 225)
    col_ratio = np.mean(ink, axis=0)
    x = len(col_ratio) - 1
    while x >= 0 and col_ratio[x] <= 0.003:
        x -= 1
    if x < 0:
        return ix2
    r_end = x + 1
    while x >= 0 and col_ratio[x] > 0.003:
        x -= 1
    r_start = x + 1
    r_w = r_end - r_start
    if r_w < 1 or r_w > max_ruby_w:
        return ix2
    if float(np.max(col_ratio[r_start:r_end])) > 0.22:
        return ix2
    gap_end = r_start
    while x >= 0 and col_ratio[x] <= 0.012:
        x -= 1
    if gap_end - (x + 1) >= 1 and x >= 0 and col_ratio[x] >= 0.08:
        return ix2 - max_scan + (gap_end + x + 1) // 2
    return ix2


def _refine_vertical_split(
    rgb: Image.Image,
    initial_split: Optional[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]],
    read_direction: str = "RTL",
) -> Optional[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]]:
    w, h = rgb.size
    step_y = 3 if h > 900 else (2 if h > 600 else 1)
    arr = np.asarray(rgb)[::step_y, :, :]
    if initial_split is not None:
        ill_box, text_box = initial_split
        ix1, _, ix2, _ = ill_box
        tx1, _, tx2, _ = text_box
        sh_arr = arr.shape[0]
        by1 = int(sh_arr * 0.08)
        by2 = int(sh_arr * 0.86)
        if by2 - by1 < 20:
            by1, by2 = 0, sh_arr
        if not _is_valid_text_region(arr[by1:by2, tx1:tx2, :]):
            return None
        if tx2 <= ix1 + 2:
            new_ix1 = _peel_side_text(arr, ix1, ix2, "left", orig_h=h, step_y=step_y)
            new_ix1 = _peel_edge_ruby(arr, new_ix1, ix2, "left", orig_h=h)
            if new_ix1 > ix1:
                ix1 = new_ix1
                tx2 = new_ix1
        elif tx1 >= ix2 - 2:
            new_ix2 = _peel_side_text(arr, ix1, ix2, "right", orig_h=h, step_y=step_y)
            new_ix2 = _peel_edge_ruby(arr, ix1, new_ix2, "right", orig_h=h)
            if new_ix2 < ix2:
                ix2 = new_ix2
                tx1 = new_ix2
        if (ix2 - ix1) < w * 0.60 or (tx2 - tx1) > (ix2 - ix1):
            return None
        ill_slice = arr[:, ix1:ix2, :]
        if _is_repeating_banner(ill_slice, w, h, step_y=step_y):
            return None
        if _has_regular_text_line_pattern(ill_slice, w, h, step_y=step_y):
            return None
        if not _check_is_illust_region(ill_slice, w, h, step_y=step_y):
            return None
        if _is_monochrome_colored_text_page(Image.fromarray(ill_slice), orig_size=(w, max(1, h // step_y))):
            return None
        return ((ix1, 0, ix2, h), (tx1, 0, tx2, h))

    left_cut = _peel_edge_ruby(arr, _peel_side_text(arr, 0, w, "left", orig_h=h, step_y=step_y), w, "left", orig_h=h)
    right_cut = _peel_edge_ruby(arr, 0, _peel_side_text(arr, 0, w, "right", orig_h=h, step_y=step_y), "right", orig_h=h)
    cand = None
    if left_cut > 0 and right_cut == w:
        cand = ((left_cut, 0, w, h), (0, 0, left_cut, h))
    elif right_cut < w and left_cut == 0:
        cand = ((0, 0, right_cut, h), (right_cut, 0, w, h))
    elif left_cut > 0 and right_cut < w:
        if left_cut >= (w - right_cut):
            cand = ((left_cut, 0, w, h), (0, 0, left_cut, h))
        else:
            cand = ((0, 0, right_cut, h), (right_cut, 0, w, h))
    if cand is None:
        return None
    (ix1, _, ix2, _), (tx1, _, tx2, _) = cand
    if (ix2 - ix1) < w * 0.60 or (tx2 - tx1) > (ix2 - ix1):
        return None
    ill_slice = arr[:, ix1:ix2, :]
    if _is_repeating_banner(ill_slice, w, h, step_y=step_y):
        return None
    if _has_regular_text_line_pattern(ill_slice, w, h, step_y=step_y):
        return None
    if not _check_is_illust_region(ill_slice, w, h, step_y=step_y):
        return None
    if _is_monochrome_colored_text_page(Image.fromarray(ill_slice), orig_size=(w, max(1, h // step_y))):
        return None
    return cand


def fast_find_vertical_split(
    img: Image.Image,
    read_direction: str = "RTL",
) -> Optional[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]]:
    w, h = img.size
    if w < 120 or h < 120:
        return None
    rgb = ensure_rgb(img)
    rtl = 1 if read_direction.upper() == "RTL" else 0
    initial_split = None
    if c_layout is not None:
        try:
            initial_split = c_layout.find_vertical_split(rgb_buffer(rgb), w, h, rtl)
        except Exception:
            initial_split = None
    return _refine_vertical_split(rgb, initial_split, read_direction=read_direction)
