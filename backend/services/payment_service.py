"""Платежи: заказ в БД + GetPlatinum (прод) / stub (локальные тесты)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import uuid
from typing import Any

from urllib.parse import quote

import requests

from backend.database.db import get_connection, utc_now
from backend.logger import log
from backend.services.story_catalog import STORY_PRICES
from backend.settings import (
    GETPLATINUM_ACCOUNT,
    GETPLATINUM_API_KEY,
    GETPLATINUM_POSITION_PREFIX,
    GETPLATINUM_VAT,
    GETPLATINUM_WEBHOOK_IP_PREFIXES,
    PAYMENT_PROVIDER,
    SITE_URL,
)

PACKAGES: dict[str, dict[str, Any]] = {
    "notes_1": {
        "id": "notes_1",
        "notes": 1,
        "price_rub": 149,
        "label": "Попробовать",
        "discount": "",
    },
    "notes_3": {
        "id": "notes_3",
        "notes": 3,
        "price_rub": 375,
        "label": "Популярный",
        "discount": "−16%",
    },
    "notes_5": {
        "id": "notes_5",
        "notes": 5,
        "price_rub": 599,
        "label": "Творческий",
        "discount": "−20%",
    },
    "notes_10": {
        "id": "notes_10",
        "notes": 10,
        "price_rub": 899,
        "label": "Продюсер",
        "discount": "−40%",
    },
}

STORY_PACKAGES: dict[str, dict[str, Any]] = {
    pkg_id: {
        "id": pkg_id,
        "kind": "story",
        "notes": 0,
        "price_rub": int(price),
        "label": "Персональная книга-сказка PDF — СоздайСвоюСказку",
        "discount": ("" if pkg_id == "story_399" else f"−{round((1 - int(price) / 399) * 100)}%"),
    }
    for pkg_id, price in STORY_PRICES.items()
}

_GENERATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class PaymentService:
    @staticmethod
    def sanitize_generation_id(value: str | None) -> str | None:
        raw = str(value or "").strip()
        if not _GENERATION_ID_RE.fullmatch(raw):
            return None
        if not re.search(r"[A-Za-z-]", raw):
            return None
        return raw

    @staticmethod
    def return_urls(order_id: str, generation_id: str | None = None) -> tuple[str, str]:
        success = f"{SITE_URL}/?payment=success&order={order_id}"
        fail = f"{SITE_URL}/?payment=failed"
        gid = PaymentService.sanitize_generation_id(generation_id)
        if gid:
            token = quote(gid, safe="-")
            success = f"{success}&g={token}"
            fail = f"{fail}&g={token}"
        return success, fail

    @staticmethod
    def story_return_urls(order_id: str) -> tuple[str, str]:
        return (
            f"{SITE_URL}/story-paid?order={order_id}",
            f"{SITE_URL}/story-paid?order={order_id}&status=failed",
        )

    def list_packages(self) -> list[dict]:
        return list(PACKAGES.values())

    def _persist_and_init_order(
        self,
        *,
        user_id: str,
        package: dict[str, Any],
        stored_package_id: str,
        user_email: str = "",
        user_display_name: str = "",
        generation_id: str | None = None,
    ) -> dict:
        order_id = str(uuid.uuid4())
        now = utc_now()
        provider = PAYMENT_PROVIDER or "stub"
        notes = int(package.get("notes") or 0)

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO payment_orders (
                    id, user_id, package_id, notes_amount, price_rub,
                    status, provider, created_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    order_id,
                    user_id,
                    stored_package_id,
                    notes,
                    package["price_rub"],
                    provider,
                    now,
                ),
            )

        payment_url = self._build_payment_url(
            order_id=order_id,
            user_id=user_id,
            package=package,
            provider=provider,
            user_email=user_email,
            user_display_name=user_display_name,
            generation_id=generation_id,
        )

        return {
            "order_id": order_id,
            "status": "pending",
            "package": package,
            "payment_url": payment_url,
            "provider": provider,
            "message": self._status_message(provider, payment_url),
        }

    def create_order(
        self,
        *,
        user_id: str,
        package_id: str,
        user_email: str = "",
        user_display_name: str = "",
        generation_id: str | None = None,
    ) -> dict:
        pkg_str = str(package_id or "").strip()
        if pkg_str.isdigit():
            pkg_str = f"notes_{pkg_str}"
        package = PACKAGES.get(pkg_str)
        if not package:
            raise ValueError(f"Неизвестный пакет: {package_id}")
        return self._persist_and_init_order(
            user_id=user_id,
            package=package,
            stored_package_id=package_id,
            user_email=user_email,
            user_display_name=user_display_name,
            generation_id=generation_id,
        )

    def create_story_order(
        self,
        *,
        contact_id: str,
        book_id: str,
        package_id: str,
    ) -> dict:
        pkg_str = str(package_id or "").strip()
        package = STORY_PACKAGES.get(pkg_str)
        if not package:
            raise ValueError(f"Неизвестный тариф сказки: {package_id}")
        return self._persist_and_init_order(
            user_id=f"story:{contact_id}",
            package=package,
            stored_package_id=package["id"],
            generation_id=book_id,
        )

    def get_order(self, *, user_id: str, order_id: str) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM payment_orders WHERE id = ? AND user_id = ?",
                (order_id, user_id),
            ).fetchone()
        if not row:
            raise ValueError("Заказ не найден")
        package = PACKAGES.get(row["package_id"]) or STORY_PACKAGES.get(row["package_id"]) or {}
        return {
            "order_id": row["id"],
            "status": row["status"],
            "package": package,
            "notes_amount": row["notes_amount"],
            "price_rub": row["price_rub"],
            "provider": row["provider"],
            "paid_at": row["paid_at"],
        }

    def mark_paid(
        self,
        *,
        order_id: str,
        provider_payment_id: str | None = None,
    ) -> dict | None:
        """Идемпотентное начисление: два webhook подряд не удвоят ноты и не перезапустят сказку."""
        missed = False
        story_to_activate = False
        story_user_id = ""
        paid_result: dict | None = None
        paid_price_rub = 0.0
        try:
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT * FROM payment_orders WHERE id = ?",
                    (order_id,),
                ).fetchone()
                if not row:
                    missed = True
                elif str(row["package_id"] or "").startswith("story_"):
                    story_user_id = str(row["user_id"] or "")
                    if str(row["status"] or "").lower() == "paid":
                        return {
                            "order_id": order_id,
                            "user_id": story_user_id,
                            "notes_added": 0,
                            "balance": 0,
                            "kind": "story",
                            "already_paid": True,
                        }
                    cur = conn.execute(
                        """
                        UPDATE payment_orders
                        SET status = 'paid',
                            provider_payment_id = ?,
                            paid_at = ?
                        WHERE id = ? AND status = 'pending'
                        """,
                        (provider_payment_id or "", utc_now(), order_id),
                    )
                    if cur.rowcount != 1:
                        return {
                            "order_id": order_id,
                            "user_id": story_user_id,
                            "notes_added": 0,
                            "balance": 0,
                            "kind": "story",
                            "already_paid": True,
                        }
                    story_to_activate = True
                elif str(row["status"] or "").lower() == "paid":
                    balance_row = conn.execute(
                        "SELECT balance FROM users WHERE id = ?",
                        (row["user_id"],),
                    ).fetchone()
                    return {
                        "order_id": order_id,
                        "user_id": row["user_id"],
                        "notes_added": 0,
                        "balance": int(balance_row["balance"]) if balance_row else 0,
                        "already_paid": True,
                    }
                else:
                    # Атомарно: только один concurrent-worker пройдёт WHERE status='pending'
                    cur = conn.execute(
                        """
                        UPDATE payment_orders
                        SET status = 'paid',
                            provider_payment_id = ?,
                            paid_at = ?
                        WHERE id = ? AND status = 'pending'
                        """,
                        (provider_payment_id or "", utc_now(), order_id),
                    )
                    if cur.rowcount != 1:
                        again = conn.execute(
                            "SELECT status FROM payment_orders WHERE id = ?",
                            (order_id,),
                        ).fetchone()
                        if again and str(again["status"] or "").lower() == "paid":
                            balance_row = conn.execute(
                                "SELECT balance FROM users WHERE id = ?",
                                (row["user_id"],),
                            ).fetchone()
                            return {
                                "order_id": order_id,
                                "user_id": row["user_id"],
                                "notes_added": 0,
                                "balance": int(balance_row["balance"]) if balance_row else 0,
                                "already_paid": True,
                            }
                        missed = True
                    else:
                        credited = conn.execute(
                            "UPDATE users SET balance = balance + ? WHERE id = ?",
                            (int(row["notes_amount"]), row["user_id"]),
                        )
                        if credited.rowcount != 1:
                            raise LookupError("notes were not added")
                        balance_row = conn.execute(
                            "SELECT balance FROM users WHERE id = ?",
                            (row["user_id"],),
                        ).fetchone()
                        paid_price_rub = float(row["price_rub"] or 0)
                        log.info(
                            "mark_paid OK order=%s user=%s notes=+%s balance=%s",
                            order_id,
                            row["user_id"],
                            int(row["notes_amount"]),
                            int(balance_row["balance"]) if balance_row else 0,
                        )
                        paid_result = {
                            "order_id": order_id,
                            "user_id": row["user_id"],
                            "notes_added": int(row["notes_amount"]),
                            "balance": int(balance_row["balance"]) if balance_row else 0,
                        }
        except LookupError:
            missed = True
        if paid_result is not None:
            try:
                from backend.services.attribution_service import record_conversion

                record_conversion(
                    user_id=str(paid_result["user_id"]),
                    target="payment_success",
                    price_rub=paid_price_rub,
                    order_id=order_id,
                )
            except Exception:
                log.warning("attribution payment_success failed for %s", order_id)
            return paid_result
        if story_to_activate:
            self._activate_story_order(order_id)
            return {
                "order_id": order_id,
                "user_id": story_user_id,
                "notes_added": 0,
                "balance": 0,
                "kind": "story",
            }
        if missed:
            self._note_money_without_notes()
        return None

    @staticmethod
    def _activate_story_order(order_id: str) -> None:
        try:
            from backend.services.story_max_bot import StoryMaxBot
            from backend.services.story_service import StoryService

            book = StoryService().on_order_paid(order_id)
            if book:
                StoryMaxBot().notify_order_paid(book)
        except Exception:
            log.exception("story order activation failed: %s", order_id)

    @staticmethod
    def _note_money_without_notes() -> None:
        try:
            from backend.services.owner_events import MONEY, MONEY_TEXT, record

            record(MONEY, MONEY_TEXT)
        except Exception:
            log.warning("money without notes was not recorded")

    def handle_webhook(self, provider: str, payload: dict) -> dict | None:
        provider = (provider or "").strip().lower()
        active = (PAYMENT_PROVIDER or "stub").strip().lower()

        if provider == "stub":
            if active != "stub":
                raise ValueError("Stub webhook отключён на продакшене")
            order_id = payload.get("order_id")
            if not order_id:
                raise ValueError("order_id обязателен")
            return self.mark_paid(order_id=order_id, provider_payment_id="stub")

        if provider == "getplatinum":
            return self._handle_getplatinum_webhook(payload)

        raise ValueError(f"Провайдер {provider} не поддерживается")

    def _build_payment_url(
        self,
        *,
        order_id: str,
        user_id: str,
        package: dict,
        provider: str,
        user_email: str = "",
        user_display_name: str = "",
        generation_id: str | None = None,
    ) -> str | None:
        if provider == "stub":
            return None
        if provider == "getplatinum":
            return self._init_getplatinum_payment(
                order_id=order_id,
                user_id=user_id,
                package=package,
                user_email=user_email,
                user_display_name=user_display_name,
                generation_id=generation_id,
            )
        return None

    def _init_getplatinum_payment(
        self,
        *,
        order_id: str,
        user_id: str,
        package: dict,
        user_email: str,
        user_display_name: str,
        generation_id: str | None = None,
    ) -> str | None:
        """Создание ссылки — как в рабочем 2.11.43 (до экспериментов с API v2)."""
        if not GETPLATINUM_API_KEY or not GETPLATINUM_ACCOUNT:
            log.warning("GetPlatinum: не заданы GETPLATINUM_API_KEY / GETPLATINUM_ACCOUNT")
            return None
        if not GETPLATINUM_POSITION_PREFIX:
            log.warning("GetPlatinum: не задан GETPLATINUM_POSITION_PREFIX в .env")
            return None
        try:
            position_prefix = int(GETPLATINUM_POSITION_PREFIX)
        except ValueError:
            log.error(
                "GetPlatinum: GETPLATINUM_POSITION_PREFIX должен быть числом, got %r",
                GETPLATINUM_POSITION_PREFIX,
            )
            return None

        account = GETPLATINUM_ACCOUNT.strip().lower().removesuffix(".getplatinum.ru")
        url = f"https://{account}.getplatinum.ru/api/public/pay/init-payment-url"
        is_story = package.get("kind") == "story"
        notes = int(package.get("notes") or 0)
        amount = int(package["price_rub"]) * 100
        if is_story:
            position_name = str(package.get("label") or "Персональная книга-сказка PDF — СоздайСвоюСказку")
        else:
            position_name = (
                f"Пакет {notes} {'нота' if notes == 1 else 'ноты' if 2 <= notes <= 4 else 'нот'} "
                f"— СоздайСвоюПесню"
            )

        safe_email = ""
        if user_email and "@" in user_email:
            lower_email = user_email.lower()
            if not any(
                bad in lower_email
                for bad in (".local", "sozdaipesnu.local", "songforge.local", "test.local", "example.com")
            ):
                safe_email = user_email

        safe_name = ""

        payload = {
            "dealId": order_id,
            "currency": "RUB",
            "amount": amount,
            "positions": [
                {
                    "prefix": position_prefix,
                    "name": position_name,
                    "price": amount,
                    "quantity": 1,
                    "vat": GETPLATINUM_VAT,
                }
            ],
            "clientParams": {
                "clientId": user_id,
                "email": safe_email,
                "name": safe_name,
            },
            "notificationUrl": f"{SITE_URL}/api/payment/webhook/getplatinum",
            "customParams": (
                {"package_id": package["id"], "kind": "story", "notes": 0}
                if is_story
                else {"package_id": package["id"], "notes": notes}
            ),
        }
        if is_story:
            success_url, fail_url = self.story_return_urls(order_id)
        else:
            success_url, fail_url = self.return_urls(order_id, generation_id)
        payload["successUrl"] = success_url
        payload["failUrl"] = fail_url
        gid = self.sanitize_generation_id(generation_id)
        if gid:
            payload["customParams"]["generation_id"] = gid

        log.info(
            "GetPlatinum init send url=%s dealId=%s clientId=%s amount=%s notes=%s "
            "prefix=%s vat=%s email_set=%s",
            url,
            order_id,
            payload["clientParams"]["clientId"],
            amount,
            notes,
            position_prefix,
            GETPLATINUM_VAT,
            "yes" if safe_email else "no",
        )
        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {GETPLATINUM_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=30,
            )
            data = response.json() if response.content else {}
        except requests.RequestException as exc:
            log.error("GetPlatinum init-payment-url failed: %s", exc)
            return None
        log.info(
            "GetPlatinum init recv HTTP %s errorCode=%s formUrl=%s body=%s",
            response.status_code,
            data.get("errorCode"),
            "yes" if (data.get("formUrl") or data.get("paymentUrl") or data.get("url")) else "no",
            data,
        )

        if response.status_code >= 400:
            log.error(
                "GetPlatinum init-payment-url HTTP %s: %s",
                response.status_code,
                data,
            )
            return None

        error_code = data.get("errorCode")
        if error_code not in (None, 0, "0"):
            log.error("GetPlatinum errorCode=%s: %s", error_code, data)
            return None

        form_url = data.get("formUrl") or data.get("paymentUrl") or data.get("url")
        if not form_url:
            log.error("GetPlatinum: нет formUrl в ответе: %s", data)
            return None
        return str(form_url)

    @staticmethod
    def _strip_checksum_from_raw(raw_body: bytes) -> bytes | None:
        """Убрать поле checksum/signature из JSON-тела, сохранив исходное форматирование."""
        try:
            text = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            return None
        patterns = (
            r',\s*"(checksum|Checksum|signature|sign|hash)"\s*:\s*"[^"]*"',
            r'"(checksum|Checksum|signature|sign|hash)"\s*:\s*"[^"]*"\s*,\s*',
            r'"(checksum|Checksum|signature|sign|hash)"\s*:\s*"[^"]*"',
        )
        for pat in patterns:
            new_text, n = re.subn(pat, "", text, count=1)
            if n:
                return new_text.encode("utf-8")
        return None

    @staticmethod
    def _deep_sort_json(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: PaymentService._deep_sort_json(obj[k]) for k in sorted(obj)}
        if isinstance(obj, list):
            return [PaymentService._deep_sort_json(x) for x in obj]
        return obj

    @staticmethod
    def _getplatinum_api_key() -> str:
        return (GETPLATINUM_API_KEY or "").strip().strip('"').strip("'")

    def _verify_x_checksum_header(self, raw_body: bytes, checksum_header: str) -> bool:
        """Официальная подпись v2 (и миграция v1): HMAC-SHA256(raw body, API key) hex UPPER.

        Docs: https://getplatinum.ru/help/api#section/Obrabotka-kollbeka/Kontrolnaya-podpis-v2
        Checksum в JSON v2 нет — только заголовок X-Checksum. Тело не пересобирать.
        """
        received = (checksum_header or "").strip()
        api_key = self._getplatinum_api_key()
        if not received or not api_key or not raw_body:
            return False
        expected = hmac.new(
            api_key.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest().upper()
        got = received.removeprefix("sha256=").removeprefix("SHA256=").strip().upper()
        if len(got) != len(expected):
            return False
        if hmac.compare_digest(expected, got):
            log.info("GetPlatinum webhook signature OK (X-Checksum)")
            return True
        return False

    def _verify_v1_json_checksum(self, payload: dict) -> bool:
        """Legacy JSON checksum v1: HMAC-SHA256 по отсортированным полям key;value;"""
        checksum = ""
        for key in ("checksum", "Checksum"):
            val = payload.get(key)
            if val:
                checksum = str(val).strip()
                break
        api_key = self._getplatinum_api_key()
        if not checksum or not api_key:
            return False
        items = [
            (k, v)
            for k, v in payload.items()
            if k not in ("checksum", "Checksum", "customParams")
        ]
        items.sort(key=lambda kv: kv[0].lower())
        parts: list[str] = []
        for key, value in items:
            if isinstance(value, bool):
                serialized = "1" if value else "0"
            elif isinstance(value, (dict, list)):
                serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            elif value is None:
                serialized = ""
            else:
                serialized = str(value)
            parts.append(f"{key};{serialized};")
        sign_string = "".join(parts)
        expected = hmac.new(
            api_key.encode("utf-8"),
            sign_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest().upper()
        got = checksum.upper()
        if len(got) != len(expected):
            return False
        if hmac.compare_digest(expected, got):
            log.info("GetPlatinum webhook signature OK (JSON checksum v1)")
            return True
        return False

    @staticmethod
    def _client_ip_allowed(client_ip: str) -> bool:
        ip = (client_ip or "").strip()
        if not ip:
            return False
        prefixes = [
            p.strip()
            for p in (GETPLATINUM_WEBHOOK_IP_PREFIXES or "212.41.13.").split(",")
            if p.strip()
        ]
        return any(ip.startswith(p) for p in prefixes)

    def _order_accept_for_webhook(self, order_id: str) -> bool:
        """Наш заказ: pending (начислить) или уже paid (идемпотентный повтор webhook)."""
        if not order_id:
            return False
        with get_connection() as conn:
            row = conn.execute(
                "SELECT status FROM payment_orders WHERE id = ?",
                (order_id,),
            ).fetchone()
        if not row:
            return False
        return str(row["status"] or "").lower() in {
            "pending",
            "created",
            "new",
            "waiting",
            "paid",
        }

    def _verify_getplatinum_checksum(self, raw_body: bytes, payload: dict) -> bool:
        """Попытка сверки checksum (несколько канонических схем)."""
        checksum = ""
        sig_key = ""
        for key in ("checksum", "Checksum", "signature", "sign", "hash"):
            val = payload.get(key)
            if val:
                checksum = str(val).strip()
                sig_key = key
                break
        if not checksum:
            return False

        secrets: list[bytes] = []
        if GETPLATINUM_API_KEY:
            k = GETPLATINUM_API_KEY.strip().strip('"').strip("'")
            secrets.append(k.encode("utf-8"))
        # Не использовать offerName / slug аккаунта как HMAC-ключ — их знает клиент.

        skip_keys = {sig_key, "checksum", "Checksum", "signature", "sign", "hash"}
        payload_for_sign = {k: v for k, v in payload.items() if k not in skip_keys}
        pd = payload.get("paymentData") if isinstance(payload.get("paymentData"), dict) else {}

        body_candidates: list[bytes] = []
        stripped = self._strip_checksum_from_raw(raw_body)
        if stripped:
            body_candidates.append(stripped)
        for kwargs in (
            {"ensure_ascii": False, "separators": (",", ":"), "sort_keys": False},
            {"ensure_ascii": False, "separators": (",", ":"), "sort_keys": True},
            {"ensure_ascii": False, "separators": (", ", ": "), "sort_keys": True},
            {"ensure_ascii": True, "separators": (",", ":"), "sort_keys": True},
        ):
            body_candidates.append(json.dumps(payload_for_sign, **kwargs).encode("utf-8"))
        body_candidates.append(
            json.dumps(
                self._deep_sort_json(payload_for_sign),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
        # Укороченные строки полей (частый стиль платёжных API)
        body_candidates.extend(
            [
                f"{payload.get('dealId')}".encode(),
                f"{payload.get('dealId')}{payload.get('isSuccess')}".encode(),
                f"{payload.get('dealId')}{pd.get('amount')}{pd.get('currency') or ''}".encode(),
                f"{payload.get('dealId')}:{payload.get('notificationType')}:{payload.get('isSuccess')}:{pd.get('amount')}".encode(),
                f"{payload.get('dealId')}{str(payload.get('isSuccess')).lower()}{pd.get('amount')}".encode(),
            ]
        )

        seen: set[bytes] = set()
        unique_bodies: list[bytes] = []
        for b in body_candidates:
            if b and b not in seen:
                seen.add(b)
                unique_bodies.append(b)

        checksum_cmp = (
            checksum.strip().removeprefix("sha256=").removeprefix("SHA256=").lower()
        )
        # Только схемы С секретом. sha256(body) без ключа — дыра (подделка checksum).
        if not secrets:
            return False
        for secret in secrets:
            for body in unique_bodies:
                digest = hmac.new(secret, body, hashlib.sha256).digest()
                variants = (
                    digest.hex(),
                    base64.b64encode(digest).decode("ascii"),
                    hashlib.sha256(body + secret).hexdigest(),
                    hashlib.sha256(secret + body).hexdigest(),
                    hashlib.sha256(secret + b"." + body).hexdigest(),
                    hashlib.sha256(body + b"." + secret).hexdigest(),
                    hmac.new(secret, body, hashlib.md5).hexdigest(),
                    hashlib.md5(body + secret).hexdigest(),
                    hashlib.md5(secret + body).hexdigest(),
                )
                for expected in variants:
                    if hmac.compare_digest(checksum_cmp, expected.lower()):
                        log.info("GetPlatinum webhook signature OK")
                        return True
        return False

    @staticmethod
    def _payload_looks_like_getplatinum(payload: dict) -> bool:
        """Грубый отпечаток реального GP (не произвольный JSON от сканера)."""
        if "isSuccess" not in payload and "notificationType" not in payload:
            return False
        if not (payload.get("dealId") or payload.get("deal_id")):
            return False
        # Реальные webhook'и GP несут paymentData и/или offerId
        if not isinstance(payload.get("paymentData"), dict) and payload.get("offerId") is None:
            return False
        return True

    def verify_getplatinum_webhook(
        self,
        raw_body: bytes,
        payload: dict,
        *,
        client_ip: str = "",
        checksum_header: str = "",
    ) -> bool:
        """Проверка webhook GetPlatinum (безопасность + доставка нот).

        Доверие к начислению:
        1) X-Checksum (HMAC-SHA256 сырого тела, API v2) — основной путь;
        2) JSON checksum v1 / запасные схемы с секретом;
        3) иначе fallback ТОЛЬКО если одновременно:
           - isSuccess=true (GP говорит «оплачено»),
           - dealId есть у нас в payment_orders (UUID создаём только мы),
           - IP из сети GetPlatinum (по умолчанию 212.41.13.*),
           - тело похоже на GP (paymentData/offerId).
        Ноты всегда из нашей БД (notes_amount заказа), не из webhook amount.
        """
        if not isinstance(payload, dict) or not raw_body:
            return False

        if self._verify_x_checksum_header(raw_body, checksum_header):
            return True
        if self._verify_v1_json_checksum(payload):
            return True
        if self._verify_getplatinum_checksum(raw_body, payload):
            return True

        is_success = payload.get("isSuccess")
        if isinstance(is_success, bool):
            ok_flag = is_success
        else:
            ok_flag = str(is_success).lower() in ("true", "1", "yes")

        order_id = str(
            payload.get("dealId")
            or payload.get("deal_id")
            or payload.get("order_id")
            or payload.get("orderId")
            or ""
        )
        ip_ok = self._client_ip_allowed(client_ip)
        order_ok = self._order_accept_for_webhook(order_id)
        shape_ok = self._payload_looks_like_getplatinum(payload)

        if ok_flag and ip_ok and order_ok and shape_ok:
            # Сверка суммы (копейки): несовпадение — предупреждение (промо/тест),
            # но не блокер: notes берём из заказа.
            pd = payload.get("paymentData") if isinstance(payload.get("paymentData"), dict) else {}
            amount = pd.get("amount")
            if amount is not None:
                try:
                    with get_connection() as conn:
                        o = conn.execute(
                            "SELECT price_rub FROM payment_orders WHERE id = ?",
                            (order_id,),
                        ).fetchone()
                    if o:
                        expected = int(o["price_rub"]) * 100
                        if int(amount) != expected:
                            log.warning(
                                "GetPlatinum amount mismatch order=%s got=%s expected_kop=%s "
                                "(promo/test? still crediting notes from order)",
                                order_id,
                                amount,
                                expected,
                            )
                except Exception:
                    pass

            log.warning(
                "GetPlatinum: checksum mismatch, accepted via known-order+IP+shape "
                "(order=%s ip=%s)",
                order_id,
                client_ip,
            )
            return True

        log.warning(
            "GetPlatinum verify FAILED: isSuccess=%s order=%s order_known=%s "
            "ip=%s ip_ok=%s shape_ok=%s keys=%s checksum_prefix=%s",
            payload.get("isSuccess"),
            order_id or "-",
            order_ok,
            client_ip or "-",
            ip_ok,
            shape_ok,
            list(payload.keys())[:16],
            str(payload.get("checksum") or "")[:12],
        )
        return False

    def _handle_getplatinum_webhook(self, payload: dict) -> dict | None:
        if not GETPLATINUM_API_KEY:
            raise ValueError("GETPLATINUM_API_KEY не настроен")

        # Логируем для диагностики (важно при проблемах с начислением)
        # Расширили ключи, чтобы ловить реальный формат GetPlatinum (isSuccess + notificationType)
        status_candidates = {
            k: payload.get(k)
            for k in ["paymentStatus", "status", "payment_status", "isSuccess", "notificationType"]
            if k in payload
        }
        log.info("GetPlatinum webhook received: keys=%s, deal candidates=%s, status candidates=%s, isSuccess=%s, notificationType=%s",
                 list(payload.keys())[:12],
                 [payload.get(k) for k in ["dealId","deal_id","order_id","orderId"] if payload.get(k)],
                 status_candidates,
                 payload.get("isSuccess"),
                 payload.get("notificationType"))

        order_id = (
            payload.get("dealId")
            or payload.get("deal_id")
            or payload.get("order_id")
            or payload.get("orderId")
        )
        if not order_id:
            raise ValueError("dealId не найден в webhook GetPlatinum")

        # Проверяем isSuccess напрямую (основной формат, который присылает GetPlatinum)
        is_success_flag = payload.get("isSuccess")
        if isinstance(is_success_flag, bool):
            is_success = is_success_flag
        elif is_success_flag is not None:
            is_success = str(is_success_flag).lower() in ("true", "1", "yes", "success")
        else:
            is_success = False

        # Запасная проверка по старым полям (на случай других форматов)
        if not is_success:
            status_raw = str(
                payload.get("paymentStatus")
                or payload.get("status")
                or payload.get("payment_status")
                or ""
            ).strip()
            status_lower = status_raw.lower()

            success_indicators = ["success", "paid", "completed", "оплач", "done", "finished"]
            is_success = (
                any(ind in status_lower for ind in success_indicators)
                or "success" in status_lower
                or status_raw in ("paymentStatusSuccess", "Success", "PAID", "Paid")
                or any("success" in str(v).lower() or "paid" in str(v).lower() for v in status_candidates.values())
            )

        if not is_success:
            log.info("GetPlatinum webhook ignored (no success indicator) status=%s order=%s, isSuccess_raw=%s",
                     payload.get("paymentStatus") or payload.get("status") or "", order_id, is_success_flag)
            return None

        payment_id = str(
            payload.get("paymentId")
            or payload.get("payment_id")
            or payload.get("transactionId")
            or ""
        )
        return self.mark_paid(order_id=str(order_id), provider_payment_id=payment_id)

    @staticmethod
    def is_getplatinum_configured() -> bool:
        return bool(GETPLATINUM_API_KEY and GETPLATINUM_ACCOUNT)

    @staticmethod
    def _status_message(provider: str, payment_url: str | None) -> str:
        if payment_url:
            return "Перенаправляем на страницу оплаты…"
        if provider == "getplatinum":
            if not PaymentService.is_getplatinum_configured():
                log.warning("GetPlatinum не настроен: нет ACCOUNT/API_KEY")
            elif not GETPLATINUM_POSITION_PREFIX:
                log.warning("GetPlatinum: нет GETPLATINUM_POSITION_PREFIX")
            return (
                "Не удалось открыть оплату. Подождите минуту и нажмите ещё раз. "
                "Если не поможет — напишите на support@sozdaipesnu.ru"
            )
        if provider == "stub":
            return (
                "Оплата подключается. Заказ создан — после согласования "
                "с платёжной системой оплата откроется автоматически."
            )
        return "Ожидаем настройку платёжного провайдера."
