"""Арт-выставка: 10 шедевров (через СОЮЗ), Vision + текстовая модерация, 152.1 ГК РФ, Макс-уведомления и админка."""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any

import requests

from backend.database.db import get_connection, init_db, utc_now
from backend.services.art_director import _TEMPLATES_BY_ID, check_art_safety
from backend.services.art_notify import notify_admin_art
from backend.services.kie_client import KieClient
from backend.services.llm_factory import get_llm_client
from backend.settings import KIE_API_KEY, ROOT_DIR, UPLOADS_DIR

log = logging.getLogger("songforge.art_exhibition")

# Первая жалоба мгновенно скрывает работу на проверку и шлёт уведомление админу
MAX_REPORT_THRESHOLD = 1

_SPAM_OR_CONTACT_RE = re.compile(
    r"(?i)(?:https?://|t\.me/|vk\.com/|wa\.me/|@[a-z0-9_]{3,}|"
    r"(?:\+?7|8)[\s\-\(]*9\d{2}[\s\-\)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}|"
    r"\b(?:казино|ставк[аи]|букмекер\w*|крипто\w*|заработок\s+в\s+интернете|обнал\w*|промокод)\b)"
)

_MODERATION_TEXT_SYSTEM = (
    "Ты строгий, но справедливый модератор публичной галереи «Арт-выставка» на российском сервисе СоздайСвоюПесню.\n"
    "Проанализируй заголовок, промпт и надпись. Верни ТОЛЬКО валидный JSON:\n"
    '{"verdict": "approve" | "review" | "reject", "reason": "короткая причина по-русски"}\n\n'
    "Правила:\n"
    "- reject: мат и оскорбления, насилие/угрозы, 18+/эротика, наркотики, мошенничество/спам, политическая агитация, "
    "вражда, реклама сторонних каналов/товаров, персональные данные (телефон/адрес), имена политиков/звёзд.\n"
    "- review: двусмысленный или спорный текст, жёсткая личная издёвка.\n"
    "- approve: праздники, юмор, мемы, дружеские шутки, романтика, обложки песен и поздравления без нарушений."
)

_MODERATION_VISION_SYSTEM = (
    "Ты Vision-модератор публичной галереи открыток и артов «Арт-выставка».\n"
    "Оцени прикреплённое изображение И текст подписи. Верни ТОЛЬКО JSON:\n"
    '{"verdict": "approve" | "review" | "reject", "reason": "причина по-русски"}\n\n'
    "Правила:\n"
    "- reject: обнажёнка/эротика/18+, кровь/насилие, наркотики, экстремистская символика, "
    "реальные паспорта/банковские карты/документы, реклама с URL/@никами, явное издевательство.\n"
    "- review: изображение несовершеннолетних/детей крупным планом, знаменитости/политики в спорном контексте, "
    "двусмысленный или пограничный контент.\n"
    "- approve: весёлые и тёплые поздравительные открытки, шаржи/мемы со взрослыми, праздничные сцены, арты, обложки."
)

# Резервные 3 качественные открытки в assets/exhibition/, пока на сервере не сгенерированы 10 шедевров СОЮЗ
FALLBACK_ASSETS_SEEDS: tuple[dict[str, Any], ...] = (
    {
        "seed_slug": "ny-midnight-kremlin",
        "author_name": "Мария К.",
        "title": "Полночь перед курантами",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "suggest_photo": False,
        "prompt": (
            "Резное заснеженное арочное окно с видом на зимнюю площадь в полночь, "
            "зелёная ёлка в тёплых золотых огоньках, два бокала и мандарины на подоконнике"
        ),
        "card_text": "С Новым годом!",
        "image_url": "/assets/exhibition/ex_ny_midnight.webp",
        "likes": 48,
        "featured_order": 50,
    },
    {
        "seed_slug": "ny-cozy-ginger-cat",
        "author_name": "Артём В.",
        "title": "Волшебного года с котиком",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "suggest_photo": False,
        "prompt": (
            "Милый пушистый рыжий кот в тёплом красном вязаном шарфе у нарядной ёлки "
            "с подарками и мягким каминным светом"
        ),
        "card_text": "Волшебного года!",
        "image_url": "/assets/exhibition/ex_ny_cozy_cat.webp",
        "likes": 44,
        "featured_order": 45,
    },
    {
        "seed_slug": "wedding-peonies-arch",
        "author_name": "Елена и Дмитрий",
        "title": "Цветочная арка на закате",
        "kind": "gift_card",
        "template_id": "card_love_wedding",
        "aspect_ratio": "3:4",
        "suggest_photo": False,
        "prompt": (
            "Нежная цветочная арка из кремовых пионов на вечерней террасе с огоньками и свечами"
        ),
        "card_text": "Любви и счастья!",
        "image_url": "/assets/exhibition/ex_wedding_peonies.webp",
        "likes": 39,
        "featured_order": 40,
    },
)

