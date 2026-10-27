#!/usr/bin/env python3
"""Preview what YOLO and Dinomaly gated post-process will see.

For each input image, write under ``{output}/images/{name}/``:

1. ``01_original_yolo.jpg`` — full original with YOLO boxes + confidence scores
2. ``02_yolo_zone_only.jpg`` — only kept-class YOLO zones (no green removal)
3. ``03_dinomaly_r*_i*.jpg`` — YOLO zones after green-card removal for each close r/i

YOLO always runs on the full original image.
Ignored classes are zeroed and not drawn.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.pcb.segment_card_masks import (  # noqa: E402
    DEFAULT_YOLO,
    ask,
    ask_int_list,
    ask_kept_classes,
    best_box_per_class,
    close_combos,
    close_mask,
    combo_name,
    draw_yolo_boxes_bgr,
    hsv_green_mask,
    list_images,
    load_yolo,
    model_view_image,
    resolve_destination,
    resolve_source,
    yolo_class_names,
    yolo_keep_mask,
)

DEFAULT_DEST = Path("outputs/yolo_dinomaly_preview")


def all_yolo_boxes(result, conf_threshold: float) -> list[dict[str, Any]]:
    names = {int(k): str(v) for k, v in result.names.items()}
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return []
    out: list[dict[str, Any]] = []
    for xyxy, conf, cls_id in zip(
        boxes.xyxy.cpu().tolist(),
        boxes.conf.cpu().tolist(),
        boxes.cls.cpu().tolist(),
    ):
        confidence = float(conf)
        if confidence < conf_threshold:
            continue
        x1, y1, x2, y2 = [float(v) for v in xyxy]
        out.append(
            {
                "class_id": int(cls_id),
                "class_name": names[int(cls_id)],
                "confidence": confidence,
                "xyxy": [x1, y1, x2, y2],
            }
        )
    return sorted(out, key=lambda box: -box["confidence"])


def run_yolo(model, image_path: Path, conf: float, kept_lookup: set[str]) -> dict[str, Any]:
    result = model.predict(
        source=str(image_path),
        conf=conf,
        imgsz=640,
        verbose=False,
        save=False,
    )[0]
    all_boxes = all_yolo_boxes(result, conf)
    selected = best_box_per_class(result, conf)
    kept = [box for box in selected if box["class_name"].lower() in kept_lookup]
    ignored = [box for box in selected if box["class_name"].lower() not in kept_lookup]
    return {
        "all": all_boxes,
        "selected": selected,
        "kept": kept,
        "ignored": ignored,
    }


def yolo_zone_only(bgr: np.ndarray, keep: np.ndarray) -> np.ndarray:
    out = bgr.copy()
    out[keep == 0] = 0
    return out


def score_banner(
    width: int,
    kept: list[dict[str, Any]],
    gate_mode: str,
) -> np.ndarray:
    lines = [f"YOLO gate: {gate_mode}"]
    if kept:
        lines.append(
            "scores: "
            + ", ".join(f"{b['class_name']}={b['confidence']:.2f}" for b in kept)
        )
    else:
        lines.append("scores: (none) -> fallback full image")

    line_h = 28
    height = 16 + line_h * len(lines)
    bar = np.zeros((height, width, 3), dtype=np.uint8)
    for index, line in enumerate(lines):
        cv2.putText(
            bar,
            line[:110],
            (10, 22 + index * line_h),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
    return bar


def with_banner(image: np.ndarray, banner: np.ndarray) -> np.ndarray:
    if banner.shape[1] != image.shape[1]:
        banner = cv2.resize(banner, (image.shape[1], banner.shape[0]), interpolation=cv2.INTER_NEAREST)
    return np.vstack([banner, image])


def image_folder_name(relative: Path) -> str:
    stem = relative.with_suffix("").as_posix().replace("/", "__")
    return stem


def main() -> None:
    print("YOLO + Dinomaly view preview")
    print("Writes images/{name}/ with:")
    print("  1) original + YOLO detections and scores")
    print("  2) YOLO-zone-only (what gating keeps if only YOLO is on)")
    print("  3) dinomaly views per close r/i (YOLO zones after green removal)")
    try:
        source = resolve_source(ask("Dataset folder or image path"))
        images = list_images(source)
        if not images:
            raise SystemExit(f"No images found: {source}")
        destination = resolve_destination(ask("Output folder", DEFAULT_DEST, Path))
    except (FileNotFoundError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from exc

    yolo_ckpt = Path(ask("YOLO zone checkpoint", DEFAULT_YOLO)).expanduser().resolve()
    if not yolo_ckpt.is_file():
        raise SystemExit(f"YOLO checkpoint not found: {yolo_ckpt}")
    print(f"Loading YOLO: {yolo_ckpt}")
    yolo_model = load_yolo(yolo_ckpt)
    class_names = yolo_class_names(yolo_model)
    kept_classes = ask_kept_classes(class_names)
    kept_lookup = {name.lower() for name in kept_classes}
    ignored_classes = [name for name in class_names if name.lower() not in kept_lookup]
    yolo_conf = ask("YOLO confidence threshold", 0.40, float)

    h_min = ask("HSV Hue min", 35, int)
    h_max = ask("HSV Hue max", 100, int)
    s_min = ask("HSV Saturation min", 25, int)
    v_min = ask("HSV Value min", 25, int)
    v_max = ask("HSV Value max (lower to drop bright glare)", 255, int)
    open_ksize = ask("Morph open kernel (0=off, odd preferred)", 3, int)
    radii = ask_int_list("Mask close radius r (0=off; comma-separate)", [0, 2, 4])
    iterations = ask_int_list("Mask close iterations (comma-separate)", [1, 2], minimum=1)
    combos = close_combos(radii, iterations)

    images_root = destination / "images"
    images_root.mkdir(parents=True)
    records: list[dict[str, Any]] = []

    print(f"Source:      {source}")
    print(f"Images:      {len(images)}")
    print(f"Destination: {destination}")
    print(f"YOLO:        {yolo_ckpt}  conf={yolo_conf:.2f}")
    print(f"Kept:        {', '.join(kept_classes)}")
    print(f"Ignored:     {', '.join(ignored_classes) if ignored_classes else '(none)'}")
    print(f"Close:       {', '.join(combo_name(r, n) for r, n in combos)}")

    for index, (path, relative) in enumerate(images, start=1):
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue
        height, width = bgr.shape[:2]

        detection = run_yolo(yolo_model, path, yolo_conf, kept_lookup)
        keep, gate_mode = yolo_keep_mask(
            height, width, detection["kept"], detection["ignored"]
        )

        folder = images_root / image_folder_name(relative)
        folder.mkdir(parents=True, exist_ok=True)

        # 1) original + kept YOLO detections only (ignored classes are zeroed, not shown)
        original_yolo = draw_yolo_boxes_bgr(bgr, detection["kept"])
        banner = score_banner(width, detection["kept"], gate_mode)
        original_path = folder / "01_original_yolo.jpg"
        cv2.imwrite(
            str(original_path),
            with_banner(original_yolo, banner),
            [cv2.IMWRITE_JPEG_QUALITY, 92],
        )

        # 2) YOLO zone only (no green removal) + kept scores
        zone = yolo_zone_only(bgr, keep)
        zone_boxes = draw_yolo_boxes_bgr(zone, detection["kept"])
        zone_path = folder / "02_yolo_zone_only.jpg"
        cv2.imwrite(
            str(zone_path),
            with_banner(zone_boxes, banner),
            [cv2.IMWRITE_JPEG_QUALITY, 92],
        )

        # 3) dinomaly views: YOLO keep + green removed for each close setting
        base_green = hsv_green_mask(
            bgr,
            h_min=h_min,
            h_max=h_max,
            s_min=s_min,
            v_min=v_min,
            v_max=v_max,
            open_ksize=open_ksize,
        )
        dinomaly_paths: dict[str, str] = {}
        for radius, count in combos:
            name = combo_name(radius, count)
            green_mask = close_mask(base_green, radius, count)
            view = model_view_image(bgr, green_mask, keep)
            labeled = draw_yolo_boxes_bgr(view, detection["kept"])
            out_path = folder / f"03_dinomaly_{name}.jpg"
            cv2.imwrite(
                str(out_path),
                with_banner(labeled, banner),
                [cv2.IMWRITE_JPEG_QUALITY, 92],
            )
            dinomaly_paths[name] = str(out_path)

        scores = {
            "image": relative.as_posix(),
            "source_path": str(path),
            "yolo_gate": gate_mode,
            "yolo_conf": yolo_conf,
            "all_detections": [
                {
                    "class_name": b["class_name"],
                    "confidence": round(b["confidence"], 4),
                    "xyxy": [round(v, 1) for v in b["xyxy"]],
                }
                for b in detection["all"]
            ],
            "kept_boxes": [
                {
                    "class_name": b["class_name"],
                    "confidence": round(b["confidence"], 4),
                    "xyxy": [round(v, 1) for v in b["xyxy"]],
                }
                for b in detection["kept"]
            ],
            "ignored_boxes": [
                {
                    "class_name": b["class_name"],
                    "confidence": round(b["confidence"], 4),
                    "xyxy": [round(v, 1) for v in b["xyxy"]],
                }
                for b in detection["ignored"]
            ],
        }
        scores_path = folder / "scores.json"
        scores_path.write_text(json.dumps(scores, indent=2) + "\n")

        records.append(
            {
                **scores,
                "folder": str(folder),
                "original_yolo": str(original_path),
                "yolo_zone_only": str(zone_path),
                "dinomaly_views": dinomaly_paths,
            }
        )
        if index % 25 == 0 or index == len(images):
            print(f"Processed {index}/{len(images)}")

    summary = {
        "source": str(source),
        "destination": str(destination),
        "images_root": str(images_root),
        "images_scanned": len(records),
        "yolo_checkpoint": str(yolo_ckpt),
        "yolo_confidence": yolo_conf,
        "kept_classes": kept_classes,
        "ignored_classes": ignored_classes,
        "close_combos": [combo_name(r, n) for r, n in combos],
        "hsv": {
            "h_min": h_min,
            "h_max": h_max,
            "s_min": s_min,
            "v_min": v_min,
            "v_max": v_max,
            "open_ksize": open_ksize,
        },
        "layout": {
            "01_original_yolo": "full original + YOLO boxes and confidences",
            "02_yolo_zone_only": "only kept YOLO zones (green still present)",
            "03_dinomaly_<r_i>": "kept YOLO zones after green-card removal",
            "scores.json": "YOLO class confidences for this image",
        },
    }
    (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (destination / "registry.json").write_text(json.dumps(records, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"\nDone. Open: {images_root}")


if __name__ == "__main__":
    main()
