"""Клиент sunoapi.org — основной канал Suno (ApiPass — резерв)."""

from __future__ import annotations

import re
import time
from typing import Any

import requests

from backend.logger import log
from backend.models import ProductionPlan, TrackVariant
from backend.services.suno_input import build_suno_custom_payload
from backend.settings import (
    DEFAULT_MODEL_VERSION,
    SITE_URL,
    SUNOAPI_MODEL_VERSION,
    SUNOAPI_ORG_API_KEY,
    SUNOAPI_ORG_BASE,
)

_SUCCESS_STATES = {"success"}
_PENDING_STATES = {
    "pending",
    "text_success",
    "first_success",
    "generating",
}
_FAIL_STATES = {
    "create_task_failed",
    "generate_audio_failed",
    "callback_exception",
    "sensitive_word_error",
    "failed",
    "fail",
}
_GENDER_WORD = re.compile(
    r"\b(?:male|female|man|woman|boy|girl|мужск\w*|женск\w*)\b",
    re.IGNORECASE,
)


def style_without_gender(style: str) -> str:
    """Пол в строке звучания забивает сохранённый голос. Язык песни оставляем."""
    text = _GENDER_WORD.sub(" ", style or "")
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s*,\s*", ", ", text)
    text = re.sub(r"(?:,\s*){2,}", ", ", text)
    text = text.strip(" ,")
    if text:
        return text
    return "sung in Russian, native Russian vocals"


