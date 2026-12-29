#!/usr/bin/env bash
set -euo pipefail

uuid=hyprquickpaper-fade@hugo-sants.github.com
dir=${XDG_DATA_HOME:-"$HOME/.local/share"}/gnome-shell/extensions/$uuid
case ${1:-} in
    install)
        mkdir -p "$dir"
        rm -f "$dir/wayland.js"
        install -m 644 extension/*.js extension/metadata.json "$dir/"
        printf 'Extension installed in %s\n' "$dir"
        printf 'Sign out and back in, then run: gnome-extensions enable %s\n' "$uuid"
        ;;
    uninstall)
        gnome-extensions uninstall "$uuid"
        ;;
    *) exit 2 ;;
esac
