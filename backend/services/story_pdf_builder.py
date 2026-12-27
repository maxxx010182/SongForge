"""Вёрстка 12-страничного PDF для печати (А4 книга, А4 альбом, квадрат) + QR-код + схема форматов."""

from __future__ import annotations

import math
import random
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Iterable

import segno
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.services.story_catalog import PDF_FORMATS, PdfFormat, get_pdf_format
from backend.settings import ROOT_DIR

_CHAPTER_PREFIX_RE = re.compile(r"^\s*(?:глава|часть)\s*\d+\s*[.:—–-]?\s*", re.IGNORECASE)

_FONTS_DIR = ROOT_DIR / "assets" / "fonts"
_FONT_REG = _FONTS_DIR / "NotoSans-Regular.ttf"
_FONT_BOLD = _FONTS_DIR / "NotoSans-Bold.ttf"
_FONT_DISPLAY = _FONTS_DIR / "YesevaOne-Regular.ttf"
_FONT_SERIF = _FONTS_DIR / "Lora-VariableFont_wght.ttf"
_FONT_SERIF_ITALIC = _FONTS_DIR / "Lora-Italic-VariableFont_wght.ttf"

# ~200 DPI сохраняет высокую чёткость печати дома/в типографии и компактный вес PDF для отправки в чат.
_RENDER_SCALE = 200.0 / 300.0


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _FONT_BOLD if bold else _FONT_REG
    if path.is_file():
        return ImageFont.truetype(str(path), max(10, int(size)))
    return ImageFont.load_default()


def _display_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if _FONT_DISPLAY.is_file():
        return ImageFont.truetype(str(_FONT_DISPLAY), max(12, int(size)))
    return _font(size, bold=True)


