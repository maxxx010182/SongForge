"""3-уровневый движок генерации иллюстраций с фото-референсами и 152-ФЗ автоочисткой."""

from __future__ import annotations

import secrets
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Iterable

import requests
from PIL import Image

from backend.database.db import get_connection, utc_now
from backend.logger import log
from backend.services.kie_image_client import KieImageClient
from backend.services.souz_image_client import SouzImageClient, SouzImageError
from backend.settings import SITE_URL

_MAX_IMAGE_BYTES = 25 * 1024 * 1024
_POLL_TIMEOUT_SEC = 180
_TEMP_REF_TTL_MIN = 20


class StoryImageError(RuntimeError):
    """Ошибка генерации иллюстрации после всех 3 уровней резерва."""


def _validate_image_bytes(raw: bytes) -> bytes:
    if not raw or len(raw) < 1000 or len(raw) > _MAX_IMAGE_BYTES:
        raise StoryImageError("Получен пустой или повреждённый файл изображения")
    with Image.open(BytesIO(raw)) as img:
        img.verify()
    return raw


def _download_bytes(url: str) -> bytes:
    resp = requests.get(url, timeout=45)
    if resp.status_code != 200:
        raise StoryImageError(f"Не удалось скачать готовую картинку (HTTP {resp.status_code})")
    return _validate_image_bytes(resp.content)


