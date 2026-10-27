#!/usr/bin/env python3
"""LC=3 training variant: python -m training.cli.train_lc3 DATASET [--checkpoint-name NAME]

Fixed settings: DINOv2-reg base, layer grouping 3, 10000 iterations, batch 8,
image 448 / crop 392, 2 data-loader workers, CUDA. Uses the same execution
path as every other run.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dinomaly_core.runner import dataset_experiment_name, resolve_dataset_root
from training.cli.common import log, project_of, settings_or_exit, tee_to, terminal_user
from training.execution.train import checkpoint_files, create_run, run_training, validate_run

LC3_SETTINGS = {
    "family": "dinov2reg", "size": "base", "input_mode": "rgb", "total_iters": 10000, "batch_size": 8,
    "image_size": 448, "crop_size": 392, "dropout": 0.4, "loose_ratio": 0.9, "seed": 1, "workers": 2, "lc": 3,
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Train the LC=3 Dinomaly variant.")
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--checkpoint-name")
    args = parser.parse_args(argv)
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("LC=3 training was requested on CUDA, but CUDA is unavailable.")
    settings = settings_or_exit()
    dataset_root = resolve_dataset_root(args.dataset)
    storage = project_of(settings, dataset_root, "datasets")
    payload = {
        **LC3_SETTINGS,
        "dataset_path": str(dataset_root),
        "checkpoint_name": args.checkpoint_name or f"{dataset_experiment_name(dataset_root)}_lc3",
    }
    checkpoints = storage.checkpoints.resolve()
    config = validate_run(payload, settings.training, storage, settings.paths.weights,
                          reserved=checkpoint_files(checkpoints), resolve_checkpoint=True)
    config["project"] = {"folder": f"{storage.client_slug}/{storage.project_slug}"}
    config = create_run(config, storage.experiments.resolve(),
                        command=" ".join([sys.executable, *sys.argv]), created_by=terminal_user())
    experiment = Path(config["experiment_dir"])
    (experiment / "command.txt").write_text(config["command"] + "\n")
    print(f"Saving this run under: {experiment}")
    print(f"Checkpoint will be saved to: {config['checkpoint_copy']}")
    with tee_to(experiment / "train.log", "w"):
        log(f"Experiment directory: {experiment}")
        destination = run_training(config, log, checkpoints)
        log(f"Checkpoint saved once in Checkpoints: {destination}")
        log("Training complete")


if __name__ == "__main__":
    main()
