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


@dataclass
class StoryPlan:
    title: str
    moral: str
    hero_visual: str
    cover_scene_prompt: str
    pages: list[dict[str, str]]  # [{"scene_title": ..., "text": ..., "illustration_prompt": ...}]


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
        f"Children's fairytale book cover artwork starring a main character matching the exact face, "
        f"hair, eyes, and likeness of the person in the reference photo (age group: {age_label}). "
        f"Setting: {theme.world_hint}. Story theme: {plot_title}. {extra}{detail_line}"
        f"Composition: {framing}, friendly vibrant storybook atmosphere, leave subtle clean breathing room "
        f"at the bottom edge for book title typography. "
        f"CRITICAL RULE: NO text, NO letters, NO words, NO logos, NO watermarks anywhere in the image."
    )


def build_page_illustration_prompt(
    *,
    scene_prompt: str,
    hero_visual: str,
    style_id: str,
    age_label: str,
    page_num: int,
) -> str:
    """Единый промпт для каждой из 10 страниц с сохранением внешности героя."""
    style = get_style(style_id)
    visual_anchor = f"Consistent hero appearance & outfit: {hero_visual}. " if hero_visual else ""
    return (
        f"{style.prompt_rule}. "
        f"Children's storybook illustration for page {page_num} of 10. "
        f"The main character must match the exact face, hair, and likeness of the person in the reference photos "
        f"(age group: {age_label}). {visual_anchor}"
        f"Scene action: {scene_prompt}. "
        f"Warm cohesive storybook palette, clear focal character, full-bleed scenic composition. "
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

        system = (
            "Ты — талантливый детский писатель и арт-директор иллюстрированных книг. "
            "Пиши тёплые, добрые, грамотные сказки на русском языке без единой опечатки, без жестокости и страшилок. "
            "Отвечай СТРОГО одним JSON-объектом без markdown-обёртки и пояснений."
        )
        user_msg = (
            f"Имя главного героя: {clean_name}\n"
            f"Возрастная группа: {age.label} ({age.tone})\n"
            f"Объём каждой страницы: {age.words_per_page}\n"
            f"Тема: {theme.label} ({theme.world_hint})\n"
            f"Сюжет: {plot.title} — {plot.summary}\n"
            f"Мораль: {plot.moral}\n"
            f"Стиль иллюстраций: {style.label}\n"
            f"Детали/увлечения от родителей: {clean_facts or 'не указаны'}\n"
            f"Своя идея (если есть): {clean_custom or 'нет'}\n"
            f"Желаемое название (если уже на обложке): {seed_title or 'придумай короткое яркое название (2–5 слов) с именем героя'}\n\n"
            "Сформируй JSON:\n"
            "{\n"
            '  "title": "Короткое название книги (2-5 слов, с именем героя)",\n'
            '  "moral": "1 тёплое предложение морали на русском",\n'
            '  "hero_visual": "Brief English visual description of hero consistent cozy outfit & friendly vibe (15-25 words)",\n'
            '  "cover_scene_prompt": "Brief English visual scene for book cover (20-35 words, no text)",\n'
            '  "pages": [\n'
            "    {\n"
            '      "scene_title": "Короткий заголовок главы на русском (2-4 слова)",\n'
            '      "text": "Текст страницы на русском строго в нужном объёме слов, обязательно упоминай имя героя по ходу истории, добрый финал на 10 странице",\n'
            '      "illustration_prompt": "Detailed English scene prompt describing action, setting, secondary cute characters, warm lighting (25-45 words, NO text)"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            f"Массив pages обязан содержать РОВНО {STORY_PAGES_COUNT} последовательных сцен от завязки до счастливого финала."
        )

        try:
            raw = self._client().complete(
                system,
                user_msg,
                max_tokens=3200,
                temperature=0.75,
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
    title = (seed_title or str(data.get("title") or "")).strip() or f"{hero_name} и {plot.title}"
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
    title = (seed_title or "").strip() or f"{hero_name} и {plot.title}"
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
