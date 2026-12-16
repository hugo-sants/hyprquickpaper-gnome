# HyprQuickPaper GNOME

A lightweight visual wallpaper selector for GNOME, designed for fast keyboard-driven navigation through large wallpaper collections.

The project provides a standalone GNOME implementation inspired by the workflow and visual approach of [HyprQuickPaper](https://github.com/ilyamiro). It is independently implemented with Python, GTK 4, and PyGObject.

## Features

- Fast keyboard-optimized wallpaper navigation
- Selected wallpaper remains highlighted while other wallpapers stay visible
- Supports large wallpaper collections
- Generates and updates thumbnail cache in the background
- Loads only the thumbnails needed by the visible carousel
- Renders the carousel with GTK GSK snapshots and persistent GdkTexture objects
- Filename search with case- and accent-insensitive matching
- Visual color filtering
- Mouse selection and navigation
- GNOME keyboard shortcut integration
- Applies the selected wallpaper through GNOME's desktop background settings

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

- Python 3
- GTK 4.14 or newer
- PyGObject
- Pycairo
- GdkPixbuf
- GNOME `gsettings`

#### Fedora

```bash
sudo dnf install \
    gtk4 \
    python3-gobject \
    python3-cairo \
    glib2 \
    gdk-pixbuf2
```

#### Ubuntu / Debian

```bash
sudo apt update
sudo apt install \
    python3 \
    python3-gi \
    python3-cairo \
    python3-gi-cairo \
    gir1.2-gtk-4.0 \
    libglib2.0-bin \
    gir1.2-gdkpixbuf-2.0
```

#### Arch Linux

```bash
sudo pacman -S \
    gtk4 \
    python-gobject \
    python-cairo \
    glib2 \
    gdk-pixbuf2
```

Other distributions may require equivalent packages, including GdkPixbuf and GTK 4 introspection data.

## Installation

Clone the repository and run the installer:

```bash
git clone https://github.com/hugo-sants/hyprquickpaper-gnome.git
cd hyprquickpaper-gnome
make install
```

The application is installed to:

```text
~/.local/share/hyprquickpaper-gnome
```

The installer asks where your wallpapers are stored and which GNOME keyboard shortcut should open the selector.

The default shortcut is:

```text
Super+W
```

GNOME accelerator syntax can also be used, for example:

```text
<Super>w
<Super><Alt>w
```

The installer preserves existing custom shortcuts.

The shortcut created by the installer points to the installed application rather than the source directory.

## GNOME Keyboard Shortcut

After installation, the shortcut can be changed from:

*Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → HyprQuickPaper GNOME*

#### Keyboard and Mouse Controls

| Action | Default |
| --- | --- |
| Next | `J` / `Right Arrow` |
| Previous | `K` / `Left Arrow` |
| Jump forward | `D` |
| Jump backward | `U` |
| Apply | `Enter` / `Space` |
| Exit | `Esc` |
| Mouse selection | Click wallpaper |
| Horizontal navigation | Mouse wheel |
| Horizontal scrolling | Left mouse drag |

#### Search

The search interface allows wallpapers to be filtered by filename.

Search results remain active until the Back button is used.

| Action | Default |
| --- | --- |
| Next | `J` / `Right Arrow` |
| Previous | `K` / `Left Arrow` |
| Jump forward | `D` |
| Jump backward | `U` |
| Apply | `Enter` / `Space` |
| Leave search field | `Esc` |
| Close search | Back button |

Pressing `Esc` leaves the search field while keeping the current results visible.

The Back button closes the search and restores the filter interface.

## Performance Architecture

The carousel is rendered through a custom GTK widget using GtkSnapshot and GSK. Wallpaper thumbnails are loaded as immutable GdkTexture objects on a bounded worker pool, retained in an LRU cache, and reused across animation frames. Static, unselected-card parallelogram masks are pre-rendered into reusable textures; only cards whose dimensions are actively changing require a dynamic GSK path clip. The selected GTK renderer composes the scene. The application does not force a renderer, allowing GTK to select the default available backend or letting the user compare supported backends with the GSK_RENDERER environment variable.

Texture decoding, static-mask generation, and file I/O run outside the GTK main thread. GTK widget updates and snapshot creation remain on the main thread. The combined texture cache is bounded by both image count and an estimated 80 MiB pixel budget. Thumbnail generation and dominant-color metadata updates continue to run in a separate background process.

Animation follows the display frame clock by default. Set max_fps in config.json to a positive value only when an explicit frame-rate cap is desired; 0 follows the display refresh rate.

## Color Filter

The color filter provides a visual way to narrow the wallpaper collection.

Only color groups that actually exist in the current wallpaper collection are displayed.

## Uninstallation

To remove the installed application:

```bash
make uninstall
```

This removes the installed application from:

```text
~/.local/share/hyprquickpaper-gnome
```

Wallpaper files themselves are not removed.