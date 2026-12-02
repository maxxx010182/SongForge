"""Цепочка одной песни: что ушло и что вернулось.

Пишем в закрытую админку. Ключ и заголовок запроса сюда не кладём.
Одинаковую инструкцию модели не храним: её передают отдельно и в запись не дают.
Если запись не легла, песня идёт дальше.
"""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.database.db import get_connection
from backend.logger import log
from backend.services.attempt_log import clip, keep_lines

_KEEP_DAYS = 14
_BODY = 20000
_PART = 8000
_LINE = 160
_CHAIN_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


@dataclass
class _State:
    chain_id: str
    user_id: str
    guest_id: str
    production_id: str = ""


_current: ContextVar[_State | None] = ContextVar("request_chain", default=None)
_step: ContextVar[str] = ContextVar("request_chain_step", default="")
_music: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "request_chain_music",
    default=None,
)


@contextmanager
def opened(*, user_id: str | None, guest_id: str | None):
    state = _State(
        chain_id=str(uuid.uuid4()),
        user_id=(user_id or "").strip(),
        guest_id=(guest_id or "").strip(),
    )
    token = _current.set(state)
    try:
        yield state
    finally:
        _current.reset(token)


@contextmanager
def mark(name: str):
    token = _step.set((name or "").strip() or "шаг")
    try:
        yield
    finally:
        _step.reset(token)


@contextmanager
def during_music(production_id: str, user_id: str | None, guest_id: str | None):
    token = _music.set(
        (
            (production_id or "").strip(),
            (user_id or "").strip(),
            (guest_id or "").strip(),
        )
    )
    try:
        yield
    finally:
        _music.reset(token)


def person(idea: str, own_lyrics: str = "") -> None:
    note_step(
        step="человек",
        outcome="написал",
        body=idea or "",
        line=clip(idea, _LINE) or "без рассказа",
    )
    own = (own_lyrics or "").strip()
    if not own:
        return
    note_step(
        step="свой текст",
        outcome="уйдёт как есть",
        body=own,
        line=f"свой текст, {len(own)} знаков",
    )


def bind(production_id: str) -> None:
    state = _current.get()
    song = (production_id or "").strip()
    if state is None or not song:
        return
    state.production_id = song
    try:
        with get_connection() as conn:
            _ensure(conn)
            conn.execute(
                "UPDATE request_chain SET production_id = ? WHERE chain_id = ?",
                (song, state.chain_id),
            )
    except Exception:
        log.warning("chain note was not saved")


def saved_body(title: str, style: str, lyrics: str) -> str:
    return "\n".join(
        [
            f"Название: {title or ''}",
            f"Стиль: {style or ''}",
            "",
            lyrics or "",
        ]
    )


def music_body(
    title: str,
    style: str,
    lyrics: str,
    *,
    task_id: str = "",
    error: str = "",
) -> str:
    lines = [f"Название: {title or ''}", f"Стиль: {style or ''}", ""]
    if task_id:
        lines.insert(2, f"Номер: {task_id}")
    lines.append(lyrics or "")
    if error:
        lines.extend(["", f"Ошибка: {error}"])
    return "\n".join(lines)


def note_step(
    *,
    step: str,
    outcome: str,
    body: str,
    model: str = "",
    line: str = "",
) -> None:
    state = _current.get()
    if state is None:
        return
    _write(
        state=state,
        step=step,
        model=model,
        outcome=outcome,
        line=line or clip(body, _LINE),
        body=body,
    )


def record_model(*, model: str, outgoing: str, incoming: str, ok: bool) -> None:
    state = _current.get()
    step = (_step.get() or "").strip()
    if state is None or not step:
        return
    outcome = "ответ" if ok else "ошибка"
    body = (
        f"Ушло:\n{keep_lines(outgoing, _PART)}\n\n"
        f"Пришло:\n{keep_lines(incoming, _PART)}"
    )
    _write(
        state=state,
        step=step,
        model=(model or "").strip(),
        outcome=outcome,
        line=clip(incoming, _LINE) or outcome,
        body=body,
    )


def note_music_current(*, provider: str, outcome: str, body: str) -> None:
    slot = _music.get()
    if slot is None:
        return
    note_music(
        production_id=slot[0],
        user_id=slot[1],
        guest_id=slot[2],
        provider=provider,
        outcome=outcome,
        body=body,
    )


