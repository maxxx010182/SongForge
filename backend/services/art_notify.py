"""Уведомления администратору в Макс-бот по Арт-студии и Арт-выставке."""

from __future__ import annotations

from backend.logger import log
from backend.settings import ADMIN_MAX_USER_ID, MAX_BOT_TOKEN, SITE_URL


def _abs_image_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    base = (SITE_URL or "").strip().rstrip("/")
    if base.startswith("https://") and url.startswith("/"):
        return f"{base}{url}"
    return ""


def notify_admin_art(text: str, *, image_url: str = "") -> None:
    """Безопасно отправить уведомление админу в Макс (если настроен)."""
    if not ADMIN_MAX_USER_ID or not MAX_BOT_TOKEN:
        return
    try:
        from backend.services.max_api import MaxApi

        api = MaxApi()
        if not api.configured():
            return
        abs_img = _abs_image_url(image_url)
        clean_text = (text or "").strip()[:3500]
        if not clean_text:
            return
        if abs_img:
            res = api.send_message(
                user_id=ADMIN_MAX_USER_ID,
                text=clean_text,
                image_url=abs_img,
            )
            if res is not None:
                return
        api.send_message(user_id=ADMIN_MAX_USER_ID, text=clean_text)
    except Exception:
        log.exception("art_notify: failed to send MAX notification")
