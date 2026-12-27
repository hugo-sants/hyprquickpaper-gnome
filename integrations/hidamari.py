import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib


APP_ID = "io.github.jeffshee.Hidamari"
BUS_NAME = f"{APP_ID}.server"
PLAYER_BUS_NAME = f"{APP_ID}.player"
PLAYER_OBJECT_PATH = "/io/github/jeffshee/Hidamari/player"
PLAYER_INTERFACE = "io.github.jeffshee.hidamari.player"
OBJECT_PATH = "/io/github/jeffshee/Hidamari/server"
INTERFACE = "io.github.jeffshee.hidamari.server"


# Hidamari 3.7 uses FFmpeg's automatic frame threading for a single still.
# Scope the override to its private Flatpak /tmp and this exact invocation.
_FLATPAK_BACKGROUND = r'''
if [ -x /app/bin/ffmpeg ] && dir=$(mktemp -d /tmp/hidamari-still.XXXXXXXX); then
    if cat > "$dir/ffmpeg" <<'EOF'
#!/bin/sh
if [ "$#" = 8 ] && [ "$1" = -y ] && [ "$2" = -ss ] && [ "$4" = -i ] &&
   [ "$6" = -vframes ] && [ "$7" = 1 ]; then
    case "$8" in
        */hidamari/static-??????.png)
            exec /app/bin/ffmpeg -filter_threads 1 -threads 1 "$1" "$2" "$3" "$4" "$5" "$6" "$7" -threads 1 -compression_level 1 "$8" ;;
    esac
fi
exec /app/bin/ffmpeg "$@"
EOF
    then
        if chmod 700 "$dir/ffmpeg"; then
            export PATH="$dir:$PATH"
        fi
    fi
fi
exec hidamari -b
'''


def _flatpak_installed():
    flatpak = shutil.which("flatpak")
    if flatpak is None:
        return False
    # The exported launcher avoids spawning Flatpak for every wallpaper change.
    for folder in GLib.get_system_data_dirs():
        directory = Path(folder)
        if (directory.parts[-3:] == ("flatpak", "exports", "share")
                and (directory / "applications" / f"{APP_ID}.desktop").is_file()):
            return True
    try:
        result = subprocess.run(
            [flatpak, "info", APP_ID], capture_output=True, text=True, timeout=10
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _installation():
    if _flatpak_installed():
        config = Path.home() / ".var" / "app" / APP_ID / "config" / "hidamari" / "config.json"
        return config, ["flatpak", "run", "--command=sh", APP_ID, "-c", _FLATPAK_BACKGROUND]

    native_config = Path(
        os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    ) / "hidamari" / "config.json"
    executable = shutil.which("hidamari")
    if executable:
        return native_config, [executable, "-b"]

    raise RuntimeError("Hidamari Flatpak or native installation was not found.")


def _session_bus():
    return Gio.bus_get_sync(Gio.BusType.SESSION, None)


def _name_has_owner(connection, bus_name):
    result = connection.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        GLib.Variant("(s)", (bus_name,)),
        GLib.VariantType.new("(b)"),
        Gio.DBusCallFlags.NONE,
        3000,
        None,
    )
    return result.unpack()[0]


def _server_running(connection):
    return _name_has_owner(connection, BUS_NAME)


def _wait_for_server(connection, process=None, timeout=20):
    if _server_running(connection):
        return
    context = GLib.MainContext.new()
    loop = GLib.MainLoop.new(context, False)
    deadline = time.monotonic() + timeout
    outcome = {"ready": False, "error": None}

    def changed(_connection, _sender, _path, _interface, _signal, parameters, *_data):
        name, _old, new = parameters.unpack()
        if name == BUS_NAME and new:
            outcome["ready"] = True
            loop.quit()

    def check_process():
        if process is not None and process.poll() not in (None, 0):
            outcome["error"] = RuntimeError(f"Hidamari exited during startup (status {process.returncode}).")
            loop.quit()
            return GLib.SOURCE_REMOVE
        if time.monotonic() >= deadline:
            outcome["error"] = TimeoutError("Hidamari D-Bus server did not become available.")
            loop.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    context.push_thread_default()
    subscription = None
    timer = None
    try:
        subscription = connection.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", BUS_NAME, Gio.DBusSignalFlags.NONE, changed, None,
        )
        # Close the race between the initial check and signal subscription.
        if _server_running(connection):
            return
        timer = GLib.timeout_source_new(200 if process is not None else max(1, int(timeout * 1000)))
        timer.set_callback(lambda *_args: check_process())
        timer.attach(context)
        loop.run()
        if outcome["error"] is not None:
            raise outcome["error"]
        if not outcome["ready"] and not _server_running(connection):
            raise TimeoutError("Hidamari D-Bus server did not become available.")
    finally:
        if timer is not None:
            timer.destroy()
        if subscription is not None:
            connection.signal_unsubscribe(subscription)
        context.pop_thread_default()


