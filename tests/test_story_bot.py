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
                "aspect_ratio": aspect_ratio,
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
        gender: str = "",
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
        assert "Кто главный герой" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, "gender:girl"))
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
        assert "родственников" in api.sent[-1]["text"]

        bot.handle_update(_text_upd(uid, "любит рыжего котёнка"))
        assert "Согласие перед загрузкой фото" in api.sent[-1]["text"]
        assert "удаляется автоматически" in api.sent[-1]["text"]

        # Фото до согласия не принимается
        bot.handle_update(_photo_upd(uid))
        assert "Согласие перед загрузкой фото" in api.sent[-1]["text"]

        # Согласие + загрузка фото -> бесплатная обложка 399 ₽
        bot.handle_update(_cb_upd(uid, "consent:accept"))
        assert "1 фото главного героя" in api.sent[-1]["text"]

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
            pdf_payloads = [b.get("payload") for row in api.sent[-1]["buttons"] for b in row if b.get("payload")]
            assert "menu" in pdf_payloads
            assert "new_story" in pdf_payloads
            assert f"open_book:{book_id}" in pdf_payloads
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
        bot.handle_update(_cb_upd(uid, "gender:boy"))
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


def test_v232_illustrator_pdf_retry_styles_and_admin_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import settings
    from backend.services.bot_support import SUPPORT_PROMPT_TEXT
    from backend.services.max_api import MaxApi
    from backend.services.story_catalog import STORY_STYLES, get_plot, get_style
    from backend.services.story_pdf_builder import render_format_guide_image
    from backend.services.story_writer import (
        StoryPlan,
        StoryWriter,
        build_page_illustration_prompt,
    )

    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(app_mod, "STORY_MAX_BOT_TOKEN", "story-test-token")
    monkeypatch.setattr(ss_mod, "STORY_MAX_BOT_TOKEN", "story-test-token")

    # 1. Разделение пластилина и фетра + 10-й стиль + заголовок ty_lullaby + текст поддержки без «возврата»
    assert len(STORY_STYLES) == 10
    assert "ZERO felt" in get_style("clay").prompt_rule
    assert "needle-felted" in get_style("felt").prompt_rule
    assert "linen" in get_style("felt").prompt_rule and "gold" in get_style("felt").prompt_rule
    assert get_style("paper_cut").label == "✂️ Бумажная диорама"
    assert "shadowbox diorama" in get_style("paper_cut").prompt_rule
    assert get_plot("toys", "ty_lullaby").title == "Тайна сладкого сна"
    assert "возврат" not in SUPPORT_PROMPT_TEXT.lower()
    assert "сотрудничеств" in SUPPORT_PROMPT_TEXT.lower()

    # Проверка ширины макета 3 форматов
    guide_bytes = render_format_guide_image()
    assert guide_bytes.startswith(b"\xff\xd8")

    # 2. Художник-иллюстратор direct_illustrations + жёсткое разделение 2 референсов (без комнаты с обложки)
    prompts_10 = [
        {"page": i, "illustration_prompt": f"Outdoor scene #{i} in enchanted snowy forest, different camera angle #{i}"}
        for i in range(1, 11)
    ]

    class _MockLlm:
        def complete(self, system: str, user_msg: str, max_tokens: int = 2000, temperature: float = 0.7) -> str:
            return json.dumps(
                {
                    "cast_lock": "girl in cream knitted sweater with ginger cat Busya and husky Buran",
                    "pages": prompts_10,
                },
                ensure_ascii=False,
            )

    sw = StoryWriter(llm=_MockLlm())
    raw_plan = StoryPlan(
        title="Ариша: Как игрушки нашли свет",
        moral="Дружба сильнее темноты.",
        hero_visual="cream sweater",
        cover_scene_prompt="cozy bedroom at night",
        pages=[{"scene_title": f"Глава {i}", "text": f"Сцена {i}", "illustration_prompt": "bedroom"} for i in range(1, 11)],
    )
    directed = sw.direct_illustrations(
        raw_plan,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="toys",
        style_id="clay",
        facts="кошка Буся и хаски Буран",
    )
    assert "Busya" in directed.cast_lock and "Buran" in directed.cast_lock
    assert len(directed.pages) == 10
    assert "Outdoor scene #4" in directed.pages[3]["illustration_prompt"]

    page_prompt = build_page_illustration_prompt(
        scene_prompt=directed.pages[3]["illustration_prompt"],
        hero_visual=directed.hero_visual,
        style_id="clay",
        age_label="4–6 лет",
        page_num=4,
        cast_lock=directed.cast_lock,
        has_cover_ref=True,
    )
    assert "ANTI-TEXT REFERENCE LOCK" in page_prompt
    assert "COMPLETELY IGNORE AND REPLACE the cover room/backdrop" in page_prompt
    assert "LEFT ~42%" in page_prompt
    assert "Busya" in page_prompt

    # 3. MaxApi.send_file retry при 400 attachment.not.ready -> 200 OK
    calls = {"n": 0}
    real_max = MaxApi("tok-123")

    def _fake_call(method: str, path: str, *, params=None, json_body=None, timeout: int = 20):
        calls["n"] += 1
        if calls["n"] == 1:
            return 400, {"code": "attachment.not.ready", "message": "file processing"}
        return 200, {"message": {"body": {"mid": "mid_retry_ok"}}}

    monkeypatch.setattr(real_max, "_call", _fake_call)
    monkeypatch.setattr("backend.services.max_api.time.sleep", lambda _s: None)
    ok_res = real_max.send_file(user_id=12345, text="PDF", file_payload={"token": "f1"})
    assert calls["n"] == 2
    assert ok_res == {"message": {"body": {"mid": "mid_retry_ok"}}}

    # 4. Бесплатный тест только для ADMIN_MAX_USER_ID + cover_clean.jpg + подписанная ссылка скачивания PDF
    uid = _uid()
    other_uid = _uid()
    fake_images = FakeStoryImages()
    svc = StoryService(writer=FakeWriter(), image_engine=fake_images)
    api = FakeStoryMaxApi()
    bot = StoryMaxBot(api=api, story=svc)
    prev_owner = settings.ADMIN_MAX_USER_ID
    settings.ADMIN_MAX_USER_ID = str(uid)
    monkeypatch.setattr(app_mod, "story_max_bot", bot)
    try:
        # Чужой не может нажать admin_free_test и не видит кнопку
        c_other = svc.get_or_create_contact(max_user_id=other_uid, name="Чужой")
        svc.grant_consent(c_other["id"])
        svc.update_contact(
            c_other["id"],
            draft_patch={
                "hero_name": "Иван",
                "age_id": "4_6",
                "style_id": "clay",
                "theme_id": "toys",
                "plot_id": "ty_lullaby",
            },
        )
        b_other = svc.create_free_cover(contact=svc.get_contact_by_id(c_other["id"]), photo_bytes=_png_bytes())
        bot._send_cover_offer(svc.get_contact_by_id(c_other["id"]), b_other)
        other_btns = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert not any("Бесплатный тест" in t for t in other_btns)
        bot.handle_update(_cb_upd(other_uid, f"admin_free_test:{b_other['id']}"))
        assert svc.get_book(b_other["id"])["status"] == "cover_ready"

        # Владелец видит кнопку и запускает бесплатный тест
        c_own = svc.get_or_create_contact(max_user_id=uid, name="Владелец")
        svc.grant_consent(c_own["id"])
        svc.update_contact(
            c_own["id"],
            draft_patch={
                "hero_name": "Ариша",
                "age_id": "4_6",
                "style_id": "clay",
                "theme_id": "toys",
                "plot_id": "ty_lullaby",
                "facts": "кошка Буся и хаски Буран",
            },
        )
        b_own = svc.create_free_cover(contact=svc.get_contact_by_id(c_own["id"]), photo_bytes=_png_bytes())
        book_id = b_own["id"]
        assert (tmp_path / "storybooks" / book_id / "cover.jpg").is_file()
        cov_call = next(c for c in fake_images.calls if c["prefix"] == f"cov-{book_id}")
        assert cov_call["aspect_ratio"] == "3:4"

        bot._send_cover_offer(svc.get_contact_by_id(c_own["id"]), b_own)
        own_btns = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert any("Бесплатный тест" in t for t in own_btns)

        bot.handle_update(_cb_upd(uid, f"admin_free_test:{book_id}"))
        assert svc.get_book(book_id)["status"] == "queued"

        claimed = process_due_story_jobs(story_service=svc, story_bot=bot, sync=True)
        assert claimed == 1
        assert svc.get_book(book_id)["status"] == "done"
        # Страницы получают оба референса: hero_orig.jpg (лицо) + cover.jpg (наряд и стиль обложки без переноса текста) в формате 3:2
        page_calls = [c for c in fake_images.calls if c["prefix"].startswith(f"pg-{book_id}-")]
        assert len(page_calls) == 10
        assert all(
            len(c["refs"]) == 2
            and c["refs"][0].endswith("hero_orig.jpg")
            and c["refs"][-1].endswith("cover.jpg")
            and c["aspect_ratio"] == "3:2"
            for c in page_calls
        )

        # Fallback: если send_file вернул None -> приходит кнопка с подписанной ссылкой /api/story-pdf/... и меню
        monkeypatch.setattr(api, "send_file", lambda **_kw: None)
        bot.handle_update(_cb_upd(uid, f"pdf:a4_portrait:{book_id}"))
        all_urls = [b.get("url") for row in api.sent[-1]["buttons"] for b in row if b.get("url")]
        dl_urls = [u for u in all_urls if f"/api/story-pdf/{book_id}/a4_portrait?sig=" in u]
        assert len(dl_urls) == 1
        assert any(f"story_id={book_id}" in u for u in all_urls)
        fb_payloads = [b.get("payload") for row in api.sent[-1]["buttons"] for b in row if b.get("payload")]
        assert "menu" in fb_payloads and "new_story" in fb_payloads

        client = TestClient(app_mod.app)
        assert client.get(f"/api/story-pdf/{book_id}/a4_portrait?sig=bad").status_code == 403
        rel_path = "/" + dl_urls[0].split("://", 1)[1].split("/", 1)[1]
        pdf_resp = client.get(rel_path)
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers.get("content-type") == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF-")
    finally:
        settings.ADMIN_MAX_USER_ID = prev_owner
        _cleanup_story_uid(uid)
        _cleanup_story_uid(other_uid)


