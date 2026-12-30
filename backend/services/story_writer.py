"""Генерация текста сказки (10 сцен) и художественных промптов через LLM."""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import random
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Iterable

from backend.logger import log
from backend.services.art_director import check_art_safety
from backend.services.llm_factory import get_llm_client
from backend.services.story_catalog import (
    STORY_PAGES_COUNT,
    get_age,
    get_plot,
    get_style,
    get_theme,
)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


_AGE_CRAFT_RULES: dict[str, str] = {
    "1_3": (
        "Малыши 1–3 года: мягкая колыбельная ритмика, тёплые повторы, нежные звукоподражания "
        "(«тук-тук», «хрусть-хрусть», «кап-кап»), простые ясные образы, 1 короткое действие на страницу, никакого страха."
    ),
    "4_6": (
        "Дошкольники 4–6 лет: сказочная образность в духе лучших книг перед сном, милый спутник со смешной повадкой, "
        "живые короткие реплики, доброе удивление и уютное чувство безопасности."
    ),
    "7_9": (
        "Дети 7–9 лет: захватывающее приключение с тайной, загадкой, испытанием смекалки и характера, "
        "яркими описаниями мира и искренней дружбой."
    ),
    "10_12": (
        "Школьники 10–12 лет: настоящая сказочная повесть — яркие метафоры, живой диалог, трудный нравственный выбор "
        "без подсказок со стороны взрослых и достойная победа через смелость и смекалку."
    ),
    "13_15": (
        "Подростки 13–15 лет: атмосферное художественное фэнтези или магический реализм, эмоциональная глубина, "
        "уважительный тон без инфантильности и сильный внутренний выбор."
    ),
    "adult": (
        "Взрослый подарок: тёплая, поэтичная и чуть ироничная сказка-притча в духе Экзюпери — про близкого человека, "
        "светлую память, тепло сердца и умение замечать чудо."
    ),
}

_STORY_ARCHETYPES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "journey_rescue": (
        "Большое путешествие-выручка",
        "Дорога сквозь 3 разных уголка волшебного мира к далёкой цели или потерянному чудесному предмету.",
        (
            "1. Уютный старт и знак пути: бытовая деталь героя и неожиданный повод отправиться в дорогу.",
            "2. Порог волшебного мира: переход через границу в необычную локацию с яркими запахами и звуками.",
            "3. Тандем в действии: главный спутник (если есть на обложке — именно он!) проявляет характер и помогает в дороге.",
            "4. Первое диво: знакомство с местным хранителем или необычным явлением мира.",
            "5. Развилка и проверка смекалки: герои пробуют очевидный путь, но встречаются с живым препятствием.",
            "6. Настоящая преграда: дорога перекрыта или талисман теряет силу — нужна помощь или хитрое решение.",
            "7. Выбор доброго сердца: герой решает пожертвовать выгодой/удобством ради другого существа.",
            "8. Развязка: именно сделанное на 7-й странице добро открывает главную дверь к цели.",
            "9. Тёплая радость победы и живое осмысление без скучных нотаций.",
            "10. Возвращение домой с тёплым памятным ощущением чуда.",
        ),
    ),
    "mystery_clues": (
        "Детектив-загадка",
        "Расследование весёлой волшебной тайны: сбор 3 подсказок, ложная догадка и красивое открытие правды.",
        (
            "1. Странная находка или загадочное событие рядом с домом героя (вплети личную деталь).",
            "2. Первый след: герой и спутник обнаруживают необычную подсказку и решают разгадать тайну.",
            "3. Опрос свидетелей: забавная встреча с болтливым жителем мира, дающая вторую ниточку.",
            "4. Поиск на местности: осмотр необычного места с деталями и живым диалогом.",
            "5. Ложная догадка: кажется, что виноват таинственный незнакомец, но разгадка оказывается глубже.",
            "6. Недостающий кусочек пазла: без доверия и наблюдательности улика не складывается.",
            "7. Озарение через внимание к мелочам: герой замечает то, мимо чего все проходили мимо.",
            "8. Раскрытие тайны: истина оказывается доброй, неожиданной и трогательной.",
            "9. Праздник примирения и благодарность тех, кому вернули пропажу или ответ.",
            "10. Спокойный финал дома с новой семейной историей перед сном.",
        ),
    ),
    "exchange_chain": (
        "Цепочка добрых обменов",
        "Каждое встреченное существо просит небольшую помощь, а его скромный дар внезапно пригождается впереди.",
        (
            "1. Заветная мечта или важное поручение: нужно успеть к особому событию.",
            "2. Первый перекрёсток: открывается дорога навстречу разным обитателям сказочного края.",
            "3. Первый добрый обмен: герой бескорыстно делится смекалкой или вещью, получая странный дар.",
            "4. Второй попутчик: смешной недотёпа в беде — дар с 3-й страницы неожиданно спасает его.",
            "5. Необычный пейзаж и весёлый привал с диалогами героев.",
            "6. Главный замок или река: прямо перед финишем нужна редкая вещь, которой у героя вроде бы нет.",
            "7. Сомнение и честность: герой отдаёт последнее нужное другому, не требуя ничего взамен.",
            "8. Волшебная мозаика: все полученные по дороге скромные дары складываются вместе и срабатывают.",
            "9. Общий смех, угощение и радостное празднование всех друзей вместе.",
            "10. Возвращение с ощущением, как маленькие добрые дела возвращаются сторицей.",
        ),
    ),
    "craft_festival": (
        "Чудо своими руками",
        "Вместе со спутником герой чинит праздник, изобретает или создаёт волшебный подарок своими руками.",
        (
            "1. Большая подготовка: скоро важное чудо или праздник, но чего-то самого важного не хватает.",
            "2. Мастерская или волшебный край, где рождаются удивительные вещи.",
            "3. Первая деталь: герой и спутник добывают необычный природный материал в живой сценке.",
            "4. Вторая деталь у чудаковатого мастера — диалог, условие-шутка и совместный труд.",
            "5. Совместная сборка: всё уже почти готово, кипит тёплое вдохновение.",
            "6. Досадная поломка: в последний миг творение ломается или гаснет (нужно придумать замену!).",
            "7. Сердечная искренность вместо глянца: герой решает добавить в работу часть своей заботы/особенности.",
            "8. Настоящее чудо: самодельное творение оживает и сияет ярче магазинного волшебства.",
            "9. Общее восхищение и радость тех, для кого всё создавалось.",
            "10. Тихий вечер после праздника с гордостью за свои руки и верного друга.",
        ),
    ),
    "courage_heart": (
        "Смелое сердце",
        "Герой преодолевает внутреннюю робость или превращает личную черту/привычку в свою самую светлую силу.",
        (
            "1. Реальная маленькая робость или сомнение героя перед новым делом (тепло и без упрёков).",
            "2. Волшебная ситуация, где именно сейчас очень нужен смелый шаг.",
            "3. Забавный или подбадривающий спутник, который чуть-чуть боится сам — они поддерживают друг друга.",
            "4. Первый робкий шаг вперёд и маленькое открытие, что страх не такой большой.",
            "5. Новое испытание посложнее — темнота, высота или гулкое эхо.",
            "6. Момент сомнения: хочется повернуть назад, пока никто не видит.",
            "7. Выбор ради друга: спутнику нужна выручка — герой забывает о страхе и шагает вперёд.",
            "8. Сила спокойного сердца: оказывается, что смелость — это не отсутствие страха, а забота о близком.",
            "9. Лёгкость, гордость и тёплое признание всех участников приключения.",
            "10. Уютный дом: теперь вчерашняя робость вспоминается с доброй улыбкой.",
        ),
    ),
    "playful_mixup": (
        "Озорная путаница и смекалка",
        "Весёлая волшебная неразбериха с перепутанными правилами, юмором и изобретательной развязкой.",
        (
            "1. Обычное утро вдруг кувырком: в привычном мире случается смешная путаница.",
            "2. Вход в перевёрнутый сказочный уголок, где всё работает задом наперёд.",
            "3. Смешной диалог со спутником: попытка понять правила весёлого бедлама.",
            "4. Первый курьёз: попытка исправить по-обычному только добавляет смешного хаоса.",
            "5. Новая локация и встреча с озорным виновником переполоха.",
            "6. Пик смешной путаницы: всё запуталось окончательно, время на исходе!",
            "7. Нестандартное доброе решение: герой договаривается с озорником через игру/уважение.",
            "8. Гармония на веселе: порядок возвращается, но мир остаётся чуть более радостным.",
            "9. Весёлое чаепитие бывших спорщиков и дружный хохот.",
            "10. Спокойный тёплый финал с улыбкой на лице перед сном.",
        ),
    ),
    "cozy_parable": (
        "Тихая сказка-притча",
        "Поэтичная прогулка с мягкой интонацией на ночь или тёплой жизненной метафорой в духе Экзюпери.",
        (
            "1. Тихий, наполненный деталями вечер/утро и первый тонкий зов красоты.",
            "2. Медленный вход в волшебное пространство запахов, огней и шепота природы.",
            "3. Мудрый или трогательный спутник рядом — молчаливое понимание и тёплые реплики.",
            "4. Маленькое чудо, мимо которого обычно пробегают в спешке.",
            "5. Встреча и душевный разговор о том, что по-настоящему ценно.",
            "6. Лёгкая грусть или потеря гармонии, которую хочется бережно восстановить.",
            "7. Тихий жест доброты и внимания, сделанный не напоказ, а от души.",
            "8. Пробуждение света: мир откликается теплом, тишиной и благодарностью.",
            "9. Светлое внутреннее озарение — ёмкое и глубокое, как луч фонаря.",
            "10. Уютное объятие, тихий покой и сон под мирным небом.",
        ),
    ),
}

_BEAT_BLUEPRINT = _STORY_ARCHETYPES["journey_rescue"][2]


def pick_story_archetype(
    *,
    plot_id: str = "",
    age_id: str = "4_6",
    theme_id: str = "",
    exclude_archetypes: Iterable[str] | None = None,
) -> tuple[str, str, tuple[str, ...]]:
    """Подбирает свежий драматургический архетип с учётом возраста и истории читателя."""
    if age_id == "1_3":
        pool = ["cozy_parable", "exchange_chain", "craft_festival", "journey_rescue", "playful_mixup"]
    elif age_id == "adult":
        pool = ["cozy_parable", "mystery_clues", "courage_heart", "exchange_chain", "playful_mixup"]
    else:
        pool = list(_STORY_ARCHETYPES.keys())

    excluded = {str(x).strip() for x in (exclude_archetypes or ()) if x}
    fresh = [k for k in pool if k not in excluded]
    candidates = fresh or pool
    seed_hash = int(hashlib.md5(f"{theme_id}:{plot_id}".encode("utf-8")).hexdigest()[:8], 16)
    chosen = candidates[(seed_hash + random.randint(0, max(0, len(candidates) - 1))) % len(candidates)]
    title_arch, desc_arch, beats = _STORY_ARCHETYPES[chosen]
    return chosen, f"{title_arch}: {desc_arch}", beats


def _ru_declension_forms(word_low: str) -> set[str]:
    if len(word_low) < 4:
        return {word_low} if word_low else set()
    stem = word_low[:-1] if word_low[-1] in {"а", "я", "й", "ь"} else word_low
    if len(stem) < 3:
        return {word_low}
    return {
        word_low,
        stem,
        *(stem + suf for suf in ("а", "я", "е", "и", "у", "ю", "ы", "ой", "ей", "ом", "ем", "ами", "ам")),
    }


def _find_suspected_name_typos(
    texts: Iterable[str],
    hero_name: str,
    *,
    ignore_text: str = "",
) -> list[str]:
    """Ловит случайные опечатки гласных при склонении имени героя (например, «Ареше» вместо «Арише»)."""
    first = " ".join((hero_name or "").split()).strip().split(" ")[0]
    first_clean = re.sub(r"[^А-Яа-яЁё]", "", first)
    if len(first_clean) < 4:
        return []
    first_low = first_clean.lower()
    valid_forms = _ru_declension_forms(first_low)
    if len(valid_forms) <= 1:
        return []
    ignored: set[str] = set(valid_forms)
    for iw in re.findall(r"[А-Яа-яЁё]{3,}", ignore_text or ""):
        ignored |= _ru_declension_forms(iw.lower())

    suspected: list[str] = []
    seen_low: set[str] = set()
    word_re = re.compile(r"\b([А-ЯЁ][а-яё]{3,})\b")
    for text in texts:
        raw_t = text or ""
        for match in word_re.finditer(raw_t):
            word = match.group(1)
            wlow = word.lower()
            if wlow in ignored or wlow in seen_low or wlow[0] != first_low[0]:
                continue
            pos = match.start()
            prev_chunk = raw_t[:pos].rstrip()
            at_sentence_start = not prev_chunk or prev_chunk[-1] in ".!?\n—«\""
            if len(wlow) <= 4 and at_sentence_start:
                continue
            for vform in valid_forms:
                if len(vform) != len(wlow) or len(vform) < 4:
                    continue
                diffs = [i for i in range(len(wlow)) if wlow[i] != vform[i]]
                if len(diffs) == 1 and diffs[0] >= 1:
                    d_i = diffs[0]
                    if d_i < len(wlow) - 1 and wlow[d_i] in "аеёиоуыэюя" and vform[d_i] in "аеёиоуыэюя":
                        suspected.append(word)
                        seen_low.add(wlow)
                        break
    return suspected


