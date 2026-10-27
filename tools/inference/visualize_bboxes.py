from __future__ import annotations

import contextlib
import csv
import io
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dinomaly_core.dataset import get_data_transforms  # noqa: E402
from dinomaly_core.runner import (  # noqa: E402
    build_model,
    input_mode_for,
    load_checkpoint,
    make_test_dataset,
    next_version,
    resolve_dataset_root,
    return_best_thr,
    EXPERIMENTS_ROOT,
    utc_now,
)
from dinomaly_core.utils import cal_anomaly_maps, get_gaussian_kernel  # noqa: E402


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


def full_resolution_anomaly_map(anomaly_map: np.ndarray, image_size: int, crop_size: int, original_size: tuple[int, int]) -> np.ndarray:
    crop_map = cv2.resize(anomaly_map, (crop_size, crop_size))
    margin = (image_size - crop_size) // 2
    full_map = np.zeros((image_size, image_size), dtype=np.float32)
    full_map[margin:margin + crop_size, margin:margin + crop_size] = crop_map
    return cv2.resize(full_map, original_size, interpolation=cv2.INTER_LINEAR)


def extract_boxes(anomaly_map: np.ndarray, image_size: tuple[int, int]) -> list[list[int]]:
    normalized = anomaly_map - anomaly_map.min()
    maximum = normalized.max()
    if maximum > 1e-8:
        normalized = normalized / maximum
    anomaly_u8 = np.uint8(normalized * 255)
    _, hot_mask = cv2.threshold(anomaly_u8, 235, 255, cv2.THRESH_BINARY)
    hot_mask = cv2.dilate(hot_mask, np.ones((9, 9), np.uint8), iterations=2)
    contours, _ = cv2.findContours(hot_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    image_area = image_size[0] * image_size[1]
    boxes = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        x, y, width, height = cv2.boundingRect(contour)
        if width * height >= image_area * 0.001:
            boxes.append([int(x), int(y), int(x + width), int(y + height)])
    return boxes


def main():
    print("Dinomaly PCB bounding-box visualization")
    checkpoint = Path(ask("Checkpoint path")).expanduser().resolve()
    device_default = "cuda" if torch.cuda.is_available() else "cpu"
    _, metadata = load_checkpoint(checkpoint, device_default)
    metadata_dataset = metadata.get("dataset", {}).get("dataset_root")
    dataset_default = metadata_dataset if metadata_dataset and Path(metadata_dataset).exists() else None
    dataset_root = resolve_dataset_root(ask("Dataset path", dataset_default))
    threshold = ask("Image threshold (blank for automatic)", required=False, cast=float)
    limit = ask("Number of images (blank for all)", required=False, cast=int)
    input_mode = ask_choice("Input mode", ("auto", "rgb", "lab_a", "hs", "hsv"), "auto")
    device = ask("Device", device_default)

    parent = checkpoint.parent if checkpoint.parent.parent == EXPERIMENTS_ROOT else EXPERIMENTS_ROOT / dataset_root.name
    output_dir = next_version("bbox_visualization", parent)
    output_dir.mkdir(parents=True)
    log_path = output_dir / "bbox_visualization.log"
    config = {
        "checkpoint": str(checkpoint),
        "dataset": str(dataset_root),
        "output_dir": str(output_dir),
        "threshold": threshold,
        "limit": limit,
        "input_mode": input_mode,
        "device": device,
        "bbox_hot_pixel_threshold": 235,
        "bbox_dilation_kernel": [9, 9],
        "bbox_dilation_iterations": 2,
        "bbox_max_count": 5,
        "bbox_min_area_ratio": 0.001,
        "created_at_utc": utc_now(),
        "command": " ".join([sys.executable, *sys.argv]),
    }
    (output_dir / "command.txt").write_text(config["command"] + "\n")
    (output_dir / "bbox_visualization_config.json").write_text(json.dumps(config, indent=2) + "\n")

    def log(message):
        print(f"[{utc_now()}] {message}")

    with log_path.open("w") as handle, contextlib.redirect_stdout(Tee(sys.stdout, handle)), contextlib.redirect_stderr(Tee(sys.stderr, handle)):
        device_obj = torch.device(device)
        state_dict, metadata = load_checkpoint(checkpoint, device_obj)
        root = resolve_dataset_root(dataset_root)
        mode = metadata.get("input_mode_resolved") or input_mode_for(root, input_mode)
        image_size = int(metadata.get("image_size", 448))
        crop_size = int(metadata.get("crop_size", 392))
        transform, gt_transform = get_data_transforms(image_size, crop_size)
        test_data = make_test_dataset(root, transform, gt_transform, mode)
        model = build_model(
            metadata.get("backbone", "dinov2reg_vit_small_14"),
            float(metadata.get("dropout", 0.4)),
            int(metadata.get("lc", 2)),
        ).to(device_obj)
        model.load_state_dict(state_dict)
        model.eval()
        gaussian_kernel = get_gaussian_kernel(kernel_size=5, sigma=4).to(device_obj)

        records = []
        count = len(test_data) if limit is None else min(limit, len(test_data))
        with torch.no_grad():
            for index in range(count):
                image, _, label, path = test_data[index]
                encoder_features, decoder_features = model(image.unsqueeze(0).to(device_obj))
                anomaly_map, _ = cal_anomaly_maps(encoder_features, decoder_features, image.shape[-1])
                anomaly_map = gaussian_kernel(anomaly_map)
                flat = anomaly_map.flatten(1)
                top_k = max(1, int(flat.shape[1] * 0.01))
                score = float(torch.topk(flat, k=top_k, dim=1)[0].mean().item())
                records.append({"path": path, "label": int(label), "score": score, "map": anomaly_map[0, 0].cpu().numpy()})

        labels = np.asarray([record["label"] for record in records])
        scores = np.asarray([record["score"] for record in records])
        threshold = float(threshold) if threshold is not None else float(return_best_thr(labels, scores))
        normal_dir = output_dir / "normal"
        anomaly_dir = output_dir / "anomaly"
        normal_dir.mkdir()
        anomaly_dir.mkdir()
        rows = []

        for record in records:
            source = Image.open(record["path"]).convert("RGB")
            original_width, original_height = source.size
            original_bgr = cv2.cvtColor(np.asarray(source), cv2.COLOR_RGB2BGR)
            full_map = full_resolution_anomaly_map(record["map"], image_size, crop_size, (original_width, original_height))
            boxes = extract_boxes(full_map, (original_width, original_height))
            overlay = original_bgr.copy()
            for box in boxes:
                x1, y1, x2, y2 = box
                cv2.rectangle(overlay, (x1, y1), (x2, y2), (0, 0, 255), 5)
                cv2.putText(overlay, "ANOMALY", (x1, max(35, y1 - 12)), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 3, cv2.LINE_AA)
            category = anomaly_dir if record["score"] > threshold else normal_dir
            output_path = category / f"{Path(record['path']).stem}_score_{record['score']:.5f}.png"
            cv2.imwrite(str(output_path), overlay)
            rows.append({"image": Path(record["path"]).name, "label": record["label"], "score": record["score"], "decision": "ANOMALY" if record["score"] > threshold else "NORMAL", "boxes": json.dumps(boxes), "output": str(output_path)})

        config.update({"threshold": threshold, "input_mode_resolved": mode, "samples": len(records), "model_input_size": image_size, "model_crop_size": crop_size})
        (output_dir / "bbox_visualization_config.json").write_text(json.dumps(config, indent=2) + "\n")
        with (output_dir / "boxes.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["image", "label", "score", "decision", "boxes", "output"])
            writer.writeheader()
            writer.writerows(rows)
        log(f"Bounding-box visualizations saved: {output_dir}")
        log(f"Images: {len(rows)}; threshold: {threshold:.6f}")


if __name__ == "__main__":
    main()
