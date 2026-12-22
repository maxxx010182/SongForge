"""Тесты админ-витрины: персоны и seed-лайки."""

import uuid

from backend.database.db import get_connection, init_db
from backend.services.showcase_admin_service import ShowcaseAdminService


def _seed_published_track(*, owner_id: str, title: str = "Тестовый хит") -> str:
    library_id = str(uuid.uuid4())
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO user_library (
                id, user_id, generation_id, title, variant, audio_url,
                image_url, duration, lyrics, genre, purchased_at, published_at
            ) VALUES (?, ?, ?, ?, 'A', 'https://cdn.example/a.mp3', '', 180, '', 'Pop', ?, ?)
            """,
            (
                library_id,
                owner_id,
                str(uuid.uuid4()),
                title,
                "2026-07-05T10:00:00",
                "2026-07-05T11:00:00",
            ),
        )
    return library_id


def test_personas_and_seed_likes_for_own_track():
    init_db()
    svc = ShowcaseAdminService()
    owner_id = f"owner-{uuid.uuid4()}"

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, balance, created_at, is_persona)
            VALUES (?, 'owner@test.local', 'Владелец', 0, '2026-07-05T10:00:00', 0)
            """,
            (owner_id,),
        )

    created = svc.create_personas(count=5)
    assert len(created) == 5
    assert svc.persona_count() >= 5
    plain_names = {"марина", "алексей", "катя", "денис", "оля", "игорь"}
    for row in created:
        name = (row["display_name"] or "").strip()
        assert len(name) >= 2
        assert name.casefold() not in plain_names

    library_id = _seed_published_track(owner_id=owner_id)
    result = svc.add_seed_likes(
        admin_user_id=owner_id,
        admin_role="admin",
        library_id=library_id,
        count=3,
    )
    assert result["added"] == 3
    assert result["likes"] == 3

    comment = svc.add_seed_comment(
        admin_user_id=owner_id,
        admin_role="admin",
        library_id=library_id,
        persona_id=created[0]["id"],
        text="Очень понравилось!",
    )
    assert comment["author_name"] == created[0]["display_name"]

    tracks = svc.list_showcase_tracks(
        admin_user_id=owner_id,
        admin_role="admin",
        limit=10,
    )
    row = next(t for t in tracks if t["id"] == library_id)
    assert row["likes"] == 3
    assert row["seed_likes"] == 3
    assert row["comments"] == 1

    cleared = svc.clear_seed_engagement(
        admin_user_id=owner_id,
        admin_role="admin",
        library_id=library_id,
    )
    assert cleared["likes_removed"] == 3
    assert cleared["comments_removed"] == 1
    assert cleared["likes"] == 0

    with get_connection() as conn:
        conn.execute("DELETE FROM track_comments WHERE library_id = ?", (library_id,))
        conn.execute("DELETE FROM track_likes WHERE library_id = ?", (library_id,))
        conn.execute("DELETE FROM user_library WHERE id = ?", (library_id,))
        conn.execute("DELETE FROM users WHERE COALESCE(is_persona, 0) = 1")
        conn.execute("DELETE FROM users WHERE id = ?", (owner_id,))


def test_admin_author_rename_only_affects_track():
    init_db()
    svc = ShowcaseAdminService()
    owner_id = f"owner-{uuid.uuid4()}"

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, balance, created_at)
            VALUES (?, 'owner@test.local', 'РеальныйНик', 0, '2026-07-05T10:00:00')
            """,
            (owner_id,),
        )

    library_id = _seed_published_track(owner_id=owner_id)
    result = svc.update_author_display_name(
        admin_user_id=owner_id,
        admin_role="admin",
        library_id=library_id,
        display_name="ПсевдонимНаПлощадке",
    )
    assert result["display_name"] == "ПсевдонимНаПлощадке"
    assert result["published_author_name"] == "ПсевдонимНаПлощадке"
    assert result["owner_display_name"] == "РеальныйНик"

    with get_connection() as conn:
        owner = conn.execute(
            "SELECT display_name FROM users WHERE id = ?",
            (owner_id,),
        ).fetchone()
        lib = conn.execute(
            "SELECT published_author_name FROM user_library WHERE id = ?",
            (library_id,),
        ).fetchone()

    assert owner["display_name"] == "РеальныйНик"
    assert lib["published_author_name"] == "ПсевдонимНаПлощадке"

    tracks = svc.list_showcase_tracks(
        admin_user_id=owner_id, admin_role="admin", limit=10
    )
    row = next(t for t in tracks if t["id"] == library_id)
    assert row["author_name"] == "ПсевдонимНаПлощадке"
    assert row["owner_display_name"] == "РеальныйНик"

    with get_connection() as conn:
        conn.execute("DELETE FROM user_library WHERE id = ?", (library_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (owner_id,))


def test_non_owner_cannot_boost_without_super_admin():
    init_db()
    svc = ShowcaseAdminService()
    owner_id = f"owner-{uuid.uuid4()}"
    other_id = f"other-{uuid.uuid4()}"

    with get_connection() as conn:
        for uid, email, name in (
            (owner_id, "o@test.local", "OwnerTest"),
            (other_id, "x@test.local", "OtherTest"),
        ):
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, created_at)
                VALUES (?, ?, ?, 0, '2026-07-05T10:00:00')
                """,
                (uid, email, name),
            )

    library_id = _seed_published_track(owner_id=owner_id)
    svc.create_personas(count=2)

    try:
        svc.add_seed_likes(
            admin_user_id=other_id,
            admin_role="admin",
            library_id=library_id,
            count=1,
        )
        raised = False
    except PermissionError:
        raised = True
    assert raised

    with get_connection() as conn:
        conn.execute("DELETE FROM user_library WHERE id = ?", (library_id,))
        conn.execute("DELETE FROM users WHERE id IN (?, ?)", (owner_id, other_id))
        conn.execute("DELETE FROM users WHERE COALESCE(is_persona, 0) = 1")


