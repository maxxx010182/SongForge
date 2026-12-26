"""Вёрстка 12-страничного PDF для печати (А4 книга, А4 альбом, квадрат) + QR-код + схема форматов."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Iterable

import segno
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.services.story_catalog import PDF_FORMATS, PdfFormat, get_pdf_format
from backend.settings import ROOT_DIR

_FONT_REG = ROOT_DIR / "assets" / "fonts" / "NotoSans-Regular.ttf"
_FONT_BOLD = ROOT_DIR / "assets" / "fonts" / "NotoSans-Bold.ttf"

# Базовое разрешение печати: ~200 DPI сохраняет чёткость и держит PDF ~6–12 МБ для быстрой отправки в чат.
_RENDER_SCALE = 200.0 / 300.0


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _FONT_BOLD if bold else _FONT_REG
    if path.is_file():
        return ImageFont.truetype(str(path), max(10, int(size)))
    return ImageFont.load_default()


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


def _fit_text_block(
    draw: ImageDraw.ImageDraw,
    text: str,
    box: tuple[int, int, int, int],
    *,
    max_font: int,
    min_font: int,
    bold: bool = False,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    x0, y0, x1, y1 = box
    width = max(40, x1 - x0)
    height = max(40, y1 - y0)
    for size in range(max_font, min_font - 1, -2):
        fnt = _font(size, bold=bold)
        lines = _wrap_lines(draw, text, fnt, width)
        line_h = int(size * 1.38)
        if len(lines) * line_h <= height:
            return fnt, lines, line_h
    fnt = _font(min_font, bold=bold)
    lines = _wrap_lines(draw, text, fnt, width)
    line_h = int(min_font * 1.32)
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


def _rounded_paste(
    canvas: Image.Image,
    art: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 36,
    border_color: tuple[int, int, int] = (232, 206, 152),
    border_width: int = 6,
) -> None:
    x0, y0, x1, y1 = box
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    fitted = _cover_fit(art, w, h)
    mask = Image.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(fitted, (x0, y0), mask)
    if border_width > 0:
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=radius,
            outline=border_color,
            width=border_width,
        )


def _make_qr_image(url: str, size_px: int) -> Image.Image:
    qr = segno.make(url, error="m")
    buf = BytesIO()
    qr.save(buf, kind="png", scale=6, border=2, dark="#1f1b24", light="#ffffff")
    buf.seek(0)
    with Image.open(buf) as im:
        return im.convert("RGB").resize((size_px, size_px), Image.Resampling.NEAREST)


def stamp_cover_title(raw_cover: bytes, title: str) -> bytes:
    """Накладывает книжный заголовок прямо на обложку (мягкое затемнение + тёплая обводка без плашки)."""
    with Image.open(BytesIO(raw_cover)) as src:
        img = src.convert("RGBA")
    w, h = img.size

    # Мягкая полупрозрачная дымка у нижнего края без резких границ и рамок
    grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    fade_top = int(h * 0.70)
    span = max(1, h - fade_top)
    for y in range(fade_top, h):
        t = (y - fade_top) / span
        alpha = int(128 * (t ** 1.6))
        gdraw.line([(0, y), (w, y)], fill=(14, 10, 24, alpha))
    img = Image.alpha_composite(img, grad)

    text_clean = (title or "").strip() or "Волшебная сказка"
    pad_x = int(w * 0.07)
    box = (pad_x, int(h * 0.76), w - pad_x, h - int(h * 0.035))
    tmp_draw = ImageDraw.Draw(img)
    fnt, lines, lh = _fit_text_block(
        tmp_draw,
        text_clean,
        box,
        max_font=int(w * 0.068),
        min_font=int(w * 0.036),
        bold=True,
    )
    stroke_w = max(3, int(round(w * 0.0065)))
    lh = int(lh * 1.06)
    total_h = len(lines) * lh
    start_y = box[1] + max(0, (box[3] - box[1] - total_h) // 2)

    # Мягкая тень на отдельном слое с размытием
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
            (lx, cur_y + max(2, int(h * 0.004))),
            line,
            font=fnt,
            fill=(16, 10, 24, 185),
            stroke_width=stroke_w + 2,
            stroke_fill=(16, 10, 24, 185),
        )
        cur_y += lh
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, int(w * 0.007))))
    img = Image.alpha_composite(img, shadow_layer).convert("RGB")

    # Тёплый кремовый текст с шоколадной книжной обводкой
    draw = ImageDraw.Draw(img)
    for lx, ly, line in line_positions:
        draw.text(
            (lx, ly),
            line,
            font=fnt,
            fill=(255, 245, 214),
            stroke_width=stroke_w,
            stroke_fill=(62, 34, 16),
        )

    out = BytesIO()
    img.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()


def _render_cover_page(cover_img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    page = Image.new("RGB", (target_w, target_h), (252, 246, 234))
    pad = int(min(target_w, target_h) * 0.045)
    _rounded_paste(
        page,
        cover_img,
        (pad, pad, target_w - pad, target_h - pad),
        radius=int(min(target_w, target_h) * 0.025),
        border_color=(217, 169, 78),
        border_width=max(4, int(min(target_w, target_h) * 0.004)),
    )
    return page


def _render_dedication_page(
    *,
    title: str,
    hero_name: str,
    moral: str,
    target_w: int,
    target_h: int,
) -> Image.Image:
    page = Image.new("RGB", (target_w, target_h), (253, 248, 237))
    draw = ImageDraw.Draw(page)
    margin = int(min(target_w, target_h) * 0.07)
    draw.rounded_rectangle(
        (margin, margin, target_w - margin, target_h - margin),
        radius=int(min(target_w, target_h) * 0.03),
        outline=(217, 169, 78),
        width=max(3, int(min(target_w, target_h) * 0.003)),
    )
    inner_margin = margin + int(min(target_w, target_h) * 0.02)
    draw.rounded_rectangle(
        (inner_margin, inner_margin, target_w - inner_margin, target_h - inner_margin),
        radius=int(min(target_w, target_h) * 0.022),
        outline=(237, 214, 164),
        width=2,
    )

    pad_x = inner_margin + int(target_w * 0.07)
    center_w = target_w - 2 * pad_x

    badge_fnt = _font(int(min(target_w, target_h) * 0.024), bold=True)
    badge = "ПЕРСОНАЛЬНАЯ КНИГА-СКАЗКА"
    bb = draw.textbbox((0, 0), badge, font=badge_fnt)
    draw.text(((target_w - (bb[2] - bb[0])) // 2, int(target_h * 0.2)), badge, font=badge_fnt, fill=(180, 128, 36))

    title_box = (pad_x, int(target_h * 0.27), pad_x + center_w, int(target_h * 0.50))
    t_fnt, t_lines, t_lh = _fit_text_block(
        draw,
        title,
        title_box,
        max_font=int(min(target_w, target_h) * 0.055),
        min_font=int(min(target_w, target_h) * 0.032),
        bold=True,
    )
    cy = title_box[1] + max(0, (title_box[3] - title_box[1] - len(t_lines) * t_lh) // 2)
    for line in t_lines:
        lb = draw.textbbox((0, 0), line, font=t_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=t_fnt, fill=(44, 34, 28))
        cy += t_lh

    ded_text = f"Эта волшебная история создана специально для {hero_name}."
    ded_box = (pad_x, int(target_h * 0.54), pad_x + center_w, int(target_h * 0.66))
    d_fnt, d_lines, d_lh = _fit_text_block(
        draw,
        ded_text,
        ded_box,
        max_font=int(min(target_w, target_h) * 0.032),
        min_font=int(min(target_w, target_h) * 0.02),
    )
    cy = ded_box[1]
    for line in d_lines:
        lb = draw.textbbox((0, 0), line, font=d_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=d_fnt, fill=(92, 74, 62))
        cy += d_lh

    moral_box = (pad_x, int(target_h * 0.68), pad_x + center_w, int(target_h * 0.82))
    m_fnt, m_lines, m_lh = _fit_text_block(
        draw,
        f"«{moral}»",
        moral_box,
        max_font=int(min(target_w, target_h) * 0.026),
        min_font=int(min(target_w, target_h) * 0.018),
        bold=True,
    )
    cy = moral_box[1]
    for line in m_lines:
        lb = draw.textbbox((0, 0), line, font=m_fnt)
        draw.text(((target_w - (lb[2] - lb[0])) // 2, cy), line, font=m_fnt, fill=(154, 107, 29))
        cy += m_lh
    return page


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
    page = Image.new("RGB", (target_w, target_h), (253, 249, 240))
    draw = ImageDraw.Draw(page)
    pad = int(min(target_w, target_h) * 0.055)
    qr_reserved = int(target_h * 0.14) if qr_url else 0

    if fmt.layout == "landscape":
        art_w = int((target_w - 3 * pad) * 0.52)
        art_h = target_h - 2 * pad
        _rounded_paste(page, art_img, (pad, pad, pad + art_w, pad + art_h), radius=int(pad * 0.45))
        tx0 = pad * 2 + art_w
        tx1 = target_w - pad
        ty0 = pad + int(pad * 0.3)
        ty1 = target_h - pad - qr_reserved
    elif fmt.layout == "square":
        art_h = int((target_h - 2 * pad) * 0.56)
        _rounded_paste(page, art_img, (pad, pad, target_w - pad, pad + art_h), radius=int(pad * 0.45))
        tx0 = pad + int(pad * 0.25)
        tx1 = target_w - pad - int(pad * 0.25)
        ty0 = pad + art_h + int(pad * 0.55)
        ty1 = target_h - pad - qr_reserved
    else:
        # Книжный А4
        art_h = int((target_h - 2 * pad) * 0.52)
        _rounded_paste(page, art_img, (pad, pad, target_w - pad, pad + art_h), radius=int(pad * 0.45))
        tx0 = pad + int(pad * 0.25)
        tx1 = target_w - pad - int(pad * 0.25)
        ty0 = pad + art_h + int(pad * 0.55)
        ty1 = target_h - pad - qr_reserved

    # Заголовок главы
    head_fnt = _font(int(min(target_w, target_h) * 0.025), bold=True)
    head_txt = f"{page_num}. {scene_title}"
    draw.text((tx0, ty0), head_txt, font=head_fnt, fill=(166, 114, 24))
    hb = draw.textbbox((tx0, ty0), head_txt, font=head_fnt)
    body_top = hb[3] + int(min(target_w, target_h) * 0.022)

    body_box = (tx0, body_top, tx1, max(body_top + 60, ty1 - int(pad * 0.3)))
    b_fnt, b_lines, b_lh = _fit_text_block(
        draw,
        text,
        body_box,
        max_font=int(min(target_w, target_h) * 0.032),
        min_font=int(min(target_w, target_h) * 0.018),
    )
    cy = body_box[1]
    for line in b_lines:
        if line:
            draw.text((tx0, cy), line, font=b_fnt, fill=(40, 33, 29))
        cy += b_lh

    # Блок с QR-кодом на последней 12-й странице PDF
    if qr_url:
        qpad = int(min(target_w, target_h) * 0.018)
        qy0 = target_h - pad - qr_reserved + int(pad * 0.1)
        qy1 = target_h - pad
        qx0 = tx0 if fmt.layout == "landscape" else pad
        qx1 = target_w - pad
        draw.rounded_rectangle(
            (qx0, qy0, qx1, qy1),
            radius=int(min(target_w, target_h) * 0.02),
            fill=(246, 237, 217),
            outline=(217, 169, 78),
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
            draw.text((qtx0, qcy), line, font=qf, fill=(58, 42, 24))
            qcy += qlh

    return page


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

        # Пропорциональная иконка страницы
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
        # Мини-иллюстрация и строки внутри макета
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
