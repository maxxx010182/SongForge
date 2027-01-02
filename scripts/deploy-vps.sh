#!/bin/bash
# SongForge — обновление на VPS (без git)
# deploy-script-version: 38
# Запуск: bash scripts/deploy-vps.sh

set -e
trap '' HUP

DIR="${HOME}/SongForge"
EXPECTED_VERSION="2.11.259"
ARCHIVE_URL="https://codeload.github.com/maxxx010182/SongForge/tar.gz/main"

strip_crlf() {
  local f="$1"
  [ -f "$f" ] || return 0
  sed -i 's/\r$//' "$f" 2>/dev/null || true
}

fetch_archive() {
  local out="$1"
  local bust="?$(date +%s)"
  curl -fsSL "${ARCHIVE_URL}${bust}" -o "$out" \
    || wget -q -O "$out" "${ARCHIVE_URL}${bust}" \
    || curl -fsSL "https://github.com/maxxx010182/SongForge/archive/refs/heads/main.tar.gz${bust}" -o "$out"
}

sync_from_src() {
  local src="$1"
  local dst="$2"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a \
      --exclude 'data/' \
      --exclude 'venv/' \
      --exclude '.env' \
      --exclude '.git/' \
      "$src/" "$dst/"
    return 0
  fi
  for path in "$src"/*; do
    [ -e "$path" ] || continue
    local base
    base=$(basename "$path")
    case "$base" in
      data|venv|.env|.git) continue ;;
    esac
    cp -a "$path" "$dst/"
  done
}

ensure_venv() {
  if [ -x "./venv/bin/python" ] && ./venv/bin/python -c "import sys; sys.exit(0)" 2>/dev/null; then
    return 0
  fi
  echo "  Python-окружение сломано или отсутствует — создаём заново..."
  rm -rf venv
  python3 -m venv venv
  ./venv/bin/pip install -q --upgrade pip
  if [ -f requirements.txt ]; then
    ./venv/bin/pip install -q -r requirements.txt
  else
    ./venv/bin/pip install -q fastapi uvicorn python-dotenv requests pydantic python-multipart
  fi
}

echo "=== SongForge deploy (deploy-script-version: 38) ==="
mkdir -p "$DIR"
cd "$DIR" || { echo "Папка $DIR не найдена!"; exit 1; }

mkdir -p backend/services backend/utils backend/database scripts assets data

echo "[1/7] Скачиваем архив с GitHub (1 запрос, без лимита API)..."
TMP=$(mktemp -d)
ARCHIVE="$TMP/repo.tar.gz"
if ! fetch_archive "$ARCHIVE"; then
  echo "ОШИБКА: не удалось скачать архив репозитория"
  rm -rf "$TMP"
  exit 1
fi
if [ ! -s "$ARCHIVE" ]; then
  echo "ОШИБКА: пустой архив"
  rm -rf "$TMP"
  exit 1
fi

tar -xzf "$ARCHIVE" -C "$TMP"
SRC=$(find "$TMP" -maxdepth 1 -type d -name 'SongForge-*' | head -1)
if [ -z "$SRC" ]; then
  echo "ОШИБКА: не найдена папка SongForge-* после распаковки"
  rm -rf "$TMP"
  exit 1
fi

echo "  Распаковано из: $(basename "$SRC")"
sync_from_src "$SRC" "$DIR"
find "$DIR/scripts" -name '*.sh' -exec strip_crlf {} \; 2>/dev/null || true
rm -rf "$TMP"

for f in app.py index.html requirements.txt backend/app.py SongForgeLogo.png; do
  if [ ! -s "$f" ]; then
    echo "ОШИБКА: после синхронизации нет файла $f"
    exit 1
  fi
done

ensure_env_key() {
  local key="$1"
  local value="$2"
  local env_file="$DIR/.env"
  if [ ! -f "$env_file" ]; then
    if [ -f "$DIR/.env.example" ]; then
      cp "$DIR/.env.example" "$env_file"
    else
      touch "$env_file"
    fi
  fi
  if grep -q "^${key}=" "$env_file" 2>/dev/null; then
    sed -i "s/^${key}=.*/${key}=${value}/" "$env_file"
  else
    echo "${key}=${value}" >> "$env_file"
  fi
}

