"""Genre and mood resolution — shared helpers without service dependencies."""

from __future__ import annotations

import re

# Короткие ключи дают ложные срабатывания внутри слов: подарок→рок, сказать→ска.
_SHORT_GENRE_KEYS = frozenset(
    {
        "рок",
        "ска",
        "поп",
        "реп",
        "rap",
        "pop",
        "edm",
        "rnb",
        "ska",
        "soul",
        "folk",
        "funk",
        "jazz",
        "rock",
        "trap",
        "house",
        "blues",
        "metal",
        "punk",
        "drill",
    }
)
_WORD_CHARS = r"0-9a-zа-яё"


def text_has_keyword(text: str, keyword: str) -> bool:
    """True, если ключ в тексте. Короткие ключи — только как отдельное слово."""
    needle = (keyword or "").strip().lower()
    hay = (text or "").lower()
    if not needle or not hay:
        return False
    if len(needle) <= 3 or needle in _SHORT_GENRE_KEYS:
        pat = rf"(?<![{_WORD_CHARS}]){re.escape(needle)}(?![{_WORD_CHARS}])"
        return re.search(pat, hay) is not None
    return needle in hay

_GENRE_FROM_UI: dict[str, str] = {
    "поп": "Pop",
    "рок": "Rock",
    "реп": "Hip-Hop",
    "рэп": "Hip-Hop",
    "рэпчик": "Hip-Hop",
    "хип-хоп": "Hip-Hop",
    "электронная": "Electronic",
    "ло-фай": "Lo-Fi",
    "баллада": "Ballad",
    "р-н-б": "R&B",
    "джаз": "Jazz",
    "классическая": "Classical",
    "шансон": "Chanson",
    "кантри": "Country",
    "регги": "Reggae",
    "металл": "Metal",
    "панк": "Punk",
    "фолк": "Folk",
    "блюз": "Blues",
    "соул": "Soul",
    "фанк": "Funk",
    "трэп": "Trap",
    "дрилл": "Drill",
    "техно": "Techno",
    "хаус": "House",
    "драм-н-бэйс": "Drum and Bass",
    "амбиент": "Ambient",
    "бачата": "Bachata",
    "фламенко": "Flamenco",
    "колыбельная": "Lullaby",
}

# Порядок важен: более специфичные жанры раньше общего Pop.
# Ключи — подстроки в идее (RU + EN). Не завязано только на рэп.
_GENRE_HINTS: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "Lullaby",
        "Gentle Lullaby",
        ("колыбел", "lullaby", "баю-бай", "перед сном", "сладкого сна"),
    ),
    (
        "Hip-Hop",
        "Modern Hip-Hop",
        (
            "рэп",
            "реп",
            "rap",
            "хип-хоп",
            "хип хоп",
            "хипхоп",
            "hip-hop",
            "hip hop",
            "битмейк",
            "808",
        ),
    ),
    ("Trap", "Dark Trap", ("трэп", "trap")),
    ("Drill", "UK Drill", ("дрилл", "drill")),
    ("Metal", "Heavy Metal", ("металл", "metal", "heavy metal", "дэт", "death metal", "блэк-метал")),
    ("Ballad", "Emotional Ballad", ("баллад", "ballad", "лирическ", "акустическ")),
    (
        "Rock",
        "Alternative Rock",
        (
            "rap-rock",
            "rap rock",
            "рок",
            "rock",
            "гитар",
            "панк",
            "punk",
            "альтернатив",
        ),
    ),
    (
        "Electronic",
        "Modern Electronic",
        (
            "электрон",
            "electronic",
            "edm",
            "техно",
            "techno",
            "хаус",
            "house",
            "синтвейв",
            "synthwave",
            "дэнс",
            "dance",
        ),
    ),
    ("Lo-Fi", "Chill Lo-Fi", ("лофи", "lo-fi", "lofi", "чиллhop", "chillhop")),
    ("R&B", "Modern R&B", ("r&b", "рнб", "р&б", "rnb", "соул", "soul")),
    ("Jazz", "Contemporary Jazz", ("джаз", "jazz", "свинг", "swing")),
    (
        "Classical",
        "Orchestral",
        ("классик", "classical", "оркестр", "orchestr", "симфон", "cinematic score"),
    ),
    ("Country", "Modern Country", ("кантри", "country")),
    ("Chanson", "Russian Chanson", ("шансон", "chanson", "блатн")),
    ("Folk", "Contemporary Folk", ("фолк", "folk", "народн")),
    ("Blues", "Modern Blues", ("блюз", "blues")),
    ("Reggae", "Roots Reggae", ("регги", "reggae", "ска", "ska")),
    ("Funk", "Modern Funk", ("фанк", "funk")),
    ("Pop", "Modern Pop", ("поп", "pop", "радиохит", "radio hit")),
]

