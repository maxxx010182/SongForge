"""Клиент MAX Bot API (platform-api2.max.ru)."""

from __future__ import annotations

import json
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

    def upload_image(self, path: Path) -> dict | None:
        if not self.token or not path.is_file():
            return None
        meta = self._request("POST", "/uploads", params={"type": "image"})
        if not meta:
            return None
        url = str(meta.get("url") or "")
        if not url:
            return None
        try:
            with path.open("rb") as fh:
                resp = requests.post(
                    url,
                    files={"data": (path.name, fh, "image/jpeg")},
                    timeout=40,
                    verify=_tls_verify(),
                )
        except requests.RequestException:
            log.exception("MAX image upload failed")
            return None
        if resp.status_code >= 400:
            log.warning(
                "MAX image upload -> %s %s",
                resp.status_code,
                (resp.text or "")[:200],
            )
            return None
        try:
            data = resp.json()
        except ValueError:
            log.warning("MAX image upload: not JSON")
            return None
        if not isinstance(data, dict):
            return None
        token = data.get("token")
        photos = data.get("photos")
        if token:
            return {"token": token}
        if isinstance(photos, dict) and photos:
            return {"photos": photos}
        if data.get("payload") and isinstance(data["payload"], dict):
            return data["payload"]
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
        if buttons:
            attachments.append(
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            )
        if attachments:
            body["attachments"] = attachments
        return self._request(
            "POST",
            "/messages",
            params={"user_id": int(user_id)},
            json_body=body,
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