def _serif_font(
    size: int,
    *,
    bold: bool = False,
    italic: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _FONT_SERIF_ITALIC if italic and _FONT_SERIF_ITALIC.is_file() else _FONT_SERIF
    if path.is_file():
        fnt = ImageFont.truetype(str(path), max(10, int(size)))
        try:
            fnt.set_variation_by_axes([650 if bold else 470])
        except Exception:
            pass
        return fnt
    return _font(size, bold=bold)


def _wrap_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    lines: list[str] = []
    for paragraph in (text or "").splitlines():
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        cur = words[0]
        for word in words[1:]:
            candidate = f"{cur} {word}"
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if (bbox[2] - bbox[0]) <= max_width:
                cur = candidate
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


def _wrap_lines_with_dropcap(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    *,
    full_width: int,
    indented_width: int,
    indented_line_count: int,
) -> tuple[str, list[str]]:
    """Отделяет первую букву для буквицы и переносит текст с учётом обтекания первых строк."""
    clean = " ".join((text or "").split())
    if len(clean) < 2:
        return clean, []
    cap = clean[0].upper()
    rest_words = clean[1:].lstrip().split()
    if not rest_words:
        return cap, []

    lines: list[str] = []
    first_chunk_join = not clean[1:2].isspace()
    cur = rest_words[0]
    idx = 1

    # Заполняем строки рядом с буквицей и далее на всю ширину текстового поля
    while True:
        limit_w = indented_width if len(lines) < indented_line_count else full_width
        while idx < len(rest_words):
            cand = f"{cur} {rest_words[idx]}"
            bw = draw.textbbox((0, 0), cand, font=font)[2]
            if bw <= limit_w:
                cur = cand
                idx += 1
            else:
                break
        lines.append(cur)
        if idx >= len(rest_words):
            break
        cur = rest_words[idx]
        idx += 1

    # Мягкая отбивка если сразу после буквицы был пробел (например предлог «В лесу»)
    _ = first_chunk_join
    return cap, lines


def _fit_text_block(
    draw: ImageDraw.ImageDraw,
    text: str,
    box: tuple[int, int, int, int],
    *,
    max_font: int,
    min_font: int,
    font_factory=None,
    bold: bool = False,
    line_mult: float = 1.42,
    stroke_width: int = 0,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    x0, y0, x1, y1 = box
    width = max(40, x1 - x0 - stroke_width * 2)
    height = max(40, y1 - y0)
    make_font = font_factory or (lambda s: _font(s, bold=bold))
    for size in range(max_font, min_font - 1, -2):
        fnt = make_font(size)
        lines = _wrap_lines(draw, text, fnt, width)
        line_h = int(size * line_mult)
        if len(lines) * line_h <= height:
            # Страхуемся от редкого переполнения ширины из-за обводки
            widest = max((draw.textbbox((0, 0), ln, font=fnt, stroke_width=stroke_width)[2] for ln in lines), default=0)
            if widest <= (x1 - x0):
                return fnt, lines, line_h
    fnt = make_font(min_font)
    lines = _wrap_lines(draw, text, fnt, width)
    line_h = int(min_font * max(1.16, line_mult - 0.08))
    return fnt, lines, line_h


def _cover_fit(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src = img.convert("RGB")
    sw, sh = src.size
    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    nw, nh = max(1, int(round(sw * scale))), max(1, int(round(sh * scale)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS)
    left = max(0, (nw - target_w) // 2)
    top = max(0, (nh - target_h) // 2)
    return resized.crop((left, top, left + target_w, top + target_h))


def _fit_uncropped(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Масштабирует без обрезки (aspect-safe) — сохраняет 100% иллюстрации и персонажей."""
    src = img.convert("RGB")
    sw, sh = src.size
    scale = min(target_w / max(1, sw), target_h / max(1, sh))
    nw, nh = max(1, int(round(sw * scale))), max(1, int(round(sh * scale)))
    return src.resize((nw, nh), Image.Resampling.LANCZOS)


def _sample_pastel_tints(art_img: Image.Image) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Подбирает 2 светлых, чистых сказочных оттенка из иллюстрации без серости."""
    tiny = art_img.convert("RGB").resize((8, 8), Image.Resampling.BILINEAR)
    px1 = tiny.getpixel((2, 2))
    px2 = tiny.getpixel((5, 5))
    cream = (254, 249, 237)

    def _clean_pastel(rgb: tuple[int, int, int], weight: float = 0.22) -> tuple[int, int, int]:
        floor = 182
        boosted = tuple(max(floor, c) for c in rgb)
        return (
            int(cream[0] * (1 - weight) + boosted[0] * weight),
            int(cream[1] * (1 - weight) + boosted[1] * weight),
            int(cream[2] * (1 - weight) + boosted[2] * weight),
        )

    return _clean_pastel(px1, 0.34), _clean_pastel(px2, 0.26)


def _draw_sparkle(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, color: tuple[int, ...]) -> None:
    pts = [
        (cx, cy - r),
        (cx + max(2, r // 4), cy - max(2, r // 4)),
        (cx + r, cy),
        (cx + max(2, r // 4), cy + max(2, r // 4)),
        (cx, cy + r),
        (cx - max(2, r // 4), cy + max(2, r // 4)),
        (cx - r, cy),
        (cx - max(2, r // 4), cy - max(2, r // 4)),
    ]
    draw.polygon(pts, fill=color)


def _draw_corner_flourish(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    sx: int,
    sy: int,
    size: int,
    color: tuple[int, int, int, int],
) -> None:
    """Рисует аккуратный сказочный угловой орнамент со звёздочками и завитками (без грубых рамок)."""
    span = size
    # L-дуги уголка
    draw.line([(x, y), (x + sx * span, y)], fill=color, width=2)
    draw.line([(x, y), (x, y + sy * span)], fill=color, width=2)
    draw.ellipse((x + sx * span - 3, y - 3, x + sx * span + 3, y + 3), fill=color)
    draw.ellipse((x - 3, y + sy * span - 3, x + 3, y + sy * span + 3), fill=color)
    r_main = max(6, size // 6)
    _draw_sparkle(draw, x + sx * max(8, size // 4), y + sy * max(8, size // 4), r_main, color)
    _draw_sparkle(draw, x + sx * int(size * 0.56), y + sy * max(5, size // 8), max(3, r_main // 2), (color[0], color[1], color[2], int(color[3] * 0.72)))
    _draw_sparkle(draw, x + sx * max(5, size // 8), y + sy * int(size * 0.56), max(3, r_main // 2), (color[0], color[1], color[2], int(color[3] * 0.72)))


_GRAIN_CACHE: dict[tuple[int, int], Image.Image] = {}


def _paper_grain_layer(target_w: int, target_h: int, seed: int = 1) -> Image.Image:
    """Лёгкая фактура тёплой книжной бумаги (кэшируется по размеру страницы, ~0.5 мс)."""
    del seed
    key = (target_w, target_h)
    cached = _GRAIN_CACHE.get(key)
    if cached is not None:
        return cached
    tile_sz = 256
    rng = random.Random(109)
    tile = Image.new("RGBA", (tile_sz, tile_sz), (254, 249, 238, 0))
    tdraw = ImageDraw.Draw(tile)
    for _ in range(480):
        px = rng.randint(0, tile_sz - 1)
        py = rng.randint(0, tile_sz - 1)
        warm = (218, 198, 166, rng.randint(10, 22))
        tdraw.point((px, py), fill=warm)
    for _ in range(24):
        x0 = rng.randint(0, tile_sz - 1)
        y0 = rng.randint(0, tile_sz - 1)
        tdraw.line([(x0, y0), (x0 + rng.randint(-10, 10), y0 + rng.randint(-4, 4))], fill=(224, 206, 178, 16), width=1)
    layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    for yy in range(0, target_h, tile_sz):
        for xx in range(0, target_w, tile_sz):
            layer.paste(tile, (xx, yy))
    if len(_GRAIN_CACHE) > 8:
        _GRAIN_CACHE.clear()
    _GRAIN_CACHE[key] = layer
    return layer


def _create_storybook_page_canvas(
    target_w: int,
    target_h: int,
    palette_img: Image.Image,
    *,
    seed: int = 1,
) -> Image.Image:
    """Создаёт уютную акварельную страницу книги с бумажной фактурой, пыльцой и воздушными уголками."""
    tint_a, tint_b = _sample_pastel_tints(palette_img)
    base = Image.new("RGBA", (target_w, target_h), (253, 248, 238, 255))

    # Акварельные пятна рендерятся на 1/4 масштаба (в 16 раз быстрее без потери мягкости)
    sw, sh = max(64, target_w // 4), max(64, target_h // 4)
    wash_small = Image.new("RGBA", (sw, sh), (tint_b[0], tint_b[1], tint_b[2], 62))
    wdraw = ImageDraw.Draw(wash_small)
    rng = random.Random(seed + 42)
    blobs = (
        (-int(sw * 0.12), -int(sh * 0.10), int(sw * 0.72), tint_a, 185),
        (int(sw * 0.42), -int(sh * 0.12), int(sw * 0.70), tint_b, 165),
        (int(sw * 0.28), int(sh * 0.50), int(sw * 0.78), tint_a, 180),
        (-int(sw * 0.14), int(sh * 0.55), int(sw * 0.66), tint_b, 155),
    )
    for bx, by, rad, col, alpha in blobs:
        wdraw.ellipse((bx, by, bx + rad, by + rad), fill=(col[0], col[1], col[2], alpha))
    wash_small = wash_small.filter(ImageFilter.GaussianBlur(radius=max(8, int(min(sw, sh) * 0.095))))
    wash = wash_small.resize((target_w, target_h), Image.Resampling.BILINEAR)
    page = Image.alpha_composite(base, wash)
    page.alpha_composite(_paper_grain_layer(target_w, target_h, seed=seed))

    decor = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(decor)
    margin = int(min(target_w, target_h) * 0.032)

    # Воздушные звёздные искорки на полях
    for _ in range(34):
        sx = rng.randint(margin, target_w - margin)
        sy = rng.randint(margin, target_h - margin)
        near_edge = (
            sx < margin * 2.4
            or sx > target_w - margin * 2.4
            or sy < margin * 2.2
            or sy > target_h - margin * 2.2
        )
        if not near_edge:
            continue
        sr = rng.randint(max(4, target_w // 190), max(8, target_w // 100))
        _draw_sparkle(ddraw, sx, sy, sr, (214, 168, 82, rng.randint(85, 160)))

    # Открытые угловые виньетки вместо жёсткой «грамоты»
    f_len = max(44, int(min(target_w, target_h) * 0.055))
    gold = (206, 156, 68, 175)
    _draw_corner_flourish(ddraw, margin, margin, 1, 1, f_len, gold)
    _draw_corner_flourish(ddraw, target_w - margin, margin, -1, 1, f_len, gold)
    _draw_corner_flourish(ddraw, margin, target_h - margin, 1, -1, f_len, gold)
    _draw_corner_flourish(ddraw, target_w - margin, target_h - margin, -1, -1, f_len, gold)

    page.alpha_composite(decor)
    return page


def _rounded_paste(
    canvas: Image.Image,
    art: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 36,
    border_color: tuple[int, int, int] = (232, 206, 152),
    border_width: int = 4,
    with_shadow: bool = True,
    allow_crop: bool = False,
) -> tuple[int, int, int, int]:
    """Вклеивает иллюстрацию без обрезки героев (`allow_crop=False`) с мягким сказочным ореолом."""
    bx0, by0, bx1, by1 = box
    bw, bh = max(1, bx1 - bx0), max(1, by1 - by0)
    if allow_crop:
        fitted = _cover_fit(art, bw, bh)
        x0, y0 = bx0, by0
        w, h = bw, bh
    else:
        fitted = _fit_uncropped(art, bw, bh)
        w, h = fitted.size
        x0 = bx0 + (bw - w) // 2
        y0 = by0 + (bh - h) // 2
    x1, y1 = x0 + w, y0 + h

    if with_shadow and canvas.mode == "RGBA":
        pad = max(14, int(min(w, h) * 0.03))
        sw, sh_h = max(64, canvas.width // 4), max(64, canvas.height // 4)
        sh_box = Image.new("RGBA", (sw, sh_h), (253, 248, 238, 0))
        sdraw = ImageDraw.Draw(sh_box)
        off = max(5, pad // 3)
        sdraw.rounded_rectangle(
            ((x0 + off) // 4, (y0 + off) // 4, (x1 + off) // 4, (y1 + off) // 4),
            radius=max(4, radius // 4),
            fill=(52, 36, 22, 54),
        )
        sh_box = sh_box.filter(ImageFilter.GaussianBlur(radius=max(2, pad // 8)))
        canvas.alpha_composite(sh_box.resize(canvas.size, Image.Resampling.BILINEAR))

    mask = Image.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(fitted, (x0, y0), mask)
    if border_width > 0:
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle(
            (x0 - 2, y0 - 2, x1 + 2, y1 + 2),
            radius=radius + 2,
            outline=(255, 250, 240),
            width=max(4, border_width + 2),
        )
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=radius,
            outline=border_color,
            width=max(2, border_width // 2),
        )
    return (x0, y0, x1, y1)


def _make_qr_image(url: str, size_px: int) -> Image.Image:
    qr = segno.make(url, error="m")
    buf = BytesIO()
    qr.save(buf, kind="png", scale=6, border=2, dark="#1f1b24", light="#ffffff")
    buf.seek(0)
    with Image.open(buf) as im:
        return im.convert("RGB").resize((size_px, size_px), Image.Resampling.NEAREST)


def stamp_cover_title(raw_cover: bytes, title: str) -> bytes:
    """Накладывает сказочный заголовок на обложку (полностью вмещает все строки, без обрезки слов)."""
    with Image.open(BytesIO(raw_cover)) as src:
        img = src.convert("RGBA")
    w, h = img.size

    grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    fade_top = int(h * 0.65)
    span = max(1, h - fade_top)
    for y in range(fade_top, h):
        t = (y - fade_top) / span
        alpha = int(140 * (t ** 1.45))
        gdraw.line([(0, y), (w, y)], fill=(16, 10, 24, alpha))
    img = Image.alpha_composite(img, grad)

    text_clean = (title or "").strip() or "Волшебная сказка"
    pad_x = int(w * 0.06)
    box = (pad_x, int(h * 0.69), w - pad_x, h - int(h * 0.045))
    tmp_draw = ImageDraw.Draw(img)
    stroke_w = max(3, int(round(w * 0.0062)))
    fnt, lines, lh = _fit_text_block(
        tmp_draw,
        text_clean,
        box,
        max_font=int(w * 0.064),
        min_font=max(20, int(w * 0.024)),
        font_factory=_display_font,
        line_mult=1.24,
        stroke_width=stroke_w,
    )
    total_h = len(lines) * lh
    start_y = max(box[1], box[3] - total_h - max(6, int(h * 0.012)))

    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow_layer)
    cur_y = start_y
    line_positions: list[tuple[int, int, str]] = []
    for line in lines:
        bbox = tmp_draw.textbbox((0, 0), line, font=fnt, stroke_width=stroke_w)
        lw = bbox[2] - bbox[0]
        lx = box[0] + max(0, (box[2] - box[0] - lw) // 2)
        line_positions.append((lx, cur_y, line))
        sdraw.text(
            (lx, cur_y + max(2, int(h * 0.0045))),
            line,
            font=fnt,
            fill=(14, 8, 22, 205),
            stroke_width=stroke_w + 2,
            stroke_fill=(14, 8, 22, 205),
        )
        cur_y += lh
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, int(w * 0.007))))
    img = Image.alpha_composite(img, shadow_layer).convert("RGB")

    draw = ImageDraw.Draw(img)
    for lx, ly, line in line_positions:
        draw.text(
            (lx, ly),
            line,
            font=fnt,
            fill=(255, 245, 214),
            stroke_width=stroke_w,
            stroke_fill=(54, 28, 12),
        )

    out = BytesIO()
    img.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()


def _circular_vignette(art: Image.Image, diameter: int) -> Image.Image:
    sq = _cover_fit(art, diameter, diameter).convert("RGBA")
    mask = Image.new("L", (diameter, diameter), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse((2, 2, diameter - 3, diameter - 3), fill=255)
    out = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    out.paste(sq, (0, 0), mask)
    return out


def _render_cover_page(
    cover_img: Image.Image,
    target_w: int,
    target_h: int,
    *,
    fmt: PdfFormat | None = None,
    cover_clean_img: Image.Image | None = None,
    title: str = "",
    hero_name: str = "",
    moral: str = "",
) -> Image.Image:
    layout = fmt.layout if fmt else "square"
    palette_src = cover_clean_img or cover_img

    if layout == "square":
        page = _create_storybook_page_canvas(target_w, target_h, cover_img, seed=0)
        pad = max(24, int(min(target_w, target_h) * 0.028))
        _rounded_paste(
            page,
            cover_img,
            (pad, pad, target_w - pad, target_h - pad),
            radius=int(min(target_w, target_h) * 0.024),
            border_color=(214, 168, 76),
            border_width=max(5, int(min(target_w, target_h) * 0.0045)),
            allow_crop=False,
        )
        return page.convert("RGB")

    # Для альбомного и книжного A4: НИКОГДА не режем обложку!
    page = _create_storybook_page_canvas(target_w, target_h, palette_src, seed=0)

    if cover_clean_img is not None and title:
        pad = int(min(target_w, target_h) * 0.055)
        if layout == "landscape":
            side = min(target_h - 2 * pad, int(target_w * 0.56))
            art_y = (target_h - side) // 2
            art_box = _rounded_paste(
                page,
                cover_clean_img,
                (pad, art_y, pad + side, art_y + side),
                radius=int(pad * 0.36),
                border_color=(214, 168, 76),
                border_width=5,
                allow_crop=False,
            )
            tx0 = art_box[2] + int(pad * 0.75)
            tx1 = target_w - pad
            ty0 = pad + int(pad * 0.35)
            ty1 = target_h - pad - int(pad * 0.35)
        else:
            side = min(target_w - 2 * pad, int(target_h * 0.58))
            art_x = (target_w - side) // 2
            art_box = _rounded_paste(
                page,
                cover_clean_img,
                (art_x, pad, art_x + side, pad + side),
                radius=int(pad * 0.38),
                border_color=(214, 168, 76),
                border_width=5,
                allow_crop=False,
            )
            tx0 = pad + int(target_w * 0.03)
            tx1 = target_w - pad - int(target_w * 0.03)
            ty0 = art_box[3] + int(pad * 0.45)
            ty1 = target_h - pad

        draw = ImageDraw.Draw(page)
        cw = max(120, tx1 - tx0)
        ch = max(120, ty1 - ty0)
        cx_mid = (tx0 + tx1) // 2

        kicker_fnt = _serif_font(max(16, int(min(cw, ch) * 0.032)), bold=True)
        kicker = "ПЕРСОНАЛЬНАЯ КНИГА-СКАЗКА"
        kb = draw.textbbox((0, 0), kicker, font=kicker_fnt)
        kw = kb[2] - kb[0]
        ky = ty0 + int(ch * 0.05)
        draw.text((cx_mid - kw // 2, ky), kicker, font=kicker_fnt, fill=(172, 118, 30))
        ksr = max(5, int(min(cw, ch) * 0.012))
        kcy = ky + (kb[3] - kb[1]) // 2 + 2
        _draw_sparkle(draw, cx_mid - kw // 2 - ksr * 3, kcy, ksr, (206, 152, 54, 225))
        _draw_sparkle(draw, cx_mid + kw // 2 + ksr * 3, kcy, ksr, (206, 152, 54, 225))

        tbox = (tx0, ky + int(ch * 0.09), tx1, ty0 + int(ch * 0.58))
        tf, tlines, tlh = _fit_text_block(
            draw,
            title,
            tbox,
            max_font=max(38, int(min(target_w, target_h) * 0.060)),
            min_font=24,
            font_factory=_display_font,
            line_mult=1.22,
        )
        cy = tbox[1] + max(0, (tbox[3] - tbox[1] - len(tlines) * tlh) // 2)
        for line in tlines:
            lb = draw.textbbox((0, 0), line, font=tf)
            draw.text((cx_mid - (lb[2] - lb[0]) // 2, cy), line, font=tf, fill=(64, 38, 22))
            cy += tlh

        div_y = tbox[3] + int(ch * 0.04)
        div_half = int(cw * 0.28)
        draw.line([(cx_mid - div_half, div_y), (cx_mid - 16, div_y)], fill=(214, 170, 92, 200), width=2)
        draw.line([(cx_mid + 16, div_y), (cx_mid + div_half, div_y)], fill=(214, 170, 92, 200), width=2)
        _draw_sparkle(draw, cx_mid, div_y, max(6, int(min(cw, ch) * 0.015)), (204, 148, 52, 230))

        if hero_name:
            hf = _serif_font(max(20, int(min(target_w, target_h) * 0.025)), italic=True)
            htxt = f"Волшебное приключение · {hero_name}"
            hb = draw.textbbox((0, 0), htxt, font=hf)
            draw.text((cx_mid - (hb[2] - hb[0]) // 2, div_y + int(ch * 0.06)), htxt, font=hf, fill=(102, 74, 52))

        if moral:
            mbox = (tx0 + int(cw * 0.04), div_y + int(ch * 0.16), tx1 - int(cw * 0.04), ty1 - int(ch * 0.04))
            mf, mlines, mlh = _fit_text_block(
                draw,
                f"«{moral}»",
                mbox,
                max_font=max(18, int(min(target_w, target_h) * 0.022)),
                min_font=15,
                font_factory=lambda s: _serif_font(s, italic=True),
            )
            my = mbox[1]
            for line in mlines[:3]:
                lb = draw.textbbox((0, 0), line, font=mf)
                draw.text((cx_mid - (lb[2] - lb[0]) // 2, my), line, font=mf, fill=(142, 92, 28))
                my += mlh
        return page.convert("RGB")

    # Старые книги без cover_clean: показываем целиком 1:1 без срезки краёв и заголовка
    pad = int(min(target_w, target_h) * 0.048)
    _rounded_paste(
        page,
        cover_img,
        (pad, pad, target_w - pad, target_h - pad),
        radius=int(min(target_w, target_h) * 0.028),
        border_color=(212, 164, 72),
        border_width=5,
        allow_crop=False,
    )
    return page.convert("RGB")


def _render_dedication_page(
    *,
    title: str,
    hero_name: str,
    moral: str,
    cover_img: Image.Image,
    target_w: int,
    target_h: int,
    cover_clean_img: Image.Image | None = None,
) -> Image.Image:
    """Настоящий сказочный титул-форзац без офисных прямоугольных рамок: виньетка, ленты, эпиграф."""
    art_src = cover_clean_img or cover_img
    page = _create_storybook_page_canvas(target_w, target_h, art_src, seed=7)
    draw = ImageDraw.Draw(page)
    cx = target_w // 2
    min_dim = min(target_w, target_h)

    # 1. Круглый иллюстрированный медальон с двойной золотой оправой и звёздочками
    med_d = int(min_dim * 0.25)
    med_top = int(target_h * 0.09)
    med_x = cx - med_d // 2
    vign = _circular_vignette(art_src, med_d)
    # Мягкая тень под медальоном
    sh = Image.new("RGBA", page.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse(
        (med_x + 4, med_top + 6, med_x + med_d + 4, med_top + med_d + 6),
        fill=(62, 42, 24, 48),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=10))
    page = Image.alpha_composite(page, sh)
    page.paste(vign, (med_x, med_top), vign)

    draw = ImageDraw.Draw(page)
    ring_pad = max(8, med_d // 26)
    draw.ellipse((med_x - 2, med_top - 2, med_x + med_d + 2, med_top + med_d + 2), outline=(255, 250, 240), width=4)
    draw.ellipse((med_x - ring_pad, med_top - ring_pad, med_x + med_d + ring_pad, med_top + med_d + ring_pad), outline=(212, 164, 72, 220), width=2)
    med_cy = med_top + med_d // 2
    sr = max(7, min_dim // 125)
    for sx, sy in (
        (med_x - ring_pad - sr * 2, med_cy),
        (med_x + med_d + ring_pad + sr * 2, med_cy),
        (cx, med_top - ring_pad - sr - 4),
    ):
        _draw_sparkle(draw, sx, sy, sr, (206, 154, 58, 225))

    pad_x = int(target_w * 0.10)
    center_w = target_w - 2 * pad_x

    # 2. Тёплая воздушная шапка-посвящение без ошибок склонения имён
    kicker_y = med_top + med_d + int(target_h * 0.04)
    kicker_fnt = _serif_font(max(17, int(min_dim * 0.023)), italic=True)
    kicker = f"Эта сказка — о тебе, {hero_name}!"
    kb = draw.textbbox((0, 0), kicker, font=kicker_fnt)
    draw.text((cx - (kb[2] - kb[0]) // 2, kicker_y), kicker, font=kicker_fnt, fill=(166, 112, 30))

    # 3. Выразительный книжный заголовок
    title_top = kicker_y + int(target_h * 0.045)
    title_bot = int(target_h * 0.67)
    title_box = (pad_x, title_top, pad_x + center_w, title_bot)
    t_fnt, t_lines, t_lh = _fit_text_block(
        draw,
        title,
        title_box,
        max_font=int(min_dim * 0.058),
        min_font=26,
        font_factory=_display_font,
        line_mult=1.22,
    )
    cy = title_box[1] + max(0, (title_box[3] - title_box[1] - len(t_lines) * t_lh) // 2)
    for line in t_lines:
        lb = draw.textbbox((0, 0), line, font=t_fnt)
        draw.text((cx - (lb[2] - lb[0]) // 2, cy), line, font=t_fnt, fill=(64, 38, 22))
        cy += t_lh

    # 4. Воздушный орнамент-разделитель с двумя звёздными веточками
    div_y = int(target_h * 0.70)
    div_w = int(center_w * 0.24)
    draw.line([(cx - div_w, div_y), (cx - 24, div_y)], fill=(216, 176, 102, 200), width=2)
    draw.line([(cx + 24, div_y), (cx + div_w, div_y)], fill=(216, 176, 102, 200), width=2)
    _draw_sparkle(draw, cx, div_y, max(8, sr), (206, 152, 54, 235))
    _draw_sparkle(draw, cx - 16, div_y, max(4, sr // 2), (206, 152, 54, 175))
    _draw_sparkle(draw, cx + 16, div_y, max(4, sr // 2), (206, 152, 54, 175))

    # 5. Открытый эпиграф-мораль без прямоугольной рамки
    moral_box = (pad_x + int(center_w * 0.08), int(target_h * 0.735), pad_x + int(center_w * 0.92), int(target_h * 0.875))
    m_fnt, m_lines, m_lh = _fit_text_block(
        draw,
        f"«{moral}»",
        moral_box,
        max_font=int(min_dim * 0.027),
        min_font=16,
        font_factory=lambda s: _serif_font(s, italic=True),
        line_mult=1.36,
    )
    cy = moral_box[1] + max(0, (moral_box[3] - moral_box[1] - len(m_lines) * m_lh) // 2)
    for line in m_lines:
        lb = draw.textbbox((0, 0), line, font=m_fnt)
        draw.text((cx - (lb[2] - lb[0]) // 2, cy), line, font=m_fnt, fill=(138, 88, 24))
        cy += m_lh

    # 6. Тёплая издательская строка внизу
    foot_fnt = _serif_font(max(13, int(min_dim * 0.016)))
    foot = f"Подарочное семейное издание  ·  {datetime.now().year}"
    fb = draw.textbbox((0, 0), foot, font=foot_fnt)
    draw.text((cx - (fb[2] - fb[0]) // 2, target_h - int(target_h * 0.065)), foot, font=foot_fnt, fill=(168, 134, 86))
    return page.convert("RGB")


def _draw_page_medallion(draw: ImageDraw.ImageDraw, target_w: int, target_h: int, page_num: int) -> None:
    """Классический книжный фолиант-номер по центру нижнего поля."""
    bottom_y = target_h - int(min(target_w, target_h) * 0.028)
    cx = target_w // 2
    nf = _serif_font(max(15, int(min(target_w, target_h) * 0.018)), italic=True)
    num_s = f"—  {page_num}  —"
    nb = draw.textbbox((0, 0), num_s, font=nf)
    draw.text(
        (cx - (nb[2] - nb[0]) // 2, bottom_y - (nb[3] - nb[1]) // 2),
        num_s,
        font=nf,
        fill=(152, 108, 42),
    )


def _render_story_page(
    *,
    fmt: PdfFormat,
    page_num: int,
    scene_title: str,
    text: str,
    art_img: Image.Image,
    target_w: int,
    target_h: int,
    qr_url: str = "",
) -> Image.Image:
    page = _create_storybook_page_canvas(target_w, target_h, art_img, seed=page_num * 13)
    pad = int(min(target_w, target_h) * 0.056)
    min_dim = min(target_w, target_h)
    qr_reserved = int(target_h * 0.135) if qr_url else 0

    if fmt.layout == "landscape":
        # Квадратный макет иллюстрации во всю высоту (0% обрезки питомцев/героев!) + удобная книжная колонка справа
        art_side = min(target_h - 2 * pad, int((target_w - 3 * pad) * 0.61))
        art_y = (target_h - art_side) // 2
        art_box = _rounded_paste(
            page,
            art_img,
            (pad, art_y, pad + art_side, art_y + art_side),
            radius=int(pad * 0.42),
            allow_crop=False,
        )
        panel_box = (
            art_box[2] + int(pad * 0.65),
            art_y + max(0, int(pad * 0.15)),
            target_w - pad,
            target_h - pad - (qr_reserved + int(pad * 0.25) if qr_url else int(pad * 0.15)),
        )
    elif fmt.layout == "square":
        art_side = min(target_w - 2 * pad, int(target_h * 0.50))
        art_x = (target_w - art_side) // 2
        art_box = _rounded_paste(
            page,
            art_img,
            (art_x, pad, art_x + art_side, pad + art_side),
            radius=int(pad * 0.40),
            allow_crop=False,
        )
        panel_box = (
            pad + int(target_w * 0.02),
            art_box[3] + int(pad * 0.32),
            target_w - pad - int(target_w * 0.02),
            target_h - pad - (qr_reserved + int(pad * 0.20) if qr_url else int(pad * 0.15)),
        )
    else:
        # Книга A4: 1:1 квадрат вверху по центру (0% обрезки!), внизу широкая текстовая полоса
        art_side = min(target_w - 2 * pad, int(target_h * 0.47))
        art_x = (target_w - art_side) // 2
        art_box = _rounded_paste(
            page,
            art_img,
            (art_x, pad, art_x + art_side, pad + art_side),
            radius=int(pad * 0.40),
            allow_crop=False,
        )
        panel_box = (
            pad + int(target_w * 0.02),
            art_box[3] + int(pad * 0.34),
            target_w - pad - int(target_w * 0.02),
            target_h - pad - (qr_reserved + int(pad * 0.20) if qr_url else int(pad * 0.15)),
        )

    # Мягкое рассеянное бумажное сияние (1/4 масштаб -> мгновенно и без чёрного ореола)
    px0, py0, px1, py1 = panel_box
    sw, sh_h = max(64, page.width // 4), max(64, page.height // 4)
    glow_small = Image.new("RGBA", (sw, sh_h), (255, 253, 248, 0))
    ImageDraw.Draw(glow_small).rounded_rectangle(
        (px0 // 4, py0 // 4, px1 // 4, py1 // 4),
        radius=max(6, int(pad * 0.125)),
        fill=(255, 253, 248, 175),
    )
    glow_small = glow_small.filter(ImageFilter.GaussianBlur(radius=max(3, int(pad * 0.07))))
    page.alpha_composite(glow_small.resize(page.size, Image.Resampling.BILINEAR))
    draw = ImageDraw.Draw(page)

    inner_pad = int(min_dim * 0.020)
    tx0 = px0 + inner_pad
    tx1 = px1 - inner_pad
    ty0 = py0 + inner_pad
    ty1 = py1 - inner_pad
    full_w = max(80, tx1 - tx0)

    clean_scene_title = _CHAPTER_PREFIX_RE.sub("", (scene_title or "").strip()).strip() or f"Глава {page_num}"
    eyebrow_fnt = _serif_font(max(13, int(min_dim * 0.0155)), bold=True)
    eyebrow = f"ГЛАВА {page_num}"
    esr = max(5, int(min_dim * 0.0055))
    eb_x = tx0 + esr * 2 + 6
    draw.text((eb_x, ty0), eyebrow, font=eyebrow_fnt, fill=(182, 128, 38))
    eb = draw.textbbox((eb_x, ty0), eyebrow, font=eyebrow_fnt)
    _draw_sparkle(draw, tx0 + esr, (eb[1] + eb[3]) // 2 + 1, esr, (206, 152, 54, 225))

    head_top = eb[3] + max(4, int(min_dim * 0.006))
    head_fnt = _display_font(max(20, int(min_dim * 0.028)))
    head_lines = _wrap_lines(draw, clean_scene_title, head_fnt, full_w)[:2]
    hlh = int(max(20, int(min_dim * 0.028)) * 1.24)
    hy = head_top
    for hline in head_lines:
        draw.text((tx0, hy), hline, font=head_fnt, fill=(116, 68, 20))
        hy += hlh

    div_y = hy + max(6, int(min_dim * 0.008))
    draw.line([(tx0, div_y), (tx1, div_y)], fill=(224, 190, 126, 175), width=2)
    _draw_sparkle(draw, tx0 + max(8, inner_pad // 2), div_y, max(5, int(min_dim * 0.005)), (204, 150, 54, 220))

    body_top = div_y + max(12, int(min_dim * 0.016))
    avail_h = max(80, ty1 - body_top)

    cap_char = ""
    chosen_fnt = None
    chosen_lines: list[str] = []
    chosen_lh = 24
    cap_box_sz = 48
    cap_gap = max(10, int(min_dim * 0.010))

    max_fs = int(min_dim * 0.030)
    min_fs = int(min_dim * 0.0155)
    for size in range(max_fs, min_fs - 1, -2):
        fnt = _serif_font(size)
        lh = int(size * 1.48)
        c_sz = max(40, int(lh * 2.02))
        cap_c, lines = _wrap_lines_with_dropcap(
            draw,
            text,
            fnt,
            full_width=full_w,
            indented_width=max(60, full_w - c_sz - cap_gap),
            indented_line_count=2,
        )
        if len(lines) * lh <= avail_h:
            cap_char, chosen_fnt, chosen_lines, chosen_lh, cap_box_sz = cap_c, fnt, lines, lh, c_sz
            break
    if chosen_fnt is None:
        fnt = _serif_font(min_fs)
        chosen_lh = int(min_fs * 1.40)
        cap_box_sz = max(36, int(chosen_lh * 1.95))
        cap_char, chosen_lines = _wrap_lines_with_dropcap(
            draw,
            text,
            fnt,
            full_width=full_w,
            indented_width=max(60, full_w - cap_box_sz - cap_gap),
            indented_line_count=2,
        )
        chosen_fnt = fnt
        max_lines = max(1, avail_h // chosen_lh)
        chosen_lines = chosen_lines[:max_lines]

    # Иллюминированная золотая буквица с двойным орнаментальным контуром
    if cap_char:
        cap_r = max(10, int(cap_box_sz * 0.24))
        draw.rounded_rectangle(
            (tx0, body_top, tx0 + cap_box_sz, body_top + cap_box_sz),
            radius=cap_r,
            fill=(252, 240, 206, 240),
            outline=(202, 150, 58, 230),
            width=2,
        )
        draw.rounded_rectangle(
            (tx0 + 4, body_top + 4, tx0 + cap_box_sz - 4, body_top + cap_box_sz - 4),
            radius=max(6, cap_r - 4),
            outline=(226, 192, 124, 170),
            width=1,
        )
        cap_fnt = _display_font(int(cap_box_sz * 0.70))
        cb = draw.textbbox((0, 0), cap_char, font=cap_fnt)
        cw, ch = cb[2] - cb[0], cb[3] - cb[1]
        draw.text(
            (tx0 + (cap_box_sz - cw) // 2 - cb[0], body_top + (cap_box_sz - ch) // 2 - cb[1]),
            cap_char,
            font=cap_fnt,
            fill=(128, 72, 18),
        )
        cy = body_top
        for idx, line in enumerate(chosen_lines):
            lx = tx0 + cap_box_sz + cap_gap if idx < 2 else tx0
            if line:
                draw.text((lx, cy), line, font=chosen_fnt, fill=(46, 34, 28))
            cy += chosen_lh
        if py1 - cy > int(min_dim * 0.055):
            orn_y = cy + int((py1 - cy) * 0.42)
            mid_x = (tx0 + tx1) // 2
            line_half = int(full_w * 0.16)
            draw.line([(mid_x - line_half, orn_y), (mid_x - 22, orn_y)], fill=(224, 190, 124, 175), width=2)
            draw.line([(mid_x + 22, orn_y), (mid_x + line_half, orn_y)], fill=(224, 190, 124, 175), width=2)
            sr = max(7, int(min_dim * 0.008))
            _draw_sparkle(draw, mid_x, orn_y, sr + 3, (206, 154, 58, 215))
            _draw_sparkle(draw, mid_x - 16, orn_y, sr - 1, (206, 154, 58, 165))
            _draw_sparkle(draw, mid_x + 16, orn_y, sr - 1, (206, 154, 58, 165))

    _draw_page_medallion(draw, target_w, target_h, page_num + 2)

    if qr_url:
        qpad = int(min_dim * 0.016)
        qy0 = target_h - pad - qr_reserved + int(pad * 0.12)
        qy1 = target_h - pad
        qx0 = px0
        qx1 = target_w - pad
        draw.rounded_rectangle(
            (qx0, qy0, qx1, qy1),
            radius=int(min_dim * 0.022),
            fill=(252, 244, 226, 240),
            outline=(214, 168, 82, 185),
            width=2,
        )
        qr_sz = max(72, (qy1 - qy0) - 2 * qpad)
        qr_img = _make_qr_image(qr_url, qr_sz)
        page.paste(qr_img, (qx0 + qpad, qy0 + (qy1 - qy0 - qr_sz) // 2))
        qtx0 = qx0 + qpad * 2 + qr_sz
        qbox = (qtx0, qy0 + qpad, qx1 - qpad, qy1 - qpad)
        qf, qlines, qlh = _fit_text_block(
            draw,
            "Песня по мотивам этой сказки! Наведите камеру: sozdaipesnu.ru",
            qbox,
            max_font=int(min_dim * 0.020),
            min_font=13,
            bold=True,
        )
        qcy = qbox[1] + max(0, (qbox[3] - qbox[1] - len(qlines) * qlh) // 2)
        for line in qlines:
            draw.text((qtx0, qcy), line, font=qf, fill=(64, 42, 24))
            qcy += qlh

    return page.convert("RGB")


def build_book_pdf(
    *,
    output_path: Path,
    format_id: str,
    title: str,
    hero_name: str,
    moral: str,
    cover_path: Path,
    pages: Iterable[dict],
    qr_url: str,
    cover_clean_path: Path | None = None,
    gender: str = "",
) -> Path:
    """Собирает 12-страничный PDF в выбранном формате и сохраняет на диск."""
    del gender
    fmt = get_pdf_format(format_id)
    target_w = max(800, int(round(fmt.size_px[0] * _RENDER_SCALE)))
    target_h = max(800, int(round(fmt.size_px[1] * _RENDER_SCALE)))

    clean_rgb: Image.Image | None = None
    if cover_clean_path and Path(cover_clean_path).is_file():
        with Image.open(cover_clean_path) as cim:
            clean_rgb = cim.convert("RGB")

    with Image.open(cover_path) as cov:
        cover_rgb = cov.convert("RGB")
        pdf_pages: list[Image.Image] = [
            _render_cover_page(
                cover_rgb,
                target_w,
                target_h,
                fmt=fmt,
                cover_clean_img=clean_rgb,
                title=title,
                hero_name=hero_name,
                moral=moral,
            ),
            _render_dedication_page(
                title=title,
                hero_name=hero_name,
                moral=moral,
                cover_img=cover_rgb,
                target_w=target_w,
                target_h=target_h,
                cover_clean_img=clean_rgb,
            ),
        ]

    page_list = list(pages)
    total_scenes = len(page_list)
    for idx, item in enumerate(page_list, start=1):
        img_path = Path(str(item.get("image_path") or ""))
        with Image.open(img_path) as scene_im:
            scene_rgb = scene_im.convert("RGB")
            pdf_pages.append(
                _render_story_page(
                    fmt=fmt,
                    page_num=idx,
                    scene_title=str(item.get("scene_title") or f"Глава {idx}"),
                    text=str(item.get("text") or ""),
                    art_img=scene_rgb,
                    target_w=target_w,
                    target_h=target_h,
                    qr_url=qr_url if idx == total_scenes else "",
                )
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_pages[0].save(
        output_path,
        format="PDF",
        save_all=True,
        append_images=pdf_pages[1:],
        resolution=200.0,
    )
    return output_path


def render_format_guide_image() -> bytes:
    """Создаёт наглядную картинку-схему 3 форматов PDF с размерами для пользователя."""
    w, h = 1280, 620
    canvas = Image.new("RGB", (w, h), (18, 16, 26))
    draw = ImageDraw.Draw(canvas)

    header_f = _font(30, bold=True)
    sub_f = _font(18)
    head = "Выберите удобный формат PDF (можно скачать любой)"
    hb = draw.textbbox((0, 0), head, font=header_f)
    draw.text(((w - (hb[2] - hb[0])) // 2, 34), head, font=header_f, fill=(250, 204, 21))
    sub = "12 страниц высокого качества для печати дома или в типографии"
    sb = draw.textbbox((0, 0), sub, font=sub_f)
    draw.text(((w - (sb[2] - sb[0])) // 2, 78), sub, font=sub_f, fill=(180, 178, 194))

    col_w = 344
    gap = 24
    start_x = (w - (col_w * 3 + gap * 2)) // 2

    title_f = _font(22, bold=True)
    dim_f = _font(20, bold=True)
    hint_f = _font(16)

    for idx, fmt in enumerate(PDF_FORMATS):
        cx = start_x + idx * (col_w + gap)
        cy0, cy1 = 132, 575
        draw.rounded_rectangle(
            (cx, cy0, cx + col_w, cy1),
            radius=24,
            fill=(30, 27, 42),
            outline=(75, 68, 98),
            width=2,
        )

        max_box_w, max_box_h = 200, 185
        pw, ph = fmt.size_px
        scale = min(max_box_w / pw, max_box_h / ph)
        rw, rh = int(pw * scale), int(ph * scale)
        rx0 = cx + (col_w - rw) // 2
        ry0 = cy0 + 28 + (max_box_h - rh) // 2
        draw.rounded_rectangle(
            (rx0, ry0, rx0 + rw, ry0 + rh),
            radius=12,
            fill=(252, 246, 234),
            outline=(234, 179, 8),
            width=3,
        )
        if fmt.layout == "landscape":
            draw.rounded_rectangle((rx0 + 12, ry0 + 12, rx0 + rw // 2 - 4, ry0 + rh - 12), radius=6, fill=(217, 169, 78))
            for row in range(4):
                yy = ry0 + 22 + row * 18
                draw.rectangle((rx0 + rw // 2 + 8, yy, rx0 + rw - 14, yy + 6), fill=(160, 148, 134))
        else:
            art_bottom = ry0 + int(rh * 0.54)
            draw.rounded_rectangle((rx0 + 12, ry0 + 12, rx0 + rw - 12, art_bottom), radius=6, fill=(217, 169, 78))
            for row in range(3):
                yy = art_bottom + 14 + row * 16
                if yy + 6 < ry0 + rh - 10:
                    draw.rectangle((rx0 + 14, yy, rx0 + rw - 14, yy + 6), fill=(160, 148, 134))

        tb = draw.textbbox((0, 0), fmt.label, font=title_f)
        draw.text((cx + (col_w - (tb[2] - tb[0])) // 2, cy0 + 245), fmt.label, font=title_f, fill=(255, 255, 255))

        db = draw.textbbox((0, 0), fmt.dimensions_label, font=dim_f)
        draw.text((cx + (col_w - (db[2] - db[0])) // 2, cy0 + 282), fmt.dimensions_label, font=dim_f, fill=(250, 204, 21))

        hbox = (cx + 24, cy0 + 325, cx + col_w - 24, cy1 - 20)
        hf, hlines, hlh = _fit_text_block(draw, fmt.hint, hbox, max_font=17, min_font=14)
        hy = hbox[1]
        for line in hlines:
            lb = draw.textbbox((0, 0), line, font=hf)
            draw.text((cx + (col_w - (lb[2] - lb[0])) // 2, hy), line, font=hf, fill=(195, 193, 208))
            hy += hlh

    out = BytesIO()
    canvas.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()
