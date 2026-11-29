"""Готовая песня, которую человек вставил в идею, а не короткая просьба."""

from __future__ import annotations

import re

from backend.models import MusicAnalysis

_MIN_BODY_LINES = 8

_SECTION = re.compile(
    r"^(?:"
    r"(?P<final>final\s+chorus)|"
    r"(?P<pre>pre-?chorus|предприпев|пре-припев)|"
    r"(?P<verse>куплет|verse)|"
    r"(?P<chorus>припев|chorus)|"
    r"(?P<bridge>бридж|bridge|переход)|"
    r"(?P<outro>аутро|outro)|"
    r"(?P<intro>интро|intro)"
    r")(?:\s+(?P<num>\d+))?\b",
    re.IGNORECASE,
)
_META = re.compile(r"^(?:жанр|настроение|текст песни)\b", re.IGNORECASE)
_ADVICE = re.compile(r"^совет\b", re.IGNORECASE)


def extract_provided_song(idea: str) -> str:
    """Вернуть текст песни или пустую строку, если это не готовая песня.

    Нужны и куплет, и припев, и не меньше восьми поющихся строк.
    Шапка чата и «совет для генерации» в песню не входят.
    """
    text = (idea or "").replace("\r\n", "\n").strip()
    if not text:
        return ""

    out: list[str] = []
    seen_verse = False
    seen_chorus = False
    verse_n = 0
    started = False

    for raw in text.splitlines():
        if _is_advice(raw):
            break
        kind = _section_kind(raw)
        if kind:
            started = True
            name, num = kind
            if name == "verse":
                seen_verse = True
                verse_n = num or verse_n + 1
                out.append(f"[Verse {verse_n}]")
            elif name == "chorus":
                seen_chorus = True
                out.append("[Chorus]")
            elif name == "final":
                seen_chorus = True
                out.append("[Final Chorus]")
            elif name == "pre":
                out.append("[Pre-Chorus]")
            elif name == "bridge":
                out.append("[Bridge]")
            elif name == "outro":
                out.append("[Outro]")
            elif name == "intro":
                out.append("[Intro]")
            continue
        if not started or _is_meta(raw):
            continue
        if not raw.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(raw.strip())

    body = [line for line in out if line.strip() and not line.startswith("[")]
    if not seen_verse or not seen_chorus or len(body) < _MIN_BODY_LINES:
        return ""
    return "\n".join(out).strip()


def _suno_section(name: str, number: int, verse_n: int) -> tuple[str, int]:
    if name == "verse":
        verse_n = number or verse_n + 1
        return f"[Verse {verse_n}]", verse_n
    labels = {
        "chorus": "[Chorus]",
        "final": "[Final Chorus]",
        "pre": "[Pre-Chorus]",
        "bridge": "[Bridge]",
        "outro": "[Outro]",
        "intro": "[Intro]",
    }
    return labels.get(name, "[Verse]"), verse_n


