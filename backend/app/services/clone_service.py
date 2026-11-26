"""Clones of a dataset, and colour conversions of a clone.

A clone is an independent copy of a dataset made to experiment on. A colour conversion (HSV, HS, Lab A)
rewrites the images of a clone in place; originals are never converted, so there is always the untouched
dataset to clone again. Both operations build the result beside the dataset first, out of sight, and
put it in place only when it is complete; a conversion swaps it in under the queue lock and is refused
while a run or evaluation uses the clone. Records of where a clone came from live in a hidden marker
file inside it (dataset_ops/clone.py), which an upload cannot create.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from pathlib import Path

from backend.app.services.asset_service import AssetService, single_name, tree_stats
from backend.app.services.project_service import ProjectError, ProjectScope
from dataset_ops.clone import COLOR_MODES, detect_color_mode, now_utc, open_to_group, read_clone_info, write_clone_info
from dataset_ops.conversion.common import convert_tree
from dataset_ops.conversion.modes import MODES
from dataset_ops.layout import inside

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FREE_SPACE_MARGIN = 1 << 30  # what must remain free after the copy is made
CONVERT_WORKERS = 4


def _links_stay_inside(folder: Path, root: Path) -> bool:
    """A copy follows file links, so they may only point inside the project's datasets; links to folders are refused."""
    for current, directories, names in os.walk(folder):
        for name in (*directories, *names):
            path = Path(current, name)
            if not path.is_symlink():
                continue
            try:
                path.resolve().relative_to(root)
            except (ValueError, OSError):
                return False
            if path.is_dir():
                return False
    return True


class CloneService:
    def __init__(self, assets: AssetService) -> None:
        self.assets = assets

    @staticmethod
    def _dataset(scope: ProjectScope, name: str) -> tuple[Path, Path]:
        name = single_name(name)
        datasets = scope.storage.datasets
        link = datasets / name
        if not link.is_dir():
            raise ProjectError(404, "DATASET_NOT_FOUND", "That dataset does not exist.")
        try:
            folder = inside(link, datasets.resolve())
        except ValueError:
            raise ProjectError(400, "INVALID_SOURCE", "That dataset is a link to a folder outside this project.") from None
        return folder, datasets

    @staticmethod
    def _ensure_space(datasets: Path, size: int) -> None:
        if shutil.disk_usage(datasets).free < size + FREE_SPACE_MARGIN:
            raise ProjectError(507, "NO_SPACE", "There is not enough free disk space for this.")

    # -- clone -------------------------------------------------------------------------------------

    def clone(self, scope: ProjectScope, source: str, name: str) -> dict:
        folder, datasets = self._dataset(scope, str(source or ""))
        new_name = str(name or "").strip()
        if not NAME_OK.match(new_name):
            raise ProjectError(400, "INVALID_NAME", "Use letters, digits, '.', '_' and '-' (up to 64 characters) for the name.")
        if any(item.name.lower() == new_name.lower() for item in datasets.iterdir() if not item.name.startswith(".")):
            raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {new_name}.")
        if not _links_stay_inside(folder, datasets.resolve()):
            raise ProjectError(400, "INVALID_SOURCE", "This dataset contains links that point outside the project, "
                                                       "so it cannot be copied.")
        files, size = tree_stats(folder)
        self._ensure_space(datasets, size)
        inherited = detect_color_mode(folder)  # a clone of a converted dataset is already converted
        staging = datasets / f".cloning-{secrets.token_hex(4)}"
        final = datasets / new_name
        with self.assets.busy(scope.id, folder.name, new_name):
            try:
                shutil.copytree(folder, staging, symlinks=False, ignore=shutil.ignore_patterns(".trash"))  # not the deleted box
                open_to_group(staging)
                write_clone_info(staging, {"cloned_from": folder.name, "cloned_at": now_utc(),
                                           "converted_to": inherited, "converted_at": now_utc() if inherited else ""})
                if final.exists():
                    raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {new_name}.")
                os.rename(staging, final)  # the clone appears complete or not at all
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            os.utime(final)  # as new as the moment it was made, for the list's newest-first order
        return {"name": new_name, "cloned_from": folder.name, "files": files, "bytes": size}

    # -- convert -----------------------------------------------------------------------------------

    def convert(self, scope: ProjectScope, name: str, mode: str) -> dict:
        mode = str(mode or "")
        if mode not in COLOR_MODES:
            raise ProjectError(400, "INVALID_MODE", "Choose HSV, HS or Lab A.")
        folder, datasets = self._dataset(scope, str(name or ""))
        if (datasets / folder.name).is_symlink():
            raise ProjectError(400, "INVALID_SOURCE", "A dataset that is a link cannot be converted.")
        info = read_clone_info(folder)
        if info is None:
            raise ProjectError(409, "NOT_A_CLONE", "Only a clone can be converted. Clone this dataset first: "
                                                    "the original is never changed.")
        already = detect_color_mode(folder)
        if already:
            raise ProjectError(409, "ALREADY_CONVERTED", f"This clone was already converted to {already.upper()}. "
                                                         "Clone the original again to try another mode.")
        conversion = MODES[mode]
        files, size = tree_stats(folder)
        self._ensure_space(datasets, size)
        token = secrets.token_hex(4)
        staging = datasets / f".converting-{token}"
        with self.assets.busy(scope.id, folder.name):
            try:
                converted, copied, _directories = convert_tree(conversion, folder, staging, workers=CONVERT_WORKERS)
                if converted == 0:
                    raise ProjectError(400, "NO_IMAGES", "This dataset has no images to convert.")
                (staging / f"{conversion.suffix}_conversion_summary.json").write_text(json.dumps({
                    "source": folder.name, f"images_converted_to_{conversion.suffix}": converted,
                    "files_copied_unchanged": copied, **conversion.summary_fields, "note": conversion.note,
                }, indent=2) + "\n")
                write_clone_info(staging, {**info, "converted_to": mode, "converted_at": now_utc()})
                open_to_group(staging)
                aside = self.assets.swap_dataset(scope, folder, staging, token)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            shutil.rmtree(aside, ignore_errors=True)
            os.utime(folder)
        return {"name": folder.name, "mode": mode, "converted": converted, "copied": copied}
