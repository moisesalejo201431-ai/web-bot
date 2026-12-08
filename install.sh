#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/root/bot_controller"
cd "$APP_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  apt-get update -y && apt-get install -y python3 python3-pip python3-venv
fi

if [ ! -d "$APP_DIR/venv" ]; then
  python3 -m venv "$APP_DIR/venv"
fi

"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

if command -v ufw >/dev/null 2>&1; then
  ufw allow 8000/tcp >/dev/null 2>&1 || true
fi

pkill -f "uvicorn main:app" >/dev/null 2>&1 || true
sleep 1

nohup "$APP_DIR/venv/bin/uvicorn" main:app --host 0.0.0.0 --port 8000 > "$APP_DIR/api.log" 2>&1 < /dev/null &
sleep 2

curl -fsS http://127.0.0.1:8000/health
echo ""
echo "Backend listo en http://162.35.168.35:8000"
