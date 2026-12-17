import fcntl
import json
import os
import sys
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")

from gi.repository import GdkPixbuf

from cache.metadata import MetadataStore


CACHE_VERSION = 3
THUMBNAIL_WIDTH = 1000
THUMBNAIL_HEIGHT = 500
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}


class CacheManager:
    def __init__(self, wallpaper_path, cache_path):
        self.wallpaper_path = Path(wallpaper_path).expanduser()
        self.cache_path = Path(cache_path).expanduser()
        self.metadata = MetadataStore(self.cache_path / "metadata.json")

    def get_wallpapers(self):
        if not self.wallpaper_path.is_dir():
            raise FileNotFoundError(f"Wallpaper directory not found: {self.wallpaper_path}")

        return sorted(
            (path for path in self.wallpaper_path.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS),
            key=lambda path: path.name.lower(),
        )

    @staticmethod
    def source_is_unchanged(path, previous_stat):
        current_stat = path.stat()
        return (
            current_stat.st_mtime_ns == previous_stat.st_mtime_ns
            and current_stat.st_size == previous_stat.st_size
            and current_stat.st_dev == previous_stat.st_dev
            and current_stat.st_ino == previous_stat.st_ino
        )

    def generate_thumbnail(self, source, destination):
        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
        image_format = source.suffix.lower()
        image_format = "jpeg" if image_format in {".jpg", ".jpeg"} else "png"

        try:
            for _attempt in range(2):
                source_stat = source.stat()
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(source), THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT, True)
                pixbuf = pixbuf.apply_embedded_orientation()

                if not self.source_is_unchanged(source, source_stat):
                    continue

                if image_format == "jpeg":
                    pixbuf.savev(str(temporary), image_format, ["quality"], ["85"])
                else:
                    pixbuf.savev(str(temporary), image_format, ["compression"], ["6"])

                if not self.source_is_unchanged(source, source_stat):
                    temporary.unlink(missing_ok=True)
                    continue

                if not temporary.is_file() or temporary.stat().st_size <= 0:
                    raise OSError(f"Thumbnail generation produced an empty file: {source}")

                temporary.replace(destination)
                return True

            return False
        except Exception as exc:
            print(f"Failed to generate thumbnail for {source}: {exc}", file=sys.stderr)
            return False
        finally:
            temporary.unlink(missing_ok=True)

    def is_thumbnail_current(self, source, thumbnail):
        try:
            source_stat = source.stat()
            thumbnail_stat = thumbnail.stat()
        except OSError:
            return False

        if thumbnail_stat.st_size <= 0:
            return False

        return self.metadata.is_current(source.name, source, source_stat, thumbnail_stat, CACHE_VERSION)

    def clean_cache(self, wallpapers):
        current_names = {path.name for path in wallpapers}

        for cached in self.cache_path.iterdir():
            if not cached.is_file():
                continue

            if cached.name.startswith(".") and cached.name.endswith(".tmp"):
                cached.unlink(missing_ok=True)
            elif cached.suffix.lower() in IMAGE_EXTENSIONS and cached.name not in current_names:
                cached.unlink(missing_ok=True)

    def process(self):
        self.cache_path.mkdir(parents=True, exist_ok=True)
        lock_path = self.cache_path / ".cache.lock"

        with lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            wallpapers = self.get_wallpapers()
            self.metadata.load()
            current_names = [wallpaper.name for wallpaper in wallpapers]
            metadata_updates = []

            for wallpaper in wallpapers:
                thumbnail = self.cache_path / wallpaper.name

                if self.is_thumbnail_current(wallpaper, thumbnail):
                    continue

                if not self.generate_thumbnail(wallpaper, thumbnail):
                    self.metadata.data.pop(wallpaper.name, None)
                    continue

                metadata_updates.append(wallpaper)

            for wallpaper in metadata_updates:
                thumbnail = self.cache_path / wallpaper.name
                if not self.metadata.update_from_thumbnail(wallpaper, thumbnail, CACHE_VERSION):
                    self.metadata.data.pop(wallpaper.name, None)

            self.metadata.remove_missing(current_names)
            self.metadata.save()
            self.clean_cache(wallpapers)


def main():
    if len(sys.argv) != 2:
        print("Usage: python3 -m cache.manager /path/to/hyprquickpaper-gnome", file=sys.stderr)
        return 1

    app_dir = Path(sys.argv[1]).expanduser().resolve()
    config_path = app_dir / "config.json"

    # Keep background cache work from competing with the interactive GTK process.
    try:
        os.nice(10)
    except OSError:
        pass

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        manager = CacheManager(config["wallpaper_path"], config["cache_path"])
        manager.process()
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Cache update failed: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
