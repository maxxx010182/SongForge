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


def test_telegram_polling_mode_token_scrub_and_alert_proxy(monkeypatch) -> None:
    import requests
    import backend.services.telegram_alert as alert_mod
    import backend.services.telegram_api as tg_api_mod
    import backend.services.telegram_bot as tg_bot_mod
    from backend.services.telegram_bot import telegram_polling_enabled

    init_db()

    # 1. Маскировка токена и перехват RequestException без утечки URL с токеном
    tok = "987654321:AAFakeSecretTokenXYZ"
    leaked = f"HTTPSConnectionPool(host='api.telegram.org'): Max retries on /bot{tok}/getUpdates"
    cleaned = tg_api_mod.scrub_telegram_token(leaked, tok)
    assert tok not in cleaned
    assert "/bot<hidden>/" in cleaned

    api_real = TelegramApi(tok)

    def _boom_post(*args, **kwargs):
        raise requests.ConnectionError(f"Failed connecting to https://api.telegram.org/bot{tok}/getUpdates")

    monkeypatch.setattr(api_real._http, "post", _boom_post)
    try:
        api_real._call("getUpdates", {})
        assert False, "expected TelegramApiError"
    except TelegramApiError as exc:
        assert exc.status == 0
        assert tok not in str(exc)
        assert api_real.outcome_kind(exc) == "transient"

    # 2. Переключение режима TELEGRAM_MODE / TELEGRAM_PROXY
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    monkeypatch.delenv("TELEGRAM_MODE", raising=False)
    assert telegram_polling_enabled() is False

    monkeypatch.setenv("TELEGRAM_PROXY", "http://127.0.0.1:18888")
    assert telegram_polling_enabled() is True
    assert tg_api_mod.telegram_proxies() == {
        "http": "http://127.0.0.1:18888",
        "https": "http://127.0.0.1:18888",
    }

    monkeypatch.setenv("TELEGRAM_MODE", "webhook")
    assert telegram_polling_enabled() is False
    monkeypatch.setenv("TELEGRAM_MODE", "polling")
    assert telegram_polling_enabled() is True

    # 3. subscribe_webhook в режиме polling сбрасывает webhook вместо setWebhook
    calls: list[tuple[str, dict]] = []

    class _MockPollApi(_FakeTgApi):
        def __init__(self) -> None:
            super().__init__()
            self.token = tok
            self._updates: list[dict] = []

        def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
            calls.append(("deleteWebhook", {"drop_pending_updates": drop_pending_updates}))
            return True

        def set_webhook(self, url: str, *, secret_token: str = "") -> bool:
            calls.append(("setWebhook", {"url": url}))
            return True

        def get_updates(self, *, offset=None, timeout=20, limit=50, allowed_updates=None):
            calls.append(("getUpdates", {"offset": offset, "timeout": timeout}))
            return list(self._updates)

    mock_api = _MockPollApi()
    bot = TelegramBot(api=mock_api)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(tg_bot_mod, "TELEGRAM_BOT_TOKEN", tok)
    bot.subscribe_webhook()
    assert calls == [("deleteWebhook", {"drop_pending_updates": False})]

    # 4. poll_once доставляет апдейт /start и сдвигает offset даже при ошибке в другом апдейте
    tg_uid = "912345699"
    try:
        mock_api._updates = [
            {
                "update_id": 100,
                "message": {
                    "chat": {"id": int(tg_uid), "type": "private"},
                    "from": {"id": int(tg_uid), "first_name": "Олег"},
                    "text": "/start",
                },
            },
            {
                "update_id": 101,
                "message": None,
            },
        ]
        next_off = bot.poll_once(offset=None, timeout=5)
        assert next_off == 102
        assert any("песню" in m["text"].lower() for m in mock_api.sent)
        assert bot.poll_once(offset=next_off, timeout=5) == 102
    finally:
        _cleanup_user(tg_uid=tg_uid)

    # 5. telegram_alert тоже использует TELEGRAM_PROXY
    alert_calls: list[dict] = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"ok": True}

    def _fake_alert_post(url, json=None, timeout=None, proxies=None):
        alert_calls.append({"url": url, "proxies": proxies, "json": json})
        return _Resp()

    monkeypatch.setattr(alert_mod, "TELEGRAM_ALERT_BOT_TOKEN", tok)
    monkeypatch.setattr(alert_mod, "TELEGRAM_ALERT_CHAT_ID", "555111")
    monkeypatch.setattr(alert_mod.requests, "post", _fake_alert_post)
    assert alert_mod.send_alert("test alert") is True
    assert alert_calls[0]["proxies"] == {
        "http": "http://127.0.0.1:18888",
        "https": "http://127.0.0.1:18888",
    }

    # 6. verify_wait_token устойчив к символу '_' внутри base64-подписи
    svc = MessengerService()
    saw_underscore_sig = False
    for _ in range(120):
        uid_sample = str(uuid.uuid4())
        tok_sample = svc.make_wait_token(uid_sample)
        assert svc.verify_wait_token(f"w_{tok_sample}") == uid_sample
        if "_" in tok_sample[-11:]:
            saw_underscore_sig = True
    assert saw_underscore_sig