def normalize_own_lyrics(text: str) -> str:
    """Свой текст из отдельного окна: метки на английский, строки не выбрасываем."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    out: list[str] = []
    verse_n = 0
    for raw_line in raw.splitlines():
        if _is_advice(raw_line):
            break
        if _is_meta(raw_line):
            continue
        kind = _section_kind(raw_line)
        if kind:
            name, number = kind
            label, verse_n = _suno_section(name, number, verse_n)
            out.append(label)
            continue
        if not raw_line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(raw_line.strip())
    body = [line for line in out if line.strip() and not line.startswith("[")]
    if not body:
        return ""
    return "\n".join(out).strip()


# Четыре короткие строки. Короче Суно дописывает сама, как строка «Я Никита» из 26 знаков.
OWN_LYRICS_MIN_CHARS = 80


def own_sung_length(lyrics: str) -> int:
    """Знаки строк, которые поют. Пометки вроде [Verse] и «Куплет» не считаем."""
    total = 0
    for line in (lyrics or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("["):
            continue
        total += len(stripped)
    return total


def keep_own_lyrics(text: str) -> str:
    """Готовая песня с куплетом и припевом — как раньше. Короткий текст тоже оставляем."""
    extracted = extract_provided_song(text)
    if extracted:
        return extracted
    return normalize_own_lyrics(text)


def title_from_own(lyrics: str) -> str:
    titled = title_from_provided(lyrics)
    if titled and titled != "Моя песня":
        return titled
    for line in (lyrics or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("["):
            continue
        words = stripped.strip(" .,!?:;—-\"'«»").split()
        title = " ".join(words[:6]).strip(" .,!?:;—-")
        if title:
            return title
    return "Моя песня"


def title_from_provided(lyrics: str) -> str:
    grab = False
    for line in (lyrics or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("[chorus"):
            grab = True
            continue
        if grab and stripped and not stripped.startswith("["):
            words = stripped.strip(" .,!?:;—-\"'«»").split()
            title = " ".join(words[:6]).strip(" .,!?:;—-")
            if title:
                return title
    return "Моя песня"


def style_from_analysis(analysis: MusicAnalysis) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for bit in (
        analysis.genre,
        analysis.subgenre,
        analysis.mood,
        analysis.vocal_description,
        analysis.production_style,
    ):
        text = (bit or "").strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            parts.append(text)
    if analysis.instruments:
        parts.append(", ".join(str(item) for item in analysis.instruments[:5]))
    return ", ".join(parts)


def _label_text(line: str) -> str:
    raw = (line or "").strip()
    if not raw:
        return ""
    if raw.startswith("["):
        inner = raw[1:].split("]", 1)[0]
        return inner.split("—", 1)[0].split(" - ", 1)[0].strip()
    bare = raw.strip("*_ ").strip("()").strip("*_ ").strip()
    if len(bare) > 32:
        return ""
    return bare


def _section_kind(line: str) -> tuple[str, int] | None:
    match = _SECTION.match(_label_text(line))
    if not match:
        return None
    number = int(match.group("num")) if match.group("num") else 0
    for name in ("final", "pre", "verse", "chorus", "bridge", "outro", "intro"):
        if match.group(name):
            return name, number
    return None


def _bare_start(line: str) -> str:
    return (line or "").strip().strip("*_ ").strip().lower()


def _is_advice(line: str) -> bool:
    return bool(_ADVICE.match(_bare_start(line)))


def _is_meta(line: str) -> bool:
    return bool(_META.match(_bare_start(line)))


_STRESS_MARKS = ("\u0301", "\u0341")
_ENGLISH_SECTION = re.compile(
    r"^(?:final\s+chorus|pre-?chorus|verse|chorus|bridge|outro|intro)\b",
    re.IGNORECASE,
)
# Строка-пометка. «Ты мой прежний вариант» не подходит: нет начала-ярлыка.
_NOTE_LINE = re.compile(
    r"^(?:ваш\s+)?(?:прежний|предыдущий|старый)\s+вариант\b"
    r"|^(?:жанр|настроение|текст песни|стиль песни|звучание)\s*:"
    r"|^совет\s*(?::|для\b)",
    re.IGNORECASE,
)
# Приписка в конце строки. Двоеточие отделяет пометку от живой строки.
_NOTE_TAIL = re.compile(
    r"(?:ваш\s+)?(?:прежний|предыдущий|старый)\s+вариант\s*:",
    re.IGNORECASE,
)
_STYLE_NOTE = re.compile(
    r"(?:ваш\s+)?(?:прежний|предыдущий|старый)\s+вариант\s*:\s*",
    re.IGNORECASE,
)


def strip_sung_stress(text: str) -> str:
    """Знаки ударения модель ставит сама. В песне и в названии их не поём."""
    cleaned = text or ""
    for mark in _STRESS_MARKS:
        cleaned = cleaned.replace(mark, "")
    return cleaned


def _unwrap_note(line: str) -> str:
    text = _bare_start(line)
    if len(text) >= 2 and text.startswith("[") and text.endswith("]"):
        return text[1:-1].strip()
    return text


def _is_sung_note(line: str) -> bool:
    return bool(_NOTE_LINE.match(_unwrap_note(line)))


def _without_sung_note(line: str) -> str:
    """Убрать пометку. Живую строку до неё оставить."""
    if _is_sung_note(line):
        return ""
    match = _NOTE_TAIL.search(line)
    if not match or match.start() == 0:
        return line
    return line[: match.start()].rstrip(" \t,")


def _translate_russian_section(line: str, verse_n: int) -> tuple[str, int]:
    kind = _section_kind(line)
    if not kind:
        return line, verse_n
    label = _label_text(line)
    if _ENGLISH_SECTION.match(label):
        return line, verse_n
    match = _SECTION.match(label)
    if not match or match.end() != len(label.strip()):
        return line, verse_n
    name, number = kind
    return _suno_section(name, number, verse_n)


def prepare_lyrics_for_suno(lyrics: str) -> str:
    """Последняя чистка перед SunoAPI. Чужую пометку не поём."""
    text = strip_sung_stress(lyrics or "").replace("\r\n", "\n")
    if not text.strip():
        return ""
    out: list[str] = []
    verse_n = 0
    for raw in text.splitlines():
        line = _without_sung_note(raw)
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        line, verse_n = _translate_russian_section(line, verse_n)
        out.append(line)
    return "\n".join(out).strip()


def clean_sung_title(title: str) -> str:
    text = strip_sung_stress(title or "").strip()
    return _without_sung_note(text).strip()


def scrub_style_notes(style: str) -> str:
    """Подпись «прежний вариант» из стиля убрать, слова звучания оставить."""
    text = _STYLE_NOTE.sub("", strip_sung_stress(style or ""))
    parts: list[str] = []
    for raw in text.split(","):
        piece = raw.strip()
        if piece:
            parts.append(piece)
    return ", ".join(parts)
