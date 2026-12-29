"""Генерация текста сказки (10 сцен) и художественных промптов через LLM."""

from __future__ import annotations

import base64
import inspect
import json
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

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

_BEAT_BLUEPRINT = (
    "1. Уютный мир и крючок: покажи героя через личную деталь/увлечение и первый огонёк чуда.",
    "2. Порог сказки: вход в волшебный мир через запахи, звуки и яркие краски.",
    "3. Верный спутник: встреча с обаятельным другом (со своим характером и забавной чертой).",
    "4. Тайна и цель: появляется важное доброе дело или загадка, ради которой стоит идти дальше.",
    "5. Первая попытка и живой диалог: лёгкое препятствие и тёплое общение героев.",
    "6. Ожидание и тупик: старый путь не работает — кажется, что чудо ускользает.",
    "7. Выбор сердца: моральная дилемма! Герой осознанно выбирает доброту/честность/заботу/смелость (опираясь на деталь из анкеты).",
    "8. Кульминация: именно добрый поступок с 7-й страницы пробуждает главное волшебство.",
    "9. Радость и тихий инсайт: благодарность друзей и живое осознание важной правды без скучной нотации.",
    "10. Уютный финал: возвращение домой, тёплое послевкусие чуда и ощущение защищённости.",
)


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
    """Промпт для полноформатной обложки 3:4 с выразительным ИИ-заголовком (без мокапа, стола и рук)."""
    style = get_style(style_id)
    theme = get_theme(theme_id)
    variants = (
        "hero smiling brightly in wonder, holding a warm glowing lantern or story object and looking upward toward the magical light",
        "hero in dynamic three-quarter storytelling pose looking joyfully toward a distant enchanted vista, warm expressive lighting",
        "hero framed gracefully inside a glowing enchanted doorway or nature arch, looking radiant and full of curiosity",
    )
    framing = variants[abs(int(variation_seed)) % len(variants)]
    detail_line = (
        f"Personal story pets/toys/props to include warmly beside the hero (pets, toys, props ONLY — NO extra humans/relatives): {facts}. "
        if facts.strip()
        else ""
    )
    extra = f"Scene focus: {scene_hint}. " if scene_hint.strip() else ""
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
        f"HERO LIKENESS: Star STRICTLY ONE main human hero keeping the recognizable face, hair shape, eyes, natural skin tone, and exact age group ({age_label}) from Reference image 1, dressed harmoniously in a storybook outfit matching the {style.label} medium ({style.short_hint}), never as a raw photo cutout. NEVER clone the hero or add extra humans/relatives. "
        f"Setting: {theme.world_hint}. Story theme: {plot_title}. {extra}{detail_line}"
        f"LAYOUT & DEPTH ZONES: Reserve the TOP 36–40% as deep, uncluttered high-contrast sky/canopy/twilight atmosphere softly framed at the outer upper edges with foliage, lanterns, arches, or thin golden corner borders so the title reads effortlessly; place the hero and companions in the LOWER 60% using {framing}, lush rim lighting, foreground depth leaves/sparkles, and distant glowing magical scenery. "
        f"{text_spec} "
        f"EXACT SPELLING & CLEANLINESS: Spell every Cyrillic letter EXACTLY as written above with crystal clarity; NEVER add author names, publisher logos, price badges, blurbs, extra captions, gibberish small text, or watermarks anywhere else."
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
    """Единый промпт для разворота 3:2: слева/справа сюжет с героем, противоположная сторона — светлая воздушная зона под текст."""
    style = get_style(style_id)
    cast_desc = (cast_lock or hero_visual or "").strip()
    visual_anchor = (
        f"Recurring characters cast to preserve: {cast_desc}. " if cast_desc else ""
    )
    text_side = "right" if (int(page_num) % 2 == 1) else "left"
    action_side = "left" if text_side == "right" else "right"
    if has_cover_ref and single_cover_ref:
        ref_rules = (
            "REFERENCE ROLES (STRICT): Reference image 1 is ONLY for keeping the hero's recognizable face, hair, "
            f"outfit design, art style, and cover companions (age group: {age_label}). "
            "ANTI-TEXT REFERENCE LOCK: Reference image 1 has Russian book title typography on it — COMPLETELY IGNORE and NEVER copy ANY letters, words, ribbons, crowns above titles, or corner border frames onto this scene! "
            "COMPLETELY IGNORE AND REPLACE the cover backdrop and any extra secondary creature NOT named in NEW LOCATION & ACTION below. "
        )
    elif has_cover_ref:
        ref_rules = (
            "REFERENCE ROLES (STRICT): Reference image 1 is ONLY for the hero's recognizable face, eyes, natural age proportions, and hair shape "
            f"(age group: {age_label}). Reference image 2 is ONLY for consistent outfit design, artistic style, and companions that ACTUALLY belong in THIS scene. "
            "ANTI-TEXT REFERENCE LOCK: Reference image 2 is a finished book cover with golden Russian title text — STRICTLY NEVER copy ANY text, letters, ribbons, or decorative title plaques from Reference image 2! "
            "CRITICAL SCENE & CAST RULE: COMPLETELY IGNORE AND REPLACE the cover room/backdrop and any extra secondary cover creature NOT explicitly named in NEW LOCATION & ACTION below! "
        )
    else:
        ref_rules = (
            "REFERENCE ROLE (STRICT): Reference image 1 is ONLY for keeping the single main hero's recognizable face, eyes, hair shape, "
            f"natural skin tone, and exact age group ({age_label}). "
            "Render STRICTLY ONE main hero matching Reference image 1 (NEVER duplicate/clone the hero, NEVER turn an adult into a child doll or yellow toy puppet). "
            "ALL outfit details, companions, animals, props, and scenery come strictly from the descriptions below. "
        )
    return (
        f"{style.prompt_rule}. "
        f"Wide full-bleed horizontal children's storybook spread illustration (3:2 aspect ratio) for chapter {page_num} of 10. "
        f"{ref_rules}{visual_anchor}"
        f"NEW LOCATION, CAMERA ANGLE & ACTION: {scene_prompt}. "
        f"BOOK SPREAD COMPOSITION ZONES (CRITICAL): Stage the hero and primary storytelling action inside the {action_side.upper()} ~58% of the canvas with vivid depth and candid emotion (never a stiff passport stare). "
        f"Across the {text_side.upper()} ~42% of the frame, fade seamlessly (zero hard dividing line!) into a soft, luminous airy expanse of sunlit sky, pastel clouds, sunlit snow mist, or pale parchment glow with gentle botanical/starry corner framing ONLY at the extreme outer top/bottom edges — leaving clean bright negative space in the {text_side} middle for printed story typography. "
        f"ANATOMY & PROP SAFETY: Every human character must have strictly TWO arms and TWO natural hands of realistic length and size "
        f"(NEVER 3 arms, extra limbs, or stunted/disproportionate tiny arms); animals have 4 natural paws; "
        f"hold AT MOST ONE object at a time (never combine multiple held props with reaching). "
        f"Art medium fidelity: keep character and background united in the {style.label} medium ({style.short_hint}), never a raw photo cutout. "
        f"CRITICAL RULE: ZERO text, NO letters, NO words, NO numbers, NO speech bubbles, NO watermarks anywhere in the image."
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
    ) -> StoryPlan:
        """Лёгкий быстрый шаг для бесплатной обложки (~400 токенов, <1 кр.): только название, мораль и сцена обложки."""
        clean_name = (hero_name or "").strip()[:40] or "Малыш"
        clean_facts = _clean_facts_phrase((facts or "").strip()[:400])
        clean_custom = (custom_idea or "").strip()[:400]
        check_art_safety(clean_name, clean_facts, clean_custom, seed_title)

        age = get_age(age_id)
        theme = get_theme(theme_id)
        plot = get_plot(theme_id, plot_id)
        style = get_style(style_id)
        gender_label, _ = _gender_prompt_rule(gender, clean_name)

        system = (
            "Ты — редактор детских иллюстрированных книг. Создай только концепцию для обложки (главы напишутся после заказа). "
            "Отвечай СТРОГО одним JSON-объектом без markdown-обёртки."
        )
        user_msg = (
            f"Герой: {clean_name} ({gender_label}, {age.label})\n"
            f"Мир: {theme.label} ({theme.world_hint})\n"
            f"Сюжет: {plot.title} — {plot.summary}\n"
            f"Смысл: {plot.moral}\n"
            f"Стиль: {style.label}\n"
            f"Детали/питомцы семьи: {clean_facts or 'нет'}\n"
            f"Идея: {clean_custom or 'нет'}\n\n"
            "Верни компактный JSON:\n"
            "{\n"
            '  "title": "Красивое книжное название на русском (2-5 слов, с именем героя)",\n'
            '  "moral": "1 тёплая законченная фраза-мораль на русском (до 180 символов целиком!)",\n'
            '  "hero_visual": "Brief English visual anchor: SINGLE main hero gender/age/outfit colors + optional pet/toy from user facts (NEVER add family relatives/extra humans) (20-35 words)",\n'
            '  "cover_scene_prompt": "Focused English book cover scene featuring ONLY the single main hero (+ up to 1 favorite pet/toy if in user facts) and world atmosphere — STRICTLY NO other humans, relatives, or crowded extra plot animals on cover (20-35 words, NO text)"\n'
            "}"
        )
        fallback_title = (seed_title or "").strip() or _join_hero_title(clean_name, plot.title)
        try:
            raw = _call_technical(
                self._client(),
                system,
                user_msg,
                max_tokens=650,
                temperature=0.72,
            )
            parsed = _parse_story_json(raw)
            if parsed:
                title = (seed_title or str(parsed.get("title") or "")).strip() or fallback_title
                if title.startswith(f"{clean_name} и ") and title[len(f"{clean_name} и "):].lstrip().lower().startswith(("как ", "где ", "когда ", "почему ", "кто ", "что ")):
                    title = _join_hero_title(clean_name, title[len(f"{clean_name} и "):])
                moral = _trim_sentence(str(parsed.get("moral") or "") or plot.moral, 240)
                hero_visual = str(parsed.get("hero_visual") or "").strip() or "cozy fairytale adventurer outfit, joyful smile"
                cover_scene = str(parsed.get("cover_scene_prompt") or "").strip() or f"{plot.summary} in {theme.world_hint}"
                raw_pages = parsed.get("pages")
                if isinstance(raw_pages, list) and len(raw_pages) >= STORY_PAGES_COUNT and all(str(p.get("text") or "").strip() for p in raw_pages[:STORY_PAGES_COUNT] if isinstance(p, dict)):
                    return _normalize_plan(parsed, clean_name, theme.label, plot, seed_title, gender=gender)
                return StoryPlan(
                    title=title[:80],
                    moral=moral,
                    hero_visual=hero_visual[:240],
                    cover_scene_prompt=cover_scene[:300],
                    pages=[],
                )
        except Exception as exc:
            log.info("story_writer cover outline fallback used: %s", exc)
        return StoryPlan(
            title=fallback_title[:80],
            moral=_trim_sentence(plot.moral, 240),
            hero_visual="cozy colorful fairytale adventurer outfit, bright friendly expression",
            cover_scene_prompt=f"{plot.summary} in {theme.world_hint}",
            pages=[],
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
        beats_text = "\n".join(_BEAT_BLUEPRINT)
        gender_label, gender_rule = _gender_prompt_rule(gender, clean_name)

        system = (
            "Ты — выдающийся детский писатель-сказочник и автор подарочных иллюстрированных книг "
            "(на уровне лучших книг Андерсена, Туве Янссон, Джулии Дональдсон и Свена Нурдквиста). "
            "Твой стиль — живой, образный, тёплый, певучий и безупречно грамотный по-русски. "
            "Каждая страница — это настоящая литературная мини-сцена на указанное количество слов с запахами, звуками, светом и живой речью, "
            "а не короткий сухой пересказ. "
            "Категорически избегай казённых штампов («не растерялся», «вскоре они обнаружили», «мораль сей истории»), "
            "и всегда соблюдай точный грамматический род героя и правильные русские падежи. "
            "Отвечай СТРОГО одним валидным JSON-объектом без markdown-обёртки и пояснений."
        )
        cover_anchor = (cover_scene_prompt or "").strip()
        visual_hint = (hero_visual or "").strip()
        user_msg = (
            f"Имя главного героя: {clean_name}\n"
            f"Пол героя: {gender_label}\n"
            f"ПРАВИЛО РОДА: {gender_rule}\n"
            f"Возрастная специфика ({age.label}): {age_craft}\n"
            f"ОБЪЁМ КАЖДОЙ СТРАНИЦЫ: {age.words_per_page} (минимум {age.min_words} слов на каждой из 10 страниц! Не пиши короткие отписки по 2 строки.)\n"
            f"Мир и тема: {theme.label} ({theme.world_hint})\n"
            f"Сюжетная завязка: {plot.title} — {plot.summary}\n"
            f"Утверждённая сцена обложки (читатель купил книгу с этой обложкой — сюжет обязан состыковаться с ней!): {cover_anchor or plot.summary}\n"
            f"Внешность и спутники с обложки: {visual_hint or 'согласуй с деталями семьи'}\n"
            f"Смысловой ориентир (вывод): {plot.moral}\n"
            f"Стиль иллюстраций: {style.label}\n"
            f"Личные детали/питомцы/игрушки героя от семьи (вплети органично и грамотно в правильном падеже в 1-й, 3-й и 7–8-й главах): "
            f"{clean_facts or 'не указаны — придумай тёплую бытовую деталь (вязаный шарф, фонарик, карманный талисман)'}\n"
            f"Особая идея: {clean_custom or 'нет'}\n"
            f"Название книги (УТВЕРЖДЕНО НА ОБЛОЖКЕ, НЕ МЕНЯТЬ): {seed_title or 'придумай поэтичное сказочное название (2–5 слов) с именем героя'}\n\n"
            f"ОБЯЗАТЕЛЬНАЯ ДРАМАТУРГИЯ ПО 10 РАЗВОРОТАМ:\n{beats_text}\n\n"
            "ХУДОЖЕСТВЕННЫЕ И ЛОГИЧЕСКИЕ ПРАВИЛА:\n"
            "• КРИТИЧНО ПРО ПИТОМЦЕВ: ВСЕ питомцы/игрушки, которых указала семья (и кто уже есть на обложке!), идут в путешествие ВМЕСТЕ с героем через главы 1–10! НИКОГДА не оставляй одного из питомцев «дома на подушке»!\n"
            "• КРИТИЧНО ПРО ОБЛОЖКУ: если на обложке уже есть сюжетный персонаж (например, Золотая рыбка или сова), он обязан реально участвовать в истории, а не исчезать!\n"
            "• Вставь живые короткие реплики героев — сказку будут читать вслух перед сном.\n"
            "• Текст страницы и illustration_prompt точно совпадают по событиям (если в тексте предмет унесло ветром — в кадре он улетает, а не лежит спокойно в руках).\n\n"
            "Сформируй JSON (иллюстрации распишет отдельный художник позже, пиши здесь только название, мораль, образ героя и 10 глав текста):\n"
            "{\n"
            '  "title": "Красивое книжное название (2-5 слов, с именем героя)",\n'
            '  "moral": "1 глубокая, тёплая, не банальная фраза-вывод о добре/дружбе/смелости на русском",\n'
            '  "hero_visual": "Brief English visual anchor: hero outfit colors, gender/age + exact companions (20-35 words)",\n'
            '  "cover_scene_prompt": "Brief English visual scene for book cover (20-30 words, NO text)",\n'
            '  "pages": [\n'
            "    {\n"
            '      "scene_title": "Короткий красивый заголовок главы на русском (2-4 слова)",\n'
            f'      "text": "Полноценный литературный фрагмент ({age.words_per_page}) с именем героя, диалогом, ощущениями и строгим соблюдением рода"\n'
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
                return _normalize_plan(parsed, clean_name, theme.label, plot, seed_title, gender=gender)
        except Exception as exc:
            log.warning("story_writer LLM draft failed cleanly: %s", exc)

        return _fallback_story_plan(
            hero_name=clean_name,
            gender=gender,
            theme_world=theme.world_hint,
            plot=plot,
            facts=clean_facts,
            seed_title=seed_title,
        )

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
    ) -> StoryPlan:
        """Финальный агент-критик: проверяет род/склонения, полноту объёма, связность сюжета и мораль."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        clean_facts = _clean_facts_phrase(facts)
        gender_label, gender_rule = _gender_prompt_rule(gender, hero_name)
        system = (
            "Ты — строгий литературный критик, детский психолог и корректор высшего класса. "
            "Перед печатью подарочной книги проверь и при необходимости ИСПРАВЬ всю сказку из 10 глав по 4 критериям:\n"
            f"1) РОД И РУССКИЙ ЯЗЫК: {gender_rule} Исправь любую ошибку в окончаниях глаголов/прилагательных, падежах имени «{hero_name}» "
            "и корявую подстановку деталей из анкеты (никогда не оставляй «любил Есть ...» или сухие повторы).\n"
            f"2) ОБЪЁМ И РИТМ: каждая глава должна быть живой, цельной и содержать {age.words_per_page} (не менее {age.min_words} слов). "
            "Если какая-то глава короче, куцая или состоит из общих фраз («сделал шаг, понял секрет») — допиши полноценную сказочную сцену!\n"
            "3) СВЯЗНОСТЬ И СЮЖЕТ: завязка (1–2) -> спутники/детали семьи (1–3) -> препятствие и тупик (5–6) -> "
            "добрый выбор героя (7) -> кульминация (8) -> тёплое завершение и смысл (9–10). Все питомцы семьи должны участвовать в истории, а не пропадать и не сидеть дома. "
            "Если в тексте говорится, что герой потерял предмет или кого-то нет рядом — сюжет должен быть логичным.\n"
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
        """Отдельный агент «Художник-иллюстратор»: 10 разных локаций и ракурсов без клонирования фона обложки."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        style = get_style(style_id)
        is_girl = _resolve_is_girl(gender, hero_name)
        g_word = "girl" if is_girl is True else ("boy" if is_girl is False else "child")
        clean_facts = _clean_facts_phrase(facts)
        system = (
            "You are the Lead Children's Book Art Director & Storyboard Artist. "
            "The image generator receives BOTH Reference image 1 (hero portrait photo for exact face, age, and likeness) "
            "AND Reference image 2 (approved book cover for consistent hero outfit design, exact artistic medium style, and cover pet/toy):\n"
            f"1) Create a clear English `cast_lock`: the SINGLE {g_word} hero wearing the exact outfit from the cover "
            "PLUS exact fixed species, fur/feather color, and outfit/accessory of EVERY recurring storybook companion "
            "(for example: `orange tabby cat wearing round gold glasses and a forest-green wool cape` — keep the EXACT same companion look across scenes!).\n"
            "2) Write 10 DISTINCT English `illustration_prompt` descriptions matching EACH Russian chapter verbatim:\n"
            "   • STRICT HERO & COVER TRANSFER: Begin EVERY scene naming `ONLY ONE main hero matching Reference 1 face/age and Reference 2 outfit` plus ONLY the animals/props appearing in THAT chapter's text. New chapter creatures (owls, fish, bunnies, firebirds) can appear cleanly in their chapters without breaking the hero's outfit.\n"
            "   • COMPLETELY NEW SCENE & CAMERA ANGLE: Replace the cover room/backdrop with a fresh plot location and dynamic angle on every page.\n"
            "   • GROUNDED PHYSICS & SPATIAL STAGING (CRITICAL): Stone wells, houses, oaks, trails, and cottages MUST sit on solid dry grassy/forest ground NEXT TO water — NEVER submerged inside lake water! "
            "Fish/aquatic creatures MUST stay inside water ponds/streams or splashing at the surface — NEVER float in mid-air inside dry forests.\n"
            "   • ANATOMY LIMIT: Characters hold AT MOST ONE item per scene; never combine two held props with reaching (prevents 3-arm artifacts).\n"
            "   • WIDE SPREAD READY: Describe scenery that naturally breathes into calm open sky/mist/clearing along one side so printed text can sit seamlessly over an airy atmospheric backdrop.\n"
            "Reply STRICTLY with one valid JSON object without markdown."
        )
        scenes_brief = [
            {
                "page": idx + 1,
                "scene_title": p.get("scene_title", ""),
                "text": p.get("text", ""),
                "old_prompt": p.get("illustration_prompt", ""),
            }
            for idx, p in enumerate(plan.pages[:STORY_PAGES_COUNT])
        ]
        user_msg = (
            f"Title: {plan.title}\n"
            f"Hero: {hero_name} ({g_word}, age: {age.label})\n"
            f"Theme world: {theme.label} — {theme.world_hint}\n"
            f"Art style: {style.label} — {style.short_hint}\n"
            f"User facts/companions/toys (preserve exact companions/count if any): {clean_facts or 'none specified'}\n"
            f"Existing hero_visual: {plan.hero_visual}\n"
            f"Cover backdrop already used (DO NOT clone this room on pages 1–9): {plan.cover_scene_prompt}\n\n"
            f"Story pages:\n{json.dumps(scenes_brief, ensure_ascii=False)}\n\n"
            "Return JSON strictly:\n"
            "{\n"
            '  "cast_lock": "Short English description of hero outfit + exact recurring companions/toys (zero rooms/furniture)",\n'
            '  "song_prompt": "Готовое описание песни/колыбельной для Suno на русском (250-400 симв.: имя/пол героя, питомцы, название и настроение сказки)",\n'
            '  "pages": [\n'
            '    {"page": 1, "illustration_prompt": "Rich English Art-Director scene (35-55 words): distinct setting, distinct camera framing, candid action, lighting, NO text"}\n'
            "  ]\n"
            "}\n"
            f"Must contain exactly {STORY_PAGES_COUNT} items in `pages`."
        )
        try:
            raw = _call_technical(
                self._client(),
                system,
                user_msg,
                max_tokens=2800,
                temperature=0.72,
            )
            parsed = _parse_story_json(raw)
            new_pages = parsed.get("pages") if isinstance(parsed, dict) else None
            if isinstance(new_pages, list) and len(new_pages) >= STORY_PAGES_COUNT:
                cast_lock = str(parsed.get("cast_lock") or plan.hero_visual).strip()[:280]
                song_prompt = " ".join(str(parsed.get("song_prompt") or "").split()).strip(" \"'«»")[:900]
                directed: list[dict[str, str]] = []
                for idx, orig in enumerate(plan.pages[:STORY_PAGES_COUNT]):
                    item = new_pages[idx] if isinstance(new_pages[idx], dict) else {}
                    ill = str(item.get("illustration_prompt") or orig.get("illustration_prompt") or "").strip()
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

    def inspect_story_image(
        self,
        image_bytes: bytes,
        *,
        expected_desc: str = "",
        ref_photo_path: Path | None = None,
        chapter_text: str = "",
        expected_title: str = "",
    ) -> tuple[bool, str]:
        """Двухкадровый Vision QA критик: проверяет лицо/возраст, клонов, анатомию, орфографию обложки и утечки букв в главы.

        Всегда fail-open `(True, "")` при отсутствии ключа Kie или сетевом сбое.
        """
        if not image_bytes:
            return True, ""
        # Если в конструктор передан офлайн/мок-клиент без vision-метода — не ходим в реальную сеть из тестов
        if self._llm is not None and not callable(getattr(self._llm, "complete_with_image", None)):
            return True, ""
        try:
            from backend import settings
            from backend.services.kie_client import KieClient
        except Exception:
            return True, ""

        if self._llm is None and not getattr(settings, "KIE_API_KEY", ""):
            return True, ""

        try:
            from PIL import Image

            with Image.open(BytesIO(image_bytes)) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((768, 768))
                buf = BytesIO()
                rgb.save(buf, format="JPEG", quality=82, optimize=True)
                jpeg_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return True, ""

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
            else "5) Unwanted text leakage: fail if large cover title words, golden ribbons/title plaques from the book cover, or garbled text captions appear anywhere on this interior illustration."
        )
        system = (
            "You are a focused Visual Quality Inspector for a printed personalized storybook. "
            f"{ref_intro} Report ONLY unmistakable glaring defects:\n"
            "1) Hero identity, age & doll break: the main hero turned into a completely wrong age (e.g. adult from Image 2 shrunk into a small child doll), "
            "or became a yellow-skinned/plastic mannequin instead of natural illustrated human features matching Image 2 (artistic watercolor/clay/knit styling of clothes/scenery IS normal!).\n"
            "2) Unintended hero duplicate: two identical copies/clones of the main hero standing side-by-side in the same foreground (ignore mirror/water reflections).\n"
            "3) Glaring anatomy error: a human has 3+ arms/hands, fused/mangled giant hands, unnaturally tiny stunted arms, 2 heads, or an animal has 5+ legs.\n"
            "4) Impossible scene physics: a stone well or indoor house furniture submerged inside open lake water, or a swimming fish floating high in mid-air inside dry woods.\n"
            f"{text_rule}\n"
            "Do NOT reject artistic medium textures, normal minor outfit variations, or plot-consistent companions. Only fail unmistakable glaring defects.\n"
            'Reply STRICTLY with one JSON object: {"ok": true} OR {"ok": false, "defect": "short English fix instruction"}'
        )
        ctx_text = f" Chapter text (Russian): {' '.join((chapter_text or '').split())[:260]}." if chapter_text else ""
        title_ask = f' Check exact Russian spelling of cover title "{clean_expected_title}".' if is_cover else " Check that zero title text/letters leaked onto scene."
        user_msg = (
            f"Scene brief: {(expected_desc or 'children storybook illustration')[:260]}.{ctx_text}{title_ask}\n"
            "Check hero age/likeness, hero count, arms/hands, physics, and text rule. Pass unless a glaring defect exists."
        )
        models = tuple(getattr(settings, "STORY_VISION_MODELS", ()) or ("gpt-5-2", "gemini-3-pro"))
        client = self._llm if self._llm is not None else KieClient()
        call_kwargs: dict[str, object] = {
            "max_tokens": 160,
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
                        return False, defect
                    return True, ""
            except Exception as exc:
                log.info("story Vision QA %s failed (non-blocking): %s", model_name, exc)
        return True, ""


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
    for page in plan.pages[:STORY_PAGES_COUNT]:
        text = str(page.get("text") or "").strip()
        if len(text.split()) < min_words:
            return True
        if re.search(r"\bлюбил[ао]?\s+Есть\b|\bрядом\s+был[аи]?\s+У\s+нас\s+есть\b", text, re.IGNORECASE):
            return True
        # Грубая проверка смешения рода главного героя без других людей
        if is_girl is True and facts == "" and re.search(r"(?:^|[.!?]\s+)Он\s+(?:пошёл|пошел|сказал|увидел|понял|вернулся)\b", text):
            return True
        if is_girl is False and facts == "" and re.search(r"(?:^|[.!?]\s+)Она\s+(?:пошла|сказала|увидела|поняла|вернулась)\b", text):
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
