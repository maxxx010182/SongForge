import json
import re
import uuid

from backend.database.db import get_connection, init_db, utc_now
from backend.logger import log
from backend.services.audio_access_service import AudioAccessService
from backend.services.demo_claim import demo_claim_open
from backend.settings import PREVIEW_LIMIT_SEC

_STYLE_PREFIX = "Стиль и звучание:"
_DIRECTIVE_PART_RE = re.compile(
    r"(?i)^(?:"
    r"instrumentals?"
    r"|no\s+vocals?"
    r"|without\s+vocals?"
    r"|duration\s*:\s*\d+\s*minutes?"
    r"|\d+\s*minutes?"
    r"|без\s+вокал\w*"
    r"|без\s+слов"
    r"|только\s+инструментал\w*"
    r")\.?$"
)


def _tidy_style(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").replace("\n", " ")).strip()
    text = re.sub(r"(,\s*){2,}", ", ", text)
    return text.strip(" ,.;")


def _is_style_tag(part: str) -> bool:
    latin = re.findall(r"[A-Za-z]{3,}", part)
    cyrillic = re.findall(r"[А-Яа-яЁё]{2,}", part)
    return len(latin) >= 1 and len(latin) >= len(cyrillic)


def _is_personal_part(part: str, blobs: list[str]) -> bool:
    token = part.strip(" .")
    if not token or _DIRECTIVE_PART_RE.match(token):
        return True
    if _is_style_tag(token):
        return False
    low = token.lower()
    if any(low in blob.lower() for blob in blobs if len(blob) >= 8):
        return True
    words = re.findall(r"[А-Яа-яЁё]{2,}", token)
    return len(words) >= 4 or token.endswith("...") or "!" in token


def _cut_personal_prefix(style: str, blob: str) -> str:
    """Убрать из стиля начало личной истории, в том числе обрезанное через «...»."""
    blob = " ".join((blob or "").split())
    if len(blob) < 12 or not style:
        return style
    found = re.search(re.escape(blob), style, flags=re.IGNORECASE)
    if found:
        style = style[: found.start()] + style[found.end() :]
    head = blob[:40].lower()
    if style.lower().startswith(head[:24]):
        ellipsis = style.find("...")
        if 0 <= ellipsis <= 200:
            style = style[ellipsis + 3 :]
    return style


def public_style_for_similar(
    style: str,
    *,
    idea: str = "",
    optimized_idea: str = "",
) -> str:
    """Стиль для кнопки «Похожее»: звучание, без истории автора и без режима «без слов»."""
    text = _tidy_style(style)
    if text.lower().startswith(_STYLE_PREFIX.lower()):
        text = text[len(_STYLE_PREFIX) :].strip()
    blobs = [idea or "", optimized_idea or ""]
    for blob in blobs:
        text = _cut_personal_prefix(text, blob)
    parts = [part.strip() for part in text.split(",") if part.strip()]
    kept = [part for part in parts if not _is_personal_part(part, blobs)]
    return _tidy_style(", ".join(kept))


def compose_similar_idea(
    *,
    idea: str = "",
    optimized_idea: str = "",
    style: str = "",
    genre: str = "",
) -> str:
    """Текст по кнопке «Похожее»: только стиль. Личная история и текст песни не копируются."""
    public = public_style_for_similar(
        style,
        idea=idea,
        optimized_idea=optimized_idea,
    )
    if public:
        return f"{_STYLE_PREFIX} {public}"
    genre = (genre or "").strip()
    if genre:
        return f"Трек в жанре {genre}, атмосферный и запоминающийся."
    return ""


class CabinetService:
    def __init__(self) -> None:
        init_db()

    @staticmethod
    def resolve_public_author_name(row) -> str:
        """Имя автора на МузПлощадке: override на треке или ник владельца."""
        keys = row.keys() if hasattr(row, "keys") else ()
        override = ""
        if "published_author_name" in keys:
            override = (row["published_author_name"] or "").strip()
        if override:
            return override
        for field in ("display_name", "author_name"):
            if field in keys:
                name = (row[field] or "").strip()
                if name:
                    return name
        return "Аноним"

    def user_owns_generation(self, user_id: str, generation_id: str) -> bool:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM generations WHERE id = ? AND user_id = ?",
                (generation_id, user_id),
            ).fetchone()
        return row is not None

    def _generation_to_history_item(self, row) -> dict:
        plan = json.loads(row["plan_json"] or "{}")
        genre = plan.get("genre", "")
        return {
            "id": row["id"],
            "title": row["title"] or "Без названия",
            "status": row["status"],
            "created_at": row["created_at"],
            "genre": genre,
            "purchased": bool(row["purchased"]),
            "has_preview_a": bool(row["music_url_a"]),
            "has_preview_b": bool(row["music_url_b"]),
            "image_url_a": row["image_url_a"] or row["image_url_b"],
            "image_url_b": row["image_url_b"] or row["image_url_a"],
            "claim_open": (
                bool(row["note_charged"])
                or bool((row["story_book_id"] or "").strip())
                or demo_claim_open(row["created_at"] or "")
            ),
        }

    def get_history_preview(
        self, *, user_id: str, generation_id: str, variant: str
    ) -> dict:
        variant_key = variant.strip().lower()
        if variant_key not in {"a", "b"}:
            raise ValueError("Неверный вариант")

        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM generations WHERE id = ? AND user_id = ?",
                (generation_id, user_id),
            ).fetchone()

        if not row:
            raise ValueError("Генерация не найдена")
        if row["purchased"]:
            raise ValueError("Трек уже куплен — откройте фонотеку")
        if row["status"] != "success":
            raise ValueError("Генерация ещё не готова")

        has_url = row["music_url_b"] if variant_key == "b" else row["music_url_a"]
        if not has_url:
            raise ValueError("Аудио не найдено")

        image_url = (
            row["image_url_b"] if variant_key == "b" else row["image_url_a"]
        ) or row["image_url_a"] or row["image_url_b"]

        variant_index = 1 if variant_key == "b" else 0
        return {
            "preview_url": AudioAccessService.preview_path(
                generation_id, variant_index
            ),
            "preview_limit_sec": PREVIEW_LIMIT_SEC,
            "title": row["title"] or "Без названия",
            "image_url": image_url,
        }

    def list_history(self, user_id: str) -> list[dict]:
        """Variant A: unpurchased generations only."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM generations
                WHERE user_id = ? AND purchased = 0 AND status = 'success'
                ORDER BY created_at DESC
                LIMIT 50
                """,
                (user_id,),
            ).fetchall()
        return [self._generation_to_history_item(r) for r in rows]

    def get_library_item_by_id(self, library_id: str):
        with get_connection() as conn:
            return conn.execute(
                "SELECT * FROM user_library WHERE id = ?",
                (library_id,),
            ).fetchone()

    def get_library_item(self, *, user_id: str, library_id: str):
        with get_connection() as conn:
            return conn.execute(
                "SELECT * FROM user_library WHERE id = ? AND user_id = ?",
                (library_id, user_id),
            ).fetchone()

    def list_library(self, user_id: str) -> list[dict]:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM user_library
                WHERE user_id = ?
                ORDER BY purchased_at DESC
                LIMIT 100
                """,
                (user_id,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "generation_id": r["generation_id"],
                "title": r["title"],
                "variant": r["variant"],
                "audio_url": r["audio_url"],
                "image_url": r["image_url"],
                "duration": r["duration"],
                "lyrics": r["lyrics"] or "",
                "genre": r["genre"] or "",
                "purchased_at": r["purchased_at"],
                "published_at": r["published_at"],
                "likes": int(r["likes"] or 0),
            }
            for r in rows
        ]

    def publish_library_track(self, *, user_id: str, library_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM user_library WHERE id = ? AND user_id = ?",
                (library_id, user_id),
            ).fetchone()
            if not row:
                raise ValueError("Трек не найден в фонотеке")
            if row["published_at"]:
                raise ValueError("Трек уже опубликован")
            now = utc_now()
            conn.execute(
                "UPDATE user_library SET published_at = ? WHERE id = ?",
                (now, library_id),
            )
        return {"success": True, "published_at": now, "message": "Трек опубликован"}

    def unpublish_library_track(self, *, user_id: str, library_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM user_library WHERE id = ? AND user_id = ?",
                (library_id, user_id),
            ).fetchone()
            if not row:
                raise ValueError("Трек не найден в фонотеке")
            if not row["published_at"]:
                raise ValueError("Трек не опубликован")
            conn.execute(
                "UPDATE user_library SET published_at = NULL WHERE id = ?",
                (library_id,),
            )
        return {"success": True, "published_at": None, "message": "Трек снят с публикации"}

    def delete_library_track(self, *, user_id: str, library_id: str) -> bool:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id FROM user_library WHERE id = ? AND user_id = ?",
                (library_id, user_id),
            ).fetchone()
            if not row:
                raise ValueError("Трек не найден в фонотеке")
            conn.execute("DELETE FROM user_library WHERE id = ?", (library_id,))
        return True

    def get_published_library_item(self, library_id: str):
        with get_connection() as conn:
            return conn.execute(
                """
                SELECT ul.*, u.display_name, u.avatar_url
                FROM user_library ul
                LEFT JOIN users u ON u.id = ul.user_id
                WHERE ul.id = ? AND ul.published_at IS NOT NULL
                """,
                (library_id,),
            ).fetchone()

    def _sync_library_likes_count(self, conn, library_id: str) -> int:
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM track_likes WHERE library_id = ?",
            (library_id,),
        ).fetchone()["c"]
        conn.execute(
            "UPDATE user_library SET likes = ? WHERE id = ?",
            (int(count), library_id),
        )
        return int(count)

    def like_published_track(self, *, user_id: str, library_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id FROM user_library
                WHERE id = ? AND published_at IS NOT NULL
                """,
                (library_id,),
            ).fetchone()
            if not row:
                raise ValueError("Публичный трек не найден")

            existing = conn.execute(
                """
                SELECT 1 FROM track_likes
                WHERE user_id = ? AND library_id = ?
                """,
                (user_id, library_id),
            ).fetchone()
            if existing:
                likes = self._sync_library_likes_count(conn, library_id)
                return {
                    "success": True,
                    "likes": likes,
                    "liked": True,
                    "already_liked": True,
                    "message": "Вы уже поставили лайк этому треку",
                }

            conn.execute(
                """
                INSERT INTO track_likes (user_id, library_id, created_at)
                VALUES (?, ?, ?)
                """,
                (user_id, library_id, utc_now()),
            )
            likes = self._sync_library_likes_count(conn, library_id)
        return {
            "success": True,
            "likes": likes,
            "liked": True,
            "already_liked": False,
            "message": "Лайк добавлен",
        }

    def unlike_published_track(self, *, user_id: str, library_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id FROM user_library
                WHERE id = ? AND published_at IS NOT NULL
                """,
                (library_id,),
            ).fetchone()
            if not row:
                raise ValueError("Публичный трек не найден")

            cur = conn.execute(
                """
                DELETE FROM track_likes
                WHERE user_id = ? AND library_id = ?
                """,
                (user_id, library_id),
            )
            likes = self._sync_library_likes_count(conn, library_id)
            removed = cur.rowcount > 0
        return {
            "success": True,
            "likes": likes,
            "liked": False,
            "already_liked": False,
            "message": "Лайк отменён" if removed else "Лайк не был поставлен",
        }

    def list_track_comments(self, *, library_id: str, limit: int = 50) -> dict:
        limit = max(1, min(limit, 100))
        with get_connection() as conn:
            published = conn.execute(
                """
                SELECT id FROM user_library
                WHERE id = ? AND published_at IS NOT NULL
                """,
                (library_id,),
            ).fetchone()
            if not published:
                raise ValueError("Публичный трек не найден")

            rows = conn.execute(
                f"""
                SELECT tc.id, tc.text, tc.created_at, u.display_name
                FROM track_comments tc
                LEFT JOIN users u ON u.id = tc.user_id
                WHERE tc.library_id = ?
                ORDER BY tc.created_at DESC
                LIMIT {limit}
                """,
                (library_id,),
            ).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) AS c FROM track_comments WHERE library_id = ?",
                (library_id,),
            ).fetchone()["c"]
        items = [
            {
                "id": r["id"],
                "text": r["text"],
                "author_name": (r["display_name"] or "").strip() or "Аноним",
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return {"items": items, "total": int(total)}

    def add_track_comment(
        self, *, user_id: str, library_id: str, text: str
    ) -> dict:
        body = (text or "").strip()
        if len(body) < 2:
            raise ValueError("Комментарий слишком короткий")
        if len(body) > 500:
            raise ValueError("Комментарий не длиннее 500 символов")

        with get_connection() as conn:
            published = conn.execute(
                """
                SELECT id FROM user_library
                WHERE id = ? AND published_at IS NOT NULL
                """,
                (library_id,),
            ).fetchone()
            if not published:
                raise ValueError("Публичный трек не найден")

            user = conn.execute(
                "SELECT display_name FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            comment_id = str(uuid.uuid4())
            now = utc_now()
            conn.execute(
                """
                INSERT INTO track_comments (id, library_id, user_id, text, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (comment_id, library_id, user_id, body, now),
            )
        return {
            "id": comment_id,
            "text": body,
            "author_name": (user["display_name"] or "").strip() or "Аноним",
            "created_at": now,
        }

    def list_explore(self, *, limit: int = 180, user_id: str | None = None) -> list[dict]:
        limit = max(1, min(limit, 300))
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    ul.*,
                    u.display_name,
                    u.avatar_url,
                    g.idea AS gen_idea,
                    g.optimized_idea AS gen_optimized_idea,
                    g.style AS gen_style,
                    (
                        SELECT COUNT(*)
                        FROM track_likes tl
                        WHERE tl.library_id = ul.id
                    ) AS likes_count,
                    (
                        SELECT COUNT(*)
                        FROM track_comments tc
                        WHERE tc.library_id = ul.id
                    ) AS comment_count,
                    CASE
                        WHEN ? IS NOT NULL AND EXISTS (
                            SELECT 1 FROM track_likes tl2
                            WHERE tl2.library_id = ul.id AND tl2.user_id = ?
                        ) THEN 1
                        ELSE 0
                    END AS liked_by_me
                FROM user_library ul
                LEFT JOIN users u ON u.id = ul.user_id
                LEFT JOIN generations g ON g.id = ul.generation_id
                WHERE ul.published_at IS NOT NULL
                ORDER BY likes_count DESC, ul.published_at DESC
                LIMIT {limit}
                """,
                (user_id, user_id),
            ).fetchall()
        return [self._explore_item_from_row(r) for r in rows]

    def _explore_item_from_row(self, row) -> dict:
        author = self.resolve_public_author_name(row)
        likes = row["likes_count"] if "likes_count" in row.keys() else row["likes"]
        liked = bool(row["liked_by_me"]) if "liked_by_me" in row.keys() else False
        comments = row["comment_count"] if "comment_count" in row.keys() else 0
        keys = row.keys()
        idea = (row["gen_idea"] or "") if "gen_idea" in keys else ""
        optimized = (
            (row["gen_optimized_idea"] or "") if "gen_optimized_idea" in keys else ""
        )
        style = (row["gen_style"] or "") if "gen_style" in keys else ""
        genre = row["genre"] or ""
        return {
            "id": row["id"],
            "title": row["title"] or "Без названия",
            "genre": genre,
            "image_url": row["image_url"] or "",
            "duration": row["duration"] or 0,
            "likes": int(likes or 0),
            "published_at": row["published_at"] or "",
            "author_name": author,
            "author_avatar_url": row["avatar_url"],
            "listen_url": f"/api/explore/{row['id']}/listen",
            "liked_by_me": liked,
            "comment_count": int(comments or 0),
            "similar_idea": compose_similar_idea(
                idea=idea,
                optimized_idea=optimized,
                style=style,
                genre=genre,
            ),
        }

    def link_generation_to_user(self, *, production_id: str, user_id: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE generations SET user_id = ? WHERE id = ?",
                (user_id, production_id),
            )

    def link_guest_generations(self, *, guest_id: str, user_id: str) -> int:
        with get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE generations
                SET user_id = ?, guest_id = NULL
                WHERE guest_id = ? AND (user_id IS NULL OR user_id = '')
                """,
                (user_id, guest_id),
            )
        return cur.rowcount

    def _save_generation_to_library(self, conn, *, gen, user_id: str) -> list[str]:
        plan = json.loads(gen["plan_json"] or "{}")
        genre = plan.get("genre", "")
        now = utc_now()
        labels = ["A", "B"]
        urls = [gen["music_url_a"], gen["music_url_b"]]
        images = [gen["image_url_a"], gen["image_url_b"]]
        durations = [gen["duration_a"], gen["duration_b"]]
        title = gen["title"] or "Без названия"
        saved_ids: list[str] = []

        for i in range(2):
            if not urls[i]:
                continue
            existing = conn.execute(
                """
                SELECT id FROM user_library
                WHERE generation_id = ? AND UPPER(variant) = ?
                """,
                (gen["id"], labels[i]),
            ).fetchone()
            if existing:
                continue
            lib_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO user_library (
                    id, user_id, generation_id, title, variant, audio_url,
                    image_url, duration, lyrics, genre, purchased_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lib_id,
                    user_id,
                    gen["id"],
                    f"{title} (вариант {labels[i]})",
                    labels[i],
                    urls[i],
                    images[i],
                    durations[i],
                    gen["lyrics"],
                    genre,
                    now,
                ),
            )
            saved_ids.append(lib_id)
        return saved_ids

    def update_library_audio_urls(
        self,
        *,
        generation_id: str,
        url_a: str | None = None,
        url_b: str | None = None,
    ) -> None:
        with get_connection() as conn:
            if url_a:
                conn.execute(
                    """
                    UPDATE user_library
                    SET audio_url = ?
                    WHERE generation_id = ? AND variant = 'A'
                    """,
                    (url_a, generation_id),
                )
            if url_b:
                conn.execute(
                    """
                    UPDATE user_library
                    SET audio_url = ?
                    WHERE generation_id = ? AND variant = 'B'
                    """,
                    (url_b, generation_id),
                )

    def update_library_image_urls(
        self,
        *,
        generation_id: str,
        url_a: str | None = None,
        url_b: str | None = None,
    ) -> None:
        with get_connection() as conn:
            if url_a is not None:
                conn.execute(
                    """
                    UPDATE user_library
                    SET image_url = ?
                    WHERE generation_id = ? AND UPPER(variant) = 'A'
                    """,
                    (url_a, generation_id),
                )
            if url_b is not None:
                conn.execute(
                    """
                    UPDATE user_library
                    SET image_url = ?
                    WHERE generation_id = ? AND UPPER(variant) = 'B'
                    """,
                    (url_b, generation_id),
                )

    def library_entry_count(self, generation_id: str) -> int:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?",
                (generation_id,),
            ).fetchone()
        return int(row["c"]) if row else 0

    def _sync_library_in_conn(self, conn, generation_id: str) -> bool:
        from backend.services.storage_service import cover_keep_params, cover_keep_sql

        keep_image = cover_keep_sql("image_url")
        gen = conn.execute(
            "SELECT * FROM generations WHERE id = ?",
            (generation_id,),
        ).fetchone()
        if not gen or gen["status"] != "success":
            return False
        count_row = conn.execute(
            "SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?",
            (generation_id,),
        ).fetchone()
        if not count_row or int(count_row["c"] or 0) == 0:
            return False
        updated = False
        pairs = [
            ("A", gen["music_url_a"], gen["image_url_a"], gen["duration_a"]),
            ("B", gen["music_url_b"], gen["image_url_b"], gen["duration_b"]),
        ]
        for variant, url, image, duration in pairs:
            if not url:
                continue
            cur = conn.execute(
                f"""
                UPDATE user_library
                SET audio_url = ?,
                    image_url = {keep_image},
                    duration = ?
                WHERE generation_id = ? AND variant = ?
                """,
                (
                    url,
                    *cover_keep_params(image),
                    duration,
                    generation_id,
                    variant,
                ),
            )
            if cur.rowcount:
                updated = True
        return updated

    def sync_library_audio_from_generation(self, generation_id: str) -> bool:
        """Обновить MP3 в фонотеке, если повторная генерация на том же production_id."""
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._sync_library_in_conn(conn, generation_id)

    def ensure_library_from_generation(self, generation_id: str) -> bool:
        """Дописать фонотеку, если success и URL есть, а user_library пуст."""
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
            if not gen or not gen["user_id"] or gen["status"] != "success":
                return False
            if not (gen["music_url_a"] or gen["music_url_b"]):
                return False
            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?",
                (generation_id,),
            ).fetchone()
            if count_row and int(count_row["c"] or 0) > 0:
                return False
            self._save_generation_to_library(conn, gen=gen, user_id=gen["user_id"])
            if gen["note_charged"] or gen["purchased"] or (gen["story_book_id"] or "").strip():
                conn.execute(
                    "UPDATE generations SET purchased = 1, showcase_eligible = 0 WHERE id = ?",
                    (generation_id,),
                )
        return True

    def complete_prepaid_generation(self, generation_id: str) -> bool:
        """После успешной музыки: нота уже списана при старте — кладём в фонотеку атомарно (без дублей при гонке)."""
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
            if (
                not gen
                or not gen["user_id"]
                or (not gen["note_charged"] and not (gen["story_book_id"] or "").strip())
            ):
                return False
            if gen["status"] != "success":
                return False
            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?",
                (generation_id,),
            ).fetchone()
            if count_row and int(count_row["c"] or 0) > 0:
                return self._sync_library_in_conn(conn, generation_id)
            self._save_generation_to_library(conn, gen=gen, user_id=gen["user_id"])
            conn.execute(
                "UPDATE generations SET purchased = 1, showcase_eligible = 0 WHERE id = ?",
                (generation_id,),
            )
        return True

    def purchase_generation(self, *, user_id: str, generation_id: str) -> dict:
        try:
            from backend.services.storage_service import StorageService

            storage = StorageService()
            storage.copy_generation(generation_id)
            storage.copy_covers(generation_id, respect_schedule=True)
        except Exception:
            log.exception("copy before purchase failed: %s", generation_id)
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute(
                "SELECT balance FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if not user:
                raise ValueError("Пользователь не найден")

            gen = conn.execute(
                "SELECT * FROM generations WHERE id = ? AND user_id = ?",
                (generation_id, user_id),
            ).fetchone()
            if not gen:
                raise ValueError("Генерация не найдена")
            if gen["purchased"]:
                raise ValueError("Уже куплено")
            if gen["status"] != "success":
                raise ValueError("Генерация ещё не готова")
            is_prepaid_gift = bool(gen["note_charged"]) or bool(
                (gen["story_book_id"] or "").strip()
            )
            if not is_prepaid_gift and not demo_claim_open(gen["created_at"] or ""):
                raise ValueError(
                    "Срок выкупа прошёл. Права на это демо перешли сервису."
                )

            claim_cur = conn.execute(
                "UPDATE generations SET purchased = 1, showcase_eligible = 0 WHERE id = ? AND purchased = 0",
                (generation_id,),
            )
            if claim_cur.rowcount != 1:
                raise ValueError("Уже куплено")

            charge_balance = not is_prepaid_gift
            if charge_balance:
                cur = conn.execute(
                    "UPDATE users SET balance = balance - 1 WHERE id = ? AND balance >= 1",
                    (user_id,),
                )
                if cur.rowcount == 0:
                    raise ValueError("Недостаточно нот на балансе")

            saved_ids = self._save_generation_to_library(
                conn, gen=gen, user_id=user_id
            )

            new_balance = conn.execute(
                "SELECT balance FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()["balance"]

        return {
            "success": True,
            "generation_id": generation_id,
            "library_ids": saved_ids,
            "balance": new_balance,
        }

    def add_balance(self, user_id: str, amount: int) -> int:
        with get_connection() as conn:
            conn.execute(
                "UPDATE users SET balance = balance + ? WHERE id = ?",
                (amount, user_id),
            )
            row = conn.execute(
                "SELECT balance FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return int(row["balance"])