"""WebP previews of dataset images, cached by file identity."""

from __future__ import annotations

import hashlib
from pathlib import Path

MAX_IMAGE_BYTES = 40 * 1024 * 1024


def _cached(cache_dir: Path, key: str, render) -> bytes:
    cache = cache_dir / f"{hashlib.sha1(key.encode()).hexdigest()}.webp"
    if cache.is_file():
        return cache.read_bytes()
    data = render()
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    except OSError:
        pass
    return data


def _encode(image, quality: int) -> bytes:
    import cv2

    ok, encoded = cv2.imencode(".webp", image, [int(cv2.IMWRITE_WEBP_QUALITY), quality])
    if not ok:
        raise RuntimeError("Could not encode image.")
    return encoded.tobytes()


def webp_view(path: Path, cache_dir: Path) -> bytes:
    """One WebP used by both the folder grid and the inspection window."""
    stat = path.stat()
    if path.suffix.lower() == ".webp" and stat.st_size <= 1_500_000:
        return path.read_bytes()

    def render() -> bytes:
        import cv2

        image = cv2.imread(str(path), cv2.IMREAD_REDUCED_COLOR_4)
        if image is None:
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise FileNotFoundError("Image could not be read.")
        return _encode(image, 65)

    return _cached(cache_dir, f"view4:{path}:{stat.st_mtime_ns}:{stat.st_size}", render)


def webp_anomaly_overlay(image_path: Path, mask_path: Path, cache_dir: Path) -> bytes:
    """Preview with anomaly zones outlined from the ground-truth mask."""
    image_stat = image_path.stat()
    mask_stat = mask_path.stat()

    def render() -> bytes:
        import cv2

        image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if image is None:
            raise FileNotFoundError("Image could not be read.")
        mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise FileNotFoundError("Mask could not be read.")
        if mask.shape[:2] != image.shape[:2]:
            mask = cv2.resize(mask, (image.shape[1], image.shape[0]), interpolation=cv2.INTER_NEAREST)
        _, binary = cv2.threshold(mask, 0, 255, cv2.THRESH_BINARY)
        if int(binary.max()) == 0:
            binary = mask
        color = image.copy()
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if width * height < 4:
                continue
            cv2.rectangle(color, (x, y), (x + width - 1, y + height - 1), (0, 220, 255), 2)
        max_edge = 1600
        height, width = color.shape[:2]
        scale = min(1.0, max_edge / max(height, width))
        if scale < 1.0:
            color = cv2.resize(color, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)
        return _encode(color, 72)

    key = (
        f"overlay3:{image_path}:{image_stat.st_mtime_ns}:{image_stat.st_size}:"
        f"{mask_path}:{mask_stat.st_mtime_ns}:{mask_stat.st_size}"
    )
    return _cached(cache_dir, key, render)