_FEMALE_DEFAULT_NAMES = {
    "ариша", "арина", "алиса", "анна", "аня", "анюта", "вика", "виктория", "варя",
    "варвара", "вера", "даша", "дарья", "ева", "елизавета", "лиза", "катерина", "катя",
    "кира", "ксения", "ксюша", "лера", "мария", "маша", "милана", "настя", "анастасия",
    "оля", "полина", "соня", "софия", "софья", "таня", "таисия", "ульяна", "юля",
    "бабушка", "мама", "сестра",
}


def _clean_facts_phrase(facts: str) -> str:
    """Убирает разговорные приставки вида «Есть ...», чтобы не получалось «любил Есть кошка»."""
    text = " ".join((facts or "").split()).strip(" .;,")
    for _ in range(3):
        cleaned = re.sub(
            r"^(?:у\s+нас\s+есть|у\s+реб[её]нка\s+есть|у\s+него\s+есть|у\s+не[её]\s+есть|у\s+меня\s+есть|есть)\s+",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip(" .;,")
        if cleaned == text:
            break
        text = cleaned
    return text


def _resolve_is_girl(gender: str, hero_name: str = "") -> bool | None:
    g = (gender or "").strip().lower()
    if g in {"girl", "female", "f", "ж", "девочка", "она"}:
        return True
    if g in {"boy", "male", "m", "м", "мальчик", "он"}:
        return False
    first = (hero_name or "").strip().split(" ")[0].lower().strip(".,!?")
    if first in _FEMALE_DEFAULT_NAMES:
        return True
    return None


def _gender_prompt_rule(gender: str, hero_name: str = "") -> tuple[str, str]:
    is_girl = _resolve_is_girl(gender, hero_name)
    if is_girl is True:
        return (
            "девочка (женский род)",
            "СТРОГО ЖЕНСКИЙ РОД: она, её, ней, смелая, добрая, улыбнулась, выглянула, пошла, нашла, помогла, вернулась. НИКАКИХ мужских окончаний глаголов!",
        )
    if is_girl is False:
        return (
            "мальчик (мужской род)",
            "СТРОГО МУЖСКОЙ РОД: он, его, ним, смелый, добрый, улыбнулся, выглянул, пошёл, нашёл, помог, вернулся. НИКАКИХ женских окончаний глаголов!",
        )
    return (
        "не указан явно (определи строго по имени и держи один род от первой до последней страницы)",
        "Держи единый, грамматически безупречный род во всех 10 главах без смешения мужских и женских окончаний.",
    )


_PET_SPECIES_GROUPS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "кошки/котята",
        ("кошк", "котик", "котён", "котен", "кот ", "кота", "коту", "котом", "коте", "кошеч", "кис"),
        ("котёнок", "котёнк", "котенк", "котенок", "бродячий кот", "чужая кошка"),
    ),
    (
        "собаки/щенки",
        ("собак", "щенок", "щенк", "пёс", "пес", "пса", "псу", "псом", "хаски", "корги", "овчар", "мопс", "шпиц", "лабрад", "терьер", "пудел"),
        ("щенок", "щенк", "бездомный пёс", "потерянный пёс"),
    ),
    (
        "кролики/зайцы",
        ("зайц", "заяц", "зайч", "кролик", "крольч"),
        ("зайчонок", "зайчонк", "крольчонок"),
    ),
    (
        "лисы",
        ("лис", "лисён", "лисен", "лисиц"),
        ("лисёнок", "лисенок", "лисёнк"),
    ),
    (
        "совы/птицы",
        ("сов", "филин", "попуг", "вороб", "синиц", "птич", "птиц"),
        ("птенец", "совёнок", "совенок", "потерянная птичка"),
    ),
)

_PAGE_SHOT_DIRECTIVES: tuple[str, ...] = (
    "1 (Opening Interior / Everyday Warmth): Medium-wide storytelling framing inside home, balcony, or cozy corner showing the hero in action with their brief details/gadgets/pets (NOT a static front passport pose).",
    "2 (Wide Establishing Discovery): Wide panoramic establishing shot — show the FULL-BODY hero and companions at ~25-35% frame scale so the grand fairytale city, sky, or enchanted landscape dominates the scene.",
    "3 (Dynamic Motion Side-Tracking): Diagonal or side-view movement in full body (running, flying, crossing a bridge or riding) — companions move independently alongside or ahead of the hero (NEVER stuck inside a chest carrier).",
    "4 (Dramatic Low-Angle Scale): Camera placed low looking UPWARD at a towering landmark, ancient arch, tree, or floating vessel — show full-body or 3/4 distance hero against monumental height (NO desk/table chest portrait).",
    "5 (Moody Atmospheric Light & Shadow): Narrow passage, twilight alley, cave, or mist with strong directional contrast light from the hero's key artifact/device against deep cool shadows; when text mentions extinguished lights/dark windows, keep surrounding windows dark and atmospheric (NOT a brightly lit warm room).",
    "6 (Over-the-Shoulder Encounter): STRICT 3/4 rear or over-the-shoulder angle positioned behind/beside the hero looking ahead at the world obstacle or supporting character (hero stands/walks facing the encounter — NOT sitting front-facing at a desk; any supporting character pictured MUST carry their exact full age, gender, hair, and outfit).",
    "7 (Expressive Close-Action Choice): Medium-close candid shot focusing on hero hands, decisive compassionate action, trembling courage, or helping a companion — vivid authentic emotion on the face.",
    "8 (Grand Climax Miracle): Wide cinematic climax shot at the iconic world landmark as the cover's key artifact activates with radiant magic or rescue breakthrough.",
    "9 (Lively World & Supporting Cast): WIDE environmental multi-character scene showing full/3-4 figures across a grand space (NO chest-up desk pose; every supporting human anywhere in foreground or background strictly keeps their full fixed age/gender/appearance, zero duplicate pets).",
    "10 (Quiet Evening Resolution): Intimate warm twilight or lamp-lit evening finale at home/rooftop contrasting sharply in pose, light, and props from Chapter 1 (peaceful reflection, no cloned frame, no random unfamiliar background children).",
)


_CYR_TO_LAT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_SUPPORT_AGE_TRAIT_RE = re.compile(
    r"\b(elderly|old|aged|senior|silver-haired|white-haired|gray-haired|grey-haired|"
    r"beard|bearded|mustache|moustache|wrinkled|grandmother|grandma|grandfather|grandpa|"
    r"middle-aged|adult|young woman|young man|пожил|старик|старуш|дедушк|бабушк|"
    r"взросл|бород|усы|усами|седой|седая|седым)\b",
    re.IGNORECASE,
)

_SUPPORT_ADULT_RE = re.compile(
    r"\b(elderly|old|aged|senior|middle-aged|adult|bearded|mustache|moustache|"
    r"grandmother|grandma|grandfather|grandpa|пожил|старик|старуш|дедушк|бабушк|"
    r"взросл|бород|усы|усами)\b",
    re.IGNORECASE,
)

_SUPPORT_GENERIC_STOP: frozenset[str] = frozenset({
    "about", "after", "aged", "almost", "along", "also", "always", "and", "another",
    "around", "adult", "because", "before", "behind", "beside", "between", "blue",
    "bright", "brown", "calm", "character", "child", "cloak", "clothing", "coat",
    "dark", "deep", "delicate", "early", "elderly", "emerald", "eyes", "face",
    "facing", "fairytale", "female", "figure", "friendly", "from", "funny", "gentle",
    "girl", "glasses", "golden", "grand", "gray", "green", "grey", "hair", "haired",
    "hands", "hard", "having", "hero", "holding", "inside", "into", "jacket", "kind",
    "large", "light", "little", "long", "look", "looking", "loud", "male", "man",
    "middle", "near", "nice", "night", "old", "other", "outfit", "over", "pair",
    "patient", "person", "purple", "quiet", "robes", "round", "senior", "short",
    "silver", "skin", "small", "smile", "smiling", "soft", "speaking", "standing",
    "story", "storyteller", "supporting", "sweet", "tall", "that", "their", "them",
    "then", "there", "these", "they", "thin", "this", "through", "tiny",
    "under", "very", "voice", "warm", "wearing", "when", "where", "which", "while",
    "white", "wise", "with", "woman", "worn", "young",
    "взрослый", "взрослая", "глазами", "глаза", "добрый", "добрая", "жилет", "очках",
    "персонаж", "пожилой", "пожилая", "руками", "рядом", "седой", "седая", "сказки",
    "усами", "усы", "человек",
})


def _translit_ru(text: str) -> str:
    out: list[str] = []
    for ch in text or "":
        low = ch.lower()
        out.append(_CYR_TO_LAT.get(low, low if ch.isascii() else " "))
    return "".join(out)


def _reinforce_supporting_prompt(
    ill_prompt: str,
    *,
    supporting_character: str,
    supporting_visual: str,
    hero_name: str = "",
) -> str:
    """Гарантирует, что при упоминании встречного героя в сцене всегда присутствуют его точный возраст и приметы."""
    clean_ill = " ".join((ill_prompt or "").split()).strip()
    if not clean_ill:
        return clean_ill
    sup_ru = " ".join((supporting_character or "").split()).strip()
    sup_en = " ".join((supporting_visual or "").split()).strip()
    if not sup_ru and not sup_en:
        return clean_ill

    hero_low = (hero_name or "").strip().lower()
    hero_lat = _translit_ru(hero_low).strip()
    banned_names = {w for w in (hero_low, hero_lat) if len(w) >= 2}

    triggers: set[str] = set()
    # 1) Имена с заглавной буквы из русского паспорта (и их транслитерация)
    for token in re.findall(r"[А-ЯЁ][а-яё]{2,}", sup_ru):
        low = token.lower()
        lat = _translit_ru(low).strip()
        if low not in _SUPPORT_GENERIC_STOP and low not in banned_names and lat not in banned_names:
            if len(low) >= 3:
                triggers.add(low)
            if len(lat) >= 3:
                triggers.add(lat)
    # 2) Имена/уникальные роли из английского паспорта supporting_visual
    for token in re.findall(r"[A-Za-z][A-Za-z-]{2,}", sup_en):
        low = token.lower()
        if low in _SUPPORT_GENERIC_STOP or low in banned_names:
            continue
        if token[0].isupper() or len(low) >= 5:
            triggers.add(low)

    if not triggers:
        return clean_ill

    low_ill = clean_ill.lower()
    mentioned = any(re.search(rf"\b{re.escape(trig)}\b", low_ill) for trig in triggers)
    if not mentioned:
        return clean_ill

    anchor = sup_en or _translit_ru(sup_ru)
    anchor = " ".join(anchor.split()).strip()[:200]
    if not anchor:
        return clean_ill

    # Если возрастной/лицевой маркер уже явно прописан и хотя бы 2 детали из якоря на месте — ничего лишнего не клеим
    has_age_in_ill = bool(_SUPPORT_AGE_TRAIT_RE.search(clean_ill))
    anchor_words = [
        w for w in re.findall(r"[a-z]{4,}", anchor.lower())
        if w not in {"their", "with", "from", "that", "this", "character"}
    ]
    matched_traits = sum(1 for w in set(anchor_words) if re.search(rf"\b{re.escape(w)}\b", low_ill))
    if has_age_in_ill and matched_traits >= 2:
        return clean_ill

    age_guard = (
        "STRICTLY keep exact adult/elderly age & face — NEVER draw as a child, boy, girl, or teen"
        if _SUPPORT_ADULT_RE.search(f"{sup_en} {sup_ru}")
        else "STRICTLY match exact age, gender, face, and outfit"
    )
    return (
        f"{clean_ill} FIXED SUPPORTING CHARACTER LOCK (even if distant or framed in a doorway/window, "
        f"{age_guard}): {anchor}."
    )


def _detect_user_pet_species(facts: str, custom_idea: str = "") -> list[tuple[str, tuple[str, ...]]]:
    blob = f" {(facts or '').lower()} {(custom_idea or '').lower()} "
    matched: list[tuple[str, tuple[str, ...]]] = []
    for label, triggers, danger_stems in _PET_SPECIES_GROUPS:
        if any(tok in blob for tok in triggers):
            matched.append((label, danger_stems))
    return matched


def _pet_exclusion_rule(facts: str, custom_idea: str = "") -> str:
    found = _detect_user_pet_species(facts, custom_idea)
    if not found:
        return ""
    labels = ", ".join(lbl for lbl, _ in found)
    return (
        f"ЗАПРЕТ ДВОЙНИКА-ЖЕРТВЫ: у семьи уже есть питомец ({labels}). "
        f"СТРОГО ЗАПРЕЩЕНО делать целью спасения, пропажей или новым случайным встречным другое животное ЭТОГО ЖЕ вида "
        "(никаких вторых безымянных котят/кошек или вторых щенков/собак в башнях, клетках или на руках!). "
        "Если в завязке упоминается подобный зверёк — замени объект спасения на заколдованный предмет, звёздного дракончика, небесного совёнка, голос часов или заснувший дирижабль!"
    )


def _join_hero_title(hero_name: str, plot_title: str) -> str:
    tail = (plot_title or "").strip()
    if not tail:
        return f"{hero_name} и волшебная сказка"
    low = tail.lower()
    if low.startswith(("как ", "где ", "когда ", "почему ", "кто ", "что ")):
        return f"{hero_name}: {tail}"
    return f"{hero_name} и {tail}"


@dataclass
class StoryPlan:
    title: str
    moral: str
    hero_visual: str
    cover_scene_prompt: str
    pages: list[dict[str, str]]  # [{"scene_title": ..., "text": ..., "illustration_prompt": ...}]
    cast_lock: str = ""
    song_prompt: str = ""
    archetype_id: str = ""
    hero_outfit: str = ""
    main_companion: str = ""
    plot_outline: list[str] = field(default_factory=list)
    key_artifact: str = ""
    world_landmark: str = ""
    supporting_character: str = ""
    supporting_visual: str = ""


