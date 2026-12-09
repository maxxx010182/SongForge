"""Ручная рассылка: черновик, живое число, очередь. Сама никому не уходит."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import backend.services.broadcast_service as broadcast_service
from backend.services.admin_service import PERMISSIONS
from backend.services.broadcast_service import (
    BroadcastError,
    audience_count,
    cancel,
    create_draft,
    drain_broadcasts,
    list_posts,
    queue_send,
)
from backend.services.max_api import outcome_kind


def _use_db(monkeypatch, path: Path):
    @contextmanager
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(broadcast_service, "get_connection", connect)
    monkeypatch.setattr(broadcast_service, "DATA_DIR", path.parent)
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE messenger_contacts (
                id TEXT PRIMARY KEY,
                max_user_id TEXT,
                messages_ok INTEGER NOT NULL DEFAULT 0,
                stopped_at TEXT,
                blocked_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
    return connect


def _add(connect, *, mid: str, ok: int = 1, stopped: str | None = None, blocked: str | None = None) -> str:
    contact_id = str(uuid.uuid4())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO messenger_contacts (
                id, max_user_id, messages_ok, stopped_at, blocked_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 't', 't')
            """,
            (contact_id, mid, ok, stopped, blocked),
        )
    return contact_id


def _jobs(connect, bid: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT max_user_id, status, error
            FROM broadcast_jobs
            WHERE broadcast_id = ?
            ORDER BY id
            """,
            (bid,),
        ).fetchall()
    return [dict(row) for row in rows]


class _Api:
    def __init__(self, kind: str = "ok", upload=None):
        self.kind = kind
        self.upload = {"token": "img-token"} if upload is None else upload
        self.sent: list[tuple] = []
        self.uploads = 0

    def upload_image(self, path: Path):
        self.uploads += 1
        return self.upload

    def post_outcome(self, *, user_id, text, image_payload=None, buttons=None):
        self.sent.append((str(user_id), text, image_payload, buttons))
        return self.kind


class _Messenger:
    def __init__(self, connect, *, with_studio_url: bool = True):
        self.connect = connect
        self.blocked: list[str] = []
        if not with_studio_url:
            self.studio_url = None

    def studio_url(self, contact: dict) -> str:
        return f"https://sozdaipesnu.ru/api/auth/max?m=tok-{contact['id']}"

    def mark_blocked(self, contact):
        self.blocked.append(contact["id"])
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE messenger_contacts
                SET messages_ok = 0, blocked_at = 'x'
                WHERE id = ?
                """,
                (contact["id"],),
            )


def _png() -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (32, 24), (180, 20, 20)).save(buf, format="PNG")
    return buf.getvalue()


