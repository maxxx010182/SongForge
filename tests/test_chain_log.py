"""Цепочка песни: текст шага в админке, без ключа и без инструкции модели."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import backend.services.chain_log as chain_log
import backend.services.llm_chain as llm_chain
import backend.services.llm_signal as llm_signal
from backend.services.chain_log import (
    bind,
    chain_steps,
    during_music,
    list_chains,
    mark,
    note_music,
    note_step,
    opened,
    person,
    record_model,
)
from backend.services.llm_chain import LlmChain, clear_dead_models


def _use_db(monkeypatch, path: Path):
    @contextmanager
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(chain_log, "get_connection", connect)


def test_closed_chain_writes_nothing(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    record_model(model="gpt-test", outgoing="рассказ", incoming="ответ", ok=True)
    note_step(step="человек", outcome="написал", body="рассказ")
    assert list_chains() == []


def test_model_row_keeps_the_answer_and_drops_the_instruction(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    with opened(user_id="user-1", guest_id=""):
        with mark("текст"):
            record_model(
                model="gpt-6.2-sol",
                outgoing="песня маме про двор",
                incoming="Куплет\nприпев",
                ok=True,
            )
        record_model(
            model="gpt-6.2-sol",
            outgoing="это не пишем",
            incoming="инструкция модели SYSTEM",
            ok=True,
        )
    rows = list_chains()
    assert len(rows) == 1
    assert "body" not in rows[0]
    assert rows[0]["line"] == "песня маме про двор" or rows[0]["where"].startswith("текст")
    steps = chain_steps(rows[0]["chain_id"])
    assert steps is not None and len(steps) == 1
    body = steps[0]["body"]
    assert "песня маме про двор" in body
    assert "Куплет\nприпев" in body
    assert "SYSTEM" not in body
    assert "это не пишем" not in body


def test_secret_and_own_text_stay_in_their_places(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    song = "Куплет про двор и ключ bearer SECRETSECRET12"
    with opened(user_id="", guest_id="guest-1"):
        person("песня маме", song)
        with mark("карточка"):
            record_model(
                model="sol",
                outgoing="песня маме",
                incoming="ошибка bearer SECRETSECRET12",
                ok=False,
            )
    rows = list_chains()
    assert rows[0]["who"] == "гость"
    assert "SECRETSECRET12" not in rows[0]["line"]
    assert "Куплет про двор" not in rows[0]["line"]
    steps = chain_steps(rows[0]["chain_id"])
    assert steps is not None
    joined = "\n".join(step["body"] for step in steps)
    assert "SECRETSECRET12" not in joined
    assert "Куплет про двор" in joined
    own = [step for step in steps if step["step"] == "свой текст"]
    assert own and own[0]["outcome"] == "уйдёт как есть"
    assert "Куплет про двор" in own[0]["body"]


def test_music_stays_on_the_same_chain(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    with opened(user_id="user-1", guest_id=""):
        person("песня маме", "")
        bind("song-1")
    note_music(
        production_id="song-1",
        user_id="user-1",
        guest_id="",
        provider="sunoapi",
        outcome="запущена",
        body="Название: Двор\n\nКуплет",
    )
    rows = list_chains()
    assert len(rows) == 1
    assert rows[0]["where"] == "музыка · запущена"
    assert "Куплет" not in rows[0]["line"]
    steps = chain_steps(rows[0]["chain_id"])
    assert steps is not None
    assert steps[-1]["model"] == "sunoapi"
    assert "Куплет" in steps[-1]["body"]


def test_music_error_needs_the_open_song(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    from backend.services.chain_log import note_music_current

    note_music_current(provider="sunoapi", outcome="ошибка", body="мимо")
    assert list_chains() == []
    with during_music("song-2", "user-1", ""):
        note_music_current(provider="sunoapi", outcome="ошибка", body="нет задачи")
    rows = list_chains()
    assert rows[0]["where"] == "музыка · ошибка"


def test_old_chain_is_deleted(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "chain.db")
    with opened(user_id="", guest_id=""):
        note_step(step="человек", outcome="написал", body="старая", line="старая")
    old = (datetime.now(timezone.utc) - timedelta(days=20)).replace(microsecond=0).isoformat()
    with chain_log.get_connection() as conn:
        conn.execute("UPDATE request_chain SET created_at = ?", (old,))
    with opened(user_id="", guest_id=""):
        note_step(step="человек", outcome="написал", body="новая", line="новая")
    rows = list_chains()
    assert len(rows) == 1
    assert rows[0]["line"] == "новая"


def test_bad_chain_id_is_empty():
    assert chain_steps("../secret") is None
    assert chain_steps("not-a-chain") is None


def test_live_model_call_stores_the_answer_only(monkeypatch, tmp_path: Path):
    _use_db(monkeypatch, tmp_path / "live.db")
    monkeypatch.setattr(llm_signal, "_PATH", tmp_path / "llm_signal.json")
    monkeypatch.setattr(llm_signal, "_notify", lambda text: None)
    monkeypatch.setattr(llm_chain, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(llm_chain, "APIPASS_API_KEY", "")
    monkeypatch.setattr(llm_chain, "KIE_CLAUDE_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_RESPONSES_MODELS", [])
    monkeypatch.setattr(llm_chain, "KIE_MODELS", ["gpt-5-2"])
    clear_dead_models()

    class Reply:
        def complete(self, system_prompt, user_text, **kwargs):
            assert system_prompt == "ИНСТРУКЦИЯ"
            return "припев готов"

    chain = LlmChain()
    chain._kie = Reply()
    chain._steps_backup = []
    with opened(user_id="user-1", guest_id=""):
        with mark("текст"):
            text = chain.complete(
                "ИНСТРУКЦИЯ",
                "песня маме про двор",
                model=chain.MODEL_PRO,
            )
    assert text == "припев готов"
    steps = chain_steps(list_chains()[0]["chain_id"])
    assert steps is not None
    assert "ИНСТРУКЦИЯ" not in steps[0]["body"]
    assert "песня маме про двор" in steps[0]["body"]
    assert "припев готов" in steps[0]["body"]
    assert steps[0]["model"] == "gpt-5-2"
