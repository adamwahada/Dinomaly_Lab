"""Merge several datasets into one new dataset.

The datasets that go together are the biggest group with the same structure (ties go to the group that holds the
dataset listed first): all plain train/test datasets, or all multi-class ones with the same categories, with the same
colour conversion and the same ground-truth masks situation. A dataset that does not fit, or is not a ready dataset,
is left out and the reason is returned; the others are merged. The sources are only read.

A file that already exists in the merged dataset (the same name in two sources) is copied as <dataset>__<name>, and
its mask with it, so nothing is overwritten. Masks are matched to images the way the trainer matches them
(ground_truth/bad/<image name>.png or .bmp).
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .clone import detect_color_mode, now_utc
from .layout import dataset_categories, flat_dataset_is_ready, image_files, write_categories_marker

SPLITS = (("train", "good"), ("test", "good"), ("test", "bad"))
MASK_SUFFIXES = (".png", ".bmp")
# What a plain dataset may hold next to train/test/ground_truth without being changed by a merge: files only.
KNOWN_FOLDERS = {"train": {"good"}, "test": {"good", "bad"}, "ground_truth": {"bad"}}


@dataclass
class Source:
    name: str
    path: Path
    kind: str = "invalid"                       # "flat", "multi" or "invalid"
    categories: tuple[str, ...] = ()
    color_mode: str | None = None
    masks: str = "none"                         # "none", "all" or "partial": test/bad images that have a mask
    counts: dict = field(default_factory=dict)
    problem: str | None = None

    @property
    def signature(self) -> tuple:
        return (self.kind, self.categories, self.color_mode, self.masks)

    def describe(self) -> str:
        kind = f"multi-class ({', '.join(self.categories)})" if self.kind == "multi" else "a single dataset"
        masks = {"all": "with masks", "none": "without masks", "partial": "with masks for some anomalies only"}[self.masks]
        return f"{kind}, {'RGB' if not self.color_mode else self.color_mode.upper()} colours, {masks}"


@dataclass
class MergePlan:
    merged: list[Source]
    skipped: list[tuple[Source, str]]

    @property
    def kind(self) -> str:
        return self.merged[0].kind

    @property
    def categories(self) -> tuple[str, ...]:
        return self.merged[0].categories

    def report(self) -> dict:
        return {
            "kind": self.kind,
            "categories": list(self.categories),
            "color_mode": self.merged[0].color_mode,
            "masks": self.merged[0].masks,
            "merged": [{"name": item.name, "counts": item.counts} for item in self.merged],
            "not_merged": [{"name": item.name, "reason": reason} for item, reason in self.skipped],
            "counts": {key: sum(item.counts.get(key, 0) for item in self.merged)
                       for key in ("train_good", "test_good", "test_bad", "masks")},
        }


def mask_for(mask_dir: Path, image: Path) -> Path | None:
    for suffix in MASK_SUFFIXES:
        candidate = mask_dir / f"{image.stem}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _inspect_flat(path: Path) -> tuple[dict, str, str | None]:
    """(counts, masks state, problem) of a plain dataset folder."""
    extra = []
    for child in sorted(path.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.name not in KNOWN_FOLDERS:
            extra.append(child.name)
            continue
        extra.extend(f"{child.name}/{inner.name}" for inner in sorted(child.iterdir())
                     if inner.is_dir() and inner.name not in KNOWN_FOLDERS[child.name] and not inner.name.startswith("."))
    if extra:
        return {}, "none", f"it has folders a merge cannot carry over ({', '.join(extra[:4])}{'…' if len(extra) > 4 else ''})"
    bad = image_files(path / "test" / "bad") if (path / "test" / "bad").is_dir() else []
    mask_dir = path / "ground_truth" / "bad"
    matched = sum(1 for image in bad if mask_dir.is_dir() and mask_for(mask_dir, image))
    masks = "none" if matched == 0 else "all" if matched == len(bad) else "partial"
    counts = {
        "train_good": len(image_files(path / "train" / "good")),
        "test_good": len(image_files(path / "test" / "good")) if (path / "test" / "good").is_dir() else 0,
        "test_bad": len(bad),
        "masks": matched,
    }
    return counts, masks, None


def inspect_source(name: str, path: Path) -> Source:
    source = Source(name=name, path=path)
    categories = dataset_categories(path)
    if categories:
        other = sorted(child.name for child in path.iterdir()
                       if child.is_dir() and not child.name.startswith(".") and child.name not in categories)
        if other:
            source.problem = f"it has folders next to its categories that a merge cannot carry over ({', '.join(other[:4])})"
            return source
        parts = [_inspect_flat(path / category) for category in categories]
        problem = next((f"{category}: {item[2]}" for category, item in zip(categories, parts) if item[2]), None)
        if problem:
            source.problem = problem
            return source
        states = {item[1] for item in parts}
        source.kind, source.categories = "multi", tuple(sorted(categories))
        source.masks = states.pop() if len(states) == 1 else "partial"
        source.counts = {key: sum(item[0][key] for item in parts) for key in parts[0][0]}
    elif flat_dataset_is_ready(path):
        counts, masks, problem = _inspect_flat(path)
        if problem:
            source.problem = problem
            return source
        source.kind, source.masks, source.counts = "flat", masks, counts
    else:
        source.problem = "it is not a ready dataset (it needs train/good images; split it first)"
        return source
    source.color_mode = detect_color_mode(path)
    return source


def _difference(source: Source, reference: Source) -> str:
    if source.kind != reference.kind:
        return f"it is {source.describe()}, the datasets merged are {reference.describe()}"
    if source.categories != reference.categories:
        return (f"its categories ({', '.join(source.categories)}) differ from the merged ones "
                f"({', '.join(reference.categories)})")
    if source.color_mode != reference.color_mode:
        return (f"its images are {'RGB' if not source.color_mode else source.color_mode.upper()}, "
                f"the merged ones are {'RGB' if not reference.color_mode else reference.color_mode.upper()}")
    return f"its masks differ: it is {source.describe()}, the merged ones are {reference.describe()}"


def plan_merge(sources: list[Source]) -> MergePlan:
    """The group of sources to merge and the ones left out with their reasons. Raises ValueError when no two
    datasets have the same structure."""
    groups: dict[tuple, list[Source]] = {}
    for source in sources:
        if source.problem is None:
            groups.setdefault(source.signature, []).append(source)
    if not groups:
        raise ValueError("None of these datasets can be merged: " + "; ".join(f"{s.name}: {s.problem}" for s in sources))
    first = {signature: min(sources.index(item) for item in members) for signature, members in groups.items()}
    best = max(groups, key=lambda signature: (len(groups[signature]), -first[signature]))
    merged = groups[best]
    if len(merged) < 2:
        raise ValueError("No two of these datasets have the same structure, so nothing was merged. "
                         + "; ".join(f"{s.name} is {s.describe()}" if s.problem is None else f"{s.name}: {s.problem}"
                                     for s in sources))
    skipped = [(source, source.problem or _difference(source, merged[0])) for source in sources if source not in merged]
    return MergePlan(merged=merged, skipped=skipped)


# -- building ----------------------------------------------------------------------------------------------------

def _unique(name: str, label: str, taken: set[str], key) -> str:
    if key(name) not in taken:
        return name
    candidate = f"{label}__{name}"
    counter = 2
    while key(candidate) in taken:
        candidate = f"{label}__{counter}__{name}"
        counter += 1
    return candidate


def _merge_flat(sources: list[tuple[str, Path]], destination: Path) -> dict:
    renamed: list[dict] = []
    counts = {"train_good": 0, "test_good": 0, "test_bad": 0, "masks": 0}
    for split, kind in SPLITS:
        target = destination / split / kind
        target.mkdir(parents=True, exist_ok=True)
        by_stem = split == "test" and kind == "bad"          # a mask is named after the image's stem
        key = (lambda name: Path(name).stem.lower()) if by_stem else (lambda name: name.lower())
        taken: set[str] = set()
        for label, path in sources:
            folder = path / split / kind
            if not folder.is_dir():
                continue
            for image in image_files(folder):
                name = _unique(image.name, label, taken, key)
                taken.add(key(name))
                shutil.copy2(image, target / name)
                counts[f"{split}_{kind}"] += 1
                if name != image.name:
                    renamed.append({"from": f"{label}/{split}/{kind}/{image.name}", "to": f"{split}/{kind}/{name}"})
                if by_stem:
                    mask_dir = path / "ground_truth" / "bad"
                    mask = mask_for(mask_dir, image) if mask_dir.is_dir() else None
                    if mask is not None:
                        (destination / "ground_truth" / "bad").mkdir(parents=True, exist_ok=True)
                        shutil.copy2(mask, destination / "ground_truth" / "bad" / f"{Path(name).stem}{mask.suffix}")
                        counts["masks"] += 1
    return {"counts": counts, "renamed": renamed}


def build_merge(plan: MergePlan, destination: Path) -> dict:
    """Write the merged dataset into the (new, empty) folder `destination` and return its audit, also saved there as
    merge_audit.json."""
    destination.mkdir(parents=True, exist_ok=True)
    sources = [(item.name, item.path) for item in plan.merged]
    if plan.kind == "multi":
        per_category = {}
        for category in plan.categories:
            per_category[category] = _merge_flat([(name, path / category) for name, path in sources], destination / category)
        write_categories_marker(destination, list(plan.categories))
        counts = {key: sum(item["counts"][key] for item in per_category.values()) for key in ("train_good", "test_good", "test_bad", "masks")}
        renamed = [entry for item in per_category.values() for entry in item["renamed"]]
    else:
        result = _merge_flat(sources, destination)
        counts, renamed = result["counts"], result["renamed"]
    expected = plan.report()["counts"]
    if counts != expected:
        raise RuntimeError(f"The merged dataset has {counts} but the sources add up to {expected}.")
    mode = plan.merged[0].color_mode
    if mode:  # the same marker the terminal conversions leave, so the platform knows these images are converted
        (destination / f"{mode}_conversion_summary.json").write_text(json.dumps({
            "source": [item.name for item in plan.merged],
            "note": f"Merged from datasets whose images were already converted to {mode}.",
        }, indent=2) + "\n")
    audit = {
        "merged_at": now_utc(),
        **plan.report(),
        "counts": counts,
        "files_renamed": len(renamed),
        "renamed_examples": renamed[:50],
        "note": "Files that had the same name in two datasets were copied as <dataset>__<name>.",
    }
    (destination / "merge_audit.json").write_text(json.dumps(audit, indent=2) + "\n")
    return audit
