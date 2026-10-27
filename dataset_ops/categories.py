"""Make a folder of ready datasets one multi-class dataset.

    python -m dataset_ops.categories <folder> [category ...]

Every category is a subfolder that is a ready dataset (train/good, test/good, test/bad). Without names, all the
ready subfolders are used. The folder is marked (hidden .dinomaly-categories.json) so the platform trains one model
on all the categories' training images and evaluates each category on its own, like the official Dinomaly2 run.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .layout import CATEGORIES_MARKER, dataset_categories, flat_dataset_is_ready, write_categories_marker


def mark_categories(folder: Path, names: list[str] | None = None) -> list[str]:
    """Mark `folder` as multi-class and return its categories. Raises ValueError when it cannot be one."""
    if not folder.is_dir():
        raise ValueError(f"Not a folder: {folder}")
    if (folder / "train").exists():
        raise ValueError(f"{folder} has its own train folder, so it is a plain dataset, not a folder of categories.")
    ready = sorted((child.name for child in folder.iterdir()
                    if child.is_dir() and not child.name.startswith(".") and flat_dataset_is_ready(child)),
                   key=str.lower)
    chosen = names or ready
    missing = [name for name in chosen if name not in ready]
    if missing:
        raise ValueError(f"Not ready datasets (need train/good images): {', '.join(missing)}")
    if not chosen:
        raise ValueError(f"{folder} has no subfolder with train/good images.")
    write_categories_marker(folder, chosen)
    return dataset_categories(folder)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("categories", nargs="*", help=f"subfolders to use (default: all ready ones); marker {CATEGORIES_MARKER}")
    args = parser.parse_args()
    for name in mark_categories(args.folder.resolve(), args.categories or None):
        print(name)


if __name__ == "__main__":
    main()
