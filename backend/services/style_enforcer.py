"""Дополняет style от AI: жанр из plan всегда главный (универсально, не только rap)."""

from __future__ import annotations

import re

from backend.models import ProductionPlan
from backend.services.idea_parser import is_rap_genre
from backend.services.reference_translator import ReferenceTranslation
from backend.utils.text import clean_text, ensure_russian_vocal_style

_MIN_STYLE_LEN = 80

# Сигнатуры жанров: head (в начало style) + чужие теги, которые вычищаем при конфликте.
# Универсально: Jazz не должен уезжать в Modern Pop, Rock — в hip-hop и т.д.
_GENRE_PROFILES: dict[str, dict[str, object]] = {
    "lullaby": {
        "aliases": ("lullaby", "колыбель"),
        "head": (
            "gentle Russian lullaby, soft felt piano, delicate acoustic guitar, "
            "warm music box celesta, slow 68 BPM, intimate warm soothing vocal, "
            "peaceful bedtime atmosphere"
        ),
        "strip": (
            r"modern\s+pop|upbeat\s+pop|dance\s+pop|heavy\s+metal|rock\s+band|"
            r"electric\s+guitars|hip[\s-]?hop|808\s+drums|trap\s+beat|edm\s+drop|"
            r"club\s+energy|stadium\s+rock|aggressive\s+drums|screaming"
        ),
    },
    "hip-hop": {
        "aliases": ("hip-hop", "hip hop", "rap", "trap", "drill"),
        "head": "Russian hip-hop, rap vocals, 808 drums, boom bap flow, urban beat",
        "strip": (
            r"modern\s+pop|upbeat\s+pop|cheerful\s+pop|bright\s+pop|dance\s+pop|"
            r"euro\s+pop|bubblegum\s+pop|synth[\s-]?pop|soft\s+pop|"
            r"orchestral\s+classical|country\s+twang|smooth\s+jazz"
        ),
    },
    "trap": {
        "aliases": ("trap",),
        "head": "dark trap, 808 bass, hi-hat rolls, rap vocals, urban beat",
        "strip": r"modern\s+pop|bubblegum|acoustic\s+ballad|orchestral\s+classical",
    },
    "drill": {
        "aliases": ("drill",),
        "head": "drill, sliding 808s, sparse dark beat, rap vocals",
        "strip": r"modern\s+pop|bubblegum|cheerful\s+pop|soft\s+ballad",
    },
    "rock": {
        "aliases": ("rock", "punk"),
        "head": "rock band, electric guitars, live drums, bass, energetic rock vocals",
        "strip": (
            r"modern\s+pop|bubblegum\s+pop|synth[\s-]?pop|hip[\s-]?hop|808\s+drums|"
            r"rap\s+vocals|trap\s+beat|lo[\s-]?fi\s+chill"
        ),
    },
    "metal": {
        "aliases": ("metal",),
        "head": "heavy metal, distorted guitars, double kick drums, powerful metal vocals",
        "strip": r"modern\s+pop|bubblegum|soft\s+acoustic|lo[\s-]?fi|smooth\s+jazz",
    },
    "pop": {
        "aliases": ("pop",),
        "head": "modern pop, catchy hooks, polished production, radio-ready",
        "strip": (
            r"heavy\s+metal|screaming\s+vocals|death\s+metal|raw\s+black\s+metal|"
            r"aggressive\s+drill"
        ),
    },
    "ballad": {
        "aliases": ("ballad",),
        "head": "emotional ballad, intimate vocals, soft piano, strings",
        "strip": (
            r"heavy\s+metal|aggressive\s+rap|hard\s+trap|screaming|"
            r"distorted\s+guitars,\s*double\s+kick"
        ),
    },
    "electronic": {
        "aliases": ("electronic", "edm", "techno", "house", "drum and bass", "dnb"),
        "head": "electronic production, synths, programmed drums, club energy",
        "strip": r"acoustic\s+guitar\s+ballad|country\s+twang|orchestral\s+classical\s+only",
    },
    "lo-fi": {
        "aliases": ("lo-fi", "lofi", "lo fi"),
        "head": "lo-fi hip-hop, dusty drums, chill vinyl texture, relaxed mood",
        "strip": r"heavy\s+metal|screaming|stadium\s+rock|aggressive\s+distortion",
    },
    "r&b": {
        "aliases": ("r&b", "r and b", "rnb", "soul"),
        "head": "modern R&B, smooth vocals, groove bass, warm keys",
        "strip": r"heavy\s+metal|screaming|aggressive\s+drill|punk\s+rock",
    },
    "jazz": {
        "aliases": ("jazz",),
        "head": "contemporary jazz, upright or electric bass, ride cymbals, improvisational feel",
        "strip": (
            r"modern\s+pop|bubblegum|heavy\s+metal|808\s+trap|screaming|"
            r"edm\s+drop"
        ),
    },
    "classical": {
        "aliases": ("classical", "orchestral"),
        "head": "orchestral, cinematic strings, classical instrumentation",
        "strip": r"808|trap\s+beat|heavy\s+metal\s+distortion|edm\s+drop|rap\s+vocals",
    },
    "country": {
        "aliases": ("country",),
        "head": "modern country, acoustic guitar, storytelling vocals, warm twang",
        "strip": r"heavy\s+metal|808\s+trap|edm\s+drop|drill",
    },
    "chanson": {
        "aliases": ("chanson", "шансон"),
        "head": "russian chanson, storytelling male vocal, acoustic guitar, nostalgic",
        "strip": r"edm\s+drop|heavy\s+metal|trap\s+808|bubblegum\s+pop",
    },
    "folk": {
        "aliases": ("folk",),
        "head": "folk, acoustic instruments, storytelling vocals, organic production",
        "strip": r"heavy\s+metal|trap\s+808|edm\s+drop",
    },
    "blues": {
        "aliases": ("blues",),
        "head": "blues, expressive vocals, guitar bends, swing feel",
        "strip": r"edm\s+drop|trap\s+808|bubblegum\s+pop",
    },
    "reggae": {
        "aliases": ("reggae",),
        "head": "reggae, offbeat guitar, deep bass, relaxed groove",
        "strip": r"heavy\s+metal|trap\s+drill|edm\s+festival\s+drop",
    },
}


