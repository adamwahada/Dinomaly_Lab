"""Visualisations of a checkpoint on a dataset's test images, for the platform's gallery.

Two modes, each saved as one panel per image, original | result:

- ``heatmap``: the anomaly map as a colour overlay on the whole original photo (the same colours as
  ``runner.visualize_model``).
- ``boxes``: a red box around the hottest zone that is big enough, drawn only on the images the model classifies as
  anomalous (the box rule of the original visualize_bboxes.py script, no longer in the repository: hot pixels, dilated, regions of at least 0.1% of
  the image; here the hottest of them, and a lower heat level when none is big enough).

The model sees the photo resized to image_size x image_size (the aspect ratio is not kept) and then centre-cropped to
crop_size, so its map covers that crop. ``place_in_original`` maps it back through the same two steps to the
photo's own pixels: heat and boxes line up with the objects they describe. The score and the decision are those of
the evaluation (top 1% of the blurred 256 px map; at or above the threshold it is anomalous, as the best-F1 threshold counts).

Nothing is written on the pictures (no labels, no text on the boxes): the gallery names the two halves around them, so
no detail is hidden. A multi-class dataset has a threshold per category (the best one for that category unless one is
given), since one category can perform better than another, and a confusion matrix per category.

The evaluation's optional post-processing (``postprocess``: keep the map only inside the zones a YOLO model finds and/or
set it to 0 on the green board) can be applied here too, through the same ``gate_map`` and ``score_from_map`` as the
evaluation. The gated map then decides everything: the score of every image, the threshold chosen over those scores, the
classification, and what is drawn (heat and boxes appear only where the map was kept).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
from PIL import Image
from torch.utils.data import DataLoader

from dataset_ops.postprocess import PostProcess, gate_map, score_from_map

from .dataset import get_data_transforms
from .runner import (
    MultiCategoryTestDataset,
    build_model,
    compose_side_by_side_visualization,
    input_mode_for,
    json_dump,
    load_checkpoint,
    make_test_dataset,
    resolve_dataset_root,
    utc_now,
)
from .utils import (
    cal_anomaly_maps,
    get_gaussian_kernel,
    image_level_score_from_map,
    postprocess_anomaly_map,
    return_best_thr,
)

MODES = ("heatmap", "boxes")
HOT_LEVELS = (235, 200, 165, 130)   # share of the map's range (of 255) that counts as hot; lowered when no zone is big enough
MIN_AREA_RATIO = 0.001              # a box covers at least this share of the photo
DILATION = (9, 9)
DILATION_ITERATIONS = 2
BOX_BGR = (0, 0, 255)               # red
JPEG_QUALITY = 90


def normalised_u8(amap: np.ndarray) -> np.ndarray:
    """The map scaled to 0-255 over its own range (flat maps become all 0)."""
    amap = amap.astype(np.float32)
    span = float(amap.max() - amap.min())
    if span <= 1e-8:
        return np.zeros(amap.shape, np.uint8)
    return np.uint8(np.clip((amap - amap.min()) / span * 255.0, 0, 255))


def place_in_original(crop_map_u8: np.ndarray, image_size: int, crop_size: int, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """The crop's map in the photo's own pixels, and a mask (255) of where the crop is.

    The model's crop is the middle crop_size x crop_size of the photo resized to image_size x image_size, so the crop
    starts at `margin` in that square and the square is stretched to width x height."""
    margin = (image_size - crop_size) // 2
    canvas = np.zeros((image_size, image_size), np.uint8)
    canvas[margin:margin + crop_size, margin:margin + crop_size] = cv2.resize(
        crop_map_u8, (crop_size, crop_size), interpolation=cv2.INTER_LINEAR)
    inside = np.zeros((image_size, image_size), np.uint8)
    inside[margin:margin + crop_size, margin:margin + crop_size] = 255
    return (cv2.resize(canvas, (width, height), interpolation=cv2.INTER_LINEAR),
            cv2.resize(inside, (width, height), interpolation=cv2.INTER_NEAREST))


def hottest_box(placed: np.ndarray, mask: np.ndarray) -> tuple[int, int, int, int]:
    """The box (x1, y1, x2, y2, in photo pixels) of the reddest zone that is big enough.

    At each heat level, from the hottest, the hot pixels are dilated and grouped into regions; the first level with a
    region of at least MIN_AREA_RATIO of the photo gives the region whose peak is highest. When even the lowest level has
    none, the box is centred on the hottest pixel with the smallest allowed area."""
    height, width = placed.shape
    minimum = width * height * MIN_AREA_RATIO
    heat = np.where(mask > 0, placed, 0).astype(np.uint8)
    for level in HOT_LEVELS:
        hot = np.where(heat >= level, 255, 0).astype(np.uint8)
        hot = cv2.dilate(hot, np.ones(DILATION, np.uint8), iterations=DILATION_ITERATIONS)
        contours, _ = cv2.findContours(hot, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        found = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if w * h >= minimum:
                region = np.zeros(heat.shape, np.uint8)
                cv2.drawContours(region, [contour], -1, 255, -1)
                found.append((int(heat[region > 0].max()), w * h, (x, y, x + w, y + h)))
        if found:
            x1, y1, x2, y2 = max(found, key=lambda item: item[:2])[2]
            return max(0, x1), max(0, y1), min(width, x2), min(height, y2)
    y, x = np.unravel_index(int(np.argmax(heat)), heat.shape)
    half = max(2, int(round((minimum ** 0.5) / 2)))
    return max(0, x - half), max(0, y - half), min(width, x + half), min(height, y + half)


def heatmap_overlay(original_bgr: np.ndarray, placed: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """The colour map blended over the part of the photo the model looked at; the rest is left as it is."""
    heat = cv2.applyColorMap(placed, cv2.COLORMAP_JET)
    blended = cv2.addWeighted(original_bgr, 0.55, heat, 0.45, 0)
    return np.where(mask[..., None] > 0, blended, original_bgr)


def draw_box(image_bgr: np.ndarray, box: tuple[int, int, int, int], label: str | None = None) -> np.ndarray:
    """The box in red; with `label`, that text next to it (the platform draws none, so nothing is covered)."""
    out = image_bgr.copy()
    x1, y1, x2, y2 = box
    height, width = out.shape[:2]
    thickness = max(2, min(width, height) // 150)
    cv2.rectangle(out, (x1, y1), (x2, y2), BOX_BGR, thickness)
    if not label:
        return out
    scale = max(0.5, min(width, height) / 600)
    (text_width, text_height), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
    top = y1 - 6 if y1 - 6 - text_height >= 0 else y2 + text_height + 6          # above the box, else under it
    cv2.putText(out, label, (min(x1, max(0, width - text_width - 2)), min(top, height - 2)),
                cv2.FONT_HERSHEY_SIMPLEX, scale, BOX_BGR, thickness, cv2.LINE_AA)
    return out


def category_of(test_data, index: int) -> str | None:
    """The category an image of a multi-class dataset belongs to (None for a plain dataset)."""
    if isinstance(test_data, MultiCategoryTestDataset):
        position = int(np.searchsorted(test_data.cumulative_sizes, index, side="right"))
        return test_data.names[position]
    return None


def folder_of(path: str) -> str:
    """test/good or test/bad: where the image sits in the dataset's split."""
    parts = Path(path).parts
    for position in range(len(parts) - 2, -1, -1):
        if parts[position] == "test" and position + 1 < len(parts) - 1:
            return f"test/{parts[position + 1]}"
    return Path(path).parent.name


