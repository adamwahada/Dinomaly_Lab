#!/usr/bin/env python3
"""Dinomaly inference gated by YOLO inspection-zone ROIs (+ optional green suppress).

Flow
----
1. YOLO detects zone classes on the original crop (e.g. ``3Tubes``, ``6point``).
2. Keep only the **highest-confidence box per class** (not a union of all boxes).
3. Run Dinomaly to get a full anomaly heatmap.
4. If YOLO found no zone → keep the full heatmap (fallback).
   Else → set heatmap pixels **outside** the selected ROI boxes to 0.
5. Optional: suppress **green solder-mask** pixels (PCB background where parts are
   mounted). Same idea as YOLO gating — zero those heatmap pixels before scoring
   so glare / FPs on the green board do not raise the image score.
   The green mask is HSV + small opening, then a morphological CLOSING
   (kernel 2r+1, N iterations) that fills small holes in the mask.
6. Recompute the image score from the gated map and classify vs threshold.
7. Write side-by-side visualizations (original+YOLO boxes | gated heatmap).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
from PIL import Image
from sklearn.metrics import average_precision_score, roc_auc_score
from ultralytics import YOLO
from torchvision import transforms

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from torch.utils.data import Dataset

from dinomaly_core.dataset import get_data_transforms  # noqa: E402
from dinomaly_core.runner import (  # noqa: E402
    EXPERIMENTS_ROOT,
    apply_input_mode_transform,
    build_model,
    compose_side_by_side_visualization,
    experiment_from_checkpoint,
    ensure_dataset_experiment,
    load_checkpoint,
    make_test_dataset,
    next_version,
    resolve_dataset_root,
    utc_now,
)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".JPG", ".JPEG", ".PNG"}


class FlatImageDataset(Dataset):
    """Simple folder of images (e.g. anomalie/) for inference without MVTec layout."""

    def __init__(self, paths: list[Path], labels: list[int], transform, input_mode: str):
        self.paths = paths
        self.labels = labels
        self.transform = transform
        self.input_mode = input_mode

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, index: int):
        path = self.paths[index]
        image = Image.open(path).convert("RGB")
        tensor = apply_input_mode_transform(image, self.transform, self.input_mode)
        return tensor, torch.zeros(1), int(self.labels[index]), str(path)


def discover_inference_images(path: Path) -> tuple[list[Path], list[int], str]:
    """Return image paths + labels from MVTec test/ or a flat image folder."""
    path = path.expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Path not found: {path}")

    # MVTec-style: .../test/{good,bad}/ or dataset root with test/
    test_root = path / "test" if (path / "test").is_dir() else path
    class_dirs = [p for p in test_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    skip = {"ground_truth", "preview", "__pycache__", "train"}
    class_dirs = [p for p in class_dirs if p.name not in skip and not p.name.endswith(("_hs", "_hsv", "_lab_a", "_green_zones"))]

    paths: list[Path] = []
    labels: list[int] = []
    if class_dirs and any(
        f.is_file() and f.suffix in IMAGE_SUFFIXES
        for d in class_dirs
        for f in d.rglob("*")
    ):
        for class_dir in sorted(class_dirs, key=lambda p: p.name.lower()):
            label = 0 if class_dir.name.lower() in {"good", "ok", "normal"} else 1
            for image in sorted(class_dir.rglob("*")):
                if image.is_file() and image.suffix in IMAGE_SUFFIXES:
                    paths.append(image)
                    labels.append(label)
        return paths, labels, "mvtec_test_classes"

    # Flat folder of images (e.g. .../anomalie)
    images = sorted(p for p in path.iterdir() if p.is_file() and p.suffix in IMAGE_SUFFIXES)
    if not images:
        images = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix in IMAGE_SUFFIXES)
    if not images:
        raise FileNotFoundError(f"No images found under {path}")

    name = path.name.lower()
    if name in {"good", "ok", "normal"}:
        default_label = 0
    elif any(token in name for token in ("anomal", "bad", "defect", "ng")):
        default_label = 1
    else:
        default_label = 1  # treat unlabeled inspection folders as suspect/bad by default
    return images, [default_label] * len(images), "flat_folder"


def resolve_inference_source(value: str | Path) -> tuple[Path, Any, str]:
    """Accept MVTec dataset root or a flat image folder.

    Returns (source_path, dataset_or_None_for_lazy, layout_kind).
    """
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Path not found: {path}")

    # Prefer full MVTec root when train/good exists.
    try:
        root = resolve_dataset_root(path)
        return root, "mvtec", "mvtec"
    except FileNotFoundError:
        pass

    # Flat / test-only folder
    paths, labels, kind = discover_inference_images(path)
    return path, (paths, labels, kind), "flat"
from dinomaly_core.utils import (  # noqa: E402
    cal_anomaly_maps,
    get_gaussian_kernel,
    image_level_score_from_map,
    postprocess_anomaly_map,
)


class Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
            stream.flush()
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def ask(prompt: str, default=None, cast=str, required=True):
    suffix = f" [{default}]" if default is not None else ""
    while True:
        value = input(f"{prompt}{suffix}: ").strip()
        if not value and default is not None:
            return default
        if not value and not required:
            return None
        if value:
            try:
                return cast(value)
            except ValueError:
                print(f"Please enter a valid {cast.__name__}.")
        else:
            print("This value is required.")


def ask_choice(prompt: str, choices: tuple[str, ...], default: str) -> str:
    choices_text = "/".join(choices)
    while True:
        value = input(f"{prompt} ({choices_text}) [{default}]: ").strip().lower()
        value = value or default
        if value in choices:
            return value
        print(f"Choose one of: {choices_text}")


def ranking_metrics(labels: np.ndarray, scores: np.ndarray) -> dict[str, Any]:
    """Image-level AUROC / AP / best-F1 from scores vs good/bad labels.

    Same ranking as the 0.79 / 0.669 reports: ROC-AUC and AP on the scores,
    best F1 with strict ``score > t``. Needs both classes. No pixel GT → no AUPRO.
    """
    labels = np.asarray(labels, dtype=int)
    scores = np.asarray(scores, dtype=float)
    n_pos = int((labels == 1).sum())
    n_neg = int((labels == 0).sum())
    out: dict[str, Any] = {
        "n": int(labels.size),
        "n_good": n_neg,
        "n_bad": n_pos,
        "image_auroc": None,
        "image_ap": None,
        "best_f1": None,
        "best_f1_threshold": None,
        "best_f1_confusion": None,
        "note": "AUPRO is not computed: this script has no pixel ground-truth masks.",
    }
    if n_pos == 0 or n_neg == 0:
        out["note"] = (
            "AUROC/AP need both good and bad images; this run has only one class. "
            + str(out["note"])
        )
        return out
    out["image_auroc"] = float(roc_auc_score(labels, scores))
    out["image_ap"] = float(average_precision_score(labels, scores))
    best: tuple[float, float, int, int, int, int] | None = None
    for t in np.unique(scores):
        pred = scores > t
        tp = int(((pred == 1) & (labels == 1)).sum())
        fp = int(((pred == 1) & (labels == 0)).sum())
        fn = int(((pred == 0) & (labels == 1)).sum())
        tn = int(((pred == 0) & (labels == 0)).sum())
        prec = tp / max(1, tp + fp)
        rec = tp / max(1, tp + fn)
        f1 = 0.0 if prec + rec == 0 else 2 * prec * rec / (prec + rec)
        if best is None or f1 > best[0]:
            best = (f1, float(t), tp, tn, fp, fn)
    assert best is not None
    out["best_f1"] = float(best[0])
    out["best_f1_threshold"] = float(best[1])
    out["best_f1_confusion"] = {
        "tp": best[2],
        "tn": best[3],
        "fp": best[4],
        "fn": best[5],
    }
    return out


def score_from_map(amap: np.ndarray, max_ratio: float = 0.01) -> float:
    """Top-ratio mean on a numpy map (used for gated ROI pixels)."""
    flat = amap.reshape(-1)
    nonzero = flat[flat > 0]
    use = nonzero if nonzero.size > 0 else flat
    k = max(1, int(use.size * max_ratio))
    return float(np.partition(use, -k)[-k:].mean())


def official_image_score(anomaly_map: torch.Tensor, gaussian_kernel) -> float:
    """Same recipe as evaluation_batch / evaluate_model (resize 256 + Gaussian + top 1%)."""
    scored = postprocess_anomaly_map(
        anomaly_map, resize_mask=256, gaussian_kernel=gaussian_kernel
    )
    return float(image_level_score_from_map(scored, max_ratio=0.01).item())


def green_solder_mask_bgr(
    bgr: np.ndarray,
    h_min: int = 35,
    h_max: int = 100,
    s_min: int = 25,
    v_min: int = 25,
    v_max: int = 255,
    open_ksize: int = 3,
) -> np.ndarray:
    """Binary mask of green solder-mask pixels (PCB background), 255 = green."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(
        hsv,
        np.array([h_min, s_min, v_min], dtype=np.uint8),
        np.array([h_max, 255, v_max], dtype=np.uint8),
    )
    if open_ksize > 0:
        k = open_ksize if open_ksize % 2 == 1 else open_ksize + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    return mask


