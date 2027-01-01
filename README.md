# HyprQuickPaper GNOME

A lightweight visual wallpaper selector for GNOME, designed for fast keyboard-driven navigation through large wallpaper collections.

The project provides a standalone GNOME implementation inspired by the workflow and visual approach of [HyprQuickPaper](https://github.com/ilyamiro). It is independently implemented with Rust, GTK 4, and GStreamer for low memory and CPU usage.

## Features

- Fast keyboard-optimized wallpaper navigation
- Selected wallpaper remains highlighted while other wallpapers stay visible
- Supports large wallpaper collections
- Generates and updates thumbnail cache in the background
- Keeps masked cards ready and prefetches full thumbnails for expansion in both directions
- Renders the carousel with GTK GSK snapshots and persistent GdkTexture objects
- Filename search with case- and accent-insensitive matching
- Visual color filtering
- Mouse selection and navigation
- GNOME keyboard shortcut integration
- Applies static wallpapers through GNOME's desktop background settings
- Applies animated video wallpapers through a built-in native Wayland/GStreamer player

## Animated Wallpapers

HyprQuickPaper allows static and animated wallpapers to be selected from the same carousel. By default, videos are read from the same directory as static wallpapers, and a separate video directory can optionally be configured during installation (or via `video_path` in `config.json`).

When a video is selected, the built-in player (`hyprquickpaper-player`) plays it natively on GNOME Wayland using GStreamer with hardware-accelerated decoding when available. Playback pauses automatically when the desktop is covered by a maximized or fullscreen window or when the session is locked, and the last active video wallpaper is restored on login.

Opening the GNOME Activities overview pauses playback and shows a still frame from the current video on every workspace. Closing the overview preserves a manual pause.

When a static image is selected, video playback is stopped and the selected image is applied as the GNOME wallpaper.

#### Memory usage (native player vs. Hidamari)

Approximate proportional RAM usage (PSS) during hardware-decoded H.264 playback on Wayland:

| Resolution | Native player | Hidamari (server + player) |
| ---------- | ------------- | -------------------------- |
| 1080p      | ~38 MB        | ~285 MB                    |
| 1440p      | ~41 MB        | ~300 MB                    |
| 4K         | ~45 MB        | ~335 MB                    |

### GNOME Shell 51 extension

HyprQuickPaper Fade integrates the native Wayland video player into the GNOME desktop layer, hides the picker from docks and window lists (while keeping the keyboard shortcut working), and handles smooth transitions between static and animated wallpapers.

It also optimizes loading of large JPEG and PNG backgrounds on single-monitor setups by reusing cached decoded images under `$XDG_CACHE_HOME/hyprquickpaper/backgrounds`. You can remove that cache directory at any time without affecting your originals or thumbnails.

The extension is installed by default by `make install` (or individually with `make install-extension`). Sign out and back in after installing or updating the extension, then run:

```sh
gnome-extensions enable hyprquickpaper-fade@hugo-sants.github.com
```

## Screenshots

### Wallpaper Selector

![Wallpaper selector](assets/demo.png)

### Search

![Search](assets/search.png)

### Color Filter

![Color filter](assets/color-filter.png)

### Settings Panel

![Settings panel](assets/settings-panel.png)

## Requirements

- Rust toolchain (`cargo` and `rustc`)
- GTK 4.14 or newer
- GLib / GIO and GdkPixbuf
- GStreamer 1.24 or newer (`base`, `good`, `bad`, and `gtk4` plugins)
- `ffmpeg` / `ffprobe`
- GNOME `gsettings` and `gnome-extensions`

#### Fedora

```bash
sudo dnf install \
    rust \
    cargo \
    gcc \
    pkgconf-pkg-config \
    gtk4-devel \
    gstreamer1-devel \
    gstreamer1-plugins-base \
    gstreamer1-plugins-good \
    gstreamer1-plugins-bad-free \
    gstreamer1-plugin-gtk4 \
    ffmpeg-free
```

#### Ubuntu / Debian

```bash
sudo apt update
sudo apt install \
    cargo \
    pkg-config \
    build-essential \
    libgtk-4-dev \
    libgstreamer1.0-dev \
    libgstreamer-plugins-base1.0-dev \
    gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-bad \
    gstreamer1.0-gtk4 \
    gstreamer1.0-vaapi \
    ffmpeg \
    libglib2.0-bin
```

#### Arch Linux

```bash
sudo pacman -S \
    rust \
    pkgconf \
    gtk4 \
    gstreamer \
    gst-plugins-base \
    gst-plugins-good \
    gst-plugins-bad \
    gst-plugin-gtk \
    ffmpeg \
    glib2
```

Other distributions may require equivalent GTK 4, GStreamer, FFmpeg, and Rust development packages.

## Installation

Clone the repository and run the installer:

```bash
git clone https://github.com/hugo-sants/hyprquickpaper-gnome.git
cd hyprquickpaper-gnome
make install
```

The binaries and configuration are installed to:

```text
~/.local/share/hyprquickpaper-gnome
```

The GNOME Shell extension is also installed by default to:

```text
~/.local/share/gnome-shell/extensions/hyprquickpaper-fade@hugo-sants.github.com
```

During installation, you will be asked for:

- Wallpaper directory (defaults to `Pictures/Wallpapers`)
- Video wallpaper directory (defaults to the same directory as static wallpapers)
- GNOME keyboard shortcut (defaults to `<Super>w` / `Super+W`)

GNOME accelerator syntax can be used for the shortcut, for example `<Super>w` or `<Super><Alt>w`. The installer preserves existing custom shortcuts and points the shortcut to the installed binary rather than the source directory.

After installing or updating, sign out and back in, then enable the extension:

```bash
gnome-extensions enable hyprquickpaper-fade@hugo-sants.github.com
```

## GNOME Keyboard Shortcut

After installation, the shortcut can be changed from:

*Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → HyprQuickPaper GNOME*

#### Keyboard and Mouse Controls

| Action                | Default                 |
| --------------------- | ----------------------- |
| Next                  | `J` / `Right Arrow` |
| Previous              | `K` / `Left Arrow`  |
| Jump forward          | `D`                   |
| Jump backward         | `U`                   |
| Apply                 | `Enter` / `Space`   |
| Exit                  | `Esc`                 |
| Mouse selection       | Click wallpaper         |
| Horizontal navigation | Mouse wheel             |
| Horizontal scrolling  | Left mouse drag         |

#### Search

The search interface allows wallpapers to be filtered by filename.

Search results remain active until the Back button is used.

| Action             | Default                 |
| ------------------ | ----------------------- |
| Next               | `J` / `Right Arrow` |
| Previous           | `K` / `Left Arrow`  |
| Jump forward       | `D`                   |
| Jump backward      | `U`                   |
| Apply              | `Enter` / `Space`   |
| Leave search field | `Esc`                 |
| Close search       | Back button             |

Pressing `Esc` leaves the search field while keeping the current results visible.

The Back button closes the search and restores the filter interface.

## Color Filter

The color filter provides a visual way to narrow the wallpaper collection.

Only color groups that actually exist in the current wallpaper collection are displayed.

## Uninstallation

To remove the installed application:

```bash
make uninstall
```

This removes the installed binaries and GNOME shortcut from `~/.local/share/hyprquickpaper-gnome`. Preferences, thumbnails, and wallpaper files are not removed.

The GNOME Shell extension is not removed automatically by `make uninstall`. Remove it manually in GNOME Extensions settings or with:

```bash
make uninstall-extension
```
