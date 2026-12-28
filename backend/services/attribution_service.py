"""Атрибуция рекламного трафика (yclid / UTM) и выгрузка офлайн-конверсий для Яндекс.Метрики."""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import datetime, timezone

from backend.database.db import get_connection, utc_now

_YCLID_RE = re.compile(r"[^A-Za-z0-9._-]")
_MAX_OFFLINE_DAYS = 21


def _clean_param(value: str | None, max_len: int = 160) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    text = re.sub(r"[\r\n\t\x00-\x1f]+", " ", text).strip()
    return text[:max_len]


def _clean_yclid(value: str | None) -> str:
    text = _clean_param(value, max_len=128)
    if not text:
        return ""
    return _YCLID_RE.sub("", text)[:128]


def _clean_landing(value: str | None) -> str:
    text = _clean_param(value, max_len=160)
    if not text:
        return ""
    if not text.startswith("/"):
        return "/" + text.lstrip("/")
    return text


def save_user_attribution(
    *,
    user_id: str,
    yclid: str | None = "",
    utm_source: str | None = "",
    utm_medium: str | None = "",
    utm_campaign: str | None = "",
    utm_content: str | None = "",
    utm_term: str | None = "",
    landing_path: str | None = "",
) -> dict:
    """Сохраняет последнюю рекламную метку пользователя (после согласия и входа)."""
    if not user_id:
        return {"saved": False}

    new_yclid = _clean_yclid(yclid)
    new_src = _clean_param(utm_source, 120)
    new_med = _clean_param(utm_medium, 120)
    new_cmp = _clean_param(utm_campaign, 160)
    new_cnt = _clean_param(utm_content, 160)
    new_trm = _clean_param(utm_term, 160)
    new_path = _clean_landing(landing_path)

    has_campaign_data = bool(
        new_yclid or new_src or new_med or new_cmp or new_cnt or new_trm
    )
    if not has_campaign_data and not new_path:
        return {"saved": False}

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT last_yclid, last_utm_source, last_utm_medium,
                   last_utm_campaign, last_utm_content, last_utm_term,
                   last_landing_path
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return {"saved": False}

        prev_yclid = str(row["last_yclid"] or "")
        prev_src = str(row["last_utm_source"] or "")
        prev_med = str(row["last_utm_medium"] or "")
        prev_cmp = str(row["last_utm_campaign"] or "")
        prev_cnt = str(row["last_utm_content"] or "")
        prev_trm = str(row["last_utm_term"] or "")
        prev_path = str(row["last_landing_path"] or "")

        final_yclid = new_yclid or prev_yclid
        if new_src:
            final_src = new_src
            final_med = new_med
            final_cmp = new_cmp
            final_cnt = new_cnt
            final_trm = new_trm
        else:
            final_src = prev_src
            final_med = new_med or prev_med
            final_cmp = new_cmp or prev_cmp
            final_cnt = new_cnt or prev_cnt
            final_trm = new_trm or prev_trm
        final_path = new_path or prev_path

        changed = (
            final_yclid != prev_yclid
            or final_src != prev_src
            or final_med != prev_med
            or final_cmp != prev_cmp
            or final_cnt != prev_cnt
            or final_trm != prev_trm
            or (not prev_path and bool(final_path))
        )
        if not changed:
            return {"saved": False, "yclid": bool(final_yclid)}

        conn.execute(
            """
            UPDATE users
            SET last_yclid = ?,
                last_utm_source = ?,
                last_utm_medium = ?,
                last_utm_campaign = ?,
                last_utm_content = ?,
                last_utm_term = ?,
                last_landing_path = ?,
                last_attribution_at = ?
            WHERE id = ?
            """,
            (
                final_yclid,
                final_src,
                final_med,
                final_cmp,
                final_cnt,
                final_trm,
                final_path,
                utc_now(),
                user_id,
            ),
        )
        return {
            "saved": True,
            "yclid": bool(final_yclid),
            "utm_source": final_src,
        }


