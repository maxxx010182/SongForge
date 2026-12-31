"""Очередь сервисных писем о готовых песнях и безопасный 1-клик вход/отписка."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from backend.database.db import get_connection, init_db, utc_now
from backend.logger import log
from backend.services.email_service import EmailService
from backend.settings import (
    MAX_WEBHOOK_SECRET,
    SITE_URL,
    SMTP_PASSWORD,
    TELEGRAM_BOT_TOKEN,
    VK_APP_SECRET,
)

EMAIL_FOLLOWUP_SCHEDULE = (
    ("email_ready", timedelta(minutes=2)),
    ("email_d1", timedelta(hours=22)),
    ("email_d3", timedelta(days=3)),
)


def _signing_key() -> bytes:
    raw = (
        MAX_WEBHOOK_SECRET
        or TELEGRAM_BOT_TOKEN
        or VK_APP_SECRET
        or SMTP_PASSWORD
        or "sf-email-dev"
    ).strip()
    return hmac.new(b"sf-email-magic-v1", raw.encode("utf-8"), hashlib.sha256).digest()


def _sign(payload: str) -> str:
    mac = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(mac[:16]).decode("ascii").rstrip("=")
    raw_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")
    return f"{raw_b64}.{sig}"


def _verify(token: str, *, expected_kind: str, max_age_sec: int) -> tuple[str, str] | None:
    if not token or "." not in token:
        return None
    raw_b64, sig = token.split(".", 1)
    try:
        padded = raw_b64 + "=" * (-len(raw_b64) % 4)
        payload = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        parts = payload.split("|")
        if len(parts) != 4:
            return None
        kind, user_id, generation_id, ts_str = parts
        if kind != expected_kind or not user_id:
            return None
        ts = int(ts_str)
    except Exception:
        return None
    if time.time() - ts > max_age_sec:
        return None
    expected_mac = hmac.new(
        _signing_key(), payload.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_sig = base64.urlsafe_b64encode(expected_mac[:16]).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return user_id, generation_id


def make_magic_token(user_id: str, *, generation_id: str = "") -> str:
    payload = f"login|{user_id}|{generation_id}|{int(time.time())}"
    return _sign(payload)


def verify_magic_token(token: str, *, max_age_sec: int = 14 * 86400) -> tuple[str, str] | None:
    return _verify(token, expected_kind="login", max_age_sec=max_age_sec)


def make_unsubscribe_token(user_id: str) -> str:
    payload = f"unsub|{user_id}||{int(time.time())}"
    return _sign(payload)


def verify_unsubscribe_token(token: str) -> str | None:
    res = _verify(token, expected_kind="unsub", max_age_sec=365 * 86400)
    return res[0] if res else None


def build_magic_listen_url(user_id: str, generation_id: str = "") -> str:
    tok = make_magic_token(user_id, generation_id=generation_id)
    base = SITE_URL.rstrip("/")
    return f"{base}/api/auth/email-magic?{urlencode({'t': tok})}"


def build_unsubscribe_url(user_id: str) -> str:
    tok = make_unsubscribe_token(user_id)
    base = SITE_URL.rstrip("/")
    return f"{base}/api/email/unsubscribe?{urlencode({'t': tok})}"


class EmailFollowupService:
    def __init__(self, email_service: EmailService | None = None) -> None:
        init_db()
        self.email_service = email_service or EmailService()

    def _user_has_deliverable_messenger(self, conn, user_id: str) -> bool:
        row = conn.execute(
            """
            SELECT 1 FROM messenger_contacts
            WHERE user_id = ?
              AND (
                (max_user_id IS NOT NULL AND TRIM(max_user_id) != '')
                OR (tg_user_id IS NOT NULL AND TRIM(tg_user_id) != '')
              )
              AND stopped_at IS NULL
              AND blocked_at IS NULL
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return bool(row)

    def queue_for_ready_generation(self, *, user_id: str, generation_id: str) -> int:
        """Планирует уведомление на почту, если у пользователя есть email и нет живого бота."""
        if not user_id or not generation_id:
            return 0
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        added = 0
        with get_connection() as conn:
            user = conn.execute(
                """
                SELECT id, email, COALESCE(is_persona, 0) AS is_persona,
                       COALESCE(email_unsubscribed, 0) AS email_unsubscribed
                FROM users WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
            if not user:
                return 0
            email = (user["email"] or "").strip()
            if "@" not in email or int(user["is_persona"] or 0):
                return 0
            if int(user["email_unsubscribed"] or 0):
                return 0
            if self._user_has_deliverable_messenger(conn, user_id):
                return 0
            gen = conn.execute(
                "SELECT id, purchased, previewed_at FROM generations WHERE id = ?",
                (generation_id,),
            ).fetchone()
            if not gen or int(gen["purchased"] or 0):
                return 0

            already_previewed = bool(gen["previewed_at"])
            for kind, delta in EMAIL_FOLLOWUP_SCHEDULE:
                if kind == "email_ready" and already_previewed:
                    continue
                exists = conn.execute(
                    """
                    SELECT 1 FROM email_followups
                    WHERE user_id = ? AND generation_id = ? AND kind = ?
                      AND canceled_at IS NULL
                    LIMIT 1
                    """,
                    (user_id, generation_id, kind),
                ).fetchone()
                if exists:
                    continue
                due = (now_dt + delta).isoformat()
                conn.execute(
                    """
                    INSERT INTO email_followups (
                        id, user_id, generation_id, kind, due_at, sent_at, canceled_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)
                    """,
                    (str(uuid.uuid4()), user_id, generation_id, kind, due, now),
                )
                added += 1
        return added

    def on_preview_played(self, *, user_id: str, generation_id: str) -> None:
        if not generation_id:
            return
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE email_followups
                SET canceled_at = ?
                WHERE generation_id = ?
                  AND kind = 'email_ready'
                  AND sent_at IS NULL
                  AND canceled_at IS NULL
                """,
                (now, generation_id),
            )

    def on_generation_purchased(self, *, generation_id: str) -> None:
        if not generation_id:
            return
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE email_followups
                SET canceled_at = ?
                WHERE generation_id = ?
                  AND sent_at IS NULL
                  AND canceled_at IS NULL
                """,
                (now, generation_id),
            )

    def unsubscribe_user(self, user_id: str) -> bool:
        if not user_id:
            return False
        now = utc_now()
        with get_connection() as conn:
            cur = conn.execute(
                "UPDATE users SET email_unsubscribed = 1 WHERE id = ?",
                (user_id,),
            )
            conn.execute(
                """
                UPDATE email_followups
                SET canceled_at = ?
                WHERE user_id = ?
                  AND sent_at IS NULL
                  AND canceled_at IS NULL
                """,
                (now, user_id),
            )
        return cur.rowcount > 0

    def process_due(self, *, limit: int = 20) -> int:
        if not self.email_service.is_configured():
            return 0
        now = utc_now()
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT ef.id, ef.user_id, ef.generation_id, ef.kind,
                       u.email, COALESCE(u.email_unsubscribed, 0) AS email_unsubscribed,
                       COALESCE(u.is_persona, 0) AS is_persona,
                       g.title, COALESCE(g.purchased, 0) AS purchased, g.previewed_at, g.status
                FROM email_followups ef
                JOIN users u ON u.id = ef.user_id
                JOIN generations g ON g.id = ef.generation_id
                WHERE ef.sent_at IS NULL
                  AND ef.canceled_at IS NULL
                  AND ef.due_at <= ?
                ORDER BY ef.due_at ASC
                LIMIT ?
                """,
                (now, limit),
            ).fetchall()

        sent_count = 0
        for row in rows:
            email = (row["email"] or "").strip()
            skip = (
                int(row["purchased"] or 0)
                or int(row["email_unsubscribed"] or 0)
                or int(row["is_persona"] or 0)
                or row["status"] != "success"
                or "@" not in email
                or (row["kind"] == "email_ready" and bool(row["previewed_at"]))
            )
            if skip:
                with get_connection() as conn:
                    conn.execute(
                        "UPDATE email_followups SET canceled_at = ? WHERE id = ? AND sent_at IS NULL",
                        (utc_now(), row["id"]),
                    )
                continue

            listen_url = build_magic_listen_url(
                row["user_id"], generation_id=row["generation_id"]
            )
            unsub_url = build_unsubscribe_url(row["user_id"])
            ok = self.email_service.send_demo_ready_email(
                to_email=email,
                title=row["title"] or "",
                listen_url=listen_url,
                unsubscribe_url=unsub_url,
                kind=row["kind"],
                listened=bool(row["previewed_at"]),
            )
            if ok:
                with get_connection() as conn:
                    conn.execute(
                        "UPDATE email_followups SET sent_at = ? WHERE id = ? AND sent_at IS NULL",
                        (utc_now(), row["id"]),
                    )
                sent_count += 1
            else:
                log.warning("email followup %s failed for %s", row["kind"], row["user_id"])
        return sent_count
