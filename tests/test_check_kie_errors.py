"""The Kie journal reader keeps the refusal and drops the song text."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check-kie-errors.py"
_SPEC = importlib.util.spec_from_file_location("check_kie_errors", _PATH)
assert _SPEC and _SPEC.loader
kie = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(kie)


def test_short_reason_keeps_kie_phrase_and_drops_secrets():
    detail = (
        "Kie gemini-3-pro error 200: {'code': 500, "
        "'msg': 'Internal Error, Please try again later', "
        "'key': 'sk-supersecretvalue'}"
    )
    reason = kie.short_reason(detail)
    assert "номер 500" in reason
    assert "Internal Error" in reason
    assert "адрес gemini-3-pro" in reason
    assert "supersecret" not in reason
    assert "sk-" not in reason


def test_short_reason_hides_a_long_russian_body():
    detail = (
        "Unexpected Kie response: {'code': 500, "
        "'msg': 'Лена спала на плече всю ночную дорогу и это уже слова песни'}"
    )
    reason = kie.short_reason(detail)
    assert "номер 500" in reason
    assert "Лена" not in reason
    assert "фраза длинная" in reason


def test_records_count_answers_and_failures():
    text = "\n".join(
        [
            "2026-11-28 12:00:01,100 [WARNING] songforge: "
            "LLM Kie/gemini-3-pro failed (maintenance): "
            "Kie gemini-3-pro error 200: {'code': 500, 'msg': 'Internal Error'}",
            "2026-11-28 12:00:02,100 [WARNING] songforge: "
            "LLM Kie/gemini-3.1-pro failed (other): "
            "Unexpected Kie response: {'code': 524, 'msg': 'Interal error: HTTP 404'}",
            "2026-11-28 12:00:20,100 [INFO] songforge: "
            "Kie/gpt-5-2 response received (1800 chars)",
        ]
    )
    rows = kie.records(text)
    assert len(rows) == 3
    failed = [kie.FAIL.search(row) for row in rows]
    assert failed[0] and failed[0].group("model") == "gemini-3-pro"
    assert "номер 524" in kie.short_reason(failed[1].group("detail"))
    answered = kie.OK.search(rows[2])
    assert answered and answered.group("model") == "gpt-5-2"
