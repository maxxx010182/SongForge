"""Вёрстка 12-страничного PDF для печати (А4 книга, А4 альбом, квадрат) + QR-код + схема форматов."""

from __future__ import annotations

import gc
import math
import random
import re
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Iterable

import segno
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.services.story_catalog import PDF_FORMATS, PdfFormat, get_pdf_format
from backend.settings import ROOT_DIR


@dataclass(frozen=True)
class _BookThemeDecor:
    """Адаптивные дизайн-токены вёрстки книги под мир, художественный стиль и возраст героя."""

    motifs: str  # snowflake | cosmic | botanical | ocean | royal_floral | pirate | dynamic | slavic | wizard | playful | paw | craft_clean
    paper_base: tuple[int, int, int]
    accent_primary: tuple[int, int, int]
    accent_secondary: tuple[int, int, int]
    ink_heading: tuple[int, int, int]
    dropcap_fill: tuple[int, int, int]
    cover_font: str = "kurale"
    heading_font: str = "kurale"
    mature: bool = False
    toddler: bool = False
    stitch_border: bool = False
    clean_modern_frame: bool = False


_THEME_PALETTES: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
    # theme_id -> (motifs, paper_base, accent_primary, accent_secondary, ink_heading, dropcap_fill)
    "new_year": ("snowflake", (245, 250, 255), (52, 106, 168), (164, 194, 232), (36, 52, 86), (234, 242, 255)),
    "space": ("cosmic", (242, 245, 255), (56, 82, 168), (148, 168, 228), (28, 38, 86), (232, 238, 255)),
    "forest": ("botanical", (247, 251, 242), (52, 114, 58), (164, 202, 146), (38, 68, 36), (236, 247, 230)),
    "dino": ("botanical", (249, 250, 236), (72, 116, 44), (184, 202, 134), (46, 66, 28), (238, 246, 222)),
    "ocean": ("ocean", (242, 252, 255), (24, 118, 138), (134, 204, 214), (22, 64, 82), (228, 248, 252)),
    "princess": ("royal_floral", (255, 244, 249), (168, 66, 110), (228, 168, 196), (94, 30, 62), (254, 234, 244)),
    "fairies": ("royal_floral", (249, 244, 255), (134, 68, 172), (200, 166, 232), (72, 32, 98), (244, 234, 255)),
    "pirates": ("pirate", (253, 246, 228), (156, 94, 34), (204, 168, 112), (74, 44, 18), (248, 236, 208)),
    "cars": ("dynamic", (247, 249, 253), (186, 54, 40), (154, 176, 204), (32, 46, 68), (240, 244, 250)),
    "superhero": ("dynamic", (245, 248, 255), (42, 82, 176), (214, 138, 56), (30, 38, 76), (236, 242, 255)),
    "ru_folk": ("slavic", (254, 246, 235), (176, 48, 42), (218, 166, 72), (96, 28, 22), (252, 236, 214)),
    "magic_school": ("wizard", (246, 242, 255), (92, 52, 166), (204, 158, 66), (52, 28, 96), (240, 234, 255)),
    "toys": ("playful", (247, 252, 255), (44, 130, 156), (226, 166, 78), (34, 72, 96), (236, 248, 254)),
    "pet": ("paw", (253, 251, 240), (156, 86, 42), (146, 192, 124), (76, 46, 22), (250, 240, 214)),
}


def _select_fonts(theme_id: str, style_id: str, age_id: str) -> tuple[str, str]:
    """Выбирает гармоничную пару шрифтов `(cover_font, heading_font)` под мир, стиль и возраст."""
    tid = (theme_id or "").strip()
    sid = (style_id or "").strip()
    aid = (age_id or "").strip()
    if tid in {"cars", "superhero"} or sid == "adventure_comic":
        return ("balsamiq" if aid == "1_3" else "russo"), ("balsamiq" if aid == "1_3" else "russo")
    if sid in {"felt", "clay"} or tid in {"toys", "pet"} or aid == "1_3":
        return "balsamiq", "balsamiq"
    if aid in {"13_15", "adult"} or sid == "classic_ru" or tid == "pirates":
        head = "kurale" if tid in {"ru_folk", "magic_school"} else "alice"
        return head, head
    if sid in {"pixar_3d", "anime_magic", "fantasy_oil"} and tid in {
        "new_year",
        "princess",
        "fairies",
        "ocean",
        "forest",
        "dino",
        "magic_school",
    }:
        return "lobster", "kurale"
    return "kurale", "kurale"


def _resolve_book_decor(
    theme_id: str = "",
    style_id: str = "",
    age_id: str = "",
) -> _BookThemeDecor:
    tid = (theme_id or "").strip()
    sid = (style_id or "").strip()
    aid = (age_id or "").strip()
    motifs, paper, acc1, acc2, ink, cap_fill = _THEME_PALETTES.get(
        tid,
        ("classic", (253, 248, 238), (180, 126, 40), (222, 188, 124), (108, 62, 20), (252, 240, 206)),
    )
    mature = aid in {"10_12", "13_15", "adult"}
    toddler = aid == "1_3"
    stitch = sid == "felt"
    clean_modern = (sid in {"adventure_comic", "paper_cut"}) or (tid in {"cars", "superhero"}) or mature
    if mature and motifs in {"classic", "royal_floral", "botanical", "playful"}:
        motifs = "craft_clean"
    if sid in {"classic_ru", "watercolor"} and tid == "":
        paper = (252, 247, 234)
    cover_font, heading_font = _select_fonts(tid, sid, aid)
    return _BookThemeDecor(
        motifs=motifs,
        paper_base=paper,
        accent_primary=acc1,
        accent_secondary=acc2,
        ink_heading=ink,
        dropcap_fill=cap_fill,
        cover_font=cover_font,
        heading_font=heading_font,
        mature=mature,
        toddler=toddler,
        stitch_border=stitch,
        clean_modern_frame=clean_modern,
    )

_CHAPTER_PREFIX_RE = re.compile(r"^\s*(?:глава|часть)\s*\d+\s*[.:—–-]?\s*", re.IGNORECASE)

_FONTS_DIR = ROOT_DIR / "assets" / "fonts"
_FONT_REG = _FONTS_DIR / "NotoSans-Regular.ttf"
_FONT_BOLD = _FONTS_DIR / "NotoSans-Bold.ttf"
_FONT_DISPLAY = _FONTS_DIR / "YesevaOne-Regular.ttf"
_FONT_SERIF = _FONTS_DIR / "Lora-VariableFont_wght.ttf"
_FONT_SERIF_ITALIC = _FONTS_DIR / "Lora-Italic-VariableFont_wght.ttf"
_DISPLAY_FONTS: dict[str, Path] = {
    "kurale": _FONTS_DIR / "Kurale-Regular.ttf",
    "lobster": _FONTS_DIR / "Lobster-Regular.ttf",
    "alice": _FONTS_DIR / "Alice-Regular.ttf",
    "balsamiq": _FONTS_DIR / "BalsamiqSans-Bold.ttf",
    "russo": _FONTS_DIR / "RussoOne-Regular.ttf",
    "yeseva": _FONT_DISPLAY,
}

# ~200 DPI сохраняет высокую чёткость печати дома/в типографии и компактный вес PDF для отправки в чат.
_RENDER_SCALE = 200.0 / 300.0


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _FONT_BOLD if bold else _FONT_REG
    if path.is_file():
        return ImageFont.truetype(str(path), max(10, int(size)))
    return ImageFont.load_default()


def _display_font(size: int, *, font_key: str = "kurale") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    cand = _DISPLAY_FONTS.get((font_key or "").strip().lower())
    if cand and cand.is_file():
        return ImageFont.truetype(str(cand), max(12, int(size)))
    for fallback in (_DISPLAY_FONTS["kurale"], _FONT_DISPLAY):
        if fallback.is_file():
            return ImageFont.truetype(str(fallback), max(12, int(size)))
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

    return cap, lines


def _wrap_lines_l_flow(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    *,
    drop_width: int,
    right_width: int,
    full_width: int,
    right_line_count: int,
) -> tuple[str, list[tuple[str, bool]]]:
    """Разбивает текст для L-обтекания: первые строки справа от картинки (с буквицей), затем во всю ширину.

    Возвращает `(буквица, [(строка, in_right_zone), ...])`.
    """
    clean = " ".join((text or "").split())
    if len(clean) < 2:
        return clean, []
    cap = clean[0].upper()
    rest_words = clean[1:].lstrip().split()
    if not rest_words:
        return cap, []

    lines: list[tuple[str, bool]] = []
    cur = rest_words[0]
    idx = 1

    while True:
        line_i = len(lines)
        in_right = line_i < right_line_count
        if line_i < 2:
            limit_w = drop_width
        elif in_right:
            limit_w = right_width
        else:
            limit_w = full_width

        while idx < len(rest_words):
            cand = f"{cur} {rest_words[idx]}"
            bw = draw.textbbox((0, 0), cand, font=font)[2]
            if bw <= limit_w:
                cur = cand
                idx += 1
            else:
                break
        lines.append((cur, in_right))
        if idx >= len(rest_words):
            break
        cur = rest_words[idx]
        idx += 1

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


