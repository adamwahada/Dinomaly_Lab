"""HSV conversion for inspection or HSV training.

    python -m dataset_ops.conversion.hsv

Images are stored with H->R, S->G, V->B so the RGB training pipeline loads them.
"""

from __future__ import annotations

from PIL import Image

from dataset_ops.conversion.common import Conversion, run_command


def rgb_to_hsv_image(image: Image.Image) -> Image.Image:
    """Return HSV channels packed as an RGB-mode image for disk / ImageNet loaders."""
    return Image.merge("RGB", image.convert("RGB").convert("HSV").split())


CONVERSION = Conversion(
    suffix="hsv",
    transform=rgb_to_hsv_image,
    title="Dinomaly HSV conversion",
    copied_names=frozenset({"source_audit.json", "hsv_conversion_summary.json"}),
    summary_fields={
        "hsv_storage": (
            "HSV channels packed into an RGB-mode file "
            "(H→channel0/R, S→channel1/G, V→channel2/B)"
        ),
    },
    note="Open preview/ to compare RGB vs HSV. Train on _hsv with input_mode=rgb if useful.",
)


def main() -> None:
    run_command(CONVERSION, (
        "Accepts an MVTec dataset or any image folder (e.g. anomalie/).",
        "Creates {name}_hsv next to the source path.",
    ))


if __name__ == "__main__":
    main()
