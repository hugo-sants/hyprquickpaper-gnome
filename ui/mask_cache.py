"""Bounded, optional on-disk cache for immutable, exact Cairo mask pixels.

These files are derived render resources, not wallpaper thumbnails. They are
safe to discard; the original thumbnail and mask generation remain authoritative.
"""
import fcntl
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import cairo
import gi
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import GdkPixbuf, GLib, Gtk

_VERSION = (
    "argb32-cairo-mask-v1",
    sys.byteorder,
    cairo.cairo_version_string(),
    getattr(GdkPixbuf, "PIXBUF_VERSION", "unknown"),
    gi.__version__,
    (Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()),
)
_DIGEST_SIZE = 32


class RawMaskCache:
    def __init__(self, directory, limit_bytes=32 * 1024 * 1024):
        self.directory = Path(directory)
        self.limit_bytes = limit_bytes

    def path_for(self, source_path, stat, tile_width, panel_height, shear, width, height, stride):
        identity = (
            _VERSION, str(Path(source_path).absolute()),
            stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino,
            float(tile_width).hex(), float(panel_height).hex(), float(shear).hex(),
            width, height, stride,
        )
        key = hashlib.blake2b(json.dumps(identity, separators=(",", ":")).encode(), digest_size=32).hexdigest()
        return self.directory / (key + ".raw")

    @staticmethod
    def load(path, length):
        try:
            if path.stat().st_size != length + _DIGEST_SIZE:
                return None
            data = GLib.MappedFile.new(str(path), False).get_bytes()
            if data.get_size() != length + _DIGEST_SIZE:
                return None
            raw = data.get_data()
            if hashlib.blake2b(memoryview(raw)[_DIGEST_SIZE:], digest_size=_DIGEST_SIZE).digest() != raw[:_DIGEST_SIZE]:
                return None
            # GBytes slice owns a reference to the mapped file's immutable data.
            return GLib.Bytes.new_from_bytes(data, _DIGEST_SIZE, length)
        except (OSError, GLib.Error, ValueError):
            return None

    def store(self, path, pixels):
        size = len(pixels) + _DIGEST_SIZE
        if size > self.limit_bytes:
            return
        temporary = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory / ".lock").open("a+b") as lock:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
                entries = []
                total = 0
                with os.scandir(self.directory) as files:
                    for file in files:
                        if file.name.startswith(".tmp-"):
                            Path(file.path).unlink(missing_ok=True)
                        elif file.name.endswith(".raw") and file.is_file(follow_symlinks=False):
                            if file.name == path.name:
                                continue
                            stat = file.stat(follow_symlinks=False)
                            total += stat.st_size
                            entries.append((stat.st_mtime_ns, stat.st_size, Path(file.path)))
                for _, entry_size, entry in sorted(entries):
                    if total + size <= self.limit_bytes:
                        break
                    entry.unlink(missing_ok=True)
                    total -= entry_size
                # Atomic replacement protects readers during concurrent writes.
                with tempfile.NamedTemporaryFile(prefix=".tmp-", dir=self.directory, delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(hashlib.blake2b(pixels, digest_size=_DIGEST_SIZE).digest())
                    stream.write(pixels)
                os.replace(temporary, path)
                temporary = None
        except OSError:
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

