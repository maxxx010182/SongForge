"""Этап 1: СОЮЗ генерация изображений, валюта «Кисти», бесплатная обложка и 152-ФЗ."""

import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app import app, studio_images
from backend.database.db import get_connection, init_db, utc_now
from backend.services import art_studio_gate
from backend.services.art_director import ArtDirector
from backend.services.auth_service import AuthService

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 1200)
GIF_BYTES = b"GIF89a" + (b"\x00" * 1200)
JPEG_BYTES = b"\xff\xd8\xff\xe0" + (b"\x11" * 1200)

client = TestClient(app)


@pytest.fixture(autouse=True)
def _isolated_art_gate(tmp_path, monkeypatch):
    gate_file = tmp_path / "art_studio_access.json"
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", gate_file)
    art_studio_gate.set_art_mode("public")
    yield


class FakeSouz:
    def __init__(self, *, mode="async", final_status="completed"):
        self.mode = mode
        self.final_status = final_status
        self.uploaded = []
        self.deleted = []
        self.created_calls = []

    def configured(self):
        return True

    def upload_reference(self, *, filename, data, content_type):
        fid = f"file_ref_{len(self.uploaded) + 1}"
        self.uploaded.append((fid, filename, len(data), content_type))
        return fid

    def delete_file(self, file_id):
        self.deleted.append(file_id)

    def create_image_job(self, **kwargs):
        self.created_calls.append(kwargs)
        if self.mode == "sync":
            return {
                "job_id": "job_sync_1",
                "status": self.final_status,
                "url": "https://media.souz.ai/v1/files/res1/out.png",
                "preview_url": "",
                "error_code": "",
                "error_message": "err" if self.final_status == "failed" else "",
            }
        return {
            "job_id": "job_async_1",
            "status": "waiting",
            "url": "",
            "preview_url": "",
            "error_code": "",
            "error_message": "",
        }

    def get_job(self, job_id):
        return {
            "job_id": job_id,
            "status": self.final_status,
            "url": "https://media.souz.ai/v1/files/res1/out.gif"
            if self.final_status == "completed"
            else "",
            "preview_url": "",
            "error_code": "generation_failed" if self.final_status == "failed" else "",
            "error_message": "Не удалось сгенерировать" if self.final_status == "failed" else "",
        }


class FakeDirector:
    def compose_prompt(self, **kwargs):
        return f"Enhanced: {kwargs.get('user_prompt', '')} [{kwargs.get('card_text', '')}]"


class FakeStorage:
    def __init__(self):
        self.saved = []

    def enabled(self):
        return True

    def upload_bytes(self, *, key, data, content_type):
        self.saved.append((key, content_type, len(data)))
        return "https://s3.example.test/" + key


def _create_user(*, balance=2, brushes=0):
    init_db()
    user_id = f"imgtest-{uuid.uuid4()}"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, balance, brushes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, f"{user_id}@test.local", user_id[:12], balance, brushes, utc_now()),
        )
    token = AuthService().create_session(user_id)
    return user_id, token


