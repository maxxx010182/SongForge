"""Фоновый worker: опрос Suno/ApiPass и заливка в S3."""

from __future__ import annotations

import threading
import time

from backend.logger import log
from backend.services.max_bot import MaxBot
from backend.services.music_poll_service import MusicPollService
from backend.services.story_max_bot import StoryMaxBot
from backend.services.story_service import StoryService
from backend.services.telegram_bot import TelegramBot, telegram_polling_enabled
from backend.settings import WORKER_POLL_INTERVAL_SEC

NUDGE_EVERY_SEC = 30
COPY_EVERY_SEC = 600
MAX_STORY_WORKERS = 2

_STORY_THREADS_LOCK = threading.Lock()
_STORY_ACTIVE_THREADS = 0


def _spawn_story_book(story_bot: StoryMaxBot, book: dict) -> None:
    global _STORY_ACTIVE_THREADS

    def _run() -> None:
        global _STORY_ACTIVE_THREADS
        try:
            story_bot.deliver_queued_book(book)
        except Exception:
            log.exception("Story worker book failed: %s", book.get("id"))
        finally:
            with _STORY_THREADS_LOCK:
                _STORY_ACTIVE_THREADS = max(0, _STORY_ACTIVE_THREADS - 1)

    with _STORY_THREADS_LOCK:
        _STORY_ACTIVE_THREADS += 1
    threading.Thread(
        target=_run,
        name=f"story-{str(book.get('id') or '')[:8]}",
        daemon=True,
    ).start()


def process_due_story_jobs(
    *,
    story_service: StoryService | None = None,
    story_bot: StoryMaxBot | None = None,
    sync: bool = False,
) -> int:
    svc = story_service or StoryService()
    bot = story_bot or StoryMaxBot(story=svc)
    started = 0
    while True:
        with _STORY_THREADS_LOCK:
            busy = _STORY_ACTIVE_THREADS >= MAX_STORY_WORKERS
        if busy and not sync:
            break
        book = svc.claim_next_queued_book()
        if not book:
            break
        started += 1
        if sync:
            bot.deliver_queued_book(book)
        else:
            _spawn_story_book(bot, book)
    return started


def run_forever() -> None:
    poll_service = MusicPollService()
    max_bot = MaxBot()
    telegram_bot = TelegramBot()
    if telegram_bot.api.configured() and telegram_polling_enabled():
        threading.Thread(
            target=telegram_bot.poll_updates_forever,
            name="telegram-poll",
            daemon=True,
        ).start()
    story_service = StoryService()
    story_bot = StoryMaxBot(story=story_service)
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
        try:
            started_books = process_due_story_jobs(
                story_service=story_service,
                story_bot=story_bot,
            )
            if started_books:
                log.info("Story books claimed for generation: %s", started_books)
        except Exception:
            log.exception("Story job claim failed")
        now = time.time()
        if now - last_nudge >= NUDGE_EVERY_SEC:
            last_nudge = now
            try:
                sent = max_bot.process_due_nudges()
                extra = max_bot.process_due_followups()
                tg_nudged = telegram_bot.process_due_nudges()
                tg_extra = telegram_bot.process_due_followups()
                story_nudged = story_bot.process_due_nudges()
                if sent or extra or tg_nudged or tg_extra or story_nudged:
                    log.info(
                        "Bot nudges sent: max=%s+%s tg=%s+%s story=%s",
                        sent,
                        extra,
                        tg_nudged,
                        tg_extra,
                        story_nudged,
                    )
            except Exception:
                log.exception("Messenger nudge pass failed")
            try:
                from backend.services.broadcast_service import drain_broadcasts

                drain_broadcasts()
            except Exception:
                log.exception("MAX broadcast pass failed")
            try:
                from backend.services.email_followup_service import EmailFollowupService

                emailed = EmailFollowupService().process_due()
                if emailed:
                    log.info("Email followups sent: %s", emailed)
            except Exception:
                log.exception("Email followup pass failed")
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