"""Клиент СОЮЗ (api.souz.ai/v1) для генерации обложек и открыток."""

from __future__ import annotations

from typing import Any

import requests

from backend.logger import log
from backend.settings import SOUZ_API_KEY, SOUZ_BASE


class SouzImageError(RuntimeError):
    """Ошибка API СОЮЗ с кодом причины и HTTP-статусом."""

    def __init__(self, message: str, *, status_code: int = 502, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class SouzImageClient:
    """Обёртка над /v1/images/generations, /v1/jobs/{id} и /v1/files."""

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None) -> None:
        self._api_key = (SOUZ_API_KEY if api_key is None else api_key).strip()
        raw_base = (SOUZ_BASE if base_url is None else base_url).strip()
        self._base = (raw_base or "https://api.souz.ai/v1").rstrip("/")

    def configured(self) -> bool:
        return bool(self._api_key)

    def _auth_headers(self) -> dict[str, str]:
        if not self._api_key:
            raise SouzImageError("Ключ СОЮЗ не настроен", status_code=503, code="not_configured")
        return {"Authorization": f"Bearer {self._api_key}"}

    def upload_reference(self, *, filename: str, data: bytes, content_type: str) -> str:
        """Загрузить временный фото-референс в СОЮЗ и вернуть file_... идентификатор."""
        headers = self._auth_headers()
        safe_name = (filename or "reference.png").strip() or "reference.png"
        resp = requests.post(
            f"{self._base}/files",
            headers=headers,
            files={"file": (safe_name, data, content_type or "application/octet-stream")},
            timeout=45,
        )
        body = _json_body(resp)
        if resp.status_code not in {200, 201}:
            raise _build_error(resp.status_code, body, "Не удалось загрузить фото-референс")
        file_id = str(body.get("id") or "").strip()
        if not file_id:
            raise SouzImageError("СОЮЗ не вернул идентификатор файла", status_code=502, code="bad_file")
        return file_id

    def delete_file(self, file_id: str) -> None:
        """Удалить временный файл-референс из СОЮЗ после завершения задачи (152-ФЗ)."""
        fid = (file_id or "").strip()
        if not fid or not self._api_key:
            return
        try:
            resp = requests.delete(
                f"{self._base}/files/{fid}",
                headers=self._auth_headers(),
                timeout=15,
            )
            if resp.status_code not in {200, 204, 404}:
                log.info("souz delete_file=%s status=%s", fid, resp.status_code)
        except Exception:
            log.info("souz delete_file failed id=%s", fid)

    def create_image_job(
        self,
        *,
        model: str,
        prompt: str,
        aspect_ratio: str = "1:1",
        resolution: str = "1K",
        output_format: str = "original",
        references: list[str] | None = None,
        idempotency_key: str = "",
        async_mode: bool = True,
    ) -> dict[str, Any]:
        """Создать задачу генерации изображения в СОЮЗ."""
        headers = {
            **self._auth_headers(),
            "Content-Type": "application/json",
        }
        if async_mode:
            headers["Prefer"] = "respond-async"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key[:255]

        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt[:32000],
            "aspect_ratio": aspect_ratio or "auto",
            "resolution": resolution or "1K",
            "output_format": output_format or "original",
            "store": False,
        }
        if model == "gpt-image-2.5-flare":
            payload["quality"] = "medium"
        if references:
            payload["references"] = [r for r in references if r]

        resp = requests.post(
            f"{self._base}/images/generations",
            headers=headers,
            json=payload,
            timeout=90 if not async_mode else 30,
        )
        body = _json_body(resp)
        if resp.status_code not in {200, 202}:
            raise _build_error(resp.status_code, body, "Не удалось запустить генерацию изображения")

        normalized = _normalize_job(body)
        if not normalized["job_id"]:
            raise SouzImageError("СОЮЗ не вернул идентификатор задачи", status_code=502, code="bad_job")
        return normalized

    def get_job(self, job_id: str) -> dict[str, Any]:
        """Проверить статус задачи в СОЮЗ (GET /v1/jobs/{id})."""
        jid = (job_id or "").strip()
        if not jid:
            return {"job_id": "", "status": "failed", "url": "", "preview_url": "", "error_code": "missing_id", "error_message": ""}
        resp = requests.get(
            f"{self._base}/jobs/{jid}",
            headers=self._auth_headers(),
            timeout=20,
        )
        body = _json_body(resp)
        if resp.status_code == 404:
            return {
                "job_id": jid,
                "status": "failed",
                "url": "",
                "preview_url": "",
                "error_code": "not_found",
                "error_message": "Задача не найдена у провайдера",
            }
        if resp.status_code >= 400:
            raise _build_error(resp.status_code, body, "Ошибка проверки статуса генерации")
        return _normalize_job(body)


def _json_body(resp: requests.Response) -> dict[str, Any]:
    try:
        parsed = resp.json()
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _build_error(status_code: int, body: dict[str, Any], fallback: str) -> SouzImageError:
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    code = str(err.get("code") or err.get("type") or "").strip()
    raw_msg = str(err.get("message") or "").strip()
    log.warning("souz error http=%s code=%s msg=%s", status_code, code, raw_msg[:180])
    if code == "content_policy":
        msg = "Запрос отклонён правилами безопасности контента. Попробуйте смягчить описание."
    elif status_code == 402 or code in {"insufficient_balance", "balance_exceeded"}:
        msg = "Сервис генерации изображений временно перегружен. Попробуйте чуть позже."
    elif status_code == 400:
        msg = raw_msg or fallback
    else:
        msg = fallback
    return SouzImageError(msg, status_code=status_code, code=code)


def _normalize_job(body: dict[str, Any]) -> dict[str, Any]:
    job_id = str(body.get("id") or "").strip()
    raw_status = str(body.get("status") or "").strip().lower()
    if raw_status in {"completed", "succeeded"}:
        status = "completed"
    elif raw_status in {"failed", "cancelled", "canceled", "expired"}:
        status = "failed"
    else:
        status = "waiting"

    data = body.get("data")
    url = ""
    preview_url = ""
    if isinstance(data, list) and data and isinstance(data[0], dict):
        url = str(data[0].get("url") or "").strip()
        preview_url = str(data[0].get("preview_url") or "").strip()
    if status == "completed" and not url:
        status = "failed"

    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    return {
        "job_id": job_id,
        "status": status,
        "url": url,
        "preview_url": preview_url,
        "error_code": str(err.get("code") or "").strip(),
        "error_message": str(err.get("message") or "").strip(),
        "price_micro": body.get("price"),
        "channel": str(body.get("channel") or "").strip(),
    }