def note_music(
    *,
    production_id: str,
    user_id: str | None,
    guest_id: str | None,
    provider: str,
    outcome: str,
    body: str,
) -> None:
    song = (production_id or "").strip()
    if not song and _current.get() is None:
        return
    state = _current.get()
    chain_id = state.chain_id if state is not None else ""
    who_user = (user_id if user_id is not None else (state.user_id if state else ""))
    who_guest = (guest_id if guest_id is not None else (state.guest_id if state else ""))
    try:
        with get_connection() as conn:
            _ensure(conn)
            if song:
                found = conn.execute(
                    """
                    SELECT chain_id FROM request_chain
                    WHERE production_id = ? AND chain_id != ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (song,),
                ).fetchone()
                if found and found["chain_id"]:
                    chain_id = str(found["chain_id"])
            if not chain_id:
                chain_id = str(uuid.uuid4())
            _insert(
                conn,
                chain_id=chain_id,
                production_id=song,
                user_id=(who_user or "").strip(),
                guest_id=(who_guest or "").strip(),
                step="музыка",
                model=(provider or "").strip(),
                outcome=clip(outcome, 40) or "—",
                line=clip(f"{provider} {outcome}", _LINE),
                body=body,
            )
    except Exception:
        log.warning("chain note was not saved")


def list_chains(limit: int = 40) -> list[dict]:
    limit = max(1, min(int(limit or 40), 40))
    try:
        with get_connection() as conn:
            _ensure(conn)
            heads = conn.execute(
                """
                SELECT chain_id, MIN(created_at) AS started, MAX(id) AS last_id
                FROM request_chain
                GROUP BY chain_id
                ORDER BY MAX(id) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: list[dict] = []
            for head in heads:
                chain_id = str(head["chain_id"])
                first = conn.execute(
                    """
                    SELECT user_id, guest_id, line FROM request_chain
                    WHERE chain_id = ? ORDER BY id ASC LIMIT 1
                    """,
                    (chain_id,),
                ).fetchone()
                person_row = conn.execute(
                    """
                    SELECT line FROM request_chain
                    WHERE chain_id = ? AND step = 'человек'
                    ORDER BY id ASC LIMIT 1
                    """,
                    (chain_id,),
                ).fetchone()
                last = conn.execute(
                    "SELECT step, outcome FROM request_chain WHERE id = ?",
                    (head["last_id"],),
                ).fetchone()
                user_id = str(first["user_id"] or "") if first else ""
                guest_id = str(first["guest_id"] or "") if first else ""
                line = ""
                if person_row and person_row["line"]:
                    line = str(person_row["line"])
                elif first:
                    line = str(first["line"] or "")
                where = ""
                if last:
                    where = f"{last['step']} · {last['outcome']}"
                out.append(
                    {
                        "chain_id": chain_id,
                        "created_at": str(head["started"] or ""),
                        "who": _who(conn, user_id, guest_id),
                        "line": line,
                        "where": where,
                    }
                )
            return out
    except Exception:
        log.warning("chain list was not read")
        return []


def chain_steps(chain_id: str) -> list[dict] | None:
    token = (chain_id or "").strip().lower()
    if not _CHAIN_ID.match(token):
        return None
    try:
        with get_connection() as conn:
            _ensure(conn)
            rows = conn.execute(
                """
                SELECT created_at, step, model, outcome, body
                FROM request_chain
                WHERE chain_id = ?
                ORDER BY id ASC
                """,
                (token,),
            ).fetchall()
    except Exception:
        log.warning("chain steps were not read")
        return None
    if not rows:
        return None
    return [dict(row) for row in rows]


def _write(
    *,
    state: _State,
    step: str,
    model: str,
    outcome: str,
    line: str,
    body: str,
) -> None:
    try:
        with get_connection() as conn:
            _ensure(conn)
            _insert(
                conn,
                chain_id=state.chain_id,
                production_id=state.production_id,
                user_id=state.user_id,
                guest_id=state.guest_id,
                step=step,
                model=model,
                outcome=outcome,
                line=line,
                body=body,
            )
    except Exception:
        log.warning("chain note was not saved")


def _insert(
    conn,
    *,
    chain_id: str,
    production_id: str,
    user_id: str,
    guest_id: str,
    step: str,
    model: str,
    outcome: str,
    line: str,
    body: str,
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=_KEEP_DAYS)).isoformat()
    conn.execute(
        """
        INSERT INTO request_chain (
            created_at, chain_id, production_id, user_id, guest_id,
            step, model, outcome, line, body
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now,
            chain_id,
            production_id,
            user_id,
            guest_id,
            clip(step, 40) or "шаг",
            clip(model, 80),
            clip(outcome, 40) or "—",
            clip(line, _LINE),
            keep_lines(body, _BODY),
        ),
    )
    conn.execute(
        "DELETE FROM request_chain WHERE created_at < ?",
        (cutoff,),
    )


def _ensure(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS request_chain (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            chain_id TEXT NOT NULL,
            production_id TEXT NOT NULL DEFAULT '',
            user_id TEXT NOT NULL DEFAULT '',
            guest_id TEXT NOT NULL DEFAULT '',
            step TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT '',
            line TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _who(conn, user_id: str, guest_id: str) -> str:
    if user_id:
        row = None
        try:
            row = conn.execute(
                "SELECT email, display_name FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        except Exception:
            row = None
        if row is not None:
            name = str(row["display_name"] or "").strip()
            email = str(row["email"] or "").strip()
            if name and email:
                return f"{name} · {email}"
            if name or email:
                return name or email
        return user_id[:8]
    if guest_id:
        return "гость"
    return ""
