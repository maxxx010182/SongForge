"""Админ-витрина: персоны, seed-лайки и комментарии для оживления МузПлощадки."""

from __future__ import annotations

import json
import random
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import requests

from backend.database.db import get_connection, init_db, utc_now
from backend.logger import log
from backend.services.audio_access_service import AudioAccessService
from backend.services.cabinet_service import CabinetService
from backend.services.demo_claim import UNCLAIMED_HOURS, demo_claim_open
from backend.settings import UPLOADS_DIR


def _is_dead_cover_url(url: str) -> bool:
    """Проверить, что обложка пуста, ведёт на мёртвый домен или некорректна."""
    raw = (url or "").strip()
    if not raw:
        return True
    low = raw.lower()
    if "musicfile.removeai.ai" in low:
        return True
    return not raw.startswith(("http://", "https://", "/uploads/", "/assets/"))


def _build_album_cover_prompt(*, title: str, genre: str, idea: str) -> str:
    """Собрать промпт для квадратной музыкальной обложки без текста и вотермарок."""
    clean_title = (title or "").strip()[:100]
    clean_genre = (genre or "").strip()[:80]
    clean_idea = (idea or "").strip()[:220]
    parts = [
        "Artistic modern square music album cover artwork, atmospheric lighting, rich colors, high detail, streaming platform cover style."
    ]
    if clean_genre:
        parts.append(f"Music genre mood: {clean_genre}.")
    if clean_idea:
        parts.append(f"Visual theme: {clean_idea}.")
    elif clean_title:
        parts.append(f"Song atmosphere inspired by: {clean_title}.")
    parts.append("No text, no typography, no letters, no watermark, clean composition.")
    return " ".join(parts)


def _generate_souz_cover_bytes(*, title: str, genre: str, idea: str) -> bytes:
    """Сгенерировать 1:1 обложку через СОЮЗ (GPT Image 2.5) и скачать байты."""
    from backend.services.souz_image_client import SouzImageClient

    souz = SouzImageClient()
    if not souz.configured():
        raise ValueError("SOUZ_API_KEY не настроен на сервере")

    job = souz.create_image_job(
        model="gpt-image-2.5",
        prompt=_build_album_cover_prompt(title=title, genre=genre, idea=idea),
        aspect_ratio="1:1",
        resolution="1K",
        output_format="original",
        async_mode=False,
    )
    url = str(job.get("url") or "").strip()
    if not url and job.get("job_id") and job.get("status") not in ("failed", "canceled"):
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            time.sleep(2.5)
            polled = souz.get_job(str(job["job_id"]))
            url = str(polled.get("url") or "").strip()
            if url:
                break
            if polled.get("status") in ("failed", "canceled"):
                raise ValueError(
                    str(polled.get("error_message") or polled.get("status") or "Ошибка СОЮЗ")
                )
    if not url:
        raise ValueError("СОЮЗ не вернул ссылку на обложку")
    resp = requests.get(url, timeout=45)
    resp.raise_for_status()
    data = resp.content or b""
    if len(data) < 500:
        raise ValueError("Получен пустой файл обложки")
    return data


def _store_cover_bytes(*, key_id: str, variant_key: str, raw: bytes) -> str:
    """Сохранить байты обложки в S3 или локальный каталог /uploads/covers."""
    from backend.services.storage_service import StorageService, image_kind

    kind = image_kind(raw) or ("image/png", "png")
    content_type, ext = kind
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", key_id or "") or uuid.uuid4().hex
    var = "b" if (variant_key or "").strip().upper() == "B" else "a"

    storage = StorageService()
    if storage.enabled():
        return storage.upload_bytes(
            key=f"tracks/{safe_key}/{var}-cover-{uuid.uuid4().hex[:8]}.{ext}",
            data=raw,
            content_type=content_type,
        )

    covers_dir = UPLOADS_DIR / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{safe_key}_{var}_{uuid.uuid4().hex[:8]}.{ext}"
    (covers_dir / fname).write_bytes(raw)
    return f"/uploads/covers/{fname}"


