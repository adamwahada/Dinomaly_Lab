#!/usr/bin/env python3
"""Train from the terminal: python -m training.cli.train

Prompts for the run settings, offering the YAML training defaults, and runs
the same execution path as dashboard-queued runs (training/execution/train.py
-> dinomaly_core.runner.train_model). The run is not added to the dashboard
queue, so check the GPU is free first.
"""

from __future__ import annotations

import sys
from pathlib import Path

from dinomaly_core.runner import dataset_experiment_name, resolve_dataset_root
from training.cli.common import (
    ask, ask_choice, default_device, log, project_of, settings_or_exit, tee_to, terminal_user,
)
from training.execution.train import checkpoint_files, create_run, run_training, validate_run


def main() -> None:
    settings = settings_or_exit()
    training = settings.training
    defaults = training.defaults
    print("Dinomaly PCB training")
    dataset_root = resolve_dataset_root(ask("Dataset path"))
    storage = project_of(settings, dataset_root, "datasets")
    payload = {
        "dataset_path": str(dataset_root),
        "family": ask_choice("Backbone family", list(training.families), defaults.family),
        "size": ask_choice("Backbone size", training.sizes, defaults.size),
        "input_mode": ask_choice("Input mode", training.input_modes, defaults.input_mode),
        "total_iters": ask("Training iterations", defaults.total_iters, int),
        "batch_size": ask("Batch size", defaults.batch_size, int),
        "image_size": ask("Image size", defaults.image_size, int),
        "crop_size": ask("Crop size", defaults.crop_size, int),
        "dropout": ask("Dropout", defaults.dropout, float),
        "loose_ratio": ask("Loose ratio", defaults.loose_ratio, float),
        "seed": ask("Random seed", defaults.seed, int),
        "workers": ask("Data-loader workers", defaults.workers, int),
        "lc": ask("Layer grouping (lc)", defaults.lc, int),
        "checkpoint_name": ask("Checkpoint name", dataset_experiment_name(dataset_root)),
    }
    device = ask("Device", default_device())
    checkpoints = storage.checkpoints.resolve()
    try:
        config = validate_run(payload, training, storage, settings.paths.weights,
                              reserved=checkpoint_files(checkpoints), resolve_checkpoint=True, device=device)
    except ValueError as error:
        raise SystemExit(str(error)) from None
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
