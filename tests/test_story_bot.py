"""Интеграционные тесты MAX-бота сказок по фото, оплаты, дожимов, PDF и Детского уголка."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend import app as app_mod
from backend.database.db import get_connection, init_db
from backend.services import payment_service as pay_mod
from backend.services import story_max_bot as smb_mod
from backend.services import story_service as ss_mod
from backend.services.rate_limit import limiter
from backend.services.story_max_bot import StoryMaxBot, story_webhook_secret
from backend.services.story_service import StoryService
from backend.worker import process_due_story_jobs


def _png_bytes(width: int = 420, height: int = 420, color: tuple[int, int, int] = (50, 110, 185)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(im)
    for x in range(0, width, 16):
        draw.rectangle([x, 12, x + 8, height - 12], fill=((color[0] + x) % 255, (color[1] + x) % 255, 160))
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class FakeStoryMaxApi:
    def __init__(self, sample_photo: bytes | None = None) -> None:
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.callbacks: list[str] = []
        self.uploaded_images: int = 0
        self.uploaded_files: list[tuple[str, bytes]] = []
        self._sample_photo = sample_photo or _png_bytes()

    def configured(self) -> bool:
        return True

    def answer_callback(self, cb_id: str, *, notification: str = "") -> bool:
        self.callbacks.append(cb_id)
        return True

    def upload_image(self, path: Path) -> dict | None:
        if not path.is_file():
            return None
        self.uploaded_images += 1
        return {"token": f"img_{self.uploaded_images}"}

    def upload_image_bytes(self, filename: str, data: bytes, content_type: str = "image/jpeg") -> dict | None:
        self.uploaded_images += 1
        return {"token": f"imgb_{self.uploaded_images}"}

    def upload_file_bytes(self, filename: str, data: bytes, content_type: str = "application/pdf") -> dict | None:
        self.uploaded_files.append((filename, data))
        return {"token": f"file_{len(self.uploaded_files)}"}

    def download_attachment(self, url: str, *, max_bytes: int = 16 * 1024 * 1024) -> bytes | None:
        return self._sample_photo if url.startswith("http") else None

    def send_message(
        self,
        *,
        user_id,
        text: str,
        buttons=None,
        image_url=None,
        image_payload=None,
        file_payload=None,
        format=None,
    ) -> dict:
        mid = f"sm_{len(self.sent) + 1}"
        self.sent.append(
            {
                "user_id": str(user_id),
                "text": text,
                "buttons": buttons or [],
                "image_payload": image_payload,
                "file_payload": file_payload,
                "mid": mid,
            }
        )
        return {"message": {"body": {"mid": mid}}}

    def edit_message(self, message_id: str, *, text: str, buttons=None, format=None) -> dict:
        self.edited.append({"mid": message_id, "text": text})
        return {"message": {"body": {"mid": message_id}}}

    def send_file(self, *, user_id, text: str, file_payload: dict, buttons=None, format=None) -> dict:
        return self.send_message(user_id=user_id, text=text, buttons=buttons, file_payload=file_payload, format=format)


class FakeStoryImages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate_image(
        self,
        *,
        prompt: str,
        reference_paths=None,
        aspect_ratio: str = "1:1",
        resolution: str = "1K",
        idempotency_prefix: str = "story",
    ) -> tuple[bytes, str]:
        idx = len(self.calls) + 1
        self.calls.append(
            {
                "prompt": prompt,
                "refs": [str(p) for p in (reference_paths or [])],
                "prefix": idempotency_prefix,
            }
        )
        return _png_bytes(512, 512, (40 + idx * 10, 90 + idx * 8, 175)), "souz:gpt-image-2.5"


class FakeWriter:
    def draft_story(
        self,
        *,
        hero_name: str,
        age_id: str,
        theme_id: str,
        plot_id: str,
        style_id: str,
        facts: str = "",
        custom_idea: str = "",
        seed_title: str = "",
    ):
        from backend.services.story_writer import StoryPlan

        return StoryPlan(
            title=seed_title or f"{hero_name} и Звёздный Фонарик",
            moral="Доброта зажигает самые яркие звёзды.",
            hero_visual="child in cozy winter coat holding golden lantern",
            cover_scene_prompt="enchanted winter pine forest",
            pages=[
                {
                    "scene_title": f"Глава {i}",
                    "text": f"{hero_name} шагает вперёд в сказочной сцене номер {i}.",
                    "illustration_prompt": f"Magical scene {i} with {hero_name}",
                }
                for i in range(1, 11)
            ],
        )


def _uid() -> int:
    return 800000000 + (uuid.uuid4().int % 90000000)


def _cb_upd(uid: int, payload: str) -> dict:
    return {
        "update_type": "message_callback",
        "callback": {
            "callback_id": f"cb_{uuid.uuid4().hex[:8]}",
            "payload": payload,
            "user": {"user_id": uid, "name": "Мама Ани"},
        },
    }


def _text_upd(uid: int, text: str) -> dict:
    return {
        "update_type": "message_created",
        "message": {
            "sender": {"user_id": uid, "name": "Мама Ани"},
            "body": {"mid": f"m_{uuid.uuid4().hex[:8]}", "text": text},
        },
    }


def _photo_upd(uid: int, url: str = "https://cdn.max.example/child.jpg") -> dict:
    return {
        "update_type": "message_created",
        "message": {
            "sender": {"user_id": uid, "name": "Мама Ани"},
            "body": {
                "mid": f"m_{uuid.uuid4().hex[:8]}",
                "text": "",
                "attachments": [{"type": "image", "payload": {"url": url}}],
            },
        },
    }


def _cleanup_story_uid(uid: int) -> None:
    with get_connection() as conn:
        contact = conn.execute(
            "SELECT id FROM story_contacts WHERE max_user_id = ?",
            (str(uid),),
        ).fetchone()
        if contact:
            cid = contact["id"]
            conn.execute("DELETE FROM story_books WHERE contact_id = ?", (cid,))
            conn.execute("DELETE FROM payment_orders WHERE user_id = ?", (f"story:{cid}",))
            conn.execute("DELETE FROM story_contacts WHERE id = ?", (cid,))


def test_full_storybook_funnel_rerolls_nudges_payment_and_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    uid = _uid()
    api = FakeStoryMaxApi()
    svc = StoryService(writer=FakeWriter(), image_engine=FakeStoryImages())
    bot = StoryMaxBot(api=api, story=svc)

    try:
        # 1. Start -> Welcome -> Quiz steps
        bot.handle_update({"update_type": "bot_started", "user": {"user_id": uid, "name": "Мама Ани"}})
        assert "главный герой — ваш ребёнок" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "new_story"))
        assert "Как зовут героя?" in api.sent[-1]["text"]

        bot.handle_update(_text_upd(uid, "Ариша"))
        assert "Сколько лет герою?" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "age:4_6"))
        assert "стиль иллюстраций" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "style:watercolor"))
        assert "тему сказки" in api.sent[-1]["text"]

        # Тест кнопки «Назад» и своей темы
        bot.handle_update(_cb_upd(uid, "theme:custom"))
        assert "идею своей сказки" in api.sent[-1]["text"]
        bot.handle_update(_cb_upd(uid, "back:theme"))
        assert "тему сказки" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "theme:new_year"))
        assert "выберите сюжет" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "plot:ny_toys"))
        assert "Детали о герое" in api.sent[-1]["text"]

        bot.handle_update(_text_upd(uid, "любит рыжего котёнка"))
        assert "152-ФЗ" in api.sent[-1]["text"]

        # Фото до согласия не принимается
        bot.handle_update(_photo_upd(uid))
        assert "Согласие перед загрузкой фото" in api.sent[-1]["text"]

        # Согласие + загрузка фото -> бесплатная обложка 399 ₽
        bot.handle_update(_cb_upd(uid, "consent:accept"))
        assert "Пришлите фото героя" in api.sent[-1]["text"]

        bot.handle_update(_photo_upd(uid))
        offer_msg = api.sent[-1]
        assert "Ариша и Звёздный Фонарик" in offer_msg["text"]
        assert offer_msg["image_payload"] is not None
        assert "399 ₽" in offer_msg["buttons"][0][0]["text"]

        contact = svc.get_or_create_contact(max_user_id=uid)
        book_id = contact["active_book_id"]
        book = svc.get_book(book_id)
        assert book and Path(book["photo_path"]).is_file()
        assert Path(book["cover_path"]).is_file()

        # 2. Максимум 2 перерисовки обложки
        bot.handle_update(_cb_upd(uid, f"reroll:{book_id}"))
        bot.handle_update(_cb_upd(uid, f"reroll:{book_id}"))
        assert svc.get_book(book_id)["rerolls_used"] == 2
        bot.handle_update(_cb_upd(uid, f"reroll:{book_id}"))
        assert "до 2 перерисовок" in api.sent[-1]["text"]

        # 3. Защита от подмены скидки до времени дожима
        assert svc.eligible_package_for_book(svc.get_book(book_id), "story_249") == "story_399"

        # 4. Дожимы +1ч (299 ₽) и +24ч (249 ₽)
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET next_nudge_at = ? WHERE id = ?", (past, book_id))
        assert bot.process_due_nudges() == 1
        assert "299 ₽" in api.sent[-1]["text"]
        assert svc.get_book(book_id)["nudge_stage"] == 1

        with get_connection() as conn:
            conn.execute("UPDATE story_books SET next_nudge_at = ? WHERE id = ?", (past, book_id))
        assert bot.process_due_nudges() == 1
        assert "249 ₽" in api.sent[-1]["text"]
        assert svc.get_book(book_id)["nudge_stage"] == 2
        assert bot.process_due_nudges() == 0

        # 5. Покупка + идемпотентный webhook GetPlatinum
        bot.handle_update(_cb_upd(uid, f"buy:story_249:{book_id}"))
        book = svc.get_book(book_id)
        order_id = book["order_id"]
        assert book["price_rub"] == 249
        assert order_id

        monkeypatch.setattr(pay_mod, "GETPLATINUM_API_KEY", "test-gp-key")
        monkeypatch.setattr(smb_mod, "MaxApi", lambda *a, **kw: api)
        client = TestClient(app_mod.app)
        gp_body = json.dumps({"dealId": order_id, "isSuccess": True, "paymentId": "gp_story_1"}).encode("utf-8")
        sig = hmac.new(b"test-gp-key", gp_body, hashlib.sha256).hexdigest().upper()

        r1 = client.post(
            "/api/payment/webhook/getplatinum",
            content=gp_body,
            headers={"content-type": "application/json", "x-checksum": sig},
        )
        assert r1.status_code == 200
        assert r1.json()["kind"] == "story"
        assert svc.get_book(book_id)["status"] == "queued"
        assert "Оплата получена" in api.sent[-1]["text"]

        # Повторный webhook не дублирует задачу
        sent_before = len(api.sent)
        r2 = client.post(
            "/api/payment/webhook/getplatinum",
            content=gp_body,
            headers={"content-type": "application/json", "x-checksum": sig},
        )
        assert r2.status_code == 200
        assert r2.json()["already_paid"] is True
        assert len(api.sent) == sent_before

        # 6. Фоновая генерация 10 сцен -> удаление фото ребёнка (152-ФЗ) -> схема 3 форматов
        orig_photo = Path(book["photo_path"])
        claimed = process_due_story_jobs(story_service=svc, story_bot=bot, sync=True)
        assert claimed == 1
        done_book = svc.get_book(book_id)
        assert done_book["status"] == "done"
        assert done_book["photo_path"] == ""
        assert not orig_photo.exists()
        assert len(json.loads(done_book["pages_json"])) == 10
        assert "полностью готова" in api.sent[-1]["text"]

        # 7. Скачивание всех 3 форматов PDF
        for fmt_id in ("a4_portrait", "a4_landscape", "square_21"):
            bot.handle_update(_cb_upd(uid, f"pdf:{fmt_id}:{book_id}"))
            fname, pdf_bytes = api.uploaded_files[-1]
            assert fmt_id in fname
            assert pdf_bytes.startswith(b"%PDF-")
            assert api.sent[-1]["file_payload"] is not None
    finally:
        _cleanup_story_uid(uid)


def test_webhook_security_temp_ref_and_site_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_db()
    monkeypatch.setattr(app_mod, "STORY_MAX_BOT_TOKEN", "story-test-token")
    monkeypatch.setattr(smb_mod, "STORY_MAX_BOT_TOKEN", "story-test-token")
    client = TestClient(app_mod.app)

    # Неверный секрет webhook сказочного бота
    bad = client.post("/api/webhooks/max-story", json={"update_type": "bot_started"})
    assert bad.status_code == 403

    uid = _uid()
    fake_api = FakeStoryMaxApi()
    monkeypatch.setattr(app_mod, "story_max_bot", StoryMaxBot(api=fake_api))
    try:
        good = client.post(
            "/api/webhooks/max-story",
            json={"update_type": "bot_started", "user": {"user_id": uid, "name": "Папа"}},
            headers={"x-max-bot-api-secret": story_webhook_secret()},
        )
        assert good.status_code == 200
        assert fake_api.sent and "Создадим сказку" in fake_api.sent[-1]["text"]
    finally:
        _cleanup_story_uid(uid)

    # Временный референс 152-ФЗ (используется только для Kie и удаляется)
    ref_img = tmp_path / "ref.png"
    ref_img.write_bytes(_png_bytes(128, 128))
    tok = f"tok_{uuid.uuid4().hex}"
    future = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO story_temp_refs (token, file_path, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (tok, str(ref_img), future, future),
        )
    try:
        resp_ok = client.get(f"/api/story-ref/{tok}")
        assert resp_ok.status_code == 200
        assert resp_ok.headers.get("cache-control") == "no-store"
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM story_temp_refs WHERE token = ?", (tok,))
    assert client.get(f"/api/story-ref/{tok}").status_code == 404

    # Страница /story-paid и Детский уголок на главной + ассеты
    paid_html = client.get("/story-paid").text
    assert "Сказка уже рисуется!" in paid_html
    assert "https://max.ru/" in paid_html

    home_html = client.get("/").text
    assert 'id="kidsCornerSection"' in home_html
    assert 'id="kidsLullabyPresetBtn"' in home_html
    assert "https://max.ru/id720401732483_1_bot" in home_html
    assert "/assets/story-welcome.jpg" in home_html

    assert client.get("/assets/story-welcome.jpg").status_code == 200
    assert client.get("/assets/story-avatar.jpg").status_code == 200

    # Кросс-промо из песенного MAX-бота когда песня «ребёнку»
    from backend.services.max_bot import MaxBot
    from backend.services.messenger_service import MessengerService

    monkeypatch.setattr("backend.services.max_bot.STORY_MAX_BOT_USERNAME", "id720401732483_1_bot")
    song_api = FakeStoryMaxApi()
    song_bot = MaxBot(api=song_api, messenger=MessengerService())
    song_bot._send_studio(
        {
            "id": "c_child",
            "max_user_id": "999999111",
            "user_id": "u_child",
            "segment": "gift",
            "brief_whom": "ребёнку",
            "brief_mood": "день рождения",
            "brief_detail": "мишка",
            "brief_genre": "Поп",
            "brief_sound": "теплый",
            "brief_voice": "женский",
        }
    )
    flat_urls = [b.get("url") for row in song_api.sent[-1]["buttons"] for b in row if b.get("url")]
    assert "https://max.ru/id720401732483_1_bot" in flat_urls


def test_bot_support_roundtrip_and_clay_style_and_consents(monkeypatch):
    from backend import settings
    from backend.services import admin_service as admin_mod
    from backend.services import helper_desk
    from backend.services.story_writer import build_cover_prompt
    from backend.services.max_bot import MaxBot
    from backend.services.messenger_service import MessengerService

    # 1. Пластилиновый стиль усилен и для героя, и для фона
    cover_p = build_cover_prompt(
        hero_name="Миша",
        age_label="4–6 лет",
        style_id="clay",
        theme_id="new_year",
        plot_title="Звёздный фонарик",
        facts="",
    )
    assert "plasticine claymation" in cover_p
    assert "never as a raw photo cutout" in cover_p

    # 2. Юрссылки в FAQ сказка-бота содержат ?bot=story
    api = FakeStoryMaxApi()
    svc = StoryService()
    bot = StoryMaxBot(api=api, story=svc)
    uid = "900011223"
    bot.handle_update(_cb_upd(uid, "faq"))
    faq_urls = [b.get("url") for row in api.sent[-1]["buttons"] for b in row if b.get("url")]
    assert any("/legal/privacy?bot=story" in u for u in faq_urls)
    assert any("/legal/consent?bot=story" in u for u in faq_urls)

    # 3. Встроенная поддержка в боте сказок: шаг анкеты сохраняется, AI + владелец отвечают
    owner_notes = []
    bot_pushes = []
    monkeypatch.setattr(
        helper_desk,
        "deliver_owner",
        lambda text, buttons=None: owner_notes.append({"text": text, "buttons": buttons or []}),
    )
    monkeypatch.setattr(
        helper_desk,
        "deliver_to_bot_user",
        lambda source_bot, target_uid, text, buttons=None: bot_pushes.append(
            {"bot": source_bot, "uid": target_uid, "text": text, "buttons": buttons or []}
        ),
    )
    from backend.services.consultant import ConsultantService

    monkeypatch.setattr(
        ConsultantService,
        "reply",
        lambda self, msg, context="", brief="", history=None: "ИИ: книга печатается в A4, A5 и квадрате.",
    )
    prev_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = "777000111"
    try:
        bot.handle_update(_cb_upd(uid, "new_story"))
        bot.handle_update(_text_upd(uid, "Миша"))
        bot.handle_update(_cb_upd(uid, "support:ask"))
        assert "поддержка" in api.sent[-1]["text"].lower()
        bot.handle_update(_text_upd(uid, "Какой формат выбрать для печати?"))
        assert "ИИ: книга печатается" in api.sent[-1]["text"]
        assert "support@sozdaipesnu.ru" in api.sent[-1]["text"]
        assert owner_notes and "сказок" in owner_notes[-1]["text"]
        take_payload = owner_notes[-1]["buttons"][0][0]["payload"]
        cid = take_payload.split(":", 2)[2]

        # Владелец отвечает через SongMaxBot/StoryMaxBot -> сообщение уходит пользователю в бота сказок
        helper_desk.arm("777000111", cid)
        helper_desk.remember_draft("777000111", "Берите A4, лучше всего для подарка!")
        res_msg = helper_desk.send_draft("777000111", cid)
        assert "чат MAX" in res_msg
        assert bot_pushes and bot_pushes[-1]["bot"] == "story"
        assert "Берите A4" in bot_pushes[-1]["text"]

        # Возврат к прерванному шагу анкеты (этап возраста)
        bot.handle_update(_cb_upd(uid, "support:exit"))
        assert "Сколько лет герою" in api.sent[-1]["text"]

        # 4. Проверка поддержки в песенном MAX-боте
        song_api = FakeStoryMaxApi()
        song_bot = MaxBot(api=song_api, messenger=MessengerService())
        song_uid = "900011224"
        song_bot.handle_update(_cb_upd(song_uid, "accept"))
        song_bot.handle_update(_cb_upd(song_uid, "support:ask"))
        song_bot.handle_update(
            {
                "update_type": "message_created",
                "chat_id": int(song_uid),
                "message": {"sender": {"user_id": int(song_uid), "is_bot": False}, "body": {"text": "Сколько идёт генерация?"}},
            }
        )
        assert "ИИ: книга" in song_api.sent[-1]["text"]
        song_bot.handle_update(_cb_upd(song_uid, "support:exit"))
        assert "кого" in song_api.sent[-1]["text"].lower()

        # 5. Согласие сказка-бота фиксируется и видно через AdminService.list_consents()
        c_story = svc.get_or_create_contact(max_user_id=uid, name="Мама Миши")
        svc.grant_consent(c_story["id"])
        adm = admin_mod.AdminService()
        consents = adm.list_consents(q=uid)
        assert any(item["source"] == "max_story_bot" and uid in item["contact"] for item in consents)
    finally:
        settings.ADMIN_MAX_USER_ID = prev_owner
        helper_desk.clear_pending("777000111")
        with get_connection() as conn:
            conn.execute("DELETE FROM story_contacts WHERE max_user_id = ?", (uid,))
            conn.execute("DELETE FROM messenger_contacts WHERE max_user_id = ?", (song_uid,))
            conn.execute(
                "DELETE FROM helper_lines WHERE conversation_id IN (SELECT id FROM helper_chats WHERE reply_max_user_id IN (?, ?))",
                (uid, song_uid),
            )
            conn.execute("DELETE FROM helper_chats WHERE reply_max_user_id IN (?, ?)", (uid, song_uid))
