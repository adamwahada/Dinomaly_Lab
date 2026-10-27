#!/usr/bin/env python3
"""Render anomaly visualizations from the terminal: python -m training.cli.visualize

Output goes next to the checkpoint's evaluations, in
checkpoints/evaluations/<checkpoint>/visualization_vN.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from dinomaly_core import runner
from training.cli.common import ask, ask_choice, default_device, log, project_of, settings_or_exit, tee_to
from training.execution.evaluate import evaluations_dir


def main() -> None:
    settings = settings_or_exit()
    print("Dinomaly PCB visualization")
    checkpoint = Path(ask("Checkpoint path")).expanduser().resolve()
    storage = project_of(settings, checkpoint, "checkpoints")
    device = default_device()
    _, metadata = runner.load_checkpoint(checkpoint, device)
    recorded = (metadata.get("dataset") or {}).get("dataset_root")
    dataset_default = recorded if recorded and Path(recorded).exists() else None
    dataset_root = runner.resolve_dataset_root(ask("Dataset path", dataset_default))
    threshold = ask("Threshold (blank for automatic)", required=False, cast=float)
    limit = ask("Number of images (blank for all)", required=False, cast=int)
    full_image = ask_choice("Render full original image", ("y", "n"), "n") == "y"
    overrides = {
        "input_mode": ask_choice("Input mode", settings.training.input_modes, "auto"),
        "device": ask("Device", device),
    }
    parent = evaluations_dir(checkpoint, storage.checkpoints.resolve())
    parent.mkdir(parents=True, exist_ok=True)
    output_dir = runner.next_version("visualization", parent)
    output_dir.mkdir(parents=True)
    command = " ".join([sys.executable, *sys.argv])
    (output_dir / "command.txt").write_text(command + "\n")
    (output_dir / "config.json").write_text(json.dumps({
        **overrides, "checkpoint": str(checkpoint), "dataset": str(dataset_root), "output_dir": str(output_dir),
        "threshold": threshold, "limit": limit, "full_image": full_image,
        "created_at_utc": runner.utc_now(), "command": command,
    }, indent=2) + "\n")
    print(f"Saving visualization under: {output_dir}")
    with tee_to(output_dir / "visualize.log", "w"):
        runner.visualize_model(checkpoint, dataset_root, output_dir, threshold=threshold,
                               config_override=overrides, log=log, limit=limit, full_image=full_image)
        log("Visualization complete")


if __name__ == "__main__":
    main()
