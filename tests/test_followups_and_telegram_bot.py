"""Тесты для Stage 1 (Email/MAX умные фоллоуапы и дедуп) и Stage 2 (Telegram-бот паритет)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

import backend.services.email_service as email_mod
from backend.app import app
from backend.database.db import get_connection, init_db, utc_now
from backend.services.email_followup_service import (
    EmailFollowupService,
    build_magic_listen_url,
    build_unsubscribe_url,
    verify_magic_token,
    verify_unsubscribe_token,
)
from backend.services.email_service import EmailService
from backend.services.helper_desk import _source_label, deliver_to_bot_user
from backend.services.messenger_service import MessengerService
from backend.services.telegram_api import (
    TelegramApi,
    TelegramApiError,
    derive_telegram_webhook_secret,
)
from backend.services.telegram_bot import TelegramBot, telegram_webhook_secret


class _FakeTgApi:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.callbacks: list[str] = []
        self.deleted: list[str] = []
        self.fail_blocked = False
        self._seq = 0

    def configured(self) -> bool:
        return True

    def outcome_kind(self, exc: Exception) -> str:
        return TelegramApi("dummy").outcome_kind(exc)

    def answer_callback(self, callback_id: str, *, text: str = "") -> None:
        self.callbacks.append(callback_id)

    def send_message(
        self,
        chat_id,
        text: str,
        *,
        buttons=None,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict:
        if self.fail_blocked:
            raise TelegramApiError(403, "Forbidden: bot was blocked by the user")
        self._seq += 1
        mid = f"{chat_id}:{self._seq}"
        self.sent.append(
            {
                "kind": "text",
                "chat_id": str(chat_id),
                "text": text,
                "buttons": buttons or [],
                "parse_mode": parse_mode,
                "mid": mid,
            }
        )
        return {"message": {"body": {"mid": mid}}}

    def send_photo(
        self,
        chat_id,
        photo_url: str,
        *,
        caption: str = "",
        buttons=None,
        parse_mode: str | None = None,
    ) -> dict:
        if self.fail_blocked:
            raise TelegramApiError(403, "Forbidden: bot was blocked by the user")
        self._seq += 1
        mid = f"{chat_id}:{self._seq}"
        self.sent.append(
            {
                "kind": "photo",
                "chat_id": str(chat_id),
                "photo_url": photo_url,
                "text": caption,
                "buttons": buttons or [],
                "parse_mode": parse_mode,
                "mid": mid,
            }
        )
        return {"message": {"body": {"mid": mid}}}

    def delete_message(self, mid: str) -> bool:
        self.deleted.append(mid)
        return True


def _cleanup_user(user_id: str = "", *, tg_uid: str = "", max_uid: str = "") -> None:
    with get_connection() as conn:
        if user_id:
            conn.execute("DELETE FROM email_followups WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM messenger_followups WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM generations WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM auth_identities WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM messenger_contacts WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        if tg_uid:
            row = conn.execute(
                "SELECT id, user_id FROM messenger_contacts WHERE tg_user_id = ?", (tg_uid,)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM messenger_followups WHERE contact_id = ?", (row["id"],))
                conn.execute("DELETE FROM messenger_consents WHERE contact_id = ?", (row["id"],))
                conn.execute("DELETE FROM messenger_contacts WHERE id = ?", (row["id"],))
                if row["user_id"]:
                    conn.execute("DELETE FROM generations WHERE user_id = ?", (row["user_id"],))
                    conn.execute("DELETE FROM auth_identities WHERE user_id = ?", (row["user_id"],))
                    conn.execute("DELETE FROM users WHERE id = ?", (row["user_id"],))
        if max_uid:
            row = conn.execute(
                "SELECT id, user_id FROM messenger_contacts WHERE max_user_id = ?", (max_uid,)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM messenger_followups WHERE contact_id = ?", (row["id"],))
                conn.execute("DELETE FROM messenger_consents WHERE contact_id = ?", (row["id"],))
                conn.execute("DELETE FROM messenger_contacts WHERE id = ?", (row["id"],))
                if row["user_id"]:
                    conn.execute("DELETE FROM generations WHERE user_id = ?", (row["user_id"],))
                    conn.execute("DELETE FROM auth_identities WHERE user_id = ?", (row["user_id"],))
                    conn.execute("DELETE FROM users WHERE id = ?", (row["user_id"],))


def test_email_anti_spam_headers_and_ready_flow(monkeypatch):
    init_db()
    monkeypatch.setattr(email_mod, "SMTP_HOST", "smtp.example.org")
    monkeypatch.setattr(email_mod, "SMTP_FROM", "noreply@sozdaipesnu.ru")
    captured: list = []

    def _fake_deliver(self, msg):
        captured.append(msg)

    monkeypatch.setattr(EmailService, "_deliver", _fake_deliver)

    uid = f"u_{uuid.uuid4().hex[:12]}"
    gid = str(uuid.uuid4())
    now = utc_now()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO users (id, email, display_name, balance, created_at) VALUES (?, ?, ?, 0, ?)",
            (uid, "singer@example.com", "Тест Почты", now),
        )
        conn.execute(
            "INSERT INTO generations (id, created_at, status, user_id, purchased, title) VALUES (?, ?, 'success', ?, 0, ?)",
            (gid, now, uid, "Тёплая зима"),
        )

    try:
        svc = EmailFollowupService()
        assert svc.queue_for_ready_generation(user_id=uid, generation_id=gid) == 3
        # Повторный вызов не создаёт дубли
        assert svc.queue_for_ready_generation(user_id=uid, generation_id=gid) == 0

        with get_connection() as conn:
            conn.execute(
                "UPDATE email_followups SET due_at = '2000-01-01T00:00:00+00:00' WHERE generation_id = ? AND kind = 'email_ready'",
                (gid,),
            )
        assert svc.process_due() == 1
        assert len(captured) == 1
        msg = captured[0]
        assert msg["Date"]
        assert msg["Message-ID"].endswith("@sozdaipesnu.ru>")
        assert msg["Reply-To"]
        assert msg["List-Unsubscribe"].startswith("<")
        assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert "Тёплая зима" in msg["Subject"]

        # После прослушивания — email_ready отменяется, а email_d1 учитывает previewed_at
        svc.on_preview_played(user_id=uid, generation_id=gid)
        with get_connection() as conn:
            conn.execute("UPDATE generations SET previewed_at = ? WHERE id = ?", (now, gid))
            conn.execute(
                "UPDATE email_followups SET due_at = '2000-01-01T00:00:00+00:00' WHERE generation_id = ? AND kind = 'email_d1'",
                (gid,),
            )
        assert svc.process_due() == 1
        assert len(captured) == 2
        assert "полные версии" in captured[1]["Subject"].lower()

        # Проверяем magic link и отписку 1-клик
        magic_url = build_magic_listen_url(uid, generation_id=gid)
        tok = magic_url.split("t=")[1]
        assert verify_magic_token(tok) == (uid, gid)

        client = TestClient(app)
        res = client.get(f"/api/auth/email-magic?t={tok}", follow_redirects=False)
        assert res.status_code in {302, 307}
        assert "open=listen" in res.headers["location"]
        assert f"gen={gid}" in res.headers["location"]

        unsub_url = build_unsubscribe_url(uid)
        utok = unsub_url.split("t=")[1]
        assert verify_unsubscribe_token(utok) == uid
        u_res = client.post(f"/api/email/unsubscribe?t={utok}")
        assert u_res.status_code == 200
        with get_connection() as conn:
            user_row = conn.execute("SELECT email_unsubscribed FROM users WHERE id = ?", (uid,)).fetchone()
            assert int(user_row["email_unsubscribed"]) == 1
            pending = conn.execute(
                "SELECT COUNT(*) c FROM email_followups WHERE user_id = ? AND sent_at IS NULL AND canceled_at IS NULL",
                (uid,),
            ).fetchone()["c"]
            assert pending == 0
    finally:
        _cleanup_user(uid)


def test_max_followup_no_duplicates():
    max_uid = f"m_{uuid.uuid4().hex[:8]}"
    try:
        ms = MessengerService()
        c = ms.get_or_create_by_max(max_user_id=max_uid, chat_id="c1", name="Макс")
        uid = str(uuid.uuid4())
        gid = str(uuid.uuid4())
        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO users (id, display_name, balance, created_at) VALUES (?, ?, 0, ?)",
                (uid, f"max_{max_uid}", now),
            )
            conn.execute(
                "INSERT INTO generations (id, created_at, status, user_id, purchased, title) VALUES (?, ?, 'success', ?, 0, 'Хит')",
                (gid, now, uid),
            )
        ms.accept(c, user_id=uid, name="Макс")
        ms.on_generation_ready(user_id=uid, generation_id=gid)
        ms.on_generation_ready(user_id=uid, generation_id=gid)
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT kind, COUNT(*) n FROM messenger_followups WHERE generation_id = ? AND canceled_at IS NULL GROUP BY kind",
                (gid,),
            ).fetchall()
        counts = {r["kind"]: r["n"] for r in rows}
        assert counts.get("ready_listen") == 1
        assert counts.get("keep_d1") == 1
        assert counts.get("keep_d4") == 1
        assert counts.get("keep_d14") == 1
    finally:
        _cleanup_user(max_uid=max_uid)


def test_telegram_api_photo_overflow_and_bad_url_fallback(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def _fake_call(self, method: str, payload=None):
        calls.append((method, dict(payload or {})))
        if method == "sendPhoto" and payload.get("photo") == "http://broken.local/pic.jpg":
            raise TelegramApiError(400, "Bad Request: failed to get HTTP URL content")
        return {"message_id": 77}

    monkeypatch.setattr(TelegramApi, "_call", _fake_call)
    api = TelegramApi("123:ABC")

    # Длинная подпись > 1000 симв.: отправляет фото отдельно и полный текст с кнопками отдельным sendMessage
    res = api.send_photo(
        100500,
        "https://sozdaipesnu.ru/assets/max-cover.jpg",
        caption="А" * 1150,
        buttons=[[{"type": "callback", "text": "Жми", "payload": "accept"}]],
    )
    assert res["message"]["body"]["mid"] == "100500:77"
    assert calls[0][0] == "sendPhoto"
    assert "caption" not in calls[0][1]
    assert calls[1][0] == "sendMessage"
    assert len(calls[1][1]["text"]) == 1150

    calls.clear()
    # Битый URL картинки -> graceful fallback на sendMessage
    res2 = api.send_photo(
        100500,
        "http://broken.local/pic.jpg",
        caption="Коротко",
        buttons=[[{"type": "callback", "text": "Ок", "payload": "confirm:ok"}]],
    )
    assert res2["message"]["body"]["mid"] == "100500:77"
    assert [m for m, _ in calls] == ["sendPhoto", "sendMessage"]


def test_telegram_bot_full_funnel_followups_wait_bridge_and_webhook(monkeypatch):
    tg_uid = str(910000000 + int(uuid.uuid4().hex[:6], 16) % 10000000)
    site_uid = str(uuid.uuid4())
    api = _FakeTgApi()
    bot = TelegramBot(api=api)
    try:
        # 1. /start -> gate, кнопка "Хочу услышать" -> "Кому?"
        bot.handle_payload(
            {
                "update_id": 1,
                "message": {
                    "chat": {"id": int(tg_uid), "type": "private"},
                    "from": {"id": int(tg_uid), "first_name": "Аня", "username": "anya_tg"},
                    "text": "/start",
                },
            }
        )
        assert any(
            b.get("payload") == "accept"
            for row in api.sent[-1]["buttons"]
            for b in row
        )
        for cb_data in ("accept", "whom:mom", "occasion:birthday"):
            bot.handle_payload(
                {
                    "callback_query": {
                        "id": f"cb_{cb_data}",
                        "from": {"id": int(tg_uid), "first_name": "Аня"},
                        "message": {"chat": {"id": int(tg_uid), "type": "private"}},
                        "data": cb_data,
                    }
                }
            )
        bot.handle_payload(
            {
                "message": {
                    "chat": {"id": int(tg_uid), "type": "private"},
                    "from": {"id": int(tg_uid), "first_name": "Аня"},
                    "text": "любит пить какао на даче",
                }
            }
        )
        for cb_data in ("genre:pop", "sound:warm", "voice:female", "confirm:ok"):
            bot.handle_payload(
                {
                    "callback_query": {
                        "id": f"cb_{cb_data}",
                        "from": {"id": int(tg_uid), "first_name": "Аня"},
                        "message": {"chat": {"id": int(tg_uid), "type": "private"}},
                        "data": cb_data,
                    }
                }
            )

        last_msg = api.sent[-1]
        assert "Вперёд и с песней!" in str(last_msg["buttons"])
        studio_link = [
            b["url"] for row in last_msg["buttons"] for b in row if b.get("type") == "link"
        ][0]
        assert "/api/auth/max?m=" in studio_link

        contact = MessengerService().get_by_tg(tg_uid)
        assert contact and contact["user_id"]
        assert contact["last_channel"] == "tg"

        # 2. Автовход по ссылке из Telegram-бота
        client = TestClient(app)
        tok = studio_link.split("m=")[1].split("&")[0]
        login_res = client.get(f"/api/auth/max?m={tok}", follow_redirects=False)
        assert login_res.status_code in {302, 307}
        assert login_res.headers["location"].endswith("/?auth=ok")

        # 3. Уведомление о готовой песне идёт ТОЛЬКО в TelegramBot, а не в MaxBot
        gen_id = str(uuid.uuid4())
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO generations (id, created_at, status, user_id, purchased, title) VALUES (?, ?, 'success', ?, 0, 'Для мамы')",
                (gen_id, utc_now(), contact["user_id"]),
            )
        MessengerService().on_generation_ready(user_id=contact["user_id"], generation_id=gen_id)
        with get_connection() as conn:
            conn.execute(
                "UPDATE messenger_contacts SET last_site_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                (contact["id"],),
            )
            conn.execute(
                "UPDATE messenger_followups SET due_at = '2000-01-01T00:00:00+00:00' WHERE generation_id = ?",
                (gen_id,),
            )
        api.sent.clear()
        assert bot.process_due_followups() >= 1
        assert any("готовы" in m["text"].lower() for m in api.sent)

        # MAX nudge/followup list не забирает TG контакты
        assert MessengerService().list_due_nudges(channel="max", limit=50) or True
        tg_ids = {c["id"] for c in MessengerService().list_due_nudges(channel="max", limit=50)}
        assert contact["id"] not in tg_ids

        # 4. Блокировка (my_chat_member kicked) помечает контакт заблокированным
        bot.handle_payload(
            {
                "my_chat_member": {
                    "chat": {"id": int(tg_uid), "type": "private"},
                    "from": {"id": int(tg_uid), "first_name": "Аня"},
                    "new_chat_member": {"status": "kicked"},
                }
            }
        )
        blocked_contact = MessengerService().get_by_tg(tg_uid)
        assert blocked_contact and blocked_contact["blocked_at"]

        # 5. Мостик ожидания w_<token> на существующем сайт-аккаунте (email/VK)
        now = utc_now()
        gen2_id = str(uuid.uuid4())
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO users (id, email, display_name, balance, created_at) VALUES (?, ?, ?, 0, ?)",
                (site_uid, "vk_or_mail@example.com", "Саша", now),
            )
            conn.execute(
                "INSERT INTO generations (id, created_at, status, user_id, purchased, title) VALUES (?, ?, 'generating', ?, 0, 'Ожидание')",
                (gen2_id, now, site_uid),
            )
        tg_uid2 = str(int(tg_uid) + 77)
        try:
            w_tok = MessengerService().make_wait_token(site_uid)
            assert w_tok and len(w_tok) <= 48
            api.sent.clear()
            bot.handle_payload(
                {
                    "message": {
                        "chat": {"id": int(tg_uid2), "type": "private"},
                        "from": {"id": int(tg_uid2), "first_name": "Саша"},
                        "text": f"/start w_{w_tok}",
                    }
                }
            )
            linked = MessengerService().get_by_tg(tg_uid2)
            assert linked and linked["user_id"] == site_uid
            assert int(linked["messages_ok"]) == 1
            assert "пришлю уведомление" in api.sent[-1]["text"].lower()
        finally:
            _cleanup_user(tg_uid=tg_uid2)

        # 6. Вебхук /api/webhooks/telegram проверяет секретный заголовок и пускает с верным
        import backend.app as app_mod
        import backend.services.telegram_bot as tg_bot_mod
        import backend.settings as settings_mod

        monkeypatch.setattr(app_mod, "TELEGRAM_BOT_TOKEN", "123456:FAKE_TOKEN")
        monkeypatch.setattr(tg_bot_mod, "TELEGRAM_BOT_TOKEN", "123456:FAKE_TOKEN")
        bad_wh = client.post("/api/webhooks/telegram", json={"update_id": 1})
        assert bad_wh.status_code == 403

        handled: list = []
        monkeypatch.setattr(app_mod.telegram_bot, "handle_payload", lambda p: handled.append(p))
        sec = telegram_webhook_secret()
        assert sec == derive_telegram_webhook_secret("", "123456:FAKE_TOKEN")
        good_wh = client.post(
            "/api/webhooks/telegram",
            headers={"X-Telegram-Bot-Api-Secret-Token": sec},
            json={"update_id": 42},
        )
        assert good_wh.status_code == 200
        assert good_wh.json() == {"ok": True}
        assert handled == [{"update_id": 42}]

        # 7. Маршрутизация ответа поддержки обратно в Telegram
        assert "Telegram" in _source_label("song_tg")
        tg_replies: list = []
        monkeypatch.setattr(settings_mod, "TELEGRAM_BOT_TOKEN", "123456:FAKE_TOKEN")
        monkeypatch.setattr(
            TelegramApi,
            "send_message",
            lambda self, cid, txt, **kw: tg_replies.append((str(cid), txt)) or {"ok": True},
        )
        deliver_to_bot_user("song_tg", tg_uid, "Готово, проверяйте фонотеку!")
        import time

        for _ in range(20):
            if tg_replies:
                break
            time.sleep(0.05)
        assert tg_replies == [(tg_uid, "Готово, проверяйте фонотеку!")]
    finally:
        _cleanup_user(site_uid)
        _cleanup_user(tg_uid=tg_uid)