def _resolve_or_repair_cover(
    *,
    current_url: str,
    key_id: str,
    variant_key: str,
    title: str,
    genre: str,
    idea: str,
    force_generate: bool = False,
) -> str:
    """Убедиться, что у трека есть живая обложка; при необходимости зеркалировать или догенерировать через СОЮЗ."""
    from backend.services.souz_image_client import SouzImageClient
    from backend.services.storage_service import StorageService

    raw = (current_url or "").strip()
    storage = StorageService()
    souz_ready = SouzImageClient().configured()

    if not force_generate:
        if raw.startswith(("/uploads/", "/assets/")) or (
            raw and storage.is_our_storage_url(raw)
        ):
            return raw

        # В оффлайн/тестовом окружении без S3 и без ключа СОЮЗ не тормозим внешними запросами.
        if not storage.enabled() and not souz_ready:
            return "" if _is_dead_cover_url(raw) else raw

        if not _is_dead_cover_url(raw):
            if storage.enabled():
                try:
                    var = "b" if (variant_key or "").strip().upper() == "B" else "a"
                    return storage.upload_image_from_url(
                        key_prefix=f"tracks/{key_id}/{var}-cover",
                        source_url=raw,
                    )
                except Exception:
                    log.info("existing cover mirror failed (%s), trying SOUZ", raw[:80])
            else:
                try:
                    check = requests.get(raw, timeout=8, stream=True)
                    ok = check.status_code < 400 and (
                        (check.headers.get("content-type") or "").lower().startswith("image/")
                    )
                    check.close()
                    if ok:
                        return raw
                except Exception:
                    pass

    if not souz_ready:
        if force_generate:
            raise ValueError("SOUZ_API_KEY не настроен на сервере")
        return ""

    raw_bytes = _generate_souz_cover_bytes(title=title, genre=genre, idea=idea)
    return _store_cover_bytes(key_id=key_id, variant_key=variant_key, raw=raw_bytes)


def unclaimed_notice_message(title: str) -> str:
    """Текст плашки. Только название, без текста песни и без почты."""
    safe = (title or "").strip()[:80] or "Без названия"
    return (
        f"Песня «{safe}» не выкуплена 14 дней. "
        "Можно опубликовать на МузПлощадке или удалить. "
        "Откройте «Демо 14 дней»."
    )

# Готовые «живые» ники — как на реальной площадке, не «Марина» / «Алексей».
PERSONA_NICKNAMES = (
    "Величайший из величайших",
    "Бешенный",
    "Мракобес",
    "Викуся",
    "Ночной волк",
    "Сладкая ягода",
    "Грустный джаз",
    "Рок-феникс",
    "Тихий гений",
    "Битмейкер из подвала",
    "Король припева",
    "Меломан 3000",
    "Сонный кот",
    "Дерзкий бит",
    "Поэт с крыши",
    "Звёздная пыль",
    "Лунный свет",
    "Огненный такт",
    "Северный ветер",
    "Южный хип-хоп",
    "Кибер-скрипач",
    "Виниловая душа",
    "Басовый монстр",
    "Хрупкий голос",
    "Громкий шёпот",
    "Старый панк",
    "Молодой джаз",
    "Рэп-философ",
    "Инди-фея",
    "Синт-поп мечтатель",
    "Акустический бродяга",
    "Электро-сова",
    "Ритм-охотник",
    "Мелодия в кармане",
    "Хит за хитом",
    "Слушатель №1",
    "Голос из тумана",
    "Соло на закате",
    "Барабанный дождь",
    "Гитарный призрак",
    "Пианист без пианино",
    "Вокалист с балкона",
    "Чилловый котёнок",
    "Драйвовый зайчик",
    "Мрачный оптимист",
    "Весёлый пессимист",
    "Королева куплетов",
    "Принц бриджа",
    "Дедушка фанк",
    "Тётя диско",
    "Капитан хоруса",
    "Пилот автотюна",
    "Шёпот в наушниках",
    "Громкость на максимум",
    "Тихий шторм",
    "Солнечный рефрен",
    "Дождливый вайб",
    "Снежный бит",
    "Песочный рок",
    "Морской ритм",
    "Горный эхо",
    "Лесной мотив",
    "Городской фольк",
    "Деревенский рэп",
    "Космический диджей",
    "Земной мелодист",
    "Небесный бас",
    "Подземный хит",
    "Вечный слушатель",
    "Первый фанат",
    "Последний романтик",
    "Середина ноты",
    "Полтакт",
    "Целая октава",
)

PERSONA_ADJECTIVES = (
    "Бешеный",
    "Тихий",
    "Ночной",
    "Сладкий",
    "Злой",
    "Весёлый",
    "Грустный",
    "Дерзкий",
    "Ленивый",
    "Бодрый",
    "Мрачный",
    "Солнечный",
    "Лунный",
    "Огненный",
    "Ледяной",
    "Космический",
    "Деревенский",
    "Городской",
    "Старый",
    "Молодой",
    "Вечный",
    "Случайный",
    "Настоящий",
    "Секретный",
    "Громкий",
    "Тихий",
)

PERSONA_NOUNS = (
    "меломан",
    "рокер",
    "поэт",
    "битмейкер",
    "вокалист",
    "гитарист",
    "барабанщик",
    "скрипач",
    "фанат",
    "слушатель",
    "диджей",
    "композитор",
    "импровизатор",
    "романтик",
    "панк",
    "джазмен",
    "рэпер",
    "синтезаторщик",
    "охотник за хитами",
    "коллекционер винилов",
    "ночной совёнок",
    "дневной жаворонок",
    "король припева",
    "принц бриджа",
    "фея куплетов",
)

SEED_LIKE_CAP_PER_TRACK = 100
MAX_LIKES_PER_REQUEST = 50

