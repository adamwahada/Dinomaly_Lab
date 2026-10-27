from __future__ import annotations

import csv
import json
import os
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".JPG", ".JPEG", ".PNG"}
SKIP_DIR_NAMES = {"ground_truth", "preview", "__pycache__"}
DEFAULT_DEST = Path("outputs/mask_experiment")
# A YOLO card/zone detector (.pt); set DINOMALY_YOLO_MODEL to offer it as the default.
DEFAULT_YOLO = Path(os.environ.get("DINOMALY_YOLO_MODEL", "yolo_model.pt"))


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


def ask_int_list(prompt: str, default: list[int], minimum: int = 0) -> list[int]:
    shown = ",".join(str(v) for v in default)
    while True:
        value = input(f"{prompt} [{shown}]: ").strip()
        if not value:
            return list(default)
        try:
            nums = [int(part.strip()) for part in value.split(",") if part.strip()]
        except ValueError:
            print("Please enter comma-separated integers.")
            continue
        if not nums:
            print("Enter at least one value.")
            continue
        if any(n < minimum for n in nums):
            print(f"Values must be >= {minimum}.")
            continue
        return nums


def is_image(path: Path) -> bool:
    return path.is_file() and path.suffix in IMAGE_SUFFIXES


def resolve_source(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if is_image(path):
        return path
    if path.is_file():
        raise FileNotFoundError(f"Not an image: {path}")
    if not path.is_dir():
        raise FileNotFoundError(f"Path does not exist: {path}")
    layout = path / "pcb" if (path / "pcb").is_dir() else path
    if sum(1 for item in layout.rglob("*") if is_image(item)) == 0:
        raise FileNotFoundError(f"No images found under {layout}")
    return path


def layout_root(source: Path) -> Path:
    if source.is_file():
        return source.parent
    nested = source / "pcb"
    return nested if nested.is_dir() else source


def list_images(source: Path) -> list[tuple[Path, Path]]:
    """Absolute path and relative output name for each photo."""
    if source.is_file():
        return [(source, Path(source.name))]
    root = layout_root(source)
    images: list[tuple[Path, Path]] = []
    for path in sorted(root.rglob("*")):
        if not is_image(path):
            continue
        relative = path.relative_to(root)
        if should_skip(relative):
            continue
        images.append((path, relative))
    return images


def resolve_destination(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if path.exists() and path.is_file():
        raise FileExistsError(f"Output path is a file: {path}")
    if path.exists() and any(path.iterdir()):
        raise FileExistsError(f"Destination already exists; refusing to overwrite: {path}")
    return path


def should_skip(relative: Path) -> bool:
    return any(
        part in SKIP_DIR_NAMES
        or part.endswith(
            ("_hsv", "_hs", "_lab_a", "_hue", "_glare_detect", "_card_masks", "_green_zones")
        )
        for part in relative.parts
    )


def close_combos(radii: list[int], iterations: list[int]) -> list[tuple[int, int]]:
    """(r, iterations) pairs. r=0 is the unclosed mask, stored once."""
    combos: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for radius in radii:
        pairs = [(0, 0)] if radius <= 0 else [(radius, count) for count in iterations if count > 0]
        for pair in pairs:
            if pair not in seen:
                seen.add(pair)
                combos.append(pair)
    return combos or [(0, 0)]


def combo_name(radius: int, iterations: int) -> str:
    if radius <= 0:
        return "r0"
    return f"r{radius}_i{iterations}"


def close_mask(mask: np.ndarray, radius: int, iterations: int) -> np.ndarray:
    """Fill small black holes in the green mask. Kernel width is 2r+1."""
    if radius <= 0 or iterations <= 0:
        return mask
    ksize = 2 * radius + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=iterations)


def hsv_green_mask(
    bgr: np.ndarray,
    h_min: int,
    h_max: int,
    s_min: int,
    v_min: int,
    v_max: int,
    open_ksize: int,
) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    lower = np.array([h_min, s_min, v_min], dtype=np.uint8)
    upper = np.array([h_max, 255, v_max], dtype=np.uint8)
    mask = cv2.inRange(hsv, lower, upper)
    if open_ksize > 0:
        k = open_ksize if open_ksize % 2 == 1 else open_ksize + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    return mask


def mask_info(mask: np.ndarray) -> dict[str, Any]:
    height, width = mask.shape[:2]
    area = int((mask > 0).sum())
    found = area > 0
    bbox = None
    if found:
        x, y, w, h = cv2.boundingRect(mask)
        bbox = {"x1": int(x), "y1": int(y), "x2": int(x + w), "y2": int(y + h)}
    return {
        "found": found,
        "green_area_px": area,
        "green_area_ratio": round(area / float(height * width), 4),
        "bbox": bbox,
    }


def green_only_image(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    out = np.zeros_like(bgr)
    out[mask > 0] = bgr[mask > 0]
    return out


def model_view_image(
    bgr: np.ndarray,
    mask: np.ndarray,
    yolo_keep: np.ndarray | None = None,
) -> np.ndarray:
    """Original with green-card pixels removed, then optional YOLO ROI.

    If yolo_keep is set, pixels outside kept-class boxes (and ignored-class
    boxes) are zeroed so this matches the Dinomaly gated input.
    """
    out = bgr.copy()
    out[mask > 0] = 0
    if yolo_keep is not None:
        out[yolo_keep == 0] = 0
    return out


def load_yolo(checkpoint: Path):
    from ultralytics import YOLO

    return YOLO(str(checkpoint))


def yolo_class_names(model) -> list[str]:
    names = model.names
    if isinstance(names, dict):
        return [str(names[key]) for key in sorted(names)]
    return [str(name) for name in names]


def ask_kept_classes(class_names: list[str]) -> list[str]:
    lookup = {name.lower(): name for name in class_names}
    default_keep = [
        name
        for name in class_names
        if "datamatrix" not in name.lower() and "data_matrix" not in name.lower()
    ] or list(class_names)
    print("YOLO classes: " + ", ".join(class_names))
    print("Classes passed to Dinomaly. Anything left out is ignored / zeroed.")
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
            print("Unknown: " + ", ".join(unknown) + ". Choose from: " + ", ".join(class_names))
            continue
        ignored = [name for name in class_names if name not in kept]
        print("Kept: " + ", ".join(kept))
        print("Ignored: " + (", ".join(ignored) if ignored else "(none)"))
        return kept


def best_box_per_class(result, conf_threshold: float) -> list[dict[str, Any]]:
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


def yolo_keep_mask(
    height: int,
    width: int,
    kept_boxes: list[dict[str, Any]],
    ignored_boxes: list[dict[str, Any]],
) -> tuple[np.ndarray, str]:
    """Keep-mask for model_view. Same policy as infer_yolo_gated."""
    if kept_boxes:
        keep = roi_mask_original(height, width, kept_boxes)
        mode = "kept_classes"
    else:
        keep = np.ones((height, width), dtype=np.uint8)
        mode = "fallback_full"
    if ignored_boxes:
        ignore = roi_mask_original(height, width, ignored_boxes)
        keep = keep.copy()
        keep[ignore > 0] = 0
        mode = f"{mode}+zero_ignored"
    return keep, mode


def draw_yolo_boxes_bgr(
    bgr: np.ndarray,
    boxes: list[dict[str, Any]],
    ignored_names: set[str] | None = None,
) -> np.ndarray:
    out = bgr.copy()
    ignored = {name.lower() for name in (ignored_names or set())}
    colors = {
        "3tubes": (0, 200, 255),
        "6point": (0, 255, 120),
        "4point": (0, 255, 120),
        "2tube": (0, 200, 255),
    }
    for box in boxes:
        x1, y1, x2, y2 = [int(round(v)) for v in box["xyxy"]]
        name = box["class_name"]
        is_ignored = name.lower() in ignored
        color = (140, 140, 140) if is_ignored else colors.get(name.lower(), (0, 180, 255))
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 3)
        label = (
            f"{name} ignored {box['confidence']:.2f}"
            if is_ignored
            else f"{name} {box['confidence']:.2f}"
        )
        cv2.putText(out, label, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2, cv2.LINE_AA)
    return out


def detect_yolo_zones(model, image_path: Path, conf: float, kept_lookup: set[str]) -> dict[str, Any]:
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
    return {"selected": selected, "kept": kept, "ignored": ignored}


def fit_width(img: np.ndarray, width: int) -> np.ndarray:
    height, current = img.shape[:2]
    if current == width:
        return img
    scale = width / current
    return cv2.resize(img, (width, max(1, int(round(height * scale)))), interpolation=cv2.INTER_AREA)


def contact_sheet(cells: list[tuple[str, np.ndarray]], columns: int, cell_w: int = 420) -> np.ndarray:
    header_h = 36
    fitted: list[np.ndarray] = []
    for label, img in cells:
        panel = fit_width(img, cell_w)
        bar = np.zeros((header_h, cell_w, 3), dtype=np.uint8)
        cv2.putText(bar, label, (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        fitted.append(np.vstack([bar, panel]))
    blank = np.zeros_like(fitted[0])
    rows: list[np.ndarray] = []
    for start in range(0, len(fitted), columns):
        chunk = fitted[start : start + columns]
        if len(chunk) < columns:
            chunk = chunk + [blank] * (columns - len(chunk))
        rows.append(np.hstack(chunk))
    return np.vstack(rows)


def side_by_side(
    bgr: np.ndarray,
    model_view: np.ndarray,
    green: np.ndarray,
    model_label: str = "MODEL SEES",
    green_label: str = "GREEN REMOVED",
) -> np.ndarray:
    h = max(bgr.shape[0], model_view.shape[0], green.shape[0])

    def resize_h(img: np.ndarray) -> np.ndarray:
        if img.shape[0] == h:
            return img
        scale = h / img.shape[0]
        return cv2.resize(img, (int(img.shape[1] * scale), h))

    left, mid, right = resize_h(bgr), resize_h(model_view), resize_h(green)
    gap = np.full((h, 8, 3), 40, dtype=np.uint8)
    sheet = np.hstack([left, gap, mid, gap, right])
    cv2.putText(sheet, "ORIGINAL", (16, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    cv2.putText(
        sheet,
        model_label,
        (left.shape[1] + 24, 40),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.0,
        (0, 255, 255),
        2,
    )
    cv2.putText(
        sheet,
        green_label,
        (left.shape[1] + mid.shape[1] + 32, 40),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.0,
        (0, 255, 0),
        2,
    )
    return sheet


def main() -> None:
    print("Green-card mask extractor for Dinomaly post-process.")
    print("Pass a dataset folder or a single photo. HSV finds green pixels;")
    print("closing fills holes in that binary mask. One r writes masks; several compare.")
    print("Optional YOLO checkpoint limits model_view to kept-class boxes (ignored classes zeroed).")
    print(f"Example: {DEFAULT_YOLO}")
    try:
        source = resolve_source(ask("Dataset folder or image path"))
        images = list_images(source)
        if not images:
            raise SystemExit(f"No images found: {source}")
        destination = resolve_destination(ask("Output folder", DEFAULT_DEST, Path))
    except (FileNotFoundError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from exc

    h_min = ask("HSV Hue min", 35, int)
    h_max = ask("HSV Hue max", 100, int)
    s_min = ask("HSV Saturation min", 25, int)
    v_min = ask("HSV Value min", 25, int)
    v_max = ask("HSV Value max (lower to drop bright glare)", 255, int)
    open_ksize = ask("Morph open kernel (0=off, odd preferred)", 3, int)
    radii = ask_int_list("Mask close radius r (0=off, kernel=2r+1; comma-separate to compare)", [0, 2, 4])
    iterations = ask_int_list("Mask close iterations (comma-separate to compare)", [1, 2], minimum=1)
    combos = close_combos(radii, iterations)
    sweep = len(combos) > 1

    yolo_raw = str(ask("YOLO zone checkpoint (off=skip)", "off")).strip()
    yolo_model = None
    yolo_ckpt: Path | None = None
    yolo_conf = 0.40
    kept_classes: list[str] = []
    ignored_classes: list[str] = []
    kept_lookup: set[str] = set()
    if yolo_raw.lower() not in {"", "off", "none", "skip"}:
        yolo_ckpt = Path(yolo_raw).expanduser().resolve()
        if not yolo_ckpt.is_file():
            raise SystemExit(f"YOLO checkpoint not found: {yolo_ckpt}")
        print(f"Loading YOLO: {yolo_ckpt}")
        yolo_model = load_yolo(yolo_ckpt)
        class_names = yolo_class_names(yolo_model)
        kept_classes = ask_kept_classes(class_names)
        kept_lookup = {name.lower() for name in kept_classes}
        ignored_classes = [name for name in class_names if name.lower() not in kept_lookup]
        yolo_conf = ask("YOLO confidence", 0.40, float)

    destination.mkdir(parents=True, exist_ok=True)

    compare_dir = destination / "compare"
    if sweep:
        compare_dir.mkdir()

    print(f"Source:      {source}")
    print(f"Images:      {len(images)}")
    print(f"Destination: {destination}")
    print(f"Mask close:  {', '.join(combo_name(r, n) for r, n in combos)}")
    if yolo_model is None:
        print("YOLO:        off (model_view = original minus green mask)")
    else:
        print(f"YOLO:        {yolo_ckpt}  conf={yolo_conf:.2f}")
        print(f"Kept:        {', '.join(kept_classes)}")
        print(f"Ignored:     {', '.join(ignored_classes) if ignored_classes else '(none)'}")

    records: list[dict[str, Any]] = []
    scanned = 0
    found = 0

    for path, relative in images:
        scanned += 1
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue

        base = hsv_green_mask(
            bgr,
            h_min=h_min,
            h_max=h_max,
            s_min=s_min,
            v_min=v_min,
            v_max=v_max,
            open_ksize=open_ksize,
        )

        yolo_keep = None
        yolo_mode = "off"
        yolo_selected: list[dict[str, Any]] = []
        yolo_kept: list[dict[str, Any]] = []
        yolo_ignored: list[dict[str, Any]] = []
        preview = bgr
        if yolo_model is not None:
            detection = detect_yolo_zones(yolo_model, path, yolo_conf, kept_lookup)
            yolo_selected = detection["selected"]
            yolo_kept = detection["kept"]
            yolo_ignored = detection["ignored"]
            height, width = bgr.shape[:2]
            yolo_keep, yolo_mode = yolo_keep_mask(height, width, yolo_kept, yolo_ignored)
            preview = draw_yolo_boxes_bgr(bgr, yolo_kept)

        cells: list[tuple[str, np.ndarray]] = []
        image_found = False
        for radius, count in combos:
            mask = close_mask(base, radius, count)
            info = mask_info(mask)
            if info["found"]:
                image_found = True

            name = combo_name(radius, count)
            green = green_only_image(bgr, mask)
            model_view = model_view_image(bgr, mask, yolo_keep)
            model_label = "MODEL SEES" if radius <= 0 else f"MODEL r={radius} i={count}"
            if yolo_model is not None:
                model_label = f"{model_label} YOLO"
            green_label = "GREEN REMOVED" if radius <= 0 else f"GREEN r={radius} i={count}"
            sheet = side_by_side(preview, model_view, green, model_label, green_label)

            root = destination / name if sweep else destination
            mask_path = root / "masks" / relative.with_suffix(".png")
            green_path = root / "green_only" / relative
            model_path = root / "model_view" / relative
            sheet_path = root / "side_by_side" / relative
            for target in (mask_path, green_path, model_path, sheet_path):
                target.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(mask_path), mask)
            cv2.imwrite(str(green_path), green)
            cv2.imwrite(str(model_path), model_view)
            cv2.imwrite(str(sheet_path), sheet)

            cells.append((f"{name}  model  ratio={info['green_area_ratio']:.3f}", model_view))
            records.append(
                {
                    "image": relative.as_posix(),
                    "close": name,
                    "close_radius": radius,
                    "close_iterations": 0 if radius <= 0 else count,
                    "close_ksize": 0 if radius <= 0 else 2 * radius + 1,
                    "found": info["found"],
                    "green_area_px": info["green_area_px"],
                    "green_area_ratio": info["green_area_ratio"],
                    "mask": str(mask_path),
                    "green_only": str(green_path),
                    "model_view": str(model_path),
                    "side_by_side": str(sheet_path),
                    "source_path": str(path),
                    "yolo_gate": yolo_mode,
                    "yolo_kept_boxes": yolo_kept,
                    "yolo_ignored_boxes": yolo_ignored,
                }
            )

        if image_found:
            found += 1
        if sweep:
            compare_path = compare_dir / relative.with_suffix(".jpg")
            compare_path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(
                str(compare_path),
                contact_sheet(cells, min(4, len(cells))),
                [cv2.IMWRITE_JPEG_QUALITY, 90],
            )
        if scanned % 25 == 0:
            print(f"Scanned {scanned}; with green: {found}")

    fieldnames = [
        "image",
        "close",
        "close_radius",
        "close_iterations",
        "close_ksize",
        "found",
        "green_area_px",
        "green_area_ratio",
        "mask",
        "green_only",
        "model_view",
        "side_by_side",
        "source_path",
        "yolo_gate",
        "yolo_kept_boxes",
        "yolo_ignored_boxes",
    ]
    with (destination / "registry.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            row = dict(record)
            row["yolo_kept_boxes"] = json.dumps(record["yolo_kept_boxes"])
            row["yolo_ignored_boxes"] = json.dumps(record["yolo_ignored_boxes"])
            writer.writerow({k: row[k] for k in fieldnames})

    (destination / "registry.json").write_text(json.dumps(records, indent=2) + "\n")
    summary = {
        "source": str(source),
        "destination": str(destination),
        "images_scanned": scanned,
        "images_with_green": found,
        "thresholds": {
            "h_min": h_min,
            "h_max": h_max,
            "s_min": s_min,
            "v_min": v_min,
            "v_max": v_max,
            "open_ksize": open_ksize,
            "close_radii": radii,
            "close_iterations": iterations,
            "close_combos": [combo_name(r, n) for r, n in combos],
            "yolo_checkpoint": str(yolo_ckpt) if yolo_ckpt else None,
            "yolo_confidence": yolo_conf if yolo_model is not None else None,
            "kept_classes": kept_classes,
            "ignored_classes": ignored_classes,
        },
        "outputs": {
            "masks": str(destination / "masks") if not sweep else [str(destination / combo_name(r, n) / "masks") for r, n in combos],
            "compare": str(compare_dir) if sweep else None,
        },
        "note": (
            "Mask = green solder-mask pixels to drop in Dinomaly post-process. "
            "model_view = original with that mask zeroed (what the model should see). "
            "If a YOLO checkpoint is set, model_view is further limited to kept-class "
            "boxes (best box per class); ignored-class boxes are zeroed. No kept box "
            "falls back to the full image minus green, same as infer_yolo_gated. "
            "green_only = the removed green card. "
            "Open removes white specks. Close fills black holes in the binary mask "
            "(kernel=2r+1, your r and iterations). r=0 is the unclosed mask. "
            "If several r/iterations are given, compare/ is the model-view grid."
        ),
    }
    (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    if sweep:
        print(f"\nDone. Compare overlays: {compare_dir}")
        print("Pick an r, then rerun with that single radius and iteration count.")
    else:
        print(f"\nDone. Masks: {destination / 'masks'}")


if __name__ == "__main__":
    main()
