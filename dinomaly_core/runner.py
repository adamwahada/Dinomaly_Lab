from __future__ import annotations

import csv
import json
import os
import random
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from functools import partial
from torch.utils.data import ConcatDataset, DataLoader
from torchvision import transforms
from torchvision.datasets import ImageFolder
from skimage.color import rgb2lab
from sklearn.metrics import average_precision_score, roc_auc_score

from .dataset import MVTecDataset, get_data_transforms
from .models import vit_encoder
from .models.uad import Dinomaly
from .models.vision_transformer import Block as VitBlock, LinearAttention2
from .optimizers import StableAdamW
from dataset_ops.layout import dataset_categories
from dataset_ops.postprocess import PostProcess, aupro_to_fpr, gate_map, score_from_map
from .utils import (
    WarmupCosineScheduler,
    cal_anomaly_maps,
    compute_pro,
    evaluation_batch,
    f1_score_max,
    get_gaussian_kernel,
    global_cosine_hm_percent,
    image_level_score_from_map,
    postprocess_anomaly_map,
    return_best_thr,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
# The platform passes configured roots to this process through the
# environment; without it, runs stay under this checkout as before.
EXPERIMENTS_ROOT = Path(
    os.environ.get("DINOMALY_EXPERIMENTS_ROOT", PROJECT_ROOT / "experiments")
).expanduser().resolve()
CHECKPOINT_ROOT = Path(
    os.environ.get("DINOMALY_CHECKPOINT_ROOT", PROJECT_ROOT / "checkpoints")
).expanduser().resolve()


def default_checkpoint_path(experiment_dir: str | Path) -> Path:
    """Choose an unused central checkpoint name for a command-line training run."""
    stem = Path(experiment_dir).name
    candidate = CHECKPOINT_ROOT / f"{stem}.pth"
    suffix = 2
    while candidate.exists():
        candidate = CHECKPOINT_ROOT / f"{stem}_{suffix}.pth"
        suffix += 1
    return candidate


def write_training_progress(config: dict[str, Any], iteration: int, loss: float | None) -> None:
    """Write iteration progress for the dashboard. Training math is unchanged."""
    progress_path = config.get("progress_path")
    total = int(config.get("total_iters") or 0)
    if not progress_path or total <= 0:
        return
    if iteration != 1 and iteration != total and iteration % 10 != 0:
        return
    path = Path(progress_path)
    payload = {
        "iteration": iteration,
        "total": total,
        "loss": loss,
        "percent": round(100.0 * iteration / total, 2),
    }
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload))
    temporary.replace(path)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_dump(value: Any, path: Path) -> None:
    path.write_text(json.dumps(value, indent=2, default=str) + "\n")


