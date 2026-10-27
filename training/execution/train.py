"""Shared training run setup for the queued worker and the terminal command.

Both paths validate settings here, create the experiment folder and its
`config.json`, call `dinomaly_core.runner.train_model()`, and publish the
finished weights once into the checkpoints folder.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path

from dataset_ops.layout import inside
from dinomaly_core import runner

DINOV3_LARGE_WEIGHTS = "dinov3_vitl16_pretrain_lvd1689m-8aa4cbdd.pth"


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    temporary.replace(path)


def read_json(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.is_file() else None


# -- checkpoint names ------------------------------------------------------------------


def clean_checkpoint_stem(name: str) -> str:
    cleaned = Path(str(name or "").strip()).name
    if not cleaned or cleaned in {".", ".."} or "/" in str(name) or "\\" in str(name):
        raise ValueError("Enter a checkpoint name without folders.")
    if cleaned != str(name).strip():
        raise ValueError("Enter a checkpoint name without folders.")
    if cleaned.lower().endswith(".pth"):
        cleaned = cleaned[:-4]
    if not cleaned:
        raise ValueError("Enter a checkpoint name without folders.")
    return cleaned


def unique_checkpoint_stem(requested: str, reserved: set[str] | None = None) -> str:
    """`requested`, or the next free `<base>_vN` when it is taken."""
    stem = clean_checkpoint_stem(requested)
    taken = set(reserved or ())
    if stem not in taken:
        return stem
    base, version = stem, 2
    match = re.match(r"^(.*)_v(\d+)$", stem)
    if match:
        base, version = match.group(1), int(match.group(2)) + 1
    while f"{base}_v{version}" in taken:
        version += 1
    return f"{base}_v{version}"


def checkpoint_files(checkpoints_root: Path) -> set[str]:
    if not checkpoints_root.is_dir():
        return set()
    return {path.stem for path in checkpoints_root.glob("*.pth") if path.is_file()}


def checkpoint_file_name(config: dict) -> str:
    name = str(config.get("checkpoint_name") or "").strip()
    if name:
        return name if name.lower().endswith(".pth") else f"{name}.pth"
    recorded = str(config.get("checkpoint_copy") or config.get("checkpoint_path") or "").strip()
    return Path(recorded).name if recorded else ""


# -- validation ----------------------------------------------------------------------------


def validate_run(payload: dict, training, storage, weights: Path, *, reserved: set[str] | None = None,
                 resolve_checkpoint: bool = False, device: str = "cuda") -> dict:
    """Check a requested run against the YAML training options and the project's folders.

    `training` is the TrainingConfig setting, `storage` the project's
    ProjectStorage (backend/app/storage.py), `weights` the pretrained-weights folder.
    The dataset must be one of the project's, and the checkpoint goes to the
    project's checkpoints folder.
    """
    defaults = training.defaults
    try:
        dataset = inside(Path(payload.get("dataset_path", "")), storage.datasets.resolve())
    except ValueError:
        raise ValueError("Choose a dataset of this project.") from None
    try:
        runner.resolve_dataset_root(dataset)
    except FileNotFoundError as error:
        raise ValueError(
            "This folder is not ready for training. Split it so it has train/good, test/good, and test/bad."
        ) from error
    summary = runner.dataset_summary(dataset)
    if summary["train_good"] < 1:
        raise ValueError("This dataset has no images in train/good. Split it before training.")
    family = str(payload.get("family") or defaults.family)
    size = str(payload.get("size") or defaults.size)
    if family not in training.families or size not in training.sizes:
        raise ValueError("Choose a backbone and a size.")
    backbone = training.families[family].pattern.format(size=size)
    patch = training.families[family].patch
    image_size = int(payload.get("image_size", defaults.image_size))
    crop_size = int(payload.get("crop_size", defaults.crop_size))
    if image_size % patch or crop_size % patch:
        raise ValueError(f"Image size and crop size must be divisible by {patch} for this backbone.")
    if crop_size > image_size:
        raise ValueError("Crop size cannot be larger than the image size.")
    total_iters = int(payload.get("total_iters", defaults.total_iters))
    batch_size = int(payload.get("batch_size", defaults.batch_size))
    workers = int(payload.get("workers", defaults.workers))
    if min(total_iters, batch_size) < 1 or workers < 0:
        raise ValueError("Iterations and batch size must be at least 1.")
    input_mode = str(payload.get("input_mode") or defaults.input_mode)
    if input_mode not in training.input_modes:
        raise ValueError(f"Input mode must be one of: {', '.join(training.input_modes)}.")
    try:
        lc = int(payload.get("lc", defaults.lc))
    except (TypeError, ValueError):
        raise ValueError("Choose a layer grouping.") from None
    if lc not in runner.LAYER_GROUPS:
        raise ValueError("Choose a layer grouping from the training list.")
    requested = clean_checkpoint_stem(str(payload.get("checkpoint_name", "")))
    stem = unique_checkpoint_stem(requested, reserved) if resolve_checkpoint else requested
    checkpoints_root = storage.checkpoints.resolve()
    destination = inside(checkpoints_root / f"{stem}.pth", checkpoints_root)
    if family == "dinov3" and size == "large" and not (Path(weights) / DINOV3_LARGE_WEIGHTS).is_file():
        raise ValueError("DINOv3 large weights are not on this server. Choose small, base, or DINOv2.")
    return {
        "dataset_path": str(dataset),
        "backbone": backbone,
        "family": family,
        "size": size,
        "input_mode": input_mode,
        "lc": lc,
        "total_iters": total_iters,
        "batch_size": batch_size,
        "image_size": image_size,
        "crop_size": crop_size,
        "dropout": float(payload.get("dropout", defaults.dropout)),
        "loose_ratio": float(payload.get("loose_ratio", defaults.loose_ratio)),
        "seed": int(payload.get("seed", defaults.seed)),
        "workers": workers,
        "device": device,
        "requested_checkpoint_name": requested,
        "checkpoint_name": destination.stem,
        "checkpoint_copy": str(destination),
    }


# -- experiment folder and run ---------------------------------------------------------------


def create_run(config: dict, experiments_root: Path, *, command: str, created_by: dict | None) -> dict:
    """Create `<dataset>_vN` with its config.json; return the run config."""
    experiment_dir = runner.next_version(runner.dataset_experiment_name(config["dataset_path"]), experiments_root)
    experiment_dir.mkdir(parents=True)
    config = dict(config)
    config.update({
        "experiment_dir": str(experiment_dir),
        "created_at_utc": runner.utc_now(),
        "progress_path": str(experiment_dir / "progress.json"),
        "dataset": runner.dataset_summary(Path(config["dataset_path"])),
        "git": runner.git_info(),
        "command": command,
        "created_by": created_by or config.get("created_by"),
    })
    write_json(experiment_dir / "config.json", config)
    return config


def experiment_weight_file(experiment: Path, checkpoint_name: str) -> Path | None:
    candidates = [experiment / checkpoint_name] if checkpoint_name else []
    candidates.append(experiment / "checkpoint.pth")
    return next((path for path in candidates if path.is_file()), None)


def publish_finished_checkpoint(experiment: Path, config: dict, checkpoints_root: Path) -> Path:
    """Ensure a completed run has one checkpoint in the shared checkpoints folder."""
    name = checkpoint_file_name(config)
    if not name:
        raise ValueError("This training has no checkpoint name.")
    source = experiment_weight_file(experiment, name)
    destination = inside(checkpoints_root / name, checkpoints_root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source is not None:
        if destination.exists():
            raise FileExistsError(
                f"Both the session and Checkpoints folder contain weights for {destination.name}; "
                "refusing to overwrite either file."
            )
        try:
            source.replace(destination)
        except OSError:
            # Experiments and checkpoints may be on different filesystems.
            shutil.move(str(source), str(destination))
    elif not destination.is_file():
        raise FileNotFoundError(f"No weights file in {experiment} or {destination}")

    stored = read_json(experiment / "config.json") or {}
    stored.update({"checkpoint_path": str(destination), "checkpoint_name": Path(name).stem})
    stored.pop("checkpoint_copy", None)
    write_json(experiment / "config.json", stored)
    write_json(destination.with_suffix(".json"), {
        "checkpoint": str(destination),
        "checkpoint_path": str(destination),
        "checkpoint_name": Path(name).stem,
        "experiment_dir": str(experiment),
        "dataset_path": stored.get("dataset_path") or config.get("dataset_path"),
        "backbone": stored.get("backbone") or config.get("backbone"),
        "total_iters": stored.get("total_iters") or config.get("total_iters"),
        "image_size": stored.get("image_size") or config.get("image_size"),
        "crop_size": stored.get("crop_size") or config.get("crop_size"),
        "batch_size": stored.get("batch_size") or config.get("batch_size"),
        "final_loss": stored.get("final_loss") or config.get("final_loss"),
        "created_at_utc": stored.get("created_at_utc") or config.get("created_at_utc"),
        "completed_at_utc": stored.get("completed_at_utc") or runner.utc_now(),
        # Provenance: the client/project the run belonged to.
        "project": stored.get("project") or config.get("project"),
    })
    return destination


def run_training(config: dict, log: Callable[[str], None], checkpoints_root: Path,
                 *, still_wanted: Callable[[], bool] = lambda: True) -> Path | None:
    """Train with the shared core, then publish the checkpoint.

    Returns None when the run was stopped while training (nothing published).
    """
    runner.train_model(config, log)
    if not still_wanted():
        return None
    return publish_finished_checkpoint(Path(config["experiment_dir"]), config, checkpoints_root)


def use_weights_dir(path: Path) -> None:
    """Point the encoder loader at the configured pretrained-weights folder."""
    from dinomaly_core.models import vit_encoder

    vit_encoder.DEFAULT_WEIGHTS_DIR = str(path)