def _contains(haystack: str, needle: str) -> bool:
    low_h = haystack.lower()
    low_n = needle.strip().lower()
    if not low_n:
        return True
    if low_n in low_h:
        return True
    return False


def _token_redundant(existing: str, tag: str) -> bool:
    low_tag = tag.strip().lower()
    if not low_tag:
        return True
    low_ex = existing.lower()
    if low_tag in low_ex:
        return True
    # Если короткий тег (например, "piano" или "pop") уже присутствует как целое слово
    # в более детальном теге (например, "soft piano" или "modern pop"), не дублируем его.
    words = [w for w in re.findall(r"[a-zа-яё0-9]+", low_tag) if w not in {"and", "with", "of", "the", "a"}]
    if words and len(words) <= 2:
        if all(re.search(rf"(?<![a-zа-яё0-9]){re.escape(w)}(?![a-zа-яё0-9])", low_ex) for w in words):
            return True
    return False


def _append_unique(style: str, fragment: str) -> str:
    clean = (fragment or "").strip()
    if not clean:
        return style
    out = style.strip(" ,")
    for part in clean.split(","):
        tag = part.strip()
        if not tag or _token_redundant(out, tag):
            continue
        out = f"{out}, {tag}" if out else tag
    return out


def _genre_key(plan: ProductionPlan) -> str:
    blob = f"{plan.genre} {plan.subgenre}".lower()
    # Более специфичные первыми
    for key in (
        "lullaby",
        "drill",
        "trap",
        "hip-hop",
        "metal",
        "lo-fi",
        "r&b",
        "drum and bass",
        "electronic",
        "classical",
        "country",
        "chanson",
        "ballad",
        "jazz",
        "folk",
        "blues",
        "reggae",
        "rock",
        "pop",
    ):
        profile = _GENRE_PROFILES.get(key)
        if not profile:
            if key == "drum and bass" and ("drum" in blob and "bass" in blob):
                return "electronic"
            continue
        aliases = profile["aliases"]  # type: ignore[assignment]
        if any(a in blob for a in aliases):  # type: ignore[union-attr]
            return key
        if key.replace("-", " ") in blob or key in blob:
            return key
    # fallback: first word of genre
    first = (plan.genre or "pop").lower().split()[0]
    if first in _GENRE_PROFILES:
        return first
    return "pop"


