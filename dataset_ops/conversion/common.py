"""Shared workflow for writing a colour-converted copy of a dataset.

Each conversion (HS, HSV, Hue, Lab A) writes a sibling folder `{name}_{suffix}`
that mirrors the source layout: images are converted and saved as 3-channel
files, ground-truth masks and other files are copied unchanged, and a
`preview/` folder holds RGB | converted side-by-side pairs.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".JPG", ".JPEG", ".PNG"}
MASK_DIR_NAMES = {"ground_truth"}
CONVERTED_SUFFIXES = ("_hsv", "_hs", "_lab_a", "_hue")


@dataclass(frozen=True)
class Conversion:
    suffix: str                                  # "hs" -> folder {name}_hs
    transform: Callable[[Image.Image], Image.Image]
    title: str                                   # first line printed by the command
    copied_names: frozenset[str]                 # summary/audit files copied as they are
    summary_fields: dict = field(default_factory=dict)
    note: str = ""
    extra_lines: tuple[str, ...] = ()
    skip_converted_leftovers: bool = False       # ignore nested *_hs/*_hsv/*_lab_a/*_hue and preview/


class ConversionError(Exception):
    pass


def ask(prompt: str, default=None, cast=str):
    suffix = f" [{default}]" if default is not None else ""
    while True:
        value = input(f"{prompt}{suffix}: ").strip()
        if not value and default is not None:
            return default
        if value:
            try:
                return cast(value)
            except ValueError:
                print(f"Please enter a valid {cast.__name__}.")
        else:
            print("This value is required.")


def is_image(path: Path) -> bool:
    return path.is_file() and path.suffix in IMAGE_SUFFIXES


def layout_root(source: Path) -> Path:
    nested = source / "pcb"
    return nested if nested.is_dir() else source


def resolve_source(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Path does not exist: {path}")
    layout = layout_root(path)
    if not any(is_image(item) for item in layout.rglob("*")):
        raise FileNotFoundError(f"No images found under {layout}")
    return path


def destination_for(source: Path, conversion: Conversion) -> Path:
    return source.parent / f"{source.name}_{conversion.suffix}"


def is_under_mask_tree(relative: Path) -> bool:
    parts = relative.parts
    if parts and parts[0] == ".trash":  # the deleted box: .trash/<id>/mask/<file> is a mask, .trash/<id>/image/<file> an image
        return len(parts) > 2 and parts[2] == "mask"
    return bool(parts) and parts[0] in MASK_DIR_NAMES


def convert_or_copy(conversion: Conversion, source_file: Path, destination_file: Path, relative: Path) -> str:
    destination_file.parent.mkdir(parents=True, exist_ok=True)
    if is_under_mask_tree(relative) or not is_image(source_file):
        shutil.copy2(source_file, destination_file)
        return "copied"
    with Image.open(source_file) as image:
        converted = conversion.transform(image)
        suffix = source_file.suffix.lower()
        if suffix in {".jpg", ".jpeg"}:
            converted.save(destination_file, format="JPEG", quality=95, subsampling=0)
        elif suffix == ".png":
            converted.save(destination_file, format="PNG")
        else:
            converted.save(destination_file)
    return "converted"


def collect_preview_candidates(source_layout: Path, max_pairs: int) -> list[Path]:
    preferred = [
        source_layout / "test" / "bad",
        source_layout / "test" / "good",
        source_layout / "train" / "good",
        source_layout / "anomalie",
        source_layout / "anomaly",
        source_layout / "bad",
        source_layout / "good",
        source_layout,
    ]
    candidates: list[Path] = []
    seen: set[Path] = set()
    for folder in preferred:
        if not folder.is_dir():
            continue
        # The layout root is searched recursively; named folders only directly.
        paths = (
            sorted(p for p in folder.rglob("*") if is_image(p))
            if folder == source_layout
            else sorted(p for p in folder.iterdir() if is_image(p))
        )
        for path in paths:
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            candidates.append(path)
            if len(candidates) >= max_pairs:
                return candidates
    return candidates


def write_previews(conversion: Conversion, source_layout: Path, destination: Path, max_pairs: int = 12) -> list[str]:
    preview_dir = destination / "preview"
    preview_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for index, source_path in enumerate(collect_preview_candidates(source_layout, max_pairs), start=1):
        with Image.open(source_path) as image:
            rgb = image.convert("RGB")
            converted = conversion.transform(rgb)
            gap = 16
            sheet = Image.new("RGB", (rgb.width * 2 + gap, rgb.height), (255, 255, 255))
            sheet.paste(rgb, (0, 0))
            sheet.paste(converted, (rgb.width + gap, 0))
            out = preview_dir / f"{index:02d}_{source_path.stem}_rgb_vs_{conversion.suffix}.jpg"
            sheet.save(out, quality=92)
            written.append(str(out))
    return written


def _leftover(relative: Path) -> bool:
    return any(part.endswith(CONVERTED_SUFFIXES) or part == "preview" for part in relative.parts)


def convert_tree(conversion: Conversion, source_layout: Path, destination: Path, workers: int = 1) -> tuple[int, int, int]:
    """Mirror `source_layout` into `destination`, converting its images (masks and other files are copied
    unchanged). Returns (images converted, files copied unchanged, directories mirrored)."""
    destination.mkdir(parents=True, exist_ok=True)
    files: list[tuple[Path, Path, Path]] = []
    directories = 0
    for path in sorted(source_layout.rglob("*")):
        relative = path.relative_to(source_layout)
        target = destination / relative
        if path.is_dir():
            if conversion.skip_converted_leftovers and (
                path.name.endswith(CONVERTED_SUFFIXES) or path.name == "preview"
            ):
                continue
            target.mkdir(parents=True, exist_ok=True)
            directories += 1
            continue
        if not path.is_file():
            continue
        if conversion.skip_converted_leftovers and _leftover(relative):
            continue
        files.append((path, target, relative))

    def handle(item: tuple[Path, Path, Path]) -> str:
        path, target, relative = item
        if path.name in conversion.copied_names:
            shutil.copy2(path, target)
            return "copied"
        return convert_or_copy(conversion, path, target, relative)

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(handle, files))
    else:
        outcomes = [handle(item) for item in files]
    converted = outcomes.count("converted")
    return converted, len(outcomes) - converted, directories


def convert_dataset(conversion: Conversion, source: Path) -> dict:
    """Write the converted copy next to `source` and return the summary."""
    source_layout = layout_root(source)
    destination = destination_for(source, conversion)
    if destination.exists():
        raise ConversionError(f"Destination already exists; refusing to overwrite: {destination}")

    print(f"Source:      {source}")
    print(f"Destination: {destination}")
    for line in conversion.extra_lines:
        print(line)

    converted, copied, directories = convert_tree(conversion, source_layout, destination)
    if converted == 0:
        shutil.rmtree(destination, ignore_errors=True)
        raise ConversionError(f"No images were converted under {source_layout}")

    previews = write_previews(conversion, source_layout, destination)
    summary = {
        "source": str(source),
        "destination": str(destination),
        f"images_converted_to_{conversion.suffix}": converted,
        "files_copied_unchanged": copied,
        "directories_mirrored": directories,
        **conversion.summary_fields,
        "preview_pairs": previews,
        "note": conversion.note,
    }
    (destination / f"{conversion.suffix}_conversion_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def run_command(conversion: Conversion, intro: tuple[str, ...]) -> None:
    """Interactive terminal entry point shared by the conversion modules."""
    print(conversion.title)
    for line in intro:
        print(line)
    source = resolve_source(ask("Dataset / image folder path"))
    try:
        summary = convert_dataset(conversion, source)
    except ConversionError as error:
        raise SystemExit(str(error)) from None
    print(json.dumps(summary, indent=2))
    print(f"\nDone. Open preview images under: {Path(summary['destination']) / 'preview'}")
