"""AI-арт-директор и каталог шаблонов для генерации обложек и открыток."""

from __future__ import annotations

import re
from dataclasses import dataclass

from backend.logger import log
from backend.services.llm_factory import get_llm_client


@dataclass(frozen=True)
class ArtTemplate:
    id: str
    category: str  # song_cover | gift_card | general
    title: str
    subtitle: str
    default_aspect: str
    style_guide: str
    example_prompt: str
    icon: str = "fa-solid fa-wand-magic-sparkles"
    tint: str = "#eab308"

    def to_public(self) -> dict[str, str]:
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "subtitle": self.subtitle,
            "default_aspect": self.default_aspect,
            "example_prompt": self.example_prompt,
            "icon": self.icon,
            "tint": self.tint,
        }


ART_TEMPLATES: tuple[ArtTemplate, ...] = (
    # --- Обложки песен ---
    ArtTemplate(
        id="cover_cinematic",
        category="song_cover",
        title="Кинокадр и атмосфера",
        subtitle="Тёплый свет, глубина резкости, дух музыкального фильма",
        default_aspect="1:1",
        style_guide=(
            "Cinematic music album cover photography, dramatic warm golden-hour rim lighting, "
            "shallow depth of field, subtle 35mm film grain, rich atmospheric mood, clean composition"
        ),
        example_prompt="Ночная улица после дождя, тёплый свет фонаря и одинокий силуэт у окна",
        icon="fa-solid fa-film",
        tint="#f59e0b",
    ),
    ArtTemplate(
        id="cover_vinyl_retro",
        category="song_cover",
        title="Тёплый винил 90-х / 2000-х",
        subtitle="Ностальгия, аналоговые цвета, душевный романтический вайб",
        default_aspect="1:1",
        style_guide=(
            "Warm analog-era album artwork inspired by late 1990s photography and classic vinyl sleeves, "
            "soft tungsten glow, nostalgic color grading, tactile paper texture, intimate storytelling mood"
        ),
        example_prompt="Кассета на старом деревянном столе, тёплая лампа и гитара у окна на закате",
        icon="fa-solid fa-record-vinyl",
        tint="#fb923c",
    ),
    ArtTemplate(
        id="cover_neon_synth",
        category="song_cover",
        title="Неон и ночной драйв",
        subtitle="Контрастный свет, фиолетово-золотой неон, современный звук",
        default_aspect="1:1",
        style_guide=(
            "Modern stylish music single cover, vivid neon reflections on wet asphalt, "
            "deep obsidian shadows, amber and cyan highlights, sleek futuristic editorial look"
        ),
        example_prompt="Спорткар на ночной трассе под дождём в отражениях янтарного и синего неона",
        icon="fa-solid fa-bolt",
        tint="#a855f7",
    ),
    ArtTemplate(
        id="cover_rock_poster",
        category="song_cover",
        title="Рок-постер / Гранж",
        subtitle="Фактура бумаги, смелый контраст, энергия живого концерта",
        default_aspect="1:1",
        style_guide=(
            "Bold indie-rock album artwork, expressive textured collage and screen-print ink grain, "
            "high contrast, moody dramatic lighting, raw emotional energy"
        ),
        example_prompt="Электрогитара в дыму прожекторов на пустой сцене",
        icon="fa-solid fa-guitar",
        tint="#ef4444",
    ),
    ArtTemplate(
        id="cover_acoustic_minimal",
        category="song_cover",
        title="Акустика и минимализм",
        subtitle="Чистые формы, природный свет, интимное звучание",
        default_aspect="1:1",
        style_guide=(
            "Minimalist fine-art music cover, soft diffused morning sunlight, natural organic textures, "
            "plenty of breathing room, poetic calm composition"
        ),
        example_prompt="Солнечный зайчик на светлой стене и чашка кофе рядом с нотной тетрадью",
        icon="fa-solid fa-feather-pointed",
        tint="#10b981",
    ),
    # --- Открытки и подарки ---
    ArtTemplate(
        id="card_birthday_warm",
        category="gift_card",
        title="День рождения: тёплая",
        subtitle="Уютный праздник, огни свечей, искренний подарок",
        default_aspect="3:4",
        style_guide=(
            "Heartwarming illustrated greeting card design, festive glowing candles and warm bokeh lights, "
            "lush floral or celebratory details, cozy rich colors, tasteful composition leaving clean space for title lettering"
        ),
        example_prompt="Торт со свечами на веранде в огнях гирлянд и букет пионов",
        icon="fa-solid fa-cake-candles",
        tint="#f59e0b",
    ),
    ArtTemplate(
        id="card_birthday_comic",
        category="gift_card",
        title="Комикс-открытка с юмором",
        subtitle="Яркие кадры, речевые облачка и подписи на русском",
        default_aspect="3:4",
        style_guide=(
            "Expressive modern illustrated comic-strip greeting card with clean crisp inked outlines, "
            "vibrant warm colors, dynamic storytelling panels and legible Russian speech bubbles or banners"
        ),
        example_prompt="Друзья поздравляют именинника на шашлыках, у всех весёлые эмоции и плакат «С Днём Рождения!»",
        icon="fa-regular fa-face-laugh-beam",
        tint="#f97316",
    ),
    ArtTemplate(
        id="card_love_wedding",
        category="gift_card",
        title="Любовь и свадьба",
        subtitle="Нежность, золото рассвета, романтическая история двоих",
        default_aspect="3:4",
        style_guide=(
            "Romantic fine-art editorial illustration for a love song gift card, soft pearl and champagne-gold palette, "
            "delicate blossoms, dreamy sunset haze, elegant graceful framing"
        ),
        example_prompt="Двое держатся за руки на берегу моря на золотом рассвете",
        icon="fa-solid fa-heart",
        tint="#f43f5e",
    ),
    ArtTemplate(
        id="card_new_year",
        category="gift_card",
        title="Новый год и зима",
        subtitle="Сказка, ёлочные огни, пушистый снег и волшебство",
        default_aspect="3:4",
        style_guide=(
            "Enchanting winter holiday postcard art, sparkling Christmas tree bokeh, soft falling snowflakes, "
            "warm cabin glow contrasting with deep winter twilight, cozy festive magic"
        ),
        example_prompt="Уютный заснеженный домик в лесу с горящими окнами и гирляндами на ёлке",
        icon="fa-regular fa-snowflake",
        tint="#38bdf8",
    ),
    ArtTemplate(
        id="card_parents",
        category="gift_card",
        title="Маме, папе и семье",
        subtitle="Душевная акварель или тёплая классика без пафоса",
        default_aspect="3:4",
        style_guide=(
            "Gentle painterly gouache and watercolor botanical postcard style, sunlit garden atmosphere, "
            "warm family nostalgia, delicate brushstroke texture, sincere tender mood"
        ),
        example_prompt="Солнечный летний сад с ромашками, чаем на веранде и тёплым пледом",
        icon="fa-solid fa-sun",
        tint="#fbbf24",
    ),
    ArtTemplate(
        id="card_kids_magic",
        category="gift_card",
        title="Детский праздник / Сказка",
        subtitle="Добрая 3D-иллюстрация в духе тёплого мультфильма",
        default_aspect="3:4",
        style_guide=(
            "Charming 3D storybook animation style, soft studio lighting, friendly whimsical characters, "
            "pastel and vibrant joyful colors, magical festive atmosphere"
        ),
        example_prompt="Милый медвежонок с воздушными шарами и подарком на сказочной поляне",
        icon="fa-solid fa-star",
        tint="#34d399",
    ),
    ArtTemplate(
        id="card_paper_diorama",
        category="gift_card",
        title="✂️ Бумажная диорама (3D)",
        subtitle="Объёмный рваный картон, тени между слоями, крафт и макро-свет",
        default_aspect="3:4",
        style_guide=(
            "Macro studio photograph of a physical handcrafted 3D layered paper-cut shadowbox diorama with real shallow depth of field, "
            "thick 2-3mm textured cardstock and fibrous cotton paper with rough white torn edges, deep air gaps casting soft shadows, "
            "3D curled layered paper-strip hair and expressive glossy storybook eyes preserving likeness, warm backlighting, berry-red, cream, caramel and pine-slate palette"
        ),
        example_prompt="Тёплая праздничная открытка с героем в бумажном зимнем лесу, уютными домиками и снежинками",
        icon="fa-solid fa-scissors",
        tint="#fb923c",
    ),
    ArtTemplate(
        id="card_textile_felt",
        category="gift_card",
        title="🧶 Текстильная сказка",
        subtitle="Фетр, вышивка золотой нитью, вязка и мягкая ткань",
        default_aspect="3:4",
        style_guide=(
            "Macro studio photograph of a physical 3D textile appliqué world made entirely of fabric: felt, coarse woven linen, chunky knitted yarn and gold-thread embroidery, "
            "visible white running stitches along every edge, delicate felt companions and cozy stitched props, burgundy, cream, pine green and gold thread, warm shallow depth of field, tender charming mood"
        ),
        example_prompt="Уютная открытка: герой в вышитом бордовом пальто украшает фетровую ёлочку рядом с вязаным зайкой",
        icon="fa-solid fa-scroll",
        tint="#f472b6",
    ),
    ArtTemplate(
        id="card_hyper_3d",
        category="gift_card",
        title="🤪 Гипер-3D шарж",
        subtitle="Взрывной мультяшный юмор для весёлых семейных и дружеских открыток",
        default_aspect="3:4",
        style_guide=(
            "High-energy comedic exaggerated 3D cartoon style keeping recognizable likeness of the subjects while playfully amplifying warm smiles, rosy cheeks, wide joyful eyes, messy tactile hair and vibrant knitted or festive clothes, "
            "bright rich colors, strong rim lighting, close crowded celebratory composition, explosive joyful holiday mood"
        ),
        example_prompt="Весёлая семья в рождественских фартуках на кухне с огромным имбирным пряником и кружками какао",
        icon="fa-solid fa-face-grin-squint",
        tint="#facc15",
    ),
    ArtTemplate(
        id="card_plush_office",
        category="gift_card",
        title="🧸 Плюшевый офис / Мем",
        subtitle="Фетровые пуппет-шаржи коллегам, начальнику и друзьям по фото",
        default_aspect="3:4",
        style_guide=(
            "Handmade plush puppet diorama of felt, fleece and knit with visible stitches and fuzzy tactile wool fibers, charming expressive puppets in cozy office or festive sweaters surrounded by densely cluttered miniature wooden desk props, stamps, papers and mugs, "
            "warm reds, ochre and wood tones, warm desk-lamp light, deadpan cozy comedy mood"
        ),
        example_prompt="Серьёзный коллега в вязаной жилетке ставит торжественную печать «ОДОБРЕНО» на новогоднем подарке",
        icon="fa-solid fa-stamp",
        tint="#d97706",
    ),
    ArtTemplate(
        id="card_engraving_gold",
        category="gift_card",
        title="🖋 Оживший граттаж",
        subtitle="Эффектная гравюра сепией с золотым акцентом света",
        default_aspect="3:4",
        style_guide=(
            "Intricate scratchboard engraving illustration: fine luminous cream and ivory hatched lines carved out of deep velvet black, dense contour-following strokes, lush ornamental botanical detail, "
            "monochrome sepia-ivory palette accented with a single warm glowing golden amber light source, hand-drawn magical storybook night mood"
        ),
        example_prompt="Зимний вечер под большой луной: герой с тёплым золотым фонарём и мудрая сова на заснеженной ветке",
        icon="fa-solid fa-pen-nib",
        tint="#eab308",
    ),
    ArtTemplate(
        id="card_painted_ceramic",
        category="gift_card",
        title="🏺 Расписная керамика",
        subtitle="Гжель и глянцевая майолика с росписью и трещинками глазури",
        default_aspect="3:4",
        style_guide=(
            "Hand-painted glazed ceramic souvenir figurines with rounded sculptural forms, high-gloss porcelain glaze shine, fine delicate craquelure crackle texture, vivid cobalt-blue brush-painted folk patterns on warm ivory ceramic with red and gold accents, "
            "bright sunlit reflections and softly blurred sunlit scenic background"
        ),
        example_prompt="Весёлый капитан в расписном полосатом свитере держит блюдо у солнечного морского причала",
        icon="fa-solid fa-mug-hot",
        tint="#38bdf8",
    ),
    # --- Универсальные / Креативные форматы ---
    ArtTemplate(
        id="general_poster",
        category="general",
        title="Афиша / Плакат",
        subtitle="Выразительная типографика и цельная композиция",
        default_aspect="3:4",
        style_guide=(
            "Striking graphic design poster layout, bold balanced hierarchy, rich color contrast, "
            "editorial magazine quality, clean typography placement"
        ),
        example_prompt="Афиша акустического вечера при свечах в стиле винтажного джаз-клуба",
        icon="fa-solid fa-ticket",
        tint="#eab308",
    ),
    ArtTemplate(
        id="general_glossy_doll",
        category="general",
        title="🎀 Кукольный глянец",
        subtitle="Яркий коллекционный 3D-портрет с фарфоровой кожей и винилом",
        default_aspect="3:4",
        style_guide=(
            "Glossy collectible-doll 3D portrait preserving photo likeness cleanly: large expressive radiant eyes with thick lashes, rosy porcelain-smooth skin, sculpted voluminous glossy hair strands, "
            "lacquered vinyl-sheen stylish coat and accessories with crisp specular highlights, saturated jewel colors, warm golden street backlight, creamy bokeh"
        ),
        example_prompt="Стильная героиня в глянцевом синем пальто и лаймовом шарфе с букетом ярких тюльпанов на вечерней улице",
        icon="fa-solid fa-gem",
        tint="#ec4899",
    ),
    ArtTemplate(
        id="general_fashion_caricature",
        category="general",
        title="👠 Fashion-карикатура",
        subtitle="Гламурный журнальный шарж с очками, мехом и блёстками",
        default_aspect="3:4",
        style_guide=(
            "Glamorous 3D fashion editorial caricature keeping facial likeness: playful oversized sculptural head proportions, expressive arched brows, dramatic eyeliner, chic stylish poses dressed in rich emerald velvet, champagne faux fur, pearls and polished gold jewelry, "
            "bright high-key luxury boutique lighting, vivid emerald, fuchsia and gold palette, chic ironic mood"
        ),
        example_prompt="Стильная подруга в роскошной шубе, жемчугах и тёмных очках в блестящем парижском бутике",
        icon="fa-solid fa-crown",
        tint="#10b981",
    ),
    ArtTemplate(
        id="general_clockwork_toys",
        category="general",
        title="⚙️ Заводные игрушки",
        subtitle="Винтажные жестяные игрушки с ключиком, эмалью и тёплым боке",
        default_aspect="3:4",
        style_guide=(
            "Vintage riveted tin wind-up toy miniature world: chipped painted enamel metal in faded crimson, teal and cream, brass winding keys, little gears, warm glowing amber toy eyes, "
            "macro miniature cobbled street set with shallow depth of field, warm golden streetlamps, nostalgic toy-shop wonder"
        ),
        example_prompt="Милый жестяной ретро-робот с золотым ключиком на спине гуляет с заводным щенком по заснеженной улочке",
        icon="fa-solid fa-gears",
        tint="#f97316",
    ),
    ArtTemplate(
        id="general_gothic_tale",
        category="general",
        title="🏰 Готическая сказка",
        subtitle="Таинственный кукольный замок при луне, кружево и чёрный кот",
        default_aspect="3:4",
        style_guide=(
            "Whimsical gothic stop-motion puppet fantasy style: large expressive shadow-rimmed eyes, pale porcelain face keeping recognizable features, ornate wine-red velvet lace dress or vintage coat, wrought-iron gates and twisted branches against a giant glowing full moon, "
            "charcoal, cold slate-blue and wine-red palette with warm amber lantern glow, mysterious gentle fairytale mood"
        ),
        example_prompt="Загадочная девушка со старинным фонарём и пушистым чёрным котом у кованых ворот замка при полной луне",
        icon="fa-solid fa-moon",
        tint="#a855f7",
    ),
    ArtTemplate(
        id="general_sticker",
        category="general",
        title="Аватар / Персонаж",
        subtitle="Крупный портрет или выразительный персонаж по описанию/фото",
        default_aspect="1:1",
        style_guide=(
            "Expressive stylized character portrait, crisp studio rim lighting, clean cohesive background, "
            "vibrant personality and fine facial detail"
        ),
        example_prompt="Портрет в стиле современного кинематографичного арта с тёплым контровым светом",
        icon="fa-regular fa-face-smile",
        tint="#ec4899",
    ),
    ArtTemplate(
        id="general_free",
        category="general",
        title="Свободный замысел",
        subtitle="Полная свобода — опишите любую сцену своими словами",
        default_aspect="1:1",
        style_guide=(
            "High-craft visual artwork tailored faithfully to the user's exact concept, "
            "balanced composition, rich lighting and crisp details"
        ),
        example_prompt="Кот в уютном свитере играет на маленьком пианино у окна с видом на звёзды",
        icon="fa-solid fa-wand-magic-sparkles",
        tint="#22d3ee",
    ),
)