def test_v233_gender_critic_creative_pdf_no_crop_and_qr_preset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.services.story_catalog import get_age, get_plot
    from backend.services.story_pdf_builder import stamp_cover_title
    from backend.services.story_writer import (
        StoryPlan,
        StoryWriter,
        _clean_facts_phrase,
        _fallback_story_plan,
        _join_hero_title,
    )

    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")

    # 1. Очистка «Есть кошка...» + грамматика заголовка + объём возрастов
    assert _clean_facts_phrase("Есть кошка Буся и Хаски Буран") == "кошка Буся и Хаски Буран"
    assert _join_hero_title("Ариша", "Как игрушки искали сон") == "Ариша: Как игрушки искали сон"
    assert get_age("4_6").min_words >= 60

    # 2. Fallback сказка строго учитывает пол (женский род без «выглянул») и достаточную длину сцен
    fb = _fallback_story_plan(
        hero_name="Ариша",
        gender="girl",
        theme_world="уютная детская",
        plot=get_plot("toys", "ty_lullaby"),
        facts="Есть кошка Буся и Хаски Буран",
        seed_title="",
    )
    all_fb_text = " ".join(p["text"] for p in fb.pages)
    assert "выглянула" in all_fb_text
    assert "выглянул " not in all_fb_text
    assert "вернулась" in all_fb_text
    assert "вернулся" not in all_fb_text
    assert "любил Есть" not in all_fb_text
    assert all(len(p["text"].split()) >= 50 for p in fb.pages)

    # 3. StoryWriter: вызывает complete_creative + MODEL_PRO, критик исправляет текст, композитор готовит бриф песни
    called_creative: list[int] = []
    called_tech_models: list[str] = []

    class _MultiAgentMockLlm:
        MODEL_PRO = "yandexgpt"
        MODEL_LITE = "yandexgpt-lite"

        def complete_creative(self, system: str, user_msg: str, max_tokens: int = 4400, temperature: float = 0.8):
            called_creative.append(max_tokens)
            if "критик" in system.lower():
                return json.dumps(
                    {
                        "title": "Ариша: Тайна сладкого сна",
                        "moral": "Доброта и забота согревают весь дом.",
                        "pages": [
                            {
                                "scene_title": f"Волшебная глава {i}",
                                "text": f"Глава {i}: Ариша шла по лесной тропинке вместе с рыжей кошкой Бусей и хаски Бураном, "
                                "держа светлячка в ладошках и бережно освещая друзьям путь среди пушистых елей.",
                            }
                            for i in range(1, 11)
                        ],
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "title": "Ариша: Тайна сладкого сна",
                    "moral": "Уют рождается в сердце.",
                    "hero_visual": "girl in cream sweater with ginger cat Busya and grey husky Buran",
                    "cover_scene_prompt": "magical lantern grove",
                    "pages": [
                        {
                            "scene_title": f"Сцена {i}",
                            "text": f"Текст {i}: Ариша открыла дверь в чудо и взяла кошку Бусю с хаски Бураном.",
                            "illustration_prompt": f"Enchanted grove scene {i}",
                        }
                        for i in range(1, 11)
                    ],
                },
                ensure_ascii=False,
            )

        def complete(self, system: str, user_msg: str, max_tokens: int = 400, temperature: float = 0.7, model: str = ""):
            called_tech_models.append(model)
            if "музыкальный продюсер" in system.lower():
                return (
                    "Нежная колыбельная для девочки Ариши по сказке «Ариша: Тайна сладкого сна» "
                    "про кошку Бусю и хаски Бураном, акустическая гитара и мягкое фортепиано."
                )
            if "концепцию для обложки" in system.lower():
                return json.dumps(
                    {
                        "title": "Ариша: Тайна сладкого сна",
                        "moral": "Уют рождается в сердце.",
                        "hero_visual": "girl in cream sweater with ginger cat Busya and grey husky Buran",
                        "cover_scene_prompt": "magical lantern grove with ginger cat and grey husky",
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "cast_lock": "girl in cream sweater with ginger cat Busya and grey husky Buran",
                    "song_prompt": "Нежная колыбельная для девочки Ариши про кошку Бусю и хаски Бурана.",
                    "pages": [
                        {"page": i, "illustration_prompt": f"Wide storybook panorama #{i}, no bedroom"}
                        for i in range(1, 11)
                    ],
                },
                ensure_ascii=False,
            )

    sw = StoryWriter(llm=_MultiAgentMockLlm())
    drafted = sw.draft_story(
        hero_name="Ариша",
        gender="girl",
        age_id="4_6",
        theme_id="toys",
        plot_id="ty_lullaby",
        style_id="clay",
        facts="Есть кошка Буся и Хаски Буран",
    )
    critiqued = sw.critique_and_fix_story(
        drafted,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="toys",
        gender="girl",
        facts="Есть кошка Буся и Хаски Буран",
    )
    directed = sw.direct_illustrations(
        critiqued,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="toys",
        style_id="clay",
        gender="girl",
        facts="Есть кошка Буся и Хаски Буран",
    )
    brief = sw.build_song_brief(
        directed,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="toys",
        gender="girl",
        facts="Есть кошка Буся и Хаски Буран",
    )
    assert len(called_creative) == 2
    assert called_tech_models == ["yandexgpt", "yandexgpt"]
    assert "шла по лесной" in directed.pages[0]["text"]
    assert "Бусю" in brief and "Ариши" in brief

    # 4. stamp_cover_title вмещает длинный заголовок без потери слов
    raw_cov = _png_bytes(1024, 1024)
    stamped = stamp_cover_title(raw_cov, "Ариша и Как игрушки искали сладкий сон")
    assert stamped[:2] == b"\xff\xd8"

    # 5. Полный прогон в БД -> song_prompt сохранён -> GET /api/story-song-preset/{id} + index.html
    uid = _uid()
    svc = StoryService(writer=sw, image_engine=FakeStoryImages())
    api = FakeStoryMaxApi()
    bot = StoryMaxBot(api=api, story=svc)
    monkeypatch.setattr(app_mod, "story_max_bot", bot)
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Мама Ариши")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "clay",
                "theme_id": "toys",
                "plot_id": "ty_lullaby",
                "facts": "Есть кошка Буся и Хаски Буран",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=_png_bytes())
        book_id = book["id"]
        svc.mark_admin_test_queued(book_id)
        process_due_story_jobs(story_service=svc, story_bot=bot, sync=True)

        client = TestClient(app_mod.app)
        preset_ok = client.get(f"/api/story-song-preset/{book_id}")
        assert preset_ok.status_code == 200
        pdata = preset_ok.json()
        assert pdata["ok"] is True
        assert "Бусю" in pdata["song_prompt"]
        assert client.get("/api/story-song-preset/nonexistent123").status_code == 404

        home_html = client.get("/").text
        assert 'id="storyQrBanner"' in home_html
        assert "/api/story-song-preset/" in home_html
    finally:
        _cleanup_story_uid(uid)


