"""Where a project's files live: <data_root>/<client slug>/<project slug>/{datasets,checkpoints,experiments,yolo_models}.

Slugs are folder names made from the client and project names when they are
created (capitalisation kept, anything but letters, digits, ".", "_" and "-"
replaced by "_") and never change afterwards, so renaming a client or project
never moves files. Every path is resolved and checked to stay under the data
root.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from dataset_ops.layout import inside

SLUG_MAX_LENGTH = 64
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# The pre-project layout kept these folders at the top of the data root, so no
# client folder may take their names (it would look like an unmigrated layout).
RESERVED_CLIENT_SLUGS = frozenset({"datasets", "checkpoints", "experiments"})
ASSET_KINDS = ("datasets", "checkpoints", "experiments")
PROJECT_FOLDERS = (*ASSET_KINDS, "yolo_models")     # yolo_models: the zone detectors post-processing can use


def slugify(name: str) -> str:
    """A folder name for `name`: "Globex" -> "Globex", "Demo project / v2" -> "Demo_project_v2"."""
    ascii_name = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_name.strip())
    slug = re.sub(r"_{2,}", "_", slug).strip("._-")[:SLUG_MAX_LENGTH].rstrip("._-")
    if not slug:
        raise ValueError("The name needs at least one letter or digit.")
    return slug


def check_slug(slug: str, *, client: bool = False) -> str:
    if not SLUG_RE.match(slug or "") or ".." in slug:
        raise ValueError(f"Invalid storage folder name: {slug!r}")
    if client and slug.lower() in RESERVED_CLIENT_SLUGS:
        raise ValueError(f"{slug!r} is reserved; choose another client name.")
    return slug


@dataclass(frozen=True)
class ProjectStorage:
    data_root: Path
    client_slug: str
    project_slug: str

    @classmethod
    def at(cls, data_root: Path, client_slug: str, project_slug: str) -> "ProjectStorage":
        check_slug(client_slug, client=True)
        check_slug(project_slug)
        return cls(Path(data_root).resolve(), client_slug, project_slug)

    @property
    def root(self) -> Path:
        return inside(self.data_root / self.client_slug / self.project_slug, self.data_root)

    @property
    def datasets(self) -> Path:
        return self.root / "datasets"

    @property
    def checkpoints(self) -> Path:
        return self.root / "checkpoints"

    @property
    def experiments(self) -> Path:
        return self.root / "experiments"

    @property
    def yolo_models(self) -> Path:
        return self.root / "yolo_models"

    def ensure(self) -> "ProjectStorage":
        """Make the project's folders, with the data root's permissions (e.g. group-writable
        and setgid, so terminal users of the group can write runs into them)."""
        self.data_root.mkdir(parents=True, exist_ok=True)
        mode = self.data_root.stat().st_mode & 0o7777
        for folder in (self.root.parent, self.root, *(self.root / kind for kind in PROJECT_FOLDERS)):
            if not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)
                folder.chmod(mode)
        return self

    def owns(self, path: Path | str) -> bool:
        """True when `path` (symlinks followed) is inside this project's folder."""
        try:
            inside(Path(path), self.root)
        except ValueError:
            return False
        return True

    def has_files(self) -> bool:
        root = self.root
        return root.is_dir() and any(item.is_file() or item.is_symlink() for item in root.rglob("*"))


def project_containing(data_root: Path, path: Path | str, kind: str) -> ProjectStorage | None:
    """The project whose `kind` folder ("datasets", "checkpoints", "experiments") holds `path`
    (symlinks followed)."""
    data_root = Path(data_root).resolve()
    try:
        parts = Path(path).expanduser().resolve().relative_to(data_root).parts
    except ValueError:
        return None
    if len(parts) < 3 or parts[2] != kind:
        return None
    try:
        return ProjectStorage.at(data_root, parts[0], parts[1])
    except ValueError:
        return None