publish_landing() {
  local dest="/var/www/podarok"
  [ -d "$dest" ] || return 0
  [ -f "$DIR/landing/index.html" ] || return 0
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --exclude 'README.txt' "$DIR/landing/" "$dest/" || true
  else
    cp -a "$DIR/landing/." "$dest/" || true
    rm -f "$dest/README.txt"
  fi
  echo "  ленд обновлён: $dest"
  relax_html_cache
}

relax_html_cache() {
  local conf bak rc=0
  conf=$(grep -l "podarok.sozdaipesnu.ru" /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf 2>/dev/null | head -1 || true)
  [ -n "$conf" ] || return 0
  if grep -q "podarok-html-nocache" "$conf"; then
    return 0
  fi
  bak="$conf.sf-bak"
  cp "$conf" "$bak"
  python3 - "$conf" <<'PY' || rc=$?
import re, sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
updated, n = re.subn(
    r'(try_files\s+[^;\n]+;)',
    r'\1\n        add_header Cache-Control "no-store, no-cache, must-revalidate" always; # podarok-html-nocache',
    text,
    count=1,
)
if n == 0:
    sys.exit(2)
open(path, "w", encoding="utf-8").write(updated)
PY
  if [ "$rc" -ne 0 ]; then
    mv "$bak" "$conf"
    echo "  nginx: кэш страницы не менял"
    return 0
  fi
  if nginx -t >/dev/null 2>&1; then
    systemctl reload nginx >/dev/null 2>&1 || nginx -s reload >/dev/null 2>&1 || true
    rm -f "$bak"
    echo "  nginx: страница без кэша"
  else
    mv "$bak" "$conf"
    echo "  nginx: проверка не прошла, вернул как было"
  fi
}

ensure_upload_limit() {
  local files conf bak rc changed=0
  files=$(grep -lE '(^|[[:space:]])(www\.)?sozdaipesnu\.ru([[:space:];]|$)' /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf 2>/dev/null || true)
  [ -n "$files" ] || return 0
  for conf in $files; do
    [ -f "$conf" ] || continue
    grep -q "songforge-upload-limit" "$conf" && continue
    bak="$conf.sf-bak"
    cp "$conf" "$bak"
    rc=0
    python3 - "$conf" <<'PY' || rc=$?
import re
import sys

path = sys.argv[1]
text = open(path, encoding="utf-8").read()
existing = re.search(r"client_max_body_size\s+(\d+)\s*([kKmMgG]?)\s*;", text)
if existing:
    num = int(existing.group(1))
    unit = existing.group(2).lower()
    size_mb = num / 1024 if unit == "k" else num * 1024 if unit == "g" else num if unit == "m" else num / (1024 * 1024)
    if size_mb >= 20:
        sys.exit(10)
    updated = re.sub(
        r"client_max_body_size\s+\d+\s*[kKmMgG]?\s*;",
        "client_max_body_size 20m; # songforge-upload-limit",
        text,
    )
else:
    pattern = re.compile(r"^([ \t]*server_name\b[^;]*(?<!\.)(?:www\.)?sozdaipesnu\.ru\b[^;]*;)", re.MULTILINE)
    updated, count = pattern.subn(r"\1\n    client_max_body_size 20m; # songforge-upload-limit", text)
    if count == 0:
        sys.exit(2)
open(path, "w", encoding="utf-8").write(updated)
PY
    if [ "$rc" -eq 10 ]; then
      rm -f "$bak"
      continue
    fi
    if [ "$rc" -ne 0 ]; then
      mv "$bak" "$conf"
      continue
    fi
    if nginx -t >/dev/null 2>&1; then
      rm -f "$bak"
      changed=1
    else
      mv "$bak" "$conf"
      echo "  nginx: лимит загрузки не применился, вернул как было"
    fi
  done
  if [ "$changed" -eq 1 ]; then
    systemctl reload nginx >/dev/null 2>&1 || nginx -s reload >/dev/null 2>&1 || true
    echo "  nginx: лимит загрузки увеличен до 20m"
  fi
}

echo "[2/7] Зависимости..."
ensure_venv
./venv/bin/pip install -q -r requirements.txt 2>/dev/null || ./venv/bin/pip install -r requirements.txt

echo "[3/7] Очищаем Python cache..."
find . -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

echo "[4/7] Проверяем файлы и Python..."
if ! grep -qF "$EXPECTED_VERSION" backend/app.py; then
  echo "ОШИБКА: backend/app.py не содержит версию $EXPECTED_VERSION"
  grep version backend/app.py | head -3 || true
  exit 1
