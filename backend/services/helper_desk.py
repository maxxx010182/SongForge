"""Окно помощника на сайте и личный ответ владельца в том же боте Макс.

Чужие анкеты сюда не входят. Копия уходит только на номер владельца.
Пустой номер — копии нет, ответ помощника человеку всё равно есть.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone

from backend import settings
from backend.database.db import get_connection, init_db
from backend.logger import log

WAIT = timedelta(minutes=2)
_BODY_MAX = 2000
_PREVIEW = 180


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _clip(text: str, limit: int = _BODY_MAX) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _owner_id() -> str:
    return str(settings.ADMIN_MAX_USER_ID or "").strip()


def is_owner(user_id: int | str) -> bool:
    owner = _owner_id()
    return bool(owner) and str(user_id) == owner


def _waiting(specialist_at: str, moment: datetime) -> bool:
    started = _parse(specialist_at)
    return bool(started) and moment - started < WAIT


def _ensure() -> None:
    init_db()


def _chat_row(conn, conversation_id: str):
    return conn.execute(
        "SELECT * FROM helper_chats WHERE id = ?",
        (conversation_id,),
    ).fetchone()


def _owns(row, *, user_id: str, guest_id: str) -> bool:
    if row is None:
        return False
    if user_id and row["user_id"] == user_id:
        return True
    return bool(guest_id) and row["guest_id"] == guest_id


def _lines(conn, conversation_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, role, body FROM helper_lines
        WHERE conversation_id = ?
        ORDER BY created_at, rowid
        """,
        (conversation_id,),
    ).fetchall()
    return [
        {"id": row["id"], "role": row["role"], "text": row["body"]}
        for row in rows
    ]


