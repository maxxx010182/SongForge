"""Генерация текста сказки (10 сцен) и художественных промптов через LLM."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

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
) -> str:
    """Промпт для первой бесплатной обложки с лицом героя без искажённого ИИ-текста."""
    style = get_style(style_id)
    theme = get_theme(theme_id)
    variants = (
        "hero smiling brightly toward viewer in warm magical foreground",
        "hero gently holding a glowing storybook lantern or magical creature, looking warm and joyful",
        "hero exploring a magical doorway framed by enchanted nature, warm joyful portrait",
    )
    framing = variants[abs(int(variation_seed)) % len(variants)]
    detail_line = f"Personal story details to weave visually: {facts}. " if facts.strip() else ""
    extra = f"Scene focus: {scene_hint}. " if scene_hint.strip() else ""
    return (
        f"{style.prompt_rule}. "
        f"Children's fairytale book cover artwork starring a main character keeping the recognizable face, "
        f"hair shape, eyes, and likeness of the person in the reference photo (age group: {age_label}), "
        f"stylized seamlessly in the {style.label} art medium ({style.short_hint}). "
        f"Setting: {theme.world_hint}. Story theme: {plot_title}. {extra}{detail_line}"
        f"Composition: {framing}, friendly vibrant storybook atmosphere, leave subtle clean breathing room "
        f"at the bottom edge for book title typography. "
        f"Art medium fidelity: render character skin, hair, clothing, and background in the chosen artistic medium, never as a raw photo cutout. "
        f"CRITICAL RULE: NO text, NO letters, NO words, NO logos, NO watermarks anywhere in the image."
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
) -> str:
    """Единый промпт для каждой из 10 страниц: персонажи с обложки, но полностью новая сцена и ракурс."""
    style = get_style(style_id)
    cast_desc = (cast_lock or hero_visual or "").strip()
    visual_anchor = (
        f"Recurring characters cast to preserve: {cast_desc}. " if cast_desc else ""
    )
    if has_cover_ref:
        ref_rules = (
            "REFERENCE ROLES (STRICT): Reference image 1 is ONLY for the child hero's recognizable face, eyes, and hair shape "
            f"(age group: {age_label}). Reference image 2 is ONLY for consistent character outfit design and recurring "
            "companion pets/toys (keep their exact colors, species/type, and count when present in this scene). "
            "CRITICAL SCENE RULE: COMPLETELY IGNORE AND REPLACE the background, room, bedroom, bed, window, walls, shelf, "
            "and props from Reference image 2! DO NOT place characters back into the cover setting. "
        )
    else:
        ref_rules = (
            "The main character must keep the recognizable face, hair, and likeness of the person in the reference photo "
            f"(age group: {age_label}). "
        )
    return (
        f"{style.prompt_rule}. "
        f"Children's storybook illustration for scene {page_num} of 10. "
        f"{ref_rules}{visual_anchor}"
        f"NEW LOCATION, CAMERA ANGLE & ACTION: {scene_prompt}. "
        f"Candid storytelling composition: characters engaged inside the plot setting, never repeating a static straight-at-camera portrait. "
        f"Art medium fidelity: keep character and background united in the {style.label} medium ({style.short_hint}), never a raw photo cutout. "
        f"CRITICAL RULE: NO text, NO letters, NO captions, NO speech bubbles, NO watermarks in the image."
    )


class StoryWriter:
    """Пишет цельную 10-страничную сказку и промпты иллюстраций по анкете."""

    def __init__(self, llm=None) -> None:
        self._llm = llm

    def _client(self):
        return self._llm if self._llm is not None else get_llm_client()

    def draft_story(
        self,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        plot_id: str,
        style_id: str,
        facts: str = "",
        custom_idea: str = "",
        seed_title: str = "",
    ) -> StoryPlan:
        clean_name = (hero_name or "").strip()[:40] or "Малыш"
        clean_facts = (facts or "").strip()[:400]
        clean_custom = (custom_idea or "").strip()[:400]
        check_art_safety(clean_name, clean_facts, clean_custom, seed_title)

        age = get_age(age_id)
        theme = get_theme(theme_id)
        plot = get_plot(theme_id, plot_id)
        style = get_style(style_id)
        age_craft = _AGE_CRAFT_RULES.get(age.id, age.tone)
        beats_text = "\n".join(_BEAT_BLUEPRINT)

        system = (
            "Ты — выдающийся детский писатель-сказочник и художественный редактор иллюстрированных книг "
            "(на уровне лучших книг Андерсена, Туве Янссон и Джулии Дональдсон). "
            "Твой стиль — живой, образный, тёплый, музыкальный и безупречно грамотный по-русски. "
            "Категорически избегай казённых штампов («не растерялся», «вскоре они обнаружили», «мораль сей истории»), "
            "не читай нотации — показывай доброту, смелость или честность через живой выбор героя на страницах 7–8. "
            "Отвечай СТРОГО одним JSON-объектом без markdown-обёртки и пояснений."
        )
        user_msg = (
            f"Имя главного героя: {clean_name}\n"
            f"Возрастная специфика ({age.label}): {age_craft}\n"
            f"Объём каждой страницы: {age.words_per_page} (соблюдай ритм, не пиши сухие односложные подписи)\n"
            f"Мир и тема: {theme.label} ({theme.world_hint})\n"
            f"Сюжетная завязка: {plot.title} — {plot.summary}\n"
            f"Смысловой ориентир (вывод): {plot.moral}\n"
            f"Стиль иллюстраций: {style.label}\n"
            f"Личные детали героя от родителей (вплети органично в 1-й и 7–8-й главах как волшебный ключ): "
            f"{clean_facts or 'не указаны — придумай тёплую бытовую деталь (шарф, фонарик, карманный талисман)'}\n"
            f"Особая идея: {clean_custom or 'нет'}\n"
            f"Название книги: {seed_title or 'придумай поэтичное сказочное название (2–5 слов) с именем героя'}\n\n"
            f"ОБЯЗАТЕЛЬНАЯ ДРАМАТУРГИЯ ПО 10 РАЗВОРОТАМ:\n{beats_text}\n\n"
            "ХУДОЖЕСТВЕННЫЕ ПРАВИЛА:\n"
            "• Придумай колоритного верного спутника и сохраняй его внешность на страницах 3–9 (впиши в hero_visual и сцены).\n"
            "• Напиши 2–3 живые короткие реплики героев — сказку будут читать вслух перед сном.\n"
            "• Текст страницы и illustration_prompt дополняют друг друга (не пересказывают одно и то же сухо).\n\n"
            "Сформируй JSON:\n"
            "{\n"
            '  "title": "Поэтичное название (2-5 слов, с именем героя)",\n'
            '  "moral": "1 глубокая, тёплая, не банальная фраза-вывод о добре/дружбе/смелости на русском",\n'
            '  "hero_visual": "Brief English visual anchor: hero cozy outfit, colors + cute loyal companion appearance (20-35 words)",\n'
            '  "cover_scene_prompt": "Brief English visual scene for book cover with hero and companion (25-40 words, NO text)",\n'
            '  "pages": [\n'
            "    {\n"
            '      "scene_title": "Короткий красивый заголовок главы на русском (2-4 слова)",\n'
            '      "text": "Литературный текст страницы на русском с именем героя, сенсорными деталями и живым ритмом",\n'
            '      "illustration_prompt": "Rich English children-book scene prompt matching this beat (30-50 words, warm lighting, NO text)"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            f"Массив pages обязан содержать РОВНО {STORY_PAGES_COUNT} последовательных сцен."
        )

        try:
            raw = self._client().complete(
                system,
                user_msg,
                max_tokens=3600,
                temperature=0.78,
            )
            parsed = _parse_story_json(raw)
            if parsed and len(parsed.get("pages") or []) >= STORY_PAGES_COUNT:
                return _normalize_plan(parsed, clean_name, theme.label, plot, seed_title)
        except Exception as exc:
            log.warning("story_writer LLM fallback triggered: %s", exc)

        return _fallback_story_plan(
            hero_name=clean_name,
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
        facts: str = "",
    ) -> StoryPlan:
        """Второй проход «Редактор-сказочник» перед печатью: усиливает язык, эмоции и мораль."""
        age = get_age(age_id)
        age_craft = _AGE_CRAFT_RULES.get(age.id, age.tone)
        system = (
            "Ты — главный литературный редактор лучшего детского издательства. "
            "Тебе передан черновик 10-страничной сказки. Не меняя общий сюжет и количество страниц (ровно 10), "
            "отшлифуй каждый разворот: сделай речь певучей и живой, убери повторы и шаблонные фразы, "
            "углуби эмоциональный выбор героя на страницах 7–8 и сделай финал по-настоящему тёплым. "
            "Проверь орфографию и падежи имени героя. Отвечай СТРОГО одним JSON-объектом."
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
            f"Герой: {hero_name}. Возраст: {age.label} ({age_craft}). Объём страницы: {age.words_per_page}.\n"
            f"Детали от родителей: {facts or 'нет'}.\n\n"
            f"Черновик JSON:\n{json.dumps(draft_payload, ensure_ascii=False)}\n\n"
            "Верни улучшенный JSON того же формата: {\"moral\": \"...\", \"pages\": [{\"scene_title\": \"...\", \"text\": \"...\"}]} (ровно 10 страниц)."
        )
        try:
            raw = self._client().complete(
                system,
                user_msg,
                max_tokens=2800,
                temperature=0.65,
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
                moral = str(parsed.get("moral") or plan.moral).strip()[:180]
                return StoryPlan(
                    title=plan.title,
                    moral=moral or plan.moral,
                    hero_visual=plan.hero_visual,
                    cover_scene_prompt=plan.cover_scene_prompt,
                    pages=merged,
                )
        except Exception as exc:
            log.info("story_writer polish skipped cleanly: %s", exc)
        return plan

    def direct_illustrations(
        self,
        plan: StoryPlan,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        style_id: str,
        facts: str = "",
    ) -> StoryPlan:
        """Отдельный агент «Художник-иллюстратор»: делает 10 разных локаций и ракурсов без клонирования фона обложки."""
        age = get_age(age_id)
        theme = get_theme(theme_id)
        style = get_style(style_id)
        system = (
            "You are the Lead Children's Book Art Director & Storyboard Artist. "
            "You receive a 10-page illustrated story in Russian plus the cover description and user details. "
            "Your critical goal is visual variety and character continuity:\n"
            "1) Create a crisp English `cast_lock`: hero's consistent outfit colors + EXACT list/count/appearance "
            "of any recurring companions/pets/toys mentioned in `hero_visual` or `facts` (never add extra pets, never include furniture/rooms).\n"
            "2) Write 10 DISTINCT English visual `illustration_prompt` descriptions matching each page's Russian plot.\n"
            "   • EVERY page MUST feature a DIFFERENT camera angle/shot (wide panorama, over-the-shoulder trail view, "
            "medium playful crouching action, low-angle wonder gaze, doorway perspective, etc.) and candid interaction—NEVER 10 identical centered front-facing room portraits!\n"
            "   • Move characters out of the cover's room/backdrop across magical settings fitting `theme` and the chapter text "
            "(paths, meadows, bridges, starry hills, caves, workshops, celebrations, peaceful return).\n"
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
            f"Hero: {hero_name} (age: {age.label})\n"
            f"Theme world: {theme.label} — {theme.world_hint}\n"
            f"Art style: {style.label} — {style.short_hint}\n"
            f"User facts/companions/toys (preserve exact companions/count if any): {facts or 'none specified'}\n"
            f"Existing hero_visual: {plan.hero_visual}\n"
            f"Cover backdrop already used (DO NOT clone this room on pages 1–9): {plan.cover_scene_prompt}\n\n"
            f"Story pages:\n{json.dumps(scenes_brief, ensure_ascii=False)}\n\n"
            "Return JSON strictly:\n"
            "{\n"
            '  "cast_lock": "Short English description of hero outfit + exact recurring companions/toys (zero rooms/furniture)",\n'
            '  "pages": [\n'
            '    {"page": 1, "illustration_prompt": "Rich English Art-Director scene (35-55 words): distinct setting, distinct camera framing, candid action, lighting, NO text"}\n'
            "  ]\n"
            "}\n"
            f"Must contain exactly {STORY_PAGES_COUNT} items in `pages`."
        )
        try:
            raw = self._client().complete(
                system,
                user_msg,
                max_tokens=3000,
                temperature=0.72,
            )
            parsed = _parse_story_json(raw)
            new_pages = parsed.get("pages") if isinstance(parsed, dict) else None
            if isinstance(new_pages, list) and len(new_pages) >= STORY_PAGES_COUNT:
                cast_lock = str(parsed.get("cast_lock") or plan.hero_visual).strip()[:280]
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
                )
        except Exception as exc:
            log.info("story_writer direct_illustrations fallback used: %s", exc)
        return plan


def _parse_story_json(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    text = _FENCE_RE.sub("", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _normalize_plan(
    data: dict,
    hero_name: str,
    _theme_label: str,
    plot,
    seed_title: str,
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
        moral=moral[:180],
        hero_visual=hero_visual[:240],
        cover_scene_prompt=cover_scene[:300],
        pages=clean_pages,
    )


def _fallback_story_plan(
    *,
    hero_name: str,
    theme_world: str,
    plot,
    facts: str,
    seed_title: str,
) -> StoryPlan:
    title = (seed_title or "").strip() or _join_hero_title(hero_name, plot.title)
    fact_bit = f" Больше всего на свете {hero_name} любил {facts}." if facts else ""
    beats = (
        ("Необычное утро", f"Однажды солнечным утром {hero_name} выглянул в окно и заметил удивительный золотой огонёк.{fact_bit} Впереди ждало настоящее сказочное приключение!"),
        ("Знак в дороге", f"Подойдя ближе, {hero_name} нашёл маленькую сияющую подсказку. Она звала туда, где начиналась история «{plot.title}»."),
        ("Верный спутник", f"На лесной тропинке показался добрый зверёк с забавными ушками. Он обрадовался встрече и решил отправиться вместе с {hero_name}."),
        ("Первая загадка", f"Вскоре путники встретили старый мост из тёплого света. {hero_name} внимательно осмотрелся и сразу понял, как зажечь волшебные фонарики."),
        ("Чудесный мир", f"За мостом открылась страна невероятной красоты. {hero_name} улыбнулся: всё вокруг искрилось добротой и ждало смелого героя."),
        ("Трудное испытание", f"Вдруг поднялся озорной ветерок и перепутал следы на карте. Но {hero_name} не растерялся, поддержал друзей и нашёл правильный путь."),
        ("Помощь другу", f"По дороге они увидели маленького потерявшегося жителя сказочной страны. {hero_name} бережно помог ему добраться до дома."),
        ("Главное открытие", f"В награду за доброту открылась заветная дверь чудес. {hero_name} понял важный секрет: {plot.moral.lower()}."),
        ("Праздник света", f"Все жители волшебной долины собрались вместе и устроили радостный праздник в честь смелости и доброго сердца {hero_name}."),
        ("Счастливое возвращение", f"Когда зажглись вечерние звёзды, {hero_name} вернулся домой с тёплым огоньком счастья в душе — зная, что добрые чудеса всегда рядом."),
    )
    pages = [
        {
            "scene_title": sc_title,
            "text": sc_text,
            "illustration_prompt": (
                f"Scene {idx} of 10 in {theme_world}, showing the hero on the step '{sc_title}', "
                f"friendly fairytale mood, warm storytelling light"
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