def _cover_typography_directive(style_id: str, theme_id: str) -> str:
    """Подбирает фактуру и оформление заголовка на обложке под художественный стиль и мир."""
    emblem = {
        "new_year": "a delicate sparkling snowflake & golden star crest",
        "space": "a tiny glowing crescent moon & starry orbit emblem",
        "forest": "delicate golden woodland leaves around the title",
        "dino": "a subtle carved stone star crest above the title",
        "ocean": "a small pearlescent seashell & water droplet emblem",
        "princess": "a small ornate golden fairytale crown above the first word",
        "fairies": "a delicate glowing wand star & butterfly flourish",
        "pirates": "a tiny golden compass rose emblem above the title",
        "cars": "a sleek metallic checkered ribbon crest",
        "superhero": "a bold comic emblem star crest",
        "ru_folk": "delicate golden Slavic folk filigree flourishes",
        "magic_school": "a glowing golden wizard star & key crest",
        "toys": "a warm cozy star & golden ribbon crest",
        "pet": "cute subtle golden paw-print flourishes near the title",
    }.get(theme_id, "a small golden fairytale crown or star emblem above the first word")

    if style_id == "clay":
        return (
            f"hand-sculpted chunky 3D glossy modeling-clay storybook lettering integrated smoothly into the upper sky, "
            f"decorated with {emblem}"
        )
    if style_id == "felt":
        return (
            f"cozy layered felt-and-gold-thread stitched applique storybook lettering with {emblem}"
        )
    if style_id == "paper_cut":
        return (
            f"bold deep charcoal-black and berry-crimson storybook serif lettering printed on a thick torn-edge rough cream handmade parchment plaque casting soft shadows onto layers behind, decorated with {emblem}"
        )
    if style_id in {"watercolor", "classic_ru", "pencil_pastel"}:
        return (
            f"classic hand-lettered cream-gold embossed calligraphic serif storybook title with {emblem} and fine gold corner filigree"
        )
    return (
        f"luxurious monumental 3D embossed golden-cream metallic fairytale typography matching Pixar/HarperCollins hardcover children's books, "
        f"topped with {emblem}, crisp dark drop-shadow for high contrast, and delicate thin golden filigree accents in the top corners"
    )


def _split_cover_title(title: str, hero_name: str) -> tuple[str, str]:
    """Делит заголовок обложки на крупное главное слово/имя и аккуратный подзаголовок."""
    clean = " ".join((title or "").split()).strip()
    if not clean:
        clean = (hero_name or "").strip() or "Волшебная сказка"
    clean_hero = " ".join((hero_name or "").split()).strip()
    if clean_hero and clean.lower().startswith(clean_hero.lower()) and len(clean) > len(clean_hero) + 2:
        rest = clean[len(clean_hero):].lstrip(" ,:—-")
        if rest:
            return clean[: len(clean_hero)], rest
    words = clean.split()
    if len(words) >= 3:
        return words[0], " ".join(words[1:])
    return clean, ""


def build_cover_prompt(
    *,
    hero_name: str,
    age_label: str,
    style_id: str,
    theme_id: str,
    plot_title: str,
    facts: str,
    variation_seed: int = 0,
    scene_hint: str = "",
    title: str = "",
) -> str:
    """Промпт для полноформатной обложки 3:4 с выразительным ИИ-заголовком (без хардкода чужих предметов)."""
    style = get_style(style_id)
    theme = get_theme(theme_id)
    seed_n = abs(int(variation_seed))
    variants = (
        "hero in charismatic three-quarter movie-poster pose full of wonder and courage, actively interacting with the key story artifact described in the scene below while gazing toward the horizon adventure",
        "DYNAMIC ACTION ALTERNATIVE: hero captured mid-stride or joyful motion from a fresh side-diagonal camera angle toward the distant world landmark, cloak swirling, companions running/leaping actively beside hero under bright golden morning dawn or starlit rim lighting (NOT static front center chest portrait)",
        "CINEMATIC FRAMED ARCH ALTERNATIVE: dramatic slightly low-angle wide vista framing the hero and companions through a magical archway, ornate balcony, or snowy forest gate with rich depth, fresh hand gesture with the key artifact, contrasting twilight-amber sky mood, and rearranged companion positions",
    )
    framing = variants[seed_n % len(variants)]
    reroll_directive = (
        f"FRESH COVER ALTERNATIVE #{seed_n + 1} (MUST LOOK NOTICEABLY DIFFERENT FROM PREVIOUS VERSION): "
        "radically change camera angle, hero body rotation/pose, arm gesture, companion placement on left/right, lighting mood, and secondary outfit accent colors while keeping Reference 1 facial likeness and the story theme. "
        if seed_n > 0
        else ""
    )
    detail_line = (
        f"Personal family pets/hobbies/props to weave organically beside hero (ONLY keep listed count/species — NEVER duplicate the same pet twice or add random relatives): {facts}. "
        if facts.strip()
        else ""
    )
    extra = f"MAIN POSTER STORY SCENE & KEY ARTIFACT (TOP PRIORITY — MATCH THIS EXACT PLOT): {scene_hint}. " if scene_hint.strip() else ""
    setting_line = (
        f"Story world flavor: {theme.label} — {plot_title}. STRICT COVER CAST DISCIPLINE: depict ONLY the characters, creatures, and objects belonging to the story scene above and family details below — NEVER inject unrelated stock birds, firebirds, owls, fairies, unicorns, or extra animals! "
        if scene_hint.strip()
        else f"Setting: {theme.world_hint}. Story theme: {plot_title}. "
    )
    book_title = " ".join((title or f"{hero_name} и {plot_title}").split()).strip()[:80]
    top_line, sub_line = _split_cover_title(book_title, hero_name)
    typo_style = _cover_typography_directive(style_id, theme_id)
    if sub_line:
        text_spec = (
            f'CYRILLIC TITLE TYPOGRAPHY (MUST BE EXACT): Render ONLY this Russian book title cleanly inside the upper dark/deep sky zone, '
            f'using {typo_style}. Line 1 (HUGE focal centerpiece word): "{top_line}". '
            f'Line 2 directly underneath (medium balanced storybook serif/ribbon lettering): "{sub_line}".'
        )
    else:
        text_spec = (
            f'CYRILLIC TITLE TYPOGRAPHY (MUST BE EXACT): Render ONLY this Russian book title cleanly inside the upper dark/deep sky zone, '
            f'using {typo_style}: "{top_line}".'
        )
    return (
        f"{style.prompt_rule}. "
        f"STRAIGHT-ON FRONT-FACING, EDGE-TO-EDGE FULL-BLEED VERTICAL CHILDREN'S HARDCOVER BOOK COVER ARTWORK (3:4 portrait front cover image ONLY). "
        f"STRICT NO-MOCKUP RULE: fill 100% of the canvas cleanly with the cover illustration itself — strictly NO angled book photography, NO wooden table, NO blanket, NO cloth, NO human hands holding a book, NO book spine, NO spiral rings, NO extra pages. "
        f"HERO LIKENESS: Star STRICTLY ONE main human hero keeping the recognizable face, hair shape, eyes, natural skin tone, and exact age group ({age_label}) from Reference image 1, dressed harmoniously in a storybook outfit matching the {style.label} medium ({style.short_hint}), never as a raw photo cutout. NEVER clone the hero or add close extra human faces beside the hero. "
        f"{reroll_directive}{extra}{setting_line}{detail_line}"
        f"LAYOUT & DEPTH ZONES: Reserve the TOP 36–40% as deep, uncluttered high-contrast sky/canopy/twilight atmosphere softly framed at the outer upper edges with foliage, arches, or thin golden corner borders so the title reads effortlessly; place the hero and companions in the LOWER 60% using {framing}, lush rim lighting, foreground depth, and distant iconic story landmark from the scene prompt. "
        f"{text_spec} "
        f"EXACT SPELLING & CLEANLINESS: Spell every Cyrillic letter EXACTLY as written above with crystal clarity; NEVER add author names, publisher logos, price badges, blurbs, extra captions, gibberish small text, or watermarks anywhere else."
    )


def build_adapted_cover_prompt(
    *,
    title: str,
    hero_name: str,
    style_id: str,
    theme_id: str,
    target_aspect: str,
) -> str:
    """Промпт для нативной адаптации утверждённой обложки 3:4 в Альбом 3:2 или Квадрат 1:1 (Reference image 1 = cover.jpg)."""
    style = get_style(style_id)
    theme = get_theme(theme_id)
    clean_title = " ".join((title or "").split()).strip()[:80]
    top_line, sub_line = _split_cover_title(clean_title, hero_name)
    typo_style = _cover_typography_directive(style_id, theme_id)
    title_block = (
        f'EXACT CYRILLIC BOOK TITLE: Line 1: "{top_line}", Line 2 directly underneath: "{sub_line}", '
        if sub_line
        else f'EXACT CYRILLIC BOOK TITLE: "{top_line}", '
    )
    if target_aspect == "3:2":
        layout_rule = (
            "WIDE HORIZONTAL BOOK COVER RECOMPOSITION (3:2 landscape canvas): "
            "Shift the hero and companion gracefully to one side (~left or right 46% of canvas) keeping safe breathing margin (~7% from edges), "
            "and smoothly expand the enchanted sky, trees, glow, and world background horizontally across the opposite half so the full Russian book title sits large, clean, and balanced inside the calm open upper sky of the wide canvas. "
        )
    else:
        layout_rule = (
            "BALANCED SQUARE BOOK COVER RECOMPOSITION (1:1 square canvas): "
            "Place the hero and companion cleanly in the lower ~58% center, seamlessly expand the side foliage, snow/stars, lantern light, and world environment sideways and upward so nothing is cramped or cropped, with generous calm upper sky (~35%) framing the crisp Russian title inside safe ~6% inner margins. "
        )
    return (
        f"{style.prompt_rule}. "
        f"STRAIGHT-ON FRONT-FACING EDGE-TO-EDGE FULL-BLEED COVER ARTWORK ({target_aspect} format ONLY). "
        f"STRICT NO-MOCKUP RULE: fill 100% of canvas edge-to-edge with continuous illustration — zero white borders, zero blurred side bars, zero 3D book perspective, zero hands or wooden tables. "
        f"STRICT CONTINUITY LOCK WITH REFERENCE IMAGE 1: Reference image 1 is the customer's approved 3:4 book cover. Preserve the EXACT same hero face, age, hair, exact outfit colors/design, exact companion character(s), lighting mood, and {style.label} artistic medium in the same storybook world atmosphere ({theme.label}). "
        f"{layout_rule}"
        f"{title_block}rendered in {typo_style} faithfully matching the typography elegance of Reference image 1. "
        f"Zero gibberish letters, zero extra captions or author credits anywhere else."
    )


def build_page_illustration_prompt(
    *,
    scene_prompt: str,
    hero_visual: str,
    style_id: str,
    age_label: str,
    page_num: int,
    cast_lock: str = "",
    has_cover_ref: bool = True,
    single_cover_ref: bool = False,
) -> str:
    """Scene-First промпт для разворота 3:2: сначала детальная сцена и ракурс главы, затем сжатая привязка к референсам."""
    style = get_style(style_id)
    cast_desc = (cast_lock or hero_visual or "").strip()
    text_side = "right" if (int(page_num) % 2 == 1) else "left"
    action_side = "left" if text_side == "right" else "right"
    if has_cover_ref and single_cover_ref:
        ref_rules = (
            f"REFERENCE LOCK: Reference image 1 is ONLY for keeping the hero's recognizable face/age ({age_label}), outfit, art style ({style.label}), "
            "and matching cover companions, freely changing pose, camera angle, scale, lighting, and location to the scene above. "
            "ANTI-TEXT REFERENCE LOCK: NEVER copy cover title letters, ribbons, or frames; COMPLETELY IGNORE AND REPLACE the cover room/backdrop with the scene above."
        )
    elif has_cover_ref:
        ref_rules = (
            f"REFERENCE LOCK: Keep hero face/age ({age_label}) from Reference 1 and outfit/art medium ({style.label}) from Reference 2, "
            "freely changing pose, camera angle, scale (including wide full-body or over-the-shoulder shots!), lighting, and location to match the scene above. "
            "ANTI-TEXT REFERENCE LOCK: Reference image 2 has title text — NEVER copy cover title text/ribbons/frames; COMPLETELY IGNORE AND REPLACE the cover room/backdrop and pose."
        )
    else:
        ref_rules = (
            f"REFERENCE LOCK: Keep SINGLE main hero face/age ({age_label}) from Reference 1 in {style.label} medium; "
            "all outfit, lighting, setting, and action come from the scene above."
        )
    cast_line = f" Cast anchor: {cast_desc}." if cast_desc else ""
    return (
        f"{style.prompt_rule}. Full-bleed horizontal storybook spread illustration (3:2 aspect ratio), chapter {page_num} of 10. "
        f"SCENE TO ILLUSTRATE (TOP PRIORITY — MATCH EVERY STORY DETAIL, PROPS & MOOD): {scene_prompt}. "
        f"SPREAD COMPOSITION: Place main storytelling action on the {action_side.upper()} ~58% of the canvas; "
        f"fade naturally across the {text_side.upper()} ~42% into calm airy atmosphere matching this scene's lighting/sky/walls (zero text box line) so printed text stays readable. "
        f"{ref_rules}{cast_line} "
        f"ANATOMY & CLEANLINESS: Strict 2 human arms/hands, 4 animal legs, hold AT MOST ONE prop; character faces in natural illustrated style (no raw photo cutout); ZERO text, NO letters, NO words, NO speech bubbles."
    )


