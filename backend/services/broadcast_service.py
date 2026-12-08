"""Ручная рассылка в бот Макс. Сама по датам не уходит.

Черновик хранит текст и одну картинку. Письма появляются только после
кнопки с живым числом получателей. Очередь разбирает воркер пачками.
Имя из анкеты в текст не подставляется. В журнал процесса текст не пишется.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from io import BytesIO
from pathlib import Path

from backend.database.db import get_connection, utc_now
from backend.logger import log
from backend.settings import DATA_DIR

TEXT_MAX = 2000
IMAGE_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MAX_SIDE = 1600
BATCH = 12

_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_LABELS = {
    "draft": "черновик",
    "queued": "в очереди",
    "sending": "уходит",
    "done": "ушло",
    "stopped": "остановлено",
    "failed": "не ушло",
}
_AUDIENCE = """
SELECT max_user_id
FROM messenger_contacts
WHERE messages_ok = 1
  AND (blocked_at IS NULL OR TRIM(blocked_at) = '')
  AND (stopped_at IS NULL OR TRIM(stopped_at) = '')
  AND max_user_id IS NOT NULL
  AND TRIM(max_user_id) != ''
GROUP BY max_user_id
ORDER BY max_user_id
"""
_STILL = """
SELECT id FROM messenger_contacts
WHERE max_user_id = ?
  AND messages_ok = 1
  AND (blocked_at IS NULL OR TRIM(blocked_at) = '')
  AND (stopped_at IS NULL OR TRIM(stopped_at) = '')
LIMIT 1
"""


def _broadcast_buttons(contact_id: str, messenger) -> list[list[dict]]:
    """Две обязательные кнопки под каждым постом рассылки."""
    studio_fn = getattr(messenger, "studio_url", None)
    if callable(studio_fn):
        studio_url = studio_fn({"id": contact_id})
    else:
        from backend.settings import SITE_URL

        studio_url = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
    return [
        [{"type": "link", "text": "🎙 Перейти в студию", "url": studio_url}],
        [{"type": "callback", "text": "🎵 Собрать песню по шагам", "payload": "nudge:start_over"}],
    ]


class BroadcastError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _check_id(value: str) -> str:
    bid = (value or "").strip().lower()
    if not _ID.match(bid):
        raise BroadcastError("Рассылка не найдена", status=404)
    return bid


def _clean_text(text: str) -> str:
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        raise BroadcastError("Напишите текст")
    if len(clean) > TEXT_MAX:
        raise BroadcastError(f"Текст длиннее {TEXT_MAX} знаков")
    return clean


def _image_path(bid: str) -> Path:
    bid = _check_id(bid)
    root = (DATA_DIR / "broadcasts").resolve()
    path = (root / f"{bid}.jpg").resolve()
    if path.parent != root:
        raise BroadcastError("Некорректный файл")
    return path


def _save_jpeg(raw: bytes, dest: Path) -> None:
    if not raw:
        raise BroadcastError("Файл картинки пустой")
    if len(raw) > IMAGE_MAX_BYTES:
        raise BroadcastError("Картинка больше 5 МБ")
    try:
        from PIL import Image, ImageOps

        img = Image.open(BytesIO(raw))
        img.load()
        img = ImageOps.exif_transpose(img)
    except BroadcastError:
        raise
    except Exception as exc:
        raise BroadcastError("Этот файл не открывается как картинка") from exc
    if img.mode != "RGB":
        img = img.convert("RGB")
    width, height = img.size
    if width < 8 or height < 8:
        raise BroadcastError("Картинка слишком маленькая")
    if width > IMAGE_MAX_SIDE or height > IMAGE_MAX_SIDE:
        img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, format="JPEG", quality=85, optimize=True)


def _ensure(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcasts (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            text TEXT NOT NULL,
            image_name TEXT NOT NULL DEFAULT '',
            image_payload TEXT NOT NULL DEFAULT '',
            audience INTEGER NOT NULL DEFAULT 0,
            sent INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcast_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            broadcast_id TEXT NOT NULL,
            max_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            sent_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_broadcast_jobs_user
        ON broadcast_jobs(broadcast_id, max_user_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_broadcast_jobs_pending
        ON broadcast_jobs(broadcast_id, status)
        """
    )


