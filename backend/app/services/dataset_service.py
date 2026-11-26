"""Dataset browsing, previews, and splitting, confined to the datasets folder."""

from __future__ import annotations

import time
from pathlib import Path

from dataset_ops.clone import detect_color_mode, read_clone_info
from dataset_ops.layout import (
    BAD_NAMES, GOOD_NAMES, IMAGE_SUFFIXES, count_images, dataset_counts, dataset_state, image_count, image_files, inside, layout_root_for,
    layout_status, list_ready_datasets, named_child,
)
from dataset_ops.image_groups import edit_info
from dataset_ops.masks import bad_image_directory, find_mask_for_image, mask_directory
from dataset_ops.previews import MAX_IMAGE_BYTES, webp_anomaly_overlay, webp_view
from dataset_ops.split import prepare
from dinomaly_core.runner import dataset_summary

PREVIEW_LIMIT = 400


class DatasetService:
    def __init__(self, root: Path, cache_dir: Path) -> None:
        self.root = Path(root)
        self.cache_dir = Path(cache_dir)

    # -- paths -----------------------------------------------------------------

    def _target(self, relative: str) -> Path:
        return self.root if not relative else inside(self.root / relative, self.root)

    def _relative(self, path: Path) -> str:
        return "" if path == self.root else str(path.relative_to(self.root))

    def dataset_file(self, relative: str) -> Path:
        path = inside(self.root / relative, self.root)
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            raise FileNotFoundError("Image not found.")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise ValueError("That image is too large to preview.")
        return path

    # -- browsing ----------------------------------------------------------------

    def anomaly_review(self, target: Path, limit: int = PREVIEW_LIMIT) -> dict | None:
        """Pairs of test/bad images with ground-truth masks for zone review."""
        layout = layout_root_for(target, self.root)
        masks = mask_directory(layout)
        bad_dir = bad_image_directory(layout) if masks else None
        if bad_dir is None:
            return None
        images = []
        for image in image_files(bad_dir):
            mask = find_mask_for_image(masks, image)
            if mask is None:
                continue
            images.append({
                "name": image.name,
                "relative": str(image.relative_to(self.root)),
                "mask_relative": str(mask.relative_to(self.root)),
                "overlay": True,
            })
            if len(images) >= limit:
                break
        if not images:
            return None
        return {"dataset_relative": self._relative(layout), "image_total": len(images), "images": images}

    def folder_images(self, target: Path, limit: int = PREVIEW_LIMIT) -> dict:
        files = image_files(target)
        name = target.name.lower()
        return {
            "images": [{"name": item.name, "relative": str(item.relative_to(self.root))} for item in files[:limit]],
            "image_total": len(files),
            "image_kind": "anomaly" if name in BAD_NAMES or "anomal" in name else "images",
        }

    def folder_entry(self, child: Path) -> dict:
        """A folder of the listing: its images in total and, as a dataset, how they are split."""
        state = dataset_state(child)
        entry = {"name": child.name, "images": count_images(child), "relative": str(child.relative_to(self.root)),
                 "state": state, "train_good": 0, "test_good": 0, "test_bad": 0, "masks": 0,
                 "source_good": 0, "source_bad": 0,
                 # When a dataset folder last got its content (an upload and a split set it when they finish).
                 "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(child.stat().st_mtime)),
                 "clone": None, "color_mode": detect_color_mode(child) or "rgb", "categories": []}
        info = read_clone_info(child)
        if info:  # a copy made to experiment on: where it came from and the colour conversion it was given
            entry["clone"] = {"from": info["cloned_from"], "converted_to": detect_color_mode(child)}
        if state == "ready":
            entry.update(dataset_counts(child))  # a multi-class dataset adds its categories up and lists them
        elif state == "needs_split":
            entry.update(source_good=image_count(named_child(child, GOOD_NAMES)), source_bad=image_count(named_child(child, BAD_NAMES)))
        return entry

    def browse(self, relative: str) -> dict:
        target = self._target(relative)
        if not target.is_dir():
            raise FileNotFoundError(f"Folder not found: {target}")
        folders = [
            self.folder_entry(child)
            for child in sorted(target.iterdir(), key=lambda item: item.name.lower())
            if child.is_dir() and not child.name.startswith(".")
        ]
        status = layout_status(target, self.root)
        review = self.anomaly_review(target)
        return {
            "path": str(target),
            "relative": self._relative(target),
            "parent": None if target == self.root else str(target.parent.relative_to(self.root)),
            "folders": folders,
            "summary": dataset_summary(target) if status["ready"] else None,
            "anomaly_review": {
                "dataset_relative": review["dataset_relative"], "count": review["image_total"],
            } if review else None,
            "image_edit": edit_info(target, self.root),
            **self.folder_images(target),
            **status,
        }

    def browse_anomaly_review(self, relative: str) -> dict:
        target = self._target(relative)
        review = self.anomaly_review(target)
        if not review:
            raise FileNotFoundError("No anomaly masks are available for this dataset.")
        layout = layout_root_for(target, self.root)
        if layout == self.root or layout.parent == self.root:
            parent = None
        else:
            parent = str(layout.parent.relative_to(self.root))
        return {
            "path": str(layout),
            "relative": review["dataset_relative"],
            "parent": parent,
            "folders": [],
            "summary": None,
            "anomaly_review": {"dataset_relative": review["dataset_relative"], "count": review["image_total"]},
            "images": review["images"],
            "image_total": review["image_total"],
            "image_kind": "anomaly_zones",
            "image_edit": edit_info(layout / "test" / "bad", self.root) if bad_image_directory(layout) else None,
            "ready": False,
            "inside_ready": review["dataset_relative"] or None,
            "can_split": False,
            "needs_choice": False,
            "good_folder": None,
            "bad_folder": None,
            "image_folders": [],
        }

    def list_ready(self) -> list[dict]:
        return list_ready_datasets(self.root)

    # -- previews and splitting ---------------------------------------------------------

    def preview(self, relative: str, mask_relative: str = "") -> bytes:
        path = self.dataset_file(relative)
        if mask_relative:
            return webp_anomaly_overlay(path, self.dataset_file(mask_relative), self.cache_dir)
        return webp_view(path, self.cache_dir)

    def resolve_source(self, value: object) -> Path:
        """The folder to split: a path inside the datasets folder, absolute or relative to it."""
        text = str(value or "").strip()
        if not text:
            raise ValueError("Choose the dataset to split.")
        path = Path(text)
        return inside(path if path.is_absolute() else self.root / path, self.root)

    def split(self, payload: dict) -> dict:
        source = self.resolve_source(payload.get("source"))
        destination_name = str(payload.get("destination_name") or "").strip().strip("/")
        if not destination_name or ".." in Path(destination_name).parts:
            raise ValueError("Enter a new folder name for the split dataset.")
        destination = inside(self.root / destination_name, self.root)
        return prepare(
            source,
            destination,
            float(payload.get("train_percent")),
            int(payload.get("seed", 1)),
            good_folder=payload.get("good_folder") or None,
            bad_folder=payload.get("bad_folder") or None,
        )
