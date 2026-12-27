"""Очередь текстовых моделей.

Песня: GPT-6.2 Sol, затем GPT 5.2, затем Gemini. Gemini сейчас молчит,
поэтому она в конце, а не впереди. Если все промолчали — один чат ApiPass,
тем же ключом, что запас музыки. Адрес чата другой: не задания Suno.
Короткий разбор и помощник ApiPass не зовут. Сонет не вызываем.
Следующую модель зовём, когда предыдущая закончилась без текста.
Пока запрос ещё идёт, вторую не стартуем. Карточка звучания и помощник
передают reserve=True: тогда идут следующие модели того же списка.
Название, стиль и перевод артиста остаются на первой модели.
Прямой Gemini с этого сервера не вызываем.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

from backend.logger import log
from backend.services.kie_claude_client import KieClaudeClient
from backend.services.kie_client import KieClient
from backend.services.kie_responses_client import KieResponsesClient
from backend.services.llm_signal import record_all_failed, record_backup_used, record_recovery
from backend.services.openai_chat_client import OpenaiChatClient
from backend.settings import (
    APIPASS_API_KEY,
    APIPASS_CHAT_BASE,
    APIPASS_CHAT_MODEL,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    CLOUDFLARE_GATEWAY_ID,
    CLOUDFLARE_MODELS,
    GEMINI_API_KEY,
    KIE_API_KEY,
    KIE_CLAUDE_MODELS,
    KIE_MODELS,
    KIE_RESPONSES_FIRST,
    KIE_RESPONSES_MODELS,
    OPENROUTER_API_KEY,
    OPENROUTER_STORY_MODELS,
    STORY_CREATIVE_CLAUDE_MODELS,
    XAI_API_KEY,
    XAI_MODELS,
)

# Сначала ждём эту модель до конца. Следующую зовём только если текста нет.
_SONG_TIMEOUT = 120
_CREATIVE_TIMEOUT = 180
_RESERVE_TIMEOUT = 90
_SHORT_TIMEOUT = 20

USER_LYRICS_FAIL_MESSAGE = (
    "Не получилось написать текст песни. Попытка не списана. Нажмите ещё раз."
)


def _chain_model(model: str, outgoing: str, incoming: str, *, ok: bool) -> None:
    try:
        from backend.services.chain_log import record_model

        record_model(
            model=model,
            outgoing=outgoing,
            incoming=incoming,
            ok=ok,
        )
    except Exception:
        log.warning("chain note was not saved")


def _note_model(model: str, *, ok: bool, detail: str = "") -> None:
    try:
        from backend.services.attempt_log import note_model

        note_model(model, ok=ok, detail=detail)
    except Exception:
        log.warning("attempt note was not saved")


def _text_model_names(*, pro: bool) -> list[str]:
    """GPT-5.2 впереди, GPT-6.2 Sol запасом (или первой при KIE_RESPONSES_FIRST=true), Gemini в конце."""
    if KIE_RESPONSES_FIRST:
        raw = [
            *KIE_RESPONSES_MODELS,
            *(KIE_CLAUDE_MODELS if pro else []),
            *KIE_MODELS,
        ]
    else:
        raw = [
            *(KIE_CLAUDE_MODELS if pro else []),
            *KIE_MODELS,
            *KIE_RESPONSES_MODELS,
        ]
    seen: list[str] = []
    head: list[str] = []
    tail: list[str] = []
    for name in raw:
        if not name or name in seen:
            continue
        seen.append(name)
        if "gemini" in name.lower():
            tail.append(name)
        else:
            head.append(name)
    return head + tail

# Таймаут не закрывает модель: она могла дописать ответ уже после нашего обрыва.
_DEAD_FOR = {
    "gone": timedelta(hours=6),
    "maintenance": timedelta(minutes=15),
}
_LOCK = threading.Lock()
_DEAD: dict[tuple[str, str], datetime] = {}


class LlmUnavailable(RuntimeError):
    """Ни одна текстовая модель не ответила."""


@dataclass
class _Step:
    provider: str
    model: str
    kind: str
    client: KieClient | KieClaudeClient | OpenaiChatClient
    kie_model: str = ""


@dataclass
class LlmChain:
    """Тот же complete(), что у одного клиента. MODEL_* сохранены для старых вызовов."""

    MODEL_PRO: str = "yandexgpt"
    MODEL_LITE: str = "yandexgpt-lite"
    _kie: KieClient = field(default_factory=KieClient)
    _responses: KieResponsesClient = field(default_factory=KieResponsesClient)
    _claude: KieClaudeClient = field(default_factory=KieClaudeClient)
    _apipass: OpenaiChatClient | None = None
    _openrouter: OpenaiChatClient | None = None
    _steps_backup: list[_Step] = field(default_factory=list)

    def complete_creative(
        self,
        system_prompt: str,
        user_text: str,
        *,
        max_tokens: int = 4400,
        temperature: float = 0.82,
    ) -> str:
        """Творческая ветка для сказок: OpenRouter / опц. Claude на Kie, затем PRO-цепочка (180s)."""
        steps = self._creative_steps()
        if not steps:
            raise LlmUnavailable(USER_LYRICS_FAIL_MESSAGE)
        return self._run_steps(
            steps,
            system_prompt,
            user_text,
            max_tokens=max_tokens,
            temperature=temperature,
            pro=True,
            min_timeout=_CREATIVE_TIMEOUT,
        )

    def complete(
        self,
        system_prompt: str,
        user_text: str,
        *,
        max_tokens: int = 400,
        temperature: float = 0.7,
        model: str = MODEL_LITE,
        reserve: bool = False,
    ) -> str:
        steps = self._ordered_steps(model, reserve=reserve)
        if not steps:
            raise LlmUnavailable(USER_LYRICS_FAIL_MESSAGE)
        pro = self._is_pro(model)
        return self._run_steps(
            steps,
            system_prompt,
            user_text,
            max_tokens=max_tokens,
            temperature=temperature,
            pro=pro,
            reserve=reserve,
        )

    def _run_steps(
        self,
        steps: list[_Step],
        system_prompt: str,
        user_text: str,
        *,
        max_tokens: int,
        temperature: float,
        pro: bool,
        reserve: bool = False,
        min_timeout: int = 0,
    ) -> str:
        live = [step for step in steps if not _is_dead(step.provider, step.model)]
        if not live:
            first = steps[0]
            record_all_failed(provider=first.provider, model=first.model, reason="gone")
            raise LlmUnavailable(USER_LYRICS_FAIL_MESSAGE)
        errors: list[tuple[_Step, str]] = []
        for index, step in enumerate(live):
            if pro and index == 0:
                timeout = max(min_timeout, _SONG_TIMEOUT)
            elif index > 0 and (pro or reserve):
                timeout = max(min_timeout, _RESERVE_TIMEOUT)
            else:
                timeout = max(min_timeout, _SHORT_TIMEOUT)
            try:
                text = self._call(
                    step,
                    system_prompt,
                    user_text,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout=timeout,
                )
            except Exception as exc:
                kind = _classify(exc)
                if kind != "timeout":
                    _mark_dead(step.provider, step.model, kind)
                errors.append((step, kind))
                log.warning(
                    "LLM %s/%s failed (%s): %s",
                    step.provider,
                    step.model,
                    kind,
                    exc,
                )
                _note_model(step.model, ok=False, detail=str(exc))
                _chain_model(step.model, user_text, str(exc), ok=False)
                if kind == "timeout":
                    log.warning(
                        "LLM %s/%s no text after %ss; asking the next model",
                        step.provider,
                        step.model,
                        timeout,
                    )
                continue
            self._after_success(step, errors, steps)
            if pro:
                _note_model(step.model, ok=True)
            _chain_model(step.model, user_text, text, ok=True)
            return text
        if not errors:
            first = live[0]
            record_all_failed(provider=first.provider, model=first.model, reason="timeout")
            raise LlmUnavailable(USER_LYRICS_FAIL_MESSAGE)
        last = errors[-1]
        record_all_failed(provider=last[0].provider, model=last[0].model, reason=last[1])
        raise LlmUnavailable(USER_LYRICS_FAIL_MESSAGE)

    def _creative_steps(self) -> list[_Step]:
        steps: list[_Step] = []
        seen: set[tuple[str, str]] = set()
        if OPENROUTER_API_KEY:
            or_client = self._openrouter_client()
            for model in OPENROUTER_STORY_MODELS:
                key = ("OpenRouter", model)
                if model and key not in seen:
                    seen.add(key)
                    steps.append(_Step(provider="OpenRouter", model=model, kind="openai", client=or_client))
        if KIE_API_KEY:
            for model in STORY_CREATIVE_CLAUDE_MODELS:
                key = ("Kie", model)
                if model and key not in seen:
                    seen.add(key)
                    steps.append(_Step(provider="Kie", model=model, kind="claude", client=self._claude))
        for step in self._ordered_steps(self.MODEL_PRO):
            key = (step.provider, step.model)
            if key not in seen:
                seen.add(key)
                steps.append(step)
        return steps

    def _openrouter_client(self) -> OpenaiChatClient:
        if self._openrouter is None:
            self._openrouter = OpenaiChatClient(
                name="OpenRouter",
                base_url="https://openrouter.ai/api/v1",
                api_key=OPENROUTER_API_KEY,
                extra_headers={
                    "HTTP-Referer": "https://sozdaipesnu.ru",
                    "X-Title": "SongForge Storybook",
                },
            )
        return self._openrouter

    def _is_pro(self, requested_model: str) -> bool:
        return (requested_model or "").strip() in {
            self.MODEL_PRO,
            "yandexgpt",
            "pro",
            "lyrics",
        }

    def _ordered_steps(self, requested_model: str, *, reserve: bool = False) -> list[_Step]:
        steps: list[_Step] = []
        pro = self._is_pro(requested_model)
        if KIE_API_KEY:
            names = _text_model_names(pro=pro)
            if not pro and not reserve:
                # Название, стиль, перевод: один ответ первой модели.
                names = names[:1]
            seen: list[str] = []
            for name in names:
                if not name or name in seen:
                    continue
                seen.append(name)
                if name in KIE_CLAUDE_MODELS and pro:
                    steps.append(
                        _Step(provider="Kie", model=name, kind="claude", client=self._claude)
                    )
                    continue
                if name in KIE_RESPONSES_MODELS:
                    steps.append(
                        _Step(
                            provider="Kie",
                            model=name,
                            kind="kie",
                            client=self._responses,
                            kie_model=name,
                        )
                    )
                    continue
                steps.append(
                    _Step(
                        provider="Kie",
                        model=name,
                        kind="kie",
                        client=self._kie,
                        kie_model=name,
                    )
                )
        if pro:
            reserve_text = self._apipass_text_step()
            if reserve_text is not None:
                steps.append(reserve_text)
            steps.extend(self._steps_backup)
        return steps

    def _apipass_text_step(self) -> _Step | None:
        """Один чат ApiPass. Только полная песня, не музыка и не короткий разбор."""
        if not APIPASS_API_KEY or not APIPASS_CHAT_MODEL:
            return None
        client = self._apipass
        if client is None:
            client = OpenaiChatClient(
                name="ApiPass",
                base_url=APIPASS_CHAT_BASE,
                api_key=APIPASS_API_KEY,
            )
            self._apipass = client
        return _Step(
            provider="ApiPass",
            model=APIPASS_CHAT_MODEL,
            kind="openai",
            client=client,
        )

    @staticmethod
    def _call(
        step: _Step,
        system_prompt: str,
        user_text: str,
        *,
        max_tokens: int,
        temperature: float,
        timeout: int,
    ) -> str:
        if step.kind == "kie":
            return step.client.complete(  # type: ignore[union-attr]
                system_prompt,
                user_text,
                model=step.kie_model,
                max_tokens=max_tokens,
                temperature=temperature,
                timeout=timeout,
            )
        return step.client.complete(  # type: ignore[union-attr]
            system_prompt,
            user_text,
            model=step.model,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=timeout,
        )

    @staticmethod
    def _after_success(
        step: _Step,
        errors: list[tuple[_Step, str]],
        steps: list[_Step],
    ) -> None:
        _clear_dead(step.provider, step.model)
        asked = steps[0]
        if step.provider == asked.provider and step.model == asked.model and not errors:
            record_recovery(provider=step.provider, model=step.model)
            return
        if errors:
            failed, reason = errors[0]
        else:
            failed, reason = asked, "gone"
        record_backup_used(
            provider=failed.provider,
            model=failed.model,
            reason=reason,
            saved_by=f"{step.provider} {step.model}",
        )


def build_llm_chain() -> LlmChain:
    chain = LlmChain()
    chain._steps_backup = _backup_steps()
    return chain


def clear_dead_models() -> None:
    with _LOCK:
        _DEAD.clear()


def _backup_steps() -> list[_Step]:
    steps: list[_Step] = []
    # Ключ прямого Gemini остаётся в .env. С сервера в РФ он отвечает квотой
    # или отказом по стране и только отнимает время до Cloudflare.
    if GEMINI_API_KEY:
        log.info("Direct Gemini key is set; this server does not call it")
    if XAI_API_KEY:
        client = OpenaiChatClient(
            name="Grok",
            base_url="https://api.x.ai/v1",
            api_key=XAI_API_KEY,
        )
        for model in XAI_MODELS:
            steps.append(_Step(provider="Grok", model=model, kind="openai", client=client))
    if CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID:
        client = OpenaiChatClient(
            name="Cloudflare",
            base_url=(
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{CLOUDFLARE_ACCOUNT_ID}/ai/v1"
            ),
            api_key=CLOUDFLARE_API_TOKEN,
            extra_headers={"cf-aig-gateway-id": CLOUDFLARE_GATEWAY_ID or "default"},
        )
        for model in CLOUDFLARE_MODELS:
            steps.append(_Step(provider="Cloudflare", model=model, kind="openai", client=client))
    elif CLOUDFLARE_API_TOKEN and not CLOUDFLARE_ACCOUNT_ID:
        log.warning("Cloudflare token is set, account id is empty — provider skipped")
    return steps


def _classify(exc: Exception) -> str:
    if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return "timeout"
    text = str(exc).lower()
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if any(
        phrase in text
        for phrase in (
            "channel is not supported",
            "model not found",
            "no such model",
            "does not exist",
            "unknown model",
            "not found",
        )
    ):
        return "gone"
    if any(phrase in text for phrase in ("maintained", "try again later", "maintenance", "unavailable")):
        return "maintenance"
    return "other"


def _is_dead(provider: str, model: str) -> bool:
    with _LOCK:
        until = _DEAD.get((provider, model))
        if until is None:
            return False
        if datetime.now(timezone.utc) >= until:
            _DEAD.pop((provider, model), None)
            return False
        return True


def _mark_dead(provider: str, model: str, kind: str) -> None:
    delay = _DEAD_FOR.get(kind)
    if delay is None:
        return
    with _LOCK:
        _DEAD[(provider, model)] = datetime.now(timezone.utc) + delay


def _clear_dead(provider: str, model: str) -> None:
    with _LOCK:
        _DEAD.pop((provider, model), None)
