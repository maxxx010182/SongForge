"""Арт-выставка: курируемые стартовые работы, 3-уровневая автомодерация и пользовательские публикации."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from backend.database.db import get_connection, init_db, utc_now
from backend.services.art_director import _TEMPLATES_BY_ID, check_art_safety
from backend.services.llm_factory import get_llm_client

log = logging.getLogger("songforge.art_exhibition")

MAX_REPORT_THRESHOLD = 3

# URL / телефоны / @ники / реклама и жёсткие стоп-темы на русском/английском
_SPAM_OR_CONTACT_RE = re.compile(
    r"(?i)(?:https?://|t\.me/|vk\.com/|wa\.me/|@[a-z0-9_]{3,}|"
    r"(?:\+?7|8)[\s\-\(]*9\d{2}[\s\-\)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}|"
    r"\b(?:казино|ставк[аи]|букмекер\w*|крипто\w*|заработок\s+в\s+интернете|обнал\w*|промокод)\b)"
)

_MODERATION_SYSTEM = (
    "Ты строгий, но справедливый модератор публичной галереи поздравительных открыток и обложек песен "
    "(Арт-выставка) на российском творческом сервисе СоздайСвоюПесню.\n"
    "Проанализируй заголовок, промпт и текст открытки пользователя. Верни ТОЛЬКО валидный JSON:\n"
    '{"verdict": "approve" | "review" | "reject", "reason": "короткая причина по-русски"}\n\n'
    "Правила:\n"
    "- reject: мат и оскорбления, насилие/угрозы, 18+/эротика, наркотики, мошенничество/спам, политическая агитация, "
    "призывы к вражде, реклама сторонних каналов/товаров, персональные данные с фамилией и телефоном/адресом, "
    "запросы с именами живых политиков или звёзд шоу-бизнеса.\n"
    "- review: двусмысленный или спорный текст, упоминание редких или непонятных имён в сомнительном контексте, "
    "чёрный юмор на грани, если не уверен — выбирай review.\n"
    "- approve: обычные добрые поздравления (Новый год, день рождения, свадьба, мама, семья, друзья, любовь), "
    "праздничные сюжеты, пейзажи, милые животные, обложки песен без нарушений."
)

# 10 стартовых праздничных работ и обложек для Арт-выставки
CURATED_EXHIBITION_SEEDS: tuple[dict[str, Any], ...] = (
    {
        "seed_slug": "ny-midnight-kremlin",
        "author_name": "Мария К.",
        "title": "Полночь перед курантами",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "prompt": (
            "Резное заснеженное арочное окно с видом на зимнюю сказочную площадь в полночь, "
            "зелёная ёлка в тёплых золотых огоньках, два бокала и мандарины на подоконнике"
        ),
        "card_text": "С Новым годом!",
        "image_url": "/assets/exhibition/ex_ny_midnight.webp",
        "likes": 48,
        "featured_order": 100,
    },
    {
        "seed_slug": "ny-cozy-ginger-cat",
        "author_name": "Артём В.",
        "title": "Волшебного года с котиком",
        "kind": "gift_card",
        "template_id": "card_new_year",
        "aspect_ratio": "3:4",
        "prompt": (
            "Милый пушистый рыжий кот в тёплом красном вязаном шарфе у нарядной ёлки "
            "с подарками и мягким каминным светом в стиле уютного 3D-мультфильма"
        ),
        "card_text": "Волшебного года!",
        "image_url": "/assets/exhibition/ex_ny_cozy_cat.webp",
        "likes": 44,
        "featured_order": 95,
    },
    {
        "seed_slug": "wedding-peonies-arch",
        "author_name": "Елена и Дмитрий",
        "title": "Цветочная арка на закате",
        "kind": "gift_card",
        "template_id": "card_love_wedding",
        "aspect_ratio": "3:4",
        "prompt": (
            "Нежная цветочная арка из кремовых и пудровых пионов с эвкалиптом "
            "на вечерней террасе с огоньками, свечами и двумя бокалами шампанского"
        ),
        "card_text": "Любви и счастья!",
        "image_url": "/assets/exhibition/ex_wedding_peonies.webp",
        "likes": 39,
        "featured_order": 90,
    },
    {
        "seed_slug": "bday-gold-confetti",
        "author_name": "Соня Н.",
        "title": "Золотые подарки и конфетти",
        "kind": "gift_card",
        "template_id": "card_birthday_warm",
        "aspect_ratio": "3:4",
        "prompt": (
            "Праздничные подарочные коробки с атласными лентами, золотое конфетти в воздухе "
            "и мягкий свет свечи на тёмном бархатном фоне"
        ),
        "card_text": "С Днём рождения!",
        "image_url": "/assets/exhibition/ex_bday_gifts.webp",
        "likes": 35,
        "featured_order": 85,
    },
    {
        "seed_slug": "mom-morning-tea",
        "author_name": "Катерина П.",
        "title": "Тёплое утро для мамы",
        "kind": "gift_card",
        "template_id": "card_parents",
        "aspect_ratio": "3:4",
        "prompt": (
            "Уютная фарфоровая чашка горячего чая с паром, вязаный плед, полевые ромашки "
            "и крафтовый конверт на деревянном столе в утреннем свете"
        ),
        "card_text": "Любимой маме",
        "image_url": "/assets/exhibition/ex_mom_family.webp",
        "likes": 33,
        "featured_order": 80,
    },
    {
        "seed_slug": "love-heart-bokeh",
        "author_name": "Максим Р.",
        "title": "Ты — моё вдохновение",
        "kind": "gift_card",
        "template_id": "card_love_wedding",
        "aspect_ratio": "3:4",
        "prompt": (
            "Мягкие лепестки алых роз, горящие свечи и тёплое сияющее боке в форме сердец "
            "в романтичной вечерней атмосфере"
        ),
        "card_text": "Ты — вдохновение",
        "image_url": "/assets/exhibition/ex_love_candles.webp",
        "likes": 31,
        "featured_order": 75,
    },
    {
        "seed_slug": "anniversary-starry-gold",
        "author_name": "Студия Праздника",
        "title": "Звёздный юбилей",
        "kind": "gift_card",
        "template_id": "card_birthday_warm",
        "aspect_ratio": "3:4",
        "prompt": (
            "Роскошные тёмно-бордовые и чёрные коробки с золотыми бантами "
            "под дождём золотых звёзд и ленточек серпантина"
        ),
        "card_text": "С юбилеем!",
        "image_url": "/assets/exhibition/ex_bday_stars.webp",
        "likes": 28,
        "featured_order": 70,
    },
    {
        "seed_slug": "warm-evening-note",
        "author_name": "Ольга Л.",
        "title": "Домашний свет и письмо",
        "kind": "gift_card",
        "template_id": "card_parents",
        "aspect_ratio": "1:1",
        "prompt": (
            "Тёплая настольная лампа, крафтовые открытки, букет полевых цветов "
            "и горячий чай на уютном деревянном столе вечером"
        ),
        "card_text": "Береги тепло",
        "image_url": "/assets/exhibition/ex_warm_evening.webp",
        "likes": 25,
        "featured_order": 65,
    },
    {
        "seed_slug": "cover-midnight-jazz",
        "author_name": "Винил Клуб",
        "title": "Полночный джаз",
        "kind": "song_cover",
        "template_id": "cover_vinyl_retro",
        "aspect_ratio": "1:1",
        "prompt": (
            "Виниловые пластинки и золотой конверт в драматичном луче софита "
            "в тёмной уютной студии звукозаписи"
        ),
        "card_text": "ПОЛНОЧНЫЙ ДЖАЗ",
        "image_url": "/assets/exhibition/ex_cover_vinyl_gold.webp",
        "likes": 24,
        "featured_order": 60,
    },
    {
        "seed_slug": "cover-winter-fairy",
        "author_name": "Северный Ветер",
        "title": "Зимняя сказка",
        "kind": "song_cover",
        "template_id": "cover_cinematic",
        "aspect_ratio": "1:1",
        "prompt": (
            "Заснеженные еловые лапы с золотыми и рубиновыми шарами на фоне "
            "глубокого зимнего неба с лёгкими снежинками и мягким боке"
        ),
        "card_text": "ЗИМНЯЯ СКАЗКА",
        "image_url": "/assets/exhibition/ex_cover_winter_pine.webp",
        "likes": 22,
        "featured_order": 55,
    },
)


class ExhibitionError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _moderate_with_llm(title: str, prompt: str, card_text: str) -> tuple[str, str]:
    """Вернуть (verdict, reason) от LLM: approve | review | reject. При сбое — безопасно review."""
    try:
        client = get_llm_client()
    except Exception:
        return "review", "Требует быстрой проверки модератором"

    payload = (
        f"Заголовок: {title[:120] or '(нет)'}\n"
        f"Описание: {prompt[:600] or '(нет)'}\n"
        f"Надпись на изображении: {card_text[:200] or '(нет)'}"
    )
    try:
        raw = client.complete(
            system_prompt=_MODERATION_SYSTEM,
            user_text=payload,
            max_tokens=160,
            temperature=0.0,
        )
        m = re.search(r"\{.*\}", raw or "", re.S)
        if not m:
            return "review", "Отправлено на ручную проверку"
        data = json.loads(m.group(0))
        verdict = str(data.get("verdict") or "").strip().lower()
        reason = str(data.get("reason") or "").strip()[:180]
        if verdict not in ("approve", "review", "reject"):
            return "review", reason or "Отправлено на проверку модератором"
        return verdict, reason
    except Exception as exc:
        log.info("art_exhibition llm moderation fallback to review: %s", exc)
        return "review", "Автоматическая очередь проверки"


def moderate_submission(
    *,
    has_references: bool,
    title: str,
    prompt: str,
    card_text: str,
) -> tuple[str, str, str]:
    """
    3-уровневая модерация перед публикацией на Арт-выставку.
    Возвращает (moderation_status, moderation_reason, moderation_tier),
    либо бросает ExhibitionError(400) при жёстком запрете.
    """
    if has_references:
        raise ExhibitionError(
            400,
            "Работы, созданные по загруженным фото-референсам, нельзя публиковать на общую Арт-выставку (защита персональных данных).",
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

    verdict, reason = _moderate_with_llm(title, prompt, card_text)
    if verdict == "reject":
        raise ExhibitionError(
            400,
            reason or "Работа не прошла автоматическую проверку правил выставки.",
        )
    if verdict == "review":
        return "pending", reason or "На проверке модератором", "tier2_llm_review"
    return "approved", reason or "Автоматически одобрено", "tier2_llm_approve"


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


class ArtExhibitionService:
    def ensure_seeded(self) -> None:
        with get_connection() as conn:
            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM art_exhibition WHERE is_seed = 1"
            ).fetchone()
            if count_row and int(count_row["c"] or 0) > 0:
                return
            # Не дублируем, если кто-то уже добавил записи по seed_slug ранее
            now = utc_now()
            for item in CURATED_EXHIBITION_SEEDS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO art_exhibition (
                        id, studio_image_id, user_id, is_seed, seed_slug,
                        author_name, title, kind, template_id, aspect_ratio,
                        prompt, card_text, image_url, preview_url, is_gif,
                        moderation_status, moderation_reason, moderation_tier,
                        likes, reports_count, featured_order, created_at, published_at
                    ) VALUES (?, NULL, '', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'approved', 'Курируемый пример', 'seed', ?, 0, ?, ?, ?)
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
                        int(item.get("likes") or 0),
                        int(item.get("featured_order") or 0),
                        now,
                        now,
                    ),
                )

    def list_public(
        self,
        *,
        category: str = "all",
        sort: str = "featured",
        limit: int = 50,
        user_id: str | None = None,
    ) -> list[dict]:
        init_db()
        self.ensure_seeded()
        safe_limit = max(1, min(int(limit), 100))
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
            if img_d["status"] != "ready" or not (img_d.get("preview_url") or img_d.get("image_url")):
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

        raw_author = (author_name or (user_row["display_name"] if user_row else "") or "Автор").strip()[:40]
        if not raw_author:
            raw_author = "Автор"
        has_refs = bool(int(img_d.get("has_references") or 0))
        prompt = str(img_d.get("user_prompt") or "").strip()
        card_text = str(img_d.get("card_text") or "").strip()
        tpl_id = str(img_d.get("template_id") or "").strip()
        clean_title = _derive_title(title, prompt, tpl_id, card_text)

        mod_status, mod_reason, mod_tier = moderate_submission(
            has_references=has_refs,
            title=clean_title,
            prompt=prompt,
            card_text=card_text,
        )

        now = utc_now()
        ex_id = str(uuid.uuid4())
        image_url = str(img_d.get("image_url") or img_d.get("preview_url") or "")
        preview_url = str(img_d.get("preview_url") or image_url)
        is_gif = 1 if str(img_d.get("output_format") or "").lower() == "gif" else 0

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO art_exhibition (
                    id, studio_image_id, user_id, is_seed, seed_slug,
                    author_name, title, kind, template_id, aspect_ratio,
                    prompt, card_text, image_url, preview_url, is_gif,
                    moderation_status, moderation_reason, moderation_tier,
                    likes, reports_count, featured_order, created_at, published_at
                ) VALUES (?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 10, ?, ?)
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
                    now,
                    now,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM art_exhibition WHERE id = ?",
                (ex_id,),
            ).fetchone()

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
                "SELECT id, reports_count, moderation_status FROM art_exhibition WHERE id = ?",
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
                conn.execute(
                    """
                    UPDATE art_exhibition
                    SET moderation_status = 'pending',
                        moderation_reason = 'Автоматически скрыто по жалобам пользователей'
                    WHERE id = ?
                    """,
                    (item_id,),
                )
                auto_hidden = True
        return {
            "success": True,
            "reports_count": new_count,
            "auto_hidden": auto_hidden,
        }

    def admin_list(self, *, status_filter: str = "all", limit: int = 100) -> list[dict]:
        init_db()
        self.ensure_seeded()
        safe_limit = max(1, min(int(limit), 200))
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
                    e.is_seed ASC,
                    e.published_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(r) for r in rows]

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
