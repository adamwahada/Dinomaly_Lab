"""Post-processing of an anomaly map, as the original `infer_yolo_gated_with_closing.py` script (no longer in the repository) did it.

The model runs on the whole image as it is; afterwards the anomaly map (blurred, at the model's resolution) is gated so
that only what counts is kept:

- zones: a YOLO model looks at the original image and finds the inspection zones (`dataset_ops.yolo_zones`). Of each kept
  class the N most confident boxes count (N chosen per class, 1 by default): the map outside them is set to 0, and the
  most confident box of each ignored class is zeroed too.
  When YOLO finds no kept zone the whole map is kept (a fallback, counted in the evaluation's summary).
- green: zero the map on the green solder mask (HSV 35-100, saturation and value >= 25, opened 3 px), after a
  morphological closing of that mask (kernel 2r+1, `closing_iterations` times) that fills its small holes.

The image score is then the mean of the top 1% of the pixels that are left (non-zero), so the size of what is kept
does not change the scale of the score. Only plain RGB images can be gated (green is looked for in the pixels).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from dataset_ops.yolo_zones import (DEFAULT_CONFIDENCE, MAX_BOXES_PER_CLASS, default_classes, roi_mask_original,
                                     top_boxes_per_class)

MAX_CLOSING_RADIUS = 15
MAX_CLOSING_ITERATIONS = 5
GREEN_HSV_LOW = (35, 25, 25)
GREEN_HSV_HIGH = (100, 255, 255)
GREEN_OPEN_KERNEL = 3


@dataclass(frozen=True)
class ZoneOptions:
    """Which YOLO model finds the zones, how sure it must be, and which of its classes count."""

    model: str                              # the file's name in the project's yolo_models folder
    confidence: float = DEFAULT_CONFIDENCE
    classes: tuple[str, ...] | None = None  # the kept classes; None = every one but the DataMatrix code
    path: str = ""                          # the model file, set by the platform (never taken from a request)
    yolo_classes: tuple[str, ...] = ()      # every class the model detects, set by the platform
    boxes_per_class: tuple[tuple[str, int], ...] = ()   # (kept class, how many of its boxes count); a class not here: 1

    def count(self, name: str) -> int:
        """How many boxes of this class count (1 unless chosen otherwise)."""
        return next((number for item, number in self.boxes_per_class if item.lower() == name.lower()), 1)

    @property
    def kept(self) -> tuple[str, ...]:
        return self.classes if self.classes is not None else tuple(default_classes(self.yolo_classes))

    @property
    def ignored(self) -> tuple[str, ...]:
        kept = {name.lower() for name in self.kept}
        return tuple(name for name in self.yolo_classes if name.lower() not in kept)

    def as_dict(self) -> dict:
        return {"model": self.model, "confidence": self.confidence, "classes": list(self.kept),
                "boxes_per_class": {name: self.count(name) for name in self.kept},
                "ignored_classes": list(self.ignored), "yolo_classes": list(self.yolo_classes), "path": self.path}


@dataclass(frozen=True)
class PostProcess:
    zones: ZoneOptions | None = None
    green: bool = False
    closing_radius: int = 3
    closing_iterations: int = 2

    @classmethod
    def from_dict(cls, value: object, *, trusted: bool = False) -> "PostProcess | None":
        """The options a request or a config file gives, checked; None when nothing is selected. A request may not name
        a file path or class list of the model: those are set by the platform (`trusted` is for its own config file)."""
        if value in (None, {}, False):
            return None
        if not isinstance(value, dict):
            raise ValueError("Post-processing options are not valid.")
        zones = cls._zones(value.get("zones"), trusted)
        green = bool(value.get("green"))
        if zones is None and not green:
            return None
        radius = value.get("closing_radius", 3)
        iterations = value.get("closing_iterations", 2)
        if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_CLOSING_RADIUS:
            raise ValueError(f"The closing radius is a whole number from 0 to {MAX_CLOSING_RADIUS}.")
        if isinstance(iterations, bool) or not isinstance(iterations, int) or not 1 <= iterations <= MAX_CLOSING_ITERATIONS:
            raise ValueError(f"The closing iterations are a whole number from 1 to {MAX_CLOSING_ITERATIONS}.")
        return cls(zones=zones, green=green, closing_radius=radius, closing_iterations=iterations)

    @staticmethod
    def _zones(value: object, trusted: bool) -> ZoneOptions | None:
        if value in (None, False):
            return None
        if not isinstance(value, dict) or not isinstance(value.get("model"), str) or not value["model"].strip():
            raise ValueError("Choose the YOLO model that finds the zones.")
        confidence = value.get("confidence", DEFAULT_CONFIDENCE)
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.01 <= confidence <= 0.99:
            raise ValueError("The YOLO confidence is a number from 0.01 to 0.99.")
        classes = value.get("classes")
        if classes is not None:
            if not isinstance(classes, list) or not classes or not all(isinstance(name, str) and name.strip() for name in classes):
                raise ValueError("Choose at least one YOLO class to keep.")
            classes = tuple(dict.fromkeys(name.strip() for name in classes))
        counts = value.get("boxes_per_class") or {}
        if not isinstance(counts, dict) or not all(
                isinstance(name, str) and name.strip() and isinstance(number, int) and not isinstance(number, bool)
                and 1 <= number <= MAX_BOXES_PER_CLASS for name, number in counts.items()):
            raise ValueError(f"The number of boxes kept per class is a whole number from 1 to {MAX_BOXES_PER_CLASS}.")
        if classes is not None:
            unknown = [name for name in counts if name.strip().lower() not in {item.lower() for item in classes}]
            if unknown:
                raise ValueError(f"A number of boxes is given for a class that is not kept: {', '.join(unknown)}.")
        path, known = "", ()
        if trusted:
            path, known = str(value.get("path") or ""), tuple(str(name) for name in value.get("yolo_classes") or ())
        return ZoneOptions(model=value["model"].strip(), confidence=float(confidence), classes=classes, path=path, yolo_classes=known,
                           boxes_per_class=tuple((name.strip(), number) for name, number in counts.items() if number != 1))

    def with_model(self, path: Path, yolo_classes: list[str]) -> "PostProcess":
        """The same options with the model file the platform found and the classes it detects, the kept ones settled."""
        assert self.zones is not None
        classes = self.zones.classes if self.zones.classes is not None else tuple(default_classes(yolo_classes))
        kept = {name.lower() for name in classes}
        unknown = [name for name, _ in self.zones.boxes_per_class if name.lower() not in kept]
        if unknown:
            raise ValueError(f"A number of boxes is given for a class that is not kept: {', '.join(unknown)}.")
        return replace(self, zones=replace(self.zones, path=str(path), yolo_classes=tuple(yolo_classes), classes=classes))

    def as_dict(self) -> dict:
        parts = []
        if self.zones:
            zones = self.zones
            ignored = f"; ignored: {', '.join(zones.ignored)}" if zones.ignored else ""
            kept = ", ".join(f"{name} ×{zones.count(name)}" if zones.count(name) != 1 else name for name in zones.kept)
            parts.append(f"only inside the zones found by {zones.model} (confidence {zones.confidence:.2f}; "
                         f"kept: {kept or 'all'}{ignored})")
        if self.green:
            closing = (f"closing radius {self.closing_radius}, {self.closing_iterations} "
                       f"iteration{'s' if self.closing_iterations != 1 else ''}") if self.closing_radius > 0 else "no closing"
            parts.append(f"green ignored ({closing})")
        return {"zones": self.zones.as_dict() if self.zones else False, "green": self.green,
                "closing_radius": self.closing_radius, "closing_iterations": self.closing_iterations,
                "label": " · ".join(parts), "score": "mean of the top 1% of the pixels left"}


def green_mask(rgb: np.ndarray, radius: int, iterations: int = 1) -> np.ndarray:
    """1 on the green solder mask (closed with kernel 2r+1 when radius > 0), 0 elsewhere."""
    hsv = cv2.cvtColor(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(GREEN_HSV_LOW, np.uint8), np.array(GREEN_HSV_HIGH, np.uint8))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (GREEN_OPEN_KERNEL, GREEN_OPEN_KERNEL))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    if radius > 0 and iterations > 0:
        size = 2 * radius + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=iterations)
    return (mask > 0).astype(np.uint8)


def to_map_space(mask: np.ndarray, image_size: int, crop_size: int, map_size: int | None = None) -> np.ndarray:
    """A mask of the source image in the model input's geometry: Resize((image_size, image_size)) (bilinear) ->
    CenterCrop(crop_size), kept where it is above 0.5; then to `map_size` (nearest) when the map is another size.
    The same as the scripts' `mask_to_crop_space`."""
    picture = Image.fromarray((mask.astype(np.uint8) * 255), mode="L").resize((image_size, image_size), Image.BILINEAR)
    top = int(round((image_size - crop_size) / 2.0))
    left = int(round((image_size - crop_size) / 2.0))
    cropped = np.asarray(picture.crop((left, top, left + crop_size, top + crop_size)), dtype=np.float32) / 255.0
    result = (cropped > 0.5).astype(np.float32)
    if map_size is not None and result.shape != (map_size, map_size):
        result = cv2.resize(result, (map_size, map_size), interpolation=cv2.INTER_NEAREST)
    return result


