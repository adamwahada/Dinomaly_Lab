"""The colour conversions a dataset can be given, by the short names the platform uses."""

from __future__ import annotations

from dataset_ops.conversion import hs, hsv, hue, lab_a
from dataset_ops.conversion.common import Conversion

MODES: dict[str, Conversion] = {"hsv": hsv.CONVERSION, "hs": hs.CONVERSION, "lab_a": lab_a.CONVERSION, "hue": hue.CONVERSION}
