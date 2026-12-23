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


def _shave_residual_white_edges(
    img: Image.Image,
    trim_top: bool,
    trim_bottom: bool,
    trim_left: bool,
    trim_right: bool,
    white_threshold: int,
    max_shave: int = 24,
) -> Image.Image:
    arr = np.asarray(img if img.mode == "RGB" else img.convert("RGB"))
    h, w = arr.shape[:2]
    if h < 10 or w < 10:
        return img
    edge_th = max(180, int(white_threshold) - 10)
    is_white = np.min(arr, axis=2) >= edge_th
    x1, y1, x2, y2 = 0, 0, w, h

    if trim_top:
        limit = min(max_shave, h - 10)
        if limit > 0:
            ratios = np.mean(is_white[:limit, x1:x2], axis=1)
            non_w = np.flatnonzero(ratios < 0.985)
            y1 += int(non_w[0]) if non_w.size else limit
    if trim_bottom:
        limit = min(max_shave, (y2 - y1) - 10)
        if limit > 0:
            ratios = np.mean(is_white[y2 - limit:y2, x1:x2], axis=1)[::-1]
            non_w = np.flatnonzero(ratios < 0.975)
            y2 -= int(non_w[0]) if non_w.size else limit
    if trim_left:
        limit = min(max_shave, (x2 - x1) - 10)
        if limit > 0:
            ratios = np.mean(is_white[y1:y2, :limit], axis=0)
            non_w = np.flatnonzero(ratios < 0.975)
            x1 += int(non_w[0]) if non_w.size else limit
    if trim_right:
        limit = min(max_shave, (x2 - x1) - 10)
        if limit > 0:
            ratios = np.mean(is_white[y1:y2, x2 - limit:x2], axis=0)[::-1]
            non_w = np.flatnonzero(ratios < 0.975)
            x2 -= int(non_w[0]) if non_w.size else limit

    if x1 == 0 and y1 == 0 and x2 == w and y2 == h:
        return img
    if x2 - x1 < 10 or y2 - y1 < 10:
        return img
    return img.crop((x1, y1, x2, y2))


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
) -> Image.Image:
    w, h = img.size
    if h < 10 or w < 10:
        return img
    bx1, by1, bx2, by2 = fast_trim_bounds(img, white_threshold=white_threshold, noise_ratio=noise_ratio, padding=padding)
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

    if padding <= 0:
        out = _shave_residual_white_edges(
            out,
            trim_top=trim_top,
            trim_bottom=trim_bottom,
            trim_left=trim_left,
            trim_right=trim_right,
            white_threshold=white_threshold,
            max_shave=max(24, out.height // 4),
        )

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
    if white_threshold == 248:
        cached = getattr(img, "_cached_is_blank", None)
        if cached is not None:
            return cached
    result = fast_is_blank(img, white_threshold=white_threshold)
    if white_threshold == 248:
        try:
            setattr(img, "_cached_is_blank", result)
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
