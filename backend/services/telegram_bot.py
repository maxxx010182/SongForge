"""Telegram-бот воронки сбора сценария песни — полная паритетная копия MaxBot."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import threading
from typing import Any, Callable

from backend.logger import log
from backend.services.auth_service import AuthService
from backend.services.max_bot import MaxBot, SITE_ENTRY, _extract_mid, _step_image_url
from backend.services.max_funnel import STUDIO_FORMAT
from backend.services.messenger_service import MessengerService
from backend.services.rate_limit import limiter
from backend.services.telegram_api import (
    TelegramApi,
    TelegramApiError,
    derive_telegram_webhook_secret,
    scrub_telegram_token,
)
from backend.settings import SITE_URL, TELEGRAM_BOT_TOKEN


def telegram_polling_enabled() -> bool:
    """True, если бот забирает апдейты через getUpdates вместо входящего webhook."""
    mode = (os.getenv("TELEGRAM_MODE", "") or "auto").strip().lower()
    if mode in {"poll", "polling", "getupdates", "get_updates"}:
        return True
    if mode in {"webhook", "wh"}:
        return False
    return bool((os.getenv("TELEGRAM_PROXY", "") or "").strip())


def _update_chat_key(upd: dict[str, Any]) -> str:
    msg = upd.get("message") or upd.get("edited_message") or upd.get("my_chat_member")
    if isinstance(msg, dict):
        cid = (msg.get("chat") or {}).get("id")
        if cid is not None:
            return str(cid)
        fid = (msg.get("from") or {}).get("id")
        if fid is not None:
            return str(fid)
    cb = upd.get("callback_query")
    if isinstance(cb, dict):
        cid = ((cb.get("message") or {}).get("chat") or {}).get("id")
        if cid is not None:
            return str(cid)
        fid = (cb.get("from") or {}).get("id")
        if fid is not None:
            return str(fid)
    return "global"


def telegram_webhook_secret() -> str:
    explicit = ""
    try:
        from backend import settings as _s

        explicit = getattr(_s, "TELEGRAM_WEBHOOK_SECRET", "") or ""
    except Exception:
        explicit = ""
    return derive_telegram_webhook_secret(explicit, TELEGRAM_BOT_TOKEN)


def _tg_display_name(user: dict) -> str:
    first = str(user.get("first_name") or "").strip()
    last = str(user.get("last_name") or "").strip()
    full = " ".join(p for p in (first, last) if p).strip()
    return full or str(user.get("username") or "").strip()


def _parse_start_command(text: str) -> tuple[bool, str]:
    raw = (text or "").strip()
    if not raw.startswith("/start"):
        return False, ""
    head, *rest = raw.split(maxsplit=1)
    cmd = head.split("@", 1)[0].lower()
    if cmd != "/start":
        return False, ""
    arg = rest[0].strip() if rest else ""
    return True, arg


class TelegramBot(MaxBot):
    """Telegram-бот с той же анкетой, мостиком, поддержкой и 14-дневной цепочкой."""

    _CHANNEL = "tg"
    _SUPPORT_SOURCE = "song_tg"
    _SUPPORT_CONTEXT = "Telegram-бот сбора сценария песни"
    _SITE_ENTRY_FAIL_TEXT = (
        "Не получилось открыть студию. Нажми «Войти через Telegram» на сайте ещё раз."
    )

    def __init__(
        self,
        *,
        api: TelegramApi | None = None,
        auth: AuthService | None = None,
        messenger: MessengerService | None = None,
    ) -> None:
        self.api = api or TelegramApi()
        self.auth = auth or AuthService()
        self.messenger = messenger or MessengerService()
        self._legal_mid: dict[str, str] = {}
        self._tg_meta: dict[str, dict[str, str]] = {}

    def subscribe_webhook(self) -> None:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return
        if not TELEGRAM_BOT_TOKEN:
            log.info("Telegram bot: token not set, skip webhook subscribe")
            return
        if telegram_polling_enabled():
            if self.api.delete_webhook(drop_pending_updates=False):
                log.info("Telegram polling mode active (webhook cleared)")
            return
        url = f"{SITE_URL.rstrip('/')}/api/webhooks/telegram"
        if not url.startswith("https://"):
            log.warning("Telegram webhook skipped (SITE_URL is not https): %s", url)
            return
        ok = self.api.set_webhook(url, secret_token=telegram_webhook_secret())
        if ok:
            log.info("Telegram bot webhook registered: %s", url)
        else:
            log.warning("Telegram bot webhook register failed: %s", url)

    def _contact_uid(self, contact: dict) -> str:
        return str(contact.get("tg_user_id") or "").strip()

    def _reopen_contact(self, contact: dict) -> dict:
        return self.messenger.get_or_create_by_tg(
            tg_user_id=contact["tg_user_id"],
        )

    def _ensure_channel_user(
        self,
        contact: dict,
        *,
        name: str = "",
        consent_accepted: bool = True,
    ) -> dict:
        uid = self._contact_uid(contact)
        meta = self._tg_meta.get(uid) or {}
        first = meta.get("first_name") or name
        last = meta.get("last_name") or ""
        username = meta.get("username") or ""
        return self.auth.ensure_telegram_user(
            telegram_id=uid,
            first_name=first,
            last_name=last,
            username=username,
            consent_accepted=consent_accepted,
        )

    def _record_user_meta(self, user: dict) -> tuple[str, str]:
        uid = str(user.get("id") or "").strip()
        if not uid:
            return "", ""
        name = _tg_display_name(user)
        self._tg_meta[uid] = {
            "first_name": str(user.get("first_name") or "").strip(),
            "last_name": str(user.get("last_name") or "").strip(),
            "username": str(user.get("username") or "").strip(),
        }
        return uid, name

    def _send_step(
        self,
        contact: dict,
        text: str,
        buttons: list[list[dict]],
        slug: str,
        *,
        format: str | None = None,
    ) -> str:
        return self._send(
            contact,
            text,
            buttons,
            image_url=_step_image_url(slug) or None,
            format=format,
        )

    def _send(
        self,
        contact: dict,
        text: str,
        buttons: list[list[dict]] | None = None,
        *,
        image_url: str | None = None,
        image_payload: dict | None = None,
        format: str | None = None,
    ) -> str:
        del image_payload
        uid = self._contact_uid(contact)
        if not uid:
            return ""
        pm = "HTML" if format == STUDIO_FORMAT else None
        try:
            if image_url:
                data = self.api.send_photo(
                    uid,
                    image_url,
                    caption=text,
                    buttons=buttons,
                    parse_mode=pm,
                )
            else:
                data = self.api.send_message(
                    uid,
                    text,
                    buttons=buttons,
                    parse_mode=pm,
                )
        except Exception as exc:
            kind = self.api.outcome_kind(exc)
            if kind in {"blocked", "missing"}:
                self.messenger.mark_blocked(contact)
            else:
                log.warning("TG send error user=%s (%s): %s", uid, kind, exc)
            return ""
        return _extract_mid(data) if data else ""

    def _deliver_text(
        self,
        contact: dict,
        text: str,
        buttons: list[list[dict]] | None = None,
    ) -> bool:
        uid = self._contact_uid(contact)
        if not uid:
            return False
        try:
            res = self.api.send_message(uid, text, buttons=buttons)
            return bool(res)
        except Exception as exc:
            kind = self.api.outcome_kind(exc)
            if kind in {"blocked", "missing"}:
                self.messenger.mark_blocked(contact)
            else:
                log.warning("TG deliver_text error user=%s (%s): %s", uid, kind, exc)
            return False

    def handle_payload(self, payload: dict | list | None) -> None:
        if not payload:
            return
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    self.handle_update(item)
            return
        if isinstance(payload, dict):
            self.handle_update(payload)

    def handle_update(self, update: dict) -> None:
        if not isinstance(update, dict):
            return
        member_upd = update.get("my_chat_member")
        if isinstance(member_upd, dict):
            chat = member_upd.get("chat") or {}
            if chat.get("type") == "private":
                frm = member_upd.get("from") or {}
                uid = str(frm.get("id") or chat.get("id") or "").strip()
                new_status = str(
                    ((member_upd.get("new_chat_member") or {}).get("status")) or ""
                )
                if uid and new_status in {"kicked", "left"}:
                    contact = self.messenger.get_by_tg(uid)
                    if contact:
                        self.messenger.mark_blocked(contact)
            return

        cb = update.get("callback_query")
        if isinstance(cb, dict):
            frm = cb.get("from") or {}
            if frm.get("is_bot"):
                return
            msg = cb.get("message") or {}
            chat = msg.get("chat") or {}
            if chat and chat.get("type") not in {None, "private"}:
                return
            uid, name = self._record_user_meta(frm)
            if not uid or not limiter.allow(f"tg_wh:{uid}", limit=30, window_sec=60.0):
                return
            contact = self.messenger.get_or_create_by_tg(tg_user_id=uid, name=name)
            norm_upd = {
                "callback": {
                    "callback_id": str(cb.get("id") or ""),
                    "payload": str(cb.get("data") or ""),
                }
            }
            self._on_callback(norm_upd, contact, name=name)
            return

        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat") or {}
        if chat.get("type") not in {None, "private"}:
            return
        frm = msg.get("from") or {}
        if frm.get("is_bot"):
            return
        uid, name = self._record_user_meta(frm)
        if not uid or not limiter.allow(f"tg_wh:{uid}", limit=30, window_sec=60.0):
            return
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            return
        contact = self.messenger.get_or_create_by_tg(tg_user_id=uid, name=name)
        is_start, start_arg = _parse_start_command(text)
        if is_start:
            mapped = start_arg
            if start_arg == "quiz":
                mapped = ""
            elif start_arg == "studio":
                mapped = SITE_ENTRY
            self._on_started(contact, name=name, payload=mapped)
            return
        head = text.split()[0].split("@", 1)[0].lower()
        if head in {"/menu", "/new", "/song"}:
            self._on_started(contact, name=name, payload="")
            return
        if head == "/help":
            text = "/support"
        norm_msg = {"message": {"body": {"text": text}}}
        self._on_text(norm_msg, contact, name=name)

    def poll_once(
        self,
        *,
        offset: int | None = None,
        timeout: int = 20,
        api: TelegramApi | None = None,
        dispatch: Callable[[dict[str, Any]], Any] | None = None,
    ) -> int | None:
        """Забирает одну пачку getUpdates и возвращает следующий offset."""
        reader = api or self.api
        updates = reader.get_updates(offset=offset, timeout=timeout, limit=50)
        next_offset = offset
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int):
                next_offset = max(next_offset or 0, uid + 1)
            if dispatch is not None:
                dispatch(upd)
            else:
                try:
                    self.handle_update(upd)
                except Exception:
                    log.exception("Telegram update failed: %s", uid)
        return next_offset

    def poll_updates_forever(
        self,
        *,
        stop_event: threading.Event | None = None,
        timeout: int = 20,
    ) -> None:
        """Long-polling цикл для работы через outbound TELEGRAM_PROXY без входящего webhook."""
        if not self.api.configured():
            return
        ev = stop_event or threading.Event()
        poll_api = (
            TelegramApi(self.api.token) if type(self.api) is TelegramApi else self.api
        )
        poll_api.delete_webhook(drop_pending_updates=False)
        offset: int | None = None
        chat_locks: dict[str, tuple[threading.Lock, int]] = {}
        locks_guard = threading.Lock()
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="tg-upd") as pool:
            log.info("Telegram getUpdates long-polling started")

            def _dispatch(upd: dict[str, Any]) -> None:
                key = _update_chat_key(upd)
                with locks_guard:
                    lock, cnt = chat_locks.get(key) or (threading.Lock(), 0)
                    chat_locks[key] = (lock, cnt + 1)

                def _run() -> None:
                    try:
                        with lock:
                            try:
                                self.handle_update(upd)
                            except Exception:
                                log.exception(
                                    "Telegram update failed: %s", upd.get("update_id")
                                )
                    finally:
                        with locks_guard:
                            lk, rem = chat_locks.get(key, (lock, 1))
                            if rem <= 1 and not lk.locked() and len(chat_locks) > 1000:
                                chat_locks.pop(key, None)
                            else:
                                chat_locks[key] = (lk, max(0, rem - 1))

                pool.submit(_run)

            while not ev.is_set():
                try:
                    offset = self.poll_once(
                        offset=offset,
                        timeout=timeout,
                        api=poll_api,
                        dispatch=_dispatch,
                    )
                except TelegramApiError as exc:
                    desc = exc.description.lower()
                    if exc.status == 409 or "webhook" in desc:
                        log.warning("Telegram polling conflict (%s) — clearing webhook", exc)
                        poll_api.delete_webhook(drop_pending_updates=False)
                    else:
                        log.warning("Telegram getUpdates error: %s", exc)
                    ev.wait(3.0)
                except Exception as exc:
                    log.warning(
                        "Telegram getUpdates failed: %s",
                        scrub_telegram_token(exc, poll_api.token),
                    )
                    ev.wait(3.0)
