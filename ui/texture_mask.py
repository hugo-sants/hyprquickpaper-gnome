import math
import sys
import warnings
from pathlib import Path

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Gdk, GdkPixbuf, GLib
_ARGB32_MEMORY_FORMAT = (
    Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED
    if sys.byteorder == "little"
    else Gdk.MemoryFormat.A8R8G8B8_PREMULTIPLIED
)

warnings.filterwarnings(
    "ignore",
    message="Gdk.cairo_set_source_pixbuf is deprecated",
    category=DeprecationWarning,
)


def load_masked_texture(cache_path, tile_width, panel_height, shear_abs, expected_signature, raw_cache=None, persist=False, defer_store=None):
    """Build the static, unselected-card mask outside the GTK main thread."""
    cache_path = Path(cache_path)
    initial_stat = cache_path.stat()
    initial_signature = (initial_stat.st_mtime_ns, initial_stat.st_size,
                         initial_stat.st_dev, initial_stat.st_ino)
    if initial_signature[:len(expected_signature)] != expected_signature:
        return None

    shear_offset = shear_abs * panel_height
    cover_width = tile_width + shear_offset
    output_width = max(1, math.ceil(cover_width))
    output_height = max(1, math.ceil(panel_height))
    geometry = (round(tile_width, 3), round(panel_height, 3), round(shear_abs, 4))
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, output_width)
    raw_path = None
    if raw_cache is not None:
        raw_path = raw_cache.path_for(cache_path, initial_stat, tile_width, panel_height,
                                      shear_abs, output_width, output_height, stride)
        data = raw_cache.load(raw_path, stride * output_height)
        if data is not None:
            final_stat = cache_path.stat()
            if (final_stat.st_mtime_ns, final_stat.st_size, final_stat.st_dev, final_stat.st_ino) != (
                    initial_stat.st_mtime_ns, initial_stat.st_size, initial_stat.st_dev, initial_stat.st_ino):
                return None
            texture = Gdk.MemoryTexture.new(output_width, output_height, _ARGB32_MEMORY_FORMAT, data, stride)
            return texture, output_width, output_height, geometry, stride * output_height

    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(cache_path))
    source_width = pixbuf.get_width()
    source_height = pixbuf.get_height()

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, output_width, output_height)
    cr = cairo.Context(surface)
    cr.set_operator(cairo.OPERATOR_CLEAR)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)

    cr.move_to(shear_offset, 0.0)
    cr.line_to(tile_width + shear_offset, 0.0)
    cr.line_to(tile_width, panel_height)
    cr.line_to(0.0, panel_height)
    cr.close_path()
    cr.clip()

    scale = max(cover_width / source_width, panel_height / source_height)
    draw_width = source_width * scale
    draw_height = source_height * scale
    offset_x = (cover_width - draw_width) / 2.0
    offset_y = (panel_height - draw_height) / 2.0

    cr.translate(offset_x, offset_y)
    cr.scale(scale, scale)
    Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_NEAREST)
    cr.paint()
    cr = None
    pixbuf = None
    surface.flush()

    pixels = bytes(surface.get_data())
    data = GLib.Bytes.new(pixels)
    texture = Gdk.MemoryTexture.new(
        output_width,
        output_height,
        _ARGB32_MEMORY_FORMAT,
        data,
        surface.get_stride(),
    )

    final_stat = cache_path.stat()
    if (final_stat.st_mtime_ns, final_stat.st_size, final_stat.st_dev, final_stat.st_ino) != (
            initial_stat.st_mtime_ns, initial_stat.st_size, initial_stat.st_dev, initial_stat.st_ino):
        return None
    if raw_cache is not None and raw_path is not None:
        if persist:
            raw_cache.store(raw_path, pixels)
        elif defer_store is not None:
            # Share the texture's immutable bytes until the deferred write.
            defer_store((raw_path, data))
    return (
        texture,
        texture.get_width(),
        texture.get_height(),
        geometry,
        output_width * output_height * 4,
    )
