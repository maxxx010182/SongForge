import json
import random
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from backend.database.db import get_connection, init_db, utc_now
from backend.services.profile_service import DEFAULT_THEME
from backend.settings import SESSION_TTL_DAYS


LEGAL_CONSENT_VERSION = "2026-12-27"


class AuthService:
    COOKIE_NAME = "sf_session"

    def __init__(self) -> None:
        init_db()

    def _expires_at(self) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=SESSION_TTL_DAYS)).isoformat()

    def _user_by_id_sql(self) -> str:
        return f"""
            SELECT id, email, display_name, balance,
                   COALESCE(brushes, 0) AS brushes,
                   created_at, avatar_url,
                   COALESCE(nickname_confirmed, 0) AS nickname_confirmed,
                   COALESCE(NULLIF(TRIM(theme), ''), '{DEFAULT_THEME}') AS theme
            FROM users WHERE id = ?
        """

    def get_user_by_id(self, user_id: str | None) -> dict | None:
        if not user_id:
            return None
        with get_connection() as conn:
            row = conn.execute(
                self._user_by_id_sql()
                + " AND COALESCE(is_persona, 0) = 0",
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_user_by_session(self, token: str | None) -> dict | None:
        if not token:
            return None
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                f"""
                SELECT u.id, u.email, u.display_name, u.balance,
                       COALESCE(u.brushes, 0) AS brushes,
                       u.created_at, u.avatar_url,
                       COALESCE(u.nickname_confirmed, 0) AS nickname_confirmed,
                       COALESCE(NULLIF(TRIM(u.theme), ''), '{DEFAULT_THEME}') AS theme
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ? AND s.expires_at > ?
                  AND COALESCE(u.is_persona, 0) = 0
                """,
                (token, now),
            ).fetchone()
        if not row:
            return None
        return dict(row)

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sessions (token, user_id, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (token, user_id, self._expires_at(), now),
            )
        return token

    def logout(self, token: str) -> None:
        with get_connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def _apply_consent(
        self, conn, user_id: str, now: str, version: str = LEGAL_CONSENT_VERSION
    ) -> None:
        conn.execute(
            """
            UPDATE users
            SET consent_at = CASE
                    WHEN consent_at IS NULL OR TRIM(consent_at) = '' OR COALESCE(consent_version, '') != ?
                    THEN ?
                    ELSE consent_at
                END,
                consent_version = ?
            WHERE id = ?
            """,
            (version, now, version, user_id),
        )

    def record_consent(
        self, user_id: str, *, version: str = LEGAL_CONSENT_VERSION
    ) -> None:
        if not user_id:
            return
        now = utc_now()
        with get_connection() as conn:
            self._apply_consent(conn, user_id, now, version)

    def _get_or_create_user_by_email(
        self, email: str, *, consent_accepted: bool = False
    ) -> dict:
        email = email.strip().lower()
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                f"""
                SELECT id, email, display_name, balance,
                       COALESCE(brushes, 0) AS brushes,
                       created_at, avatar_url,
                       COALESCE(nickname_confirmed, 0) AS nickname_confirmed,
                       COALESCE(NULLIF(TRIM(theme), ''), '{DEFAULT_THEME}') AS theme
                FROM users WHERE email = ?
                """,
                (email,),
            ).fetchone()
            if row:
                if consent_accepted:
                    self._apply_consent(conn, row["id"], now)
                return dict(row)

            user_id = str(uuid.uuid4())
            consent_at = now if consent_accepted else None
            consent_ver = LEGAL_CONSENT_VERSION if consent_accepted else None
            conn.execute(
                """
                INSERT INTO users (
                    id, email, display_name, balance, created_at, nickname_confirmed, theme,
                    consent_at, consent_version
                ) VALUES (?, ?, ?, 0, ?, 0, ?, ?, ?)
                """,
                (
                    user_id,
                    email,
                    email.split("@")[0],
                    now,
                    DEFAULT_THEME,
                    consent_at,
                    consent_ver,
                ),
            )
            identity_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO auth_identities (id, user_id, provider, provider_user_id, metadata_json, created_at)
                VALUES (?, ?, 'email', ?, NULL, ?)
                """,
                (identity_id, user_id, email, now),
            )
            return {
                "id": user_id,
                "email": email,
                "display_name": email.split("@")[0],
                "balance": 0,
                "brushes": 0,
                "created_at": now,
                "nickname_confirmed": 0,
                "theme": DEFAULT_THEME,
            }

    def request_email_code(self, email: str) -> str:
        email = email.strip().lower()
        if "@" not in email or len(email) < 5:
            raise ValueError("Укажите корректный email")

        code = f"{random.randint(100000, 999999)}"
        now = utc_now()
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO email_auth_codes (email, code, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (email, code, expires, now),
            )
        return code

    def verify_email_code(
        self, email: str, code: str, *, consent_accepted: bool = False
    ) -> tuple[dict, str]:
        email = email.strip().lower()
        code = code.strip()
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                "SELECT code, expires_at FROM email_auth_codes WHERE email = ?",
                (email,),
            ).fetchone()
            if not row or row["code"] != code:
                raise ValueError("Неверный код")
            if row["expires_at"] <= now:
                raise ValueError("Код истёк — запросите новый")
            conn.execute("DELETE FROM email_auth_codes WHERE email = ?", (email,))

        user = self._get_or_create_user_by_email(
            email, consent_accepted=consent_accepted
        )
        token = self.create_session(user["id"])
        return user, token

    def _unique_display_name(self, conn, desired: str, fallback: str) -> str:
        candidates = [desired.strip(), fallback, f"{fallback}_{secrets.token_hex(3)}"]
        for name in candidates:
            if not name:
                continue
            row = conn.execute(
                """
                SELECT id FROM users
                WHERE LOWER(TRIM(display_name)) = LOWER(?)
                  AND COALESCE(is_persona, 0) = 0
                """,
                (name,),
            ).fetchone()
            if not row:
                return name
        return f"{fallback}_{uuid.uuid4().hex[:8]}"

    def _get_or_create_oauth_user(
        self,
        *,
        provider: str,
        provider_user_id: str,
        display_name: str,
        metadata: dict | None = None,
        email: str | None = None,
        consent_accepted: bool = False,
    ) -> dict:
        provider_user_id = str(provider_user_id).strip()
        if not provider_user_id:
            raise ValueError("Идентификатор провайдера обязателен")

        display = (display_name or "").strip() or f"{provider}_{provider_user_id}"
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        now = utc_now()

        with get_connection() as conn:
            identity = conn.execute(
                """
                SELECT user_id FROM auth_identities
                WHERE provider = ? AND provider_user_id = ?
                """,
                (provider, provider_user_id),
            ).fetchone()

            if identity:
                user_id = identity["user_id"]
                if consent_accepted:
                    self._apply_consent(conn, user_id, now)
            else:
                user_id = str(uuid.uuid4())
                display = self._unique_display_name(
                    conn, display, f"{provider}_{provider_user_id}"
                )
                consent_at = now if consent_accepted else None
                consent_ver = LEGAL_CONSENT_VERSION if consent_accepted else None
                conn.execute(
                    """
                    INSERT INTO users (
                        id, email, display_name, balance, created_at, nickname_confirmed, theme,
                        consent_at, consent_version
                    ) VALUES (?, ?, ?, 0, ?, 0, ?, ?, ?)
                    """,
                    (
                        user_id,
                        email,
                        display,
                        now,
                        DEFAULT_THEME,
                        consent_at,
                        consent_ver,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO auth_identities (
                        id, user_id, provider, provider_user_id, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        provider,
                        provider_user_id,
                        meta_json,
                        now,
                    ),
                )

            user_row = conn.execute(self._user_by_id_sql(), (user_id,)).fetchone()

        return dict(user_row)

    def _login_oauth_provider(
        self,
        *,
        provider: str,
        provider_user_id: str,
        display_name: str,
        metadata: dict | None = None,
        email: str | None = None,
        consent_accepted: bool = False,
    ) -> tuple[dict, str]:
        user = self._get_or_create_oauth_user(
            provider=provider,
            provider_user_id=provider_user_id,
            display_name=display_name,
            metadata=metadata,
            email=email,
            consent_accepted=consent_accepted,
        )
        token = self.create_session(user["id"])
        return user, token

    def ensure_max_user(
        self,
        *,
        max_user_id: str,
        name: str = "",
        username: str = "",
        consent_accepted: bool = False,
    ) -> dict:
        display = (name or "").strip() or f"max_{max_user_id}"
        return self._get_or_create_oauth_user(
            provider="max",
            provider_user_id=str(max_user_id),
            display_name=display,
            metadata={"username": username, "name": name},
            consent_accepted=consent_accepted,
        )

    def ensure_telegram_user(
        self,
        *,
        telegram_id: str,
        first_name: str = "",
        last_name: str = "",
        username: str = "",
        consent_accepted: bool = False,
    ) -> dict:
        display = first_name or username or f"tg_{telegram_id}"
        if last_name and first_name:
            display = f"{first_name} {last_name}".strip()
        return self._get_or_create_oauth_user(
            provider="telegram",
            provider_user_id=str(telegram_id),
            display_name=display,
            metadata={
                "username": username,
                "first_name": first_name,
                "last_name": last_name,
            },
            consent_accepted=consent_accepted,
        )

    def login_max(
        self,
        *,
        max_user_id: str,
        name: str = "",
        username: str = "",
        consent_accepted: bool = False,
    ) -> tuple[dict, str]:
        user = self.ensure_max_user(
            max_user_id=max_user_id,
            name=name,
            username=username,
            consent_accepted=consent_accepted,
        )
        return user, self.create_session(user["id"])

    def login_telegram(
        self,
        *,
        telegram_id: str,
        first_name: str = "",
        last_name: str = "",
        username: str = "",
        photo_url: str = "",
        consent_accepted: bool = False,
    ) -> tuple[dict, str]:
        display = first_name or username or f"tg_{telegram_id}"
        if last_name and first_name:
            display = f"{first_name} {last_name}".strip()
        return self._login_oauth_provider(
            provider="telegram",
            provider_user_id=telegram_id,
            display_name=display,
            metadata={
                "username": username,
                "photo_url": photo_url,
            },
            consent_accepted=consent_accepted,
        )

    def login_vk(
        self,
        *,
        vk_id: str,
        first_name: str = "",
        last_name: str = "",
        email: str | None = None,
        consent_accepted: bool = False,
    ) -> tuple[dict, str]:
        display = " ".join(p for p in (first_name, last_name) if p).strip() or f"vk_{vk_id}"
        return self._login_oauth_provider(
            provider="vk",
            provider_user_id=vk_id,
            display_name=display,
            email=email,
            metadata={"first_name": first_name, "last_name": last_name},
            consent_accepted=consent_accepted,
        )