#!/usr/bin/env bash
set -euo pipefail

dir=${XDG_DATA_HOME:-"$HOME/.local/share"}/hyprquickpaper-gnome
if [[ -x "$dir/hyprquickpaper" ]]; then
    "$dir/hyprquickpaper" --remove-shortcut
fi
if [[ -x "$dir/hyprquickpaper-player" ]]; then
    "$dir/hyprquickpaper-player" stop 2>/dev/null || true
fi
rm -f -- "$dir/hyprquickpaper" "$dir/hyprquickpaper-player"
printf 'Kept preferences, thumbnails and wallpapers. Remove the GNOME Shell extension in Extensions or with make uninstall-extension.\n'
