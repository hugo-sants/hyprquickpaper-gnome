import fcntl
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

from cache.metadata import MetadataStore
from wallpaper.repository import (
    IMAGE_EXTENSIONS,
    discover_wallpapers,
    is_video_wallpaper,
    resolve_video_directory,
    thumbnail_cache_path,
)


CACHE_VERSION = 3
THUMBNAIL_WIDTH = 1000
THUMBNAIL_HEIGHT = 500


class CacheManager:
    def __init__(self, wallpaper_path, cache_path, video_path=None):
        self.wallpaper_path = Path(wallpaper_path).expanduser()
        self.video_path = resolve_video_directory(video_path)
        self.cache_path = Path(cache_path).expanduser()
        self.metadata = MetadataStore(self.cache_path / "metadata.json")

    def get_wallpapers(self):
        if not self.wallpaper_path.is_dir():
            raise FileNotFoundError(f"Wallpaper directory not found: {self.wallpaper_path}")
        return discover_wallpapers(self.wallpaper_path, self.video_path)

    @staticmethod
    def source_is_unchanged(path, previous_stat):
        current_stat = path.stat()
        return (
            current_stat.st_mtime_ns == previous_stat.st_mtime_ns
            and current_stat.st_size == previous_stat.st_size
            and current_stat.st_dev == previous_stat.st_dev
            and current_stat.st_ino == previous_stat.st_ino
        )

    @staticmethod
    def video_timestamp(source):
        ffprobe = shutil.which("ffprobe")
        if ffprobe is None:
            return 1.0
        try:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(source)],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            duration = float(result.stdout.strip())
            if math.isfinite(duration) and duration > 0:
                return max(0.0, min(duration / 3.14, max(0.0, duration - 0.05)))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return 1.0

    def generate_video_thumbnail(self, source, destination, source_stat):
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise RuntimeError("FFmpeg is required to generate video wallpaper previews.")

        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.jpg")
        timestamp = self.video_timestamp(source)
        command = [
            ffmpeg,
            "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-threads", "1", "-filter_threads", "1",
            "-ss", f"{timestamp:.3f}", "-i", str(source),
            "-map", "0:V:0", "-frames:v", "1",
            "-vf", f"scale={THUMBNAIL_WIDTH}:{THUMBNAIL_HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-q:v", "4", "-threads", "1", str(temporary),
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            if result.returncode != 0:
                detail = (result.stderr or "FFmpeg failed without diagnostic output.").strip()
                raise RuntimeError(detail[-1200:])
            if not temporary.is_file() or temporary.stat().st_size <= 0:
                raise OSError(f"FFmpeg produced an empty thumbnail for {source}")
            if not self.source_is_unchanged(source, source_stat):
                return False
            temporary.replace(destination)
            return True
        finally:
            temporary.unlink(missing_ok=True)

    def generate_thumbnail(self, source, destination):
        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
        try:
            for _attempt in range(2):
                source_stat = source.stat()
                if is_video_wallpaper(source):
                    if self.generate_video_thumbnail(source, destination, source_stat):
                        return True
                    continue

                image_format = source.suffix.lower()
                image_format = "jpeg" if image_format in {".jpg", ".jpeg"} else image_format.lstrip(".")
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(source), THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT, True
                ).apply_embedded_orientation()
                if not self.source_is_unchanged(source, source_stat):
                    continue

                if image_format == "jpeg":
                    pixbuf.savev(str(temporary), "jpeg", ["quality"], ["85"])
                else:
                    pixbuf.savev(str(temporary), "png", ["compression"], ["6"])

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
        return self.metadata.is_current(
            source.name, source, source_stat, thumbnail_stat, CACHE_VERSION
        )

    def clean_cache(self, wallpapers):
        expected = {thumbnail_cache_path(self.cache_path, path).name for path in wallpapers}
        cache_extensions = IMAGE_EXTENSIONS
        for cached in self.cache_path.iterdir():
            if not cached.is_file():
                continue
            if cached.name.startswith(".") and ".tmp" in cached.name:
                cached.unlink(missing_ok=True)
            elif cached.suffix.lower() in cache_extensions and cached.name not in expected:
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
                thumbnail = thumbnail_cache_path(self.cache_path, wallpaper)
                if self.is_thumbnail_current(wallpaper, thumbnail):
                    continue
                if not self.generate_thumbnail(wallpaper, thumbnail):
                    self.metadata.data.pop(wallpaper.name, None)
                    continue
                metadata_updates.append(wallpaper)

            for wallpaper in metadata_updates:
                thumbnail = thumbnail_cache_path(self.cache_path, wallpaper)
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
    try:
        os.nice(10)
    except OSError:
        pass

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        manager = CacheManager(
            config["wallpaper_path"], config["cache_path"], config.get("video_path")
        )
        manager.process()
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Cache update failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
