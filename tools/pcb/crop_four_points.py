"""Select four image corners and save a lossless perspective crop."""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np


WINDOW_NAME = "Four-point crop"


def order_points(points: np.ndarray) -> np.ndarray:
    """Return points in top-left, top-right, bottom-right, bottom-left order."""
    sums = points.sum(axis=1)
    differences = np.diff(points, axis=1).ravel()
    return np.array(
        [
            points[np.argmin(sums)],
            points[np.argmin(differences)],
            points[np.argmax(sums)],
            points[np.argmax(differences)],
        ],
        dtype=np.float32,
    )


def output_size(points: np.ndarray) -> tuple[int, int]:
    top_width = np.linalg.norm(points[1] - points[0])
    bottom_width = np.linalg.norm(points[2] - points[3])
    left_height = np.linalg.norm(points[3] - points[0])
    right_height = np.linalg.norm(points[2] - points[1])
    return max(1, round(max(top_width, bottom_width))), max(1, round(max(left_height, right_height)))


def select_points(image: np.ndarray) -> list[tuple[int, int]] | None:
    height, width = image.shape[:2]
    max_display_width, max_display_height = 1600, 1000
    scale = min(max_display_width / width, max_display_height / height, 1.0)
    display = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    points: list[tuple[int, int]] = []

    def on_mouse(event, x, y, _flags, _data):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 4:
            points.append((round(x / scale), round(y / scale)))

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(WINDOW_NAME, on_mouse)
    while True:
        frame = display.copy()
        for index, (x, y) in enumerate(points):
            dx, dy = round(x * scale), round(y * scale)
            cv2.circle(frame, (dx, dy), 7, (0, 0, 255), -1)
            cv2.putText(frame, str(index + 1), (dx + 12, dy - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        if len(points) >= 2:
            line = np.array([(round(x * scale), round(y * scale)) for x, y in points], dtype=np.int32)
            cv2.polylines(frame, [line], len(points) == 4, (0, 255, 0), 2)
        cv2.imshow(WINDOW_NAME, frame)
        key = cv2.waitKey(30) & 0xFF
        if key == 27:
            cv2.destroyAllWindows()
            return None
        if key == ord("r"):
            points.clear()
        if key in (10, 13) and len(points) == 4:
            cv2.destroyAllWindows()
            return points


def crop_image(source: Path, destination: Path) -> None:
    image = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"Cannot read image: {source}")
    points = select_points(image)
    if points is None:
        print("Cancelled; no output was written.")
        return
    corners = order_points(np.asarray(points, dtype=np.float32))
    width, height = output_size(corners)
    target = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(corners, target)
    cropped = cv2.warpPerspective(image, matrix, (width, height), flags=cv2.INTER_LANCZOS4)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(destination), cropped, [cv2.IMWRITE_PNG_COMPRESSION, 0]):
        raise OSError(f"Could not write output: {destination}")
    print(f"Saved lossless PNG: {destination}")
    print(f"Output size: {width} x {height}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Select four corners and save a lossless perspective crop.")
    parser.add_argument("image", nargs="?", help="Input image path; prompted when omitted")
    parser.add_argument("-o", "--output", help="Output path; prompted when omitted")
    args = parser.parse_args()
    source_text = args.image or input("Input image path: ").strip()
    source = Path(source_text).expanduser().resolve()
    if not source.is_file():
        parser.error(f"Image does not exist: {source}")
    output_text = args.output
    if output_text is None:
        output_text = input(f"Output image path [{source.with_name(f'{source.stem}_crop.png')}]: ").strip()
    destination = Path(output_text).expanduser().resolve() if output_text else source.with_name(f"{source.stem}_crop.png")
    print("Click four corners in any order. Press Enter to save, r to reset, or Esc to cancel.")
    crop_image(source, destination)


if __name__ == "__main__":
    main()