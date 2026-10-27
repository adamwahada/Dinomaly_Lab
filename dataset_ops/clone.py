"""Clones of a dataset: the marker that records where a copy came from, and the permissions of a new copy.

A clone is an independent copy of a dataset folder made to experiment on (for example with a colour
conversion). The marker is a hidden file in the clone's root: the upload paths refuse hidden names, so
only the platform's own clone step can create one. Originals have no marker; only a clone may be converted.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

CLONE_MARKER = ".dinomaly-clone.json"
COLOR_MODES = ("hsv", "hs", "lab_a", "hue")


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_clone_info(folder: Path) -> dict | None:
    """{"cloned_from", "converted_to", "cloned_at", "converted_at"} of a clone, or None for any other folder."""
    path = folder / CLONE_MARKER
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("cloned_from"), str):
        return None
    mode = data.get("converted_to")
    if mode is not None and mode not in COLOR_MODES:
        return None
    return {"cloned_from": data["cloned_from"], "converted_to": mode,
            "cloned_at": str(data.get("cloned_at") or ""), "converted_at": str(data.get("converted_at") or "")}


def detect_color_mode(folder: Path) -> str | None:
    """The colour conversion a dataset's images have ("hsv", "hs", "lab_a" or "hue"), or None for plain RGB.

    A clone made here records it in its marker. A dataset converted with the terminal commands
    (`python -m dataset_ops.conversion.hs`, …) has the `<mode>_conversion_summary.json` they write in its
    root; when several are there (a conversion of a converted dataset), the newest one is the mode.
    """
    info = read_clone_info(folder)
    if info and info["converted_to"]:
        return info["converted_to"]
    newest: tuple[float, str] | None = None
    for mode in COLOR_MODES:
        path = folder / f"{mode}_conversion_summary.json"
        try:
            if path.is_file() and not path.is_symlink():
                stamp = path.stat().st_mtime
                if newest is None or stamp > newest[0]:
                    newest = (stamp, mode)
        except OSError:
            continue
    return newest[1] if newest else None


def write_clone_info(folder: Path, info: dict) -> None:
    path = folder / CLONE_MARKER
    temporary = folder / (CLONE_MARKER + ".tmp")
    temporary.write_text(json.dumps(info, indent=2) + "\n")
    os.replace(temporary, path)


def open_to_group(folder: Path) -> None:
    """Folders 2775 and files 664, like an upload: the shared data folder belongs to a group of people."""
    folder.chmod(0o2775)
    for current, directories, names in os.walk(folder):
        for name in directories:
            Path(current, name).chmod(0o2775)
        for name in names:
            path = Path(current, name)
            if not path.is_symlink():
                path.chmod(0o664)
