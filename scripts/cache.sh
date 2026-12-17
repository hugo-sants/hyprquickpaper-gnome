#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${1:-}"

if [[ -z "$APP_DIR" || ! -f "$APP_DIR/config.json" ]]; then
    echo "Usage: $0 /path/to/hyprquickpaper-gnome" >&2
    exit 1
fi

cd "$APP_DIR"
exec python3 -m cache.manager "$APP_DIR"