def _audience_ids(conn) -> list[str]:
    rows = conn.execute(_AUDIENCE).fetchall()
    return [str(row["max_user_id"]) for row in rows]


def _present(row) -> dict:
    status = str(row["status"] or "")
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "status": status,
        "label": _LABELS.get(status, status),
        "text": row["text"] or "",
        "has_image": bool(str(row["image_name"] or "").strip()),
        "audience": int(row["audience"] or 0),
        "sent": int(row["sent"] or 0),
        "failed": int(row["failed"] or 0),
        "skipped": int(row["skipped"] or 0),
        "error": row["error"] or "",
    }


def _get(conn, bid: str):
    return conn.execute(
        "SELECT * FROM broadcasts WHERE id = ?",
        (bid,),
    ).fetchone()


def _write_counts(conn, bid: str) -> None:
    rows = conn.execute(
        """
        SELECT status, COUNT(*) AS c
        FROM broadcast_jobs
        WHERE broadcast_id = ?
        GROUP BY status
        """,
        (bid,),
    ).fetchall()
    counts = {str(row["status"]): int(row["c"]) for row in rows}
    conn.execute(
        """
        UPDATE broadcasts
        SET sent = ?, failed = ?, skipped = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            counts.get("sent", 0),
            counts.get("failed", 0),
            counts.get("skipped", 0),
            utc_now(),
            bid,
        ),
    )


def _stop_unsent(conn, bid: str, error: str) -> None:
    conn.execute(
        """
        UPDATE broadcast_jobs
        SET status = 'skipped', error = 'image'
        WHERE broadcast_id = ? AND status = 'pending'
        """,
        (bid,),
    )
    conn.execute(
        """
        UPDATE broadcasts
        SET status = 'failed', error = ?, updated_at = ?
        WHERE id = ? AND status IN ('queued', 'sending')
        """,
        (error[:200], utc_now(), bid),
    )
    _write_counts(conn, bid)


def _mark_image_failed(bid: str, error: str) -> None:
    with get_connection() as conn:
        _ensure(conn)
        row = _get(conn, bid)
        if row is None or row["status"] not in {"queued", "sending"}:
            return
        _stop_unsent(conn, bid, error)


def _parse_payload(raw: str) -> dict | None:
    if not str(raw or "").strip():
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if isinstance(data, dict) and data:
        return data
    return None


def audience_count() -> int:
    with get_connection() as conn:
        _ensure(conn)
        return len(_audience_ids(conn))


def create_draft(*, text: str, image: bytes | None, admin_id: str) -> dict:
    clean = _clean_text(text)
    bid = str(uuid.uuid4())
    image_name = ""
    if image:
        dest = _image_path(bid)
        _save_jpeg(image, dest)
        image_name = dest.name
    now = utc_now()
    try:
        with get_connection() as conn:
            _ensure(conn)
            count = len(_audience_ids(conn))
            conn.execute(
                """
                INSERT INTO broadcasts (
                    id, created_at, updated_at, created_by, status, text,
                    image_name, image_payload, audience, sent, failed,
                    skipped, error
                ) VALUES (?, ?, ?, ?, 'draft', ?, ?, '', ?, 0, 0, 0, '')
                """,
                (bid, now, now, admin_id or "", clean, image_name, count),
            )
            return _present(_get(conn, bid))
    except Exception:
        if image_name:
            _image_path(bid).unlink(missing_ok=True)
        raise


def list_posts(*, limit: int = 30) -> list[dict]:
    cap = max(1, min(int(limit), 50))
    with get_connection() as conn:
        _ensure(conn)
        rows = conn.execute(
            """
            SELECT id, created_at, status, text, image_name,
                   audience, sent, failed, skipped, error
            FROM broadcasts
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (cap,),
        ).fetchall()
        return [_present(row) for row in rows]