def _launch(command):
    executable = shutil.which(command[0])
    if executable is None:
        raise RuntimeError(f"Required command not found: {command[0]}")
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _write_config(config_path, config):
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{config_path.name}.", suffix=".tmp", dir=config_path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, indent=3, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary_name, config_path.stat().st_mode)
        except OSError:
            pass
        os.replace(temporary_name, config_path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def save_video_selection(config_path, video_path):
    config_path = Path(config_path)
    video_path = str(Path(video_path).expanduser().resolve())
    if not config_path.is_file():
        raise FileNotFoundError(f"Hidamari configuration not found: {config_path}")

    config = json.loads(config_path.read_text(encoding="utf-8"))
    sources = config.get("data_source")
    if not isinstance(sources, dict):
        raise ValueError("Hidamari config has an invalid data_source mapping.")

    monitor_names = [name for name in sources if name != "Default"]
    changed = config.get("mode") != "MODE_VIDEO" or sources.get("Default") != video_path or any(
        sources[name] != video_path for name in monitor_names
    )
    for name in monitor_names:
        sources[name] = video_path
    sources["Default"] = video_path
    config["mode"] = "MODE_VIDEO"
    if changed:
        _write_config(config_path, config)
    return monitor_names[0] if monitor_names else "Default"


def _server_marker(connection):
    guid = connection.get_guid()
    if not guid or not Gio.dbus_is_guid(guid):
        return None
    return Path(GLib.get_user_runtime_dir()) / f"hyprquickpaper-hidamari-{guid}"


def _server_owner(connection):
    try:
        owner, = connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "GetNameOwner", GLib.Variant("(s)", (BUS_NAME,)), GLib.VariantType.new("(s)"),
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()
        return owner
    except GLib.Error:
        return None


def _owns_server(connection, owner, process):
    # The Flatpak bus proxy and native server share the session created by _launch.
    try:
        pid, = connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "GetConnectionUnixProcessID", GLib.Variant("(s)", (owner,)), GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()
        return process.poll() is None and os.getsid(pid) == process.pid
    except (GLib.Error, OSError):
        return False


def _start_server(connection, command):
    process = _launch(command)
    _wait_for_server(connection, process)
    owner = _server_owner(connection)
    marker = _server_marker(connection)
    if owner and marker and _owns_server(connection, owner, process):
        try:
            _write_config(marker, owner)
        except OSError:
            pass


def _stop_owned_server(connection):
    marker = _server_marker(connection)
    if not marker or not marker.is_file():
        return False
    try:
        owner = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if (not isinstance(owner, str) or not Gio.dbus_is_unique_name(owner)
            or owner != _server_owner(connection) or _name_has_owner(connection, f"{APP_ID}.gui")):
        return False

    # The server stops its own player and restores the background before returning.
    try:
        connection.call_sync(
            owner, OBJECT_PATH, INTERFACE, "quit", GLib.Variant("()", ()), None,
            Gio.DBusCallFlags.NO_AUTO_START, 10000, None,
        )
    except GLib.Error:
        if _name_has_owner(connection, owner):
            raise
    try:
        if json.loads(marker.read_text(encoding="utf-8")) == owner:
            marker.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    return True


def deactivate_hidamari():
    """Stop the active Hidamari player before applying a static GNOME wallpaper."""
    try:
        config_path, _launch_command = _installation()
    except RuntimeError:
        return False

    headless = False
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
        headless = config.get("is_show_systray") is False and config.get("mode") in ("MODE_VIDEO", "MODE_NULL")
        if config.get("mode") != "MODE_NULL":
            config["mode"] = "MODE_NULL"
            _write_config(config_path, config)

    connection = _session_bus()
    if headless and _stop_owned_server(connection):
        return True
    if _name_has_owner(connection, PLAYER_BUS_NAME):
        connection.call_sync(
            PLAYER_BUS_NAME,
            PLAYER_OBJECT_PATH,
            PLAYER_INTERFACE,
            "quit_player",
            GLib.Variant("()", ()),
            None,
            Gio.DBusCallFlags.NONE,
            10000,
            None,
        )
    return True


def _call_video(connection, video_path, monitor):
    connection.call_sync(
        BUS_NAME,
        OBJECT_PATH,
        INTERFACE,
        "video",
        GLib.Variant("(ss)", (str(video_path), monitor)),
        None,
        Gio.DBusCallFlags.NONE,
        15000,
        None,
    )


def _video_fade(connection, active):
    try:
        connection.emit_signal(
            "org.gnome.Shell", "/wallpaper/picker", "wallpaper.picker", "VideoFade",
            GLib.Variant("(b)", (active,)),
        )
    except GLib.Error:
        pass


def apply_video_wallpaper(video_path):
    video_path = Path(video_path).expanduser().resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"Video wallpaper not found: {video_path}")

    config_path, launch_command = _installation()
    connection = _session_bus()
    running = _server_running(connection)

    if not running and not config_path.is_file():
        _start_server(connection, launch_command)
        running = True

    monitor = save_video_selection(config_path, video_path)

    _video_fade(connection, True)
    try:
        if running:
            _call_video(connection, video_path, monitor)
        else:
            _start_server(connection, launch_command)
    except Exception:
        _video_fade(connection, False)
        raise

    return True
