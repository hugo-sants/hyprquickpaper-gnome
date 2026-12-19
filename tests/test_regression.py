#!/usr/bin/env python3
"""Equivalence and resource-lifecycle checks against the audited reference.

Run on the development computer with its real, valid thumbnail cache:
    PYTHONDONTWRITEBYTECODE=1 GSETTINGS_BACKEND=memory python3 tests/test_regression.py

All generated files are written into temporary directories, not the user's cache.
No wallpaper is applied and no application configuration is written.
"""
import fcntl
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from cache.manager import CacheManager
from cache.metadata import MetadataStore
from integrations import hidamari
from ui.color_filter import ColorFilter
from ui.texture_mask import load_masked_texture
from wallpaper.repository import WallpaperRepository, discover_wallpapers, resolve_video_directory, thumbnail_cache_path
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Graphene, Gtk

BASELINE = os.environ.get("HYPRQUICKPAPER_BASELINE", "b87fb45")


def baseline_module(file):
    source = subprocess.check_output(["git", "show", f"{BASELINE}:{file}"], cwd=ROOT, text=True)
    module = types.ModuleType("baseline_" + file.replace("/", "_").replace(".", "_"))
    module.__file__ = str(ROOT / file)
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def pixels(texture):
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)
    data, stride = downloader.download_bytes()
    width = texture.get_width() * 4
    raw = data.get_data()
    return b"".join(raw[y * stride:y * stride + width] for y in range(texture.get_height()))


class TextureLifetimeTests(unittest.TestCase):
    def setUp(self):
        picker = self.picker = object.__new__(app.WallpaperPicker)
        picker.wallpapers = [Path(f"{i}.jpg") for i in range(10)]
        picker.wallpaper_sources = {wall.name: wall for wall in picker.wallpapers}
        picker.visible_image_names = set(picker.wallpaper_sources)
        picker.visual_selection = 0.0
        picker.mask_geometry = lambda: (200, 500, .3)
        picker.prepare_visible_images = lambda: None
        picker._plan_complete = True
        picker._metrics_enabled = False
        picker._used_originals = set()
        picker._used_masks = set()
        picker._pending_mask_writes = {}
        picker._mask_render_nodes = {}
        image = (None, 1, 1, 100, 32, 4, 1, 2)
        mask = (None, 1, 1, picker.mask_geometry(), 4, app.image_signature(image))
        picker.images = OrderedDict.fromkeys(picker.wallpaper_sources, image)
        picker.masked_images = OrderedDict.fromkeys(picker.wallpaper_sources, mask)
        picker.image_cache_bytes = 80

    def test_idle_keeps_neighbors_and_valid_masks(self):
        p = self.picker
        p._release_distant_textures()
        self.assertEqual(set(p.images), {"8.jpg", "9.jpg", "0.jpg", "1.jpg", "2.jpg"})
        self.assertEqual(set(p.masked_images), p.visible_image_names)
        self.assertEqual(p.image_cache_bytes, 60)

    def test_missing_or_stale_mask_keeps_fallback(self):
        p = self.picker
        p._remove_mask("3.jpg")
        current = p.masked_images["4.jpg"]
        p.masked_images["4.jpg"] = (*current[:5], (101, 32, 1, 2))
        p.masked_images["5.jpg"] = (*current[:3], (210, 500, .3), *current[4:])
        p._release_distant_textures()
        self.assertTrue({"3.jpg", "4.jpg", "5.jpg"} <= p.images.keys())
        self.assertEqual(p.image_cache_bytes, 68)

    def test_empty_filter_keeps_masks_for_return(self):
        p = self.picker
        p.wallpapers = []
        p.visible_image_names.clear()
        p._release_distant_textures()
        self.assertFalse(p.images)
        self.assertEqual(set(p.masked_images), set(p.wallpaper_sources))
        self.assertEqual(p.image_cache_bytes, 40)

    def test_filter_waits_for_expanded_card(self):
        p = self.picker
        calls = []
        p.area = types.SimpleNamespace(queue_draw=lambda: calls.append("draw"))
        p.ensure_visible = calls.append
        p._unavailable_images = set()
        p.image_loads = {"0.jpg": object()}
        original = p.images.pop("0.jpg")
        p._present_filter()
        self.assertTrue(p._filter_pending)
        self.assertFalse(calls)
        p.images["0.jpg"] = original
        p._present_filter()
        self.assertFalse(p._filter_pending)
        self.assertEqual(calls, [0, "draw"])

    def test_no_idle_cleanup_during_motion(self):
        p = self.picker
        p.shutting_down = p._opening = False
        p.animation_source = 1
        self.assertEqual(p._release_idle_resources(), GLib.SOURCE_REMOVE)
        self.assertEqual(p.image_cache_bytes, 80)
        self.assertIsNone(p._release_source)


class RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = app.WallpaperPicker.load_config()
        cls.cache = Path(cls.config["cache_path"])
        cls.video = resolve_video_directory(cls.config.get("video_path"))
        cls.walls = discover_wallpapers(cls.config["wallpaper_path"], cls.video)
        cls.thumbs = [thumbnail_cache_path(cls.cache, wall) for wall in cls.walls]
        if not cls.walls or not all(p.is_file() for p in cls.thumbs):
            raise unittest.SkipTest("A valid local thumbnail cache is required")
        cls.baseline_metadata = baseline_module("cache/metadata.py").MetadataStore
        cls.baseline_app = baseline_module("app.py").WallpaperPicker

    def test_color_exact(self):
        real = [GdkPixbuf.Pixbuf.new_from_file(str(t)) for t in self.thumbs]
        rng = random.Random(347)
        synthetic = []
        for i in range(12):
            width, height = 120 + i * 3, 90 + i
            channels = 4 if i % 2 else 3
            values = bytearray(rng.randrange(256) for _ in range(width * height * channels))
            if i % 4 == 0:
                for j in range(0, len(values), channels):
                    values[j+1] = values[j+2] = values[j]
            synthetic.append(GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(values)),
                GdkPixbuf.Colorspace.RGB, channels == 4, 8, width, height, width * channels))
        for i, pixbuf in enumerate(real + synthetic):
            with self.subTest(sample=i):
                self.assertEqual(MetadataStore.get_dominant_color(pixbuf),
                                 self.baseline_metadata.get_dominant_color(pixbuf))

    def test_repository_equivalence(self):
        base = baseline_module("wallpaper/repository.py")
        ref = base.WallpaperRepository(self.config["wallpaper_path"], self.video)
        new = WallpaperRepository(self.config["wallpaper_path"], self.video)
        ref.refresh(); new.refresh()
        self.assertEqual(new.get_all(), ref.get_all())
        meta = MetadataStore(self.cache / "metadata.json"); meta.load()
        ref.set_metadata(meta.data); new.set_metadata(meta.data)
        self.assertEqual(new.get_available_colors(), ref.get_available_colors())
        for color in [None, *ref.get_available_colors(), "test_nonexistent"]:
            self.assertEqual(new.filter_by_color(color), ref.filter_by_color(color))
        paths = [Path("/virtual/ÁbÇ wallpaper Áé " + str(i) + ".jpg") for i in range(1000)]
        ref.wallpapers = paths; new.wallpapers = paths
        for query in ("", "ABC", "áé", "Wallpaper", "999", "nonexistent", " ABC "):
            self.assertEqual(new.filter_by_name(query), ref.filter_by_name(query))

    def test_cache_generation_byte_exact_and_incremental(self):
        with tempfile.TemporaryDirectory(prefix="hyprquickpaper-regression-") as directory:
            manager = CacheManager(self.config["wallpaper_path"], directory, self.video)
            cache = Path(directory)
            priority = [self.walls[-1].name, self.walls[0].name]
            with patch.object(manager, "generate_thumbnail", wraps=manager.generate_thumbnail) as generate:
                self.assertEqual(manager.process(priority), 0)
                self.assertEqual([call.args[0].name for call in generate.call_args_list][:2], priority)
            for wall, thumb in zip(self.walls, self.thumbs):
                with self.subTest(wall=wall.suffix):
                    generated = thumbnail_cache_path(cache, wall)
                    self.assertEqual(generated.read_bytes(), thumb.read_bytes())
                    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(generated))
                    from wallpaper.color import classify_rgb, rgb_to_hex
                    rgb = self.baseline_metadata.get_dominant_color(pixbuf)
                    entry = manager.metadata.data[wall.name]
                    self.assertEqual(entry["dominant_color"], rgb_to_hex(*rgb))
                    self.assertEqual(entry["color_group"], classify_rgb(*rgb))
            self.assertTrue(manager.cache_is_current())
            orphan = cache / "orphan-test.jpg"
            orphan.write_bytes(b"unused")
            self.assertFalse(manager.cache_is_current())
            orphan.unlink()
            self.assertTrue(manager.cache_is_current())
            old_stat = (cache / "metadata.json").stat()
            with patch.object(manager, "generate_thumbnail", wraps=manager.generate_thumbnail) as generate:
                self.assertEqual(manager.process(), 0)
                generate.assert_not_called()
            self.assertEqual((cache / "metadata.json").stat().st_mtime_ns, old_stat.st_mtime_ns)
            self.assertEqual((cache / "metadata.json").stat().st_ino, old_stat.st_ino)
            with (cache / ".cache.lock").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(manager.process(coalesce=True), 75)
                self.assertFalse(manager.cache_is_current())
            video = next((wall for wall in self.walls if app.is_video_wallpaper(wall)
                          and "video_timestamp" in manager.metadata.data[wall.name]), None)
            if video is not None:
                thumbnail_cache_path(cache, video).unlink()
                with patch.object(manager, "_probe_video_timestamp", side_effect=AssertionError("probe must be reused")):
                    self.assertEqual(manager.process(), 0)
                original = thumbnail_cache_path(self.cache, video)
                self.assertEqual(thumbnail_cache_path(cache, video).read_bytes(), original.read_bytes())

    def test_persistent_mask_equivalence_and_bound(self):
        from ui.mask_cache import RawMaskCache
        with tempfile.TemporaryDirectory(prefix="hyprquickpaper-mask-cache-") as directory:
            cache = RawMaskCache(directory)
            for t in self.thumbs:
                stat = t.stat()
                signature = app.thumbnail_signature(stat)
                original = load_masked_texture(t, 1920 / 7 - 10, 500., .3, signature)
                generated = load_masked_texture(t, 1920 / 7 - 10, 500., .3, signature, cache, True)
                warm = load_masked_texture(t, 1920 / 7 - 10, 500., .3, signature, cache)
                self.assertEqual(pixels(original[0]), pixels(generated[0]))
                self.assertEqual(pixels(original[0]), pixels(warm[0]))
            raw_files = list(Path(directory).glob("*.raw"))
            self.assertEqual(len(raw_files), len(self.thumbs))
            self.assertLessEqual(sum(f.stat().st_size for f in raw_files), cache.limit_bytes)
            f = raw_files[0]
            with f.open("r+b") as stream:
                stream.write(b"invalid-checksum")
            self.assertIsNone(cache.load(f, f.stat().st_size - 32))
            for t in self.thumbs:
                signature = app.thumbnail_signature(t.stat())
                self.assertIsNotNone(load_masked_texture(t, 1920 / 7 - 10, 500., .3, signature, cache, True))
            small = RawMaskCache(Path(directory) / "small", limit_bytes=1700000)
            for t in self.thumbs:
                load_masked_texture(t, 1920 / 7 - 10, 500., .3, app.thumbnail_signature(t.stat()), small, True)
            self.assertLessEqual(sum(f.stat().st_size for f in small.directory.glob("*.raw")), small.limit_bytes)

    def test_deferred_mask_write_exact(self):
        from ui.mask_cache import RawMaskCache
        with tempfile.TemporaryDirectory(prefix="hyprquickpaper-deferred-mask-") as directory:
            cache = RawMaskCache(directory)
            thumb = self.thumbs[0]
            signature = app.thumbnail_signature(thumb.stat())
            pending = []
            texture = load_masked_texture(thumb, 1920 / 7 - 10, 500., .3,
                                          signature, cache, False, pending.append)
            self.assertEqual(len(pending), 1)
            path, data = pending[0]
            self.assertFalse(path.exists())
            self.assertEqual(data.get_size(), texture[4])
            cache.store(path, data.get_data())
            warm = load_masked_texture(thumb, 1920 / 7 - 10, 500., .3, signature, cache)
            self.assertEqual(pixels(texture[0]), pixels(warm[0]))

    def test_motion_independent_of_refresh_rate(self):
        cl = app.WallpaperPicker
        for hz in (30, 60, 90, 120, 144, 240):
            picker = object.__new__(cl)
            picker._animation_targets = (268., 1.)
            picker.content_x = picker.visual_selection = 0.
            picker._scroll_velocity = picker._selection_velocity = 0.
            last = 0
            for n in range(1, round(hz * .2) + 1):
                now = round(1_000_000 * n / hz)
                before = picker.visual_selection
                picker._advance_motion(now - last)
                self.assertLess(before, picker.visual_selection)
                self.assertLess(picker.visual_selection, 1.)
                self.assertAlmostEqual(picker.content_x, 268. * picker.visual_selection)
                last = now
            t = last / 1_000_000
            expected = 1. - (1. + cl._MOTION_RATE * t) * math.exp(-cl._MOTION_RATE * t)
            self.assertAlmostEqual(picker.visual_selection, expected, places=12)

    def test_continuous_velocity_and_exact_settling(self):
        from collections import deque
        cl = app.WallpaperPicker
        picker = object.__new__(cl)
        picker._scroll_velocity = picker._selection_velocity = 0.
        picker.content_x = picker.visual_selection = 0.
        picker._animation_targets = (100., 1.)
        picker._animation_changes = deque([(45000, 0., 0.)])
        picker.target_x = picker.target_selection = 0.
        picker.step = 100.
        picker.last_animation_frame_time = 0
        picker.max_fps = 0
        picker.animation_source = 1
        picker.wallpapers = self.walls
        picker._mask_geometry_key = (1, 1, 1)
        picker._ready_collection = (id(picker.wallpapers), picker._mask_geometry_key)
        picker._pump_loads = lambda: None
        widget = types.SimpleNamespace(queue_draw=lambda: None)
        clock = types.SimpleNamespace(get_frame_time=lambda: 50000)
        self.assertTrue(picker.animate(widget, clock))
        # Two opposite steps, 45 ms apart, give an independent reference.
        rate = cl._MOTION_RATE
        def response(t):
            return 1. - (1. + rate * t) * math.exp(-rate * t)
        expected = response(.050) - response(.005)
        self.assertAlmostEqual(picker.visual_selection, expected)
        self.assertAlmostEqual(picker.content_x, 100. * expected)
        self.assertGreater(picker._scroll_velocity, 0.)
        self.assertFalse(picker._animation_changes)
        clock.get_frame_time = lambda: 95000
        self.assertTrue(picker.animate(widget, clock))
        self.assertLess(picker._scroll_velocity, 0.)
        clock.get_frame_time = lambda: 1000000
        self.assertFalse(picker.animate(widget, clock))
        self.assertEqual((picker.content_x, picker.visual_selection), (0., 0.))
        self.assertEqual((picker._scroll_velocity, picker._selection_velocity), (0., 0.))
        self.assertIsNone(picker.animation_source)

    def test_motion_reset_and_drag(self):
        from collections import deque
        picker = object.__new__(app.WallpaperPicker)
        picker._animation_changes = deque([(2000, 123., 3.)])
        picker._selection_velocity, picker._scroll_velocity = 2., 275.
        picker.target_selection = 1.
        picker.animation_source = 42
        picker.prepare_visible_images = lambda: None
        removed = []
        picker.area = types.SimpleNamespace(queue_draw=lambda: None, remove_tick_callback=removed.append)
        picker.set_target_scroll(-23.5, animate=False)
        self.assertEqual(picker.content_x, -23.5)
        self.assertEqual(picker._scroll_velocity, 0.)
        self.assertFalse(picker._animation_changes)
        picker._reset_animation()
        self.assertEqual(removed, [42])
        self.assertEqual(picker._selection_velocity, 0.)
        self.assertIsNone(picker.last_animation_frame_time)

    def test_animated_edges_and_transparent_fallback(self):
        Gtk.init()
        win = Gtk.Window()
        win.set_default_size(120, 80)
        win.present()
        try:
            if not app.AnimatedMask.supported(win):
                self.skipTest("Animated mask requires GTK 4.24 Vulkan and a 1x surface")
            renderer = win.get_renderer()
            picker = object.__new__(app.WallpaperPicker)
            picker._metrics_enabled = True
            picker._used_originals = set()
            picker.resource_metrics = {}
            picker._gpu_mask_supported = True
            picker._animated_mask = None
            picker.border_color = picker.parse_color("#4B4B50")
            picker.selection_stroke = app.Gsk.Stroke.new(4.)
            picker.horizontal_expand, picker.vertical_expand = .6, .1
            picker.masked_images = {}
            path = self.walls[0]
            source = picker.load_image_texture(self.thumbs[0])
            # Use an opaque texture even if all local images have alpha.
            downloader = Gdk.TextureDownloader.new(source[0])
            downloader.set_format(Gdk.MemoryFormat.R8G8B8)
            data, stride = downloader.download_bytes()
            texture = Gdk.MemoryTexture.new(source[1], source[2], Gdk.MemoryFormat.R8G8B8, data, stride)
            picker.images = {path.name: (texture, *source[1:])}
            width, height = 1024, 640
            viewport = Graphene.Rect().init(0, 0, width, height)
            tw, th = 1920 / 7 - 10., 500.
            y = (height - th) * .5

            def render(active):
                picker.animation_source = 1 if active else None
                snapshot = Gtk.Snapshot.new()
                picker.draw_tile(snapshot, path, x, y, tw, th, distance, distance < .5)
                return pixels(renderer.render_texture(snapshot.to_node(), viewport))

            for shear in (0., .3, .65, 1.):
                picker.shear_abs = shear
                for distance in (.12, .49, .51, .87):
                    with self.subTest(shear=shear, distance=distance):
                        x = (width - tw) * .5 + distance
                        reference, animated = render(False), render(True)
                        sw = tw * (1. + .6 * (1. - distance))
                        sh = th * (1. + .1 * (1. - distance))
                        top = y + (th - sh) * .5
                        left = x + (tw - sw - sh * shear) * .5
                        # Only subpixel edge coverage may differ.
                        worst = 0
                        for row in range(height):
                            offset = row * width * 4
                            end = offset + width * 4
                            if animated[offset:end] == reference[offset:end]:
                                continue
                            dy = row + .5 - top
                            edge = left + (sh - dy) * shear
                            for col in range(width):
                                i = offset + col * 4
                                if animated[i:i+4] == reference[i:i+4]:
                                    continue
                                dx = col + .5 - edge
                                self.assertLessEqual(abs(min(dx, sw - dx, dy, sh - dy)), 4.0)
                                worst = max(worst, *(abs(a-b) for a, b in zip(
                                    animated[i:i+4], reference[i:i+4])))
                        self.assertLessEqual(worst, 32)
            self.assertEqual(picker.resource_metrics["gpu_mask_draws"], 16)

            distance = .25
            picker.shear_abs = .3
            translucent = Gdk.MemoryTexture.new(2, 2, Gdk.MemoryFormat.R8G8B8A8,
                GLib.Bytes.new(bytes((135, 44, 122, 110)) * 4), 8)
            picker.images[path.name] = (translucent, 2, 2)
            self.assertTrue(render(False) == render(True))
            self.assertEqual(picker.resource_metrics["gpu_mask_draws"], 16)
        finally:
            win.destroy()

    def test_residency_budget(self):
        picker = object.__new__(app.WallpaperPicker)
        picker.count_visible = 7
        picker.tile_width = 1920 / 7 - 10
        picker.panel_h = 500.
        picker.shear_abs = .3
        picker.image_cache_limit = 80 * 1024 * 1024
        picker.wallpapers = [Path(f"/virtual/{i}.jpg") for i in range(12)]
        self.assertTrue(picker._fits_resident_collection())
        picker.wallpapers *= 100
        self.assertFalse(picker._fits_resident_collection())

    def test_hidamari_configuration_noop_and_signal(self):
        with tempfile.TemporaryDirectory(prefix="hyprquickpaper-hidamari-") as directory:
            cfg = Path(directory) / "config.json"
            video = Path(directory) / "video.mp4"
            cfg.write_text(json.dumps({"data_source": {"Default": "", "monitor": ""}, "mode": "MODE_NULL"}))
            self.assertEqual(hidamari.save_video_selection(cfg, video), "monitor")
            before = cfg.stat()
            self.assertEqual(hidamari.save_video_selection(cfg, video), "monitor")
            self.assertEqual(cfg.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(cfg.stat().st_ino, before.st_ino)
        # Run against a dedicated session bus; never contact the installed Hidamari.
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1"],
                               stdout=subprocess.PIPE, text=True)
        address = bus.stdout.readline().strip()
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        conn = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        owner = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        def claim():
            time.sleep(.12)
            owner.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "RequestName", GLib.Variant("(su)", (hidamari.BUS_NAME, 0)), None,
                Gio.DBusCallFlags.NONE, 2000, None)
        worker = threading.Thread(target=claim)
        try:
            worker.start()
            hidamari._wait_for_server(conn, timeout=2)
            self.assertTrue(hidamari._server_running(conn))
        finally:
            worker.join()
            owner.close_sync(None); conn.close_sync(None)
            bus.terminate(); bus.wait(timeout=5)
            bus.stdout.close()

    def test_filter_widgets_reused(self):
        Gtk.init()
        control = ColorFilter(lambda *_: None, lambda *_: None, lambda *_: None, lambda *_: None)
        control.set_colors(["red", "blue"])
        red = control.buttons["red"]
        blue = control.buttons["blue"]
        control.set_colors(["red", "blue"])
        self.assertIs(control.buttons["red"], red)
        control.set_colors(["blue", "red", "green"])
        self.assertIs(control.buttons["red"], red)
        self.assertIs(control.buttons["blue"], blue)
        self.assertIs(control.buttons["blue"].get_parent().get_next_sibling(), control.buttons["red"].get_parent())
        control.open_search(None)
        control.close_search()
        self.assertEqual(set(control.buttons), {None, "red", "blue", "green"})
        control.cancel_search()
        Gtk.StyleContext.remove_provider_for_display(control.get_display(), control._css_provider)

    def test_continuous_card_spacing(self):
        width, step, half = 1920 / 7 - 10, 1920 / 7 - 6, (1920 / 7 - 10) * .3
        offset = app.WallpaperPicker.card_offset
        for i in (0, 1):
            self.assertLess(abs(offset(i, .500001, half) - offset(i, .499999, half)), .001)
        for selection in (-1., -.87, -.5, 0., .13, .49, .5, .51, .87, 1., 2.3):
            for i in range(-3, 4):
                def bounds(j):
                    expansion = max(0., 1. - abs(j - selection)) * half
                    center = j * step + width / 2 + offset(j, selection, half)
                    return center - width / 2 - expansion, center + width / 2 + expansion
                self.assertAlmostEqual(bounds(i + 1)[0] - bounds(i)[1], step - width, places=9)
            if selection.is_integer():
                for i in range(-3, 4):
                    original = -half if i < selection else half if i > selection else 0.
                    self.assertEqual(offset(i, selection, half), original)

    def test_carousel_pixels(self):
        Gtk.init()
        window = Gtk.Window()
        window.set_default_size(120, 80)
        window.present()
        context = GLib.MainContext.default()
        until = time.monotonic() + 3
        while window.get_renderer() is None and time.monotonic() < until:
            while context.pending():
                context.iteration(False)
            time.sleep(.01)
        renderer = window.get_renderer()
        if renderer is None:
            self.skipTest("No realized GTK renderer")
        width, height = 1920, 678
        rect = Graphene.Rect().init(0, 0, width, height)
        original = OrderedDict((w.name, app.WallpaperPicker.load_image_texture(t))
                               for w, t in zip(self.walls, self.thumbs))
        try:
            for count, shear, h in [(7, .3, 500.), (5, .65, 440.), (9, 0., 470.)]:
                mask = OrderedDict((w.name, load_masked_texture(t, width / count - 10, h, shear, original[w.name][3:5]))
                                   for w, t in zip(self.walls, self.thumbs))
                def picker(cls, current):
                    instance = object.__new__(cls)
                    instance.wallpapers = self.walls
                    instance.images = OrderedDict(original)
                    instance.masked_images = OrderedDict((name, (*m, app.image_signature(original[name])) if current else m)
                                                        for name, m in mask.items())
                    instance.count_visible = count
                    instance.tile_width = width / count - 10
                    instance.spacing = 4.
                    instance.step = instance.tile_width + instance.spacing
                    instance.panel_y = 120.
                    instance.panel_h = h
                    instance.shear_abs = shear
                    instance.horizontal_expand = .6
                    instance.vertical_expand = .1
                    instance.extra_width = instance.tile_width * .6
                    instance.margin = instance.tile_width * .25
                    instance.border_color = app.WallpaperPicker.parse_color("#4B4B50")
                    instance.selection_stroke = app.Gsk.Stroke.new(4.)
                    if current:
                        instance.animation_source = None
                        instance._metrics_enabled = False
                        instance._mask_render_nodes = {}
                        instance._reuse_mask_nodes = renderer.__gtype__.name == "GskVulkanRenderer" and Gtk.get_minor_version() >= 24
                        instance._mask_geometry_values = None
                        instance._mask_geometry_key = None
                        instance._unavailable_masks = set()
                    return instance
                baseline = picker(self.baseline_app, False)
                current = picker(app.WallpaperPicker, True)
                for selection in [0., 2., 6., -1., 2.13, 4.49, 6.51, 10.87, 12.3, -0.7]:
                    with self.subTest(count=count, shear=shear, position=selection):
                        images = []
                        for obj in (baseline, current):
                            obj.visual_selection = selection
                            obj.content_x = selection * obj.step + obj.tile_width / 2 - width / 2
                            snapshot = Gtk.Snapshot.new()
                            if obj is baseline and not selection.is_integer():
                                # Use the reference renderer with the continuous card offset.
                                radius = obj.count_visible // 2 + 2
                                center = math.floor(selection)
                                for i in range(center - radius, center + radius + 1):
                                    x = i * obj.step - obj.content_x
                                    x += max(-1., min(1., i - selection)) * obj.extra_width / 2.
                                    if x > width + obj.margin or x + obj.tile_width < -obj.margin:
                                        continue
                                    obj.draw_tile(snapshot, obj.wallpapers[i % len(obj.wallpapers)],
                                                  x, obj.panel_y, obj.tile_width, obj.panel_h,
                                                  abs(i - selection), i == round(selection))
                            else:
                                obj.draw(snapshot, width, height)
                            node = snapshot.to_node()
                            images.append(pixels(renderer.render_texture(node, rect)))
                        self.assertEqual(images[0], images[1], "Rendered RGBA pixels changed")
        finally:
            window.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)