def git_info() -> dict[str, Any]:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, text=True
        ).strip()
        dirty = bool(subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, text=True
        ).strip())
        return {"commit": commit, "working_tree_dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "working_tree_dirty": None}


def resolve_dataset_root(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if path.name.lower() == "pcb" and (path / "train").is_dir():
        path = path.parent
    layout = path / "pcb" if (path / "pcb").is_dir() else path
    if not (layout / "train").is_dir() and not dataset_categories(layout):
        raise FileNotFoundError(
            f"Dataset must contain train/good: {layout / 'train' / 'good'}"
        )
    return path


def dataset_layout_root(dataset_root: Path) -> Path:
    """Return the split directory for old nested or new flat dataset roots."""
    nested = dataset_root / "pcb"
    return nested if nested.is_dir() else dataset_root


def dataset_summary(dataset_root: Path) -> dict[str, Any]:
    layout = dataset_layout_root(dataset_root)
    categories = dataset_categories(layout)
    if categories:  # multi-class: one folder per category, each a dataset; the counts add up
        each = {name: dataset_summary(layout / name) for name in categories}
        keys = ("train_good", "test_good", "test_bad", "ground_truth_bad")
        return {
            "dataset_root": str(dataset_root),
            "train_path": str(layout),
            "test_path": str(layout),
            "ground_truth_path": str(layout),
            **{key: sum(item[key] for item in each.values()) for key in keys},
            "categories": {name: {key: item[key] for key in keys} for name, item in each.items()},
        }

    def count(relative: str) -> int:
        directory = layout / relative
        return sum(1 for item in directory.rglob("*") if item.is_file()) if directory.is_dir() else 0

    return {
        "dataset_root": str(dataset_root),
        "train_path": str(layout / "train" / "good"),
        "test_path": str(layout / "test"),
        "ground_truth_path": str(layout / "ground_truth"),
        "train_good": count("train/good"),
        "test_good": count("test/good"),
        "test_bad": count("test/bad"),
        "ground_truth_bad": count("ground_truth/bad"),
    }


def next_version(base_name: str, parent: Path = EXPERIMENTS_ROOT) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", base_name).strip("._-") or "experiment"
    pattern = re.compile(rf"^{re.escape(safe_name)}_v(\d+)$")
    versions = []
    for item in parent.iterdir():
        if item.is_dir():
            match = pattern.match(item.name)
            if match:
                versions.append(int(match.group(1)))
    version = max(versions, default=0) + 1
    return parent / f"{safe_name}_v{version}"


def dataset_experiment_name(dataset_root: str | Path) -> str:
    """Return the stable experiment name derived from a dataset directory."""
    root = Path(dataset_root)
    return root.name.removesuffix("_mvtec")


def latest_dataset_experiment(dataset_root: str | Path) -> Path | None:
    """Find the newest experiment belonging to a dataset, if one exists."""
    base_name = dataset_experiment_name(dataset_root)
    pattern = re.compile(rf"^{re.escape(base_name)}_v(\d+)$")
    candidates = []
    if EXPERIMENTS_ROOT.is_dir():
        for item in EXPERIMENTS_ROOT.iterdir():
            match = pattern.match(item.name) if item.is_dir() else None
            if match:
                candidates.append((int(match.group(1)), item))
    return max(candidates, default=(0, None), key=lambda pair: pair[0])[1]


def ensure_dataset_experiment(dataset_root: str | Path) -> Path:
    """Return the dataset's latest experiment, creating v1 when necessary."""
    existing = latest_dataset_experiment(dataset_root)
    if existing is not None:
        return existing
    experiment_dir = next_version(dataset_experiment_name(dataset_root))
    experiment_dir.mkdir(parents=True)
    return experiment_dir


def experiment_from_checkpoint(checkpoint: Path) -> Path | None:
    try:
        relative = checkpoint.resolve().relative_to(EXPERIMENTS_ROOT.resolve())
    except ValueError:
        return None
    return EXPERIMENTS_ROOT / relative.parts[0] if relative.parts else None


SUPPORTED_INPUT_MODES = ("rgb", "lab_a", "hs", "hsv")

# Fixed CIE Lab a* range (skimage rgb2lab). Avoids per-image min-max rescaling.
LAB_A_FIXED_MIN = -128.0
LAB_A_FIXED_MAX = 127.0


def rgb_to_hsv_pil(image: Image.Image) -> Image.Image:
    """Pack HSV channels into an RGB-mode image (H→R, S→G, V→B)."""
    rgb = image.convert("RGB")
    return Image.merge("RGB", rgb.convert("HSV").split())


def rgb_to_hs_pil(image: Image.Image, constant_v: int = 255) -> Image.Image:
    """Pack H+S with fixed V into an RGB-mode image (brightness cue removed)."""
    rgb = image.convert("RGB")
    hue, saturation, _value = rgb.convert("HSV").split()
    fixed_v = Image.new("L", rgb.size, max(0, min(255, int(constant_v))))
    return Image.merge("RGB", (hue, saturation, fixed_v))


def rgb_to_lab_a_pil(image: Image.Image) -> Image.Image:
    """Pack Lab-A into a 3-channel RGB-mode image with a fixed global scale."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float64) / 255.0
    lab_a = rgb2lab(rgb)[:, :, 1]
    lab_a = np.clip(
        (lab_a - LAB_A_FIXED_MIN) / (LAB_A_FIXED_MAX - LAB_A_FIXED_MIN),
        0.0,
        1.0,
    )
    gray = Image.fromarray((lab_a * 255.0).astype(np.uint8), mode="L")
    return Image.merge("RGB", (gray, gray, gray))


def color_mode_pil(image: Image.Image, input_mode: str) -> Image.Image:
    """Convert an RGB PIL image into the requested input-mode representation."""
    if input_mode == "rgb":
        return image.convert("RGB")
    if input_mode == "lab_a":
        return rgb_to_lab_a_pil(image)
    if input_mode == "hsv":
        return rgb_to_hsv_pil(image)
    if input_mode == "hs":
        return rgb_to_hs_pil(image)
    raise ValueError(f"Unsupported color PIL mode: {input_mode}")


def apply_input_mode_transform(image: Image.Image, transform, input_mode: str) -> torch.Tensor:
    """Apply geometric ops on RGB, convert color, then ToTensor+Normalize like RGB.

    Order matters for HS/HSV: resize/crop on RGB first so PIL does not interpolate
    across the circular hue wrap. Lab-A and RGB use the same Normalize as the
    original pipeline so the frozen DINOv2 encoder sees ImageNet-scaled inputs.
    """
    image = image.convert("RGB")
    operations = list(getattr(transform, "transforms", (transform,)))
    index = 0
    while index < len(operations) and not isinstance(operations[index], transforms.ToTensor):
        image = operations[index](image)
        index += 1

    if input_mode != "rgb":
        image = color_mode_pil(image, input_mode)

    tensor: Any = image
    while index < len(operations):
        tensor = operations[index](tensor)
        index += 1
    if not isinstance(tensor, torch.Tensor):
        raise TypeError("Transform must include ToTensor for model input")
    return tensor


def _load_gt_mask(gt, label, image: torch.Tensor, gt_transform) -> torch.Tensor:
    """Same GT rules as base MVTecDataset (good / missing mask → zeros + size check)."""
    if label == 0 or gt is None:
        mask = torch.zeros([1, image.size(-2), image.size(-1)])
    else:
        mask = Image.open(gt).convert("L")
        mask = gt_transform(mask)
    assert image.size()[1:] == mask.size()[1:], "image.size != gt.size !!!"
    return mask


class LabAImageFolder(ImageFolder):
    def __getitem__(self, index):
        path, target = self.samples[index]
        image = Image.open(path).convert("RGB")
        tensor = apply_input_mode_transform(image, self.transform, "lab_a")
        return tensor, target


class LabAMVTecDataset(MVTecDataset):
    def __getitem__(self, idx):
        img_path, gt, label, img_type = self.img_paths[idx], self.gt_paths[idx], self.labels[idx], self.types[idx]
        image = Image.open(img_path).convert("RGB")
        image = apply_input_mode_transform(image, self.transform, "lab_a")
        gt = _load_gt_mask(gt, label, image, self.gt_transform)
        return image, gt, label, img_path


class ColorModeImageFolder(ImageFolder):
    """Train loader: geometric ops on RGB → HS/HSV convert → ToTensor+Normalize."""

    def __init__(self, root, transform, input_mode: str):
        super().__init__(root, transform=transform)
        if input_mode not in {"hs", "hsv"}:
            raise ValueError(f"ColorModeImageFolder expects hs/hsv, got {input_mode}")
        self.input_mode = input_mode

    def __getitem__(self, index):
        path, target = self.samples[index]
        image = Image.open(path).convert("RGB")
        tensor = apply_input_mode_transform(image, self.transform, self.input_mode)
        return tensor, target


class ColorModeMVTecDataset(MVTecDataset):
    """Test loader: geometric ops on RGB → HS/HSV convert → ToTensor+Normalize."""

    def __init__(self, root, transform, gt_transform, phase: str, input_mode: str):
        super().__init__(root, transform=transform, gt_transform=gt_transform, phase=phase)
        if input_mode not in {"hs", "hsv"}:
            raise ValueError(f"ColorModeMVTecDataset expects hs/hsv, got {input_mode}")
        self.input_mode = input_mode

    def __getitem__(self, idx):
        img_path, gt, label, img_type = self.img_paths[idx], self.gt_paths[idx], self.labels[idx], self.types[idx]
        image = Image.open(img_path).convert("RGB")
        image = apply_input_mode_transform(image, self.transform, self.input_mode)
        gt = _load_gt_mask(gt, label, image, self.gt_transform)
        return image, gt, label, img_path


def input_mode_for(dataset_root: Path, requested: str = "auto") -> str:
    """Resolve input mode. ``auto`` always means RGB (explicit lab_a/hs/hsv required)."""
    if requested != "auto":
        mode = requested.lower()
        if mode not in SUPPORTED_INPUT_MODES:
            raise ValueError(
                f"Unsupported input mode '{requested}'. Choose one of: {', '.join(SUPPORTED_INPUT_MODES)}"
            )
        return mode
    return "rgb"


def make_train_dataset(dataset_root: Path, transform, input_mode: str):
    layout = dataset_layout_root(dataset_root)
    categories = dataset_categories(layout)
    if categories:  # as the official multi-class run: every category's training images in one set
        return ConcatDataset([make_train_dataset(layout / name, transform, input_mode) for name in categories])
    train_path = layout / "train"
    if input_mode == "lab_a":
        return LabAImageFolder(train_path, transform=transform)
    if input_mode in {"hs", "hsv"}:
        return ColorModeImageFolder(train_path, transform=transform, input_mode=input_mode)
    return ImageFolder(train_path, transform=transform)


class MultiCategoryTestDataset(ConcatDataset):
    """The test sets of a multi-class dataset one after the other (evaluations score every category on its own;
    this is for the tools that go through all the images)."""

    def __init__(self, names: list[str], datasets: list):
        super().__init__(datasets)
        self.names = names

    @property
    def labels(self) -> list:
        return [label for dataset in self.datasets for label in dataset.labels]

    @property
    def gt_paths(self) -> list:
        return [path for dataset in self.datasets for path in dataset.gt_paths]


def make_test_dataset(dataset_root: Path, transform, gt_transform, input_mode: str):
    test_root = dataset_layout_root(dataset_root)
    categories = dataset_categories(test_root)
    if categories:
        return MultiCategoryTestDataset(categories, [
            make_test_dataset(test_root / name, transform, gt_transform, input_mode) for name in categories])
    if input_mode == "lab_a":
        return LabAMVTecDataset(test_root, transform=transform, gt_transform=gt_transform, phase="test")
    if input_mode in {"hs", "hsv"}:
        return ColorModeMVTecDataset(
            test_root,
            transform=transform,
            gt_transform=gt_transform,
            phase="test",
            input_mode=input_mode,
        )
    return MVTecDataset(test_root, transform=transform, gt_transform=gt_transform, phase="test")


# Same groupings as the upstream dinomaly_2D.py script (--lc), no longer in the repository. Indices refer to the eight
# encoder layers kept in target_layers, not the raw ViT block numbers.
LAYER_GROUPS = {
    0: [[0], [1], [2], [3], [4], [5], [6], [7]],
    1: [[0, 1, 2, 3, 4, 5, 6, 7]],
    2: [[0, 1, 2, 3], [4, 5, 6, 7]],
    3: [[0, 1, 2], [3, 4, 5], [6, 7]],
    4: [[0, 1], [2, 3], [4, 5], [6, 7]],
    11: [[7]],
    12: [[3], [7]],
    14: [[1], [3], [5], [7]],
}


def build_model(
    backbone: str = "dinov2reg_vit_small_14",
    dropout: float = 0.4,
    lc: int = 2,
) -> Dinomaly:
    encoder = vit_encoder.load(backbone)
    use_dinov3 = "dinov3" in backbone.lower()
    if "small" in backbone:
        embed_dim, num_heads, target_layers = 384, 6, [2, 3, 4, 5, 6, 7, 8, 9]
    elif "base" in backbone:
        embed_dim, num_heads, target_layers = 768, 12, [2, 3, 4, 5, 6, 7, 8, 9]
    elif "large" in backbone:
        embed_dim, num_heads, target_layers = 1024, 16, [4, 6, 8, 10, 12, 14, 16, 18]
    else:
        raise ValueError(f"Unsupported backbone size: {backbone}")

    if lc not in LAYER_GROUPS:
        raise ValueError(f"Unsupported layer grouping lc={lc}; expected one of {tuple(LAYER_GROUPS)}.")
    fuse_layer_groups = LAYER_GROUPS[lc]

    bottleneck = nn.ModuleList([
        nn.Sequential(nn.Linear(embed_dim, 256), nn.Dropout(p=dropout)),
        nn.Sequential(
            nn.Linear(256, embed_dim * 4), nn.GELU(), nn.Dropout(p=dropout),
            nn.Linear(embed_dim * 4, embed_dim), nn.Dropout(p=dropout),
        ),
    ])
    decoder = nn.ModuleList([
        VitBlock(
            dim=embed_dim,
            num_heads=num_heads,
            mlp_ratio=4.,
            qkv_bias=True,
            norm_layer=partial(nn.LayerNorm, eps=1e-8),
            attn=partial(LinearAttention2, eps=1e-8),
        ) for _ in range(8)
    ])
    return Dinomaly(
        encoder=encoder,
        bottleneck=bottleneck,
        decoder=decoder,
        target_layers=target_layers,
        remove_class_token=False,
        fuse_layer_encoder=fuse_layer_groups,
        fuse_layer_decoder=fuse_layer_groups,
        context_aware_recenter=1,
        use_get_intermediate=use_dinov3,
    )


def load_checkpoint(path: str | Path, device: str | torch.device) -> tuple[dict[str, Any], dict[str, Any]]:
    checkpoint_path = Path(path).expanduser().resolve()
    payload = torch.load(checkpoint_path, map_location=device, weights_only=False)
    if isinstance(payload, dict) and "model_state_dict" in payload:
        return payload["model_state_dict"], payload.get("metadata", {})
    return payload, {}


def setup_seed(seed: int) -> None:
    """Match the 2D training script: same RNGs, deterministic cuDNN."""
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    np.random.seed(seed)
    random.seed(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False


def train_model(config: dict[str, Any], log) -> Path:
    experiment_dir = Path(config["experiment_dir"]).expanduser().resolve()
    output = (
        config.get("checkpoint_output_path")
        or config.get("checkpoint_path")
        or config.get("checkpoint_copy")
    )
    checkpoint_path = (
        Path(output).expanduser().resolve()
        if output
        else experiment_dir / "checkpoint.pth"
    )
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    if checkpoint_path.exists():
        raise FileExistsError(f"Checkpoint already exists: {checkpoint_path}")

    dataset_root = resolve_dataset_root(config["dataset_path"])
    input_mode = input_mode_for(dataset_root, config["input_mode"])
    device = torch.device(config["device"])
    setup_seed(int(config["seed"]))

    transform, _ = get_data_transforms(config["image_size"], config["crop_size"])
    train_data = make_train_dataset(dataset_root, transform, input_mode)
    worker_count = int(config["workers"])
    loader = DataLoader(
        train_data,
        batch_size=config["batch_size"],
        shuffle=True,
        num_workers=worker_count,
        drop_last=True,
        # A small training folder finishes an epoch in a few seconds. Recreating
        # the worker processes every epoch copies the whole training process and
        # stalls the machine. Keep them for the run; the batches are unchanged.
        persistent_workers=worker_count > 0,
    )
    if len(loader) == 0:
        raise ValueError("Training dataset is smaller than the batch size; reduce --batch-size.")

    model = build_model(config["backbone"], config["dropout"], int(config.get("lc", 2))).to(device)
    model.init_weights()
    trainable = nn.ModuleList([model.bottleneck, model.decoder])
    optimizer = StableAdamW(
        [
            {"params": model.bottleneck[0].parameters(), "lr": 2e-4},
            {"params": model.bottleneck[1].parameters()},
            {"params": model.decoder.parameters()},
        ],
        lr=2e-3,
        betas=(0.9, 0.999),
        weight_decay=1e-4,
        eps=1e-10,
    )
    scheduler = WarmupCosineScheduler(
        optimizer, final_ratio=1.0, total_epochs=config["total_iters"], warmup_epochs=100
    )

    log(f"Dataset: {dataset_root}")
    categories = dataset_summary(dataset_root).get("categories")
    if categories:
        log(f"Multi-class dataset, {len(categories)} categories trained together: "
            + ", ".join(f"{name} ({counts['train_good']} train images)" for name, counts in categories.items()))
    log(f"Input mode: {input_mode}")
    log(f"Layer grouping: lc={int(config.get('lc', 2))}")
    log(f"Training images: {len(train_data)}")
    log(f"Training iterations: {config['total_iters']}")
    log(f"Device: {device}")

    it = 0
    final_loss = None
    epochs = int(np.ceil(config["total_iters"] / len(loader)))
    for _ in range(epochs):
        model.train()
        for images, _ in loader:
            images = images.to(device)
            en, de = model(images)
            p = min(config["loose_ratio"] * it / 1000, config["loose_ratio"])
            loss = global_cosine_hm_percent(en, de, p=p, factor=0.1)
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(trainable.parameters(), max_norm=0.1)
            optimizer.step()
            scheduler.step()
            final_loss = float(loss.item())
            it += 1
            if it % 100 == 0:
                log(f"iteration {it}/{config['total_iters']} loss={final_loss:.6f} p={p:.4f}")
            write_training_progress(config, it, final_loss)
            if it == config["total_iters"]:
                break
        if it == config["total_iters"]:
            break

    metadata = dict(config)
    metadata.update({
        "created_at_utc": config.get("created_at_utc", utc_now()),
        "completed_at_utc": utc_now(),
        "input_mode_resolved": input_mode,
        "dataset": dataset_summary(dataset_root),
        "final_loss": final_loss,
        "git": git_info(),
    })
    metadata["checkpoint_path"] = str(checkpoint_path)
    metadata["checkpoint_name"] = config.get("checkpoint_name") or checkpoint_path.stem
    temporary_path = checkpoint_path.with_name(
        f".{checkpoint_path.name}.{os.getpid()}.tmp"
    )
    try:
        torch.save({
            "model_state_dict": model.state_dict(),
            "optimizer_state_dict": optimizer.state_dict(),
            "metadata": metadata,
        }, temporary_path)
        temporary_path.replace(checkpoint_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    json_dump(metadata, experiment_dir / "config.json")
    json_dump({
        "checkpoint": str(checkpoint_path),
        "checkpoint_path": str(checkpoint_path),
        "checkpoint_name": metadata["checkpoint_name"],
        "experiment_dir": str(experiment_dir),
        "dataset_path": str(dataset_root),
        "backbone": config.get("backbone"),
        "total_iters": config.get("total_iters"),
        "image_size": config.get("image_size"),
        "crop_size": config.get("crop_size"),
        "batch_size": config.get("batch_size"),
        "final_loss": final_loss,
        "created_at_utc": metadata.get("created_at_utc"),
        "completed_at_utc": metadata.get("completed_at_utc"),
    }, checkpoint_path.with_suffix(".json"))
    log(f"Checkpoint saved: {checkpoint_path}")
    return checkpoint_path


def metrics_from_gated_maps(
    scores: np.ndarray, labels: np.ndarray, pixel_maps: np.ndarray | None, pixel_gts: np.ndarray | None,
) -> dict[str, Any]:
    """The platform's metrics for scores and (optionally) 256x256 maps that were post-processed. The image F1 and its
    threshold are the best over all thresholds, as in a standard evaluation."""
    metrics: dict[str, Any] = {}
    if len(np.unique(labels)) > 1:
        metrics["Sample_AUROC"] = float(roc_auc_score(labels, scores))
        metrics["Sample_AP"] = float(average_precision_score(labels, scores))
        metrics["Sample_F1"] = float(f1_score_max(labels, scores))
        if pixel_maps is not None and pixel_gts is not None:
            flat_gt, flat_pr = pixel_gts.ravel(), pixel_maps.ravel()
            metrics["Pixel_AUROC"] = float(roc_auc_score(flat_gt, flat_pr))
            metrics["Pixel_AP"] = float(average_precision_score(flat_gt, flat_pr))
            metrics["Pixel_F1"] = float(f1_score_max(flat_gt, flat_pr))
            metrics["Pixel_AUPRO"] = float(aupro_to_fpr(pixel_gts, pixel_maps))   # comparable with an ungated map's
        metrics["Optimal_Threshold_F1"] = float(return_best_thr(labels, scores))
    else:
        metrics.update({
            "evaluation": "baseline_only", "reason": "test set does not contain both normal and defective labels",
            "Score_mean": float(scores.mean()), "Score_std": float(scores.std()), "Score_max": float(scores.max()),
        })
    return metrics


def write_evaluation_files(output_dir: Path, metrics: dict[str, Any], names: list, labels: np.ndarray, scores: np.ndarray) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_dump(metrics, output_dir / "metrics.json")
    (output_dir / "metrics.csv").write_text("Metric,Value\n" + "\n".join(f"{k},{v}" for k, v in metrics.items()) + "\n")
    with (output_dir / "individual_scores.csv").open("w") as handle:
        handle.write("Image,Label,Score\n")
        for name, label, score in zip(names, labels, scores):
            handle.write(f"{Path(name).name},{label},{score}\n")


def _evaluate_gated(model, loader, test_data, labels, post: PostProcess, device, image_size: int, crop_size: int,
                    has_masks: bool, base_metrics: dict[str, Any], output_dir: Path, log) -> dict[str, Any]:
    """Run the model on the images as they are (the whole card), gate each anomaly map (YOLO zones, green) and score
    what is left, like the original infer_yolo_gated_with_closing.py script (no longer in the repository)."""
    gaussian_kernel = get_gaussian_kernel(kernel_size=5, sigma=4).to(device)
    detector = None
    if post.zones:
        from dataset_ops.yolo_zones import ZoneDetector

        detector = ZoneDetector(post.zones.path, post.zones.confidence, str(device))
        log(f"YOLO model: {post.zones.model} (confidence {post.zones.confidence:.2f}); classes {detector.names}; "
            f"kept {list(post.zones.kept)}; ignored {list(post.zones.ignored) or '(none)'}")
    scores, names, infos, pixel_maps, pixel_gts = [], [], [], [], []
    with torch.no_grad():
        for images, gts, _, paths in loader:
            en, de = model(images.to(device))
            amap, _ = cal_anomaly_maps(en, de, images.shape[-1])
            # blurred at the model's resolution, gated there, like the full-card tool
            blurred = postprocess_anomaly_map(amap, resize_mask=None, gaussian_kernel=gaussian_kernel)[:, 0].cpu().numpy()
            gated = []
            for one, path in zip(blurred, paths):
                boxes = detector.detect(path) if detector else None
                result, info = gate_map(one, np.asarray(Image.open(path).convert("RGB")), post, image_size, crop_size, boxes)
                gated.append(result)
                infos.append({**info, "yolo": boxes or []})
            gated = np.stack(gated)
            scores.extend(score_from_map(one) for one in gated)
            names.extend(paths)
            if has_masks:
                small = torch.nn.functional.interpolate(torch.from_numpy(gated)[:, None], size=256, mode="bilinear", align_corners=False)
                pixel_maps.append(small[:, 0].numpy())
                pixel_gts.append((torch.nn.functional.interpolate(gts.float(), size=256, mode="nearest")[:, 0] > 0.5).numpy())
            log(f"Processed {len(names)}/{len(test_data)}")
    scores = np.asarray(scores)
    log(f"Post-processing: {post.as_dict()['label']}")
    metrics = metrics_from_gated_maps(
        scores, labels, np.concatenate(pixel_maps) if has_masks else None, np.concatenate(pixel_gts) if has_masks else None)
    if len(np.unique(labels)) > 1 and not has_masks:
        metrics = {"evaluation": "image_level_only",
                   "reason": "pixel ground-truth masks are missing for one or more test/bad images", **metrics}
    metrics.update(base_metrics)
    metrics["postprocess"] = post.as_dict()
    metrics["postprocess_summary"] = {
        "images": len(infos),
        "zones_found": sum("kept_classes" in info["gate"] for info in infos) if post.zones else None,
        "no_zone_full_map": sum("fallback_full_heatmap" in info["gate"] for info in infos) if post.zones else None,
        "ignored_zeroed": sum("zero_ignored" in info["gate"] for info in infos) if post.zones else None,
        "green_zeroed": sum("suppress_green" in info["gate"] for info in infos) if post.green else None,
    }
    write_evaluation_files(output_dir, metrics, names, labels, scores)
    write_gate_details(output_dir, names, labels, scores, infos)
    log(f"Metrics saved: {output_dir / 'metrics.json'}")
    return metrics


def write_gate_details(output_dir: Path, names: list, labels: np.ndarray, scores: np.ndarray, infos: list[dict]) -> None:
    """What was done to each image's map: how it was gated, how much of it was green, the YOLO boxes found."""
    with (output_dir / "gated_scores.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Image", "Label", "Score", "Gate", "Green_Ratio", "YOLO_Boxes"])
        for name, label, score, info in zip(names, labels, scores, infos):
            boxes = [{"class": box["class_name"], "confidence": round(box["confidence"], 4),
                      "xyxy": [round(value, 1) for value in box["xyxy"]]} for box in info["yolo"]]
            writer.writerow([Path(name).name, int(label), float(score), info["gate"], round(info["green_ratio"], 4), json.dumps(boxes)])


CATEGORY_METRICS = ("Sample_AUROC", "Sample_AP", "Sample_F1", "Pixel_AUROC", "Pixel_AP", "Pixel_F1", "Pixel_AUPRO")


def category_mean_metrics(per_category: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The mean of each metric over the categories that have it, as the official multi-class run reports it."""
    means: dict[str, Any] = {}
    for key in CATEGORY_METRICS:
        values = [m[key] for m in per_category.values() if isinstance(m.get(key), (int, float))]
        if values:
            means[key] = float(np.mean(values))
    return means


def _evaluate_categories(checkpoint_path, root: Path, categories: list[str], output_dir: Path,
                         config_override: dict[str, Any] | None, log) -> dict[str, Any]:
    """Evaluate a multi-class dataset: the model scores every category's test set on its own (its folder under
    categories/), and the metrics are those of each category and their mean (the top-level numbers)."""
    layout = dataset_layout_root(root)
    per_category: dict[str, dict[str, Any]] = {}
    for index, name in enumerate(categories, 1):
        log(f"Category {index}/{len(categories)}: {name}")
        per_category[name] = evaluate_model(checkpoint_path, layout / name, output_dir / "categories" / name,
                                            config_override, log)
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    means = category_mean_metrics(per_category)
    first = next(iter(per_category.values()))
    metrics: dict[str, Any] = {"multi_class": True, "categories": per_category, "category_names": categories}
    if not any(key.startswith("Pixel_") for key in means):
        reasons = {m.get("reason") for m in per_category.values() if m.get("reason")}
        metrics.update({"evaluation": "image_level_only" if means else "baseline_only", "reason": " / ".join(sorted(reasons))
                        or "pixel ground-truth masks are missing for one or more test/bad images"})
    metrics.update(means)
    metrics.update({
        "test_samples": sum(int(m.get("test_samples", 0)) for m in per_category.values()),
        "test_good": sum(int(m.get("test_good", 0)) for m in per_category.values()),
        "test_bad": sum(int(m.get("test_bad", 0)) for m in per_category.values()),
        "checkpoint_path": str(Path(checkpoint_path).resolve()),
        "dataset_path": str(root),
        "input_mode": first.get("input_mode"),
        "created_at_utc": utc_now(),
    })
    if "postprocess" in first:
        metrics["postprocess"] = first["postprocess"]
    output_dir.mkdir(parents=True, exist_ok=True)
    json_dump(metrics, output_dir / "metrics.json")
    scalar = {k: v for k, v in metrics.items() if not isinstance(v, (dict, list))}
    (output_dir / "metrics.csv").write_text("Metric,Value\n" + "\n".join(f"{k},{v}" for k, v in scalar.items()) + "\n")
    with (output_dir / "metrics_by_category.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Category", *CATEGORY_METRICS, "test_good", "test_bad"])
        for name, m in per_category.items():
            writer.writerow([name, *(m.get(key, "") for key in CATEGORY_METRICS), m.get("test_good", ""), m.get("test_bad", "")])
        writer.writerow(["mean", *(means.get(key, "") for key in CATEGORY_METRICS), "", ""])
    with (output_dir / "individual_scores.csv").open("w") as handle:
        handle.write("Image,Label,Score,Category\n")
        for name in categories:
            rows = (output_dir / "categories" / name / "individual_scores.csv").read_text().splitlines()[1:]
            handle.writelines(f"{row},{name}\n" for row in rows)
    log("Mean over categories: " + ", ".join(f"{key}={value:.4f}" for key, value in means.items()))
    log(f"Metrics saved: {output_dir / 'metrics.json'}")
    return metrics


def evaluate_model(
    checkpoint_path: str | Path,
    dataset_root: str | Path,
    output_dir: Path,
    config_override: dict[str, Any] | None = None,
    log=print,
) -> dict[str, Any]:
    device = torch.device((config_override or {}).get("device", "cuda" if torch.cuda.is_available() else "cpu"))
    root = resolve_dataset_root(dataset_root)
    categories = dataset_categories(dataset_layout_root(root))
    if categories:
        return _evaluate_categories(checkpoint_path, root, categories, output_dir, config_override, log)
    state_dict, checkpoint_metadata = load_checkpoint(checkpoint_path, device)
    train_meta = checkpoint_metadata.get("dataset", {})
    requested_mode = (config_override or {}).get("input_mode", "auto")
    mode = checkpoint_metadata.get("input_mode_resolved") or input_mode_for(root, requested_mode)
    lc = int(checkpoint_metadata.get("lc", (config_override or {}).get("lc", 2)))
    model = build_model(
        checkpoint_metadata.get("backbone", (config_override or {}).get("backbone", "dinov2reg_vit_small_14")),
        float(checkpoint_metadata.get("dropout", (config_override or {}).get("dropout", 0.4))),
        lc,
    ).to(device)
    model.load_state_dict(state_dict)
    model.eval()
    image_size = int(checkpoint_metadata.get("image_size", (config_override or {}).get("image_size", 448)))
    crop_size = int(checkpoint_metadata.get("crop_size", (config_override or {}).get("crop_size", 392)))
    transform, gt_transform = get_data_transforms(image_size, crop_size)
    test_data = make_test_dataset(root, transform, gt_transform, mode)
    loader = DataLoader(test_data, batch_size=int((config_override or {}).get("batch_size", 16)), shuffle=False, num_workers=int((config_override or {}).get("workers", 2)))
    labels = np.asarray(test_data.labels).astype(int)
    log(f"Dataset: {root}")
    log(f"Checkpoint: {Path(checkpoint_path).resolve()}")
    log(f"Input mode: {mode}; layer grouping lc={lc}; test samples: {len(test_data)}")

    has_anomalies = bool(np.any(labels == 1))
    has_all_anomaly_masks = has_anomalies and all(
        gt is not None
        for gt, label in zip(test_data.gt_paths, labels)
        if label == 1
    )

    post = PostProcess.from_dict((config_override or {}).get("postprocess"), trusted=True)
    if post is not None:
        if post.zones and not Path(post.zones.path).is_file():
            raise ValueError(f"The YOLO model {post.zones.model!r} was not found ({post.zones.path or 'no path'}).")
        if mode != "rgb":
            raise ValueError("Post-processing works on plain RGB images; this dataset's images are converted "
                             f"({mode}).")
        base = {
            "test_samples": len(test_data), "test_good": int((labels == 0).sum()), "test_bad": int((labels == 1).sum()),
            "checkpoint_path": str(Path(checkpoint_path).resolve()), "dataset_path": str(root), "input_mode": mode,
            "created_at_utc": utc_now(),
        }
        return _evaluate_gated(model, loader, test_data, labels, post, device, image_size, crop_size,
                               has_all_anomaly_masks, base, output_dir, log)

    metrics: dict[str, Any]
    if len(np.unique(labels)) > 1 and has_all_anomaly_masks:
        values = evaluation_batch(model, loader, device, max_ratio=0.01, resize_mask=256)
        metrics = dict(zip(
            ["Sample_AUROC", "Sample_AP", "Sample_F1", "Pixel_AUROC", "Pixel_AP", "Pixel_F1", "Pixel_AUPRO"],
            [float(x) for x in values],
        ))
    else:
        metrics = {
            "evaluation": "image_level_only" if len(np.unique(labels)) > 1 else "baseline_only",
            "reason": (
                "pixel ground-truth masks are missing for one or more test/bad images"
                if len(np.unique(labels)) > 1
                else "test set does not contain both normal and defective labels"
            ),
        }

    scores = []
    image_names = []
    # Same image-level score recipe as evaluation_batch (resize 256 + Gaussian + top 1%).
    gaussian_kernel = get_gaussian_kernel(kernel_size=5, sigma=4).to(device)
    with torch.no_grad():
        for images, _, _, paths in loader:
            en, de = model(images.to(device))
            anomaly_map, _ = cal_anomaly_maps(en, de, images.shape[-1])
            anomaly_map = postprocess_anomaly_map(
                anomaly_map, resize_mask=256, gaussian_kernel=gaussian_kernel
            )
            scores.extend(image_level_score_from_map(anomaly_map, max_ratio=0.01).cpu().tolist())
            image_names.extend(paths)
    scores = np.asarray(scores)
    if len(np.unique(labels)) > 1:
        metrics.setdefault("Sample_AUROC", float(roc_auc_score(labels, scores)))
        metrics.setdefault("Sample_AP", float(average_precision_score(labels, scores)))
        metrics["Optimal_Threshold_F1"] = float(return_best_thr(labels, scores))
    else:
        metrics.update({
            "Score_mean": float(scores.mean()),
            "Score_std": float(scores.std()),
            "Score_max": float(scores.max()),
            "Threshold_3sigma": float(scores.mean() + 3 * scores.std()),
            "Threshold_5sigma": float(scores.mean() + 5 * scores.std()),
        })
    metrics.update({
        "test_samples": len(test_data),
        "test_good": int((labels == 0).sum()),
        "test_bad": int((labels == 1).sum()),
        "checkpoint_path": str(Path(checkpoint_path).resolve()),
        "dataset_path": str(root),
        "input_mode": mode,
        "created_at_utc": utc_now(),
    })
    output_dir.mkdir(parents=True, exist_ok=True)
    json_dump(metrics, output_dir / "metrics.json")
    (output_dir / "metrics.csv").write_text("Metric,Value\n" + "\n".join(f"{k},{v}" for k, v in metrics.items()) + "\n")
    with (output_dir / "individual_scores.csv").open("w") as handle:
        handle.write("Image,Label,Score\n")
        for name, label, score in zip(image_names, labels, scores):
            handle.write(f"{Path(name).name},{label},{score}\n")
    log(f"Metrics saved: {output_dir / 'metrics.json'}")
    return metrics


def compose_side_by_side_visualization(
    original_rgb: np.ndarray,
    heatmap_bgr: np.ndarray,
    filename: str,
    gt_label: str,
    decision: str,
    score: float,
    threshold: float,
    correct: bool,
    right_label: str = "HEATMAP",
    banner: bool = True,
    labels: bool = True,
) -> np.ndarray:
    """Build original | heatmap panel with GT / score / decision banner (`right_label` names the right picture)."""
    left = cv2.cvtColor(original_rgb, cv2.COLOR_RGB2BGR)
    right = heatmap_bgr
    height = max(left.shape[0], right.shape[0])

    def resize_to_height(image: np.ndarray, target_height: int) -> np.ndarray:
        if image.shape[0] == target_height:
            return image
        scale = target_height / image.shape[0]
        width = max(1, int(round(image.shape[1] * scale)))
        return cv2.resize(image, (width, target_height), interpolation=cv2.INTER_LINEAR)

    left = resize_to_height(left, height)
    right = resize_to_height(right, height)
    gap = 12
    body = np.full((height, left.shape[1] + gap + right.shape[1], 3), 255, dtype=np.uint8)
    body[:, : left.shape[1]] = left
    body[:, left.shape[1] + gap :] = right

    # The column labels are drawn on the pictures (smaller on small pictures, where full size would cover them); the
    # information banner above them is optional (the platform's gallery shows the same facts as text, and the banner
    # is cut off on small images).
    label_scale = max(0.45, min(1.0, height / 500))
    outline, line = max(1, round(3 * label_scale)), max(1, round(1 * label_scale))
    baseline = max(16, int(36 * label_scale))
    for text, x in (("ORIGINAL", 16), (right_label, left.shape[1] + gap + 16)) if labels else ():
        cv2.putText(body, text, (x, baseline), cv2.FONT_HERSHEY_SIMPLEX, label_scale, (0, 0, 0), outline, cv2.LINE_AA)
        cv2.putText(body, text, (x, baseline), cv2.FONT_HERSHEY_SIMPLEX, label_scale, (255, 255, 255), line, cv2.LINE_AA)
    if not banner:
        return body
    banner_height = 96
    banner = np.full((banner_height, body.shape[1], 3), 32, dtype=np.uint8)
    match_text = "CORRECT" if correct else "WRONG"
    match_color = (60, 180, 75) if correct else (50, 50, 220)
    lines = [
        f"{filename}",
        f"Original GT: {gt_label}    |    Model: {decision}    |    {match_text}",
        f"Score: {score:.5f}    |    Threshold: {threshold:.5f}    |    Left: original    Right: {right_label.lower()}",
    ]
    y = 28
    for line in lines:
        cv2.putText(banner, line, (16, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (240, 240, 240), 1, cv2.LINE_AA)
        y += 28
    cv2.rectangle(banner, (body.shape[1] - 160, 18), (body.shape[1] - 16, 78), match_color, -1)
    cv2.putText(
        banner,
        match_text,
        (body.shape[1] - 148, 58),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return np.vstack([banner, body])


def visualize_model(
    checkpoint_path: str | Path,
    dataset_root: str | Path,
    output_dir: Path,
    threshold: float | None = None,
    config_override: dict[str, Any] | None = None,
    log=print,
    limit: int | None = None,
    full_image: bool = False,
) -> dict[str, Any]:
    device = torch.device((config_override or {}).get("device", "cuda" if torch.cuda.is_available() else "cpu"))
    state_dict, metadata = load_checkpoint(checkpoint_path, device)
    root = resolve_dataset_root(dataset_root)
    mode = metadata.get("input_mode_resolved") or input_mode_for(root, (config_override or {}).get("input_mode", "auto"))
    image_size = int(metadata.get("image_size", 448))
    crop_size = int(metadata.get("crop_size", 392))
    transform, gt_transform = get_data_transforms(image_size, crop_size)
    test_data = make_test_dataset(root, transform, gt_transform, mode)
    model = build_model(
        metadata.get("backbone", "dinov2reg_vit_small_14"),
        float(metadata.get("dropout", 0.4)),
        int(metadata.get("lc", 2)),
    ).to(device)
    model.load_state_dict(state_dict)
    model.eval()

    records = []
    count = len(test_data) if limit is None else min(limit, len(test_data))
    gaussian_kernel = get_gaussian_kernel(kernel_size=5, sigma=4).to(device)
    with torch.no_grad():
        for index in range(count):
            image, _, label, path = test_data[index]
            en, de = model(image.unsqueeze(0).to(device))
            anomaly_map, _ = cal_anomaly_maps(en, de, image.shape[-1])
            scored_map = postprocess_anomaly_map(
                anomaly_map, resize_mask=256, gaussian_kernel=gaussian_kernel
            )
            score = float(image_level_score_from_map(scored_map, max_ratio=0.01).item())
            # Keep display map at model resolution but apply the same blur used for scoring.
            display_map = postprocess_anomaly_map(
                anomaly_map, resize_mask=None, gaussian_kernel=gaussian_kernel
            )
            records.append(
                {
                    "path": path,
                    "label": int(label),
                    "score": score,
                    "map": display_map[0, 0].cpu().numpy(),
                }
            )

    labels = np.asarray([record["label"] for record in records])
    scores = np.asarray([record["score"] for record in records])
    if threshold is None:
        threshold = float(return_best_thr(labels, scores)) if len(np.unique(labels)) > 1 else float(scores.mean() + 3 * scores.std())
    output_dir.mkdir(parents=True, exist_ok=True)
    normal_dir, anomaly_dir = output_dir / "normal", output_dir / "anomaly"
    normal_dir.mkdir(); anomaly_dir.mkdir()
    display_transform = transforms.Compose([transforms.Resize((image_size, image_size)), transforms.CenterCrop(crop_size)])
    for record in records:
        source = Image.open(record["path"]).convert("RGB")
        if full_image:
            original_width, original_height = source.size
            resized = np.asarray(source.resize((image_size, image_size)))
            base = resized
            map_width = map_height = crop_size
            offset_x = (image_size - crop_size) // 2
            offset_y = (image_size - crop_size) // 2
            original_panel = np.asarray(source)
        else:
            original = display_transform(source)
            base = np.asarray(original)
            map_width = map_height = base.shape[1]
            offset_x = offset_y = 0
            original_panel = base

        amap = cv2.resize(record["map"], (crop_size, crop_size))
        amap = (amap - amap.min()) / (amap.max() - amap.min() + 1e-8)
        heatmap_crop = cv2.applyColorMap(np.uint8(amap * 255), cv2.COLORMAP_JET)
        if full_image:
            overlay = cv2.cvtColor(base, cv2.COLOR_RGB2BGR)
            region = overlay[offset_y:offset_y + map_height, offset_x:offset_x + map_width]
            overlay[offset_y:offset_y + map_height, offset_x:offset_x + map_width] = cv2.addWeighted(
                region, 0.55, heatmap_crop, 0.45, 0
            )
            overlay = cv2.resize(overlay, (original_width, original_height), interpolation=cv2.INTER_LINEAR)
        else:
            overlay = cv2.addWeighted(cv2.cvtColor(base, cv2.COLOR_RGB2BGR), 0.55, heatmap_crop, 0.45, 0)

        decision = "ANOMALY" if record["score"] > threshold else "NORMAL"
        gt_name = "BAD" if record["label"] == 1 else "GOOD"
        correct = (decision == "ANOMALY" and record["label"] == 1) or (
            decision == "NORMAL" and record["label"] == 0
        )
        panel = compose_side_by_side_visualization(
            original_rgb=original_panel,
            heatmap_bgr=overlay,
            filename=Path(record["path"]).name,
            gt_label=gt_name,
            decision=decision,
            score=record["score"],
            threshold=threshold,
            correct=correct,
        )
        category = anomaly_dir if decision == "ANOMALY" else normal_dir
        output_path = (
            category
            / f"{Path(record['path']).stem}_gt-{gt_name.lower()}_pred-{decision.lower()}_score_{record['score']:.5f}.png"
        )
        cv2.imwrite(str(output_path), panel)
        record.pop("map")
        record["output_path"] = str(output_path)
        record["decision"] = decision
        record["gt_label"] = gt_name
        record["correct"] = correct

    json_dump({
        "created_at_utc": utc_now(),
        "checkpoint_path": str(Path(checkpoint_path).resolve()),
        "dataset_path": str(root),
        "threshold": threshold,
        "input_mode": mode,
        "samples": len(records),
        "full_image": full_image,
        "layout": "original | heatmap side-by-side with GT label, score, and model decision",
        "model_input_size": image_size,
        "model_crop_size": crop_size,
    }, output_dir / "visualization_config.json")
    with (output_dir / "scores.csv").open("w") as handle:
        handle.write("Image,Label,GT,Score,Decision,Correct,Output\n")
        for record in records:
            handle.write(
                f"{Path(record['path']).name},{record['label']},{record['gt_label']},"
                f"{record['score']},{record['decision']},{record['correct']},{record['output_path']}\n"
            )
    log(f"Visualizations saved: {output_dir}")
    return {"threshold": threshold, "samples": len(records), "output_dir": str(output_dir)}
