#!/usr/bin/env python3
"""Read-only: which Kie text models answered, and the short refusal.

Does not change songs, money, or the database.
Does not call Kie.
Does not print a name, a mail, a lyric, a title, a task number, or a key.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOG_DIR = Path("/root/.pm2/logs")
SIGNAL = Path("/root/SongForge/data/llm_signal.json")
TAIL_BYTES = 700_000
KEEP_DAYS = 10
STAMP = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
FAIL = re.compile(
    r"LLM (?P<provider>[A-Za-z0-9_]+)/(?P<model>[A-Za-z0-9._-]+) failed "
    r"\((?P<kind>[a-z]+)\): (?P<detail>.*)"
)
OK = re.compile(
    r"Kie/(?P<model>[A-Za-z0-9._-]+) response received \((?P<chars>\d+) chars\)"
)
SECRET = re.compile(
    r"(sk-|key-|Bearer\s+)[A-Za-z0-9_\-]{6,}",
    re.I,
)
MSG = re.compile(
    r"""["'](?:msg|message|error)["']\s*:\s*["']([^"']{1,180})["']""",
    re.I,
)
CODE = re.compile(r"""["']code["']\s*:\s*(\d{3,4})""")
HTTP = re.compile(r"\berror (\d{3})\b", re.I)
SENT = re.compile(r"\bKie ([A-Za-z0-9._-]+) error\b")
ORDER = ("gemini-3-pro", "gemini-3.1-pro", "gpt-5-2")


def parse_utc(raw: str) -> datetime | None:
    try:
        moment = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc)


def msk(moment: datetime | None) -> str:
    if moment is None:
        return "?"
    return (moment + timedelta(hours=3)).strftime("%d.%m %H:%M")


LIVE_LOGS = {
    "songforge-out.log",
    "songforge-error.log",
    "songforge-worker-out.log",
    "songforge-worker-error.log",
}


def log_paths() -> list[Path]:
    if not LOG_DIR.is_dir():
        return []
    newest = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
    found: list[Path] = []
    for path in sorted(LOG_DIR.iterdir()):
        if not path.is_file() or path.suffix == ".gz":
            continue
        if not path.name.startswith("songforge-"):
            continue
        if path.suffix not in {".log", ".txt"}:
            continue
        try:
            changed = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            continue
        if path.name not in LIVE_LOGS and changed < newest:
            continue
        found.append(path)
    return found


def tail_text(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    try:
        with path.open("rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
            raw = handle.read()
    except OSError:
        return ""
    return raw.decode("utf-8", errors="replace")


def records(text: str) -> list[str]:
    rows: list[str] = []
    buf: list[str] = []
    for line in text.splitlines():
        if STAMP.search(line) and buf:
            rows.append(" ".join(buf)[:2500])
            buf = [line]
        else:
            buf.append(line)
    if buf:
        rows.append(" ".join(buf)[:2500])
    return rows


def short_reason(detail: str) -> str:
    hidden = SECRET.sub("ключ…", detail or "")
    bits: list[str] = []
    sent = SENT.search(hidden)
    code = ""
    found_code = CODE.search(hidden)
    if found_code:
        code = found_code.group(1)
    found_http = HTTP.search(hidden)
    if found_http and not code:
        code = found_http.group(1)
    if code:
        bits.append(f"номер {code}")
    msg = ""
    found_msg = MSG.search(hidden)
    if found_msg:
        msg = " ".join(found_msg.group(1).split())
    if msg and not re.search(r"[А-Яа-яЁё]", msg) and len(msg) <= 90:
        bits.append(msg)
    elif "timed out" in hidden.lower() or "timeout" in hidden.lower():
        bits.append("нет ответа по времени")
    elif code in {"401", "402", "403"}:
        bits.append("доступ или баланс")
    elif "not found" in hidden.lower() or code == "404":
        bits.append("модель не найдена")
    else:
        bits.append("фраза длинная, в вывод не беру")
    if sent and sent.group(1):
        bits.append(f"адрес {sent.group(1)}")
    return ", ".join(bits)


def collect() -> tuple[list[datetime], Counter, Counter]:
    moments: list[datetime] = []
    ok: Counter[str] = Counter()
    bad: Counter[tuple[str, str]] = Counter()
    for path in log_paths():
        for row in records(tail_text(path)):
            stamp = STAMP.search(row)
            moment = parse_utc(stamp.group(1)) if stamp else None
            failed = FAIL.search(row)
            if failed and failed.group("provider").lower() == "kie":
                if moment:
                    moments.append(moment)
                bad[(failed.group("model"), short_reason(failed.group("detail")))] += 1
                continue
            answered = OK.search(row)
            if answered:
                if moment:
                    moments.append(moment)
                ok[answered.group("model")] += 1
    return moments, ok, bad


def signal_line() -> str:
    try:
        data = json.loads(SIGNAL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "плашки сбоя в файле нет"
    if not isinstance(data, dict):
        return "плашка сбоя не читается"
    message = " ".join(str(data.get("message") or "").split())
    if not message:
        return "плашка сбоя пустая"
    if re.search(r"[A-Za-z0-9._%+-]+@", message):
        message = "плашка есть, адрес почты убран"
    return message[:180]


def main() -> None:
    moments, ok, bad = collect()
    if moments:
        print(f"окно журнала: {msk(min(moments))} — {msk(max(moments))} мск")
    else:
        print("окно журнала: строк Кие нет")
    models = list(ORDER)
    for model, _reason in bad:
        if model not in models:
            models.append(model)
    for model in ok:
        if model not in models:
            models.append(model)
    if not ok and not bad:
        print("в хвостах журналов нет ни ответа, ни сбоя Кие")
    for model in models:
        answers = ok.get(model, 0)
        fails = [(reason, count) for (name, reason), count in bad.items() if name == model]
        if answers == 0 and not fails:
            continue
        total_bad = sum(count for _reason, count in fails)
        print(f"{model}: ответов {answers}, сбоев {total_bad}")
        for reason, count in sorted(fails, key=lambda item: (-item[1], item[0]))[:8]:
            print(f"  {count} × {reason}")
    print(f"плашка: {signal_line()}")
    print("конец")


if __name__ == "__main__":
    main()
