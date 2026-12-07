#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$PROJECT_DIR/.venv"
USER_SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_NAME="pc-remote.service"

echo "=== PC-Remote Setup ==="
echo "Project directory: $PROJECT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is not installed."
  exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "Creating Python virtual environment (.venv)..."
  python3 -m venv "$VENV_DIR"
fi

echo "Installing Python dependencies..."
"$VENV_DIR/bin/pip" install --upgrade pip -q
"$VENV_DIR/bin/pip" install -r "$PROJECT_DIR/requirements.txt"

if [ ! -f "$PROJECT_DIR/config.json" ] || grep -q "YOUR_TELEGRAM_BOT_TOKEN_HERE" "$PROJECT_DIR/config.json"; then
  if [ -t 0 ]; then
    echo ""
    echo "Launching First-Run Setup Wizard..."
    "$VENV_DIR/bin/python" "$PROJECT_DIR/main.py" --setup-only --config "$PROJECT_DIR/config.json"
  elif [ ! -f "$PROJECT_DIR/config.json" ]; then
    cp "$PROJECT_DIR/config.example.json" "$PROJECT_DIR/config.json"
    echo "Created config.json from config.example.json."
    echo "Run '$VENV_DIR/bin/python $PROJECT_DIR/main.py --setup-only' interactively to configure it."
  fi
fi

mkdir -p "$USER_SYSTEMD_DIR"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
  "$PROJECT_DIR/systemd/pc-remote-user.service.template" \
  > "$USER_SYSTEMD_DIR/$SERVICE_NAME"

systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
echo "Installed and enabled systemd user service: $SERVICE_NAME"

if command -v loginctl >/dev/null 2>&1; then
  LINGER_STATE="$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo "no")"
  if [ "$LINGER_STATE" != "yes" ]; then
    echo ""
    echo "Tip: To start the bot automatically at system boot (even before GUI login), run once:"
    echo "  sudo loginctl enable-linger $USER"
  fi
fi

if grep -q "YOUR_TELEGRAM_BOT_TOKEN_HERE" "$PROJECT_DIR/config.json"; then
  echo ""
  echo "Bot token is not configured yet in config.json."
  echo "After editing config.json, start the service with:"
  echo "  systemctl --user start $SERVICE_NAME"
else
  systemctl --user restart "$SERVICE_NAME"
  echo "Service started!"
  systemctl --user status "$SERVICE_NAME" --no-pager -n 8 || true
fi