def test_story_bot_highlights_free_three_formats_and_12page_qr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    uid = _uid()
    api = FakeStoryMaxApi()
    svc = StoryService(writer=FakeWriter(), image_engine=FakeStoryImages())
    bot = StoryMaxBot(api=api, story=svc)
    try:
        bot.handle_update({"update_type": "bot_started", "user": {"user_id": uid, "name": "Мама Оля"}})
        welcome_txt = api.sent[-1]["text"]
        assert "Все 3 формата PDF уже включены бесплатно" in welcome_txt
        assert "финальная QR-страница для песни" in welcome_txt

        bot.handle_update(_cb_upd(uid, "faq"))
        faq_txt = api.sent[-1]["text"]
        assert "финальная QR-страница" in faq_txt
        assert "бесплатно получаете сразу все 3 формата PDF" in faq_txt
    finally:
        _cleanup_story_uid(uid)


def test_extra_story_admin_ids_show_free_test_button(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend import settings

    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "ADMIN_MAX_USER_ID", "21477206")
    uid = _uid()
    monkeypatch.setattr(settings, "STORY_ADMIN_MAX_USER_IDS", (str(uid),))

    api = FakeStoryMaxApi()
    svc = StoryService(writer=FakeWriter(), image_engine=FakeStoryImages())
    bot = StoryMaxBot(api=api, story=svc)
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="ЗВОНКО")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "paper_cut",
                "theme_id": "new_year",
                "plot_id": "ny_toys",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=_png_bytes())
        bot._send_cover_offer(svc.get_contact_by_id(contact["id"]), book)
        flat_buttons = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert "🧪 Бесплатный тест (админ)" in flat_buttons

        bot.handle_update(_cb_upd(uid, f"admin_free_test:{book['id']}"))
        assert svc.get_book(book["id"])["status"] == "queued"
        assert "5–15 минут" in api.sent[-1]["text"]

        # Screen 3: только форматы PDF + Меню и Поддержка (без преждевременной песни/новой сказки)
        bot.notify_order_paid(svc.get_book(book["id"]))
        assert "5–15 минут" in api.sent[-1]["text"]
        bot._send_ready_formats(svc.get_contact_by_id(contact["id"]), {**svc.get_book(book["id"]), "status": "done"})
        ready_btns = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert any("Книга А4" in t for t in ready_btns)
        assert "🏠 Меню" in ready_btns and "💬 Поддержка" in ready_btns
        assert not any("Песня" in t or "Создать ещё" in t for t in ready_btns)
    finally:
        _cleanup_story_uid(uid)


