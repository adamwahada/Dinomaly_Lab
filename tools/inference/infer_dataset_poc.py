#!/usr/bin/env python3
"""Interactive Dinomaly2 dataset inference using the PCB POC map logic.

Accepts either a Dinomaly/MVTec dataset root containing test/<class>/ images,
the dataset's test directory itself, or a directory of images. Original labels
determine output folders; model predictions are recorded separately in CSV.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dinomaly_core.dataset import get_data_transforms  # noqa: E402
from dinomaly_core.runner import (  # noqa: E402
    apply_input_mode_transform,
    build_model,
    input_mode_for,
    load_checkpoint,
    resolve_dataset_root,
)
from dinomaly_core.utils import cal_anomaly_maps  # noqa: E402


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
DEFAULT_CHECKPOINT = PROJECT_ROOT / "experiments/2026_v1/checkpoint.pth"


def prompt(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(f"{label}{suffix}: ").strip()
    return answer or (default or "")


def discover_images(dataset_path: Path) -> tuple[Path, list[tuple[Path, int | None, str]]]:
    """Find test images and preserve source folder labels when present."""
    path = dataset_path.expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Dataset directory not found: {path}")

    # A user may paste either the dataset root or its test directory.
    if path.name.lower() != "test" and (path / "test").is_dir():
        candidate = path / "test"
        if any(p.is_dir() for p in candidate.iterdir()):
            path = candidate

    # Support the repository's optional nested `pcb/` layout.
    if not any(p.is_dir() for p in path.iterdir()) and (path / "pcb").is_dir():
        path = path / "pcb"

    class_dirs = sorted((p for p in path.iterdir() if p.is_dir()), key=lambda p: p.name.lower())
    rows: list[tuple[Path, int | None, str]] = []
    if class_dirs:
        for class_dir in class_dirs:
            folder = class_dir.name
            label = 0 if folder.lower() in {"good", "ok", "normal"} else 1
            for image in sorted(class_dir.rglob("*")):
                if image.is_file() and image.suffix.lower() in IMAGE_EXTENSIONS:
                    rows.append((image, label, folder))
    else:
        for image in sorted(path.rglob("*")):
            if image.is_file() and image.suffix.lower() in IMAGE_EXTENSIONS:
                rows.append((image, None, "unlabeled"))

    if not rows:
        raise FileNotFoundError(f"No supported images found under: {path}")
    return path, rows


class InferenceImages(Dataset):
    def __init__(self, rows, transform, mode: str):
        self.rows = rows
        self.transform = transform
        self.mode = mode

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        path, label, folder = self.rows[index]
        image = Image.open(path).convert("RGB")
        tensor = apply_input_mode_transform(image, self.transform, self.mode)
        return tensor, str(path), -1 if label is None else label, folder


def gaussian_smooth(anomaly_map: torch.Tensor, kernel_size: int = 5, sigma: float = 2.0):
    coordinates = torch.arange(
        kernel_size, device=anomaly_map.device, dtype=anomaly_map.dtype
    ) - kernel_size // 2
    gaussian = torch.exp(-(coordinates**2) / (2 * sigma**2))
    gaussian = gaussian / gaussian.sum()
    kernel = torch.outer(gaussian, gaussian)
    kernel = kernel / kernel.sum()
    weights = kernel.view(1, 1, kernel_size, kernel_size).repeat(
        anomaly_map.shape[1], 1, 1, 1
    )
    return F.conv2d(anomaly_map, weights, padding=kernel_size // 2, groups=anomaly_map.shape[1])


def restore_map(anomaly_map: np.ndarray, image_size: int, crop_size: int, original_size):
    # POC logic: normalize each image map, restore its CenterCrop into the
    # 448x448 resized-image frame, then resize to the source image dimensions.
    normalized = anomaly_map - anomaly_map.min()
    maximum = normalized.max()
    if maximum > 1e-8:
        normalized = normalized / maximum
    anomaly_u8 = np.uint8(normalized * 255)
    crop_map = cv2.resize(anomaly_u8, (crop_size, crop_size))
    margin = (image_size - crop_size) // 2
    full_frame = np.zeros((image_size, image_size), dtype=np.uint8)
    full_frame[margin:margin + crop_size, margin:margin + crop_size] = crop_map
    return cv2.resize(full_frame, original_size)


def extract_boxes(anomaly_u8: np.ndarray, original_size: tuple[int, int]):
    _, hot_mask = cv2.threshold(anomaly_u8, 235, 255, cv2.THRESH_BINARY)
    hot_mask = cv2.dilate(hot_mask, np.ones((9, 9), np.uint8), iterations=2)
    contours, _ = cv2.findContours(hot_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    image_area = original_size[0] * original_size[1]
    boxes = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        x, y, width, height = cv2.boundingRect(contour)
        if width * height >= image_area * 0.001:
            boxes.append([int(x), int(y), int(x + width), int(y + height)])
    return boxes


def save_overlay(source: Image.Image, anomaly_u8: np.ndarray, destination: Path, boxes=None):
    original_rgb = np.asarray(source.convert("RGB"))
    original_bgr = cv2.cvtColor(original_rgb, cv2.COLOR_RGB2BGR)
    heat_bgr = cv2.applyColorMap(anomaly_u8, cv2.COLORMAP_JET)
    overlay_bgr = cv2.addWeighted(original_bgr, 0.65, heat_bgr, 0.35, 0)
    if boxes:
        for x1, y1, x2, y2 in boxes:
            cv2.rectangle(overlay_bgr, (x1, y1), (x2, y2), (0, 0, 255), 4)
    overlay_rgb = cv2.cvtColor(overlay_bgr, cv2.COLOR_BGR2RGB)
    output = Image.fromarray(overlay_rgb)
    # Preserve source EXIF orientation so viewers rotate original and overlays
    # consistently. The pixels sent to the model remain POC-compatible.
    exif = source.getexif()
    save_kwargs = {"quality": 95}
    if exif:
        save_kwargs["exif"] = exif.tobytes()
    output.save(destination, **save_kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", help="Dinomaly dataset root, test directory, or image directory")
    parser.add_argument("--checkpoint", help="Dinomaly2 checkpoint path")
    parser.add_argument("--threshold", type=float, help="Fixed image-score threshold; blank in interactive mode saves scores without OK/NG")
    parser.add_argument("--output", help="Output directory; defaults beside the checkpoint")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--input-mode", choices=("auto", "rgb", "lab_a", "hs", "hsv"), default="auto")
    args = parser.parse_args()

    checkpoint_text = args.checkpoint or prompt("Checkpoint path", str(DEFAULT_CHECKPOINT))
    checkpoint = Path(checkpoint_text).expanduser().resolve()
    if not checkpoint.is_file():
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint}")
    _, metadata = load_checkpoint(checkpoint, "cpu")
    dataset_default = metadata.get("dataset_path") or metadata.get("dataset", {}).get("dataset_root")
    dataset_text = args.dataset or prompt("Dataset path", dataset_default)
    if not dataset_text:
        raise ValueError("Dataset path is required")
    dataset_path = Path(dataset_text).expanduser().resolve()

    threshold = args.threshold
    if threshold is None and sys.stdin.isatty():
        meta_threshold = metadata.get("threshold", metadata.get("image_threshold"))
        value = prompt(
            "Fixed anomaly threshold (blank = scores/heatmaps only)",
            "" if meta_threshold is None else str(meta_threshold),
        )
        threshold = float(value) if value else None

    device = torch.device(
        args.device if args.device != "auto" else ("cuda" if torch.cuda.is_available() else "cpu")
    )
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is not available")

    image_size = int(metadata.get("image_size", 448))
    crop_size = int(metadata.get("crop_size", 392))
    mode = metadata.get("input_mode_resolved") or metadata.get("input_mode")
    if args.input_mode != "auto":
        mode = args.input_mode
    if mode not in {"rgb", "lab_a", "hs", "hsv"}:
        mode = input_mode_for(dataset_path, "auto")

    source_root, rows = discover_images(dataset_path)
    transform, _ = get_data_transforms(image_size, crop_size)
    dataset = InferenceImages(rows, transform, mode)
    loader = DataLoader(dataset, batch_size=8, shuffle=False, num_workers=2)

    backbone = metadata.get("backbone", "dinov2reg_vit_base_14")
    dropout = float(metadata.get("dropout", 0.4))
    model = build_model(backbone, dropout, int(metadata.get("lc", 2))).to(device)
    state_dict, _ = load_checkpoint(checkpoint, device)
    model.load_state_dict(state_dict)
    model.eval()

    output_base = Path(args.output).expanduser().resolve() if args.output else None
    if output_base is None:
        experiment_dir = checkpoint.parent
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_base = experiment_dir / f"inference_{source_root.name}_{timestamp}"
    output_base.mkdir(parents=True, exist_ok=False)

    records = []
    with torch.no_grad():
        for images, paths, labels, folders in loader:
            images = images.to(device)
            encoder_features, decoder_features = model(images)
            anomaly_maps, _ = cal_anomaly_maps(encoder_features, decoder_features, images.shape[-1])
            anomaly_maps = gaussian_smooth(anomaly_maps, kernel_size=5, sigma=2.0)
            flat = anomaly_maps.flatten(1)
            top_k = max(1, int(flat.shape[1] * 0.01))
            scores = torch.topk(flat, k=top_k, dim=1)[0].mean(dim=1).cpu().numpy()
            maps_np = anomaly_maps[:, 0].cpu().numpy()

            for path_text, label_tensor, folder, score, anomaly_map in zip(
                paths, labels, folders, scores, maps_np
            ):
                label = int(label_tensor)
                if label == 0:
                    source_label = "good"
                elif label == 1:
                    source_label = "anomaly"
                else:
                    source_label = "unlabeled"
                destination_dir = output_base / source_label
                destination_dir.mkdir(exist_ok=True)

                image_path = Path(path_text)
                stem = image_path.stem
                output_stem = f"{len(records) + 1:04d}_{stem}"
                source = Image.open(image_path)
                original_rgb = source.convert("RGB")
                width, height = original_rgb.size
                anomaly_u8 = restore_map(anomaly_map, image_size, crop_size, (width, height))
                boxes = extract_boxes(anomaly_u8, (width, height))
                prediction = None if threshold is None else ("NG" if score >= threshold else "OK")
                # POC suppresses boxes for images classified OK.
                visible_boxes = boxes if prediction in {None, "NG"} else []

                original_target = destination_dir / f"{output_stem}_original{image_path.suffix.lower()}"
                original_rgb.save(original_target, exif=source.getexif().tobytes())
                heatmap_target = destination_dir / f"{output_stem}_heatmap.jpg"
                overlay_target = destination_dir / f"{output_stem}_bbox.jpg"
                save_overlay(source, anomaly_u8, heatmap_target)
                save_overlay(source, anomaly_u8, overlay_target, visible_boxes)

                records.append({
                    "image": image_path.name,
                    "source_folder": folder,
                    "original_label": source_label,
                    "score": float(score),
                    "threshold": threshold,
                    "prediction": prediction or "UNCALIBRATED",
                    "boxes": json.dumps(visible_boxes),
                    "original": str(original_target),
                    "heatmap": str(heatmap_target),
                    "bbox_overlay": str(overlay_target),
                })

    with (output_base / "scores.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)

    labeled = [record for record in records if record["original_label"] in {"good", "anomaly"}]
    summary = {
        "checkpoint": str(checkpoint),
        "dataset_input": str(dataset_path),
        "dataset_images_root": str(source_root),
        "output_dir": str(output_base),
        "backbone": backbone,
        "input_mode": mode,
        "image_size": image_size,
        "crop_size": crop_size,
        "threshold": threshold,
        "score_logic": "POC: Gaussian 5x5 sigma=2, mean of top 1% anomaly pixels",
        "bbox_logic": "POC: map min-max to uint8, threshold 235, dilate 9x9 x2, max 5 boxes, min rectangle area 0.1%",
        "images": len(records),
        "source_good": sum(r["original_label"] == "good" for r in records),
        "source_anomaly": sum(r["original_label"] == "anomaly" for r in records),
        "unlabeled": sum(r["original_label"] == "unlabeled" for r in records),
    }
    if threshold is not None:
        summary["predicted_NG"] = sum(r["prediction"] == "NG" for r in records)
        summary["predicted_OK"] = sum(r["prediction"] == "OK" for r in records)
    (output_base / "inference.json").write_text(json.dumps(summary, indent=2) + "\n")

    print(json.dumps(summary, indent=2))
    print(f"Scores: {output_base / 'scores.csv'}")


if __name__ == "__main__":
    main()
