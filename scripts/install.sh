#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"

INSTALL_DIR="$HOME/.local/share/hyprquickpaper-gnome"
CONFIG_EXAMPLE="$PROJECT_DIR/config.example.json"
CONFIG_FILE="$INSTALL_DIR/config.json"
CACHE_DIR="$HOME/.cache/hyprquickpaper/thumbs"

if [[ ! -f "$CONFIG_EXAMPLE" ]]; then
    echo "Missing config.example.json." >&2
    exit 1
fi

detect_default_wallpaper_dir() {
    if [[ -d "$HOME/Pictures/Wallpapers" ]]; then
        printf '%s\n' "$HOME/Pictures/Wallpapers"
    elif [[ -d "$HOME/Imagens/Wallpapers" ]]; then
        printf '%s\n' "$HOME/Imagens/Wallpapers"
    elif [[ -d "$HOME/Pictures" ]]; then
        printf '%s\n' "$HOME/Pictures/Wallpapers"
    elif [[ -d "$HOME/Imagens" ]]; then
        printf '%s\n' "$HOME/Imagens/Wallpapers"
    else
        printf '%s\n' "$HOME/Pictures/Wallpapers"
    fi
}

default_wallpaper_dir="$(detect_default_wallpaper_dir)"

echo "HyprQuickPaper GNOME installation"
echo
echo "Enter the directory that contains your wallpapers."
echo "Press Enter to use the default: $default_wallpaper_dir"
echo

read -r -p "Wallpaper directory [$default_wallpaper_dir]: " wallpaper_dir
if [[ -z "$wallpaper_dir" ]]; then
    wallpaper_dir="$default_wallpaper_dir"
fi

if [[ "$wallpaper_dir" == "~/"* ]]; then
    wallpaper_dir="$HOME/$(printf '%s' "$wallpaper_dir" | cut -c3-)"
elif [[ "$wallpaper_dir" != /* ]]; then
    wallpaper_dir="$PROJECT_DIR/$wallpaper_dir"
fi

wallpaper_dir="$(realpath -m "$wallpaper_dir")"

mkdir -p "$INSTALL_DIR"
mkdir -p "$wallpaper_dir" "$CACHE_DIR"

cp "$PROJECT_DIR/app.py" "$INSTALL_DIR/"
cp "$PROJECT_DIR/config.example.json" "$INSTALL_DIR/"
cp -r "$PROJECT_DIR/scripts" "$INSTALL_DIR/"
cp -r "$PROJECT_DIR/cache" "$INSTALL_DIR/"
cp -r "$PROJECT_DIR/wallpaper" "$INSTALL_DIR/"
cp -r "$PROJECT_DIR/ui" "$INSTALL_DIR/"

CONFIG_EXAMPLE="$INSTALL_DIR/config.example.json"

# Fill missing values from project defaults while preserving installed preferences.
python3 - "$CONFIG_EXAMPLE" "$CONFIG_FILE" "$wallpaper_dir" "$CACHE_DIR" "$PROJECT_DIR/config.json" <<'PY'
import json
import sys
from pathlib import Path

example, output, wallpaper_dir, cache_dir, project_config = sys.argv[1:]
config = json.loads(Path(example).read_text(encoding="utf-8"))

project_config = Path(project_config)
if project_config.exists():
    config.update(json.loads(project_config.read_text(encoding="utf-8")))

output = Path(output)
if output.exists():
    config.update(json.loads(output.read_text(encoding="utf-8")))

config["wallpaper_path"] = str(Path(wallpaper_dir).expanduser().resolve())
config["cache_path"] = str(Path(cache_dir).expanduser().resolve())
output.write_text(json.dumps(config, indent=4) + "\n", encoding="utf-8")
PY

chmod +x "$INSTALL_DIR/app.py"

echo "Preparing wallpaper thumbnails..."
bash "$INSTALL_DIR/scripts/cache.sh" "$INSTALL_DIR"

# Reuse the existing HyprQuickPaper shortcut and remove duplicate registrations.
default_shortcut="<Super>w"

echo
echo "Choose the GNOME shortcut that should open HyprQuickPaper GNOME."
echo "Use GNOME accelerator syntax, for example: <Super>w or <Super><Alt>w"

read -r -p "Shortcut [$default_shortcut]: " wallpaper_shortcut
if [[ -z "$wallpaper_shortcut" ]]; then
    wallpaper_shortcut="$default_shortcut"
fi

script_path="$INSTALL_DIR/app.py"
command="env GSK_RENDERER=cairo $script_path"
base="/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
existing="$(gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings)"
new_keybindings_value="["
separator=""
shortcut_path=""

while IFS= read -r path; do
    [[ -z "$path" ]] && continue
    key="org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$path"
    name="$(gsettings get "$key" name 2>/dev/null || true)"
    configured_command="$(gsettings get "$key" command 2>/dev/null || true)"

    if [[ "$name" == "'HyprQuickPaper GNOME'" || "$configured_command" == *"$INSTALL_DIR/app.py"* ]]; then
        shortcut_path="$path"
    else
        new_keybindings_value+="$separator'$path'"
        separator=", "
    fi
done < <(grep -oE "'/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom[0-9]+/'" <<< "$existing" | tr -d "'")

if [[ -z "$shortcut_path" ]]; then
    index=0
    while [[ "$existing" == *"custom$index/"* ]]; do
        index=$((index + 1))
    done
    shortcut_path="$base"custom"$index/"
fi

new_keybindings_value+="$separator'$shortcut_path']"
gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "$new_keybindings_value"

key="org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$shortcut_path"
gsettings set "$key" name "HyprQuickPaper GNOME"
gsettings set "$key" command "$command"
gsettings set "$key" binding "$wallpaper_shortcut"

echo "GNOME shortcut configured: $wallpaper_shortcut"
echo
echo "Installation complete."
echo "Installation directory: $INSTALL_DIR"
echo "Wallpaper directory:    $wallpaper_dir"
echo "Cache directory:        $CACHE_DIR"
echo "GNOME shortcut:         $wallpaper_shortcut"
echo
echo "Test the selector using the configured shortcut:"
echo "  $wallpaper_shortcut"
echo
echo "Or run it directly:"
echo "  GSK_RENDERER=cairo $INSTALL_DIR/app.py"
echo
echo "Or, explicitly on Wayland:"
echo "  GDK_BACKEND=wayland GSK_RENDERER=cairo $INSTALL_DIR/app.py"