def gate_map(amap: np.ndarray, rgb: np.ndarray, post: PostProcess, image_size: int, crop_size: int,
             boxes: list[dict] | None = None) -> tuple[np.ndarray, dict]:
    """The anomaly map (square, at the model's resolution) with everything outside what counts set to 0, and what was
    done: {"gate": how it was gated, "green_ratio": the share of the map that is green, "zones_used": the YOLO boxes
    that counted}. `boxes` are the YOLO boxes found on this image (needed when zones are on): of each kept class its
    chosen number of most confident boxes count, of each ignored class the most confident one is zeroed."""
    size = amap.shape[0]
    height, width = rgb.shape[:2]
    gated, gate, used = amap, "full_map", []
    if post.zones:
        kept = {name.lower() for name in post.zones.kept}
        used = top_boxes_per_class(boxes or [], {name: post.zones.count(name) for name in post.zones.kept})
        kept_boxes = [box for box in used if box["class_name"].lower() in kept]
        ignored_boxes = [box for box in used if box["class_name"].lower() not in kept]
        if kept_boxes:
            gated = gated * to_map_space(roi_mask_original(height, width, kept_boxes), image_size, crop_size, size)
            gate = "kept_classes"
        else:
            gate = "fallback_full_heatmap"          # YOLO found no kept zone: the whole map counts
        if ignored_boxes:
            gated = gated * (1.0 - to_map_space(roi_mask_original(height, width, ignored_boxes), image_size, crop_size, size))
            gate += "+zero_ignored"
    green_ratio = 0.0
    if post.green:
        green = to_map_space(green_mask(rgb, post.closing_radius, post.closing_iterations), image_size, crop_size, size)
        gated = gated * (1.0 - green)
        green_ratio = float(green.mean())
        gate = f"{gate}+suppress_green" if gate != "full_map" else "suppress_green"
    return gated, {"gate": gate, "green_ratio": green_ratio, "zones_used": used}


