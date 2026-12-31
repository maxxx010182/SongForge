"""Отправка кодов входа и сервисных писем по SMTP (stdlib)."""

from __future__ import annotations

import html as html_lib
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from backend.logger import log
from backend.settings import (
    ALERT_EMAIL,
    SITE_URL,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
    SMTP_USE_TLS,
)


def _sender_address() -> str:
    return SMTP_FROM or SMTP_USER or "noreply@sozdaipesnu.ru"


def _format_from_header(sender: str) -> str:
    name, addr = parseaddr(sender or "")
    addr = addr or "noreply@sozdaipesnu.ru"
    return formataddr((name or "СоздайСвоюПесню", addr))


def _domain_of(sender: str) -> str:
    _, addr = parseaddr(sender or "")
    if "@" in addr:
        return addr.split("@", 1)[1].strip() or "sozdaipesnu.ru"
    host = SITE_URL.replace("https://", "").replace("http://", "").split("/", 1)[0]
    host = host.split(":", 1)[0].strip()
    return host or "sozdaipesnu.ru"


def _apply_standard_headers(
    msg: EmailMessage,
    *,
    sender: str,
    to_email: str,
    reply_to: str = "",
    unsubscribe_url: str = "",
) -> None:
    _, sender_addr = parseaddr(sender)
    domain = _domain_of(sender)
    msg["From"] = _format_from_header(sender)
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=domain)
    rt = (reply_to or "").strip() or (ALERT_EMAIL if "@" in ALERT_EMAIL else sender_addr)
    if "@" in rt:
        msg["Reply-To"] = rt
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"


def _demo_copy(kind: str, title: str, listened: bool) -> tuple[str, str, str, str]:
    clean_title = " ".join((title or "Ваша песня").split())[:80]
    quoted = f"«{clean_title}»" if clean_title else ""
    if kind == "email_ready" or kind == "ready":
        subject = (
            f"Песня {quoted} готова к прослушиванию"
            if quoted
            else "Ваша песня готова к прослушиванию"
        )
        lead = (
            f"Два варианта вашей песни {quoted} уже готовы в студии СоздайСвоюПесню."
            if quoted
            else "Два варианта вашей песни уже готовы в студии СоздайСвоюПесню."
        )
        body = (
            "Откройте фонотеку по ссылке ниже — ознакомительные отрывки по 60 секунд "
            "доступны сразу, а понравившиеся версии можно забрать целиком в MP3 вместе с обложкой."
        )
        cta = "Слушать варианты песни"
        return subject, lead, body, cta

    if listened:
        if kind == "email_d1":
            subject = (
                f"Полные версии песни {quoted} ждут в фонотеке"
                if quoted
                else "Полные версии вашей песни ждут в фонотеке"
            )
            lead = (
                f"Вы уже слушали отрывок песни {quoted} — оба готовых варианта сохранены."
                if quoted
                else "Вы уже слушали отрывок вашей песни — оба готовых варианта сохранены."
            )
            body = (
                "Полные треки до финала в формате MP3, текст и обложка доступны "
                "для открытия в вашей фонотеке по кнопке ниже."
            )
            cta = "Открыть полные версии"
            return subject, lead, body, cta
        subject = (
            f"Песня {quoted}: два готовых варианта ещё в фонотеке"
            if quoted
            else "Ваши два варианта песни ещё в фонотеке"
        )
        lead = (
            f"Напоминаем о песне {quoted}, которую вы создавали в студии."
            if quoted
            else "Напоминаем о песне, которую вы создавали в студии."
        )
        body = (
            "Оба полных варианта (с вокалом до конца трека, чистым MP3 и обложкой) "
            "можно послушать или забрать в постоянную фонотеку."
        )
        cta = "Открыть фонотеку"
        return subject, lead, body, cta

    subject = (
        f"Два варианта песни {quoted} ждут прослушивания"
        if quoted
        else "Ваши два варианта песни ждут прослушивания"
    )
    lead = (
        f"Вы заказывали песню {quoted} — она уже собрана в студии."
        if quoted
        else "Ваша песня уже собрана в студии СоздайСвоюПесню."
    )
    body = (
        "Оба варианта лежат в вашей фонотеке: можно бесплатно послушать отрывки "
        "по 60 секунд и при желании забрать полные версии."
    )
    cta = "Послушать демо"
    return subject, lead, body, cta


