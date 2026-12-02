"""Короткий след попытки для админки.

Пишем шаг, исход и обрывок фразы. Полный текст песни, ключ и платёж сюда не кладём.
Пока попытка не открыта, вызов ничего не пишет: помощник и прочие короткие вопросы
в эту таблицу не попадают.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.database.db import get_connection
from backend.logger import log

_BRIEF = 160
_DETAIL = 180
_KEEP_DAYS = 14
_SECRET = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._\-]{8,}"
    r"|(?:sk-|apk_|key-)[A-Za-z0-9._\-]{6,}"
    r"|\b(?:api[_-]?key|token|secret|password)\b\s*[=:]\s*\S+"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)"
)


@dataclass
class _Open:
    user_id: str
    guest_id: str
    brief: str


_current: ContextVar[_Open | None] = ContextVar("attempt_log", default=None)


def clip(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    flat = _SECRET.sub("…", flat)
    if len(flat) > limit:
        return flat[:limit] + "…"
    return flat


def keep_lines(text: str, limit: int) -> str:
    """Текст шага с переносами. Ключ вырезается, обрезка по длине."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = _SECRET.sub("…", raw)
    if len(raw) > limit:
        return raw[:limit] + "…"
    return raw


def story_brief(idea: str, own_lyrics: str = "") -> str:
    story = clip(idea, 120)
    own = (own_lyrics or "").strip()
    if own:
        mark = f"свой текст, {len(own)} знаков"
        story = f"{story} · {mark}" if story else mark
    return clip(story, _BRIEF)


@contextmanager
def bound_attempt(
    *,
    user_id: str | None,
    guest_id: str | None,
    brief: str,
    announce: bool = True,
):
    token = _current.set(
        _Open(
            user_id=(user_id or "").strip(),
            guest_id=(guest_id or "").strip(),
            brief=clip(brief, _BRIEF),
        )
    )
    try:
        if announce:
            note(step="запрос", outcome="начат", detail="")
        yield
    finally:
        _current.reset(token)


def note(
    *,
    step: str,
    outcome: str,
    detail: str = "",
    user_id: str | None = None,
    guest_id: str | None = None,
    brief: str | None = None,
) -> None:
    opened = _current.get()
    if opened is None and user_id is None and guest_id is None and brief is None:
        return
    who_user = (user_id if user_id is not None else (opened.user_id if opened else ""))
    who_guest = (guest_id if guest_id is not None else (opened.guest_id if opened else ""))
    text = brief if brief is not None else (opened.brief if opened else "")
    _insert(
        user_id=(who_user or "").strip(),
        guest_id=(who_guest or "").strip(),
        step=clip(step, 40) or "шаг",
        outcome=clip(outcome, 40) or "—",
        brief=clip(text or "", _BRIEF),
        detail=clip(detail, _DETAIL),
    )


def note_model(model: str, *, ok: bool, detail: str = "") -> None:
    if _current.get() is None:
        return
    name = (model or "").strip() or "модель"
    if ok:
        note(step="текст", outcome="написан", detail=name)
        return
    phrase = clip(detail, _DETAIL)
    note(step="текст", outcome="ошибка", detail=f"{name}: {phrase}" if phrase else name)


def list_attempts(limit: int = 80) -> list[dict]:
    limit = max(1, min(int(limit or 80), 200))
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT a.created_at, a.user_id, a.guest_id, a.step, a.outcome,
                   a.brief, a.detail, u.email, u.display_name
            FROM attempt_notes a
            LEFT JOIN users u ON u.id = a.user_id
            ORDER BY a.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["who"] = _who(item)
        out.append(item)
    return out


def _who(row: dict) -> str:
    name = str(row.get("display_name") or "").strip()
    email = str(row.get("email") or "").strip()
    if name and email:
        return f"{name} · {email}"
    if name or email:
        return name or email
    if str(row.get("user_id") or "").strip():
        return str(row["user_id"])[:8]
    if str(row.get("guest_id") or "").strip():
        return "гость"
    return ""


def _insert(
    *,
    user_id: str,
    guest_id: str,
    step: str,
    outcome: str,
    brief: str,
    detail: str,
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=_KEEP_DAYS)).isoformat()
    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO attempt_notes (
                    created_at, user_id, guest_id, step, outcome, brief, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now, user_id, guest_id, step, outcome, brief, detail),
            )
            conn.execute(
                "DELETE FROM attempt_notes WHERE created_at < ?",
                (cutoff,),
            )
    except Exception:
        log.warning("attempt note was not saved")