def _add_line(conn, conversation_id: str, role: str, body: str, moment: datetime) -> None:
    conn.execute(
        """
        INSERT INTO helper_lines (id, conversation_id, role, body, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), conversation_id, role, _clip(body), _iso(moment)),
    )
    conn.execute(
        "UPDATE helper_chats SET updated_at = ? WHERE id = ?",
        (_iso(moment), conversation_id),
    )


def _history_before_last_user(lines: list[dict]) -> list[dict]:
    if lines and lines[-1]["role"] == "user":
        return lines[:-1]
    return lines


def _preview(lines: list[dict]) -> str:
    for line in reversed(lines):
        if line["role"] == "user" and line["text"]:
            return _clip(line["text"], _PREVIEW)
    return ""


def deliver_owner(text: str, buttons: list | None = None) -> None:
    """Отправка владельцу. Подмена в тестах. Ошибка Макса ответ человеку не ломает."""
    owner = _owner_id()
    body = (text or "").strip()
    if not owner or not settings.MAX_BOT_TOKEN or not body:
        return

    def run() -> None:
        try:
            from backend.services.max_api import MaxApi

            MaxApi().send_message(
                user_id=owner,
                text=body[:3500],
                buttons=buttons,
            )
        except Exception:
            log.warning("helper note failed")

    threading.Thread(target=run, daemon=True).start()


def deliver_to_bot_user(
    source_bot: str,
    user_id: int | str,
    text: str,
    buttons: list | None = None,
) -> None:
    """Отправка ответа специалиста напрямую пользователю в нужный бот MAX или Telegram."""
    uid = str(user_id or "").strip()
    body = (text or "").strip()
    if not uid or not body:
        return
    if source_bot == "song_tg":
        if not (settings.TELEGRAM_BOT_TOKEN or "").strip():
            return

        def run_tg() -> None:
            try:
                from backend.services.telegram_api import TelegramApi

                TelegramApi(settings.TELEGRAM_BOT_TOKEN).send_message(
                    uid,
                    body[:3500],
                    buttons=buttons,
                )
            except Exception:
                log.warning("helper bot reply failed bot=%s", source_bot)

        threading.Thread(target=run_tg, daemon=True).start()
        return

    token = (
        settings.STORY_MAX_BOT_TOKEN
        if source_bot == "story"
        else settings.MAX_BOT_TOKEN
    )
    if not (token or "").strip():
        return

    def run() -> None:
        try:
            from backend.services.max_api import MaxApi

            MaxApi(token=token).send_message(
                user_id=uid,
                text=body[:3500],
                buttons=buttons,
            )
        except Exception:
            log.warning("helper bot reply failed bot=%s", source_bot)

    threading.Thread(target=run, daemon=True).start()


def _source_label(source_bot: str) -> str:
    if source_bot == "story":
        return "Помощник в боте сказок (MAX)"
    if source_bot == "song":
        return "Помощник в боте песен (MAX)"
    if source_bot == "song_tg":
        return "Помощник в боте песен (Telegram)"
    return "Помощник на сайте"


def _button(text: str, payload: str) -> dict:
    return {"type": "callback", "text": text[:64], "payload": payload[:128]}


def _notify_copy(
    conversation_id: str,
    question: str,
    answer: str,
    *,
    source_bot: str = "",
) -> None:
    question = _clip(question, 400)
    answer = _clip(answer, 400)
    text = f"{_source_label(source_bot)}\nЧеловек: {question}"
    if answer:
        text += f"\nПомощник: {answer}"
    deliver_owner(
        text,
        [
            [_button("Ответить человеку", f"help:take:{conversation_id}")],
            [_button("Закончить", f"help:end:{conversation_id}")],
        ],
    )


def _notify_more(
    conversation_id: str,
    question: str,
    *,
    source_bot: str = "",
) -> None:
    deliver_owner(
        f"{_source_label(source_bot)}\nЧеловек написал ещё: " + _clip(question, 400),
        [
            [_button("Ответить человеку", f"help:take:{conversation_id}")],
            [_button("Закончить", f"help:end:{conversation_id}")],
        ],
    )


def open_chat(
    *,
    user_id: str = "",
    guest_id: str = "",
    conversation_id: str = "",
    now: datetime | None = None,
) -> dict | None:
    """Свой разговор или пусто. Чужой номер не отдаём."""
    _ensure()
    user_id = (user_id or "").strip()
    guest_id = (guest_id or "").strip()
    conversation_id = (conversation_id or "").strip()
    moment = now or _now()
    with get_connection() as conn:
        if conversation_id:
            row = _chat_row(conn, conversation_id)
            if _owns(row, user_id=user_id, guest_id=guest_id):
                return row
            return None
        if not user_id:
            return None
        since = _iso(moment - timedelta(days=1))
        return conn.execute(
            """
            SELECT * FROM helper_chats
            WHERE user_id = ? AND updated_at >= ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (user_id, since),
        ).fetchone()


def _create_chat(conn, *, user_id: str, guest_id: str, moment: datetime) -> str:
    conversation_id = str(uuid.uuid4())
    stamp = _iso(moment)
    conn.execute(
        """
        INSERT INTO helper_chats (
            id, user_id, guest_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (conversation_id, user_id, guest_id, stamp, stamp),
    )
    return conversation_id


def _resolve_chat(
    conn,
    *,
    user_id: str,
    guest_id: str,
    conversation_id: str,
    moment: datetime,
) -> str:
    if conversation_id:
        row = _chat_row(conn, conversation_id)
        if _owns(row, user_id=user_id, guest_id=guest_id):
            if user_id and not row["user_id"]:
                conn.execute(
                    "UPDATE helper_chats SET user_id = ? WHERE id = ?",
                    (user_id, conversation_id),
                )
            return conversation_id
    if user_id:
        since = _iso(moment - timedelta(days=1))
        row = conn.execute(
            """
            SELECT id FROM helper_chats
            WHERE user_id = ? AND updated_at >= ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (user_id, since),
        ).fetchone()
        if row:
            return row["id"]
    return _create_chat(conn, user_id=user_id, guest_id=guest_id, moment=moment)


