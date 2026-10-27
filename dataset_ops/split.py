"""Copy a folder of good and bad images into the Dinomaly training layout.

The source is not modified. Images are copied into:

    destination/train/good
    destination/test/good
    destination/test/bad

Good images are shuffled and split by a percentage. Every bad image is copied
to test/bad. Matching masks are copied when they already exist, or drawn when
a bounding-box JSON sits next to the images.
"""

from __future__ import annotations

import json
import random
import shutil
from collections.abc import Callable
from pathlib import Path

from dataset_ops.layout import BAD_NAMES, GOOD_NAMES, image_files, named_child
from dataset_ops.masks import load_box_manifest, write_masks

# Asked when a role folder cannot be found: (source, role) -> folder.
ChooseFolder = Callable[[Path, str], Path]


def copy_images(images: list[Path], destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for image in images:
        shutil.copy2(image, destination / image.name)


def split_good(images: list[Path], train_percent: float, seed: int) -> tuple[list[Path], list[Path]]:
    shuffled = images[:]
    random.Random(seed).shuffle(shuffled)
    if len(shuffled) == 1:
        return shuffled, []
    train_count = round(len(shuffled) * train_percent / 100.0)
    train_count = min(max(train_count, 1), len(shuffled) - 1)
    return sorted(shuffled[:train_count]), sorted(shuffled[train_count:])


def role_directory(source: Path, role: str, explicit: str | None, choose: ChooseFolder | None) -> Path:
    if explicit:
        candidate = source / explicit
        if candidate.is_dir() and image_files(candidate):
            return candidate
        raise ValueError(f"No images found in {candidate}")
    found = named_child(source, GOOD_NAMES if role == "good" else BAD_NAMES)
    if found is not None and image_files(found):
        return found
    if choose is not None:
        return choose(source, role)
    children = [child.name for child in source.iterdir() if child.is_dir()]
    raise ValueError(
        f"Could not tell which folder holds the {role} images. Folders: {', '.join(children) or '(none)'}"
    )


def prepare(
    source: Path,
    destination: Path,
    train_percent: float,
    seed: int,
    good_folder: str | None = None,
    bad_folder: str | None = None,
    choose: ChooseFolder | None = None,
) -> dict:
    if destination.exists():
        raise ValueError(f"Destination already exists; refusing to overwrite: {destination}")
    if not 0 < train_percent < 100:
        raise ValueError("Train percentage must be between 0 and 100 so both good splits get images.")

    good_dir = role_directory(source, "good", good_folder, choose)
    bad_dir = role_directory(source, "bad", bad_folder, choose)
    good_images = image_files(good_dir)
    bad_images = image_files(bad_dir)
    if not good_images:
        raise ValueError(f"No good images in {good_dir}")
    if not bad_images:
        raise ValueError(f"No bad images in {bad_dir}")

    train_good, test_good = split_good(good_images, train_percent, seed)
    manifest = load_box_manifest(source)
    print(
        f"From {len(good_images)} good images: "
        f"{len(train_good)} train/good, {len(test_good)} test/good. "
        f"All {len(bad_images)} bad images go to test/bad."
    )

    copy_images(train_good, destination / "train" / "good")
    copy_images(test_good, destination / "test" / "good")
    copy_images(bad_images, destination / "test" / "bad")
    mask_count = write_masks(source, bad_dir, bad_images, destination, manifest)

    audit = {
        "source": str(source),
        "destination": str(destination),
        "good_folder": good_dir.name,
        "bad_folder": bad_dir.name,
        "seed": seed,
        "train_percent": train_percent,
        "counts": {
            "source_good": len(good_images),
            "source_bad": len(bad_images),
            "train_good": len(train_good),
            "test_good": len(test_good),
            "test_bad": len(bad_images),
            "ground_truth_bad": mask_count,
        },
    }
    (destination / "source_audit.json").write_text(json.dumps(audit, indent=2) + "\n")
    print(json.dumps(audit["counts"], indent=2))
    print(f"Dataset ready: {destination}")
    return audit