def test_telegram_local_step_photo_uploads_bytes_and_caches_file_id(monkeypatch) -> None:
    import backend.services.telegram_api as tg_api_mod

    with tg_api_mod._PHOTO_CACHE_LOCK:
        tg_api_mod._PHOTO_CACHE.clear()

    tok = "555666777:AAFakePhotoTokenABC"
    api = TelegramApi(tok)
    calls: list[dict] = []
    fid_state = {"stale_once": False}

    class _Resp:
        def __init__(self, status_code: int, body: dict) -> None:
            self.status_code = status_code
            self._body = body
            self.text = ""

        def json(self):
            return self._body

    def _fake_post(url, json=None, data=None, files=None, timeout=None):
        calls.append({"url": url, "json": json, "data": data, "files": files})
        if json and json.get("photo") == "cached_fid_old" and not fid_state["stale_once"]:
            fid_state["stale_once"] = True
            return _Resp(400, {"ok": False, "error_code": 400, "description": "Bad Request: wrong file identifier"})
        if files:
            return _Resp(
                200,
                {"ok": True, "result": {"message_id": 10, "photo": [{"file_id": "cached_fid_new"}]}},
            )
        return _Resp(200, {"ok": True, "result": {"message_id": 11}})

    monkeypatch.setattr(api._http, "post", _fake_post)

    # 1. Первый вызов для /assets/max-cover.jpg загружает файл через multipart (не URL) и кэширует file_id
    r1 = api.send_photo(
        7001,
        "https://sozdaipesnu.ru/assets/max-cover.jpg",
        caption="Привет!",
        buttons=[[{"type": "callback", "text": "Да", "payload": "accept"}]],
    )
    assert r1["message"]["body"]["mid"] == "7001:10"
    assert calls[0]["files"] is not None
    assert "photo" in calls[0]["files"]
    assert calls[0]["files"]["photo"][0] == "max-cover.jpg"
    assert calls[0]["data"]["caption"] == "Привет!"

    # 2. Повторный вызов использует закэшированный file_id без повторного чтения/загрузки байтов
    calls.clear()
    r2 = api.send_photo(7002, "https://sozdaipesnu.ru/assets/max-cover.jpg", caption="Шаг 2")
    assert r2["message"]["body"]["mid"] == "7002:11"
    assert calls[0]["files"] is None
    assert calls[0]["json"]["photo"] == "cached_fid_new"

    # 3. При устаревшем file_id кэш сбрасывается и файл загружается заново
    with tg_api_mod._PHOTO_CACHE_LOCK:
        for k in list(tg_api_mod._PHOTO_CACHE):
            tg_api_mod._PHOTO_CACHE[k] = "cached_fid_old"
    calls.clear()
    r3 = api.send_photo(7003, "https://sozdaipesnu.ru/assets/max-cover.jpg", caption="Шаг 3")
    assert r3["message"]["body"]["mid"] == "7003:10"
    assert len(calls) == 2
    assert calls[0]["json"]["photo"] == "cached_fid_old"
    assert calls[1]["files"] is not None

    # 4. Path traversal за пределы assets/ отклоняется безопасно
    assert tg_api_mod._resolve_local_asset("https://sozdaipesnu.ru/assets/../app.py") is None
    assert tg_api_mod._resolve_local_asset("https://evil.example/assets/max-cover.jpg") is None
