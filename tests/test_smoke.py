"""Smoke-тесты API — без ключей внешних сервисов."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app

client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["service"] == "SongForge"
    assert "version" in data


def test_now_playing_disc_follows_the_theme():
    html = client.get("/").text
    assert 'id="nowPlaying"' in html
    assert 'id="playerCover"' in html
    assert 'class="np-cover"' in html
    assert 'class="np-mark"' in html
    assert "np-label" not in html
    assert 'id="playerPlayPause"' in html
    assert 'id="playerStop"' in html
    assert 'id="playerSeek"' in html
    assert 'id="miniPlayerBar"' in html
    assert "var(--sf-accent)" in html
    assert "var(--sf-accent-on)" in html
    assert "np-spin 1.8s" in html
    assert "prefers-reduced-motion:reduce" in html
    assert "data-theme=\"burgundy\"" in html
    assert "data-theme=\"olive\"" in html
    assert "data-theme=\"obsidian\"" in html
    assert "#f97316" not in html
    assert "Low Tide" not in html


def test_index_html():
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert ".sf-page-shell,#mainFooterWrap{position:relative;z-index:2}" in response.text


def test_www_host_redirects_home():
    response = client.get(
        "/?utm_source=landing",
        headers={"host": "www.sozdaipesnu.ru"},
        follow_redirects=False,
    )
    assert response.status_code == 301
    assert response.headers["location"] == "https://sozdaipesnu.ru/?utm_source=landing"


def test_www_forwarded_host_redirects_post():
    response = client.post(
        "/api/produce",
        headers={"host": "127.0.0.1:8000", "x-forwarded-host": "www.sozdaipesnu.ru"},
        json={"idea": "тест"},
        follow_redirects=False,
    )
    assert response.status_code == 308
    assert response.headers["location"] == "https://sozdaipesnu.ru/api/produce"


def test_apex_host_stays():
    response = client.get("/", headers={"host": "sozdaipesnu.ru"})
    assert response.status_code == 200


def test_unbought_demo_is_on_the_studio_and_in_the_library():
    html = client.get("/").text
    assert 'id="studioDemos"' in html
    assert 'id="libraryDemos"' in html
    assert "Послушать 1" in html
    assert "parkOldDemos" in html
    assert "лежит в «Истории»" in html
    assert "не выкупить за 14 дней" in html
    assert "demo-rights" in html
    assert "Сама песня туда не попадает" not in html
    assert ".demo-rights.hidden{display:none!important}" in html
    assert "лежат на вкладке «История»" not in html
    assert "во вкладке «История»" not in html


def test_homepage_seo_marks():
    html = client.get("/").text
    assert html.count("<h1") == 1
    start = html.index('<div id="faqList">')
    end = html.index('<div id="section-support"')
    block = html[start:end]
    assert block.count('class="faq-item"') == 18
    assert "Как работает сервис?" in block
    assert "149₽" in block
    assert "ТВОЯ ПЕСНЯ" in html
    payload = html.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
    data = json.loads(payload)
    types = [node["@type"] for node in data["@graph"]]
    assert types == ["Organization", "WebSite", "Service"]
    assert data["@graph"][2]["offers"]["price"] == "149"


def test_legal_pages_have_canonical():
    expected = {
        "/legal/terms": "Пользовательское соглашение сервиса СоздайСвоюПесню",
        "/legal/privacy": "Политика конфиденциальности сервиса СоздайСвоюПесню",
        "/legal/offer": "Публичная оферта сервиса СоздайСвоюПесню",
        "/legal/consent": "Согласие на обработку персональных данных сервиса СоздайСвоюПесню",
    }
    for path, description in expected.items():
        response = client.get(path)
        assert response.status_code == 200
        assert f'<link rel="canonical" href="https://sozdaipesnu.ru{path}">' in response.text
        assert description in response.text
        assert response.text.count("<h1") == 1
        assert "14 (четырнадцати) дней" in response.text
        assert "48 (сорока восьми) часов" not in response.text
        assert "законного представителя" not in response.text
        assert "cdn.tailwindcss.com" not in response.text
        assert "fonts.googleapis.com" not in response.text
        assert "27 декабря 2026 г." in response.text
        if path == "/legal/privacy":
            assert "При записи своего голоса" not in response.text
            assert "Сервис генерации музыки" in response.text
            assert "фото-референсы" in response.text
            assert "СоздайСвоюСказку" in response.text
        if path in ("/legal/terms", "/legal/offer"):
            assert "Кисти" in response.text
            assert "152.1 ГК РФ" in response.text
            assert "книги-сказки" in response.text or "книгу-сказку" in response.text
    assert "← На главную" in client.get("/legal/privacy").text
    assert "← Вернуться в бота сказок" in client.get("/legal/privacy?bot=story").text
    assert "https://max.ru/" in client.get("/legal/privacy?bot=story").text
    assert "← Вернуться в бота песен" in client.get("/legal/privacy?bot=song").text
    assert client.get("/api/admin/consents").status_code in {401, 403}
    assert client.get("/api/admin/consents.csv").status_code in {401, 403}


def test_local_fonts_and_consent_markers():
    root = Path(__file__).resolve().parents[1]
    for name in ("index.html", "otkrytka.html"):
        html = (root / name).read_text(encoding="utf-8")
        assert "cdnjs.cloudflare.com" not in html
        assert "fonts.googleapis.com" not in html
        assert "/assets/vendor/fontawesome/css/all.min.css" in html
        assert "/assets/vendor/fonts/fonts.css" in html
    assert client.get("/assets/vendor/fontawesome/css/all.min.css").status_code == 200
    assert client.get("/assets/vendor/fonts/fonts.css").status_code == 200

    idx = (root / "index.html").read_text(encoding="utf-8")
    assert 'id="authTermsCheckbox"' in idx
    assert 'id="authConsentCheckbox"' in idx
    assert 'id="supportConsentCheckbox"' in idx
    assert "Зиверт" not in idx
    assert "Басты" not in idx
    assert 'id="playerCover" src="/assets/logo-256.png"' in idx
    assert 'id="miniPlayerCover" src="/assets/logo-256.png"' in idx
    assert idx.count("https://t.me/create_your_song") >= 2
    assert idx.count("https://max.ru/channel_sozdaisvoyupesnu") >= 2
    assert idx.count("https://vk.ru/club236397947") >= 2

    from backend.database.db import get_connection
    from backend.services.auth_service import LEGAL_CONSENT_VERSION, AuthService

    auth = AuthService()
    email = "consent-check@example.com"
    code = auth.request_email_code(email)
    user, _ = auth.verify_email_code(email, code, consent_accepted=True)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT consent_at, consent_version FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
    assert row is not None
    assert row["consent_at"]
    assert row["consent_version"] == LEGAL_CONSENT_VERSION


def test_landing_seo_marks():
    landing_dir = Path(__file__).resolve().parents[1] / "landing"
    html = (landing_dir / "index.html").read_text(encoding="utf-8")
    assert html.count("<h1") == 1
    assert "115283754" in html
    assert (landing_dir / "favicon.ico").is_file()
    assert (landing_dir / "googleb1701eb0e8593baa.html").is_file()
    payload = html.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
    data = json.loads(payload)
    assert data["@graph"][0]["name"] == "СоздайСвоюПесню"
    assert data["@graph"][1]["url"] == "https://podarok.sozdaipesnu.ru/"


def test_yandex_webmaster_file():
    response = client.get("/yandex_1c8e66e473ae4245.html")
    assert response.status_code == 200
    assert "Verification: 1c8e66e473ae4245" in response.text


def test_download_library_requires_login():
    response = client.get("/api/audio/download/library/test-library-id")
    assert response.status_code == 401


def test_library_listen_requires_login():
    response = client.get("/api/library/test-library-id/listen")
    assert response.status_code == 401


def test_me_without_session():
    response = client.get("/api/me")
    assert response.status_code == 200
    data = response.json()
    assert data["logged_in"] is False
    assert data["guest_remaining"] == 0


def test_create_song_requires_login():
    response = client.post(
        "/api/create-song",
        json={"idea": "Тестовая песня про закат"},
    )
    assert response.status_code == 403
    assert "аккаунт" in response.json().get("detail", "").lower()


def test_produce_requires_login():
    response = client.post(
        "/api/produce",
        json={"idea": "Тестовая песня про закат"},
    )
    assert response.status_code == 403
    assert "аккаунт" in response.json().get("detail", "").lower()


def test_generate_lyrics_requires_login():
    response = client.post(
        "/api/generate-lyrics",
        json={
            "prompt": "Тестовая песня про закат",
            "genre": "pop",
            "mood": "uplifting",
        },
    )
    assert response.status_code == 403
    assert "аккаунт" in response.json().get("detail", "").lower()


def test_consultant_available_without_legacy_flag():
    response = client.post(
        "/api/consultant/chat",
        json={"message": "Сколько стоят ноты?"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data.get("reply")
    assert "временно недоступен" not in data["reply"].lower()
    assert data["success"] is True


def test_explore_public():
    response = client.get("/api/explore")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_payment_packages():
    response = client.get("/api/payment/packages")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    by_id = {p["id"]: p for p in data}
    assert by_id["notes_1"]["price_rub"] == 149
    assert by_id["notes_3"]["price_rub"] == 375
    assert by_id["notes_5"]["price_rub"] == 599
    assert by_id["notes_10"]["price_rub"] == 899


def test_explore_listen_not_found():
    response = client.get("/api/explore/nonexistent-id/listen")
    assert response.status_code == 404


def test_public_track_not_found():
    response = client.get("/api/explore/nonexistent-id/public")
    assert response.status_code == 404


def test_track_short_link_not_found():
    response = client.get("/t/nonexistent-id", follow_redirects=False)
    assert response.status_code == 404


def test_explore_like_requires_login():
    response = client.post("/api/explore/nonexistent-id/like")
    assert response.status_code == 401


def test_explore_unlike_requires_login():
    response = client.delete("/api/explore/nonexistent-id/like")
    assert response.status_code == 401


def test_explore_comments_requires_login():
    response = client.post(
        "/api/explore/nonexistent-id/comments",
        json={"text": "Тестовый комментарий"},
    )
    assert response.status_code == 401


def test_explore_comments_list_not_found():
    response = client.get("/api/explore/nonexistent-id/comments")
    assert response.status_code == 400


def test_create_payment_order_requires_login():
    response = client.post(
        "/api/payment/create-order",
        json={"package_id": "notes_1"},
    )
    assert response.status_code == 401


def test_create_payment_order_validation_error():
    response = client.post(
        "/api/payment/create-order",
        json={"package_id": {}},
    )
    assert response.status_code == 422


def test_admin_list_generations_includes_audio_urls():
    from backend.services.admin_service import AdminService
    rows = AdminService().list_generations(limit=5)
    assert isinstance(rows, list)
    for r in rows:
        assert "music_url_a" in r
        assert "music_url_b" in r


def test_seo_occasion_pages_and_dynamic_sitemap():
    import uuid
    from backend.database.db import get_connection, init_db
    from backend.seo_pages import SEO_PAGES

    init_db()
    for slug in SEO_PAGES:
        resp = client.get(f"/{slug}")
        assert resp.status_code == 200
        assert f'<link rel="canonical" href="https://sozdaipesnu.ru/{slug}">' in resp.text
        assert resp.text.count("<h1") == 1
        assert "FAQPage" in resp.text
        assert "cdn.tailwindcss.com" not in resp.text
        assert "fonts.googleapis.com" not in resp.text
        assert client.head(f"/{slug}").status_code == 200

    home_html = client.get("/").text
    assert '"@type": "FAQPage"' in home_html
    assert "#cookieBanner{position:fixed;left:0;right:0;bottom:0;z-index:9990}" in home_html
    for slug in SEO_PAGES:
        assert f'href="/{slug}"' in home_html
    for expected_slug in ("pesnya-na-yubiley", "pesnya-na-14-fevralya", "pesnya-na-23-fevralya", "pesnya-na-8-marta", "skazka-po-foto"):
        assert expected_slug in SEO_PAGES
    for goal in ("landing_visit", "auth_success", "song_started", "song_ready", "art_started", "payment_start", "payment_success", "max_bot_click", "story_bot_click", "kids_lullaby_preset"):
        assert goal in home_html
    assert 'id="mobileTopChartBar"' in home_html
    assert "captureAdAttributionFromUrl" in home_html
    assert "Начать с ботом в MAX" in home_html
    assert 'id="ideaMaxHelperHint"' in home_html

    uid = f"seo-user-{uuid.uuid4()}"
    lid = str(uuid.uuid4())
    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, created_at)
                VALUES (?, 'seo@test.local', 'SeoAuthor', 0, '2026-12-22T10:00:00')
                """,
                (uid,),
            )
            conn.execute(
                """
                INSERT INTO user_library (
                    id, user_id, generation_id, title, variant, audio_url,
                    image_url, duration, lyrics, genre, purchased_at, published_at
                ) VALUES (?, ?, ?, 'SEO Хит', 'A', 'https://cdn.example/a.mp3', '', 180, '', 'Pop', '2026-12-22T10:00:00', '2026-12-22T11:00:00')
                """,
                (lid, uid, str(uuid.uuid4())),
            )

        sm = client.get("/sitemap.xml")
        assert sm.status_code == 200
        for slug in SEO_PAGES:
            assert f"https://sozdaipesnu.ru/{slug}</loc>" in sm.text
        assert f"https://sozdaipesnu.ru/t/{lid}</loc>" in sm.text

        track_page = client.get(f"/t/{lid}")
        assert track_page.status_code == 200
        assert '"@type": "MusicRecording"' in track_page.text

        podarok = client.get("/podarok")
        assert podarok.status_code == 200
        assert '<base href="/podarok-static/">' in podarok.text
        assert "buildLandingCtaUrl" in podarok.text
        assert "from_landing" in home_html
        assert podarok.text.count("<h1") == 1
        assert client.head("/podarok").status_code == 200
        assert client.get("/podarok-static/fonts/fonts.css").status_code == 200
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM user_library WHERE id = ?", (lid,))
            conn.execute("DELETE FROM users WHERE id = ?", (uid,))