_TEMPLATES_BY_ID: dict[str, ArtTemplate] = {item.id: item for item in ART_TEMPLATES}

_BLOCKED_ART_RE = re.compile(
    r"(?i)\b(?:"
    r"цп|порно|эротик\w*|обнаж[её]н\w*|насили[еяю]|расчлен\w*|"
    r"суицид|самоубий\w*|террор\w*|экстрем\w*|наркотик\w*|"
    r"паспорт\w*|поддел\w*\s+документ\w*|банковск\w*\s+карт\w*|"
    r"nude|naked|porn\w*|nsfw|gore|suicide|terroris\w*|deepfake"
    r")\b"
)

_SYSTEM_PROMPT = (
    "Ты AI Art Director для музыкальной платформы SongForge (генератор GPT Image 2.5 / 2.6). "
    "Преврати короткую идею пользователя, выбранный стиль-шаблон и контекст в один цельный, "
    "высокохудожественный промт для генерации изображения.\n"
    "Правила:\n"
    "1. Верни ТОЛЬКО готовый промт обычным текстом (без markdown, кавычек вокруг всего ответа, пояснений и заголовков).\n"
    "2. Основное описание сцены, света, композиции, фактуры и цветовой палитры пиши на английском (до 900 символов) — так GPT Image точнее передаёт свет и детали.\n"
    "3. Если указана надпись (текст на открытке/обложке) — ОБЯЗАТЕЛЬНО включи точную русскую фразу в двойных кавычках и попроси аккуратную, читаемую кириллическую типографику без опечаток, например: "
    'featuring clean, perfectly spelled Russian lettering reading "С Днём Рождения!".\n'
    "4. Если указано, что приложены фото-референсы — явно укажи интегрировать внешность, черты лица и ключевые детали людей/объектов с приложенных референсных фото максимально естественно и узнаваемо.\n"
    "5. Если это анимация (GIF) — опиши плавное зацикленное микро-движение (мерцание огней, падающий снег, лёгкий ветер, вращение пластинки, блики), сохраняя стабильную композицию.\n"
    "6. Никаких водяных знаков, случайных логотипов или чужих подписей; без указания имён живых знаменитостей и артистов."
)


