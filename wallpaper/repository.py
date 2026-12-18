from pathlib import Path
import subprocess
import unicodedata


IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png"})
VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi",
    ".ogv", ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".wmv", ".flv",
})


def normalize_search_text(value):
    normalized = unicodedata.normalize("NFKD", value.casefold().strip())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def is_video_wallpaper(path):
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def thumbnail_cache_path(cache_dir, source):
    source = Path(source)
    cache_dir = Path(cache_dir)
    if is_video_wallpaper(source):
        return cache_dir / f"{source.name}.jpg"
    return cache_dir / source.name


def resolve_video_directory(configured_path=None):
    if configured_path:
        return Path(configured_path).expanduser()

    try:
        result = subprocess.run(
            ["xdg-user-dir", "VIDEOS"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        video_root = Path(result.stdout.strip()).expanduser()
        if video_root.is_absolute():
            return video_root / "Hidamari"
    except (OSError, subprocess.SubprocessError):
        pass

    home = Path.home()
    for dirname in ("Videos", "Vídeos"):
        candidate = home / dirname
        if candidate.is_dir():
            return candidate / "Hidamari"
    return home / "Videos" / "Hidamari"


def discover_wallpapers(image_dir, video_dir=None):
    sources = []
    directories = ((Path(image_dir).expanduser(), IMAGE_EXTENSIONS),)
    if video_dir is not None:
        directories += ((Path(video_dir).expanduser(), VIDEO_EXTENSIONS),)

    for directory, extensions in directories:
        try:
            sources.extend(
                path for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() in extensions
            )
        except OSError:
            continue

    return sorted(sources, key=lambda path: (path.name.casefold(), str(path.parent)))


class WallpaperRepository:
    def __init__(self, wallpaper_dir, video_dir=None):
        self.wallpaper_dir = Path(wallpaper_dir).expanduser()
        self.video_dir = Path(video_dir).expanduser() if video_dir is not None else None
        self.wallpapers = []
        self.metadata = {}

    def refresh(self):
        self.wallpapers = discover_wallpapers(self.wallpaper_dir, self.video_dir)

    def set_metadata(self, metadata):
        self.metadata = metadata

    def get_all(self):
        return list(self.wallpapers)

    def filter_by_color(self, color_group):
        if color_group is None:
            return self.get_all()

        return [
            path for path in self.wallpapers
            if self.metadata.get(path.name, {}).get("color_group") == color_group
        ]

    def filter_by_name(self, query):
        query = normalize_search_text(query)
        if not query:
            return self.get_all()
        return [
            path for path in self.wallpapers
            if query in normalize_search_text(path.name)
        ]

    def get_available_colors(self):
        colors = []
        seen = set()
        for path in self.wallpapers:
            color_group = self.metadata.get(path.name, {}).get("color_group")
            if color_group is None or color_group in seen:
                continue
            seen.add(color_group)
            colors.append(color_group)
        return colors
