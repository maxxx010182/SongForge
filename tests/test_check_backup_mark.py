"""Отметка ночной копии: смысл письма и скрытие ключей в журнале."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check-backup-mark.py"
_SPEC = importlib.util.spec_from_file_location("check_backup_mark", _PATH)
assert _SPEC and _SPEC.loader
mark = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mark)


def test_fresh_mark_stays_quiet():
    assert mark.meaning(True, 10) == "свежая, письмо из этой отметки не выходит"


def test_failed_mark_is_the_letter():
    assert mark.meaning(False, 2) == "неуспех, часы ещё свежие"
    assert mark.meaning(False, 40) == "неуспех и старше 26 часов"


def test_old_success_is_the_letter():
    assert mark.meaning(True, 30) == "успех старше 26 часов"


def test_secret_line_is_hidden():
    assert mark.hide("token=abc") == "[строка скрыта]"
    assert mark.hide("папка songforge-backup, база закрыта") == "папка songforge-backup, база закрыта"


def test_tail_reads_the_end(tmp_path: Path):
    path = tmp_path / "songforge-backup.log"
    path.write_text("старое\nкопия остановилась: OSError\n", encoding="utf-8")
    assert mark.tail_lines(path) == ["старое", "копия остановилась: OSError"]
