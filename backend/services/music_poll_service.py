"""Фоновый опрос ApiPass — не блокирует HTTP API."""

from __future__ import annotations

import json

from backend.logger import log
from backend.models import ProductionPlan, TrackVariant
from backend.services.music_provider_service import MusicProviderService
from backend.services.cabinet_service import CabinetService
from backend.services.generation_quota_service import GenerationQuotaService
from backend.services.history import HistoryService
from backend.services.job_queue import JobQueue
from backend.services.storage_service import StorageService
from backend import settings as sf_settings


def _chain_music(production: dict, *, provider: str, outcome: str, body: str) -> None:
    try:
        from backend.services.chain_log import note_music

        note_music(
            production_id=production.get("id") or "",
            user_id=production.get("user_id") or "",
            guest_id=production.get("guest_id") or "",
            provider=provider,
            outcome=outcome,
            body=body,
        )
    except Exception:
        log.warning("chain note was not saved")


def _note_music(production: dict, *, outcome: str, detail: str) -> None:
    try:
        from backend.services.attempt_log import note

        note(
            step="музыка",
            outcome=outcome,
            detail=detail,
            user_id=production.get("user_id") or "",
            guest_id=production.get("guest_id") or "",
            brief=production.get("title") or "песня",
        )
    except Exception:
        log.warning("attempt note was not saved")


def _plan_uses_own_voice(plan_json: str) -> bool:
    if "own_voice_id" not in (plan_json or ""):
        return False
    try:
        plan = ProductionPlan.model_validate(json.loads(plan_json or "{}"))
    except Exception:
        return False
    return bool((plan.own_voice_id or "").strip())


