"""Hue conversion: only the hue of each pixel is kept, shown at full saturation and brightness.

    python -m dataset_ops.conversion.hue

Every pixel keeps its colour (its H) but loses how pale or dark it is (S and V are set to 255), so shadows, glare and
brightness differences disappear. The result is a normal colour picture, saved as such, so the RGB training pipeline loads
it; it is the transform of the "hue (H, S=255, V=255)" datasets (OpenCV's hue, 0-179).
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from dataset_ops.conversion.common import Conversion, run_command

CONSTANT_S = 255
CONSTANT_V = 255


def rgb_to_hue_image(image: Image.Image) -> Image.Image:
    """Return the hue of `image` as a full-saturation, full-brightness RGB picture."""
    hsv = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2HSV)
    hue = hsv[:, :, 0]
    pure = cv2.merge([hue, np.full_like(hue, CONSTANT_S), np.full_like(hue, CONSTANT_V)])
    return Image.fromarray(cv2.cvtColor(pure, cv2.COLOR_HSV2RGB), mode="RGB")


CONVERSION = Conversion(
    suffix="hue",
    transform=rgb_to_hue_image,
    title="Dinomaly hue conversion (Hue only, Saturation and Value fixed)",
    copied_names=frozenset({"source_audit.json", "hsv_conversion_summary.json", "hs_conversion_summary.json",
                            "hue_conversion_summary.json"}),
    summary_fields={
        "constant_s": CONSTANT_S,
        "constant_v": CONSTANT_V,
        "hue_storage": (
            f"H kept (OpenCV scale, 0-179), S={CONSTANT_S} and V={CONSTANT_V} fixed, stored as the RGB picture "
            "of that colour (so shadows, glare and brightness are removed)"
        ),
    },
    note="Open preview/ to compare RGB vs hue. Train on _hue with input_mode=rgb.",
    extra_lines=(f"Saturation and value fixed to: {CONSTANT_S}, {CONSTANT_V}",),
)


def main() -> None:
    run_command(CONVERSION, (
        "Accepts an MVTec dataset or any image folder (e.g. anomalie/).",
        "Creates {name}_hue next to the source path.",
    ))


if __name__ == "__main__":
    main()
