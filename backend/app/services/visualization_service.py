"""Saved visualisations of a checkpoint: what each run drew, and its pictures, read from the run's folder.

A run lives in `checkpoints/evaluations/<checkpoint>/visualization_vN/` (written by dinomaly_core/visualization.py):
`visualization.json` (the summary), `records.json` (one entry per image) and `panels/` (original | result pictures).
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from backend.app.services.asset_service import tree_stats
from backend.app.services.checkpoint_service import checkpoint_file
from backend.app.services.project_service import ProjectError, ProjectScope
from dataset_ops.layout import inside
from training.execution.evaluate import evaluations_dir
from training.execution.train import read_json

RUN = re.compile(r"^visualization_v\d+$")
PANEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,200}\.jpg$")


class VisualizationService:
    @staticmethod
    def _checkpoint(scope: ProjectScope, name: str) -> Path:
        try:
            return checkpoint_file(str(name or ""), scope.storage.checkpoints.resolve())
        except (ValueError, FileNotFoundError):
            raise ProjectError(404, "CHECKPOINT_NOT_FOUND", "That checkpoint does not exist.") from None

    def _run(self, scope: ProjectScope, checkpoint: str, run: str) -> Path:
        path = self._checkpoint(scope, checkpoint)
        if not RUN.match(str(run or "")):
            raise ProjectError(404, "VISUALIZATION_NOT_FOUND", "That visualization does not exist.")
        folder = inside(evaluations_dir(path, scope.storage.checkpoints.resolve()) / run, scope.storage.checkpoints.resolve())
        if not (folder / "visualization.json").is_file():
            raise ProjectError(404, "VISUALIZATION_NOT_FOUND", "That visualization does not exist (it may still be running).")
        return folder

    @staticmethod
    def _summary(folder: Path) -> dict | None:
        summary = read_json(folder / "visualization.json")
        if not isinstance(summary, dict):
            return None
        return {
            "run": folder.name,
            "dataset": Path(str(summary.get("dataset_path") or "")).name,
            **{key: summary.get(key) for key in (
                "mode", "threshold", "threshold_source", "thresholds", "matrix", "samples", "rendered", "limit", "counts",
                "categories", "dataset_path", "input_mode", "created_at_utc")},
        }

    def runs(self, scope: ProjectScope, checkpoint: str) -> list[dict]:
        """The finished visualisations of a checkpoint, newest first."""
        path = self._checkpoint(scope, checkpoint)
        parent = evaluations_dir(path, scope.storage.checkpoints.resolve())
        found = []
        if parent.is_dir():
            for folder in parent.iterdir():
                if folder.is_dir() and not folder.is_symlink() and RUN.match(folder.name):
                    summary = self._summary(folder)
                    if summary:
                        found.append(summary)
        found.sort(key=lambda item: (item.get("created_at_utc") or "", item["run"]), reverse=True)
        return found

    def result(self, scope: ProjectScope, checkpoint: str, run: str) -> dict:
        """One run: its summary and the list of images with their classification."""
        folder = self._run(scope, checkpoint, run)
        records = read_json(folder / "records.json")
        return {"summary": self._summary(folder), "records": records if isinstance(records, list) else []}

    def panel(self, scope: ProjectScope, checkpoint: str, run: str, panel: str) -> Path:
        folder = self._run(scope, checkpoint, run)
        if not PANEL.match(str(panel or "")):
            raise ProjectError(404, "IMAGE_NOT_FOUND", "That picture does not exist.")
        path = inside(folder / "panels" / panel, folder.resolve())
        if not path.is_file():
            raise ProjectError(404, "IMAGE_NOT_FOUND", "That picture does not exist.")
        return path

    def delete(self, scope: ProjectScope, checkpoint: str, run: str, busy_outputs: list[str]) -> dict:
        """Remove a saved visualisation (its pictures and records); refused while a job is writing it."""
        folder = self._run(scope, checkpoint, run)
        if any(Path(output).resolve() == folder.resolve() for output in busy_outputs):
            raise ProjectError(409, "IN_USE", f"{run} is still being made. Stop it first.")
        files, size = tree_stats(folder)
        shutil.rmtree(folder)
        return {"deleted": run, "files": files, "bytes": size}
