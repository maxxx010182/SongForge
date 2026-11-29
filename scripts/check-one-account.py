#!/usr/bin/env python3
"""Только чтение. Один аккаунт по отпечатку почты. Текст песни и почту не печатает."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB = Path(os.environ.get("SONGFORGE_DB", "/root/SongForge/data/songforge.db"))


def account_hash(email: str) -> str:
    return hashlib.sha256(email.strip().casefold().encode()).hexdigest()


def msk(raw: str) -> str:
    text = (raw or "")[:19]
    try:
        dt = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    except ValueError:
        return text or "—"
    return (dt + timedelta(hours=3)).strftime("%d.%m %H:%M")


def kind(status: str, task_id: str) -> str:
    code = (status or "").strip().lower()
    if code == "success":
        return "Готово"
    if code in {"failed", "fail", "error"}:
        return "Ошибка"
    if code in {"generating", "processing"}:
        return "В работе"
    if code == "planned" or not (task_id or "").strip():
        return "Черновик"
    return code or "—"


def short_fail(text: str) -> str:
    flat = " ".join((text or "").split())
    if not flat:
        return ""
    if len(flat) > 80 or any("\u0400" <= ch <= "\u04ff" for ch in flat):
        return "фраза длинная"
    return flat


def pay_label(status: str) -> str:
    code = (status or "").strip().lower()
    return {
        "paid": "оплачено",
        "pending": "не закончена",
        "canceled": "отменена",
        "cancelled": "отменена",
        "failed": "не прошла",
    }.get(code, code or "—")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def report(conn: sqlite3.Connection, email_hash: str) -> list[str]:
    users = _columns(conn, "users")
    if "email" not in users:
        return ["аккаунт не найден", "конец"]
    trial_col = "trial_generations_used" if "trial_generations_used" in users else None
    picked = None
    same_name = 0
    for row in conn.execute("SELECT * FROM users"):
        if account_hash(str(row["email"] or "")) != email_hash:
            continue
        picked = row
        break
    if picked is None:
        return ["аккаунт не найден", "конец"]
    name = str(picked["display_name"] or "").strip() or "без имени"
    if name != "без имени":
        for row in conn.execute("SELECT id, display_name FROM users"):
            if row["id"] == picked["id"]:
                continue
            other = str(row["display_name"] or "").strip().casefold()
            if other and other == name.casefold():
                same_name += 1
    lines = [
        f"аккаунт: {name[:40]}",
        f"зарегистрирован: {msk(str(picked['created_at'] or ''))} мск",
        f"проба: {int(picked[trial_col] or 0) if trial_col else 'столбца нет'}",
        f"нот сейчас: {int(picked['balance'] or 0)}",
    ]
    if same_name:
        lines.append(f"ещё аккаунтов с этим именем: {same_name}")

    tables = _tables(conn)
    gen_cols = _columns(conn, "generations") if "generations" in tables else set()
    rows = []
    if gen_cols:
        rows = conn.execute(
            "SELECT * FROM generations WHERE user_id = ? ORDER BY created_at ASC",
            (picked["id"],),
        ).fetchall()
    lines.append(f"заказов: {len(rows)}")
    shown = rows[:40]
    for row in shown:
        library = 0
        if "user_library" in tables:
            library = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?",
                (row["id"],),
            ).fetchone()["c"]
        audio = bool((row["music_url_a"] or "").strip() or (row["music_url_b"] or "").strip()) if "music_url_a" in gen_cols else False
        title = str(row["title"] or "без названия").strip()[:40] or "без названия"
        note = "да" if int(row["note_charged"] or 0) else "нет"
        bought = "да" if int(row["purchased"] or 0) else "нет"
        text_len = len(row["lyrics"] or "") if "lyrics" in gen_cols else 0
        bits = [
            msk(str(row["created_at"] or "")),
            title,
            kind(str(row["status"] or ""), str(row["task_id"] or "")),
            f"нота {note}",
            f"куплена {bought}",
            "звук есть" if audio else "звука нет",
            "в фонотеке" if library else "в фонотеке нет",
            f"текст {text_len}",
        ]
        if "music_fallback" in gen_cols and int(row["music_fallback"] or 0):
            bits.append("запасной был")
        lines.append("- " + " | ".join(bits))
        fail = short_fail(str(row["fail_code"] or "")) if "fail_code" in gen_cols else ""
        fail_msg = short_fail(str(row["fail_msg"] or "")) if "fail_msg" in gen_cols else ""
        if fail or fail_msg:
            lines.append(f"  сбой {fail} {fail_msg}".rstrip())
    if len(rows) > len(shown):
        lines.append(f"ещё заказов: {len(rows) - len(shown)}")

    if "payment_orders" in tables:
        pays = conn.execute(
            """
            SELECT status, notes_amount, paid_at, created_at
            FROM payment_orders
            WHERE user_id = ?
            ORDER BY created_at ASC
            """,
            (picked["id"],),
        ).fetchall()
        if not pays:
            lines.append("оплаты: нет")
        else:
            lines.append(f"оплаты: {len(pays)}")
            for pay in pays[:20]:
                when = pay["paid_at"] or pay["created_at"]
                lines.append(
                    f"- {msk(str(when or ''))} | {pay_label(str(pay['status'] or ''))} | "
                    f"нот {int(pay['notes_amount'] or 0)}"
                )
    if "admin_audit_log" in tables:
        audits = conn.execute(
            """
            SELECT created_at, details_json
            FROM admin_audit_log
            WHERE target_id = ? AND action = 'users.balance_adjust'
            ORDER BY created_at ASC
            """,
            (picked["id"],),
        ).fetchall()
        if not audits:
            lines.append("ручных нот: нет")
        else:
            lines.append(f"ручных нот: {len(audits)}")
            for audit in audits[:20]:
                try:
                    details = json.loads(audit["details_json"] or "{}")
                except json.JSONDecodeError:
                    details = {}
                reason = " ".join(str(details.get("reason") or "").split())[:40]
                lines.append(
                    f"- {msk(str(audit['created_at'] or ''))} | "
                    f"{int(details.get('delta') or 0):+d} | "
                    f"было {int(details.get('balance_before') or 0)} | "
                    f"стало {int(details.get('balance_after') or 0)} | "
                    f"{reason or 'без причины'}"
                )
    lines.append("конец")
    return lines


def main() -> int:
    if len(sys.argv) != 2 or len(sys.argv[1]) != 64:
        print("нужен отпечаток")
        return 1
    if not DB.is_file():
        print("базы нет")
        return 1
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        for line in report(conn, sys.argv[1].strip().lower()):
            print(line)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
