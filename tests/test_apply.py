import json
import subprocess
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock, call, patch

import app
from gi.repository import GLib
from integrations import hidamari


class ApplyTests(unittest.TestCase):
    def test_static_wallpaper_is_one_transaction(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Férias #1.jpg"
            path.touch()
            settings = Mock()
            with patch.object(app.Gio.Settings, "new", return_value=settings), \
                    patch.object(app.Gio.Settings, "sync") as sync, \
                    patch.object(app, "deactivate_hidamari") as stop, \
                    patch.object(app.WallpaperPicker, "_static_fade") as fade:
                app.WallpaperPicker.apply_static_wallpaper(path)
            fade.assert_called_once_with(path.as_uri())
            self.assertEqual(settings.method_calls, [
                call.delay(), call.set_string("picture-uri", path.as_uri()),
                call.set_string("picture-uri-dark", path.as_uri()), call.apply(),
            ])
            stop.assert_called_once()
            sync.assert_called_once()

    def test_read_only_setting_preserves_playback(self):
        settings = Mock()
        settings.set_string.side_effect = [True, False]
        with patch.object(app.Gio.Settings, "new", return_value=settings), \
                patch.object(app, "deactivate_hidamari") as stop:
            with self.assertRaises(RuntimeError):
                app.WallpaperPicker.apply_static_wallpaper(Path(__file__))
        settings.revert.assert_called_once()
        settings.apply.assert_not_called()
        stop.assert_not_called()

    def test_failed_static_switch_releases_cover(self):
        path = Path(__file__).resolve()
        with patch.object(app.Gio.Settings, "new") as settings, \
                patch.object(app, "deactivate_hidamari", side_effect=TimeoutError()), \
                patch.object(app.WallpaperPicker, "_static_fade") as fade:
            with self.assertRaises(TimeoutError):
                app.WallpaperPicker.apply_static_wallpaper(path)
        self.assertEqual(fade.call_args_list, [call(path.as_uri()), call("")])
        settings.return_value.apply.assert_not_called()

    def test_static_fade_is_optional(self):
        with patch.object(app.Gio, "bus_get_sync", side_effect=GLib.Error("unavailable")), \
                patch.object(app.Gio.Settings, "new") as settings, \
                patch.object(app.Gio.Settings, "sync"), patch.object(app, "deactivate_hidamari"):
            app.WallpaperPicker.apply_static_wallpaper(Path(__file__))
        settings.return_value.apply.assert_called_once()

    def test_flatpak_export_and_fallback(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(hidamari.shutil, "which", return_value="/usr/bin/flatpak"), \
                patch.object(hidamari.subprocess, "run") as command:
            data = Path(folder) / "flatpak/exports/share"
            apps = data / "applications"
            apps.mkdir(parents=True)
            launcher = apps / f"{hidamari.APP_ID}.desktop"
            with patch.object(GLib, "get_system_data_dirs", return_value=[str(data)]):
                launcher.touch()
                self.assertTrue(hidamari._flatpak_installed())
                command.assert_not_called()
                launcher.unlink()
                command.return_value.returncode = 0
                self.assertTrue(hidamari._flatpak_installed())
                command.assert_called_once()

    def test_flatpak_limits_threads_only_for_hidamari_stills(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, body in (
                ("ffmpeg", 'printf "%s\\n" "$@"'),
                ("hidamari", 'exec ffmpeg -y -ss 00:00:01 -i "$VIDEO" -vframes 1 "$OUTPUT"'),
            ):
                program = folder / name
                program.write_text("#!/bin/sh\n" + body + "\n")
                program.chmod(0o700)
            script = hidamari._FLATPAK_BACKGROUND.replace(
                "/app/bin/ffmpeg", str(folder / "ffmpeg")
            ).replace("/tmp/hidamari-still.", tmp + "/hidamari-still.")
            video = "a video $HOME.mp4"
            for output, optimized in (("/config/hidamari/static-123456.png", True),
                                      ("/other/static-123456.png", False)):
                result = subprocess.run(
                    ["sh", "-c", script], check=True, capture_output=True, text=True,
                    env={"PATH": f"{tmp}:/usr/bin:/bin", "VIDEO": video, "OUTPUT": output},
                )
                args = ["-y", "-ss", "00:00:01", "-i", video, "-vframes", "1"]
                if optimized:
                    args = ["-filter_threads", "1", "-threads", "1", *args,
                            "-threads", "1", "-compression_level", "1"]
                self.assertEqual(result.stdout.splitlines(), [*args, output])

    def test_ownership_is_bound_to_launcher_and_session_bus(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(GLib, "get_user_runtime_dir", return_value=folder), \
                patch.object(hidamari, "_wait_for_server") as wait, \
                patch.object(hidamari, "_launch") as launch, \
                patch.object(hidamari.os, "getsid", return_value=123):
            bus = Mock()
            bus.get_guid.return_value = "a" * 32
            launch.return_value.poll.return_value = None
            for launcher in (456, 123):
                launch.return_value.pid = launcher
                bus.call_sync.side_effect = [
                    GLib.Variant("(s)", (":1.82",)), GLib.Variant("(u)", (456,)),
                ]
                hidamari._start_server(bus, ["hidamari", "-b"])
                wait.assert_called_with(bus, launch.return_value)
                marker = hidamari._server_marker(bus)
                self.assertEqual(marker.exists(), launcher == 123)
            self.assertEqual(json.loads(marker.read_text()), ":1.82")
            bus.get_guid.return_value = "b" * 32
            self.assertFalse(hidamari._stop_owned_server(bus))

    def test_static_switch_only_stops_our_headless_server(self):
        for mode, tray, gui, player, owner, expected in (
            ("MODE_VIDEO", False, False, True, ":1.2", "quit"),
            ("MODE_NULL", False, False, False, ":1.2", "quit"),
            ("MODE_VIDEO", True, False, True, ":1.2", "quit_player"),
            ("MODE_VIDEO", None, False, True, ":1.2", "quit_player"),
            ("MODE_WEBPAGE", False, False, True, ":1.2", "quit_player"),
            ("MODE_VIDEO", False, True, True, ":1.2", "quit_player"),
            ("MODE_VIDEO", False, False, True, ":1.3", "quit_player"),
            ("MODE_VIDEO", False, False, True, None, "quit_player"),
            ("MODE_VIDEO", False, False, False, ":1.3", None),
        ):
            with self.subTest(mode=mode, tray=tray, gui=gui, owner=owner), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps({"mode": mode, "is_show_systray": tray}))
                marker = Path(tmp) / "owner"
                if owner:
                    marker.write_text(json.dumps(owner))
                connection = Mock()
                names = {hidamari.PLAYER_BUS_NAME: player, f"{hidamari.APP_ID}.gui": gui}
                with patch.object(hidamari, "_installation", return_value=(path, [])), \
                        patch.object(hidamari, "_session_bus", return_value=connection), \
                        patch.object(hidamari, "_server_marker", return_value=marker), \
                        patch.object(hidamari, "_server_owner", return_value=":1.2"), \
                        patch.object(hidamari, "_name_has_owner", side_effect=lambda _, name: names[name]):
                    self.assertTrue(hidamari.deactivate_hidamari())
                self.assertEqual(json.loads(path.read_text())["mode"], "MODE_NULL")
                if not expected:
                    connection.call_sync.assert_not_called()
                    continue
                self.assertEqual(connection.call_sync.call_count, 1)
                args = connection.call_sync.call_args.args
                self.assertEqual(args[3], expected)
                if expected == "quit":
                    self.assertEqual(args[0], ":1.2")
                    self.assertFalse(marker.exists())

    def test_missing_server_does_not_block_static_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "owner"
            connection = Mock()
            connection.call_sync.side_effect = GLib.Error("already gone")
            with patch.object(hidamari, "_server_marker", return_value=marker), \
                    patch.object(hidamari, "_server_owner", return_value=":1.2"), \
                    patch.object(hidamari, "_name_has_owner", return_value=False):
                marker.write_text("broken")
                self.assertFalse(hidamari._stop_owned_server(connection))
                connection.call_sync.assert_not_called()
                marker.write_text(json.dumps(":1.2"))
                self.assertTrue(hidamari._stop_owned_server(connection))
                self.assertFalse(marker.exists())

    def test_video_fade_is_optional(self):
        connection = Mock()
        connection.emit_signal.side_effect = GLib.Error("unavailable")
        with patch.object(hidamari, "_installation", return_value=(Path(__file__), [])), \
                patch.object(hidamari, "_session_bus", return_value=connection), \
                patch.object(hidamari, "_server_running", return_value=True), \
                patch.object(hidamari, "save_video_selection", return_value="Default"), \
                patch.object(hidamari, "_call_video") as play:
            hidamari.apply_video_wallpaper(__file__)
        play.assert_called_once_with(connection, Path(__file__).resolve(), "Default")

    def test_failed_launch_cancels_the_fade(self):
        connection = Mock()
        with patch.object(hidamari, "_installation", return_value=(Path(__file__), [])), \
                patch.object(hidamari, "_session_bus", return_value=connection), \
                patch.object(hidamari, "_server_running", return_value=False), \
                patch.object(hidamari, "save_video_selection"), \
                patch.object(hidamari, "_launch", side_effect=OSError("startup failed")):
            with self.assertRaises(OSError):
                hidamari.apply_video_wallpaper(__file__)
        self.assertEqual([c.args[-1].unpack() for c in connection.emit_signal.call_args_list],
                         [(True,), (False,)])

    def test_failure_restores_picker(self):
        for name in ("video.mp4", "image.jpg"):
            with self.subTest(wallpaper=name):
                self.check_failed_apply(name)

    def check_failed_apply(self, name):
        p = object.__new__(app.WallpaperPicker)
        p.app = Mock()
        p.shutting_down = p.wallpaper_apply_in_progress = False
        p.wallpapers = [Path(name)]
        p.selected_index = 0
        p.window = Mock()
        p.window.get_visible.return_value = False
        p._apply_executor = Mock()
        future = p._apply_executor.submit.return_value = Future()
        p._queue_completion = lambda callback, *args: callback(*args)
        p.activate_current()
        p.window.set_visible.assert_called_once_with(False)
        p.window.unrealize.assert_called_once()
        with patch("sys.stderr"):
            future.set_exception(TimeoutError())
        p.window.present.assert_called_once()
        self.assertFalse(p.wallpaper_apply_in_progress)
        p.app.quit.assert_not_called()