def test_explore_default_limit_exceeds_50_and_backfills_dead_covers(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from backend.services.cabinet_service import CabinetService
    from backend.services.souz_image_client import SouzImageClient
    from backend.services.storage_service import StorageService
    from backend.settings import UPLOADS_DIR

    init_db()
    monkeypatch.setattr(StorageService, "enabled", lambda self: False)

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600

    class _FakeResp:
        status_code = 200
        content = fake_png
        headers = {"content-type": "image/png"}

        def raise_for_status(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(SouzImageClient, "configured", lambda self: True)
    monkeypatch.setattr(
        SouzImageClient,
        "create_image_job",
        lambda self, **kw: {"job_id": "job-test", "status": "completed", "url": "https://img.example/cov.png"},
    )
    monkeypatch.setattr("backend.services.showcase_admin_service.requests.get", lambda *a, **kw: _FakeResp())

    svc = ShowcaseAdminService()
    cab = CabinetService()
    owner_id = f"owner-lim-{uuid.uuid4()}"
    old_gen_id = f"gen-oldcov-{uuid.uuid4()}"
    lib_ids: list[str] = []
    created_files: list[Path] = []

    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, created_at)
                VALUES (?, 'limit@test.local', 'LimitOwner', 0, '2026-07-05T10:00:00')
                """,
                (owner_id,),
            )
            for idx in range(55):
                lid = str(uuid.uuid4())
                lib_ids.append(lid)
                conn.execute(
                    """
                    INSERT INTO user_library (
                        id, user_id, generation_id, title, variant, audio_url,
                        image_url, duration, lyrics, genre, purchased_at, published_at
                    ) VALUES (?, ?, ?, ?, 'A', 'https://cdn.example/a.mp3', ?, 180, '', 'Pop', ?, ?)
                    """,
                    (
                        lid,
                        owner_id,
                        str(uuid.uuid4()),
                        f"Трек #{idx}",
                        "https://musicfile.removeai.ai/dead.jpg" if idx == 0 else "/assets/logo-256.png",
                        "2026-07-05T10:00:00",
                        f"2026-07-05T10:{idx:02d}:00",
                    ),
                )

            past_dt = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
            conn.execute(
                """
                INSERT INTO generations (
                    id, user_id, title, idea, style, status, music_url_a, image_url_a, created_at, purchased
                ) VALUES (?, ?, 'Старый Хит', 'огни города', 'Pop', 'success', 'https://cdn.example/old.mp3', 'https://musicfile.removeai.ai/old.jpg', ?, 0)
                """,
                (old_gen_id, owner_id, past_dt),
            )

        # 1) Default explore limit (>50 tracks are returned without dropping track #0)
        explore = cab.list_explore()
        found_ids = {item["id"] for item in explore}
        assert len(explore) >= 55
        assert all(lid in found_ids for lid in lib_ids)

        # 2) Publishing >14d demo with dead musicfile.removeai.ai cover auto-generates new cover
        pub = svc.publish_unclaimed_generation(
            admin_user_id=owner_id,
            admin_role="super_admin",
            generation_id=old_gen_id,
            variant="A",
            author_name="ТестАвтор",
        )
        assert pub["image_url"].startswith("/uploads/covers/")
        rel_pub = pub["image_url"].removeprefix("/uploads/")
        created_files.append(UPLOADS_DIR / rel_pub)
        assert (UPLOADS_DIR / rel_pub).is_file()

        # 3) Backfill fixes dead cover on already-published showcase track
        fix_res = svc.backfill_missing_covers(
            admin_user_id=owner_id,
            admin_role="admin",
            limit=5,
        )
        assert fix_res["fixed"] == 1
        with get_connection() as conn:
            repaired_row = conn.execute(
                "SELECT image_url FROM user_library WHERE id = ?",
                (lib_ids[0],),
            ).fetchone()
        assert repaired_row["image_url"].startswith("/uploads/covers/")
        created_files.append(UPLOADS_DIR / repaired_row["image_url"].removeprefix("/uploads/"))
    finally:
        with get_connection() as conn:
            for lid in lib_ids:
                conn.execute("DELETE FROM user_library WHERE id = ?", (lid,))
            conn.execute("DELETE FROM user_library WHERE generation_id = ?", (old_gen_id,))
            conn.execute("DELETE FROM generations WHERE id = ?", (old_gen_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (owner_id,))
        for p in created_files:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
