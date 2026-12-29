"""Арт-выставка: 10 шедевров, личные фото с согласием 152.1 ГК РФ, Vision-проверка, 1 жалоба -> скрытие, Макс-бот, сетка 3x3 и 6 вкладок."""

import io
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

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
    prompt: str = "Новогодний кот в шарфе у камина",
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


def test_exhibition_seeded_and_masterpiece_specs_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")

    assert len(art_exhibition_service.MASTERPIECE_SPECS) == 10
    for spec in art_exhibition_service.MASTERPIECE_SPECS:
        assert "marisa_design" not in spec["souz_prompt"].lower()
        assert "brad pitt" not in spec["souz_prompt"].lower()

    res = client.get("/api/art-exhibition")
    assert res.status_code == 200
    items = res.json()
    seeds = [x for x in items if x["is_seed"]]
    assert len(seeds) >= 3
    for item in seeds:
        asset_res = client.get(item["image_url"])
        assert asset_res.status_code == 200, f"Missing seed asset {item['image_url']}"
        assert len(asset_res.content) > 5000


def test_exhibition_reference_photos_require_consent_and_log_in_db(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        art_exhibition_service,
        "notify_admin_art",
        lambda text, image_url="": alerts.append((text, image_url)),
    )
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c, preview_url="": ("approve", "Vision OK", "tier2_vision_approve"),
    )

    uid, sess = _create_verified_user("ex_ref_consent@example.com")
    ref_img = _insert_studio_image(user_id=uid, has_references=1, prompt="Я с козой у ёлки")

    # Без галочки согласия не пускает
    no_consent = client.post(
        f"/api/images/{ref_img}/publish-exhibition",
        json={"title": "Мой Новый год", "consent_accepted": False},
        cookies=sess,
    )
    assert no_consent.status_code == 400
    assert "согласие" in no_consent.json()["detail"].lower()

    # С галочкой согласия проходит Vision + сохраняет public_consent_at + уведомляет Макс
    ok = client.post(
        f"/api/images/{ref_img}/publish-exhibition",
        json={"title": "Мой Новый год", "consent_accepted": True},
        cookies=sess,
    )
    assert ok.status_code == 200
    assert ok.json()["moderation_status"] == "approved"
    assert len(alerts) == 1
    assert "фото" in alerts[0][0].lower()

    with get_connection() as conn:
        row = conn.execute(
            "SELECT has_references, public_consent_at FROM art_exhibition WHERE id = ?",
            (ok.json()["id"],),
        ).fetchone()
    assert row["has_references"] == 1
    assert row["public_consent_at"] != ""


def test_exhibition_moderation_spam_and_llm_tiers(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    alerts: list[str] = []
    monkeypatch.setattr(
        art_exhibition_service,
        "notify_admin_art",
        lambda text, image_url="": alerts.append(text),
    )

    uid, sess = _create_verified_user("ex_tiers@example.com")

    spam_img = _insert_studio_image(
        user_id=uid,
        prompt="Заходите на https://t.me/spam_test",
    )
    assert (
        client.post(
            f"/api/images/{spam_img}/publish-exhibition",
            json={"consent_accepted": True},
            cookies=sess,
        ).status_code
        == 400
    )

    # Review -> pending + уведомление в Макс
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c, preview_url="": ("review", "Сомнительно", "tier2_vision_review"),
    )
    rev_img = _insert_studio_image(user_id=uid, prompt="Спорный постер")
    r_rev = client.post(
        f"/api/images/{rev_img}/publish-exhibition",
        json={"consent_accepted": True},
        cookies=sess,
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["moderation_status"] == "pending"
    assert any("ждёт проверки" in a for a in alerts)

    # Reject -> 400
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c, preview_url="": ("reject", "Нарушение правил", "tier2_vision_reject"),
    )
    rej_img = _insert_studio_image(user_id=uid, prompt="Запрещёнка")
    assert (
        client.post(
            f"/api/images/{rej_img}/publish-exhibition",
            json={"consent_accepted": True},
            cookies=sess,
        ).status_code
        == 400
    )