class MusicPollService:
    TERMINAL = {"success", "failed", "fail"}

    def __init__(self) -> None:
        self._music = MusicProviderService()
        self._history = HistoryService()
        self._quota = GenerationQuotaService()
        self._cabinet = CabinetService()
        self._storage = StorageService()
        self._queue = JobQueue()

    def list_active_task_ids(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []

        for item in self._queue.list_poll_tasks():
            task_id = item["task_id"]
            if task_id and task_id not in seen:
                seen.add(task_id)
                ordered.append(task_id)

        for row in self._history.list_generating_tasks():
            task_id = (row.get("task_id") or "").strip()
            if task_id and task_id not in seen:
                seen.add(task_id)
                ordered.append(task_id)

        return ordered

    def process_task(self, task_id: str) -> str:
        production = self._history.get_by_task(task_id) or {}
        production_id = production.get("id", "")
        row = self._history.get_by_id(production_id) if production_id else None

        if row:
            status = (row.get("status") or "").lower()
            if status == "success" and (row.get("music_url_a") or row.get("music_url_b")):
                self._queue.remove_poll(task_id=task_id)
                return "success"
            if status == "failed":
                self._queue.remove_poll(task_id=task_id)
                return "failed"

        provider = production.get("music_provider") or "apipass"
        active_task = (production.get("task_id") or task_id).strip() or task_id
        try:
            status = self._music.get_status(active_task, provider=provider)
        except Exception:
            log.exception("Music poll failed (%s): %s", provider, active_task)
            return "pending"

        state = (status.get("state") or "unknown").lower()
        progress_hint = status.get("progress_hint") or "Создаём твой лучший трек..."
        self._history.update_progress(task_id=active_task, progress_hint=progress_hint)

        if state == "success" and status.get("tracks"):
            tracks: list[TrackVariant] = []
            for item in status["tracks"]:
                if isinstance(item, TrackVariant):
                    tracks.append(item)
                else:
                    tracks.append(TrackVariant.model_validate(item))
            self._history.update_task_result(
                task_id=active_task,
                status="success",
                tracks=tracks,
                progress_hint=progress_hint,
            )
            if production_id:
                self._storage.copy_generation(production_id)
                try:
                    self._storage.copy_covers(production_id)
                except Exception:
                    log.exception("cover copy failed: %s", production_id)
                if not self._cabinet.complete_prepaid_generation(production_id):
                    self._cabinet.sync_library_audio_from_generation(production_id)
                user_id = (production.get("user_id") or "").strip()
                if user_id:
                    try:
                        from backend.services.messenger_service import MessengerService

                        MessengerService().on_generation_ready(
                            user_id=user_id,
                            generation_id=production_id,
                        )
                    except Exception:
                        log.exception("MAX ready followup failed for %s", production_id)
            self._queue.remove_poll(task_id=task_id)
            if active_task != task_id:
                self._queue.remove_poll(task_id=active_task)
            _note_music(
                production,
                outcome="готова",
                detail="",
            )
            _chain_music(
                production,
                provider=provider,
                outcome="готова",
                body="Песня спета.",
            )
            return "success"

        if state in {"fail", "failed"}:
            _note_music(
                production,
                outcome="отказала",
                detail=status.get("fail_msg", "") or "Не удалось создать трек",
            )
            _chain_music(
                production,
                provider=provider,
                outcome="отказала",
                body=status.get("fail_msg", "") or "Не удалось создать трек",
            )
            if self._handoff_to_apipass(production, active_task):
                return "pending"
            self._history.update_task_result(
                task_id=active_task,
                status="failed",
                tracks=[],
                fail_code=status.get("fail_code", ""),
                fail_msg=status.get("fail_msg", "") or "Не удалось создать трек",
                progress_hint=progress_hint,
            )
            if production_id:
                self._quota.refund_if_charged(
                    production_id=production_id,
                    user_id=production.get("user_id"),
                )
                self._quota.refund_trial_on_failed(production_id=production_id)
                try:
                    from backend.services.story_service import StoryService

                    StoryService().release_song_gift_for_generation(production_id)
                except Exception:
                    log.exception("story gift release failed: %s", production_id)
            self._queue.remove_poll(task_id=task_id)
            if active_task != task_id:
                self._queue.remove_poll(task_id=active_task)
            return "failed"

        return "pending"

    def _handoff_to_apipass(self, production: dict, failed_task_id: str) -> bool:
        """Suno принял задачу и сломался — один раз та же песня через ApiPass."""
        mode = (sf_settings.MUSIC_PROVIDER or "").strip().lower()
        if mode not in {"fallback_suno", "fallback"}:
            return False
        if not (sf_settings.APIPASS_API_KEY or "").strip():
            return False
        provider = (production.get("music_provider") or "").strip().lower()
        if provider != "sunoapi":
            return False
        if _plan_uses_own_voice(production.get("plan_json") or ""):
            log.info("Voice song stays on the main workshop")
            return False
        production_id = (production.get("id") or "").strip()
        if not production_id:
            return False
        if int(production.get("music_fallback") or 0):
            row = self._history.get_by_id(production_id) or {}
            status = (row.get("status") or "").lower()
            return status != "failed"

        if not self._history.claim_music_fallback(production_id):
            row = self._history.get_by_id(production_id) or {}
            status = (row.get("status") or "").lower()
            return status != "failed"

        title = (production.get("title") or "Моя песня").strip() or "Моя песня"
        lyrics = production.get("lyrics") or ""
        style = production.get("style") or ""
        try:
            plan = ProductionPlan.model_validate(
                json.loads(production.get("plan_json") or "{}")
            )
        except Exception:
            plan = ProductionPlan()

        try:
            new_id = self._music.create_on(
                "apipass",
                lyrics=lyrics,
                style=style,
                title=title,
                plan=plan,
            )
        except Exception as exc:
            log.exception(
                "ApiPass reserve failed after sunoapi task %s",
                failed_task_id,
            )
            _chain_music(
                production,
                provider="apipass",
                outcome="ошибка",
                body=str(exc),
            )
            return False

        self._history.switch_to_reserve_task(
            production_id=production_id,
            old_task_id=failed_task_id,
            new_task_id=str(new_id),
            music_provider="apipass",
        )
        self._queue.remove_poll(task_id=failed_task_id)
        self._queue.enqueue_poll(
            task_id=str(new_id),
            production_id=production_id,
            music_provider="apipass",
        )
        log.warning(
            "Music provider fallback: apipass after sunoapi fail %s -> %s",
            failed_task_id,
            new_id,
        )
        _note_music(production, outcome="запущена", detail="apipass")
        _chain_music(
            production,
            provider="apipass",
            outcome="запущена",
            body=f"Запасная ApiPass. Номер: {new_id}",
        )
        return True