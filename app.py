#!/usr/bin/env python3

import json
import os
import threading
import fcntl
import math
import signal
import subprocess
import sys
from collections import OrderedDict, deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")

from gi.repository import Gdk, Gio, GLib, Gsk, Graphene, Gtk

from cache.metadata import MetadataStore
from wallpaper.repository import (
    WallpaperRepository,
    is_video_wallpaper,
    resolve_video_directory,
    thumbnail_cache_path,
)
from ui.animated_mask import AnimatedMask
from ui.carousel_canvas import CarouselCanvas
from ui.color_filter import ColorFilter
from ui.settings import SettingsView
from ui.texture_mask import load_masked_texture
from ui.mask_cache import RawMaskCache
from integrations.hidamari import apply_video_wallpaper, deactivate_hidamari


APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"


def thumbnail_signature(stat):
    return stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino


def image_signature(image):
    return image[3], image[4], image[6], image[7]


KEY_NEXT = {"j", "right"}
KEY_PREVIOUS = {"k", "left"}
KEY_JUMP_FORWARD = {"d"}
KEY_JUMP_BACKWARD = {"u"}
KEY_APPLY = {"return", "kp_enter", "space"}
KEY_QUIT = {"escape"}
ORIGINAL_RADIUS = 2


def _release_free_pages():
    # Cold Vulkan setup can leave large free arenas behind on glibc.
    try:
        import ctypes
        trim = ctypes.CDLL(None).malloc_trim
    except (ImportError, AttributeError, OSError):
        return
    trim.argtypes = (ctypes.c_size_t,)
    trim(0)


