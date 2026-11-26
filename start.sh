#!/usr/bin/env bash
# Запуск Meta Inbox у фоні: uvicorn. Ngrok вимкнено за замовчуванням (на VPS уже є проксі).
# Локально з тунелем: WITH_NGROK=1 ./start.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

mkdir -p "$ROOT/logs" "$ROOT/data"
PID_DIR="$ROOT/logs"
APP_PID="$PID_DIR/app.pid"
NGROK_PID="$PID_DIR/ngrok.pid"
APP_LOG="$PID_DIR/app.log"
NGROK_LOG="$PID_DIR/ngrok.log"
PORT="${PORT:-8000}"
WITH_NGROK="${WITH_NGROK:-0}"

pick_python() {
  local candidates=()
  # Явно: PYTHON=/path/to/python ./start.sh
  [[ -n "${PYTHON:-}" ]] && candidates+=("$PYTHON")
  # Типові venv на сервері (у тебе — myenv)
  for venv in myenv .venv venv env; do
    [[ -x "$ROOT/$venv/bin/python" ]] && candidates+=("$ROOT/$venv/bin/python")
    [[ -x "$ROOT/$venv/bin/python3" ]] && candidates+=("$ROOT/$venv/bin/python3")
  done
  [[ -x /usr/local/bin/python3 ]] && candidates+=(/usr/local/bin/python3)
  command -v python3 >/dev/null 2>&1 && candidates+=("$(command -v python3)")
  command -v python >/dev/null 2>&1 && candidates+=("$(command -v python)")
  local py
  for py in "${candidates[@]}"; do
    if [[ -x "$py" || -n "$(command -v "$py" 2>/dev/null)" ]] && \
       "$py" -c "import uvicorn, fastapi" 2>/dev/null; then
      echo "$py"
      return 0
    fi
  done
  # fallback: перший існуючий, навіть без залежностей (перевірка нижче)
  for py in "${candidates[@]}"; do
    [[ -x "$py" || -n "$(command -v "$py" 2>/dev/null)" ]] && { echo "$py"; return 0; }
  done
  return 1
}

is_running() {
  local pid_file="$1"
  [[ -f "$pid_file" ]] || return 1
  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null
}

stop_pid_file() {
  local pid_file="$1" name="$2"
  if is_running "$pid_file"; then
    kill "$(cat "$pid_file")" 2>/dev/null || true
    sleep 0.4
    if is_running "$pid_file"; then
      kill -9 "$(cat "$pid_file")" 2>/dev/null || true
    fi
    echo "Зупинено $name (pid $(cat "$pid_file"))."
  fi
  rm -f "$pid_file"
}

if [[ "${1:-}" == "stop" ]]; then
  stop_pid_file "$APP_PID" "app"
  stop_pid_file "$NGROK_PID" "ngrok"
  exit 0
fi

if [[ "${1:-}" == "status" ]]; then
  if is_running "$APP_PID"; then
    echo "app: running (pid $(cat "$APP_PID")) http://127.0.0.1:$PORT"
  else
    echo "app: stopped"
  fi
  if is_running "$NGROK_PID"; then
    url="$(curl -sS http://127.0.0.1:4040/api/tunnels 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next((t.get("public_url","") for t in d.get("tunnels",[]) if str(t.get("public_url","")).startswith("https")), "") or "")' 2>/dev/null || true)"
    echo "ngrok: running (pid $(cat "$NGROK_PID")) ${url:-}"
  else
    echo "ngrok: stopped"
  fi
  exit 0
fi

if [[ ! -f "$ROOT/.env" ]]; then
  echo "Немає .env — скопіюй .env.example і заповни ключі." >&2
  exit 1
fi

PY="$(pick_python)"
if ! "$PY" -c "import uvicorn, fastapi" 2>/dev/null; then
  echo "Немає залежностей. Зроби: $PY -m pip install -r requirements.txt" >&2
  exit 1
fi

# якщо порт зайнятий чужим процесом — зупиняємо лише наш попередній PID
if is_running "$APP_PID"; then
  echo "App уже запущений (pid $(cat "$APP_PID"))."
else
  if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Порт $PORT уже зайнятий. Звільни його або задай PORT=...." >&2
    exit 1
  fi
  # Без --reload: на проді WAL SQLite інакше тригерить безкінечні рестарти.
  nohup "$PY" -m uvicorn main:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips='*' >>"$APP_LOG" 2>&1 &
  echo $! >"$APP_PID"
  sleep 0.8
  if ! is_running "$APP_PID"; then
    echo "Не вдалось стартувати app. Дивись $APP_LOG" >&2
    exit 1
  fi
  echo "App: http://127.0.0.1:$PORT  (pid $(cat "$APP_PID"), log $APP_LOG)"
fi

if [[ "$WITH_NGROK" == "1" ]] && command -v ngrok >/dev/null 2>&1; then
  if is_running "$NGROK_PID"; then
    echo "Ngrok уже запущений (pid $(cat "$NGROK_PID"))."
  else
    nohup ngrok http "$PORT" --log=stdout >>"$NGROK_LOG" 2>&1 &
    echo $! >"$NGROK_PID"
    sleep 1.2
    url="$(curl -sS http://127.0.0.1:4040/api/tunnels 2>/dev/null | "$PY" -c 'import sys,json; d=json.load(sys.stdin); print(next((t.get("public_url","") for t in d.get("tunnels",[]) if str(t.get("public_url","")).startswith("https")), "") or "")' 2>/dev/null || true)"
    if [[ -n "${url:-}" ]]; then
      echo "Ngrok: $url/webhook  (pid $(cat "$NGROK_PID"), log $NGROK_LOG)"
    else
      echo "Ngrok стартує… (pid $(cat "$NGROK_PID"), log $NGROK_LOG)"
    fi
  fi
elif [[ "$WITH_NGROK" == "1" ]]; then
  echo "ngrok не знайдено в PATH — app працює лише локально."
fi

echo "Команди: ./start.sh status | ./start.sh stop"
