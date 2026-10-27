"""Lab A conversion: the Lab a* channel only, luminance dropped.

    python -m dataset_ops.conversion.lab_a

Uses the same fixed-scale transform as training with input_mode=lab_a.
"""

from __future__ import annotations

from PIL import Image

from dataset_ops.conversion.common import Conversion, run_command


def rgb_to_lab_a_image(image: Image.Image) -> Image.Image:
    """Return Lab-A as a 3-channel RGB-mode image (fixed global scale, matches train)."""
    from dinomaly_core.runner import rgb_to_lab_a_pil

    return rgb_to_lab_a_pil(image)


CONVERSION = Conversion(
    suffix="lab_a",
    transform=rgb_to_lab_a_image,
    title="Dinomaly Lab-A conversion (Lab A channel only, luminance dropped)",
    copied_names=frozenset({
        "source_audit.json", "hsv_conversion_summary.json",
        "hs_conversion_summary.json", "lab_a_conversion_summary.json",
    }),
    summary_fields={
        "lab_a_storage": (
            "Lab A channel, fixed scale a* in [-128, 127] → 0–255, repeated as RGB "
            "(A→R/G/B). Matches Dinomaly input_mode=lab_a (no luminance L)."
        ),
    },
    note=(
        "Open preview/ to compare RGB vs Lab-A. Prefer training on the original "
        "RGB dataset with input_mode=lab_a (on-the-fly convert after resize)."
    ),
    skip_converted_leftovers=True,
)


def main() -> None:
    run_command(CONVERSION, (
        "Accepts an MVTec dataset or any image folder (e.g. anomalie/).",
        "Creates {name}_lab_a next to the source path.",
    ))


if __name__ == "__main__":
    main()
