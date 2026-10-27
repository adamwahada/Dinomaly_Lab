"""The YOLO zone detectors of a project: its `yolo_models/*.pt` files and the classes each one detects.

A model's classes are read by loading it in a separate process (it needs ultralytics, which the API process does not
import) and kept in a small hidden file next to it, valid while the model file's size and date are the same.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

CLASSES_TIMEOUT_SECONDS = 180


def read_classes(path: Path) -> list[str]:
    """The classes the model detects, by loading it in a fresh process."""
    done = subprocess.run([sys.executable, "-m", "dataset_ops.yolo_zones", "classes", str(path)], capture_output=True,
                          text=True, timeout=CLASSES_TIMEOUT_SECONDS, env={**os.environ})
    lines = [line for line in done.stdout.splitlines() if line.startswith("[")]
    if done.returncode != 0 or not lines:
        raise ValueError(f"The YOLO model {path.name} could not be read.")
    return [str(name) for name in json.loads(lines[-1])]


class YoloModels:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def files(self) -> list[Path]:
        if not self.folder.is_dir():
            return []
        return sorted((item for item in self.folder.glob("*.pt") if item.is_file() and not item.name.startswith(".")),
                      key=lambda item: item.name.lower())

    def classes(self, path: Path) -> list[str]:
        sidecar = path.with_name(f".{path.name}.classes.json")
        stat = path.stat()
        try:
            cached = json.loads(sidecar.read_text())
            if cached.get("size") == stat.st_size and cached.get("mtime_ns") == stat.st_mtime_ns and cached.get("classes"):
                return [str(name) for name in cached["classes"]]
        except (OSError, ValueError):
            pass
        names = read_classes(path)
        try:
            sidecar.write_text(json.dumps({"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "classes": names}) + "\n")
        except OSError:
            pass                                   # not cached: read again next time
        return names

    def listing(self) -> list[dict]:
        models = []
        for path in self.files():
            try:
                classes: list[str] | None = self.classes(path)
            except (ValueError, subprocess.SubprocessError, OSError):
                classes = None                     # unreadable: listed, but it cannot be chosen
            models.append({"name": path.name, "size_bytes": path.stat().st_size, "classes": classes})
        return models

    def resolve(self, name: object) -> tuple[Path, list[str]]:
        """The model file called `name` and its classes; ValueError when this project has no such model."""
        wanted = str(name or "")
        for path in self.files():
            if path.name == wanted:
                return path.resolve(), self.classes(path)
        raise ValueError("Choose a YOLO model of this project.")