def test_v241_bot_page_reroll_flow_and_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """v2.11.241: после PDF пользователь может до 2 раз заменить иллюстрацию главы через MAX-бота."""
    init_db()
    limiter.reset()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    uid = _uid()
    api = FakeStoryMaxApi()
    svc = StoryService(writer=FakeWriter(), image_engine=FakeStoryImages())
    bot = StoryMaxBot(api=api, story=svc)

    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Мама Ани")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Лена",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "watercolor",
                "theme_id": "new_year",
                "plot_id": "ny_toys",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=_png_bytes())
        book_id = book["id"]
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET status = 'queued' WHERE id = ?", (book_id,))
        svc.generate_all_pages(svc.get_book(book_id))

        # 1. При скачивании PDF предлагается кнопка замены иллюстраций (осталось 2)
        bot.handle_update(_cb_upd(uid, f"pdf:a4_portrait:{book_id}"))
        dl_btns = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert any("Заменить иллюстрацию (осталось 2)" in t for t in dl_btns)

        # 2. Меню выбора главы (Гл. 1 .. Гл. 10)
        bot.handle_update(_cb_upd(uid, f"reroll_menu:{book_id}"))
        menu_msg = api.sent[-1]
        assert "до 2" in menu_msg["text"]
        menu_payloads = [b.get("payload") for row in menu_msg["buttons"] for b in row if b.get("payload")]
        assert f"reroll_pg:{book_id}:4" in menu_payloads
        assert f"reroll_pg:{book_id}:10" in menu_payloads

        # 3. Замена главы 4 (остаётся 1) -> бот присылает картинку + кнопку скачать обновлённый PDF
        bot.handle_update(_cb_upd(uid, f"reroll_pg:{book_id}:4"))
        reroll1_msg = api.sent[-1]
        assert reroll1_msg["image_payload"] is not None
        assert "главы 4" in reroll1_msg["text"]
        assert "1 из 2" in reroll1_msg["text"]
        r1_btns = [b["text"] for row in reroll1_msg["buttons"] for b in row]
        assert "📐 Скачать обновлённый PDF" in r1_btns
        assert any("Заменить ещё одну главу (осталось 1)" in t for t in r1_btns)

        # 4. Замена главы 9 (остаётся 0) -> пересборка PDF уже не показывает кнопку замены
        bot.handle_update(_cb_upd(uid, f"reroll_pg:{book_id}:9"))
        assert "Использованы все 2 бесплатные замены" in api.sent[-1]["text"]

        bot.handle_update(_cb_upd(uid, f"pdf:a4_portrait:{book_id}"))
        dl_after = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert not any("Заменить иллюстрацию" in t for t in dl_after)

        # 5. Повторный клик после лимита 2 спокойно сообщает об исчерпании
        bot.handle_update(_cb_upd(uid, f"reroll_pg:{book_id}:2"))
        assert "использованы все 2" in api.sent[-1]["text"]
    finally:
        _cleanup_story_uid(uid)


