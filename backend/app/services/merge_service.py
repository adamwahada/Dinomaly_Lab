"""Merging datasets of a project into a new one (dataset_ops/merge.py holds the rules).

The datasets that have the same structure are merged; the others are left out and reported with the reason. The new
dataset is built beside the others, out of sight, and appears complete or not at all. The sources are only read.
"""

from __future__ import annotations

import os
import secrets
import shutil

from backend.app.services.asset_service import AssetService, single_name, tree_stats
from backend.app.services.clone_service import NAME_OK, CloneService, _links_stay_inside
from backend.app.services.project_service import ProjectError, ProjectScope
from dataset_ops.clone import open_to_group
from dataset_ops.merge import build_merge, inspect_source, plan_merge


class MergeService:
    def __init__(self, assets: AssetService) -> None:
        self.assets = assets

    def merge(self, scope: ProjectScope, sources: object, name: object, dry_run: bool = False) -> dict:
        if not isinstance(sources, list):
            raise ProjectError(400, "INVALID_SOURCES", "Choose the datasets to merge.")
        names: list[str] = []
        for value in sources:
            cleaned = single_name(str(value))
            if cleaned.lower() not in {item.lower() for item in names}:
                names.append(cleaned)
        if len(names) < 2:
            raise ProjectError(400, "INVALID_SOURCES", "Choose at least two datasets to merge.")
        new_name = str(name or "").strip()
        datasets = scope.storage.datasets
        if not dry_run:
            if not NAME_OK.match(new_name):
                raise ProjectError(400, "INVALID_NAME", "Use letters, digits, '.', '_' and '-' (up to 64 characters) for the name.")
            if any(item.name.lower() == new_name.lower() for item in datasets.iterdir() if not item.name.startswith(".")):
                raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {new_name}.")
        found = [(value, CloneService._dataset(scope, value)[0]) for value in names]
        try:
            plan = plan_merge([inspect_source(value, folder) for value, folder in found])
        except ValueError as error:
            raise ProjectError(400, "NOTHING_TO_MERGE", str(error)) from None
        report = plan.report()
        if dry_run:
            return {"merged": False, "plan": report}
        if not all(_links_stay_inside(item.path, datasets.resolve()) for item in plan.merged):
            raise ProjectError(400, "INVALID_SOURCE", "A dataset contains links that point outside the project, so it cannot be merged.")
        size = sum(tree_stats(item.path)[1] for item in plan.merged)
        CloneService._ensure_space(datasets, size)
        staging = datasets / f".merging-{secrets.token_hex(4)}"
        final = datasets / new_name
        with self.assets.busy(scope.id, new_name, *[item.name for item in plan.merged]):
            try:
                audit = build_merge(plan, staging)
                open_to_group(staging)
                if final.exists():
                    raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {new_name}.")
                os.rename(staging, final)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            os.utime(final)
        return {"merged": True, "name": new_name, **{key: audit[key] for key in ("kind", "categories", "color_mode", "masks", "merged",
                                                                                   "not_merged", "counts", "files_renamed")}}