def close_mask(mask: np.ndarray, radius: int, iterations: int) -> np.ndarray:
    """Fill small black holes in the green mask. Kernel width is 2r+1.

    Identical to pcb_scripts.segment_card_masks.close_mask (r<=0 or it<=0 = off).
    """
    if radius <= 0 or iterations <= 0:
        return mask
    ksize = 2 * radius + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=iterations)


def suppress_green_on_map(
    amap: np.ndarray,
    source_rgb: np.ndarray,
    image_size: int,
    crop_size: int,
    close_radius: int = 0,
    close_iterations: int = 1,
) -> tuple[np.ndarray, float]:
    """Zero heatmap on green solder-mask (same Resize→CenterCrop space as the model)."""
    bgr = cv2.cvtColor(source_rgb, cv2.COLOR_RGB2BGR)
    green_u8 = green_solder_mask_bgr(bgr)
    green_u8 = close_mask(green_u8, close_radius, close_iterations)  # closing, full-res, before resize/crop
    green_crop = mask_to_crop_space((green_u8 > 0).astype(np.uint8), image_size, crop_size)
    if green_crop.shape != amap.shape:
        green_crop = cv2.resize(
            green_crop, (amap.shape[1], amap.shape[0]), interpolation=cv2.INTER_NEAREST
        )
    keep = 1.0 - green_crop.astype(np.float32)
    suppressed = amap * keep
    green_ratio = float(green_crop.mean())
    return suppressed, green_ratio