def _trim_sentence(text: str, max_len: int = 240) -> str:
    """Мягко ограничивает строку без обрыва последнего слова посередине."""
    clean = " ".join((text or "").split()).strip()
    if len(clean) <= max_len:
        return clean
    chunk = clean[:max_len].rstrip()
    for sep in (".", "!", "?", "…"):
        pos = chunk.rfind(sep)
        if pos >= max_len // 2:
            return chunk[: pos + 1].strip()
    sp = chunk.rfind(" ")
    if sp >= max_len // 2:
        chunk = chunk[:sp].rstrip(" ,;:-—")
    return f"{chunk}." if chunk and chunk[-1] not in ".!?…" else chunk


def _complete_with_pro(
    client,
    system_prompt: str,
    user_text: str,
    *,
    max_tokens: int,
    temperature: float,
) -> str:
    pro_model = getattr(client, "MODEL_PRO", "yandexgpt")
    fn = getattr(client, "complete")
    try:
        params = inspect.signature(fn).parameters
        accepts_model = "model" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_model = True
    if accepts_model:
        return fn(
            system_prompt,
            user_text,
            max_tokens=max_tokens,
            temperature=temperature,
            model=pro_model,
        )
    return fn(
        system_prompt,
        user_text,
        max_tokens=max_tokens,
        temperature=temperature,
    )