def queue_send(*, broadcast_id: str, confirm: int) -> dict:
    bid = _check_id(broadcast_id)
    if type(confirm) is not int or confirm < 1:
        raise BroadcastError("Нужно число получателей")
    with get_connection() as conn:
        _ensure(conn)
        ids = _audience_ids(conn)
        if not ids:
            raise BroadcastError("Получателей нет")
        if len(ids) != confirm:
            raise BroadcastError(
                f"Сейчас получателей {len(ids)}. Обновите число и нажмите ещё раз.",
                status=409,
            )
        now = utc_now()
        claimed = conn.execute(
            """
            UPDATE broadcasts
            SET status = 'queued', audience = ?, updated_at = ?, error = ''
            WHERE id = ? AND status = 'draft'
              AND NOT EXISTS (
                SELECT 1 FROM broadcasts AS other
                WHERE other.status IN ('queued', 'sending')
              )
            """,
            (len(ids), now, bid),
        )
        if claimed.rowcount != 1:
            row = _get(conn, bid)
            if row is None:
                raise BroadcastError("Рассылка не найдена", status=404)
            busy = conn.execute(
                """
                SELECT id FROM broadcasts
                WHERE status IN ('queued', 'sending') AND id != ?
                """,
                (bid,),
            ).fetchone()
            if busy:
                raise BroadcastError("Уже идёт другая рассылка", status=409)
            raise BroadcastError("Эта рассылка уже запущена", status=409)
        conn.executemany(
            """
            INSERT INTO broadcast_jobs (
                broadcast_id, max_user_id, status, error, sent_at
            ) VALUES (?, ?, 'pending', '', '')
            """,
            [(bid, uid) for uid in ids],
        )
        _write_counts(conn, bid)
        return _present(_get(conn, bid))


def cancel(*, broadcast_id: str) -> dict:
    bid = _check_id(broadcast_id)
    with get_connection() as conn:
        _ensure(conn)
        row = _get(conn, bid)
        if row is None:
            raise BroadcastError("Рассылка не найдена", status=404)
        if row["status"] not in {"queued", "sending"}:
            raise BroadcastError("Эту рассылку уже не остановить", status=409)
        conn.execute(
            """
            UPDATE broadcast_jobs
            SET status = 'skipped', error = 'stopped'
            WHERE broadcast_id = ? AND status = 'pending'
            """,
            (bid,),
        )
        conn.execute(
            """
            UPDATE broadcasts
            SET status = 'stopped', updated_at = ?
            WHERE id = ? AND status IN ('queued', 'sending')
            """,
            (utc_now(), bid),
        )
        _write_counts(conn, bid)
        return _present(_get(conn, bid))


def image_file(broadcast_id: str) -> Path | None:
    bid = _check_id(broadcast_id)
    with get_connection() as conn:
        _ensure(conn)
        row = _get(conn, bid)
        if row is None or not str(row["image_name"] or "").strip():
            return None
    path = _image_path(bid)
    if not path.is_file():
        return None
    return path