def choose_threshold(labels: np.ndarray, scores: np.ndarray) -> tuple[float, str]:
    """The best-F1 threshold over these images (or mean + 3 standard deviations when only one kind is there)."""
    if len(np.unique(labels)) > 1:
        return float(return_best_thr(labels, scores)), "best F1 over the test images"
    return float(scores.mean() + 3 * scores.std()), "mean + 3 standard deviations (one kind of image only)"


def thresholds_per_category(labels: np.ndarray, scores: np.ndarray, categories: list[str | None], threshold: float | None,
                            thresholds: dict[str, float] | None) -> dict[str | None, tuple[float, str]]:
    """The threshold of each category (None is the whole dataset when it has no categories): the one given for that
    category, else the one given for all, else the best for that category's own images."""
    thresholds = thresholds or {}
    chosen: dict[str | None, tuple[float, str]] = {}
    for category in dict.fromkeys(categories):
        if category is not None and thresholds.get(category) is not None:
            chosen[category] = (float(thresholds[category]), "set for this category")
        elif threshold is not None:
            chosen[category] = (float(threshold), "set for this visualisation")
        else:
            inside = np.asarray([item == category for item in categories])
            value, source = choose_threshold(labels[inside], scores[inside])
            chosen[category] = (value, source.replace("the test images", "this category's test images") if category else source)
    return chosen


def confusion(labels: np.ndarray, decisions: np.ndarray) -> dict[str, int]:
    """good classified good (tn), good classified anomalous (fp), anomaly classified good (fn), anomaly classified
    anomalous (tp)."""
    labels, decisions = np.asarray(labels).astype(bool), np.asarray(decisions).astype(bool)
    return {"tn": int((~labels & ~decisions).sum()), "fp": int((~labels & decisions).sum()),
            "fn": int((labels & ~decisions).sum()), "tp": int((labels & decisions).sum()), "total": int(labels.size)}