def _call_creative(
    client,
    system_prompt: str,
    user_text: str,
    *,
    max_tokens: int = 4400,
    temperature: float = 0.82,
) -> str:
    if callable(getattr(type(client), "complete_creative", None)):
        return client.complete_creative(
            system_prompt,
            user_text,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    return _complete_with_pro(
        client,
        system_prompt,
        user_text,
        max_tokens=max_tokens,
        temperature=temperature,
    )


def _call_technical(
    client,
    system_prompt: str,
    user_text: str,
    *,
    max_tokens: int = 3200,
    temperature: float = 0.72,
) -> str:
    return _complete_with_pro(
        client,
        system_prompt,
        user_text,
        max_tokens=max_tokens,
        temperature=temperature,
    )


def fallback_song_brief(
    *,
    title: str,
    hero_name: str,
    gender: str = "",
    age_id: str = "4_6",
    moral: str = "",
    facts: str = "",
) -> str:
    """Короткий готовый промпт для Suno/AI-продюсера по мотивам конкретной сказки."""
    clean_name = (hero_name or "").strip() or "малыша"
    clean_facts = _clean_facts_phrase(facts)
    is_girl = _resolve_is_girl(gender, clean_name)
    is_young = age_id in {"1_3", "4_6"}
    kind = (
        f"Нежная волшебная колыбельная песня для {'девочки' if is_girl else ('мальчика' if is_girl is False else 'ребёнка')} по имени {clean_name}"
        if is_young
        else f"Волшебная, вдохновляющая сказочная песня для {'девочки' if is_girl else ('мальчика' if is_girl is False else 'героя')} по имени {clean_name}"
    )
    sound = (
        "мягкая акустическая гитара, нежное фортепиано и воздушный челеста-перезвон, тёплый успокаивающий вокал"
        if is_young
        else "светлый акустический оркестр, тёплое фортепиано, звонкая флейта и душевный сказочный вокал"
    )
    fact_part = f", про {clean_facts}" if clean_facts else ""
    moral_part = f". Главная мысль: {moral.rstrip('.')}." if moral else "."
    return (
        f"{kind} по мотивам сказки «{title}»{fact_part}{moral_part} "
        f"Звучание: {sound}, атмосфера уютного чуда и добрых снов."
    )[:600]


class StoryWriter:
    """Пишет цельную 10-страничную сказку, проверяет критиком и готовит промпты иллюстраций."""

    def __init__(self, llm=None) -> None:
        self._llm = llm

    def _client(self):
        return self._llm if self._llm is not None else get_llm_client()

    def draft_cover_outline(
        self,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        plot_id: str,
        style_id: str,
        gender: str = "",
        facts: str = "",
        custom_idea: str = "",
        seed_title: str = "",
        archetype_id: str = "",
        avoid_books: list[str] | None = None,
    ) -> StoryPlan:
        """Планирует краткий 10-шаговый сюжет, спутника, одежду и антураж обложки до её генерации (<1 кр.)."""
        clean_name = (hero_name or "").strip()[:40] or "Малыш"
        clean_facts = _clean_facts_phrase((facts or "").strip()[:400])
        clean_custom = (custom_idea or "").strip()[:400]
        check_art_safety(clean_name, clean_facts, clean_custom, seed_title)

        age = get_age(age_id)
        theme = get_theme(theme_id)
        plot = get_plot(theme_id, plot_id)
        style = get_style(style_id)
        gender_label, _ = _gender_prompt_rule(gender, clean_name)

        chosen_arch, arch_desc, arch_beats = (
            (archetype_id, f"{_STORY_ARCHETYPES[archetype_id][0]}: {_STORY_ARCHETYPES[archetype_id][1]}", _STORY_ARCHETYPES[archetype_id][2])
            if archetype_id in _STORY_ARCHETYPES
            else pick_story_archetype(plot_id=plot.id, age_id=age_id, theme_id=theme_id)
        )
        avoid_line = (
            "Прошлые книги ЭТОГО читателя (ЗАПРЕЩЕНО повторять того же зверька-спутника, артефакты и завязку!): "
            + "; ".join(avoid_books[:4])
            if avoid_books
            else "нет"
        )

        pet_rule = _pet_exclusion_rule(clean_facts, clean_custom)
        pet_rule_line = f"• {pet_rule}\n" if pet_rule else ""

        system = (
            "Ты — шоураннер и главный арт-директор бестселлеров детских книг и анимации. "
            "До рисования обложки продумай захватывающий 10-главный сценарий с чёткой притчевой идеей, ключевым магическим предметом (`key_artifact`), главным ориентиром мира (`world_landmark`) и ярким встречным героем, чтобы ОБЛОЖКА выглядела как кинопостер именно к ЭТОЙ истории — и ни одна обещанная деталь с обложки потом не пропала!\n"
            "Отвечай СТРОГО одним JSON-объектом без markdown-обёртки."
        )
        user_msg = (
            f"Герой: {clean_name} ({gender_label}, {age.label})\n"
            f"Мир: {theme.label} ({theme.world_hint})\n"
            f"Выбранный сюжет: {plot.title} — {plot.summary}\n"
            f"Сюжетный архетип ({chosen_arch}): {arch_desc}\n"
            f"Опорный ритм 10 сцен:\n" + "\n".join(arch_beats) + "\n"
            f"Смысл: {plot.moral}\n"
            f"Стиль: {style.label}\n"
            f"Детали/питомцы/хобби/гаджеты от семьи (ВСЁ из этого разрешено и ценно — вплетай органично!): {clean_facts or 'не указаны'}\n"
            f"Особая идея: {clean_custom or 'нет'}\n"
            f"{avoid_line}\n\n"
            "ПРАВИЛА ДЛЯ ОБЛОЖКИ-КИНОАФИШИ И СЮЖЕТА:\n"
            "• Спутники и существа (`main_companion` и обложка): перечисли ВСЕХ указанных семьёй питомцев/игрушек с их породами/цветами (напр. `striped tabby cat + blue-eyed husky with blue bandana`); если семья никого не указала — придумай ОДНОГО харизматичного спутника под сюжет (снежный совёнок, механический жук, ёжик, дракончик-огонёк, оленёнок), НЕ подсовывай банального рыжего кота по умолчанию. На обложке (`cover_scene_prompt`) показывай ТОЛЬКО реальных существ/артефакт ЭТОГО сюжета и заголовка (если сказка про Золотую рыбку — в воде/на фоне Золотая рыбка, НЕ добавляй в небо случайную Жар-птицу или лишних зверей для декорации!).\n"
            f"{pet_rule_line}"
            "• Ключевой предмет (`key_artifact`) и место (`world_landmark`): придумай 1 главный предмет/гаджет в действии (например, светящийся скетчбук с ожившими линиями, смартфон с небесной картой, звёздный ключик, фонарь-компас — то, что реально сработает в завязке и кульминации!) и 1 грандиозное место вдали на обложке (`world_landmark`). Ничего лишнего на обложке не рисуй, если этого нет в сценарии!\n"
            "• `cover_scene_prompt`: поставь на обложку-кинопостер героя в конкретной одежде (`hero_outfit`) + его спутников (`main_companion`) + сам `key_artifact` в руках/рядом + на заднем плане `world_landmark`. На крупном плане — СТРОГО 1 человек (сам герой); `supporting_character` на крупном плане обложки НЕ рисуется.\n"
            "• В `key_beats_10` избегай скучных переходов «6 глав идём и боимся» и сюжетов с «тысячей зеркальных копий/клонов» — в каждой главе новая конкретная локация, действие, честная загадка (без путаницы нумерации вроде «третья загадка» без первой и второй), встреча с `supporting_character` и живая роль `key_artifact` и питомцев (питомцы бегут/действуют сами, НИКАКИХ сумок-переносок на груди!).\n\n"
            "Верни компактный JSON:\n"
            "{\n"
            '  "title": "Яркое поэтичное книжное название на русском (2-5 слов, с именем героя)",\n'
            '  "moral": "1 глубокая законченная притчевая мысль-вывод на русском (до 180 символов!)",\n'
            '  "hero_outfit": "Specific English hero outfit colors/fabrics matching weather & theme (10-18 words)",\n'
            '  "main_companion": "Exact English species/colors/accessories of ALL recurring companions (8-22 words, or empty if solo)",\n'
            '  "key_artifact": "Конкретный предмет-ключ с обложки (рус. описание + коротко in English в скобках, 10-20 слов)",\n'
            '  "world_landmark": "Главное место цели на фоне обложки и в кульминации (10-18 слов)",\n'
            '  "supporting_character": "1 яркий встречный герой сказки (имя + пол и точный возраст + яркая внешность по-русски и кратко по-английски, напр.: Мирон, пожилой усатый библиотекарь в жилете / elderly silver-haired librarian Miron with lavender mustache in vest, 14-24 слова)",\n'
            '  "hero_visual": "Combined English anchor: SINGLE main hero gender/age + hero_outfit + main_companion (22-40 words)",\n'
            '  "cover_scene_prompt": "Cinematic English movie-poster front cover composition: single main hero in hero_outfit using/holding key_artifact + main_companion + distant dramatic world_landmark matching plot, NO extra close human faces, NO text (30-48 words)",\n'
            '  "key_beats_10": ["1-я гл: локация, деталь брифа и завязка", "...ровно 10 насыщенных сюжетных строк для глав 1-10 с разными локациями"]\n'
            "}"
        )
        fallback_title = (seed_title or "").strip() or _join_hero_title(clean_name, plot.title)
        try:
            raw = _call_technical(
                self._client(),
                system,
                user_msg,
                max_tokens=1500,
                temperature=0.76,
            )
            parsed = _parse_story_json(raw)
            if parsed:
                title = (seed_title or str(parsed.get("title") or "")).strip() or fallback_title
                if title.startswith(f"{clean_name} и ") and title[len(f"{clean_name} и "):].lstrip().lower().startswith(("как ", "где ", "когда ", "почему ", "кто ", "что ")):
                    title = _join_hero_title(clean_name, title[len(f"{clean_name} и "):])
                moral = _trim_sentence(str(parsed.get("moral") or "") or plot.moral, 240)
                hero_outfit = str(parsed.get("hero_outfit") or "").strip()[:180]
                main_companion = str(parsed.get("main_companion") or "").strip()[:180]
                key_artifact = str(parsed.get("key_artifact") or "").strip()[:180]
                world_landmark = str(parsed.get("world_landmark") or "").strip()[:180]
                supporting_character = str(parsed.get("supporting_character") or "").strip()[:180]
                hero_visual = str(parsed.get("hero_visual") or "").strip() or (
                    f"{hero_outfit}; companion: {main_companion}".strip("; ")
                    or "cozy fairytale adventurer outfit, joyful smile"
                )
                cover_scene = str(parsed.get("cover_scene_prompt") or "").strip() or f"{plot.summary} in {theme.world_hint}"
                raw_beats = parsed.get("key_beats_10")
                beats_outline = (
                    [str(b).strip()[:180] for b in raw_beats[:STORY_PAGES_COUNT] if str(b).strip()]
                    if isinstance(raw_beats, list)
                    else []
                )
                raw_pages = parsed.get("pages")
                if isinstance(raw_pages, list) and len(raw_pages) >= STORY_PAGES_COUNT and all(str(p.get("text") or "").strip() for p in raw_pages[:STORY_PAGES_COUNT] if isinstance(p, dict)):
                    plan_full = _normalize_plan(parsed, clean_name, theme.label, plot, seed_title, gender=gender)
                    plan_full.archetype_id = chosen_arch
                    plan_full.hero_outfit = hero_outfit
                    plan_full.main_companion = main_companion
                    plan_full.plot_outline = beats_outline
                    plan_full.key_artifact = key_artifact
                    plan_full.world_landmark = world_landmark
                    plan_full.supporting_character = supporting_character
                    return plan_full
                return StoryPlan(
                    title=title[:80],
                    moral=moral,
                    hero_visual=hero_visual[:240],
                    cover_scene_prompt=cover_scene[:360],
                    pages=[],
                    archetype_id=chosen_arch,
                    hero_outfit=hero_outfit,
                    main_companion=main_companion,
                    plot_outline=beats_outline,
                    key_artifact=key_artifact,
                    world_landmark=world_landmark,
                    supporting_character=supporting_character,
                )
        except Exception as exc:
            log.info("story_writer cover outline fallback used: %s", exc)
        return StoryPlan(
            title=fallback_title[:80],
            moral=_trim_sentence(plot.moral, 240),
            hero_visual="cozy colorful fairytale adventurer outfit, bright friendly expression",
            cover_scene_prompt=f"{plot.summary} in {theme.world_hint}",
            pages=[],
            archetype_id=chosen_arch,
        )

    def draft_story(
        self,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        plot_id: str,
        style_id: str,
        gender: str = "",
        facts: str = "",
        custom_idea: str = "",
        seed_title: str = "",
        cover_scene_prompt: str = "",
        hero_visual: str = "",
        archetype_id: str = "",
        plot_outline: list[str] | None = None,
        hero_outfit: str = "",
        main_companion: str = "",
        key_artifact: str = "",
        world_landmark: str = "",
        supporting_character: str = "",
        avoid_books: list[str] | None = None,
    ) -> StoryPlan:
        clean_name = (hero_name or "").strip()[:40] or "Малыш"
        clean_facts = _clean_facts_phrase((facts or "").strip()[:400])
        clean_custom = (custom_idea or "").strip()[:400]
        check_art_safety(clean_name, clean_facts, clean_custom, seed_title)

        age = get_age(age_id)
        theme = get_theme(theme_id)
        plot = get_plot(theme_id, plot_id)
        style = get_style(style_id)
        age_craft = _AGE_CRAFT_RULES.get(age.id, age.tone)
        chosen_arch, arch_desc, arch_beats = (
            (
                archetype_id,
                f"{_STORY_ARCHETYPES[archetype_id][0]}: {_STORY_ARCHETYPES[archetype_id][1]}",
                _STORY_ARCHETYPES[archetype_id][2],
            )
            if archetype_id in _STORY_ARCHETYPES
            else pick_story_archetype(plot_id=plot.id, age_id=age_id, theme_id=theme_id)
        )
        beats_text = "\n".join(arch_beats)
        gender_label, gender_rule = _gender_prompt_rule(gender, clean_name)

        system = (
            "Ты — выдающийся детский писатель-сказочник и автор подарочных иллюстрированных книг "
            "(на уровне лучших книг Андерсена, Туве Янссон, Джулии Дональдсон и Свена Нурдквиста). "
            "Твой стиль — живой, образный, тёплый, певучий и безупречно грамотный по-русски. "
            "Каждая страница — это настоящая литературная мини-сцена на указанное количество слов с запахами, звуками, светом и живой речью, "
            "а не короткий сухой пересказ. "
            "ЗАПРЕЩЁННЫЕ ШТАМПЫ: «не растерялся», «вскоре они обнаружили», «мораль сей истории», «сердце наполнилось радостью», «приключения только начинались». "
            "Внимательно проверяй безупречное написание и русские падежи имени героя (не искажай гласные в корне, например никогда не пиши «Ареше» вместо «Арише» и т.п.) и точный грамматический род. "
            "Отвечай СТРОГО одним валидным JSON-объектом без markdown-обёртки и пояснений."
        )
        cover_anchor = (cover_scene_prompt or "").strip()
        visual_hint = (hero_visual or "").strip()
        outfit_anchor = (hero_outfit or "").strip()[:180]
        comp_anchor = (main_companion or "").strip()[:180]
        artifact_anchor = (key_artifact or "").strip()[:180]
        landmark_anchor = (world_landmark or "").strip()[:180]
        support_anchor = (supporting_character or "").strip()[:180]
        pet_ban = _pet_exclusion_rule(clean_facts, clean_custom)
        clean_outline = [str(b).strip()[:180] for b in (plot_outline or ()) if str(b).strip()][:STORY_PAGES_COUNT]
        outline_block = (
            "УТВЕРЖДЁННЫЙ ПОСТРАННЫЙ ПЛАН ИЗ ОБЛОЖКИ (обязательно раскрой каждую сцену 1–10 последовательно, без выпадений):\n"
            + "\n".join(f"• Глава {idx}: {beat}" for idx, beat in enumerate(clean_outline, start=1))
            + "\n\n"
            if clean_outline
            else ""
        )
        clean_avoid = [str(a).strip()[:180] for a in (avoid_books or ()) if str(a).strip()][:4]
        avoid_block = (
            "УНИКАЛЬНОСТЬ ДЛЯ ЭТОГО ЧИТАТЕЛЯ — НЕ ПОВТОРЯЙ мотивы, спутников и ходы из его прошлых книг: "
            + "; ".join(clean_avoid)
            + "\n"
            if clean_avoid
            else ""
        )
        user_msg = (
            f"Имя главного героя: {clean_name}\n"
            f"Пол героя: {gender_label}\n"
            f"ПРАВИЛО РОДА И ИМЕНИ: {gender_rule}. Проверь каждую букву имени «{clean_name}» во всех падежах!\n"
            f"Возрастная специфика ({age.label}): {age_craft}\n"
            f"ОБЪЁМ КАЖДОЙ СТРАНИЦЫ: {age.words_per_page} (минимум {age.min_words} слов на каждой из 10 страниц! Не пиши короткие отписки по 2 строки.)\n"
            f"Мир и тема: {theme.label} ({theme.world_hint})\n"
            f"Сюжетная завязка: {plot.title} — {plot.summary}\n"
            f"Драматургический архетип ({chosen_arch}): {arch_desc}\n"
            f"Утверждённая сцена обложки (читатель купил книгу с этой обложкой — все детали обложки ОБЯЗАНЫ ожить в сказке!): {cover_anchor or plot.summary}\n"
            f"Ключевой предмет/артефакт с обложки (ОБЯЗАТЕЛЬНО работает в главах 1–2, 5–6 и кульминации 8!): {artifact_anchor or 'ключевой предмет с обложки'}\n"
            f"Главное место-ориентир с обложки (доберитесь сюда в гл. 7–9!): {landmark_anchor or 'главная точка мира'}\n"
            f"Встречный персонаж середины истории (гл. 4–6, живой характер и диалог!): {support_anchor or 'яркий местный житель/хранитель'}\n"
            f"Одежда героя с обложки (НЕ МЕНЯТЬ по ходу сказки!): {outfit_anchor or visual_hint or 'согласуй с погодой и обложкой'}\n"
            f"Главные спутники с обложки (СТРОГО сохраняй ЭТИХ спутников в главах 1–10; НЕ сажай питомца в сумку-переноску на груди — пусть свободно бегает, прыгает, выслеживает, действует!): {comp_anchor or 'если на обложке/в деталях есть спутники — веди именно их'}\n"
            f"Общий визуальный якорь: {visual_hint or 'согласуй с обложкой и деталями семьи'}\n"
            f"Смысловой ориентир (вывод): {plot.moral}\n"
            f"Стиль иллюстраций: {style.label}\n"
            f"Личные детали, хобби, гаджеты (телефон и т.п.) и питомцы от семьи — ВСЁ ПОЛНОСТЬЮ РАЗРЕШЕНО, органично вплети в завязку, середину и развязку: "
            f"{clean_facts or 'не указаны — придумай тёплую бытовую деталь (вязаный шарф, фонарик, карманный талисман)'}\n"
            f"Особая идея: {clean_custom or 'нет'}\n"
            f"{avoid_block}"
            f"Название книги (УТВЕРЖДЕНО НА ОБЛОЖКЕ, НЕ МЕНЯТЬ): {seed_title or 'придумай поэтичное сказочное название (2–5 слов) с именем героя'}\n\n"
            f"{outline_block}"
            f"ОБЯЗАТЕЛЬНАЯ ДРАМАТУРГИЯ ПО 10 РАЗВОРОТАМ:\n{beats_text}\n\n"
            "ХУДОЖЕСТВЕННЫЕ И ЛОГИЧЕСКИЕ ПРАВИЛА:\n"
            f"{('• ' + pet_ban + chr(10)) if pet_ban else ''}"
            "• КРИТИЧНО ПРО ПИТОМЦЕВ И СПУТНИКА: ВСЕ питомцы/игрушки с обложки и из анкеты участвуют вместе с героем свободно и живо (крадутся, приносят предмет, находят скрытую дверь, подбадривают) — НЕ запирай питомца в сумку-переноску на груди!\n"
            "• КРИТИЧНО ПРО СЦЕНЫ: каждая новая глава (1–10) меняет обстановку, действие рук и свет — избегай однообразной ходьбы по лестницам/улицам на 4 главы подряд и не повторяй за столом в финале (гл. 10) точную сцену старта (гл. 1)!\n"
            "• КРИТИЧНО ПРО ЭПИЗОДИЧЕСКИХ ГЕРОЕВ: если по сюжету встречается персонаж (хранитель, старушка, мастер), чётко назови его пол, возраст и роль, чтобы художник нарисовал именно этого персонажа рядом с героем.\n"
            "• БЕЗ ПУТАНИЦЫ В СЧЁТЕ, КЛОНАХ И ДЕЙСТВИИ РУК: никогда не придумывай «множество/тысячу зеркальных копий или двойников» (художник размножит самого героя!); не ставь нестыкующихся порядковых номеров найденных предметов или загадок («третья загадка», «третья страница», если предыдущие 1 и 2 не были чётко названы по номерам раньше) — пиши естественно («очередная страница», «новая загадка»); в одном абзаце давай одно главное наглядное действие рук.\n"
            "• Вставь живые короткие реплики героев и тёплую притчевую мораль без пафосных нотаций («да, я молодец!»).\n"
            "• Текст страницы и события чётко согласованы (если в тексте предмет унесло ветром — в сцене он улетает, а не лежит спокойно в руках).\n\n"
            "Сформируй JSON (иллюстрации распишет отдельный художник позже, пиши здесь только название, мораль, образ героя и 10 глав текста):\n"
            "{\n"
            '  "title": "Красивое книжное название (2-5 слов, с именем героя)",\n'
            '  "moral": "1 глубокая, тёплая, не банальная фраза-вывод о добре/дружбе/смелости на русском",\n'
            '  "hero_visual": "Brief English visual anchor: SINGLE hero outfit_anchor + EXACT cover main_companion (20-35 words)",\n'
            '  "cover_scene_prompt": "Brief English visual scene for book cover (20-30 words, NO text)",\n'
            '  "pages": [\n'
            "    {\n"
            '      "scene_title": "Короткий красивый заголовок главы на русском (2-4 слова)",\n'
            f'      "text": "Полноценный литературный фрагмент ({age.words_per_page}) с безупречным именем «{clean_name}», диалогом, ощущениями и строгим соблюдением рода"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            f"Массив pages обязан содержать РОВНО {STORY_PAGES_COUNT} последовательных сцен."
        )

        # 1 запрос без автоповтора на таймауте — не сжигаем кредиты дважды
        try:
            raw = _call_creative(
                self._client(),
                system,
                user_msg,
                max_tokens=4200,
                temperature=0.80,
            )
            parsed = _parse_story_json(raw)
            if parsed and len(parsed.get("pages") or []) >= STORY_PAGES_COUNT:
                plan_norm = _normalize_plan(parsed, clean_name, theme.label, plot, seed_title, gender=gender)
                plan_norm.archetype_id = chosen_arch
                plan_norm.hero_outfit = outfit_anchor or str(parsed.get("hero_outfit") or "").strip()[:180]
                plan_norm.main_companion = comp_anchor or str(parsed.get("main_companion") or "").strip()[:180]
                plan_norm.key_artifact = artifact_anchor
                plan_norm.world_landmark = landmark_anchor
                plan_norm.supporting_character = support_anchor
                if clean_outline:
                    plan_norm.plot_outline = clean_outline
                return plan_norm
        except Exception as exc:
            log.warning("story_writer LLM draft failed cleanly: %s", exc)

        fb = _fallback_story_plan(
            hero_name=clean_name,
            gender=gender,
            theme_world=theme.world_hint,
            plot=plot,
            facts=clean_facts,
            seed_title=seed_title,
        )
        fb.archetype_id = chosen_arch
        if outfit_anchor:
            fb.hero_outfit = outfit_anchor
        if comp_anchor:
            fb.main_companion = comp_anchor
        fb.key_artifact = artifact_anchor
        fb.world_landmark = landmark_anchor
        fb.supporting_character = support_anchor
        if clean_outline:
            fb.plot_outline = clean_outline
        return fb

    def polish_story(
        self,
        plan: StoryPlan,
        *,
        hero_name: str,
        age_id: str,
        gender: str = "",
        facts: str = "",
    ) -> StoryPlan:
        """Второй проход «Редактор-сказочник»: углубляет прозу, объём и живые детали перед критиком."""
        age = get_age(age_id)
        age_craft = _AGE_CRAFT_RULES.get(age.id, age.tone)
        clean_facts = _clean_facts_phrase(facts)
        gender_label, gender_rule = _gender_prompt_rule(gender, hero_name)
        system = (
            "Ты — главный литературный редактор лучшего детского издательства («Поляндрия» / «МиФ»). "
            "Не меняя сюжет и количество страниц (ровно 10), преврати текст в сочную, тёплую художественную прозу для чтения вслух:\n"
            f"• Каждая страница обязана иметь объём {age.words_per_page} (не короче {age.min_words} слов).\n"
            f"• {gender_rule}\n"
            "• Убери все сухие канцеляриты и склейки анкеты; добавь краски, звуки, эмоции и короткие живые реплики.\n"
            "Отвечай СТРОГО одним JSON-объектом."
        )
        draft_payload = {
            "title": plan.title,
            "moral": plan.moral,
            "pages": [
                {"scene_title": p.get("scene_title", ""), "text": p.get("text", "")}
                for p in plan.pages[:STORY_PAGES_COUNT]
            ],
        }
        user_msg = (
            f"Герой: {hero_name} ({gender_label}). Возраст: {age.label} ({age_craft}).\n"
            f"Детали от семьи: {clean_facts or 'нет'}.\n\n"
            f"Черновик JSON:\n{json.dumps(draft_payload, ensure_ascii=False)}\n\n"
            "Верни улучшенный JSON: {\"moral\": \"...\", \"pages\": [{\"scene_title\": \"...\", \"text\": \"...\"}]} (ровно 10 страниц)."
        )
        try:
            raw = _call_creative(
                self._client(),
                system,
                user_msg,
                max_tokens=4600,
                temperature=0.68,
            )
            parsed = _parse_story_json(raw)
            new_pages = parsed.get("pages") if isinstance(parsed, dict) else None
            if isinstance(new_pages, list) and len(new_pages) >= STORY_PAGES_COUNT:
                merged: list[dict[str, str]] = []
                for idx, orig in enumerate(plan.pages[:STORY_PAGES_COUNT]):
                    edited = new_pages[idx] if isinstance(new_pages[idx], dict) else {}
                    s_title = str(edited.get("scene_title") or orig.get("scene_title") or f"Глава {idx + 1}").strip()[:60]
                    body = str(edited.get("text") or orig.get("text") or "").strip()
                    merged.append(
                        {
                            "scene_title": s_title,
                            "text": body,
                            "illustration_prompt": orig.get("illustration_prompt", ""),
                        }
                    )
                moral = _trim_sentence(str(parsed.get("moral") or plan.moral), 240)
                return StoryPlan(
                    title=plan.title,
                    moral=moral or plan.moral,
                    hero_visual=plan.hero_visual,
                    cover_scene_prompt=plan.cover_scene_prompt,
                    pages=merged,
                    cast_lock=plan.cast_lock,
                )
        except Exception as exc:
            log.info("story_writer polish skipped cleanly: %s", exc)
        return plan

    def critique_and_fix_story(
        self,
        plan: StoryPlan,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        gender: str = "",
        facts: str = "",
        key_artifact: str = "",
    ) -> StoryPlan:
        """Финальный агент-критик: проверяет род/склонения, объём, отсутствие двойников питомцев, артефакт обложки и мораль."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        clean_facts = _clean_facts_phrase(facts)
        gender_label, gender_rule = _gender_prompt_rule(gender, hero_name)
        suspected_typos = _find_suspected_name_typos(
            [str(p.get("text") or "") for p in plan.pages[:STORY_PAGES_COUNT]],
            hero_name,
            ignore_text=clean_facts,
        )
        typo_note = (
            f" ВНИМАНИЕ НА ОПИСКИ В ИМЕНИ: слова {suspected_typos} похожи на ошибку склонения имени «{hero_name}» — обязательно исправь!"
            if suspected_typos
            else ""
        )
        pet_ban = _pet_exclusion_rule(clean_facts)
        pet_rule = f" {pet_ban}" if pet_ban else ""
        art_note = f" Ключевой предмет с обложки ({key_artifact}) обязан реально работать в сюжете!" if key_artifact else ""
        system = (
            "Ты — строгий литературный критик, детский психолог и корректор высшего класса. "
            "Перед печатью подарочной книги проверь и при необходимости ИСПРАВЬ всю сказку из 10 глав по 4 критериям:\n"
            f"1) РОД И РУССКИЙ ЯЗЫК: {gender_rule} Исправь любую ошибку в окончаниях глаголов/прилагательных, падежах и буквах имени «{hero_name}»{typo_note} "
            "и корявую подстановку деталей из анкеты (никогда не оставляй «любил Есть ...» или сухие повторы).\n"
            f"2) ОБЪЁМ И РИТМ: каждая глава должна быть живой, цельной и содержать {age.words_per_page} (не менее {age.min_words} слов). "
            "Если какая-то глава короче, куцая или состоит из общих фраз — допиши полноценную сказочную сцену!\n"
            f"3) СВЯЗНОСТЬ И АНТИ-ДВОЙНИК: завязка (1–2) -> детали семьи и спутники (1–3) -> препятствие/встречный персонаж (4–6) -> "
            f"выбор героя (7) -> кульминация (8) -> тёплый финал (9–10). Все питомцы семьи действуют живо (не в переноске на груди всю книгу!).{pet_rule}{art_note} Гаджеты/хобби из брифа (например, телефон) СОХРАНЯЙ органично! Проверь, чтобы порядковые номера загадок/находок («вторая», «третья») строго сходились с прошлыми главами или замени их на нейтральные («новая загадка», «очередная страница»).\n"
            "4) НАЗВАНИЕ И МОРАЛЬ: если название книги уже утверждено — СОХРАНИ его без изменений! Мораль — 1 цельная законченная фраза (до 180 символов), без обрыва слов.\n"
            "Отвечай СТРОГО одним валидным JSON-объектом."
        )
        payload = {
            "title": plan.title,
            "moral": plan.moral,
            "pages": [
                {
                    "page": idx + 1,
                    "scene_title": p.get("scene_title", ""),
                    "text": p.get("text", ""),
                    "words": len(str(p.get("text") or "").split()),
                }
                for idx, p in enumerate(plan.pages[:STORY_PAGES_COUNT])
            ],
        }
        user_msg = (
            f"Герой: {hero_name}. Пол: {gender_label}. Возраст: {age.label}. Мир: {theme.label} ({theme.world_hint}).\n"
            f"Пожелания семьи: {clean_facts or 'нет'}.\n\n"
            f"Текст книги на проверку:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
            "Если ошибок и коротких глав нет — верни {\"title\": \"...\", \"moral\": \"...\", \"fixes\": []}.\n"
            "Если где-то есть ошибка рода/падежа/склейки или мало слов — верни ТОЛЬКО проблемные страницы в массиве fixes:\n"
            '{"title": "...", "moral": "...", "fixes": [{"page": 3, "scene_title": "...", "text": "..."}]}'
        )
        try:
            raw = _call_creative(
                self._client(),
                system,
                user_msg,
                max_tokens=2400,
                temperature=0.40,
            )
            parsed = _parse_story_json(raw)
            if isinstance(parsed, dict):
                merged = [dict(p) for p in plan.pages[:STORY_PAGES_COUNT]]
                new_pages = parsed.get("pages")
                fixes = parsed.get("fixes")
                changed = False
                if isinstance(new_pages, list) and len(new_pages) >= STORY_PAGES_COUNT:
                    for idx, orig in enumerate(merged):
                        item = new_pages[idx] if isinstance(new_pages[idx], dict) else {}
                        s_title = str(item.get("scene_title") or orig.get("scene_title") or f"Глава {idx + 1}").strip()[:60]
                        body = str(item.get("text") or orig.get("text") or "").strip()
                        merged[idx] = {
                            "scene_title": s_title,
                            "text": body,
                            "illustration_prompt": orig.get("illustration_prompt", ""),
                        }
                    changed = True
                elif isinstance(fixes, list):
                    for item in fixes:
                        if not isinstance(item, dict):
                            continue
                        try:
                            p_idx = int(item.get("page") or 0) - 1
                        except (TypeError, ValueError):
                            continue
                        if 0 <= p_idx < len(merged):
                            orig = merged[p_idx]
                            s_title = str(item.get("scene_title") or orig.get("scene_title") or "").strip()[:60]
                            body = str(item.get("text") or "").strip()
                            if body:
                                merged[p_idx] = {
                                    "scene_title": s_title or orig.get("scene_title", ""),
                                    "text": body,
                                    "illustration_prompt": orig.get("illustration_prompt", ""),
                                }
                    changed = True
                if changed:
                    # Сохраняем утверждённое на обложке название, чтобы стр. 1 и стр. 12 не расходились
                    kept_title = (plan.title or "").strip() or str(parsed.get("title") or "").strip()
                    moral = _trim_sentence(str(parsed.get("moral") or plan.moral), 240)
                    return StoryPlan(
                        title=kept_title[:80] or plan.title,
                        moral=moral or plan.moral,
                        hero_visual=plan.hero_visual,
                        cover_scene_prompt=plan.cover_scene_prompt,
                        pages=merged,
                        cast_lock=plan.cast_lock,
                        song_prompt=plan.song_prompt,
                        archetype_id=plan.archetype_id,
                        hero_outfit=plan.hero_outfit,
                        main_companion=plan.main_companion,
                        plot_outline=list(plan.plot_outline or []),
                        key_artifact=plan.key_artifact,
                        world_landmark=plan.world_landmark,
                        supporting_character=plan.supporting_character,
                    )
        except Exception as exc:
            log.info("story_writer critic skipped cleanly: %s", exc)
        return plan

    def direct_illustrations(
        self,
        plan: StoryPlan,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        style_id: str,
        gender: str = "",
        facts: str = "",
    ) -> StoryPlan:
        """Режиссёрская раскадровка: 10 живых сюжетных сцен с конкретными деталями главы, разными планами, светом и эмоциями."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        style = get_style(style_id)
        is_girl = _resolve_is_girl(gender, hero_name)
        g_word = "girl" if is_girl is True else ("boy" if is_girl is False else "child")
        clean_facts = _clean_facts_phrase(facts)
        shots_text = "\n".join(_PAGE_SHOT_DIRECTIVES)
        system = (
            "You are a World-Class Children's Picture-Book Director & Storyboard Artist (Pixar / Studio Ghibli visual storytelling level). "
            "Your #1 job is preventing repetitive waist-up cover clones across the 10 chapters! Every illustration MUST visually tell THAT specific chapter's concrete event, location, props, light, and emotion:\n"
            f"1) Create a concise English `cast_lock`: SINGLE {g_word} hero in cover outfit + exact fixed breed/colors/accessories of recurring companions from the story "
            "(zero rooms or poses inside `cast_lock`).\n"
            "2) Write 10 VIVID, SCENE-SPECIFIC English `illustration_prompt` paragraphs (55–80 words each) strictly following BOTH each Russian chapter text AND the 10-shot camera blueprint below:\n"
            "   • STRICT ANTI-CLONE COMPOSITION & VARIETY GUARD: NEVER line up hero + pets in a static waist-up front portrait staring at the camera! Follow the chapter's assigned shot scale & angle (wide full-body landscape 25-35% hero height, low-angle upward shot, over-the-shoulder view, dramatic shadow-and-light passage, close hand/action moment). Limit desk/table/lectern scenes to AT MOST 2 out of 10 chapters across the entire book — vary postures (kneeling, climbing, running, reaching upward, sitting on floor/bench, looking from behind).\n"
            "   • EXACT STORY ACTION, PROPS & SUPPORTING CHARACTER CONSISTENCY: Describe what the hero's hands are doing (drawing in glowing sketchbook/phone, holding artifact, grabbing harness, opening locked hatch) and exact species/positions of active companions (moving freely — NO chest pet-carrier bags!). Place `supporting_character` mainly in chapters where they appear in the Russian text (at most a subtle tiny distant world background cameo if genuinely motivated — STRICTLY NEVER inside opening Chapter 1 indoor home scenes or unrelated rooms before they meet!). Whenever ANY supporting character appears ANYWHERE in the scene (foreground OR distant path/window/doorway), ALWAYS spell out their FULL fixed age, gender, hair, and outfit in THAT chapter's `illustration_prompt` (e.g., `'elderly white-haired librarian Miron with lavender mustache in dark vest'`), NEVER bare name `'Miron'` or bare role alone. Strictly NEVER invent unmentioned random children/teenagers in background or describe 'thousands of clones/copies of hero'!\n"
            "   • EXACT SETTING, WEATHER, SEASON & LIGHTING: Match the chapter's mood, season, and environment faithfully! Explicitly specify what season/weather shows OUTSIDE any indoor windows/doorways matching THIS chapter text (e.g., `'lush green summer birch trees outside after rain'`, `'golden autumn woods'`, or `'snowy winter eaves'`) so a summer home scene NEVER accidentally draws snowdrifts outside — keep the cover's season UNLESS the Russian chapter text explicitly calls for winter/snow or a seasonal time-skip, in which case shift clearly to that new season! When text mentions extinguished lamps, dark windows, shadows, or blackout twilight, render dim chiaroscuro darkness and dark windows around a small focal light — NEVER recycle bright sunlit or warmly lit studio rooms on dark scenes.\n"
            "   • GROUNDED PHYSICS & ANATOMY: Houses/wells stand on dry ground next to water; fish stay in water; AT MOST ONE held item per hand/scene.\n"
            "Reply STRICTLY with one valid JSON object without markdown."
        )
        scenes_brief = [
            {
                "page": idx + 1,
                "scene_title": p.get("scene_title", ""),
                "text": p.get("text", ""),
            }
            for idx, p in enumerate(plan.pages[:STORY_PAGES_COUNT])
        ]
        user_msg = (
            f"Title: {plan.title}\n"
            f"Hero: {hero_name} ({g_word}, age: {age.label})\n"
            f"Theme world: {theme.label} — {theme.world_hint}\n"
            f"Art style: {style.label} — {style.short_hint}\n"
            f"Key cover artifact: {plan.key_artifact or 'see cover'}\n"
            f"Key landmark: {plan.world_landmark or 'see story'}\n"
            f"Supporting character: {plan.supporting_character or 'see chapter text'}\n"
            f"User facts/companions/props (exact count & hobbies/gadgets preserved): {clean_facts or 'none specified'}\n"
            f"Existing hero_visual: {plan.hero_visual}\n"
            f"Cover scene ALREADY used (NEVER repeat this pose/setting on pages 1-10!): {plan.cover_scene_prompt}\n\n"
            f"MANDATORY 10-SHOT CAMERA & LIGHTING BLUEPRINT:\n{shots_text}\n\n"
            f"Story pages:\n{json.dumps(scenes_brief, ensure_ascii=False)}\n\n"
            "Return JSON strictly:\n"
            "{\n"
            '  "cast_lock": "Concise English outfit + exact recurring companions look ONLY (zero backdrops/poses)",\n'
            '  "supporting_visual": "Exact fixed English visual passport for supporting_character (age, gender, hair/beard/glasses, outfit — e.g. \'elderly white-haired librarian Miron with lavender mustache in dark ink waistcoat\', 8-18 words, or empty if none)",\n'
            '  "song_prompt": "Готовое описание песни/колыбельной для Suno на русском (250-400 симв.: имя/пол героя, питомцы, название и настроение сказки)",\n'
            '  "pages": [\n'
            '    {"page": 1, "illustration_prompt": "Detailed 55-80 word English visual brief matching shot #1, exact action, props, companions in motion, exact setting, time-of-day lighting, and authentic emotion, NO text"}\n'
            "  ]\n"
            "}\n"
            f"Must contain exactly {STORY_PAGES_COUNT} items in `pages`."
        )
        try:
            raw = _call_technical(
                self._client(),
                system,
                user_msg,
                max_tokens=3600,
                temperature=0.72,
            )
            parsed = _parse_story_json(raw)
            new_pages = parsed.get("pages") if isinstance(parsed, dict) else None
            if isinstance(new_pages, list) and len(new_pages) >= STORY_PAGES_COUNT:
                cast_lock = str(parsed.get("cast_lock") or plan.hero_visual).strip()[:280]
                supporting_visual = " ".join(str(parsed.get("supporting_visual") or "").split()).strip()[:200]
                song_prompt = " ".join(str(parsed.get("song_prompt") or "").split()).strip(" \"'«»")[:900]
                directed: list[dict[str, str]] = []
                for idx, orig in enumerate(plan.pages[:STORY_PAGES_COUNT]):
                    item = new_pages[idx] if isinstance(new_pages[idx], dict) else {}
                    ill = str(item.get("illustration_prompt") or orig.get("illustration_prompt") or "").strip()
                    ill = _reinforce_supporting_prompt(
                        ill,
                        supporting_character=plan.supporting_character,
                        supporting_visual=supporting_visual,
                        hero_name=hero_name,
                    )
                    directed.append(
                        {
                            "scene_title": orig.get("scene_title", f"Глава {idx + 1}"),
                            "text": orig.get("text", ""),
                            "illustration_prompt": ill,
                        }
                    )
                return StoryPlan(
                    title=plan.title,
                    moral=plan.moral,
                    hero_visual=cast_lock or plan.hero_visual,
                    cover_scene_prompt=plan.cover_scene_prompt,
                    pages=directed,
                    cast_lock=cast_lock,
                    song_prompt=song_prompt,
                    archetype_id=plan.archetype_id,
                    hero_outfit=plan.hero_outfit,
                    main_companion=plan.main_companion,
                    plot_outline=list(plan.plot_outline or []),
                    key_artifact=plan.key_artifact,
                    world_landmark=plan.world_landmark,
                    supporting_character=plan.supporting_character,
                    supporting_visual=supporting_visual,
                )
        except Exception as exc:
            log.info("story_writer direct_illustrations fallback used: %s", exc)
        return plan

    def build_song_brief(
        self,
        plan: StoryPlan,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        gender: str = "",
        facts: str = "",
    ) -> str:
        """Готовит персональный бриф для создания песни/колыбельной по мотивам этой сказки."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        gender_label, _ = _gender_prompt_rule(gender, hero_name)
        clean_facts = _clean_facts_phrase(facts)
        synopsis = " | ".join(
            f"{p.get('scene_title', '')}: {' '.join(str(p.get('text') or '').split()[:18])}"
            for p in plan.pages[:STORY_PAGES_COUNT]
        )
        system = (
            "Ты — музыкальный продюсер детских песен и колыбельных. "
            "Напиши 1 ёмкое, тёплое техническое задание на русском языке (300–450 символов, без заголовков и JSON), "
            "которое сразу вставляется в поле «Идея песни» на сайте. "
            "Обязательно вплети имя и пол героя, название сказки, ключевых друзей/питомцев, главное волшебное событие, "
            "мораль и подходящее музыкальное звучание (для 1–6 лет — нежную колыбельную или добрую песенку; для 7+ — светлую приключенческую балладу)."
        )
        user_msg = (
            f"Сказка: «{plan.title}»\n"
            f"Герой: {hero_name} ({gender_label}, {age.label})\n"
            f"Мир: {theme.label}\n"
            f"Детали/питомцы: {clean_facts or 'нет'}\n"
            f"Мораль: {plan.moral}\n"
            f"Конспект сюжета: {synopsis}\n\n"
            "Напиши готовый текст для поля «Идея песни» (3–5 красивых предложений):"
        )
        try:
            brief = _call_technical(
                self._client(),
                system,
                user_msg,
                max_tokens=500,
                temperature=0.72,
            )
            cleaned = " ".join((brief or "").split()).strip(" \"'«»")
            if len(cleaned) >= 60:
                return cleaned[:900]
        except Exception as exc:
            log.info("story_writer build_song_brief fallback used: %s", exc)
        return fallback_song_brief(
            title=plan.title,
            hero_name=hero_name,
            gender=gender,
            age_id=age_id,
            moral=plan.moral,
            facts=clean_facts,
        )

    def _run_vision_inspect(
        self,
        image_bytes: bytes,
        *,
        expected_desc: str = "",
        ref_photo_path: Path | None = None,
        chapter_text: str = "",
        expected_title: str = "",
        supporting_character: str = "",
        extract_lock: bool = False,
    ) -> tuple[bool, str, dict[str, str]]:
        """Общий двухкадровый Vision QA вызов (в т.ч. с извлечением одежды/спутника обложки за 0 лишних токенов)."""
        if not image_bytes:
            return True, "", {}
        if self._llm is not None and not callable(getattr(self._llm, "complete_with_image", None)):
            return True, "", {}
        try:
            from backend import settings
            from backend.services.kie_client import KieClient
        except Exception:
            return True, "", {}

        if self._llm is None and not getattr(settings, "KIE_API_KEY", ""):
            return True, "", {}

        try:
            from PIL import Image

            with Image.open(BytesIO(image_bytes)) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((768, 768))
                buf = BytesIO()
                rgb.save(buf, format="JPEG", quality=82, optimize=True)
                jpeg_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return True, "", {}

        data_url = f"data:image/jpeg;base64,{jpeg_b64}"
        extra_urls: list[str] = []
        if ref_photo_path and isinstance(ref_photo_path, Path) and ref_photo_path.is_file():
            try:
                from PIL import Image

                with Image.open(ref_photo_path) as ref_im:
                    ref_rgb = ref_im.convert("RGB")
                    ref_rgb.thumbnail((384, 384))
                    rbuf = BytesIO()
                    ref_rgb.save(rbuf, format="JPEG", quality=78, optimize=True)
                    ref_b64 = base64.b64encode(rbuf.getvalue()).decode("ascii")
                    extra_urls.append(f"data:image/jpeg;base64,{ref_b64}")
            except Exception:
                pass

        has_ref = bool(extra_urls)
        clean_expected_title = " ".join((expected_title or "").split()).strip()
        is_cover = bool(clean_expected_title)
        ref_intro = (
            "Image 1 is the generated storybook cover/illustration. Image 2 is the original reference photo of the real main hero."
            if has_ref
            else "Inspect the generated children's storybook artwork."
        )
        text_rule = (
            "5) Cyrillic cover text & anti-mockup check: verify the Russian title on Image 1 spells EXACTLY "
            f'"{clean_expected_title}" without corrupted, missing, or swapped Cyrillic letters, AND confirm Image 1 is flat front cover artwork (FAIL if showing hands holding a book, wooden table, blanket, or angled 3D book mockup).'
            if is_cover
            else (
                "5) Unwanted text leakage: fail if large cover title words, golden ribbons/title plaques from the book cover, or garbled text captions appear anywhere on this interior illustration.\n"
                "6) Supporting cast & scene accuracy: verify ANY secondary person or animal appearing ANYWHERE in frame (foreground OR distant background/path/window) strictly matches both Chapter text and Story supporting character profile: "
                "FAIL IMMEDIATELY if an elderly/adult supporting character (e.g., old librarian Miron / старушка / мастер) is rendered as a young boy, girl, or teen, if an unmentioned random child/teen appears in the background, or if a creature is drawn as a duplicate of the hero's own pet.\n"
                "7) Scene fidelity check: fail ONLY if the lighting/setting blatantly contradicts the Scene brief (e.g., brief calls for a dark narrow passage/alley, extinguished lights/dark windows, or wide distant city shot, yet the image is a bright sunny balcony cover portrait clone or brightly lit daytime room)."
            )
        )
        json_schema = (
            '{"ok": true, "hero_outfit": "exact outfit colors/garment visibly worn by hero on cover (8-16 words English)", "main_companion": "exact animal/companion species & colors visible on cover (5-12 words English, or empty)"} '
            'OR {"ok": false, "defect": "short English fix instruction"}'
            if (is_cover and extract_lock)
            else '{"ok": true} OR {"ok": false, "defect": "short English fix instruction"}'
        )
        system = (
            "You are a focused Visual Quality Inspector for a printed personalized storybook. "
            f"{ref_intro} Report ONLY unmistakable glaring defects:\n"
            "1) Hero identity, age & doll break: the main hero turned into a completely wrong age (e.g. adult from Image 2 shrunk into a small child doll), "
            "or became a yellow-skinned/plastic mannequin instead of natural illustrated human features matching Image 2 (artistic watercolor/clay/knit styling of clothes/scenery IS normal!).\n"
            "2) Unintended hero clones: two or more identical copies/clones of the main hero appearing anywhere in the frame (foreground, middle-ground crowd, or background — ignore ONLY at most ONE realistic reflection inside a single mirror or water surface).\n"
            "3) Glaring anatomy error: a human has 3+ arms/hands, fused/mangled giant hands, unnaturally tiny stunted arms, 2 heads, or an animal has 5+ legs.\n"
            "4) Impossible scene physics: a stone well or indoor house furniture submerged inside open lake water, or a swimming fish floating high in mid-air inside dry woods.\n"
            f"{text_rule}\n"
            "Do NOT reject artistic medium textures, normal minor background details, or plot-consistent companions. Only fail unmistakable glaring defects.\n"
            f"Reply STRICTLY with one JSON object: {json_schema}"
        )
        ctx_text = f" Chapter text (Russian): {' '.join((chapter_text or '').split())[:900]}." if chapter_text else ""
        clean_support = " ".join((supporting_character or "").split()).strip()[:260]
        support_ctx = (
            f" Story supporting character profile (if ANY second human appears in foreground, background path, or window, verify exact age/gender/features match this profile): {clean_support}."
            if (clean_support and not is_cover)
            else ""
        )
        title_ask = f' Check exact Russian spelling of cover title "{clean_expected_title}".' if is_cover else " Check that zero title text/letters leaked onto scene, background/window figures match supporting profile, and cast matches Chapter text."
        user_msg = (
            f"Scene brief: {(expected_desc or 'children storybook illustration')[:300]}.{support_ctx}{ctx_text}{title_ask}\n"
            "Check hero age/likeness, hero count, arms/hands, cast/physics, and text rule. Pass unless a glaring defect exists."
        )
        models = tuple(getattr(settings, "STORY_VISION_MODELS", ()) or ("gpt-5-2", "gemini-3-pro"))
        client = self._llm if self._llm is not None else KieClient()
        call_kwargs: dict[str, object] = {
            "max_tokens": 220 if (is_cover and extract_lock) else 160,
            "temperature": 0.0,
            "model": "",
            "timeout": 25,
        }
        if extra_urls:
            call_kwargs["extra_image_urls"] = extra_urls
        for model_name in models:
            try:
                call_kwargs["model"] = model_name
                raw = client.complete_with_image(
                    system,
                    user_msg,
                    data_url,
                    **call_kwargs,
                )
                parsed = _parse_story_json(raw)
                if isinstance(parsed, dict) and "ok" in parsed:
                    if bool(parsed.get("ok")) is False:
                        defect = " ".join(str(parsed.get("defect") or "Keep exact single hero likeness/age and fix anatomy or scene physics").split())[:220]
                        return False, defect, {}
                    passport: dict[str, str] = {}
                    outfit = " ".join(str(parsed.get("hero_outfit") or "").split()).strip()[:180]
                    comp = " ".join(str(parsed.get("main_companion") or "").split()).strip()[:180]
                    if outfit:
                        passport["hero_outfit"] = outfit
                    if comp:
                        passport["main_companion"] = comp
                    return True, "", passport
            except Exception as exc:
                log.info("story Vision QA %s failed (non-blocking): %s", model_name, exc)
        return True, "", {}

    def inspect_story_image(
        self,
        image_bytes: bytes,
        *,
        expected_desc: str = "",
        ref_photo_path: Path | None = None,
        chapter_text: str = "",
        expected_title: str = "",
        supporting_character: str = "",
    ) -> tuple[bool, str]:
        """Двухкадровый Vision QA критик: проверяет лицо/возраст, клонов, анатомию, орфографию обложки, каст и утечки букв.

        Всегда fail-open `(True, "")` при отсутствии ключа Kie или сетевом сбое.
        """
        ok, defect, _ = self._run_vision_inspect(
            image_bytes,
            expected_desc=expected_desc,
            ref_photo_path=ref_photo_path,
            chapter_text=chapter_text,
            expected_title=expected_title,
            supporting_character=supporting_character,
            extract_lock=False,
        )
        return ok, defect

    def inspect_cover_and_extract_lock(
        self,
        image_bytes: bytes,
        *,
        expected_desc: str = "",
        ref_photo_path: Path | None = None,
        expected_title: str = "",
    ) -> tuple[bool, str, dict[str, str]]:
        """Проверяет готовую обложку И в том же вызове считывает фактическую одежду и спутника с картинки."""
        if (
            type(self).inspect_story_image is not StoryWriter.inspect_story_image
            and type(self).inspect_cover_and_extract_lock is StoryWriter.inspect_cover_and_extract_lock
        ):
            fn = self.inspect_story_image
            kwargs = {
                "expected_desc": expected_desc,
                "ref_photo_path": ref_photo_path,
                "expected_title": expected_title,
            }
            try:
                sig = inspect.signature(fn)
                if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                    kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
            except Exception:
                pass
            ok, defect = fn(image_bytes, **kwargs)
            return ok, defect, {}
        return self._run_vision_inspect(
            image_bytes,
            expected_desc=expected_desc,
            ref_photo_path=ref_photo_path,
            expected_title=expected_title,
            extract_lock=True,
        )


def story_needs_critic(
    plan: StoryPlan,
    *,
    age_id: str,
    gender: str = "",
    hero_name: str = "",
    facts: str = "",
) -> bool:
    """Быстрая бесплатная проверка качества черновика в Python, чтобы не гонять критика вхолостую."""
    if not plan or len(plan.pages) < STORY_PAGES_COUNT:
        return True
    age = get_age(age_id)
    min_words = max(18, int(age.min_words) - 8)
    is_girl = _resolve_is_girl(gender, hero_name)
    if len((plan.moral or "").strip()) < 12 or len((plan.title or "").strip()) < 3:
        return True
    page_texts: list[str] = []
    for page in plan.pages[:STORY_PAGES_COUNT]:
        text = str(page.get("text") or "").strip()
        page_texts.append(text)
        if len(text.split()) < min_words:
            return True
        if re.search(r"\bлюбил[ао]?\s+Есть\b|\bрядом\s+был[аи]?\s+У\s+нас\s+есть\b", text, re.IGNORECASE):
            return True
        # Грубая проверка смешения рода главного героя без других людей
        if is_girl is True and facts == "" and re.search(r"(?:^|[.!?]\s+)Он\s+(?:пошёл|пошел|сказал|увидел|понял|вернулся)\b", text):
            return True
        if is_girl is False and facts == "" and re.search(r"(?:^|[.!?]\s+)Она\s+(?:пошла|сказала|увидела|поняла|вернулась)\b", text):
            return True
    if _find_suspected_name_typos(page_texts, hero_name, ignore_text=facts):
        return True
    # Проверка на случайный ввод второго безымянного животного того же вида, что и питомец семьи
    low_facts = (facts or "").lower()
    joined_pages = " ".join(page_texts).lower()
    for _lbl, danger_stems in _detect_user_pet_species(facts):
        for stem in danger_stems:
            if stem in joined_pages and stem not in low_facts:
                return True
    return False


def _parse_story_json(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    text = _FENCE_RE.sub("", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    snippet = text[start : end + 1]
    for candidate in (snippet, re.sub(r",\s*([}\]])", r"\1", snippet)):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    return None


def _normalize_plan(
    data: dict,
    hero_name: str,
    _theme_label: str,
    plot,
    seed_title: str,
    *,
    gender: str = "",
) -> StoryPlan:
    title = (seed_title or str(data.get("title") or "")).strip() or _join_hero_title(hero_name, plot.title)
    if title.startswith(f"{hero_name} и ") and title[len(f"{hero_name} и "):].lstrip().lower().startswith(("как ", "где ", "когда ", "почему ")):
        title = _join_hero_title(hero_name, title[len(f"{hero_name} и "):])
    moral = str(data.get("moral") or "").strip() or plot.moral
    hero_visual = str(data.get("hero_visual") or "").strip() or "cozy fairytale adventurer outfit, joyful smile"
    cover_scene = str(data.get("cover_scene_prompt") or "").strip() or plot.summary

    clean_pages: list[dict[str, str]] = []
    for idx, item in enumerate((data.get("pages") or [])[:STORY_PAGES_COUNT], start=1):
        if not isinstance(item, dict):
            continue
        s_title = str(item.get("scene_title") or f"Глава {idx}").strip()[:60]
        body = str(item.get("text") or "").strip()
        ill = str(item.get("illustration_prompt") or "").strip()
        if not body:
            body = f"{hero_name} продолжает волшебное путешествие и с улыбкой открывает новое чудо на пути."
        if not ill:
            ill = f"Warm fairytale scene {idx} showing {hero_name} in a magical adventure."
        clean_pages.append(
            {
                "scene_title": s_title,
                "text": body,
                "illustration_prompt": ill,
            }
        )
    while len(clean_pages) < STORY_PAGES_COUNT:
        n = len(clean_pages) + 1
        clean_pages.append(
            {
                "scene_title": f"Глава {n}",
                "text": f"{hero_name} делает смелый шаг вперёд, а верные друзья помогают превратить доброту в настоящее чудо.",
                "illustration_prompt": f"Magical glowing storybook scene {n} with hero and friendly cute animals.",
            }
        )
    return StoryPlan(
        title=title[:80],
        moral=_trim_sentence(moral, 240),
        hero_visual=hero_visual[:240],
        cover_scene_prompt=cover_scene[:300],
        pages=clean_pages,
    )


def _fallback_story_plan(
    *,
    hero_name: str,
    gender: str = "",
    theme_world: str,
    plot,
    facts: str,
    seed_title: str,
) -> StoryPlan:
    title = (seed_title or "").strip() or _join_hero_title(hero_name, plot.title)
    if title.startswith(f"{hero_name} и ") and title[len(f"{hero_name} и "):].lstrip().lower().startswith(("как ", "где ", "когда ", "почему ", "кто ", "что ")):
        title = _join_hero_title(hero_name, title[len(f"{hero_name} и "):])
    clean_facts = _clean_facts_phrase(facts)
    is_girl = _resolve_is_girl(gender, hero_name) is True
    v_wygl = "выглянула" if is_girl else "выглянул"
    v_zam = "заметила" if is_girl else "заметил"
    v_pron = "она" if is_girl else "он"
    v_ob = "ей" if is_girl else "ему"
    v_pod = "подошла" if is_girl else "подошёл"
    v_nash = "нашла" if is_girl else "нашёл"
    v_ulib = "улыбнулась" if is_girl else "улыбнулся"
    v_osm = "осмотрелась" if is_girl else "осмотрелся"
    v_pod_d = "поддержала" if is_girl else "поддержал"
    v_uvid = "увидела" if is_girl else "увидел"
    v_pom = "помогла" if is_girl else "помог"
    v_pon = "поняла" if is_girl else "понял"
    v_vern = "вернулась" if is_girl else "вернулся"
    v_smel = "смелой" if is_girl else "смелого"
    v_rad = "обрадовалась" if is_girl else "обрадовался"

    fact_bit = (
        f" Рядом всегда были те, кто делал каждый день особенным: {clean_facts}."
        if clean_facts
        else f" В тёплом кармашке {hero_name} как талисман бережно хранил" + ("а любимую звёздочку-брелок." if is_girl else " любимую звёздочку-брелок.")
    )
    beats = (
        (
            "Золотой огонёк у окна",
            f"Ранним сказочным утром, когда воздух пах сосновыми иголками и свежей выпечкой, {hero_name} {v_wygl} в окно и {v_zam} крошечный золотой огонёк.{fact_bit} «Куда же ты зовёшь меня?» — шёпотом спросил"
            + ("а " if is_girl else " ")
            + f"{hero_name}, завязывая тёплый шарфик. Сердце билось от радостного предчувствия: впереди начиналось самое настоящее сказочное чудо.",
        ),
        (
            "Тропинка за порогом",
            f"Подойдя ближе к мягкому сиянию, {hero_name} {v_nash} гладкий серебряный камешек, от которого прямо к опушке тянулась искристая тропинка из золотой пыльцы. Вокруг раскрывался живой мир «{plot.title}»: ветви деревьев тихо звенели крошечными колокольчиками, а прохладный ветерок шептал добрые подсказки. «Смелее шаг вперёд — впереди ждёт тайна!» — словно пела сказочная дорога.",
        ),
        (
            "Верные спутники в пути",
            f"За поворотом лесной тропинки {hero_name} {v_uvid} очаровательных попутчиков с весёлыми, преданными глазами. Они радостно замахали лапками, словно давно ждали этой встречи и мечтали разделить большое приключение. Вместе сразу стало тепло и совсем не страшно: звонкие шутки летели над цветами, и бодрые шаги сами складывались в дружную сказочную песенку под утренним солнцем.",
        ),
        (
            "Тайна старого моста",
            f"Вскоре друзья вышли к резному мостику через серебряный ручей, где от порыва холодного ветра вдруг потухли все фонарики. {hero_name} внимательно {v_osm} вокруг, заметил"
            + ("а" if is_girl else "")
            + " тонкий узор из звёзд на старинных деревянных перилах и бережно дотронул"
            + ("ась" if is_girl else "ся")
            + " тёплой ладошкой до первого хрустального плафона. Над журчащей водой тут же зажёгся мягкий янтарный свет, освещая безопасный путь на другой берег.",
        ),
        (
            "Голоса волшебной долины",
            f"За старым мостом раскинулась удивительная цветущая долина, словно сошедшая со страниц старинной подарочной книги. Всё вокруг дышало добротой и тихо просило о заботе: вечерние облака переливались перламутром, а синие колокольчики на траве напевали чуть слышную колыбельную. {hero_name} {v_rad} таким чудесам и {v_ulib} спутникам: «Смотрите, как здесь светло — давайте скорее узнаем, кому нужна наша помощь!»",
        ),
        (
            "Озорной вихрь перемен",
            f"Неожиданно из-за сосен налетел озорной ветерок-шалунишка, высоко закружил в воздухе искристые снежинки и лепестки и спутал все светящиеся следы на путеводной карте. На миг показалось, что дорога безнадёжно потеряна и добрый праздник может не состояться. Но {hero_name} спокойно обнял"
            + ("а" if is_girl else "")
            + f" верных друзей, {v_pod_d} каждого тёплым ласковым словом — и густой туман послушно расступился, открыв далёкий маяк.",
        ),
        (
            "Выбор доброго сердца",
            f"На тихой тенистой поляне путники встретили растерявшегося малыша-светлячка, который потерял свой стеклянный фонарик и тихонько дрожал у корней большого дуба, не зная дороги к родному дому. Хотя вечерние часы уже торопили идти дальше к заветной цели, {hero_name} без малейших колебаний остановил"
            + ("ась" if is_girl else "ся")
            + f": {v_pom} бережно собрать все рассыпавшиеся золотые искорки и заботливо согрел"
            + ("а" if is_girl else "")
            + " крошечный огонёк в ладонях.",
        ),
        (
            "Главное волшебство",
            f"И в ту же секунду среди деревьев расцвела высокая арка живых чудес — зажглась не от громких заклинаний, а от чистого, отзывчивого сердца! Тёплый золотой свет залил всю долину, а {hero_name} с улыбкой {v_pon}: «{plot.moral}». Даже озорной ветер стих в восхищении, а далёкие звёзды вспыхнули на небе ярче прежнего.",
        ),
        (
            "Праздник тёплого света",
            f"Все жители волшебной долины собрались вместе на уютной лесной поляне, развесили сияющие гирлянды и устроили радостный праздник с душистым цветочным мёдом, румяными яблоками и горячим звёздным чаем в честь {v_smel}, щедрого сердца {hero_name}. «Спасибо тебе за искреннюю доброту, наш настоящий друг!» — наперебой шептали счастливые лесные звери, и {v_ob} стало невероятно светло и радостно на душе.",
        ),
        (
            "Уютное возвращение домой",
            f"Когда тёмное вечернее небо укрылось мягким бархатным одеялом из ярких созвездий, {hero_name} вместе со светлыми воспоминаниями о чудесном приключении благополучно {v_vern} в свою тёплую, родную комнату. Под любимым мягким пледом {v_pron} закрыл"
            + ("а" if is_girl else "")
            + " глаза с тихой, по-настоящему счастливой улыбкой — точно зная, что самые добрые сказки всегда рождаются в любящем сердце и живут совсем рядом.",
        ),
    )
    pages = [
        {
            "scene_title": sc_title,
            "text": sc_text,
            "illustration_prompt": (
                f"Scene {idx} of 10 in {theme_world}, candid storybook framing showing {hero_name} during '{sc_title}', "
                f"dynamic camera angle, warm magical storytelling light"
            ),
        }
        for idx, (sc_title, sc_text) in enumerate(beats, start=1)
    ]
    return StoryPlan(
        title=title[:80],
        moral=plot.moral[:180],
        hero_visual="cozy colorful fairytale adventurer outfit, bright friendly expression",
        cover_scene_prompt=f"{plot.summary} in {theme_world}",
        pages=pages,
    )
