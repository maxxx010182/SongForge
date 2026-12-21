"""Сервис генерации обложек и открыток через СОЮЗ и валюту «Кисти»."""

from __future__ import annotations

import io
import ipaddress
import json
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from backend.database.db import get_connection, init_db, utc_now
from backend.logger import log
from backend.services.art_director import ArtDirector, check_art_safety, list_templates
from backend.services.souz_image_client import SouzImageClient, SouzImageError
from backend.services.storage_service import StorageService, image_kind
from backend.settings import BRUSHES_PER_NOTE, UPLOADS_DIR

VALID_KINDS = frozenset({"song_cover", "gift_card", "general"})
VALID_ASPECTS = frozenset({"1:1", "3:4", "4:3", "9:16", "16:9", "2:3", "3:2"})
VALID_OUTPUT_FORMATS = frozenset({"original", "png", "jpeg", "webp"})

MAX_REFERENCES = 5
MAX_REFERENCE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_REFERENCE_BYTES = 15 * 1024 * 1024
MAX_CONCURRENT_DRAWING = 3
MIN_RESULT_BYTES = 500
MAX_RESULT_BYTES = 25 * 1024 * 1024
JOB_TIMEOUT_SEC = 600


@dataclass(frozen=True)
class ImageTier:
    id: str
    title: str
    subtitle: str
    brushes: int
    model: str
    resolution: str
    is_gif: bool
    formats: tuple[str, ...]

    def to_public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "subtitle": self.subtitle,
            "brushes": self.brushes,
            "resolution": self.resolution,
            "is_gif": self.is_gif,
            "formats": list(self.formats),
        }


IMAGE_TIERS: tuple[ImageTier, ...] = (
    ImageTier(
        id="standard_1k",
        title="Обычная картинка",
        subtitle="Чёткое изображение для обложек, открыток и соцсетей",
        brushes=2,
        model="gpt-image-2.5",
        resolution="1K",
        is_gif=False,
        formats=("original", "png", "jpeg", "webp"),
    ),
    ImageTier(
        id="animated_gif",
        title="Живая анимация GIF",
        subtitle="Короткая плавная анимация для открыток и сторис",
        brushes=4,
        model="gpt-image-2.6",
        resolution="512",
        is_gif=True,
        formats=("gif",),
    ),
)

_TIERS_BY_ID: dict[str, ImageTier] = {tier.id: tier for tier in IMAGE_TIERS}


class StudioImageError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _brushes_per_note() -> int:
    return max(1, int(BRUSHES_PER_NOTE or 20))