fi
if ! grep -q 'headerBrand' index.html; then
  echo "ОШИБКА: index.html не содержит headerBrand"
  exit 1
fi
./venv/bin/python -c "
from backend.database.db import init_db
from backend.services.guest_service import GuestService
from backend.services.auth_service import AuthService
from backend.services.cabinet_service import CabinetService
from backend.services.profile_service import ProfileService
from backend.services.generation_quota_service import GenerationQuotaService
from backend.services.idea_parser import parse_idea
from backend.services.genre_resolver import resolve_genre
from backend.services.plan_overrides import apply_user_to_plan
from backend.services.style_enforcer import enforce_style
from backend.services.ai_music_analyst import AiMusicAnalyst
from backend.services.prompt_builder import PromptBuilder
from backend.app import app
init_db()
print('import OK')
print('app version:', app.version)
if app.version != '$EXPECTED_VERSION':
    raise SystemExit('wrong app version on disk')
"

free_port_8000() {
  if command -v systemctl >/dev/null 2>&1; then
    for unit in songforge.service songforge-worker.service; do
      if systemctl is-active --quiet "$unit" 2>/dev/null || systemctl is-enabled --quiet "$unit" 2>/dev/null; then
        echo "  Отключаем дублирующий systemd-сервис $unit (дальше работает PM2)..."
        systemctl disable --now "$unit" >/dev/null 2>&1 || true
      fi
    done
  fi
  pm2 delete songforge 2>/dev/null || true
  pm2 stop songforge 2>/dev/null || true
  for _ in 1 2 3 4 5; do
    if command -v fuser >/dev/null 2>&1; then
      fuser -k -9 8000/tcp 2>/dev/null || true
    fi
    if command -v lsof >/dev/null 2>&1; then
      for pid in $(lsof -t -i:8000 2>/dev/null); do
        kill -9 "$pid" 2>/dev/null || true
      done
    fi
    pkill -9 -f "uvicorn.*8000" 2>/dev/null || true
    pkill -9 -f "${DIR}/app.py" 2>/dev/null || true
    pkill -9 -f "SongForge/app.py" 2>/dev/null || true
    sleep 1
    if ! (ss -lptn 'sport = :8000' 2>/dev/null | grep -q ':8000'); then
      return 0
    fi
  done
  return 1
}

start_songforge() {
  cd "$DIR"
  pm2 delete songforge 2>/dev/null || true
  pm2 start app.py --name songforge --interpreter ./venv/bin/python --cwd "$DIR" --max-memory-restart 360M
  pm2 delete songforge-worker 2>/dev/null || true
  pm2 start worker.py --name songforge-worker --interpreter ./venv/bin/python --cwd "$DIR" --max-memory-restart 360M
  pm2 save
}

echo "[5/7] Освобождаем порт 8000..."
if ! free_port_8000; then
  echo "ОШИБКА: порт 8000 всё ещё занят:"
  ss -lptn 'sport = :8000' 2>/dev/null || netstat -tlnp 2>/dev/null | grep 8000 || true
  exit 1
fi

echo "[6/7] Запускаем PM2..."
start_songforge

wait_for_health() {
  local attempts="${1:-12}"
  HEALTH=""
  for _ in $(seq 1 "$attempts"); do
    sleep 2
    HEALTH="$(curl -fsS --max-time 3 http://127.0.0.1:8000/api/health 2>/dev/null || true)"
    if echo "$HEALTH" | grep -q "\"version\":\"$EXPECTED_VERSION\""; then
      return 0
    fi
  done
  return 1
}

echo "[7/7] Проверяем health..."
if ! wait_for_health 12; then
  echo "${HEALTH:-<нет ответа от :8000>}"
  echo ""
  echo "Повтор: убиваем старый процесс и перезапускаем..."
  free_port_8000 || true
  start_songforge
  wait_for_health 12 || true
fi
echo "${HEALTH:-<нет ответа от :8000>}"
if ! echo "$HEALTH" | grep -q "\"version\":\"$EXPECTED_VERSION\""; then
  echo ""
  echo "ОШИБКА: ожидалась версия $EXPECTED_VERSION"
  (ss -lptn 'sport = :8000' 2>/dev/null || netstat -tlnp 2>/dev/null | grep 8000 || true)
  pm2 logs songforge --lines 40 --nostream || true
  exit 1
fi

publish_landing
ensure_upload_limit

echo ""
echo "=== Готово! v$EXPECTED_VERSION — http://195.19.20.245:8000/ ==="
