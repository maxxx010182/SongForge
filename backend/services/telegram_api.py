"""Клиент Telegram Bot API (api.telegram.org) в пару к MaxApi."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
from pathlib import Path
import re
import threading
from typing import Any
from urllib.parse import urlparse

import requests

from backend.logger import log
from backend.settings import ROOT_DIR, SITE_URL, TELEGRAM_BOT_TOKEN

TELEGRAM_API_BASE = (os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip() or "https://api.telegram.org").rstrip("/")
TELEGRAM_CAPTION_LIMIT = 1000
_ASSETS_ROOT = (ROOT_DIR / "assets").resolve()
_PHOTO_CACHE: dict[tuple[str, str, int], str] = {}
_PHOTO_CACHE_LOCK = threading.Lock()


def _resolve_local_asset(photo_url: str) -> Path | None:
    raw = (photo_url or "").strip()
    if not raw:
        return None
    rel = ""
    if raw.startswith("/assets/"):
        rel = raw[len("/assets/"):].lstrip("/")
    else:
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https"}:
            host = (parsed.hostname or "").lower()
            site_host = (urlparse(SITE_URL or "https://sozdaipesnu.ru").hostname or "").lower()
            allowed_hosts = {
                h
                for h in (
                    site_host,
                    "sozdaipesnu.ru",
                    "www.sozdaipesnu.ru",
                    "localhost",
                    "127.0.0.1",
                )
                if h
            }
            if host in allowed_hosts and parsed.path.startswith("/assets/"):
                rel = parsed.path[len("/assets/"):].lstrip("/")
    if not rel:
        return None
    candidate = (_ASSETS_ROOT / rel).resolve()
    if candidate != _ASSETS_ROOT and _ASSETS_ROOT not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


def telegram_proxies() -> dict[str, str] | None:
    proxy = (os.getenv("TELEGRAM_PROXY", "") or "").strip()
    return {"http": proxy, "https": proxy} if proxy else None


def scrub_telegram_token(value: Any, token: str = "") -> str:
    """Маскирует токен Telegram-бота в сообщениях об ошибках и URL."""
    import re

    text = str(value or "")
    tok = (token or "").strip()
    if tok:
        text = text.replace(tok, "<hidden>")
    return re.sub(r"/bot[0-9]{5,}:[A-Za-z0-9_-]{8,}/", "/bot<hidden>/", text)
_SECRET_RE = re.compile(r"[^A-Za-z0-9_-]")
_CLOSED_MARKS = (
    "bot was blocked",
    "user is deactivated",
    "chat was deleted",
    "bot can't initiate conversation",
    "have no rights to send",
)
_MISSING_MARKS = (
    "chat not found",
    "user not found",
    "peer_id_invalid",
)


def derive_telegram_webhook_secret(explicit: str, bot_token: str) -> str:
    """Секрет заголовка X-Telegram-Bot-Api-Secret-Token (допустимы A-Za-z0-9_-)."""
    raw = _SECRET_RE.sub("", (explicit or "").strip())
    if raw:
        return raw[:128]
    if not bot_token:
        return ""
    return hmac.new(
        b"sf-tg-webhook-secret",
        bot_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:40]


def _encode_mid(chat_id: int | str, message_id: int | str) -> str:
    return f"{chat_id}:{message_id}"


def _decode_mid(mid: str) -> tuple[str, int] | None:
    if not mid or ":" not in str(mid):
        return None
    chat_s, msg_s = str(mid).split(":", 1)
    try:
        return chat_s, int(msg_s)
    except ValueError:
        return None


def _clip_callback_data(payload: str) -> str:
    raw = (payload or "").encode("utf-8")
    if len(raw) <= 64:
        return payload
    return raw[:64].decode("utf-8", errors="ignore")


def _to_reply_markup(buttons: list[list[dict]] | None) -> dict | None:
    if not buttons:
        return None
    keyboard: list[list[dict]] = []
    for row in buttons:
        tg_row: list[dict] = []
        for btn in row:
            if not isinstance(btn, dict):
                continue
            label = str(btn.get("text") or "").strip()[:64]
            if not label:
                continue
            btype = str(btn.get("type") or "callback").strip()
            if btype == "link" and btn.get("url"):
                tg_row.append({"text": label, "url": str(btn["url"]).strip()})
            elif btn.get("payload"):
                tg_row.append(
                    {
                        "text": label,
                        "callback_data": _clip_callback_data(str(btn["payload"])),
                    }
                )
        if tg_row:
            keyboard.append(tg_row)
    return {"inline_keyboard": keyboard} if keyboard else None


class TelegramApiError(RuntimeError):
    def __init__(self, status: int, description: str) -> None:
        super().__init__(f"Telegram API {status}: {description}")
        self.status = status
        self.description = description


class TelegramApi:
    def __init__(self, token: str | None = None, *, timeout: float = 15.0) -> None:
        self.token = (TELEGRAM_BOT_TOKEN if token is None else token).strip()
        self.timeout = timeout
        self._http = requests.Session()
        proxy = os.getenv("TELEGRAM_PROXY", "").strip()
        if proxy:
            self._http.proxies.update({"http": proxy, "https": proxy})

    def configured(self) -> bool:
        return bool(self.token)

    def _parse_response(self, resp: requests.Response) -> Any:
        try:
            body = resp.json()
        except Exception:
            body = {"ok": False, "description": resp.text[:300]}
        if resp.status_code >= 400 or not body.get("ok"):
            status = int(body.get("error_code") or resp.status_code or 500)
            desc = str(body.get("description") or resp.text[:240] or "unknown error")
            raise TelegramApiError(status, desc)
        return body.get("result")

    def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")
        url = f"{TELEGRAM_API_BASE}/bot{self.token}/{method}"
        try:
            resp = self._http.post(
                url,
                json=payload or {},
                timeout=self.timeout if timeout is None else timeout,
            )
        except requests.RequestException as exc:
            raise TelegramApiError(
                0, f"network_error: {scrub_telegram_token(exc, self.token)}"
            ) from None
        return self._parse_response(resp)

    _REAL_CALL = _call

    def _post_multipart(
        self,
        method: str,
        data: dict[str, Any],
        files: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> Any:
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")
        url = f"{TELEGRAM_API_BASE}/bot{self.token}/{method}"
        try:
            resp = self._http.post(
                url,
                data=data,
                files=files,
                timeout=self.timeout if timeout is None else timeout,
            )
        except requests.RequestException as exc:
            raise TelegramApiError(
                0, f"network_error: {scrub_telegram_token(exc, self.token)}"
            ) from None
        return self._parse_response(resp)

    def outcome_kind(self, exc: Exception) -> str:
        text = str(exc or "").lower()
        if isinstance(exc, TelegramApiError):
            if exc.status == 403 or any(m in text for m in _CLOSED_MARKS):
                return "blocked"
            if any(m in text for m in _MISSING_MARKS):
                return "missing"
            if exc.status == 0 or exc.status == 429 or exc.status >= 500:
                return "transient"
            return "error"
        if any(m in text for m in _CLOSED_MARKS):
            return "blocked"
        return "transient"

    def get_me(self) -> dict | None:
        if not self.token:
            return None
        try:
            res = self._call("getMe")
            return res if isinstance(res, dict) else None
        except Exception as exc:
            log.warning("Telegram getMe failed: %s", exc)
            return None

    def set_webhook(self, url: str, *, secret_token: str = "") -> bool:
        if not self.token:
            return False
        payload: dict[str, Any] = {
            "url": url,
            "allowed_updates": ["message", "callback_query", "my_chat_member"],
            "drop_pending_updates": False,
        }
        if secret_token:
            payload["secret_token"] = secret_token
        try:
            self._call("setWebhook", payload, timeout=min(self.timeout, 6.0))
            return True
        except Exception as exc:
            log.error("Telegram setWebhook failed: %s", scrub_telegram_token(exc, self.token))
            return False

    def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
        if not self.configured():
            return False
        try:
            self._call(
                "deleteWebhook",
                {"drop_pending_updates": bool(drop_pending_updates)},
            )
            return True
        except Exception as exc:
            log.error("Telegram deleteWebhook failed: %s", scrub_telegram_token(exc, self.token))
            return False

    def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 20,
        limit: int = 50,
        allowed_updates: list[str] | None = None,
    ) -> list[dict]:
        if not self.configured():
            return []
        body: dict[str, Any] = {
            "timeout": max(0, int(timeout)),
            "limit": max(1, min(100, int(limit))),
            "allowed_updates": allowed_updates or ["message", "callback_query", "my_chat_member"],
        }
        if offset is not None:
            body["offset"] = int(offset)
        res = self._call(
            "getUpdates",
            body,
            timeout=max(10, int(timeout) + 10),
        )
        return res if isinstance(res, list) else []

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        buttons: list[list[dict]] | None = None,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict:
        body: dict[str, Any] = {
            "chat_id": int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id,
            "text": text[:4096],
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            body["parse_mode"] = parse_mode
        markup = _to_reply_markup(buttons)
        if markup:
            body["reply_markup"] = markup
        try:
            res = self._call("sendMessage", body)
        except TelegramApiError as exc:
            if parse_mode and exc.status == 400 and "parse entities" in exc.description.lower():
                body.pop("parse_mode", None)
                res = self._call("sendMessage", body)
            else:
                raise
        mid = _encode_mid(chat_id, res.get("message_id", "")) if isinstance(res, dict) else ""
        return {"message": {"body": {"mid": mid}}, "result": res}

    def _deliver_photo(
        self,
        *,
        cid: int | str,
        photo_url: str,
        caption: str | None = None,
        buttons: list[list[dict]] | None = None,
        parse_mode: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {"chat_id": cid}
        if caption is not None:
            body["caption"] = caption
        if parse_mode:
            body["parse_mode"] = parse_mode
        markup = _to_reply_markup(buttons)
        if markup:
            body["reply_markup"] = markup

        unpatched_call = getattr(self._call, "__func__", None) is TelegramApi._REAL_CALL
        local_path = _resolve_local_asset(photo_url) if unpatched_call else None
        if local_path is not None:
            token_tag = hashlib.sha256(self.token.encode("utf-8")).hexdigest()[:12]
            mtime = local_path.stat().st_mtime_ns
            cache_key = (token_tag, str(local_path), mtime)
            with _PHOTO_CACHE_LOCK:
                cached_fid = _PHOTO_CACHE.get(cache_key)
            if cached_fid:
                try:
                    return self._call("sendPhoto", {**body, "photo": cached_fid})
                except TelegramApiError as exc:
                    if exc.status == 400 and self.outcome_kind(exc) not in {"blocked", "missing"}:
                        with _PHOTO_CACHE_LOCK:
                            _PHOTO_CACHE.pop(cache_key, None)
                    else:
                        raise
            form_data: dict[str, Any] = {}
            for k, v in body.items():
                if k == "reply_markup":
                    form_data[k] = json.dumps(v, ensure_ascii=False)
                else:
                    form_data[k] = str(v)
            mime = mimetypes.guess_type(local_path.name)[0] or "application/octet-stream"
            raw_bytes = local_path.read_bytes()
            res = self._post_multipart(
                "sendPhoto",
                form_data,
                {"photo": (local_path.name, raw_bytes, mime)},
                timeout=max(self.timeout, 30.0),
            )
            if isinstance(res, dict):
                photos = res.get("photo")
                if isinstance(photos, list) and photos and isinstance(photos[-1], dict):
                    fid = str(photos[-1].get("file_id") or "").strip()
                    if fid:
                        with _PHOTO_CACHE_LOCK:
                            _PHOTO_CACHE[cache_key] = fid
            return res

        body["photo"] = photo_url
        return self._call("sendPhoto", body)

    def send_photo(
        self,
        chat_id: int | str,
        photo_url: str,
        *,
        caption: str = "",
        buttons: list[list[dict]] | None = None,
        parse_mode: str | None = None,
    ) -> dict:
        cid = int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
        text = caption or ""
        if len(text) > TELEGRAM_CAPTION_LIMIT or (parse_mode and "<a " in text.lower()):
            try:
                self._deliver_photo(cid=cid, photo_url=photo_url)
            except TelegramApiError as exc:
                if self.outcome_kind(exc) in {"blocked", "missing"}:
                    raise
                log.warning("Telegram photo skipped (%s), sending text", exc)
            return self.send_message(
                chat_id,
                text,
                buttons=buttons,
                parse_mode=parse_mode,
            )

        try:
            res = self._deliver_photo(
                cid=cid,
                photo_url=photo_url,
                caption=text,
                buttons=buttons,
                parse_mode=parse_mode,
            )
            mid = _encode_mid(chat_id, res.get("message_id", "")) if isinstance(res, dict) else ""
            return {"message": {"body": {"mid": mid}}, "result": res}
        except TelegramApiError as exc:
            if self.outcome_kind(exc) in {"blocked", "missing"}:
                raise
            if parse_mode and exc.status == 400 and "parse entities" in exc.description.lower():
                try:
                    res = self._deliver_photo(
                        cid=cid,
                        photo_url=photo_url,
                        caption=text,
                        buttons=buttons,
                    )
                    mid = (
                        _encode_mid(chat_id, res.get("message_id", ""))
                        if isinstance(res, dict)
                        else ""
                    )
                    return {"message": {"body": {"mid": mid}}, "result": res}
                except TelegramApiError as exc2:
                    if self.outcome_kind(exc2) in {"blocked", "missing"}:
                        raise
                    exc = exc2
            log.warning("Telegram sendPhoto fallback to text (%s)", exc)
            return self.send_message(
                chat_id,
                text,
                buttons=buttons,
                parse_mode=parse_mode,
            )

    def send_audio(
        self,
        chat_id: int | str,
        audio_url: str,
        *,
        title: str = "",
        caption: str = "",
        buttons: list[list[dict]] | None = None,
    ) -> dict | None:
        cid = int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
        body: dict[str, Any] = {
            "chat_id": cid,
            "audio": audio_url,
            "performer": "СоздайСвоюПесню",
        }
        if title:
            body["title"] = title[:64]
        if caption:
            body["caption"] = caption[:TELEGRAM_CAPTION_LIMIT]
        markup = _to_reply_markup(buttons)
        if markup:
            body["reply_markup"] = markup
        try:
            res = self._call("sendAudio", body)
            return res if isinstance(res, dict) else None
        except TelegramApiError as exc:
            if self.outcome_kind(exc) in {"blocked", "missing"}:
                raise
            log.warning("Telegram sendAudio skipped: %s", exc)
            return None

    def edit_message(
        self,
        mid: str,
        *,
        text: str,
        buttons: list[list[dict]] | None = None,
        parse_mode: str | None = None,
    ) -> bool:
        parsed = _decode_mid(mid)
        if not parsed:
            return False
        chat_id, message_id = parsed
        body: dict[str, Any] = {
            "chat_id": int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id,
            "message_id": message_id,
            "text": text[:4096],
            "disable_web_page_preview": True,
        }
        if parse_mode:
            body["parse_mode"] = parse_mode
        markup = _to_reply_markup(buttons)
        if markup:
            body["reply_markup"] = markup
        try:
            self._call("editMessageText", body)
            return True
        except TelegramApiError as exc:
            if "message is not modified" in exc.description.lower():
                return True
            return False

    def delete_message(self, mid: str) -> bool:
        parsed = _decode_mid(mid)
        if not parsed:
            return False
        chat_id, message_id = parsed
        try:
            self._call(
                "deleteMessage",
                {
                    "chat_id": int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id,
                    "message_id": message_id,
                },
            )
            return True
        except Exception:
            return False

    def answer_callback(self, callback_id: str, *, text: str = "") -> None:
        if not callback_id:
            return
        body: dict[str, Any] = {"callback_query_id": str(callback_id)}
        if text:
            body["text"] = text[:200]
        try:
            self._call("answerCallbackQuery", body)
        except Exception:
            pass