def _strip_conflicting_tags(style: str, strip_pattern: str) -> str:
    if not strip_pattern:
        return style
    cleaned = re.sub(
        rf",?\s*\b(?:{strip_pattern})\b\s*,?",
        ", ",
        style,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    return cleaned.strip(" ,")


def _plan_style_fallback(plan: ProductionPlan) -> str:
    parts = [
        f"Modern commercial {plan.genre}",
        plan.subgenre,
        f"{plan.mood} mood",
        f"{plan.bpm} BPM",
        f"{plan.energy} energy",
        ", ".join(plan.instruments) if plan.instruments else "",
        plan.vocal_description,
        plan.production_style,
        plan.atmosphere,
        "wide stereo",
        "radio-ready production",
        "crystal clear mix",
    ]
    return ", ".join(p for p in parts if p and p.strip())


def _prepend_genre_head(base: str, plan: ProductionPlan) -> str:
    """Жанр plan — в начало style (Suno сильнее смотрит на первые теги)."""
    key = _genre_key(plan)
    profile = _GENRE_PROFILES.get(key, {})
    head = str(profile.get("head") or f"{plan.genre} {plan.subgenre}".strip())
    strip = str(profile.get("strip") or "")

    if strip:
        base = _strip_conflicting_tags(base, strip)

    # Уже есть head-фрагменты — не дублируем целиком
    head_tokens = [t.strip() for t in head.split(",") if t.strip()]
    missing = [t for t in head_tokens if not _contains(base, t)]
    if missing:
        prefix = ", ".join(missing)
        base = f"{prefix}, {base}" if base else prefix

    # Явная строка genre/subgenre
    genre_line = f"{plan.genre} {plan.subgenre}".strip()
    if genre_line and not _contains(base, plan.genre):
        base = f"{genre_line}, {base}" if base else genre_line

    return base


def _vocal_tags(
    plan: ProductionPlan,
    *,
    backing_vocal: bool,
    backing_vocal_gender: str,
) -> list[str]:
    """Теги вокала и бэк-вокала в порядке приоритета (сразу после жанра)."""
    if plan.instrumental:
        return ["instrumental, no vocals"]
    tags: list[str] = []
    rap = is_rap_genre(plan.genre, plan.subgenre)
    if plan.vocal == "duet":
        if rap:
            tags.append(
                "male and female duet vocals, dual lead vocals, "
                "male rap verses with female sung hook"
            )
        else:
            tags.append(
                "male and female duet vocals, dual lead vocals, "
                "alternating male and female verses"
            )
    elif plan.vocal == "male":
        if rap:
            tags.append("male lead vocals, deep male rap delivery")
        else:
            tags.append("male lead vocals")
    elif plan.vocal == "female":
        tags.append("female lead vocals")

    if backing_vocal:
        if backing_vocal_gender == "f":
            tags.append(
                "female backing vocals, layered female harmonies, "
                "female chorus stacks on hooks"
            )
        elif backing_vocal_gender == "m":
            tags.append("male backing vocals, layered male harmonies, chorus stacks")
        else:
            tags.append("layered backing vocals, rich vocal harmonies, chorus vocal stacks")
    return tags


def enforce_style(
    style: str,
    plan: ProductionPlan,
    *,
    reference: ReferenceTranslation | None = None,
    backing_vocal: bool = False,
    backing_vocal_gender: str = "",
) -> str:
    """Сборка style по приоритету: язык → жанр → вокал/дуэт → референс → детали (до 700 знаков)."""
    from backend.utils.suno_payload import SUNO_STYLE_MAX_LEN, compact_suno_style

    base = clean_text(style).strip()
    key = _genre_key(plan)
    strip = str(_GENRE_PROFILES.get(key, {}).get("strip") or "")
    if strip and base:
        base = _strip_conflicting_tags(base, strip)

    # 1. Язык пения (или инструментал) + 2. Жанровое ядро
    genre_core = _prepend_genre_head("", plan)
    if plan.instrumental:
        ordered = genre_core
    else:
        ordered = ensure_russian_vocal_style(genre_core)

    # 3. Вокал, дуэт и бэк-вокал — сразу после жанра, чтобы никогда не обрезались
    for vocal_tag in _vocal_tags(
        plan,
        backing_vocal=backing_vocal,
        backing_vocal_gender=backing_vocal_gender,
    ):
        ordered = _append_unique(ordered, vocal_tag)

    # 4. Референс артиста (звучание)
    if reference and reference.has_content and reference.style_tags:
        ref_tags = (
            _strip_conflicting_tags(reference.style_tags, strip)
            if strip
            else reference.style_tags
        )
        ordered = _append_unique(ordered, ref_tags)

    # 5. Теги от AI + настроение, BPM, энергия, недостающие инструменты (без длинных прозаических повторов)
    if base:
        ordered = _append_unique(ordered, base)
    if len(ordered) < _MIN_STYLE_LEN:
        ordered = _append_unique(ordered, _plan_style_fallback(plan))

    if plan.mood:
        ordered = _append_unique(ordered, f"{plan.mood} mood")
    if plan.bpm:
        ordered = _append_unique(ordered, f"{plan.bpm} BPM")
    if plan.energy:
        ordered = _append_unique(ordered, f"{plan.energy} energy")

    instruments = ", ".join(plan.instruments[:6]) if plan.instruments else ""
    if instruments:
        ordered = _append_unique(ordered, instruments)
    if len(ordered) < 260 and plan.production_style:
        ordered = _append_unique(ordered, plan.production_style)
    if len(ordered) < 260 and plan.atmosphere:
        ordered = _append_unique(ordered, plan.atmosphere)

    atmosphere = (plan.atmosphere or "").lower()
    ideaish = f"{plan.atmosphere} {plan.production_style}".lower()
    if plan.energy == "high" or any(
        t in atmosphere or t in ideaish
        for t in ("stadium", "live", "concert", "crowd", "arena", "стадион")
    ):
        ordered = _append_unique(
            ordered, "live energy, concert atmosphere, wide stereo"
        )

    return compact_suno_style(
        ordered or "modern commercial production",
        max_len=SUNO_STYLE_MAX_LEN,
    )