def _create_song(*, user_id, purchased=1, status="success"):
    gen_id = f"gen-{uuid.uuid4()}"
    lib_id = f"lib-{uuid.uuid4()}"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO generations (
                id, created_at, idea, title, lyrics, style, status,
                image_url_a, image_url_b, user_id, purchased
            ) VALUES (?, ?, 'про любовь', 'Огни города', '[Verse] Свет', 'pop', ?, 'old_a', 'old_b', ?, ?)
            """,
            (gen_id, utc_now(), status, user_id, purchased),
        )
        if purchased == 1:
            conn.execute(
                """
                INSERT INTO user_library (
                    id, user_id, generation_id, title, variant, audio_url, image_url, purchased_at
                ) VALUES (?, ?, ?, 'Огни города', 'A', 'https://a.mp3', 'old_a', ?)
                """,
                (lib_id, user_id, gen_id, utc_now()),
            )
    return gen_id, lib_id


def _cleanup(user_id):
    with get_connection() as conn:
        conn.execute("DELETE FROM studio_images WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM brush_transactions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM user_library WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM generations WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


def _balances(user_id):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT balance, brushes FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return int(row["balance"]), int(row["brushes"])


def test_config_has_no_4k_and_correct_tiers():
    resp = client.get("/api/images/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["brushes_per_note"] == 20
    tier_ids = [t["id"] for t in data["tiers"]]
    assert tier_ids == ["standard_1k", "animated_gif"]
    assert all("4K" not in t["resolution"] and "2K" not in t["resolution"] for t in data["tiers"])
    assert {t["id"]: t["brushes"] for t in data["tiers"]} == {
        "standard_1k": 2,
        "animated_gif": 4,
    }
    assert len(data["templates"]) >= 10


def test_exchange_notes_to_brushes_and_me_shows_brushes():
    user_id, token = _create_user(balance=2, brushes=1)
    try:
        guest_resp = client.post("/api/images/exchange", json={"notes": 1})
        assert guest_resp.status_code == 401

        resp = client.post(
            "/api/images/exchange",
            json={"notes": 1},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["balance"] == 1
        assert body["brushes"] == 21
        assert body["brushes_added"] == 20

        me = client.get("/api/me", cookies={AuthService.COOKIE_NAME: token}).json()
        assert me["user"]["balance"] == 1
        assert me["user"]["brushes"] == 21

        too_much = client.post(
            "/api/images/exchange",
            json={"notes": 5},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert too_much.status_code == 400
        assert _balances(user_id) == (1, 21)
    finally:
        _cleanup(user_id)


def test_free_cover_only_for_purchased_track_once_and_updates_library():
    user_id, token = _create_user(balance=1, brushes=5)
    purchased_gen, lib_id = _create_song(user_id=user_id, purchased=1)
    demo_gen, _ = _create_song(user_id=user_id, purchased=0)

    orig_souz, orig_dir, orig_store, orig_dl = (
        studio_images._souz,
        studio_images._director,
        studio_images._storage,
        studio_images._download_result,
    )
    fake_souz = FakeSouz(mode="sync", final_status="completed")
    fake_store = FakeStorage()
    studio_images._souz = fake_souz
    studio_images._director = FakeDirector()
    studio_images._storage = fake_store
    studio_images._download_result = lambda url: (PNG_BYTES, "image/png", "png")

    try:
        # 1. Демо-трек не допускает привязку обложки
        demo_resp = client.post(
            "/api/images/generate",
            data={
                "kind": "song_cover",
                "tier_id": "standard_1k",
                "generation_id": demo_gen,
                "prompt": "Неоновый город",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert demo_resp.status_code == 403
        assert _balances(user_id) == (1, 5)

        # 2. Первая 1K обложка для выкупленного трека — бесплатно (0 кистей)
        free_resp = client.post(
            "/api/images/generate",
            data={
                "kind": "song_cover",
                "tier_id": "standard_1k",
                "generation_id": purchased_gen,
                "prompt": "Ночной город в неоне",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert free_resp.status_code == 200
        b1 = free_resp.json()
        assert b1["used_free_cover"] is True
        assert b1["brushes_spent"] == 0
        assert b1["brushes"] == 5
        assert b1["image"]["status"] == "ready"
        new_url = b1["image"]["image_url"]
        assert new_url.startswith("https://s3.example.test/covers/")

        with get_connection() as conn:
            gen_row = conn.execute(
                "SELECT image_url_a, free_cover_used FROM generations WHERE id = ?",
                (purchased_gen,),
            ).fetchone()
            lib_row = conn.execute(
                "SELECT image_url FROM user_library WHERE id = ?",
                (lib_id,),
            ).fetchone()
        assert gen_row["image_url_a"] == new_url
        assert gen_row["free_cover_used"] == 1
        assert lib_row["image_url"] == new_url

        # 3. Вторая обложка на тот же трек — уже за 2 кисти
        paid_resp = client.post(
            "/api/images/generate",
            data={
                "kind": "song_cover",
                "tier_id": "standard_1k",
                "generation_id": purchased_gen,
                "prompt": "Другой вариант обложки",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert paid_resp.status_code == 200
        b2 = paid_resp.json()
        assert b2["used_free_cover"] is False
        assert b2["brushes_spent"] == 2
        assert b2["brushes"] == 3
    finally:
        studio_images._souz = orig_souz
        studio_images._director = orig_dir
        studio_images._storage = orig_store
        studio_images._download_result = orig_dl
        _cleanup(user_id)


def test_async_gif_and_reference_152fz_cleanup():
    user_id, token = _create_user(balance=0, brushes=5)
    orig_souz, orig_dir, orig_store, orig_dl = (
        studio_images._souz,
        studio_images._director,
        studio_images._storage,
        studio_images._download_result,
    )
    fake_souz = FakeSouz(mode="async", final_status="completed")
    fake_store = FakeStorage()
    studio_images._souz = fake_souz
    studio_images._director = FakeDirector()
    studio_images._storage = fake_store
    studio_images._download_result = lambda url: (GIF_BYTES, "image/gif", "gif")

    try:
        # Без согласия reference_consent загрузка референса запрещена
        no_consent = client.post(
            "/api/images/generate",
            data={
                "kind": "gift_card",
                "tier_id": "animated_gif",
                "aspect_ratio": "3:4",
                "prompt": "Уютная открытка со свечами",
                "card_text": "С Днём Рождения!",
                "reference_consent": "false",
            },
            files=[("references", ("me.jpg", JPEG_BYTES, "image/jpeg"))],
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert no_consent.status_code == 400
        assert _balances(user_id) == (0, 5)

        # С согласием: списывает 4 кисти, грузит референс, создаёт задачу, при опросе сохраняет GIF и удаляет файл из СОЮЗ
        ok_resp = client.post(
            "/api/images/generate",
            data={
                "kind": "gift_card",
                "tier_id": "animated_gif",
                "aspect_ratio": "3:4",
                "prompt": "Уютная открытка со свечами",
                "card_text": "С Днём Рождения!",
                "reference_consent": "true",
            },
            files=[("references", ("me.jpg", JPEG_BYTES, "image/jpeg"))],
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert ok_resp.status_code == 200
        created = ok_resp.json()
        assert created["brushes"] == 1
        assert created["image"]["status"] == "drawing"
        assert fake_souz.created_calls[0]["model"] == "gpt-image-2.6"
        assert fake_souz.created_calls[0]["output_format"] == "gif"
        assert fake_souz.created_calls[0]["references"] == ["file_ref_1"]

        poll = client.get(
            f"/api/images/{created['image']['id']}",
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert poll.status_code == 200
        settled = poll.json()["image"]
        assert settled["status"] == "ready"
        assert settled["image_url"].endswith(".gif")
        assert fake_souz.deleted == ["file_ref_1"]
    finally:
        studio_images._souz = orig_souz
        studio_images._director = orig_dir
        studio_images._storage = orig_store
        studio_images._download_result = orig_dl
        _cleanup(user_id)


def test_failed_job_refunds_brushes_and_free_cover():
    user_id, token = _create_user(balance=0, brushes=4)
    purchased_gen, _ = _create_song(user_id=user_id, purchased=1)

    orig_souz, orig_dir = studio_images._souz, studio_images._director
    fake_souz = FakeSouz(mode="async", final_status="failed")
    studio_images._souz = fake_souz
    studio_images._director = FakeDirector()

    try:
        # 1. Сбой GIF генерации — кисти должны вернуться полностью (4 -> 0 -> 4)
        r1 = client.post(
            "/api/images/generate",
            data={"kind": "general", "tier_id": "animated_gif", "prompt": "Космонавт с гитарой"},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert r1.status_code == 200
        img_id = r1.json()["image"]["id"]
        assert _balances(user_id) == (0, 0)

        p1 = client.get(
            f"/api/images/{img_id}",
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert p1.json()["image"]["status"] == "failed"
        assert _balances(user_id) == (0, 4)

        # Повторный опрос не должен начислить лишнее
        client.get(f"/api/images/{img_id}", cookies={AuthService.COOKIE_NAME: token})
        assert _balances(user_id) == (0, 4)

        # 2. Сбой бесплатной обложки — флаг free_cover_used должен вернуться в 0
        r2 = client.post(
            "/api/images/generate",
            data={
                "kind": "song_cover",
                "tier_id": "standard_1k",
                "generation_id": purchased_gen,
                "prompt": "Обложка с морем",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        img2_id = r2.json()["image"]["id"]
        p2 = client.get(
            f"/api/images/{img2_id}",
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert p2.json()["image"]["status"] == "failed"
        assert studio_images.free_cover_eligible(user_id, purchased_gen) is True
    finally:
        studio_images._souz = orig_souz
        studio_images._director = orig_dir
        _cleanup(user_id)


def test_art_director_fallback_preserves_russian_text_and_safety():
    director = ArtDirector(llm=object())  # сломанный LLM -> детерминированный fallback
    prompt = director.compose_prompt(
        user_prompt="Уютный вечер с гитарой",
        kind="gift_card",
        template_id="card_birthday_warm",
        card_text="С Юбилеем, Папа!",
        reference_count=2,
        is_gif=True,
    )
    assert "С Юбилеем, Папа!" in prompt
    assert "reference photo" in prompt
    assert "looping motion" in prompt

    direct_paper = director.compose_prompt(
        user_prompt="Девочка в зимнем лесу",
        kind="gift_card",
        template_id="card_paper_diorama",
        enhance=False,
    )
    assert "paper-cut shadowbox diorama" in direct_paper
    from backend.services.art_director import list_templates

    ids = {t["id"] for t in list_templates()}
    assert {
        "card_paper_diorama",
        "card_textile_felt",
        "card_hyper_3d",
        "card_plush_office",
        "card_engraving_gold",
        "card_painted_ceramic",
        "general_glossy_doll",
        "general_fashion_caricature",
        "general_clockwork_toys",
        "general_gothic_tale",
    }.issubset(ids)

    try:
        director.compose_prompt(user_prompt="сделай nsfw фото", kind="general")
        raised = False
    except ValueError:
        raised = True
    assert raised is True


def test_art_studio_ui_present_and_clean():
    html = client.get("/").text
    assert 'id="artPanel"' in html
    assert 'data-nav="art"' in html
    assert 'id="headerBrushes"' in html
    assert 'id="profileBrushes"' in html
    assert 'id="artStudioForm"' in html
    assert 'id="artRefConsentCheckbox"' in html
    assert 'resetArtComposerAfterReady' in html
    assert '.art-prompt-footer' in html
    assert 'Подтверждаю право использовать эти фото и согласие изображённых лиц' in html
    assert 'по ст. 152.1 ГК РФ' not in html
    assert 'сразу удаляются (152-ФЗ)' not in html
    assert '1-я обложка бесплатно, 152-ФЗ' not in html
    assert 'lib-menu-cover' in html
    assert 'compressArtReferenceFile' in html
    assert 'applyArtVisibilityUI' in html
    assert '/api/images/generate' in html
    assert '/api/images/exchange' in html
    assert html.count("<h1") == 1
    assert "otkrytka" not in html.lower()

    admin_html = client.get("/admin").text
    assert "artStudioMode" in admin_html
    assert "/api/admin/art-studio" in admin_html
    assert "/brushes" in admin_html


def test_admin_art_studio_gate_and_adjust_brushes():
    regular_id, regular_token = _create_user(balance=2, brushes=0)
    admin_id, admin_token = _create_user(balance=1, brushes=0)
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO admin_users (id, user_id, role, is_active, created_at)
            VALUES (?, ?, 'super_admin', 1, ?)
            """,
            (f"adm-{uuid.uuid4()}", admin_id, utc_now()),
        )
    try:
        # 1. В режиме "admins" обычный пользователь не видит и не может вызывать API
        art_studio_gate.set_art_mode("admins")
        me_reg = client.get("/api/me", cookies={AuthService.COOKIE_NAME: regular_token}).json()
        me_adm = client.get("/api/me", cookies={AuthService.COOKIE_NAME: admin_token}).json()
        assert me_reg["art_studio_enabled"] is False
        assert me_adm["art_studio_enabled"] is True

        blocked = client.post(
            "/api/images/exchange",
            json={"notes": 1},
            cookies={AuthService.COOKIE_NAME: regular_token},
        )
        assert blocked.status_code == 403

        allowed = client.post(
            "/api/images/exchange",
            json={"notes": 1},
            cookies={AuthService.COOKIE_NAME: admin_token},
        )
        assert allowed.status_code == 200
        assert allowed.json()["brushes"] == 20

        # 2. Админ переключает режим на "off" — закрыто даже админу
        sw_off = client.post(
            "/api/admin/art-studio",
            json={"mode": "off"},
            cookies={AuthService.COOKIE_NAME: admin_token},
        )
        assert sw_off.status_code == 200
        assert sw_off.json()["mode"] == "off"
        me_adm_off = client.get("/api/me", cookies={AuthService.COOKIE_NAME: admin_token}).json()
        assert me_adm_off["art_studio_enabled"] is False
        assert (
            client.get("/api/images", cookies={AuthService.COOKIE_NAME: admin_token}).status_code
            == 403
        )

        # 3. Админ начисляет Кисти любому пользователю (ноты не меняются)
        adj = client.post(
            f"/api/admin/users/{regular_id}/brushes",
            json={"delta": 25, "reason": "компенсация теста"},
            cookies={AuthService.COOKIE_NAME: admin_token},
        )
        assert adj.status_code == 200
        assert adj.json()["brushes"] == 25
        assert _balances(regular_id) == (2, 25)

        # 4. Админ открывает Арт-студию для всех ("public")
        sw_pub = client.post(
            "/api/admin/art-studio",
            json={"mode": "public"},
            cookies={AuthService.COOKIE_NAME: admin_token},
        )
        assert sw_pub.status_code == 200
        me_reg_pub = client.get(
            "/api/me", cookies={AuthService.COOKIE_NAME: regular_token}
        ).json()
        assert me_reg_pub["art_studio_enabled"] is True
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM admin_audit_log WHERE target_id = ?", (regular_id,))
            conn.execute("DELETE FROM admin_users WHERE user_id = ?", (admin_id,))
        _cleanup(regular_id)
        _cleanup(admin_id)


