"""Очередь текстовых моделей: запасной ключ, мёртвый канал, отказ без заготовки."""

from backend.models import ProductionPlan
from backend.services.llm_chain import (
    LlmChain,
    LlmUnavailable,
    _Step,
    clear_dead_models,
)
from backend.services.prompt_builder import PromptBuilder
import backend.services.llm_chain as llm_chain
import backend.services.llm_signal as llm_signal


class _Kie:
    def __init__(self, fail: bool = True) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def _resolve_slug(self, model: str) -> str:
        if model in {"yandexgpt", "pro", "gemini-3.1-pro"}:
            return "gemini-3.1-pro"
        return "gemini-3-pro"

    def complete(self, system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        self.calls.append(model)
        if self.fail:
            raise RuntimeError("The channel is not supported")
        return "Текст от Kie " + user_text[:20]


class _Spare:
    def __init__(self, text: str = "Припев про маму и май") -> None:
        self.calls: list[str] = []
        self.text = text

    def complete(self, system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        self.calls.append(model)
        if not self.text:
            raise RuntimeError("model not found")
        return self.text


class _Claude:
    def __init__(self, fail: bool = True, text: str = "Куплет маме") -> None:
        self.calls: list[str] = []
        self.timeouts: list[int] = []
        self.fail = fail
        self.text = text

    def complete(self, system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        self.calls.append(model)
        self.timeouts.append(timeout)
        if self.fail:
            raise RuntimeError("The channel is not supported")
        return self.text


def _chain(monkeypatch, tmp_path, kie, spare, claude=None):
    monkeypatch.setattr(llm_signal, "_PATH", tmp_path / "llm_signal.json")
    monkeypatch.setattr(llm_signal, "_notify", lambda text: None)
    monkeypatch.setattr(llm_chain, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "")
    monkeypatch.setattr(llm_chain, "APIPASS_CHAT_MODEL", "gemini-3-pro-preview")
    monkeypatch.setattr(llm_chain, "APIPASS_CHAT_BASE", "https://api.apipass.dev/v1")
    monkeypatch.setattr(llm_chain, "KIE_CLAUDE_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_FIRST", False)
    monkeypatch.setattr(llm_chain, "KIE_MODELS", ["gemini-3-pro", "gemini-3.1-pro", "gpt-5-2"])
    clear_dead_models()
    chain = LlmChain()
    chain._kie = kie
    chain._claude = claude or _Claude()
    chain._steps_backup = [
        _Step(provider="Grok", model="grok-4.7", kind="openai", client=spare)
    ]
    return chain


def test_song_starts_with_gpt_5_2_when_sol_is_off(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text.startswith("Текст от Kie")
    assert kie.calls == ["gpt-5-2"]
    assert claude.calls == []
    assert spare.calls == []


def test_song_asks_gpt_5_2_before_sol_by_default(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    sol = _Kie(fail=False)
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", ["gpt-6-2-sol"])
    chain._responses = sol
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text.startswith("Текст от Kie")
    assert kie.calls == ["gpt-5-2"]
    assert sol.calls == []
    assert claude.calls == []


def test_gpt_5_2_error_asks_gpt_6_2_sol_before_gemini(monkeypatch, tmp_path):
    kie = _Kie(fail=True)
    spare = _Spare()
    claude = _Claude(fail=False)
    sol = _Kie(fail=False)
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", ["gpt-6-2-sol"])
    chain._responses = sol
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text.startswith("Текст от Kie")
    assert kie.calls == ["gpt-5-2"]
    assert sol.calls == ["gpt-6-2-sol"]


def test_sol_first_flag_asks_gpt_6_2_sol_first(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    sol = _Kie(fail=False)
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", ["gpt-6-2-sol"])
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_FIRST", True)
    chain._responses = sol
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text.startswith("Текст от Kie")
    assert sol.calls == ["gpt-6-2-sol"]
    assert kie.calls == []
    assert claude.calls == []


def test_slow_first_model_asks_the_next(monkeypatch, tmp_path):
    import requests

    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)

    def slow(system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        kie.calls.append(model)
        if model == "gpt-5-2":
            raise requests.Timeout("timed out")
        return "Текст песни от запасной модели"

    kie.complete = slow
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text == "Текст песни от запасной модели"
    assert kie.calls == ["gpt-5-2", "gemini-3-pro"]
    assert claude.calls == []
    assert spare.calls == []


def test_silence_walks_the_whole_song_list(monkeypatch, tmp_path):
    import requests

    kie = _Kie(fail=False)
    spare = _Spare(text="")
    claude = _Claude(fail=False)

    def slow(system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        kie.calls.append(model)
        raise requests.Timeout("timed out")

    kie.complete = slow
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    try:
        chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
        raise AssertionError("must fail")
    except LlmUnavailable:
        pass
    assert kie.calls == ["gpt-5-2", "gemini-3-pro", "gemini-3.1-pro"]


def test_helper_reserve_asks_the_next_model(monkeypatch, tmp_path):
    import requests

    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    timeouts: list[int] = []

    def slow(system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        kie.calls.append(model)
        timeouts.append(timeout)
        if model == "gpt-5-2":
            raise requests.Timeout("timed out")
        return "демо во вкладке История"

    kie.complete = slow
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    text = chain.complete("sys", "где демо", model=chain.MODEL_LITE, reserve=True)
    assert text == "демо во вкладке История"
    assert kie.calls == ["gpt-5-2", "gemini-3-pro"]
    assert timeouts == [20, 90]
    assert claude.calls == []
    assert spare.calls == []


def test_sound_card_error_asks_the_next_model(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    apipass = _Spare(text="не должен")

    def fail_first(system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        kie.calls.append(model)
        if model == "gpt-5-2":
            raise RuntimeError(
                "Unexpected Kie response: "
                "{'msg': 'Internal Error, Please try again later.', 'code': 500}"
            )
        return '{"genre":"Pop","mood":"party"}'

    kie.complete = fail_first
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "text-key")
    chain._apipass = apipass
    text = chain.complete("sys", "разбор идеи", model=chain.MODEL_LITE, reserve=True)
    assert "Pop" in text
    assert kie.calls == ["gpt-5-2", "gemini-3-pro"]
    assert apipass.calls == []
    assert spare.calls == []
    assert claude.calls == []


def test_analyst_timeout_stays_on_the_first_model(monkeypatch, tmp_path):
    import requests

    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)

    def slow(system_prompt, user_text, *, model, max_tokens, temperature, timeout):
        kie.calls.append(model)
        raise requests.Timeout("timed out")

    kie.complete = slow
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    try:
        chain.complete("sys", "разбор идеи", model=chain.MODEL_LITE)
        raise AssertionError("must fail")
    except LlmUnavailable:
        pass
    assert kie.calls == ["gpt-5-2"]
    assert claude.calls == []
    assert spare.calls == []


def test_short_step_uses_only_the_first_model(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False)
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    text = chain.complete("sys", "разбор идеи", model=chain.MODEL_LITE)
    assert text.startswith("Текст от Kie")
    assert claude.calls == []
    assert kie.calls == ["gpt-5-2"]
    assert spare.calls == []


def test_silent_kie_asks_apipass_chat_once(monkeypatch, tmp_path):
    kie = _Kie()
    spare = _Spare()
    apipass = _Spare(text="Куплет от ApiPass")
    chain = _chain(monkeypatch, tmp_path, kie, spare)
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "text-key")
    chain._apipass = apipass
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text == "Куплет от ApiPass"
    assert kie.calls == ["gpt-5-2", "gemini-3-pro", "gemini-3.1-pro"]
    assert apipass.calls == ["gemini-3-pro-preview"]
    assert spare.calls == []


def test_apipass_chat_door_is_not_the_music_jobs_door(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    chain = _chain(monkeypatch, tmp_path, kie, spare)
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "text-key")
    chain._apipass = None
    step = chain._apipass_text_step()
    assert step is not None
    assert step.client._url == "https://api.apipass.dev/v1/chat/completions"
    assert "jobs" not in step.client._url


def test_short_paths_do_not_ask_apipass(monkeypatch, tmp_path):
    kie = _Kie()
    spare = _Spare()
    apipass = _Spare(text="не должен")
    chain = _chain(monkeypatch, tmp_path, kie, spare)
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "text-key")
    chain._apipass = apipass
    try:
        chain.complete("sys", "разбор идеи", model=chain.MODEL_LITE)
        raise AssertionError("must fail")
    except LlmUnavailable:
        pass
    try:
        chain.complete("sys", "где демо", model=chain.MODEL_LITE, reserve=True)
        raise AssertionError("must fail")
    except LlmUnavailable:
        pass
    assert apipass.calls == []
    assert spare.calls == []


def test_dead_kie_uses_grok(monkeypatch, tmp_path):
    kie = _Kie()
    spare = _Spare()
    claude = _Claude()
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    text = chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
    assert text == "Припев про маму и май"
    assert claude.calls == []
    assert kie.calls == ["gpt-5-2", "gemini-3-pro", "gemini-3.1-pro"]
    assert spare.calls == ["grok-4.7"]
    alert = llm_signal.current_alert()
    assert alert is not None
    assert "Grok" in alert["message"]
    assert alert["level"] == "warning"


def test_all_providers_down_raises_without_waiting_twice(monkeypatch, tmp_path):
    kie = _Kie()
    spare = _Spare(text="")
    claude = _Claude()
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    try:
        chain.complete("sys", "песня маме", model=chain.MODEL_PRO)
        raise AssertionError("must fail")
    except LlmUnavailable as exc:
        assert "Попытка не списана" in str(exc)
    # Канал помечен мёртвым: второй запрос его не трогает.
    kie.calls.clear()
    claude.calls.clear()
    spare.calls.clear()
    try:
        chain.complete("sys", "ещё раз", model=chain.MODEL_PRO)
    except LlmUnavailable:
        pass
    assert claude.calls == []
    assert kie.calls == []
    assert spare.calls == []
    alert = llm_signal.current_alert()
    assert alert is not None
    assert alert["level"] == "critical"


def test_direct_gemini_is_not_queued(monkeypatch):
    monkeypatch.setattr(llm_chain, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(llm_chain, "XAI_API_KEY", "")
    monkeypatch.setattr(llm_chain, "CLOUDFLARE_API_TOKEN", "tok")
    monkeypatch.setattr(llm_chain, "CLOUDFLARE_ACCOUNT_ID", "acc")
    monkeypatch.setattr(llm_chain, "CLOUDFLARE_GATEWAY_ID", "default")
    monkeypatch.setattr(
        llm_chain,
        "CLOUDFLARE_MODELS",
        ["@cf/meta/llama-3.3-70b-instruct-fp8-fast"],
    )
    steps = llm_chain._backup_steps()
    assert [step.provider for step in steps] == ["Cloudflare"]
    assert steps[0].model == "@cf/meta/llama-3.3-70b-instruct-fp8-fast"


def test_lyrics_do_not_fall_back_to_canned_song():
    class Boom:
        MODEL_PRO = "yandexgpt"
        MODEL_LITE = "yandexgpt-lite"

        def complete(self, *args, **kwargs):
            raise RuntimeError("down")

    builder = PromptBuilder(Boom())
    try:
        builder.generate_lyrics("песня про папу", ProductionPlan())
        raise AssertionError("must fail")
    except ValueError as exc:
        assert "Держи меня" not in str(exc)
        assert "Ночь ложится" not in str(exc)
        assert "Попытка не списана" in str(exc)


def test_creative_chain_prefers_claude_then_falls_back_to_pro(monkeypatch, tmp_path):
    kie = _Kie(fail=False)
    spare = _Spare()
    claude = _Claude(fail=False, text="Тёплая сказка от Claude")
    chain = _chain(monkeypatch, tmp_path, kie, spare, claude)
    monkeypatch.setattr(llm_chain, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(llm_chain, "STORY_CREATIVE_CLAUDE_MODELS", ["claude-sonnet-5-5", "claude-fable-5"])

    out = chain.complete_creative("sys", "сказка про Аришу", max_tokens=4400)
    assert out == "Тёплая сказка от Claude"
    assert claude.calls == ["claude-sonnet-5-5"]
    assert claude.timeouts == [180]
    assert kie.calls == []

    # Если Claude на Kie недоступен -> плавный переход в полную PRO-цепочку (не 20 сек LITE!)
    claude_fail = _Claude(fail=True)
    chain2 = _chain(monkeypatch, tmp_path, kie, spare, claude_fail)
    out2 = chain2.complete_creative("sys", "сказка про Аришу", max_tokens=4400)
    assert out2.startswith("Текст от Kie")
    assert kie.calls == ["gpt-5-2"]