# 10 целевых шедевров для Арт-выставки (генерируются на сервере через SOUZ_API_KEY в /uploads/exhibition/<slug>.webp)
MASTERPIECE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "seed_slug": "master_fire_goat_2027",
        "author_name": "Игорь С.",
        "title": "С годом Огненной Козы!",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Весёлый бородатый мужчина в зимней куртке и красном вязном шарфе обнимает смеющуюся белую козу "
            "в новогоднем колпаке и с колокольчиком, в руке красная кружка со снежинкой, позади костёр, "
            "украшенная ёлка, заснеженный деревянный терем и фонарь, снизу деревянная табличка с тёплой надписью"
        ),
        "card_text": "С наступающим годом Огненной Козы! Пусть жизнь будет огонь, а проблемы — только дым!",
        "souz_prompt": (
            "Vibrant ultra-detailed cinematic Russian New Year greeting card illustration, 3:4 portrait. "
            "A cheerful charismatic bearded man (fictional friendly face) in a fur-hood winter jacket and red patterned knitted scarf hugs a laughing fluffy white goat wearing a red Santa hat and a red knitted scarf with a brass bell. "
            "He holds a red enamel mug with a golden snowflake. Warm golden bonfire sparks behind them, decorated glowing Christmas tree on the left, cozy snow-covered wooden cabin and warm glowing lantern on the right, red baubles and presents in snow. "
            "Crisp embossed gold Cyrillic title at the top: «С наступающим годом Огненной Козы!». At the bottom on a rustic wooden plaque clean beige Cyrillic lettering: «Пусть жизнь будет огонь, а проблемы — только дым!». No watermarks."
        ),
        "likes": 87,
        "featured_order": 200,
    },
    {
        "seed_slug": "master_retro_snegurochka",
        "author_name": "ПлакатМастер",
        "title": "Тренируйся! Впереди праздники",
        "kind": "gift_card",
        "template_id": "general_poster",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Советский винтажный плакат с юмором: решительная румяная Снегурочка в расписном кокошнике и шубе "
            "на фоне ёлки протягивает зрителю наполненный бокал шампанского и показывает пальцем вперёд"
        ),
        "card_text": "ТРЕНИРУЙСЯ! ВПЕРЕДИ ДОЛГИЕ ПРАЗДНИКИ",
        "souz_prompt": (
            "Bold Soviet vintage constructivist comic poster illustration, warm aged cream paper texture, crimson, teal and gold palette, 3:4 portrait. "
            "A confident charismatic Snow Maiden (Snegurochka) with blonde braid and ornate kokoshnik points forward toward the viewer with one hand while holding out a sparkling flute of champagne in the other, decorated New Year tree behind her. "
            "Bold red Cyrillic poster header at the top: «ТРЕНИРУЙСЯ!» and bold bottom caption: «ВПЕРЕДИ ДОЛГИЕ ПРАЗДНИКИ». Clean crisp illustration, no watermarks."
        ),
        "likes": 76,
        "featured_order": 190,
    },
    {
        "seed_slug": "master_cart_mandarins_drive",
        "author_name": "Лера драйв",
        "title": "Тележка новогоднего настроения",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Стильная рыжеволосая девушка в красном пуховике и вязаных брюках сидит в продуктовой тележке, "
            "подняв вверх сетку мандаринов и держа бутылку Советского шампанского, тележка полна багета, ёлочных шаров и Деда Мороза, "
            "эффект бешеной скорости и радиального размытия в супермаркете"
        ),
        "card_text": "С Новым годом!",
        "souz_prompt": (
            "Dynamic humorous photorealistic editorial shot, 3:4 portrait, radial motion blur of festive supermarket lights. "
            "A joyful curly red-haired woman in a burgundy puffer jacket, cream knit pants, winter boots and red leather gloves sits laughing inside a metal shopping cart brimming with golden/red ornaments, a toy Santa, a baguette, and champagne, "
            "holding up a mesh bag of bright tangerines in one hand and a bottle of sparkling champagne in the other. "
            "Glowing red neon cursive Cyrillic lettering in top right corner: «С Новым годом!». High energy, crisp face focus, no logos/watermarks."
        ),
        "likes": 71,
        "featured_order": 180,
    },
    {
        "seed_slug": "master_biker_goat_2027",
        "author_name": "РокМото",
        "title": "Идёт коза рогатая 2027",
        "kind": "gift_card",
        "template_id": "general_poster",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Дерзкая стильная девушка в чёрной кожаной косухе и тёмных очках едет на хромированном мотоцикле на закате, "
            "поднимая руку в рок-жесте, а прямо перед ней на руле сидит крутая белая рогатая коза в солнцезащитных очках и кожаном ошейнике"
        ),
        "card_text": "Идёт коза рогатая 2027",
        "souz_prompt": (
            "Ultra-badass editorial action photography aesthetic, dramatic golden sunset sky, 3:4 portrait. "
            "A stylish blonde rock woman in a studded black leather jacket and dark sunglasses leans back on a gleaming chrome chopper motorcycle flashing the rock horn hand sign; sitting proudly on the handlebars in front of her is a cool white horned goat wearing dark aviator sunglasses and a studded leather collar. "
            "Refined white italic editorial Cyrillic title in upper left: «Идёт коза рогатая — 2027». No social handles, no watermarks."
        ),
        "likes": 69,
        "featured_order": 170,
    },
    {
        "seed_slug": "master_shashlik_samovar",
        "author_name": "Дядя Вова",
        "title": "За хороших людей!",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Харизматичный мужчина в пышной меховой шапке-ушанке и тёплой зимней куртке улыбается во дворе под снегопадом, "
            "держит в руках шампур с румяным шашлыком над мангалом с углями и стальную походную кружку, рядом сверкает золотой самовар"
        ),
        "card_text": "Пусть в новом году будет больше встреч с теми, кто делает жизнь вкуснее!",
        "souz_prompt": (
            "Cinematic warm Russian winter dacha scene with falling snowflakes, 3:4 portrait. "
            "A cheerful fictional handsome bearded friend in a fluffy fur ushanka hat and warm dark winter coat stands beside a gleaming golden brass samovar and glowing charcoal grill (mangal), holding a skewer of sizzling shashlik and a metal mug embossed in Cyrillic «ЗА ХОРОШИХ ЛЮДЕЙ!». "
            "Cozy snowy wooden house lights behind. Clean handwritten white Cyrillic greeting text in top right: «Пусть в новом году будет больше встреч с теми, кто делает жизнь вкуснее!». No celebrity likeness, no watermarks."
        ),
        "likes": 64,
        "featured_order": 160,
    },
    {
        "seed_slug": "master_santa_wild_reindeer",
        "author_name": "Северный Экспресс",
        "title": "Праздник мчится на всех парах",
        "kind": "gift_card",
        "template_id": "card_birthday_comic",
        "aspect_ratio": "1:1",
        "suggest_photo": True,
        "user_prompt": (
            "Весёлая озорная красавица в бархатном костюме Санты и полосатых гольфах мчится верхом на ошалевшем северном олене "
            "с гирляндой на рогах через снежную деревню под северным сиянием, позади перевернулись сани с подарками и весело кувыркаются эльфы"
        ),
        "card_text": "Держись, праздник мчится!",
        "souz_prompt": (
            "Over-the-top hilarious hyper-detailed holiday action illustration, 1:1 square, northern lights glowing in snowy winter village. "
            "A spirited joyful woman in a plush crimson fur-trimmed Santa dress, striped stockings and winter boots rides a wildly galloping comical reindeer tangled in colorful fairy lights with goofy wide eyes; overturned sleigh, flying gift boxes, and surprised elves tumbling into snowdrifts behind. "
            "Bold festive Cyrillic banner at the bottom: «Держись, праздник мчится!». Clean art, no watermarks."
        ),
        "likes": 62,
        "featured_order": 150,
    },
    {
        "seed_slug": "master_bday_boss_poster",
        "author_name": "Киностудия ДР",
        "title": "Сегодня можно всё! (День рождения)",
        "kind": "gift_card",
        "template_id": "card_birthday_warm",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Стильный именинник в элегантном костюме и тёмных очках сидит как босс в кожаном кресле за праздничным столом, "
            "позади взрываются золотые бенгальские огни и стоит торт с цифрами, кинематографичная атмосфера праздника"
        ),
        "card_text": "С Днём рождения! Сегодня можно всё!",
        "souz_prompt": (
            "Charismatic glossy movie-poster style birthday illustration, 3:4 portrait, warm dark amber and champagne-gold studio lighting. "
            "A stylish birthday hero wearing a crisp dark suit and sunglasses leans smiling in a vintage leather armchair behind a glowing multi-tier berry cake with bright sparkler candles, confetti raining down, friends raising glasses in warm blurred background. "
            "Sleek metallic gold Cyrillic movie title at top: «С Днём рождения!» and crisp subtitle: «Сегодня можно всё!». No watermarks."
        ),
        "likes": 58,
        "featured_order": 140,
    },
    {
        "seed_slug": "master_love_rain_cinema",
        "author_name": "Романтик Арт",
        "title": "Наш главный фильм",
        "kind": "gift_card",
        "template_id": "card_love_wedding",
        "aspect_ratio": "3:4",
        "suggest_photo": True,
        "user_prompt": (
            "Красивая влюблённая пара обнимается под одним светящимся прозрачным зонтом на ночном проспекте в тёплом дожде, "
            "золотые отражения фонарей на мокром асфальте, атмосфера кинофильма о любви"
        ),
        "card_text": "Люблю тебя больше всех историй!",
        "souz_prompt": (
            "Ultra-romantic cinematic night-rain movie still, 3:4 portrait, rich warm amber streetlamp bokeh and wet cobblestone reflections. "
            "A happy loving couple laughing and embracing under a glowing warm-lit transparent umbrella on an evening city boulevard. "
            "Elegant glowing ivory Cyrillic film title at the top: «Люблю тебя!». Soft film grain, deeply emotional mood, no watermarks."
        ),
        "likes": 55,
        "featured_order": 130,
    },
    {
        "seed_slug": "master_bday_rock_dog",
        "author_name": "Весёлый Шарж",
        "title": "Жги на полную!",
        "kind": "gift_card",
        "template_id": "card_birthday_comic",
        "aspect_ratio": "1:1",
        "suggest_photo": False,
        "user_prompt": (
            "Харизматичный пёс породы сиба-ину в крутых очках и праздничном колпаке играет рок на электрогитаре "
            "на сцене из гигантского торта под залпами разноцветного конфетти"
        ),
        "card_text": "ЖГИ НА ПОЛНУЮ!",
        "souz_prompt": (
            "High-craft glossy 3D animated movie illustration, 1:1 square, vibrant concert stage rim lights. "
            "A super charismatic cool Shiba Inu dog wearing retro mirrored sunglasses and a glittering birthday party hat shredding a sunburst electric guitar atop a giant frosting birthday cake surrounded by exploding colorful confetti and neon balloons. "
            "Bold playful pop Cyrillic header at top: «ЖГИ НА ПОЛНУЮ!». No watermarks."
        ),
        "likes": 51,
        "featured_order": 120,
    },
    {
        "seed_slug": "master_cover_neon_drive",
        "author_name": "Неон Бит",
        "title": "Ночной пульс (обложка)",
        "kind": "song_cover",
        "template_id": "cover_neon_synth",
        "aspect_ratio": "1:1",
        "suggest_photo": False,
        "user_prompt": (
            "Ретро-футуристичный спорткар на мокрой ночной дороге уходящей в сияющий неоновый мегаполис, "
            "бирюзовые и пурпурные отражения на асфальте, стиль музыкальной обложки"
        ),
        "card_text": "НОЧНОЙ ПУЛЬС",
        "souz_prompt": (
            "Sleek high-craft synthwave music album cover artwork, 1:1 square, dramatic cyan and neon-magenta light reflections on rain-slick midnight bridge. "
            "Rear quarter angle of an iconic retro sports coupe speeding toward luminous skyscrapers under starry night skies. "
            "Clean chrome Cyrillic album title centered near top: «НОЧНОЙ ПУЛЬС». No watermarks."
        ),
        "likes": 49,
        "featured_order": 110,
    },
)


