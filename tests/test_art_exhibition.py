"""Арт-выставка: 10 стартовых работ, 3-уровневая автомодерация, защита 152-ФЗ, лайки, жалобы и админка."""

import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.database.db import get_connection, init_db, utc_now
from backend.services import art_exhibition_service, art_studio_gate
from backend.services.auth_service import AuthService

client = TestClient(app)


def _create_verified_user(email: str, *, display_name: str = "") -> tuple[str, dict]:
    init_db()
    uid = f"extest-{uuid.uuid4()}"
    clean_name = display_name or f"Автор_{uid[-8:]}"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, balance, brushes, created_at)
            VALUES (?, ?, ?, 5, 20, ?)
            """,
            (uid, email, clean_name, utc_now()),
        )
    token = AuthService().create_session(uid)
    return uid, {AuthService.COOKIE_NAME: token}


def _insert_studio_image(
    *,
    user_id: str,
    prompt: str = "Новогодний фонарик на снегу у заснеженной ели",
    card_text: str = "С Новым годом!",
    has_references: int = 0,
    kind: str = "gift_card",
    template_id: str = "card_new_year",
    aspect_ratio: str = "3:4",
    status: str = "ready",
) -> str:
    init_db()
    img_id = str(uuid.uuid4())
    now = utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO studio_images (
                id, user_id, kind, generation_id, template_id,
                user_prompt, enhanced_prompt, model, aspect_ratio,
                resolution, output_format, brushes_spent, used_free_cover,
                has_references, card_text, ref_file_ids_json,
                status, souz_job_id, image_url, preview_url,
                error_message, created_at, finished_at
            ) VALUES (?, ?, ?, '', ?, ?, ?, 'gpt-image-2.5', ?, '1K', 'original', 2, 0, ?, ?, '[]', ?, 'job1', '/assets/exhibition/ex_ny_midnight.webp', '/assets/exhibition/ex_ny_midnight.webp', '', ?, ?)
            """,
            (
                img_id,
                user_id,
                kind,
                template_id,
                prompt,
                prompt,
                aspect_ratio,
                has_references,
                card_text,
                status,
                now,
                now,
            ),
        )
    return img_id


def test_exhibition_seeded_with_10_works_and_assets_served(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")

    res = client.get("/api/art-exhibition")
    assert res.status_code == 200
    items = res.json()
    assert len(items) >= 10
    seeds = [x for x in items if x["is_seed"]]
    assert len(seeds) == 10

    for item in seeds:
        assert item["image_url"].startswith("/assets/exhibition/")
        asset_res = client.get(item["image_url"])
        assert asset_res.status_code == 200, f"Missing exhibition asset {item['image_url']}"
        assert len(asset_res.content) > 5000

    cards = client.get("/api/art-exhibition?category=gift_card").json()
    covers = client.get("/api/art-exhibition?category=song_cover").json()
    assert len(cards) >= 8
    assert len(covers) >= 2
    assert all(c["kind"] == "gift_card" for c in cards)
    assert all(c["kind"] == "song_cover" for c in covers)


def test_exhibition_blocks_personal_reference_photos_and_spam(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")

    uid, sess = _create_verified_user("ex_ref_block@example.com")
    ref_img = _insert_studio_image(user_id=uid, has_references=1)
    r_ref = client.post(
        f"/api/images/{ref_img}/publish-exhibition",
        json={"title": "Мой портрет"},
        cookies=sess,
    )
    assert r_ref.status_code == 400
    assert "фото" in r_ref.json()["detail"].lower()

    spam_img = _insert_studio_image(
        user_id=uid,
        prompt="Лучшие скидки переходите на https://t.me/spam_channel_test",
        has_references=0,
    )
    r_spam = client.post(
        f"/api/images/{spam_img}/publish-exhibition",
        json={},
        cookies=sess,
    )
    assert r_spam.status_code == 400
    assert "спам" in r_spam.json()["detail"].lower() or "ссылки" in r_spam.json()["detail"].lower()


def test_exhibition_three_tier_llm_moderation_verdicts(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")

    uid, sess = _create_verified_user("ex_mod_tiers@example.com")

    # 1. LLM approve -> сразу публикуется
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c: ("approve", "Праздничная открытка без нарушений"),
    )
    img_ok = _insert_studio_image(user_id=uid, prompt="Красивая зимняя открытка со свечами")
    r_ok = client.post(f"/api/images/{img_ok}/publish-exhibition", json={}, cookies=sess)
    assert r_ok.status_code == 200
    assert r_ok.json()["moderation_status"] == "approved"

    # 2. LLM review (или fallback) -> попадает в pending очередь, а не сразу на витрину
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c: ("review", "Требует проверки модератором"),
    )
    img_rev = _insert_studio_image(user_id=uid, prompt="Смешная шутливая открытка другу")
    r_rev = client.post(f"/api/images/{img_rev}/publish-exhibition", json={}, cookies=sess)
    assert r_rev.status_code == 200
    assert r_rev.json()["moderation_status"] == "pending"

    public_ids = {x["studio_image_id"] for x in client.get("/api/art-exhibition").json()}
    assert img_ok in public_ids
    assert img_rev not in public_ids

    # 3. LLM reject -> 400
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c: ("reject", "Недопустимое содержание"),
    )
    img_rej = _insert_studio_image(user_id=uid, prompt="Запрещённый замысел")
    r_rej = client.post(f"/api/images/{img_rej}/publish-exhibition", json={}, cookies=sess)
    assert r_rej.status_code == 400

    # 4. Снятие с выставки пользователем работает
    r_unpub = client.delete(f"/api/images/{img_ok}/unpublish-exhibition", cookies=sess)
    assert r_unpub.status_code == 200
    public_ids_after = {x["studio_image_id"] for x in client.get("/api/art-exhibition").json()}
    assert img_ok not in public_ids_after


