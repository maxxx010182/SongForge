"""The documented Kie probe prints a length or a short code, never the answer."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "probe-kie-shape.py"
_SPEC = importlib.util.spec_from_file_location("probe_kie_shape", _PATH)
assert _SPEC and _SPEC.loader
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


def test_body_matches_the_documented_fields():
    body = probe.documented_body()
    assert set(body) == {"messages", "stream", "reasoning_effort"}
    assert body["stream"] is False
    assert body["reasoning_effort"] == "low"
    content = body["messages"][0]["content"]
    assert content == [{"type": "text", "text": probe.PROMPT}]
    assert "песня" not in probe.PROMPT.lower()


def test_success_hides_the_answer():
    raw = json.dumps(
        {"choices": [{"message": {"role": "assistant", "content": "да, и дальше текст"}}]}
    )
    line = probe.report(200, raw, "secret-key")
    assert line == "ответ есть, 18 знаков"
    assert "дальше" not in line


def test_kie_500_keeps_the_short_phrase_and_drops_the_key():
    raw = json.dumps(
        {
            "code": 500,
            "msg": "internal error, please try again later. secret-key",
        }
    )
    line = probe.report(200, raw, "secret-key")
    assert line == "HTTP 200, номер 500, internal error, please try again later. ключ"
    assert "secret-key" not in line


def test_russian_error_body_is_not_printed():
    raw = json.dumps({"code": 500, "msg": "Лена спала на плече всю ночь"})
    line = probe.report(200, raw, "")
    assert "Лена" not in line
    assert "фраза длинная" in line
