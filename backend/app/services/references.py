"""What stored records say about a dataset, checkpoint or session, rewritten when it is renamed.

A record names an asset by a path (".../datasets/<name>/...", ".../checkpoints/<name>.pth", ".../experiments/<name>")
or, for checkpoints, by a plain name field. Paths are matched by their folder, whatever sits in front of it (the
container path, the host path, an older location), so old records follow too; a path under the data root but in
another project is never touched. Only the named fields and path values are rewritten, never free text.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

MAX_JSON_BYTES = 8 * 1024 * 1024
NAME_FIELDS = ("checkpoint_name", "resolved_checkpoint_name")   # requested_checkpoint_name is what was asked: history


@dataclass
class Renaming:
    """Folder components to rename in paths ((anchor, old, new): the component after `anchor`), and plain checkpoint
    names ({old: new}) in the named fields."""

    components: list[tuple[str, str, str]] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    # Paths under `data_root` must also be under `project_root` to be touched.
    data_root: str = ""
    project_root: str = ""

    def path(self, value: str) -> str:
        if "/" not in value or (self.data_root and value.startswith(self.data_root + "/")
                                and value != self.project_root and not value.startswith(self.project_root + "/")):
            return value
        parts = value.split("/")
        for index in range(len(parts) - 1):
            for anchor, old, new in self.components:
                if parts[index] == anchor and parts[index + 1] == old:
                    parts[index + 1] = new
        return "/".join(parts)

    def value(self, value, key: str | None = None):
        """`value` with every path and named field rewritten (dicts and lists are walked)."""
        if isinstance(value, str):
            if key in NAME_FIELDS and value in self.names:
                return self.names[value]
            return self.path(value)
        if isinstance(value, dict):
            return {name: self.value(item, name) for name, item in value.items()}
        if isinstance(value, list):
            return [self.value(item) for item in value]
        return value


def json_files(roots: list[tuple[Path, int]]) -> Iterator[Path]:
    """The small .json files under each (folder, depth); hidden names and links are skipped."""
    for root, depth in roots:
        if not root.is_dir():
            continue
        base = len(root.parts)
        for current, directories, names in os.walk(root):
            if len(Path(current).parts) - base >= depth:
                directories[:] = []
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in names:
                path = Path(current, name)
                if name.endswith(".json") and not name.startswith(".") and not path.is_symlink():
                    try:
                        if path.stat().st_size <= MAX_JSON_BYTES:
                            yield path
                    except OSError:
                        continue


@dataclass
class FileChange:
    """A file to write; `before` is its current content, or None when the file is new."""

    path: Path
    before: bytes | None
    after: str


def plan_json_changes(paths: Iterator[Path], renaming: Renaming) -> list[FileChange]:
    """The files whose content would change, with the new text (nothing is written)."""
    changes = []
    seen: set[Path] = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            before = path.read_bytes()
            payload = json.loads(before)
        except (OSError, ValueError):
            continue
        if not isinstance(payload, (dict, list)):
            continue
        updated = renaming.value(payload)
        if updated != payload:
            changes.append(FileChange(path, before, json.dumps(updated, indent=2) + "\n"))
    return changes


def write_atomically(path: Path, data: str | bytes) -> None:
    temporary = path.with_name(f".{path.name}.renaming")
    temporary.write_bytes(data.encode() if isinstance(data, str) else data)
    try:
        shutil.copymode(path, temporary) if path.exists() else None
    except OSError:
        pass
    os.replace(temporary, path)


def apply_changes(changes: list[FileChange], undo: list[Callable[[], None]]) -> None:
    """Write the new content of each file; `undo` collects what puts the old content back (or removes a new file)."""
    for change in changes:
        write_atomically(change.path, change.after)
        if change.before is None:
            change.path.chmod(0o664)  # a file of the shared group, like the others
            undo.append(lambda change=change: change.path.unlink(missing_ok=True))
        else:
            undo.append(lambda change=change: write_atomically(change.path, change.before))