def list_templates() -> list[dict[str, str]]:
    return [item.to_public() for item in ART_TEMPLATES]


def get_template(template_id: str | None) -> ArtTemplate | None:
    if not template_id:
        return None
    return _TEMPLATES_BY_ID.get(template_id.strip())


def check_art_safety(*texts: str) -> None:
    joined = " ".join((t or "").strip() for t in texts if t)
    if joined and _BLOCKED_ART_RE.search(joined):
        raise ValueError(
            "Запрос не прошёл проверку правил сервиса. Измените описание на безопасную тему."
        )


class ArtDirector:
    """Превращает короткое описание пользователя в продуманный арт-промт."""

    def __init__(self, llm=None) -> None:
        self._llm = llm

    def _client(self):
        if self._llm is not None:
            return self._llm
        return get_llm_client()

    def compose_prompt(
        self,
        *,
        user_prompt: str,
        kind: str = "general",
        template_id: str = "",
        card_text: str = "",
        aspect_ratio: str = "1:1",
        is_gif: bool = False,
        reference_count: int = 0,
        song_title: str = "",
        song_genre: str = "",
        song_mood: str = "",
        song_lyrics: str = "",
        enhance: bool = True,
    ) -> str:
        clean_idea = (user_prompt or "").strip()
        clean_text = (card_text or "").strip()
        check_art_safety(clean_idea, clean_text, song_title)

        template = get_template(template_id)
        if not clean_idea and template:
            clean_idea = template.example_prompt
        if not clean_idea and song_title:
            clean_idea = f"Атмосферная обложка для песни «{song_title}»"

        if not enhance:
            direct_parts = [clean_idea] if clean_idea else []
            if template:
                direct_parts.append(f"Visual style: {template.style_guide}.")
            if reference_count > 0:
                direct_parts.append(
                    "Preserve likeness and key visual details from the attached reference photo(s)."
                )
            if clean_text:
                direct_parts.append(
                    f'Include clean, accurately spelled Russian lettering reading "{clean_text}".'
                )
            if is_gif:
                direct_parts.append(
                    "Create smooth seamless looping subtle animation."
                )
            return " ".join(p for p in direct_parts if p)[:3000]

        brief_lines = [
            f"Тип результата: {kind}",
            f"Формат кадра: {aspect_ratio}",
            f"Анимация GIF: {'да, плавный зацикленный цикл' if is_gif else 'нет, статичное изображение'}",
        ]
        if template:
            brief_lines.append(f"Шаблон стиля ({template.title}): {template.style_guide}")
        if song_title or song_genre or song_mood:
            brief_lines.append(
                f"Контекст песни: название={song_title or '-'}; жанр={song_genre or '-'}; настроение={song_mood or '-'}"
            )
        if song_lyrics:
            snippet = re.sub(r"\[[^\]]+\]", " ", song_lyrics)
            snippet = " ".join(snippet.split())[:350]
            if snippet:
                brief_lines.append(f"Фрагмент текста песни для атмосферы: {snippet}")
        if clean_text:
            brief_lines.append(f'Точная надпись на изображении (кириллица): "{clean_text}"')
        if reference_count > 0:
            brief_lines.append(
                f"Приложено фото-референсов: {reference_count}. Обязательно сохранить узнаваемость и черты с приложенных фото."
            )
        brief_lines.append(f"Пожелание пользователя: {clean_idea}")

        user_message = "\n".join(brief_lines)
        try:
            client = self._client()
            model = getattr(client, "MODEL_LITE", "") or getattr(client, "MODEL_PRO", "")
            raw = client.complete(
                _SYSTEM_PROMPT,
                user_message,
                max_tokens=450,
                temperature=0.7,
                model=model,
                reserve=True,
            )
            enhanced = (raw or "").strip().strip("`\"")
            if len(enhanced) >= 24:
                return enhanced[:3000]
        except Exception as exc:
            log.info("art_director llm fallback: %s", exc)

        return _fallback_prompt(
            idea=clean_idea,
            kind=kind,
            template=template,
            card_text=clean_text,
            is_gif=is_gif,
            reference_count=reference_count,
            song_title=song_title,
            song_genre=song_genre,
            song_mood=song_mood,
        )


