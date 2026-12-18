"""GPU masks for the two moving, expanding cards. GTK main thread only."""

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Graphene, Gsk, Gtk


def _stops(color):
    transparent = color.copy()
    transparent.alpha = 0.0
    stops = [Gsk.ColorStop() for _ in range(4)]
    for stop, tint in zip(stops, (transparent, color, color, transparent)):
        stop.color = tint
    return stops


def _band(snapshot, x, y, width, height, shear, stops):
    # At the bottom-left corner the edge equation is
    # X - x + shear * (Y - y - height) = 0. The opposite edge has value
    # width. Project along the normal so both stay parallel as the card
    # grows. GSK also integrates the gradient across the pixel footprint.
    span = width + 2.0
    near = 0.75 / span
    far = 1.25 / span
    stops[0].offset, stops[1].offset = near, far
    stops[2].offset, stops[3].offset = 1.0 - far, 1.0 - near
    dx = span / (1.0 + shear * shear)
    origin = x - 1.0
    bottom = y + height
    # GSK copies the stops into the new node. No mutable node is shared.
    snapshot.append_linear_gradient(
        Graphene.Rect().init(origin, y, span + shear * height, height),
        Graphene.Point().init(origin, bottom),
        Graphene.Point().init(origin + dx, bottom + shear * dx),
        stops,
    )


class AnimatedMask:
    """Draw a filtered texture through an analytic parallelogram mask."""

    def __init__(self, border):
        white = Gdk.RGBA()
        white.parse("white")
        self.fill = _stops(white)
        self.border = _stops(border)
        self.opaque_border = border.alpha == 1.0

    @staticmethod
    def supported(window):
        renderer = window.get_renderer()
        surface = window.get_surface()
        return (renderer is not None and renderer.__gtype__.name == "GskVulkanRenderer"
                and Gtk.get_major_version() == 4 and Gtk.get_minor_version() >= 24
                and surface is not None and surface.get_scale() == 1.0)

    def append(self, snapshot, texture, bounds, sampling, x, y, width, height,
               shear, selected, stroke_width):
        if selected:
            # Translucent images or borders require the original compositing order.
            if (not self.opaque_border or texture.get_format() not in
                    (Gdk.MemoryFormat.R8G8B8, Gdk.MemoryFormat.B8G8R8)):
                return False
            half = stroke_width * 0.5
            inset = half * math.hypot(1.0, shear)
            if width <= 2.0 * inset + 1.0 or height <= stroke_width + 1.0:
                return False
            offset = inset + shear * half
            _band(snapshot, x - offset, y - half, width + 2.0 * inset,
                  height + stroke_width, shear, self.border)
            x += offset
            y += half
            width -= 2.0 * inset
            height -= stroke_width
        snapshot.push_mask(Gsk.MaskMode.ALPHA)
        _band(snapshot, x, y, width, height, shear, self.fill)
        snapshot.pop()
        snapshot.append_scaled_texture(texture, sampling, bounds)
        snapshot.pop()
        return True