def best_box_per_class(
    result,
    conf_threshold: float,
) -> list[dict[str, Any]]:
    """Return at most one box per class: the highest-confidence detection."""
    names = {int(k): str(v) for k, v in result.names.items()}
    best: dict[int, dict[str, Any]] = {}
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return []
    for xyxy, conf, cls_id in zip(
        boxes.xyxy.cpu().tolist(),
        boxes.conf.cpu().tolist(),
        boxes.cls.cpu().tolist(),
    ):
        class_id = int(cls_id)
        confidence = float(conf)
        if confidence < conf_threshold:
            continue
        current = best.get(class_id)
        if current is None or confidence > current["confidence"]:
            x1, y1, x2, y2 = [float(v) for v in xyxy]
            best[class_id] = {
                "class_id": class_id,
                "class_name": names[class_id],
                "confidence": confidence,
                "xyxy": [x1, y1, x2, y2],
            }
    return [best[k] for k in sorted(best)]


def load_yolo_class_names(checkpoint: Path) -> list[str]:
    model = YOLO(str(checkpoint))
    names = model.names
    if isinstance(names, dict):
        return [str(names[key]) for key in sorted(names)]
    return [str(name) for name in names]


def ask_kept_classes(class_names: list[str]) -> list[str]:
    """Ask which YOLO classes reach Dinomaly. Every other class is zeroed."""
    lookup = {name.lower(): name for name in class_names}
    default_keep = [
        name
        for name in class_names
        if "datamatrix" not in name.lower() and "data_matrix" not in name.lower()
    ] or list(class_names)
    print("YOLO classes: " + ", ".join(class_names))
    print("List the classes to pass to Dinomaly. One class is enough. Anything left out is zeroed.")
    while True:
        raw = ask("Classes passed to Dinomaly", ",".join(default_keep))
        tokens = [token.strip() for token in str(raw).split(",") if token.strip()]
        if not tokens:
            print("Enter at least one class.")
            continue
        kept: list[str] = []
        unknown: list[str] = []
        for token in tokens:
            match = lookup.get(token.lower())
            if match is None:
                unknown.append(token)
            elif match not in kept:
                kept.append(match)
        if unknown:
            print(
                "Unknown classes: "
                + ", ".join(unknown)
                + ". Choose from: "
                + ", ".join(class_names)
            )
            continue
        ignored = [name for name in class_names if name not in kept]
        print("Kept: " + ", ".join(kept))
        print("Ignored (zeroed): " + (", ".join(ignored) if ignored else "(none)"))
        return kept


def roi_mask_original(height: int, width: int, boxes: list[dict[str, Any]]) -> np.ndarray:
    mask = np.zeros((height, width), dtype=np.uint8)
    for box in boxes:
        x1, y1, x2, y2 = box["xyxy"]
        x1i = max(0, min(width - 1, int(np.floor(x1))))
        y1i = max(0, min(height - 1, int(np.floor(y1))))
        x2i = max(0, min(width, int(np.ceil(x2))))
        y2i = max(0, min(height, int(np.ceil(y2))))
        if x2i > x1i and y2i > y1i:
            mask[y1i:y2i, x1i:x2i] = 1
    return mask