def _sample_pastel_tints(
    art_img: Image.Image,
    *,
    base_rgb: tuple[int, int, int] = (254, 249, 237),
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Подбирает 2 светлых, чистых сказочных оттенка из иллюстрации с учётом базовой бумаги темы."""
    tiny = art_img.convert("RGB").resize((8, 8), Image.Resampling.BILINEAR)
    px1 = tiny.getpixel((2, 2))
    px2 = tiny.getpixel((5, 5))

    def _clean_pastel(rgb: tuple[int, int, int], weight: float = 0.22) -> tuple[int, int, int]:
        floor = 186
        boosted = tuple(max(floor, c) for c in rgb)
        return (
            int(base_rgb[0] * (1 - weight) + boosted[0] * weight),
            int(base_rgb[1] * (1 - weight) + boosted[1] * weight),
            int(base_rgb[2] * (1 - weight) + boosted[2] * weight),
        )

    return _clean_pastel(px1, 0.30), _clean_pastel(px2, 0.24)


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


def _draw_theme_accent(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    r: int,
    motifs: str,
    color: tuple[int, ...],
) -> None:
    """Рисует компактный геометрический знак темы (снежинка, листик, орбита, волна, цветок, ромб)."""
    r = max(4, int(r))
    if motifs == "snowflake":
        w = max(1, r // 5)
        for deg in (0, 60, 120):
            ang = math.radians(deg)
            dx, dy = int(round(math.cos(ang) * r)), int(round(math.sin(ang) * r))
            draw.line([(cx - dx, cy - dy), (cx + dx, cy + dy)], fill=color, width=w)
            for sign in (-1, 1):
                bx = cx + int(round(math.cos(ang) * r * 0.62 * sign))
                by = cy + int(round(math.sin(ang) * r * 0.62 * sign))
                for side in (-42, 42):
                    ba = math.radians(deg + side)
                    tx = bx + int(round(math.cos(ba) * r * 0.34 * sign))
                    ty = by + int(round(math.sin(ba) * r * 0.34 * sign))
                    draw.line([(bx, by), (tx, ty)], fill=color, width=w)
    elif motifs == "cosmic":
        pr = max(3, int(r * 0.45))
        draw.ellipse((cx - pr, cy - pr, cx + pr, cy + pr), fill=color)
        draw.arc((cx - r, cy - max(2, r // 3), cx + r, cy + max(2, r // 3)), start=165, end=375, fill=color, width=max(1, r // 5))
    elif motifs == "botanical":
        pts = [
            (cx, cy - r),
            (cx + int(r * 0.62), cy - int(r * 0.15)),
            (cx, cy + r),
            (cx - int(r * 0.62), cy - int(r * 0.15)),
        ]
        draw.polygon(pts, fill=color)
    elif motifs == "ocean":
        draw.ellipse((cx - int(r * 0.52), cy - int(r * 0.52), cx + int(r * 0.52), cy + int(r * 0.52)), outline=color, width=max(2, r // 4))
        draw.ellipse((cx - max(2, r // 4), cy - max(2, r // 4), cx + max(2, r // 4), cy + max(2, r // 4)), fill=color)
    elif motifs == "royal_floral":
        pr = max(2, int(r * 0.42))
        for dx, dy in ((0, -pr), (pr, 0), (0, pr), (-pr, 0)):
            draw.ellipse((cx + dx - pr, cy + dy - pr, cx + dx + pr, cy + dy + pr), fill=color)
    elif motifs == "wizard":
        # 8-лучевая волшебная звезда-магия + искорка
        _draw_sparkle(draw, cx, cy, r, color)
        dr = max(3, int(r * 0.65))
        draw.polygon(
            [(cx - dr, cy - dr), (cx, cy - max(2, dr // 3)), (cx + dr, cy - dr), (cx + max(2, dr // 3), cy),
             (cx + dr, cy + dr), (cx, cy + max(2, dr // 3)), (cx - dr, cy + dr), (cx - max(2, dr // 3), cy)],
            fill=color,
        )
    elif motifs == "paw":
        # Симпатичный след лапки
        pr = max(3, int(r * 0.48))
        draw.ellipse((cx - pr, cy - int(pr * 0.3), cx + pr, cy + int(pr * 1.1)), fill=color)
        tr = max(2, int(r * 0.24))
        for tx_o, ty_o in ((-int(r * 0.58), -int(r * 0.48)), (0, -int(r * 0.72)), (int(r * 0.58), -int(r * 0.48))):
            draw.ellipse((cx + tx_o - tr, cy + ty_o - tr, cx + tx_o + tr, cy + ty_o + tr), fill=color)
    elif motifs == "playful":
        _draw_sparkle(draw, cx, cy, r, color)
        hr = max(3, int(r * 0.75))
        draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), outline=color, width=max(1, r // 5))
    elif motifs in {"dynamic", "craft_clean", "slavic"}:
        pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
        if motifs == "dynamic":
            draw.polygon(pts, fill=color)
        else:
            draw.polygon(pts, outline=color, width=max(2, r // 4))
            ir = max(2, int(r * 0.45))
            draw.polygon([(cx, cy - ir), (cx + ir, cy), (cx, cy + ir), (cx - ir, cy)], fill=color)
    else:
        _draw_sparkle(draw, cx, cy, r, color)


def _draw_stitched_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    radius: int,
    color: tuple[int, ...],
    width: int = 2,
) -> None:
    """Рисует аккуратную пунктирную «ниточную строчку» по скруглённому контуру для фетрового стиля."""
    x0, y0, x1, y1 = box
    r = min(max(2, radius), max(2, (x1 - x0) // 2), max(2, (y1 - y0) // 2))
    dash = 11
    gap = 8
    step = dash + gap

    def _dashed_seg(px0: float, py0: float, px1: float, py1: float) -> None:
        dist = math.hypot(px1 - px0, py1 - py0)
        if dist < 2:
            return
        ux, uy = (px1 - px0) / dist, (py1 - py0) / dist
        d = gap * 0.4
        while d + 3 < dist:
            d_end = min(dist, d + dash)
            draw.line(
                [(px0 + ux * d, py0 + uy * d), (px0 + ux * d_end, py0 + uy * d_end)],
                fill=color,
                width=width,
            )
            d += step

    _dashed_seg(x0 + r, y0, x1 - r, y0)
    _dashed_seg(x1, y0 + r, x1, y1 - r)
    _dashed_seg(x1 - r, y1, x0 + r, y1)
    _dashed_seg(x0, y1 - r, x0, y0 + r)
    for acx, acy, a0, a1 in (
        (x0 + r, y0 + r, 180, 270),
        (x1 - r, y0 + r, 270, 360),
        (x1 - r, y1 - r, 0, 90),
        (x0 + r, y1 - r, 90, 180),
    ):
        draw.arc((acx - r, acy - r, acx + r, acy + r), start=a0 + 18, end=a1 - 18, fill=color, width=width)


def _draw_theme_corner(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    sx: int,
    sy: int,
    size: int,
    decor: _BookThemeDecor,
    color: tuple[int, int, int, int],
) -> None:
    """Угловой орнамент книги, адаптированный под мир, художественный стиль и возраст."""
    span = size
    soft_c = (color[0], color[1], color[2], int(color[3] * 0.72))
    motifs = decor.motifs

    if decor.mature or motifs == "craft_clean":
        # Сдержанный коллекционный книжный уголок (10+ и взрослые)
        draw.line([(x, y), (x + sx * span, y)], fill=color, width=2)
        draw.line([(x, y), (x, y + sy * span)], fill=color, width=2)
        draw.line([(x + sx * 8, y + sy * 8), (x + sx * int(span * 0.65), y + sy * 8)], fill=soft_c, width=1)
        draw.line([(x + sx * 8, y + sy * 8), (x + sx * 8, y + sy * int(span * 0.65))], fill=soft_c, width=1)
        _draw_theme_accent(draw, x + sx * max(8, size // 5), y + sy * max(8, size // 5), max(4, size // 9), "craft_clean", color)
        return

    if motifs == "dynamic":
        # Спортивная/героическая геометрия без завитушек
        cut = max(8, size // 5)
        draw.line([(x + sx * cut, y), (x + sx * span, y)], fill=color, width=3)
        draw.line([(x, y + sy * cut), (x, y + sy * span)], fill=color, width=3)
        draw.line([(x + sx * cut, y), (x, y + sy * cut)], fill=color, width=3)
        draw.line([(x + sx * int(span * 0.55), y + sy * 8), (x + sx * int(span * 0.85), y + sy * 8)], fill=soft_c, width=2)
        _draw_theme_accent(draw, x + sx * max(10, size // 3), y + sy * max(10, size // 3), max(5, size // 8), motifs, color)
        return

    if motifs == "ocean":
        # Две плавные волны + жемчужные пузырьки
        draw.line([(x, y), (x + sx * span, y)], fill=soft_c, width=2)
        draw.line([(x, y), (x, y + sy * span)], fill=soft_c, width=2)
        for rad in (max(4, size // 7), max(3, size // 11)):
            off = int(size * (0.28 if rad > size // 9 else 0.54))
            draw.ellipse((x + sx * off - rad, y + sy * 10 - rad, x + sx * off + rad, y + sy * 10 + rad), outline=color, width=2)
        _draw_theme_accent(draw, x + sx * max(10, size // 4), y + sy * max(10, size // 4), max(6, size // 6), motifs, color)
        return

    if motifs == "pirate":
        # Пунктирный канат карты + роза ветров
        for i in range(0, span, 11):
            draw.line([(x + sx * i, y), (x + sx * min(span, i + 6), y)], fill=color, width=2)
            draw.line([(x, y + sy * i), (x, y + sy * min(span, i + 6))], fill=color, width=2)
        cx, cy = x + sx * max(10, size // 4), y + sy * max(10, size // 4)
        r_c = max(7, size // 6)
        draw.ellipse((cx - r_c, cy - r_c, cx + r_c, cy + r_c), outline=soft_c, width=1)
        _draw_sparkle(draw, cx, cy, r_c, color)
        return

    # Базовые уголки с тематическим знаком (snowflake, cosmic, botanical, royal_floral, slavic, classic)
    draw.line([(x, y), (x + sx * span, y)], fill=color, width=2)
    draw.line([(x, y), (x, y + sy * span)], fill=color, width=2)
    draw.ellipse((x + sx * span - 3, y - 3, x + sx * span + 3, y + 3), fill=color)
    draw.ellipse((x - 3, y + sy * span - 3, x + 3, y + sy * span + 3), fill=color)
    r_main = max(6, size // 6)
    _draw_theme_accent(draw, x + sx * max(8, size // 4), y + sy * max(8, size // 4), r_main, motifs, color)
    _draw_theme_accent(draw, x + sx * int(size * 0.58), y + sy * max(6, size // 8), max(3, r_main // 2), motifs, soft_c)
    _draw_theme_accent(draw, x + sx * max(6, size // 8), y + sy * int(size * 0.58), max(3, r_main // 2), motifs, soft_c)


_GRAIN_TILE: Image.Image | None = None


def _paper_grain_tile() -> Image.Image:
    """Компактный бесшовный тайл фактуры бумаги 256×256 (~256 КБ вместо 15 МБ на страницу)."""
    global _GRAIN_TILE
    if _GRAIN_TILE is not None:
        return _GRAIN_TILE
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
    _GRAIN_TILE = tile
    return tile


def _create_storybook_page_canvas(
    target_w: int,
    target_h: int,
    palette_img: Image.Image,
    *,
    seed: int = 1,
    decor: _BookThemeDecor | None = None,
    border_decor: bool = True,
) -> Image.Image:
    """Создаёт страницу книги с бумажной фактурой, тематической палитрой и уголками под жанр/стиль/возраст."""
    active_decor = decor or _resolve_book_decor()
    pbase = active_decor.paper_base
    tint_a, tint_b = _sample_pastel_tints(palette_img, base_rgb=pbase)
    base = Image.new("RGBA", (target_w, target_h), (pbase[0], pbase[1], pbase[2], 255))

    # Подмешиваем пастель самой темы в акварельные пятна, чтобы каждый мир считывался мгновенно
    acc2 = active_decor.accent_secondary
    theme_wash = (
        int(pbase[0] * 0.76 + acc2[0] * 0.24),
        int(pbase[1] * 0.76 + acc2[1] * 0.24),
        int(pbase[2] * 0.76 + acc2[2] * 0.24),
    )

    # Акварельные пятна рендерятся на 1/4 масштаба (в 16 раз быстрее без потери мягкости)
    sw, sh = max(64, target_w // 4), max(64, target_h // 4)
    wash_small = Image.new("RGBA", (sw, sh), (tint_b[0], tint_b[1], tint_b[2], 74))
    wdraw = ImageDraw.Draw(wash_small)
    rng = random.Random(seed + 42)
    blobs = (
        (-int(sw * 0.12), -int(sh * 0.10), int(sw * 0.72), theme_wash, 210),
        (int(sw * 0.42), -int(sh * 0.12), int(sw * 0.70), tint_a, 180),
        (int(sw * 0.28), int(sh * 0.50), int(sw * 0.78), theme_wash, 200),
        (-int(sw * 0.14), int(sh * 0.55), int(sw * 0.66), tint_b, 175),
    )
    for bx, by, rad, col, alpha in blobs:
        wdraw.ellipse((bx, by, bx + rad, by + rad), fill=(col[0], col[1], col[2], alpha))
    wash_small = wash_small.filter(ImageFilter.GaussianBlur(radius=max(8, int(min(sw, sh) * 0.095))))
    wash = wash_small.resize((target_w, target_h), Image.Resampling.BILINEAR)
    page = Image.alpha_composite(base, wash)
    grain_tile = _paper_grain_tile()
    tw_tile, th_tile = grain_tile.size
    for yy in range(0, target_h, th_tile):
        for xx in range(0, target_w, tw_tile):
            page.alpha_composite(grain_tile, dest=(xx, yy))

    if not border_decor:
        return page

    decor_layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(decor_layer)
    margin = int(min(target_w, target_h) * 0.032)
    acc = active_decor.accent_primary

    # Заметная деликатная тематическая рамка-окантовка по краю листа
    frame_box = (margin, margin, target_w - margin, target_h - margin)
    frame_col = (acc2[0], acc2[1], acc2[2], 145)
    if active_decor.stitch_border:
        _draw_stitched_rect(ddraw, frame_box, radius=max(12, int(margin * 0.5)), color=(acc[0], acc[1], acc[2], 135), width=2)
    elif active_decor.motifs == "pirate":
        _draw_stitched_rect(ddraw, frame_box, radius=max(10, int(margin * 0.4)), color=(acc[0], acc[1], acc[2], 125), width=2)
    else:
        ddraw.rounded_rectangle(frame_box, radius=max(10, int(margin * 0.45)), outline=frame_col, width=2)
        if active_decor.motifs in {"wizard", "slavic"} or active_decor.mature:
            pad_in = max(6, margin // 5)
            ddraw.rounded_rectangle(
                (margin + pad_in, margin + pad_in, target_w - margin - pad_in, target_h - margin - pad_in),
                radius=max(8, int(margin * 0.35)),
                outline=(acc[0], acc[1], acc[2], 90),
                width=1,
            )

    # Для 10+ и взрослых убираем детское конфетти по полям — остаётся чистая книжная эстетика
    if not active_decor.mature and active_decor.motifs != "dynamic":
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
            sr = rng.randint(max(5, target_w // 175), max(9, target_w // 92))
            _draw_theme_accent(ddraw, sx, sy, sr, active_decor.motifs, (acc[0], acc[1], acc[2], rng.randint(90, 165)))

    f_len = max(52, int(min(target_w, target_h) * 0.068))
    corner_col = (acc[0], acc[1], acc[2], 205)
    _draw_theme_corner(ddraw, margin, margin, 1, 1, f_len, active_decor, corner_col)
    _draw_theme_corner(ddraw, target_w - margin, margin, -1, 1, f_len, active_decor, corner_col)
    _draw_theme_corner(ddraw, margin, target_h - margin, 1, -1, f_len, active_decor, corner_col)
    _draw_theme_corner(ddraw, target_w - margin, target_h - margin, -1, -1, f_len, active_decor, corner_col)

    page.alpha_composite(decor_layer)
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
    stitch_border: bool = False,
    stitch_color: tuple[int, int, int] = (176, 122, 54),
) -> tuple[int, int, int, int]:
    """Вклеивает иллюстрацию без обрезки героев (`allow_crop=False`) с тематической рамкой или строчкой."""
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
    if stitch_border:
        st_pad = max(6, int(min(w, h) * 0.012))
        _draw_stitched_rect(
            ImageDraw.Draw(canvas),
            (x0 + st_pad, y0 + st_pad, x1 - st_pad, y1 - st_pad),
            radius=max(4, radius - st_pad),
            color=(stitch_color[0], stitch_color[1], stitch_color[2], 215),
            width=2,
        )
    return (x0, y0, x1, y1)


def _make_qr_image(url: str, size_px: int) -> Image.Image:
    qr = segno.make(url, error="m")
    buf = BytesIO()
    qr.save(buf, kind="png", scale=6, border=2, dark="#1f1b24", light="#ffffff")
    buf.seek(0)
    with Image.open(buf) as im:
        return im.convert("RGB").resize((size_px, size_px), Image.Resampling.NEAREST)


def stamp_cover_title(
    raw_cover: bytes,
    title: str,
    *,
    theme_id: str = "",
    style_id: str = "",
    age_id: str = "",
) -> bytes:
    """Накладывает сказочный заголовок на обложку шрифтом под жанр/стиль/возраст (без обрезки слов)."""
    decor = _resolve_book_decor(theme_id=theme_id, style_id=style_id, age_id=age_id)
    with Image.open(BytesIO(raw_cover)) as src:
        img = src.convert("RGBA")
    w, h = img.size

    grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    fade_top = int(h * 0.63)
    span = max(1, h - fade_top)
    for y in range(fade_top, h):
        t = (y - fade_top) / span
        alpha = int(152 * (t ** 1.42))
        gdraw.line([(0, y), (w, y)], fill=(14, 10, 24, alpha))
    img = Image.alpha_composite(img, grad)

    text_clean = (title or "").strip() or "Волшебная сказка"
    pad_x = int(w * 0.06)
    box = (pad_x, int(h * 0.67), w - pad_x, h - int(h * 0.068))
    tmp_draw = ImageDraw.Draw(img)
    stroke_w = max(3, int(round(w * 0.0064)))
    font_factory = lambda s: _display_font(s, font_key=decor.cover_font)
    fnt, lines, lh = _fit_text_block(
        tmp_draw,
        text_clean,
        box,
        max_font=int(w * 0.066),
        min_font=max(20, int(w * 0.025)),
        font_factory=font_factory,
        line_mult=1.22,
        stroke_width=stroke_w,
    )
    total_h = len(lines) * lh
    start_y = max(box[1], box[3] - total_h - max(12, int(h * 0.014)))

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
            (lx, cur_y + max(3, int(h * 0.005))),
            line,
            font=fnt,
            fill=(10, 6, 20, 215),
            stroke_width=stroke_w + 3,
            stroke_fill=(10, 6, 20, 215),
        )
        cur_y += lh
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, int(w * 0.008))))
    img = Image.alpha_composite(img, shadow_layer).convert("RGB")

    cool_theme = theme_id in {"new_year", "space", "ocean", "cars", "superhero"}
    stroke_fill = (20, 28, 62) if cool_theme else (56, 26, 14)
    text_fill = (255, 251, 232) if cool_theme else (255, 246, 212)

    draw = ImageDraw.Draw(img)
    for lx, ly, line in line_positions:
        draw.text(
            (lx, ly),
            line,
            font=fnt,
            fill=text_fill,
            stroke_width=stroke_w,
            stroke_fill=stroke_fill,
        )

    # Тонкое декоративное украшение под заголовком обложки с чистым зазором от текста
    if not decor.mature:
        mid_x = w // 2
        orn_y = min(h - max(18, int(h * 0.024)), cur_y + max(16, int(h * 0.018)))
        orn_w = int(w * 0.14)
        gold_line = (248, 224, 152) if not cool_theme else (214, 232, 255)
        draw.line([(mid_x - orn_w, orn_y), (mid_x - 16, orn_y)], fill=gold_line, width=2)
        draw.line([(mid_x + 16, orn_y), (mid_x + orn_w, orn_y)], fill=gold_line, width=2)
        _draw_theme_accent(draw, mid_x, orn_y, max(6, int(w * 0.008)), decor.motifs, gold_line)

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


def _draw_chapter_header(
    draw: ImageDraw.ImageDraw,
    tx0: int,
    tx1: int,
    top_y: int,
    page_num: int,
    scene_title: str,
    decor: _BookThemeDecor,
    min_dim: int,
    *,
    max_title_lines: int = 2,
    title_scale: float = 0.028,
) -> int:
    """Единая шапка главы (eyebrow + заголовок + тематический разделитель). Возвращает `body_top`."""
    col_w = max(80, tx1 - tx0)
    clean_scene_title = _CHAPTER_PREFIX_RE.sub("", (scene_title or "").strip()).strip() or f"Глава {page_num}"
    eyebrow_fnt = _serif_font(max(13, int(min_dim * 0.0155)), bold=True)
    eyebrow = f"ГЛАВА {page_num}"
    esr = max(5, int(min_dim * 0.0055))
    eb_x = tx0 + esr * 2 + 6
    acc1 = decor.accent_primary
    acc2 = decor.accent_secondary
    draw.text((eb_x, top_y), eyebrow, font=eyebrow_fnt, fill=acc1)
    eb = draw.textbbox((eb_x, top_y), eyebrow, font=eyebrow_fnt)
    _draw_theme_accent(draw, tx0 + esr, (eb[1] + eb[3]) // 2 + 1, esr, decor.motifs, (acc1[0], acc1[1], acc1[2], 225))

    head_top = eb[3] + max(4, int(min_dim * 0.006))
    head_fs = max(20, int(min_dim * title_scale))
    head_fnt = _display_font(head_fs, font_key=decor.heading_font)
    head_lines = _wrap_lines(draw, clean_scene_title, head_fnt, col_w)[:max_title_lines]
    hlh = int(head_fs * 1.22)
    hy = head_top
    for hline in head_lines:
        draw.text((tx0, hy), hline, font=head_fnt, fill=decor.ink_heading)
        hy += hlh

    div_y = hy + max(14, int(min_dim * 0.015))
    draw.line([(tx0, div_y), (tx1, div_y)], fill=(acc2[0], acc2[1], acc2[2], 185), width=2)
    _draw_theme_accent(draw, tx0 + max(8, int(min_dim * 0.009)), div_y, max(5, int(min_dim * 0.005)), decor.motifs, (acc1[0], acc1[1], acc1[2], 220))
    return div_y + max(16, int(min_dim * 0.017))


def _draw_dropcap_box(
    draw: ImageDraw.ImageDraw,
    tx0: int,
    body_top: int,
    cap_box_sz: int,
    cap_char: str,
    decor: _BookThemeDecor,
) -> None:
    """Рисует буквицу под тему, стиль и возраст (с мягкой строчкой для фетра)."""
    cap_r = max(10, int(cap_box_sz * 0.24))
    acc1 = decor.accent_primary
    acc2 = decor.accent_secondary
    cfill = decor.dropcap_fill
    draw.rounded_rectangle(
        (tx0, body_top, tx0 + cap_box_sz, body_top + cap_box_sz),
        radius=cap_r,
        fill=(cfill[0], cfill[1], cfill[2], 242),
        outline=(acc1[0], acc1[1], acc1[2], 225),
        width=2,
    )
    if decor.stitch_border:
        _draw_stitched_rect(
            draw,
            (tx0 + 4, body_top + 4, tx0 + cap_box_sz - 4, body_top + cap_box_sz - 4),
            radius=max(6, cap_r - 4),
            color=(acc1[0], acc1[1], acc1[2], 195),
            width=1,
        )
    elif not decor.clean_modern_frame:
        draw.rounded_rectangle(
            (tx0 + 4, body_top + 4, tx0 + cap_box_sz - 4, body_top + cap_box_sz - 4),
            radius=max(6, cap_r - 4),
            outline=(acc2[0], acc2[1], acc2[2], 175),
            width=1,
        )
    cap_fnt = _display_font(int(cap_box_sz * 0.70), font_key=decor.heading_font)
    cb = draw.textbbox((0, 0), cap_char, font=cap_fnt)
    cw, ch = cb[2] - cb[0], cb[3] - cb[1]
    draw.text(
        (tx0 + (cap_box_sz - cw) // 2 - cb[0], body_top + (cap_box_sz - ch) // 2 - cb[1]),
        cap_char,
        font=cap_fnt,
        fill=decor.ink_heading,
    )


def _draw_bottom_ornament(
    draw: ImageDraw.ImageDraw,
    x0: int,
    x1: int,
    cy: int,
    max_y: int,
    min_dim: int,
    decor: _BookThemeDecor,
) -> None:
    if max_y - cy <= int(min_dim * 0.055):
        return
    orn_y = cy + int((max_y - cy) * 0.44)
    mid_x = (x0 + x1) // 2
    line_half = int((x1 - x0) * 0.15)
    acc1 = decor.accent_primary
    acc2 = decor.accent_secondary
    draw.line([(mid_x - line_half, orn_y), (mid_x - 22, orn_y)], fill=(acc2[0], acc2[1], acc2[2], 180), width=2)
    draw.line([(mid_x + 22, orn_y), (mid_x + line_half, orn_y)], fill=(acc2[0], acc2[1], acc2[2], 180), width=2)
    sr = max(7, int(min_dim * 0.008))
    _draw_theme_accent(draw, mid_x, orn_y, sr + 3, decor.motifs, (acc1[0], acc1[1], acc1[2], 215))
    if not decor.mature:
        _draw_theme_accent(draw, mid_x - 17, orn_y, sr - 1, decor.motifs, (acc1[0], acc1[1], acc1[2], 160))
        _draw_theme_accent(draw, mid_x + 17, orn_y, sr - 1, decor.motifs, (acc1[0], acc1[1], acc1[2], 160))


def _create_ambient_backdrop(
    src_img: Image.Image,
    target_w: int,
    target_h: int,
    *,
    decor: _BookThemeDecor | None = None,
    darken: float = 0.16,
    blur_div: int = 16,
) -> Image.Image:
    """Создаёт бесшовный атмосферный фон из краёв самой обложки/сцены вместо белых полей."""
    active_decor = decor or _resolve_book_decor()
    sw, sh = max(64, target_w // 4), max(64, target_h // 4)
    small = _cover_fit(src_img, sw, sh).convert("RGBA")
    small = small.filter(ImageFilter.GaussianBlur(radius=max(10, min(sw, sh) // max(6, blur_div))))
    if darken > 0:
        acc = active_decor.accent_primary
        shade_col = (
            max(10, int(acc[0] * 0.28)),
            max(10, int(acc[1] * 0.28)),
            max(14, int(acc[2] * 0.34)),
            max(0, min(220, int(round(255 * darken)))),
        )
        small = Image.alpha_composite(small, Image.new("RGBA", (sw, sh), shade_col))
    return small.resize((target_w, target_h), Image.Resampling.BILINEAR)


def _apply_feathered_text_veil(
    page: Image.Image,
    *,
    panel_box: tuple[int, int, int, int],
    decor: _BookThemeDecor,
    pad: int,
) -> None:
    """Мягко осветляет зону под текст поверх полноэкранной сцены: небо дышит, шрифт читается на 100%."""
    px0, py0, px1, py1 = panel_box
    pw, ph = max(8, px1 - px0), max(8, py1 - py0)
    sample = page.crop((px0, py0, px1, py1)).convert("L").resize((24, 24), Image.Resampling.BILINEAR)
    raw_luma = sample.tobytes()
    avg_luma = sum(raw_luma) / max(1, len(raw_luma))
    # Чем темнее фоновая иллюстрация за текстом, тем плотнее мягкая кисея (7:1+ контраст всегда)
    if avg_luma >= 218:
        peak_alpha = 165
    elif avg_luma >= 182:
        peak_alpha = 205
    else:
        peak_alpha = 232

    sw, sh_h = max(64, page.width // 4), max(64, page.height // 4)
    veil_mask = Image.new("L", (sw, sh_h), 0)
    expand_x = max(12, pad // 2)
    expand_y = max(10, pad // 3)
    mx0 = max(2, (px0 - expand_x) // 4)
    my0 = max(2, (py0 - expand_y) // 4)
    mx1 = min(sw - 2, (px1 + expand_x) // 4)
    my1 = min(sh_h - 2, (py1 + expand_y) // 4)
    ImageDraw.Draw(veil_mask).rounded_rectangle(
        (mx0, my0, mx1, my1),
        radius=max(10, int(min(pw, ph) * 0.045)),
        fill=peak_alpha,
    )
    blur_r = max(8, int(min(sw, sh_h) * 0.048))
    veil_mask = veil_mask.filter(ImageFilter.GaussianBlur(radius=blur_r))

    pb = decor.paper_base
    mist_rgb = (
        int(pb[0] * 0.45 + 255 * 0.55),
        int(pb[1] * 0.45 + 253 * 0.55),
        int(pb[2] * 0.45 + 248 * 0.55),
    )
    mist = Image.new("RGBA", (sw, sh_h), (mist_rgb[0], mist_rgb[1], mist_rgb[2], 0))
    mist.putalpha(veil_mask)
    page.alpha_composite(mist.resize(page.size, Image.Resampling.BILINEAR))


def _paste_feathered_top_band(
    page: Image.Image,
    art_img: Image.Image,
    *,
    band_h: int,
    fade_start_ratio: float = 0.72,
) -> None:
    """Накладывает верхнюю широкоформатную сцену от края до края с плавным растворением в бумагу внизу."""
    target_w = page.width
    bh = max(32, min(page.height, int(band_h)))
    fitted = _cover_fit(art_img, target_w, bh).convert("RGBA")
    fade_y0 = max(0, min(bh - 8, int(bh * fade_start_ratio)))
    span = max(1, bh - fade_y0)
    col_mask = Image.new("L", (1, bh), 255)
    for y in range(fade_y0, bh):
        t = (y - fade_y0) / span
        smooth = 3 * t * t - 2 * t * t * t
        col_mask.putpixel((0, y), max(0, min(255, int(round(255 * (1.0 - smooth))))))
    alpha = col_mask.resize((target_w, bh), Image.Resampling.NEAREST)
    page.paste(fitted, (0, 0), alpha)


def _draw_story_text_column(
    page: Image.Image,
    *,
    box: tuple[int, int, int, int],
    page_num: int,
    scene_title: str,
    text: str,
    decor: _BookThemeDecor,
    min_dim: int,
    max_title_lines: int = 2,
    title_scale: float = 0.028,
) -> None:
    """Единый рендер шапки, крупной читабельной типографики, буквицы и нижнего орнамента."""
    tx0, ty0, tx1, ty1 = box
    full_w = max(80, tx1 - tx0)
    draw = ImageDraw.Draw(page)
    body_top = _draw_chapter_header(
        draw,
        tx0,
        tx1,
        ty0,
        page_num,
        scene_title,
        decor,
        min_dim,
        max_title_lines=max_title_lines,
        title_scale=title_scale,
    )
    avail_h = max(80, ty1 - body_top)

    cap_char = ""
    chosen_fnt = None
    chosen_lines: list[str] = []
    chosen_lh = 24
    cap_box_sz = 48
    cap_gap = max(10, int(min_dim * 0.010))

    max_fs = int(min_dim * (0.032 if decor.toddler else 0.030))
    min_fs = int(min_dim * (0.017 if decor.toddler else 0.0155))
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

    if cap_char:
        _draw_dropcap_box(draw, tx0, body_top, cap_box_sz, cap_char, decor)
        cy = body_top
        for idx, line in enumerate(chosen_lines):
            lx = tx0 + cap_box_sz + cap_gap if idx < 2 else tx0
            if line:
                draw.text((lx, cy), line, font=chosen_fnt, fill=(46, 34, 28))
            cy += chosen_lh
        _draw_bottom_ornament(draw, tx0, tx1, cy, ty1, min_dim, decor)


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
    decor: _BookThemeDecor | None = None,
    native_format_cover: bool = False,
) -> Image.Image:
    active_decor = decor or _resolve_book_decor()
    layout = fmt.layout if fmt else "square"
    b_col = active_decor.accent_secondary if active_decor.clean_modern_frame else active_decor.accent_primary
    acc1 = active_decor.accent_primary
    acc2 = active_decor.accent_secondary

    # Новые ИИ-обложки уже содержат эффектную типографику без cover_clean -> бесшовный фон во всех форматах!
    if cover_clean_img is None:
        is_native_match = layout == "portrait" or native_format_cover
        if is_native_match:
            page = _create_ambient_backdrop(
                cover_img,
                target_w,
                target_h,
                decor=active_decor,
                darken=0.0,
            )
            if layout == "square" and abs(cover_img.width - cover_img.height) <= max(24, int(max(cover_img.width, cover_img.height) * 0.08)):
                return _cover_fit(cover_img, target_w, target_h).convert("RGB")
            fitted = _fit_uncropped(cover_img, target_w, target_h).convert("RGBA")
            fw, fh = fitted.size
            fx = (target_w - fw) // 2
            fy = (target_h - fh) // 2
            edge = max(16, min(56, int(min(fw, fh) * 0.032)))
            col_m = Image.new("L", (fw, fh), 255)
            # Плавное растворение узких оставшихся зазоров по вертикали (A4) или горизонтали/вертикали (3:2 / 1:1)
            for y in range(min(edge, fh // 4)):
                t = (y + 1) / edge
                smooth = 3 * t * t - 2 * t * t * t
                a = max(0, min(255, int(round(255 * smooth))))
                if fy > 2:
                    ImageDraw.Draw(col_m).line([(0, y), (fw - 1, y)], fill=a)
                    ImageDraw.Draw(col_m).line([(0, fh - 1 - y), (fw - 1, fh - 1 - y)], fill=a)
            if fx > 2:
                for x in range(min(edge, fw // 4)):
                    t = (x + 1) / edge
                    smooth = 3 * t * t - 2 * t * t * t
                    a = max(0, min(255, int(round(255 * smooth))))
                    ImageDraw.Draw(col_m).line([(x, 0), (x, fh - 1)], fill=a)
                    ImageDraw.Draw(col_m).line([(fw - 1 - x, 0), (fw - 1 - x, fh - 1)], fill=a)
            page.paste(fitted, (fx, fy), col_m)
            return page.convert("RGB")

        page = _create_ambient_backdrop(
            cover_img,
            target_w,
            target_h,
            decor=active_decor,
            darken=0.18,
        )

        if layout == "square":
            pad = max(24, int(min(target_w, target_h) * 0.036))
            _rounded_paste(
                page,
                cover_img,
                (pad, pad, target_w - pad, target_h - pad),
                radius=int(min(target_w, target_h) * 0.022),
                border_color=b_col,
                border_width=max(4, int(min(target_w, target_h) * 0.0038)),
                with_shadow=True,
                allow_crop=False,
                stitch_border=active_decor.stitch_border,
                stitch_color=acc1,
            )
            return page.convert("RGB")

        # Альбомный A4: слева целая книжная обложка 3:4, справа — полупрозрачное посвящение на атмосферном фоне
        pad = int(min(target_w, target_h) * 0.048)
        art_w = int((target_w - 3 * pad) * 0.54)
        art_box = _rounded_paste(
            page,
            cover_img,
            (pad, pad, pad + art_w, target_h - pad),
            radius=int(pad * 0.35),
            border_color=b_col,
            border_width=4,
            with_shadow=True,
            allow_crop=False,
            stitch_border=active_decor.stitch_border,
            stitch_color=acc1,
        )
        cx0 = art_box[2] + int(pad * 0.72)
        cy0 = art_box[1] + int(pad * 0.4)
        cx1 = target_w - pad
        cy1 = art_box[3] - int(pad * 0.4)
        _apply_feathered_text_veil(page, panel_box=(cx0, cy0, cx1, cy1), decor=active_decor, pad=pad)

        draw = ImageDraw.Draw(page)
        in_p = int(pad * 0.65)
        tx0, tx1 = cx0 + in_p, cx1 - in_p
        ty0, ty1 = cy0 + in_p, cy1 - in_p
        cw, ch = max(120, tx1 - tx0), max(120, ty1 - ty0)
        cx_mid = (tx0 + tx1) // 2

        kicker_fnt = _serif_font(max(16, int(min(cw, ch) * 0.030)), bold=True)
        kicker = "ПЕРСОНАЛЬНАЯ КНИГА-СКАЗКА"
        kb = draw.textbbox((0, 0), kicker, font=kicker_fnt)
        ky = ty0 + int(ch * 0.14)
        draw.text((cx_mid - (kb[2] - kb[0]) // 2, ky), kicker, font=kicker_fnt, fill=acc1)

        hero_line = f"Для тебя, {hero_name}!" if hero_name else "Волшебное издание"
        hf, h_lines, h_lh = _fit_text_block(
            draw,
            hero_line,
            (tx0, ky + int(ch * 0.10), tx1, ty0 + int(ch * 0.48)),
            max_font=max(34, int(min(target_w, target_h) * 0.052)),
            min_font=22,
            font_factory=lambda s: _display_font(s, font_key=active_decor.heading_font),
            line_mult=1.22,
        )
        hy = ky + int(ch * 0.12)
        for line in h_lines[:2]:
            lb = draw.textbbox((0, 0), line, font=hf)
            draw.text((cx_mid - (lb[2] - lb[0]) // 2, hy), line, font=hf, fill=active_decor.ink_heading)
            hy += h_lh

        div_y = hy + int(ch * 0.06)
        div_half = int(cw * 0.28)
        draw.line([(cx_mid - div_half, div_y), (cx_mid - 16, div_y)], fill=(acc2[0], acc2[1], acc2[2], 210), width=2)
        draw.line([(cx_mid + 16, div_y), (cx_mid + div_half, div_y)], fill=(acc2[0], acc2[1], acc2[2], 210), width=2)
        _draw_theme_accent(draw, cx_mid, div_y, max(6, int(min(cw, ch) * 0.015)), active_decor.motifs, (acc1[0], acc1[1], acc1[2], 235))

        if moral:
            mbox = (tx0, div_y + int(ch * 0.08), tx1, ty1 - int(ch * 0.06))
            mf, mlines, mlh = _fit_text_block(
                draw,
                f"«{moral}»",
                mbox,
                max_font=max(20, int(min(target_w, target_h) * 0.025)),
                min_font=13,
                font_factory=lambda s: _serif_font(s, italic=True),
                line_mult=1.36,
            )
            max_fit = max(1, (mbox[3] - mbox[1]) // max(1, mlh))
            my = mbox[1] + max(0, (mbox[3] - mbox[1] - len(mlines[:max_fit]) * mlh) // 4)
            for line in mlines[:max_fit]:
                lb = draw.textbbox((0, 0), line, font=mf)
                draw.text((cx_mid - (lb[2] - lb[0]) // 2, my), line, font=mf, fill=active_decor.ink_heading)
                my += mlh
        return page.convert("RGB")

    # Обратная совместимость для старых книг с отдельной cover_clean
    palette_src = cover_clean_img or cover_img
    if layout == "square":
        page = _create_storybook_page_canvas(target_w, target_h, cover_img, seed=0, decor=active_decor)
        pad = max(24, int(min(target_w, target_h) * 0.028))
        _rounded_paste(
            page,
            cover_img,
            (pad, pad, target_w - pad, target_h - pad),
            radius=int(min(target_w, target_h) * 0.024),
            border_color=b_col,
            border_width=max(5, int(min(target_w, target_h) * 0.0045)),
            allow_crop=False,
            stitch_border=active_decor.stitch_border,
            stitch_color=active_decor.accent_primary,
        )
        return page.convert("RGB")

    page = _create_storybook_page_canvas(target_w, target_h, palette_src, seed=0, decor=active_decor)
    if title:
        pad = int(min(target_w, target_h) * 0.055)
        if layout == "landscape":
            side = min(target_h - 2 * pad, int(target_w * 0.56))
            art_y = (target_h - side) // 2
            art_box = _rounded_paste(
                page,
                cover_clean_img,
                (pad, art_y, pad + side, art_y + side),
                radius=int(pad * 0.36),
                border_color=b_col,
                border_width=5,
                allow_crop=False,
                stitch_border=active_decor.stitch_border,
                stitch_color=active_decor.accent_primary,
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
                border_color=b_col,
                border_width=5,
                allow_crop=False,
                stitch_border=active_decor.stitch_border,
                stitch_color=active_decor.accent_primary,
            )
            tx0 = pad + int(target_w * 0.03)
            tx1 = target_w - pad - int(target_w * 0.03)
            ty0 = art_box[3] + int(pad * 0.45)
            ty1 = target_h - pad

        draw = ImageDraw.Draw(page)
        cw = max(120, tx1 - tx0)
        ch = max(120, ty1 - ty0)
        cx_mid = (tx0 + tx1) // 2
        acc1 = active_decor.accent_primary
        acc2 = active_decor.accent_secondary

        kicker_fnt = _serif_font(max(16, int(min(cw, ch) * 0.032)), bold=True)
        kicker = "ПЕРСОНАЛЬНАЯ КНИГА-СКАЗКА"
        kb = draw.textbbox((0, 0), kicker, font=kicker_fnt)
        kw = kb[2] - kb[0]
        ky = ty0 + int(ch * 0.05)
        draw.text((cx_mid - kw // 2, ky), kicker, font=kicker_fnt, fill=acc1)
        ksr = max(5, int(min(cw, ch) * 0.012))
        kcy = ky + (kb[3] - kb[1]) // 2 + 2
        _draw_theme_accent(draw, cx_mid - kw // 2 - ksr * 3, kcy, ksr, active_decor.motifs, (acc1[0], acc1[1], acc1[2], 225))
        _draw_theme_accent(draw, cx_mid + kw // 2 + ksr * 3, kcy, ksr, active_decor.motifs, (acc1[0], acc1[1], acc1[2], 225))

        tbox = (tx0, ky + int(ch * 0.09), tx1, ty0 + int(ch * 0.58))
        tf, tlines, tlh = _fit_text_block(
            draw,
            title,
            tbox,
            max_font=max(38, int(min(target_w, target_h) * 0.060)),
            min_font=24,
            font_factory=lambda s: _display_font(s, font_key=active_decor.heading_font),
            line_mult=1.22,
        )
        cy = tbox[1] + max(0, (tbox[3] - tbox[1] - len(tlines) * tlh) // 2)
        for line in tlines:
            lb = draw.textbbox((0, 0), line, font=tf)
            draw.text((cx_mid - (lb[2] - lb[0]) // 2, cy), line, font=tf, fill=active_decor.ink_heading)
            cy += tlh

        del hero_name
        div_y = tbox[3] + int(ch * 0.04)
        div_half = int(cw * 0.28)
        draw.line([(cx_mid - div_half, div_y), (cx_mid - 16, div_y)], fill=(acc2[0], acc2[1], acc2[2], 205), width=2)
        draw.line([(cx_mid + 16, div_y), (cx_mid + div_half, div_y)], fill=(acc2[0], acc2[1], acc2[2], 205), width=2)
        _draw_theme_accent(draw, cx_mid, div_y, max(6, int(min(cw, ch) * 0.015)), active_decor.motifs, (acc1[0], acc1[1], acc1[2], 230))

        if moral:
            mbox = (tx0 + int(cw * 0.04), div_y + int(ch * 0.07), tx1 - int(cw * 0.04), ty1 - int(ch * 0.04))
            mf, mlines, mlh = _fit_text_block(
                draw,
                f"«{moral}»",
                mbox,
                max_font=max(20, int(min(target_w, target_h) * 0.024)),
                min_font=13,
                font_factory=lambda s: _serif_font(s, italic=True),
            )
            max_fit = max(1, (mbox[3] - mbox[1]) // max(1, mlh))
            mlines_vis = mlines[:max_fit]
            my = mbox[1] + max(0, (mbox[3] - mbox[1] - len(mlines_vis) * mlh) // 3)
            for line in mlines_vis:
                lb = draw.textbbox((0, 0), line, font=mf)
                draw.text((cx_mid - (lb[2] - lb[0]) // 2, my), line, font=mf, fill=acc1)
                my += mlh
        return page.convert("RGB")

    # Старые книги без cover_clean: показываем целиком 1:1 без срезки краёв и заголовка
    pad = int(min(target_w, target_h) * 0.048)
    _rounded_paste(
        page,
        cover_img,
        (pad, pad, target_w - pad, target_h - pad),
        radius=int(min(target_w, target_h) * 0.028),
        border_color=b_col,
        border_width=5,
        allow_crop=False,
        stitch_border=active_decor.stitch_border,
        stitch_color=active_decor.accent_primary,
    )
    return page.convert("RGB")


def _render_outro_qr_page(
    *,
    title: str,
    hero_name: str,
    moral: str,
    cover_img: Image.Image,
    target_w: int,
    target_h: int,
    qr_url: str,
    page_num: int = 12,
    cover_clean_img: Image.Image | None = None,
    medallion_img: Image.Image | None = None,
    decor: _BookThemeDecor | None = None,
    link_rects_out: list[tuple[int, int, int, int]] | None = None,
) -> Image.Image:
    """Финальная 12-я страница книги: памятное посвящение, крупный QR для песни и витрина в стиле книги."""
    active_decor = decor or _resolve_book_decor()
    art_src = cover_clean_img or cover_img
    page = _create_storybook_page_canvas(target_w, target_h, art_src, seed=12, decor=active_decor)
    min_dim = min(target_w, target_h)
    pad = int(min_dim * 0.058)
    is_landscape = target_w > int(target_h * 1.12)
    acc1 = active_decor.accent_primary
    acc2 = active_decor.accent_secondary

    # 1. Круглый памятный медальон: берём чистую сцену 1-й главы или нижнюю портретную часть обложки без среза букв заголовка
    med_src = medallion_img or cover_clean_img
    if med_src is None:
        med_src = cover_img.crop((0, int(cover_img.height * 0.36), cover_img.width, int(cover_img.height * 0.94)))
    med_d = int(min_dim * (0.24 if is_landscape else 0.18))
    if is_landscape:
        med_cx = pad + int((target_w - 2 * pad) * 0.21)
        med_top = int(target_h * 0.11)
    else:
        med_cx = target_w // 2
        med_top = int(target_h * 0.065)
    med_x = med_cx - med_d // 2

    vign = _circular_vignette(med_src, med_d)
    sh = Image.new("RGBA", page.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse(
        (med_x + 4, med_top + 6, med_x + med_d + 4, med_top + med_d + 6),
        fill=(62, 42, 24, 48),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=10))
    page = Image.alpha_composite(page, sh)
    page.paste(vign, (med_x, med_top), vign)

    draw = ImageDraw.Draw(page)
    ring_pad = max(7, med_d // 26)
    draw.ellipse((med_x - 2, med_top - 2, med_x + med_d + 2, med_top + med_d + 2), outline=(255, 250, 240), width=4)
    draw.ellipse((med_x - ring_pad, med_top - ring_pad, med_x + med_d + ring_pad, med_top + med_d + ring_pad), outline=(acc1[0], acc1[1], acc1[2], 215), width=2)
    med_cy = med_top + med_d // 2
    sr = max(7, min_dim // 130)
    if not active_decor.mature:
        for sx, sy in (
            (med_x - ring_pad - sr * 2, med_cy),
            (med_x + med_d + ring_pad + sr * 2, med_cy),
            (med_cx, med_top - ring_pad - sr - 4),
        ):
            _draw_theme_accent(draw, sx, sy, sr, active_decor.motifs, (acc1[0], acc1[1], acc1[2], 225))

    # 2. Текст посвящения и тёплый финал
    if is_landscape:
        left_x0 = pad
        left_x1 = pad + int((target_w - 2 * pad) * 0.42)
        ded_y = med_top + med_d + int(target_h * 0.045)
        ded_w = left_x1 - left_x0
        k_fnt = _serif_font(max(16, int(min_dim * 0.021)), italic=True)
        k_txt = f"Эта сказка — о тебе, {hero_name}!"
        for kl in _wrap_lines(draw, k_txt, k_fnt, ded_w)[:2]:
            kb = draw.textbbox((0, 0), kl, font=k_fnt)
            draw.text((med_cx - (kb[2] - kb[0]) // 2, ded_y), kl, font=k_fnt, fill=acc1)
            ded_y += int(max(16, int(min_dim * 0.021)) * 1.32)

        t_box = (left_x0 + 8, ded_y + 10, left_x1 - 8, int(target_h * 0.67))
        t_fnt, t_lines, t_lh = _fit_text_block(
            draw,
            title,
            t_box,
            max_font=int(min_dim * 0.042),
            min_font=22,
            font_factory=lambda s: _display_font(s, font_key=active_decor.heading_font),
            line_mult=1.2,
        )
        cy = t_box[1] + max(0, (t_box[3] - t_box[1] - len(t_lines) * t_lh) // 2)
        for line in t_lines:
            lb = draw.textbbox((0, 0), line, font=t_fnt)
            draw.text((med_cx - (lb[2] - lb[0]) // 2, cy), line, font=t_fnt, fill=active_decor.ink_heading)
            cy += t_lh

        m_box = (left_x0 + 8, int(target_h * 0.70), left_x1 - 8, int(target_h * 0.89))
        m_fnt, m_lines, m_lh = _fit_text_block(
            draw,
            f"«{moral}»",
            m_box,
            max_font=int(min_dim * 0.022),
            min_font=12,
            font_factory=lambda s: _serif_font(s, italic=True),
            line_mult=1.32,
        )
        max_m = max(1, (m_box[3] - m_box[1]) // max(1, m_lh))
        vis_m = m_lines[:max_m]
        cy = m_box[1] + max(0, (m_box[3] - m_box[1] - len(vis_m) * m_lh) // 2)
        for line in vis_m:
            lb = draw.textbbox((0, 0), line, font=m_fnt)
            draw.text((med_cx - (lb[2] - lb[0]) // 2, cy), line, font=m_fnt, fill=acc1)
            cy += m_lh

        card_box = (left_x1 + int(pad * 0.6), pad, target_w - pad, target_h - int(target_h * 0.115))
    else:
        ded_y = med_top + med_d + int(target_h * 0.024)
        center_w = target_w - 2 * pad
        k_fnt = _serif_font(max(17, int(min_dim * 0.022)), italic=True)
        k_txt = f"Эта сказка — о тебе, {hero_name}!"
        kb = draw.textbbox((0, 0), k_txt, font=k_fnt)
        draw.text((med_cx - (kb[2] - kb[0]) // 2, ded_y), k_txt, font=k_fnt, fill=acc1)

        t_box = (pad + 16, ded_y + int(target_h * 0.036), target_w - pad - 16, int(target_h * 0.435))
        t_fnt, t_lines, t_lh = _fit_text_block(
            draw,
            title,
            t_box,
            max_font=int(min_dim * 0.044),
            min_font=22,
            font_factory=lambda s: _display_font(s, font_key=active_decor.heading_font),
            line_mult=1.20,
        )
        cy = t_box[1] + max(0, (t_box[3] - t_box[1] - len(t_lines) * t_lh) // 2)
        for line in t_lines[:3]:
            lb = draw.textbbox((0, 0), line, font=t_fnt)
            draw.text((med_cx - (lb[2] - lb[0]) // 2, cy), line, font=t_fnt, fill=active_decor.ink_heading)
            cy += t_lh

        m_box = (pad + int(center_w * 0.08), int(target_h * 0.44), target_w - pad - int(center_w * 0.08), int(target_h * 0.56))
        m_fnt, m_lines, m_lh = _fit_text_block(
            draw,
            f"«{moral}»",
            m_box,
            max_font=int(min_dim * 0.021),
            min_font=12,
            font_factory=lambda s: _serif_font(s, italic=True),
            line_mult=1.30,
        )
        max_m = max(1, (m_box[3] - m_box[1]) // max(1, m_lh))
        vis_m = m_lines[:max_m]
        cy = m_box[1] + max(0, (m_box[3] - m_box[1] - len(vis_m) * m_lh) // 2)
        for line in vis_m:
            lb = draw.textbbox((0, 0), line, font=m_fnt)
            draw.text((med_cx - (lb[2] - lb[0]) // 2, cy), line, font=m_fnt, fill=acc1)
            cy += m_lh

        card_box = (pad, int(target_h * 0.575), target_w - pad, target_h - int(target_h * 0.110))

    # 3. Парадная карточка QR и возможностей сервиса СоздайПесню.ру
    cx0, cy0, cx1, cy1 = card_box
    card_r = int(min_dim * 0.026)
    draw.rounded_rectangle(
        (cx0, cy0, cx1, cy1),
        radius=card_r,
        fill=(255, 253, 249, 244),
        outline=(acc1[0], acc1[1], acc1[2], 210),
        width=3,
    )
    if active_decor.stitch_border:
        _draw_stitched_rect(
            draw,
            (cx0 + 8, cy0 + 8, cx1 - 8, cy1 - 8),
            radius=max(8, card_r - 8),
            color=(acc1[0], acc1[1], acc1[2], 195),
            width=2,
        )
    elif not active_decor.clean_modern_frame:
        draw.rounded_rectangle(
            (cx0 + 6, cy0 + 6, cx1 - 6, cy1 - 6),
            radius=max(8, int(min_dim * 0.022)),
            outline=(acc2[0], acc2[1], acc2[2], 155),
            width=1,
        )

    in_pad = max(18, int(min_dim * 0.024))
    card_w = cx1 - cx0 - 2 * in_pad
    card_h = cy1 - cy0 - 2 * in_pad
    qr_target = qr_url or "https://sozdaipesnu.ru"

    if is_landscape:
        qr_sz = min(int(card_h * 0.34), int(card_w * 0.46), 310)
        qr_img = _make_qr_image(qr_target, qr_sz)
        qx = cx0 + (cx1 - cx0 - qr_sz) // 2
        qy = cy0 + in_pad
        draw.rounded_rectangle((qx - 8, qy - 8, qx + qr_sz + 8, qy + qr_sz + 8), radius=12, fill=(255, 255, 255), outline=acc2, width=2)
        page.paste(qr_img, (qx, qy))
        txt_box = (cx0 + in_pad, qy + qr_sz + int(in_pad * 0.9), cx1 - in_pad, cy1 - in_pad)
    else:
        qr_sz = min(int(card_h * 0.62), int(card_w * 0.35), 350)
        qr_img = _make_qr_image(qr_target, qr_sz)
        qx = cx0 + in_pad + 6
        qy = cy0 + (cy1 - cy0 - qr_sz) // 2
        draw.rounded_rectangle((qx - 8, qy - 8, qx + qr_sz + 8, qy + qr_sz + 8), radius=12, fill=(255, 255, 255), outline=acc2, width=2)
        page.paste(qr_img, (qx, qy))
        txt_box = (qx + qr_sz + int(in_pad * 1.15), cy0 + in_pad, cx1 - in_pad, cy1 - in_pad)

    tx0, ty0, tx1, ty1 = txt_box
    tw = max(120, tx1 - tx0)

    btn_h = max(44, int(min_dim * 0.042))
    btn_gap = max(10, int(min_dim * 0.011))
    btn_area_h = btn_h + btn_gap
    text_y1 = max(ty0 + 80, ty1 - btn_area_h)

    q_head_fnt = _display_font(max(20, int(min_dim * 0.026)), font_key=active_decor.heading_font)
    q_head_lines = _wrap_lines(draw, "Песня или колыбельная к этой сказке!", q_head_fnt, tw)[:2]
    q_hh = int(max(20, int(min_dim * 0.026)) * 1.22)
    head_gap = max(6, int(min_dim * 0.007))
    showcase = (
        "Наведите камеру на QR-код или нажмите на кнопку ниже (если смотрите с экрана) — "
        "описание сказки уже подставлено, а 1 полная песня к этой книге для вас бесплатна:\n"
        "• Песня с именем героя и 2 варианта звучания за 3–5 минут\n"
        "• Другие сказки по фото, именные песни и открытки — на sozdaipesnu.ru"
    )
    body_avail_box = (tx0, ty0 + len(q_head_lines) * q_hh + head_gap, tx1, text_y1)
    bf, blines, blh = _fit_text_block(
        draw,
        showcase,
        body_avail_box,
        max_font=max(18, int(min_dim * 0.0215)),
        min_font=11,
        font_factory=lambda s: _serif_font(s),
        line_mult=1.30,
    )
    max_body_lines = max(1, (text_y1 - body_avail_box[1]) // max(1, blh))
    vis_blines = blines[:max_body_lines]
    total_text_h = len(q_head_lines) * q_hh + head_gap + len(vis_blines) * blh
    total_block_h = total_text_h + btn_gap + btn_h
    cury = ty0 + max(0, (ty1 - ty0 - total_block_h) // 2)
    for hl in q_head_lines:
        draw.text((tx0, cury), hl, font=q_head_fnt, fill=active_decor.ink_heading)
        cury += q_hh
    cury += head_gap
    for bl in vis_blines:
        col = (64, 42, 24) if bl.startswith("•") else (92, 66, 44)
        draw.text((tx0, cury), bl, font=bf, fill=col)
        cury += blh

    btn_y0 = min(ty1 - btn_h, cury + btn_gap)
    btn_y1 = btn_y0 + btn_h
    btn_label = "Открыть на сайте и создать песню бесплатно  ›"
    btn_fnt_size = max(14, int(min_dim * 0.0175))
    btn_fnt = _serif_font(btn_fnt_size)
    while btn_fnt_size > 11:
        bb_probe = draw.textbbox((0, 0), btn_label, font=btn_fnt)
        if (bb_probe[2] - bb_probe[0]) <= max(100, tw - 28):
            break
        btn_fnt_size -= 1
        btn_fnt = _serif_font(btn_fnt_size)
    bb = draw.textbbox((0, 0), btn_label, font=btn_fnt)
    btn_tw = bb[2] - bb[0]
    btn_th = bb[3] - bb[1]
    btn_w = min(tw, max(btn_tw + 38, int(tw * 0.78)))
    bx0 = tx0 + ((tw - btn_w) // 2 if is_landscape else 0)
    bx1 = bx0 + btn_w
    draw.rounded_rectangle(
        (bx0, btn_y0, bx1, btn_y1),
        radius=max(10, btn_h // 2),
        fill=(acc1[0], acc1[1], acc1[2], 255),
        outline=(acc2[0], acc2[1], acc2[2], 230),
        width=2,
    )
    draw.text(
        (bx0 + (btn_w - btn_tw) // 2 - bb[0], btn_y0 + (btn_h - btn_th) // 2 - bb[1]),
        btn_label,
        font=btn_fnt,
        fill=(255, 253, 248),
    )

    if link_rects_out is not None:
        link_rects_out.append((qx - 8, qy - 8, qx + qr_sz + 8, qy + qr_sz + 8))
        link_rects_out.append((bx0, btn_y0, bx1, btn_y1))

    foot_fnt = _serif_font(max(13, int(min_dim * 0.0155)))
    foot = f"Подарочное семейное издание  ·  sozdaipesnu.ru  ·  {datetime.now().year}"
    fb = draw.textbbox((0, 0), foot, font=foot_fnt)
    draw.text((target_w // 2 - (fb[2] - fb[0]) // 2, target_h - int(target_h * 0.068)), foot, font=foot_fnt, fill=acc1)
    _draw_page_medallion(draw, target_w, target_h, page_num, decor=active_decor)
    return page.convert("RGB")


def _draw_page_medallion(
    draw: ImageDraw.ImageDraw,
    target_w: int,
    target_h: int,
    page_num: int,
    *,
    decor: _BookThemeDecor | None = None,
    cx_override: int | None = None,
) -> None:
    """Классический книжный фолиант-номер по центру нижнего поля (или колонки на развороте)."""
    bottom_y = target_h - int(min(target_w, target_h) * 0.028)
    cx = int(cx_override) if cx_override is not None else (target_w // 2)
    nf = _serif_font(max(15, int(min(target_w, target_h) * 0.018)), italic=True)
    num_s = f"—  {page_num}  —"
    nb = draw.textbbox((0, 0), num_s, font=nf)
    col = decor.accent_primary if decor else (152, 108, 42)
    draw.text(
        (cx - (nb[2] - nb[0]) // 2, bottom_y - (nb[3] - nb[1]) // 2),
        num_s,
        font=nf,
        fill=col,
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
    decor: _BookThemeDecor | None = None,
) -> Image.Image:
    del qr_url
    active_decor = decor or _resolve_book_decor()
    pad = int(min(target_w, target_h) * 0.056)
    min_dim = min(target_w, target_h)
    bottom_folio_space = int(pad * 0.30)
    mirror = (page_num % 2 == 0)
    is_wide = art_img.width > int(art_img.height * 1.18)

    # Новые широкоформатные иллюстрации 3:2 -> бесшовный разворот без белых полей!
    if is_wide:
        if fmt.layout == "landscape":
            page = _cover_fit(art_img, target_w, target_h).convert("RGBA")
            side_x0 = pad if mirror else int(target_w * 0.565)
            side_x1 = int(target_w * 0.435) if mirror else target_w - pad
            panel_box = (side_x0, pad, side_x1, target_h - pad - bottom_folio_space)
            _apply_feathered_text_veil(page, panel_box=panel_box, decor=active_decor, pad=pad)
            in_pad = int(min_dim * 0.018)
            _draw_story_text_column(
                page,
                box=(panel_box[0] + in_pad, panel_box[1] + in_pad, panel_box[2] - in_pad, panel_box[3] - in_pad),
                page_num=page_num,
                scene_title=scene_title,
                text=text,
                decor=active_decor,
                min_dim=min_dim,
            )
            _draw_page_medallion(
                ImageDraw.Draw(page),
                target_w,
                target_h,
                page_num + 1,
                decor=active_decor,
                cx_override=(panel_box[0] + panel_box[2]) // 2,
            )
            return page.convert("RGB")

        # Книга А4 (portrait) и Квадрат 21×21: чистая бумага без боковых швов + верхняя сцена с плавным переходом
        page = _create_storybook_page_canvas(
            target_w, target_h, art_img, seed=page_num * 13, decor=active_decor, border_decor=False
        )
        band_ratio = 0.52 if fmt.layout == "portrait" else 0.56
        band_h = int(target_h * band_ratio)
        _paste_feathered_top_band(page, art_img, band_h=band_h, fade_start_ratio=0.80)

        text_top = band_h - int(band_h * 0.025)
        panel_box = (
            pad + int(target_w * 0.015),
            text_top,
            target_w - pad - int(target_w * 0.015),
            target_h - pad - bottom_folio_space,
        )
        _apply_feathered_text_veil(page, panel_box=panel_box, decor=active_decor, pad=int(pad * 0.85))
        in_pad = int(min_dim * 0.016)
        _draw_story_text_column(
            page,
            box=(panel_box[0] + in_pad, panel_box[1] + in_pad, panel_box[2] - in_pad, panel_box[3] - in_pad),
            page_num=page_num,
            scene_title=scene_title,
            text=text,
            decor=active_decor,
            min_dim=min_dim,
            title_scale=0.0265 if fmt.layout == "square" else 0.028,
        )
        # Деликатные нижние уголки только в нижней текстовой зоне (не залезают в верхний арт!)
        margin = int(min_dim * 0.032)
        f_len = max(46, int(min_dim * 0.058))
        corner_col = (active_decor.accent_primary[0], active_decor.accent_primary[1], active_decor.accent_primary[2], 185)
        c_layer = Image.new("RGBA", page.size, (0, 0, 0, 0))
        cdraw = ImageDraw.Draw(c_layer)
        _draw_theme_corner(cdraw, margin, target_h - margin, 1, -1, f_len, active_decor, corner_col)
        _draw_theme_corner(cdraw, target_w - margin, target_h - margin, -1, -1, f_len, active_decor, corner_col)
        page.alpha_composite(c_layer)
        _draw_page_medallion(ImageDraw.Draw(page), target_w, target_h, page_num + 1, decor=active_decor)
        return page.convert("RGB")

    # Обратная совместимость для 1:1 квадратных иллюстраций (старые книги и 1:1 тесты)
    page = _create_storybook_page_canvas(target_w, target_h, art_img, seed=page_num * 13, decor=active_decor)
    b_col = active_decor.accent_secondary if not active_decor.clean_modern_frame else active_decor.accent_primary

    if fmt.layout == "landscape":
        # Альбом А4: зеркальное чередование разворотов (нечётные — картинка слева, чётные — справа)
        art_side = min(target_h - 2 * pad, int((target_w - 3 * pad) * 0.61))
        art_y = (target_h - art_side) // 2
        if mirror:
            art_bounds = (target_w - pad - art_side, art_y, target_w - pad, art_y + art_side)
        else:
            art_bounds = (pad, art_y, pad + art_side, art_y + art_side)
        art_box = _rounded_paste(
            page,
            art_img,
            art_bounds,
            radius=int(pad * 0.42),
            border_color=b_col,
            allow_crop=False,
            stitch_border=active_decor.stitch_border,
            stitch_color=active_decor.accent_primary,
        )
        if mirror:
            panel_box = (
                pad,
                art_y + max(0, int(pad * 0.15)),
                art_box[0] - int(pad * 0.65),
                target_h - pad - bottom_folio_space,
            )
        else:
            panel_box = (
                art_box[2] + int(pad * 0.65),
                art_y + max(0, int(pad * 0.15)),
                target_w - pad,
                target_h - pad - bottom_folio_space,
            )
    elif fmt.layout == "square":
        # Квадрат 21×21: нечётные главы — арт слева-вверху, чётные — справа-вверху; единый L-поток текста!
        art_ratio = 0.52 if active_decor.toddler else 0.49
        art_side = min(target_w - 2 * pad, int(target_h * art_ratio))
        if mirror:
            art_bounds = (target_w - pad - art_side, pad, target_w - pad, pad + art_side)
        else:
            art_bounds = (pad, pad, pad + art_side, pad + art_side)
        art_box = _rounded_paste(
            page,
            art_img,
            art_bounds,
            radius=int(pad * 0.38),
            border_color=b_col,
            allow_crop=False,
            stitch_border=active_decor.stitch_border,
            stitch_color=active_decor.accent_primary,
        )
        col_gap = int(pad * 0.46)
        side_margin_x = int(target_w * 0.015)
        fx0 = pad + side_margin_x
        fx1 = target_w - pad - side_margin_x
        if mirror:
            sx0 = fx0
            sx1 = art_box[0] - col_gap
        else:
            sx0 = art_box[2] + col_gap
            sx1 = fx1
        y_switch = art_box[3] + int(pad * 0.30)
        ty1 = target_h - pad - bottom_folio_space

        # Единая бесшовная L-подложка
        sw, sh_h = max(64, page.width // 4), max(64, page.height // 4)
        l_mask = Image.new("L", (sw, sh_h), 0)
        md = ImageDraw.Draw(l_mask)
        if mirror:
            md.rounded_rectangle(
                (pad // 4, pad // 4, (sx1 + 16) // 4, (y_switch + 12) // 4),
                radius=max(6, int(pad * 0.11)),
                fill=172,
            )
        else:
            md.rounded_rectangle(
                ((sx0 - 16) // 4, pad // 4, (target_w - pad) // 4, (y_switch + 12) // 4),
                radius=max(6, int(pad * 0.11)),
                fill=172,
            )
        md.rounded_rectangle(
            (pad // 4, (y_switch - 10) // 4, (target_w - pad) // 4, (ty1 + 12) // 4),
            radius=max(6, int(pad * 0.11)),
            fill=172,
        )
        l_mask = l_mask.filter(ImageFilter.GaussianBlur(radius=max(3, int(pad * 0.065))))
        glow = Image.new("RGBA", (sw, sh_h), (255, 253, 248, 0))
        glow.putalpha(l_mask)
        page.alpha_composite(glow.resize(page.size, Image.Resampling.BILINEAR))
        draw = ImageDraw.Draw(page)

        inner_y = max(8, int(min_dim * 0.010))
        side_w = max(140, sx1 - sx0)
        full_w = max(240, fx1 - fx0)
        body_top = _draw_chapter_header(
            draw,
            sx0,
            sx1,
            pad + inner_y,
            page_num,
            scene_title,
            active_decor,
            min_dim,
            max_title_lines=3,
            title_scale=0.0255,
        )
        body_bot = ty1 - inner_y
        avail_h = max(80, body_bot - body_top)

        cap_char = ""
        chosen_fnt = None
        chosen_lines_l: list[tuple[str, bool]] = []
        chosen_lh = 24
        cap_box_sz = 48
        cap_gap = max(10, int(min_dim * 0.010))

        max_fs = int(min_dim * (0.031 if active_decor.toddler else 0.0295))
        min_fs = int(min_dim * (0.017 if active_decor.toddler else 0.0155))
        for size in range(max_fs, min_fs - 1, -2):
            fnt = _serif_font(size)
            lh = int(size * 1.46)
            c_sz = max(40, int(lh * 2.02))
            right_line_count = max(2, (y_switch - body_top + lh - 1) // lh) if y_switch > body_top else 0
            drop_w = max(60, side_w - c_sz - cap_gap)
            cap_c, l_lines = _wrap_lines_l_flow(
                draw,
                text,
                fnt,
                drop_width=drop_w,
                right_width=side_w,
                full_width=full_w,
                right_line_count=right_line_count,
            )
            drop_fit = all(draw.textbbox((0, 0), ln, font=fnt)[2] <= drop_w for ln, _ in l_lines[:2])
            if drop_fit and len(l_lines) * lh <= avail_h:
                cap_char, chosen_fnt, chosen_lines_l, chosen_lh, cap_box_sz = cap_c, fnt, l_lines, lh, c_sz
                break

        if chosen_fnt is None:
            fnt = _serif_font(min_fs)
            chosen_lh = int(min_fs * 1.38)
            cap_box_sz = max(36, int(chosen_lh * 1.95))
            right_line_count = max(2, (y_switch - body_top + chosen_lh - 1) // chosen_lh) if y_switch > body_top else 0
            cap_char, chosen_lines_l = _wrap_lines_l_flow(
                draw,
                text,
                fnt,
                drop_width=max(60, side_w - cap_box_sz - cap_gap),
                right_width=side_w,
                full_width=full_w,
                right_line_count=right_line_count,
            )
            chosen_fnt = fnt
            chosen_lines_l = chosen_lines_l[: max(1, avail_h // chosen_lh)]

        if cap_char:
            _draw_dropcap_box(draw, sx0, body_top, cap_box_sz, cap_char, active_decor)
            cy = body_top
            for idx, (line, in_side) in enumerate(chosen_lines_l):
                lx = (sx0 + (cap_box_sz + cap_gap if idx < 2 else 0)) if in_side else fx0
                if line:
                    draw.text((lx, cy), line, font=chosen_fnt, fill=(46, 34, 28))
                cy += chosen_lh
            _draw_bottom_ornament(draw, fx0, fx1, cy, ty1, min_dim, active_decor)

        _draw_page_medallion(draw, target_w, target_h, page_num + 1, decor=active_decor)
        return page.convert("RGB")
    else:
        # Книга A4: для малышей 1–3 лет картинка ещё крупнее; 0% обрезки!
        art_ratio = 0.50 if active_decor.toddler else 0.47
        art_side = min(target_w - 2 * pad, int(target_h * art_ratio))
        art_x = (target_w - art_side) // 2
        art_box = _rounded_paste(
            page,
            art_img,
            (art_x, pad, art_x + art_side, pad + art_side),
            radius=int(pad * 0.40),
            border_color=b_col,
            allow_crop=False,
            stitch_border=active_decor.stitch_border,
            stitch_color=active_decor.accent_primary,
        )
        panel_box = (
            pad + int(target_w * 0.02),
            art_box[3] + int(pad * 0.34),
            target_w - pad - int(target_w * 0.02),
            target_h - pad - bottom_folio_space,
        )

    # Мягкое рассеянное бумажное сияние (1/4 масштаб)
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

    body_top = _draw_chapter_header(
        draw,
        tx0,
        tx1,
        ty0,
        page_num,
        scene_title,
        active_decor,
        min_dim,
        max_title_lines=2,
        title_scale=0.028,
    )
    avail_h = max(80, ty1 - body_top)

    cap_char = ""
    chosen_fnt = None
    chosen_lines: list[str] = []
    chosen_lh = 24
    cap_box_sz = 48
    cap_gap = max(10, int(min_dim * 0.010))

    max_fs = int(min_dim * (0.032 if active_decor.toddler else 0.030))
    min_fs = int(min_dim * (0.017 if active_decor.toddler else 0.0155))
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

    if cap_char:
        _draw_dropcap_box(draw, tx0, body_top, cap_box_sz, cap_char, active_decor)
        cy = body_top
        for idx, line in enumerate(chosen_lines):
            lx = tx0 + cap_box_sz + cap_gap if idx < 2 else tx0
            if line:
                draw.text((lx, cy), line, font=chosen_fnt, fill=(46, 34, 28))
            cy += chosen_lh
        _draw_bottom_ornament(draw, tx0, tx1, cy, py1, min_dim, active_decor)

    _draw_page_medallion(draw, target_w, target_h, page_num + 1, decor=active_decor)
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
    theme_id: str = "",
    style_id: str = "",
    age_id: str = "",
    native_format_cover: bool = False,
) -> Path:
    """Собирает 12-страничный PDF в выбранном формате с тематическим декором под мир, стиль и возраст."""
    del gender
    fmt = get_pdf_format(format_id)
    book_decor = _resolve_book_decor(theme_id=theme_id, style_id=style_id, age_id=age_id)
    target_w = max(800, int(round(fmt.size_px[0] * _RENDER_SCALE)))
    target_h = max(800, int(round(fmt.size_px[1] * _RENDER_SCALE)))

    clean_rgb: Image.Image | None = None
    if cover_clean_path and Path(cover_clean_path).is_file():
        with Image.open(cover_clean_path) as cim:
            clean_rgb = cim.convert("RGB")

    with Image.open(cover_path) as cov:
        cover_rgb = cov.convert("RGB")
        cover_rgb_outro = cover_rgb.copy()
        cover_rgb_outro.thumbnail((960, 960))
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
                decor=book_decor,
                native_format_cover=native_format_cover,
            ),
        ]
        cover_rgb.close()

    page_list = list(pages)
    first_scene_rgb: Image.Image | None = None
    for idx, item in enumerate(page_list, start=1):
        raw_img = str(item.get("image_path") or "").strip()
        img_path = Path(raw_img) if raw_img else None
        if img_path is not None and img_path.is_file():
            with Image.open(img_path) as scene_im:
                scene_rgb = scene_im.convert("RGB")
            if idx == 1:
                first_scene_rgb = scene_rgb.copy()
                first_scene_rgb.thumbnail((960, 960))
        else:
            scene_rgb = Image.new("RGB", (900, 600), book_decor.paper_base)
        pdf_pages.append(
            _render_story_page(
                fmt=fmt,
                page_num=idx,
                scene_title=str(item.get("scene_title") or f"Глава {idx}"),
                text=str(item.get("text") or ""),
                art_img=scene_rgb,
                target_w=target_w,
                target_h=target_h,
                decor=book_decor,
            )
        )
        scene_rgb.close()

    outro_links: list[tuple[int, int, int, int]] = []
    pdf_pages.append(
        _render_outro_qr_page(
            title=title,
            hero_name=hero_name,
            moral=moral,
            cover_img=cover_rgb_outro,
            cover_clean_img=clean_rgb,
            medallion_img=first_scene_rgb,
            target_w=target_w,
            target_h=target_h,
            qr_url=qr_url,
            page_num=len(pdf_pages) + 1,
            decor=book_decor,
            link_rects_out=outro_links,
        )
    )
    for aux in (cover_rgb_outro, clean_rgb, first_scene_rgb):
        if aux is not None:
            try:
                aux.close()
            except Exception:
                pass

    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_pages[0].save(
        output_path,
        format="PDF",
        save_all=True,
        append_images=pdf_pages[1:],
        resolution=200.0,
    )
    for im_page in pdf_pages:
        try:
            im_page.close()
        except Exception:
            pass
    pdf_pages.clear()
    _attach_pdf_uri_links(
        output_path,
        uri=qr_url or "https://sozdaipesnu.ru",
        rects=outro_links,
        page_w=target_w,
        page_h=target_h,
    )
    gc.collect()
    return output_path


def _attach_pdf_uri_links(
    pdf_path: Path,
    *,
    uri: str,
    rects: list[tuple[int, int, int, int]],
    page_w: int,
    page_h: int,
) -> None:
    """Добавляет кликабельные URI-ссылки (/Subtype /Link) на последнюю страницу PDF."""
    target_uri = (uri or "").strip()
    if not target_uri or not rects or page_w <= 0 or page_h <= 0:
        return
    try:
        raw = pdf_path.read_bytes()
    except OSError:
        return

    kids_m = re.search(rb"/Kids\s*\[([^\]]+)\]", raw)
    if not kids_m:
        return
    kid_nums = re.findall(rb"(\d+)\s+0\s+R", kids_m.group(1))
    if not kid_nums:
        return
    last_page_num = int(kid_nums[-1])

    page_re = re.compile(
        rf"(?s)\b{last_page_num}\s+0\s+obj\s*<<(.*?)>>\s*endobj".encode("ascii")
    )
    page_m = page_re.search(raw)
    if not page_m:
        return
    page_dict_body = page_m.group(1)

    mb_w = page_w * (72.0 / 200.0)
    mb_h = page_h * (72.0 / 200.0)
    mb_m = re.search(
        rb"/MediaBox\s*\[\s*([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s*\]",
        page_dict_body,
    )
    if mb_m:
        mb_w = float(mb_m.group(3)) - float(mb_m.group(1))
        mb_h = float(mb_m.group(4)) - float(mb_m.group(2))

    size_m = re.search(rb"/Size\s+(\d+)", raw)
    root_m = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", raw)
    info_m = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", raw)
    sxref_m = re.search(rb"startxref\s+(\d+)\s*%%EOF\s*$", raw)
    if not (size_m and root_m and sxref_m):
        return

    next_obj = int(size_m.group(1))
    old_startxref = int(sxref_m.group(1))
    safe_uri = target_uri.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    sx = mb_w / float(page_w)
    sy = mb_h / float(page_h)
    annot_objs: list[tuple[int, bytes]] = []
    for idx, (px0, py0, px1, py1) in enumerate(rects):
        x0 = max(0.0, min(mb_w, px0 * sx))
        x1 = max(0.0, min(mb_w, px1 * sx))
        y0 = max(0.0, min(mb_h, (page_h - py1) * sy))
        y1 = max(0.0, min(mb_h, (page_h - py0) * sy))
        if x1 <= x0 or y1 <= y0:
            continue
        obj_num = next_obj + len(annot_objs)
        obj_bytes = (
            f"{obj_num} 0 obj\n<<\n"
            "/Type /Annot\n/Subtype /Link\n"
            f"/Rect [{x0:.2f} {y0:.2f} {x1:.2f} {y1:.2f}]\n"
            "/Border [0 0 0]\n"
            f"/A << /Type /Action /S /URI /URI ({safe_uri}) >>\n"
            ">>\nendobj\n"
        ).encode("latin-1", errors="ignore")
        annot_objs.append((obj_num, obj_bytes))

    if not annot_objs:
        return

    clean_dict = re.sub(rb"/Annots\s*\[[^\]]*\]\s*", b"", page_dict_body).rstrip()
    refs = " ".join(f"{num} 0 R" for num, _ in annot_objs).encode("ascii")
    updated_page = (
        f"{last_page_num} 0 obj\n<<\n".encode("ascii")
        + clean_dict
        + b"\n/Annots [ "
        + refs
        + b" ]\n>>\nendobj\n"
    )

    chunks = [raw if raw.endswith(b"\n") else raw + b"\n"]
    cur_off = len(chunks[0])

    page_off = cur_off
    chunks.append(updated_page)
    cur_off += len(updated_page)

    annot_offsets: list[tuple[int, int]] = []
    for num, body in annot_objs:
        annot_offsets.append((num, cur_off))
        chunks.append(body)
        cur_off += len(body)

    xref_off = cur_off
    xref_lines = [
        b"xref\n",
        f"{last_page_num} 1\n".encode("ascii"),
        f"{page_off:010d} 00000 n \n".encode("ascii"),
        f"{annot_offsets[0][0]} {len(annot_offsets)}\n".encode("ascii"),
    ]
    for _, off in annot_offsets:
        xref_lines.append(f"{off:010d} 00000 n \n".encode("ascii"))

    total_size = next_obj + len(annot_offsets)
    info_line = (b"/Info " + info_m.group(1) + b"\n") if info_m else b""
    trailer = (
        b"trailer\n<<\n"
        + f"/Size {total_size}\n".encode("ascii")
        + b"/Root "
        + root_m.group(1)
        + b"\n"
        + info_line
        + f"/Prev {old_startxref}\n".encode("ascii")
        + f">>\nstartxref\n{xref_off}\n%%EOF\n".encode("ascii")
    )
    pdf_path.write_bytes(b"".join(chunks + xref_lines + [trailer]))


def render_format_guide_image() -> bytes:
    """Создаёт наглядную картинку-схему 3 форматов PDF с размерами для пользователя."""
    w, h = 1280, 620
    canvas = Image.new("RGB", (w, h), (18, 16, 26))
    draw = ImageDraw.Draw(canvas)

    header_f = _font(30, bold=True)
    sub_f = _font(18)
    head = "Все 3 формата PDF уже включены в книгу бесплатно"
    hb = draw.textbbox((0, 0), head, font=header_f)
    draw.text(((w - (hb[2] - hb[0])) // 2, 34), head, font=header_f, fill=(250, 204, 21))
    sub = "12 страниц: обложка, 10 глав с героем и QR-страница для песни — скачайте любой или все 3"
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
        elif fmt.layout == "square":
            sq_s = int(rw * 0.44)
            draw.rounded_rectangle((rx0 + 10, ry0 + 10, rx0 + 10 + sq_s, ry0 + 10 + sq_s), radius=6, fill=(217, 169, 78))
            for row in range(4):
                yy = ry0 + 16 + row * 14
                draw.rectangle((rx0 + 16 + sq_s, yy, rx0 + rw - 12, yy + 5), fill=(160, 148, 134))
            for row in range(3):
                yy = ry0 + 20 + sq_s + row * 14
                if yy + 5 < ry0 + rh - 10:
                    draw.rectangle((rx0 + 12, yy, rx0 + rw - 12, yy + 5), fill=(160, 148, 134))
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