class StudioImageService:
    """Управление Кистями, обменом Нот, бесплатной обложкой и задачами СОЮЗ."""

    def __init__(self) -> None:
        init_db()
        self._souz = SouzImageClient()
        self._director = ArtDirector()
        self._storage = StorageService()
        self._locks_guard = threading.Lock()
        self._image_locks: dict[str, threading.Lock] = {}

    def _lock_for(self, image_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._image_locks.get(image_id)
            if lock is None:
                if len(self._image_locks) > 512:
                    self._image_locks.clear()
                lock = threading.Lock()
                self._image_locks[image_id] = lock
            return lock

    def config_for(self, user: dict | None) -> dict:
        notes = 0
        brushes = 0
        if user:
            notes, brushes = self.balances_of(str(user["id"]))
        return {
            "brushes_per_note": _brushes_per_note(),
            "souz_configured": self._souz.configured(),
            "max_references": MAX_REFERENCES,
            "tiers": [tier.to_public() for tier in IMAGE_TIERS],
            "aspect_ratios": sorted(VALID_ASPECTS),
            "templates": list_templates(),
            "balance": notes,
            "brushes": brushes,
        }

    def balances_of(self, user_id: str) -> tuple[int, int]:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT balance, brushes FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        if not row:
            return 0, 0
        return int(row["balance"] or 0), int(row["brushes"] or 0)

    def free_cover_eligible(self, user_id: str, generation_id: str) -> bool:
        gid = (generation_id or "").strip()
        if not user_id or not gid:
            return False
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT purchased, status, COALESCE(free_cover_used, 0) AS free_cover_used
                FROM generations
                WHERE id = ? AND user_id = ?
                """,
                (gid, user_id),
            ).fetchone()
        if not row:
            return False
        return (
            int(row["purchased"] or 0) == 1
            and row["status"] == "success"
            and int(row["free_cover_used"] or 0) == 0
        )

    def exchange_notes_to_brushes(self, *, user_id: str, notes: int) -> dict:
        count = int(notes)
        if count < 1 or count > 100:
            raise StudioImageError(400, "Укажите количество Нот от 1 до 100")
        rate = _brushes_per_note()
        added = count * rate
        now = utc_now()
        tx_id = str(uuid.uuid4())
        with get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE users
                SET balance = balance - ?, brushes = COALESCE(brushes, 0) + ?
                WHERE id = ? AND balance >= ?
                """,
                (count, added, user_id, count),
            )
            if cur.rowcount != 1:
                raise StudioImageError(400, "Недостаточно Нот на балансе для обмена")
            conn.execute(
                """
                INSERT INTO brush_transactions (
                    id, user_id, delta_brushes, delta_notes, reason, ref_id, created_at
                ) VALUES (?, ?, ?, ?, 'exchange', '', ?)
                """,
                (tx_id, user_id, added, -count, now),
            )
            row = conn.execute(
                "SELECT balance, brushes FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return {
            "success": True,
            "notes_spent": count,
            "brushes_added": added,
            "brushes_per_note": rate,
            "balance": int(row["balance"] or 0),
            "brushes": int(row["brushes"] or 0),
        }

    def list_images(self, user_id: str, *, limit: int = 30) -> list[dict]:
        safe_limit = max(1, min(int(limit), 100))
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM studio_images
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, safe_limit),
            ).fetchall()
        out = []
        image_ids = [str(r["id"]) for r in rows]
        ex_map: dict[str, tuple[str, str]] = {}
        if image_ids:
            placeholders = ",".join("?" for _ in image_ids)
            with get_connection() as conn:
                ex_rows = conn.execute(
                    f"""
                    SELECT studio_image_id, id, moderation_status
                    FROM art_exhibition
                    WHERE studio_image_id IN ({placeholders})
                    """,
                    tuple(image_ids),
                ).fetchall()
            ex_map = {
                str(r["studio_image_id"]): (str(r["id"]), str(r["moderation_status"]))
                for r in ex_rows
            }
        for row in rows:
            item = dict(row)
            if item["status"] == "drawing":
                self.settle(item["id"])
                fresh = self._get(item["id"])
                if fresh:
                    item = fresh
            ex_id, ex_status = ex_map.get(str(item["id"]), ("", ""))
            out.append(self._public(item, exhibition_id=ex_id, exhibition_status=ex_status))
        return out

    def get_image(self, *, user_id: str, image_id: str) -> dict:
        row = self._get(image_id)
        if not row or str(row["user_id"]) != str(user_id):
            raise StudioImageError(404, "Изображение не найдено")
        if row["status"] == "drawing":
            self.settle(image_id)
            row = self._get(image_id) or row
        with get_connection() as conn:
            ex = conn.execute(
                "SELECT id, moderation_status FROM art_exhibition WHERE studio_image_id = ?",
                (image_id,),
            ).fetchone()
        ex_id = str(ex["id"]) if ex else ""
        ex_status = str(ex["moderation_status"]) if ex else ""
        return self._public(row, exhibition_id=ex_id, exhibition_status=ex_status)

    def generate(
        self,
        *,
        user_id: str,
        prompt: str,
        kind: str = "general",
        tier_id: str = "standard_1k",
        aspect_ratio: str = "1:1",
        output_format: str = "original",
        template_id: str = "",
        card_text: str = "",
        generation_id: str = "",
        apply_to_track: bool = True,
        reference_files: list[tuple[str, bytes]] | None = None,
        reference_consent: bool = False,
        enhance: bool = True,
    ) -> dict:
        clean_kind = (kind or "general").strip().lower()
        if clean_kind not in VALID_KINDS:
            raise StudioImageError(400, "Неизвестный тип генерации")

        if clean_kind == "song_cover":
            tier = _TIERS_BY_ID["standard_1k"]
            clean_aspect = "1:1"
            raw_fmt = (output_format or "original").strip().lower()
            clean_format = raw_fmt if raw_fmt in tier.formats else "original"
        else:
            tier = _TIERS_BY_ID.get((tier_id or "standard_1k").strip())
            if not tier:
                raise StudioImageError(400, "Выбран недоступный режим качества")
            clean_aspect = (aspect_ratio or "1:1").strip()
            if clean_aspect not in VALID_ASPECTS:
                raise StudioImageError(400, "Неподдерживаемое соотношение сторон")
            clean_format = "gif" if tier.is_gif else (output_format or "original").strip().lower()
            if clean_format not in tier.formats:
                raise StudioImageError(400, "Неподдерживаемый формат файла для этого режима")

        clean_prompt = (prompt or "").strip()
        clean_card_text = (card_text or "").strip()
        clean_gen_id = (generation_id or "").strip()
        if (
            len(clean_prompt) < 3
            and not template_id.strip()
            and not (clean_kind == "song_cover" and clean_gen_id)
        ):
            raise StudioImageError(400, "Опишите идею или выберите шаблон")
        if len(clean_prompt) > 4000:
            raise StudioImageError(400, "Описание слишком длинное (до 4000 символов)")
        if len(clean_card_text) > 300:
            raise StudioImageError(400, "Текст для надписи на открытке — до 300 символов")

        try:
            check_art_safety(clean_prompt, clean_card_text)
        except ValueError as exc:
            raise StudioImageError(400, str(exc)) from exc

        refs = reference_files or []
        if len(refs) > MAX_REFERENCES:
            raise StudioImageError(400, f"Можно приложить не более {MAX_REFERENCES} фото")
        if refs and not reference_consent:
            raise StudioImageError(
                400,
                "Для загрузки фото-референса необходимо подтвердить согласие на обработку изображения",
            )

        validated_refs = _validate_reference_bytes(refs)

        if not self._souz.configured():
            raise StudioImageError(503, "Сервис генерации изображений временно недоступен")

        if self._count_drawing(user_id) >= MAX_CONCURRENT_DRAWING:
            self.settle_pending(limit=10)
            if self._count_drawing(user_id) >= MAX_CONCURRENT_DRAWING:
                raise StudioImageError(
                    429,
                    f"Дождитесь завершения текущих генераций (максимум {MAX_CONCURRENT_DRAWING} одновременно)",
                )

        song_ctx = self._load_song_context(user_id=user_id, generation_id=clean_gen_id)

        if clean_gen_id and not song_ctx:
            raise StudioImageError(404, "Трек не найден в вашем аккаунте")
        if clean_gen_id and clean_kind == "song_cover" and song_ctx.get("purchased") != "1":
            raise StudioImageError(
                403,
                "Обложку для трека можно создать только для выкупленной песни (для демо эта функция закрыта)",
            )

        enhanced_prompt = self._director.compose_prompt(
            user_prompt=clean_prompt,
            kind=clean_kind,
            template_id=template_id.strip(),
            card_text=clean_card_text,
            aspect_ratio=clean_aspect,
            is_gif=tier.is_gif,
            reference_count=len(validated_refs),
            song_title=song_ctx.get("title", ""),
            song_genre=song_ctx.get("genre", ""),
            song_mood=song_ctx.get("mood", ""),
            song_lyrics=song_ctx.get("lyrics", ""),
            enhance=enhance,
        )

        image_id = str(uuid.uuid4())
        use_free = (
            clean_kind == "song_cover"
            and tier.id == "standard_1k"
            and bool(clean_gen_id)
        )
        spent_brushes, claimed_free = self._reserve_charge(
            user_id=user_id,
            image_id=image_id,
            tier=tier,
            kind=clean_kind,
            generation_id=clean_gen_id,
            template_id=template_id.strip(),
            user_prompt=clean_prompt,
            enhanced_prompt=enhanced_prompt,
            aspect_ratio=clean_aspect,
            output_format=clean_format,
            try_free_cover=use_free,
            has_references=bool(validated_refs),
            card_text=clean_card_text,
        )

        uploaded_ref_ids: list[str] = []
        try:
            for idx, (filename, data, content_type) in enumerate(validated_refs):
                fid = self._souz.upload_reference(
                    filename=filename or f"ref_{idx + 1}.png",
                    data=data,
                    content_type=content_type,
                )
                uploaded_ref_ids.append(fid)

            if uploaded_ref_ids:
                with get_connection() as conn:
                    conn.execute(
                        "UPDATE studio_images SET ref_file_ids_json = ? WHERE id = ?",
                        (json.dumps(uploaded_ref_ids), image_id),
                    )

            job = self._souz.create_image_job(
                model=tier.model,
                prompt=enhanced_prompt,
                aspect_ratio=clean_aspect,
                resolution=tier.resolution,
                output_format=clean_format,
                references=uploaded_ref_ids or None,
                idempotency_key=f"sf-img-{image_id}",
                async_mode=True,
            )
        except SouzImageError as exc:
            self._cleanup_souz_files(uploaded_ref_ids)
            self._refund(image_id, str(exc))
            raise StudioImageError(
                400 if exc.status_code == 400 else 502, str(exc)
            ) from None
        except Exception as exc:
            log.warning("studio_image create failed id=%s err=%s", image_id, exc)
            self._cleanup_souz_files(uploaded_ref_ids)
            self._refund(image_id, "Не удалось запустить генерацию изображения")
            raise StudioImageError(502, "Не удалось запустить генерацию изображения") from None

        with get_connection() as conn:
            conn.execute(
                "UPDATE studio_images SET souz_job_id = ? WHERE id = ?",
                (job["job_id"], image_id),
            )

        if job["status"] == "completed":
            self._complete_from_job(
                image_id,
                job,
                apply_to_track=(apply_to_track and clean_kind == "song_cover"),
            )
        elif job["status"] == "failed":
            self._cleanup_souz_files(uploaded_ref_ids)
            self._refund(image_id, job.get("error_message") or "Ошибка генерации")

        row = self._get(image_id)
        notes, brushes = self.balances_of(user_id)
        return {
            "success": True,
            "image": self._public(row) if row else None,
            "balance": notes,
            "brushes": brushes,
            "used_free_cover": claimed_free,
            "brushes_spent": spent_brushes,
        }

    def settle_pending(self, *, limit: int = 20) -> int:
        """Фоновый дожим незавершённых задач Арт-студии."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id FROM studio_images
                WHERE status = 'drawing'
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        done = 0
        for row in rows:
            img_id = str(row["id"])
            self.settle(img_id)
            fresh = self._get(img_id)
            if fresh and fresh["status"] != "drawing":
                done += 1
        return done

    def settle(self, image_id: str, *, apply_to_track: bool = True) -> None:
        lock = self._lock_for(image_id)
        if not lock.acquire(blocking=False):
            return
        try:
            row = self._get(image_id)
            if not row or row["status"] != "drawing":
                return
            age = _age_sec(str(row["created_at"]))
            souz_job_id = str(row["souz_job_id"] or "").strip()
            if not souz_job_id:
                if age >= 60:
                    self._refund(image_id, "Задача генерации не создана")
                return
            try:
                job = self._souz.get_job(souz_job_id)
            except Exception as exc:
                log.info("studio_image poll error id=%s err=%s", image_id, exc)
                if age >= JOB_TIMEOUT_SEC:
                    self._cleanup_row_files(row)
                    self._refund(image_id, "Превышено время ожидания генерации")
                return

            status = job.get("status")
            if status == "waiting":
                if age >= JOB_TIMEOUT_SEC:
                    self._cleanup_row_files(row)
                    self._refund(image_id, "Превышено время ожидания генерации")
                return
            if status == "failed":
                self._cleanup_row_files(row)
                msg = job.get("error_message") or "Модель не смогла создать изображение"
                self._refund(image_id, msg)
                return
            self._complete_from_job(
                image_id,
                job,
                apply_to_track=(apply_to_track and row.get("kind") == "song_cover"),
            )
        finally:
            lock.release()

    def apply_cover_to_track(
        self,
        *,
        user_id: str,
        image_id: str,
        generation_id: str,
        variant: str = "both",
    ) -> dict:
        row = self._get(image_id)
        if not row or str(row["user_id"]) != str(user_id):
            raise StudioImageError(404, "Изображение не найдено")
        if row["status"] != "ready" or not row["image_url"]:
            raise StudioImageError(400, "Изображение ещё не готово")

        cover_url = str(row.get("preview_url") or row["image_url"]).strip()
        gid = (generation_id or "").strip()
        if not gid:
            raise StudioImageError(400, "Укажите трек")
        norm_var = (variant or "both").strip().lower()
        if norm_var not in {"both", "a", "b"}:
            raise StudioImageError(400, "Вариант должен быть a, b или both")

        with get_connection() as conn:
            gen = conn.execute(
                "SELECT id, purchased, user_id FROM generations WHERE id = ? AND user_id = ?",
                (gid, user_id),
            ).fetchone()
            if not gen:
                raise StudioImageError(404, "Трек не найден")
            if int(gen["purchased"] or 0) != 1:
                raise StudioImageError(
                    403, "Собственную обложку можно поставить только на выкупленный трек"
                )
            self._bind_cover_in_conn(
                conn,
                generation_id=gid,
                image_url=cover_url,
                variant=norm_var,
            )
        return {
            "success": True,
            "generation_id": gid,
            "image_url": cover_url,
            "variant": norm_var,
        }

    def download_payload(self, *, user_id: str, image_id: str) -> tuple[bytes, str, str]:
        """Вернуть (bytes, content_type, filename) для принудительного скачивания."""
        row = self._get(image_id)
        if not row or str(row["user_id"]) != str(user_id):
            raise StudioImageError(404, "Изображение не найдено")
        if row["status"] != "ready" or not row["image_url"]:
            raise StudioImageError(400, "Изображение ещё не готово")

        cached = _read_dl_cache(image_id)
        if cached is not None:
            data = cached
        else:
            src = str(row["image_url"]).strip()
            if src.startswith("/uploads/"):
                rel = src[len("/uploads/") :].lstrip("/").replace("..", "")
                local_path = (Path(UPLOADS_DIR) / rel).resolve()
                uploads_root = Path(UPLOADS_DIR).resolve()
                if not str(local_path).startswith(str(uploads_root)) or not local_path.is_file():
                    raise StudioImageError(404, "Файл не найден")
                data = local_path.read_bytes()
            elif _public_https(src):
                resp = requests.get(src, timeout=30)
                resp.raise_for_status()
                data = resp.content or b""
                _write_dl_cache(image_id, data)
            else:
                raise StudioImageError(400, "Недоступный адрес файла")
        kind = image_kind(data)
        if not kind:
            raise StudioImageError(502, "Повреждённый файл изображения")
        ctype, ext = kind
        fname = f"songforge-art-{image_id[:8]}.{ext}"
        return data, ctype, fname

    def delete_image(self, *, user_id: str, image_id: str) -> dict:
        row = self._get(image_id)
        if not row or str(row["user_id"]) != str(user_id):
            raise StudioImageError(404, "Изображение не найдено")
        if row["status"] == "drawing":
            raise StudioImageError(409, "Дождитесь завершения генерации перед удалением")

        _drop_dl_cache(image_id)
        uploads_root = Path(UPLOADS_DIR).resolve()
        candidate_urls: list[str] = []
        for col in ("image_url", "preview_url"):
            src = str(row.get(col) or "").strip()
            if src:
                candidate_urls.append(src)
            if src.startswith("/uploads/"):
                rel = src[len("/uploads/") :].lstrip("/").replace("..", "")
                local_path = (uploads_root / rel).resolve()
                if str(local_path).startswith(str(uploads_root)) and local_path.is_file():
                    try:
                        local_path.unlink()
                    except OSError:
                        pass

        with get_connection() as conn:
            ex_row = conn.execute(
                "SELECT id FROM art_exhibition WHERE studio_image_id = ?",
                (image_id,),
            ).fetchone()
            if ex_row:
                ex_id = str(ex_row["id"])
                conn.execute("DELETE FROM art_exhibition_likes WHERE exhibition_id = ?", (ex_id,))
                conn.execute("DELETE FROM art_exhibition_reports WHERE exhibition_id = ?", (ex_id,))
                conn.execute("DELETE FROM art_exhibition WHERE id = ?", (ex_id,))
            conn.execute(
                "DELETE FROM studio_images WHERE id = ? AND user_id = ?",
                (image_id, user_id),
            )
        self._cleanup_unused_s3_art(user_id=str(user_id), urls=candidate_urls)
        return {"success": True, "deleted_id": image_id}

    def _count_drawing(self, user_id: str) -> int:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM studio_images WHERE user_id = ? AND status = 'drawing'",
                (user_id,),
            ).fetchone()
        return int(row["cnt"] or 0) if row else 0

    def _extract_art_s3_key(self, *, user_id: str, url: str) -> str:
        raw = (url or "").strip()
        if not raw or raw.startswith("/uploads/"):
            return ""
        marker = f"/art/{user_id}/"
        idx = raw.find(marker)
        if idx == -1:
            return ""
        if self._storage.enabled():
            pub_base = self._storage.public_url("").rstrip("/")
            if pub_base and not raw.startswith(pub_base + "/"):
                return ""
        return raw[idx + 1 :].split("?", 1)[0]

    def _cleanup_unused_s3_art(self, *, user_id: str, urls: list[str]) -> None:
        if not urls or not self._storage.enabled() or not hasattr(self._storage, "delete_key"):
            return
        seen: set[str] = set()
        for url in urls:
            if url in seen:
                continue
            seen.add(url)
            key = self._extract_art_s3_key(user_id=user_id, url=url)
            if not key:
                continue
            with get_connection() as conn:
                used = conn.execute(
                    """
                    SELECT 1 FROM generations WHERE image_url_a = ? OR image_url_b = ?
                    UNION ALL
                    SELECT 1 FROM user_library WHERE image_url = ?
                    UNION ALL
                    SELECT 1 FROM studio_images WHERE image_url = ? OR preview_url = ?
                    LIMIT 1
                    """,
                    (url, url, url, url, url),
                ).fetchone()
            if not used:
                self._storage.delete_key(key)

    def _complete_from_job(
        self, image_id: str, job: dict, *, apply_to_track: bool
    ) -> None:
        row = self._get(image_id)
        if not row or row["status"] != "drawing":
            return
        source_url = str(job.get("url") or "").strip()
        try:
            data, content_type, ext = self._download_result(source_url)
            _write_dl_cache(image_id, data)
            stored_url = self._store_result(
                user_id=str(row["user_id"]),
                image_id=image_id,
                data=data,
                content_type=content_type,
                ext=ext,
            )
            web_url = stored_url
            thumb_bytes = _build_web_cover_jpeg(data, ext=ext)
            if thumb_bytes:
                web_url = self._store_result(
                    user_id=str(row["user_id"]),
                    image_id=f"{image_id}_web",
                    data=thumb_bytes,
                    content_type="image/jpeg",
                    ext="jpg",
                )
        except Exception as exc:
            log.warning("studio_image save failed id=%s err=%s", image_id, exc)
            if _age_sec(str(row["created_at"])) >= JOB_TIMEOUT_SEC:
                self._cleanup_row_files(row)
                self._refund(image_id, "Не удалось сохранить готовое изображение")
            return

        self._cleanup_row_files(row)
        now = utc_now()
        with get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE studio_images
                SET status = 'ready', image_url = ?, preview_url = ?, finished_at = ?, ref_file_ids_json = '[]'
                WHERE id = ? AND status = 'drawing'
                """,
                (stored_url, web_url, now, image_id),
            )
            if cur.rowcount == 1 and apply_to_track and row.get("generation_id"):
                gen = conn.execute(
                    "SELECT purchased FROM generations WHERE id = ? AND user_id = ?",
                    (row["generation_id"], row["user_id"]),
                ).fetchone()
                if gen and int(gen["purchased"] or 0) == 1:
                    self._bind_cover_in_conn(
                        conn,
                        generation_id=str(row["generation_id"]),
                        image_url=web_url,
                        variant="both",
                    )

    @staticmethod
    def _bind_cover_in_conn(
        conn, *, generation_id: str, image_url: str, variant: str = "both"
    ) -> None:
        if variant == "a":
            conn.execute(
                "UPDATE generations SET image_url_a = ?, cover_synced = 1 WHERE id = ?",
                (image_url, generation_id),
            )
            conn.execute(
                "UPDATE user_library SET image_url = ? WHERE generation_id = ? AND UPPER(variant) = 'A'",
                (image_url, generation_id),
            )
        elif variant == "b":
            conn.execute(
                "UPDATE generations SET image_url_b = ?, cover_synced = 1 WHERE id = ?",
                (image_url, generation_id),
            )
            conn.execute(
                "UPDATE user_library SET image_url = ? WHERE generation_id = ? AND UPPER(variant) = 'B'",
                (image_url, generation_id),
            )
        else:
            conn.execute(
                "UPDATE generations SET image_url_a = ?, image_url_b = ?, cover_synced = 1 WHERE id = ?",
                (image_url, image_url, generation_id),
            )
            conn.execute(
                "UPDATE user_library SET image_url = ? WHERE generation_id = ?",
                (image_url, generation_id),
            )

    def _download_result(self, url: str) -> tuple[bytes, str, str]:
        if not _public_https(url):
            raise RuntimeError("Недопустимый URL изображения")
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        data = resp.content or b""
        if not (MIN_RESULT_BYTES <= len(data) <= MAX_RESULT_BYTES):
            raise RuntimeError("Некорректный размер итогового файла")
        kind = image_kind(data)
        if kind is None:
            raise RuntimeError("Полученный файл не является изображением")
        content_type, ext = kind
        return data, content_type, ext

    def _store_result(
        self, *, user_id: str, image_id: str, data: bytes, content_type: str, ext: str
    ) -> str:
        rel_key = f"covers/{user_id}/{image_id}.{ext}"
        if self._storage.enabled():
            return self._storage.upload_bytes(
                key=rel_key, data=data, content_type=content_type
            )
        target_dir = Path(UPLOADS_DIR) / "covers" / user_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / f"{image_id}.{ext}"
        target_path.write_bytes(data)
        return f"/uploads/covers/{user_id}/{image_id}.{ext}"

    def _reserve_charge(
        self,
        *,
        user_id: str,
        image_id: str,
        tier: ImageTier,
        kind: str,
        generation_id: str,
        template_id: str,
        user_prompt: str,
        enhanced_prompt: str,
        aspect_ratio: str,
        output_format: str,
        try_free_cover: bool,
        has_references: bool = False,
        card_text: str = "",
    ) -> tuple[int, bool]:
        now = utc_now()
        claimed_free = False
        spent = 0
        with get_connection() as conn:
            if try_free_cover and generation_id:
                free_cur = conn.execute(
                    """
                    UPDATE generations
                    SET free_cover_used = 1
                    WHERE id = ? AND user_id = ?
                      AND purchased = 1 AND status = 'success'
                      AND COALESCE(free_cover_used, 0) = 0
                    """,
                    (generation_id, user_id),
                )
                claimed_free = free_cur.rowcount == 1

            if not claimed_free:
                spent = tier.brushes
                cur = conn.execute(
                    """
                    UPDATE users
                    SET brushes = COALESCE(brushes, 0) - ?
                    WHERE id = ? AND COALESCE(brushes, 0) >= ?
                    """,
                    (spent, user_id, spent),
                )
                if cur.rowcount != 1:
                    raise StudioImageError(
                        402,
                        f"Недостаточно Кистей (нужно {spent}). Обменяйте Ноты на Кисти.",
                    )
                conn.execute(
                    """
                    INSERT INTO brush_transactions (
                        id, user_id, delta_brushes, delta_notes, reason, ref_id, created_at
                    ) VALUES (?, ?, ?, 0, 'generate', ?, ?)
                    """,
                    (str(uuid.uuid4()), user_id, -spent, image_id, now),
                )

            conn.execute(
                """
                INSERT INTO studio_images (
                    id, user_id, kind, generation_id, template_id,
                    user_prompt, enhanced_prompt, model, aspect_ratio,
                    resolution, output_format, brushes_spent, used_free_cover,
                    has_references, card_text,
                    ref_file_ids_json, status, souz_job_id, image_url, preview_url,
                    error_message, created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', 'drawing', '', '', '', '', ?, '')
                """,
                (
                    image_id,
                    user_id,
                    kind,
                    generation_id,
                    template_id,
                    user_prompt,
                    enhanced_prompt,
                    tier.model,
                    aspect_ratio,
                    tier.resolution,
                    output_format,
                    spent,
                    1 if claimed_free else 0,
                    1 if has_references else 0,
                    card_text,
                    now,
                ),
            )
        return spent, claimed_free

    def _refund(self, image_id: str, error_message: str) -> None:
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT user_id, generation_id, brushes_spent, used_free_cover
                FROM studio_images
                WHERE id = ? AND status = 'drawing'
                """,
                (image_id,),
            ).fetchone()
            if not row:
                return
            cur = conn.execute(
                """
                UPDATE studio_images
                SET status = 'failed',
                    error_message = ?,
                    brushes_spent = 0,
                    used_free_cover = 0,
                    ref_file_ids_json = '[]',
                    finished_at = ?
                WHERE id = ? AND status = 'drawing'
                """,
                ((error_message or "Ошибка генерации")[:300], now, image_id),
            )
            if cur.rowcount != 1:
                return

            spent = int(row["brushes_spent"] or 0)
            used_free = int(row["used_free_cover"] or 0)
            if spent > 0:
                conn.execute(
                    "UPDATE users SET brushes = COALESCE(brushes, 0) + ? WHERE id = ?",
                    (spent, row["user_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO brush_transactions (
                        id, user_id, delta_brushes, delta_notes, reason, ref_id, created_at
                    ) VALUES (?, ?, ?, 0, 'refund', ?, ?)
                    """,
                    (str(uuid.uuid4()), row["user_id"], spent, image_id, now),
                )
            elif used_free == 1 and row["generation_id"]:
                conn.execute(
                    "UPDATE generations SET free_cover_used = 0 WHERE id = ? AND user_id = ?",
                    (row["generation_id"], row["user_id"]),
                )
        log.info("studio_image refunded id=%s", image_id)
        try:
            from backend.services.art_notify import notify_admin_art

            notify_admin_art(
                f"⚠️ Сбой Арт-студии (ресурсы возвращены пользователю)\n"
                f"ID: {image_id}\n"
                f"Пользователь: {row['user_id']}\n"
                f"Причина: {(error_message or 'Неизвестная ошибка')[:300]}"
            )
        except Exception:
            pass

    def _cleanup_row_files(self, row: dict) -> None:
        raw = row.get("ref_file_ids_json") or "[]"
        try:
            file_ids = json.loads(raw)
        except ValueError:
            file_ids = []
        if isinstance(file_ids, list) and file_ids:
            self._cleanup_souz_files([str(f) for f in file_ids if f])
            with get_connection() as conn:
                conn.execute(
                    "UPDATE studio_images SET ref_file_ids_json = '[]' WHERE id = ?",
                    (row["id"],),
                )

    def _cleanup_souz_files(self, file_ids: list[str]) -> None:
        for fid in file_ids:
            self._souz.delete_file(fid)

    def _load_song_context(self, *, user_id: str, generation_id: str) -> dict[str, str]:
        if not generation_id:
            return {}
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT title, style, lyrics, plan_json, purchased
                FROM generations
                WHERE id = ? AND user_id = ?
                """,
                (generation_id, user_id),
            ).fetchone()
        if not row:
            return {}
        genre = ""
        mood = ""
        if row["plan_json"]:
            try:
                plan = json.loads(row["plan_json"])
                genre = str(plan.get("genre") or "").strip()
                mood = str(plan.get("mood") or "").strip()
            except ValueError:
                pass
        return {
            "title": str(row["title"] or "").strip(),
            "genre": genre,
            "mood": mood,
            "lyrics": str(row["lyrics"] or "").strip(),
            "purchased": "1" if int(row["purchased"] or 0) == 1 else "0",
        }

    def _get(self, image_id: str) -> dict | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM studio_images WHERE id = ?",
                (image_id,),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _public(
        row: dict, *, exhibition_id: str = "", exhibition_status: str = ""
    ) -> dict:
        return {
            "id": row["id"],
            "kind": row["kind"],
            "generation_id": row["generation_id"] or "",
            "template_id": row["template_id"] or "",
            "user_prompt": row["user_prompt"] or "",
            "card_text": row.get("card_text") or "",
            "model": row["model"],
            "aspect_ratio": row["aspect_ratio"],
            "resolution": row["resolution"],
            "output_format": row["output_format"],
            "brushes_spent": int(row["brushes_spent"] or 0),
            "used_free_cover": bool(row["used_free_cover"]),
            "has_references": bool(int(row.get("has_references") or 0)),
            "exhibition_id": exhibition_id,
            "exhibition_status": exhibition_status,
            "status": row["status"],
            "image_url": row["image_url"] or "",
            "preview_url": row.get("preview_url") or "",
            "error_message": row["error_message"] or "",
            "created_at": row["created_at"],
            "finished_at": row["finished_at"] or "",
        }


def _build_web_cover_jpeg(data: bytes, *, ext: str) -> bytes | None:
    """Компактная прогрессивная JPEG-копия для галереи/Фонотеки/OG (GIF, не-JPEG или > 220 КБ)."""
    if ext in ("jpg", "jpeg") and len(data) <= 220_000:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((768, 768), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=84, optimize=True, progressive=True)
            out = buf.getvalue()
            return out if len(out) >= 500 else None
    except Exception:
        return None


def _validate_reference_bytes(
    refs: list[tuple[str, bytes]],
) -> list[tuple[str, bytes, str]]:
    validated: list[tuple[str, bytes, str]] = []
    total_bytes = 0
    for filename, data in refs:
        if not data:
            continue
        if len(data) > MAX_REFERENCE_BYTES:
            raise StudioImageError(400, "Размер каждого фото-референса — не более 5 МБ")
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_REFERENCE_BYTES:
            raise StudioImageError(400, "Суммарный размер приложенных фото — не более 15 МБ")
        kind = image_kind(data)
        if kind is None or kind[1] == "gif":
            raise StudioImageError(
                400, "Поддерживаются фото-референсы форматов JPEG, PNG или WEBP"
            )
        content_type, _ = kind
        validated.append((filename, data, content_type))
    return validated


def _age_sec(stamp: str) -> float:
    try:
        created = datetime.fromisoformat(stamp)
    except ValueError:
        return 0.0
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - created).total_seconds()


def _public_https(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return bool(address.is_global)


def _dl_cache_dir() -> Path:
    return Path(UPLOADS_DIR) / "_art_dl_cache"


def _safe_cache_key(image_id: str) -> str:
    return "".join(ch for ch in str(image_id or "") if ch.isalnum() or ch in "-_")[:64]


def _read_dl_cache(image_id: str) -> bytes | None:
    key = _safe_cache_key(image_id)
    if not key:
        return None
    target = _dl_cache_dir() / f"{key}.bin"
    try:
        if target.is_file() and target.stat().st_size >= MIN_RESULT_BYTES:
            return target.read_bytes()
    except OSError:
        return None
    return None


def _write_dl_cache(image_id: str, data: bytes) -> None:
    key = _safe_cache_key(image_id)
    if not key or not data or len(data) > MAX_RESULT_BYTES:
        return
    try:
        root = _dl_cache_dir()
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{key}.bin").write_bytes(data)
        files = sorted(root.glob("*.bin"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[80:]:
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _drop_dl_cache(image_id: str) -> None:
    key = _safe_cache_key(image_id)
    if not key:
        return
    try:
        target = _dl_cache_dir() / f"{key}.bin"
        if target.is_file():
            target.unlink()
    except OSError:
        pass
