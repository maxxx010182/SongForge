#!/usr/bin/env python3
"""Записать ADMIN_MAX_USER_ID в .env сервера. Само число на экран не выводит."""

from pathlib import Path
import getpass
import sys

ENV_PATH = Path("/root/SongForge/.env")
BOT_LINK_ID = "720401732483"


def apply_id(text: str, raw: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    found = False
    for line in lines:
        key, _, _ = line.partition("=")
        if key.strip() == "ADMIN_MAX_USER_ID":
            out.append("ADMIN_MAX_USER_ID=" + raw)
            found = True
        else:
            out.append(line)
    if not found:
        out.append("ADMIN_MAX_USER_ID=" + raw)
    body = "\n".join(out)
    if not body.endswith("\n"):
        body += "\n"
    return body


def check_id(raw: str) -> str:
    if raw == BOT_LINK_ID:
        return "bot"
    if not raw.isdigit() or not 6 <= len(raw) <= 20:
        return "bad"
    return ""


def main() -> int:
    if not ENV_PATH.is_file():
        print("missing")
        return 1
    raw = getpass.getpass("user id: ").strip()
    problem = check_id(raw)
    if problem:
        print(problem)
        return 1
    print("digits", len(raw))
    ok = input("ok? ").strip().lower()
    if ok not in {"da", "yes", "y"}:
        print("cancel")
        return 1
    text = ENV_PATH.read_text(encoding="utf-8")
    ENV_PATH.write_text(apply_id(text, raw), encoding="utf-8")
    print("written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
