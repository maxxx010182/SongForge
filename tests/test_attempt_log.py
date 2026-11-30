"""След попытки: короткий рассказ, фраза ответа, без песни и без ключа."""

from backend.database.db import get_connection, init_db
from backend.services.attempt_log import (
    bound_attempt,
    clip,
    list_attempts,
    note,
    story_brief,
)
from backend.services.llm_chain import LlmChain, clear_dead_models
import backend.services.llm_chain as llm_chain
import backend.services.llm_signal as llm_signal


def setup_module():
    init_db()


def teardown_function():
    with get_connection() as conn:
        conn.execute("DELETE FROM attempt_notes WHERE brief LIKE 'probe-%'")


def test_clip_hides_a_secret():
    text = clip("ошибка bearer abcdefghijklmnop и дальше", 180)
    assert "abcdefghijklmnop" not in text
    assert "ошибка" in text


def test_story_keeps_the_idea_and_drops_the_song():
    song = "Куплет про двор " * 40
    brief = story_brief("песня маме про двор", song)
    assert brief.startswith("песня маме про двор")
    assert "свой текст" in brief
    assert "Куплет про двор Куплет" not in brief


def test_closed_attempt_writes_nothing():
    note(step="текст", outcome="ошибка", detail="probe-silent")
    rows = list_attempts(20)
    assert all(row["detail"] != "probe-silent" for row in rows)


def test_failed_model_is_visible_without_the_song(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_signal, "_PATH", tmp_path / "llm_signal.json")
    monkeypatch.setattr(llm_signal, "_notify", lambda text: None)
    monkeypatch.setattr(llm_chain, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "")
    monkeypatch.setattr(llm_chain, "KIE_CLAUDE_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_MODELS", ["gpt-5-2"])
    clear_dead_models()

    class Boom:
        def complete(self, *args, **kwargs):
            raise RuntimeError("Network error, please try again later. bearer SECRETSECRET")

    chain = LlmChain()
    chain._kie = Boom()
    chain._steps_backup = []
    with bound_attempt(user_id="", guest_id="guest-1", brief="probe-маме"):
        try:
            chain.complete("sys", "Куплет который нельзя сохранить целиком", model=chain.MODEL_PRO)
        except Exception:
            pass
    rows = [row for row in list_attempts(20) if row["brief"] == "probe-маме"]
    assert rows
    joined = " ".join(row["detail"] for row in rows)
    assert "gpt-5-2" in joined
    assert "Network error" in joined
    assert "SECRETSECRET" not in joined
    assert "Куплет который" not in joined
    assert any(row["who"] == "гость" for row in rows)
