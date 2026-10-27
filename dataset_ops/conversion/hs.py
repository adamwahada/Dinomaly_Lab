"""HS conversion: Hue + Saturation with Value fixed, dropping brightness.

    python -m dataset_ops.conversion.hs

Brightness cues such as specular highlights lose their intensity. Images are
stored as H->R, S->G, constant V->B so the RGB training pipeline loads them.
"""

from __future__ import annotations

from PIL import Image

from dataset_ops.conversion.common import Conversion, run_command

CONSTANT_V = 255


def rgb_to_hs_image(image: Image.Image, constant_v: int = CONSTANT_V) -> Image.Image:
    """Return H+S with fixed V, packed as an RGB-mode image."""
    rgb = image.convert("RGB")
    hue, saturation, _value = rgb.convert("HSV").split()
    fixed_v = Image.new("L", rgb.size, max(0, min(255, int(constant_v))))
    return Image.merge("RGB", (hue, saturation, fixed_v))


CONVERSION = Conversion(
    suffix="hs",
    transform=rgb_to_hs_image,
    title="Dinomaly HS conversion (Hue + Saturation, Value fixed)",
    copied_names=frozenset({"source_audit.json", "hsv_conversion_summary.json", "hs_conversion_summary.json"}),
    summary_fields={
        "constant_v": CONSTANT_V,
        "hs_storage": (
            "H→channel0/R, S→channel1/G, V fixed→channel2/B "
            f"(V={CONSTANT_V} so brightness / reflet intensity is removed)"
        ),
    },
    note="Open preview/ to compare RGB vs HS. Compare with *_hsv to see the effect of dropping Value.",
    extra_lines=(f"Value channel fixed to: {CONSTANT_V}",),
)


def main() -> None:
    run_command(CONVERSION, (
        "Accepts an MVTec dataset or any image folder (e.g. anomalie/).",
        "Creates {name}_hs next to the source path.",
    ))


if __name__ == "__main__":
    main()
