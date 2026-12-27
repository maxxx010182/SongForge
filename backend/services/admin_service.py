"""Админ-панель: роли, права, аудит, bootstrap первого super_admin."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.database.db import get_connection, init_db, utc_now
from backend.settings import ADMIN_BOOTSTRAP_EMAILS, ADMIN_IP_ALLOWLIST

ROLES = (
    "super_admin",
    "admin",
    "support",
    "moderator",
    "finance",
    "readonly",
)

PERMISSIONS: dict[str, frozenset[str]] = {
    "dashboard:read": frozenset(ROLES),
    "users:read": frozenset({"super_admin", "admin", "support", "readonly"}),
    "users:write": frozenset({"super_admin", "admin", "support"}),
    "generations:read": frozenset({"super_admin", "admin", "support", "readonly"}),
    "generations:write": frozenset({"super_admin", "admin", "support"}),
    "payments:read": frozenset({"super_admin", "admin", "finance", "readonly"}),
    "payments:write": frozenset({"super_admin", "admin", "finance"}),
    "moderation:write": frozenset({"super_admin", "admin", "moderator"}),
    "showcase:write": frozenset({"super_admin", "admin"}),
    "broadcast:write": frozenset({"super_admin", "admin"}),
    "admins:manage": frozenset({"super_admin"}),
    "system:read": frozenset({"super_admin", "admin"}),
    "system:write": frozenset({"super_admin"}),
}


_PAY_STATUS_LABELS = {
    "paid": "оплачено",
    "pending": "не закончена",
    "canceled": "отменена",
    "cancelled": "отменена",
    "failed": "не прошла",
}


def _who(row: dict) -> str:
    name = str(row.get("display_name") or "").strip()
    email = str(row.get("email") or "").strip()
    user_id = str(row.get("user_id") or "").strip()
    if name and email:
        return f"{name} · {email}"
    if name:
        return name
    if email:
        return email
    if user_id:
        return user_id[:8]
    return ""


def generation_kind(status: str | None, task_id: str | None) -> str:
    """Подпись строки в админке. Черновик — текст есть, музыка не запускалась."""
    code = (status or "").strip().lower()
    task = (task_id or "").strip()
    if code == "success":
        return "Готово"
    if code == "error":
        return "Ошибка"
    if code in {"generating", "processing"}:
        return "В работе"
    if code == "planned" or not task:
        return "Черновик"
    return code or "—"


def present_generation(row: dict) -> dict:
    item = dict(row)
    charged = int(item.get("note_charged") or 0)
    purchased = int(item.get("purchased") or 0)
    item["kind"] = generation_kind(item.get("status"), item.get("task_id"))
    item["note_label"] = "списана" if charged else "нет"
    item["song_label"] = "выкуплена" if purchased else "нет"
    item["who"] = _who(item)
    item["fail_msg"] = str(item.get("fail_msg") or "").strip()
    return item


def present_payment(row: dict) -> dict:
    item = dict(row)
    code = str(item.get("status") or "").strip().lower()
    item["pay_label"] = _PAY_STATUS_LABELS.get(code, item.get("status") or "—")
    item["who"] = _who(item)
    return item


class AdminService:
    def __init__(self) -> None:
        init_db()

    @staticmethod
    def check_ip_allowed(client_ip: str) -> None:
        if not ADMIN_IP_ALLOWLIST:
            return
        if client_ip not in ADMIN_IP_ALLOWLIST:
            raise PermissionError("Доступ с этого IP запрещён")

    @staticmethod
    def assert_permission(role: str, permission: str) -> None:
        allowed = PERMISSIONS.get(permission)
        if not allowed or role not in allowed:
            raise PermissionError("Недостаточно прав")

    def _bootstrap_email(self, email: str | None) -> bool:
        if not email or not ADMIN_BOOTSTRAP_EMAILS:
            return False
        return email.strip().lower() in ADMIN_BOOTSTRAP_EMAILS

    def is_admin_account(self, user: dict | None) -> bool:
        """Быстрая проверка без побочных эффектов: пользователь админ или в bootstrap-списке."""
        if not user or not user.get("id"):
            return False
        if self._bootstrap_email(user.get("email")):
            return True
        with get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM admin_users WHERE user_id = ? AND is_active = 1",
                (user["id"],),
            ).fetchone()
        return row is not None

    def resolve_admin(
        self,
        user: dict,
        *,
        ip: str = "",
    ) -> dict | None:
        self.check_ip_allowed(ip)
        user_id = user["id"]
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT id, user_id, role, is_active, created_at
                FROM admin_users
                WHERE user_id = ? AND is_active = 1
                """,
                (user_id,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE admin_users SET last_access_at = ? WHERE id = ?",
                    (utc_now(), row["id"]),
                )
                return dict(row)

            if not self._bootstrap_email(user.get("email")):
                return None

            admin_id = str(uuid.uuid4())
            now = utc_now()
            conn.execute(
                """
                INSERT INTO admin_users (id, user_id, role, is_active, invited_by, created_at, last_access_at)
                VALUES (?, ?, 'super_admin', 1, NULL, ?, ?)
                """,
                (admin_id, user_id, now, now),
            )
            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action="bootstrap.super_admin",
                target_type="user",
                target_id=user_id,
                details={"email": user.get("email")},
                ip_address=ip,
            )
            return {
                "id": admin_id,
                "user_id": user_id,
                "role": "super_admin",
                "is_active": 1,
                "created_at": now,
            }

    def list_permissions(self, role: str) -> list[str]:
        return sorted(p for p, roles in PERMISSIONS.items() if role in roles)

    def get_dashboard(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        day_ago = (now - timedelta(days=1)).isoformat()
        week_ago = (now - timedelta(days=7)).isoformat()
        stuck_before = (now - timedelta(minutes=10)).isoformat()

        with get_connection() as conn:
            users_total = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            users_24h = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE created_at >= ? AND COALESCE(is_persona, 0) = 0",
                (day_ago,),
            ).fetchone()["c"]
            users_week = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE created_at >= ?",
                (week_ago,),
            ).fetchone()["c"]
            gen_success = conn.execute(
                "SELECT COUNT(*) AS c FROM generations WHERE status = 'success' AND created_at >= ?",
                (day_ago,),
            ).fetchone()["c"]
            gen_error = conn.execute(
                "SELECT COUNT(*) AS c FROM generations WHERE status = 'error' AND created_at >= ?",
                (day_ago,),
            ).fetchone()["c"]
            gen_stuck = conn.execute(
                """
                SELECT COUNT(*) AS c FROM generations
                WHERE status = 'generating' AND created_at < ?
                """,
                (stuck_before,),
            ).fetchone()["c"]
            gen_generating = conn.execute(
                "SELECT COUNT(*) AS c FROM generations WHERE status = 'generating'",
            ).fetchone()["c"]
            orders_paid = conn.execute(
                """
                SELECT COUNT(*) AS c, COALESCE(SUM(price_rub), 0) AS rub
                FROM payment_orders
                WHERE status = 'paid' AND paid_at >= ?
                """,
                (day_ago,),
            ).fetchone()
            published = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE published_at IS NOT NULL AND published_at != ''",
            ).fetchone()["c"]

        return {
            "users_total": int(users_total),
            "users_24h": int(users_24h),
            "users_week": int(users_week),
            "generations_24h": {
                "success": int(gen_success),
                "error": int(gen_error),
            },
            "generations_stuck": int(gen_stuck),
            "generations_active": int(gen_generating),
            "orders_paid_24h": {
                "count": int(orders_paid["c"]),
                "rub": int(orders_paid["rub"] or 0),
            },
            "tracks_published": int(published),
            "alerts": self._alerts(int(gen_stuck), int(gen_error)),
            "incidents": self._incidents(),
        }

    @staticmethod
    def _alerts(stuck: int, errors_24h: int) -> list[dict[str, str]]:
        alerts = AdminService._build_alerts(stuck, errors_24h)
        try:
            from backend.services.llm_signal import current_alert

            llm_alert = current_alert()
        except Exception:
            llm_alert = None
        if llm_alert:
            alerts.insert(0, llm_alert)
        return alerts

    @staticmethod
    def _incidents() -> list[dict[str, str]]:
        try:
            from backend.services.owner_events import recent

            return recent()
        except Exception:
            return []

    @staticmethod
    def _build_alerts(stuck: int, errors_24h: int) -> list[dict[str, str]]:
        alerts: list[dict[str, str]] = []
        if stuck > 0:
            alerts.append(
                {
                    "level": "critical",
                    "message": f"Зависших генераций (>10 мин): {stuck}",
                }
            )
        if errors_24h >= 5:
            alerts.append(
                {
                    "level": "warning",
                    "message": f"Ошибок генерации за 24 ч: {errors_24h}",
                }
            )
        return alerts

    def list_generations(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        limit = max(1, min(limit, 200))
        query = """
            SELECT g.id, g.title, g.status, g.task_id, g.created_at, g.user_id,
                   g.purchased, g.note_charged, g.fail_msg,
                   g.music_url_a, g.music_url_b,
                   u.email, u.display_name
            FROM generations g
            LEFT JOIN users u ON u.id = g.user_id
        """
        params: list[Any] = []
        if status:
            query += " WHERE g.status = ?"
            params.append(status)
        query += " ORDER BY g.created_at DESC LIMIT ?"
        params.append(limit)

        with get_connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [present_generation(dict(r)) for r in rows]

    def list_payments(self, *, limit: int = 40) -> list[dict]:
        limit = max(1, min(limit, 200))
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT p.id, p.created_at, p.paid_at, p.status, p.package_id,
                       p.notes_amount, p.price_rub, p.user_id,
                       u.email, u.display_name
                FROM payment_orders p
                LEFT JOIN users u ON u.id = p.user_id
                ORDER BY p.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [present_payment(dict(r)) for r in rows]

    def search_users(self, *, q: str, limit: int = 30) -> list[dict]:
        """Имя, почта, номер аккаунта и номер входа. Русские буквы в любом регистре."""
        limit = max(1, min(limit, 100))
        needle = (q or "").strip().casefold()
        if not needle:
            return []
        with get_connection() as conn:
            users = conn.execute(
                """
                SELECT id, email, display_name, balance,
                       COALESCE(brushes, 0) AS brushes,
                       image_credits, created_at, trial_generations_used
                FROM users
                WHERE COALESCE(is_persona, 0) = 0
                ORDER BY created_at DESC
                """
            ).fetchall()
            extra: dict[str, list[str]] = {}
            for row in conn.execute(
                "SELECT user_id, provider_user_id FROM auth_identities"
            ):
                token = (row["provider_user_id"] or "").strip()
                if token:
                    extra.setdefault(row["user_id"], []).append(token)
            for row in conn.execute(
                """
                SELECT user_id, max_user_id
                FROM messenger_contacts
                WHERE user_id IS NOT NULL
                  AND TRIM(COALESCE(max_user_id, '')) != ''
                """
            ):
                extra.setdefault(row["user_id"], []).append(
                    (row["max_user_id"] or "").strip()
                )
        found: list[dict] = []
        for row in users:
            parts = [
                row["id"] or "",
                row["email"] or "",
                row["display_name"] or "",
                *extra.get(row["id"], []),
            ]
            if any(needle in part.casefold() for part in parts if part):
                found.append(dict(row))
                if len(found) >= limit:
                    break
        return found

    def list_consents(self, *, q: str = "", limit: int = 300) -> list[dict]:
        """Возвращает журнал подтверждённых согласий по сайту, ботам и выставке."""
        limit = max(1, min(limit, 2000))
        needle = (q or "").strip().casefold()
        rows: list[dict] = []
        with get_connection() as conn:
            for r in conn.execute(
                """
                SELECT id, email, display_name, consent_at
                FROM users
                WHERE COALESCE(is_persona, 0) = 0
                  AND TRIM(COALESCE(consent_at, '')) != ''
                ORDER BY consent_at DESC
                """
            ).fetchall():
                rows.append(
                    {
                        "source": "site",
                        "contact": r["email"] or r["id"],
                        "name": r["display_name"] or "",
                        "consent_at": r["consent_at"] or "",
                        "details": f"user_id={r['id']}",
                    }
                )
            for r in conn.execute(
                """
                SELECT max_user_id, name, consent_at
                FROM story_contacts
                WHERE TRIM(COALESCE(consent_at, '')) != ''
                ORDER BY consent_at DESC
                """
            ).fetchall():
                rows.append(
                    {
                        "source": "max_story_bot",
                        "contact": f"max:{r['max_user_id']}",
                        "name": r["name"] or "",
                        "consent_at": r["consent_at"] or "",
                        "details": "Согласие на фото (сказка PDF)",
                    }
                )
            for r in conn.execute(
                """
                SELECT max_user_id, brief_whom, updated_at, created_at
                FROM messenger_contacts
                WHERE messages_ok = 1
                  AND TRIM(COALESCE(max_user_id, '')) != ''
                ORDER BY updated_at DESC
                """
            ).fetchall():
                rows.append(
                    {
                        "source": "max_song_bot",
                        "contact": f"max:{r['max_user_id']}",
                        "name": "",
                        "consent_at": r["updated_at"] or r["created_at"] or "",
                        "details": "Оферта/соглашение/рассылка MAX",
                    }
                )
            existing_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "art_exhibition" in existing_tables:
                for r in conn.execute(
                    """
                    SELECT author_name, user_id, public_consent_at, public_consent_ip
                    FROM art_exhibition
                    WHERE TRIM(COALESCE(public_consent_at, '')) != ''
                    ORDER BY public_consent_at DESC
                    """
                ).fetchall():
                    rows.append(
                        {
                            "source": "art_exhibition",
                            "contact": r["user_id"] or r["author_name"] or "",
                            "name": r["author_name"] or "",
                            "consent_at": r["public_consent_at"] or "",
                            "details": f"152.1 ГК РФ · ip={r['public_consent_ip'] or '—'}",
                        }
                    )
        if needle:
            rows = [
                item
                for item in rows
                if any(
                    needle in str(item.get(k) or "").casefold()
                    for k in ("source", "contact", "name", "details", "consent_at")
                )
            ]
        rows.sort(key=lambda item: str(item.get("consent_at") or ""), reverse=True)
        return rows[:limit]

    def adjust_balance(
        self,
        *,
        admin_id: str,
        admin_role: str,
        target_user_id: str,
        delta: int,
        reason: str,
        ip: str = "",
    ) -> dict:
        self.assert_permission(admin_role, "users:write")
        if admin_role == "support" and abs(delta) > 20:
            raise ValueError("Support: лимит изменения баланса ±20 нот за раз")
        if not reason.strip():
            raise ValueError("Укажите причину")

        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, email, balance FROM users WHERE id = ?",
                (target_user_id,),
            ).fetchone()
            if not row:
                raise ValueError("Пользователь не найден")
            new_balance = int(row["balance"]) + delta
            if new_balance < 0:
                raise ValueError("Баланс не может быть отрицательным")
            conn.execute(
                "UPDATE users SET balance = ? WHERE id = ?",
                (new_balance, target_user_id),
            )
            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action="users.balance_adjust",
                target_type="user",
                target_id=target_user_id,
                details={
                    "delta": delta,
                    "balance_before": int(row["balance"]),
                    "balance_after": new_balance,
                    "reason": reason.strip(),
                    "email": row["email"],
                },
                ip_address=ip,
            )
        return {"user_id": target_user_id, "balance": new_balance, "delta": delta}

    def adjust_image_credits(
        self,
        *,
        admin_id: str,
        admin_role: str,
        target_user_id: str,
        delta: int,
        reason: str,
        ip: str = "",
    ) -> dict:
        """Кредиты открытки. Колонку нот не меняет."""
        self.assert_permission(admin_role, "users:write")
        if delta == 0:
            raise ValueError("Укажите число")
        if admin_role == "support" and abs(delta) > 20:
            raise ValueError("Support: лимит изменения ±20 кредитов за раз")
        if not reason.strip():
            raise ValueError("Укажите причину")
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, email, balance, image_credits FROM users WHERE id = ?",
                (target_user_id,),
            ).fetchone()
            if not row:
                raise ValueError("Пользователь не найден")
            new_credits = int(row["image_credits"] or 0) + delta
            if new_credits < 0:
                raise ValueError("Кредитов не может быть меньше нуля")
            conn.execute(
                "UPDATE users SET image_credits = ? WHERE id = ?",
                (new_credits, target_user_id),
            )
            balance = int(row["balance"])
            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action="users.image_credits_adjust",
                target_type="user",
                target_id=target_user_id,
                details={
                    "delta": delta,
                    "credits_before": int(row["image_credits"] or 0),
                    "credits_after": new_credits,
                    "balance": balance,
                    "reason": reason.strip(),
                    "email": row["email"],
                },
                ip_address=ip,
            )
        return {
            "user_id": target_user_id,
            "image_credits": new_credits,
            "balance": balance,
            "delta": delta,
        }

    def adjust_brushes(
        self,
        *,
        admin_id: str,
        admin_role: str,
        target_user_id: str,
        delta: int,
        reason: str,
        ip: str = "",
    ) -> dict:
        """Кисти для Арт-студии. Колонку нот не меняет."""
        self.assert_permission(admin_role, "users:write")
        if delta == 0:
            raise ValueError("Укажите число")
        if admin_role == "support" and abs(delta) > 200:
            raise ValueError("Support: лимит изменения ±200 кистей за раз")
        if not reason.strip():
            raise ValueError("Укажите причину")
        now = utc_now()
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, email, balance, COALESCE(brushes, 0) AS brushes FROM users WHERE id = ?",
                (target_user_id,),
            ).fetchone()
            if not row:
                raise ValueError("Пользователь не найден")
            before = int(row["brushes"] or 0)
            new_brushes = before + delta
            if new_brushes < 0:
                raise ValueError("Кистей не может быть меньше нуля")
            conn.execute(
                "UPDATE users SET brushes = ? WHERE id = ?",
                (new_brushes, target_user_id),
            )
            conn.execute(
                """
                INSERT INTO brush_transactions (
                    id, user_id, delta_brushes, delta_notes, reason, ref_id, created_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    target_user_id,
                    delta,
                    f"admin:{reason.strip()[:80]}",
                    admin_id,
                    now,
                ),
            )
            balance = int(row["balance"] or 0)
            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action="users.brushes_adjust",
                target_type="user",
                target_id=target_user_id,
                details={
                    "delta": delta,
                    "brushes_before": before,
                    "brushes_after": new_brushes,
                    "balance": balance,
                    "reason": reason.strip(),
                    "email": row["email"],
                },
                ip_address=ip,
            )
        return {
            "user_id": target_user_id,
            "brushes": new_brushes,
            "balance": balance,
            "delta": delta,
        }

    def grant_admin(
        self,
        *,
        admin_id: str,
        admin_role: str,
        target_email: str,
        role: str,
        ip: str = "",
    ) -> dict:
        self.assert_permission(admin_role, "admins:manage")
        if role not in ROLES:
            raise ValueError("Неизвестная роль")
        if role == "super_admin" and admin_role != "super_admin":
            raise ValueError("Только super_admin может назначать super_admin")

        email = target_email.strip().lower()
        with get_connection() as conn:
            user = conn.execute(
                "SELECT id, email FROM users WHERE LOWER(email) = ?",
                (email,),
            ).fetchone()
            if not user:
                raise ValueError("Пользователь с таким email не найден — сначала войдите на сайте")

            existing = conn.execute(
                "SELECT id, role, is_active FROM admin_users WHERE user_id = ?",
                (user["id"],),
            ).fetchone()
            now = utc_now()
            if existing:
                conn.execute(
                    """
                    UPDATE admin_users
                    SET role = ?, is_active = 1, invited_by = ?, last_access_at = ?
                    WHERE id = ?
                    """,
                    (role, admin_id, now, existing["id"]),
                )
                record_id = existing["id"]
            else:
                record_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO admin_users (id, user_id, role, is_active, invited_by, created_at, last_access_at)
                    VALUES (?, ?, ?, 1, ?, ?, ?)
                    """,
                    (record_id, user["id"], role, admin_id, now, now),
                )

            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action="admins.grant",
                target_type="user",
                target_id=user["id"],
                details={"email": email, "role": role},
                ip_address=ip,
            )

        return {"admin_id": record_id, "user_id": user["id"], "email": email, "role": role}

    def list_admins(self, *, admin_role: str) -> list[dict]:
        self.assert_permission(admin_role, "admins:manage")
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT a.id, a.role, a.is_active, a.created_at, a.last_access_at,
                       u.email, u.display_name
                FROM admin_users a
                JOIN users u ON u.id = a.user_id
                ORDER BY a.created_at
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def list_audit(self, *, admin_role: str, limit: int = 100) -> list[dict]:
        self.assert_permission(admin_role, "system:read")
        limit = max(1, min(limit, 500))
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT l.id, l.action, l.target_type, l.target_id, l.details_json,
                       l.ip_address, l.created_at, u.email AS admin_email
                FROM admin_audit_log l
                JOIN admin_users a ON a.id = l.admin_user_id
                JOIN users u ON u.id = a.user_id
                ORDER BY l.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["details"] = json.loads(item.pop("details_json") or "{}")
            except json.JSONDecodeError:
                item["details"] = {}
            out.append(item)
        return out

    def log_action(
        self,
        *,
        admin_id: str,
        action: str,
        target_type: str | None,
        target_id: str | None,
        details: dict | None = None,
        ip: str = "",
    ) -> None:
        with get_connection() as conn:
            self._write_audit(
                conn,
                admin_user_id=admin_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                details=details,
                ip_address=ip,
            )

    @staticmethod
    def _write_audit(
        conn,
        *,
        admin_user_id: str,
        action: str,
        target_type: str | None,
        target_id: str | None,
        details: dict | None,
        ip_address: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO admin_audit_log (
                id, admin_user_id, action, target_type, target_id,
                details_json, ip_address, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                admin_user_id,
                action,
                target_type,
                target_id,
                json.dumps(details or {}, ensure_ascii=False),
                ip_address,
                utc_now(),
            ),
        )