def _send_one(
    *,
    bid: str,
    job_id: int,
    uid: str,
    text: str,
    payload: dict | None,
    api,
    messenger,
) -> int:
    with get_connection() as conn:
        live = conn.execute(
            "SELECT status FROM broadcasts WHERE id = ?",
            (bid,),
        ).fetchone()
        if live is None or live["status"] not in {"queued", "sending"}:
            return 0
        job = conn.execute(
            "SELECT status FROM broadcast_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if job is None or job["status"] != "pending":
            return 0
        person = conn.execute(_STILL, (uid,)).fetchone()
        if person is None:
            conn.execute(
                """
                UPDATE broadcast_jobs
                SET status = 'skipped', error = 'left'
                WHERE id = ? AND status = 'pending'
                """,
                (job_id,),
            )
            return 0
        contact_id = person["id"]
    buttons = _broadcast_buttons(contact_id, messenger)
    try:
        kind = api.post_outcome(
            user_id=uid,
            text=text,
            image_payload=payload,
            buttons=buttons,
        )
    except Exception:
        log.exception("MAX broadcast send failed")
        kind = "fail"
    if kind not in {"ok", "closed", "fail"}:
        kind = "fail"
    with get_connection() as conn:
        if kind == "ok":
            conn.execute(
                """
                UPDATE broadcast_jobs
                SET status = 'sent', error = '', sent_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (utc_now(), job_id),
            )
            return 1
        conn.execute(
            """
            UPDATE broadcast_jobs
            SET status = 'failed', error = ?
            WHERE id = ? AND status = 'pending'
            """,
            ("closed" if kind == "closed" else "fail", job_id),
        )
    if kind == "closed":
        try:
            messenger.mark_blocked({"id": contact_id, "max_user_id": uid})
        except Exception:
            log.exception("MAX broadcast block mark failed")
    return 0


def drain_broadcasts(
    *,
    limit: int = BATCH,
    api=None,
    messenger=None,
    pause: float = 0.35,
) -> int:
    """Отправить пачку. Текст поста в журнал не попадает."""
    cap = max(1, min(int(limit), 30))
    if api is None:
        from backend.services.max_api import MaxApi

        api = MaxApi()
    if messenger is None:
        from backend.services.messenger_service import MessengerService

        messenger = MessengerService()
    with get_connection() as conn:
        _ensure(conn)
        row = conn.execute(
            """
            SELECT *
            FROM broadcasts
            WHERE status IN ('queued', 'sending')
            ORDER BY updated_at ASC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return 0
        snapshot = {key: row[key] for key in row.keys()}
    bid = str(snapshot["id"])
    name = str(snapshot.get("image_name") or "").strip()
    payload = _parse_payload(str(snapshot.get("image_payload") or ""))
    if name and payload is None and str(snapshot.get("image_payload") or "").strip():
        _mark_image_failed(bid, "Картинка не читается. Письма не ушли.")
        return 0
    if name and payload is None:
        path = _image_path(bid)
        if not path.is_file():
            _mark_image_failed(bid, "Картинки нет. Письма не ушли.")
            return 0
        try:
            uploaded = api.upload_image(path)
        except Exception:
            log.exception("MAX broadcast image upload failed")
            uploaded = None
        if not isinstance(uploaded, dict) or not uploaded:
            _mark_image_failed(bid, "Картинка не принята. Письма не ушли.")
            return 0
        payload = uploaded
    with get_connection() as conn:
        current = _get(conn, bid)
        if current is None or current["status"] not in {"queued", "sending"}:
            return 0
        now = utc_now()
        if name:
            stored = conn.execute(
                """
                UPDATE broadcasts
                SET image_payload = ?, status = 'sending', updated_at = ?
                WHERE id = ? AND status IN ('queued', 'sending')
                """,
                (json.dumps(payload, ensure_ascii=False), now, bid),
            )
        else:
            stored = conn.execute(
                """
                UPDATE broadcasts
                SET status = 'sending', updated_at = ?
                WHERE id = ? AND status IN ('queued', 'sending')
                """,
                (now, bid),
            )
        if stored.rowcount != 1:
            return 0
        jobs = conn.execute(
            """
            SELECT id, max_user_id
            FROM broadcast_jobs
            WHERE broadcast_id = ? AND status = 'pending'
            ORDER BY id
            LIMIT ?
            """,
            (bid, cap),
        ).fetchall()
        queued = [(int(job["id"]), str(job["max_user_id"])) for job in jobs]
        text = str(current["text"] or "")
    sent = 0
    for index, (job_id, uid) in enumerate(queued):
        if index and pause:
            time.sleep(pause)
        sent += _send_one(
            bid=bid,
            job_id=job_id,
            uid=uid,
            text=text,
            payload=payload if name else None,
            api=api,
            messenger=messenger,
        )
    with get_connection() as conn:
        _write_counts(conn, bid)
        left = conn.execute(
            """
            SELECT COUNT(*) AS c FROM broadcast_jobs
            WHERE broadcast_id = ? AND status = 'pending'
            """,
            (bid,),
        ).fetchone()["c"]
        if int(left) == 0:
            conn.execute(
                """
                UPDATE broadcasts
                SET status = 'done', updated_at = ?
                WHERE id = ? AND status = 'sending'
                """,
                (utc_now(), bid),
            )
        log.info("MAX broadcast batch ok=%s", sent)
    return sent
