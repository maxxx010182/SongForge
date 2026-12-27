"""Общая логика техподдержки внутри обоих ботов MAX (ИИ → владелец → почта)."""

from __future__ import annotations

from backend.services import helper_desk
from backend.services.consultant import ConsultantService

SUPPORT_EMAIL = "support@sozdaipesnu.ru"

SUPPORT_PROMPT_TEXT = (
    "💬 Поддержка «СоздайСвоюПесню»\n\n"
    "Напишите ваш вопрос одним сообщением — сначала ответит AI-помощник "
    "и передаст обращение команде. При сложных вопросах или по вопросам "
    f"сотрудничества можно написать на {SUPPORT_EMAIL}."
)


def support_buttons(*, return_payload: str = "support:exit", return_label: str = "↩ Вернуться к созданию") -> list[list[dict]]:
    return [[{"type": "callback", "text": return_label, "payload": return_payload}]]


def ask_bot_support(
    *,
    source_bot: str,
    max_user_id: int | str,
    message: str,
    user_id: str = "",
    context: str = "",
    brief: str = "",
    return_payload: str = "support:exit",
    return_label: str = "↩ Вернуться к созданию",
) -> tuple[str, list[list[dict]]]:
    """Отправляет вопрос пользователя в ConsultantService + helper_desk с уведомлением владельца."""
    consultant = ConsultantService()
    guest_key = f"max:{source_bot}:{max_user_id}"
    res = helper_desk.accept_message(
        message=message,
        context=context,
        brief=brief,
        user_id=user_id,
        guest_id=guest_key,
        source_bot=source_bot,
        reply_max_user_id=str(max_user_id),
        reply_fn=consultant.reply,
    )
    buttons = support_buttons(return_payload=return_payload, return_label=return_label)
    if res.get("wait_specialist"):
        return (
            "Ваш вопрос дополнен и передан специалисту — ответ придёт прямо сюда.\n\n"
            f"При сложных вопросах или по вопросам сотрудничества можно написать на {SUPPORT_EMAIL}.",
            buttons,
        )
    reply = (res.get("reply") or "").strip()
    if not reply:
        reply = (
            "Сейчас не удалось сформировать ответ. Напишите нам на "
            f"{SUPPORT_EMAIL} (укажите имя и суть вопроса)."
        )
    elif SUPPORT_EMAIL not in reply:
        reply += f"\n\nПри сложных вопросах или по вопросам сотрудничества можно написать на {SUPPORT_EMAIL}."
    return reply, buttons


def handle_owner_help_update(
    *,
    api,
    update: dict,
    user_id: int | str,
    update_type: str,
    message_text: str = "",
) -> bool:
    """Обработка ответов владельца (`help:*`) в любом из двух ботов MAX."""
    if not helper_desk.is_owner(user_id):
        return False
    if update_type == "bot_started" and helper_desk.has_pending(user_id):
        helper_desk.clear_pending(user_id)
        return False
    if update_type == "message_callback":
        callback = update.get("callback") if isinstance(update.get("callback"), dict) else {}
        payload = str(callback.get("payload") or "").strip()
        if payload.startswith("help:"):
            callback_id = str(callback.get("callback_id") or "")
            if callback_id:
                api.answer_callback(callback_id)
            _apply_owner_action(api=api, user_id=user_id, payload=payload)
            return True
        if helper_desk.has_pending(user_id):
            helper_desk.clear_pending(user_id)
        return False
    if update_type == "message_created" and helper_desk.has_pending(user_id):
        notice, buttons = helper_desk.remember_draft(user_id, message_text)
        if notice:
            api.send_message(user_id=user_id, text=notice, buttons=buttons)
        return True
    return False


def _apply_owner_action(*, api, user_id: int | str, payload: str) -> None:
    bits = payload.split(":", 2)
    action = bits[1] if len(bits) > 1 else ""
    target = bits[2] if len(bits) > 2 else ""
    buttons = None
    if action == "take":
        text = helper_desk.arm(user_id, target)
        if text.startswith("Напиши ответ"):
            buttons = [[{"type": "callback", "text": "Отмена", "payload": "help:no"}]]
    elif action == "no":
        helper_desk.clear_pending(user_id)
        text = "Отменил. Возвращаемся к обычному режиму."
    elif action == "send":
        text = helper_desk.send_draft(user_id, target)
    elif action == "end":
        text = helper_desk.end_wait(user_id, target)
    else:
        return
    if text:
        api.send_message(user_id=user_id, text=text, buttons=buttons)