def _fallback_prompt(
    *,
    idea: str,
    kind: str,
    template: ArtTemplate | None,
    card_text: str,
    is_gif: bool,
    reference_count: int,
    song_title: str,
    song_genre: str,
    song_mood: str,
) -> str:
    parts: list[str] = []
    if kind == "song_cover":
        parts.append("Professional square music album cover artwork, no mockups, no borders.")
    elif kind == "gift_card":
        parts.append("Tasteful, heartfelt artistic greeting postcard illustration, rich composition.")
    else:
        parts.append("High-craft bespoke visual artwork, rich lighting and crisp details.")

    if template:
        parts.append(template.style_guide + ".")
    if song_genre or song_mood:
        parts.append(f"Musical mood: {song_genre} {song_mood}.".strip())
    if idea:
        parts.append(f"Scene concept: {idea}.")
    if reference_count > 0:
        parts.append(
            "Faithfully preserve the likeness, facial features, hair, and key visual details of the subject(s) from the attached reference photo(s)."
        )
    if card_text:
        parts.append(
            f'Include clean, sharp, perfectly spelled Cyrillic lettering reading "{card_text}".'
        )
    elif kind == "song_cover" and song_title:
        parts.append(
            f'Optional subtle clean Russian cover typography reading "{song_title}".'
        )
    if is_gif:
        parts.append(
            "Animate with subtle seamless looping motion such as glowing sparks, gentle light shimmer, or soft breeze while keeping the main composition steady."
        )
    parts.append("No watermarks, no artifacts, high visual polish.")
    return " ".join(parts)[:3000]
