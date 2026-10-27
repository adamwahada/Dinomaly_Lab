"""Inspection zones found by a YOLO model, as `pcb_scripts/infer_yolo_gated_with_closing.py` finds them.

YOLO looks at the whole card (the original image, 640 px) and detects the zone classes (e.g. `4point`, `2tube`). Per class
only the box with the highest confidence is used. Which classes count is a choice: the others are "ignored" (their boxes
are zeroed on the anomaly map); by default every class counts except the DataMatrix code.

Nothing here imports ultralytics until a model is actually loaded, so the API process can use the pure helpers.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

YOLO_IMAGE_SIZE = 640
DEFAULT_CONFIDENCE = 0.40


def is_data_matrix(name: str) -> bool:
    return "datamatrix" in name.lower() or "data_matrix" in name.lower()


def default_classes(names: list[str] | tuple[str, ...]) -> list[str]:
    """Every class but the DataMatrix code (all of them when that leaves nothing)."""
    return [name for name in names if not is_data_matrix(name)] or list(names)


def best_box_per_class(result, confidence: float) -> list[dict[str, Any]]:
    """At most one box per class: the highest-confidence detection of an ultralytics result, sorted by class."""
    names = {int(key): str(value) for key, value in result.names.items()}
    best: dict[int, dict[str, Any]] = {}
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return []
    for xyxy, conf, class_id in zip(boxes.xyxy.cpu().tolist(), boxes.conf.cpu().tolist(), boxes.cls.cpu().tolist()):
        class_id = int(class_id)
        if float(conf) < confidence:
            continue
        current = best.get(class_id)
        if current is None or float(conf) > current["confidence"]:
            best[class_id] = {"class_id": class_id, "class_name": names[class_id], "confidence": float(conf),
                              "xyxy": [float(value) for value in xyxy]}
    return [best[key] for key in sorted(best)]


def roi_mask_original(height: int, width: int, boxes: list[dict[str, Any]]) -> np.ndarray:
    """1 inside the boxes (in the original image's pixels), 0 elsewhere."""
    mask = np.zeros((height, width), dtype=np.uint8)
    for box in boxes:
        x1, y1, x2, y2 = box["xyxy"]
        left, top = max(0, min(width - 1, int(np.floor(x1)))), max(0, min(height - 1, int(np.floor(y1))))
        right, bottom = max(0, min(width, int(np.ceil(x2)))), max(0, min(height, int(np.ceil(y2))))
        if right > left and bottom > top:
            mask[top:bottom, left:right] = 1
    return mask


class ZoneDetector:
    """A loaded YOLO model that returns the best box per class of an image."""

    def __init__(self, model_path: str | Path, confidence: float, device: str = "cuda") -> None:
        from ultralytics import YOLO

        self.model = YOLO(str(model_path))
        self.confidence = float(confidence)
        self.device = device
        self.names = class_names_of(self.model)

    def detect(self, image_path: str | Path) -> list[dict[str, Any]]:
        result = self.model.predict(source=str(image_path), conf=self.confidence, imgsz=YOLO_IMAGE_SIZE, verbose=False,
                                    device=self.device, save=False)[0]
        return best_box_per_class(result, self.confidence)


def class_names_of(model) -> list[str]:
    names = model.names
    if isinstance(names, dict):
        return [str(names[key]) for key in sorted(names)]
    return [str(name) for name in names]


def class_names(model_path: str | Path) -> list[str]:
    """The classes a YOLO model detects (loads the model, on the CPU)."""
    from ultralytics import YOLO

    return class_names_of(YOLO(str(model_path)))


if __name__ == "__main__":      # python -m dataset_ops.yolo_zones classes <model.pt>: the classes, as JSON
    if len(sys.argv) != 3 or sys.argv[1] != "classes":
        raise SystemExit("usage: python -m dataset_ops.yolo_zones classes <model.pt>")
    print(json.dumps(class_names(sys.argv[2])))
