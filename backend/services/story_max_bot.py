"""Обработчик второго MAX-бота «СоздайСвоюСказку · по фото»."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from backend import settings
from backend.logger import log
from backend.services import helper_desk
from backend.services.art_director import check_art_safety
from backend.services.bot_support import (
    SUPPORT_PROMPT_TEXT,
    ask_bot_support,
    handle_owner_help_update,
    support_buttons,
)
from backend.services.max_api import (
    MaxApi,
    derive_max_webhook_secret,
    extract_message_image_urls,
)
from backend.services.rate_limit import limiter
from backend.services.story_catalog import (
    MAX_PAGE_REROLLS_PER_BOOK,
    MAX_REROLLS_PER_BOOK,
    PDF_FORMATS,
    STORY_AGES,
    STORY_PAGES_COUNT,
    STORY_STYLES,
    STORY_THEMES,
    get_theme,
)
from backend.services.story_image_engine import StoryImageError
from backend.services.story_service import (
    STAGE_AGE,
    STAGE_COVER_READY,
    STAGE_CUSTOM_IDEA,
    STAGE_FACTS,
    STAGE_GENDER,
    STAGE_IDLE,
    STAGE_NAME,
    STAGE_PHOTO,
    STAGE_PLOT,
    STAGE_STYLE,
    STAGE_THEME,
    StoryService,
    sign_story_pdf,
)
from backend.settings import (
    DATA_DIR,
    ROOT_DIR,
    SITE_URL,
    STORY_MAX_BOT_TOKEN,
    STORY_MAX_WEBHOOK_SECRET,
)

STORY_UPDATE_TYPES = [
    "bot_started",
    "message_created",
    "message_callback",
    "bot_stopped",
]

_WELCOME_IMAGE = ROOT_DIR / "assets" / "story-welcome.jpg"
_WELCOME_CACHE = DATA_DIR / "max_story_welcome.json"
STAGE_SUPPORT_PREFIX = "support:"

_SEEN_LOCK = threading.Lock()
_SEEN_UPDATES: dict[str, float] = {}
_IN_FLIGHT_CONTACTS: set[str] = set()
_IN_FLIGHT_PDF: set[tuple[str, str]] = set()


def _seen_update_once(key: str) -> bool:
    if not key:
        return True
    now = time.monotonic()
    with _SEEN_LOCK:
        stale = [k for k, ts in _SEEN_UPDATES.items() if now - ts > 600]
        for k in stale:
            del _SEEN_UPDATES[k]
        if key in _SEEN_UPDATES:
            return False
        _SEEN_UPDATES[key] = now
        return True


def story_webhook_secret() -> str:
    return derive_max_webhook_secret(
        STORY_MAX_WEBHOOK_SECRET,
        STORY_MAX_BOT_TOKEN,
        salt=b"sf-story-wh",
    )


def _cb_btn(text: str, payload: str, *, intent: str | None = None) -> dict:
    btn: dict = {"type": "callback", "text": text[:64], "payload": payload[:128]}
    if intent:
        btn["intent"] = intent
    return btn


def _link_btn(text: str, url: str) -> dict:
    return {"type": "link", "text": text[:64], "url": url}


def _is_story_admin(user_id: int | str) -> bool:
    uid = str(user_id or "").strip()
    if not uid:
        return False
    if helper_desk.is_owner(uid):
        return True
    extra = getattr(settings, "STORY_ADMIN_MAX_USER_IDS", ()) or ()
    return uid in {str(x).strip() for x in extra if str(x).strip()}


def _as_int(value: object) -> int | None:
    try:
        num = int(value)  # type: ignore[arg-type]
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _extract_actor(update: dict) -> tuple[int | None, str, int | None]:
    user = update.get("user") if isinstance(update.get("user"), dict) else {}
    cb = update.get("callback") if isinstance(update.get("callback"), dict) else {}
    cb_user = cb.get("user") if isinstance(cb.get("user"), dict) else {}
    msg = update.get("message") if isinstance(update.get("message"), dict) else {}
    sender = msg.get("sender") if isinstance(msg.get("sender"), dict) else {}
    recipient = msg.get("recipient") if isinstance(msg.get("recipient"), dict) else {}
    uid = (
        _as_int(user.get("user_id"))
        or _as_int(cb_user.get("user_id"))
        or _as_int(sender.get("user_id"))
        or _as_int(recipient.get("user_id"))
    )
    name = str(
        user.get("name")
        or user.get("first_name")
        or cb_user.get("name")
        or cb_user.get("first_name")
        or sender.get("name")
        or sender.get("first_name")
        or ""
    ).strip()
    cid = _as_int(update.get("chat_id")) or _as_int(recipient.get("chat_id"))
    return uid, name, cid


def _is_dialog(update: dict) -> bool:
    msg = update.get("message") if isinstance(update.get("message"), dict) else {}
    recipient = msg.get("recipient") if isinstance(msg.get("recipient"), dict) else {}
    chat_type = str(recipient.get("chat_type") or "").lower()
    if chat_type in {"chat", "channel"} or update.get("is_channel") is True:
        return False
    return True


def _is_bot_sender(update: dict) -> bool:
    msg = update.get("message") if isinstance(update.get("message"), dict) else {}
    sender = msg.get("sender") if isinstance(msg.get("sender"), dict) else {}
    return bool(sender.get("is_bot"))


class StoryMaxBot:
    """MAX-бот для персональных детских сказок с лицом ребёнка по фото."""

    def __init__(
        self,
        *,
        api: MaxApi | None = None,
        story: StoryService | None = None,
    ) -> None:
        self.api = api or MaxApi(token=STORY_MAX_BOT_TOKEN)
        self.story = story or StoryService()

    def subscribe_webhook(self) -> None:
        import os

        if os.getenv("PYTEST_CURRENT_TEST"):
            return
        if not self.api.configured():
            log.info("Story MAX bot: token not set, skip webhook subscribe")
            return
        site = (SITE_URL or "").rstrip("/")
        if not site.lower().startswith("https://"):
            log.warning("Story MAX bot: SITE_URL is not https, skip webhook subscribe")
            return
        secret = story_webhook_secret()
        if len(secret) < 5:
            log.warning("Story MAX bot: webhook secret too short")
            return
        hook_url = f"{site}/api/webhooks/max-story"
        existing = self.api.list_subscriptions()
        already = False
        for item in existing:
            url = str(item.get("url") or "")
            types = item.get("update_types") or []
            if url == hook_url and set(STORY_UPDATE_TYPES).issubset(set(types) or set(STORY_UPDATE_TYPES)):
                already = True
            elif url and url != hook_url:
                self.api.unsubscribe(url)
        if not already:
            ok = self.api.subscribe(
                url=hook_url,
                secret=secret,
                update_types=STORY_UPDATE_TYPES,
            )
            log.info("Story MAX bot webhook subscribe %s -> %s", hook_url, ok)

    def handle_payload(self, payload: dict | list | None) -> None:
        if payload is None:
            return
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    self.handle_update(item)
            return
        if not isinstance(payload, dict):
            return
        if isinstance(payload.get("updates"), list):
            for item in payload["updates"]:
                if isinstance(item, dict):
                    self.handle_update(item)
            return
        self.handle_update(payload)

    def handle_update(self, update: dict) -> None:
        update_type = str(update.get("update_type") or "")
        if update_type in {"bot_stopped", "dialog_removed"}:
            return
        if not _is_dialog(update):
            return
        if update_type == "message_created" and _is_bot_sender(update):
            return
        user_id, name, chat_id = _extract_actor(update)
        if not user_id:
            return
        msg_obj = update.get("message") if isinstance(update.get("message"), dict) else {}
        body_obj = msg_obj.get("body") if isinstance(msg_obj.get("body"), dict) else {}
        cb_obj = update.get("callback") if isinstance(update.get("callback"), dict) else {}
        dedup_raw = str(cb_obj.get("callback_id") or body_obj.get("mid") or "").strip()
        if dedup_raw and not _seen_update_once(f"{update_type}:{dedup_raw}"):
            return
        if not limiter.allow(f"story_wh:{user_id}", limit=30, window_sec=60.0):
            return
        if handle_owner_help_update(
            api=self.api,
            update=update,
            user_id=user_id,
            update_type=update_type,
            message_text=str(body_obj.get("text") or "").strip(),
        ):
            return

        contact = self.story.get_or_create_contact(
            max_user_id=user_id,
            chat_id=chat_id,
            name=name,
        )
        if update_type == "bot_started":
            self._send_welcome(contact)
            return
        if update_type == "message_callback":
            cb = update.get("callback") if isinstance(update.get("callback"), dict) else {}
            cb_id = str(cb.get("callback_id") or "")
            cb_payload = str(cb.get("payload") or "").strip()
            if cb_id:
                self.api.answer_callback(cb_id)
            self._on_callback(contact, cb_payload)
            return
        if update_type == "message_created":
            msg = update.get("message") if isinstance(update.get("message"), dict) else {}
            body = msg.get("body") if isinstance(msg.get("body"), dict) else {}
            text = str(body.get("text") or "").strip()
            image_urls = extract_message_image_urls(msg)
            self._on_message(contact, text=text, image_urls=image_urls)

    # ------------------------------------------------------------------
    # Помощники отправки и экраны воронки
    # ------------------------------------------------------------------

    def _welcome_image_payload(self) -> dict | None:
        if not _WELCOME_IMAGE.is_file():
            return None
        mtime = int(_WELCOME_IMAGE.stat().st_mtime)
        if _WELCOME_CACHE.is_file():
            try:
                saved = json.loads(_WELCOME_CACHE.read_text(encoding="utf-8"))
                if int(saved.get("mtime") or 0) == mtime and isinstance(saved.get("payload"), dict):
                    return saved["payload"]
            except (OSError, ValueError, TypeError):
                pass
        payload = self.api.upload_image(_WELCOME_IMAGE)
        if payload:
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                _WELCOME_CACHE.write_text(
                    json.dumps({"mtime": mtime, "payload": payload}),
                    encoding="utf-8",
                )
            except OSError:
                pass
        return payload

    def _studio_song_url(self, book_id: str = "", *, source: str = "story_bot") -> str:
        base = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
        params: dict[str, str] = {
            "utm_source": source,
            "utm_medium": "max",
            "utm_campaign": "kids_corner",
        }
        if book_id:
            params["story_id"] = book_id
        return f"{base}/?{urlencode(params)}"

    def _send(
        self,
        contact: dict,
        text: str,
        buttons: list[list[dict]] | None = None,
        *,
        image_payload: dict | None = None,
        file_payload: dict | None = None,
    ) -> dict | None:
        return self.api.send_message(
            user_id=contact["max_user_id"],
            text=text,
            buttons=buttons,
            image_payload=image_payload,
            file_payload=file_payload,
        )

    def _send_welcome(self, contact: dict) -> None:
        self.story.update_contact(contact["id"], stage=STAGE_IDLE)
        text = (
            "✨ Создадим сказку, где главный герой — ваш ребёнок!\n\n"
            "• Настоящее лицо героя по 1 фото на всех иллюстрациях\n"
            "• 14 волшебных миров (56 сюжетов + своя идея) и 10 стилей рисунка\n"
            "• Тёплая история с доброй моралью, любимым питомцем или игрушкой\n"
            "• 12 страниц (обложка, 10 глав с героем и финальная QR-страница для песни)\n"
            "🎁 Все 3 формата PDF уже включены бесплатно (книга A4, альбом A4 и квадрат 21×21 см — с адаптированной обложкой под каждый формат)\n\n"
            "Первую обложку по вашему фото рисуем бесплатно 👇"
        )
        rows = [
            [_cb_btn("📖 Создать сказку", "new_story", intent="positive")],
        ]
        if self.story.list_done_books(contact["id"], limit=1):
            rows.append([_cb_btn("📚 Мои готовые сказки", "my_books")])
        rows.append(
            [
                _cb_btn("🏠 Меню", "menu"),
                _cb_btn("💬 Поддержка", "support:ask"),
            ]
        )
        self._send(
            contact,
            text,
            rows,
            image_payload=self._welcome_image_payload(),
        )

    def _send_menu(self, contact: dict) -> None:
        self.story.update_contact(contact["id"], stage=STAGE_IDLE)
        rows = [
            [_cb_btn("📖 Новая сказка", "new_story", intent="positive")],
        ]
        if self.story.list_done_books(contact["id"], limit=1):
            rows.append([_cb_btn("📚 Мои сказки", "my_books")])
        rows.append(
            [
                _cb_btn("💬 Как это работает", "faq"),
                _cb_btn("🤝 Поддержка", "support:ask"),
            ]
        )
        rows.append([_link_btn("🎵 Песня или колыбельная для ребёнка", self._studio_song_url())])
        self._send(
            contact,
            "🏠 Главное меню «Сказка по фото | Создай Свою Сказку»\n\nВыберите действие:",
            rows,
        )

    def _send_faq(self, contact: dict) -> None:
        site = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
        text = (
            "💬 Как создаётся книга:\n"
            "1. Вы выбираете имя, пол и возраст героя (6 групп), один из 10 стилей и любой из 56 сюжетов в 14 мирах (или пишете свою идею).\n"
            "2. Присылаете 1 крупное фото — нейросеть сохраняет узнаваемое лицо и бесплатно рисует обложку.\n"
            "3. Умный сказочник пишет цельную историю с доброй моралью, а нейросеть рисует 10 иллюстраций с героем — "
            "получается книга на 12 страниц (обложка, 10 глав и финальная QR-страница для создания песни по сказке).\n"
            "🎁 После готовности вы бесплатно получаете сразу все 3 формата PDF для печати с адаптированной под каждый формат обложкой (книга A4, альбом A4 и квадрат 21×21 см).\n\n"
            "🔒 Обработка фото:\n"
            "Фотография используется только для создания вашей книги и автоматически удаляется сразу после генерации."
        )
        rows = [
            [_cb_btn("📖 Создать сказку", "new_story", intent="positive")],
            [
                _link_btn("Политика", f"{site}/legal/privacy?bot=story"),
                _link_btn("Согласие", f"{site}/legal/consent?bot=story"),
            ],
            [
                _cb_btn("🏠 Меню", "menu"),
                _cb_btn("💬 Поддержка", "support:ask"),
            ],
        ]
        self._send(contact, text, rows)

    def _ask_name(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_NAME)
        self._send(
            contact,
            "👤 Как зовут героя?\n\n"
            "Напишите имя (1–3 слова) — именно так оно будет на обложке и в каждой главе.\n"
            "Например: Ариша, Димочка или Бабушка Лена (героем сказки можно сделать и взрослого).",
            [[_cb_btn("❌ Отмена", "menu")]],
        )

    def _ask_gender(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_GENDER)
        self._send(
            contact,
            "🧒 Кто главный герой сказки?\n\n"
            "Это нужно, чтобы все глаголы, обращения и окончания в книге были без ошибок.",
            [
                [_cb_btn("👧 Девочка / женщина", "gender:girl")],
                [_cb_btn("👦 Мальчик / мужчина", "gender:boy")],
                [_cb_btn("↩ Назад", "back:name"), _cb_btn("❌ Отмена", "menu")],
            ],
        )

    def _ask_age(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_AGE)
        rows: list[list[dict]] = []
        pair: list[dict] = []
        for age in STORY_AGES:
            pair.append(_cb_btn(age.label, f"age:{age.id}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([_cb_btn("↩ Назад", "back:gender"), _cb_btn("❌ Отмена", "menu")])
        self._send(
            contact,
            "🎂 Сколько лет герою?\n\nОт возраста зависят сложность слов и атмосфера сказки.",
            rows,
        )

    def _ask_style(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_STYLE)
        lines = ["🎨 Выберите стиль иллюстраций:\n"]
        rows: list[list[dict]] = []
        pair: list[dict] = []
        for st in STORY_STYLES:
            lines.append(f"• {st.label} — {st.short_hint}")
            pair.append(_cb_btn(st.label, f"style:{st.id}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([_cb_btn("↩ Назад", "back:age"), _cb_btn("❌ Отмена", "menu")])
        self._send(contact, "\n".join(lines), rows)

    def _ask_theme(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_THEME)
        rows: list[list[dict]] = []
        pair: list[dict] = []
        for th in STORY_THEMES:
            if th.id == "custom":
                continue
            pair.append(_cb_btn(th.label, f"theme:{th.id}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([_cb_btn("✏️ Своя тема и сюжет", "theme:custom")])
        rows.append([_cb_btn("↩ Назад", "back:style"), _cb_btn("❌ Отмена", "menu")])
        self._send(contact, "🗺 Выберите тему сказки:", rows)

    def _ask_plot(self, contact: dict, theme_id: str) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_PLOT)
        theme = get_theme(theme_id)
        lines = [f"{theme.label}: выберите сюжет\n"]
        rows: list[list[dict]] = [[_cb_btn("🎲 Удивите меня", "plot:surprise", intent="positive")]]
        for pl in theme.plots:
            lines.append(f"• {pl.title} — {pl.moral}")
            rows.append([_cb_btn(pl.title, f"plot:{pl.id}")])
        rows.append([_cb_btn("↩ Назад", "back:theme"), _cb_btn("❌ Отмена", "menu")])
        self._send(contact, "\n".join(lines), rows)

    def _ask_custom_idea(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_CUSTOM_IDEA)
        self._send(
            contact,
            "✏️ Напишите идею своей сказки\n\n"
            "Например: «Миша и его корги Тоби находят в саду дверь в город динозавров».",
            [[_cb_btn("↩ Назад", "back:theme"), _cb_btn("❌ Отмена", "menu")]],
        )

    def _ask_facts(self, contact: dict) -> None:
        draft = self.story.get_draft(contact)
        back_target = "custom_idea" if draft.get("theme_id") == "custom" else "plot"
        contact = self.story.update_contact(contact["id"], stage=STAGE_FACTS)
        self._send(
            contact,
            "✨ Детали о герое (по желанию)\n\n"
            "Можно добавить питомца, любимую игрушку, предметы или увлечение — они попадут на обложку и в сюжет.\n"
            "Например: рыжая кошка Буся, плюшевый мишка, любит рисовать звёзды.\n\n"
            "💡 Не добавляйте других членов семьи и родственников: без их фото нейросеть сделает чужие лица и возможна путаница на страницах.",
            [
                [_cb_btn("⏭ Пропустить", "facts:skip")],
                [_cb_btn("↩ Назад", f"back:{back_target}"), _cb_btn("❌ Отмена", "menu")],
            ],
        )

    def _ask_photo(self, contact: dict) -> None:
        contact = self.story.update_contact(contact["id"], stage=STAGE_PHOTO)
        if not (contact.get("consent_at") or "").strip():
            site = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
            self._send(
                contact,
                "🔒 Согласие перед загрузкой фото\n\n"
                "Подтвердите согласие на обработку фотографии героя для создания книги. "
                "Исходное фото удаляется автоматически сразу после завершения генерации PDF.",
                [
                    [_cb_btn("✅ Согласен(на), загрузить фото", "consent:accept", intent="positive")],
                    [
                        _link_btn("Политика", f"{site}/legal/privacy?bot=story"),
                        _link_btn("Согласие", f"{site}/legal/consent?bot=story"),
                    ],
                    [_cb_btn("↩ Назад", "back:facts"), _cb_btn("❌ Отмена", "menu")],
                ],
            )
            return
        self._send(
            contact,
            "📸 Пришлите 1 фото главного героя\n\n"
            "• Один человек в кадре (крупно, без группы людей и без тёмных очков)\n"
            "• Хорошее ровное освещение\n"
            "• Наряд, образ и любимый питомец с обложки бережно перенесутся в страницы книги",
            [[_cb_btn("↩ Назад", "back:facts"), _cb_btn("❌ Отмена", "menu")]],
        )

    def _send_cover_offer(self, contact: dict, book: dict) -> None:
        img_payload = None
        cover_path = Path(str(book.get("cover_path") or ""))
        if cover_path.is_file():
            img_payload = self.api.upload_image(cover_path)
        price = int(book.get("price_rub") or 399)
        pkg = f"story_{price}" if price in {399, 299, 249} else "story_399"
        rerolls_left = max(0, MAX_REROLLS_PER_BOOK - int(book.get("rerolls_used") or 0))

        story_data: dict = {}
        try:
            parsed_sj = json.loads(book.get("story_json") or "{}")
            if isinstance(parsed_sj, dict):
                story_data = parsed_sj
        except (ValueError, TypeError):
            pass
        variants = [
            v for v in (story_data.get("cover_variants") or [])
            if isinstance(v, dict) and Path(str(v.get("path") or "")).is_file()
        ]
        active_idx = int(story_data.get("active_cover_idx") or 0)
        has_multi = len(variants) > 1
        buy_label = (
            f"✨ Создать сказку (обл. №{active_idx + 1}) — {price} ₽"
            if has_multi
            else f"✨ Создать сказку — {price} ₽"
        )

        row2: list[dict] = []
        if rerolls_left > 0:
            row2.append(_cb_btn(f"🔄 Другая обложка ({rerolls_left})", f"reroll:{book['id']}"))
        row2.append(_cb_btn("✏️ Изменить анкету", "edit_quiz"))
        buttons = [
            [_cb_btn(buy_label, f"buy:{pkg}:{book['id']}", intent="positive")],
        ]
        if has_multi:
            pick_row = [
                _cb_btn(
                    f"{'✅' if int(v.get('idx', -1)) == active_idx else '🖼'} Обложка {int(v.get('idx', 0)) + 1}",
                    f"cov_pick:{book['id']}:{int(v.get('idx', 0))}",
                )
                for v in variants
            ]
            buttons.append(pick_row)
        if _is_story_admin(contact.get("max_user_id") or ""):
            buttons.append([_cb_btn("🧪 Бесплатный тест (админ)", f"admin_free_test:{book['id']}")])
        buttons.extend(
            [
                row2,
                [_cb_btn("🏠 Меню", "menu"), _cb_btn("💬 Поддержка", "support:ask")],
            ]
        )
        pick_note = (
            f"\n🎨 Выбрана обложка №{active_idx + 1} из {len(variants)} — можно переключиться на любой прошлый вариант кнопками ниже."
            if has_multi
            else ""
        )
        self._send(
            contact,
            f"📖 {book['title']}\n\n"
            f"«{book['moral']}»\n\n"
            "Это обложка вашей книги. В полной версии — 12 страниц для печати "
            "(обложка, 10 иллюстрированных глав и финальная QR-страница для песни) + все 3 формата PDF бесплатно (обложка адаптируется под каждый формат)."
            f"{pick_note}",
            buttons,
            image_payload=img_payload,
        )

    def _resume_stage(self, contact: dict, prev_stage: str) -> None:
        draft = self.story.get_draft(contact)
        if prev_stage == STAGE_NAME:
            self._ask_name(contact)
        elif prev_stage == STAGE_GENDER:
            self._ask_gender(contact)
        elif prev_stage == STAGE_AGE:
            self._ask_age(contact)
        elif prev_stage == STAGE_STYLE:
            self._ask_style(contact)
        elif prev_stage == STAGE_THEME:
            self._ask_theme(contact)
        elif prev_stage == STAGE_PLOT:
            self._ask_plot(contact, str(draft.get("theme_id") or "new_year"))
        elif prev_stage == STAGE_CUSTOM_IDEA:
            self._ask_custom_idea(contact)
        elif prev_stage == STAGE_FACTS:
            self._ask_facts(contact)
        elif prev_stage == STAGE_PHOTO:
            self._ask_photo(contact)
        elif prev_stage == STAGE_COVER_READY:
            book_id = str(contact.get("active_book_id") or "")
            book = self.story.get_book(book_id) if book_id else None
            if book:
                self._send_cover_offer(contact, book)
                return
            self._send_menu(contact)
        else:
            self._send_menu(contact)

    # ------------------------------------------------------------------
    # Роутинг callback и текстовых/фото сообщений
    # ------------------------------------------------------------------

    def _on_callback(self, contact: dict, payload: str) -> None:
        if payload == "menu":
            self._send_menu(contact)
            return
        if payload == "faq":
            self._send_faq(contact)
            return
        if payload == "support:ask":
            curr = str(contact.get("funnel_stage") or STAGE_IDLE)
            next_stage = curr if curr.startswith(STAGE_SUPPORT_PREFIX) else f"{STAGE_SUPPORT_PREFIX}{curr}"
            self.story.update_contact(contact["id"], stage=next_stage)
            self._send(contact, SUPPORT_PROMPT_TEXT, support_buttons())
            return
        if payload == "support:exit":
            curr = str(contact.get("funnel_stage") or STAGE_IDLE)
            prev = curr[len(STAGE_SUPPORT_PREFIX):] if curr.startswith(STAGE_SUPPORT_PREFIX) else STAGE_IDLE
            contact = self.story.update_contact(contact["id"], stage=prev)
            self._resume_stage(contact, prev)
            return
        if payload in {"new_story", "edit_quiz"}:
            contact = self.story.reset_quiz(contact["id"], stage=STAGE_NAME)
            self._ask_name(contact)
            return
        if payload == "my_books":
            self._send_my_books(contact)
            return
        if payload == "consent:accept":
            contact = self.story.grant_consent(contact["id"])
            self._ask_photo(contact)
            return
        if payload.startswith("back:"):
            target = payload.split(":", 1)[1]
            self._go_back(contact, target)
            return
        if payload.startswith("gender:"):
            raw_g = payload.split(":", 1)[1].strip().lower()
            gender = "girl" if raw_g in {"girl", "female", "f", "ж"} else "boy"
            contact = self.story.update_contact(contact["id"], draft_patch={"gender": gender})
            self._ask_age(contact)
            return
        if payload.startswith("age:"):
            age_id = payload.split(":", 1)[1]
            contact = self.story.update_contact(contact["id"], draft_patch={"age_id": age_id})
            self._ask_style(contact)
            return
        if payload.startswith("style:"):
            style_id = payload.split(":", 1)[1]
            contact = self.story.update_contact(contact["id"], draft_patch={"style_id": style_id})
            self._ask_theme(contact)
            return
        if payload.startswith("theme:"):
            theme_id = payload.split(":", 1)[1]
            contact = self.story.update_contact(
                contact["id"],
                draft_patch={"theme_id": theme_id, "plot_id": "custom_plot" if theme_id == "custom" else ""},
            )
            if theme_id == "custom":
                self._ask_custom_idea(contact)
            else:
                self._ask_plot(contact, theme_id)
            return
        if payload.startswith("plot:"):
            plot_id = payload.split(":", 1)[1]
            contact = self.story.update_contact(contact["id"], draft_patch={"plot_id": plot_id})
            self._ask_facts(contact)
            return
        if payload == "facts:skip":
            contact = self.story.update_contact(contact["id"], draft_patch={"facts": ""})
            self._ask_photo(contact)
            return
        if payload.startswith("reroll:"):
            book_id = payload.split(":", 1)[1]
            self._handle_reroll(contact, book_id)
            return
        if payload.startswith("cov_pick:"):
            parts = payload.split(":", 2)
            if len(parts) == 3 and parts[2].isdigit():
                try:
                    book = self.story.select_cover_variant(
                        contact_id=contact["id"],
                        book_id=parts[1],
                        variant_idx=int(parts[2]),
                    )
                    self._send_cover_offer(contact, book)
                except ValueError as exc:
                    self._send(contact, str(exc), [[_cb_btn("🏠 Меню", "menu")]])
            return
        if payload.startswith("buy:"):
            parts = payload.split(":", 2)
            if len(parts) == 3:
                self._handle_buy(contact, pkg_id=parts[1], book_id=parts[2])
            return
        if payload.startswith("admin_free_test:"):
            if not _is_story_admin(contact.get("max_user_id") or ""):
                return
            book_id = payload.split(":", 1)[1]
            book = self.story.get_book(book_id)
            if not book or book["contact_id"] != contact["id"]:
                self._send(contact, "Книга не найдена.")
                return
            if str(book["status"]) in {"queued", "generating"}:
                self._send(contact, "⏳ Книга уже в очереди и рисуется.")
                return
            if str(book["status"]) == "done":
                self._send_ready_formats(contact, book)
                return
            queued = self.story.mark_admin_test_queued(book_id)
            if queued and queued["status"] == "queued":
                self._send(
                    contact,
                    f"🧪 Админ-тест запущен для «{book['title']}»!\n\n"
                    "Обычно создание книги (текст, 10 иллюстраций с проверкой качества и PDF) занимает 5–15 минут "
                    "(при высокой нагрузке — чуть дольше). Мы обязательно пришлём уведомление и готовую книгу прямо сюда.",
                )
            else:
                self._send(contact, "Не удалось запустить тест — проверьте статус книги.")
            return
        if payload.startswith("check_pay:"):
            book_id = payload.split(":", 1)[1]
            self._handle_check_pay(contact, book_id)
            return
        if payload.startswith("pdf:"):
            parts = payload.split(":", 2)
            if len(parts) == 3:
                self._handle_pdf_download(contact, fmt_id=parts[1], book_id=parts[2])
            return
        if payload.startswith("open_book:"):
            book_id = payload.split(":", 1)[1]
            book = self.story.get_book(book_id)
            if book and book["contact_id"] == contact["id"] and book["status"] == "done":
                self._send_ready_formats(contact, book)
            else:
                self._send_menu(contact)
            return
        if payload.startswith("reroll_menu:"):
            book_id = payload.split(":", 1)[1]
            self._send_page_reroll_menu(contact, book_id)
            return
        if payload.startswith("reroll_pg:"):
            parts = payload.split(":", 2)
            if len(parts) == 3 and parts[2].isdigit():
                self._handle_page_reroll(contact, book_id=parts[1], page_index=int(parts[2]))
            return

    def _go_back(self, contact: dict, target: str) -> None:
        draft = self.story.get_draft(contact)
        if target == "menu":
            self._send_menu(contact)
        elif target == "name":
            self._ask_name(contact)
        elif target == "gender":
            self._ask_gender(contact)
        elif target == "age":
            self._ask_age(contact)
        elif target == "style":
            self._ask_style(contact)
        elif target == "theme":
            self._ask_theme(contact)
        elif target == "custom_idea":
            self._ask_custom_idea(contact)
        elif target == "plot":
            self._ask_plot(contact, str(draft.get("theme_id") or "new_year"))
        elif target == "facts":
            self._ask_facts(contact)
        else:
            self._send_menu(contact)

    def _on_message(self, contact: dict, *, text: str, image_urls: list[str]) -> None:
        low = text.lower().strip()
        if low in {"/start", "start", "начать", "старт", "/menu", "меню"}:
            self._send_welcome(contact)
            return

        stage = str(contact.get("funnel_stage") or STAGE_IDLE)
        if stage.startswith(STAGE_SUPPORT_PREFIX):
            if not text:
                self._send(
                    contact,
                    "Опишите ваш вопрос текстом — я передам его AI-помощнику и команде.",
                    support_buttons(),
                )
                return
            draft = self.story.get_draft(contact)
            ctx_parts = ["MAX-бот «Сказка по фото»"]
            if draft.get("hero_name"):
                ctx_parts.append(f"герой: {draft.get('hero_name')}")
            if contact.get("active_book_id"):
                ctx_parts.append(f"book_id: {contact.get('active_book_id')}")
            reply, btns = ask_bot_support(
                source_bot="story",
                max_user_id=contact["max_user_id"],
                message=text,
                context=", ".join(ctx_parts),
            )
            self._send(contact, reply, btns)
            return
        if stage == STAGE_IDLE and low in {"помощь", "поддержка", "техподдержка", "/support", "нужна помощь"}:
            self.story.update_contact(contact["id"], stage=f"{STAGE_SUPPORT_PREFIX}{stage}")
            self._send(contact, SUPPORT_PROMPT_TEXT, support_buttons())
            return
        if stage == STAGE_PHOTO:
            if not (contact.get("consent_at") or "").strip():
                self._ask_photo(contact)
                return
            if not image_urls:
                self._send(
                    contact,
                    "Прикрепите, пожалуйста, одну фотографию героя как изображение 😊",
                    [[_cb_btn("↩ Назад", "back:facts"), _cb_btn("❌ Отмена", "menu")]],
                )
                return
            self._handle_photo_upload(contact, image_urls[0])
            return

        if stage == STAGE_NAME:
            clean = " ".join(text.split())[:40]
            if len(clean) < 2:
                self._send(contact, "Напишите имя чуть длиннее (хотя бы 2 буквы) 😊")
                return
            try:
                check_art_safety(clean)
            except ValueError as exc:
                self._send(contact, str(exc))
                return
            contact = self.story.update_contact(contact["id"], draft_patch={"hero_name": clean})
            self._ask_gender(contact)
            return

        if stage == STAGE_CUSTOM_IDEA:
            clean = text.strip()[:400]
            if len(clean) < 6:
                self._send(contact, "Опишите идею хотя бы в паре слов, чтобы сказка получилась яркой ✨")
                return
            try:
                check_art_safety(clean)
            except ValueError as exc:
                self._send(contact, str(exc))
                return
            contact = self.story.update_contact(contact["id"], draft_patch={"custom_idea": clean})
            self._ask_facts(contact)
            return

        if stage == STAGE_FACTS:
            clean = "" if low in {"пропустить", "нет", "-"} else text.strip()[:300]
            if clean:
                try:
                    check_art_safety(clean)
                except ValueError as exc:
                    self._send(contact, str(exc))
                    return
            contact = self.story.update_contact(contact["id"], draft_patch={"facts": clean})
            self._ask_photo(contact)
            return

        self._send_welcome(contact)

    def _handle_photo_upload(self, contact: dict, url: str) -> None:
        cid = str(contact["id"])
        with _SEEN_LOCK:
            if cid in _IN_FLIGHT_CONTACTS:
                self._send(contact, "⏳ Уже рисую вашу обложку, подождите 15–30 секунд…")
                return
            _IN_FLIGHT_CONTACTS.add(cid)
        try:
            self._send(
                contact,
                "✨ Фото получил! Пишу завязку сказки и рисую бесплатную обложку… Обычно это 15–30 секунд.",
            )
            raw = self.api.download_attachment(url)
            if not raw:
                self._send(
                    contact,
                    "Не удалось загрузить фото из сообщения — попробуйте прислать снимок ещё раз.",
                )
                return
            try:
                book = self.story.create_free_cover(contact=contact, photo_bytes=raw)
            except ValueError as exc:
                self._send(contact, str(exc), [[_cb_btn("🏠 Меню", "menu")]])
                return
            except StoryImageError:
                self._send(
                    contact,
                    "Сервис иллюстраций сейчас перегружен. Попробуйте отправить фото ещё раз через минуту.",
                    [[_cb_btn("🏠 Меню", "menu")]],
                )
                return
            self._send_cover_offer(contact, book)
        finally:
            with _SEEN_LOCK:
                _IN_FLIGHT_CONTACTS.discard(cid)

    def _handle_reroll(self, contact: dict, book_id: str) -> None:
        cid = str(contact["id"])
        with _SEEN_LOCK:
            if cid in _IN_FLIGHT_CONTACTS:
                self._send(contact, "⏳ Предыдущая обложка ещё рисуется, подождите пару секунд…")
                return
            _IN_FLIGHT_CONTACTS.add(cid)
        try:
            self._send(contact, "🎨 Рисую новый вариант обложки… (~15–30 сек)")
            try:
                book = self.story.reroll_cover(contact_id=contact["id"], book_id=book_id)
            except (ValueError, StoryImageError) as exc:
                self._send(contact, str(exc), [[_cb_btn("🏠 Меню", "menu")]])
                return
            self._send_cover_offer(contact, book)
        finally:
            with _SEEN_LOCK:
                _IN_FLIGHT_CONTACTS.discard(cid)

    def _handle_buy(self, contact: dict, *, pkg_id: str, book_id: str) -> None:
        book = self.story.get_book(book_id)
        if not book or book["contact_id"] != contact["id"]:
            self._send(contact, "Книга не найдена.")
            return
        try:
            order = self.story.start_payment(
                contact_id=contact["id"],
                book_id=book_id,
                package_id=pkg_id,
            )
        except ValueError as exc:
            self._send(contact, str(exc))
            return

        pay_url = order.get("payment_url")
        price = int(order["package"]["price_rub"])
        if pay_url:
            self._send(
                contact,
                f"💳 Оплата книги «{book['title']}» — {price} ₽\n\n"
                "После оплаты бот автоматически начнёт рисовать 10 иллюстраций и пришлёт готовый PDF сюда в чат.",
                [
                    [_link_btn(f"💳 Оплатить {price} ₽", pay_url)],
                    [_cb_btn("🔄 Проверить оплату", f"check_pay:{book_id}")],
                    [_cb_btn("🏠 Меню", "menu"), _cb_btn("💬 Поддержка", "support:ask")],
                ],
            )
        else:
            self._send(
                contact,
                f"Заказ #{order['order_id'][:8]} ({price} ₽) создан. {order['message']}",
                [[_cb_btn("🏠 Меню", "menu")]],
            )

    def _handle_check_pay(self, contact: dict, book_id: str) -> None:
        book = self.story.get_book(book_id)
        if not book or book["contact_id"] != contact["id"]:
            return
        st = str(book["status"])
        if st in {"queued", "generating"}:
            self._send(contact, "✅ Оплата подтверждена! Книга уже рисуется и скоро придёт сюда.")
        elif st == "done":
            self._send_ready_formats(contact, book)
        else:
            self._send(contact, "Оплата ещё не поступила. Если вы уже оплатили, подождите 20–30 секунд и нажмите ещё раз.")

    def _send_my_books(self, contact: dict) -> None:
        books = self.story.list_done_books(contact["id"], limit=6)
        if not books:
            self._send(contact, "У вас пока нет завершённых книг.", [[_cb_btn("📖 Создать сказку", "new_story")]])
            return
        rows = [[_cb_btn(f"📖 {b['title']}", f"open_book:{b['id']}")] for b in books]
        rows.append([_cb_btn("🏠 Меню", "menu")])
        self._send(contact, "📚 Ваши готовые сказки — выберите книгу, чтобы скачать PDF:", rows)

    def _handle_pdf_download(self, contact: dict, *, fmt_id: str, book_id: str) -> None:
        book = self.story.get_book(book_id)
        if not book or book["contact_id"] != contact["id"] or book["status"] != "done":
            self._send(contact, "Книга ещё не готова.")
            return
        pdf_key = (book_id, fmt_id)
        with _SEEN_LOCK:
            if pdf_key in _IN_FLIGHT_PDF:
                self._send(contact, "⏳ Уже собираю и отправляю этот PDF — подождите 5–15 секунд…")
                return
            _IN_FLIGHT_PDF.add(pdf_key)
        try:
            needs_cov = callable(getattr(self.story, "needs_format_cover_generation", None)) and self.story.needs_format_cover_generation(
                book_id=book_id,
                format_id=fmt_id,
            )
            self._send(
                contact,
                (
                    "🎨 Адаптирую обложку под выбранный формат и собираю PDF… Обычно это 15–30 секунд."
                    if needs_cov
                    else "📄 Собираю и отправляю ваш PDF…"
                ),
            )
            try:
                pdf_path, filename = self.story.ensure_pdf_for_format(book_id=book_id, format_id=fmt_id)
                raw = pdf_path.read_bytes()
            except Exception as exc:
                log.exception("PDF build failed book=%s fmt=%s", book_id, fmt_id)
                self._send(contact, f"Не удалось собрать PDF: {exc}")
                return

            sig = sign_story_pdf(book_id, fmt_id)
            site = (SITE_URL or "https://sozdaipesnu.ru").rstrip("/")
            dl_url = f"{site}/api/story-pdf/{book_id}/{fmt_id}?sig={sig}"
            rerolls_left = max(0, MAX_PAGE_REROLLS_PER_BOOK - int(book.get("page_rerolls_used") or 0))
            after_rows = [
                [_link_btn("🎵 Песня или колыбельная к сказке (бесплатно)", self._studio_song_url(book_id))],
                [
                    _cb_btn("📐 Другие форматы PDF", f"open_book:{book_id}"),
                    _cb_btn("📖 Новая сказка", "new_story"),
                ],
            ]
            if rerolls_left > 0:
                after_rows.append(
                    [_cb_btn(f"🎨 Заменить иллюстрацию (осталось {rerolls_left})", f"reroll_menu:{book_id}")]
                )
            after_rows.append(
                [
                    _cb_btn("🏠 Меню", "menu"),
                    _cb_btn("💬 Поддержка", "support:ask"),
                ]
            )

            payload = self.api.upload_file_bytes(filename, raw, content_type="application/pdf")
            sent = None
            if payload:
                sent = self.api.send_file(
                    user_id=contact["max_user_id"],
                    text=(
                        f"📖 «{book['title']}» ({filename})\n\n"
                        "Приятного чтения! Вы можете скачать другой формат, создать песню к этой сказке или вернуться в меню:"
                    ),
                    file_payload=payload,
                    buttons=after_rows,
                )
            if not sent:
                self._send(
                    contact,
                    f"📖 «{book['title']}» ({filename}) готова!\n\n"
                    "MAX не прикрепил файл напрямую в чат — скачайте PDF по защищённой ссылке:",
                    [
                        [_link_btn(f"📥 Скачать PDF ({filename})", dl_url)],
                        *after_rows,
                    ],
                )
        finally:
            with _SEEN_LOCK:
                _IN_FLIGHT_PDF.discard(pdf_key)

    # ------------------------------------------------------------------
    # Уведомления после оплаты, прогресс, доставка форматов и дожимы
    # ------------------------------------------------------------------

    def notify_order_paid(self, book: dict) -> None:
        if not self.api.configured():
            return
        self.api.send_message(
            user_id=book["max_user_id"],
            text=(
                f"✅ Оплата получена! Начинаем создавать сказку «{book['title']}».\n\n"
                "Обычно создание книги (текст, 10 иллюстраций с проверкой качества и сборка PDF) занимает 5–15 минут "
                "(при высокой нагрузке чуть дольше). Мы сразу напишем сюда, как только всё будет готово!\n\n"
                "После готовности вы сможете бесплатно скачать любой или сразу все 3 формата PDF для печати."
            ),
        )

    def _send_page_reroll_menu(self, contact: dict, book_id: str) -> None:
        book = self.story.get_book(book_id)
        if not book or book["contact_id"] != contact["id"] or book["status"] != "done":
            self._send(contact, "Книга ещё не готова.")
            return
        rerolls_left = max(0, MAX_PAGE_REROLLS_PER_BOOK - int(book.get("page_rerolls_used") or 0))
        if rerolls_left <= 0:
            self._send(
                contact,
                f"По книге «{book['title']}» уже использованы все {MAX_PAGE_REROLLS_PER_BOOK} бесплатные замены иллюстраций.\n"
                "Если в кадре есть явный технический дефект — напишите в поддержку, разберёмся!",
                [
                    [_cb_btn("📐 Вернуться к PDF", f"open_book:{book_id}")],
                    [_cb_btn("💬 Поддержка", "support:ask"), _cb_btn("🏠 Меню", "menu")],
                ],
            )
            return
        rows = [
            [_cb_btn(f"Гл. {n}", f"reroll_pg:{book_id}:{n}") for n in range(1, 6)],
            [_cb_btn(f"Гл. {n}", f"reroll_pg:{book_id}:{n}") for n in range(6, STORY_PAGES_COUNT + 1)],
            [
                _cb_btn("🔙 К форматам PDF", f"open_book:{book_id}"),
                _cb_btn("🏠 Меню", "menu"),
            ],
        ]
        self._send(
            contact,
            f"🎨 Если какая-то из иллюстраций в книге «{book['title']}» получилась неудачной — "
            f"вы можете бесплатно заменить до {MAX_PAGE_REROLLS_PER_BOOK} картинок во всей книге, "
            "и PDF сразу пересоберётся с новым рисунком.\n\n"
            f"Осталось замен: {rerolls_left} из {MAX_PAGE_REROLLS_PER_BOOK}.\n"
            "Выберите главу, картинку в которой нужно перерисовать 👇",
            rows,
        )

    def _handle_page_reroll(self, contact: dict, *, book_id: str, page_index: int) -> None:
        book = self.story.get_book(book_id)
        if not book or book["contact_id"] != contact["id"] or book["status"] != "done":
            self._send(contact, "Книга не найдена.")
            return
        self._send(
            contact,
            f"🎨 Перерисовываю иллюстрацию для главы {page_index}… Обычно это занимает ~30–60 секунд.",
        )
        try:
            updated_book, new_img_path, left = self.story.reroll_page_illustration(
                contact_id=contact["id"],
                book_id=book_id,
                page_index=page_index,
            )
        except ValueError as exc:
            self._send(
                contact,
                str(exc),
                [[_cb_btn("📐 К форматам PDF", f"open_book:{book_id}"), _cb_btn("🏠 Меню", "menu")]],
            )
            return
        except Exception as exc:
            log.exception("page reroll failed book=%s page=%s", book_id, page_index)
            self._send(
                contact,
                f"Не удалось перерисовать главу {page_index}: {exc}",
                [[_cb_btn("📐 К форматам PDF", f"open_book:{book_id}"), _cb_btn("💬 Поддержка", "support:ask")]],
            )
            return

        img_payload = self.api.upload_image(new_img_path) if new_img_path.is_file() else None
        buttons = [
            [_cb_btn("📐 Скачать обновлённый PDF", f"open_book:{book_id}", intent="positive")],
        ]
        if left > 0:
            buttons.append([_cb_btn(f"🎨 Заменить ещё одну главу (осталось {left})", f"reroll_menu:{book_id}")])
        buttons.append([_cb_btn("🏠 Меню", "menu"), _cb_btn("💬 Поддержка", "support:ask")])

        tail = (
            f"Осталось замен в этой книге: {left} из {MAX_PAGE_REROLLS_PER_BOOK}."
            if left > 0
            else f"Использованы все {MAX_PAGE_REROLLS_PER_BOOK} бесплатные замены для этой книги."
        )
        self._send(
            contact,
            f"✅ Иллюстрация для главы {page_index} в книге «{updated_book['title']}» обновлена! Старые файлы PDF сброшены.\n\n"
            f"{tail}\nНажмите кнопку ниже, чтобы скачать обновлённую книгу 👇",
            buttons,
            image_payload=img_payload,
        )

    def _send_ready_formats(self, contact: dict, book: dict) -> None:
        guide_bytes = self.story.build_format_guide()
        guide_payload = self.api.upload_image_bytes(
            "formats.jpg",
            guide_bytes,
            content_type="image/jpeg",
        )
        buttons = [
            [_cb_btn(fmt.button_text, f"pdf:{fmt.id}:{book['id']}")]
            for fmt in PDF_FORMATS
        ]
        buttons.append(
            [
                _cb_btn("🏠 Меню", "menu"),
                _cb_btn("💬 Поддержка", "support:ask"),
            ]
        )
        self._send(
            contact,
            f"🎉 Сказка «{book['title']}» полностью готова (12 страниц: обложка, 10 глав с героем и финальная QR-страница для песни)!\n\n"
            "🎁 Все 3 формата PDF уже включены бесплатно — нажмите на нужный формат ниже, чтобы получить файл прямо в этот чат 👇",
            buttons,
            image_payload=guide_payload,
        )

    def deliver_queued_book(self, book: dict) -> None:
        contact = self.story.get_contact_by_id(book["contact_id"])
        if not contact:
            return
        status_mid = ""
        init_res = self._send(
            contact,
            f"🖌 Начинаю рисовать книгу «{book['title']}»… (0 / 10 сцен)",
        )
        if isinstance(init_res, dict):
            msg_obj = init_res.get("message") if isinstance(init_res.get("message"), dict) else {}
            body = msg_obj.get("body") if isinstance(msg_obj.get("body"), dict) else {}
            status_mid = str(body.get("mid") or "")

        def _on_progress(done_n: int, total_n: int) -> None:
            if done_n not in {1, 3, 5, 7, 9, total_n}:
                return
            progress_text = f"🎨 Рисую иллюстрации для «{book['title']}»: {done_n} / {total_n}"
            if status_mid:
                self.api.edit_message(status_mid, text=progress_text)
            else:
                self._send(contact, progress_text)

        try:
            finished = self.story.generate_all_pages(book, on_progress=_on_progress)
        except Exception as exc:
            log.exception("story generation failed book=%s", book["id"])
            self._send(
                contact,
                f"😔 Не удалось завершить иллюстрации для «{book['title']}»: {exc}\n"
                "Мы сохранили уже нарисованные страницы — поддержка или перезапуск скоро помогут.",
                [[_cb_btn("💬 Поддержка", "support:ask"), _cb_btn("🏠 Меню", "menu")]],
            )
            return

        self._send_ready_formats(contact, finished)

    def process_due_nudges(self, *, limit: int = 20) -> int:
        if not self.api.configured():
            return 0
        sent = 0
        for book in self.story.list_due_nudges(limit=limit):
            stage = int(book.get("nudge_stage") or 0)
            cover_path = Path(str(book.get("cover_path") or ""))
            img_payload = self.api.upload_image(cover_path) if cover_path.is_file() else None
            if stage == 0:
                price = 299
                pkg = "story_299"
                text = (
                    f"🎁 Акция для вас: книга за 299 ₽ вместо 399 ₽\n\n"
                    f"Сказка «{book['title']}» ждёт своего героя: обложка уже готова, осталось создать 10 страниц и PDF.\n\n"
                    "Скидка 100 ₽ действует 24 часа."
                )
            else:
                price = 249
                pkg = "story_249"
                text = (
                    f"🔥 Последнее предложение: книга за 249 ₽ вместо 399 ₽\n\n"
                    f"Сказка «{book['title']}» ждёт своего героя: обложка готова, заберите полную книгу со скидкой 150 ₽.\n\n"
                    "Предложение действует 24 часа."
                )
            ok = self.api.send_message(
                user_id=book["max_user_id"],
                text=text,
                image_payload=img_payload,
                buttons=[
                    [_cb_btn(f"✨ Создать сказку — {price} ₽", f"buy:{pkg}:{book['id']}", intent="positive")],
                    [_cb_btn("🏠 Меню", "menu")],
                ],
            )
            if ok:
                self.story.advance_nudge(book["id"], from_stage=stage)
                sent += 1
            else:
                self.story.delay_nudge(book["id"], minutes=20)
        return sent
