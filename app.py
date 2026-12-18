#!/usr/bin/env python3

import json
import math
import signal
import subprocess
import sys
from collections import OrderedDict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")

from gi.repository import Gdk, GLib, Gsk, Graphene, Gtk

from cache.metadata import MetadataStore
from wallpaper.repository import (
    WallpaperRepository,
    is_video_wallpaper,
    resolve_video_directory,
    thumbnail_cache_path,
)
from ui.carousel_canvas import CarouselCanvas
from ui.color_filter import ColorFilter
from ui.settings import SettingsView
from ui.texture_mask import load_masked_texture
from integrations.hidamari import apply_video_wallpaper, deactivate_hidamari


APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"
COMMANDS_SCRIPT = APP_DIR / "scripts" / "commands.sh"


# Keyboard customization: change these sets to adjust the picker shortcuts.
KEY_NEXT = {"j", "right"}
KEY_PREVIOUS = {"k", "left"}
KEY_JUMP_FORWARD = {"d"}
KEY_JUMP_BACKWARD = {"u"}
KEY_APPLY = {"return", "kp_enter", "space"}
KEY_QUIT = {"escape"}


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

        self.repository = WallpaperRepository(self.wallpaper_dir, self.video_dir)
        self.wallpaper_sources = {}
        self.metadata_store = MetadataStore(self.cache_dir / "metadata.json")
        self.metadata_store.load()
        self.repository.set_metadata(self.metadata_store.data)

        self.active_color = None

        # Appearance customization: odd values (5, 7, 9) keep a single
        # wallpaper visually centered in the carousel.
        self.count_visible = max(1, int(self.config.get("number_of_pictures", 7)))

        # Appearance customization: change the selected border color.
        self.border_color = self.parse_color(self.config.get("border_color", "#4B4B50"))
        self.selection_stroke = Gsk.Stroke.new(4.0)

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

        # Carousel customization: selected horizontal and vertical expansion of the previews.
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

        self.drag_start_x = None
        self.drag_start_content_x = 0.0
        self.last_pointer_x = None
        self.pointer_down = False
        self.press_x = None
        self.press_y = None

        self.images = OrderedDict()
        self.masked_images = OrderedDict()
        self.image_loads = {}
        self.mask_loads = {}
        self.visible_image_names = set()
        self.image_cache_bytes = 0
        self.image_cache_limit = 80 * 1024 * 1024
        self.image_load_executor = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="hyprquickpaper-texture",
        )
        self.max_fps = max(0, min(240, int(self.config.get("max_fps", 0))))
        self.shutting_down = False
        self.wallpaper_apply_in_progress = False
        self.cache_process = None
        self.cache_poll_source = None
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

        self.dynamic_css_provider.load_from_data(css.encode())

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

        self.config.update(settings)

        self.update_transparency_css(settings["filter_opacity"], settings["settings_opacity"])

        with CONFIG_FILE.open("w", encoding="utf-8") as fh:
            json.dump(self.config, fh, indent=4)
            fh.write("\n")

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

    def update_metadata(self):
        self.metadata_store.load()
        self.repository.set_metadata(self.metadata_store.data)

    def update_color_filter(self):
        if not hasattr(self, "color_filter"):
            return

        colors = self.repository.get_available_colors()
        self.color_filter.set_colors(colors)

    def apply_color_filter(self, color_group):
        self.active_color = color_group
        self.wallpapers = self.repository.filter_by_color(color_group)

        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0
        self.content_x = 0.0
        self.target_x = 0.0

        if self.wallpapers:
            self.ensure_visible(0)
        else:
            self.prepare_visible_images()

        self.area.queue_draw()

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

        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0
        self.content_x = 0.0
        self.target_x = 0.0

        if self.wallpapers:
            self.ensure_visible(0)
        else:
            self.prepare_visible_images()

        self.area.queue_draw()

    def install_css(self):
        provider = Gtk.CssProvider()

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
        self.refresh_wallpapers()
        self.update_color_filter()

        display = self.window.get_display()
        monitors = display.get_monitors()
        monitor = monitors.get_item(0) if monitors.get_n_items() else None

        window_height = math.ceil(self.filter_height + self.panel_height * self.vertical_scale + self.filter_gap * 2)

        if monitor is not None:
            geometry = monitor.get_geometry()
            self.window.set_default_size(geometry.width, window_height)
        else:
            self.window.set_default_size(1920, window_height)

        self.window.present()

        if self.wallpapers:
            self.ensure_visible(self.selected_index)

        self.area.grab_focus()
        self.start_cache_generation()

    def on_resize(self, _area, width, height):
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
        self.wallpaper_sources = {wallpaper.name: wallpaper for wallpaper in self.wallpapers}

        if not self.wallpapers:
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
        if initial_stat.st_size <= 0:
            raise OSError("Thumbnail file is empty")

        texture = Gdk.Texture.new_from_filename(str(cache_path))
        final_stat = cache_path.stat()

        initial_signature = (initial_stat.st_mtime_ns, initial_stat.st_size)
        final_signature = (final_stat.st_mtime_ns, final_stat.st_size)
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
        )

    def request_image_load(self, wall):
        name = wall.name

        if name in self.images:
            self.images.move_to_end(name)
            return True

        if name in self.image_loads or self.shutting_down:
            return False

        cache_path = thumbnail_cache_path(self.cache_dir, wall)

        try:
            future = self.image_load_executor.submit(
                self.load_image_texture,
                cache_path,
            )
        except RuntimeError:
            return False

        self.image_loads[name] = future
        future.add_done_callback(
            lambda completed, image_name=name: GLib.idle_add(
                self.finish_image_load,
                image_name,
                completed,
            )
        )
        return False

    def finish_image_load(self, name, future):
        if self.image_loads.get(name) is not future:
            return GLib.SOURCE_REMOVE
        self.image_loads.pop(name, None)

        if self.shutting_down:
            return GLib.SOURCE_REMOVE

        try:
            image_info = future.result()
        except (CancelledError, FileNotFoundError):
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            cache_path = self.thumbnail_path_for_name(name)
            print(f"Failed to load thumbnail {cache_path}: {exc}", file=sys.stderr)
            try:
                cache_path.unlink(missing_ok=True)
            except OSError:
                pass
            self.start_cache_generation()
            return GLib.SOURCE_REMOVE

        if image_info is None:
            return GLib.SOURCE_REMOVE

        self.images[name] = image_info
        self.image_cache_bytes += image_info[5]
        self.images.move_to_end(name)
        self.trim_image_cache(self.visible_image_names)

        if name in self.visible_image_names:
            self.request_mask_load(name)
            self.area.queue_draw()

        return GLib.SOURCE_REMOVE

    def mask_geometry(self):
        return (
            round(self.tile_width, 3),
            round(self.panel_h, 3),
            round(self.shear_abs, 4),
        )

    def request_mask_load(self, name):
        if (
            self.shutting_down
            or name not in self.visible_image_names
            or self.tile_width <= 0
            or self.panel_h <= 0
            or name not in self.images
        ):
            return

        geometry = self.mask_geometry()
        cached = self.masked_images.get(name)
        if cached is not None and cached[3] == geometry:
            self.masked_images.move_to_end(name)
            return
        if cached is not None:
            self.masked_images.pop(name, None)
            self.image_cache_bytes = max(0, self.image_cache_bytes - cached[4])

        pending = self.mask_loads.get(name)
        if pending is not None:
            pending_future, pending_geometry = pending
            if pending_geometry == geometry:
                return
            if pending_future.cancel():
                self.mask_loads.pop(name, None)
            else:
                return

        image_info = self.images[name]
        expected_signature = (image_info[3], image_info[4])
        try:
            future = self.image_load_executor.submit(
                load_masked_texture,
                self.thumbnail_path_for_name(name),
                self.tile_width,
                self.panel_h,
                self.shear_abs,
                expected_signature,
            )
        except RuntimeError:
            return

        self.mask_loads[name] = (future, geometry)
        future.add_done_callback(
            lambda completed, image_name=name, mask_geometry=geometry: GLib.idle_add(
                self.finish_mask_load,
                image_name,
                mask_geometry,
                completed,
            )
        )

    def finish_mask_load(self, name, geometry, future):
        pending = self.mask_loads.get(name)
        if pending is None or pending[0] is not future:
            return GLib.SOURCE_REMOVE
        self.mask_loads.pop(name, None)

        if self.shutting_down:
            return GLib.SOURCE_REMOVE

        try:
            mask_info = future.result()
        except (CancelledError, FileNotFoundError):
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            print(f"Failed to prepare carousel mask for {name}: {exc}", file=sys.stderr)
            return GLib.SOURCE_REMOVE

        if mask_info is None or name not in self.images or name not in self.visible_image_names:
            return GLib.SOURCE_REMOVE

        if geometry != self.mask_geometry():
            self.request_mask_load(name)
            return GLib.SOURCE_REMOVE

        self.masked_images[name] = mask_info
        self.masked_images.move_to_end(name)
        self.image_cache_bytes += mask_info[4]
        self.trim_image_cache(self.visible_image_names)
        self.area.queue_draw()
        return GLib.SOURCE_REMOVE

    def remove_cached_image(self, name):
        image_info = self.images.pop(name, None)
        if image_info is not None:
            self.image_cache_bytes = max(0, self.image_cache_bytes - image_info[5])

        mask_info = self.masked_images.pop(name, None)
        if mask_info is not None:
            self.image_cache_bytes = max(0, self.image_cache_bytes - mask_info[4])

        pending_mask = self.mask_loads.pop(name, None)
        if pending_mask is not None:
            pending_mask[0].cancel()

    def trim_image_cache(self, protected_names=()):
        protected_names = set(protected_names)
        count_limit = max(12, self.count_visible * 2 + 8)

        while self.images and (
            len(self.images) > count_limit
            or self.image_cache_bytes > self.image_cache_limit
        ):
            oldest = next((name for name in self.images if name not in protected_names), None)
            if oldest is None:
                break
            self.remove_cached_image(oldest)

    def refresh_loaded_cache_entries(self):
        for name, image_info in list(self.images.items()):
            try:
                current_stat = self.thumbnail_path_for_name(name).stat()
                current_signature = (current_stat.st_mtime_ns, current_stat.st_size)
            except OSError:
                current_signature = None

            if current_signature != (image_info[3], image_info[4]):
                self.remove_cached_image(name)

    def start_cache_generation(self):
        if self.cache_process is not None and self.cache_process.poll() is None:
            self.cache_restart_requested = True
            return

        self.cache_restart_requested = False

        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self.cache_process = subprocess.Popen(
                [sys.executable, "-m", "cache.manager", str(APP_DIR)],
                cwd=str(APP_DIR),
                stdout=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.cache_poll_source = GLib.timeout_add(500, self.on_cache_process_check)
        except OSError as exc:
            self.cache_process = None
            print(f"Failed to start cache generation: {exc}", file=sys.stderr)

    def on_cache_process_check(self):
        if self.cache_process is None:
            self.cache_poll_source = None
            return GLib.SOURCE_REMOVE

        return_code = self.cache_process.poll()
        if return_code is None:
            return GLib.SOURCE_CONTINUE

        self.cache_process = None
        self.cache_poll_source = None
        if return_code != 0:
            print(f"Cache generation exited with status {return_code}", file=sys.stderr)

        restart_requested = self.cache_restart_requested
        self.cache_restart_requested = False

        self.update_metadata()
        self.update_color_filter()
        self.refresh_loaded_cache_entries()
        self.prepare_visible_images()

        if self.active_color is not None:
            available_colors = self.repository.get_available_colors()

            if self.active_color not in available_colors:
                self.active_color = None
                self.color_filter.set_active(None)

            if not self.color_filter.search_mode:
                selected_wallpaper = self.wallpapers[self.selected_index] if self.wallpapers and self.selected_index < len(self.wallpapers) else None
                self.wallpapers = self.repository.filter_by_color(self.active_color)

                if selected_wallpaper in self.wallpapers:
                    self.selected_index = self.wallpapers.index(selected_wallpaper)
                else:
                    self.selected_index = min(self.selected_index, max(0, len(self.wallpapers) - 1))

                self.visual_selection = float(self.selected_index)
                self.target_selection = float(self.selected_index)
                if self.wallpapers:
                    self.ensure_visible(self.selected_index)

        self.area.queue_draw()

        if restart_requested:
            self.start_cache_generation()

        return GLib.SOURCE_REMOVE

    def panel_metrics(self, width):
        tile_width = width / self.count_visible - 10.0
        tile_width = max(1.0, tile_width)
        step = tile_width + self.spacing

        return tile_width, step

    @staticmethod
    def build_tile_path(left, top, right, bottom, shear_offset):
        builder = Gsk.PathBuilder.new()
        builder.move_to(left + shear_offset, top)
        builder.line_to(right + shear_offset, top)
        builder.line_to(right, bottom)
        builder.line_to(left, bottom)
        builder.close()
        return builder.to_path()

    def draw_tile(self, snapshot, path, x, y, tile_width, tile_height, distance, selected):
        image_info = self.images.get(path.name)
        if image_info is None:
            return

        texture, image_width, image_height = image_info[:3]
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
        mask_info = self.masked_images.get(path.name)
        if (
            selection_progress <= 1e-6
            and mask_info is not None
            and mask_info[3] == self.mask_geometry()
        ):
            self.masked_images.move_to_end(path.name)
            snapshot.append_scaled_texture(
                mask_info[0],
                Gsk.ScalingFilter.NEAREST,
                Graphene.Rect().init(left, top, cover_width, scaled_height),
            )
            return

        tile_path = self.build_tile_path(
            left,
            top,
            right,
            bottom,
            shear_offset,
        )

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

        snapshot.push_fill(tile_path, Gsk.FillRule.WINDING)
        snapshot.append_scaled_texture(
            texture,
            Gsk.ScalingFilter.LINEAR if distance < 0.5 else Gsk.ScalingFilter.NEAREST,
            texture_bounds,
        )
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

        for index in range(start, end):
            path = self.wallpapers[index % wallpaper_count]
            x = index * self.step - self.content_x

            if index < visual_center:
                x -= extra_width_half
            elif index > visual_center:
                x += extra_width_half

            if x > width + self.margin or x + self.tile_width < -self.margin:
                continue

            self.draw_tile(
                snapshot,
                path,
                x,
                self.panel_y,
                self.tile_width,
                self.panel_h,
                abs(index - self.visual_selection),
                index == visual_center,
            )

    def start_animation(self):
        if self.animation_source is None:
            frame_clock = self.area.get_frame_clock()
            self.last_animation_frame_time = (
                frame_clock.get_frame_time() if frame_clock is not None else None
            )
            self.animation_source = self.area.add_tick_callback(self.animate)

    def set_target_scroll(self, value, animate=True):
        self.target_x = float(value)
        self.prepare_visible_images()

        if not animate:
            self.content_x = self.target_x
            self.area.queue_draw()
            return

        self.start_animation()

    def prepare_visible_images(self):
        if not self.wallpapers or self.shutting_down:
            return

        visible_range = self.count_visible // 2 + 2
        centers = (int(round(self.target_selection)), int(math.floor(self.visual_selection)))
        requested = set()

        for center in centers:
            for index in range(center - visible_range, center + visible_range + 1):
                wall = self.wallpapers[index % len(self.wallpapers)]
                if wall.name in requested:
                    continue
                requested.add(wall.name)
                self.request_image_load(wall)

        self.visible_image_names = requested

        # Cancel queued work that is no longer near the viewport.
        for name, future in list(self.image_loads.items()):
            if name not in requested and future.cancel():
                self.image_loads.pop(name, None)
        for name, (future, _geometry) in list(self.mask_loads.items()):
            if name not in requested and future.cancel():
                self.mask_loads.pop(name, None)

        for name in requested:
            self.request_mask_load(name)

        self.trim_image_cache(requested)

    def animate(self, widget, frame_clock):
        frame_time = frame_clock.get_frame_time()

        if self.last_animation_frame_time is None:
            self.last_animation_frame_time = frame_time
            return True

        delta_seconds = max(
            0.0,
            (frame_time - self.last_animation_frame_time) / 1_000_000.0,
        )

        if self.max_fps:
            minimum_interval = 1.0 / self.max_fps
            if delta_seconds < minimum_interval:
                return True

        self.last_animation_frame_time = frame_time

        # Preserve the existing easing at 60 FPS while making it time-based.
        scroll_progress = 1.0 - (1.0 - 0.15) ** (delta_seconds * 60.0)
        selection_progress = 1.0 - (1.0 - 0.22) ** (delta_seconds * 60.0)

        scroll_delta = self.target_x - self.content_x
        selection_delta = self.target_selection - self.visual_selection

        scroll_done = abs(scroll_delta) < 0.5
        selection_done = abs(selection_delta) < 0.01

        if scroll_done:
            self.content_x = self.target_x
        else:
            self.content_x += scroll_delta * scroll_progress

        if selection_done:
            self.visual_selection = self.target_selection
        else:
            self.visual_selection += selection_delta * selection_progress

        widget.queue_draw()

        if scroll_done and selection_done:
            self.animation_source = None
            self.last_animation_frame_time = None
            self.normalize_visual_position()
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
        self.start_animation()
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
        viewport_center = self.area.get_width() / 2.0
        target = item_center - viewport_center

        self.set_target_scroll(target)

    def move_selection(self, amount):
        if not self.wallpapers:
            return

        self.selected_index = (self.selected_index + amount) % len(self.wallpapers)
        self.target_selection += amount
        self.start_animation()
        self.ensure_visible(self.target_selection)

    def activate_current(self):
        if not self.wallpapers or self.wallpaper_apply_in_progress:
            return

        path = self.wallpapers[self.selected_index]
        if is_video_wallpaper(path):
            apply_wallpaper = apply_video_wallpaper
        else:
            if not COMMANDS_SCRIPT.is_file():
                print(f"Missing {COMMANDS_SCRIPT}", file=sys.stderr)
                return
            apply_wallpaper = self.apply_static_wallpaper

        self.wallpaper_apply_in_progress = True
        try:
            future = self.image_load_executor.submit(apply_wallpaper, path)
        except RuntimeError as exc:
            self.wallpaper_apply_in_progress = False
            print(f"Failed to schedule wallpaper application: {exc}", file=sys.stderr)
            return
        future.add_done_callback(
            lambda completed: GLib.idle_add(self.finish_wallpaper_apply, completed)
        )

    @staticmethod
    def apply_static_wallpaper(path):
        deactivate_hidamari()
        subprocess.run(
            ["bash", str(COMMANDS_SCRIPT), str(path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )

    def finish_wallpaper_apply(self, future):
        self.wallpaper_apply_in_progress = False
        if self.shutting_down:
            return GLib.SOURCE_REMOVE
        try:
            future.result()
        except Exception as exc:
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

        self.shutting_down = True
        self.image_load_executor.shutdown(wait=False, cancel_futures=True)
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
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = Application()
    raise SystemExit(app.run(sys.argv))


if __name__ == "__main__":
    main()