def test_v249_bot_variant_a_landscape_status_and_cache(tmp_path: Path, monkeypatch) -> None:
    from backend import settings
    from backend.database.db import get_connection, init_db
    from backend.services import story_service as ss_mod
    from backend.services.story_max_bot import StoryMaxBot
    from backend.services.story_service import StoryService
    from backend.worker import process_due_story_jobs

    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", False)

    uid = _uid()
    imgs = FakeStoryImages()
    svc = StoryService(writer=FakeWriter(), image_engine=imgs)
    api = FakeStoryMaxApi()
    bot = StoryMaxBot(api=api, story=svc)
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="VariantA User")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "paper_cut",
                "theme_id": "new_year",
                "plot_id": "ny_lights",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=_png_bytes())
        book_id = book["id"]
        svc.mark_admin_test_queued(book_id)
        process_due_story_jobs(story_service=svc, story_bot=bot, sync=True)

        # 1. Воркер уже заранее подготовил обложки 3:2 и 1:1 — первый клик по Альбому А4 отдаёт PDF мгновенно с 0 новых картинок!
        assert svc.needs_format_cover_generation(book_id=book_id, format_id="a4_landscape") is False
        sent_before = len(api.sent)
        calls_before = len(imgs.calls)
        bot.handle_update(_cb_upd(uid, f"pdf:a4_landscape:{book_id}"))
        new_msgs = api.sent[sent_before:]
        assert any("Собираю и отправляю ваш PDF" in m["text"] for m in new_msgs)
        assert not any("Адаптирую обложку" in m["text"] for m in new_msgs)
        assert any(m.get("file_payload") for m in new_msgs)
        assert not any(str(c.get("prefix", "")).startswith("covfmt-") for c in imgs.calls[calls_before:])

        # 2. Если обложки формата и PDF ещё нет (имитация старой книги), клик адаптирует обложку 3:2 лениво по запросу
        (ss_mod._story_dir(book_id) / "cover_a4_landscape.jpg").unlink(missing_ok=True)
        (ss_mod._story_dir(book_id) / "book_a4_landscape.pdf").unlink(missing_ok=True)
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET pdf_paths_json = '{}' WHERE id = ?", (book_id,))
        assert svc.needs_format_cover_generation(book_id=book_id, format_id="a4_landscape") is True
        sent_before2 = len(api.sent)
        calls_before2 = len(imgs.calls)
        bot.handle_update(_cb_upd(uid, f"pdf:a4_landscape:{book_id}"))
        new_msgs2 = api.sent[sent_before2:]
        assert any("Адаптирую обложку под выбранный формат" in m["text"] for m in new_msgs2)
        assert any(c.get("aspect_ratio") == "3:2" and str(c.get("prefix", "")).startswith("covfmt-") for c in imgs.calls[calls_before2:])

        # 3. Защита _IN_FLIGHT_PDF: параллельный повторный клик того же формата не запускает второй рендер
        from backend.services import story_max_bot as smb_mod
        with smb_mod._SEEN_LOCK:
            smb_mod._IN_FLIGHT_PDF.add((book_id, "square_21"))
        try:
            sent_before3 = len(api.sent)
            bot.handle_update(_cb_upd(uid, f"pdf:square_21:{book_id}"))
            assert "Уже собираю и отправляю этот PDF" in api.sent[-1]["text"]
            assert len(api.sent) == sent_before3 + 1
        finally:
            with smb_mod._SEEN_LOCK:
                smb_mod._IN_FLIGHT_PDF.discard((book_id, "square_21"))
    finally:
        _cleanup_story_uid(uid)


