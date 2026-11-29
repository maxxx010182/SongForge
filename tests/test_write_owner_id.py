"""Номер владельца пишется одной строкой и не затирает остальные настройки."""

import importlib.util
from pathlib import Path


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "write-owner-id.py"
    spec = importlib.util.spec_from_file_location("write_owner_id", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_line_keeps_the_other_settings():
    script = _script()
    text = "MAX_BOT_TOKEN=secret\nSITE_URL=https://sozdaipesnu.ru\n"
    result = script.apply_id(text, "123456789")
    assert "MAX_BOT_TOKEN=secret" in result
    assert "SITE_URL=https://sozdaipesnu.ru" in result
    assert result.endswith("ADMIN_MAX_USER_ID=123456789\n")


def test_old_line_is_replaced_once():
    script = _script()
    text = "# ADMIN_MAX_USER_ID=\nADMIN_MAX_USER_ID=\nADMIN_MAX_USER_ID=111111\n"
    result = script.apply_id(text, "222222")
    assert result.count("ADMIN_MAX_USER_ID=222222") == 2
    assert "# ADMIN_MAX_USER_ID=" in result
    assert "111111" not in result


def test_bot_link_number_is_refused():
    script = _script()
    assert script.check_id("720401732483") == "bot"
    assert script.check_id("12") == "bad"
    assert script.check_id("123456") == ""