def _create_temp_ref_urls(file_paths: Iterable[Path]) -> tuple[list[str], list[str]]:
    tokens: list[str] = []
    urls: list[str] = []
    base = (SITE_URL or "").rstrip("/")
    if not base.startswith("http"):
        return tokens, urls
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(minutes=_TEMP_REF_TTL_MIN)).isoformat()
    with get_connection() as conn:
        for path in file_paths:
            if not path or not path.is_file():
                continue
            token = secrets.token_urlsafe(24)
            conn.execute(
                """
                INSERT INTO story_temp_refs (token, file_path, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (token, str(path.resolve()), expires, now.isoformat()),
            )
            tokens.append(token)
            urls.append(f"{base}/api/story-ref/{token}")
    return tokens, urls


def cleanup_temp_refs(tokens: Iterable[str] | None = None) -> None:
    now = utc_now()
    with get_connection() as conn:
        conn.execute("DELETE FROM story_temp_refs WHERE expires_at < ?", (now,))
        for tok in tokens or ():
            if tok:
                conn.execute("DELETE FROM story_temp_refs WHERE token = ?", (tok,))


def resolve_temp_ref(token: str) -> Path | None:
    clean = (token or "").strip()
    if not clean:
        return None
    now = utc_now()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT file_path, expires_at FROM story_temp_refs WHERE token = ?",
            (clean,),
        ).fetchone()
    if not row or str(row["expires_at"] or "") < now:
        return None
    p = Path(str(row["file_path"] or ""))
    return p if p.is_file() else None


class StoryImageEngine:
    """Генерирует иллюстрацию с автопереключением:
    1) СОЮЗ gpt-image-2.5 (~0.7–1 ₽)
    2) СОЮЗ nano-banana-2.1 (~2 ₽)
    3) Kie nano-banana-2-1 (~2 ₽)
    """

    def __init__(
        self,
        *,
        souz: SouzImageClient | None = None,
        kie: KieImageClient | None = None,
    ) -> None:
        self._souz = souz or SouzImageClient()
        self._kie = kie or KieImageClient()

    def generate_image(
        self,
        *,
        prompt: str,
        reference_paths: list[Path] | None = None,
        aspect_ratio: str = "1:1",
        resolution: str = "1K",
        idempotency_prefix: str = "story",
        prefer_backup: bool = False,
    ) -> tuple[bytes, str]:
        """Возвращает `(image_bytes, provider_used)`."""
        refs = [p for p in (reference_paths or []) if p and p.is_file()]
        errors: list[str] = []

        # Уровни 1 и 2: СОЮЗ (gpt-image-2.5 -> nano-banana-2.1; при prefer_backup сначала nano-banana-2.1)
        if self._souz.configured():
            souz_models = ("nano-banana-2.1", "gpt-image-2.5") if prefer_backup else ("gpt-image-2.5", "nano-banana-2.1")
            for model in souz_models:
                try:
                    raw = self._run_souz(
                        model=model,
                        prompt=prompt,
                        refs=refs,
                        aspect_ratio=aspect_ratio,
                        resolution=resolution,
                        idem_key=f"{idempotency_prefix}-{model}-{secrets.token_hex(4)}",
                    )
                    return raw, f"souz:{model}"
                except Exception as exc:
                    log.warning("story_image SOUZ model=%s failed: %s", model, exc)
                    errors.append(f"souz:{model}: {exc}")

        # Уровень 3: Kie (nano-banana-2-1)
        if self._kie.configured():
            try:
                raw = self._run_kie(
                    prompt=prompt,
                    refs=refs,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                )
                return raw, "kie:nano-banana-2-1"
            except Exception as exc:
                log.warning("story_image Kie fallback failed: %s", exc)
                errors.append(f"kie: {exc}")

        raise StoryImageError(
            "Не удалось создать иллюстрацию ни через один резерв: " + "; ".join(errors or ["провайдеры не настроены"])
        )

    def _run_souz(
        self,
        *,
        model: str,
        prompt: str,
        refs: list[Path],
        aspect_ratio: str,
        resolution: str,
        idem_key: str,
    ) -> bytes:
        uploaded_ids: list[str] = []
        try:
            for idx, ref_path in enumerate(refs):
                mime = "image/png" if ref_path.suffix.lower() == ".png" else "image/jpeg"
                fid = self._souz.upload_reference(
                    filename=ref_path.name or f"ref_{idx + 1}.jpg",
                    data=ref_path.read_bytes(),
                    content_type=mime,
                )
                uploaded_ids.append(fid)

            job = self._souz.create_image_job(
                model=model,
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                output_format="png",
                references=uploaded_ids or None,
                idempotency_key=idem_key,
                async_mode=True,
            )
            url = self._poll_souz(job)
            return _download_bytes(url)
        finally:
            for fid in uploaded_ids:
                self._souz.delete_file(fid)

    def _poll_souz(self, initial_job: dict) -> str:
        job = initial_job
        deadline = time.monotonic() + _POLL_TIMEOUT_SEC
        while True:
            status = str(job.get("status") or "").lower()
            if status == "completed":
                url = str(job.get("url") or "").strip()
                if not url:
                    raise SouzImageError("СОЮЗ завершил задачу без URL")
                return url
            if status == "failed":
                raise SouzImageError(str(job.get("error_message") or "Ошибка СОЮЗ"))
            if time.monotonic() >= deadline:
                raise SouzImageError("Таймаут ожидания СОЮЗ")
            time.sleep(2.0)
            job = self._souz.get_job(str(job.get("job_id") or ""))

    def _run_kie(
        self,
        *,
        prompt: str,
        refs: list[Path],
        aspect_ratio: str,
        resolution: str,
    ) -> bytes:
        tokens, urls = _create_temp_ref_urls(refs)
        try:
            task_id = self._kie.create_task(
                prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                output_format="png",
                image_input=urls or None,
            )
            deadline = time.monotonic() + _POLL_TIMEOUT_SEC
            while True:
                info = self._kie.read_task(task_id)
                state = str(info.get("state") or "")
                if state == "success" and info.get("url"):
                    return _download_bytes(str(info["url"]))
                if state == "fail":
                    raise StoryImageError("Kie вернул ошибку генерации")
                if time.monotonic() >= deadline:
                    raise StoryImageError("Таймаут ожидания Kie")
                time.sleep(2.5)
        finally:
            cleanup_temp_refs(tokens)
