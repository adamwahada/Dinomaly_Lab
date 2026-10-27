"""Find and describe dataset folder layouts.

A folder is ready for training when it has images in train/good. A folder
that is not ready can be split when it has a good and a bad image folder.

A multi-class dataset, as in the official Dinomaly2 repository, is a folder of category folders, each one a
ready dataset (<category>/train/good, <category>/test/good, <category>/test/bad). One model is trained on all
the categories' training images; every category is evaluated on its own. A folder of datasets is not the same
thing, so the platform only treats a folder as multi-class when it has the hidden marker below (the dataset
builder writes it).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}
CATEGORIES_MARKER = ".dinomaly-categories.json"
GOOD_NAMES = ("good", "ok", "normal")
BAD_NAMES = ("bad", "anomaly", "anomalie", "anomalies", "defect", "defects", "ng")


def inside(path: Path, root: Path) -> Path:
    """Resolve `path` (following symlinks) and require it to stay under `root`."""
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError(f"Path must stay inside {root}") from error
    return resolved


def image_files(directory: Path) -> list[Path]:
    return sorted(
        item for item in directory.iterdir()
        if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
    )


def named_child(source: Path, names: tuple[str, ...]) -> Path | None:
    by_name = {child.name.lower(): child for child in source.iterdir() if child.is_dir()}
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def count_images(directory: Path) -> int:
    """Count images under a folder. Mask folders (ground_truth) are left out of parent totals."""
    total = 0
    for _current, dirnames, filenames in os.walk(directory):
        dirnames[:] = [
            name for name in dirnames
            if not name.startswith(".") and name != "ground_truth"
        ]
        for name in filenames:
            if Path(name).suffix.lower() in IMAGE_SUFFIXES:
                total += 1
        if total > 200000:
            break
    return total


def has_images(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    return any(
        item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
        for item in directory.iterdir()
    )


def image_count(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    return len(image_files(directory))


def flat_dataset_is_ready(path: Path) -> bool:
    return (path / "train" / "good").is_dir() and has_images(path / "train" / "good")


def dataset_categories(path: Path) -> list[str]:
    """The category folders of a multi-class dataset, in order, or [] for any other folder.

    The folder needs the marker and a category is only listed when it is a ready dataset of its own. A folder with
    a train/ folder of its own is a plain dataset, whatever the marker says.
    """
    marker = path / CATEGORIES_MARKER
    try:
        if (path / "train").exists() or marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 65536:
            return []
        listed = json.loads(marker.read_text()).get("categories")
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(listed, list):
        return []
    names = []
    for name in listed:
        if (isinstance(name, str) and name and name not in names and not name.startswith(".")
                and Path(name).name == name and not (path / name).is_symlink()
                and flat_dataset_is_ready(path / name)):
            names.append(name)
    return names


def write_categories_marker(path: Path, categories: list[str]) -> None:
    """Mark `path` as a multi-class dataset made of these category folders."""
    temporary = path / (CATEGORIES_MARKER + ".tmp")
    temporary.write_text(json.dumps({"categories": list(categories)}, indent=2) + "\n")
    os.replace(temporary, path / CATEGORIES_MARKER)


def dataset_is_ready(path: Path) -> bool:
    return flat_dataset_is_ready(path) or bool(dataset_categories(path))


def dataset_counts(path: Path) -> dict:
    """train/good, test/good, test/bad and mask images of a ready dataset; a multi-class one adds its categories up
    and lists them."""
    categories = dataset_categories(path)
    if not categories:
        return {"train_good": image_count(path / "train" / "good"), "test_good": image_count(path / "test" / "good"),
                "test_bad": image_count(path / "test" / "bad"), "masks": image_count(path / "ground_truth" / "bad"),
                "categories": []}
    each = [dataset_counts(path / name) for name in categories]
    return {**{key: sum(item[key] for item in each) for key in ("train_good", "test_good", "test_bad", "masks")},
            "categories": [{"name": name, **{key: item[key] for key in ("train_good", "test_good", "test_bad", "masks")}}
                           for name, item in zip(categories, each)]}


def dataset_state(path: Path) -> str:
    """"ready" (train/good has images), "needs_split" (a good and a bad image folder to split into
    the training layout), or "other" (neither: the folder has to be arranged first)."""
    if dataset_is_ready(path):
        return "ready"
    good, bad = named_child(path, GOOD_NAMES), named_child(path, BAD_NAMES)
    if good is not None and has_images(good) and bad is not None and has_images(bad):
        return "needs_split"
    return "other"


def ready_ancestor(path: Path, root: Path) -> Path | None:
    """Nearest parent that is already a ready train/test dataset, if any."""
    current = path.resolve()
    root = root.resolve()
    while current != root and root in current.parents:
        parent = current.parent
        if dataset_is_ready(parent):
            return parent
        current = parent
    return None


def layout_root_for(path: Path, root: Path) -> Path:
    if dataset_is_ready(path):
        return path
    return ready_ancestor(path, root) or path


def layout_status(path: Path, root: Path) -> dict:
    ready = dataset_is_ready(path)
    inside_ready = ready_ancestor(path, root)
    good = named_child(path, GOOD_NAMES)
    bad = named_child(path, BAD_NAMES)
    good_ok = good is not None and has_images(good)
    bad_ok = bad is not None and has_images(bad)
    return {
        "ready": ready,
        "inside_ready": str(inside_ready.relative_to(root)) if inside_ready else None,
        "can_split": (not ready) and inside_ready is None and good_ok and bad_ok,
        "needs_choice": False,
        "good_folder": good.name if good_ok else None,
        "bad_folder": bad.name if bad_ok else None,
        "image_folders": [],
    }


def list_ready_datasets(root: Path) -> list[dict]:
    """Folders that already have train/good and can be trained as they are."""
    ready = []
    for dirpath, dirnames, _filenames in os.walk(root):
        current = Path(dirpath)
        if any(part.startswith(".") for part in current.relative_to(root).parts):
            dirnames[:] = []
            continue
        if dataset_is_ready(current):
            ready.append({
                "path": str(current),
                "relative": str(current.relative_to(root)),
                "name": current.name,
                **dataset_counts(current),
            })
            dirnames[:] = []
            continue
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]
    ready.sort(key=lambda item: item["relative"].lower())
    return ready
