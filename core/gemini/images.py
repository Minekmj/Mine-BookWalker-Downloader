import io

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _load_banner_font(size: int):
    for font_name in ("arialbd.ttf", "DejaVuSans-Bold.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(font_name, size=size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def detect_visual_line_spans(img: Image.Image, vertical_text: bool = True):
    arr = np.asarray(img.convert("L"))
    h, w = arr.shape
    if vertical_text:
        y0, y1 = max(0, int(h * 0.01)), min(h, max(1, int(h * 0.99)))
        band = arr[y0:y1, :]
        ink = (band < 225).sum(axis=0)
        raw_runs = []
        s = None
        for x in range(w):
            if ink[x] >= 2:
                if s is None:
                    s = x
            else:
                if s is not None:
                    raw_runs.append((s, x - 1))
                    s = None
        if s is not None:
            raw_runs.append((s, w - 1))
        if not raw_runs:
            return []
        gap_tol = max(4, int(round(w * 0.008)))
        merged = [raw_runs[0]]
        for rs, re_ in raw_runs[1:]:
            ps, pe = merged[-1]
            if rs - pe - 1 <= gap_tol:
                merged[-1] = (ps, re_)
            else:
                merged.append((rs, re_))
        spans = []
        for rs, re_ in merged:
            if (re_ - rs + 1) >= 3 and int(ink[rs:re_ + 1].sum()) >= 12:
                spans.append((rs, re_))
        spans.sort(key=lambda it: it[0], reverse=True)
        return spans
    else:
        x0, x1 = max(0, int(w * 0.01)), min(w, max(1, int(w * 0.99)))
        band = arr[:, x0:x1]
        ink = (band < 225).sum(axis=1)
        raw_runs = []
        s = None
        for y in range(h):
            if ink[y] >= 2:
                if s is None:
                    s = y
            else:
                if s is not None:
                    raw_runs.append((s, y - 1))
                    s = None
        if s is not None:
            raw_runs.append((s, h - 1))
        if not raw_runs:
            return []
        gap_tol = max(3, int(round(h * 0.005)))
        merged = [raw_runs[0]]
        for rs, re_ in raw_runs[1:]:
            ps, pe = merged[-1]
            if rs - pe - 1 <= gap_tol:
                merged[-1] = (ps, re_)
            else:
                merged.append((rs, re_))
        spans = []
        for rs, re_ in merged:
            if (re_ - rs + 1) >= 3 and int(ink[rs:re_ + 1].sum()) >= 12:
                spans.append((rs, re_))
        return spans


def _draw_grid_lines_on_canvas(canvas: Image.Image, spans, vertical_text: bool, hdr_or_side: int):
    if not spans:
        return
    w, h = canvas.size
    draw = ImageDraw.Draw(canvas)
    grid_color = (185, 185, 185)
    line_w = max(1, min(2, (w if vertical_text else h) // 900))
    if vertical_text:
        div_xs = []
        right_pad = max(4, ((spans[0][0] - spans[1][1]) // 2) if len(spans) > 1 else 10)
        div_xs.append(min(w - 1, spans[0][1] + right_pad))
        for i in range(len(spans) - 1):
            mid_x = (spans[i][0] + spans[i + 1][1]) // 2
            div_xs.append(max(0, min(w - 1, mid_x)))
            
        left_pad = max(4, ((spans[-2][0] - spans[-1][1]) // 2) if len(spans) > 1 else 10)
        div_xs.append(max(0, spans[-1][0] - left_pad))
        for dx in div_xs:
            draw.line([(dx, 0), (dx, h - 1)], fill=grid_color, width=line_w)
        if hdr_or_side > 2:
            draw.line([(0, hdr_or_side - 2), (w, hdr_or_side - 2)], fill=(0, 0, 0), width=2)
    else:
        div_ys = []
        top_pad = max(4, ((spans[1][0] - spans[0][1]) // 2) if len(spans) > 1 else 8)
        div_ys.append(max(0, spans[0][0] - top_pad))
        for i in range(len(spans) - 1):
            mid_y = (spans[i][1] + spans[i + 1][0]) // 2
            div_ys.append(max(0, min(h - 1, mid_y)))
        bot_pad = max(4, ((spans[-1][0] - spans[-2][1]) // 2) if len(spans) > 1 else 8)
        div_ys.append(min(h - 1, spans[-1][1] + bot_pad))
        for dy in div_ys:
            draw.line([(0, dy), (w - 1, dy)], fill=grid_color, width=line_w)
        if hdr_or_side > 2:
            draw.line([(hdr_or_side - 2, 0), (hdr_or_side - 2, h)], fill=(0, 0, 0), width=2)


def draw_grid_on_numbered_image(numbered_img: Image.Image, raw_img: Image.Image, vertical_text: bool = True) -> Image.Image:
    out = numbered_img.convert("RGB").copy()
    spans = detect_visual_line_spans(raw_img, vertical_text=vertical_text)
    if not spans:
        return out
    if vertical_text:
        hdr_or_side = max(0, out.height - raw_img.height)
    else:
        hdr_or_side = max(0, out.width - raw_img.width)
    _draw_grid_lines_on_canvas(out, spans, vertical_text=vertical_text, hdr_or_side=hdr_or_side)
    return out


def annotate_line_numbers(img: Image.Image, vertical_text: bool = True, draw_grid: bool = False) -> Image.Image:
    rgb = img.convert("RGB")
    spans = detect_visual_line_spans(rgb, vertical_text=vertical_text)
    if not spans:
        return rgb
    w, h = rgb.size
    if vertical_text:
        hdr_h = max(32, min(44, int(round(h * 0.032))))
        canvas = Image.new("RGB", (w, h + hdr_h), (255, 255, 255))
        canvas.paste(rgb, (0, hdr_h))
        draw = ImageDraw.Draw(canvas)
        if draw_grid:
            _draw_grid_lines_on_canvas(canvas, spans, vertical_text=True, hdr_or_side=hdr_h)
        draw.line([(0, hdr_h - 2), (w, hdr_h - 2)], fill=(0, 0, 0), width=2)
        font = _load_banner_font(max(15, min(24, int(round(hdr_h * 0.56)))))
        for num, (x0, x1) in enumerate(spans, start=1):
            cx = (x0 + x1) // 2
            label = str(num)
            try:
                bbox = draw.textbbox((0, 0), label, font=font)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            except Exception:
                tw, th = len(label) * 10, 16
            tx = max(1, min(w - tw - 1, cx - tw // 2))
            ty = max(1, (hdr_h - 4 - th) // 2)
            draw.text((tx, ty), label, fill=(0, 0, 0), font=font)
        return canvas
    else:
        side_w = max(34, min(48, int(round(w * 0.042))))
        canvas = Image.new("RGB", (w + side_w, h), (255, 255, 255))
        canvas.paste(rgb, (side_w, 0))
        draw = ImageDraw.Draw(canvas)
        if draw_grid:
            _draw_grid_lines_on_canvas(canvas, spans, vertical_text=False, hdr_or_side=side_w)
        draw.line([(side_w - 2, 0), (side_w - 2, h)], fill=(0, 0, 0), width=2)
        font = _load_banner_font(max(14, min(22, int(round(side_w * 0.48)))))
        for num, (y0, y1) in enumerate(spans, start=1):
            cy = (y0 + y1) // 2
            label = str(num)
            try:
                bbox = draw.textbbox((0, 0), label, font=font)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            except Exception:
                tw, th = len(label) * 10, 16
            tx = max(2, (side_w - 4 - tw) // 2)
            ty = max(1, min(h - th - 1, cy - th // 2))
            draw.text((tx, ty), label, fill=(0, 0, 0), font=font)
        return canvas


def _make_labeled_png_bytes(img: Image.Image, seq_idx: int, page_no: int, total_count: int = 0, vertical_text: bool = True, already_numbered: bool = False, raw_img: Image.Image = None) -> bytes:
    if not already_numbered:
        img = annotate_line_numbers(img, vertical_text=vertical_text, draw_grid=True)
    elif raw_img is not None:
        img = draw_grid_on_numbered_image(img, raw_img, vertical_text=vertical_text)
    else:
        if vertical_text:
            hdr_est = max(32, min(44, int(round(img.height * 0.031))))
            raw_crop = img.crop((0, hdr_est, img.width, img.height)) if img.height > hdr_est else img
        else:
            side_est = max(34, min(48, int(round(img.width * 0.040))))
            raw_crop = img.crop((side_est, 0, img.width, img.height)) if img.width > side_est else img
        img = draw_grid_on_numbered_image(img, raw_crop, vertical_text=vertical_text)
    w, h = img.size
    top_h = max(38, int(round(w * 0.042)))
    bot_h = max(28, int(round(w * 0.030)))
    canvas = Image.new("RGB", (w, h + top_h + bot_h), (255, 255, 255))
    canvas.paste(img, (0, top_h))

    draw = ImageDraw.Draw(canvas)
    
    draw.rectangle([0, 0, w, top_h - 1], fill=(17, 24, 39))
    draw.line([(0, top_h - 1), (w, top_h - 1)], fill=(250, 204, 21), width=2)

    seq_label = f"IMAGE #{seq_idx}/{total_count}" if total_count > 0 else f"IMAGE #{seq_idx}"
    top_label = f'JSON KEY: "page{page_no}"   |   {seq_label}   |   PAGE {page_no}'
    top_font = _load_banner_font(max(18, min(32, int(round(w * 0.026)))))
    draw.text((12, max(4, (top_h - 22) // 2)), top_label, fill=(250, 204, 21), font=top_font)

    y_bot = top_h + h
    draw.rectangle([0, y_bot, w, y_bot + bot_h - 1], fill=(30, 41, 59))
    draw.line([(0, y_bot), (w, y_bot)], fill=(148, 163, 184), width=1)
    bot_label = f'END OF {seq_label} ("page{page_no}")'
    bot_font = _load_banner_font(max(14, min(24, int(round(w * 0.020)))))
    draw.text((12, y_bot + max(3, (bot_h - 18) // 2)), bot_label, fill=(226, 232, 240), font=bot_font)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()
