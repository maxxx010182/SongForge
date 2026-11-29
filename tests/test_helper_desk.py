"""Помощник на сайте: копия только владельцу, пауза 2 минуты, агент видит фразы."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import app, consultant
from backend.database.db import get_connection, init_db
from backend.services import helper_desk
from backend.services.consultant import ConsultantService
from backend.services.max_bot import MaxBot
from backend.services.messenger_service import MessengerService
from backend.services.auth_service import AuthService
from backend import settings
from tests.test_max_bot import FakeApi, _cb, _cleanup, _text


def _reply(message, context="", brief="", history=None):
    _reply.calls.append({"message": message, "history": history or []})
    return "Ответ помощника: " + message


_ORIGINAL_SEND = helper_desk.deliver_owner


def setup_function():
    init_db()
    _reply.calls = []
    _reply.notes = []
    helper_desk.deliver_owner = lambda text, buttons=None: _reply.notes.append(
        {"text": text, "buttons": buttons or []}
    )


def teardown_function():
    helper_desk.deliver_owner = _ORIGINAL_SEND
    with get_connection() as conn:
        conn.execute("DELETE FROM helper_lines")
        conn.execute("DELETE FROM helper_chats")
        conn.execute("DELETE FROM helper_owner")


def _at(minutes: int) -> datetime:
    return datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)


def test_stranger_does_not_receive_the_desk_and_cannot_read_it():
    first = helper_desk.accept_message(
        message="пропала песня",
        guest_id="guest-a",
        reply_fn=_reply,
        now=_at(0),
    )
    other = helper_desk.view_thread(
        guest_id="guest-b",
        conversation_id=first["conversation_id"],
        now=_at(0),
    )
    assert other["conversation_id"] == ""
    assert other["lines"] == []
    assert helper_desk.arm("999", first["conversation_id"]) == ""
    assert helper_desk.send_draft("999", first["conversation_id"]) == ""


def test_owner_reply_waits_two_minutes_then_agent_sees_it():
    opened = helper_desk.accept_message(
        message="где моя песня",
        guest_id="guest-a",
        reply_fn=_reply,
        now=_at(0),
    )
    conversation_id = opened["conversation_id"]
    assert opened["reply"].startswith("Ответ помощника")
    assert "Специалист" not in _reply.calls[0]["history"].__repr__()

    previous_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = "4242"
    try:
        armed = helper_desk.arm("4242", conversation_id, now=_at(1))
        assert armed.startswith("Напиши ответ")
        notice, buttons = helper_desk.remember_draft(
            "4242", "Посмотрите вкладку История", now=_at(1)
        )
        assert "Посмотрите вкладку История" in notice
        assert any(row[0]["payload"].startswith("help:send:") for row in buttons)
        sent = helper_desk.send_draft("4242", conversation_id, now=_at(1))
        assert sent.startswith("Ушло")

        waiting = helper_desk.accept_message(
            message="я уже смотрел",
            guest_id="guest-a",
            conversation_id=conversation_id,
            reply_fn=_reply,
            now=_at(2),
        )
        assert waiting["wait_specialist"] is True
        assert waiting["reply"] == ""
        assert len(_reply.calls) == 1

        released = helper_desk.view_thread(
            guest_id="guest-a",
            conversation_id=conversation_id,
            reply_fn=_reply,
            now=_at(4),
        )
    finally:
        settings.ADMIN_MAX_USER_ID = previous_owner

    assert released["wait_specialist"] is False
    assert _reply.calls[-1]["message"] == "я уже смотрел"
    history = _reply.calls[-1]["history"]
    assert any(item["role"] == "specialist" and "История" in item["text"] for item in history)
    roles = [line["role"] for line in released["lines"]]
    assert roles[-1] == "agent"


def test_cancel_does_not_reach_the_site_and_does_not_touch_the_questionnaire():
    previous_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = "5151"
    try:
        opened = helper_desk.accept_message(
            message="не играет",
            guest_id="guest-c",
            reply_fn=_reply,
            now=_at(0),
        )
        bot, api, _ = _bot_for("5151")
        _cb(bot, "5151", f"help:take:{opened['conversation_id']}")
        _text(bot, "5151", "Сейчас посмотрю")
        _cb(bot, "5151", "help:no")
        with get_connection() as conn:
            roles = conn.execute(
                "SELECT role FROM helper_lines WHERE conversation_id = ?",
                (opened["conversation_id"],),
            ).fetchall()
            contact = conn.execute(
                "SELECT funnel_stage FROM messenger_contacts WHERE max_user_id = ?",
                ("5151",),
            ).fetchone()
    finally:
        settings.ADMIN_MAX_USER_ID = previous_owner
    assert [row["role"] for row in roles] == ["user", "agent"]
    assert contact is None
    assert any("Отменил" in item["text"] for item in api.sent)


def test_stranger_button_does_not_arm_a_reply():
    previous_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = "6161"
    try:
        opened = helper_desk.accept_message(
            message="ошибка",
            guest_id="guest-d",
            reply_fn=_reply,
            now=_at(0),
        )
        bot, api, _ = _bot_for("7777")
        _cb(bot, "7777", f"help:take:{opened['conversation_id']}")
        assert helper_desk.has_pending("7777") is False
        assert helper_desk.has_pending("6161") is False
    finally:
        settings.ADMIN_MAX_USER_ID = previous_owner
        _cleanup("7777")
    assert all("Напиши ответ" not in item["text"] for item in api.sent)


def test_end_button_answers_the_waiting_question_without_two_minutes():
    previous_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = "4242"
    try:
        opened = helper_desk.accept_message(
            message="где песня",
            guest_id="guest-end",
            reply_fn=_reply,
            now=_at(0),
        )
        conversation_id = opened["conversation_id"]
        helper_desk.arm("4242", conversation_id, now=_at(1))
        helper_desk.remember_draft("4242", "Смотрите Историю", now=_at(1))
        helper_desk.send_draft("4242", conversation_id, now=_at(1))
        waiting = helper_desk.accept_message(
            message="уже открыл",
            guest_id="guest-end",
            conversation_id=conversation_id,
            reply_fn=_reply,
            now=_at(1),
        )
        assert waiting["wait_specialist"] is True
        assert len(_reply.calls) == 1
        ended = helper_desk.end_wait("4242", conversation_id)
        assert ended.startswith("Помощник снова")
        assert helper_desk.has_pending("4242") is False
        released = helper_desk.view_thread(
            guest_id="guest-end",
            conversation_id=conversation_id,
            reply_fn=_reply,
            now=_at(1),
        )
    finally:
        settings.ADMIN_MAX_USER_ID = previous_owner
    assert released["wait_specialist"] is False
    assert _reply.calls[-1]["message"] == "уже открыл"
    assert any(item["role"] == "specialist" for item in _reply.calls[-1]["history"])


def test_free_song_stays_fixed_even_after_a_specialist():
    svc = ConsultantService()

    def boom(*args, **kwargs):
        raise AssertionError("модель не нужна")

    svc._llm.complete = boom  # type: ignore[method-assign]
    reply = svc.reply(
        "сделай бесплатно",
        history=[{"role": "specialist", "text": "Сейчас открою вторую попытку"}],
    )
    assert "не создаю" in reply
    assert "Фонотека" in reply


def test_agent_prompt_includes_specialist_words():
    captured = {}

    def fake_complete(system, user_text, **kwargs):
        captured["user"] = user_text
        return "Понял."

    svc = ConsultantService()
    svc._llm.complete = fake_complete  # type: ignore[method-assign]
    svc.reply(
        "и что дальше?",
        history=[
            {"role": "user", "text": "пусто в фонотеке"},
            {"role": "specialist", "text": "Откройте вкладку История"},
        ],
    )
    assert "Откройте вкладку История" in captured["user"]
    assert "не противоречь" in captured["user"]


def test_logged_in_user_sees_the_same_window_without_the_old_id():
    opened = helper_desk.accept_message(
        message="привет",
        user_id="user-1",
        guest_id="guest-phone",
        reply_fn=_reply,
        now=_at(0),
    )
    again = helper_desk.view_thread(user_id="user-1", guest_id="guest-laptop", now=_at(0))
    assert again["conversation_id"] == opened["conversation_id"]
    assert again["lines"][0]["text"] == "привет"


def test_chat_endpoint_returns_the_conversation(monkeypatch):
    monkeypatch.setattr(
        consultant,
        "reply",
        lambda message, context="", brief="", history=None: "Коротко: " + message,
    )
    monkeypatch.setattr(helper_desk, "deliver_owner", lambda text, buttons=None: None)
    client = TestClient(app)
    response = client.post("/api/consultant/chat", json={"message": "где история"})
    assert response.status_code == 200
    body = response.json()
    assert body["reply"].startswith("Коротко")
    assert body["conversation_id"]
    assert body["wait_specialist"] is False
    thread = client.get(
        "/api/consultant/thread",
        params={"conversation_id": body["conversation_id"]},
    )
    assert thread.status_code == 200
    assert thread.json()["lines"][-1]["role"] == "agent"


def _bot_for(max_user_id: str) -> tuple[MaxBot, FakeApi, str]:
    api = FakeApi()
    bot = MaxBot(api=api, messenger=MessengerService(), auth=AuthService())
    return bot, api, max_user_id