class ExhibitionError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _exhibition_dir() -> Path:
    d = Path(UPLOADS_DIR) / "exhibition"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_image_data_url(image_url: str) -> str:
    """Компактное data:image/jpeg base64 (<= 512px) для Vision-модерации."""
    src = (image_url or "").strip()
    if not src:
        return ""
    raw = b""
    try:
        if src.startswith("/uploads/"):
            rel = src[len("/uploads/") :].lstrip("/").replace("..", "")
            p = (Path(UPLOADS_DIR) / rel).resolve()
            if p.is_file() and str(p).startswith(str(Path(UPLOADS_DIR).resolve())):
                raw = p.read_bytes()
        elif src.startswith("/assets/"):
            rel = src[len("/assets/") :].lstrip("/").replace("..", "")
            p = (Path(ROOT_DIR) / "assets" / rel).resolve()
            if p.is_file() and str(p).startswith(str((Path(ROOT_DIR) / "assets").resolve())):
                raw = p.read_bytes()
        elif src.startswith("https://"):
            r = requests.get(src, timeout=15)
            if r.ok and len(r.content or b"") <= 8 * 1024 * 1024:
                raw = r.content or b""
    except Exception:
        return ""

    if len(raw) < 100:
        return ""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((512, 512), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=78, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return ""


def _parse_verdict_json(raw: str) -> tuple[str, str] | None:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        verdict = str(data.get("verdict") or "").strip().lower()
        reason = str(data.get("reason") or "").strip()[:180]
        if verdict in ("approve", "review", "reject"):
            return verdict, reason
    except Exception:
        pass
    return None


def _moderate_with_llm(
    title: str, prompt: str, card_text: str, *, preview_url: str = ""
) -> tuple[str, str, str]:
    """
    Вернуть (verdict, reason, tier_tag).
    Сначала пробует Vision (KieClient.complete_with_image), если есть картинка и KIE_API_KEY;
    иначе или при неподдержке Vision — текстовая проверка get_llm_client().
    """
    payload = (
        f"Заголовок: {title[:120] or '(нет)'}\n"
        f"Описание: {prompt[:600] or '(нет)'}\n"
        f"Надпись на изображении: {card_text[:200] or '(нет)'}"
    )

    if KIE_API_KEY and preview_url:
        data_url = _load_image_data_url(preview_url)
        if data_url:
            from backend import settings as _settings

            models = tuple(
                getattr(_settings, "STORY_VISION_MODELS", ())
                or ("gpt-5-2", "gemini-3.1-pro")
            )
            kie = KieClient()
            for model_name in models:
                try:
                    raw = kie.complete_with_image(
                        system_prompt=_MODERATION_VISION_SYSTEM,
                        user_text=payload,
                        image_data_url=data_url,
                        model=model_name,
                        max_tokens=180,
                        temperature=0.0,
                    )
                    parsed = _parse_verdict_json(raw)
                    if parsed:
                        verdict, reason = parsed
                        return verdict, reason, f"tier2_vision_{verdict}"
                except Exception as exc:
                    log.info("art_exhibition vision check %s failed: %s", model_name, exc)

    try:
        client = get_llm_client()
    except Exception:
        return "review", "Требует быстрой проверки модератором", "tier2_fallback_review"

    try:
        raw = client.complete(
            system_prompt=_MODERATION_TEXT_SYSTEM,
            user_text=payload,
            max_tokens=160,
            temperature=0.0,
        )
        parsed = _parse_verdict_json(raw)
        if not parsed:
            return "review", "Отправлено на ручную проверку", "tier2_llm_review"
        verdict, reason = parsed
        return verdict, reason, f"tier2_llm_{verdict}"
    except Exception as exc:
        log.info("art_exhibition llm moderation fallback to review: %s", exc)
        return "review", "Автоматическая очередь проверки", "tier2_llm_review"


def moderate_submission(
    *,
    has_references: bool,
    consent_accepted: bool,
    title: str,
    prompt: str,
    card_text: str,
    preview_url: str = "",
) -> tuple[str, str, str]:
    """
    3-уровневая модерация перед публикацией на Арт-выставку.
    Личные фото разрешаются при наличии подтверждённого согласия.
    """
    if has_references and not consent_accepted:
        raise ExhibitionError(
            400,
            "Чтобы опубликовать работу с фото-референсом на общую Арт-выставку, подтвердите согласие на публикацию.",
        )

    combined = " ".join(part for part in (title, prompt, card_text) if part).strip()
    try:
        check_art_safety(prompt, card_text)
        check_art_safety(title, "")
    except ValueError as exc:
        raise ExhibitionError(400, str(exc)) from exc

    if _SPAM_OR_CONTACT_RE.search(combined):
        raise ExhibitionError(
            400,
            "Публикация отклонена: на выставку нельзя размещать ссылки, номера телефонов, @контакты и рекламный спам.",
        )

    verdict, reason, tier = _moderate_with_llm(
        title, prompt, card_text, preview_url=preview_url
    )
    if verdict == "reject":
        raise ExhibitionError(
            400,
            reason or "Работа не прошла автоматическую проверку правил выставки.",
        )
    if verdict == "review":
        return "pending", reason or "На проверке модератором", tier
    return "approved", reason or "Автоматически одобрено", tier


def _derive_title(raw_title: str, user_prompt: str, template_id: str, card_text: str) -> str:
    clean = (raw_title or "").strip()[:80]
    if clean:
        return clean
    ct = (card_text or "").strip()[:48]
    if ct:
        return ct
    up = " ".join((user_prompt or "").split())[:52]
    if up:
        return up
    tpl = _TEMPLATES_BY_ID.get(template_id or "")
    if tpl:
        return tpl.title
    return "Работа из Арт-студии"


def _save_webp_bytes(raw: bytes, dest_path: Path, *, max_side: int = 840) -> None:
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        scale = min(1.0, max_side / max(w, h))
        if scale < 1.0:
            rgb = rgb.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        rgb.save(dest_path, format="WEBP", quality=86, method=6)


def _generate_souz_image_bytes(souz: Any, *, prompt: str, aspect_ratio: str) -> bytes:
    """Синхронно или с коротким поллингом получить байты изображения от СОЮЗ."""
    job = souz.create_image_job(
        model="gpt-image-2.5",
        prompt=prompt,
        aspect_ratio=aspect_ratio,
        resolution="1K",
        output_format="original",
        async_mode=False,
    )
    url = str(job.get("url") or "").strip()
    if not url and job.get("job_id") and job.get("status") not in ("failed", "canceled"):
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            time.sleep(2.5)
            polled = souz.get_job(str(job["job_id"]))
            url = str(polled.get("url") or "").strip()
            if url:
                break
            if polled.get("status") in ("failed", "canceled"):
                raise RuntimeError(
                    str(polled.get("error_message") or polled.get("status"))
                )
    if not url:
        raise RuntimeError(f"empty url status={job.get('status')}")
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    return resp.content or b""


class ArtExhibitionService:
    def ensure_seeded(self) -> None:
        ex_dir = _exhibition_dir()
        ready_masterpieces = [
            spec
            for spec in MASTERPIECE_SPECS
            if (ex_dir / f"{spec['seed_slug']}.webp").is_file()
        ]
        with get_connection() as conn:
            now = utc_now()
            # Удаляем устаревшие seed-записи, чьи локальные файлы были удалены
            existing_seeds = conn.execute(
                "SELECT id, image_url FROM art_exhibition WHERE is_seed = 1"
            ).fetchall()
            assets_root = (Path(ROOT_DIR) / "assets").resolve()
            uploads_root = Path(UPLOADS_DIR).resolve()
            for r in existing_seeds:
                url = str(r["image_url"] or "")
                target: Path | None = None
                base_root: Path | None = None
                if url.startswith("/assets/exhibition/"):
                    target = (Path(ROOT_DIR) / url.lstrip("/")).resolve()
                    base_root = assets_root
                elif url.startswith("/uploads/exhibition/"):
                    target = (uploads_root / url[len("/uploads/") :].lstrip("/")).resolve()
                    base_root = uploads_root
                if target is not None and base_root is not None:
                    if not (target.is_file() and str(target).startswith(str(base_root))):
                        conn.execute("DELETE FROM art_exhibition WHERE id = ?", (r["id"],))

            if ready_masterpieces:
                # Удаляем резервные базовые семена, если уже есть сгенерированные шедевры, и дозасеваем готовые
                fallback_slugs = tuple(s["seed_slug"] for s in FALLBACK_ASSETS_SEEDS)
                if fallback_slugs:
                    placeholders = ",".join("?" for _ in fallback_slugs)
                    conn.execute(
                        f"DELETE FROM art_exhibition WHERE is_seed = 1 AND seed_slug IN ({placeholders})",
                        fallback_slugs,
                    )
                for spec in ready_masterpieces:
                    url = f"/uploads/exhibition/{spec['seed_slug']}.webp"
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO art_exhibition (
                            id, studio_image_id, user_id, is_seed, seed_slug,
                            author_name, title, kind, template_id, aspect_ratio,
                            prompt, card_text, image_url, preview_url, is_gif,
                            moderation_status, moderation_reason, moderation_tier,
                            has_references, suggest_photo, public_consent_at, public_consent_ip,
                            likes, reports_count, featured_order, created_at, published_at
                        ) VALUES (?, NULL, '', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'approved', 'Шедевр Арт-выставки', 'seed', 0, ?, '', '', ?, 0, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            spec["seed_slug"],
                            spec["author_name"],
                            spec["title"],
                            spec["kind"],
                            spec["template_id"],
                            spec["aspect_ratio"],
                            spec["user_prompt"],
                            spec["card_text"],
                            url,
                            url,
                            1 if spec.get("suggest_photo") else 0,
                            int(spec.get("likes") or 0),
                            int(spec.get("featured_order") or 0),
                            now,
                            now,
                        ),
                    )
                return

            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM art_exhibition WHERE is_seed = 1"
            ).fetchone()
            if count_row and int(count_row["c"] or 0) > 0:
                return
            for item in FALLBACK_ASSETS_SEEDS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO art_exhibition (
                        id, studio_image_id, user_id, is_seed, seed_slug,
                        author_name, title, kind, template_id, aspect_ratio,
                        prompt, card_text, image_url, preview_url, is_gif,
                        moderation_status, moderation_reason, moderation_tier,
                        has_references, suggest_photo, public_consent_at, public_consent_ip,
                        likes, reports_count, featured_order, created_at, published_at
                    ) VALUES (?, NULL, '', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'approved', 'Курируемый пример', 'seed', 0, ?, '', '', ?, 0, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        item["seed_slug"],
                        item["author_name"],
                        item["title"],
                        item["kind"],
                        item["template_id"],
                        item["aspect_ratio"],
                        item["prompt"],
                        item["card_text"],
                        item["image_url"],
                        item["image_url"],
                        1 if item.get("suggest_photo") else 0,
                        int(item.get("likes") or 0),
                        int(item.get("featured_order") or 0),
                        now,
                        now,
                    ),
                )

    def seed_masterpieces_via_souz(self, *, overwrite: bool = False) -> dict:
        """Сгенерировать 10 стартовых шедевров через СОЮЗ и сохранить в UPLOADS_DIR/exhibition/."""
        from backend.services.souz_image_client import SouzImageClient

        souz = SouzImageClient()
        if not souz.configured():
            raise ExhibitionError(503, "SOUZ_API_KEY не настроен на сервере")

        ex_dir = _exhibition_dir()
        generated: list[str] = []
        skipped: list[str] = []
        errors: list[str] = []

        for spec in MASTERPIECE_SPECS:
            slug = spec["seed_slug"]
            dest = ex_dir / f"{slug}.webp"
            if dest.is_file() and not overwrite:
                skipped.append(slug)
                continue
            try:
                raw = _generate_souz_image_bytes(
                    souz,
                    prompt=spec["souz_prompt"],
                    aspect_ratio=spec["aspect_ratio"],
                )
                _save_webp_bytes(raw, dest)
                generated.append(slug)
            except Exception as exc:
                errors.append(f"{slug}: {exc}")

        self.ensure_seeded()
        return {
            "generated": generated,
            "skipped": skipped,
            "errors": errors,
            "total_specs": len(MASTERPIECE_SPECS),
        }

    def list_public(
        self,
        *,
        category: str = "all",
        sort: str = "featured",
        limit: int = 80,
        user_id: str | None = None,
    ) -> list[dict]:
        init_db()
        self.ensure_seeded()
        safe_limit = max(1, min(int(limit), 200))
        cat = (category or "all").strip().lower()
        where = ["moderation_status = 'approved'"]
        params: list[Any] = []
        if cat in ("gift_card", "song_cover", "general"):
            where.append("kind = ?")
            params.append(cat)

        order_by = "featured_order DESC, likes DESC, published_at DESC"
        if sort == "popular":
            order_by = "likes DESC, featured_order DESC, published_at DESC"
        elif sort == "newest":
            order_by = "is_seed ASC, published_at DESC, featured_order DESC"

        params.append(safe_limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM art_exhibition
                WHERE {' AND '.join(where)}
                ORDER BY {order_by}
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()

            liked_ids: set[str] = set()
            if user_id:
                like_rows = conn.execute(
                    "SELECT exhibition_id FROM art_exhibition_likes WHERE user_id = ?",
                    (str(user_id),),
                ).fetchall()
                liked_ids = {str(r["exhibition_id"]) for r in like_rows}

        return [
            self._to_public(dict(r), user_id=user_id, liked=str(r["id"]) in liked_ids)
            for r in rows
        ]

    def publish_user_image(
        self,
        *,
        user_id: str,
        image_id: str,
        title: str = "",
        author_name: str = "",
        consent_accepted: bool = False,
        client_ip: str = "",
    ) -> dict:
        init_db()
        with get_connection() as conn:
            img = conn.execute(
                "SELECT * FROM studio_images WHERE id = ? AND user_id = ?",
                (image_id, user_id),
            ).fetchone()
            if not img:
                raise ExhibitionError(404, "Изображение не найдено в вашей коллекции")
            img_d = dict(img)
            if img_d["status"] != "ready" or not (
                img_d.get("preview_url") or img_d.get("image_url")
            ):
                raise ExhibitionError(400, "Публиковать можно только готовое изображение")

            existing = conn.execute(
                "SELECT * FROM art_exhibition WHERE studio_image_id = ?",
                (image_id,),
            ).fetchone()
            if existing:
                ex_d = dict(existing)
                return {
                    "id": ex_d["id"],
                    "moderation_status": ex_d["moderation_status"],
                    "moderation_reason": ex_d["moderation_reason"] or "",
                    "item": self._to_public(ex_d, user_id=user_id, liked=False),
                }

            user_row = conn.execute(
                "SELECT display_name FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()

        raw_author = (
            author_name or (user_row["display_name"] if user_row else "") or "Автор"
        ).strip()[:40] or "Автор"
        has_refs = bool(int(img_d.get("has_references") or 0))
        prompt = str(img_d.get("user_prompt") or "").strip()
        card_text = str(img_d.get("card_text") or "").strip()
        tpl_id = str(img_d.get("template_id") or "").strip()
        clean_title = _derive_title(title, prompt, tpl_id, card_text)
        preview_url = str(img_d.get("preview_url") or img_d.get("image_url") or "")
        image_url = str(img_d.get("image_url") or preview_url)

        mod_status, mod_reason, mod_tier = moderate_submission(
            has_references=has_refs,
            consent_accepted=bool(consent_accepted),
            title=clean_title,
            prompt=prompt,
            card_text=card_text,
            preview_url=preview_url,
        )

        now = utc_now()
        ex_id = str(uuid.uuid4())
        is_gif = 1 if str(img_d.get("output_format") or "").lower() == "gif" else 0
        consent_at = now if (consent_accepted or has_refs) else ""
        consent_ip = (client_ip or "")[:64] if consent_at else ""

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO art_exhibition (
                    id, studio_image_id, user_id, is_seed, seed_slug,
                    author_name, title, kind, template_id, aspect_ratio,
                    prompt, card_text, image_url, preview_url, is_gif,
                    moderation_status, moderation_reason, moderation_tier,
                    has_references, suggest_photo, public_consent_at, public_consent_ip,
                    likes, reports_count, featured_order, created_at, published_at
                ) VALUES (?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 10, ?, ?)
                """,
                (
                    ex_id,
                    image_id,
                    user_id,
                    raw_author,
                    clean_title,
                    str(img_d.get("kind") or "general"),
                    tpl_id,
                    str(img_d.get("aspect_ratio") or "1:1"),
                    prompt[:1000],
                    card_text[:200],
                    image_url,
                    preview_url,
                    is_gif,
                    mod_status,
                    mod_reason,
                    mod_tier,
                    1 if has_refs else 0,
                    1 if has_refs else 0,
                    consent_at,
                    consent_ip,
                    now,
                    now,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM art_exhibition WHERE id = ?",
                (ex_id,),
            ).fetchone()

        if mod_status == "pending":
            notify_admin_art(
                f"🟡 Новая работа ждёт проверки на Арт-выставке\n"
                f"Автор: {raw_author}\nНазвание: {clean_title}\n"
                f"Причина: {mod_reason}\nПроверьте в /admin (вкладка Арт-выставка).",
                image_url=preview_url,
            )
        elif has_refs and mod_status == "approved":
            notify_admin_art(
                f"🖼 Опубликована работа с фото-референсом (ст. 152.1 подтверждена)\n"
                f"Автор: {raw_author}\nНазвание: {clean_title}",
                image_url=preview_url,
            )

        return {
            "id": ex_id,
            "moderation_status": mod_status,
            "moderation_reason": mod_reason,
            "item": self._to_public(dict(saved), user_id=user_id, liked=False),
        }

    def unpublish_user_image(self, *, user_id: str, image_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id FROM art_exhibition WHERE studio_image_id = ? AND user_id = ?",
                (image_id, user_id),
            ).fetchone()
            if not row:
                raise ExhibitionError(404, "Работа не опубликована на выставке")
            ex_id = str(row["id"])
            conn.execute("DELETE FROM art_exhibition_likes WHERE exhibition_id = ?", (ex_id,))
            conn.execute("DELETE FROM art_exhibition_reports WHERE exhibition_id = ?", (ex_id,))
            conn.execute("DELETE FROM art_exhibition WHERE id = ?", (ex_id,))
        return {"success": True, "id": ex_id}

    def like_item(self, *, user_id: str, item_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, likes, moderation_status FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row or row["moderation_status"] != "approved":
                raise ExhibitionError(404, "Работа на выставке не найдена")
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO art_exhibition_likes (id, exhibition_id, user_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), item_id, str(user_id), utc_now()),
            )
            if cur.rowcount == 1:
                conn.execute(
                    "UPDATE art_exhibition SET likes = COALESCE(likes, 0) + 1 WHERE id = ?",
                    (item_id,),
                )
            fresh = conn.execute(
                "SELECT likes FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
        return {
            "id": item_id,
            "likes": int(fresh["likes"] or 0),
            "liked_by_me": True,
        }

    def unlike_item(self, *, user_id: str, item_id: str) -> dict:
        with get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM art_exhibition_likes WHERE exhibition_id = ? AND user_id = ?",
                (item_id, str(user_id)),
            )
            if cur.rowcount == 1:
                conn.execute(
                    "UPDATE art_exhibition SET likes = MAX(0, COALESCE(likes, 0) - 1) WHERE id = ?",
                    (item_id,),
                )
            fresh = conn.execute(
                "SELECT likes FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not fresh:
                raise ExhibitionError(404, "Работа на выставке не найдена")
        return {
            "id": item_id,
            "likes": int(fresh["likes"] or 0),
            "liked_by_me": False,
        }

    def report_item(self, *, user_id: str, item_id: str, reason: str = "") -> dict:
        clean_reason = (reason or "").strip()[:240]
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, title, author_name, preview_url, reports_count, moderation_status FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row:
                raise ExhibitionError(404, "Работа не найдена")
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO art_exhibition_reports (id, exhibition_id, user_id, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), item_id, str(user_id), clean_reason, utc_now()),
            )
            if cur.rowcount == 1:
                conn.execute(
                    "UPDATE art_exhibition SET reports_count = COALESCE(reports_count, 0) + 1 WHERE id = ?",
                    (item_id,),
                )
            fresh = conn.execute(
                "SELECT reports_count, moderation_status FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            new_count = int(fresh["reports_count"] or 0)
            auto_hidden = False
            if new_count >= MAX_REPORT_THRESHOLD and fresh["moderation_status"] == "approved":
                mod_msg = (
                    f"Скрыто по жалобе: {clean_reason}"
                    if clean_reason
                    else "Автоматически скрыто по жалобе пользователя"
                )
                conn.execute(
                    """
                    UPDATE art_exhibition
                    SET moderation_status = 'pending',
                        moderation_reason = ?
                    WHERE id = ?
                    """,
                    (mod_msg[:240], item_id),
                )
                auto_hidden = True

        notify_admin_art(
            f"🚩 Жалоба на работу на Арт-выставке (скрыта: {'да' if auto_hidden else 'уже скрыта'})\n"
            f"Название: {row['title']}\nАвтор: {row['author_name']}\n"
            f"Причина: {clean_reason or 'не указана'}\n"
            f"Проверьте в /admin (Арт-выставка).",
            image_url=str(row["preview_url"] or ""),
        )
        return {
            "success": True,
            "reports_count": new_count,
            "auto_hidden": auto_hidden,
        }

    def admin_list(self, *, status_filter: str = "all", limit: int = 500) -> list[dict]:
        init_db()
        self.ensure_seeded()
        safe_limit = max(1, min(int(limit), 500))
        sf = (status_filter or "all").strip().lower()
        where = ""
        params: list[Any] = []
        if sf in ("pending", "approved", "rejected", "hidden"):
            where = "WHERE e.moderation_status = ?"
            params.append(sf)
        params.append(safe_limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT e.*, u.email AS user_email
                FROM art_exhibition e
                LEFT JOIN users u ON u.id = e.user_id
                {where}
                ORDER BY
                    CASE e.moderation_status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 1 ELSE 2 END,
                    e.reports_count DESC,
                    e.featured_order DESC,
                    e.published_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(r) for r in rows]

    def admin_update_item(
        self, *, item_id: str, title: str = "", author_name: str = ""
    ) -> dict:
        clean_title = (title or "").strip()[:80]
        clean_author = (author_name or "").strip()[:40]
        if not clean_title and not clean_author:
            raise ExhibitionError(400, "Укажите новое название или автора")
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, title, author_name FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row:
                raise ExhibitionError(404, "Работа не найдена")
            new_title = clean_title or str(row["title"])
            new_author = clean_author or str(row["author_name"])
            conn.execute(
                "UPDATE art_exhibition SET title = ?, author_name = ? WHERE id = ?",
                (new_title, new_author, item_id),
            )
        return {"success": True, "id": item_id, "title": new_title, "author_name": new_author}

    def admin_boost_likes(self, *, item_id: str, count: int = 10) -> dict:
        delta = max(1, min(int(count), 200))
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, likes FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row:
                raise ExhibitionError(404, "Работа не найдена")
            conn.execute(
                "UPDATE art_exhibition SET likes = COALESCE(likes, 0) + ? WHERE id = ?",
                (delta, item_id),
            )
            fresh = conn.execute(
                "SELECT likes FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
        return {"success": True, "id": item_id, "likes": int(fresh["likes"] or 0)}

    def admin_create_item(
        self,
        *,
        title: str,
        author_name: str = "Мастерская",
        kind: str = "gift_card",
        template_id: str = "card_new_year",
        aspect_ratio: str = "3:4",
        prompt: str = "",
        card_text: str = "",
        suggest_photo: bool = False,
        file_bytes: bytes | None = None,
        generate_via_souz: bool = False,
    ) -> dict:
        init_db()
        clean_title = (title or "").strip()[:80]
        clean_prompt = (prompt or "").strip()[:1200]
        clean_card = (card_text or "").strip()[:200]
        if not clean_title and not clean_prompt:
            raise ExhibitionError(400, "Укажите название или описание")
        clean_kind = kind if kind in ("gift_card", "song_cover", "general") else "gift_card"
        clean_aspect = aspect_ratio if aspect_ratio in ("3:4", "1:1", "4:3", "16:9", "9:16") else "3:4"
        clean_author = (author_name or "Мастерская").strip()[:40] or "Мастерская"
        if not clean_title:
            clean_title = clean_prompt[:55]

        raw: bytes = b""
        if file_bytes and len(file_bytes) > 100:
            raw = file_bytes
        elif generate_via_souz:
            from backend.services.souz_image_client import SouzImageClient

            souz = SouzImageClient()
            if not souz.configured():
                raise ExhibitionError(503, "SOUZ_API_KEY не настроен на сервере")
            full_prompt = clean_prompt
            if clean_card:
                full_prompt += f". Crisp legible Russian Cyrillic text on card: «{clean_card}»"
            try:
                raw = _generate_souz_image_bytes(
                    souz,
                    prompt=full_prompt or clean_title,
                    aspect_ratio=clean_aspect,
                )
            except Exception as exc:
                raise ExhibitionError(502, f"Ошибка генерации СОЮЗ: {exc}") from exc
        else:
            raise ExhibitionError(400, "Приложите файл или выберите генерацию через СОЮЗ")

        ex_id = str(uuid.uuid4())
        dest = _exhibition_dir() / f"adm_{ex_id[:12]}.webp"
        try:
            _save_webp_bytes(raw, dest)
        except Exception as exc:
            raise ExhibitionError(400, f"Не удалось обработать изображение: {exc}") from exc

        rel_url = f"/uploads/exhibition/{dest.name}"
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO art_exhibition (
                    id, studio_image_id, user_id, is_seed, seed_slug,
                    author_name, title, kind, template_id, aspect_ratio,
                    prompt, card_text, image_url, preview_url, is_gif,
                    moderation_status, moderation_reason, moderation_tier,
                    has_references, suggest_photo, public_consent_at, public_consent_ip,
                    likes, reports_count, featured_order, created_at, published_at
                ) VALUES (?, NULL, '', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'approved', 'Добавлено администратором', 'admin_create', 0, ?, '', '', 18, 0, 150, ?, ?)
                """,
                (
                    ex_id,
                    f"adm_{ex_id[:12]}",
                    clean_author,
                    clean_title,
                    clean_kind,
                    template_id or "",
                    clean_aspect,
                    clean_prompt,
                    clean_card,
                    rel_url,
                    rel_url,
                    1 if suggest_photo else 0,
                    now,
                    now,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM art_exhibition WHERE id = ?",
                (ex_id,),
            ).fetchone()
        return self._to_public(dict(saved), user_id=None, liked=False)

    def admin_moderate(self, *, item_id: str, action: str, reason: str = "") -> dict:
        act = (action or "").strip().lower()
        if act not in ("approve", "reject", "hide", "delete"):
            raise ExhibitionError(400, "Неизвестное действие модерации")
        clean_reason = (reason or "").strip()[:240]
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id FROM art_exhibition WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row:
                raise ExhibitionError(404, "Запись выставки не найдена")
            if act == "delete":
                conn.execute("DELETE FROM art_exhibition_likes WHERE exhibition_id = ?", (item_id,))
                conn.execute("DELETE FROM art_exhibition_reports WHERE exhibition_id = ?", (item_id,))
                conn.execute("DELETE FROM art_exhibition WHERE id = ?", (item_id,))
                return {"success": True, "id": item_id, "action": "delete"}

            next_status = {"approve": "approved", "reject": "rejected", "hide": "hidden"}[act]
            conn.execute(
                """
                UPDATE art_exhibition
                SET moderation_status = ?,
                    moderation_reason = CASE WHEN ? != '' THEN ? ELSE moderation_reason END,
                    moderation_tier = 'admin',
                    reports_count = CASE WHEN ? = 'approve' THEN 0 ELSE reports_count END
                WHERE id = ?
                """,
                (next_status, clean_reason, clean_reason, act, item_id),
            )
            if act == "approve":
                conn.execute(
                    "DELETE FROM art_exhibition_reports WHERE exhibition_id = ?",
                    (item_id,),
                )
        return {"success": True, "id": item_id, "moderation_status": next_status}

    @staticmethod
    def _to_public(row: dict, *, user_id: str | None, liked: bool) -> dict:
        return {
            "id": str(row["id"]),
            "studio_image_id": str(row.get("studio_image_id") or ""),
            "is_seed": bool(int(row.get("is_seed") or 0)),
            "is_mine": bool(user_id and str(row.get("user_id") or "") == str(user_id)),
            "has_references": bool(int(row.get("has_references") or 0)),
            "suggest_photo": bool(int(row.get("suggest_photo") or 0)),
            "author_name": str(row.get("author_name") or "Мастерская"),
            "title": str(row.get("title") or "Работа"),
            "kind": str(row.get("kind") or "gift_card"),
            "template_id": str(row.get("template_id") or ""),
            "aspect_ratio": str(row.get("aspect_ratio") or "3:4"),
            "prompt": str(row.get("prompt") or ""),
            "card_text": str(row.get("card_text") or ""),
            "image_url": str(row.get("image_url") or ""),
            "preview_url": str(row.get("preview_url") or row.get("image_url") or ""),
            "is_gif": bool(int(row.get("is_gif") or 0)),
            "likes": int(row.get("likes") or 0),
            "liked_by_me": bool(liked),
            "published_at": str(row.get("published_at") or ""),
        }
