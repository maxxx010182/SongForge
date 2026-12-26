"""Вёрстка 12-страничного PDF для печати (А4 книга, А4 альбом, квадрат) + QR-код + схема форматов."""

from __future__ import annotations

import math
import random
from io import BytesIO
from pathlib import Path
from typing import Iterable

import segno
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.services.story_catalog import PDF_FORMATS, PdfFormat, get_pdf_format
from backend.settings import ROOT_DIR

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
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    x0, y0, x1, y1 = box
    width = max(40, x1 - x0)
    height = max(40, y1 - y0)
    make_font = font_factory or (lambda s: _font(s, bold=bold))
    for size in range(max_font, min_font - 1, -2):
        fnt = make_font(size)
        lines = _wrap_lines(draw, text, fnt, width)
        line_h = int(size * 1.42)
        if len(lines) * line_h <= height:
            return fnt, lines, line_h
    fnt = make_font(min_font)
    lines = _wrap_lines(draw, text, fnt, width)
    line_h = int(min_font * 1.35)
    max_lines = max(1, height // line_h)
    return fnt, lines[:max_lines], line_h


def _cover_fit(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src = img.convert("RGB")
    sw, sh = src.size
    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    nw, nh = max(1, int(round(sw * scale))), max(1, int(round(sh * scale)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS)
    left = max(0, (nw - target_w) // 2)
    top = max(0, (nh - target_h) // 2)
    return resized.crop((left, top, left + target_w, top + target_h))


def _sample_pastel_tints(art_img: Image.Image) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Подбирает 2 светлых, чистых сказочных оттенка из иллюстрации без серости."""
    tiny = art_img.convert("RGB").resize((8, 8), Image.Resampling.BILINEAR)
    px1 = tiny.getpixel((2, 2))
    px2 = tiny.getpixel((5, 5))
    cream = (254, 249, 237)

    def _clean_pastel(rgb: tuple[int, int, int], weight: float = 0.22) -> tuple[int, int, int]:
        # Подтягиваем яркость, чтобы тёмный ночной фон картинки не давал грязно-серых полей
        floor = 175
        boosted = tuple(max(floor, c) for c in rgb)
        return (
            int(cream[0] * (1 - weight) + boosted[0] * weight),
            int(cream[1] * (1 - weight) + boosted[1] * weight),
            int(cream[2] * (1 - weight) + boosted[2] * weight),
        )

    return _clean_pastel(px1, 0.34), _clean_pastel(px2, 0.28)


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


def _create_storybook_page_canvas(
    target_w: int,
    target_h: int,
    palette_img: Image.Image,
    *,
    seed: int = 1,
) -> Image.Image:
    """Создаёт уютный сказочный фон с акварельными переливами, блёстками и книжной рамкой."""
    tint_a, tint_b = _sample_pastel_tints(palette_img)
    base = Image.new("RGBA", (target_w, target_h), (253, 248, 236, 255))

    # Мягкие светлые акварельные пятна внутри тёплого фона (на базе кремового, без тёмных ореолов по краям)
    wash = Image.new("RGBA", (target_w, target_h), (tint_b[0], tint_b[1], tint_b[2], 70))
    wdraw = ImageDraw.Draw(wash)
    rng = random.Random(seed + 42)
    blobs = (
        (-int(target_w * 0.10), -int(target_h * 0.08), int(target_w * 0.72), tint_a, 175),
        (int(target_w * 0.40), -int(target_h * 0.10), int(target_w * 0.72), tint_b, 155),
        (int(target_w * 0.30), int(target_h * 0.52), int(target_w * 0.78), tint_a, 175),
        (-int(target_w * 0.15), int(target_h * 0.58), int(target_w * 0.65), tint_b, 150),
    )
    for bx, by, rad, col, alpha in blobs:
        wdraw.ellipse((bx, by, bx + rad, by + rad), fill=(col[0], col[1], col[2], alpha))
    wash = wash.filter(ImageFilter.GaussianBlur(radius=max(28, int(min(target_w, target_h) * 0.09))))
    page = Image.alpha_composite(base, wash)

    # Лёгкие звёздочки и сказочная пыльца вдоль полей (не мешают чтению)
    decor = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(decor)
    margin = int(min(target_w, target_h) * 0.028)
    for _ in range(28):
        sx = rng.randint(margin, target_w - margin)
        sy = rng.randint(margin, target_h - margin)
        near_edge = (
            sx < margin * 2.2
            or sx > target_w - margin * 2.2
            or sy < margin * 2.0
            or sy > target_h - margin * 2.2
        )
        if not near_edge:
            continue
        sr = rng.randint(max(4, target_w // 180), max(8, target_w // 95))
        _draw_sparkle(ddraw, sx, sy, sr, (218, 174, 86, rng.randint(95, 165)))

    # Двойная деликатная книжная рамка и угловые орнаменты
    outer_m = int(min(target_w, target_h) * 0.024)
    inner_m = outer_m + max(6, int(min(target_w, target_h) * 0.008))
    rad = int(min(target_w, target_h) * 0.024)
    ddraw.rounded_rectangle(
        (outer_m, outer_m, target_w - outer_m, target_h - outer_m),
        radius=rad,
        outline=(212, 168, 86, 155),
        width=max(2, int(min(target_w, target_h) * 0.0022)),
    )
    ddraw.rounded_rectangle(
        (inner_m, inner_m, target_w - inner_m, target_h - inner_m),
        radius=max(6, rad - 6),
        outline=(226, 194, 130, 120),
        width=1,
    )
    star_r = max(8, int(min(target_w, target_h) * 0.011))
    for cx, cy in (
        (inner_m + star_r, inner_m + star_r),
        (target_w - inner_m - star_r, inner_m + star_r),
        (inner_m + star_r, target_h - inner_m - star_r),
        (target_w - inner_m - star_r, target_h - inner_m - star_r),
    ):
        _draw_sparkle(ddraw, cx, cy, star_r, (206, 154, 58, 195))

    return Image.alpha_composite(page, decor)


def _rounded_paste(
    canvas: Image.Image,
    art: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 36,
    border_color: tuple[int, int, int] = (232, 206, 152),
    border_width: int = 6,
    with_shadow: bool = True,
) -> None:
    x0, y0, x1, y1 = box
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    if with_shadow and canvas.mode == "RGBA":
        pad = max(12, int(min(w, h) * 0.028))
        sh_box = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(sh_box)
        off = max(4, pad // 3)
        sdraw.rounded_rectangle((x0 + off, y0 + off, x1 + off, y1 + off), radius=radius, fill=(44, 32, 20, 62))
        sh_box = sh_box.filter(ImageFilter.GaussianBlur(radius=max(6, pad // 2)))
        canvas.alpha_composite(sh_box)

    fitted = _cover_fit(art, w, h)
    mask = Image.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(fitted, (x0, y0), mask)
    if border_width > 0:
        draw = ImageDraw.Draw(canvas)
        # Внешнее кремовое паспарту + золотая каёмка
        draw.rounded_rectangle(
            (x0 - 2, y0 - 2, x1 + 2, y1 + 2),
            radius=radius + 2,
            outline=(255, 250, 239),
            width=max(4, border_width + 3),
        )
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=radius,
            outline=border_color,
            width=max(2, border_width // 2),
        )


def _make_qr_image(url: str, size_px: int) -> Image.Image:
    qr = segno.make(url, error="m")
    buf = BytesIO()
    qr.save(buf, kind="png", scale=6, border=2, dark="#1f1b24", light="#ffffff")
    buf.seek(0)
    with Image.open(buf) as im:
        return im.convert("RGB").resize((size_px, size_px), Image.Resampling.NEAREST)


def stamp_cover_title(raw_cover: bytes, title: str) -> bytes:
    """Накладывает сказочный заголовок на обложку (мягкое затемнение + книжная обводка без плашки)."""
    with Image.open(BytesIO(raw_cover)) as src:
        img = src.convert("RGBA")
    w, h = img.size

    grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    fade_top = int(h * 0.69)
    span = max(1, h - fade_top)
    for y in range(fade_top, h):
        t = (y - fade_top) / span
        alpha = int(124 * (t ** 1.6))
        gdraw.line([(0, y), (w, y)], fill=(14, 10, 24, alpha))
    img = Image.alpha_composite(img, grad)

    text_clean = (title or "").strip() or "Волшебная сказка"
    pad_x = int(w * 0.065)
    box = (pad_x, int(h * 0.755), w - pad_x, h - int(h * 0.032))
    tmp_draw = ImageDraw.Draw(img)
    fnt, lines, lh = _fit_text_block(
        tmp_draw,
        text_clean,
        box,
        max_font=int(w * 0.068),
        min_font=int(w * 0.034),
        font_factory=_display_font,
    )
    stroke_w = max(3, int(round(w * 0.0068)))
    lh = int(lh * 1.04)
    total_h = len(lines) * lh
    start_y = box[1] + max(0, (box[3] - box[1] - total_h) // 2)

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
            fill=(16, 10, 24, 195),
            stroke_width=stroke_w + 2,
            stroke_fill=(16, 10, 24, 195),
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
            fill=(255, 244, 212),
            stroke_width=stroke_w,
            stroke_fill=(58, 30, 14),
        )

    out = BytesIO()
    img.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()


def _render_cover_page(cover_img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    page = _create_storybook_page_canvas(target_w, target_h, cover_img, seed=0)
    pad = int(min(target_w, target_h) * 0.055)
    _rounded_paste(
        page,
        cover_img,
        (pad, pad, target_w - pad, target_h - pad),
        radius=int(min(target_w, target_h) * 0.028),
        border_color=(212, 164, 72),
        border_width=max(5, int(min(target_w, target_h) * 0.0045)),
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
) -> Image.Image:
    page = _create_storybook_page_canvas(target_w, target_h, cover_img, seed=7)
    card_m = int(min(target_w, target_h) * 0.085)
    panel = Image.new("RGBA", page.size, (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(panel)
    pdraw.rounded_rectangle(
        (card_m, card_m, target_w - card_m, target_h - card_m),
        radius=int(min(target_w, target_h) * 0.032),
        fill=(255, 252, 245, 232),
        outline=(217, 174, 92, 200),
        width=max(3, int(min(target_w, target_h) * 0.0028)),
    )
    page = Image.alpha_composite(page, panel)
    draw = ImageDraw.Draw(page)

    pad_x = card_m + int(target_w * 0.065)
    center_w = target_w - 2 * pad_x

    # Верхний знак книги со звёздочками
    crest_y = card_m + int((target_h - 2 * card_m) * 0.10)
    crest_r = max(10, int(min(target_w, target_h) * 0.015))
    _draw_sparkle(draw, target_w // 2, crest_y, crest_r, (212, 160, 56, 235))
    _draw_sparkle(draw, target_w // 2 - crest_r * 3, crest_y + 2, crest_r // 2, (212, 160, 56, 170))
    _draw_sparkle(draw, target_w // 2 + crest_r * 3, crest_y + 2, crest_r // 2, (212, 160, 56, 170))

    badge_fnt = _serif_font(int(min(target_w, target_h) * 0.021), bold=True)
    badge = "ПЕРСОНАЛЬНАЯ КНИГА-СКАЗКА"
    bb = draw.textbbox((0, 0), badge, font=badge_fnt)
    draw.text(((target_w - (bb[2] - bb[0])) // 2, crest_y + crest_r + int(target_h * 0.022)), badge, font=badge_fnt, fill=(176, 122, 32))

    title_box = (pad_x, int(target_h * 0.25), pad_x + center_w, int(target_h * 0.50))
    t_fnt, t_lines, t_lh = _fit_text_block(
        draw,
        title,
        title_box,
        max_font=int(min(target_w, target_h) * 0.058),
        min_font=int(min(target_w, target_h) * 0.032),
        font_factory=_display_font,
    )
    cy = title_box[1] + max(0, (title_box[3] - title_box[1] - len(t_lines) * t_lh) // 2)
    for line in t_lines:
        lb = draw.textbbox((0, 0), line, font=t_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=t_fnt, fill=(64, 42, 26))
        cy += t_lh

    # Изящный разделитель перед посвящением
    div_y = int(target_h * 0.525)
    div_w = int(center_w * 0.35)
    draw.line([(target_w // 2 - div_w, div_y), (target_w // 2 + div_w, div_y)], fill=(220, 184, 114, 185), width=2)
    _draw_sparkle(draw, target_w // 2, div_y, max(6, crest_r // 2), (206, 152, 54, 220))

    ded_text = f"Волшебная книга, где главный герой — {hero_name}"
    ded_box = (pad_x, int(target_h * 0.56), pad_x + center_w, int(target_h * 0.67))
    d_fnt, d_lines, d_lh = _fit_text_block(
        draw,
        ded_text,
        ded_box,
        max_font=int(min(target_w, target_h) * 0.031),
        min_font=int(min(target_w, target_h) * 0.019),
        font_factory=lambda s: _serif_font(s),
    )
    cy = ded_box[1]
    for line in d_lines:
        lb = draw.textbbox((0, 0), line, font=d_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=d_fnt, fill=(84, 62, 48))
        cy += d_lh

    # Светлая лента-медальон с моралью сказки
    moral_box = (pad_x + int(center_w * 0.06), int(target_h * 0.69), pad_x + int(center_w * 0.94), int(target_h * 0.84))
    draw.rounded_rectangle(
        (moral_box[0] - 16, moral_box[1] - 12, moral_box[2] + 16, moral_box[3] + 6),
        radius=int(min(target_w, target_h) * 0.02),
        fill=(250, 241, 220, 200),
        outline=(226, 192, 128, 175),
        width=2,
    )
    m_fnt, m_lines, m_lh = _fit_text_block(
        draw,
        f"«{moral}»",
        moral_box,
        max_font=int(min(target_w, target_h) * 0.027),
        min_font=int(min(target_w, target_h) * 0.017),
        font_factory=lambda s: _serif_font(s, italic=True),
    )
    cy = moral_box[1] + max(0, (moral_box[3] - moral_box[1] - len(m_lines) * m_lh) // 2)
    for line in m_lines:
        lb = draw.textbbox((0, 0), line, font=m_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=m_fnt, fill=(142, 92, 24))
        cy += m_lh
    return page.convert("RGB")


def _draw_page_medallion(draw: ImageDraw.ImageDraw, target_w: int, target_h: int, page_num: int) -> None:
    bottom_y = target_h - int(min(target_w, target_h) * 0.024)
    r = max(14, int(min(target_w, target_h) * 0.015))
    cx = target_w // 2
    draw.ellipse(
        (cx - r, bottom_y - r, cx + r, bottom_y + r),
        fill=(255, 250, 236, 245),
        outline=(208, 160, 74, 220),
        width=2,
    )
    nf = _serif_font(max(12, int(r * 1.15)), bold=True)
    num_s = str(page_num)
    nb = draw.textbbox((0, 0), num_s, font=nf)
    draw.text(
        (cx - (nb[2] - nb[0]) // 2, bottom_y - (nb[3] - nb[1]) // 2 - nb[1] // 2),
        num_s,
        font=nf,
        fill=(146, 98, 28),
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
    pad = int(min(target_w, target_h) * 0.062)
    qr_reserved = int(target_h * 0.145) if qr_url else 0

    if fmt.layout == "landscape":
        art_w = int((target_w - 3 * pad) * 0.50)
        art_h = target_h - 2 * pad
        _rounded_paste(page, art_img, (pad, pad, pad + art_w, pad + art_h), radius=int(pad * 0.38))
        panel_box = (pad * 2 + art_w, pad, target_w - pad, target_h - pad - (qr_reserved + int(pad * 0.25) if qr_url else 0))
    elif fmt.layout == "square":
        art_h = int((target_h - 2 * pad) * 0.53)
        _rounded_paste(page, art_img, (pad, pad, target_w - pad, pad + art_h), radius=int(pad * 0.38))
        panel_box = (pad, pad + art_h + int(pad * 0.38), target_w - pad, target_h - pad - (qr_reserved + int(pad * 0.2) if qr_url else 0))
    else:
        art_h = int((target_h - 2 * pad) * 0.50)
        _rounded_paste(page, art_img, (pad, pad, target_w - pad, pad + art_h), radius=int(pad * 0.38))
        panel_box = (pad, pad + art_h + int(pad * 0.38), target_w - pad, target_h - pad - (qr_reserved + int(pad * 0.2) if qr_url else 0))

    # Уютная светлая пергаментная плашка-облако под текст для безупречной читаемости
    px0, py0, px1, py1 = panel_box
    panel_layer = Image.new("RGBA", page.size, (0, 0, 0, 0))
    pl_draw = ImageDraw.Draw(panel_layer)
    pl_draw.rounded_rectangle(
        (px0, py0, px1, py1),
        radius=int(pad * 0.35),
        fill=(255, 252, 245, 236),
        outline=(222, 186, 118, 175),
        width=2,
    )
    page = Image.alpha_composite(page, panel_layer)
    draw = ImageDraw.Draw(page)

    inner_pad = int(min(target_w, target_h) * 0.028)
    tx0 = px0 + inner_pad
    tx1 = px1 - inner_pad
    ty0 = py0 + inner_pad
    ty1 = py1 - inner_pad
    full_w = max(80, tx1 - tx0)

    # Сказочный заголовок главы + декоративная звёздочка-разделитель
    head_fnt = _display_font(int(min(target_w, target_h) * 0.027))
    head_txt = f"{page_num}. {scene_title}"
    draw.text((tx0, ty0), head_txt, font=head_fnt, fill=(148, 92, 24))
    hb = draw.textbbox((tx0, ty0), head_txt, font=head_fnt)
    div_y = hb[3] + int(min(target_w, target_h) * 0.012)
    draw.line([(tx0, div_y), (tx1, div_y)], fill=(228, 198, 138, 190), width=2)
    _draw_sparkle(draw, tx0 + max(8, inner_pad // 3), div_y, max(5, int(inner_pad * 0.16)), (204, 152, 54, 215))

    body_top = div_y + int(min(target_w, target_h) * 0.018)
    avail_h = max(80, ty1 - body_top)

    # Подбор размера книжного шрифта Lora с реальной буквицей
    cap_char = ""
    chosen_fnt = None
    chosen_lines: list[str] = []
    chosen_lh = 24
    cap_box_sz = 48
    cap_gap = max(8, int(min(target_w, target_h) * 0.008))

    max_fs = int(min(target_w, target_h) * 0.032)
    min_fs = int(min(target_w, target_h) * 0.017)
    for size in range(max_fs, min_fs - 1, -2):
        fnt = _serif_font(size)
        lh = int(size * 1.44)
        c_sz = max(38, int(lh * 1.98))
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
        chosen_lh = int(min_fs * 1.38)
        cap_box_sz = max(34, int(chosen_lh * 1.95))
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

    # Рисуем золотую буквицу и строки
    if cap_char:
        draw.rounded_rectangle(
            (tx0, body_top, tx0 + cap_box_sz, body_top + cap_box_sz),
            radius=max(6, int(cap_box_sz * 0.18)),
            fill=(252, 239, 204, 245),
            outline=(206, 158, 68, 225),
            width=2,
        )
        cap_fnt = _display_font(int(cap_box_sz * 0.72))
        cb = draw.textbbox((0, 0), cap_char, font=cap_fnt)
        cw, ch = cb[2] - cb[0], cb[3] - cb[1]
        draw.text(
            (tx0 + (cap_box_sz - cw) // 2 - cb[0], body_top + (cap_box_sz - ch) // 2 - cb[1]),
            cap_char,
            font=cap_fnt,
            fill=(128, 76, 18),
        )
        cy = body_top
        for idx, line in enumerate(chosen_lines):
            lx = tx0 + cap_box_sz + cap_gap if idx < 2 else tx0
            if line:
                draw.text((lx, cy), line, font=chosen_fnt, fill=(44, 34, 28))
            cy += chosen_lh
        # Если в нижней части текстового поля осталось место — ставим книжную золотую виньетку-концовку
        if py1 - cy > int(min(target_w, target_h) * 0.055):
            orn_y = cy + int((py1 - cy - inner_pad * 0.3) * 0.45)
            mid_x = (tx0 + tx1) // 2
            line_half = int(full_w * 0.18)
            draw.line([(mid_x - line_half, orn_y), (mid_x - 22, orn_y)], fill=(224, 190, 124, 175), width=2)
            draw.line([(mid_x + 22, orn_y), (mid_x + line_half, orn_y)], fill=(224, 190, 124, 175), width=2)
            sr = max(7, int(min(target_w, target_h) * 0.008))
            _draw_sparkle(draw, mid_x, orn_y, sr + 3, (206, 154, 58, 215))
            _draw_sparkle(draw, mid_x - 16, orn_y, sr - 1, (206, 154, 58, 165))
            _draw_sparkle(draw, mid_x + 16, orn_y, sr - 1, (206, 154, 58, 165))

    # Номер страницы в медальоне (страница в PDF = page_num + 2 с учётом обложки и форзаца)
    _draw_page_medallion(draw, target_w, target_h, page_num + 2)

    # Блок с QR-кодом на последней 12-й странице PDF
    if qr_url:
        qpad = int(min(target_w, target_h) * 0.018)
        qy0 = target_h - pad - qr_reserved + int(pad * 0.1)
        qy1 = target_h - pad
        qx0 = px0
        qx1 = target_w - pad
        draw.rounded_rectangle(
            (qx0, qy0, qx1, qy1),
            radius=int(min(target_w, target_h) * 0.022),
            fill=(250, 240, 218, 242),
            outline=(212, 166, 78, 210),
            width=2,
        )
        qr_sz = max(72, (qy1 - qy0) - 2 * qpad)
        qr_img = _make_qr_image(qr_url, qr_sz)
        page.paste(qr_img, (qx0 + qpad, qy0 + (qy1 - qy0 - qr_sz) // 2))
        qtx0 = qx0 + qpad * 2 + qr_sz
        qbox = (qtx0, qy0 + qpad, qx1 - qpad, qy1 - qpad)
        qf, qlines, qlh = _fit_text_block(
            draw,
            "Создайте песню или колыбельную по мотивам этой сказки! Наведите камеру: sozdaipesnu.ru",
            qbox,
            max_font=int(min(target_w, target_h) * 0.021),
            min_font=int(min(target_w, target_h) * 0.014),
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
) -> Path:
    """Собирает 12-страничный PDF в выбранном формате и сохраняет на диск."""
    fmt = get_pdf_format(format_id)
    target_w = max(800, int(round(fmt.size_px[0] * _RENDER_SCALE)))
    target_h = max(800, int(round(fmt.size_px[1] * _RENDER_SCALE)))

    with Image.open(cover_path) as cov:
        cover_rgb = cov.convert("RGB")
        pdf_pages: list[Image.Image] = [
            _render_cover_page(cover_rgb, target_w, target_h),
            _render_dedication_page(
                title=title,
                hero_name=hero_name,
                moral=moral,
                cover_img=cover_rgb,
                target_w=target_w,
                target_h=target_h,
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

    col_w = 370
    gap = 35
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
