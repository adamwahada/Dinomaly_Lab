"""The three image groups of a dataset (train/good, test/good, test/bad), where they are, and the deleted box.

Pure folder helpers shared by the dataset browser (which says which listings can be edited) and by
services/dataset_image_service.py (which does the editing).
"""

from __future__ import annotations

from pathlib import Path

from dataset_ops.layout import dataset_categories, dataset_is_ready
from dataset_ops.masks import bad_image_directory, mask_directory

GROUPS = ("train/good", "test/good", "test/bad")
TRASH = ".trash"
BAD_FOLDERS = {"bad", "anomalie", "anomaly", "anomalies"}   # the names dataset_ops.masks accepts for test/<bad>


def group_directory(layout: Path, group: str) -> Path:
    """The folder of a group; test/bad is whichever bad folder the dataset already uses."""
    if group == "test/bad":
        return bad_image_directory(layout) or layout / "test" / "bad"
    return layout / group


def mask_folder(layout: Path) -> Path:
    return mask_directory(layout) or layout / "ground_truth" / "bad"


def trash_count(folder: Path) -> int:
    """How many entries the deleted box of a dataset folder holds (read from the disk)."""
    box = folder / TRASH
    try:
        return sum(1 for item in box.iterdir() if item.is_dir())
    except OSError:
        return 0


def image_group(folder: Path, root: Path) -> dict | None:
    """What a folder of the datasets is, for editing: {dataset, category, group} when it is exactly one image group
    (train/good, test/good or test/bad, in a ready dataset), otherwise None. `root` is the project's datasets folder."""
    try:
        parts = folder.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return None
    if not parts or parts[0].startswith("."):
        return None
    dataset = root / parts[0]
    if not dataset_is_ready(dataset):
        return None
    categories = dataset_categories(dataset)
    category = None
    inner = parts[1:]
    if categories:
        if not inner or inner[0] not in categories:
            return None
        category, inner = inner[0], inner[1:]
    group = group_of(inner)
    if group is None:
        return None
    return {"dataset": parts[0], "category": category, "group": group}


def edit_info(folder: Path, root: Path) -> dict | None:
    """The `image_edit` part of a folder listing: where the shown images are and where they may be moved."""
    found = image_group(folder, root)
    if found is None:
        return None
    return {**found, "targets": [group for group in GROUPS if group != found["group"]],
            "trash": trash_count(root / found["dataset"])}


def group_of(parts: tuple[str, ...]) -> str | None:
    if len(parts) != 2:
        return None
    split, kind = parts[0], parts[1].lower() if parts[0] == "test" else parts[1]
    if split == "train" and kind == "good":
        return "train/good"
    if split == "test" and kind == "good":
        return "test/good"
    if split == "test" and kind in BAD_FOLDERS:
        return "test/bad"
    return None
