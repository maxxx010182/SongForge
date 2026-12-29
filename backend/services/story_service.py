"""Бизнес-логика конструктора детских сказок по фото: анкета, обложка, дожимы, генерация PDF."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from backend import settings
from backend.database.db import get_connection, init_db, utc_now
from backend.logger import log
from backend.services.art_director import check_art_safety
from backend.services.payment_service import PaymentService
from backend.services.story_catalog import (
    MAX_FREE_COVER_GENERATIONS_PER_DAY,
    MAX_PAGE_REROLLS_PER_BOOK,
    MAX_REROLLS_PER_BOOK,
    PDF_FORMATS,
    STORY_PAGES_COUNT,
    STORY_PRICES,
    get_age,
    get_pdf_format,
    get_plot,
    get_style,
    get_theme,
)
from backend.services.story_image_engine import StoryImageEngine, StoryImageError
from backend.services.story_pdf_builder import (
    build_book_pdf,
    render_format_guide_image,
    stamp_cover_title,
)
from backend.services.story_writer import (
    StoryPlan,
    StoryWriter,
    build_cover_prompt,
    build_page_illustration_prompt,
    fallback_song_brief,
    story_needs_critic,
)
from backend.settings import DATA_DIR, SITE_URL, STORY_MAX_BOT_TOKEN

STORY_STORAGE_DIR = DATA_DIR / "storybooks"


def _pdf_sign_secret() -> bytes:
    seed = (STORY_MAX_BOT_TOKEN or "songforge-story-dev-pdf").encode("utf-8")
    return hashlib.sha256(seed + b":pdf-dl-v1").digest()


def sign_story_pdf(book_id: str, format_id: str) -> str:
    msg = f"{book_id}:{format_id}".encode("utf-8")
    return hmac.new(_pdf_sign_secret(), msg, hashlib.sha256).hexdigest()[:24]


def verify_story_pdf_sig(book_id: str, format_id: str, sig: str) -> bool:
    expected = sign_story_pdf(book_id, format_id)
    return bool(sig) and hmac.compare_digest(expected, str(sig).strip())

STAGE_IDLE = "idle"
STAGE_NAME = "name"
STAGE_GENDER = "gender"
STAGE_AGE = "age"
STAGE_STYLE = "style"
STAGE_THEME = "theme"
STAGE_PLOT = "plot"
STAGE_CUSTOM_IDEA = "custom_idea"
STAGE_FACTS = "facts"
STAGE_PHOTO = "photo"
STAGE_COVER_READY = "cover_ready"

_NUDGE_1_DELAY_MIN = 60
_NUDGE_2_DELAY_HOURS = 23  # +1ч + 23ч = +24ч от обложки


def _story_dir(book_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", book_id) or "unknown"
    path = STORY_STORAGE_DIR / safe
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_filename(title: str, fmt_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-zА-Яа-яЁё0-9_-]+", "_", (title or "skazka")).strip("_")
    cleaned = cleaned[:40] or "skazka"
    return f"{cleaned}_{fmt_id}.pdf"


def normalize_uploaded_photo(raw: bytes) -> bytes:
    """Проверяет, убирает EXIF, поворачивает и сжимает фото героя (152-ФЗ гигиена)."""
    if not raw or len(raw) < 512 or len(raw) > 20 * 1024 * 1024:
        raise ValueError("Фото слишком маленькое или больше 20 МБ")
    try:
        with Image.open(BytesIO(raw)) as img:
            fixed = ImageOps.exif_transpose(img).convert("RGB")
            w, h = fixed.size
            if min(w, h) < 80:
                raise ValueError("Разрешение фото слишком низкое")
            max_side = max(w, h)
            if max_side > 1600:
                scale = 1600.0 / max_side
                fixed = fixed.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.Resampling.LANCZOS,
                )
            out = BytesIO()
            fixed.save(out, format="JPEG", quality=90, optimize=True)
            return out.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Не удалось прочитать изображение") from exc


def _load_json(raw: str, default: Any) -> Any:
    try:
        parsed = json.loads(raw or "")
        return parsed
    except Exception:
        return default


def _remove_file_quiet(path_str: str) -> None:
    if not path_str:
        return
    try:
        p = Path(path_str)
        if p.is_file():
            p.unlink()
    except OSError:
        pass


class StoryService:
    """Управляет контактами, анкетами, бесплатной обложкой, оплатой и PDF."""

    def __init__(
        self,
        *,
        writer: StoryWriter | None = None,
        image_engine: StoryImageEngine | None = None,
        payments: PaymentService | None = None,
    ) -> None:
        self._writer = writer or StoryWriter()
        self._images = image_engine or StoryImageEngine()
        self._payments = payments or PaymentService()

    # ------------------------------------------------------------------
    # Контакты и анкета (draft)
    # ------------------------------------------------------------------

    def get_or_create_contact(
        self,
        *,
        max_user_id: int | str,
        chat_id: int | str | None = None,
        name: str = "",
    ) -> dict:
        uid = str(max_user_id).strip()
        cid_str = str(chat_id or "")
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM story_contacts WHERE max_user_id = ?",
                (uid,),
            ).fetchone()
            if row:
                if (name and name != row["name"]) or (cid_str and cid_str != row["max_chat_id"]):
                    conn.execute(
                        """
                        UPDATE story_contacts
                        SET name = COALESCE(NULLIF(?, ''), name),
                            max_chat_id = COALESCE(NULLIF(?, ''), max_chat_id),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (name, cid_str, now, row["id"]),
                    )
                    row = conn.execute(
                        "SELECT * FROM story_contacts WHERE id = ?",
                        (row["id"],),
                    ).fetchone()
                return dict(row)

            contact_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO story_contacts (
                    id, max_user_id, max_chat_id, name, consent_at,
                    funnel_stage, draft_json, active_book_id, free_covers_used,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, '', ?, '{}', '', 0, ?, ?)
                """,
                (contact_id, uid, cid_str, name or "", STAGE_IDLE, now, now),
            )
            created = conn.execute(
                "SELECT * FROM story_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
            return dict(created)

    def get_contact_by_id(self, contact_id: str) -> dict | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM story_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_draft(self, contact: dict) -> dict:
        data = _load_json(contact.get("draft_json") or "{}", {})
        return data if isinstance(data, dict) else {}

    def update_contact(
        self,
        contact_id: str,
        *,
        stage: str | None = None,
        draft_patch: dict | None = None,
        replace_draft: dict | None = None,
        active_book_id: str | None = None,
        consent_at: str | None = None,
    ) -> dict:
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM story_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
            if not row:
                raise ValueError("Контакт не найден")
            next_stage = stage if stage is not None else row["funnel_stage"]
            if replace_draft is not None:
                next_draft = replace_draft
            else:
                next_draft = _load_json(row["draft_json"] or "{}", {})
                if not isinstance(next_draft, dict):
                    next_draft = {}
                if draft_patch:
                    next_draft.update(draft_patch)
            next_book = active_book_id if active_book_id is not None else row["active_book_id"]
            next_consent = consent_at if consent_at is not None else row["consent_at"]
            conn.execute(
                """
                UPDATE story_contacts
                SET funnel_stage = ?,
                    draft_json = ?,
                    active_book_id = ?,
                    consent_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    next_stage,
                    json.dumps(next_draft, ensure_ascii=False),
                    next_book,
                    next_consent,
                    now,
                    contact_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM story_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
        return dict(updated)

    def reset_quiz(self, contact_id: str, *, stage: str = STAGE_NAME) -> dict:
        return self.update_contact(contact_id, stage=stage, replace_draft={})

    def grant_consent(self, contact_id: str) -> dict:
        return self.update_contact(contact_id, consent_at=utc_now())

    # ------------------------------------------------------------------
    # Книги, лимиты, бесплатная обложка и перерисовка
    # ------------------------------------------------------------------

    def get_book(self, book_id: str) -> dict | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM story_books WHERE id = ?",
                (book_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_done_books(self, contact_id: str, *, limit: int = 8) -> list[dict]:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM story_books
                WHERE contact_id = ? AND status = 'done'
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (contact_id, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_covers_last_24h(self, contact_id: str) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with get_connection() as conn:
            cnt = conn.execute(
                """
                SELECT COUNT(*) FROM story_books
                WHERE contact_id = ? AND cover_path != '' AND created_at >= ?
                """,
                (contact_id, cutoff),
            ).fetchone()[0]
        return int(cnt or 0)

    def create_free_cover(
        self,
        *,
        contact: dict,
        photo_bytes: bytes,
    ) -> dict:
        """Создаёт запись книги, планирует сюжет и рисует первую бесплатную обложку с заголовком."""
        init_db()
        if self.count_covers_last_24h(contact["id"]) >= MAX_FREE_COVER_GENERATIONS_PER_DAY:
            raise ValueError(
                f"Сегодня уже создано {MAX_FREE_COVER_GENERATIONS_PER_DAY} бесплатных обложек. "
                "Загляните завтра или откройте уже готовую сказку!"
            )

        clean_photo = normalize_uploaded_photo(photo_bytes)
        draft = self.get_draft(contact)
        hero_name = str(draft.get("hero_name") or "").strip() or "Малыш"
        gender = str(draft.get("gender") or "").strip()
        age_id = str(draft.get("age_id") or "4_6")
        style_id = str(draft.get("style_id") or "pixar_3d")
        theme_id = str(draft.get("theme_id") or "new_year")
        plot_id = str(draft.get("plot_id") or "surprise")
        facts = str(draft.get("facts") or "")
        custom_idea = str(draft.get("custom_idea") or "")

        check_art_safety(hero_name, facts, custom_idea)

        book_id = uuid.uuid4().hex[:16]
        bdir = _story_dir(book_id)
        photo_path = bdir / "hero_orig.jpg"
        photo_path.write_bytes(clean_photo)

        if callable(getattr(type(self._writer), "draft_cover_outline", None)):
            plan = self._writer.draft_cover_outline(
                hero_name=hero_name,
                age_id=age_id,
                theme_id=theme_id,
                plot_id=plot_id,
                style_id=style_id,
                gender=gender,
                facts=facts,
                custom_idea=custom_idea,
            )
        else:
            plan = self._writer.draft_story(
                hero_name=hero_name,
                age_id=age_id,
                theme_id=theme_id,
                plot_id=plot_id,
                style_id=style_id,
                gender=gender,
                facts=facts,
                custom_idea=custom_idea,
            )
        age = get_age(age_id)
        plot = get_plot(theme_id, plot_id)
        cover_prompt = build_cover_prompt(
            hero_name=hero_name,
            age_label=age.label,
            style_id=style_id,
            theme_id=theme_id,
            plot_title=plot.title if theme_id != "custom" else (custom_idea or plan.title),
            facts=facts,
            variation_seed=0,
            scene_hint=plan.cover_scene_prompt,
        )

        try:
            raw_cover, provider = self._images.generate_image(
                prompt=cover_prompt,
                reference_paths=[photo_path],
                aspect_ratio="1:1",
                resolution="1K",
                idempotency_prefix=f"cov-{book_id}",
            )
            stamped = stamp_cover_title(
                raw_cover,
                plan.title,
                theme_id=theme_id,
                style_id=style_id,
                age_id=age_id,
            )
        except Exception:
            _remove_file_quiet(str(photo_path))
            raise

        clean_cover_path = bdir / "cover_clean.jpg"
        clean_cover_path.write_bytes(raw_cover)
        cover_path = bdir / "cover.jpg"
        cover_path.write_bytes(stamped)

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        next_nudge = (now_dt + timedelta(minutes=_NUDGE_1_DELAY_MIN)).isoformat()
        story_payload = {
            "title": plan.title,
            "moral": plan.moral,
            "gender": gender,
            "hero_visual": plan.hero_visual,
            "cover_scene_prompt": plan.cover_scene_prompt,
            "pages": plan.pages,
            "custom_idea": custom_idea,
            "cover_provider": provider,
        }

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO story_books (
                    id, contact_id, max_user_id, status,
                    hero_name, age_id, theme_id, plot_id, style_id, facts,
                    title, moral, hero_visual, photo_path, cover_path,
                    story_json, pages_json, pdf_paths_json,
                    rerolls_used, price_rub, order_id, paid_at,
                    nudge_stage, next_nudge_at, fail_msg, created_at, updated_at
                )
                VALUES (
                    ?, ?, ?, 'cover_ready',
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, '[]', '{}',
                    0, ?, '', '',
                    0, ?, '', ?, ?
                )
                """,
                (
                    book_id,
                    contact["id"],
                    contact["max_user_id"],
                    hero_name,
                    age_id,
                    theme_id,
                    plot.id,
                    style_id,
                    facts,
                    plan.title,
                    plan.moral,
                    plan.hero_visual,
                    str(photo_path),
                    str(cover_path),
                    json.dumps(story_payload, ensure_ascii=False),
                    STORY_PRICES["story_399"],
                    next_nudge,
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE story_contacts SET free_covers_used = free_covers_used + 1 WHERE id = ?",
                (contact["id"],),
            )

        self.update_contact(
            contact["id"],
            stage=STAGE_COVER_READY,
            active_book_id=book_id,
        )
        return self.get_book(book_id)  # type: ignore[return-value]

    def reroll_cover(self, *, contact_id: str, book_id: str) -> dict:
        book = self.get_book(book_id)
        if not book or book["contact_id"] != contact_id:
            raise ValueError("Книга не найдена")
        if book["status"] != "cover_ready":
            raise ValueError("Перерисовать можно только бесплатную обложку до оплаты")
        used = int(book.get("rerolls_used") or 0)
        if used >= MAX_REROLLS_PER_BOOK:
            raise ValueError(f"Доступно до {MAX_REROLLS_PER_BOOK} перерисовок обложки для одной книги")
        photo_path = Path(str(book.get("photo_path") or ""))
        if not photo_path.is_file():
            raise ValueError("Фото для перерисовки удалено. Начните новую анкету!")

        story_data = _load_json(book.get("story_json") or "{}", {})
        age = get_age(book["age_id"])
        plot = get_plot(book["theme_id"], book["plot_id"])
        next_seed = used + 1
        cover_prompt = build_cover_prompt(
            hero_name=book["hero_name"],
            age_label=age.label,
            style_id=book["style_id"],
            theme_id=book["theme_id"],
            plot_title=plot.title if book["theme_id"] != "custom" else str(story_data.get("custom_idea") or book["title"]),
            facts=book["facts"],
            variation_seed=next_seed,
            scene_hint=str(story_data.get("cover_scene_prompt") or ""),
        )
        raw_cover, _ = self._images.generate_image(
            prompt=cover_prompt,
            reference_paths=[photo_path],
            aspect_ratio="1:1",
            resolution="1K",
            idempotency_prefix=f"reroll-{book_id}-{next_seed}",
        )
        stamped = stamp_cover_title(
            raw_cover,
            book["title"],
            theme_id=book["theme_id"],
            style_id=book["style_id"],
            age_id=book["age_id"],
        )
        clean_cover_path = _story_dir(book_id) / "cover_clean.jpg"
        clean_cover_path.write_bytes(raw_cover)
        cover_path = _story_dir(book_id) / "cover.jpg"
        cover_path.write_bytes(stamped)
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET cover_path = ?, rerolls_used = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(cover_path), next_seed, utc_now(), book_id),
            )
        return self.get_book(book_id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Оплата и дожимы (399 -> 299 -> 249 ₽)
    # ------------------------------------------------------------------

    def eligible_package_for_book(self, book: dict, requested_pkg: str) -> str:
        """Не позволяет подделать скидку до наступления окна дожима."""
        nudge_stage = int(book.get("nudge_stage") or 0)
        if requested_pkg == "story_249" and nudge_stage >= 2:
            return "story_249"
        if requested_pkg in {"story_299", "story_249"} and nudge_stage >= 1:
            return "story_299"
        return "story_399"

    def start_payment(self, *, contact_id: str, book_id: str, package_id: str) -> dict:
        book = self.get_book(book_id)
        if not book or book["contact_id"] != contact_id:
            raise ValueError("Книга не найдена")
        if book["status"] in {"queued", "generating", "done"}:
            raise ValueError("Эта книга уже оплачена")
        pkg = self.eligible_package_for_book(book, package_id)
        order = self._payments.create_story_order(
            contact_id=contact_id,
            book_id=book_id,
            package_id=pkg,
        )
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET order_id = ?, price_rub = ?, updated_at = ?
                WHERE id = ?
                """,
                (order["order_id"], STORY_PRICES[pkg], utc_now(), book_id),
            )
        return order

    def mark_admin_test_queued(self, book_id: str) -> dict | None:
        """Бесплатный запуск генерации книги без оплаты (только для ADMIN_MAX_USER_ID)."""
        book = self.get_book(book_id)
        if not book:
            return None
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET status = 'queued',
                    paid_at = ?,
                    next_nudge_at = NULL,
                    fail_msg = '',
                    updated_at = ?
                WHERE id = ? AND status IN ('cover_ready', 'failed')
                """,
                (now, now, book_id),
            )
        return self.get_book(book_id)

    def on_order_paid(self, order_id: str) -> dict | None:
        """Вызывается после GetPlatinum/stub webhook оплаты сказки."""
        now = utc_now()
        with get_connection() as conn:
            order_row = conn.execute(
                "SELECT * FROM payment_orders WHERE id = ?",
                (order_id,),
            ).fetchone()
            if not order_row:
                return None
            book_row = conn.execute(
                "SELECT * FROM story_books WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if not book_row:
                uid = str(order_row["user_id"] or "")
                contact_id = uid.removeprefix("story:")
                if contact_id:
                    book_row = conn.execute(
                        """
                        SELECT * FROM story_books
                        WHERE contact_id = ? AND status = 'cover_ready'
                        ORDER BY updated_at DESC
                        LIMIT 1
                        """,
                        (contact_id,),
                    ).fetchone()
            if not book_row:
                log.warning("on_order_paid: story book not found for order=%s", order_id)
                return None
            if str(book_row["status"]) in {"queued", "generating", "done"}:
                return dict(book_row)
            conn.execute(
                """
                UPDATE story_books
                SET status = 'queued',
                    order_id = ?,
                    paid_at = ?,
                    next_nudge_at = NULL,
                    fail_msg = '',
                    updated_at = ?
                WHERE id = ? AND status IN ('cover_ready', 'failed')
                """,
                (order_id, now, now, book_row["id"]),
            )
            updated = conn.execute(
                "SELECT * FROM story_books WHERE id = ?",
                (book_row["id"],),
            ).fetchone()
        return dict(updated) if updated else None

    def list_due_nudges(self, *, limit: int = 20) -> list[dict]:
        now = utc_now()
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM story_books
                WHERE status = 'cover_ready'
                  AND nudge_stage IN (0, 1)
                  AND next_nudge_at IS NOT NULL
                  AND next_nudge_at <= ?
                ORDER BY next_nudge_at ASC
                LIMIT ?
                """,
                (now, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def advance_nudge(self, book_id: str, *, from_stage: int) -> None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        if from_stage == 0:
            next_stage = 1
            next_price = STORY_PRICES["story_299"]
            next_due = (now_dt + timedelta(hours=_NUDGE_2_DELAY_HOURS)).isoformat()
        else:
            next_stage = 2
            next_price = STORY_PRICES["story_249"]
            next_due = None
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET nudge_stage = ?,
                    price_rub = ?,
                    next_nudge_at = ?,
                    updated_at = ?
                WHERE id = ? AND nudge_stage = ?
                """,
                (next_stage, next_price, next_due, now, book_id, from_stage),
            )

    def delay_nudge(self, book_id: str, *, minutes: int = 20) -> None:
        later = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        with get_connection() as conn:
            conn.execute(
                "UPDATE story_books SET next_nudge_at = ?, updated_at = ? WHERE id = ?",
                (later, utc_now(), book_id),
            )

    # ------------------------------------------------------------------
    # Фоновая генерация 10 сцен + сборка 3 форматов PDF
    # ------------------------------------------------------------------

    def claim_next_queued_book(self) -> dict | None:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id FROM story_books
                WHERE status = 'queued'
                ORDER BY paid_at ASC, created_at ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            cur = conn.execute(
                """
                UPDATE story_books
                SET status = 'generating', updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (utc_now(), row["id"]),
            )
            if cur.rowcount != 1:
                return None
            claimed = conn.execute(
                "SELECT * FROM story_books WHERE id = ?",
                (row["id"],),
            ).fetchone()
        return dict(claimed) if claimed else None

    def generate_all_pages(
        self,
        book: dict,
        *,
        on_progress: Any = None,
    ) -> dict:
        """Генерирует 10 иллюстраций с опорой на фото + обложку и очищает исходное фото ребёнка."""
        book_id = book["id"]
        bdir = _story_dir(book_id)
        story_data = _load_json(book.get("story_json") or "{}", {})
        gender = str(story_data.get("gender") or "").strip()
        raw_pages = list(story_data.get("pages") or [])
        fresh_draft = False
        if len(raw_pages) < STORY_PAGES_COUNT:
            draft_kwargs: dict[str, Any] = dict(
                hero_name=book["hero_name"],
                age_id=book["age_id"],
                theme_id=book["theme_id"],
                plot_id=book["plot_id"],
                style_id=book["style_id"],
                gender=gender,
                facts=book["facts"],
                custom_idea=str(story_data.get("custom_idea") or ""),
                seed_title=book["title"],
            )
            draft_params = inspect.signature(self._writer.draft_story).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in draft_params.values())
            if "cover_scene_prompt" in draft_params or has_varkw:
                draft_kwargs["cover_scene_prompt"] = str(story_data.get("cover_scene_prompt") or "")
            if "hero_visual" in draft_params or has_varkw:
                draft_kwargs["hero_visual"] = str(book.get("hero_visual") or story_data.get("hero_visual") or "")
            plan = self._writer.draft_story(**draft_kwargs)
            raw_pages = plan.pages
            story_data["pages"] = raw_pages
            # Свежий текст уже написан по расширенному ТЗ — не дублируем дорогой второй проход polish_story,
            # а критика запускаем только если Python-эвристика заметила короткую главу или сбой рода
            story_data["polished"] = True
            if not story_needs_critic(
                plan,
                age_id=book["age_id"],
                gender=gender,
                hero_name=book["hero_name"],
                facts=book["facts"],
            ):
                story_data["critic_checked"] = True
            fresh_draft = True
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET story_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(story_data, ensure_ascii=False), utc_now(), book_id),
                )

        # Второй литературный проход — только если книгу заранее набросали старым коротким драфтом
        if not fresh_draft and not story_data.get("polished") and hasattr(self._writer, "polish_story"):
            plan_to_polish = StoryPlan(
                title=book["title"],
                moral=book["moral"],
                hero_visual=str(book.get("hero_visual") or story_data.get("hero_visual") or ""),
                cover_scene_prompt=str(story_data.get("cover_scene_prompt") or ""),
                pages=raw_pages,
            )
            polished = self._writer.polish_story(
                plan_to_polish,
                hero_name=book["hero_name"],
                age_id=book["age_id"],
                gender=gender,
                facts=book["facts"],
            )
            raw_pages = polished.pages
            story_data["pages"] = raw_pages
            story_data["moral"] = polished.moral
            story_data["polished"] = True
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET moral = ?, story_json = ?, updated_at = ? WHERE id = ?",
                    (
                        polished.moral,
                        json.dumps(story_data, ensure_ascii=False),
                        utc_now(),
                        book_id,
                    ),
                )
            book["moral"] = polished.moral

        # Агент-критик: проверяет род, грамматику, объём страниц, связность сюжета и мораль
        if not story_data.get("critic_checked") and hasattr(self._writer, "critique_and_fix_story"):
            plan_to_check = StoryPlan(
                title=book["title"],
                moral=book["moral"],
                hero_visual=str(book.get("hero_visual") or story_data.get("hero_visual") or ""),
                cover_scene_prompt=str(story_data.get("cover_scene_prompt") or ""),
                pages=raw_pages,
            )
            checked = self._writer.critique_and_fix_story(
                plan_to_check,
                hero_name=book["hero_name"],
                age_id=book["age_id"],
                theme_id=book["theme_id"],
                gender=gender,
                facts=book["facts"],
            )
            raw_pages = checked.pages
            story_data["pages"] = raw_pages
            story_data["moral"] = checked.moral
            # Сохраняем уже утверждённое название обложки, чтобы стр. 1 и стр. 12 никогда не расходились
            kept_title = str(book.get("title") or "").strip() if book.get("cover_path") else ""
            final_title = kept_title or checked.title
            story_data["title"] = final_title
            story_data["critic_checked"] = True
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET title = ?, moral = ?, story_json = ?, updated_at = ? WHERE id = ?",
                    (
                        final_title,
                        checked.moral,
                        json.dumps(story_data, ensure_ascii=False),
                        utc_now(),
                        book_id,
                    ),
                )
            book["title"] = final_title
            book["moral"] = checked.moral

        # Отдельный агент-иллюстратор: 10 разных локаций/ракурсов + заодно готовит song_prompt (без лишнего вызова LLM)
        if not story_data.get("directed") and hasattr(self._writer, "direct_illustrations"):
            plan_to_direct = StoryPlan(
                title=book["title"],
                moral=book["moral"],
                hero_visual=str(book.get("hero_visual") or story_data.get("hero_visual") or ""),
                cover_scene_prompt=str(story_data.get("cover_scene_prompt") or ""),
                pages=raw_pages,
            )
            directed = self._writer.direct_illustrations(
                plan_to_direct,
                hero_name=book["hero_name"],
                age_id=book["age_id"],
                theme_id=book["theme_id"],
                style_id=book["style_id"],
                gender=gender,
                facts=book["facts"],
            )
            raw_pages = directed.pages
            cast_lock = directed.cast_lock or directed.hero_visual
            story_data["pages"] = raw_pages
            story_data["cast_lock"] = cast_lock
            story_data["directed"] = True
            if getattr(directed, "song_prompt", "") and not story_data.get("song_prompt"):
                story_data["song_prompt"] = directed.song_prompt
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET story_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(story_data, ensure_ascii=False), utc_now(), book_id),
                )

        # Бриф песни к сказке: если direct_illustrations его ещё не вернул — добираем отдельно
        if not story_data.get("song_prompt"):
            plan_for_song = StoryPlan(
                title=book["title"],
                moral=book["moral"],
                hero_visual=str(book.get("hero_visual") or story_data.get("hero_visual") or ""),
                cover_scene_prompt=str(story_data.get("cover_scene_prompt") or ""),
                pages=raw_pages,
            )
            if hasattr(self._writer, "build_song_brief"):
                song_prompt = self._writer.build_song_brief(
                    plan_for_song,
                    hero_name=book["hero_name"],
                    age_id=book["age_id"],
                    theme_id=book["theme_id"],
                    gender=gender,
                    facts=book["facts"],
                )
            else:
                song_prompt = fallback_song_brief(
                    title=book["title"],
                    hero_name=book["hero_name"],
                    gender=gender,
                    age_id=book["age_id"],
                    moral=book["moral"],
                    facts=book["facts"],
                )
            story_data["song_prompt"] = song_prompt
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET story_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(story_data, ensure_ascii=False), utc_now(), book_id),
                )

        existing_pages = _load_json(book.get("pages_json") or "[]", [])
        done_by_idx: dict[int, dict] = {}
        for item in existing_pages:
            if isinstance(item, dict) and item.get("index"):
                p = Path(str(item.get("image_path") or ""))
                if p.is_file():
                    done_by_idx[int(item["index"])] = item

        refs: list[Path] = []
        orig_photo = Path(str(book.get("photo_path") or ""))
        cover_clean = bdir / "cover_clean.jpg"
        cover_path = Path(str(book.get("cover_path") or ""))
        cover_ref = cover_clean if cover_clean.is_file() else cover_path
        has_orig = orig_photo.is_file()
        if has_orig:
            # На всех 10 страницах отправляем ТОЛЬКО 1 чистый референс — фото героя,
            # чтобы не затягивать толпу персонажей или кукольную текстуру с обложки.
            refs.append(orig_photo)
        elif cover_ref.is_file():
            refs.append(cover_ref)
        qa_ref = orig_photo if has_orig else (cover_ref if cover_ref.is_file() else None)

        age = get_age(book["age_id"])
        hero_visual = str(book.get("hero_visual") or story_data.get("hero_visual") or "")
        cast_lock = str(story_data.get("cast_lock") or hero_visual)

        results: list[dict] = []
        for idx, page_spec in enumerate(raw_pages[:STORY_PAGES_COUNT], start=1):
            if idx in done_by_idx:
                results.append(done_by_idx[idx])
                continue
            scene_title = str(page_spec.get("scene_title") or f"Глава {idx}")
            text = str(page_spec.get("text") or "")
            scene_prompt = str(page_spec.get("illustration_prompt") or scene_title)
            full_prompt = build_page_illustration_prompt(
                scene_prompt=scene_prompt,
                hero_visual=hero_visual,
                style_id=book["style_id"],
                age_label=age.label,
                page_num=idx,
                cast_lock=cast_lock,
                has_cover_ref=not has_orig and bool(refs),
                single_cover_ref=not has_orig and bool(refs),
            )
            try:
                img_bytes, provider, qa_note = self._generate_verified_page_image(
                    book_id=book_id,
                    page_idx=idx,
                    full_prompt=full_prompt,
                    scene_prompt=scene_prompt,
                    refs=refs,
                    idempotency_prefix=f"pg-{book_id}-{idx}",
                    ref_photo_path=qa_ref,
                    chapter_text=text,
                )
            except StoryImageError as exc:
                with get_connection() as conn:
                    conn.execute(
                        """
                        UPDATE story_books
                        SET status = 'failed',
                            pages_json = ?,
                            fail_msg = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            json.dumps(results, ensure_ascii=False),
                            str(exc)[:300],
                            utc_now(),
                            book_id,
                        ),
                    )
                raise

            out_img = bdir / f"page_{idx:02d}.png"
            out_img.write_bytes(img_bytes)
            results.append(
                {
                    "index": idx,
                    "scene_title": scene_title,
                    "text": text,
                    "image_path": str(out_img),
                    "provider": provider,
                    "qa_note": qa_note,
                }
            )
            with get_connection() as conn:
                conn.execute(
                    "UPDATE story_books SET pages_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(results, ensure_ascii=False), utc_now(), book_id),
                )
            if on_progress:
                try:
                    on_progress(idx, STORY_PAGES_COUNT)
                except Exception:
                    log.debug("on_progress hook failed", exc_info=True)

        # 152-ФЗ: оригинальное фото ребёнка больше не нужно после создания всей книги
        _remove_file_quiet(str(orig_photo))
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET status = 'done',
                    photo_path = '',
                    pages_json = ?,
                    fail_msg = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(results, ensure_ascii=False), utc_now(), book_id),
            )
        return self.get_book(book_id)  # type: ignore[return-value]

    def _inspect_with_context(
        self,
        img_bytes: bytes,
        *,
        scene_prompt: str,
        ref_photo_path: Path | None,
        chapter_text: str,
    ) -> tuple[bool, str]:
        fn = getattr(self._writer, "inspect_story_image", None)
        if not callable(fn):
            return True, ""
        params = inspect.signature(fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {"expected_desc": scene_prompt}
        if ("ref_photo_path" in params or has_varkw) and ref_photo_path is not None:
            kwargs["ref_photo_path"] = ref_photo_path
        if ("chapter_text" in params or has_varkw) and chapter_text:
            kwargs["chapter_text"] = chapter_text
        return fn(img_bytes, **kwargs)

    def _generate_verified_page_image(
        self,
        *,
        book_id: str,
        page_idx: int,
        full_prompt: str,
        scene_prompt: str,
        refs: list[Path],
        idempotency_prefix: str,
        prefer_backup: bool = False,
        ref_photo_path: Path | None = None,
        chapter_text: str = "",
    ) -> tuple[bytes, str, str]:
        """Генерирует иллюстрацию и проверяет двухкадровым Vision QA.

        При дефекте: сначала 1 перерисовка на основной gpt-image-2.5 (~1 ₽) с точечной правкой и перепроверкой,
        и только если обе попытки не прошли QA — эскалация на резерв nano-banana-2 (~2 ₽).
        """
        gen_kwargs: dict[str, Any] = {
            "prompt": full_prompt,
            "reference_paths": refs,
            "aspect_ratio": "1:1",
            "resolution": "1K",
            "idempotency_prefix": idempotency_prefix,
        }
        img_params = inspect.signature(self._images.generate_image).parameters
        has_prefer_backup = "prefer_backup" in img_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in img_params.values()
        )
        if has_prefer_backup:
            gen_kwargs["prefer_backup"] = prefer_backup
        img_bytes, provider = self._images.generate_image(**gen_kwargs)
        qa_note = "skip"

        if settings.STORY_VISION_QA_ENABLED and callable(getattr(type(self._writer), "inspect_story_image", None)):
            try:
                qa_ok, qa_defect = self._inspect_with_context(
                    img_bytes,
                    scene_prompt=scene_prompt,
                    ref_photo_path=ref_photo_path,
                    chapter_text=chapter_text,
                )
                qa_note = "ok"
                if not qa_ok:
                    log.warning(
                        "story Vision QA flagged book=%s page=%s (%s): %s; retrying on primary model",
                        book_id,
                        page_idx,
                        provider,
                        qa_defect,
                    )
                    retry1_kwargs = dict(gen_kwargs)
                    retry1_kwargs["prompt"] = (
                        f"{full_prompt} CRITICAL VISUAL FIX: {qa_defect}. "
                        f"Keep exact single hero likeness/age from Reference image 1, natural skin tone, 2 normal arms, grounded scene physics."
                    )
                    retry1_kwargs["idempotency_prefix"] = f"{idempotency_prefix}-qa"
                    try:
                        r1_bytes, r1_prov = self._images.generate_image(**retry1_kwargs)
                        r1_ok, r1_defect = self._inspect_with_context(
                            r1_bytes,
                            scene_prompt=scene_prompt,
                            ref_photo_path=ref_photo_path,
                            chapter_text=chapter_text,
                        )
                        if r1_ok:
                            return r1_bytes, f"{r1_prov}+qa1", f"fixed1:{qa_defect[:60]}"
                        # Вторая попытка на основной не прошла -> резервная модель (nano-banana-2)
                        log.warning(
                            "story Vision QA retry1 still flagged book=%s page=%s (%s): %s; escalating backup",
                            book_id,
                            page_idx,
                            r1_prov,
                            r1_defect,
                        )
                        if has_prefer_backup:
                            retry2_kwargs = dict(retry1_kwargs)
                            retry2_kwargs["prompt"] = (
                                f"{full_prompt} CRITICAL VISUAL FIX: {r1_defect or qa_defect}. "
                                f"Render ONE accurate hero matching Reference image 1, zero dolls/clones, clean anatomy."
                            )
                            retry2_kwargs["idempotency_prefix"] = f"{idempotency_prefix}-qa2"
                            retry2_kwargs["prefer_backup"] = not prefer_backup
                            try:
                                r2_bytes, r2_prov = self._images.generate_image(**retry2_kwargs)
                                return r2_bytes, f"{r2_prov}+qa", f"fixed2:{(r1_defect or qa_defect)[:60]}"
                            except Exception as r2_exc:
                                log.info("story QA backup retry failed book=%s page=%s: %s", book_id, page_idx, r2_exc)
                        return r1_bytes, f"{r1_prov}+qa1?", f"warn1:{r1_defect[:60]}"
                    except Exception as retry_exc:
                        log.info("story Vision QA retry1 failed for book=%s page=%s: %s", book_id, page_idx, retry_exc)
                        qa_note = f"err:{qa_defect[:60]}"
            except Exception as qa_exc:
                log.debug("story Vision QA skipped for book=%s page=%s: %s", book_id, page_idx, qa_exc)
        return img_bytes, provider, qa_note

    def reroll_page_illustration(
        self,
        *,
        contact_id: str,
        book_id: str,
        page_index: int,
    ) -> tuple[dict, Path, int]:
        """Точечная замена иллюстрации одной главы готовой книги (до 2 раз) без повторного фото (152-ФЗ)."""
        init_db()
        book = self.get_book(book_id)
        if not book or book["contact_id"] != contact_id:
            raise ValueError("Книга не найдена")
        if str(book.get("status") or "") != "done":
            raise ValueError("Заменять иллюстрации можно только в готовой книге")
        if not (1 <= int(page_index) <= STORY_PAGES_COUNT):
            raise ValueError(f"Номер главы должен быть от 1 до {STORY_PAGES_COUNT}")
        used = int(book.get("page_rerolls_used") or 0)
        if used >= MAX_PAGE_REROLLS_PER_BOOK:
            raise ValueError(
                f"Для этой книги уже использованы все {MAX_PAGE_REROLLS_PER_BOOK} бесплатные замены иллюстраций."
            )

        bdir = _story_dir(book_id)
        story_data = _load_json(book.get("story_json") or "{}", {})
        raw_pages = list(story_data.get("pages") or [])
        pages_list = list(_load_json(book.get("pages_json") or "[]", []))
        if page_index > len(pages_list):
            raise ValueError("Эта страница ещё не найдена в книге")

        page_spec = raw_pages[page_index - 1] if page_index <= len(raw_pages) and isinstance(raw_pages[page_index - 1], dict) else {}
        existing_entry = pages_list[page_index - 1] if isinstance(pages_list[page_index - 1], dict) else {}
        scene_title = str(existing_entry.get("scene_title") or page_spec.get("scene_title") or f"Глава {page_index}")
        scene_prompt = str(page_spec.get("illustration_prompt") or scene_title)

        cover_clean = bdir / "cover_clean.jpg"
        cover_path = Path(str(book.get("cover_path") or ""))
        cover_ref = cover_clean if cover_clean.is_file() else cover_path
        refs: list[Path] = [cover_ref] if cover_ref.is_file() else []

        age = get_age(book["age_id"])
        hero_visual = str(book.get("hero_visual") or story_data.get("hero_visual") or "")
        cast_lock = str(story_data.get("cast_lock") or hero_visual)
        base_prompt = build_page_illustration_prompt(
            scene_prompt=scene_prompt,
            hero_visual=hero_visual,
            style_id=book["style_id"],
            age_label=age.label,
            page_num=page_index,
            cast_lock=cast_lock,
            has_cover_ref=bool(refs),
            single_cover_ref=True,
        )
        full_prompt = (
            f"{base_prompt} FRESH RE-DRAW ATTEMPT #{used + 1}: render a new improved composition, "
            f"natural balanced arms and hands, and strict match to the chapter scene."
        )

        img_bytes, provider, _qa_note = self._generate_verified_page_image(
            book_id=book_id,
            page_idx=page_index,
            full_prompt=full_prompt,
            scene_prompt=scene_prompt,
            refs=refs,
            idempotency_prefix=f"rpg-{book_id}-{page_index}-{used + 1}",
            prefer_backup=True,
            ref_photo_path=cover_ref if refs else None,
            chapter_text=str(existing_entry.get("text") or page_spec.get("text") or ""),
        )

        out_img = bdir / f"page_{page_index:02d}.png"
        out_img.write_bytes(img_bytes)

        updated_pages: list[dict] = []
        for idx_p, item in enumerate(pages_list, start=1):
            entry = dict(item) if isinstance(item, dict) else {"index": idx_p}
            if int(entry.get("index") or idx_p) == page_index:
                entry["image_path"] = str(out_img)
                entry["provider"] = f"{provider}#reroll{used + 1}"
            updated_pages.append(entry)

        # Удаляем старый кэш PDF, чтобы следующее скачивание сразу пересобрало книгу с новой картинкой
        old_pdfs = _load_json(book.get("pdf_paths_json") or "{}", {})
        if isinstance(old_pdfs, dict):
            for p_str in old_pdfs.values():
                if p_str:
                    _remove_file_quiet(str(p_str))

        new_used = used + 1
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE story_books
                SET pages_json = ?, pdf_paths_json = '{}', page_rerolls_used = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(updated_pages, ensure_ascii=False), new_used, utc_now(), book_id),
            )
        updated_book = self.get_book(book_id)  # type: ignore[assignment]
        return updated_book, out_img, max(0, MAX_PAGE_REROLLS_PER_BOOK - new_used)

    def ensure_pdf_for_format(self, *, book_id: str, format_id: str) -> tuple[Path, str]:
        """Собирает (или берёт из кэша) PDF выбранного формата и возвращает `(path, download_filename)`."""
        book = self.get_book(book_id)
        if not book or book["status"] != "done":
            raise ValueError("Книга ещё не готова")
        fmt = get_pdf_format(format_id)
        pdf_map = _load_json(book.get("pdf_paths_json") or "{}", {})
        if not isinstance(pdf_map, dict):
            pdf_map = {}

        existing = Path(str(pdf_map.get(fmt.id) or ""))
        filename = _safe_filename(book["title"], fmt.id)
        if existing.is_file():
            return existing, filename

        cover_path = Path(str(book.get("cover_path") or ""))
        pages = _load_json(book.get("pages_json") or "[]", [])
        if not cover_path.is_file() or not pages:
            raise ValueError("Материалы книги не найдены")

        base = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
        qr_url = f"{base}/?story_id={book_id}&utm_source=story_pdf&utm_medium=qr&utm_campaign=book"
        out_path = _story_dir(book_id) / f"book_{fmt.id}.pdf"
        clean_cover = _story_dir(book_id) / "cover_clean.jpg"
        story_data = _load_json(book.get("story_json") or "{}", {})
        build_book_pdf(
            output_path=out_path,
            format_id=fmt.id,
            title=book["title"],
            hero_name=book["hero_name"],
            moral=book["moral"],
            cover_path=cover_path,
            cover_clean_path=clean_cover if clean_cover.is_file() else None,
            gender=str(story_data.get("gender") or ""),
            theme_id=str(book.get("theme_id") or ""),
            style_id=str(book.get("style_id") or ""),
            age_id=str(book.get("age_id") or ""),
            pages=pages,
            qr_url=qr_url,
        )
        pdf_map[fmt.id] = str(out_path)
        with get_connection() as conn:
            conn.execute(
                "UPDATE story_books SET pdf_paths_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(pdf_map, ensure_ascii=False), utc_now(), book_id),
            )
        return out_path, filename

    def get_public_song_preset(self, book_id: str) -> dict | None:
        """Безопасный публичный пресет для автозаполнения студии на сайте при сканировании QR."""
        book = self.get_book(book_id)
        if not book or str(book.get("status") or "") != "done":
            return None
        story_data = _load_json(book.get("story_json") or "{}", {})
        song_prompt = str(story_data.get("song_prompt") or "").strip()
        if not song_prompt:
            song_prompt = fallback_song_brief(
                title=book["title"],
                hero_name=book["hero_name"],
                gender=str(story_data.get("gender") or ""),
                age_id=book["age_id"],
                moral=book["moral"],
                facts=book["facts"],
            )
        return {
            "ok": True,
            "book_id": book["id"],
            "title": book["title"],
            "hero_name": book["hero_name"],
            "song_prompt": song_prompt,
        }

    def build_format_guide(self) -> bytes:
        return render_format_guide_image()