def test_exhibition_single_report_hides_and_notifies_max(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    alerts: list[str] = []
    monkeypatch.setattr(
        art_exhibition_service,
        "notify_admin_art",
        lambda text, image_url="": alerts.append(text),
    )
    monkeypatch.setattr(
        art_exhibition_service,
        "_moderate_with_llm",
        lambda t, p, c, preview_url="": ("approve", "OK", "tier2_llm_approve"),
    )

    author_id, a_sess = _create_verified_user("ex_rep_author@example.com")
    img = _insert_studio_image(user_id=author_id)
    pub = client.post(
        f"/api/images/{img}/publish-exhibition",
        json={"title": "Ёлка", "consent_accepted": True},
        cookies=a_sess,
    )
    item_id = pub.json()["id"]

    _, rep_sess = _create_verified_user("ex_reporter@example.com")
    rep = client.post(
        f"/api/art-exhibition/{item_id}/report",
        json={"reason": "Моё фото без спроса"},
        cookies=rep_sess,
    )
    assert rep.status_code == 200
    assert rep.json()["auto_hidden"] is True
    assert any("Жалоба" in a for a in alerts)

    visible_ids = {x["id"] for x in client.get("/api/art-exhibition").json()}
    assert item_id not in visible_ids


def test_exhibition_admin_edit_likes_and_create(tmp_path, monkeypatch):
    monkeypatch.setattr(art_studio_gate, "ART_ACCESS_PATH", tmp_path / "gate.json")
    art_studio_gate.set_art_mode("public")
    monkeypatch.setattr(art_exhibition_service, "UPLOADS_DIR", tmp_path / "uploads")

    adm_uid, adm_sess = _create_verified_user("ex_superadm@example.com")
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO admin_users (id, user_id, role, created_at)
            VALUES (?, ?, 'super_admin', ?)
            """,
            (str(uuid.uuid4()), adm_uid, utc_now()),
        )

    buf = io.BytesIO()
    Image.new("RGB", (120, 160), (200, 60, 40)).save(buf, format="PNG")
    created = client.post(
        "/api/admin/art-exhibition/create",
        data={
            "title": "Шедевр Коза 2027",
            "author_name": "РокСтудия",
            "kind": "gift_card",
            "aspect_ratio": "3:4",
            "prompt": "Рок коза",
            "card_text": "С праздником!",
            "suggest_photo": "true",
        },
        files={"file": ("goat.png", buf.getvalue(), "image/png")},
        cookies=adm_sess,
    )
    assert created.status_code == 200
    item = created.json()["item"]
    item_id = item["id"]
    assert item["suggest_photo"] is True

    # Редактируем автора и название
    upd = client.patch(
        f"/api/admin/art-exhibition/{item_id}",
        json={"title": "Новое название", "author_name": "Дизайнер Макс"},
        cookies=adm_sess,
    )
    assert upd.status_code == 200
    assert upd.json()["title"] == "Новое название"
    assert upd.json()["author_name"] == "Дизайнер Макс"

    # Накрутка лайков
    boosted = client.post(
        f"/api/admin/art-exhibition/{item_id}/likes",
        json={"count": 15},
        cookies=adm_sess,
    )
    assert boosted.status_code == 200
    assert boosted.json()["likes"] == item["likes"] + 15

    # Удаляем созданный шедевр
    assert (
        client.post(
            f"/api/admin/art-exhibition/{item_id}/moderate",
            json={"action": "delete"},
            cookies=adm_sess,
        ).status_code
        == 200
    )


def test_seed_masterpieces_via_souz_uses_valid_signature(tmp_path, monkeypatch):
    from backend.services import souz_image_client

    monkeypatch.setattr(art_exhibition_service, "UPLOADS_DIR", tmp_path / "uploads")
    calls: list[dict] = []

    class StrictFakeSouz:
        def configured(self) -> bool:
            return True

        def create_image_job(
            self,
            *,
            model: str,
            prompt: str,
            aspect_ratio: str = "1:1",
            resolution: str = "1K",
            output_format: str = "original",
            references: list[str] | None = None,
            idempotency_key: str = "",
            async_mode: bool = True,
        ) -> dict:
            calls.append({"model": model, "aspect_ratio": aspect_ratio, "async_mode": async_mode})
            return {"job_id": "j1", "status": "completed", "url": "https://cdn.example.test/art.png"}

        def get_job(self, job_id: str) -> dict:
            return {"job_id": job_id, "status": "completed", "url": "https://cdn.example.test/art.png"}

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 120, 200)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    class _Resp:
        content = png_bytes

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(souz_image_client, "SouzImageClient", StrictFakeSouz)
    monkeypatch.setattr(art_exhibition_service.requests, "get", lambda *a, **kw: _Resp())

    svc = art_exhibition_service.ArtExhibitionService()
    res = svc.seed_masterpieces_via_souz()
    assert res["errors"] == []
    assert len(res["generated"]) == 10
    assert len(calls) == 10
    assert all(c["async_mode"] is False for c in calls)

    # Второй запуск без overwrite пропускает уже готовые
    res2 = svc.seed_masterpieces_via_souz()
    assert len(res2["skipped"]) == 10
    assert res2["generated"] == []


def test_exhibition_3x3_6tabs_and_admin_ui():
    root = Path(__file__).resolve().parent.parent
    html = (root / "index.html").read_text(encoding="utf-8")
    admin_html = (root / "admin.html").read_text(encoding="utf-8")

    assert "otkrytka" not in html.lower()
    for needle in (
        'id="bottomNavArtLink"',
        "МузПлощадь",
        ".bottom-nav.has-art{grid-template-columns:repeat(6,1fr)}",
        "Сделать похожее",
        'id="artExPublishModal"',
        'id="artExPubConsentCb"',
        'id="artExhibitionPagination"',
        'id="artGalleryPagination"',
        ".art-ex-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))",
        ".art-gallery-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))",
    ):
        assert needle in html, f"Missing {needle} in index.html"

    assert "Сделать такую же" not in html

    for needle in (
        'id="artExSeedBtn"',
        'id="artExNewCreateBtn"',
        'value="9:16"',
        "/api/admin/art-exhibition/seed-masterpieces",
        "/api/admin/art-exhibition/create",
        "/likes",
    ):
        assert needle in admin_html, f"Missing {needle} in admin.html"


def test_exhibition_vision_uses_story_vision_models_order_and_fallback(monkeypatch, tmp_path):
    from backend import settings as _settings
    from backend.services import kie_client

    img_file = tmp_path / "sample.jpg"
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), (120, 180, 220)).save(buf, format="JPEG")
    img_file.write_bytes(buf.getvalue())

    monkeypatch.setattr(art_exhibition_service, "KIE_API_KEY", "test-kie-key")
    monkeypatch.setattr(
        art_exhibition_service,
        "_load_image_data_url",
        lambda _url: "data:image/jpeg;base64,AAAA",
    )
    monkeypatch.setattr(_settings, "STORY_VISION_MODELS", ("gpt-5-2", "gemini-3.1-pro"))

    calls: list[str] = []

    class FakeKieClient:
        def complete_with_image(self, **kwargs):
            model = str(kwargs.get("model") or "")
            calls.append(model)
            if model == "gpt-5-2":
                return '{"verdict": "approve", "reason": "Хорошая открытка"}'
            raise AssertionError(f"Should not call {model}")

    monkeypatch.setattr(kie_client, "KieClient", FakeKieClient)
    monkeypatch.setattr(art_exhibition_service, "KieClient", FakeKieClient)
    verdict, reason, tier = art_exhibition_service._moderate_with_llm(
        "Постер", "Козёл 2027", "", preview_url=str(img_file)
    )
    assert verdict == "approve"
    assert tier == "tier2_vision_approve"
    assert "Хорошая" in reason
    assert calls == ["gpt-5-2"]

    calls.clear()

    class FallbackKieClient:
        def complete_with_image(self, **kwargs):
            model = str(kwargs.get("model") or "")
            calls.append(model)
            if model == "gpt-5-2":
                raise RuntimeError("Kie error 500")
            return '{"verdict": "review", "reason": "На проверку"}'

    monkeypatch.setattr(art_exhibition_service, "KieClient", FallbackKieClient)
    verdict2, _, tier2 = art_exhibition_service._moderate_with_llm(
        "Постер", "Портрет", "", preview_url=str(img_file)
    )
    assert verdict2 == "review"
    assert tier2 == "tier2_vision_review"
    assert calls == ["gpt-5-2", "gemini-3.1-pro"]
