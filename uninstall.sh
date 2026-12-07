#!/usr/bin/env bash
set -euo pipefail

USER_SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_NAME="pc-remote.service"

echo "=== Removing PC-Remote Service ==="
systemctl --user stop "$SERVICE_NAME" 2>/dev/null || true
systemctl --user disable "$SERVICE_NAME" 2>/dev/null || true

if [ -f "$USER_SYSTEMD_DIR/$SERVICE_NAME" ]; then
  rm -f "$USER_SYSTEMD_DIR/$SERVICE_NAME"
  systemctl --user daemon-reload
  echo "Stopped and removed $SERVICE_NAME."
else
  echo "Service file not found."
fi