def mask_to_crop_space(mask_u8: np.ndarray, image_size: int, crop_size: int) -> np.ndarray:
    """Apply the same Resize→CenterCrop geometry used by Dinomaly inputs."""
    gt_transform = transforms.Compose(
        [
            transforms.Resize((image_size, image_size)),
            transforms.CenterCrop(crop_size),
            transforms.ToTensor(),
        ]
    )
    pil = Image.fromarray((mask_u8 * 255).astype(np.uint8), mode="L")
    tensor = gt_transform(pil)
    return (tensor.squeeze(0).numpy() > 0.5).astype(np.float32)


def crop_mask_for_boxes(
    height: int,
    width: int,
    boxes: list[dict[str, Any]],
    amap_shape: tuple[int, ...],
    image_size: int,
    crop_size: int,
) -> np.ndarray:
    mask_crop = mask_to_crop_space(roi_mask_original(height, width, boxes), image_size, crop_size)
    if mask_crop.shape != amap_shape:
        mask_crop = cv2.resize(
            mask_crop, (amap_shape[1], amap_shape[0]), interpolation=cv2.INTER_NEAREST
        )
    return mask_crop


def anomaly_boxes_from_map(
    gated: np.ndarray,
    image_size: int,
    crop_size: int,
    out_width: int,
    out_height: int,
    full_image: bool,
    hot_threshold: int = 235,
    max_boxes: int = 5,
    min_area_ratio: float = 0.001,
) -> list[tuple[int, int, int, int]]:
    """Hottest gated-map blobs, in the same pixel space as the saved panel."""
    amap = gated.astype(np.float32)
    span = float(amap.max() - amap.min())
    if span <= 1e-8 or out_width < 2 or out_height < 2:
        return []
    amap_u8 = np.uint8(np.clip((amap - amap.min()) / span * 255.0, 0, 255))
    crop_u8 = cv2.resize(amap_u8, (crop_size, crop_size), interpolation=cv2.INTER_LINEAR)
    if full_image:
        margin = (image_size - crop_size) // 2
        canvas = np.zeros((image_size, image_size), dtype=np.uint8)
        canvas[margin : margin + crop_size, margin : margin + crop_size] = crop_u8
        placed = cv2.resize(canvas, (out_width, out_height), interpolation=cv2.INTER_LINEAR)
    else:
        placed = cv2.resize(crop_u8, (out_width, out_height), interpolation=cv2.INTER_LINEAR)
    _, hot = cv2.threshold(placed, hot_threshold, 255, cv2.THRESH_BINARY)
    hot = cv2.dilate(hot, np.ones((9, 9), np.uint8), iterations=2)
    contours, _ = cv2.findContours(hot, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = out_width * out_height * min_area_ratio
    boxes: list[tuple[int, int, int, int]] = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:max_boxes]:
        x, y, w, h = cv2.boundingRect(contour)
        if w * h < min_area:
            continue
        boxes.append((int(x), int(y), int(x + w), int(y + h)))
    return boxes