SEED_COMMENT_TEMPLATES = (
    "ого, это реально зашло",
    "второй раз подряд включаю",
    "припев залипательный, честно",
    "для дороги в машину — то что надо",
    "не ожидал такого, приятно удивило",
    "добавил в плейлист на вечер",
    "голос цепляет с первых секунд",
    "вот бы такую на праздник поставить",
    "слушаю и сам улыбаюсь",
    "бас ровно то что надо",
    "куплеты цепляют, не отпускает",
    "под вечерний чай зашло идеально",
    "другу скинул — тоже оценил",
    "аранжировка плотная, кайф",
    "текст живой, не шаблонный",
    "на повторе уже минут пять",
    "для подарка близкому — самое оно",
    "атмосфера ловит сразу",
    "редко такое попадается, респект",
    "под грустное настроение — в точку",
    "энергия есть, не скучно",
    "мелодия в голове осталась",
    "хотелось бы полную версию ещё раз",
    "с первого прослушивания в избранное",
    "звучит дороже чем ожидал",
    "в наушниках раскрывается лучше",
    "припев хочется подпевать",
    "такое слушать приятно",
    "ну красота же",
    "ставлю лайк и иду дальше по ленте",
)


class ShowcaseAdminService:
    def __init__(self) -> None:
        init_db()
        self._cabinet = CabinetService()

    @staticmethod
    def _random_past_iso(*, max_days: int = 7) -> str:
        seconds = random.randint(3600, max(3601, max_days * 24 * 3600))
        moment = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        return moment.isoformat()

    def _assert_showcase_access(self, row, *, admin_user_id: str, admin_role: str) -> None:
        if not row:
            raise ValueError("Опубликованный трек не найден")
        if admin_role != "super_admin" and row["user_id"] != admin_user_id:
            raise PermissionError("Можно редактировать только свои опубликованные треки")

    def _get_published_track(self, conn, library_id: str):
        return conn.execute(
            """
            SELECT ul.*, u.display_name AS author_name
            FROM user_library ul
            LEFT JOIN users u ON u.id = ul.user_id
            WHERE ul.id = ?
              AND ul.published_at IS NOT NULL
              AND ul.published_at != ''
            """,
            (library_id,),
        ).fetchone()

    def list_personas(self, *, limit: int = 100) -> list[dict]:
        limit = max(1, min(limit, 200))
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, display_name, created_at
                FROM users
                WHERE COALESCE(is_persona, 0) = 1
                ORDER BY display_name
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def persona_count(self) -> int:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE COALESCE(is_persona, 0) = 1",
            ).fetchone()
        return int(row["c"] if row else 0)

    @staticmethod
    def _compose_persona_nicknames(*, want: int) -> list[str]:
        """Собрать уникальный список креативных ников для новых персон."""
        want = max(1, min(want, 50))
        pool = list(PERSONA_NICKNAMES)
        random.shuffle(pool)
        chosen: list[str] = []
        seen: set[str] = set()

        def add(name: str) -> bool:
            cleaned = re.sub(r"\s+", " ", (name or "").strip())
            if len(cleaned) < 2 or len(cleaned) > 40:
                return False
            key = cleaned.casefold()
            if key in seen:
                return False
            seen.add(key)
            chosen.append(cleaned)
            return True

        for nick in pool:
            if len(chosen) >= want:
                break
            add(nick)

        attempts = 0
        while len(chosen) < want and attempts < want * 40:
            attempts += 1
            adj = random.choice(PERSONA_ADJECTIVES)
            noun = random.choice(PERSONA_NOUNS)
            pattern = random.randint(0, 3)
            if pattern == 0:
                candidate = f"{adj} {noun}"
            elif pattern == 1:
                candidate = f"{noun.capitalize()} {adj.lower()}"
            elif pattern == 2:
                candidate = f"{adj} {noun} {random.randint(2, 99)}"
            else:
                candidate = f"{random.choice(PERSONA_NICKNAMES)} {random.randint(2, 9)}"
            add(candidate)

        return chosen

    def create_personas(
        self,
        *,
        names: list[str] | None = None,
        count: int = 10,
    ) -> list[dict]:
        chosen: list[str] = []
        if names:
            for raw in names:
                name = re.sub(r"\s+", " ", (raw or "").strip())
                if name and name not in chosen:
                    chosen.append(name)
        else:
            chosen = self._compose_persona_nicknames(want=count)

        created: list[dict] = []
        now = utc_now()
        with get_connection() as conn:
            for display_name in chosen:
                existing = conn.execute(
                    """
                    SELECT id FROM users
                    WHERE LOWER(display_name) = LOWER(?)
                    """,
                    (display_name,),
                ).fetchone()
                if existing:
                    continue
                user_id = str(uuid.uuid4())
                email = f"persona-{user_id[:10]}@internal.songforge"
                conn.execute(
                    """
                    INSERT INTO users (
                        id, email, display_name, balance, created_at, is_persona
                    ) VALUES (?, ?, ?, 0, ?, 1)
                    """,
                    (user_id, email, display_name, now),
                )
                created.append(
                    {"id": user_id, "display_name": display_name, "created_at": now}
                )
        return created

    def list_showcase_tracks(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        limit: int = 500,
    ) -> list[dict]:
        limit = max(1, min(limit, 1000))
        params: list = []
        owner_filter = ""
        if admin_role != "super_admin":
            owner_filter = " AND ul.user_id = ?"
            params.append(admin_user_id)
        params.append(limit)

        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    ul.id,
                    ul.title,
                    ul.image_url,
                    ul.user_id AS author_user_id,
                    ul.published_at,
                    ul.published_author_name,
                    u.display_name AS owner_display_name,
                    (
                        SELECT COUNT(*) FROM track_likes tl
                        WHERE tl.library_id = ul.id
                    ) AS likes,
                    (
                        SELECT COUNT(*) FROM track_likes tl
                        WHERE tl.library_id = ul.id
                          AND COALESCE(tl.is_seed, 0) = 1
                    ) AS seed_likes,
                    (
                        SELECT COUNT(*) FROM track_comments tc
                        WHERE tc.library_id = ul.id
                    ) AS comments,
                    (
                        SELECT COUNT(*) FROM track_comments tc
                        WHERE tc.library_id = ul.id
                          AND COALESCE(tc.is_seed, 0) = 1
                    ) AS seed_comments
                FROM user_library ul
                LEFT JOIN users u ON u.id = ul.user_id
                WHERE ul.published_at IS NOT NULL
                  AND ul.published_at != ''
                  {owner_filter}
                ORDER BY likes DESC, ul.published_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"] or "Без названия",
                "image_url": (r["image_url"] or "").strip(),
                "has_cover": not _is_dead_cover_url(r["image_url"] or ""),
                "author_name": self._cabinet.resolve_public_author_name(r),
                "owner_display_name": (r["owner_display_name"] or "").strip() or "",
                "author_user_id": r["author_user_id"],
                "likes": int(r["likes"] or 0),
                "seed_likes": int(r["seed_likes"] or 0),
                "comments": int(r["comments"] or 0),
                "seed_comments": int(r["seed_comments"] or 0),
                "published_at": r["published_at"] or "",
            }
            for r in rows
        ]

    def add_seed_likes(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
        count: int,
    ) -> dict:
        count = max(1, min(int(count), MAX_LIKES_PER_REQUEST))
        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )

            seed_total = conn.execute(
                """
                SELECT COUNT(*) AS c FROM track_likes
                WHERE library_id = ? AND COALESCE(is_seed, 0) = 1
                """,
                (library_id,),
            ).fetchone()["c"]
            if int(seed_total) + count > SEED_LIKE_CAP_PER_TRACK:
                raise ValueError(
                    f"Лимит seed-лайков на трек: {SEED_LIKE_CAP_PER_TRACK}"
                )

            personas = conn.execute(
                """
                SELECT u.id
                FROM users u
                WHERE COALESCE(u.is_persona, 0) = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM track_likes tl
                      WHERE tl.library_id = ? AND tl.user_id = u.id
                  )
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (library_id, count),
            ).fetchall()

            if len(personas) < count:
                raise ValueError(
                    f"Недостаточно свободных персон: нужно {count}, "
                    f"доступно {len(personas)}. Создайте ещё персон."
                )

            added = 0
            for persona in personas:
                conn.execute(
                    """
                    INSERT INTO track_likes (
                        user_id, library_id, created_at, is_seed
                    ) VALUES (?, ?, ?, 1)
                    """,
                    (persona["id"], library_id, self._random_past_iso()),
                )
                added += 1

            likes = self._cabinet._sync_library_likes_count(conn, library_id)

        return {"success": True, "added": added, "likes": likes}

    def add_seed_comment(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
        persona_id: str,
        text: str,
        created_at: str | None = None,
    ) -> dict:
        body = (text or "").strip()
        if len(body) < 2:
            raise ValueError("Комментарий слишком короткий")
        if len(body) > 500:
            raise ValueError("Комментарий не длиннее 500 символов")

        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )

            persona = conn.execute(
                """
                SELECT id, display_name FROM users
                WHERE id = ? AND COALESCE(is_persona, 0) = 1
                """,
                (persona_id,),
            ).fetchone()
            if not persona:
                raise ValueError("Персона не найдена")

            comment_id = str(uuid.uuid4())
            when = (created_at or "").strip() or self._random_past_iso()
            conn.execute(
                """
                INSERT INTO track_comments (
                    id, library_id, user_id, text, created_at, is_seed
                ) VALUES (?, ?, ?, ?, ?, 1)
                """,
                (comment_id, library_id, persona_id, body, when),
            )

        return {
            "success": True,
            "id": comment_id,
            "text": body,
            "author_name": (persona["display_name"] or "").strip() or "Аноним",
            "created_at": when,
        }

    def update_track_title(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
        title: str,
    ) -> dict:
        new_title = (title or "").strip()
        if len(new_title) < 2:
            raise ValueError("Название слишком короткое")
        if len(new_title) > 120:
            raise ValueError("Название не длиннее 120 символов")

        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )
            conn.execute(
                "UPDATE user_library SET title = ? WHERE id = ?",
                (new_title, library_id),
            )
        return {"success": True, "title": new_title}

    def update_author_display_name(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
        display_name: str,
    ) -> dict:
        """Переименовать автора только на этом треке (МузПлощадка), не в профиле."""
        raw = (display_name or "").strip()
        if raw:
            if len(raw) < 2:
                raise ValueError("Имя слишком короткое")
            if len(raw) > 60:
                raise ValueError("Имя не длиннее 60 символов")
            stored = raw
        else:
            stored = None

        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )
            conn.execute(
                "UPDATE user_library SET published_author_name = ? WHERE id = ?",
                (stored, library_id),
            )
            owner = conn.execute(
                """
                SELECT id, display_name FROM users
                WHERE id = ? AND COALESCE(is_persona, 0) = 0
                """,
                (track["user_id"],),
            ).fetchone()
        owner_name = (owner["display_name"] or "").strip() if owner else ""
        public_name = stored or owner_name or "Аноним"
        return {
            "success": True,
            "author_user_id": track["user_id"],
            "display_name": public_name,
            "published_author_name": stored,
            "owner_display_name": owner_name,
        }

    def clear_seed_engagement(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
    ) -> dict:
        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )
            likes_removed = conn.execute(
                """
                DELETE FROM track_likes
                WHERE library_id = ? AND COALESCE(is_seed, 0) = 1
                """,
                (library_id,),
            ).rowcount
            comments_removed = conn.execute(
                """
                DELETE FROM track_comments
                WHERE library_id = ? AND COALESCE(is_seed, 0) = 1
                """,
                (library_id,),
            ).rowcount
            likes = self._cabinet._sync_library_likes_count(conn, library_id)

        return {
            "success": True,
            "likes_removed": int(likes_removed),
            "comments_removed": int(comments_removed),
            "likes": likes,
        }

    def boost_track(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
        likes: int = 12,
        comments: int = 3,
    ) -> dict:
        likes = max(1, min(int(likes), MAX_LIKES_PER_REQUEST))
        comments = max(0, min(int(comments), 8))

        if self.persona_count() < max(comments, 3):
            self.create_personas(count=20)

        like_result = self.add_seed_likes(
            admin_user_id=admin_user_id,
            admin_role=admin_role,
            library_id=library_id,
            count=likes,
        )

        persona_rows = self.list_personas(limit=50)
        random.shuffle(persona_rows)
        added_comments: list[dict] = []
        templates = list(SEED_COMMENT_TEMPLATES)
        random.shuffle(templates)

        for idx in range(comments):
            if not persona_rows:
                break
            persona = persona_rows[idx % len(persona_rows)]
            text = templates[idx % len(templates)]
            added_comments.append(
                self.add_seed_comment(
                    admin_user_id=admin_user_id,
                    admin_role=admin_role,
                    library_id=library_id,
                    persona_id=persona["id"],
                    text=text,
                )
            )

        return {
            "success": True,
            "likes_added": like_result["added"],
            "likes": like_result["likes"],
            "comments_added": len(added_comments),
            "comments": added_comments,
        }

    def list_unclaimed_generations(
        self,
        *,
        hours: int = UNCLAIMED_HOURS,
        limit: int = 150,
    ) -> list[dict]:
        """Невыкупленные демо старше 14 дней. Сами на МузПлощадку не ставятся."""
        limit = max(1, min(limit, 300))
        hours = max(UNCLAIMED_HOURS, int(hours))
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()

        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    g.id,
                    g.title,
                    g.idea,
                    g.style,
                    g.plan_json,
                    g.created_at,
                    g.music_url_a,
                    g.music_url_b,
                    g.image_url_a,
                    g.image_url_b,
                    g.duration_a,
                    g.duration_b,
                    g.user_id,
                    g.guest_id,
                    u.display_name AS user_name,
                    EXISTS(
                        SELECT 1 FROM user_library ul
                        WHERE ul.generation_id = g.id AND ul.published_at IS NOT NULL
                    ) AS already_published
                FROM generations g
                LEFT JOIN users u ON u.id = g.user_id
                WHERE g.status = 'success'
                  AND COALESCE(g.purchased, 0) = 0
                  AND COALESCE(g.note_charged, 0) = 0
                  AND TRIM(COALESCE(g.story_book_id, '')) = ''
                  AND (g.music_url_a IS NOT NULL OR g.music_url_b IS NOT NULL)
                  AND g.created_at <= ?
                ORDER BY g.created_at DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()

        out = []
        for r in rows:
            plan = json.loads(r["plan_json"] or "{}")
            genre = plan.get("genre") or r["style"] or ""
            out.append({
                "id": r["id"],
                "title": r["title"] or "Без названия",
                "idea": r["idea"] or "",
                "style": r["style"] or "",
                "genre": genre,
                "created_at": r["created_at"],
                "has_a": bool(r["music_url_a"]),
                "has_b": bool(r["music_url_b"]),
                "preview_url_a": (
                    AudioAccessService.admin_unclaimed_preview_path(r["id"], 0)
                    if r["music_url_a"] else ""
                ),
                "preview_url_b": (
                    AudioAccessService.admin_unclaimed_preview_path(r["id"], 1)
                    if r["music_url_b"] else ""
                ),
                "image_url": r["image_url_a"] or r["image_url_b"] or "",
                "duration_a": r["duration_a"] or 0,
                "duration_b": r["duration_b"] or 0,
                "user_id": r["user_id"],
                "user_name": r["user_name"] or ("Гость" if r["guest_id"] else "Аноним"),
                "already_published": bool(r["already_published"]),
            })
        return out

    def unclaimed_preview_source(self, generation_id: str, variant: int) -> str:
        """Адрес файла для отрывка. Только демо, которое уже в этой вкладке."""
        if variant not in (0, 1):
            raise ValueError("Вариант должен быть A или B")
        with get_connection() as conn:
            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
        if not gen:
            raise ValueError("Генерация не найдена")
        if gen["status"] != "success":
            raise ValueError("Генерация не завершена успешно")
        if (
            int(gen["purchased"] or 0)
            or int(gen["note_charged"] or 0)
            or bool((gen["story_book_id"] or "").strip())
        ):
            raise ValueError("Эта песня уже выкуплена")
        if demo_claim_open(gen["created_at"] or ""):
            raise ValueError("Ещё не прошло 14 дней")
        url = gen["music_url_b"] if variant == 1 else gen["music_url_a"]
        if not url:
            raise ValueError("Аудио для этого варианта отсутствует")
        return url

    def publish_unclaimed_generation(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        generation_id: str,
        variant: str = "A",
        author_name: str | None = None,
        persona_id: str | None = None,
        title: str | None = None,
    ) -> dict:
        """Опубликовать невыкупленную генерацию на МузПлощадку от имени персоны или студии."""
        variant_key = variant.strip().upper()
        if variant_key not in {"A", "B"}:
            raise ValueError("Вариант должен быть A или B")

        with get_connection() as conn:
            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
            if not gen:
                raise ValueError("Генерация не найдена")
            if gen["status"] != "success":
                raise ValueError("Генерация не завершена успешно")
            if (
                int(gen["purchased"] or 0)
                or int(gen["note_charged"] or 0)
                or bool((gen["story_book_id"] or "").strip())
            ):
                raise ValueError("Эта песня уже выкуплена")
            if demo_claim_open(gen["created_at"] or ""):
                raise ValueError("Ещё не прошло 14 дней")

            url = gen["music_url_b"] if variant_key == "B" else gen["music_url_a"]
            if not url:
                raise ValueError(f"Аудио для варианта {variant_key} отсутствует")

            image = (
                (gen["image_url_b"] if variant_key == "B" else gen["image_url_a"])
                or gen["image_url_a"]
                or gen["image_url_b"]
                or ""
            )
            duration = (
                gen["duration_b"] if variant_key == "B" else gen["duration_a"]
            ) or 180

            plan = json.loads(gen["plan_json"] or "{}")
            genre = plan.get("genre") or gen["style"] or ""
            gen_idea = (gen["idea"] or "").strip()

            # Проверяем, не опубликован ли уже этот вариант
            existing = conn.execute(
                """
                SELECT id FROM user_library
                WHERE generation_id = ? AND variant = ? AND published_at IS NOT NULL
                """,
                (generation_id, variant_key),
            ).fetchone()
            if existing:
                raise ValueError("Этот вариант уже опубликован на МузПлощадке")

            pub_user_id = admin_user_id
            pub_author = (author_name or "").strip()

            if persona_id:
                persona = conn.execute(
                    "SELECT id, display_name FROM users WHERE id = ? AND COALESCE(is_persona, 0) = 1",
                    (persona_id,),
                ).fetchone()
                if persona:
                    pub_user_id = persona["id"]
                    if not pub_author:
                        pub_author = (persona["display_name"] or "").strip()

            if not pub_author:
                pub_author = "Студия SongForge"

            track_title = (title or "").strip() or gen["title"] or "Без названия"
            now = utc_now()
            lib_id = str(uuid.uuid4())

        # Вне транзакции: если аудио ещё не в S3 или обложка мертва/просрочена, чиним её.
        try:
            from backend.services.storage_service import StorageService

            storage = StorageService()
            if storage.enabled() and not int(gen["storage_synced"] or 0):
                storage.copy_generation(generation_id)
                with get_connection() as conn:
                    fresh_gen = conn.execute(
                        "SELECT music_url_a, music_url_b FROM generations WHERE id = ?",
                        (generation_id,),
                    ).fetchone()
                    if fresh_gen:
                        url = (
                            (fresh_gen["music_url_b"] if variant_key == "B" else fresh_gen["music_url_a"])
                            or url
                        )
        except Exception:
            log.warning("unclaimed audio S3 mirror skipped for %s", generation_id)

        try:
            repaired_image = _resolve_or_repair_cover(
                current_url=image,
                key_id=generation_id,
                variant_key=variant_key,
                title=track_title,
                genre=genre,
                idea=gen_idea,
            )
            if repaired_image != image:
                image = repaired_image
                col = "image_url_b" if variant_key == "B" else "image_url_a"
                with get_connection() as conn:
                    conn.execute(
                        f"UPDATE generations SET {col} = ? WHERE id = ?",
                        (image, generation_id),
                    )
        except Exception:
            log.exception("unclaimed cover repair failed for %s", generation_id)

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_library (
                    id, user_id, generation_id, title, variant, audio_url,
                    image_url, duration, lyrics, genre, purchased_at,
                    published_at, published_author_name, likes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    lib_id,
                    pub_user_id,
                    generation_id,
                    track_title,
                    variant_key,
                    url,
                    image,
                    duration,
                    gen["lyrics"] or "",
                    genre,
                    now,
                    now,
                    pub_author,
                ),
            )

        return {
            "success": True,
            "library_id": lib_id,
            "title": track_title,
            "variant": variant_key,
            "author_name": pub_author,
            "image_url": image,
            "published_at": now,
        }

    def regenerate_track_cover(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        library_id: str,
    ) -> dict:
        """Сгенерировать свежую квадратную обложку 1:1 для опубликованного трека через СОЮЗ."""
        with get_connection() as conn:
            track = self._get_published_track(conn, library_id)
            self._assert_showcase_access(
                track, admin_user_id=admin_user_id, admin_role=admin_role
            )
            gen_id = (track["generation_id"] or "").strip()
            gen_idea = ""
            if gen_id:
                gen_row = conn.execute(
                    "SELECT idea, optimized_idea FROM generations WHERE id = ?",
                    (gen_id,),
                ).fetchone()
                if gen_row:
                    gen_idea = (gen_row["optimized_idea"] or gen_row["idea"] or "").strip()

        title = (track["title"] or "Без названия").strip()
        genre = (track["genre"] or "").strip()
        variant_key = (track["variant"] or "A").strip().upper() or "A"

        new_url = _resolve_or_repair_cover(
            current_url="",
            key_id=gen_id or library_id,
            variant_key=variant_key,
            title=title,
            genre=genre,
            idea=gen_idea,
            force_generate=True,
        )
        if not new_url:
            raise ValueError("Не удалось сохранить новую обложку")

        with get_connection() as conn:
            conn.execute(
                "UPDATE user_library SET image_url = ? WHERE id = ?",
                (new_url, library_id),
            )
            if gen_id:
                col = "image_url_b" if variant_key == "B" else "image_url_a"
                conn.execute(
                    f"UPDATE generations SET {col} = ? WHERE id = ? AND (TRIM(COALESCE({col}, '')) = '' OR INSTR(LOWER(COALESCE({col}, '')), 'musicfile.removeai.ai') > 0)",
                    (new_url, gen_id),
                )

        return {
            "success": True,
            "library_id": library_id,
            "title": title,
            "image_url": new_url,
        }

    def backfill_missing_covers(
        self,
        *,
        admin_user_id: str,
        admin_role: str,
        limit: int = 15,
    ) -> dict:
        """Пакетно починить или догенерировать отсутствующие/мёртвые обложки у треков на МузПлощадке."""
        safe_limit = max(1, min(int(limit), 30))
        params: list = []
        owner_filter = ""
        if admin_role != "super_admin":
            owner_filter = " AND ul.user_id = ?"
            params.append(admin_user_id)

        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    ul.id,
                    ul.generation_id,
                    ul.variant,
                    ul.title,
                    ul.genre,
                    ul.image_url,
                    g.idea AS gen_idea,
                    g.optimized_idea AS gen_optimized_idea
                FROM user_library ul
                LEFT JOIN generations g ON g.id = ul.generation_id
                WHERE ul.published_at IS NOT NULL
                  AND ul.published_at != ''
                  {owner_filter}
                ORDER BY ul.published_at DESC
                """,
                params,
            ).fetchall()

        from backend.services.storage_service import StorageService

        storage = StorageService()
        candidates = []
        for r in rows:
            img = (r["image_url"] or "").strip()
            if _is_dead_cover_url(img):
                candidates.append(r)
            elif (
                storage.enabled()
                and not img.startswith(("/uploads/", "/assets/"))
                and not storage.is_our_storage_url(img)
            ):
                # Внешний CDN старых треков, ещё не перенесённый в наш S3
                candidates.append(r)

        fixed = 0
        failed = 0
        batch = candidates[:safe_limit]
        for r in batch:
            lib_id = r["id"]
            gen_id = (r["generation_id"] or "").strip()
            variant_key = (r["variant"] or "A").strip().upper() or "A"
            idea = (r["gen_optimized_idea"] or r["gen_idea"] or "").strip()
            try:
                new_url = _resolve_or_repair_cover(
                    current_url=r["image_url"] or "",
                    key_id=gen_id or lib_id,
                    variant_key=variant_key,
                    title=r["title"] or "Без названия",
                    genre=r["genre"] or "",
                    idea=idea,
                )
                if new_url and new_url != (r["image_url"] or "").strip():
                    with get_connection() as conn:
                        conn.execute(
                            "UPDATE user_library SET image_url = ? WHERE id = ?",
                            (new_url, lib_id),
                        )
                    fixed += 1
                elif not new_url:
                    failed += 1
            except Exception:
                log.exception("backfill cover failed for library_id=%s", lib_id)
                failed += 1

        remaining = max(0, len(candidates) - len(batch))
        return {
            "success": True,
            "checked": len(batch),
            "fixed": fixed,
            "failed": failed,
            "remaining": remaining,
        }

    def unclaimed_admin_notices(self, *, limit: int = 6) -> list[dict[str, str]]:
        """Имена песен для плашки в админке. Текст песни и почту сюда не кладём."""
        items = self.list_unclaimed_generations(limit=max(1, min(limit, 20)))
        notices: list[dict[str, str]] = []
        for item in items[:5]:
            notices.append(
                {
                    "level": "warning",
                    "message": unclaimed_notice_message(item.get("title") or ""),
                }
            )
        if len(items) > 5:
            notices.append(
                {
                    "level": "warning",
                    "message": (
                        "Ещё есть песни, которые не выкупили за 14 дней. "
                        "Откройте «Демо 14 дней»."
                    ),
                }
            )
        return notices

    def delete_unclaimed_generation(self, *, generation_id: str) -> dict:
        """Убрать невыкупленное демо с сайта. Купленную песню не трогаем."""
        generation_id = (generation_id or "").strip()
        if not generation_id:
            raise ValueError("Песня не найдена")

        with get_connection() as conn:
            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
            if not gen:
                raise ValueError("Песня не найдена")
            if (
                int(gen["purchased"] or 0)
                or int(gen["note_charged"] or 0)
                or bool((gen["story_book_id"] or "").strip())
            ):
                raise ValueError("Купленную песню удалять нельзя")
            if gen["status"] != "success":
                raise ValueError("Удалять можно только готовое демо")
            if demo_claim_open(gen["created_at"] or ""):
                raise ValueError("Ещё не прошло 14 дней")

            title = ((gen["title"] or "Без названия").strip()[:120] or "Без названия")
            removed = conn.execute(
                """
                DELETE FROM generations
                WHERE id = ?
                  AND status = 'success'
                  AND COALESCE(purchased, 0) = 0
                  AND COALESCE(note_charged, 0) = 0
                  AND TRIM(COALESCE(story_book_id, '')) = ''
                """,
                (generation_id,),
            )
            if removed.rowcount != 1:
                raise ValueError("Эту песню удалить нельзя")

            lib_rows = conn.execute(
                "SELECT id FROM user_library WHERE generation_id = ?",
                (generation_id,),
            ).fetchall()
            lib_ids = [row["id"] for row in lib_rows]
            for lib_id in lib_ids:
                conn.execute("DELETE FROM track_likes WHERE library_id = ?", (lib_id,))
                conn.execute(
                    "DELETE FROM track_comments WHERE library_id = ?",
                    (lib_id,),
                )
                conn.execute("DELETE FROM gift_links WHERE library_id = ?", (lib_id,))
            if lib_ids:
                conn.execute(
                    "DELETE FROM user_library WHERE generation_id = ?",
                    (generation_id,),
                )
            conn.execute(
                "DELETE FROM showcase_tracks WHERE generation_id = ?",
                (generation_id,),
            )
            conn.execute(
                """
                UPDATE messenger_followups
                SET canceled_at = ?
                WHERE generation_id = ?
                  AND sent_at IS NULL
                  AND canceled_at IS NULL
                """,
                (utc_now(), generation_id),
            )

        storage_cleared = True
        try:
            from backend.services.storage_service import StorageService

            storage_cleared = StorageService().delete_generation_mirror(generation_id)
        except Exception:
            log.exception("unclaimed audio delete failed: %s", generation_id)
            storage_cleared = False

        return {
            "success": True,
            "title": title,
            "removed_tracks": len(lib_ids),
            "storage_cleared": storage_cleared,
        }