_MOOD_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("melancholic", ("груст", "печал", "тоск", "melanchol", "sad", "одинок")),
    ("romantic", ("любов", "романт", "romantic", "нежн", "свидан")),
    ("dark", ("мрач", "тёмн", "dark", "агресс", "злост", "ярост")),
    ("uplifting", ("радост", "счаст", "энерг", "happy", "upbeat", "весел", "праздн", "мотив")),
    ("adventurous", ("эпич", "эпическ", "epic", "adventur", "героич", "триумф", "triumphant", "stadium", "anthem", "patriotic")),
    ("calm", ("спокой", "мирн", "calm", "peace", "медита", "тишин")),
    ("nostalgic", ("ностальг", "воспомин", "прошл", "детств")),
]

SUBGENRE_BY_GENRE: dict[str, str] = {
    "Lullaby": "Gentle Lullaby",
    "Pop": "Modern Pop",
    "Rock": "Alternative Rock",
    "Hip-Hop": "Modern Hip-Hop",
    "Electronic": "Modern Electronic",
    "Ballad": "Emotional Ballad",
    "Lo-Fi": "Chill Lo-Fi",
    "R&B": "Modern R&B",
    "Jazz": "Contemporary Jazz",
    "Classical": "Orchestral",
    "Country": "Modern Country",
    "Metal": "Heavy Metal",
    "Trap": "Dark Trap",
    "Drill": "UK Drill",
    "Techno": "Peak Time Techno",
    "House": "Deep House",
    "Drum and Bass": "Liquid DnB",
    "Ambient": "Cinematic Ambient",
    "Chanson": "Russian Chanson",
    "Folk": "Contemporary Folk",
    "Blues": "Modern Blues",
    "Reggae": "Roots Reggae",
    "Funk": "Modern Funk",
    "Punk": "Punk Rock",
    "Soul": "Modern Soul",
}


def infer_genre_from_idea(idea: str) -> tuple[str, str]:
    text = idea.lower()
    for genre, subgenre, keywords in _GENRE_HINTS:
        if any(text_has_keyword(text, word) for word in keywords):
            return genre, subgenre
    return "Pop", "Modern Pop"


def infer_mood_from_idea(idea: str) -> str:
    text = idea.lower()
    for mood, keywords in _MOOD_HINTS:
        if any(text_has_keyword(text, word) for word in keywords):
            return mood
    return "uplifting"


def resolve_genre(genre: str, idea: str) -> tuple[str, str]:
    normalized = genre.strip().lower()
    if normalized:
        if normalized in _GENRE_FROM_UI:
            genre_en = _GENRE_FROM_UI[normalized]
            return genre_en, SUBGENRE_BY_GENRE.get(genre_en, "Modern Pop")
        return genre.strip(), SUBGENRE_BY_GENRE.get(genre.strip(), "Modern Pop")
    return infer_genre_from_idea(idea)


def resolve_mood(mood: str, idea: str) -> str:
    if mood.strip():
        return mood.strip().lower()
    return infer_mood_from_idea(idea)