import csv
import io
import uuid

from fastapi.testclient import TestClient

from backend.app import app
from backend.database.db import get_connection, init_db
from backend.seo_pages import render_seo_page
from backend.services.attribution_service import (
    export_yandex_offline_conversions_csv,
    list_attribution_summary,
    record_conversion,
    save_user_attribution,
)
from backend.services.auth_service import AuthService

client = TestClient(app)


def test_seo_skazka_po_foto_page_and_metrika_script():
    html = render_seo_page("skazka-po-foto", yandex_metrika_id="115283754")
    assert html.count("<h1") == 1
    assert 'var YM_ID = "115283754";' in html
    assert "&quot;115283754&quot;" not in html
    assert 'src="/assets/story-welcome.jpg"' in html
    assert 'data-sf-goal="story_bot_click"' in html
    assert 'data-sf-goal="kids_lullaby_preset"' in html
    assert 'id="sfSeoCookieBanner"' in html
    assert 'sf_ad_attrib' in html


def test_attribution_flow_and_offline_conversions_csv():
    init_db()
    uid = f"attrib-user-{uuid.uuid4()}"
    admin_uid = f"attrib-admin-{uuid.uuid4()}"
    order_id = f"ord-{uuid.uuid4()}"
    gen_id = f"gen-{uuid.uuid4()}"
    auth = AuthService()

    unauth = client.post("/api/attribution", json={"yclid": "y_anon", "utm_source": "yandex_direct"})
    assert unauth.status_code == 401

    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, created_at)
                VALUES (?, ?, 'AttribTestUser', 1, '2026-12-28T10:00:00+00:00')
                """,
                (uid, f"{uid}@test.local"),
            )
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, created_at)
                VALUES (?, ?, 'AttribAdmin', 1, '2026-12-28T10:00:00+00:00')
                """,
                (admin_uid, f"{admin_uid}@test.local"),
            )
            conn.execute(
                """
                INSERT INTO admin_users (id, user_id, role, is_active, created_at)
                VALUES (?, ?, 'super_admin', 1, '2026-12-28T10:00:00+00:00')
                """,
                (str(uuid.uuid4()), admin_uid),
            )

        user_token = auth.create_session(uid)
        client.cookies.set(AuthService.COOKIE_NAME, user_token)

        res1 = client.post(
            "/api/attribution",
            json={
                "yclid": "99887766554433",
                "utm_source": "yandex_direct",
                "utm_medium": "cpc",
                "utm_campaign": "search_podarok",
                "landing_path": "/skazka-po-foto",
            },
        )
        assert res1.status_code == 200
        assert res1.json()["saved"] is True

        # Повторный заход без yclid не должен затирать сохранённый yclid
        res2 = save_user_attribution(user_id=uid, yclid="", landing_path="/")
        assert res2["yclid"] is True

        assert record_conversion(user_id=uid, target="song_started", order_id=gen_id) is True
        assert record_conversion(user_id=uid, target="song_started", order_id=gen_id) is False
        assert record_conversion(user_id=uid, target="payment_success", price_rub=149, order_id=order_id) is True
        assert record_conversion(user_id=uid, target="payment_success", price_rub=149, order_id=order_id) is False

        csv_bytes = export_yandex_offline_conversions_csv()
        text = csv_bytes.decode("utf-8")
        assert not text.startswith("\ufeff")
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0] == ["Yclid", "Target", "DateTime", "Price", "Currency"]
        matched = [r for r in rows[1:] if r[0] == "99887766554433"]
        assert len(matched) == 2
        pay_row = next(r for r in matched if r[1] == "payment_success")
        assert pay_row[2].isdigit()
        assert pay_row[3] == "149.00"
        assert pay_row[4] == "RUB"
        song_row = next(r for r in matched if r[1] == "song_started")
        assert song_row[3] == ""
        assert song_row[4] == ""

        admin_token = auth.create_session(admin_uid)
        client.cookies.set(AuthService.COOKIE_NAME, admin_token)

        summary_resp = client.get("/api/admin/attribution")
        assert summary_resp.status_code == 200
        summary = summary_resp.json()
        assert summary["users_with_yclid"] >= 1
        assert summary["offline_ready_count"] >= 2
        assert isinstance(list_attribution_summary().get("by_source"), list)

        csv_resp = client.get("/api/admin/offline-conversions.csv")
        assert csv_resp.status_code == 200
        assert "Yclid,Target,DateTime,Price,Currency" in csv_resp.text
        assert "99887766554433" in csv_resp.text
    finally:
        client.cookies.clear()
        with get_connection() as conn:
            conn.execute("DELETE FROM ad_conversions WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM sessions WHERE user_id IN (?, ?)", (uid, admin_uid))
            conn.execute("DELETE FROM admin_users WHERE user_id = ?", (admin_uid,))
            conn.execute("DELETE FROM users WHERE id IN (?, ?)", (uid, admin_uid))