def release_if_due(conversation_id: str, reply_fn, *, now: datetime | None = None) -> None:
    """Две минуты прошли — помощник отвечает на ждущий вопрос и видит фразы специалиста."""
    moment = now or _now()
    conversation_id = (conversation_id or "").strip()
    if not conversation_id:
        return
    _ensure()
    question = ""
    history: list[dict] = []
    context = ""
    brief = ""
    claimed = False
    with get_connection() as conn:
        row = _chat_row(conn, conversation_id)
        if row is None or _waiting(row["specialist_at"], moment):
            return
        if not row["specialist_at"]:
            return
        cursor = conn.execute(
            """
            UPDATE helper_chats
            SET specialist_at = ''
            WHERE id = ? AND specialist_at = ?
            """,
            (conversation_id, row["specialist_at"]),
        )
        if cursor.rowcount != 1:
            return
        lines = _lines(conn, conversation_id)
        if not lines or lines[-1]["role"] != "user":
            return
        claimed = True
        question = lines[-1]["text"]
        history = _history_before_last_user(lines)
        context = row["last_context"] or ""
        brief = row["last_brief"] or ""
    if not claimed:
        return
    try:
        answer = reply_fn(question, context=context, brief=brief, history=history)
    except Exception:
        log.warning("helper release failed")
        answer = "Сейчас не могу ответить. Попробуйте переформулировать вопрос."
    answer = (answer or "").strip()
    with get_connection() as conn:
        _add_line(conn, conversation_id, "agent", answer, moment)
    _notify_copy(conversation_id, question, answer)


def view_thread(
    *,
    user_id: str = "",
    guest_id: str = "",
    conversation_id: str = "",
    reply_fn=None,
    now: datetime | None = None,
) -> dict:
    moment = now or _now()
    row = open_chat(
        user_id=user_id,
        guest_id=guest_id,
        conversation_id=conversation_id,
        now=moment,
    )
    if row is None and user_id and not conversation_id:
        return {"conversation_id": "", "wait_specialist": False, "lines": []}
    if row is None:
        return {"conversation_id": "", "wait_specialist": False, "lines": []}
    if reply_fn is not None:
        release_if_due(row["id"], reply_fn, now=moment)
    with get_connection() as conn:
        fresh = _chat_row(conn, row["id"])
        if fresh is None:
            return {"conversation_id": "", "wait_specialist": False, "lines": []}
        return {
            "conversation_id": fresh["id"],
            "wait_specialist": _waiting(fresh["specialist_at"], moment),
            "lines": _lines(conn, fresh["id"]),
        }


