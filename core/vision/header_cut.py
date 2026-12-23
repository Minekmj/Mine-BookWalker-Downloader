import numpy as np
from PIL import Image

from core.vision.fast_detector import fast_detect_header_cut
from core.vision.image_utils import crop_top_bottom_pct

HEADER_CUT_MODES = ("auto", "always", "off")


def _detect_small_folio_header_cut(img: Image.Image, top_pct: float) -> int:
    w, h = img.size
    if w < 40 or h < 80 or top_pct <= 0:
        return 0
    scan_h = min(h // 6, max(16, int(round(h * max(top_pct + 3.0, 5.5) / 100.0))))
    arr = np.asarray(img.crop((0, 0, w, scan_h)).convert("RGB"), dtype=np.int16)
    is_dark = np.min(arr, axis=2) < 225
    row_ratio = np.mean(is_dark, axis=1)
    
    ink_rows = np.flatnonzero(row_ratio > 0.002)
    if ink_rows.size == 0:
        return 0
    first_ink = int(ink_rows[0])
    
    if float(np.max(row_ratio[first_ink:min(scan_h, first_ink + 40)])) > 0.12:
        return 0
    min_gap = max(3, int(round(h * 0.004)))
    run = 0
    gap_start = -1
    for y in range(first_ink + 2, scan_h):
        if row_ratio[y] <= 0.0015:
            if run == 0:
                gap_start = y
            run += 1
            if run >= min_gap:
                
                band_h = gap_start - first_ink
                if 2 <= band_h <= max(12, int(round(h * 0.045))):
                    return min(scan_h, gap_start + run)
                return 0
        else:
            run = 0
            gap_start = -1
    return 0


def cut_header(img: Image.Image, top_pct: float, mode: str, is_illustration: bool) -> Image.Image:
    if mode == "off" or top_pct <= 0:
        return img
    if mode == "always":
        return crop_top_bottom_pct(img, top_pct)
    if not is_illustration:
        return crop_top_bottom_pct(img, top_pct)
    cut_y = fast_detect_header_cut(img, top_pct)
    if cut_y <= 0:
        cut_y = _detect_small_folio_header_cut(img, top_pct)
    if cut_y > 0 and img.height - cut_y >= 10:
        return img.crop((0, cut_y, img.width, img.height))
    return img
