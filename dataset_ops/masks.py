"""Match ground-truth masks to images, and draw masks from bounding boxes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw

from dataset_ops.layout import IMAGE_SUFFIXES, image_files


def mask_directory(root: Path) -> Path | None:
    for relative in (("ground_truth", "bad"), ("ground_truth", "anomaly"), ("ground_truth", "anomalies")):
        candidate = root.joinpath(*relative)
        if candidate.is_dir() and any(item.is_file() for item in candidate.iterdir()):
            return candidate
    return None


def find_mask_for_image(mask_dir: Path, image: Path) -> Path | None:
    stem = image.stem
    for suffix in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", "_mask.png", "_mask.jpg"):
        candidate = mask_dir / f"{stem}{suffix}"
        if candidate.is_file():
            return candidate
    matches = sorted(
        item for item in mask_dir.iterdir()
        if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
        and (item.stem == stem or item.stem.startswith(f"{stem}_") or item.stem.endswith(f"_{stem}"))
    )
    return matches[0] if matches else None


def bad_image_directory(root: Path) -> Path | None:
    for relative in (("test", "bad"), ("test", "anomalie"), ("test", "anomaly"), ("test", "anomalies")):
        candidate = root.joinpath(*relative)
        if candidate.is_dir() and image_files(candidate):
            return candidate
    return None


def mask_candidates(source: Path, bad_dir: Path, image: Path) -> list[Path]:
    """Existing masks for a bad image in an unsplit source folder."""
    stem = image.stem
    candidates = [
        source / "ground_truth" / "bad" / f"{stem}.png",
        source / "ground_truth" / bad_dir.name / f"{stem}.png",
        source / "masks" / f"{stem}.png",
        bad_dir / f"{stem}.png",
    ]
    return [path for path in candidates if path.is_file() and path.resolve() != image.resolve()]


def load_box_manifest(source: Path) -> dict[str, list[dict]] | None:
    """The single JSON list of {name, bboxes} next to the images, if there is exactly one."""
    manifests = []
    for path in sorted(source.glob("*.json")):
        try:
            payload = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, list):
            continue
        entries = {
            entry["name"]: entry.get("bboxes", [])
            for entry in payload
            if isinstance(entry, dict) and "name" in entry and "bboxes" in entry
        }
        if entries:
            manifests.append((path, entries))
    if len(manifests) == 1:
        print(f"Using bounding boxes from {manifests[0][0].name}")
        return manifests[0][1]
    return None


def create_mask(image_path: Path, boxes: list[dict], mask_path: Path) -> None:
    """Draw filled boxes given in percent of the image size."""
    with Image.open(image_path) as image:
        width, height = image.size
    mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask)
    for box in boxes:
        x = float(box["x"]) / 100.0 * width
        y = float(box["y"]) / 100.0 * height
        box_width = float(box["width"]) / 100.0 * width
        box_height = float(box["height"]) / 100.0 * height
        left = max(0, min(width - 1, round(x)))
        top = max(0, min(height - 1, round(y)))
        right = max(left, min(width - 1, round(x + box_width)))
        bottom = max(top, min(height - 1, round(y + box_height)))
        draw.rectangle((left, top, right, bottom), fill=255)
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    mask.save(mask_path, format="PNG")


def write_masks(
    source: Path,
    bad_dir: Path,
    bad_images: list[Path],
    destination: Path,
    manifest: dict[str, list[dict]] | None,
) -> int:
    written = 0
    for image in bad_images:
        target = destination / "ground_truth" / "bad" / f"{image.stem}.png"
        existing = mask_candidates(source, bad_dir, image)
        if existing:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(existing[0], target)
            written += 1
            continue
        if manifest is not None and image.name in manifest:
            create_mask(image, manifest[image.name], target)
            written += 1
    return written
