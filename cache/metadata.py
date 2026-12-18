import json
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")

from gi.repository import GdkPixbuf

from wallpaper.color import classify_rgb, rgb_to_hex


def _srgb_to_linear(value):
    value /= 255.0
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


_SRGB_LINEAR = tuple(_srgb_to_linear(value) for value in range(256))


class MetadataStore:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.data = {}
        self.loaded_valid = False

    def load(self):
        self.loaded_valid = False
        if not self.path.is_file():
            self.data = {}
            return self.data

        try:
            with self.path.open("r", encoding="utf-8") as file:
                data = json.load(file)
            self.loaded_valid = isinstance(data, dict)
            self.data = data if self.loaded_valid else {}
        except (OSError, UnicodeError, json.JSONDecodeError):
            self.data = {}

        return self.data

    def save(self):
        self.path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary_path = self.path.with_suffix(
            f"{self.path.suffix}.tmp"
        )

        temporary_path.write_text(
            json.dumps(
                self.data,
                indent=4,
            ) + "\n",
            encoding="utf-8",
        )

        temporary_path.replace(self.path)
        self.loaded_valid = True

    def get(self, filename):
        entry = self.data.get(filename)
        return entry if isinstance(entry, dict) else None

    def set(self, filename, wallpaper_path, source_stat, thumbnail_stat, dominant_color, color_group, cache_version, source_identity=None):
        self.data[filename] = {
            "source": source_identity if source_identity is not None else str(Path(wallpaper_path).resolve()),
            "mtime": source_stat.st_mtime,
            "mtime_ns": source_stat.st_mtime_ns,
            "size": source_stat.st_size,
            "device": source_stat.st_dev,
            "inode": source_stat.st_ino,
            "thumbnail_mtime_ns": thumbnail_stat.st_mtime_ns,
            "thumbnail_size": thumbnail_stat.st_size,
            "thumbnail_version": cache_version,
            "dominant_color": dominant_color,
            "color_group": color_group,
        }

    def is_current(self, filename, wallpaper_path, source_stat, thumbnail_stat, cache_version, source_identity=None):
        entry = self.get(filename)

        return (
            entry is not None
            and entry.get("source") == (source_identity if source_identity is not None else str(Path(wallpaper_path).resolve()))
            and entry.get("mtime_ns") == source_stat.st_mtime_ns
            and entry.get("size") == source_stat.st_size
            and entry.get("device") == source_stat.st_dev
            and entry.get("inode") == source_stat.st_ino
            and entry.get("thumbnail_mtime_ns") == thumbnail_stat.st_mtime_ns
            and entry.get("thumbnail_size") == thumbnail_stat.st_size
            and entry.get("thumbnail_version") == cache_version
        )

    def update_from_thumbnail(self, wallpaper_path, thumbnail_path, cache_version=1, expected_source_signature=None):
        wallpaper_path = Path(wallpaper_path).expanduser()
        thumbnail_path = Path(thumbnail_path).expanduser()
        filename = wallpaper_path.name

        try:
            source_stat = wallpaper_path.stat()
            thumbnail_stat = thumbnail_path.stat()
        except OSError:
            return False

        if thumbnail_stat.st_size <= 0:
            return False
        if expected_source_signature is not None and (
                source_stat.st_mtime_ns, source_stat.st_size, source_stat.st_dev,
                source_stat.st_ino) != expected_source_signature:
            return False

        source_identity = str(wallpaper_path.resolve())
        if self.is_current(filename, wallpaper_path, source_stat, thumbnail_stat, cache_version, source_identity):
            return False

        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(thumbnail_path))
        except Exception:
            return False

        red, green, blue = self.get_dominant_color(pixbuf)
        dominant_color = rgb_to_hex(red, green, blue)
        color_group = classify_rgb(red, green, blue)

        try:
            def signature(stat):
                return stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino
            if (signature(wallpaper_path.stat()) != signature(source_stat)
                    or signature(thumbnail_path.stat()) != signature(thumbnail_stat)):
                return False
        except OSError:
            return False
        self.set(filename, wallpaper_path, source_stat, thumbnail_stat, dominant_color, color_group, cache_version, source_identity)
        return True

    @staticmethod
    def get_dominant_color(pixbuf):
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        rowstride = pixbuf.get_rowstride()
        channels = pixbuf.get_n_channels()
        pixels = pixbuf.get_pixels()

        if width <= 0 or height <= 0:
            return 0, 0, 0

        max_dimension = 48

        step_x = max(
            1,
            width // max_dimension,
        )

        step_y = max(
            1,
            height // max_dimension,
        )

        samples = []

        for y in range(0, height, step_y):
            row = y * rowstride

            for x in range(0, width, step_x):
                offset = row + x * channels

                red = pixels[offset]
                green = pixels[offset + 1]
                blue = pixels[offset + 2]

                samples.append(
                    (red, green, blue)
                )

        if not samples:
            return 0, 0, 0

        srgb_to_linear = _SRGB_LINEAR.__getitem__

        def rgb_to_lab(red, green, blue):
            red = srgb_to_linear(red)
            green = srgb_to_linear(green)
            blue = srgb_to_linear(blue)

            x = (
                red * 0.4124564
                + green * 0.3575761
                + blue * 0.1804375
            )

            y = (
                red * 0.2126729
                + green * 0.7151522
                + blue * 0.0721750
            )

            z = (
                red * 0.0193339
                + green * 0.1191920
                + blue * 0.9503041
            )

            x /= 0.95047
            y /= 1.00000
            z /= 1.08883

            delta = 6 / 29

            def f(value):
                if value > delta ** 3:
                    return value ** (1 / 3)

                return value / (3 * delta ** 2) + 4 / 29

            fx = f(x)
            fy = f(y)
            fz = f(z)

            return (
                116 * fy - 16,
                500 * (fx - fy),
                200 * (fy - fz),
            )

        lab_samples = []

        for red, green, blue in samples:
            lightness, a, b = rgb_to_lab(
                red,
                green,
                blue,
            )

            chroma = (
                a * a
                + b * b
            ) ** 0.5

            if lightness < 10:
                neutral = True
            elif lightness < 25:
                neutral = chroma < 5
            elif lightness < 70:
                neutral = chroma < 8
            else:
                neutral = chroma < 10

            if neutral:
                chroma_weight = 0.08
            else:
                chroma_weight = min(
                    1.0,
                    0.35 + chroma / 30.0,
                )

            lab_samples.append(
                (
                    red,
                    green,
                    blue,
                    lightness,
                    a,
                    b,
                    chroma,
                    chroma_weight,
                    neutral,
                )
            )

        chromatic_samples = [
            sample
            for sample in lab_samples
            if not sample[8]
        ]

        chromatic_ratio = (
            len(chromatic_samples)
            / len(lab_samples)
        )

        if chromatic_ratio < 0.08:
            neutral_samples = [
                sample
                for sample in lab_samples
                if sample[8]
            ]

            if not neutral_samples:
                return 0, 0, 0

            total = len(neutral_samples)

            return (
                round(
                    sum(sample[0] for sample in neutral_samples)
                    / total
                ),
                round(
                    sum(sample[1] for sample in neutral_samples)
                    / total
                ),
                round(
                    sum(sample[2] for sample in neutral_samples)
                    / total
                ),
            )

        cluster_count = min(
            7,
            max(3, len(lab_samples) // 100),
        )

        centers = []

        first = max(
            chromatic_samples,
            key=lambda item: item[7],
        )

        centers.append(
            first[3:6]
        )

        # Only the newest center can decrease a sample's nearest distance.
        def distance_to(sample, center):
            return (
                (sample[3] - center[0]) ** 2
                + (sample[4] - center[1]) ** 2
                + (sample[5] - center[2]) ** 2
            )

        nearest_distances = [distance_to(sample, centers[0]) for sample in lab_samples]
        while len(centers) < cluster_count:
            best_sample = None
            best_distance = -1
            for sample, distance in zip(lab_samples, nearest_distances):
                weighted_distance = distance * sample[7]
                if weighted_distance > best_distance:
                    best_distance = weighted_distance
                    best_sample = sample
            center = best_sample[3:6]
            centers.append(center)
            if len(centers) < cluster_count:
                for index, sample in enumerate(lab_samples):
                    distance = distance_to(sample, center)
                    if distance < nearest_distances[index]:
                        nearest_distances[index] = distance

        groups = []

        for _ in range(10):
            groups = [
                []
                for _ in centers
            ]

            for sample in lab_samples:
                nearest_index = 0
                nearest_distance = distance_to(sample, centers[0])
                for index in range(1, len(centers)):
                    distance = distance_to(sample, centers[index])
                    if distance < nearest_distance:
                        nearest_index = index
                        nearest_distance = distance

                groups[nearest_index].append(
                    sample
                )

            new_centers = []

            for index, group in enumerate(groups):
                if not group:
                    new_centers.append(
                        centers[index]
                    )
                    continue

                total_weight = sum(
                    sample[7]
                    for sample in group
                )

                if total_weight <= 0:
                    new_centers.append(
                        centers[index]
                    )
                    continue

                center_l = sum(
                    sample[3] * sample[7]
                    for sample in group
                ) / total_weight

                center_a = sum(
                    sample[4] * sample[7]
                    for sample in group
                ) / total_weight

                center_b = sum(
                    sample[5] * sample[7]
                    for sample in group
                ) / total_weight

                new_centers.append(
                    (
                        center_l,
                        center_a,
                        center_b,
                    )
                )

            if centers == new_centers:
                break
            centers = new_centers

        best_cluster = None
        best_score = -1

        for index, group in enumerate(groups):
            if not group:
                continue

            chromatic_pixels = [
                sample
                for sample in group
                if not sample[8]
            ]

            if not chromatic_pixels:
                continue

            chromatic_area = len(
                chromatic_pixels
            )

            center = centers[index]

            chroma = (
                center[1] ** 2
                + center[2] ** 2
            ) ** 0.5

            chroma_factor = (
                0.75
                + min(
                    1.0,
                    chroma / 50.0,
                ) * 0.25
            )

            score = (
                chromatic_area
                * chroma_factor
            )

            if score > best_score:
                best_score = score
                best_cluster = chromatic_pixels

        if not best_cluster:
            total = len(lab_samples)

            return (
                round(
                    sum(sample[0] for sample in lab_samples)
                    / total
                ),
                round(
                    sum(sample[1] for sample in lab_samples)
                    / total
                ),
                round(
                    sum(sample[2] for sample in lab_samples)
                    / total
                ),
            )

        total_weight = sum(
            sample[7]
            for sample in best_cluster
        )

        red = round(
            sum(
                sample[0] * sample[7]
                for sample in best_cluster
            )
            / total_weight
        )

        green = round(
            sum(
                sample[1] * sample[7]
                for sample in best_cluster
            )
            / total_weight
        )

        blue = round(
            sum(
                sample[2] * sample[7]
                for sample in best_cluster
            )
            / total_weight
        )

        return (
            red,
            green,
            blue,
        )

    def remove_missing(self, filenames):
        filenames = set(filenames)

        self.data = {
            filename: entry
            for filename, entry in self.data.items()
            if filename in filenames
        }
