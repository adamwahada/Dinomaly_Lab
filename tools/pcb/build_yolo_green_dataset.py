#!/usr/bin/env python3
"""Build a training dataset: YOLO zones (+ optional green-card removal).

Takes a dataset folder (or single image), a YOLO zone checkpoint, kept classes,
green-mask on/off, and closing parameters. Writes a new dataset with the same
relative folder structure as the input. Images are clean (no overlays, no JSON).

Each output image keeps only YOLO kept-class zones. Outside those boxes is black.
If green mask is on, green solder-mask pixels are also zeroed (after closing).
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.pcb.segment_card_masks import (  # noqa: E402
    DEFAULT_YOLO,
    ask,
    ask_kept_classes,
    best_box_per_class,
    close_mask,
    hsv_green_mask,
    list_images,
    load_yolo,
    model_view_image,
    resolve_destination,
    resolve_source,
    yolo_class_names,
    yolo_keep_mask,
)

DEFAULT_DEST = Path("outputs/yolo_green_dataset")


def ask_choice(prompt: str, choices: tuple[str, ...], default: str) -> str:
    shown = "/".join(choices)
    while True:
        value = input(f"{prompt} ({shown}) [{default}]: ").strip().lower()
        value = value or default
        if value in choices:
            return value
        print(f"Choose one of: {shown}")


def run_yolo(model, image_path: Path, conf: float, kept_lookup: set[str]) -> dict:
    result = model.predict(
        source=str(image_path),
        conf=conf,
        imgsz=640,
        verbose=False,
        save=False,
    )[0]
    selected = best_box_per_class(result, conf)
    kept = [box for box in selected if box["class_name"].lower() in kept_lookup]
    ignored = [box for box in selected if box["class_name"].lower() not in kept_lookup]
    return {"kept": kept, "ignored": ignored}


def main() -> None:
    print("Build YOLO (+ optional green) training dataset")
    print("Same folder structure as input. Clean images only (no overlays / no JSON).")
    try:
        source = resolve_source(ask("Dataset folder or image path"))
        images = list_images(source)
        if not images:
            raise SystemExit(f"No images found: {source}")
        destination = resolve_destination(ask("Output dataset folder", DEFAULT_DEST, Path))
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

    green_on = ask_choice("Green card mask (remove green solder-mask)", ("on", "off"), "on") == "on"
    close_radius, close_iterations = 0, 0
    h_min = h_max = s_min = v_min = v_max = open_ksize = 0
    if green_on:
        h_min = ask("HSV Hue min", 35, int)
        h_max = ask("HSV Hue max", 100, int)
        s_min = ask("HSV Saturation min", 25, int)
        v_min = ask("HSV Value min", 25, int)
        v_max = ask("HSV Value max (lower to drop bright glare)", 255, int)
        open_ksize = ask("Morph open kernel (0=off, odd preferred)", 3, int)
        close_radius = ask("Mask close radius r (0=off, kernel=2r+1)", 3, int)
        if close_radius > 0:
            close_iterations = ask("Mask close iterations", 1, int)

    destination.mkdir(parents=True, exist_ok=True)

    print(f"Source:      {source}")
    print(f"Images:      {len(images)}")
    print(f"Destination: {destination}")
    print(f"YOLO:        {yolo_ckpt}  conf={yolo_conf:.2f}")
    print(f"Kept:        {', '.join(kept_classes)}")
    print(f"Ignored:     {', '.join(ignored_classes) if ignored_classes else '(none)'}")
    if green_on:
        print(f"Green mask:  on  close r={close_radius} i={close_iterations if close_radius > 0 else 0}")
    else:
        print("Green mask:  off (YOLO zones only)")

    written = 0
    fallback = 0
    for index, (path, relative) in enumerate(images, start=1):
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue
        height, width = bgr.shape[:2]

        detection = run_yolo(yolo_model, path, yolo_conf, kept_lookup)
        keep, gate_mode = yolo_keep_mask(
            height, width, detection["kept"], detection["ignored"]
        )
        if "fallback" in gate_mode:
            fallback += 1

        if green_on:
            green = hsv_green_mask(
                bgr,
                h_min=h_min,
                h_max=h_max,
                s_min=s_min,
                v_min=v_min,
                v_max=v_max,
                open_ksize=open_ksize,
            )
            green = close_mask(green, close_radius, close_iterations)
            out = model_view_image(bgr, green, keep)
        else:
            out = bgr.copy()
            out[keep == 0] = 0

        out_path = destination / relative
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), out, [cv2.IMWRITE_JPEG_QUALITY, 95])
        written += 1
        if index % 25 == 0 or index == len(images):
            print(f"Processed {index}/{len(images)}")

    print(f"\nDone. Wrote {written} images -> {destination}")
    print(f"YOLO fallback (no kept zone): {fallback}")


if __name__ == "__main__":
    main()
