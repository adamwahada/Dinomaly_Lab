"""Shared evaluation setup for the queued worker and the terminal command."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from dataset_ops.layout import inside
from dinomaly_core import runner
from training.execution.train import write_json

WORKER_OVERRIDES = {"device": "cuda", "workers": 2, "batch_size": 16, "input_mode": "auto"}


def evaluations_dir(checkpoint: Path, checkpoints_root: Path) -> Path:
    return inside(checkpoints_root / "evaluations" / checkpoint.stem, checkpoints_root)


def create_evaluation(checkpoint: Path, dataset: Path, checkpoints_root: Path, *, command: str,
                      extra: dict | None = None, prefix: str = "evaluation") -> Path:
    """Create `checkpoints/evaluations/<checkpoint>/<prefix>_vN` (evaluation_vN, visualization_vN) with its config.json."""
    parent = evaluations_dir(checkpoint, checkpoints_root)
    parent.mkdir(parents=True, exist_ok=True)
    output_dir = runner.next_version(prefix, parent)
    output_dir.mkdir(parents=True)
    write_json(output_dir / "config.json", {
        **(extra or {}),
        "checkpoint": str(checkpoint),
        "dataset": str(dataset),
        "output_dir": str(output_dir),
        "created_at_utc": runner.utc_now(),
        "command": command,
    })
    return output_dir


def run_evaluation(checkpoint: str | Path, dataset: str | Path, output_dir: Path, overrides: dict,
                   log: Callable[[str], None]) -> dict:
    return runner.evaluate_model(checkpoint, dataset, output_dir, config_override=overrides, log=log)


def run_visualization(checkpoint: str | Path, dataset: str | Path, output_dir: Path, options: dict, overrides: dict,
                      log: Callable[[str], None]) -> dict:
    from dinomaly_core.visualization import render_visualization

    return render_visualization(checkpoint, dataset, output_dir, mode=options.get("mode"), threshold=options.get("threshold"),
                                thresholds=options.get("thresholds"), limit=options.get("limit"), config_override=overrides, log=log)
