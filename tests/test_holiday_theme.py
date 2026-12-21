"""Тесты переключателя новогоднего оформления и облегчённого UI без регрессий."""

from __future__ import annotations

import pathlib
import uuid

from fastapi.testclient import TestClient

from backend.app import app
from backend.database.db import get_connection, init_db, utc_now
from backend.services import holiday_theme_gate
from backend.services.auth_service import AuthService

init_db()
client = TestClient(app)


def _create_user(*, is_admin: bool = False) -> tuple[str, str]:
    user_id = f"hol-{uuid.uuid4()}"
    email = f"holiday_{user_id[:14]}@example.com"
    now = utc_now()
    with get_connection() as conn:
        conn.execute("DELETE FROM users WHERE display_name = 'Тест Новый Год'")
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, balance, brushes, created_at)
            VALUES (?, ?, ?, 1, 0, ?)
            """,
            (user_id, email, f"НгТест-{user_id[:12]}", now),
        )
        if is_admin:
            conn.execute(
                """
                INSERT INTO admin_users (id, user_id, role, is_active, created_at)
                VALUES (?, ?, 'super_admin', 1, ?)
                """,
                (f"adm-{uuid.uuid4()}", user_id, now),
            )
    token = AuthService().create_session(user_id)
    return user_id, token


def _cleanup(user_id: str) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM admin_users WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


def test_holiday_theme_default_and_admin_toggle(monkeypatch, tmp_path):
    monkeypatch.setattr(
        holiday_theme_gate, "HOLIDAY_THEME_PATH", tmp_path / "holiday_theme.json"
    )
    reg_id, reg_tok = _create_user(is_admin=False)
    adm_id, adm_tok = _create_user(is_admin=True)
    try:
        # По умолчанию для гостей и пользователей активно новогоднее оформление
        assert client.get("/api/me").json()["holiday_theme"] == "newyear"
        assert (
            client.get("/api/me", cookies={AuthService.COOKIE_NAME: reg_tok}).json()[
                "holiday_theme"
            ]
            == "newyear"
        )

        # Гость и обычный пользователь не имеют доступа к админскому переключателю
        assert client.get("/api/admin/holiday-theme").status_code == 401
        assert (
            client.get(
                "/api/admin/holiday-theme",
                cookies={AuthService.COOKIE_NAME: reg_tok},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/admin/holiday-theme",
                json={"theme": "off"},
                cookies={AuthService.COOKIE_NAME: reg_tok},
            ).status_code
            == 403
        )

        # Админ читает и переключает в off -> /api/me сразу отражает смену
        g = client.get(
            "/api/admin/holiday-theme",
            cookies={AuthService.COOKIE_NAME: adm_tok},
        )
        assert g.status_code == 200
        assert g.json()["theme"] == "newyear"

        bad = client.post(
            "/api/admin/holiday-theme",
            json={"theme": "halloween"},
            cookies={AuthService.COOKIE_NAME: adm_tok},
        )
        assert bad.status_code == 400

        off_resp = client.post(
            "/api/admin/holiday-theme",
            json={"theme": "off"},
            cookies={AuthService.COOKIE_NAME: adm_tok},
        )
        assert off_resp.status_code == 200
        assert off_resp.json()["theme"] == "off"
        assert client.get("/api/me").json()["holiday_theme"] == "off"

        on_resp = client.post(
            "/api/admin/holiday-theme",
            json={"theme": "newyear"},
            cookies={AuthService.COOKIE_NAME: adm_tok},
        )
        assert on_resp.status_code == 200
        assert client.get("/api/me").json()["holiday_theme"] == "newyear"
    finally:
        _cleanup(reg_id)
        _cleanup(adm_id)


def test_holiday_ui_and_art_polish_present():
    root = pathlib.Path(__file__).resolve().parent.parent
    index_html = (root / "index.html").read_text(encoding="utf-8")
    admin_html = (root / "admin.html").read_text(encoding="utf-8")

    # Новогодний слой, снег и идеи во «Вдохновении»
    assert 'id="sfSnowLayer"' in index_html
    assert "/assets/ny-bg.webp" in index_html
    assert "applyHolidayTheme" in index_html
    assert "holidayIdeas" in index_html
    assert 'data-holiday="newyear"' in index_html
    assert 'name="holidayThemeMode"' in admin_html
    assert client.get("/assets/ny-bg.webp").status_code == 200

    # Две правки Арт-студии применены
    assert "artCoverFixedTag" not in index_html
    assert "Обратный обмен кистей в ноты невозможен" not in index_html