def record_conversion(
    *,
    user_id: str,
    target: str,
    price_rub: float = 0.0,
    order_id: str = "",
    currency: str = "RUB",
) -> bool:
    """Фиксирует конверсию для атрибутированного пользователя (idempotent по target+order_id)."""
    clean_uid = (user_id or "").strip()
    clean_target = _clean_param(target, 64)
    clean_order = _clean_param(order_id, 128)
    if not clean_uid or not clean_target:
        return False

    now_dt = datetime.now(timezone.utc)
    now_ts = int(now_dt.timestamp())
    now_iso = now_dt.isoformat()
    safe_price = max(0.0, float(price_rub or 0.0))

    with get_connection() as conn:
        user_row = conn.execute(
            """
            SELECT last_yclid, last_utm_source, last_utm_medium, last_utm_campaign
            FROM users
            WHERE id = ?
            """,
            (clean_uid,),
        ).fetchone()
        if not user_row:
            return False

        yclid = str(user_row["last_yclid"] or "")
        utm_source = str(user_row["last_utm_source"] or "")
        utm_medium = str(user_row["last_utm_medium"] or "")
        utm_campaign = str(user_row["last_utm_campaign"] or "")

        if not yclid and not utm_source and not utm_campaign:
            return False

        cur = conn.execute(
            """
            INSERT OR IGNORE INTO ad_conversions (
                id, user_id, order_id, target, yclid,
                utm_source, utm_medium, utm_campaign,
                price_rub, currency, event_ts, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                clean_uid,
                clean_order,
                clean_target,
                yclid,
                utm_source,
                utm_medium,
                utm_campaign,
                safe_price,
                (currency or "RUB").strip().upper()[:8] or "RUB",
                now_ts,
                now_iso,
            ),
        )
        return cur.rowcount == 1


def list_attribution_summary(*, max_age_days: int = _MAX_OFFLINE_DAYS, limit: int = 40) -> dict:
    """Сводка по рекламным источникам и готовым офлайн-конверсиям для /admin."""
    cutoff_ts = int(datetime.now(timezone.utc).timestamp()) - int(max_age_days) * 86400
    safe_limit = max(1, min(int(limit or 40), 200))

    with get_connection() as conn:
        users_with_yclid = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE COALESCE(last_yclid, '') != ''"
            ).fetchone()["c"]
        )
        users_with_utm = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE COALESCE(last_utm_source, '') != ''"
            ).fetchone()["c"]
        )
        offline_ready_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM ad_conversions
                WHERE COALESCE(yclid, '') != '' AND event_ts >= ?
                """,
                (cutoff_ts,),
            ).fetchone()["c"]
        )

        by_source_rows = conn.execute(
            """
            SELECT
                CASE WHEN COALESCE(utm_source, '') = '' THEN '(прямой yclid)' ELSE utm_source END AS source,
                COALESCE(utm_campaign, '') AS campaign,
                COUNT(DISTINCT user_id) AS users_count,
                SUM(CASE WHEN target = 'song_started' THEN 1 ELSE 0 END) AS songs_started,
                SUM(CASE WHEN target = 'payment_success' THEN 1 ELSE 0 END) AS payments_count,
                ROUND(SUM(CASE WHEN target = 'payment_success' THEN price_rub ELSE 0 END), 2) AS revenue_rub,
                SUM(CASE WHEN COALESCE(yclid, '') != '' THEN 1 ELSE 0 END) AS yclid_events
            FROM ad_conversions
            GROUP BY source, campaign
            ORDER BY revenue_rub DESC, payments_count DESC, songs_started DESC
            LIMIT 25
            """
        ).fetchall()

        recent_rows = conn.execute(
            """
            SELECT
                c.created_at,
                c.event_ts,
                c.target,
                c.yclid,
                c.utm_source,
                c.utm_campaign,
                c.price_rub,
                COALESCE(u.email, '') AS email,
                COALESCE(u.display_name, '') AS display_name
            FROM ad_conversions c
            LEFT JOIN users u ON u.id = c.user_id
            ORDER BY c.event_ts DESC, c.created_at DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()

    return {
        "max_age_days": max_age_days,
        "users_with_yclid": users_with_yclid,
        "users_with_utm": users_with_utm,
        "offline_ready_count": offline_ready_count,
        "by_source": [dict(r) for r in by_source_rows],
        "recent": [dict(r) for r in recent_rows],
    }


def export_yandex_offline_conversions_csv(*, max_age_days: int = _MAX_OFFLINE_DAYS) -> bytes:
    """Формирует CSV строго в формате Яндекс.Метрики: Yclid,Target,DateTime,Price,Currency."""
    cutoff_ts = int(datetime.now(timezone.utc).timestamp()) - int(max_age_days) * 86400
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT yclid, target, event_ts, price_rub, currency
            FROM ad_conversions
            WHERE COALESCE(yclid, '') != '' AND event_ts >= ?
            ORDER BY event_ts DESC
            """,
            (cutoff_ts,),
        ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=",", lineterminator="\n")
    writer.writerow(["Yclid", "Target", "DateTime", "Price", "Currency"])
    for r in rows:
        price = float(r["price_rub"] or 0.0)
        has_price = price > 0
        writer.writerow([
            str(r["yclid"]),
            str(r["target"]),
            str(int(r["event_ts"])),
            f"{price:.2f}" if has_price else "",
            str(r["currency"] or "RUB") if has_price else "",
        ])
    return buf.getvalue().encode("utf-8")