class SunoApiOrgClient:
    PROVIDER = "sunoapi"

    def __init__(self) -> None:
        self._headers = {
            "Authorization": f"Bearer {SUNOAPI_ORG_API_KEY}",
            "Content-Type": "application/json",
        }

    def _ensure_key(self) -> None:
        if not SUNOAPI_ORG_API_KEY:
            raise RuntimeError("SUNOAPI_ORG_API_KEY is not configured")

    @staticmethod
    def _callback_url() -> str:
        return f"{SITE_URL.rstrip('/')}/api/webhooks/sunoapi"

    @staticmethod
    def _normalize_model(model_version: str) -> str:
        version = (
            (model_version or SUNOAPI_MODEL_VERSION or "V6_1")
            .strip()
            .upper()
            .replace(".", "_")
            .replace("-", "_")
            .replace(" ", "_")
        )
        allowed = {
            "V6_1",
            "V6_1_WILD",
            "V6",
            "V6_WILD",
            "V6_MINI",
            "V5_5",
            "V5",
            "V4_5PLUS",
            "V4_5ALL",
            "V4_5",
            "V4",
        }
        if version in allowed:
            return version
        if version.startswith("V6_1"):
            return "V6_1"
        if version.startswith("V6"):
            return "V6"
        if version.startswith("V5"):
            return "V5_5"
        return "V6_1"

    def create_task(
        self,
        *,
        lyrics: str,
        style: str,
        title: str,
        plan: ProductionPlan,
    ) -> str:
        self._ensure_key()

        fields = build_suno_custom_payload(
            lyrics=lyrics, style=style, title=title, plan=plan
        )
        from backend.utils.suno_payload import clamp_suno_duration

        voice_id = ""
        raw_model = (
            SUNOAPI_MODEL_VERSION
            if (not plan.model_version or plan.model_version == DEFAULT_MODEL_VERSION)
            else plan.model_version
        )
        payload = {
            **fields,
            "duration": clamp_suno_duration(plan.duration_sec),
            "model": self._normalize_model(raw_model),
            "callBackUrl": self._callback_url(),
        }
        if voice_id:
            payload.pop("vocalGender", None)
            payload["style"] = style_without_gender(str(payload.get("style") or ""))
            payload["personaId"] = voice_id
            payload["personaModel"] = "voice_persona"

        log.info(
            "sunoapi.org create: title=%s, model=%s, duration=%s, "
            "style_len=%s, lyrics_len=%s, voice=%s",
            fields["title"][:40],
            payload["model"],
            payload["duration"],
            len(fields["style"]),
            len(fields["prompt"]),
            "yes" if voice_id else "no",
        )

        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                response = requests.post(
                    f"{SUNOAPI_ORG_BASE}/generate",
                    headers=self._headers,
                    json=payload,
                    timeout=90,
                )
                response.raise_for_status()
                body = response.json()
                if body.get("code") not in (None, 200):
                    if voice_id:
                        log.warning("sunoapi voice song rejected")
                        raise ValueError(
                            "Песня вашим голосом сейчас не запустилась. Ноту вернули."
                        )
                    raise RuntimeError(
                        f"sunoapi.org error {body.get('code')}: {body.get('msg')}"
                    )
                task_id = (body.get("data") or {}).get("taskId")
                if not task_id:
                    if voice_id:
                        raise RuntimeError("voice song has no task")
                    raise RuntimeError("sunoapi.org did not return taskId")
                log.info("sunoapi.org task created: %s", task_id)
                return str(task_id)
            except requests.exceptions.Timeout as exc:
                last_error = exc
                if voice_id:
                    log.warning("sunoapi voice song timeout (attempt %s/3)", attempt)
                else:
                    log.warning("sunoapi.org create timeout (attempt %s/3)", attempt)
                if attempt < 3:
                    time.sleep(2)
                    continue
            except requests.exceptions.RequestException as exc:
                last_error = exc
                if voice_id:
                    log.warning(
                        "sunoapi voice song failed (attempt %s/3)", attempt
                    )
                else:
                    log.warning(
                        "sunoapi.org create failed (attempt %s/3): %s", attempt, exc
                    )
                if attempt < 3:
                    time.sleep(2)
                    continue
                break

        if voice_id:
            log.warning("sunoapi voice song failed")
            raise ValueError(
                "Песня вашим голосом сейчас не запустилась. Ноту вернули."
            )
        if last_error:
            raise last_error
        raise RuntimeError("sunoapi.org create failed")

    def voice_validate(self, *, voice_url: str) -> str:
        data = self._voice_json(
            "POST",
            "/voice/validate",
            json={
                "voiceUrl": voice_url,
                "vocalStartS": 0,
                "vocalEndS": 10,
                "language": "ru",
            },
        )
        return str(data.get("taskId") or "").strip()

    def voice_validate_info(self, task_id: str) -> dict[str, Any]:
        return self._voice_json(
            "GET",
            "/voice/validate-info",
            params={"taskId": task_id},
        )

    def voice_generate(self, *, task_id: str, verify_url: str) -> str:
        data = self._voice_json(
            "POST",
            "/voice/generate",
            json={
                "taskId": task_id,
                "verifyUrl": verify_url,
                "voiceName": "Мой голос",
                "singerSkillLevel": "beginner",
            },
        )
        return str(data.get("taskId") or "").strip()

    def voice_record_info(self, task_id: str) -> dict[str, Any]:
        return self._voice_json(
            "GET",
            "/voice/record-info",
            params={"taskId": task_id},
        )

    def _voice_json(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
    ) -> dict[str, Any]:
        self._ensure_key()
        response = requests.request(
            method,
            f"{SUNOAPI_ORG_BASE}{path}",
            headers=self._headers,
            json=json,
            params=params,
            timeout=25,
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise RuntimeError("voice response is empty")
        if body.get("code") not in (None, 200):
            log.warning("voice workshop rejected the step")
            raise RuntimeError("voice workshop rejected the step")
        data = body.get("data") or {}
        return data if isinstance(data, dict) else {}

    def get_status(self, task_id: str) -> dict[str, Any]:
        self._ensure_key()

        response = requests.get(
            f"{SUNOAPI_ORG_BASE}/generate/record-info",
            headers={"Authorization": f"Bearer {SUNOAPI_ORG_API_KEY}"},
            params={"taskId": task_id},
            timeout=45,
        )
        response.raise_for_status()
        body = response.json()
        if body.get("code") not in (None, 200):
            return {
                "state": "failed",
                "fail_code": str(body.get("code", "")),
                "fail_msg": body.get("msg") or "Ошибка sunoapi.org",
                "tracks": [],
                "progress_hint": "Генерация не удалась",
            }

        inner = body.get("data") or {}
        raw_status = (inner.get("status") or "unknown").lower()
        state = self._map_state(raw_status)

        result: dict[str, Any] = {
            "state": state,
            "fail_code": str(inner.get("errorCode") or ""),
            "fail_msg": inner.get("errorMessage") or "",
            "tracks": [],
            "progress_hint": self._progress_hint(raw_status),
        }

        if state == "success":
            response_block = inner.get("response") or {}
            songs = response_block.get("sunoData") or response_block.get("data") or []
            if isinstance(songs, list):
                for song in songs:
                    if not isinstance(song, dict):
                        continue
                    audio_url = song.get("audio_url") or song.get("audioUrl")
                    if not audio_url:
                        continue
                    result["tracks"].append(
                        TrackVariant(
                            id=str(song.get("id", "")),
                            audio_url=audio_url,
                            image_url=song.get("image_url")
                            or song.get("imageUrl")
                            or "",
                            duration=float(song.get("duration") or 0),
                        )
                    )

        if state == "failed" and not result["fail_msg"]:
            result["fail_msg"] = self._fail_message(raw_status)

        return result

    def get_credits(self) -> float | None:
        self._ensure_key()
        try:
            response = requests.get(
                f"{SUNOAPI_ORG_BASE}/generate/credit",
                headers={"Authorization": f"Bearer {SUNOAPI_ORG_API_KEY}"},
                timeout=20,
            )
            response.raise_for_status()
            body = response.json()
            if body.get("code") in (None, 200):
                return float(body.get("data") or 0)
        except requests.RequestException as exc:
            log.warning("sunoapi.org credits check failed: %s", exc)
        return None

    @staticmethod
    def _map_state(raw_status: str) -> str:
        if raw_status in _SUCCESS_STATES:
            return "success"
        if raw_status in _FAIL_STATES:
            return "failed"
        if raw_status in _PENDING_STATES:
            return "generating"
        return "generating"

    @staticmethod
    def _progress_hint(raw_status: str) -> str:
        hints = {
            "pending": "Задача в очереди...",
            "text_success": "Текст готов, создаём музыку...",
            "first_success": "Первый вариант почти готов...",
            "generating": "Создаём твой лучший трек...",
            "success": "Финальная обработка...",
            "sensitive_word_error": "Контент не прошёл модерацию",
        }
        return hints.get(raw_status, "Обрабатываем запрос...")

    @staticmethod
    def _fail_message(raw_status: str) -> str:
        messages = {
            "sensitive_word_error": "Текст или описание содержит запрещённые слова",
            "create_task_failed": "Не удалось создать задачу генерации",
            "generate_audio_failed": "Не удалось сгенерировать аудио",
            "callback_exception": "Ошибка обработки на стороне сервиса",
        }
        return messages.get(raw_status, "Не удалось создать трек")
