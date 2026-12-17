import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk


class CarouselCanvas(Gtk.Widget):
    """Leaf widget that renders the carousel through GTK's GSK snapshot API."""

    __gtype_name__ = "HyprQuickPaperCarouselCanvas"

    def __init__(self, picker):
        super().__init__()
        self.picker = picker
        self._last_size = (0, 0)

        self.set_focusable(True)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_size_request(1, 1)

    def do_measure(self, orientation, for_size):
        return 1, 1, -1, -1

    def do_size_allocate(self, width, height, baseline):
        size = (width, height)
        if size != self._last_size:
            self._last_size = size
            self.picker.on_resize(self, width, height)

    def do_snapshot(self, snapshot):
        width = self.get_width()
        height = self.get_height()
        if width > 0 and height > 0:
            self.picker.draw(snapshot, width, height)
