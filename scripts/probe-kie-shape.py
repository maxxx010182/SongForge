#!/usr/bin/env python3
"""One short Kie call in the documented shape. No song. No key in the print.

Body is only messages, stream and reasoning_effort.
Text is an array of parts. No max_tokens, no temperature.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

ENV_PATH = Path("/root/SongForge/.env")
TIMEOUT = 60
PROMPT = "Ответь одним словом: да."
MODELS = ("gemini-3-pro", "gemini-3.1-pro", "gpt-5-2")


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def documented_body() -> dict:
    return {
        "messages": [
            {
                "role": "user",
                "content": [{"type": "text", "text": PROMPT}],
            }
        ],
        "stream": False,
        "reasoning_effort": "low",
    }


def redact(text: str, secret: str) -> str:
    clean = " ".join((text or "").split())
    if secret and len(secret) > 6:
        clean = clean.replace(secret, "ключ")
    return clean


def answer_text(data: dict) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        return "\n".join(parts).strip()
    return ""


def short_msg(msg: str, secret: str) -> str:
    text = " ".join((msg or "").split())
    if not text:
        return "фразы нет"
    # Judge the original phrase. The stand-in word «ключ» is Cyrillic
    # and must not hide a short English error.
    if any("а" <= char <= "я" or char == "ё" for char in text.lower()):
        return "фраза длинная"
    if len(text) > 90:
        return "фраза длинная"
    return redact(text, secret)


def report(http: int, raw: str, secret: str) -> str:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return f"HTTP {http}, тело не разобралось"
    if not isinstance(data, dict):
        return f"HTTP {http}, тело не разобралось"
    text = answer_text(data)
    if text:
        return f"ответ есть, {len(text)} знаков"
    code = data.get("code")
    msg = data.get("msg") or data.get("message") or ""
    error = data.get("error")
    if isinstance(error, dict):
        code = error.get("code") or code
        msg = error.get("message") or msg
    if isinstance(msg, dict):
        msg = msg.get("message") or msg.get("error") or ""
    if code or msg:
        number = code if code not in (None, "") else "нет"
        return f"HTTP {http}, номер {number}, {short_msg(str(msg), secret)}"
    return f"HTTP {http}, ответа нет"


def post(url: str, body: dict, key: str) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            return response.status, response.read(8000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(2000).decode("utf-8", "replace")
    except Exception as exc:
        return 0, json.dumps({"msg": f"{type(exc).__name__}"})


def main() -> None:
    env = load_env(ENV_PATH)
    key = env.get("KIE_API_KEY", "")
    if not key:
        print("ключа нет")
        print("конец")
        return
    base = (env.get("KIE_BASE") or "https://api.kie.ai").rstrip("/")
    body = documented_body()
    for model in MODELS:
        print(f"{model} ...", flush=True)
        http, raw = post(f"{base}/{model}/v1/chat/completions", body, key)
        print(f"{model}: {report(http, raw, key)}", flush=True)
    print("конец")


if __name__ == "__main__":
    main()
