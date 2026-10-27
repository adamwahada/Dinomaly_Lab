from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dataset_ops.layout import BAD_NAMES, GOOD_NAMES, image_files, named_child
from dataset_ops.split import prepare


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


def choose_child(source: Path, role: str) -> Path:
    found = named_child(source, GOOD_NAMES if role == "good" else BAD_NAMES)
    if found is not None and image_files(found):
        return found
    children = [child for child in sorted(source.iterdir()) if child.is_dir()]
    names = ", ".join(child.name for child in children) or "(none)"
    print(f"Could not find a {role} folder under {source}. Subfolders: {names}")
    while True:
        name = ask(f"Folder name that contains the {role} images")
        candidate = source / name
        if candidate.is_dir() and image_files(candidate):
            return candidate
        print(f"No images found in {candidate}.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Prepare a folder for Dinomaly training.")
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("destination", nargs="?", type=Path)
    parser.add_argument("--train-percent", type=float, default=None)
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)

    source = (args.source or Path(ask("Source folder"))).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"Source folder does not exist: {source}")
    destination_default = source.parent / f"{source.name}_dinomaly"
    destination = (
        args.destination.expanduser().resolve()
        if args.destination is not None
        else Path(ask("Destination folder", destination_default)).expanduser().resolve()
    )
    train_percent = args.train_percent
    if train_percent is None:
        train_percent = ask(
            "Percentage of the good images for train/good (the rest go to test/good)",
            80,
            float,
        )
    seed = args.seed if args.seed is not None else ask("Random seed", 1, int)
    try:
        prepare(source, destination, float(train_percent), int(seed), choose=choose_child)
    except ValueError as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
