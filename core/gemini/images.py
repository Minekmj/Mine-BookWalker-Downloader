import io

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


def _make_labeled_png_bytes(img: Image.Image, seq_idx: int, page_no: int, total_count: int = 0) -> bytes:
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
