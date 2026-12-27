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

    def test_server_notification_uses_unique_owner_after_startup(self):
        connection = Mock()
        connection.call_sync.return_value = GLib.Variant("(s)", (":1.82",))
        with patch.object(hidamari, "_launch") as launch, \
                patch.object(hidamari, "_wait_for_server") as wait:
            hidamari._start_server(connection, ["hidamari", "-b"])
        wait.assert_called_once_with(connection, launch.return_value)
        args = connection.emit_signal.call_args.args
        self.assertEqual(args[3], "HidamariServer")
        self.assertEqual(args[4].unpack(), (":1.82", True))

    def test_only_headless_video_requests_idle_shutdown(self):
        for mode, tray, player, notify in (
            ("MODE_VIDEO", False, True, True),
            ("MODE_VIDEO", True, True, False),
            ("MODE_VIDEO", None, True, False),
            ("MODE_VIDEO", False, False, False),
            ("MODE_WEBPAGE", False, True, False),
        ):
            with self.subTest(mode=mode, tray=tray, player=player), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps({"mode": mode, "is_show_systray": tray}))
                connection = Mock()
                with patch.object(hidamari, "_installation", return_value=(path, [])), \
                        patch.object(hidamari, "_session_bus", return_value=connection), \
                        patch.object(hidamari, "_name_has_owner", return_value=player), \
                        patch.object(hidamari, "_notify_server") as idle:
                    self.assertTrue(hidamari.deactivate_hidamari())
                self.assertEqual(json.loads(path.read_text())["mode"], "MODE_NULL")
                self.assertEqual(connection.call_sync.called, player)
                if player:
                    self.assertEqual(connection.call_sync.call_args.args[3], "quit_player")
                if notify:
                    idle.assert_called_once_with(connection, False)
                else:
                    idle.assert_not_called()

    def test_missing_server_does_not_block_static_switch(self):
        connection = Mock()
        connection.call_sync.side_effect = GLib.Error("already gone")
        hidamari._notify_server(connection, False)
        connection.emit_signal.assert_not_called()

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