def test_exhibition_likes_and_report_auto_hide(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c: ("approve", "OK"),
    )

    author_id, a_sess = _create_verified_user("ex_author_rep@example.com")
    img = _insert_studio_image(user_id=author_id)
    pub = client.post(
        f"/api/images/{img}/publish-exhibition",
        json={"title": "Авторская ёлка"},
        cookies=a_sess,
    )
    assert pub.status_code == 200
    item_id = pub.json()["id"]

    # Лайк без входа запрещён
    assert client.post(f"/api/art-exhibition/{item_id}/like").status_code == 401

    # Лайк и снятие лайка + 3 жалобы скрывают работу в pending
    rep_cookies = []
    for i in range(3):
        _, ck = _create_verified_user(f"ex_rep_{i}@example.com")
        rep_cookies.append(ck)

    r_like = client.post(f"/api/art-exhibition/{item_id}/like", cookies=rep_cookies[0])
    assert r_like.status_code == 200
    assert r_like.json()["likes"] == 1
    assert r_like.json()["liked_by_me"] is True

    r_unlike = client.delete(f"/api/art-exhibition/{item_id}/like", cookies=rep_cookies[0])
    assert r_unlike.status_code == 200
    assert r_unlike.json()["likes"] == 0
    assert r_unlike.json()["liked_by_me"] is False

    for i in range(2):
        r = client.post(
            f"/api/art-exhibition/{item_id}/report",
            json={"reason": "Тест"},
            cookies=rep_cookies[i],
        )
        assert r.status_code == 200
        assert r.json()["auto_hidden"] is False

    r3 = client.post(
        f"/api/art-exhibition/{item_id}/report",
        json={"reason": "Тест 3"},
        cookies=rep_cookies[2],
    )
    assert r3.status_code == 200
    assert r3.json()["auto_hidden"] is True

    visible_ids = {x["id"] for x in client.get("/api/art-exhibition").json()}
    assert item_id not in visible_ids


def test_exhibition_admin_moderation_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c: ("review", "Ожидает админа"),
    )

    uid, sess = _create_verified_user("ex_user_q@example.com")
    img = _insert_studio_image(user_id=uid, prompt="Открытка для коллеги")
    res = client.post(
        f"/api/images/{img}/publish-exhibition",
        json={"title": "Для коллеги"},
        cookies=sess,
    )
    assert res.status_code == 200
    ex_id = res.json()["id"]

    # Обычный пользователь не имеет доступа в админку
    assert client.get("/api/admin/art-exhibition", cookies=sess).status_code == 403

    # Назначаем модератора
    mod_uid, mod_sess = _create_verified_user("ex_moderator@example.com")
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO admin_users (id, user_id, role, created_at)
            VALUES (?, ?, 'moderator', ?)
            """,
            (str(uuid.uuid4()), mod_uid, utc_now()),
        )

    q = client.get("/api/admin/art-exhibition?status=pending", cookies=mod_sess)
    assert q.status_code == 200
    assert any(x["id"] == ex_id for x in q.json()["items"])

    # Одобряем
    appr = client.post(
        f"/api/admin/art-exhibition/{ex_id}/moderate",
        json={"action": "approve", "reason": "Ок"},
        cookies=mod_sess,
    )
    assert appr.status_code == 200
    assert appr.json()["moderation_status"] == "approved"
    assert any(x["id"] == ex_id for x in client.get("/api/art-exhibition").json())

    # Удаляем
    rem = client.post(
        f"/api/admin/art-exhibition/{ex_id}/moderate",
        json={"action": "delete"},
        cookies=mod_sess,
    )
    assert rem.status_code == 200
    assert not any(x["id"] == ex_id for x in client.get("/api/art-exhibition").json())


def test_exhibition_ui_present_and_clean():
    root = Path(__file__).resolve().parent.parent
    html = (root / "index.html").read_text(encoding="utf-8")
    admin_html = (root / "admin.html").read_text(encoding="utf-8")

    assert "otkrytka" not in html.lower()
    for needle in (
        "artSubViewExhibitionBtn",
        "artExhibitionSection",
        "artExhibitionGrid",
        "useExhibitionPreset",
        "openExhibitionLightbox",
        "/api/art-exhibition",
        "publish-exhibition",
        "1 обложка — бесплатно",
    ):
        assert needle in html, f"Missing {needle} in index.html"

    for needle in (
        "panelArtExhibition",
        "loadArtExhibitionAdmin",
        "/api/admin/art-exhibition",
    ):
        assert needle in admin_html, f"Missing {needle} in admin.html"
