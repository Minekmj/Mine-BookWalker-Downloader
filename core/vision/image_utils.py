import threading
import hashlib
import re
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

from core.vision.fast_detector.margins import fast_should_skip_trim_hollow_rect
from core.vision.fast_detector import (
    fast_detect_illustration_bounds,
    fast_has_center_gutter,
    fast_is_blank,
    fast_trim_bounds,
)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def natural_sort_key(text: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def list_images_in_folder(folder: Path) -> List[Path]:
    if not folder.exists() or not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    files.sort(key=lambda p: natural_sort_key(p.name))
    return files


def load_image_rgb(path) -> Image.Image:
    from core.vision.cache_store import get_cached_image, is_sqlite_ref
    if is_sqlite_ref(path):
        cached = get_cached_image(path)
        if cached is not None:
            return cached
        raise FileNotFoundError(str(path))
    with Image.open(path) as im:
        try:
            exif = im.getexif()
            orient = exif.get(274, 1) if exif else 1
        except Exception:
            orient = 1
        if orient != 1:
            im = ImageOps.exif_transpose(im)
        if im.mode == "RGB":
            im.load()
            return im.copy()
        return im.convert("RGB")


def save_tmp_image(img: Image.Image, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    rgb.save(tmp, format="PNG", compress_level=1)
    try:
        tmp.replace(path)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        if not path.exists():
            raise
    return path


def load_entry_image(entry: Dict) -> Optional[Image.Image]:
    from core.vision.cache_store import get_cached_image, is_sqlite_ref
    img = entry.get("image")
    if img is not None:
        return img
    p = entry.get("image_path")
    if p:
        if is_sqlite_ref(p):
            return get_cached_image(p)
        path = Path(p)
        if path.is_file():
            return load_image_rgb(path)
    return None


def get_image_size(entry: Dict) -> Tuple[int, int]:
    from core.vision.cache_store import get_cached_size, is_sqlite_ref
    img = entry.get("image")
    if img is not None:
        return img.size
    sz = entry.get("image_size")
    if sz and len(sz) == 2:
        return (int(sz[0]), int(sz[1]))
    p = entry.get("image_path")
    if p:
        if is_sqlite_ref(p):
            csz = get_cached_size(p)
            if csz is not None:
                return csz
            return (0, 0)
        path = Path(p)
        if path.is_file():
            with Image.open(path) as im:
                return im.size
    return (0, 0)


def pack_image_rgb(img: Image.Image) -> Tuple[int, int, bytes]:
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    return (rgb.width, rgb.height, zlib.compress(rgb.tobytes(), level=1))


def unpack_image_rgb(packed: Tuple[int, int, bytes]) -> Image.Image:
    w, h, data = packed
    return Image.frombytes("RGB", (w, h), zlib.decompress(data))


def split_image_pages(
    img: Image.Image,
    direction: str = "RTL",
    only_if_wide: bool = True,
) -> List[Image.Image]:
    w, h = img.size
    if only_if_wide and w <= h:
        return [img]
    if w < 20:
        return [img]

    mid = w // 2
    left = img.crop((0, 0, mid, h))
    right = img.crop((mid, 0, w, h))

    if direction.upper() == "RTL":
        return [right, left]
    return [left, right]


def has_center_gutter(img: Image.Image, white_threshold: int = 235) -> bool:
    return fast_has_center_gutter(img, white_threshold=white_threshold)


def _find_pure_white_aa_bounds(
    arr: np.ndarray,
    white_threshold: int = 252,
    split_left: bool = False,
    split_right: bool = False,
    split_top: bool = False,
    split_bottom: bool = False,
):
    h, w = arr.shape[:2]
    if h < 10 or w < 10:
        return (0, 0, w, h)
    wt = max(252, min(255, int(white_threshold)))
    min_ch = np.min(arr, axis=2)
    is_white = min_ch >= wt
    luma = (
        0.299 * arr[:, :, 0].astype(np.float32)
        + 0.587 * arr[:, :, 1].astype(np.float32)
        + 0.114 * arr[:, :, 2].astype(np.float32)
    )

    def _scan_edge(
        white_mat: np.ndarray,
        luma_mat: np.ndarray,
        min_mat: np.ndarray,
        limit: int,
        full_dim: int,
        is_split_edge: bool,
    ) -> int:
        if limit <= 0:
            return 0
        pure_lines = np.all(white_mat[:limit], axis=1)
        jpeg_white_lines = (
            (np.mean(min_mat[:limit] >= 250, axis=1) >= 0.99)
            & np.all(min_mat[:limit] >= 246, axis=1)
            & (np.mean(luma_mat[:limit], axis=1) >= 252.0)
        )
        all_white = pure_lines | jpeg_white_lines
        idx = 0
        while idx < limit and bool(all_white[idx]):
            idx += 1

        if is_split_edge:
            inset_max = min(limit - 1, max(4, min(36, int(round(full_dim * 0.018)))))
            if idx <= inset_max:
                for k in range(idx + 1, inset_max + 1):
                    if bool(all_white[k]):
                        run_end = min(limit, k + 3)
                        if run_end > k and bool(np.all(all_white[k:run_end])):
                            idx = k
                            while idx < limit and bool(all_white[idx]):
                                idx += 1
                            break

        if idx >= limit:
            return idx

        if idx > 0:
            inner_white = np.all(min_mat[:limit] >= 250, axis=1)
            for step_k in range(1, 4):
                if idx + step_k + 1 >= limit:
                    break
                hair_luma = float(np.mean(luma_mat[idx : idx + step_k]))
                if hair_luma < 175.0:
                    break
                if bool(inner_white[idx + step_k]) and bool(inner_white[idx + step_k + 1]):
                    idx += step_k
                    while idx < limit and bool(inner_white[idx]):
                        idx += 1
                    break

        if idx >= limit:
            return idx

        aa_limit = max(2, int(round(full_dim * 0.01)))
        win_end = min(limit, idx + aa_limit)
        if win_end <= idx + 1:
            return idx

        win_luma = np.mean(luma_mat[idx:win_end], axis=1)
        win_content = np.mean((luma_mat[idx:win_end] < 225.0) | (min_mat[idx:win_end] < 218), axis=1)
        win_pale = np.mean(min_mat[idx:win_end] >= 232, axis=1)

        aa_used = 0
        if float(win_luma[0]) >= 236.0 and float(win_pale[0]) >= 0.80:
            min_l = float(np.min(win_luma))
            max_c = float(np.max(win_content))
            if (float(win_luma[0]) - min_l) >= 15.0 and max_c >= 0.18:
                solid_rel = -1
                for r_i in range(len(win_luma)):
                    if float(win_content[r_i]) >= 0.18 and float(win_luma[r_i]) < 228.0:
                        solid_rel = r_i
                        break
                if solid_rel > 0:
                    idx += solid_rel
                    aa_used = solid_rel

        if idx == 0:
            return 0

        while idx < win_end - 1 and aa_used < aa_limit:
            cur_w = white_mat[idx]
            active = ~cur_w
            if not bool(np.any(active)):
                break
            cur_l = luma_mat[idx][active]
            nxt_l = luma_mat[idx + 1][active]
            cur_m = min_mat[idx][active].astype(np.float32)
            nxt_m = min_mat[idx + 1][active].astype(np.float32)
            if float(np.mean(cur_l)) < 110.0:
                break
            darker_ratio = float(np.mean((nxt_l <= cur_l + 2.0) & (nxt_m <= cur_m + 2.0)))
            l_drop = float(np.mean(cur_l - nxt_l))
            m_drop = float(np.mean(cur_m - nxt_m))
            if darker_ratio >= 0.80 and (l_drop >= 5.0 or m_drop >= 8.0):
                idx += 1
                aa_used += 1
            else:
                break
        return idx

    y1 = _scan_edge(is_white, luma, min_ch, h - 10, h, split_top)
    y2 = h - _scan_edge(is_white[::-1, :], luma[::-1, :], min_ch[::-1, :], h - y1 - 10, h, split_bottom)
    sub_w = is_white[y1:y2, :]
    sub_l = luma[y1:y2, :]
    sub_m = min_ch[y1:y2, :]
    x1 = _scan_edge(sub_w.T, sub_l.T, sub_m.T, w - 10, w, split_left)
    x2 = w - _scan_edge(sub_w[:, ::-1].T, sub_l[:, ::-1].T, sub_m[:, ::-1].T, w - x1 - 10, w, split_right)
    if x2 - x1 < 10 or y2 - y1 < 10:
        return (0, 0, w, h)
    return (int(x1), int(y1), int(x2), int(y2))


def trim_white_margins(
    img: Image.Image,
    trim_top: bool = True,
    trim_bottom: bool = True,
    trim_left: bool = True,
    trim_right: bool = True,
    white_threshold: int = 240,
    noise_ratio: float = 0.0015,
    padding: int = 1,
    extra_px: int = 0,
    auto_guard: bool = False,
    split_left: bool = False,
    split_right: bool = False,
    split_top: bool = False,
    split_bottom: bool = False,
) -> Image.Image:
    w, h = img.size
    if h < 10 or w < 10:
        return img
    arr = np.asarray(img if img.mode == "RGB" else img.convert("RGB"))
    bx1, by1, bx2, by2 = _find_pure_white_aa_bounds(
        arr,
        white_threshold=int(white_threshold),
        split_left=split_left,
        split_right=split_right,
        split_top=split_top,
        split_bottom=split_bottom,
    )
    x1 = bx1 if trim_left else 0
    y1 = by1 if trim_top else 0
    x2 = bx2 if trim_right else w
    y2 = by2 if trim_bottom else h
    if auto_guard and (x1 != 0 or y1 != 0 or x2 != w or y2 != h):
        if fast_should_skip_trim_hollow_rect(img, (x1, y1, x2, y2), white_threshold=white_threshold):
            return img
    if x2 - x1 < 10 or y2 - y1 < 10:
        out = img
    elif x1 == 0 and y1 == 0 and x2 == w and y2 == h:
        out = img
    else:
        out = img.crop((x1, y1, x2, y2))

    ex = max(0, int(extra_px))
    if ex > 0:
        ow, oh = out.size
        nx1 = ex if trim_left else 0
        ny1 = ex if trim_top else 0
        nx2 = (ow - ex) if trim_right else ow
        ny2 = (oh - ex) if trim_bottom else oh
        if nx2 - nx1 >= 10 and ny2 - ny1 >= 10:
            out = out.crop((nx1, ny1, nx2, ny2))
    return out


def crop_top_bottom_pct(
    img: Image.Image,
    top_pct: float = 3.0,
    footer_bottom_pct: float = 0.0,
) -> Image.Image:
    if top_pct <= 0:
        return img
    w, h = img.size
    y1 = int(round(h * max(0.0, top_pct) / 100.0))
    if h - y1 < 10:
        return img
    return img.crop((0, y1, w, h))


def is_blank_image(img: Image.Image, white_threshold: int = 248) -> bool:
    th = int(white_threshold)
    cache_map = getattr(img, "_cached_is_blank_map", None)
    if isinstance(cache_map, dict) and th in cache_map:
        return cache_map[th]
    result = fast_is_blank(img, white_threshold=th)
    try:
        if not isinstance(cache_map, dict):
            cache_map = {}
            setattr(img, "_cached_is_blank_map", cache_map)
        cache_map[th] = result
    except Exception:
        pass
    return result


def image_fingerprint(img: Image.Image) -> str:
    cached = getattr(img, "_cached_fingerprint", None)
    if cached is not None:
        return cached
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    small = rgb.resize((64, 64), Image.Resampling.NEAREST)
    digest = hashlib.blake2b(digest_size=16)
    digest.update(f"{rgb.width}x{rgb.height}:".encode("ascii"))
    digest.update(small.tobytes())
    value = digest.hexdigest()
    try:
        setattr(img, "_cached_fingerprint", value)
    except Exception:
        pass
    return value


def crop_normalized_rect(img: Image.Image, rect) -> Image.Image:
    if not rect or len(rect) != 4:
        return img
    x, y, width, height = [float(value) for value in rect]
    x1 = max(0, min(img.width - 1, int(round(x * img.width))))
    y1 = max(0, min(img.height - 1, int(round(y * img.height))))
    x2 = max(x1 + 1, min(img.width, int(round((x + width) * img.width))))
    y2 = max(y1 + 1, min(img.height, int(round((y + height) * img.height))))
    if x2 - x1 < 10 or y2 - y1 < 10:
        return img
    return img.crop((x1, y1, x2, y2))


def detect_illustration_bounds(img: Image.Image, padding_ratio: float = 0.006):
    return fast_detect_illustration_bounds(img, padding_ratio=padding_ratio)


def detect_cover_crop_bounds(img: Image.Image) -> Tuple[int, int, int, int]:
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    w, h = rgb.size
    if w < 20 or h < 20:
        return (0, 0, w, h)
    bx1, by1, bx2, by2 = detect_illustration_bounds(rgb, padding_ratio=0.0)
    sub = rgb.crop((bx1, by1, bx2, by2))
    tx1, ty1, tx2, ty2 = fast_trim_bounds(sub, white_threshold=238, noise_ratio=0.002, padding=0)
    x1, y1, x2, y2 = bx1 + tx1, by1 + ty1, bx1 + tx2, by1 + ty2
    sub2 = rgb.crop((x1, y1, x2, y2))
    arr = np.asarray(sub2)
    sh2, sw2 = arr.shape[:2]
    if sw2 >= 20 and sh2 >= 20:
        is_white = np.min(arr, axis=2) >= 236
        sx1, sy1, sx2, sy2 = 0, 0, sw2, sh2
        max_y_shave = max(48, sh2 // 8)
        max_x_shave = max(48, sw2 // 8)
        for _ in range(min(max_y_shave, sh2 - 20)):
            if float(np.mean(is_white[sy1, sx1:sx2])) >= 0.975:
                sy1 += 1
            else:
                break
        for _ in range(min(max_y_shave, (sy2 - sy1) - 20)):
            if float(np.mean(is_white[sy2 - 1, sx1:sx2])) >= 0.975:
                sy2 -= 1
            else:
                break
        for _ in range(min(max_x_shave, (sx2 - sx1) - 20)):
            if float(np.mean(is_white[sy1:sy2, sx1])) >= 0.975:
                sx1 += 1
            else:
                break
        for _ in range(min(max_x_shave, (sx2 - sx1) - 20)):
            if float(np.mean(is_white[sy1:sy2, sx2 - 1])) >= 0.975:
                sx2 -= 1
            else:
                break
        x1, y1, x2, y2 = x1 + sx1, y1 + sy1, x1 + sx2, y1 + sy2
    x1 = max(0, min(w - 1, x1))
    y1 = max(0, min(h - 1, y1))
    x2 = max(x1 + 1, min(w, x2))
    y2 = max(y1 + 1, min(h, y2))
    return (x1, y1, x2, y2)


def crop_illustration_bounds(img: Image.Image, padding_ratio: float = 0.006) -> Image.Image:
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    bounds = detect_illustration_bounds(rgb, padding_ratio)
    return rgb.crop(bounds) if bounds != (0, 0, rgb.width, rgb.height) else rgb


def crop_side_pct(
    img: Image.Image,
    left_pct: float = 0.0,
    right_pct: float = 0.0,
) -> Image.Image:
    lp = max(0.0, min(49.0, float(left_pct)))
    rp = max(0.0, min(49.0, float(right_pct)))
    if lp <= 0.0 and rp <= 0.0:
        return img
    w, h = img.size
    x1 = int(round(w * lp / 100.0))
    x2 = w - int(round(w * rp / 100.0))
    if x2 - x1 < 10:
        return img
    return img.crop((x1, 0, x2, h))