def accept_message(
    *,
    message: str,
    context: str = "",
    brief: str = "",
    user_id: str = "",
    guest_id: str = "",
    conversation_id: str = "",
    source_bot: str = "",
    reply_max_user_id: str = "",
    reply_fn,
    now: datetime | None = None,
) -> dict:
    moment = now or _now()
    message = _clip(message, _BODY_MAX)
    user_id = (user_id or "").strip()
    guest_id = (guest_id or "").strip()
    source_bot = (source_bot or "").strip()
    reply_max_user_id = str(reply_max_user_id or "").strip()
    if not message:
        return {
            "conversation_id": "",
            "reply": "",
            "wait_specialist": False,
            "lines": [],
        }
    _ensure()
    with get_connection() as conn:
        conversation_id = _resolve_chat(
            conn,
            user_id=user_id,
            guest_id=guest_id,
            conversation_id=(conversation_id or "").strip(),
            moment=moment,
        )
        conn.execute(
            """
            UPDATE helper_chats
            SET last_context = ?,
                last_brief = ?,
                source_bot = COALESCE(NULLIF(?, ''), source_bot),
                reply_max_user_id = COALESCE(NULLIF(?, ''), reply_max_user_id),
                updated_at = ?
            WHERE id = ?
            """,
            (
                _clip(context, 480),
                _clip(brief, 480),
                source_bot,
                reply_max_user_id,
                _iso(moment),
                conversation_id,
            ),
        )
        row = _chat_row(conn, conversation_id)
        active_source = (row["source_bot"] or source_bot) if row else source_bot
        waiting = _waiting(row["specialist_at"], moment)
        if waiting:
            _add_line(conn, conversation_id, "user", message, moment)
    if waiting:
        _notify_more(conversation_id, message, source_bot=active_source)
        viewed = view_thread(
            user_id=user_id,
            guest_id=guest_id,
            conversation_id=conversation_id,
            now=moment,
        )
        viewed["reply"] = ""
        viewed["wait_specialist"] = True
        return viewed

    release_if_due(conversation_id, reply_fn, now=moment)
    with get_connection() as conn:
        prior = _lines(conn, conversation_id)
        row = _chat_row(conn, conversation_id)
        context = (row["last_context"] if row else context) or ""
        brief = (row["last_brief"] if row else brief) or ""
        active_source = (row["source_bot"] if row else source_bot) or ""
    try:
        answer = reply_fn(message, context=context, brief=brief, history=prior)
    except Exception:
        log.warning("helper answer failed")
        answer = "Сейчас не могу ответить. Попробуйте переформулировать вопрос."
    answer = (answer or "").strip()
    with get_connection() as conn:
        _add_line(conn, conversation_id, "user", message, moment)
        _add_line(conn, conversation_id, "agent", answer, moment + timedelta(milliseconds=1))
        lines = _lines(conn, conversation_id)
    _notify_copy(conversation_id, message, answer, source_bot=active_source)
    return {
        "conversation_id": conversation_id,
        "reply": answer,
        "wait_specialist": False,
        "lines": lines,
    }


def has_pending(max_user_id: int | str) -> bool:
    if not is_owner(max_user_id):
        return False
    _ensure()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT mode FROM helper_owner WHERE max_user_id = ?",
            (str(max_user_id),),
        ).fetchone()
    return row is not None


def clear_pending(max_user_id: int | str) -> None:
    _ensure()
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM helper_owner WHERE max_user_id = ?",
            (str(max_user_id),),
        )


def _question_preview(conversation_id: str) -> str:
    with get_connection() as conn:
        lines = _lines(conn, conversation_id)
    return _preview(lines) or "вопрос в окне помощника"


def arm(max_user_id: int | str, conversation_id: str, *, now: datetime | None = None) -> str:
    """Кнопка «Ответить человеку». Чужой номер и мёртвый разговор ничего не готовят."""
    if not is_owner(max_user_id):
        return ""
    moment = now or _now()
    _ensure()
    with get_connection() as conn:
        row = _chat_row(conn, conversation_id)
        if row is None:
            return "Этот разговор уже закрыт."
        conn.execute(
            """
            INSERT INTO helper_owner (
                max_user_id, conversation_id, mode, draft, updated_at
            ) VALUES (?, ?, 'text', '', ?)
            ON CONFLICT(max_user_id) DO UPDATE SET
                conversation_id = excluded.conversation_id,
                mode = 'text',
                draft = '',
                updated_at = excluded.updated_at
            """,
            (str(max_user_id), conversation_id, _iso(moment)),
        )
    preview = _question_preview(conversation_id)
    return (
        "Напиши ответ. Он уйдёт этому человеку: "
        f"«{preview}». Анкета подождёт. Отмена вернёт анкету."
    )


