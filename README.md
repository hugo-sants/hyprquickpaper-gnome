# HyprQuickPaper GNOME

A lightweight visual wallpaper selector for GNOME, designed for fast keyboard-driven navigation through large wallpaper collections.

The project provides a standalone GNOME implementation inspired by the workflow and visual approach of [HyprQuickPaper](https://github.com/ilyamiro). It is independently implemented with Python, GTK 4, and PyGObject.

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
- Applies animated video wallpapers through Hidamari integration

## Animated Wallpapers with Hidamari

HyprQuickPaper allows static and animated wallpapers to be selected from the same carousel. Videos are read from the `Hidamari` folder inside the user's Videos directory.

When a video is selected, Hidamari applies it as an animated wallpaper across all monitors. When a static image is selected, Hidamari's playback is stopped and the selected image is applied as the GNOME wallpaper. Hidamari must be installed to use animated wallpapers.

### Optional wallpaper fade on GNOME Shell 51

For static images, the extension waits for GNOME to paint the selected background before fading out the old one over 280 ms. For videos, it keeps the previous background visible while Hidamari starts and fades it out over 360 ms. Both transitions reuse the existing background or video texture and respect the system animation setting.

For large local RGB JPEG and PNG files in Zoom mode on a single 1× display, the extension can build the mipmap level Mutter uses for that screen in small strips. A short-lived GJS helper decodes with Glycin and exits after sending one frame. It never writes an image to disk. This keeps a full-resolution upload out of the Shell and leaves the wallpaper URI, original files and thumbnails intact. Other formats, unsupported configurations and helper failures use the standard Shell loader.

During quick switches the extension can reuse up to 32 MiB of recent mipmap data. It drops temporary buffers and old cache entries after a pause. This budget only covers retained wallpaper textures in the extension. The active desktop, decoder, graphics driver and Hidamari also use memory.

When you return to an image, the extension allows ten seconds to switch back to video before it asks an idle Hidamari server started by this picker to quit. An open control panel, an enabled tray icon or active playback keeps the server running. The next video after shutdown requires a fresh start.

Without the extension, GNOME handles image transitions and Hidamari handles video playback.

From the project directory, install the extension for your user.

```sh
dest="$HOME/.local/share/gnome-shell/extensions/hyprquickpaper-fade@hugo-sants.github.com"
mkdir -p "$dest"
install -m 644 extension/metadata.json extension/extension.js extension/texture.js extension/decode.js "$dest/"
```

Sign out and back in after installing or updating the extension. Then run `gnome-extensions enable hyprquickpaper-fade@hugo-sants.github.com`. To remove only the fade, run `gnome-extensions uninstall hyprquickpaper-fade@hugo-sants.github.com`.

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

This removes the installed application from:

```text
~/.local/share/hyprquickpaper-gnome
```

Wallpaper files themselves are not removed.
