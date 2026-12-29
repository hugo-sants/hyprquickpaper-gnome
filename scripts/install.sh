#!/usr/bin/env bash
set -euo pipefail

release=${1:?missing release directory}
dir=${XDG_DATA_HOME:-"$HOME/.local/share"}/hyprquickpaper-gnome
mkdir -p "$dir"
if [[ ! -e "$dir/config.json" && -f config.json ]]; then
    install -m 600 config.json "$dir/config.json"
fi

if [[ ! -v HQP_WALLPAPERS && -t 0 ]]; then
    read -r -p 'Wallpaper directory [keep current or use Pictures/Wallpapers]: ' HQP_WALLPAPERS
fi
if [[ -n ${HQP_WALLPAPERS:-} ]]; then
    HQP_WALLPAPERS=${HQP_WALLPAPERS/#\~\//"$HOME"/}
    export HQP_WALLPAPERS="$(realpath -m -- "$HQP_WALLPAPERS")"
fi
if [[ ! -v HQP_VIDEOS && -t 0 ]]; then
    read -r -p 'Video directory [keep current or same as wallpapers]: ' HQP_VIDEOS
fi
if [[ -n ${HQP_VIDEOS:-} ]]; then
    HQP_VIDEOS=${HQP_VIDEOS/#\~\//"$HOME"/}
    export HQP_VIDEOS="$(realpath -m -- "$HQP_VIDEOS")"
fi
export HYPRQUICKPAPER_CONFIG="$dir/config.json"

for app in hyprquickpaper hyprquickpaper-player; do
    install -m 755 "$release/$app" "$dir/.$app.new"
    mv -fT "$dir/.$app.new" "$dir/$app"
done
"$dir/hyprquickpaper" --init
LIBVA_MESSAGING_LEVEL=0 "$dir/hyprquickpaper-player" --prepare
"$dir/hyprquickpaper" --cache

if [[ ! -v HQP_SHORTCUT && -t 0 ]]; then
    read -r -p 'GNOME shortcut [keep current or use <Super>w]: ' HQP_SHORTCUT
fi
"$dir/hyprquickpaper" --install-shortcut "${HQP_SHORTCUT:-}"
printf 'Installed in %s\n' "$dir"
