#!/usr/bin/env python3
"""Evaluate a checkpoint from the terminal: python -m training.cli.evaluate

Writes to <project>/checkpoints/evaluations/<checkpoint>/evaluation_vN, the same place
as dashboard evaluations, so the Checkpoints page lists the result.
"""

from __future__ import annotations

import sys
from pathlib import Path

from dinomaly_core.runner import load_checkpoint, resolve_dataset_root
from training.cli.common import ask, ask_choice, default_device, log, project_of, settings_or_exit, tee_to
from training.execution.evaluate import create_evaluation, run_evaluation


def main() -> None:
    settings = settings_or_exit()
    print("Dinomaly PCB evaluation")
    checkpoint = Path(ask("Checkpoint path")).expanduser().resolve()
    storage = project_of(settings, checkpoint, "checkpoints")
    device = default_device()
    _, metadata = load_checkpoint(checkpoint, device)
    recorded = (metadata.get("dataset") or {}).get("dataset_root")
    dataset_default = recorded if recorded and Path(recorded).exists() else None
    dataset_root = resolve_dataset_root(ask("Dataset path", dataset_default))
    overrides = {
        "input_mode": ask_choice("Input mode", settings.training.input_modes, "auto"),
        "device": ask("Device", device),
        "workers": ask("Data-loader workers", 2, int),
    }
    command = " ".join([sys.executable, *sys.argv])
    if not storage.owns(dataset_root):
        raise SystemExit(f"Choose a dataset of the same project ({storage.datasets}).")
    output_dir = create_evaluation(checkpoint, dataset_root, storage.checkpoints.resolve(),
                                   command=command, extra=overrides)
    (output_dir / "command.txt").write_text(command + "\n")
    print(f"Saving evaluation under: {output_dir}")
    with tee_to(output_dir / "test.log", "w"):
        run_evaluation(checkpoint, dataset_root, output_dir, overrides, log)
        log("Evaluation complete")


if __name__ == "__main__":
    main()