def score_from_map(amap: np.ndarray, ratio: float = 0.01) -> float:
    """Mean of the top `ratio` of the pixels that are left (non-zero); the whole map when nothing is left."""
    flat = amap.reshape(-1)
    kept = flat[flat > 0]
    use = kept if kept.size else flat
    top = max(1, int(use.size * ratio))
    return float(np.partition(use, -top)[-top:].mean())


def aupro_to_fpr(masks: np.ndarray, amaps: np.ndarray, fpr_limit: float = 0.3, num_th: int = 200) -> float:
    """Area under the per-region overlap curve over false-positive rates 0 to `fpr_limit` (default 0.3).

    Same thresholds and regions as `dinomaly_core.utils.compute_pro`, which stretches whatever FPR range the map reaches
    to 0..1 before integrating. For a gated map, whose gated-out pixels are exactly 0, that range stops near the share
    of pixels left (about 5%), so its value is not comparable with an ungated map's. Here the FPR axis always spans
    0..fpr_limit; where the map has nothing left to light up, the curve continues flat at its last value.
    """
    from skimage import measure

    regions = [amap[tuple(region.coords.T)] for amap, mask in zip(amaps, masks)
               for region in measure.regionprops(measure.label(mask))]
    if not regions:
        return 0.0
    negatives = amaps[~masks.astype(bool)]
    low, high = float(amaps.min()), float(amaps.max())
    delta = (high - low) / num_th
    if delta <= 0:
        return 0.0
    fprs, pros = [], []
    for threshold in np.arange(low, high, delta):
        fpr = float((negatives > threshold).mean())
        if fpr < fpr_limit:
            fprs.append(fpr)
            pros.append(float(np.mean([(values > threshold).mean() for values in regions])))
    if not fprs:
        return 0.0
    order = np.argsort(fprs)
    fprs, pros = np.asarray(fprs)[order], np.asarray(pros)[order]
    if fprs[-1] < fpr_limit:  # nothing lights up beyond this: the overlap stays where it was
        fprs, pros = np.append(fprs, fpr_limit), np.append(pros, pros[-1])
    return float(np.trapezoid(pros, fprs) / fpr_limit)