def test_download_endpoint_settle_pending_rescue_and_web_cover(monkeypatch):
    import io
    from PIL import Image

    buf = io.BytesIO()
    im = Image.new("RGB", (128, 128))
    im.putdata([((x * 7) % 256, (y * 11) % 256, ((x + y) * 5) % 256) for y in range(128) for x in range(128)])
    im.save(buf, format="GIF")
    real_gif = buf.getvalue()

    user_id, token = _create_user(balance=1, brushes=10)
    other_id, other_token = _create_user(balance=0, brushes=0)
    gen_id, _ = _create_song(user_id=user_id, purchased=1)

    orig_souz = studio_images._souz
    orig_dir = studio_images._director
    orig_dl = studio_images._download_result
    orig_st = studio_images._store_result
    saved_files = {}

    def fake_dl(url):
        return real_gif, "image/gif", "gif"

    def fake_store(*, user_id, image_id, data, content_type, ext):
        key = f"art/{user_id}/{image_id}.{ext}"
        saved_files[key] = (data, content_type)
        return f"https://media.souz.ai/{key}"

    try:
        studio_images._souz = FakeSouz(mode="async", final_status="completed")
        studio_images._director = FakeDirector()
        studio_images._download_result = fake_dl
        studio_images._store_result = fake_store

        # Запускаем GIF-открытку (списывается 4 кисти: 10 -> 6)
        gen = client.post(
            "/api/images/generate",
            data={
                "kind": "gift_card",
                "tier_id": "animated_gif",
                "aspect_ratio": "3:4",
                "prompt": "Снежинки кружатся у окна",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert gen.status_code == 200
        img_id = gen.json()["image"]["id"]
        assert _balances(user_id) == (1, 6)

        # Искусственно состарим задачу до 15 минут (старше JOB_TIMEOUT_SEC),
        # но так как СОЮЗ отвечает completed — фоновый settle_pending должен СПАСТИ её, а не рефандить!
        with get_connection() as conn:
            conn.execute(
                "UPDATE studio_images SET created_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                (img_id,),
            )

        settled = studio_images.settle_pending(limit=10)
        assert settled >= 1
        assert _balances(user_id) == (1, 6)

        status_resp = client.get(f"/api/images/{img_id}", cookies={AuthService.COOKIE_NAME: token})
        item = status_resp.json()["image"]
        assert item["status"] == "ready"
        assert item["image_url"].endswith(".gif")
        # Для GIF должна сохраняться компактная JPEG-обложка в preview_url
        assert item["preview_url"].endswith("_web.jpg")

        # Привязываем готовую GIF к песне — превью остаётся компактным _web.jpg
        apply_resp = client.post(
            f"/api/images/{img_id}/apply-cover",
            json={"generation_id": gen_id},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert apply_resp.status_code == 200

        # Бесплатная обложка для песни работает с пустым промптом и принудительно ставит 1:1 + standard_1k
        cover_resp = client.post(
            "/api/images/generate",
            data={
                "kind": "song_cover",
                "tier_id": "animated_gif",
                "aspect_ratio": "9:16",
                "generation_id": gen_id,
                "prompt": "",
            },
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert cover_resp.status_code == 200
        cover_item = cover_resp.json()["image"]
        assert cover_item["aspect_ratio"] == "1:1"
        assert cover_item["output_format"] != "gif"
        assert studio_images._souz.created_calls[-1]["model"] == "gpt-image-2.5"
        assert _balances(user_id) == (1, 6)

        # Мокаем requests.get для /download и проверяем локальный кэш: второй запрос НЕ ходит в сеть!
        dl_calls = {"count": 0}

        class FakeResp:
            status_code = 200
            content = real_gif

            def raise_for_status(self):
                return None

        def counted_get(*a, **k):
            dl_calls["count"] += 1
            return FakeResp()

        monkeypatch.setattr("backend.services.studio_image_service.requests.get", counted_get)

        dl = client.get(f"/api/images/{img_id}/download", cookies={AuthService.COOKIE_NAME: token})
        assert dl.status_code == 200
        assert "attachment;" in dl.headers.get("content-disposition", "")
        assert dl.content == real_gif
        # _complete_from_job прогрел локальный кэш, поэтому первое скачивание вообще без похода в сеть!
        assert dl_calls["count"] == 0

        # Если кэш сбросить — один раз сходит в S3 и заново закэширует для последующих запросов
        from backend.services import studio_image_service as _sis

        _sis._drop_dl_cache(img_id)
        dl_miss = client.get(f"/api/images/{img_id}/download", cookies={AuthService.COOKIE_NAME: token})
        assert dl_miss.status_code == 200
        assert dl_miss.content == real_gif
        assert dl_calls["count"] == 1

        dl_cached = client.get(f"/api/images/{img_id}/download", cookies={AuthService.COOKIE_NAME: token})
        assert dl_cached.status_code == 200
        assert dl_cached.content == real_gif
        assert dl_calls["count"] == 1

        # Чужой пользователь не может скачать чужую картинку
        dl_other = client.get(f"/api/images/{img_id}/download", cookies={AuthService.COOKIE_NAME: other_token})
        assert dl_other.status_code == 404

        # Проверяем иконки шаблонов и защиту от подделки документов
        pub_tpls = client.get("/api/images/config").json()["templates"]
        assert all(t.get("icon") and t.get("tint") for t in pub_tpls)
        with pytest.raises(ValueError):
            ArtDirector(llm=object()).compose_prompt(user_prompt="сделай фальшивый паспорт")

        # Прямой режим без AI-помощника (enhance=False) сохраняет точный текст, но не пропускает запрещённое
        direct = ArtDirector(llm=object()).compose_prompt(
            user_prompt="Неоновая вывеска на крыше",
            card_text="Привет",
            enhance=False,
        )
        assert direct.startswith("Неоновая вывеска на крыше")
        assert '"Привет"' in direct

        # Удаление готовой работы владельцем + 404 для чужого
        del_other = client.delete(f"/api/images/{img_id}", cookies={AuthService.COOKIE_NAME: other_token})
        assert del_other.status_code == 404
        del_ok = client.delete(f"/api/images/{img_id}", cookies={AuthService.COOKIE_NAME: token})
        assert del_ok.status_code == 200
        assert del_ok.json()["deleted_id"] == img_id
        after_list = client.get("/api/images", cookies={AuthService.COOKIE_NAME: token}).json()["items"]
        assert all(x["id"] != img_id for x in after_list)
    finally:
        studio_images._souz = orig_souz
        studio_images._director = orig_dir
        studio_images._download_result = orig_dl
        studio_images._store_result = orig_st
        _cleanup(user_id)
        _cleanup(other_id)


def test_public_launch_hardening_limits_and_s3_cleanup():
    user_id, token = _create_user(balance=0, brushes=20)
    gen_id, _ = _create_song(user_id=user_id, purchased=1)

    orig_souz, orig_dir, orig_dl, orig_st = (
        studio_images._souz,
        studio_images._director,
        studio_images._download_result,
        studio_images._store_result,
    )

    class CleanupStorage:
        def __init__(self):
            self.deleted_keys = []

        def enabled(self):
            return True

        def public_url(self, key: str) -> str:
            return "https://s3.example.test/" + key.lstrip("/")

        def delete_key(self, key: str) -> None:
            self.deleted_keys.append(key)

    fake_storage = CleanupStorage()
    fake_souz = FakeSouz(mode="async", final_status="waiting")
    studio_images._souz = fake_souz
    studio_images._director = FakeDirector()
    studio_images._download_result = lambda url: (JPEG_BYTES, "image/jpeg", "jpg")
    studio_images._store_result = lambda *, user_id, image_id, data, content_type, ext: (
        f"https://s3.example.test/art/{user_id}/{image_id}.{ext}"
    )

    orig_service_storage = studio_images._storage
    studio_images._storage = fake_storage

    try:
        # 1. Более 5 фото-референсов запрещено
        too_many = client.post(
            "/api/images/generate",
            data={
                "kind": "general",
                "tier_id": "standard_1k",
                "prompt": "Сцена с фото",
                "reference_consent": "true",
            },
            files=[("references", (f"r{i}.jpg", JPEG_BYTES, "image/jpeg")) for i in range(6)],
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert too_many.status_code == 400
        assert _balances(user_id) == (0, 20)

        # 2. Не более 3 одновременных задач в статусе drawing на пользователя
        for i in range(3):
            r = client.post(
                "/api/images/generate",
                data={"kind": "general", "tier_id": "standard_1k", "prompt": f"Кадр {i}"},
                cookies={AuthService.COOKIE_NAME: token},
            )
            assert r.status_code == 200
        assert _balances(user_id) == (0, 14)

        calls_before = len(fake_souz.created_calls)
        fourth = client.post(
            "/api/images/generate",
            data={"kind": "general", "tier_id": "standard_1k", "prompt": "Лишний 4-й кадр"},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert fourth.status_code == 429
        assert len(fake_souz.created_calls) == calls_before
        assert _balances(user_id) == (0, 14)

        # 3. Завершаем задачи: непривязанный арт при delete_image чистится в S3,
        # а арт, привязанный как обложка песни, в S3 сохраняется!
        fake_souz.final_status = "completed"
        items = client.get("/api/images", cookies={AuthService.COOKIE_NAME: token}).json()["items"]
        assert len(items) == 3
        unlinked_id = items[0]["id"]
        linked_id = items[1]["id"]

        apply_resp = client.post(
            f"/api/images/{linked_id}/apply-cover",
            json={"generation_id": gen_id},
            cookies={AuthService.COOKIE_NAME: token},
        )
        assert apply_resp.status_code == 200

        del_unlinked = client.delete(f"/api/images/{unlinked_id}", cookies={AuthService.COOKIE_NAME: token})
        assert del_unlinked.status_code == 200
        assert any(unlinked_id in k for k in fake_storage.deleted_keys)

        before_linked_del = len(fake_storage.deleted_keys)
        del_linked = client.delete(f"/api/images/{linked_id}", cookies={AuthService.COOKIE_NAME: token})
        assert del_linked.status_code == 200
        assert len(fake_storage.deleted_keys) == before_linked_del
    finally:
        studio_images._souz = orig_souz
        studio_images._director = orig_dir
        studio_images._download_result = orig_dl
        studio_images._store_result = orig_st
        studio_images._storage = orig_service_storage
        _cleanup(user_id)