def test_v251_bot_switch_cover_variants_before_purchase(tmp_path: Path, monkeypatch) -> None:
    from backend import settings
    from backend.database.db import init_db
    from backend.services import story_service as ss_mod
    from backend.services.story_max_bot import StoryMaxBot
    from backend.services.story_service import StoryService

    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", False)

    uid = _uid()
    imgs = FakeStoryImages()
    svc = StoryService(writer=FakeWriter(), image_engine=imgs)
    api = FakeStoryMaxApi()
    bot = StoryMaxBot(api=api, story=svc)
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="CoverPick User")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "fantasy_oil",
                "theme_id": "new_year",
                "plot_id": "ny_lights",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=_png_bytes())
        book_id = book["id"]
        v0_bytes = (ss_mod._story_dir(book_id) / "cover_v0.jpg").read_bytes()

        # При 1 варианте кнопок выбора вариантов ещё нет
        bot.handle_update(_cb_upd(uid, "menu"))
        bot._send_cover_offer(svc.get_contact_by_id(contact["id"]), svc.get_book(book_id))
        btns_single = [b["text"] for row in api.sent[-1]["buttons"] for b in row]
        assert "✨ Создать сказку — 399 ₽" in btns_single
        assert not any("Обложка 1" in t for t in btns_single)

        # Перерисовываем обложку (2 варианта) -> появляются кнопки переключения на №1 и №2
        bot.handle_update(_cb_upd(uid, f"reroll:{book_id}"))
        msg2 = api.sent[-1]
        assert "Выбрана обложка №2 из 2" in msg2["text"]
        btns2 = [b["text"] for row in msg2["buttons"] for b in row]
        assert "✨ Создать сказку (обл. №2) — 399 ₽" in btns2
        assert "🖼 Обложка 1" in btns2 and "✅ Обложка 2" in btns2
        assert (ss_mod._story_dir(book_id) / "cover.jpg").read_bytes() != v0_bytes

        # Возвращаемся к 1-й обложке через кнопку -> мгновенное переключение с 0 новых генераций
        calls_before = len(imgs.calls)
        bot.handle_update(_cb_upd(uid, f"cov_pick:{book_id}:0"))
        assert len(imgs.calls) == calls_before
        msg_back = api.sent[-1]
        assert "Выбрана обложка №1 из 2" in msg_back["text"]
        btns_back = [b["text"] for row in msg_back["buttons"] for b in row]
        assert "✨ Создать сказку (обл. №1) — 399 ₽" in btns_back
        assert "✅ Обложка 1" in btns_back and "🖼 Обложка 2" in btns_back
        assert (ss_mod._story_dir(book_id) / "cover.jpg").read_bytes() == v0_bytes
    finally:
        _cleanup_story_uid(uid)
