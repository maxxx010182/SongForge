"""Клиент MAX Bot API (platform-api2.max.ru)."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import time
from pathlib import Path

import requests

from backend.logger import log
from backend.settings import DATA_DIR, ROOT_DIR
from backend.settings import MAX_BOT_TOKEN

COVER_PATH = ROOT_DIR / "assets" / "max-cover.jpg"
_COVER_CACHE = DATA_DIR / "max_cover_upload.json"
STEP_IMAGE_FILES = {
    "cover": "max-cover.jpg",
    "whom": "max-whom.jpg",
    "occasion": "max-occasion.jpg",
    "detail": "max-detail.jpg",
    "genre": "max-genre.jpg",
    "mood": "max-mood.jpg",
    "voice": "max-voice.jpg",
    "confirm": "max-confirm.jpg",
}

MAX_API_BASE = "https://platform-api2.max.ru"
_CERTS_DIR = ROOT_DIR / "backend" / "certs"
_VERIFY_CACHE: str | bool | None = None
_CLOSED_MARKS = (
    "chat.denied",
    "chat.not.found",
    "dialog.removed",
    "dialog.not.found",
    "user.blocked",
    "bot.blocked",
)


def outcome_kind(status: int, data: dict | None) -> str:
    """ok, closed или fail. Текст письма сюда не входит."""
    if status < 400:
        return "ok"
    blob = json.dumps(data or {}, ensure_ascii=False).lower()
    if status == 403 or any(mark in blob for mark in _CLOSED_MARKS):
        return "closed"
    return "fail"


def derive_max_webhook_secret(
    explicit_secret: str,
    bot_token: str,
    *,
    salt: bytes = b"sf-max-wh",
) -> str:
    """Единый детерминированный секрет для MAX webhook."""
    explicit = (explicit_secret or "").strip()
    if explicit:
        return explicit
    token = (bot_token or "").strip()
    if not token:
        return ""
    digest = hmac.new(salt, token.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:32]


def extract_message_image_urls(message: dict) -> list[str]:
    """Достаёт URL картинок (или image-файлов) из incoming message_created."""
    if not isinstance(message, dict):
        return []
    body = message.get("body") if isinstance(message.get("body"), dict) else {}
    raw_atts = body.get("attachments") or message.get("attachments") or []
    if not isinstance(raw_atts, list):
        return []
    urls: list[str] = []
    for att in raw_atts:
        if not isinstance(att, dict):
            continue
        kind = str(att.get("type") or "").lower()
        if kind not in {"image", "file"}:
            continue
        payload = att.get("payload") if isinstance(att.get("payload"), dict) else {}
        url = str(payload.get("url") or att.get("url") or "").strip()
        if not url.startswith("http"):
            continue
        if kind == "file":
            fname = str(att.get("filename") or payload.get("filename") or "").lower()
            mime = str(att.get("mime_type") or payload.get("mime_type") or "").lower()
            if mime and not mime.startswith("image/"):
                continue
            if not mime and fname and not fname.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic")):
                continue
        if url not in urls:
            urls.append(url)
    return urls


def _json_dict(resp: requests.Response) -> dict | None:
    try:
        data = resp.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else {}


def _tls_verify() -> str | bool:
    """certifi + сертификаты НУЦ Минцифры — иначе platform-api2.max.ru не проходит TLS."""
    global _VERIFY_CACHE
    if _VERIFY_CACHE is not None:
        return _VERIFY_CACHE
    ru_files = sorted(_CERTS_DIR.glob("*.pem")) if _CERTS_DIR.is_dir() else []
    if not ru_files:
        _VERIFY_CACHE = True
        return _VERIFY_CACHE
    try:
        import certifi

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        out = DATA_DIR / "max_ca_bundle.pem"
        chunks = [Path(certifi.where()).read_bytes()]
        chunks.extend(path.read_bytes() for path in ru_files)
        out.write_bytes(b"\n".join(chunks) + b"\n")
        _VERIFY_CACHE = str(out)
    except Exception:
        log.exception("MAX TLS bundle failed, using default CA store")
        _VERIFY_CACHE = True
    return _VERIFY_CACHE


class MaxApi:
    def __init__(self, token: str | None = None) -> None:
        self.token = (token if token is not None else MAX_BOT_TOKEN).strip()

    def configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": self.token,
            "Content-Type": "application/json",
        }

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        timeout: int = 20,
        quiet: bool = False,
    ) -> tuple[int, dict | None] | None:
        if not self.token:
            return None
        url = f"{MAX_API_BASE}{path}"
        try:
            resp = requests.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=timeout,
                verify=_tls_verify(),
            )
        except requests.RequestException:
            log.exception("MAX API %s %s failed", method, path)
            return None
        if resp.status_code >= 400:
            if quiet:
                log.warning(
                    "MAX API %s %s -> %s",
                    method,
                    path,
                    resp.status_code,
                )
            else:
                log.warning(
                    "MAX API %s %s -> %s %s",
                    method,
                    path,
                    resp.status_code,
                    (resp.text or "")[:300],
                )
            return resp.status_code, _json_dict(resp)
        if not resp.content:
            return resp.status_code, {}
        data = _json_dict(resp)
        if data is None:
            log.warning("MAX API %s %s: not JSON", method, path)
            return resp.status_code, None
        return resp.status_code, data

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        timeout: int = 20,
    ) -> dict | None:
        packed = self._call(
            method,
            path,
            params=params,
            json_body=json_body,
            timeout=timeout,
        )
        if packed is None:
            return None
        status, data = packed
        if status >= 400 or data is None:
            return None
        return data

    def me(self) -> dict | None:
        return self._request("GET", "/me")

    def upload_bytes(
        self,
        *,
        kind: str,
        filename: str,
        data: bytes,
        content_type: str,
        timeout: int = 60,
    ) -> dict | None:
        """Загрузка байтов в MAX (`kind='image'` или `kind='file'`)."""
        if not self.token or not data:
            return None
        meta = self._request("POST", "/uploads", params={"type": kind})
        if not meta:
            return None
        url = str(meta.get("url") or "")
        if not url:
            return None
        try:
            resp = requests.post(
                url,
                files={"data": (filename, data, content_type)},
                timeout=timeout,
                verify=_tls_verify(),
            )
        except requests.RequestException:
            log.exception("MAX %s upload failed", kind)
            return None
        if resp.status_code >= 400:
            log.warning(
                "MAX %s upload -> %s %s",
                kind,
                resp.status_code,
                (resp.text or "")[:200],
            )
            return None
        parsed = _json_dict(resp) if resp.content else {}
        if isinstance(parsed, dict):
            token = parsed.get("token")
            photos = parsed.get("photos")
            if token:
                return {"token": token}
            if isinstance(photos, dict) and photos:
                return {"photos": photos}
            if isinstance(parsed.get("payload"), dict):
                return parsed["payload"]
        # MAX иногда возвращает file-токен сразу в meta при /uploads?type=file
        if meta.get("token"):
            return {"token": meta["token"]}
        return None

    def upload_image(self, path: Path) -> dict | None:
        if not self.token or not path.is_file():
            return None
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        return self.upload_bytes(
            kind="image",
            filename=path.name,
            data=raw,
            content_type=mime,
            timeout=40,
        )

    def upload_image_bytes(
        self,
        filename: str,
        data: bytes,
        content_type: str = "image/jpeg",
    ) -> dict | None:
        return self.upload_bytes(
            kind="image",
            filename=filename,
            data=data,
            content_type=content_type,
            timeout=60,
        )

    def upload_file_bytes(
        self,
        filename: str,
        data: bytes,
        content_type: str = "application/pdf",
    ) -> dict | None:
        return self.upload_bytes(
            kind="file",
            filename=filename,
            data=data,
            content_type=content_type,
            timeout=120,
        )

    def download_attachment(self, url: str, *, max_bytes: int = 16 * 1024 * 1024) -> bytes | None:
        """Безопасное скачивание вложения (фото от пользователя) по URL из MAX."""
        clean = (url or "").strip()
        if not clean.startswith("http"):
            return None
        for headers in (None, {"Authorization": self.token} if self.token else None):
            try:
                resp = requests.get(
                    clean,
                    headers=headers,
                    timeout=35,
                    stream=True,
                    verify=_tls_verify(),
                )
            except requests.RequestException:
                continue
            if resp.status_code in (401, 403) and headers is None and self.token:
                resp.close()
                continue
            if resp.status_code >= 400:
                resp.close()
                return None
            chunks: list[bytes] = []
            total = 0
            try:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks)
            finally:
                resp.close()
        return None

    def get_cover_payload(self) -> dict | None:
        return self.get_step_image_payload("cover")

    def get_step_image_payload(self, slug: str) -> dict | None:
        name = STEP_IMAGE_FILES.get(slug or "")
        if not name:
            return None
        path = ROOT_DIR / "assets" / name
        if not path.is_file():
            return None
        cache = DATA_DIR / f"max_img_{slug}.json"
        if slug == "cover":
            cache = _COVER_CACHE
        mtime = int(path.stat().st_mtime)
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding="utf-8"))
                if int(saved.get("mtime") or 0) == mtime and isinstance(
                    saved.get("payload"), dict
                ):
                    return saved["payload"]
            except (OSError, ValueError, TypeError):
                pass
        payload = self.upload_image(path)
        if not payload:
            return None
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            cache.write_text(
                json.dumps({"mtime": mtime, "payload": payload}),
                encoding="utf-8",
            )
        except OSError:
            log.warning("MAX image cache write failed for %s", slug)
        return payload

    def send_message(
        self,
        *,
        user_id: int | str,
        text: str,
        buttons: list[list[dict]] | None = None,
        image_url: str | None = None,
        image_payload: dict | None = None,
        file_payload: dict | None = None,
        format: str | None = None,
    ) -> dict | None:
        body: dict = {"text": text}
        if format:
            body["format"] = format
        attachments: list[dict] = []
        if image_payload:
            attachments.append({"type": "image", "payload": image_payload})
        elif image_url:
            attachments.append({"type": "image", "payload": {"url": image_url}})
        if file_payload:
            attachments.append({"type": "file", "payload": file_payload})
        if buttons:
            attachments.append(
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            )
        if attachments:
            body["attachments"] = attachments
        if not file_payload:
            return self._request(
                "POST",
                "/messages",
                params={"user_id": int(user_id)},
                json_body=body,
                timeout=20,
            )
        # MAX асинхронно дообрабатывает только что загруженный PDF (`attachment.not.ready`)
        delays = (1.5, 2.5, 3.5, 5.0, 7.0)
        for attempt in range(len(delays) + 1):
            packed = self._call(
                "POST",
                "/messages",
                params={"user_id": int(user_id)},
                json_body=body,
                timeout=45,
            )
            if packed is None:
                return None
            status, data = packed
            if status < 400 and data is not None:
                return data
            code = str(data.get("code") or "").lower() if isinstance(data, dict) else ""
            msg = str(data.get("message") or "").lower() if isinstance(data, dict) else ""
            not_ready = status == 400 and (
                "not.ready" in code or "not.processed" in msg or "attachment" in code
            )
            if attempt < len(delays) and (not_ready or status >= 500):
                time.sleep(delays[attempt])
                continue
            return None
        return None

    def send_file(
        self,
        *,
        user_id: int | str,
        text: str,
        file_payload: dict,
        buttons: list[list[dict]] | None = None,
        format: str | None = None,
    ) -> dict | None:
        return self.send_message(
            user_id=user_id,
            text=text,
            buttons=buttons,
            file_payload=file_payload,
            format=format,
        )

    def post_outcome(
        self,
        *,
        user_id: int | str,
        text: str,
        image_payload: dict | None = None,
        buttons: list[list[dict]] | None = None,
    ) -> str:
        """ok, closed или fail. Текст в журнал не добавляет."""
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return "fail"
        body: dict = {"text": text}
        attachments: list[dict] = []
        if image_payload:
            attachments.append({"type": "image", "payload": image_payload})
        if buttons:
            attachments.append(
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            )
        if attachments:
            body["attachments"] = attachments
        packed = self._call(
            "POST",
            "/messages",
            params={"user_id": uid},
            json_body=body,
            quiet=True,
        )
        if packed is None:
            return "fail"
        status, data = packed
        if status < 400 and data is None:
            return "fail"
        return outcome_kind(status, data)

    def edit_message(
        self,
        message_id: str,
        *,
        text: str,
        buttons: list[list[dict]] | None = None,
        format: str | None = None,
    ) -> dict | None:
        if not message_id:
            return None
        body: dict = {"text": text}
        if format:
            body["format"] = format
        if buttons is not None:
            body["attachments"] = [
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            ]
        return self._request(
            "PUT",
            "/messages",
            params={"message_id": message_id},
            json_body=body,
        )

    def delete_message(self, message_id: str) -> bool:
        if not message_id:
            return False
        data = self._request(
            "DELETE",
            "/messages",
            params={"message_id": message_id},
        )
        return data is not None

    def answer_callback(
        self,
        callback_id: str,
        *,
        notification: str = "",
    ) -> bool:
        if not callback_id:
            return False
        # Пустое тело Макс отвергает. Пробел — отписка без новой фразы в чат.
        note = (notification or "").strip() or " "
        data = self._request(
            "POST",
            "/answers",
            params={"callback_id": callback_id},
            json_body={"notification": note},
        )
        return data is not None

    def list_subscriptions(self) -> list[dict]:
        data = self._request("GET", "/subscriptions")
        if not data:
            return []
        items = data.get("subscriptions") or data.get("url") or []
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict)]
        return []

    def unsubscribe(self, url: str) -> bool:
        data = self._request("DELETE", "/subscriptions", params={"url": url})
        return data is not None

    def subscribe(
        self,
        *,
        url: str,
        secret: str,
        update_types: list[str],
    ) -> bool:
        body = {
            "url": url,
            "update_types": update_types,
            "secret": secret,
        }
        data = self._request("POST", "/subscriptions", json_body=body)
        if data is None:
            return False
        if data.get("success") is False:
            log.warning("MAX subscribe failed: %s", data.get("message"))
            return False
        return True