class EmailService:
    def is_configured(self) -> bool:
        return bool(SMTP_HOST)

    def send_auth_code(self, *, to_email: str, code: str) -> None:
        if not self.is_configured():
            raise RuntimeError("SMTP не настроен")
        sender = _sender_address()
        msg = EmailMessage()
        msg["Subject"] = "Код входа — СоздайСвоюПесню"
        _apply_standard_headers(msg, sender=sender, to_email=to_email)
        msg.set_content(
            f"Ваш одноразовый код для входа в СоздайСвоюПесню: {code}\n\n"
            f"Код действует 15 минут. Если вы не запрашивали вход, просто проигнорируйте это письмо.\n"
        )
        safe_code = html_lib.escape(str(code))
        msg.add_alternative(
            f"""<!doctype html>
<html lang="ru"><body style="margin:0;padding:24px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#18181b;">
<div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #e4e4e7;border-radius:16px;padding:24px;">
  <div style="font-size:15px;font-weight:700;color:#18181b;margin-bottom:12px;">СоздайСвоюПесню</div>
  <p style="margin:0 0 14px;font-size:15px;line-height:1.5;color:#27272a;">Ваш код для входа в студию:</p>
  <div style="font-size:28px;font-weight:700;letter-spacing:6px;color:#09090b;background:#fef3c7;border:1px solid #fcd34d;border-radius:12px;padding:12px 16px;text-align:center;margin:0 0 16px;">{safe_code}</div>
  <p style="margin:0;font-size:13px;line-height:1.5;color:#71717a;">Код действует 15 минут. Если вы не запрашивали вход, просто проигнорируйте это письмо.</p>
</div>
</body></html>""",
            subtype="html",
        )
        self._deliver(msg)

    def send_demo_ready_email(
        self,
        *,
        to_email: str,
        title: str,
        listen_url: str,
        unsubscribe_url: str = "",
        kind: str = "email_ready",
        listened: bool = False,
    ) -> bool:
        """Сервисное письмо о готовой песне / демо. Возвращает True при успешной отправке."""
        if not self.is_configured():
            return False
        to_email = (to_email or "").strip()
        if "@" not in to_email:
            return False
        sender = _sender_address()
        subject, lead, body, cta = _demo_copy(kind, title, listened)
        msg = EmailMessage()
        msg["Subject"] = subject
        _apply_standard_headers(
            msg,
            sender=sender,
            to_email=to_email,
            unsubscribe_url=unsubscribe_url,
        )
        unsub_plain = (
            f"\nОтписаться от уведомлений о песнях: {unsubscribe_url}\n"
            if unsubscribe_url
            else "\n"
        )
        msg.set_content(
            f"{lead}\n\n"
            f"{body}\n\n"
            f"{cta}: {listen_url}\n"
            f"{unsub_plain}"
        )
        safe_lead = html_lib.escape(lead)
        safe_body = html_lib.escape(body)
        safe_cta = html_lib.escape(cta)
        safe_url = html_lib.escape(listen_url, quote=True)
        unsub_html = (
            f'<p style="margin:18px 0 0;font-size:12px;color:#a1a1aa;">'
            f'Вы получили это письмо, потому что создавали песню в студии СоздайСвоюПесню. '
            f'<a href="{html_lib.escape(unsubscribe_url, quote=True)}" style="color:#71717a;">Отписаться от напоминаний</a></p>'
            if unsubscribe_url
            else ""
        )
        msg.add_alternative(
            f"""<!doctype html>
<html lang="ru"><body style="margin:0;padding:24px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#18181b;">
<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e4e4e7;border-radius:16px;padding:26px;">
  <div style="font-size:15px;font-weight:700;color:#18181b;margin-bottom:14px;">СоздайСвоюПесню</div>
  <p style="margin:0 0 12px;font-size:16px;font-weight:600;line-height:1.45;color:#18181b;">{safe_lead}</p>
  <p style="margin:0 0 20px;font-size:14px;line-height:1.55;color:#3f3f46;">{safe_body}</p>
  <div style="margin:0 0 8px;">
    <a href="{safe_url}" style="display:inline-block;padding:12px 22px;border-radius:12px;background:#eab308;color:#09090b;font-size:14px;font-weight:700;text-decoration:none;">{safe_cta}</a>
  </div>
  <p style="margin:12px 0 0;font-size:12px;line-height:1.5;color:#71717a;word-break:break-all;">Если кнопка не открывается: <a href="{safe_url}" style="color:#52525b;">{safe_url}</a></p>
  {unsub_html}
</div>
</body></html>""",
            subtype="html",
        )
        try:
            self._deliver(msg)
        except Exception:
            return False
        return True

    def send_owner_note(self, text: str) -> bool:
        """Короткое письмо владельцу. False, если почта не настроена или не ушла."""
        if not self.is_configured():
            log.warning("owner note skipped: smtp is off")
            return False
        to = ALERT_EMAIL
        if "@" not in to:
            log.warning("owner note skipped: no address")
            return False
        sender = _sender_address()
        msg = EmailMessage()
        msg["Subject"] = "СоздайСвоюПесню: нужна проверка"
        _apply_standard_headers(msg, sender=sender, to_email=to)
        msg.set_content(text.strip() + "\n\nОткройте админку сайта.\n")
        try:
            self._deliver(msg)
        except Exception:
            log.warning("owner note was not sent")
            return False
        return True

    def _deliver(self, msg: EmailMessage) -> None:
        try:
            if SMTP_USE_TLS:
                with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
                    smtp.ehlo()
                    smtp.starttls()
                    smtp.ehlo()
                    if SMTP_USER:
                        smtp.login(SMTP_USER, SMTP_PASSWORD)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
                    if SMTP_USER:
                        smtp.login(SMTP_USER, SMTP_PASSWORD)
                    smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            log.error(
                "SMTP auth failed host=%s port=%s user=%s: %s",
                SMTP_HOST,
                SMTP_PORT,
                SMTP_USER,
                exc,
            )
            raise RuntimeError(
                "Ошибка авторизации SMTP (проверьте SMTP_USER / SMTP_PASSWORD)"
            ) from exc
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            log.error(
                "SMTP send failed host=%s port=%s to=%s: %s",
                SMTP_HOST,
                SMTP_PORT,
                msg["To"],
                exc,
            )
            raise RuntimeError("Не удалось отправить письмо — проверьте настройки почты") from exc