class WallpaperPicker:
    def __init__(self, app: Gtk.Application):
        self.app = app
        self.window = Gtk.ApplicationWindow(application=app)
        self.window.add_css_class("hyprquickpaper-window")
        self.window.set_title("HyprQuickPaper GNOME")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.set_focus_visible(False)

        self.config = self.load_config()
        self.wallpaper_dir = Path(self.config["wallpaper_path"]).expanduser()
        self.video_dir = resolve_video_directory(self.config.get("video_path"))
        self.cache_dir = Path(self.config["cache_path"]).expanduser()
        self._raw_mask_cache = (RawMaskCache(self.cache_dir / ".masked")
                                if os.environ.get("HYPRQUICKPAPER_MASK_CACHE", "1") != "0" else None)

        self.repository = WallpaperRepository(self.wallpaper_dir, self.video_dir)
        self.wallpaper_sources = {}
        self._thumbnail_names = {}
        self.metadata_store = MetadataStore(self.cache_dir / "metadata.json")
        self._metadata_signature = self._metadata_file_signature()
        self.metadata_store.load()
        self.repository.set_metadata(self.metadata_store.data)

        self.active_color = None

        self.count_visible = max(1, int(self.config.get("number_of_pictures", 7)))

        self.border_color = self.parse_color(self.config.get("border_color", "#4B4B50"))
        self.selection_stroke = Gsk.Stroke.new(4.0)
        self._animated_mask = None
        self._gpu_mask_supported = None
        self.window.connect("realize", self._on_window_realized)

        self.panel_height = 500
        self.filter_height = 64
        self.filter_gap = 32
        self.panel_y = 0.0
        self.panel_h = 0.0
        self.tile_width = 0.0
        self.step = 0.0
        self.extra_width = 0.0
        self.margin = 0.0
        self.shear = -0.3
        self.spacing = 4.0

        self.shear_abs = abs(self.shear)

        self.horizontal_scale = 1.6
        self.vertical_scale = 1.1

        self.horizontal_expand = self.horizontal_scale - 1.0
        self.vertical_expand = self.vertical_scale - 1.0

        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0

        self.content_x = 0.0
        self.target_x = 0.0
        self.animation_source = None
        self.last_animation_frame_time = None
        self._animation_targets = (0.0, 0.0)
        self._animation_changes = deque()
        self._scroll_velocity = 0.0
        self._selection_velocity = 0.0
        self._frame_period = 1.0 / 60.0

        self.drag_start_x = None
        self.drag_start_content_x = 0.0
        self.last_pointer_x = None
        self.pointer_down = False
        self.press_x = None
        self.press_y = None

        self.images = OrderedDict()
        self.masked_images = OrderedDict()
        self._mask_render_nodes = {}
        self._pending_mask_writes = OrderedDict()
        self._mask_write_future = None
        self._reuse_mask_nodes = None
        self.image_loads = {}
        self.mask_loads = {}
        self.visible_image_names = set()
        self._load_plan = ()
        self._near_plan = ()
        self._far_plan = ()
        self._plan_complete = False
        self._ready_collection = None
        self._used_originals = set()
        self._used_masks = set()
        self._load_plan_key = None
        self._active_originals = ()
        self._active_masks = ()
        self._selection_plan_source = None
        self._release_source = None
        self._first_idle = True
        self._filter_pending = False
        self._opening = False
        self._opening_timeout = None
        self._opening_required = ()
        self._opening_geometry_pending = False
        self._ever_presented = False
        self._cache_check_pending = False
        self._unavailable_images = set()
        self._unavailable_masks = set()
        self._mask_geometry_key = None
        self._mask_geometry_values = None
        self._completion_lock = threading.Lock()
        self._completions = deque()
        self._completion_source = None
        self._completion_draw = False
        self._texture_workers = 2
        self._metrics_enabled = os.environ.get("HYPRQUICKPAPER_PROFILE") == "1"
        self.resource_metrics = {}
        self._cache_monitor = None
        self._cache_changed_paths = set()
        self._cache_change_source = None
        self._cache_retry_source = None
        self._apply_executor = None
        self.image_cache_bytes = 0
        self.image_cache_limit = 80 * 1024 * 1024
        self.image_load_executor = ThreadPoolExecutor(
            max_workers=self._texture_workers,
            thread_name_prefix="hyprquickpaper-texture",
        )
        self.max_fps = max(0, min(240, int(self.config.get("max_fps", 0))))
        self.shutting_down = False
        self.wallpaper_apply_in_progress = False
        self.cache_process = None
        self.cache_restart_requested = False
        self.wallpapers = []

        self.area = CarouselCanvas(self)

        self.color_filter = ColorFilter(self.apply_color_filter, self.apply_search_filter, self.on_search_key, self.show_settings)

        self.color_filter.set_halign(Gtk.Align.CENTER)
        self.color_filter.set_valign(Gtk.Align.START)
        self.color_filter.set_margin_top(16)

        self.picker_view = Gtk.Overlay()
        self.picker_view.add_css_class("hyprquickpaper-overlay")
        self.picker_view.set_child(self.area)
        self.picker_view.add_overlay(self.color_filter)

        self.settings_view = SettingsView(self.get_settings(), self.show_picker, self.reset_settings)
        self.settings_view.set_size_request(640, 575)
        self.settings_view.set_halign(Gtk.Align.CENTER)
        self.settings_view.set_valign(Gtk.Align.CENTER)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_transition_duration(160)
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.stack.add_named(self.picker_view, "picker")
        self.stack.add_named(self.settings_view, "settings")
        self.window.set_child(self.stack)

        self.install_input_controllers()
        self.install_css()

        self.dynamic_css_provider = Gtk.CssProvider()

        Gtk.StyleContext.add_provider_for_display(
            self.window.get_display(),
            self.dynamic_css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
        )

        self.update_transparency_css(
            self.config.get("filter_opacity", 60),
            self.config.get("settings_opacity", 95),
        )

        self.window.connect("close-request", self.on_close_request)

    @staticmethod
    def load_config():
        with CONFIG_FILE.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def update_transparency_css(self, filter_opacity, settings_opacity):
        filter_alpha = max(0, min(100, int(filter_opacity))) / 100.0
        settings_alpha = max(0, min(100, int(settings_opacity))) / 100.0

        css = f"""
        .color-filter {{
            background-color: rgba(57, 58, 58, {filter_alpha:.2f});
        }}

        .settings-view {{
            background-color: rgba(34, 34, 34, {settings_alpha:.2f});
        }}
        """

        if getattr(self, "_transparency_css", None) != css:
            self.dynamic_css_provider.load_from_data(css.encode())
            self._transparency_css = css

    def get_settings(self):
        return {
            "wallpaper_path": str(self.wallpaper_dir),
            "number_of_pictures": self.count_visible,
            "panel_height": self.panel_height,
            "spacing": self.spacing,
            "shear": self.shear_abs,
            "horizontal_scale": self.horizontal_scale,
            "vertical_scale": self.vertical_scale,
            "border_color": self.config.get("border_color", "#4B4B50"),
            "filter_opacity": self.config.get("filter_opacity", 60),
            "settings_opacity": self.config.get("settings_opacity", 95),
        }

    def reset_settings(self):
        defaults = {
            "number_of_pictures": 7,
            "panel_height": 500,
            "spacing": 4.0,
            "shear": 0.3,
            "horizontal_scale": 1.6,
            "vertical_scale": 1.1,
            "border_color": "#4B4B50",
            "filter_opacity": 60,
            "settings_opacity": 95,
        }

        settings = self.get_settings()
        settings.update(defaults)
        self.apply_settings(settings)
        self.settings_view.set_settings(self.get_settings())

    def apply_settings(self, settings):
        previous = self.get_settings()
        old_config = dict(self.config)
        self.count_visible = max(1, int(settings["number_of_pictures"]))
        self.panel_height = float(settings["panel_height"])
        self.spacing = float(settings["spacing"])
        self.shear = float(settings["shear"])
        self.shear_abs = abs(self.shear)
        self.horizontal_scale = float(settings["horizontal_scale"])
        self.vertical_scale = float(settings["vertical_scale"])
        self.horizontal_expand = self.horizontal_scale - 1.0
        self.vertical_expand = self.vertical_scale - 1.0
        self.border_color = self.parse_color(settings["border_color"])
        self._animated_mask = None

        self.config.update(settings)

        self.update_transparency_css(settings["filter_opacity"], settings["settings_opacity"])

        if self.config != old_config:
            with CONFIG_FILE.open("w", encoding="utf-8") as fh:
                json.dump(self.config, fh, indent=4)
                fh.write("\n")
        geometry_fields = ("number_of_pictures", "panel_height", "spacing", "shear",
                           "horizontal_scale", "vertical_scale")
        if all(previous[key] == settings[key] for key in geometry_fields):
            if previous["border_color"] != settings["border_color"]:
                self.area.queue_draw()
            return

        self.tile_width = 0.0
        self.step = 0.0
        self.extra_width = 0.0
        self.margin = 0.0

        display = self.window.get_display()
        monitors = display.get_monitors()
        monitor = monitors.get_item(0) if monitors.get_n_items() else None

        window_height = math.ceil(self.filter_height + self.panel_height * self.vertical_scale + self.filter_gap * 2)

        if monitor is not None:
            geometry = monitor.get_geometry()
            self.window.set_default_size(geometry.width, window_height)
        else:
            self.window.set_default_size(1920, window_height)

        width = self.area.get_width()
        height = self.area.get_height()
        if width > 0 and height > 0:
            self.on_resize(self.area, width, height)
        else:
            self.area.queue_draw()

    @staticmethod
    def parse_color(value):
        rgba = Gdk.RGBA()

        if not rgba.parse(value):
            rgba.parse("#C27B63")

        return rgba

    def show_settings(self, _button=None):
        self.settings_view.set_settings(self.get_settings())
        self.stack.set_visible_child_name("settings")
        self.settings_view.grab_focus()

    def show_picker(self, settings=None):
        if settings is not None:
            self.apply_settings(settings)

        self.stack.set_visible_child_name("picker")
        self.area.grab_focus()

    def _metadata_file_signature(self):
        try:
            stat = self.metadata_store.path.stat()
            return stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino
        except OSError:
            return None

    def update_metadata(self):
        signature = self._metadata_file_signature()
        if signature == self._metadata_signature:
            return False
        old = self.metadata_store.data
        self.metadata_store.load()
        self._metadata_signature = signature
        if old != self.metadata_store.data:
            self.repository.set_metadata(self.metadata_store.data)
            return True
        self.metadata_store.data = old
        return False

    def update_color_filter(self):
        if not hasattr(self, "color_filter"):
            return

        colors = self.repository.get_available_colors()
        self.color_filter.set_colors(colors)

    def apply_color_filter(self, color_group):
        self.active_color = color_group
        self.wallpapers = self.repository.filter_by_color(color_group)
        self._reset_filter_view()

    def on_search_key(self, key):
        if key in KEY_NEXT:
            self.move_selection(1)
        elif key in KEY_PREVIOUS:
            self.move_selection(-1)
        elif key in KEY_JUMP_FORWARD:
            self.move_selection(self.count_visible)
        elif key in KEY_JUMP_BACKWARD:
            self.move_selection(-self.count_visible)
        elif key in KEY_APPLY:
            self.activate_current()
        elif key in KEY_QUIT:
            self.area.grab_focus()

    def apply_search_filter(self, query):
        if query:
            self.wallpapers = self.repository.filter_by_name(query)
        else:
            self.wallpapers = self.repository.filter_by_color(self.active_color)
        self._reset_filter_view()

    def _reset_filter_view(self):
        self._load_plan_key = None
        self._ready_collection = None
        self._plan_complete = False

        self._reset_animation()
        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0
        self.content_x = 0.0
        self.target_x = 0.0

        self.prepare_visible_images()
        self._present_filter()

    def _present_filter(self):
        # Keep the last snapshot until the first expanded card can be drawn.
        if self.wallpapers:
            name = self.wallpapers[0].name
            if (name not in self.images and name not in self._unavailable_images
                    and (self.image_loads or self.mask_loads)):
                self._filter_pending = True
                return
            self.ensure_visible(0)
        self._filter_pending = False
        self.area.queue_draw()

    def install_css(self):
        provider = Gtk.CssProvider()
        self._window_css_provider = provider

        css_path = Path(__file__).resolve().parent / "ui" / "window.css"

        provider.load_from_path(str(css_path))

        Gtk.StyleContext.add_provider_for_display(self.window.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def install_input_controllers(self):
        click = Gtk.GestureClick()
        click.set_button(0)
        click.connect("pressed", self.on_click_pressed)
        click.connect("released", self.on_click_released)
        self.area.add_controller(click)

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self.on_drag_begin)
        drag.connect("drag-update", self.on_drag_update)
        drag.connect("drag-end", self.on_drag_end)
        self.area.add_controller(drag)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL | Gtk.EventControllerScrollFlags.HORIZONTAL)
        scroll.connect("scroll", self.on_scroll)
        self.area.add_controller(scroll)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self.on_key_pressed)
        self.area.add_controller(key)

    def show(self):
        if self._opening and self._opening_timeout is not None:
            return
        self._opening = not self._ever_presented
        self._opening_geometry_pending = self._opening
        self.refresh_wallpapers()
        self.update_color_filter()

        display = self.window.get_display()
        monitors = display.get_monitors()
        monitor = monitors.get_item(0) if monitors.get_n_items() else None

        window_height = math.ceil(self.filter_height + self.panel_height * self.vertical_scale + self.filter_gap * 2)

        width = monitor.get_geometry().width if monitor is not None else 1920
        if monitor is not None and monitor.get_refresh_rate() > 0:
            self._frame_period = 1000.0 / monitor.get_refresh_rate()
        self.window.set_default_size(width, window_height)
        if not self._opening or not self.wallpapers:
            self._present_picker()
            return

        # Use the requested size until GTK allocates the window.
        self.panel_y, self.panel_h = self.get_panel_geometry(width, window_height)
        self.tile_width, self.step = self.panel_metrics(width)
        self.extra_width = self.tile_width * self.horizontal_expand
        self.margin = self.tile_width * 0.25
        self._opening_geometry_pending = False
        self.prepare_visible_images()
        self._opening_required = self._initial_required_names(width)
        # Slow or missing thumbnails must not block opening.
        self._opening_timeout = GLib.timeout_add(220, self._present_picker)
        self._maybe_present_picker()

    def _initial_required_names(self, width):
        if self._fits_resident_collection():
            return tuple(wall.name for wall in self.wallpapers)
        names = set(self._active_originals)
        names.update(self._active_masks)
        return tuple(names)

    def _maybe_present_picker(self):
        if (not self._opening or self.shutting_down or self._opening_geometry_pending
                or self._opening_timeout is None):
            return
        geometry = self.mask_geometry()
        ready = all(name in self.images or name in self._unavailable_images
                    for name in self._active_originals)
        ready = ready and all(
            (name in self.masked_images and self.masked_images[name][3] == geometry)
            or name in self._unavailable_images
            for name in self._active_masks)
        if ready and self._fits_resident_collection():
            ready = all(name in self.masked_images
                        or name in self._unavailable_images
                        for name in self._opening_required)
        if ready or not (self.image_loads or self.mask_loads):
            self._present_picker()

    def _present_picker(self):
        if self._opening_timeout is not None:
            source = self._opening_timeout
            self._opening_timeout = None
            if GLib.MainContext.default().find_source_by_id(source) is not None:
                GLib.source_remove(source)
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        self._opening = False
        self._opening_required = ()
        self._opening_geometry_pending = False
        self._ever_presented = True
        self.window.present()

        if self.wallpapers:
            self.ensure_visible(self.selected_index)

        self.area.grab_focus()
        self.start_cache_generation()
        return GLib.SOURCE_REMOVE

    def _on_window_realized(self, window):
        self._gpu_mask_supported = None
        surface = window.get_surface()
        if surface is not None and hasattr(surface, "get_scale"):
            surface.connect("notify::scale", self._on_scale_changed)

    def _on_scale_changed(self, surface, _property):
        self._gpu_mask_supported = None

    def on_resize(self, _area, width, height):
        self._gpu_mask_supported = None
        self.panel_y, self.panel_h = self.get_panel_geometry(width, height)
        self.tile_width, self.step = self.panel_metrics(width)
        self.extra_width = self.tile_width * self.horizontal_expand
        self.margin = self.tile_width * 0.25
        self.prepare_visible_images()
        self.area.queue_draw()

    def get_panel_geometry(self, width, height):
        available_height = height - self.filter_height
        panel_h = min(self.panel_height, available_height)

        panel_y = (
            self.filter_height
            + self.filter_gap
            + (available_height - self.filter_gap * 2 - panel_h) / 2.0
        )

        return panel_y, panel_h

    def refresh_wallpapers(self):
        self.repository.refresh()
        self.repository.set_metadata(self.metadata_store.data)

        previous_count = len(self.wallpapers)
        self.wallpapers = self.repository.get_all()
        self._load_plan_key = None
        self._ready_collection = None
        self._plan_complete = False
        self._unavailable_images.clear()
        self._unavailable_masks.clear()
        self.wallpaper_sources = {wallpaper.name: wallpaper for wallpaper in self.wallpapers}
        self._thumbnail_names = {}
        for wallpaper in self.wallpapers:
            filename = thumbnail_cache_path(self.cache_dir, wallpaper).name
            self._thumbnail_names.setdefault(filename, set()).add(wallpaper.name)

        if not self.wallpapers:
            self._reset_animation()
            self.selected_index = 0
            self.visual_selection = 0.0
            self.target_selection = 0.0
            self.content_x = 0.0
            self.target_x = 0.0

        elif previous_count == 0:
            self.selected_index = self.count_visible // 2
            self.visual_selection = float(self.selected_index)
            self.target_selection = float(self.selected_index)

            if self.step > 0:
                self.content_x = self.selected_index * self.step
                self.target_x = self.content_x

        self.prepare_visible_images()
        self.area.queue_draw()

    def thumbnail_path_for_name(self, name):
        source = self.wallpaper_sources.get(name)
        if source is None:
            return self.cache_dir / name
        return thumbnail_cache_path(self.cache_dir, source)

    @staticmethod
    def load_image_texture(cache_path):
        initial_stat = cache_path.stat()
        try:
            if initial_stat.st_size <= 0:
                raise OSError("Thumbnail file is empty")
            texture = Gdk.Texture.new_from_filename(str(cache_path))
        except Exception as exc:
            error = OSError(str(exc))
            error.thumbnail_signature = (initial_stat.st_mtime_ns, initial_stat.st_size,
                                         initial_stat.st_dev, initial_stat.st_ino)
            raise error from exc
        final_stat = cache_path.stat()

        initial_signature = thumbnail_signature(initial_stat)
        final_signature = thumbnail_signature(final_stat)
        if initial_signature != final_signature:
            return None

        width = texture.get_width()
        height = texture.get_height()
        image_bytes = width * height * 4

        return (
            texture,
            width,
            height,
            final_stat.st_mtime_ns,
            final_stat.st_size,
            image_bytes,
            final_stat.st_dev,
            final_stat.st_ino,
        )

    def _metric(self, name):
        if self._metrics_enabled:
            self.resource_metrics[name] = self.resource_metrics.get(name, 0) + 1

    def _queue_completion(self, callback, *args):
        with self._completion_lock:
            if self.shutting_down:
                return
            self._completions.append((callback, args))
            if self._completion_source is None:
                self._completion_source = GLib.idle_add(self._drain_completions)

    def _drain_completions(self):
        with self._completion_lock:
            completed = tuple(self._completions)
            self._completions.clear()
            self._completion_source = None
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        self._completion_draw = False
        for callback, args in completed:
            callback(*args)
        self._pump_loads()
        self._maybe_present_picker()
        if self._filter_pending and not self.shutting_down:
            self._present_filter()
            return GLib.SOURCE_REMOVE
        # The animation tick already schedules a redraw.
        if (self._completion_draw and not self.shutting_down and not self._opening
                and self.animation_source is None):
            self.area.queue_draw()
        return GLib.SOURCE_REMOVE

    def _free_load_slots(self):
        return self._texture_workers - len(self.image_loads) - len(self.mask_loads) - int(self._mask_write_future is not None)

    def request_image_load(self, wall):
        name = wall.name
        if name in self.images:
            return True
        if (name in self.image_loads or name in self._unavailable_images
                or self.shutting_down or self._free_load_slots() <= 0):
            return False
        cache_path = thumbnail_cache_path(self.cache_dir, wall)
        try:
            future = self.image_load_executor.submit(self.load_image_texture, cache_path)
        except RuntimeError:
            return False
        self.image_loads[name] = future
        self._metric("image_submitted")
        if self._metrics_enabled:
            self.resource_metrics["max_submitted"] = max(self.resource_metrics.get("max_submitted", 0),
                len(self.image_loads) + len(self.mask_loads))
        future.add_done_callback(
            lambda completed, image_name=name: self._queue_completion(
                self.finish_image_load, image_name, completed
            )
        )
        return False

    def finish_image_load(self, name, future):
        if self.image_loads.get(name) is not future:
            return GLib.SOURCE_REMOVE
        self.image_loads.pop(name, None)
        self._plan_complete = False
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        try:
            image_info = future.result()
        except CancelledError:
            self._metric("image_cancelled")
            return GLib.SOURCE_REMOVE
        except FileNotFoundError:
            self._unavailable_images.add(name)
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            self._unavailable_images.add(name)
            cache_path = self.thumbnail_path_for_name(name)
            print(f"Failed to load thumbnail {cache_path}: {exc}", file=sys.stderr)
            # Do not unlink a thumbnail which may have been replaced by the cache writer.
            signature = getattr(exc, "thumbnail_signature", None)
            if signature is not None:
                try:
                    stat = cache_path.stat()
                    if (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino) == signature:
                        cache_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.start_cache_generation()
            return GLib.SOURCE_REMOVE
        if image_info is None:
            self._unavailable_images.add(name)
            return GLib.SOURCE_REMOVE
        # The cache writer may have replaced the thumbnail after the worker returned.
        try:
            stat = self.thumbnail_path_for_name(name).stat()
            if thumbnail_signature(stat) != image_signature(image_info):
                return GLib.SOURCE_REMOVE
        except OSError:
            self._unavailable_images.add(name)
            return GLib.SOURCE_REMOVE
        if name not in self.wallpaper_sources:
            self._metric("image_obsolete")
            return GLib.SOURCE_REMOVE
        old = self.images.get(name)
        if old is not None:
            self.image_cache_bytes -= old[5]
        self.images[name] = image_info
        self._used_originals.discard(name)
        self.image_cache_bytes += image_info[5]
        self.images.move_to_end(name)
        mask = self.masked_images.get(name)
        if mask is not None and mask[5] != image_signature(image_info):
            self._remove_mask(name)
        self.trim_image_cache(self.visible_image_names)
        self._metric("image_completed")
        if name in self.visible_image_names:
            self._completion_draw = True
        else:
            self._metric("image_finished_outside_view")
        return GLib.SOURCE_REMOVE

    def mask_geometry(self):
        values = (self.tile_width, self.panel_h, self.shear_abs)
        if values != self._mask_geometry_values:
            self._mask_geometry_values = values
            self._mask_geometry_key = (round(values[0], 3), round(values[1], 3), round(values[2], 4))
            self._unavailable_masks.clear()
        return self._mask_geometry_key

    @staticmethod
    def _prepare_mask(cache_path, tile_width, panel_height, shear, signature, raw_cache):
        if signature is None:
            signature = thumbnail_signature(cache_path.stat())
        writeback = []
        result = load_masked_texture(cache_path, tile_width, panel_height, shear,
                                     signature, raw_cache, False, writeback.append)
        # Workers may build immutable nodes but must not access GTK widgets.
        node = None
        if result is not None and Gtk.get_major_version() == 4 and Gtk.get_minor_version() >= 24 and hasattr(Gsk, "TextureScaleNode"):
            try:
                cover = tile_width + shear * panel_height
                node = ((cover, panel_height), Gsk.TextureScaleNode.new(
                    result[0], Graphene.Rect().init(0, 0, cover, panel_height), Gsk.ScalingFilter.NEAREST))
            except (AttributeError, TypeError, GLib.Error):
                pass
        return result, signature, node, writeback[0] if writeback else None

    def request_mask_load(self, name):
        if (self.shutting_down or name not in self.visible_image_names
                or self.tile_width <= 0 or self.panel_h <= 0
                or name in self.mask_loads or self._free_load_slots() <= 0):
            return
        geometry = self.mask_geometry()
        image_info = self.images.get(name)
        signature = image_signature(image_info) if image_info is not None else None
        cached = self.masked_images.get(name)
        if cached is not None and cached[3] == geometry and (signature is None or cached[5] == signature):
            return
        if (name, geometry, signature) in self._unavailable_masks:
            return
        if cached is not None:
            self._remove_mask(name)
        try:
            future = self.image_load_executor.submit(
                self._prepare_mask, self.thumbnail_path_for_name(name),
                self.tile_width, self.panel_h, self.shear_abs, signature,
                self._raw_mask_cache,
            )
        except RuntimeError:
            return
        self.mask_loads[name] = (future, geometry, signature)
        self._metric("mask_submitted")
        if self._metrics_enabled:
            self.resource_metrics["max_submitted"] = max(self.resource_metrics.get("max_submitted", 0),
                len(self.image_loads) + len(self.mask_loads))
        future.add_done_callback(
            lambda completed, image_name=name, key=geometry: self._queue_completion(
                self.finish_mask_load, image_name, key, completed
            )
        )

    def finish_mask_load(self, name, geometry, future):
        pending = self.mask_loads.get(name)
        if pending is None or pending[0] is not future:
            return GLib.SOURCE_REMOVE
        self.mask_loads.pop(name, None)
        self._plan_complete = False
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        signature = pending[2]
        try:
            mask_info, signature, render_node, writeback = future.result()
        except CancelledError:
            self._metric("mask_cancelled")
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            if not isinstance(exc, FileNotFoundError):
                print(f"Failed to prepare carousel mask for {name}: {exc}", file=sys.stderr)
            elif name not in self.images:
                self._unavailable_images.add(name)
            self._unavailable_masks.add((name, geometry, signature))
            return GLib.SOURCE_REMOVE
        if mask_info is None:
            self._unavailable_masks.add((name, geometry, signature))
            if pending[2] is None:
                self._unavailable_masks.add((name, geometry, None))
            return GLib.SOURCE_REMOVE
        if geometry != self.mask_geometry() or name not in self.wallpaper_sources:
            self._metric("mask_obsolete")
            return GLib.SOURCE_REMOVE
        try:
            stat = self.thumbnail_path_for_name(name).stat()
            if thumbnail_signature(stat) != signature:
                return GLib.SOURCE_REMOVE
        except OSError:
            return GLib.SOURCE_REMOVE
        original = self.images.get(name)
        if original is not None and image_signature(original) != signature:
            self._remove_original(name)
        self._remove_mask(name)
        self.masked_images[name] = (*mask_info, signature)
        if render_node is not None:
            self._mask_render_nodes[name] = render_node
        if writeback is not None:
            self._pending_mask_writes[name] = writeback
        self._used_masks.discard(name)
        self.image_cache_bytes += mask_info[4]
        self.trim_image_cache(self.visible_image_names)
        self._metric("mask_completed")
        if name in self.visible_image_names:
            self._completion_draw = True
        else:
            self._metric("mask_finished_outside_view")
        return GLib.SOURCE_REMOVE

    def _remove_original(self, name):
        image = self.images.pop(name, None)
        if image is not None:
            self.image_cache_bytes -= image[5]
            self._ready_collection = None
            self._plan_complete = False
            self._metric("original_evicted")
            if self._metrics_enabled and name not in self._used_originals:
                self._metric("original_evicted_unused")
            self._used_originals.discard(name)

    def _remove_mask(self, name):
        self._mask_render_nodes.pop(name, None)
        self._pending_mask_writes.pop(name, None)
        mask = self.masked_images.pop(name, None)
        if mask is not None:
            self.image_cache_bytes -= mask[4]
            self._ready_collection = None
            self._plan_complete = False
            self._metric("mask_evicted")
            if self._metrics_enabled and name not in self._used_masks:
                self._metric("mask_evicted_unused")
            self._used_masks.discard(name)

    def remove_cached_image(self, name):
        self._remove_original(name)
        self._remove_mask(name)
        self._unavailable_images.discard(name)
        self._unavailable_masks = {key for key in self._unavailable_masks if key[0] != name}

    def trim_image_cache(self, protected_names=()):
        count_limit = max(12, self.count_visible * 2 + 8)
        if (len(self.images) <= count_limit and len(self.masked_images) <= count_limit
                and self.image_cache_bytes <= self.image_cache_limit):
            return
        protected_names = set(protected_names)
        for cache, remove in ((self.images, self._remove_original),
                              (self.masked_images, self._remove_mask)):
            while len(cache) > count_limit:
                oldest = next((name for name in cache if name not in protected_names), None)
                if oldest is None:
                    break
                remove(oldest)
        while self.image_cache_bytes > self.image_cache_limit:
            # A mask is cheaper to retain and more costly to rebuild.
            oldest = next((name for name in self.images if name not in protected_names), None)
            if oldest is not None:
                self._remove_original(oldest)
                continue
            oldest = next((name for name in self.masked_images if name not in protected_names), None)
            if oldest is None:
                break
            self._remove_mask(oldest)

    def refresh_loaded_cache_entries(self):
        names = set(self.images) | set(self.masked_images)
        for name in names:
            try:
                stat = self.thumbnail_path_for_name(name).stat()
                signature = thumbnail_signature(stat)
            except OSError:
                signature = None
            image = self.images.get(name)
            mask = self.masked_images.get(name)
            if ((image is not None and signature != image_signature(image))
                    or (mask is not None and signature != mask[5])):
                self.remove_cached_image(name)
        self._unavailable_images.clear()
        self._unavailable_masks.clear()
        self._load_plan_key = None
        self._plan_complete = False
        self._ready_collection = None

    def _ensure_cache_monitor(self):
        if self._cache_monitor is not None:
            return
        try:
            directory = Gio.File.new_for_path(str(self.cache_dir))
            self._cache_monitor = directory.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            self._cache_monitor.connect("changed", self._on_cache_file_changed)
        except GLib.Error as exc:
            print(f"Failed to monitor thumbnail cache: {exc}", file=sys.stderr)

    def _on_cache_file_changed(self, _monitor, file, other_file, event):
        if self.shutting_down:
            return
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                         Gio.FileMonitorEvent.DELETED, Gio.FileMonitorEvent.MOVED_IN,
                         Gio.FileMonitorEvent.MOVED_OUT, Gio.FileMonitorEvent.RENAMED):
            return
        for candidate in (file, other_file):
            if candidate is not None:
                name = candidate.get_basename()
                if name and not name.startswith(".") and name != "metadata.json":
                    self._cache_changed_paths.add(name)
        if self._cache_changed_paths and self._cache_change_source is None:
            self._cache_change_source = GLib.idle_add(self._refresh_changed_thumbnails)

    def _refresh_changed_thumbnails(self):
        self._cache_change_source = None
        changed = self._cache_changed_paths
        self._cache_changed_paths = set()
        for filename in changed:
            for name in self._thumbnail_names.get(filename, ()):
                image = self.images.get(name)
                mask = self.masked_images.get(name)
                try:
                    stat = self.thumbnail_path_for_name(name).stat()
                    signature = thumbnail_signature(stat)
                except OSError:
                    signature = None
                if ((image is not None and signature != image_signature(image))
                        or (mask is not None and signature != mask[5])):
                    self.remove_cached_image(name)
                    self.area.queue_draw()
                self._unavailable_images.discard(name)
                self._unavailable_masks = {key for key in self._unavailable_masks if key[0] != name}
        self._plan_complete = False
        self._ready_collection = None
        self._pump_loads()
        return GLib.SOURCE_REMOVE

    def start_cache_generation(self):
        if self.shutting_down:
            return
        if self.cache_process is not None or self._cache_check_pending:
            self.cache_restart_requested = True
            return
        if self._cache_retry_source is not None:
            return
        self.cache_restart_requested = False
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._ensure_cache_monitor()
        except OSError as exc:
            print(f"Failed to monitor thumbnail cache: {exc}", file=sys.stderr)
        self._cache_check_pending = True
        def check():
            try:
                from cache.manager import CacheManager
                current = CacheManager(self.wallpaper_dir, self.cache_dir, self.video_dir).cache_is_current()
            except Exception as exc:
                print(f"Failed to validate thumbnail cache: {exc}", file=sys.stderr)
                current = False
            self._queue_completion(self._finish_cache_check, current)
        threading.Thread(target=check, name="hyprquickpaper-cache-check", daemon=True).start()

    def _finish_cache_check(self, current):
        self._cache_check_pending = False
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        if not current or self.cache_restart_requested:
            self.cache_restart_requested = False
            self._launch_cache_generation()
        elif self._metadata_file_signature() != self._metadata_signature:
            self.on_cache_process_check(None, 0)
        return GLib.SOURCE_REMOVE

    def _launch_cache_generation(self):
        if self.shutting_down:
            return
        try:
            command = [sys.executable, "-m", "cache.manager", str(APP_DIR),
                       "--coalesce", "--video-directory", str(self.video_dir)]
            for wall in self._load_plan:
                command.append("--priority=" + wall.name)
            process = subprocess.Popen(command, cwd=str(APP_DIR),
                                       stdout=subprocess.DEVNULL, start_new_session=True)
            self.cache_process = process
            def wait():
                code = process.wait()
                self._queue_completion(self.on_cache_process_check, process, code)
            threading.Thread(target=wait, name="hyprquickpaper-cache-wait", daemon=True).start()
        except OSError as exc:
            self.cache_process = None
            print(f"Failed to start cache generation: {exc}", file=sys.stderr)

    def _retry_cache_after_lock(self):
        if self.shutting_down:
            self._cache_retry_source = None
            return GLib.SOURCE_REMOVE
        try:
            with (self.cache_dir / ".cache.lock").open("a+", encoding="utf-8") as lock_file:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return GLib.SOURCE_CONTINUE
        except OSError:
            pass
        self._cache_retry_source = None
        self.start_cache_generation()
        return GLib.SOURCE_REMOVE

    def on_cache_process_check(self, process, return_code):
        if self.shutting_down or self.cache_process is not process:
            return GLib.SOURCE_REMOVE
        self.cache_process = None
        if return_code == 75:
            # Exit 75 means another picker holds the cache lock.
            self._cache_retry_source = GLib.timeout_add(500, self._retry_cache_after_lock)
            return GLib.SOURCE_REMOVE
        if return_code != 0:
            print(f"Cache generation exited with status {return_code}", file=sys.stderr)
        restart_requested = self.cache_restart_requested
        self.cache_restart_requested = False
        metadata_changed = self.update_metadata()
        if metadata_changed:
            self.update_color_filter()
        self.refresh_loaded_cache_entries()
        if metadata_changed and self.active_color is not None:
            available_colors = self.repository.get_available_colors()
            if self.active_color not in available_colors:
                self.active_color = None
                self.color_filter.set_active(None)
            if not self.color_filter.search_mode:
                selected = self.wallpapers[self.selected_index] if self.wallpapers and self.selected_index < len(self.wallpapers) else None
                updated = self.repository.filter_by_color(self.active_color)
                if updated != self.wallpapers:
                    self.wallpapers = updated
                    self._load_plan_key = None
                    self._ready_collection = None
                    self._plan_complete = False
                    if selected in updated:
                        self.selected_index = updated.index(selected)
                    else:
                        self.selected_index = min(self.selected_index, max(0, len(updated) - 1))
                    self._reset_animation()
                    self.visual_selection = float(self.selected_index)
                    self.target_selection = float(self.selected_index)
                    if updated:
                        self.ensure_visible(self.selected_index)
        self.prepare_visible_images()
        self._completion_draw = True
        if restart_requested:
            self.start_cache_generation()
        return GLib.SOURCE_REMOVE

    def panel_metrics(self, width):
        tile_width = width / self.count_visible - 10.0
        tile_width = max(1.0, tile_width)
        step = tile_width + self.spacing

        return tile_width, step

    @staticmethod
    def card_offset(index, visual_selection, extra_width_half):
        # Share the expansion continuously to keep the gap constant at the midpoint.
        distance = index - visual_selection
        if distance <= -1.0:
            return -extra_width_half
        if distance >= 1.0:
            return extra_width_half
        return distance * extra_width_half

    @staticmethod
    def build_tile_path(left, top, right, bottom, shear_offset):
        builder = Gsk.PathBuilder.new()
        builder.move_to(left + shear_offset, top)
        builder.line_to(right + shear_offset, top)
        builder.line_to(right, bottom)
        builder.line_to(left, bottom)
        builder.close()
        return builder.to_path()

    def _draw_static_mask(self, snapshot, name, mask_info, left, top, cover_width, scaled_height, selection_progress=0.0):
        if self._metrics_enabled:
            self._metric("mask_draws")
            if name not in self._used_masks:
                self._used_masks.add(name)
                self._metric("mask_first_use")
        # Reuse translated nodes only for cards at their unexpanded size.
        if self._reuse_mask_nodes is None:
            renderer = self.window.get_renderer()
            self._reuse_mask_nodes = (
                renderer is not None and renderer.__gtype__.name == "GskVulkanRenderer"
                and Gtk.get_major_version() == 4 and Gtk.get_minor_version() >= 24
                and hasattr(Gsk, "TextureScaleNode")
            )
        if self._reuse_mask_nodes and selection_progress == 0.0:
            key = (cover_width, scaled_height)
            cached_node = self._mask_render_nodes.get(name)
            if cached_node is None or cached_node[0] != key:
                try:
                    node = Gsk.TextureScaleNode.new(
                        mask_info[0], Graphene.Rect().init(0, 0, cover_width, scaled_height),
                        Gsk.ScalingFilter.NEAREST,
                    )
                    cached_node = (key, node)
                    self._mask_render_nodes[name] = cached_node
                except (AttributeError, TypeError, GLib.Error):
                    self._reuse_mask_nodes = False
                    self._mask_render_nodes.clear()
            if self._reuse_mask_nodes:
                snapshot.save()
                snapshot.translate(Graphene.Point().init(left, top))
                snapshot.append_node(cached_node[1])
                snapshot.restore()
                return
        snapshot.append_scaled_texture(
            mask_info[0],
            Gsk.ScalingFilter.NEAREST,
            Graphene.Rect().init(left, top, cover_width, scaled_height),
        )
        return

    def draw_tile(self, snapshot, path, x, y, tile_width, tile_height, distance, selected, geometry=None):
        name = path.name
        image_info = self.images.get(name)
        mask_info = self.masked_images.get(name)
        if image_info is None and mask_info is None:
            if self._metrics_enabled:
                self._metric("tile_missing")
            return

        center_x = tile_width / 2.0
        center_y = tile_height / 2.0
        selection_progress = max(0.0, 1.0 - distance)

        scaled_width = tile_width * (1.0 + self.horizontal_expand * selection_progress)
        scaled_height = tile_height * (1.0 + self.vertical_expand * selection_progress)
        left = x + center_x - scaled_width / 2.0
        top = y + center_y - scaled_height / 2.0
        right = left + scaled_width
        bottom = top + scaled_height
        shear_offset = self.shear_abs * scaled_height
        left -= shear_offset / 2.0
        right -= shear_offset / 2.0

        cover_width = scaled_width + shear_offset
        if (
            selection_progress <= 1e-6
            and mask_info is not None
            and mask_info[3] == (geometry if geometry is not None else self.mask_geometry())
        ):
            self._draw_static_mask(snapshot, name, mask_info, left, top, cover_width, scaled_height, selection_progress)
            return

        if image_info is None:
            if self._metrics_enabled:
                self._metric("tile_missing")
            return
        if self._metrics_enabled:
            self._metric("original_draws")
            if name not in self._used_originals:
                self._used_originals.add(name)
                self._metric("original_first_use")
        texture, image_width, image_height = image_info[:3]
        scale = max(cover_width / image_width, scaled_height / image_height)
        draw_width = image_width * scale
        draw_height = image_height * scale
        draw_x = left + (cover_width - draw_width) / 2.0
        draw_y = top + (scaled_height - draw_height) / 2.0
        texture_bounds = Graphene.Rect().init(
            draw_x,
            draw_y,
            draw_width,
            draw_height,
        )

        sampling = Gsk.ScalingFilter.LINEAR if distance < 0.5 else Gsk.ScalingFilter.NEAREST
        # Keep the original path at rest for pixel-exact edges.
        if (self.animation_source is not None and distance < 1.0
                and scaled_width > 1.0 and scaled_height > 1.0):
            if self._gpu_mask_supported is None:
                self._gpu_mask_supported = AnimatedMask.supported(self.window)
            if self._gpu_mask_supported:
                if self._animated_mask is None:
                    self._animated_mask = AnimatedMask(self.border_color)
                if self._animated_mask.append(
                    snapshot, texture, texture_bounds, sampling, left, top,
                    scaled_width, scaled_height, self.shear_abs, selected,
                    self.selection_stroke.get_line_width(),
                ):
                    if self._metrics_enabled:
                        self._metric("gpu_mask_draws")
                    return

        tile_path = self.build_tile_path(left, top, right, bottom, shear_offset)
        snapshot.push_fill(tile_path, Gsk.FillRule.WINDING)
        snapshot.append_scaled_texture(texture, sampling, texture_bounds)
        snapshot.pop()

        if selected:
            snapshot.append_stroke(
                tile_path,
                self.selection_stroke,
                self.border_color,
            )

    def draw(self, snapshot, width, height):
        if not self.wallpapers:
            return

        if self.tile_width <= 0:
            self.panel_y, self.panel_h = self.get_panel_geometry(width, height)
            self.tile_width, self.step = self.panel_metrics(width)
            self.extra_width = self.tile_width * self.horizontal_expand
            self.margin = self.tile_width * 0.25

        visible_range = self.count_visible // 2 + 2
        center = int(math.floor(self.visual_selection))
        start = center - visible_range
        end = center + visible_range + 1
        wallpaper_count = len(self.wallpapers)
        visual_center = round(self.visual_selection)
        extra_width_half = self.extra_width / 2.0
        geometry = self.mask_geometry()
        static_shear = self.shear_abs * self.panel_h
        static_cover = self.tile_width + static_shear
        half_width = self.tile_width / 2.0
        half_height = self.panel_h / 2.0
        static_top = self.panel_y + half_height - half_height

        for index in range(start, end):
            path = self.wallpapers[index % wallpaper_count]
            x = index * self.step - self.content_x
            x += self.card_offset(index, self.visual_selection, extra_width_half)

            if x > width + self.margin or x + self.tile_width < -self.margin:
                continue

            distance = abs(index - self.visual_selection)
            if distance >= 1.0:
                name = path.name
                mask = self.masked_images.get(name)
                if mask is not None and mask[3] == geometry:
                    # Match draw_tile's rounding at fractional widths.
                    left = x + half_width - half_width - static_shear / 2.0
                    self._draw_static_mask(snapshot, name, mask, left, static_top, static_cover, self.panel_h)
                    continue
            self.draw_tile(
                snapshot, path, x, self.panel_y, self.tile_width, self.panel_h,
                distance, index == visual_center, geometry,
            )

    def _reset_animation(self):
        self._filter_pending = False
        if self.animation_source is not None:
            self.area.remove_tick_callback(self.animation_source)
            self.animation_source = None
        self.last_animation_frame_time = None
        self._animation_changes.clear()
        self._scroll_velocity = self._selection_velocity = 0.0

    def start_animation(self):
        if self._release_source is not None:
            GLib.source_remove(self._release_source)
            self._release_source = None
        targets = (self.target_x, self.target_selection)
        if self.animation_source is None:
            frame_clock = self.area.get_frame_clock()
            now = GLib.get_monotonic_time()
            # Exclude idle time before the first input.
            frame_time = frame_clock.get_frame_time() if frame_clock is not None else now
            self.last_animation_frame_time = max(now, frame_time)
            self._animation_targets = targets
            self._animation_changes.clear()
            self.animation_source = self.area.add_tick_callback(self.animate)
        else:
            previous = self._animation_changes[-1][1:] if self._animation_changes else self._animation_targets
            if targets != previous:
                # Split the frame at each input so a reversal never applies retroactively.
                now = GLib.get_monotonic_time()
                self._animation_changes.append((now, *targets))

    def _flush_selection_plan(self):
        self._selection_plan_source = None
        self.prepare_visible_images()
        return GLib.SOURCE_REMOVE

    def set_target_scroll(self, value, animate=True):
        self._filter_pending = False
        self.target_x = float(value)

        if not animate:
            self.content_x = self.target_x
            self._scroll_velocity = 0.0
            if self.animation_source is not None:
                self._animation_changes.clear()
                self._animation_targets = (self.target_x, self.target_selection)
                self.last_animation_frame_time = GLib.get_monotonic_time()
            self.prepare_visible_images()
            self.area.queue_draw()
            return

        self.start_animation()
        # Coalesce prefetch requests without dropping input events.
        if (self._ready_collection != (id(self.wallpapers), self._mask_geometry_key)
                and self._selection_plan_source is None):
            self._selection_plan_source = GLib.idle_add(self._flush_selection_plan)

    def _fits_resident_collection(self):
        if not self.wallpapers or self.tile_width <= 0 or self.panel_h <= 0:
            return False
        # Budget for a full 1000x500 thumbnail and its mask per card.
        mask_bytes = math.ceil(self.tile_width + self.shear_abs * self.panel_h) * math.ceil(self.panel_h) * 4
        return (len(self.wallpapers) <= max(12, self.count_visible * 2 + 8)
                and len(self.wallpapers) * (1000 * 500 * 4 + mask_bytes) <= self.image_cache_limit)

    def prepare_visible_images(self):
        if self.shutting_down or self._opening_geometry_pending:
            return
        geometry = self.mask_geometry()
        if self.wallpapers and self._ready_collection == (id(self.wallpapers), geometry):
            return
        if not self.wallpapers:
            self.visible_image_names.clear()
            self._load_plan = self._near_plan = self._far_plan = ()
            self._active_originals = self._active_masks = ()
            self._load_plan_key = None
            self._plan_complete = True
        else:
            visible_range = self.count_visible // 2 + 2
            visual = int(math.floor(self.visual_selection))
            target = int(round(self.target_selection))
            key = (id(self.wallpapers), visual, target, visible_range, geometry)
            if key == self._load_plan_key:
                self._pump_loads()
                return
            self._load_plan_key = key
            self._plan_complete = False
            count = len(self.wallpapers)
            current = range(visual - visible_range, visual + visible_range + 1)
            destination = range(target - visible_range, target + visible_range + 1)
            positions = sorted(current, key=lambda i: abs(i - self.visual_selection))
            targets = sorted(destination, key=lambda i: abs(i - target))
            ordered = {}
            for index in (*positions, *targets):
                wall = self.wallpapers[index % count]
                ordered.setdefault(wall.name, wall)
            if self._fits_resident_collection():
                for offset in range(1, count + 1):
                    for i in (target - offset, target + offset):
                        wall = self.wallpapers[i % count]
                        ordered.setdefault(wall.name, wall)
            else:
                limit = max(12, self.count_visible * 2 + 8)
                for offset in (visible_range + 1, visible_range + 2):
                    for center in (visual, target):
                        for i in (center - offset, center + offset):
                            if len(ordered) < limit:
                                wall = self.wallpapers[i % count]
                                ordered.setdefault(wall.name, wall)
            self._load_plan = tuple(ordered.values())
            self.visible_image_names = set(ordered)
            active_originals = {}
            active_masks = {}
            if self.tile_width > 0:
                viewport = self.area.get_width()
                if viewport <= 0 and self._opening:
                    viewport = self.window.get_default_size()[0]
                extra_half = self.extra_width / 2.0
                for i in positions:
                    x = i * self.step - self.content_x
                    x += self.card_offset(i, self.visual_selection, extra_half)
                    if x <= viewport + self.margin and x + self.tile_width >= -self.margin:
                        name = self.wallpapers[i % count].name
                        if abs(i - self.visual_selection) < 1.0:
                            active_originals.setdefault(name, None)
                        else:
                            active_masks.setdefault(name, None)
            # A direction change can expand either neighbor before scrolling catches up.
            for i in (round(self.visual_selection), round(self.visual_selection) - 1, round(self.visual_selection) + 1):
                active_originals.setdefault(self.wallpapers[i % count].name, None)
            if abs(target - self.visual_selection) <= visible_range:
                for i in (target, target - 1, target + 1):
                    active_originals.setdefault(self.wallpapers[i % count].name, None)
            if self._opening and not self._fits_resident_collection():
                for i in positions:
                    if abs(i - self.visual_selection) <= visible_range - 1:
                        active_masks.setdefault(self.wallpapers[i % count].name, None)
            self._active_originals = tuple(active_originals)
            self._active_masks = tuple(active_masks)
            # Keep both directions ready and cover the whole path of a page jump.
            centers = (self.visual_selection, float(target),
                       self._predict_selection(self._frame_period),
                       self._predict_selection(self._frame_period * 2.0))
            near = {self.wallpapers[i % count].name
                    for center in centers
                    for i in range(math.floor(center) - ORIGINAL_RADIUS,
                                   math.ceil(center) + ORIGINAL_RADIUS + 1)}
            if 1 < abs(target - visual) <= 2 * visible_range + 1:
                lo, hi = sorted((visual, target))
                near.update(self.wallpapers[i % count].name for i in range(lo, hi))
            near.update(self._active_originals)
            self._near_plan = tuple((name, wall) for name, wall in ordered.items() if name in near)
            self._far_plan = tuple((name, wall) for name, wall in ordered.items() if name not in near)
            for name in ordered:
                if name in self.images:
                    self.images.move_to_end(name)
                if name in self.masked_images:
                    self.masked_images.move_to_end(name)
        for name, future in tuple(self.image_loads.items()):
            if name not in self.visible_image_names:
                future.cancel()
        for name, (future, pending_geometry, _signature) in tuple(self.mask_loads.items()):
            if name not in self.visible_image_names or pending_geometry != geometry:
                future.cancel()
        self.trim_image_cache(self.visible_image_names)
        self._pump_loads()

    def _can_maintain_cache(self):
        return (not self.shutting_down and not self._opening and self.animation_source is None
                and self.drag_start_x is None and not self.pointer_down and self._plan_complete
                and not self.image_loads and not self.mask_loads and self._mask_write_future is None)

    def _release_idle_resources(self):
        if self._can_maintain_cache():
            previous_bytes = self.image_cache_bytes
            self._release_distant_textures()
            if self._first_idle or previous_bytes - self.image_cache_bytes >= 16 * 1024 * 1024:
                self.image_load_executor.submit(_release_free_pages)
            self._first_idle = False
        self._release_source = None
        return GLib.SOURCE_REMOVE

    def _release_distant_textures(self):
        count = len(self.wallpapers)
        center = round(self.visual_selection)
        keep = {self.wallpapers[i % count].name
                for i in range(center - ORIGINAL_RADIUS, center + ORIGINAL_RADIUS + 1)} if count else set()
        geometry = self.mask_geometry()
        for name, image in tuple(self.images.items()):
            if name in keep:
                continue
            mask = self.masked_images.get(name)
            if (name not in self.visible_image_names or
                    (mask is not None and mask[3] == geometry and mask[5] == image_signature(image))):
                self._remove_original(name)
        # Filters are transient. Keep masks available when clearing a search.
        if count == len(self.wallpaper_sources):
            for name in tuple(self.masked_images):
                if name not in self.visible_image_names and name not in self._pending_mask_writes:
                    self._remove_mask(name)
        if not self._plan_complete:
            self._load_plan_key = None
            self.prepare_visible_images()

    def _pump_mask_writes(self):
        if not self._can_maintain_cache():
            return
        if not self._pending_mask_writes or self._raw_mask_cache is None:
            if self._release_source is None and (
                    self._first_idle or len(self.images) > min(len(self.wallpapers), 2 * ORIGINAL_RADIUS + 1)
                    or (len(self.wallpapers) == len(self.wallpaper_sources)
                        and len(self.masked_images) > len(self.visible_image_names))):
                self._release_source = GLib.timeout_add(550, self._release_idle_resources,
                                                        priority=GLib.PRIORITY_LOW)
            return
        _name, (path, data) = self._pending_mask_writes.popitem(last=False)
        def write():
            self._raw_mask_cache.store(path, data.get_data())
        try:
            self._mask_write_future = self.image_load_executor.submit(write)
        except RuntimeError:
            return
        self._mask_write_future.add_done_callback(
            lambda f: self._queue_completion(self._finish_mask_write, f))

    def _finish_mask_write(self, future):
        if future is self._mask_write_future:
            self._mask_write_future = None
        return GLib.SOURCE_REMOVE

    def _pump_loads(self):
        if self.shutting_down or self._free_load_slots() <= 0:
            return
        if self._plan_complete:
            self._pump_mask_writes()
            return
        geometry = self.mask_geometry()
        for name in self._active_originals:
            if self._free_load_slots() <= 0:
                return
            wall = self.wallpaper_sources.get(name)
            if wall is not None and name not in self.images and name not in self.image_loads and name not in self._unavailable_images:
                self.request_image_load(wall)
        for name in self._active_masks:
            if self._free_load_slots() <= 0:
                return
            cached = self.masked_images.get(name)
            if cached is None or cached[3] != geometry:
                self.request_mask_load(name)
        # Reserve one worker for a reversal when the target is nearby.
        slow_motion = (self.animation_source is not None
                       and abs(self.target_selection - self.visual_selection) <= 1.0)
        def speculative_slot():
            return (self._free_load_slots() > 0
                    and (not slow_motion or not (self.image_loads or self.mask_loads)))
        for name, wall in self._near_plan:
            if not speculative_slot():
                return
            if name not in self.images and name not in self.image_loads and name not in self._unavailable_images:
                self.request_image_load(wall)
        for plan in (self._near_plan, self._far_plan):
            for name, _wall in plan:
                if not speculative_slot():
                    return
                cached = self.masked_images.get(name)
                if (cached is not None and cached[3] == geometry) or name in self.mask_loads:
                    continue
                original = self.images.get(name)
                signature = image_signature(original) if original is not None else None
                if (name, geometry, signature) not in self._unavailable_masks:
                    if original is not None or (name not in self._unavailable_images and name not in self.image_loads):
                        self.request_mask_load(name)
        if self._unavailable_masks:
            for name, wall in self._far_plan:
                if self._free_load_slots() <= 0:
                    return
                if (name not in self.images and name not in self.image_loads and name not in self._unavailable_images
                        and (name, geometry, None) in self._unavailable_masks):
                    self.request_image_load(wall)
        if not self.image_loads and not self.mask_loads:
            self._plan_complete = True
            if (self.wallpapers and len(self.wallpapers) <= len(self.images)
                    and len(self.wallpapers) <= len(self.masked_images)
                    and all(wall.name in self.images and wall.name in self.masked_images
                            and self.masked_images[wall.name][3] == geometry
                            and self.masked_images[wall.name][5] == image_signature(self.images[wall.name])
                            for wall in self.wallpapers)):
                self._ready_collection = (id(self.wallpapers), geometry)
                self.visible_image_names = {wall.name for wall in self.wallpapers}
            self._pump_mask_writes()

    # A critically damped step reaches 90% of its target in about 156 ms.
    _MOTION_RATE = 25.0

    @staticmethod
    def _spring(position, velocity, target, elapsed, decay):
        displacement = position - target
        slope = velocity + WallpaperPicker._MOTION_RATE * displacement
        return (target + (displacement + slope * elapsed) * decay,
                (velocity - WallpaperPicker._MOTION_RATE * slope * elapsed) * decay)

    def _predict_selection(self, seconds):
        return self._spring(self.visual_selection, self._selection_velocity,
                            self.target_selection, seconds,
                            math.exp(-self._MOTION_RATE * seconds))[0]

    def _advance_motion(self, elapsed_us):
        elapsed = elapsed_us * 1e-6
        decay = math.exp(-self._MOTION_RATE * elapsed)
        x, selection = self._animation_targets
        self.content_x, self._scroll_velocity = self._spring(
            self.content_x, self._scroll_velocity, x, elapsed, decay)
        self.visual_selection, self._selection_velocity = self._spring(
            self.visual_selection, self._selection_velocity, selection, elapsed, decay)

    def animate(self, widget, frame_clock):
        frame_time = frame_clock.get_frame_time()
        cursor = self.last_animation_frame_time
        if cursor is None:
            self.last_animation_frame_time = frame_time
            return True
        if frame_time < cursor:
            return True
        if self.max_fps and (frame_time - cursor) / 1_000_000.0 < 1.0 / self.max_fps:
            return True

        while self._animation_changes and self._animation_changes[0][0] <= frame_time:
            timestamp, target_x, target_selection = self._animation_changes.popleft()
            timestamp = max(cursor, timestamp)
            self._advance_motion(timestamp - cursor)
            self._animation_targets = (target_x, target_selection)
            cursor = timestamp
        self._advance_motion(frame_time - cursor)
        self.last_animation_frame_time = frame_time
        # A moving card can cross the target without settling.
        settled = (not self._animation_changes
                   and abs(self.content_x - self.target_x) < 0.25
                   and abs(self._scroll_velocity) < 6.0
                   and abs(self.visual_selection - self.target_selection) * self.step < 0.25
                   and abs(self._selection_velocity) * self.step < 6.0)
        if settled:
            self.content_x, self.visual_selection = self.target_x, self.target_selection
            self._scroll_velocity = self._selection_velocity = 0.0

        if (self._ready_collection != (id(self.wallpapers), self._mask_geometry_key)
                and (self._load_plan_key is None
                     or abs(self._load_plan_key[1] - int(math.floor(self.visual_selection))) >= 2
                     or settled)):
            self.prepare_visible_images()
        widget.queue_draw()

        if settled:
            self.animation_source = None
            self.last_animation_frame_time = None
            self._animation_changes.clear()
            self.normalize_visual_position()
            self._pump_loads()
            return False

        return True

    def normalize_visual_position(self):
        if not self.wallpapers or self.step <= 0:
            return

        count = len(self.wallpapers)

        if abs(self.visual_selection) < count:
            return

        offset = math.floor(self.visual_selection / count) * count

        self.visual_selection -= offset
        self.target_selection -= offset

        shift = offset * self.step
        self.content_x -= shift
        self.target_x -= shift

    def set_selection(self, index):
        if not self.wallpapers:
            return

        count = len(self.wallpapers)
        new_index = index % count
        current_index = self.selected_index
        delta = new_index - current_index

        if delta > count / 2:
            delta -= count
        elif delta < -count / 2:
            delta += count

        self.selected_index = new_index
        self.target_selection += delta
        self.ensure_visible(self.target_selection)

    def ensure_visible(self, index):
        if self.tile_width <= 0:
            width = self.area.get_width()
            height = self.area.get_height()

            if width <= 0 or height <= 0:
                return

            self.panel_y, self.panel_h = self.get_panel_geometry(width, height)
            self.tile_width, self.step = self.panel_metrics(width)
            self.extra_width = self.tile_width * self.horizontal_expand
            self.margin = self.tile_width * 0.25

        item_center = index * self.step + self.tile_width / 2.0
        viewport_width = self.area.get_width() or self.window.get_default_size()[0]
        viewport_center = viewport_width / 2.0
        target = item_center - viewport_center

        self.set_target_scroll(target)

    def move_selection(self, amount):
        if not self.wallpapers:
            return

        self.selected_index = (self.selected_index + amount) % len(self.wallpapers)
        self.target_selection += amount
        self.ensure_visible(self.target_selection)

    def activate_current(self):
        if not self.wallpapers or self.wallpaper_apply_in_progress:
            return

        path = self.wallpapers[self.selected_index]
        video = is_video_wallpaper(path)
        apply_wallpaper = apply_video_wallpaper if video else self.apply_static_wallpaper
        self.wallpaper_apply_in_progress = True
        try:
            if self._apply_executor is None:
                self._apply_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hyprquickpaper-apply")
            future = self._apply_executor.submit(apply_wallpaper, path)
        except RuntimeError as exc:
            self.wallpaper_apply_in_progress = False
            print(f"Failed to schedule wallpaper application: {exc}", file=sys.stderr)
            return
        self.window.set_visible(False)
        self.window.unrealize()
        future.add_done_callback(
            lambda completed: self._queue_completion(self.finish_wallpaper_apply, completed)
        )

    @staticmethod
    def apply_static_wallpaper(path):
        if not path.is_file():
            raise FileNotFoundError(path)
        uri = Gio.File.new_for_path(str(path)).get_uri()
        settings = Gio.Settings.new("org.gnome.desktop.background")
        settings.delay()
        for key in ("picture-uri", "picture-uri-dark"):
            if not settings.set_string(key, uri):
                settings.revert()
                raise RuntimeError(f"Cannot update GNOME background setting {key}")
        WallpaperPicker._static_fade(uri)
        try:
            deactivate_hidamari()
            settings.apply()
            Gio.Settings.sync()
        except Exception:
            WallpaperPicker._static_fade("")
            raise

    @staticmethod
    def _static_fade(uri):
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            connection.emit_signal(
                "org.gnome.Shell", "/wallpaper/picker", "wallpaper.picker", "StaticFade",
                GLib.Variant("(s)", (uri,)),
            )
        except GLib.Error:
            pass

    def finish_wallpaper_apply(self, future):
        self.wallpaper_apply_in_progress = False
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        try:
            future.result()
        except Exception as exc:
            if not self.window.get_visible():
                self.window.present()
            print(f"Failed to apply wallpaper: {exc}", file=sys.stderr)
            return GLib.SOURCE_REMOVE
        self.quit()
        return GLib.SOURCE_REMOVE

    def on_key_pressed(self, _controller, keyval, _keycode, state):
        name = Gdk.keyval_name(keyval) or ""
        key = name.lower()

        if key in KEY_NEXT:
            self.move_selection(1)
        elif key in KEY_PREVIOUS:
            self.move_selection(-1)
        elif key in KEY_JUMP_FORWARD:
            self.move_selection(self.count_visible)
        elif key in KEY_JUMP_BACKWARD:
            self.move_selection(-self.count_visible)
        elif key in KEY_APPLY:
            self.activate_current()
        elif key in KEY_QUIT:
            self.quit()
        else:
            return False

        return True

    def point_to_index(self, x, y):
        if self.tile_width <= 0:
            width = self.area.get_width()
            height = self.area.get_height()

            if width <= 0 or height <= 0:
                return None

            self.panel_y, self.panel_h = self.get_panel_geometry(width, height)
            self.tile_width, self.step = self.panel_metrics(width)

        if y < self.panel_y or y > self.panel_y + self.panel_h:
            return None

        local_x = x + self.content_x
        index = math.floor(local_x / self.step)
        inside_x = local_x - index * self.step

        if inside_x > self.tile_width:
            return None

        return index % len(self.wallpapers)

    def on_click_pressed(self, gesture, n_press, x, y):
        self.pointer_down = True
        self.press_x = x
        self.press_y = y
        self.last_pointer_x = x

        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def on_click_released(self, _gesture, _n_press, x, y):
        if not self.pointer_down:
            return

        self.pointer_down = False

        if self.press_x is not None and math.hypot(x - self.press_x, y - self.press_y) > 8:
            self.press_x = None
            self.press_y = None
            return

        self.press_x = None
        self.press_y = None

        index = self.point_to_index(x, y)

        if index is None:
            return

        self.set_selection(index)
        self.activate_current()

    def on_drag_begin(self, _gesture, x, y):
        self.drag_start_x = x
        self.drag_start_content_x = self.content_x

    def on_drag_update(self, _gesture, offset_x, _offset_y):
        if self.drag_start_x is None:
            return

        self.set_target_scroll(self.drag_start_content_x - offset_x, animate=False)

    def on_drag_end(self, gesture, offset_x, _offset_y):
        if abs(offset_x) > 8:
            self.drag_start_x = None
            return

        self.drag_start_x = None

    def on_scroll(self, _controller, dx, dy):
        delta = dy if abs(dy) >= abs(dx) else dx

        if delta > 0:
            self.move_selection(1)
        elif delta < 0:
            self.move_selection(-1)

        return True

    def quit(self):
        if self.animation_source:
            self.area.remove_tick_callback(self.animation_source)
            self.animation_source = None

        self.last_animation_frame_time = None
        self._animation_changes.clear()

        with self._completion_lock:
            self.shutting_down = True
            if self._completion_source is not None:
                GLib.source_remove(self._completion_source)
                self._completion_source = None
            self._completions.clear()
        self.color_filter.cancel_search()
        for field in ("_cache_retry_source", "_cache_change_source", "_opening_timeout",
                      "_selection_plan_source", "_release_source"):
            source = getattr(self, field)
            if source is not None:
                GLib.source_remove(source)
                setattr(self, field, None)
        if self._cache_monitor is not None:
            self._cache_monitor.cancel()
            self._cache_monitor = None
        self.image_load_executor.shutdown(wait=False, cancel_futures=True)
        if self._apply_executor is not None:
            self._apply_executor.shutdown(wait=False, cancel_futures=True)
        self.image_loads.clear()
        self.mask_loads.clear()
        self.images.clear()
        self._mask_render_nodes.clear()
        self._pending_mask_writes.clear()
        self.masked_images.clear()
        self.image_cache_bytes = 0
        self._load_plan = ()
        self._unavailable_images.clear()
        self._unavailable_masks.clear()
        self.visible_image_names.clear()
        display = self.window.get_display()
        for provider in (self.dynamic_css_provider, self._window_css_provider,
                         self.color_filter._css_provider, self.settings_view._css_provider):
            if provider is not None:
                Gtk.StyleContext.remove_provider_for_display(display, provider)
        self.app.quit()

    def on_close_request(self, _window):
        self.quit()
        return False


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="wallpaper.picker", flags=0)
        self.picker = None

    def do_activate(self):
        if self.picker is None:
            self.picker = WallpaperPicker(self)

        self.picker.show()


def main():
    os.environ.setdefault("GSK_CACHE_TIMEOUT", "1")
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = Application()
    raise SystemExit(app.run(sys.argv))


if __name__ == "__main__":
    main()