def render_visualization(
    checkpoint_path: str | Path,
    dataset_root: str | Path,
    output_dir: Path,
    *,
    mode: str,
    threshold: float | None = None,
    thresholds: dict[str, float] | None = None,
    limit: int | None = None,
    config_override: dict[str, Any] | None = None,
    log=print,
) -> dict[str, Any]:
    """Render the test images of `dataset_root` with the checkpoint into `output_dir` (panels/, records.json,
    visualization.json) and return the summary."""
    if mode not in MODES:
        raise ValueError(f"Choose a visualisation mode: {', '.join(MODES)}.")
    override = config_override or {}
    device = torch.device(override.get("device", "cuda" if torch.cuda.is_available() else "cpu"))
    state_dict, metadata = load_checkpoint(checkpoint_path, device)
    root = resolve_dataset_root(dataset_root)
    input_mode = metadata.get("input_mode_resolved") or input_mode_for(root, override.get("input_mode", "auto"))
    image_size = int(metadata.get("image_size", 448))
    crop_size = int(metadata.get("crop_size", 392))
    transform, gt_transform = get_data_transforms(image_size, crop_size)
    test_data = make_test_dataset(root, transform, gt_transform, input_mode)
    model = build_model(metadata.get("backbone", "dinov2reg_vit_small_14"), float(metadata.get("dropout", 0.4)),
                        int(metadata.get("lc", 2))).to(device)
    model.load_state_dict(state_dict)
    model.eval()
    gaussian = get_gaussian_kernel(kernel_size=5, sigma=4).to(device)
    log(f"Dataset: {root}; {len(test_data)} test images; input mode {input_mode}; model input {image_size}, crop {crop_size}")

    post = PostProcess.from_dict(override.get("postprocess"), trusted=True)
    detector = None
    if post is not None:
        if post.zones and not Path(post.zones.path).is_file():
            raise ValueError(f"The YOLO model {post.zones.model!r} was not found ({post.zones.path or 'no path'}).")
        if input_mode != "rgb":
            raise ValueError(f"Post-processing works on plain RGB images; this dataset's images are converted ({input_mode}).")
        if post.zones:
            from dataset_ops.yolo_zones import ZoneDetector

            detector = ZoneDetector(post.zones.path, post.zones.confidence, str(device))
            log(f"YOLO model: {post.zones.model} (confidence {post.zones.confidence:.2f}); classes {detector.names}; "
                f"kept {list(post.zones.kept)}; ignored {list(post.zones.ignored) or '(none)'}")
        log(f"Post-processing: {post.as_dict()['label']}")

    # 1. The score of every test image: the threshold is chosen over all of them, whatever is rendered. With
    # post-processing the score is that of the gated map, as in the evaluation, and how each map was gated is kept.
    scores: list[float] = []
    gates: list[dict[str, Any]] = []
    loader = DataLoader(test_data, batch_size=int(override.get("batch_size", 8)), shuffle=False,
                        num_workers=int(override.get("workers", 2)))
    with torch.no_grad():
        for images, _gts, _labels, paths in loader:
            en, de = model(images.to(device))
            amap, _ = cal_anomaly_maps(en, de, images.shape[-1])
            if post is None:
                blurred = postprocess_anomaly_map(amap, resize_mask=256, gaussian_kernel=gaussian)
                scores.extend(image_level_score_from_map(blurred, max_ratio=0.01).cpu().tolist())
            else:
                blurred = postprocess_anomaly_map(amap, resize_mask=None, gaussian_kernel=gaussian)[:, 0].cpu().numpy()
                for one, path in zip(blurred, paths):
                    boxes = detector.detect(path) if detector else None
                    gated, info = gate_map(one, np.asarray(Image.open(path).convert("RGB")), post, image_size, crop_size, boxes)
                    scores.append(score_from_map(gated))
                    gates.append({**info, "yolo": boxes or []})
            log(f"Scored {len(scores)}/{len(test_data)}")
    labels = np.asarray([int(label) for label in test_data.labels])
    scores_array = np.asarray(scores)
    categories_all = [category_of(test_data, index) for index in range(len(test_data))]
    unknown = sorted(set(thresholds or {}) - set(filter(None, categories_all)))
    if unknown:
        raise ValueError(f"These are not categories of the dataset: {', '.join(unknown)}.")
    per_category = thresholds_per_category(labels, scores_array, categories_all, threshold, thresholds)
    limits = np.asarray([per_category[category][0] for category in categories_all])
    decisions_all = scores_array >= limits   # as the best-F1 threshold itself counts: an image at the threshold is anomalous
    matrix = {"all": confusion(labels, decisions_all),
              "categories": {category: confusion(labels[[item == category for item in categories_all]],
                                                 decisions_all[[item == category for item in categories_all]])
                             for category in per_category if category is not None}}
    for category, (value, source) in per_category.items():
        log(f"Threshold{f' of {category}' if category else ''}: {value:.5f} ({source})")

    # 2. Which images are rendered: all, or a sample of `limit` (seeded, so both kinds usually appear).
    chosen = list(range(len(test_data)))
    if limit is not None and 0 < limit < len(chosen):
        chosen = sorted(random.Random(1).sample(chosen, limit))
    output_dir.mkdir(parents=True, exist_ok=True)
    panels = output_dir / "panels"
    panels.mkdir(exist_ok=True)
    records = []
    with torch.no_grad():
        for done, index in enumerate(chosen, 1):
            image, _gt, label, path = test_data[index]
            en, de = model(image.unsqueeze(0).to(device))
            amap, _ = cal_anomaly_maps(en, de, image.shape[-1])
            display = postprocess_anomaly_map(amap, resize_mask=None, gaussian_kernel=gaussian)[0, 0].cpu().numpy()
            source_image = Image.open(path).convert("RGB")
            width, height = source_image.size
            if post is not None:   # what is drawn is the gated map, with the zones the evaluation step found for this image
                display, _ = gate_map(display, np.asarray(source_image), post, image_size, crop_size, gates[index]["yolo"] or None)
            original = cv2.cvtColor(np.asarray(source_image), cv2.COLOR_RGB2BGR)
            placed, inside = place_in_original(normalised_u8(display), image_size, crop_size, width, height)
            score, label = float(scores_array[index]), int(label)
            used = float(limits[index])
            anomalous = score >= used
            box = None
            if mode == "heatmap":
                result = heatmap_overlay(original, placed, inside)
            elif anomalous:
                box = hottest_box(placed, inside)
                result = draw_box(original, box)
            else:
                result = original
            correct = anomalous == (label == 1)
            panel = compose_side_by_side_visualization(
                original_rgb=np.asarray(source_image), heatmap_bgr=result, filename=Path(path).name,
                gt_label="BAD" if label == 1 else "GOOD", decision="ANOMALY" if anomalous else "NORMAL", score=score,
                threshold=used, correct=correct, banner=False, labels=False)
            name = f"{index:05d}_{Path(path).stem}.jpg"
            cv2.imwrite(str(panels / name), panel, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            records.append({
                "id": index, "image": Path(path).name, "category": category_of(test_data, index), "folder": folder_of(path),
                "label": label, "ground_truth": "bad" if label == 1 else "good", "score": score,
                "decision": "bad" if anomalous else "good", "threshold": used, "correct": correct, "panel": f"panels/{name}",
                "box": list(box) if box else None, "size": [width, height],
                **({"gate": gates[index]["gate"], "green_ratio": round(gates[index]["green_ratio"], 4)} if post else {}),
            })
            if done % 10 == 0 or done == len(chosen):
                log(f"Rendered {done}/{len(chosen)}")
    counts = {
        "true_bad": sum(r["label"] == 1 and r["decision"] == "bad" for r in records),
        "missed_bad": sum(r["label"] == 1 and r["decision"] == "good" for r in records),
        "true_good": sum(r["label"] == 0 and r["decision"] == "good" for r in records),
        "false_alarm": sum(r["label"] == 0 and r["decision"] == "bad" for r in records),
    }
    summary = {
        "mode": mode, "samples": len(test_data), "rendered": len(records), "limit": limit, "counts": counts,
        # One threshold for a plain dataset; one per category for a multi-class one (`threshold` is then empty).
        "threshold": per_category[None][0] if None in per_category else None,
        "threshold_source": per_category[None][1] if None in per_category else "one per category",
        "thresholds": [{"category": category, "value": value, "source": source} for category, (value, source) in per_category.items()],
        "matrix": matrix, "categories": sorted(category for category in per_category if category is not None),
        "dataset_path": str(root), "checkpoint_path": str(Path(checkpoint_path).resolve()), "input_mode": input_mode,
        "model_input_size": image_size, "model_crop_size": crop_size, "created_at_utc": utc_now(),
        "postprocess": post.as_dict() if post else None,
        "postprocess_summary": {
            "images": len(gates),
            "zones_found": sum("kept_classes" in item["gate"] for item in gates) if post.zones else None,
            "no_zone_full_map": sum("fallback_full_heatmap" in item["gate"] for item in gates) if post.zones else None,
            "ignored_zeroed": sum("zero_ignored" in item["gate"] for item in gates) if post.zones else None,
            "green_zeroed": sum("suppress_green" in item["gate"] for item in gates) if post.green else None,
        } if post else None,
    }
    json_dump(records, output_dir / "records.json")
    json_dump(summary, output_dir / "visualization.json")
    log(f"Visualisation saved: {output_dir} ({len(records)} images)")
    return summary
