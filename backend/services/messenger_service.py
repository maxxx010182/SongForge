"""Карточка контакта мессенджеров: согласия, brief, вход на сайт."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct
import time
import uuid

from datetime import datetime, timedelta, timezone

from backend.database.db import get_connection, init_db, utc_now
from backend.services.provided_song import extract_provided_song
from backend.services.nudge_schedule import (
    evening_after,
    evening_on_day,
    hour_ping,
    keep_plan,
    normalize_tz,
    studio_slots,
)
from backend.services.max_api import derive_max_webhook_secret
from backend.settings import MAX_BOT_TOKEN, MAX_WEBHOOK_SECRET, SITE_URL, TELEGRAM_BOT_TOKEN

LEGAL_DOC_VERSION = "2026-09-14"
LOGIN_TTL_SEC = 7 * 24 * 3600
STAGE_GATE = "gate"
STAGE_SEGMENT = "segment"
STAGE_TALK = "talk"
STAGE_OCCASION = "occasion"
STAGE_MOOD = "mood"
STAGE_THEME = "theme"
STAGE_ABOUT = "about"
STAGE_DETAIL = "detail"
STAGE_UNSAID = "unsaid"
STAGE_GENRE = "genre"
STAGE_SOUND = "sound"
STAGE_VOICE = "voice"
STAGE_CONFIRM = "confirm"
STAGE_BIZ_GOAL = "biz_goal"
STAGE_BIZ_DETAIL = "biz_detail"
STAGE_BIZ_TONE = "biz_tone"
STAGE_SENT = "sent_to_site"
STAGE_STOPPED = "stopped"

WHOM_LABELS = {
    "husband": "мужу",
    "wife": "жене",
    "boyfriend": "парню",
    "girlfriend": "девушке",
    "buddy": "дружбану",
    "pal": "подружке",
    "mom": "маме",
    "dad": "папе",
    "relative": "родственнику",
    "child": "ребёнку",
    "partner": "половинке",
    "her": "половинке",
    "him": "половинке",
    "friend": "дружбану",
}
OCCASION_LABELS = {
    "birthday": "день рождения",
    "lullaby": "колыбельная",
    "support": "поддержка",
    "wedding": "свадьба",
    "joke": "прикол",
    "anniversary": "годовщина",
    "confession": "признание",
    "corporate": "корпоратив",
    "just": "без повода",
    "holiday": "скоро праздник",
    "unsaid": "не могу сказать вслух",
}
MOOD_LABELS = OCCASION_LABELS
THEME_LABELS = {
    "love": "про любовь",
    "story": "про случай",
    "feeling": "про настроение",
    "road": "про дорогу",
    "self": "про себя",
    "chapter": "новая глава",
    "release": "отпустить и выдохнуть",
    "high": "кайф от момента",
    "nostalgia": "ностальгия",
    "dunno": "пока не знаю",
}
GENRE_LABELS = {
    "pop": "Поп",
    "rock": "Рок",
    "rap": "Реп",
    "chanson": "Шансон",
    "ballad": "Баллада",
    "rnb": "Р-н-б",
    "electronic": "Электронная",
    "lofi": "Ло-фай",
    "jazz": "Джаз",
}
SOUND_LABELS = {
    "uplifting": "энергично",
    "romantic": "романтично",
    "peaceful": "спокойно",
    "melancholy": "меланхолично",
    "joyful": "радостно",
    "nostalgic": "ностальгично",
    "adventurous": "эпично",
    "party": "вечеринка",
    "dark": "темно",
    "warm": "спокойно",
    "soft": "романтично",
    "drive": "энергично",
    "smile": "радостно",
    "anthem": "эпично",
}
VOICE_LABELS = {
    "female": "женский",
    "male": "мужской",
    "duet": "дуэт",
    "auto": "на усмотрение",
}
_SITE_MOOD_KEYS = {
    "uplifting",
    "melancholy",
    "romantic",
    "dark",
    "joyful",
    "adventurous",
    "peaceful",
    "nostalgic",
    "party",
}
_SITE_VOICE = {
    "женский": "female",
    "мужской": "male",
    "дуэт": "duet",
    "на усмотрение": "auto",
}


def site_chips(genre: str, sound: str, voice: str) -> dict:
    """Подпись бота, если она есть в списке сайта. Своя фраза остаётся пустой."""
    genre_label = (genre or "").strip()
    if genre_label not in set(GENRE_LABELS.values()):
        genre_label = ""
    mood = ""
    want = (sound or "").strip().lower()
    if want:
        for key, label in SOUND_LABELS.items():
            if key in _SITE_MOOD_KEYS and label == want:
                mood = key
                break
    return {
        "genre": genre_label,
        "mood": mood,
        "voice": _SITE_VOICE.get((voice or "").strip().lower(), ""),
    }
BIZ_GOAL_LABELS = {
    "ads": "реклама / бренд",
    "event": "корпоратив, праздник компании",
    "video": "саундтрек к видео",
    "jingle": "реклама / бренд",
    "client": "корпоратив, праздник компании",
}
BIZ_TONE_LABELS = {
    "energy": "энергично",
    "solid": "солидно",
    "friendly": "дружелюбно",
    "atmosphere": "атмосферно",
    "serious": "солидно",
    "light": "дружелюбно",
}


def webhook_secret() -> str:
    return derive_max_webhook_secret(MAX_WEBHOOK_SECRET, MAX_BOT_TOKEN)


def _link_secret() -> bytes:
    raw = (MAX_WEBHOOK_SECRET or MAX_BOT_TOKEN or TELEGRAM_BOT_TOKEN or "dev").strip()
    return hmac.new(b"sf-max-link", raw.encode("utf-8"), hashlib.sha256).digest()


def compose_brief_business(goal: str, tone: str, detail: str = "") -> str:
    lines = []
    if goal:
        lines.append(f"Тип: бизнес — {goal}")
    else:
        lines.append("Тип: бизнес")
    if detail:
        lines.append(f"Деталь: {detail}")
    if tone:
        lines.append(f"Тон: {tone}")
    lines.append("Голос: на усмотрение продюсера")
    lines.append("Заметка: рекламный формат, не личный подарок")
    return "\n".join(lines)


def _iso_after(*, hours: int = 0, days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours, days=days)).isoformat()


def _cap(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return text[0].upper() + text[1:]


def _trim_dup_song_word(whom: str, occasion: str) -> str:
    occ = (occasion or "").strip()
    if not whom or not occ:
        return occ
    import re as _re

    m = _re.match(r"^песня\s+(.+)$", occ, flags=_re.IGNORECASE)
    if m and len(m.group(1).strip()) >= 4:
        return m.group(1).strip()
    return occ


_EMPTY_ABOUT = {
    "пока не знаю",
    "пока не знаю, но хочу свою песню",
    "не указан",
    "не указан (для себя)",
    "конкретно никому",
}


def compose_brief(
    whom: str,
    mood: str,
    detail: str = "",
    sound: str = "",
    voice: str = "",
    plot: str = "gift",
    genre: str = "",
) -> str:
    whom = (whom or "").strip()
    mood = (mood or "").strip()
    if mood.lower() in _EMPTY_ABOUT:
        mood = ""
    detail = (detail or "").strip()
    sound = (sound or "").strip()
    voice = (voice or "").strip()
    genre = (genre or "").strip()
    plot = (plot or "gift").strip() or "gift"
    if "колыбел" in mood.lower() or "колыбел" in genre.lower():
        voice_phrase = "спокойный баюкающий голос"
        if voice == "дуэт":
            voice_phrase = "нежный дуэт мужского и женского голосов"
        elif voice in {"женский", "мужской"}:
            voice_phrase = f"спокойный любящий {voice} голос"
        lullaby_head = (
            "Нежная тёплая колыбельная перед сном: тихая акустическая гитара и мягкое фортепиано, "
            f"{voice_phrase}, звёздное небо и сладкий сон."
        )
        return f"{lullaby_head} {detail}".strip() if detail else lullaby_head
    just = plot == "just" or whom.lower() in {"себе", "мне", "для себя"}
    parts: list[str] = []
    if just:
        if mood:
            parts.append(f"Песня про {mood}.")
        elif detail:
            parts.append("Песня без адресата.")
        else:
            parts.append("Песня без конкретного адресата.")
    else:
        head = "Песня"
        if whom:
            head += f" {whom}"
        clean_mood = _trim_dup_song_word(whom, mood) if whom else mood
        if clean_mood:
            head += f", {clean_mood}"
        parts.append(head + ".")
    if genre:
        parts.append(f"Жанр {genre}.")
    if sound:
        parts.append(f"Настроение: {sound}.")
    if voice == "дуэт":
        parts.append("Дуэт, мужской и женский голос.")
    elif voice in {"женский", "мужской"}:
        parts.append(f"{_cap(voice)} голос.")
    if just:
        parts.append("Цельная песня по теме, не открытка.")
    elif "не могу сказать" in (mood or "").lower():
        parts.append("Мягко: то, что не выговаривается вслух. Без пафоса.")
    elif whom or mood or detail:
        parts.append("Чтобы адресат узнал себя с первой строки. Без канцелярита.")
    # Служебное выше текста. Готовую песню не дописываем точкой и не клеим к ней жанр.
    body = detail
    if body and not extract_provided_song(body):
        if not body.endswith((".", "!", "?", "»", "\"")):
            body += "."
    chunks = ["\n".join(parts)]
    if body:
        chunks.append(body)
    return "\n\n".join(chunks).strip()


class MessengerService:
    def __init__(self) -> None:
        init_db()

    def get_by_id(self, contact_id: str) -> dict | None:
        if not contact_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM messenger_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_by_max(self, max_user_id: str | int) -> dict | None:
        max_user_id = str(max_user_id).strip()
        if not max_user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM messenger_contacts WHERE max_user_id = ?",
                (max_user_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_by_tg(self, tg_user_id: str | int) -> dict | None:
        tg_user_id = str(tg_user_id).strip()
        if not tg_user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM messenger_contacts WHERE tg_user_id = ?",
                (tg_user_id,),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _channel_of(contact: dict) -> str:
        ch = (contact.get("last_channel") or "").strip()
        if ch in {"max", "tg"}:
            return ch
        if contact.get("tg_user_id") and not contact.get("max_user_id"):
            return "tg"
        return "max"

    def make_wait_token(self, user_id: str, ttl_sec: int = 8 * 3600) -> str:
        """Компактный токен <=48 симв. ([A-Za-z0-9_-]) для ?start=w_<tok> в Telegram и MAX."""
        uid = (user_id or "").strip()
        if not uid:
            return ""
        exp = int(time.time()) + ttl_sec
        try:
            raw_id = b"\x01" + uuid.UUID(uid).bytes + struct.pack(">I", exp)
        except ValueError:
            enc = uid.encode("utf-8")
            if len(enc) > 28:
                return ""
            raw_id = b"\x02" + enc + b"\x00" + struct.pack(">I", exp)
        payload = base64.urlsafe_b64encode(raw_id).decode("ascii").rstrip("=")
        sig_bytes = hmac.new(_link_secret(), payload.encode("ascii"), hashlib.sha256).digest()
        sig = base64.urlsafe_b64encode(sig_bytes[:8]).decode("ascii").rstrip("=")
        return f"{payload}_{sig}"

    def verify_wait_token(self, raw_start: str) -> str | None:
        tok = (raw_start or "").strip()
        if tok.startswith("w_"):
            tok = tok[2:]
        # sig из 8 байт в urlsafe_b64 всегда 11 символов (и сам может содержать '_')
        if len(tok) <= 12 or tok[-12] != "_":
            return None
        payload, sig = tok[:-12], tok[-11:]
        expected_bytes = hmac.new(
            _link_secret(), payload.encode("ascii"), hashlib.sha256
        ).digest()
        expected_sig = base64.urlsafe_b64encode(expected_bytes[:8]).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig, expected_sig):
            return None
        try:
            padded = payload + "=" * (-len(payload) % 4)
            raw = base64.urlsafe_b64decode(padded.encode("ascii"))
            tag = raw[:1]
            if tag == b"\x01" and len(raw) == 21:
                uid = str(uuid.UUID(bytes=raw[1:17]))
                exp = struct.unpack(">I", raw[17:21])[0]
            elif tag == b"\x02" and len(raw) > 6:
                exp = struct.unpack(">I", raw[-4:])[0]
                uid = raw[1:-5].decode("utf-8")
            else:
                return None
        except Exception:
            return None
        if int(time.time()) > exp or not uid:
            return None
        return uid

    def get_brief_for_user(self, user_id: str) -> str:
        if not user_id:
            return ""
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT brief FROM messenger_contacts
                WHERE user_id = ? AND TRIM(brief) != ''
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return (row["brief"] or "").strip() if row else ""

    def get_handoff_for_user(self, user_id: str) -> dict:
        """Описание из бота. Старую фразу из своего текста кладём в описание, не в окно слов."""
        empty = {
            "brief": "",
            "own_lyrics": "",
            "genre": "",
            "mood": "",
            "voice": "",
        }
        if not user_id:
            return empty
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT brief, brief_lyrics, brief_genre, brief_sound, brief_voice
                FROM messenger_contacts
                WHERE user_id = ? AND TRIM(brief) != ''
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        if not row:
            return empty
        chips = site_chips(
            row["brief_genre"] or "",
            row["brief_sound"] or "",
            row["brief_voice"] or "",
        )
        brief = (row["brief"] or "").strip()
        leftover = (row["brief_lyrics"] or "").strip()
        if leftover and leftover not in brief:
            brief = f"{brief}\n\n{leftover}".strip() if brief else leftover
        return {
            "brief": brief,
            "own_lyrics": "",
            "genre": chips["genre"],
            "mood": chips["mood"],
            "voice": chips["voice"],
        }

    def get_max_contact_for_user(self, user_id: str) -> dict | None:
        if not user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM messenger_contacts
                WHERE user_id = ?
                  AND max_user_id IS NOT NULL
                  AND TRIM(max_user_id) != ''
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_tg_contact_for_user(self, user_id: str) -> dict | None:
        if not user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM messenger_contacts
                WHERE user_id = ?
                  AND tg_user_id IS NOT NULL
                  AND TRIM(tg_user_id) != ''
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_deliverable_contacts_for_user(self, user_id: str) -> list[dict]:
        if not user_id:
            return []
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM messenger_contacts
                WHERE user_id = ?
                  AND messages_ok = 1
                  AND blocked_at IS NULL
                  AND stopped_at IS NULL
                ORDER BY updated_at DESC
                """,
                (user_id,),
            ).fetchall()
        out: list[dict] = []
        seen_channels: set[str] = set()
        for r in rows:
            item = dict(r)
            ch = self._channel_of(item)
            if ch in seen_channels:
                continue
            if ch == "tg" and not (item.get("tg_user_id") or "").strip():
                continue
            if ch == "max" and not (item.get("max_user_id") or "").strip():
                continue
            seen_channels.add(ch)
            out.append(item)
        return out

    def touch_site(self, user_id: str, *, tz_name: str = "") -> None:
        if not user_id:
            return
        now = utc_now()
        tz = normalize_tz(tz_name)
        with get_connection() as conn:
            if tz:
                conn.execute(
                    """
                    UPDATE messenger_contacts
                    SET last_site_at = ?, tz_name = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (now, tz, now, user_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE messenger_contacts
                    SET last_site_at = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (now, now, user_id),
                )

    def set_timezone(self, user_id: str, tz_name: str) -> None:
        tz = normalize_tz(tz_name)
        if not user_id or not tz:
            return
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET tz_name = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (tz, now, user_id),
            )

    def get_or_create_by_max(
        self,
        *,
        max_user_id: str | int,
        chat_id: str | int | None = None,
        name: str = "",
    ) -> dict:
        max_user_id = str(max_user_id).strip()
        existing = self.get_by_max(max_user_id)
        now = utc_now()
        chat = str(chat_id).strip() if chat_id is not None else ""
        if existing:
            if chat and existing.get("max_chat_id") != chat:
                with get_connection() as conn:
                    conn.execute(
                        """
                        UPDATE messenger_contacts
                        SET max_chat_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (chat, now, existing["id"]),
                    )
                existing["max_chat_id"] = chat
                existing["updated_at"] = now
            return existing

        contact_id = str(uuid.uuid4())
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO messenger_contacts (
                    id, user_id, max_user_id, vk_user_id, tg_user_id,
                    funnel_stage, brief, brief_whom, brief_mood,
                    brief_detail, brief_sound, brief_voice,
                    last_channel, max_chat_id, messages_ok,
                    stopped_at, blocked_at, created_at, updated_at
                ) VALUES (?, NULL, ?, NULL, NULL, ?, '', '', '', '', '', '', 'max', ?, 0, NULL, NULL, ?, ?)
                """,
                (contact_id, max_user_id, STAGE_GATE, chat or None, now, now),
            )
        contact = self.get_by_max(max_user_id)
        if not contact:
            raise RuntimeError("Не удалось создать карточку MAX")
        return contact

    def get_or_create_by_tg(
        self,
        *,
        tg_user_id: str | int,
        chat_id: str | int | None = None,
        name: str = "",
    ) -> dict:
        del chat_id, name
        tg_user_id = str(tg_user_id).strip()
        existing = self.get_by_tg(tg_user_id)
        now = utc_now()
        if existing:
            return existing
        contact_id = str(uuid.uuid4())
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO messenger_contacts (
                    id, user_id, max_user_id, vk_user_id, tg_user_id,
                    funnel_stage, brief, brief_whom, brief_mood,
                    brief_detail, brief_sound, brief_voice,
                    last_channel, max_chat_id, messages_ok,
                    stopped_at, blocked_at, created_at, updated_at
                ) VALUES (?, NULL, NULL, NULL, ?, ?, '', '', '', '', '', '', 'tg', NULL, 0, NULL, NULL, ?, ?)
                """,
                (contact_id, tg_user_id, STAGE_GATE, now, now),
            )
        contact = self.get_by_tg(tg_user_id)
        if not contact:
            raise RuntimeError("Не удалось создать карточку Telegram")
        return contact

    def enable_wait_bridge(
        self,
        contact: dict,
        *,
        user_id: str = "",
        name: str = "",
    ) -> dict:
        """Связывает открытый из модалки ожидания чат с текущим аккаунтом и включает уведомления."""
        now = utc_now()
        uid = (user_id or "").strip()
        ch = self._channel_of(contact)
        with get_connection() as conn:
            if uid and not (contact.get("user_id") or "").strip():
                conn.execute(
                    """
                    UPDATE messenger_contacts
                    SET user_id = ?, messages_ok = 1, stopped_at = NULL, blocked_at = NULL,
                        last_channel = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (uid, ch, now, contact["id"]),
                )
            else:
                conn.execute(
                    """
                    UPDATE messenger_contacts
                    SET messages_ok = 1, stopped_at = NULL, blocked_at = NULL,
                        last_channel = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (ch, now, contact["id"]),
                )
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=ch,
                kind="messages",
                details={"name": name, "from": "wait_bridge"},
            )
        return self.get_by_id(contact["id"]) or contact

    def latest_user_generation(self, user_id: str) -> dict | None:
        if not user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id, status, title, purchased, previewed_at, created_at
                FROM generations
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def _add_consent(
        self,
        conn,
        *,
        contact_id: str,
        kind: str,
        channel: str = "max",
        details: dict | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO messenger_consents (
                id, contact_id, channel, kind, doc_version, created_at, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                contact_id,
                channel,
                kind,
                LEGAL_DOC_VERSION,
                utc_now(),
                json.dumps(details or {}, ensure_ascii=False),
            ),
        )

    def accept(
        self,
        contact: dict,
        *,
        user_id: str,
        name: str = "",
    ) -> dict:
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET user_id = ?, funnel_stage = ?, segment = CASE
                        WHEN TRIM(COALESCE(segment, '')) = '' THEN 'gift'
                        ELSE segment
                    END,
                    messages_ok = 1,
                    stopped_at = NULL, blocked_at = NULL,
                    nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (user_id, STAGE_TALK, next_at, now, contact["id"]),
            )
            ch = self._channel_of(contact)
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=ch,
                kind="legal",
                details={"name": name},
            )
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=ch,
                kind="messages",
                details={"name": name},
            )
        updated = self.get_by_id(contact["id"])
        return updated or contact

    def attach_site_user(self, contact: dict, *, user_id: str, name: str = "") -> dict:
        """Вход с сайта. Аккаунт есть, анкета и письма не стартуют."""
        if contact.get("user_id"):
            return contact
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET user_id = ?, messages_ok = 1,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                  AND (user_id IS NULL OR TRIM(user_id) = '')
                """,
                (user_id, now, contact["id"]),
            )
            ch = self._channel_of(contact)
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=ch,
                kind="legal",
                details={"name": name, "from": "site"},
            )
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=ch,
                kind="messages",
                details={"name": name, "from": "site"},
            )
        updated = self.get_by_id(contact["id"])
        return updated or contact

    def resume_messages(self, contact: dict) -> dict:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET messages_ok = 1, stopped_at = NULL, blocked_at = NULL,
                    funnel_stage = CASE
                        WHEN funnel_stage = ? THEN ?
                        ELSE funnel_stage
                    END,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (STAGE_STOPPED, STAGE_TALK, now, contact["id"]),
            )
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=self._channel_of(contact),
                kind="messages",
            )
        return self.get_by_id(contact["id"]) or contact

    def stop(self, contact: dict) -> dict:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET messages_ok = 0, stopped_at = ?, funnel_stage = ?,
                    next_nudge_at = NULL,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (now, STAGE_STOPPED, now, contact["id"]),
            )
            self._add_consent(
                conn,
                contact_id=contact["id"],
                channel=self._channel_of(contact),
                kind="stop",
            )
        return self.get_by_id(contact["id"]) or contact

    def mark_blocked(self, contact: dict) -> None:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET messages_ok = 0, blocked_at = ?, stopped_at = COALESCE(stopped_at, ?),
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (now, now, now, contact["id"]),
            )

    def set_segment(self, contact: dict, segment: str) -> dict:
        if segment == "business":
            next_stage = STAGE_BIZ_GOAL
        elif segment == "just":
            next_stage = STAGE_THEME
        else:
            segment = "gift"
            next_stage = STAGE_TALK
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET segment = ?, funnel_stage = ?, funnel_await = '',
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (segment, next_stage, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_stage(self, contact: dict, stage: str) -> dict:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET funnel_stage = ?, funnel_await = '', last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (stage, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_await(self, contact: dict, kind: str) -> dict:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET funnel_await = ?, last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (kind or "", now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_biz_goal(self, contact: dict, goal: str) -> dict:
        brief = compose_brief_business(
            goal, contact.get("brief_mood") or "", contact.get("brief_detail") or ""
        )
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_whom = ?, brief = ?, funnel_stage = ?, funnel_await = '',
                    segment = 'business', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (goal, brief, STAGE_BIZ_DETAIL, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_biz_detail(self, contact: dict, detail: str) -> dict:
        goal = contact.get("brief_whom") or ""
        brief = compose_brief_business(goal, contact.get("brief_mood") or "", detail)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_detail = ?, brief = ?, funnel_stage = ?, funnel_await = '',
                    nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (detail, brief, STAGE_BIZ_TONE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_biz_tone(self, contact: dict, tone: str) -> dict:
        goal = contact.get("brief_whom") or ""
        brief = compose_brief_business(goal, tone, contact.get("brief_detail") or "")
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_mood = ?, brief = ?, funnel_stage = ?, funnel_await = '',
                    nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (tone, brief, STAGE_VOICE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def _gift_brief(self, contact: dict, **overrides: str) -> str:
        whom = overrides.get("brief_whom", contact.get("brief_whom") or "")
        mood = overrides.get("brief_mood", contact.get("brief_mood") or "")
        detail = overrides.get("brief_detail", contact.get("brief_detail") or "")
        sound = overrides.get("brief_sound", contact.get("brief_sound") or "")
        voice = overrides.get("brief_voice", contact.get("brief_voice") or "")
        genre = overrides.get("brief_genre", contact.get("brief_genre") or "")
        plot = overrides.get("segment", contact.get("segment") or "gift")
        return compose_brief(
            whom,
            mood,
            detail=detail,
            sound=sound,
            voice=voice,
            plot=plot,
            genre=genre,
        )

    def reset_song(self, contact: dict) -> dict:
        now = utc_now()
        self._cancel_followups(contact_id=contact["id"])
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET funnel_stage = ?, brief = '', brief_whom = '', brief_mood = '',
                    brief_detail = '', brief_lyrics = '', brief_sound = '', brief_voice = '',
                    brief_genre = '', occasion_key = '', segment = '', funnel_await = '',
                    nudge_step = 0, next_nudge_at = NULL,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (STAGE_GATE, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_whom(self, contact: dict, whom: str, *, detail: str = "", plot: str = "gift") -> dict:
        extra = (detail or "").strip() or (contact.get("brief_detail") or "")
        plot = "just" if plot == "just" else "gift"
        stage = STAGE_OCCASION
        brief = self._gift_brief(
            contact, brief_whom=whom, brief_detail=extra, segment=plot
        )
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_whom = ?, brief_detail = ?, brief = ?, funnel_stage = ?,
                    segment = ?, funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (whom, extra, brief, stage, plot, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_occasion(self, contact: dict, mood: str, *, occasion_key: str = "") -> dict:
        next_stage = STAGE_UNSAID if occasion_key == "unsaid" else STAGE_DETAIL
        brief = self._gift_brief(contact, brief_mood=mood)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_mood = ?, occasion_key = ?, brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (mood, occasion_key, brief, next_stage, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_theme(self, contact: dict, theme: str, *, theme_key: str = "") -> dict:
        brief = self._gift_brief(contact, brief_mood=theme, segment="just")
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_mood = ?, occasion_key = ?, brief = ?, funnel_stage = ?,
                    segment = 'just', funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (theme, theme_key, brief, STAGE_DETAIL, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_about(self, contact: dict, about: str) -> dict:
        return self.set_theme(contact, about, theme_key="")

    def set_genre(self, contact: dict, genre: str) -> dict:
        brief = self._gift_brief(contact, brief_genre=genre)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_genre = ?, brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (genre, brief, STAGE_SOUND, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def start_lullaby_branch(self, contact: dict) -> dict:
        """Запускает персональную мини-ветку колыбельной (минуя взрослые жанры/ритмы)."""
        brief = self._gift_brief(
            contact,
            brief_mood="колыбельная",
            brief_genre="Колыбельная",
            brief_sound="спокойно",
        )
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_mood = 'колыбельная',
                    occasion_key = 'lullaby',
                    brief_genre = 'Колыбельная',
                    brief_sound = 'спокойно',
                    brief = ?,
                    funnel_stage = ?,
                    funnel_await = 'lullaby:child',
                    nudge_step = 0,
                    next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END,
                    updated_at = ?
                WHERE id = ?
                """,
                (brief, STAGE_DETAIL, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_lullaby_child(self, contact: dict, child_info: str) -> dict:
        """Сохраняет имя/пол малыша и переводит на шаг любимой игрушки."""
        detail = f"Ребёнок: {child_info}" if (child_info or "").strip() else ""
        brief = self._gift_brief(contact, brief_detail=detail)
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_detail = ?,
                    brief = ?,
                    funnel_stage = ?,
                    funnel_await = 'lullaby:toy',
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END,
                    updated_at = ?
                WHERE id = ?
                """,
                (detail, brief, STAGE_DETAIL, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def finish_lullaby_detail(self, contact: dict, detail: str) -> dict:
        """Фиксирует детали колыбельной и ведёт прямо к выбору голоса."""
        brief = self._gift_brief(contact, brief_detail=detail)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_detail = ?,
                    brief_lyrics = '',
                    brief = ?,
                    funnel_stage = ?,
                    funnel_await = '',
                    nudge_step = 0,
                    next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END,
                    updated_at = ?
                WHERE id = ?
                """,
                (detail, brief, STAGE_VOICE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_mood(self, contact: dict, mood: str, *, occasion_key: str = "") -> dict:
        return self.set_occasion(contact, mood, occasion_key=occasion_key)

    def set_detail(self, contact: dict, detail: str) -> dict:
        brief = self._gift_brief(contact, brief_detail=detail)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_detail = ?, brief_lyrics = '', brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (detail, brief, STAGE_GENRE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_own_lyrics(self, contact: dict, lyrics: str) -> dict:
        """Старый путь бота. Новые анкеты сюда не пишут."""
        brief = self._gift_brief(contact, brief_detail="")
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_detail = '', brief_lyrics = ?, brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (lyrics, brief, STAGE_GENRE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_sound(self, contact: dict, sound: str) -> dict:
        brief = self._gift_brief(contact, brief_sound=sound)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_sound = ?, brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (sound, brief, STAGE_VOICE, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def set_voice(self, contact: dict, voice: str) -> dict:
        brief = self._gift_brief(contact, brief_voice=voice)
        now = utc_now()
        next_at = hour_ping(contact.get("tz_name") or "")
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET brief_voice = ?, brief = ?, funnel_stage = ?,
                    funnel_await = '', nudge_step = 0, next_nudge_at = ?,
                    last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?
                WHERE id = ?
                """,
                (voice, brief, STAGE_CONFIRM, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def mark_sent_to_site(self, contact: dict) -> dict:
        now = utc_now()
        tz = contact.get("tz_name") or ""
        next_at = hour_ping(tz)
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET funnel_stage = ?, last_channel = CASE WHEN TRIM(COALESCE(last_channel, '')) != '' THEN last_channel WHEN tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' THEN 'tg' ELSE 'max' END, updated_at = ?,
                    nudge_step = 0, next_nudge_at = ?, nudge_anchor_at = ?
                WHERE id = ?
                """,
                (STAGE_SENT, now, next_at, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def note_studio_opened(self, contact: dict) -> dict:
        """Открыл студию. Вечер письма уже стоит, дату не сдвигаем."""
        return contact

    def list_due_nudges(self, *, channel: str = "max", limit: int = 20) -> list[dict]:
        now = utc_now()
        limit = max(1, min(int(limit), 50))
        ch = (channel or "max").strip()
        if ch == "tg":
            ch_sql = (
                "AND tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '' "
                "AND last_channel = 'tg'"
            )
        else:
            ch_sql = (
                "AND max_user_id IS NOT NULL AND TRIM(max_user_id) != '' "
                "AND COALESCE(NULLIF(last_channel, ''), 'max') = 'max'"
            )
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM messenger_contacts
                WHERE next_nudge_at IS NOT NULL
                  AND TRIM(next_nudge_at) != ''
                  AND next_nudge_at <= ?
                  AND messages_ok = 1
                  AND blocked_at IS NULL
                  AND funnel_stage NOT IN (?, ?)
                  AND COALESCE(nudge_step, 0) < 9
                  {ch_sql}
                ORDER BY next_nudge_at ASC
                LIMIT {limit}
                """,
                (now, STAGE_GATE, STAGE_STOPPED),
            ).fetchall()
        return [dict(row) for row in rows]

    def advance_nudge(self, contact: dict) -> dict:
        if (contact.get("funnel_stage") or "") == STAGE_SENT:
            return self._advance_studio_series(contact)
        step = int(contact.get("nudge_step") or 0)
        if step >= 2:
            self.silence_studio_nudges(contact)
            return self.get_by_id(contact["id"]) or contact
        now = utc_now()
        now_dt = datetime.now(timezone.utc)
        tz = contact.get("tz_name") or ""
        if step <= 0:
            anchor = now
            next_at = evening_after(tz, days=0, after=now_dt)
            new_step = 1
        else:
            anchor = (contact.get("nudge_anchor_at") or "").strip() or now
            next_at = evening_on_day(tz, anchor, 5)
            try:
                due = datetime.fromisoformat(next_at)
            except ValueError:
                due = now_dt
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if due <= now_dt:
                next_at = evening_after(tz, days=1, after=now_dt)
            new_step = 2
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET nudge_step = ?, next_nudge_at = ?, nudge_anchor_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_step, next_at, anchor, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def _advance_studio_series(self, contact: dict) -> dict:
        step = int(contact.get("nudge_step") or 0)
        now = utc_now()
        anchor = (contact.get("nudge_anchor_at") or "").strip() or now
        slots = studio_slots(contact.get("tz_name") or "", anchor)
        nxt = step + 1
        if nxt >= len(slots):
            self.silence_studio_nudges(contact)
            return self.get_by_id(contact["id"]) or contact
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET nudge_step = ?, next_nudge_at = ?, nudge_anchor_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (nxt, slots[nxt], anchor, now, contact["id"]),
            )
        return self.get_by_id(contact["id"]) or contact

    def postpone_studio_nudge(self, contact: dict) -> None:
        """Человек ещё на сайте — это письмо переносим на следующий вечер, шаг не сдвигаем."""
        nxt = evening_after(contact.get("tz_name") or "", days=1)
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET next_nudge_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (nxt, utc_now(), contact["id"]),
            )

    def snooze_nudge(self, contact: dict, *, days: int = 3) -> dict:
        """«Напомнить позднее»: следующее письмо анкеты сдвигается на 3 дня. Шаг не сгорает."""
        tz = contact.get("tz_name") or ""
        now = utc_now()
        raw = (contact.get("next_nudge_at") or "").strip()
        step = int(contact.get("nudge_step") or 0)
        try:
            base = datetime.fromisoformat(raw)
        except ValueError:
            base = datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        next_at = evening_after(tz, days=days, after=base)
        with get_connection() as conn:
            if raw and step < 9:
                conn.execute(
                    """
                    UPDATE messenger_contacts
                    SET next_nudge_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (next_at, now, contact["id"]),
                )
        return self.get_by_id(contact["id"]) or contact

    def messages_consent_at(self, contact_id: str) -> str:
        if not contact_id:
            return ""
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT created_at FROM messenger_consents
                WHERE contact_id = ? AND kind = 'messages'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (contact_id,),
            ).fetchone()
        return (row["created_at"] if row else "") or ""

    def has_success_generation(self, user_id: str) -> bool:
        if not user_id:
            return False
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM generations
                WHERE user_id = ? AND status = 'success'
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return bool(row)

    def has_success_generation_since(self, user_id: str, since: str) -> bool:
        """Готовая песня после текущего согласия, не старый трек на том же аккаунте."""
        if not user_id or not (since or "").strip():
            return False
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM generations
                WHERE user_id = ? AND status = 'success' AND created_at >= ?
                LIMIT 1
                """,
                (user_id, since),
            ).fetchone()
        return bool(row)

    def delay_nudge(self, contact: dict, *, minutes: int = 15) -> None:
        later = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET next_nudge_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (later, utc_now(), contact["id"]),
            )

    def has_legal(self, contact: dict) -> bool:
        if contact.get("user_id"):
            return True
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM messenger_consents
                WHERE contact_id = ? AND kind = 'legal'
                LIMIT 1
                """,
                (contact["id"],),
            ).fetchone()
        return bool(row)

    def can_message(self, contact: dict) -> bool:
        if contact.get("blocked_at"):
            return False
        if contact.get("stopped_at") and not contact.get("messages_ok"):
            return False
        return bool(contact.get("messages_ok"))

    def make_login_token(self, contact_id: str, ttl_sec: int = LOGIN_TTL_SEC) -> str:
        exp = int(time.time()) + ttl_sec
        payload = f"{contact_id}.{exp}"
        sig = hmac.new(_link_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:20]
        return f"{payload}.{sig}"

    def verify_login_token(self, token: str) -> dict | None:
        token = (token or "").strip()
        parts = token.split(".")
        if len(parts) != 3:
            return None
        contact_id, exp_s, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        payload = f"{contact_id}.{exp_s}"
        expected = hmac.new(
            _link_secret(), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:20]
        if not hmac.compare_digest(sig, expected):
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM messenger_contacts WHERE id = ?",
                (contact_id,),
            ).fetchone()
        if not row or not row["user_id"]:
            return None
        return dict(row)

    def studio_url(
        self,
        contact: dict,
        *,
        open_to: str = "",
        next_path: str = "",
        gen_id: str = "",
    ) -> str:
        from urllib.parse import quote

        token = self.make_login_token(contact["id"])
        base = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
        url = f"{base}/api/auth/max?m={token}"
        if open_to in {"listen", "expert"}:
            url += f"&open={open_to}"
        if gen_id and gen_id.replace("-", "").replace("_", "").isalnum():
            url += f"&gen={gen_id}"
        allowed = {"/legal/terms", "/legal/privacy", "/legal/offer", "/legal/consent", "/"}
        path = (next_path or "").strip()
        if path.split("?", 1)[0] in allowed:
            url += f"&next={quote(path)}"
        return url

    def silence_studio_nudges(self, contact: dict) -> None:
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET next_nudge_at = NULL, nudge_step = 9, updated_at = ?
                WHERE id = ?
                """,
                (now, contact["id"]),
            )

    def _cancel_followups(
        self,
        *,
        contact_id: str | None = None,
        generation_id: str | None = None,
        kind: str | None = None,
    ) -> None:
        now = utc_now()
        clauses = ["canceled_at IS NULL", "sent_at IS NULL"]
        params: list = []
        if contact_id:
            clauses.append("contact_id = ?")
            params.append(contact_id)
        if generation_id:
            clauses.append("generation_id = ?")
            params.append(generation_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if len(params) < 1:
            return
        with get_connection() as conn:
            conn.execute(
                f"UPDATE messenger_followups SET canceled_at = ? WHERE {' AND '.join(clauses)}",
                [now, *params],
            )

    def schedule_followup(
        self,
        *,
        contact: dict,
        kind: str,
        generation_id: str,
        hours: int = 0,
        minutes: int = 0,
        days: int = 0,
        due_at: str | None = None,
    ) -> None:
        now = utc_now()
        due = due_at or (
            datetime.now(timezone.utc)
            + timedelta(days=days, hours=hours, minutes=minutes)
        ).isoformat()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_followups
                SET canceled_at = ?
                WHERE contact_id = ?
                  AND generation_id = ?
                  AND kind = ?
                  AND sent_at IS NULL
                  AND canceled_at IS NULL
                """,
                (now, contact["id"], generation_id, kind),
            )
            conn.execute(
                """
                INSERT INTO messenger_followups (
                    id, contact_id, user_id, generation_id, kind,
                    due_at, sent_at, canceled_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                """,
                (
                    str(uuid.uuid4()),
                    contact["id"],
                    contact.get("user_id") or "",
                    generation_id,
                    kind,
                    due,
                    now,
                ),
            )

    def schedule_next_after_followup(
        self,
        contact: dict,
        *,
        kind: str,
        generation_id: str,
    ) -> None:
        """Дальше по цепочке ничего не ставим: вечера уже лежат рядом с письмом «готово»."""
        del contact, kind, generation_id

    def _pending_followup(self, contact_id: str, generation_id: str, kind: str) -> bool:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM messenger_followups
                WHERE contact_id = ? AND generation_id = ? AND kind = ?
                  AND canceled_at IS NULL
                LIMIT 1
                """,
                (contact_id, generation_id, kind),
            ).fetchone()
        return bool(row)

    def schedule_keep_evenings(
        self,
        contact: dict,
        *,
        generation_id: str,
        anchor_iso: str,
    ) -> None:
        tz = contact.get("tz_name") or ""
        now = utc_now()
        with get_connection() as conn:
            for kind, due in keep_plan(tz, anchor_iso):
                exists = conn.execute(
                    """
                    SELECT 1 FROM messenger_followups
                    WHERE contact_id = ? AND generation_id = ? AND kind = ?
                      AND canceled_at IS NULL
                    LIMIT 1
                    """,
                    (contact["id"], generation_id, kind),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    """
                    INSERT INTO messenger_followups (
                        id, contact_id, user_id, generation_id, kind,
                        due_at, sent_at, canceled_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        contact["id"],
                        contact.get("user_id") or "",
                        generation_id,
                        kind,
                        due,
                        now,
                    ),
                )

    def on_generation_ready(self, *, user_id: str, generation_id: str) -> None:
        state = self.generation_followup_state(generation_id)
        if int(state.get("purchased") or 0):
            return
        contacts = self.get_deliverable_contacts_for_user(user_id)
        if not contacts:
            try:
                from backend.services.email_followup_service import EmailFollowupService

                EmailFollowupService().queue_for_ready_generation(
                    user_id=user_id, generation_id=generation_id
                )
            except Exception:
                pass
            return
        anchor = utc_now()
        for contact in contacts:
            self.silence_studio_nudges(contact)
            if not self._pending_followup(contact["id"], generation_id, "ready_listen"):
                self.schedule_followup(
                    contact=contact,
                    kind="ready_listen",
                    generation_id=generation_id,
                    minutes=1,
                )
            self.schedule_keep_evenings(
                contact, generation_id=generation_id, anchor_iso=anchor
            )

    def on_preview_played(self, *, user_id: str, generation_id: str) -> None:
        if not user_id or not generation_id:
            return
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE generations
                SET previewed_at = COALESCE(previewed_at, ?)
                WHERE id = ?
                """,
                (now, generation_id),
            )
        try:
            from backend.services.email_followup_service import EmailFollowupService

            EmailFollowupService().on_preview_played(
                user_id=user_id, generation_id=generation_id
            )
        except Exception:
            pass
        self.touch_site(user_id)
        for contact in self.get_deliverable_contacts_for_user(user_id):
            self._cancel_followups(
                contact_id=contact["id"],
                generation_id=generation_id,
                kind="ready_listen",
            )
            self._cancel_followups(
                contact_id=contact["id"],
                generation_id=generation_id,
                kind="ready_weekly",
            )
        return

    def on_generation_purchased(self, *, user_id: str, generation_id: str) -> None:
        try:
            from backend.services.email_followup_service import EmailFollowupService

            EmailFollowupService().on_generation_purchased(generation_id=generation_id)
        except Exception:
            pass
        if not user_id:
            return
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM messenger_contacts WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        for r in rows:
            c = dict(r)
            self.silence_studio_nudges(c)
            self._cancel_followups(contact_id=c["id"])

    def list_due_followups(self, *, channel: str = "max", limit: int = 20) -> list[dict]:
        now = utc_now()
        limit = max(1, min(int(limit), 50))
        ch = (channel or "max").strip()
        if ch == "tg":
            ch_sql = (
                "AND mc.tg_user_id IS NOT NULL AND TRIM(mc.tg_user_id) != '' "
                "AND mc.last_channel = 'tg'"
            )
        else:
            ch_sql = (
                "AND mc.max_user_id IS NOT NULL AND TRIM(mc.max_user_id) != '' "
                "AND COALESCE(NULLIF(mc.last_channel, ''), 'max') = 'max'"
            )
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT mf.* FROM messenger_followups mf
                JOIN messenger_contacts mc ON mc.id = mf.contact_id
                WHERE mf.sent_at IS NULL
                  AND mf.canceled_at IS NULL
                  AND mf.due_at <= ?
                  {ch_sql}
                ORDER BY mf.due_at ASC
                LIMIT {limit}
                """,
                (now,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_followup_sent(self, followup_id: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE messenger_followups SET sent_at = ? WHERE id = ?",
                (utc_now(), followup_id),
            )

    def delay_followup(self, followup_id: str, *, minutes: int) -> None:
        later = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        with get_connection() as conn:
            conn.execute(
                "UPDATE messenger_followups SET due_at = ? WHERE id = ? AND sent_at IS NULL",
                (later, followup_id),
            )

    def cancel_followup(self, followup_id: str) -> None:
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE messenger_followups
                SET canceled_at = ?
                WHERE id = ? AND sent_at IS NULL
                """,
                (utc_now(), followup_id),
            )

    def generation_followup_state(self, generation_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id, user_id, purchased, previewed_at, status, title, created_at
                FROM generations WHERE id = ?
                """,
                (generation_id,),
            ).fetchone()
        if not row:
            return {}
        return dict(row)

    def site_is_recent(self, contact: dict, *, minutes: int = 3) -> bool:
        raw = (contact.get("last_site_at") or "").strip()
        if not raw:
            return False
        try:
            seen = datetime.fromisoformat(raw)
        except ValueError:
            return False
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - seen.astimezone(timezone.utc)
        return delta.total_seconds() <= minutes * 60