def draw_anomaly_boxes(image: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> np.ndarray:
    """Draw anomaly boxes in black. ``image`` is BGR."""
    if not boxes:
        return image
    out = image.copy()
    thickness = max(4, min(out.shape[0], out.shape[1]) // 180)
    for x1, y1, x2, y2 in boxes:
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 0, 0), thickness)
        cv2.putText(
            out,
            "anomaly",
            (x1, max(thickness + 4, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 0, 0),
            max(2, thickness // 2),
            cv2.LINE_AA,
        )
    return out


def draw_yolo_boxes(
    rgb: np.ndarray,
    boxes: list[dict[str, Any]],
    ignored_names: set[str] | None = None,
) -> np.ndarray:
    out = rgb.copy()
    bgr = cv2.cvtColor(out, cv2.COLOR_RGB2BGR)
    ignored = {name.lower() for name in (ignored_names or set())}
    colors = {
        "3Tubes": (0, 200, 255),
        "6point": (0, 255, 120),
        "4point": (0, 255, 120),
        "2tube": (0, 200, 255),
    }
    for box in boxes:
        x1, y1, x2, y2 = [int(round(v)) for v in box["xyxy"]]
        is_ignored = box["class_name"].lower() in ignored
        color = (140, 140, 140) if is_ignored else colors.get(box["class_name"], (255, 180, 0))
        cv2.rectangle(bgr, (x1, y1), (x2, y2), color, 3)
        label = (
            f"{box['class_name']} ignored {box['confidence']:.2f}"
            if is_ignored
            else f"{box['class_name']} {box['confidence']:.2f}"
        )
        cv2.putText(
            bgr,
            label,
            (x1, max(20, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            color,
            2,
            cv2.LINE_AA,
        )
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def build_overlay(
    source_rgb: np.ndarray,
    amap_crop: np.ndarray,
    image_size: int,
    crop_size: int,
    full_image: bool,
) -> np.ndarray:
    amap = (amap_crop - amap_crop.min()) / (amap_crop.max() - amap_crop.min() + 1e-8)
    heatmap_crop = cv2.applyColorMap(np.uint8(amap * 255), cv2.COLORMAP_JET)
    if full_image:
        original_width, original_height = source_rgb.shape[1], source_rgb.shape[0]
        resized = np.asarray(Image.fromarray(source_rgb).resize((image_size, image_size)))
        base = cv2.cvtColor(resized, cv2.COLOR_RGB2BGR)
        offset = (image_size - crop_size) // 2
        region = base[offset : offset + crop_size, offset : offset + crop_size]
        base[offset : offset + crop_size, offset : offset + crop_size] = cv2.addWeighted(
            region, 0.55, heatmap_crop, 0.45, 0
        )
        return cv2.resize(base, (original_width, original_height), interpolation=cv2.INTER_LINEAR)

    display = transforms.Compose(
        [transforms.Resize((image_size, image_size)), transforms.CenterCrop(crop_size)]
    )
    base = np.asarray(display(Image.fromarray(source_rgb)))
    return cv2.addWeighted(cv2.cvtColor(base, cv2.COLOR_RGB2BGR), 0.55, heatmap_crop, 0.45, 0)


def main() -> None:
    print("Dinomaly + YOLO zone-gated inference")
    print("Accepts MVTec dataset root OR a flat image folder (e.g. anomalie/).")
    print("ROI = best box of each kept class. Ignored classes are zeroed. No kept zone → full heatmap.")

    dinomaly_ckpt = Path(ask("Dinomaly checkpoint path")).expanduser().resolve()
    yolo_default = os.environ.get("DINOMALY_YOLO_MODEL") or None
    yolo_ckpt = Path(ask("YOLO zone checkpoint path", yolo_default)).expanduser().resolve()
    yolo_class_names = load_yolo_class_names(yolo_ckpt)
    kept_classes = ask_kept_classes(yolo_class_names)
    kept_lookup = {name.lower() for name in kept_classes}
    ignored_classes = [name for name in yolo_class_names if name.lower() not in kept_lookup]

    device_default = "cuda" if torch.cuda.is_available() else "cpu"
    _, metadata = load_checkpoint(dinomaly_ckpt, device_default)
    metadata_dataset = metadata.get("dataset", {}).get("dataset_root")
    dataset_default = metadata_dataset if metadata_dataset and Path(metadata_dataset).exists() else None
    source_path, source_payload, source_kind = resolve_inference_source(
        ask("Dataset / image folder path", dataset_default)
    )

    yolo_conf = ask("YOLO confidence", 0.40, float)
    threshold_default = 0.026641597971320152
    eval_metrics = dinomaly_ckpt.parent / "evaluation_v1" / "metrics.json"
    if not eval_metrics.exists():
        # Copied checkpoints under checkpoints/ often have no sibling evaluation_v1
        for candidate in dinomaly_ckpt.parent.glob("evaluation_*/metrics.json"):
            eval_metrics = candidate
            break
    if eval_metrics.exists():
        try:
            threshold_default = float(
                json.loads(eval_metrics.read_text()).get("Optimal_Threshold_F1", threshold_default)
            )
        except Exception:
            pass
    threshold = ask("Dinomaly threshold", threshold_default, float)

    full_image = ask_choice("Render full original image", ("y", "n"), "y") == "y"
    suppress_green = (
        ask_choice(
            "Suppress green solder-mask (PCB background) on heatmap",
            ("y", "n"),
            "y",
        )
        == "y"
    )
    close_radius, close_iterations = 0, 1
    if suppress_green:
        close_radius = ask("Green mask close radius r (0=off, kernel=2r+1)", 3, int)
        if close_radius > 0:
            close_iterations = ask("Green mask close iterations", 2, int)
    input_mode = ask_choice("Input mode", ("auto", "rgb", "lab_a", "hs", "hsv"), "rgb")
    device_name = ask("Device", device_default)

    parent = experiment_from_checkpoint(dinomaly_ckpt)
    if parent is None:
        if source_kind == "mvtec":
            parent = ensure_dataset_experiment(source_path)
        else:
            parent = next_version("flat_yolo_gated", EXPERIMENTS_ROOT)
            parent.mkdir(parents=True, exist_ok=True)
    output_dir = next_version("yolo_gated_visualization", parent)
    output_dir.mkdir(parents=True)
    log_path = output_dir / "run.log"

    config = {
        "dinomaly_checkpoint": str(dinomaly_ckpt),
        "yolo_checkpoint": str(yolo_ckpt),
        "dataset": str(source_path),
        "source_kind": source_kind,
        "yolo_confidence": yolo_conf,
        "threshold": threshold,
        "full_image": full_image,
        "suppress_green_solder_mask": suppress_green,
        "green_policy": "zero_heatmap_on_green" if suppress_green else "off",
        "green_close_radius": close_radius if suppress_green else 0,
        "green_close_iterations": close_iterations if suppress_green and close_radius > 0 else 0,
        "input_mode": input_mode,
        "device": device_name,
        "yolo_classes": yolo_class_names,
        "kept_classes": kept_classes,
        "ignored_classes": ignored_classes,
        "roi_policy": "best_box_per_kept_class",
        "ignored_policy": "zero_ignored_class_boxes",
        "no_zone_policy": "fallback_full_heatmap",
        "created_at_utc": utc_now(),
        "output_dir": str(output_dir),
        "command": " ".join([sys.executable, *sys.argv]),
    }
    (output_dir / "command.txt").write_text(config["command"] + "\n")
    (output_dir / "config.json").write_text(json.dumps(config, indent=2) + "\n")

    def log(message: str) -> None:
        print(f"[{utc_now()}] {message}")

    print(f"Saving under: {output_dir}")
    with log_path.open("w") as handle, contextlib.redirect_stdout(Tee(sys.stdout, handle)), contextlib.redirect_stderr(
        Tee(sys.stderr, handle)
    ):
        device = torch.device(device_name)
        state_dict, metadata = load_checkpoint(dinomaly_ckpt, device)
        mode = metadata.get("input_mode_resolved") or input_mode
        if mode == "auto":
            mode = "rgb"
        image_size = int(metadata.get("image_size", 448))
        crop_size = int(metadata.get("crop_size", 392))
        transform, gt_transform = get_data_transforms(image_size, crop_size)
        if source_kind == "mvtec":
            test_data = make_test_dataset(source_path, transform, gt_transform, mode)
        else:
            paths, labels, flat_kind = source_payload
            test_data = FlatImageDataset(paths, labels, transform, mode)
            log(f"Flat folder mode ({flat_kind}): {len(paths)} images under {source_path}")

        dinomaly = build_model(
            metadata.get("backbone", "dinov2reg_vit_base_14"),
            float(metadata.get("dropout", 0.4)),
            int(metadata.get("lc", 2)),
        ).to(device)
        dinomaly.load_state_dict(state_dict)
        dinomaly.eval()

        yolo = YOLO(str(yolo_ckpt))
        log(f"YOLO classes: {yolo.names}")
        log(f"Kept classes: {kept_classes}; ignored (zeroed): {ignored_classes or '(none)'}")
        log(f"Test samples: {len(test_data)}")
        log(f"Threshold: {threshold:.5f}; YOLO conf: {yolo_conf:.2f}")
        log(
            f"Green solder-mask suppress: ON (zero heatmap on green PCB background; "
            f"close r={close_radius} i={close_iterations if close_radius > 0 else 0})"
            if suppress_green
            else "Green solder-mask suppress: OFF"
        )

        anomaly_dir = output_dir / "anomaly"
        normal_dir = output_dir / "normal"
        wrong_dir = output_dir / "misclassified_ranked"
        anomaly_dir.mkdir()
        normal_dir.mkdir()
        wrong_dir.mkdir()

        records: list[dict[str, Any]] = []
        gaussian_kernel = get_gaussian_kernel(kernel_size=5, sigma=4).to(device)
        with torch.no_grad():
            for index in range(len(test_data)):
                image_tensor, _, label, path = test_data[index]
                path = Path(path)
                source = Image.open(path).convert("RGB")
                source_rgb = np.asarray(source)
                height, width = source_rgb.shape[:2]

                yolo_result = yolo.predict(
                    source=str(path),
                    conf=yolo_conf,
                    imgsz=640,
                    verbose=False,
                    device=device_name,
                    save=False,
                )[0]
                selected_boxes = best_box_per_class(yolo_result, yolo_conf)
                kept_boxes = [box for box in selected_boxes if box["class_name"].lower() in kept_lookup]
                ignored_boxes = [box for box in selected_boxes if box["class_name"].lower() not in kept_lookup]
                used_fallback = len(kept_boxes) == 0

                en, de = dinomaly(image_tensor.unsqueeze(0).to(device))
                anomaly_map, _ = cal_anomaly_maps(en, de, image_tensor.shape[-1])
                raw_score = official_image_score(anomaly_map, gaussian_kernel)
                # Blur at model resolution before ROI gating (same kernel as official eval).
                blurred = postprocess_anomaly_map(
                    anomaly_map, resize_mask=None, gaussian_kernel=gaussian_kernel
                )
                amap = blurred[0, 0].detach().cpu().numpy()

                if used_fallback:
                    gated = amap.copy()
                    gate_mode = "fallback_full_heatmap"
                else:
                    kept_mask = crop_mask_for_boxes(
                        height, width, kept_boxes, amap.shape, image_size, crop_size
                    )
                    gated = amap * kept_mask
                    gate_mode = "kept_classes"
                if ignored_boxes:
                    ignored_mask = crop_mask_for_boxes(
                        height, width, ignored_boxes, amap.shape, image_size, crop_size
                    )
                    gated = gated * (1.0 - ignored_mask)
                    gate_mode = f"{gate_mode}+zero_ignored"

                green_ratio = 0.0
                if suppress_green:
                    gated, green_ratio = suppress_green_on_map(
                        gated, source_rgb, image_size, crop_size,
                        close_radius, close_iterations,
                    )
                    gate_mode = f"{gate_mode}+suppress_green"

                gated_score = score_from_map(gated)
                decision = "ANOMALY" if gated_score > threshold else "NORMAL"
                gt_name = "BAD" if int(label) == 1 else "GOOD"
                correct = (decision == "ANOMALY" and int(label) == 1) or (
                    decision == "NORMAL" and int(label) == 0
                )

                original_panel = (
                    draw_yolo_boxes(source_rgb, selected_boxes, {name.lower() for name in ignored_classes})
                    if selected_boxes
                    else source_rgb
                )
                if not full_image:
                    display = transforms.Compose(
                        [transforms.Resize((image_size, image_size)), transforms.CenterCrop(crop_size)]
                    )
                    original_panel = np.asarray(display(Image.fromarray(original_panel)))

                panel_height, panel_width = original_panel.shape[:2]
                anomaly_boxes = (
                    anomaly_boxes_from_map(
                        gated,
                        image_size,
                        crop_size,
                        panel_width,
                        panel_height,
                        full_image=full_image,
                    )
                    if decision == "ANOMALY"
                    else []
                )
                if anomaly_boxes:
                    original_bgr = cv2.cvtColor(original_panel, cv2.COLOR_RGB2BGR)
                    original_panel = cv2.cvtColor(
                        draw_anomaly_boxes(original_bgr, anomaly_boxes), cv2.COLOR_BGR2RGB
                    )

                overlay = build_overlay(source_rgb, gated, image_size, crop_size, full_image=full_image)
                if anomaly_boxes and overlay.shape[:2] == (panel_height, panel_width):
                    overlay = draw_anomaly_boxes(overlay, anomaly_boxes)
                panel = compose_side_by_side_visualization(
                    original_rgb=original_panel if full_image else original_panel,
                    heatmap_bgr=overlay,
                    filename=path.name,
                    gt_label=gt_name,
                    decision=decision,
                    score=gated_score,
                    threshold=threshold,
                    correct=correct,
                )
                # Extra YOLO line under banner area (burn into top of body via putText on panel)
                yolo_text = (
                    "YOLO: fallback (no kept zone)"
                    if used_fallback
                    else "YOLO kept: "
                    + ", ".join(f"{box['class_name']}@{box['confidence']:.2f}" for box in kept_boxes)
                )
                if ignored_boxes:
                    yolo_text += " | zeroed: " + ", ".join(
                        f"{box['class_name']}@{box['confidence']:.2f}" for box in ignored_boxes
                    )
                if suppress_green:
                    yolo_text += (
                        f" | green-suppress ({green_ratio:.0%} green zeroed, "
                        f"close r={close_radius} i={close_iterations if close_radius > 0 else 0})"
                    )
                cv2.putText(
                    panel,
                    yolo_text,
                    (16, 118),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (20, 20, 20),
                    2,
                    cv2.LINE_AA,
                )
                cv2.putText(
                    panel,
                    yolo_text,
                    (16, 118),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (0, 220, 255),
                    1,
                    cv2.LINE_AA,
                )

                category = anomaly_dir if decision == "ANOMALY" else normal_dir
                out_name = (
                    f"{path.stem}_gt-{gt_name.lower()}_pred-{decision.lower()}"
                    f"_score_{gated_score:.5f}_raw_{raw_score:.5f}.png"
                )
                out_path = category / out_name
                cv2.imwrite(str(out_path), panel)

                records.append(
                    {
                        "image": path.name,
                        "path": str(path),
                        "label": int(label),
                        "gt": gt_name,
                        "raw_score": raw_score,
                        "gated_score": gated_score,
                        "decision": decision,
                        "correct": correct,
                        "gate_mode": gate_mode,
                        "green_ratio": green_ratio,
                        "yolo_boxes": selected_boxes,
                        "yolo_box_count": len(selected_boxes),
                        "output_path": str(out_path),
                    }
                )
                if (index + 1) % 10 == 0 or (index + 1) == len(test_data):
                    log(f"Processed {index + 1}/{len(test_data)}")

        # Ranked misclassified copies
        wrong = [r for r in records if not r["correct"]]
        wrong.sort(key=lambda r: r["gated_score"], reverse=True)
        for rank, record in enumerate(wrong, start=1):
            err = "fp" if record["gt"] == "GOOD" else "fn"
            dest = (
                wrong_dir
                / f"{rank:02d}_score-{record['gated_score']:.5f}_{err}"
                f"_gt-{record['gt'].lower()}_pred-{record['decision'].lower()}"
                f"__{Path(record['image']).stem}.png"
            )
            Image.open(record["output_path"]).save(dest)

        # Metrics (sample-level)
        labels = np.asarray([r["label"] for r in records], dtype=int)
        scores = np.asarray([r["gated_score"] for r in records], dtype=float)
        preds = (scores > threshold).astype(int)
        tp = int(((preds == 1) & (labels == 1)).sum())
        tn = int(((preds == 0) & (labels == 0)).sum())
        fp = int(((preds == 1) & (labels == 0)).sum())
        fn = int(((preds == 0) & (labels == 1)).sum())
        gated_metrics = ranking_metrics(labels, scores)
        raw_metrics = ranking_metrics(
            labels, np.asarray([r["raw_score"] for r in records], dtype=float)
        )
        metrics = {
            "score_used_for_ranking": "gated_score",
            "threshold_for_confusion": float(threshold),
            "confusion_at_threshold": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
            "accuracy_at_threshold": (tp + tn) / max(1, len(records)),
            "gated": gated_metrics,
            "raw_ungated": raw_metrics,
        }
        (output_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")

        with (output_dir / "scores.csv").open("w", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "image",
                    "gt",
                    "label",
                    "raw_score",
                    "gated_score",
                    "decision",
                    "correct",
                    "gate_mode",
                    "green_ratio",
                    "yolo_box_count",
                    "yolo_boxes",
                    "output_path",
                ],
            )
            writer.writeheader()
            for record in sorted(records, key=lambda r: r["gated_score"], reverse=True):
                row = dict(record)
                row["yolo_boxes"] = json.dumps(record["yolo_boxes"])
                writer.writerow({k: row[k] for k in writer.fieldnames})

        summary = {
            **config,
            "samples": len(records),
            "fallback_count": sum("fallback_full_heatmap" in r["gate_mode"] for r in records),
            "roi_gated_count": sum("kept_classes" in r["gate_mode"] for r in records),
            "ignored_zeroed_count": sum("zero_ignored" in r["gate_mode"] for r in records),
            "green_suppressed_count": sum("suppress_green" in r["gate_mode"] for r in records),
            "confusion": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
            "accuracy": (tp + tn) / max(1, len(records)),
            "misclassified": len(wrong),
            "gated_image_auroc": gated_metrics["image_auroc"],
            "gated_image_ap": gated_metrics["image_ap"],
            "gated_best_f1": gated_metrics["best_f1"],
            "completed_at_utc": utc_now(),
        }
        (output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        auroc_txt = (
            f"{gated_metrics['image_auroc']:.4f}"
            if gated_metrics["image_auroc"] is not None
            else "n/a"
        )
        log(f"Done. TP={tp} TN={tn} FP={fp} FN={fn}; misclassified={len(wrong)}")
        log(f"Gated image AUROC={auroc_txt}; AP={gated_metrics['image_ap']}")
        log(f"Misclassified ranked folder: {wrong_dir}")
        log(f"Metrics: {output_dir / 'metrics.json'}")
        log(f"Summary: {output_dir / 'summary.json'}")


if __name__ == "__main__":
    main()