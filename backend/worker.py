"""Фоновый worker: опрос Suno/ApiPass и заливка в S3."""

from __future__ import annotations

import time

from backend.logger import log
from backend.services.max_bot import MaxBot
from backend.services.music_poll_service import MusicPollService
from backend.settings import WORKER_POLL_INTERVAL_SEC

NUDGE_EVERY_SEC = 30
COPY_EVERY_SEC = 600


def run_forever() -> None:
    poll_service = MusicPollService()
    max_bot = MaxBot()
    last_nudge = 0.0
    last_copy = 0.0
    log.info(
        "SongForge worker started (poll interval=%ss)",
        WORKER_POLL_INTERVAL_SEC,
    )
    while True:
        task_ids = poll_service.list_active_task_ids()
        if task_ids:
            log.debug("Polling %s active task(s)", len(task_ids))
        for task_id in task_ids:
            try:
                poll_service.process_task(task_id)
            except Exception:
                log.exception("Worker task failed: %s", task_id)
        now = time.time()
        if now - last_nudge >= NUDGE_EVERY_SEC:
            last_nudge = now
            try:
                sent = max_bot.process_due_nudges()
                extra = max_bot.process_due_followups()
                if sent or extra:
                    log.info("MAX nudges sent: %s followups: %s", sent, extra)
            except Exception:
                log.exception("MAX nudge pass failed")
            try:
                from backend.services.broadcast_service import drain_broadcasts

                drain_broadcasts()
            except Exception:
                log.exception("MAX broadcast pass failed")
            try:
                from backend.services.studio_image_service import StudioImageService

                settled = StudioImageService().settle_pending()
                if settled:
                    log.info("Studio images settled: %s", settled)
            except Exception:
                log.exception("studio image settle pass failed")
            try:
                from backend.services.owner_alert import watch_stuck
                from backend.services.owner_events import watch_backup

                watch_stuck()
                watch_backup()
            except Exception:
                log.exception("owner alert pass failed")
        if now - last_copy >= COPY_EVERY_SEC:
            last_copy = now
            try:
                from backend.services.storage_service import StorageService

                storage = StorageService()
                saved = storage.retry_pending_copies()
                covers = storage.retry_pending_covers()
                if saved or covers:
                    log.info("Storage copies saved: %s covers: %s", saved, covers)
            except Exception:
                log.exception("storage copy pass failed")
            try:
                from backend.services.voice_service import VoiceService

                VoiceService().expire_idle()
            except Exception:
                log.exception("voice expiry pass failed")
        time.sleep(WORKER_POLL_INTERVAL_SEC)


if __name__ == "__main__":
    run_forever()