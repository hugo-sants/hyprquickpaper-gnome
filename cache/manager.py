import argparse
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
        self._generated_video_timestamps = {}
        self._generated_source_signatures = {}
        self._video_tools = {}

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
        return CacheManager._probe_video_timestamp(source)[0]

    @staticmethod
    def _probe_video_timestamp(source, ffprobe=None):
        ffprobe = ffprobe or shutil.which("ffprobe")
        if ffprobe is None:
            return 1.0, False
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
                return max(0.0, min(duration / 3.14, max(0.0, duration - 0.05))), True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return 1.0, False

    @staticmethod
    def _source_signature(stat):
        return stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino

    def _video_timestamp_for_source(self, source, source_stat):
        entry = self.metadata.get(source.name)
        if (entry is not None and entry.get("source") == str(source.resolve())
                and tuple(entry.get(key) for key in ("mtime_ns", "size", "device", "inode")) == self._source_signature(source_stat)):
            timestamp = entry.get("video_timestamp")
            if (entry.get("video_timestamp_version") == 1 and isinstance(timestamp, (float, int))
                    and math.isfinite(timestamp) and timestamp >= 0):
                return float(timestamp), True
        if "ffprobe" not in self._video_tools:
            self._video_tools["ffprobe"] = shutil.which("ffprobe")
        return self._probe_video_timestamp(source, self._video_tools["ffprobe"])

    def generate_video_thumbnail(self, source, destination, source_stat):
        if "ffmpeg" not in self._video_tools:
            self._video_tools["ffmpeg"] = shutil.which("ffmpeg")
        ffmpeg = self._video_tools["ffmpeg"]
        if ffmpeg is None:
            raise RuntimeError("FFmpeg is required to generate video wallpaper previews.")

        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.jpg")
        timestamp, valid_timestamp = self._video_timestamp_for_source(source, source_stat)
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
            self._generated_source_signatures[source.name] = self._source_signature(source_stat)
            if valid_timestamp:
                self._generated_video_timestamps[source.name] = (self._source_signature(source_stat), timestamp)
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
                self._generated_source_signatures[source.name] = self._source_signature(source_stat)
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
        with os.scandir(self.cache_path) as entries:
            for entry in entries:
                cached = Path(entry.path)
                if not entry.is_file():
                    continue
                if cached.name.startswith(".") and ".tmp" in cached.name:
                    cached.unlink(missing_ok=True)
                elif cached.suffix.lower() in cache_extensions and cached.name not in expected:
                    cached.unlink(missing_ok=True)

    def cache_is_current(self):
        """A read-only fast path to avoid spawning a writer for a warm cache."""
        try:
            with (self.cache_path / ".cache.lock").open("a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                wallpapers = self.get_wallpapers()
                self.metadata.load()
                if not self.metadata.loaded_valid or set(self.metadata.data) != {wall.name for wall in wallpapers}:
                    return False
                expected = set()
                for wall in wallpapers:
                    thumbnail = thumbnail_cache_path(self.cache_path, wall)
                    if not self.is_thumbnail_current(wall, thumbnail):
                        return False
                    expected.add(thumbnail.name)
                with os.scandir(self.cache_path) as entries:
                    for entry in entries:
                        if entry.is_file() and (
                            (entry.name.startswith(".") and ".tmp" in entry.name)
                            or (Path(entry.name).suffix.lower() in IMAGE_EXTENSIONS and entry.name not in expected)
                        ):
                            return False
                return True
        except OSError:
            # A busy cache falls back to the normal writer retry path.
            return False

    def process(self, priority=(), coalesce=False):
        self.cache_path.mkdir(parents=True, exist_ok=True)
        lock_path = self.cache_path / ".cache.lock"
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | (fcntl.LOCK_NB if coalesce else 0))
            except BlockingIOError:
                return 75
            wallpapers = self.get_wallpapers()
            self.metadata.load()
            previous = dict(self.metadata.data)
            current_names = [wallpaper.name for wallpaper in wallpapers]
            ranks = {name: index for index, name in enumerate(priority)}
            ordered = sorted(wallpapers, key=lambda wall: ranks.get(wall.name, len(ranks)))
            for wallpaper in ordered:
                thumbnail = thumbnail_cache_path(self.cache_path, wallpaper)
                if self.is_thumbnail_current(wallpaper, thumbnail):
                    continue
                if not self.generate_thumbnail(wallpaper, thumbnail):
                    self.metadata.data.pop(wallpaper.name, None)
                    continue
                # Analyze the encoded thumbnail, never the pre-compression pixbuf.
                generated_signature = self._generated_source_signatures.pop(wallpaper.name, None)
                if not self.metadata.update_from_thumbnail(wallpaper, thumbnail, CACHE_VERSION, generated_signature):
                    self.metadata.data.pop(wallpaper.name, None)
                    continue
                cached_timestamp = self._generated_video_timestamps.pop(wallpaper.name, None)
                if cached_timestamp is not None:
                    signature, timestamp = cached_timestamp
                    entry = self.metadata.data[wallpaper.name]
                    if tuple(entry.get(key) for key in ("mtime_ns", "size", "device", "inode")) == signature:
                        entry["video_timestamp"] = timestamp
                        entry["video_timestamp_version"] = 1
            self.metadata.remove_missing(current_names)
            if self.metadata.data != previous or not self.metadata.loaded_valid:
                self.metadata.save()
            self.clean_cache(wallpapers)
            return 0


def main():
    parser = argparse.ArgumentParser(description="Update the wallpaper thumbnail cache")
    parser.add_argument("app_dir")
    parser.add_argument("--video-directory")
    parser.add_argument("--priority", action="append", default=[])
    parser.add_argument("--coalesce", action="store_true")
    args = parser.parse_args()
    app_dir = Path(args.app_dir).expanduser().resolve()
    config_path = app_dir / "config.json"
    try:
        os.nice(10)
    except OSError:
        pass

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        manager = CacheManager(
            config["wallpaper_path"], config["cache_path"], args.video_directory or config.get("video_path")
        )
        return manager.process(args.priority, coalesce=args.coalesce)
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Cache update failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
