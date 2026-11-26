"""How much GPU memory a training run needs, from measurements.

`TRAINING_PEAK_MIB[backbone][crop size][batch size]` is the peak memory (MiB, the process as nvidia-smi shows it) of the
platform's own training step (its model, loss and optimizer) measured on this server's Tesla V100-16GB, one fresh process
per setting as a real run is (a real run of ViT-base at 560 px, batch 8 used 11,786 MiB, the table says 11,786; the same at
batch 16 does not fit). Settings that ran out of memory are not listed. Regenerate it with
`backend/cli/measure_training_memory.py` after changing the GPU, the model or the training step.

Between measured points the estimate is interpolated, linearly in the batch size and in the number of image patches;
beyond the measured range it continues with the last slope, made steeper. The memory allocator makes real peaks a little
jumpy (settings that were not measured came out up to 9% above the interpolation), so the margin added on top depends on
how well the setting is known: small when it was measured exactly, larger between measured points, largest beyond them.
"""

from __future__ import annotations

TRAINING_PEAK_MIB: dict[str, dict[int, dict[int, int]]] = {
    "dinov2reg_vit_small_14": {
        224: {1: 836, 2: 942, 4: 1092, 8: 1514, 16: 2230, 32: 3672},
        336: {1: 946, 2: 1146, 4: 1560, 8: 2554, 16: 3968, 32: 6910},
        392: {1: 974, 2: 1362, 4: 1904, 8: 3110, 16: 5136, 32: 9380},
        448: {1: 1098, 2: 1524, 4: 2264, 8: 3760, 16: 6866, 32: 12650},
        518: {1: 1220, 2: 1804, 4: 2648, 8: 4904, 16: 8934, 32: 14922},
        560: {1: 1342, 2: 1954, 4: 3360, 8: 5670, 16: 10452},
        644: {1: 1642, 2: 2354, 4: 4168, 8: 7532, 16: 14524},
    },
    "dinov2reg_vit_base_14": {
        224: {1: 1958, 2: 2018, 4: 2494, 8: 3210, 16: 4842, 32: 7178},
        336: {1: 2026, 2: 2610, 4: 3466, 8: 4990, 16: 7862, 32: 14028},
        392: {1: 2308, 2: 2934, 4: 3974, 8: 6154, 16: 10696},
        448: {1: 2508, 2: 3398, 4: 4656, 8: 7826, 16: 13018},
        518: {1: 2790, 2: 3828, 4: 6024, 8: 10020, 16: 15592},
        560: {1: 2968, 2: 4334, 4: 6442, 8: 11786},
        644: {1: 3452, 2: 5022, 4: 7946, 8: 14888},
    },
    "dinov2reg_vit_large_14": {
        224: {1: 3400, 2: 3680, 4: 4276, 8: 5236, 16: 7236},
        336: {1: 3722, 2: 4330, 4: 5430, 8: 7668},
        392: {1: 3942, 2: 4810, 4: 6274, 8: 9292},
        448: {1: 4288, 2: 5350, 4: 7306, 8: 10788},
        518: {1: 4694, 2: 6154, 4: 8616},
        560: {1: 4914, 2: 6726, 4: 9554},
    },
    "dinov3_vit_base_16": {
        224: {1: 1890, 2: 1958, 4: 2304, 8: 2858, 16: 3948, 32: 6044},
        336: {1: 1956, 2: 2394, 4: 3050, 8: 4322, 16: 6418, 32: 11086},
        392: {1: 2018, 2: 2586, 4: 3456, 8: 5066, 16: 7664, 32: 13596},
        448: {1: 2258, 2: 2836, 4: 3888, 8: 5924, 16: 10044},
        518: {1: 2432, 2: 3224, 4: 4808, 8: 7066, 16: 12682},
        560: {1: 2534, 2: 3484, 4: 5102, 8: 8260, 16: 14628},
        644: {1: 2760, 2: 3930, 4: 5990, 8: 10162},
    },
}

# On top of the peak. A real run reproduced its exact measurement to within 2 MiB; between measured points real peaks
# were up to 9% above the interpolation (checked on settings that were not measured), beyond them less is known.
MARGIN_RATIO = {"measured": 0.04, "interpolated": 0.12, "extrapolated": 0.20}
MARGIN_MIB = 200
EXTRAPOLATION_STEEPER = {"batch": 1.25, "crop": 1.3}   # beyond the measured range the cost per step keeps growing


def _along(points: list[tuple[float, float]], x: float, steeper: float) -> float:
    """Linear interpolation on measured (x, memory) points; below the first point its value; beyond the last, its slope x steeper."""
    points = sorted(points)
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    (x0, y0), (x1, y1) = (points[-2], points[-1]) if len(points) > 1 else ((0.0, 0.0), points[-1])
    return y1 + (y1 - y0) / (x1 - x0) * steeper * (x - x1)


def measured_peak_mib(backbone: str, crop_size: int, batch_size: int, patch: int) -> float:
    """The peak for a backbone in the table (see `estimate_mib`)."""
    by_crop = TRAINING_PEAK_MIB[backbone]
    per_crop = [((crop / patch) ** 2, _along([(float(b), float(m)) for b, m in points.items()], float(batch_size),
                                              EXTRAPOLATION_STEEPER["batch"])) for crop, points in by_crop.items()]
    return _along(per_crop, (crop_size / patch) ** 2, EXTRAPOLATION_STEEPER["crop"])


def knowledge(backbone: str, crop_size: int, batch_size: int) -> str:
    """"measured" (this exact setting is in the table), "interpolated" (between measured crop sizes and batch sizes) or
    "extrapolated" (beyond what was measured)."""
    by_crop = TRAINING_PEAK_MIB[backbone]
    if batch_size in by_crop.get(crop_size, {}):
        return "measured"
    crops = sorted(by_crop)
    below = [c for c in crops if c <= crop_size]
    above = [c for c in crops if c >= crop_size]
    if not below or not above:
        return "extrapolated" if crop_size > crops[-1] else "interpolated"   # smaller than any measured: the smallest is an upper bound
    neighbours = {below[-1], above[0]}
    return "interpolated" if batch_size <= min(max(by_crop[c]) for c in neighbours) else "extrapolated"


def estimate_mib(backbone: str, crop_size: int, batch_size: int, patch: int) -> int:
    peak = measured_peak_mib(backbone, crop_size, batch_size, patch)
    return int(peak * (1 + MARGIN_RATIO[knowledge(backbone, crop_size, batch_size)])) + MARGIN_MIB