def test_audience_skips_people_without_consent(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    _add(connect, mid="200", ok=0)
    _add(connect, mid="300", stopped="2026-12-02T10:00:00")
    _add(connect, mid="400", blocked="2026-12-02T10:00:00")
    _add(connect, mid="  ")
    assert audience_count() == 1


def test_draft_does_not_queue_and_wrong_number_does_not_send(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    _add(connect, mid="200", ok=0)
    draft = create_draft(text="для мамы, без подстановки", image=None, admin_id="admin")
    assert draft["status"] == "draft"
    assert draft["audience"] == 1
    assert _jobs(connect, draft["id"]) == []
    assert "image_payload" not in draft
    try:
        queue_send(broadcast_id=draft["id"], confirm=2)
    except BroadcastError as exc:
        assert exc.status == 409
        assert "1" in str(exc)
    else:
        raise AssertionError("wrong count was accepted")
    assert _jobs(connect, draft["id"]) == []
    queued = queue_send(broadcast_id=draft["id"], confirm=1)
    assert queued["status"] == "queued"
    assert [row["max_user_id"] for row in _jobs(connect, draft["id"])] == ["100"]
    try:
        queue_send(broadcast_id=draft["id"], confirm=1)
    except BroadcastError as exc:
        assert exc.status == 409
    else:
        raise AssertionError("second start was accepted")


def test_second_post_waits_until_the_first_finishes(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    first = create_draft(text="первое", image=None, admin_id="admin")
    second = create_draft(text="второе", image=None, admin_id="admin")
    queue_send(broadcast_id=first["id"], confirm=1)
    try:
        queue_send(broadcast_id=second["id"], confirm=1)
    except BroadcastError as exc:
        assert "другая" in str(exc)
    else:
        raise AssertionError("overlap was accepted")


def test_worker_sends_once_and_does_not_log_the_text(monkeypatch, tmp_path: Path, caplog):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    _add(connect, mid="101")
    phrase = "секретная фраза поста"
    draft = create_draft(text=phrase, image=None, admin_id="admin")
    queue_send(broadcast_id=draft["id"], confirm=2)
    api = _Api()
    caplog.set_level(logging.INFO)
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 2
    assert sorted(item[0] for item in api.sent) == ["100", "101"]
    assert {item[1] for item in api.sent} == {phrase}
    assert {item[2] for item in api.sent} == {None}
    assert api.uploads == 0
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 0
    assert len(api.sent) == 2
    listed = list_posts()
    assert listed[0]["status"] == "done"
    assert listed[0]["sent"] == 2
    assert "image_payload" not in listed[0]
    assert phrase not in caplog.text
    assert "batch" in caplog.text


def test_failed_image_does_not_send_text_only(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    draft = create_draft(text="с картинкой", image=_png(), admin_id="admin")
    assert draft["has_image"] is True
    saved = tmp_path / "broadcasts" / f"{draft['id']}.jpg"
    assert saved.is_file()
    assert saved.read_bytes()[:2] == b"\xff\xd8"
    queue_send(broadcast_id=draft["id"], confirm=1)
    api = _Api()
    api.upload = None
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 0
    assert api.sent == []
    assert list_posts()[0]["status"] == "failed"
    assert _jobs(connect, draft["id"])[0]["status"] == "skipped"


def test_image_is_uploaded_once_for_the_whole_queue(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    _add(connect, mid="101")
    draft = create_draft(text="общая картинка", image=_png(), admin_id="admin")
    queue_send(broadcast_id=draft["id"], confirm=2)
    api = _Api()
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0, limit=1) == 1
    assert api.uploads == 1
    assert api.sent[0][2] == {"token": "img-token"}
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 1
    assert api.uploads == 1
    assert len(api.sent) == 2
    blob = ""
    for row in list_posts():
        blob += str(row)
    assert "img-token" not in blob


def test_closed_chat_is_not_retried(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    contact_id = _add(connect, mid="100")
    draft = create_draft(text="проверка", image=None, admin_id="admin")
    queue_send(broadcast_id=draft["id"], confirm=1)
    messenger = _Messenger(connect)
    api = _Api(kind="closed")
    assert drain_broadcasts(api=api, messenger=messenger, pause=0) == 0
    assert messenger.blocked == [contact_id]
    assert _jobs(connect, draft["id"])[0]["status"] == "failed"
    assert drain_broadcasts(api=api, messenger=messenger, pause=0) == 0
    assert len(api.sent) == 1
    assert audience_count() == 0


def test_stop_drops_people_who_left_and_cancel_sends_nothing(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    _add(connect, mid="100")
    _add(connect, mid="101")
    staying = create_draft(text="останется один", image=None, admin_id="admin")
    queue_send(broadcast_id=staying["id"], confirm=2)
    with connect() as conn:
        conn.execute(
            """
            UPDATE messenger_contacts
            SET messages_ok = 0, stopped_at = 'x'
            WHERE max_user_id = '101'
            """
        )
    api = _Api()
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 1
    assert [item[0] for item in api.sent] == ["100"]
    statuses = {row["max_user_id"]: row["status"] for row in _jobs(connect, staying["id"])}
    assert statuses == {"100": "sent", "101": "skipped"}

    later = create_draft(text="ещё одно", image=None, admin_id="admin")
    queue_send(broadcast_id=later["id"], confirm=1)
    stopped = cancel(broadcast_id=later["id"])
    assert stopped["status"] == "stopped"
    api = _Api()
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 0
    assert api.sent == []


def test_empty_and_long_text_are_refused(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "mail.db")
    try:
        create_draft(text="   ", image=None, admin_id="admin")
    except BroadcastError as exc:
        assert "текст" in str(exc).lower()
    else:
        raise AssertionError("empty text was saved")
    try:
        create_draft(text="а" * 2001, image=None, admin_id="admin")
    except BroadcastError as exc:
        assert "2000" in str(exc)
    else:
        raise AssertionError("long text was saved")


def test_outcome_marks_a_closed_chat_and_not_a_server_error():
    assert outcome_kind(200, {}) == "ok"
    assert outcome_kind(403, {}) == "closed"
    assert outcome_kind(400, {"code": "chat.denied"}) == "closed"
    assert outcome_kind(400, {"message": "bad image"}) == "fail"
    assert outcome_kind(401, {}) == "fail"
    assert outcome_kind(429, {}) == "fail"
    assert outcome_kind(500, {}) == "fail"


def test_only_admin_roles_can_mail():
    assert "admin" in PERMISSIONS["broadcast:write"]
    assert "super_admin" in PERMISSIONS["broadcast:write"]
    assert "support" not in PERMISSIONS["broadcast:write"]
    assert "readonly" not in PERMISSIONS["broadcast:write"]
    root = Path(__file__).resolve().parents[1]
    html = (root / "admin.html").read_text(encoding="utf-8")
    assert "Рассылка" in html
    assert "broadcast:write" in html
    assert "только открыл бота" in html
    assert "Отправить" in html


def test_support_route_is_refused():
    from fastapi.testclient import TestClient

    from backend.app import app, require_admin_user

    app.dependency_overrides[require_admin_user] = lambda: {
        "id": "user",
        "admin_id": "admin-row",
        "admin_role": "support",
        "email": "support@example.com",
    }
    try:
        client = TestClient(app)
        denied = client.get("/api/admin/broadcasts/audience")
        assert denied.status_code == 403
        app.dependency_overrides[require_admin_user] = lambda: {
            "id": "user",
            "admin_id": "admin-row",
            "admin_role": "admin",
            "email": "admin@example.com",
        }
        allowed = client.get("/api/admin/broadcasts/audience")
        assert allowed.status_code == 200
        assert isinstance(allowed.json().get("count"), int)
        posts = client.get("/api/admin/broadcasts")
        assert posts.status_code == 200
        assert isinstance(posts.json(), list)
    finally:
        app.dependency_overrides.clear()


def test_broadcast_attaches_studio_and_step_by_step_buttons(monkeypatch, tmp_path: Path):
    connect = _use_db(monkeypatch, tmp_path / "mail.db")
    contact_id = _add(connect, mid="555")
    draft = create_draft(text="новый релиз", image=None, admin_id="admin")
    queue_send(broadcast_id=draft["id"], confirm=1)
    api = _Api()
    assert drain_broadcasts(api=api, messenger=_Messenger(connect), pause=0) == 1
    assert len(api.sent) == 1
    buttons = api.sent[0][3]
    assert buttons == [
        [
            {
                "type": "link",
                "text": "🎙 Перейти в студию",
                "url": f"https://sozdaipesnu.ru/api/auth/max?m=tok-{contact_id}",
            }
        ],
        [
            {
                "type": "callback",
                "text": "🎵 Собрать песню по шагам",
                "payload": "nudge:start_over",
            }
        ],
    ]

    from backend.settings import SITE_URL

    second = create_draft(text="резервная ссылка", image=None, admin_id="admin")
    queue_send(broadcast_id=second["id"], confirm=1)
    api2 = _Api()
    assert drain_broadcasts(api=api2, messenger=_Messenger(connect, with_studio_url=False), pause=0) == 1
    assert api2.sent[0][3][0][0]["url"] == (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
    assert api2.sent[0][3][1][0]["payload"] == "nudge:start_over"


def test_max_api_post_outcome_encodes_image_and_inline_keyboard(monkeypatch):
    from backend.services.max_api import MaxApi

    captured: dict = {}

    def fake_call(self, method, path, *, params=None, json_body=None, quiet=False):
        captured["method"] = method
        captured["path"] = path
        captured["params"] = params
        captured["json_body"] = json_body
        captured["quiet"] = quiet
        return (200, {"message": {"body": {"mid": "1"}}})

    monkeypatch.setattr(MaxApi, "_call", fake_call)
    api = MaxApi(token="secret-token")
    buttons = [
        [{"type": "link", "text": "🎙 Перейти в студию", "url": "https://sozdaipesnu.ru/api/auth/max?m=1"}],
        [{"type": "callback", "text": "🎵 Собрать песню по шагам", "payload": "nudge:start_over"}],
    ]
    kind = api.post_outcome(
        user_id="42",
        text="Привет",
        image_payload={"token": "img-tok"},
        buttons=buttons,
    )
    assert kind == "ok"
    assert captured["method"] == "POST"
    assert captured["path"] == "/messages"
    assert captured["params"] == {"user_id": 42}
    assert captured["quiet"] is True
    assert captured["json_body"] == {
        "text": "Привет",
        "attachments": [
            {"type": "image", "payload": {"token": "img-tok"}},
            {"type": "inline_keyboard", "payload": {"buttons": buttons}},
        ],
    }


def test_broadcast_upload_compression_and_nginx_limit_present():
    root = Path(__file__).resolve().parents[1]
    html = (root / "admin.html").read_text(encoding="utf-8")
    assert "shrinkMailImage" in html
    assert "r.status===413" in html
    deploy = (root / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
    assert "ensure_upload_limit" in deploy
    assert "client_max_body_size 10m" in deploy
