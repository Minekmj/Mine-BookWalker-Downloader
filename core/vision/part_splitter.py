from typing import List

import cv2
import numpy as np

from core.vision.fast_detector import fast_detect_header_cut, fast_find_vertical_split
from core.vision.fast_detector.layout import _is_monochrome_colored_text_page
from core.vision.image_utils import crop_top_bottom_pct, is_blank_image
from core.vision.novel_detector import SplitPart, analyze_novel_page


def _looks_like_non_body_art(img, orig_size) -> bool:
    if img is None or img.width < 10 or img.height < 10:
        return False
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    scale = min(1.0, 640.0 / max(rgb.width, rgb.height))
    small = rgb.resize((max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale)))) if scale < 1.0 else rgb
    arr = np.asarray(small)
    diff = np.max(arr, axis=2).astype(np.int16) - np.min(arr, axis=2).astype(np.int16)
    color_ratio = float(np.mean(diff > 24))
    if color_ratio >= 0.02 and not _is_monochrome_colored_text_page(rgb, orig_size=orig_size):
        return True
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    fg = ((gray < 210) | (diff > 24)).astype(np.uint8)
    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n_labels > 1:
        bh, bw = arr.shape[:2]
        areas = stats[1:, cv2.CC_STAT_AREA]
        heights = stats[1:, cv2.CC_STAT_HEIGHT]
        widths = stats[1:, cv2.CC_STAT_WIDTH]
        for a, ch, cw in zip(areas, heights, widths):
            if ch > bh * 0.14 and cw > bw * 0.06 and a > (bw * bh) * 0.008:
                return True
    return False


def _split_one_pass(
    part: SplitPart,
    read_direction: str,
    sensitivity: str,
    small_illust: bool,
    remove_text_header: bool,
    header_top_pct: float,
    header_cut_mode: str,
) -> List[SplitPart]:
    work_img = part.image
    cut_applied = part.header_cut_applied
    if remove_text_header and not cut_applied and header_cut_mode != "off" and header_top_pct > 0:
        if header_cut_mode == "always":
            cropped = crop_top_bottom_pct(part.image, header_top_pct)
            if cropped.size != part.image.size:
                work_img = cropped
                cut_applied = True
        else:
            cut_y = part.detected_header_cut_y if part.detected_header_cut_y >= 0 else fast_detect_header_cut(part.image, header_top_pct)
            if cut_y > 0 and part.image.height - cut_y >= 10:
                work_img = part.image.crop((0, cut_y, part.image.width, part.image.height))
                cut_applied = True

    separated = fast_find_vertical_split(work_img, read_direction=read_direction)
    if separated is None:
        return [part]

    ill_box, text_box = separated
    ill_img = part.image.crop((ill_box[0], 0, ill_box[2], part.image.height))
    ill_analysis = analyze_novel_page(
        ill_img,
        sensitivity=sensitivity,
        small_illust=small_illust,
        orig_size=part.image.size,
    )
    if not ill_analysis.is_illustration:
        return [part]
    text_img = part.image.crop((text_box[0], 0, text_box[2], part.image.height))
    text_analysis = analyze_novel_page(
        text_img,
        sensitivity=sensitivity,
        small_illust=small_illust,
        orig_size=part.image.size,
    )
    if text_analysis.is_illustration or (part.is_illustration and _looks_like_non_body_art(text_img, part.image.size)):
        if part.is_illustration:
            return [part]
        return [
            SplitPart(
                part.image,
                part.split_note,
                True,
                "양쪽 모두 삽화 감지",
                header_cut_applied=part.header_cut_applied,
                detected_header_cut_y=part.detected_header_cut_y,
                is_mini_illust=part.is_mini_illust,
                image_path=part.image_path,
                fingerprint=part.fingerprint,
                is_blank=part.is_blank,
                split_left=part.split_left,
                split_right=part.split_right,
            )
        ]

    ill_part = SplitPart(
        ill_img,
        "본문·삽화 분할: 삽화",
        True,
        "세로 경계면 기반 삽화 분리",
        header_cut_applied=False,
        split_left=part.split_left or (ill_box[0] > 0),
        split_right=part.split_right or (ill_box[2] < part.image.width),
    )
    text_part = SplitPart(
        text_img,
        "본문·삽화 분할: 텍스트",
        False,
        "본문 텍스트",
        header_cut_applied=False,
        split_left=part.split_left or (text_box[0] > 0),
        split_right=part.split_right or (text_box[2] < part.image.width),
    )

    if read_direction.upper() == "RTL":
        if ill_box[0] >= text_box[0]:
            return [ill_part, text_part]
        return [text_part, ill_part]
    if ill_box[0] <= text_box[0]:
        return [ill_part, text_part]
    return [text_part, ill_part]


def auto_separate_parts(
    parts: List[SplitPart],
    mode: str,
    read_direction: str,
    sensitivity: str = "normal",
    small_illust: bool = False,
    remove_text_header: bool = False,
    header_top_pct: float = 3.0,
    header_cut_mode: str = "auto",
    trim_before_illust_detect: bool = False,
    white_threshold: int = 240,
    split_large_images: bool = False,
) -> List[SplitPart]:
    if mode == "manga":
        return parts
    result: List[SplitPart] = []
    blank_th = max(245, min(252, int(white_threshold)))
    for part in parts:
        if part.is_blank is True or is_blank_image(part.image, white_threshold=blank_th):
            result.append(part)
            continue
        cur_parts = [part]
        for _ in range(2):
            next_parts: List[SplitPart] = []
            changed = False
            for cp in cur_parts:
                if cp.is_illustration or cp is part:
                    sp = _split_one_pass(
                        cp,
                        read_direction=read_direction,
                        sensitivity=sensitivity,
                        small_illust=small_illust,
                        remove_text_header=remove_text_header,
                        header_top_pct=header_top_pct,
                        header_cut_mode=header_cut_mode,
                    )
                    if len(sp) > 1:
                        changed = True
                    next_parts.extend(sp)
                else:
                    next_parts.append(cp)
            cur_parts = next_parts
            if not changed:
                break
        result.extend(cur_parts)
    return result