def remember_draft(max_user_id: int | str, text: str, *, now: datetime | None = None) -> tuple[str, list]:
    if not is_owner(max_user_id):
        return "", []
    moment = now or _now()
    draft = _clip(text, _BODY_MAX)
    if not draft:
        return "", []
    _ensure()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT conversation_id, mode FROM helper_owner WHERE max_user_id = ?",
            (str(max_user_id),),
        ).fetchone()
        if row is None:
            return "", []
        conn.execute(
            """
            UPDATE helper_owner
            SET mode = 'confirm', draft = ?, updated_at = ?
            WHERE max_user_id = ?
            """,
            (draft, _iso(moment), str(max_user_id)),
        )
        conversation_id = row["conversation_id"]
    preview = _question_preview(conversation_id)
    shown = _clip(draft, 500)
    notice = f"Это уйдёт человеку («{preview}»):\n{shown}"
    buttons = [
        [_button("Отправить", f"help:send:{conversation_id}")],
        [_button("Отмена", "help:no")],
    ]
    return notice, buttons


def send_draft(max_user_id: int | str, conversation_id: str, *, now: datetime | None = None) -> str:
    if not is_owner(max_user_id):
        return ""
    moment = now or _now()
    _ensure()
    draft = ""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT conversation_id, mode, draft FROM helper_owner WHERE max_user_id = ?",
            (str(max_user_id),),
        ).fetchone()
        if row is None or row["mode"] != "confirm" or row["conversation_id"] != conversation_id:
            return "Этот разговор уже закрыт."
        chat = _chat_row(conn, conversation_id)
        if chat is None:
            conn.execute(
                "DELETE FROM helper_owner WHERE max_user_id = ?",
                (str(max_user_id),),
            )
            return "Этот разговор уже закрыт."
        draft = (row["draft"] or "").strip()
        if not draft:
            return "Сначала напиши ответ."
        _add_line(conn, conversation_id, "specialist", draft, moment)
        conn.execute(
            "UPDATE helper_chats SET specialist_at = ? WHERE id = ?",
            (_iso(moment), conversation_id),
        )
        conn.execute(
            "DELETE FROM helper_owner WHERE max_user_id = ?",
            (str(max_user_id),),
        )
        chat_source = (chat["source_bot"] or "").strip()
        chat_uid = (chat["reply_max_user_id"] or "").strip()
    if chat_source in {"song", "story", "song_tg"} and chat_uid:
        deliver_to_bot_user(
            chat_source,
            chat_uid,
            f"💬 Ответ поддержки:\n\n{draft}\n\n"
            "Можете задать уточняющий вопрос здесь или вернуться к созданию.",
            buttons=[[_button("↩ Вернуться к созданию", "support:exit")]],
        )
        where = "Telegram" if chat_source == "song_tg" else "MAX"
        return (
            f"Ушло человеку прямо в чат {where}. "
            "Помощник молчит 2 минуты. Кнопка «Закончить» возвращает его сразу."
        )
    return "Ушло в окно на сайте. Помощник молчит 2 минуты. Кнопка «Закончить» возвращает его сразу."


def end_wait(max_user_id: int | str, conversation_id: str) -> str:
    """Кнопка «Закончить». Пауза снимается сразу. Ждущий вопрос допишет открытое окно."""
    if not is_owner(max_user_id):
        return ""
    _ensure()
    missing = False
    with get_connection() as conn:
        row = _chat_row(conn, conversation_id)
        if row is None:
            missing = True
        else:
            lines = _lines(conn, conversation_id)
            pending = bool(lines) and lines[-1]["role"] == "user" and row["specialist_at"]
            if pending:
                due = _iso(datetime(2020, 1, 1, tzinfo=timezone.utc))
                conn.execute(
                    """
                    UPDATE helper_chats
                    SET specialist_at = ?
                    WHERE id = ? AND specialist_at != ''
                    """,
                    (due, conversation_id),
                )
            else:
                conn.execute(
                    "UPDATE helper_chats SET specialist_at = '' WHERE id = ?",
                    (conversation_id,),
                )
    clear_pending(max_user_id)
    if missing:
        return "Этот разговор уже закрыт."
    return "Помощник снова отвечает сам."
