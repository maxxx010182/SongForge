"""The account reader shows notes and songs, and hides the email and the lyrics."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check-one-account.py"
_SPEC = importlib.util.spec_from_file_location("check_one_account", _PATH)
assert _SPEC and _SPEC.loader
account = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(account)

EMAIL = "lastochka@example.com"
LYRICS = "Припев Ласточки, который нельзя печатать в выводе"


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            email TEXT,
            display_name TEXT,
            balance INTEGER,
            created_at TEXT,
            trial_generations_used INTEGER
        );
        CREATE TABLE generations (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            created_at TEXT,
            title TEXT,
            status TEXT,
            task_id TEXT,
            lyrics TEXT,
            fail_code TEXT,
            fail_msg TEXT,
            music_url_a TEXT,
            music_url_b TEXT,
            purchased INTEGER,
            note_charged INTEGER,
            music_fallback INTEGER
        );
        CREATE TABLE user_library (
            id TEXT PRIMARY KEY,
            generation_id TEXT
        );
        CREATE TABLE payment_orders (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            status TEXT,
            notes_amount INTEGER,
            paid_at TEXT,
            created_at TEXT
        );
        CREATE TABLE admin_audit_log (
            id TEXT PRIMARY KEY,
            target_id TEXT,
            action TEXT,
            details_json TEXT,
            created_at TEXT
        );
        """
    )
    conn.execute(
        """
        INSERT INTO users
            (id, email, display_name, balance, created_at, trial_generations_used)
        VALUES ('u1', ?, 'Ласточка', 0, '2026-10-01T10:00:00', 0)
        """,
        (EMAIL,),
    )
    conn.execute(
        """
        INSERT INTO users
            (id, email, display_name, balance, created_at, trial_generations_used)
        VALUES ('u2', 'other@example.com', 'Ласточка', 3, '2026-10-02T10:00:00', 1)
        """
    )
    conn.execute(
        """
        INSERT INTO generations VALUES (
            'g1', 'u1', '2026-10-02T12:00:00', 'Первая', 'success', 'task',
            ?, '', '', 'http://a', 'http://b', 0, 0, 0
        )
        """,
        (LYRICS,),
    )
    conn.execute(
        """
        INSERT INTO generations VALUES (
            'g2', 'u1', '2026-11-28T15:00:00', 'Вторая', 'failed', 'task2',
            'ещё слова', '400', 'Магазин вернул отказ и это уже длинная фраза', '', '', 0, 0, 1
        )
        """
    )
    conn.execute(
        """
        INSERT INTO admin_audit_log VALUES (
            'a1', 'u1', 'users.balance_adjust', ?, '2026-11-01T08:00:00'
        )
        """,
        (
            json.dumps(
                {
                    "delta": 1,
                    "balance_before": 0,
                    "balance_after": 1,
                    "reason": "проба",
                    "email": EMAIL,
                }
            ),
        ),
    )
    return conn


def test_report_hides_email_and_lyrics_and_shows_both_songs():
    lines = account.report(_db(), account.account_hash(EMAIL))
    text = "\n".join(lines)
    assert EMAIL not in text
    assert "Припев" not in text
    assert "ещё слова" not in text
    assert "аккаунт: Ласточка" in text
    assert "проба: 0" in text
    assert "нот сейчас: 0" in text
    assert "ещё аккаунтов с этим именем: 1" in text
    assert "Готово" in text
    assert "Ошибка" in text
    assert "нота нет" in text
    assert "запасной был" in text
    assert "фраза длинная" in text
    assert "400" in text
    assert "ручных нот: 1" in text
    assert "+1" in text
    assert "оплаты: нет" in text
    assert lines[-1] == "конец"


def test_unknown_hash_says_the_account_is_missing():
    lines = account.report(_db(), "a" * 64)
    assert lines[0] == "аккаунт не найден"
    assert EMAIL not in "\n".join(lines)


def test_siblings_hide_the_other_mailbox_and_its_lyrics():
    conn = _db()
    conn.execute("ALTER TABLE users ADD COLUMN is_persona INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        """
        CREATE TABLE auth_identities (
            id TEXT, user_id TEXT, provider TEXT, provider_user_id TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO auth_identities VALUES ('a', 'u2', 'email', 'secret-provider-id')"
    )
    conn.execute(
        """
        INSERT INTO generations VALUES (
            'g3', 'u2', '2026-09-01T12:00:00', 'Старая', 'success', 't',
            'тайный куплет второго аккаунта', '', '', 'http://c', '', 1, 1, 0
        )
        """
    )
    lines = account.report_siblings(conn, account.account_hash(EMAIL))
    text = "\n".join(lines)
    assert "других с этим именем: 1" in text
    assert "--- другой 1 ---" in text
    assert "Старая" in text
    assert "витрина: нет" in text
    assert "вход: почта" in text
    assert "тайный куплет" not in text
    assert "other@example.com" not in text
    assert EMAIL not in text
    assert "secret-provider-id" not in text
    assert "Первая" not in text
    assert lines[-1] == "конец"
