"""Post-processing of the anomaly map in an evaluation: the options, YOLO zones, the green mask, the gating, the score, the
metrics, the request. The YOLO model itself is replaced by a fake that returns the boxes a test wants."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image
from torchvision import transforms

from dataset_ops import yolo_zones
from dataset_ops.postprocess import PostProcess, ZoneOptions, aupro_to_fpr, gate_map, green_mask, score_from_map, to_map_space
from dataset_ops.yolo_zones import best_box_per_class, default_classes, roi_mask_original
from dinomaly_core import runner
from dinomaly_core.utils import compute_pro
from dinomaly_core.runner import metrics_from_gated_maps


def card(height=200, width=200):
    """A card with a green board part (with a solder ball on it) and a brown part."""
    rgb = np.full((height, width, 3), 30, np.uint8)
    rgb[20:80, 20:120] = (40, 160, 70)            # green board
    rgb[40:50, 60:70] = (200, 200, 200)           # a solder ball on it
    rgb[140:190, 130:190] = (150, 90, 60)         # brown, no green
    return rgb


def box(name, x1, y1, x2, y2, confidence=0.9):
    return {"class_id": 0, "class_name": name, "confidence": confidence, "xyxy": [float(x1), float(y1), float(x2), float(y2)]}


ZONES = ZoneOptions(model="m.pt", confidence=0.4, classes=("zone_b", "zone_a"), path="/x/m.pt", yolo_classes=("zone_b", "zone_a", "DataMatrix"))


# -- the options ---------------------------------------------------------------------------------------


def test_options_are_checked_and_empty_means_none():
    assert PostProcess.from_dict(None) is None and PostProcess.from_dict({}) is None
    assert PostProcess.from_dict({"zones": False, "green": False}) is None
    post = PostProcess.from_dict({"zones": {"model": "m.pt", "confidence": 0.5, "classes": ["zone_b"]}, "green": True,
                                  "closing_radius": 4, "closing_iterations": 3})
    assert post.zones == ZoneOptions(model="m.pt", confidence=0.5, classes=("zone_b",)) and post.green
    assert (post.closing_radius, post.closing_iterations) == (4, 3)
    green = PostProcess.from_dict({"green": True})
    assert (green.closing_radius, green.closing_iterations, green.zones) == (3, 2, None)      # the script's defaults
    assert PostProcess.from_dict({"zones": {"model": "m.pt"}}).zones.confidence == 0.4
    for bad in ({"green": True, "closing_radius": -1}, {"green": True, "closing_radius": 16}, {"green": True, "closing_radius": "3"},
                {"green": True, "closing_radius": True}, {"green": True, "closing_iterations": 0}, {"green": True, "closing_iterations": 6},
                "zones", ["zones"], {"zones": True}, {"zones": {}}, {"zones": {"model": ""}}, {"zones": {"model": 3}},
                {"zones": {"model": "m.pt", "confidence": 0}}, {"zones": {"model": "m.pt", "confidence": 1.5}},
                {"zones": {"model": "m.pt", "confidence": "x"}}, {"zones": {"model": "m.pt", "classes": []}},
                {"zones": {"model": "m.pt", "classes": [3]}}, {"zones": {"model": "m.pt", "classes": "zone_b"}}):
        with pytest.raises(ValueError):
            PostProcess.from_dict(bad)


def test_a_request_cannot_name_a_file_or_the_classes_the_platform_sets():
    asked = {"zones": {"model": "m.pt", "path": "/etc/passwd", "yolo_classes": ["x"]}}
    assert PostProcess.from_dict(asked).zones.path == "" and PostProcess.from_dict(asked).zones.yolo_classes == ()
    assert PostProcess.from_dict(asked, trusted=True).zones.path == "/etc/passwd"            # only the platform's own config file


def test_the_label_says_exactly_what_was_done():
    post = PostProcess(zones=ZONES, green=True, closing_radius=3, closing_iterations=2)
    assert post.as_dict()["label"] == ("only inside the zones found by m.pt (confidence 0.40; kept: zone_b, zone_a; ignored: DataMatrix)"
                                       " · green ignored (closing radius 3, 2 iterations)")
    assert PostProcess(green=True, closing_radius=0).as_dict()["label"] == "green ignored (no closing)"
    assert PostProcess(green=True, closing_radius=2, closing_iterations=1).as_dict()["label"] == "green ignored (closing radius 2, 1 iteration)"
    saved = post.as_dict()
    assert saved["zones"]["classes"] == ["zone_b", "zone_a"] and saved["zones"]["ignored_classes"] == ["DataMatrix"]
    assert PostProcess.from_dict(saved, trusted=True) == post                                  # what the worker reads back


def test_by_default_every_class_counts_but_the_data_matrix():
    assert default_classes(["zone_b", "zone_a", "DataMatrix"]) == ["zone_b", "zone_a"]
    assert default_classes(["board_zone"]) == ["board_zone"] and default_classes(["Data_Matrix"]) == ["Data_Matrix"]   # never none
    assert ZoneOptions("m.pt", yolo_classes=("a", "DataMatrix")).kept == ("a",)
    post = PostProcess(zones=ZoneOptions("m.pt")).with_model(Path("/x/m.pt"), ["zone_b", "DataMatrix"])
    assert post.zones.kept == ("zone_b",) and post.zones.ignored == ("DataMatrix",) and post.zones.path == "/x/m.pt"


# -- YOLO boxes ----------------------------------------------------------------------------------------


def test_the_detector_returns_every_box_above_the_confidence_best_first():
    class Boxes:
        xyxy = torch.tensor([[0, 0, 10, 10], [5, 5, 50, 50], [60, 60, 90, 90], [1, 1, 2, 2]], dtype=torch.float32)
        conf = torch.tensor([0.5, 0.9, 0.8, 0.2])
        cls = torch.tensor([0.0, 0.0, 1.0, 1.0])

        def __len__(self):
            return 4
    result = type("R", (), {"names": {0: "zone_b", 1: "zone_a"}, "boxes": Boxes()})()
    found = yolo_zones.boxes_above_confidence(result, 0.4)
    assert [(b["class_name"], round(b["confidence"], 2)) for b in found] == [("zone_b", 0.9), ("zone_b", 0.5), ("zone_a", 0.8)]
    assert yolo_zones.top_boxes_per_class(found) == best_box_per_class(result, 0.4)
    assert len(yolo_zones.top_boxes_per_class(found, {"zone_b": 2})) == 3


def test_only_the_best_box_of_each_class_above_the_confidence_is_used():
    class Boxes:
        xyxy = torch.tensor([[0, 0, 10, 10], [5, 5, 50, 50], [60, 60, 90, 90], [1, 1, 2, 2]], dtype=torch.float32)
        conf = torch.tensor([0.5, 0.9, 0.8, 0.2])
        cls = torch.tensor([0.0, 0.0, 1.0, 1.0])

        def __len__(self):
            return 4
    result = type("R", (), {"names": {0: "zone_b", 1: "zone_a"}, "boxes": Boxes()})()
    boxes = best_box_per_class(result, 0.4)
    assert [(b["class_name"], b["confidence"], b["xyxy"]) for b in boxes] == [("zone_b", pytest.approx(0.9), [5, 5, 50, 50]),
                                                                              ("zone_a", pytest.approx(0.8), [60, 60, 90, 90])]
    assert best_box_per_class(result, 0.95) == []                                  # nothing sure enough
    assert best_box_per_class(type("R", (), {"names": {0: "a"}, "boxes": None})(), 0.4) == []


def test_boxes_make_a_mask_in_the_original_pixels():
    mask = roi_mask_original(100, 200, [box("a", 10.2, 20.7, 40.1, 60.0)])
    assert mask.shape == (100, 200) and mask[20, 10] == 1 and mask[59, 40] == 1       # floor of the start, ceil of the end
    assert mask[19, 10] == 0 and mask[60, 10] == 0 and mask[20, 9] == 0 and mask[20, 41] == 0
    assert roi_mask_original(10, 10, [box("a", -5, -5, 500, 500)]).all()              # outside the image is cut
    assert roi_mask_original(10, 10, [box("a", 5, 5, 5, 8)]).sum() == 0               # empty box


# -- the masks -----------------------------------------------------------------------------------------


def test_green_is_found_and_closing_fills_small_holes():
    rgb = card()
    plain = green_mask(rgb, 0)
    assert plain[30, 30] == 1 and plain[150, 160] == 0 and plain[5, 5] == 0
    assert plain[45, 65] == 0                                           # the solder ball is not green
    holed = rgb.copy()
    holed[30:33, 90:93] = (0, 0, 0)                                     # a small hole in the green
    assert green_mask(holed, 0)[31, 91] == 0 and green_mask(holed, 3)[31, 91] == 1
    assert green_mask(rgb, 3).sum() >= plain.sum()
    thin = rgb.copy()
    thin[50:52, 20:120] = (30, 30, 30)                                  # a thin dark line across the green
    assert green_mask(thin, 0)[50, 100] == 0 and green_mask(thin, 1, 1)[50, 100] == 1      # closing with radius 1 bridges it


def script_mask_to_crop_space(mask_u8, image_size, crop_size):
    """The original infer_yolo_gated_with_closing.py (removed from the repository): mask_to_crop_space, verbatim."""
    gt_transform = transforms.Compose([transforms.Resize((image_size, image_size)), transforms.CenterCrop(crop_size), transforms.ToTensor()])
    tensor = gt_transform(Image.fromarray((mask_u8 * 255).astype(np.uint8), mode="L"))
    return (tensor.squeeze(0).numpy() > 0.5).astype(np.float32)


@pytest.mark.parametrize("shape,image_size,crop_size", [((300, 500), 448, 392), ((300, 500), 560, 560), ((251, 333), 518, 490),
                                                         ((700, 900), 336, 224), ((100, 100), 99, 14)])
def test_a_mask_goes_to_the_model_geometry_exactly_as_the_scripts_do(shape, image_size, crop_size):
    rng = np.random.default_rng(shape[0])
    mask = (rng.random(shape) > 0.7).astype(np.uint8)
    mask[40:90, 60:140] = 1
    assert np.array_equal(to_map_space(mask, image_size, crop_size), script_mask_to_crop_space(mask, image_size, crop_size))


def test_a_mask_in_the_model_geometry_has_the_maps_size():
    mask = np.zeros((100, 200), np.uint8); mask[:, :100] = 1            # left half
    cropped = to_map_space(mask, 40, 20, 20)                            # centre 20 of 40: columns 10..29 of 40 -> 10 are left
    assert cropped.shape == (20, 20) and cropped[:, :10].all() and not cropped[:, 10:].any()
    assert to_map_space(mask, 40, 40, 80).shape == (80, 80)             # the map is finer than the input


# -- gating and scoring --------------------------------------------------------------------------------


def test_gating_keeps_only_the_best_boxes_of_the_kept_classes():
    rgb, amap = card(), np.ones((200, 200), np.float32)
    boxes = [box("zone_b", 20, 20, 120, 80), box("zone_a", 130, 140, 190, 190)]
    gated, info = gate_map(amap, rgb, PostProcess(zones=ZONES), 200, 200, boxes)
    assert gated[50, 70] == 1 and gated[150, 160] == 1 and gated[100, 100] == 0 and gated[5, 5] == 0
    assert info == {"gate": "kept_classes", "green_ratio": 0.0, "zones_used": boxes}
    assert gated.shape == amap.shape and amap.min() == 1                        # the input map is not changed


def test_the_chosen_number_of_boxes_of_a_kept_class_count():
    amap = np.ones((200, 200), np.float32)
    tubes = [box("zone_b", 20, 20, 60, 60, 0.9), box("zone_b", 130, 140, 190, 190, 0.8), box("zone_b", 140, 20, 190, 60, 0.5)]
    one, info = gate_map(amap, card(), PostProcess(zones=ZONES), 200, 200, tubes)          # default: the best one only
    assert one[40, 40] == 1 and one[150, 160] == 0 and one[40, 160] == 0 and info["zones_used"] == tubes[:1]
    two_zones = ZoneOptions(**{**ZONES.__dict__, "boxes_per_class": (("ZONE_B", 2),)})    # matched without case
    two, info = gate_map(amap, card(), PostProcess(zones=two_zones), 200, 200, list(reversed(tubes)))
    assert two[40, 40] == 1 and two[150, 160] == 1 and two[40, 160] == 0                  # the two most confident
    assert [b["confidence"] for b in info["zones_used"]] == [0.9, 0.8]
    many = ZoneOptions(**{**ZONES.__dict__, "boxes_per_class": (("zone_b", 20),)})
    assert gate_map(amap, card(), PostProcess(zones=many), 200, 200, tubes)[0][40, 160] == 1   # more asked than found: all
    with_code = tubes + [box("DataMatrix", 100, 60, 120, 80, 0.9), box("DataMatrix", 0, 0, 10, 10, 0.7)]
    _, info = gate_map(amap, card(), PostProcess(zones=two_zones), 200, 200, with_code)
    assert [b["confidence"] for b in info["zones_used"] if b["class_name"] == "DataMatrix"] == [0.9]   # ignored: best one, as before


def test_the_boxes_per_class_option_is_checked_saved_and_read_back():
    asked = {"zones": {"model": "m.pt", "classes": ["zone_b", "zone_a"], "boxes_per_class": {"zone_b": 2, "zone_a": 1}}}
    zones = PostProcess.from_dict(asked).zones
    assert zones.boxes_per_class == (("zone_b", 2),) and zones.count("zone_b") == 2 and zones.count("zone_a") == 1
    post = PostProcess(zones=ZoneOptions(**{**ZONES.__dict__, "boxes_per_class": (("zone_b", 3),)}))
    saved = post.as_dict()
    assert saved["zones"]["boxes_per_class"] == {"zone_b": 3, "zone_a": 1}
    assert "kept: zone_b ×3, zone_a;" in saved["label"]
    assert PostProcess.from_dict(saved, trusted=True) == post
    assert PostProcess(zones=ZONES).as_dict()["zones"]["boxes_per_class"] == {"zone_b": 1, "zone_a": 1}   # old runs: 1 each
    for bad in ({"zone_b": 0}, {"zone_b": 21}, {"zone_b": 1.5}, {"zone_b": True}, {"zone_b": "2"}, {"": 2}, ["zone_b"],
                {"DataMatrix": 2}):
        with pytest.raises(ValueError):
            PostProcess.from_dict({"zones": {"model": "m.pt", "classes": ["zone_b"], "boxes_per_class": bad}})
    with pytest.raises(ValueError):                         # default classes: checked once the model's classes are known
        PostProcess.from_dict({"zones": {"model": "m.pt", "boxes_per_class": {"DataMatrix": 2}}}).with_model(
            Path("/x/m.pt"), ["zone_b", "DataMatrix"])


def test_an_ignored_class_is_zeroed_even_inside_a_kept_zone():
    amap = np.ones((200, 200), np.float32)
    boxes = [box("zone_b", 20, 20, 120, 80), box("DataMatrix", 100, 60, 120, 80)]
    gated, info = gate_map(amap, card(), PostProcess(zones=ZONES), 200, 200, boxes)
    assert gated[30, 30] == 1 and gated[70, 110] == 0 and gated[70, 90] == 1 and gated[150, 160] == 0
    assert info["gate"] == "kept_classes+zero_ignored"


def test_when_yolo_finds_no_kept_zone_the_whole_map_is_kept():
    amap = np.ones((200, 200), np.float32)
    for boxes in ([], [box("DataMatrix", 100, 60, 120, 80)]):
        gated, info = gate_map(amap, card(), PostProcess(zones=ZONES), 200, 200, boxes)
        assert gated[5, 5] == 1 and gated[30, 30] == 1 and info["gate"].startswith("fallback_full_heatmap")
    assert gated[70, 110] == 0                                                  # the ignored box is still zeroed


def test_green_is_zeroed_after_the_zones_and_reported():
    rgb, amap = card(), np.ones((200, 200), np.float32)
    boxes = [box("zone_b", 20, 20, 120, 80), box("zone_a", 130, 140, 190, 190)]
    gated, info = gate_map(amap, rgb, PostProcess(zones=ZONES, green=True, closing_radius=0), 200, 200, boxes)
    assert gated[30, 30] == 0 and gated[45, 65] == 1 and gated[150, 160] == 1 and gated[5, 5] == 0
    assert info["gate"] == "kept_classes+suppress_green" and 0.05 < info["green_ratio"] < 0.2
    only_green, green_info = gate_map(amap, rgb, PostProcess(green=True, closing_radius=0), 200, 200)
    assert only_green[100, 100] == 1 and only_green[30, 30] == 0 and green_info["gate"] == "suppress_green"
    assert gate_map(amap, rgb, PostProcess(green=True, closing_radius=0), 200, 200)[0].shape == (200, 200)


def test_the_map_may_be_finer_or_coarser_than_the_model_input():
    amap = np.ones((100, 100), np.float32)                                      # a 100x100 map for a 200 px input
    gated, _ = gate_map(amap, card(), PostProcess(zones=ZONES), 200, 200, [box("zone_b", 20, 20, 120, 80)])
    assert gated.shape == (100, 100) and gated[25, 35] == 1 and gated[75, 75] == 0


def test_the_score_is_the_top_one_percent_of_what_is_left():
    amap = np.zeros((100, 100), np.float32)
    amap[:10, :10] = np.arange(1, 101).reshape(10, 10)                  # 100 kept pixels, values 1..100
    assert score_from_map(amap) == 100.0                                # 1% of the 100 kept = the single best
    assert score_from_map(amap, 0.1) == pytest.approx(95.5)             # the top 10 of the kept, zeros not counted
    assert score_from_map(np.zeros((10, 10), np.float32)) == 0.0        # nothing left: the whole (zero) map


def test_metrics_follow_the_scores_and_maps():
    labels = np.array([0, 0, 0, 1, 1])
    scores = np.array([0.1, 0.2, 0.3, 0.9, 0.8])
    maps = np.zeros((5, 16, 16), np.float32); gts = np.zeros((5, 16, 16), bool)
    for i in (3, 4):
        gts[i, 4:8, 4:8] = True; maps[i, 4:8, 4:8] = 1.0
    metrics = metrics_from_gated_maps(scores, labels, maps, gts)
    assert metrics["Sample_AUROC"] == 1.0 and metrics["Sample_AP"] == 1.0 and metrics["Sample_F1"] == pytest.approx(1.0)
    assert metrics["Pixel_AUROC"] == 1.0 and metrics["Pixel_AP"] == 1.0 and 0.8 <= metrics["Optimal_Threshold_F1"] <= 0.9
    assert "Pixel_AUROC" not in metrics_from_gated_maps(scores, labels, None, None)
    flat = metrics_from_gated_maps(scores, np.zeros(5, int), None, None)
    assert flat["evaluation"] == "baseline_only" and "Sample_AUROC" not in flat


# -- AUPRO of a gated map ------------------------------------------------------------------------------


def synthetic_maps(seed=0):
    """Eight 64x64 images with a 6x6 defect inside a 12x12 zone (4% of the image). Like the real maps, the heat outside
    the zone is tiny (a tenth of the heat inside), so gating does not change what the map says, only what is zero."""
    rng = np.random.default_rng(seed)
    gts = np.zeros((8, 64, 64), bool)
    gts[:, 20:26, 20:26] = True
    zone = np.zeros((64, 64), np.float32)
    zone[17:29, 17:29] = 1
    maps = np.where(zone > 0, rng.uniform(0, 0.1, (8, 64, 64)), rng.uniform(0, 0.005, (8, 64, 64))).astype(np.float32)
    maps[gts] += rng.uniform(0.0, 0.2, gts.sum()).astype(np.float32)
    return gts, maps, maps * zone


def test_a_gated_map_scores_about_the_same_aupro_as_the_ungated_one_when_the_axis_is_fixed():
    gts, maps, gated = synthetic_maps()
    plain, fixed = aupro_to_fpr(gts, maps), aupro_to_fpr(gts, gated)
    assert abs(plain - fixed) < 0.05, (plain, fixed)
    # the standard function stretches the 0..4% false-positive range it can reach over 0..1: not comparable
    assert abs(compute_pro(gts, maps) - compute_pro(gts, gated)) > 0.05


def test_aupro_to_fpr_is_the_standard_aupro_for_an_ungated_map_within_a_little():
    gts, maps, _ = synthetic_maps(1)
    assert abs(aupro_to_fpr(gts, maps) - compute_pro(gts, maps)) < 0.06
    assert aupro_to_fpr(gts, np.zeros_like(maps)) == 0.0                      # nothing lights up: no overlap
    assert aupro_to_fpr(np.zeros_like(gts), maps) == 0.0                      # no defect region: nothing to overlap
    perfect = np.where(gts, 1.0, 0.0).astype(np.float32)
    assert aupro_to_fpr(gts, perfect) > 0.95


# -- YOLO models of a project --------------------------------------------------------------------------


@pytest.fixture()
def classes_read(monkeypatch):
    """Reading a model's classes loads it in another process: here it is a table, and the reads are counted."""
    from backend.app.services import yolo_models
    table, reads = {"zones.pt": ["zone_b", "zone_a", "DataMatrix"], "card.pt": ["board_zone"]}, []

    def read(path):
        reads.append(path.name)
        if path.name not in table:
            raise ValueError("unreadable")
        return list(table[path.name])
    monkeypatch.setattr(yolo_models, "read_classes", read)
    return reads


def test_a_projects_models_are_its_pt_files_with_their_classes(tmp_path, classes_read):
    from backend.app.services.yolo_models import YoloModels
    for name in ("zones.pt", "card.pt", "broken.pt", ".hidden.pt", "notes.txt"):
        (tmp_path / name).write_bytes(b"x" * 10)
    models = YoloModels(tmp_path)
    listing = models.listing()
    assert [(m["name"], m["classes"]) for m in listing] == [("broken.pt", None), ("card.pt", ["board_zone"]),
                                                            ("zones.pt", ["zone_b", "zone_a", "DataMatrix"])]
    assert YoloModels(tmp_path / "missing").listing() == []
    before = len(classes_read)
    models.listing()
    assert classes_read[before:] == ["broken.pt"]                                  # the readable ones come from their cache file
    (tmp_path / "zones.pt").write_bytes(b"y" * 20)                                 # the model changes: read again
    assert models.classes(tmp_path / "zones.pt") == ["zone_b", "zone_a", "DataMatrix"] and classes_read[-1] == "zones.pt"


def test_only_a_model_of_the_folder_can_be_chosen(tmp_path, classes_read):
    from backend.app.services.yolo_models import YoloModels
    (tmp_path / "zones.pt").write_bytes(b"x")
    (tmp_path.parent / "outside.pt").write_bytes(b"x")
    models = YoloModels(tmp_path)
    path, classes = models.resolve("zones.pt")
    assert path == (tmp_path / "zones.pt").resolve() and classes == ["zone_b", "zone_a", "DataMatrix"]
    for bad in ("../outside.pt", str(tmp_path.parent / "outside.pt"), "nope.pt", "", None, "zones.PT", "zones.pt/"):
        with pytest.raises(ValueError, match="Choose a YOLO model"):
            models.resolve(bad)


# -- the evaluation with a stub model and a fake detector -------------------------------------------------


def test_the_gated_evaluation_scores_what_is_left_and_records_what_was_done(tmp_path, monkeypatch):
    size = 16
    images = [tmp_path / f"{name}.png" for name in ("g0", "g1", "b0", "b1")]
    labels = np.array([0, 0, 1, 1])
    for path in images:
        Image.fromarray(card()).save(path)

    class Stub(torch.nn.Module):
        """Features whose cosine distance is 0 outside a 4x4 patch, and 1 inside it (bad images: a 'defect' in the zone)."""

        def forward(self, x):
            batch = x.shape[0]
            en, de = torch.ones(batch, 2, size, size), torch.ones(batch, 2, size, size)
            for index in range(batch):
                if float(x[index, 0, 0, 0]) > 0.5:
                    de[index, :, 3:7, 3:7] = torch.tensor([1.0, -1.0]).reshape(2, 1, 1)
            return [en], [de]

    class FakeDetector:
        def __init__(self, path, confidence, device):
            self.names = ["zone_b", "DataMatrix"]

        def detect(self, image_path):
            return [box("zone_b", 20, 20, 120, 80)] if not str(image_path).endswith("g1.png") else []

    monkeypatch.setattr(yolo_zones, "ZoneDetector", FakeDetector)
    batch = (torch.stack([torch.full((3, size, size), float(label)) for label in labels]), torch.zeros(4, 1, size, size),
             torch.tensor(labels), [str(path) for path in images])
    post = PostProcess(zones=ZoneOptions("m.pt", 0.4, ("zone_b",), "/x/m.pt", ("zone_b", "DataMatrix")), green=False)
    log = []
    metrics = runner._evaluate_gated(Stub(), [batch], images, labels, post, torch.device("cpu"), 200, 200, False,
                                     {"test_samples": 4}, tmp_path / "out", log.append)
    assert metrics["postprocess"]["zones"]["model"] == "m.pt" and metrics["postprocess_summary"] == {
        "images": 4, "zones_found": 3, "no_zone_full_map": 1, "ignored_zeroed": 0, "green_zeroed": None}
    rows = list(csv.DictReader((tmp_path / "out/gated_scores.csv").open()))
    assert [row["Image"] for row in rows] == ["g0.png", "g1.png", "b0.png", "b1.png"]
    assert [row["Gate"] for row in rows] == ["kept_classes", "fallback_full_heatmap", "kept_classes", "kept_classes"]
    assert json.loads(rows[0]["YOLO_Boxes"])[0]["class"] == "zone_b" and json.loads(rows[1]["YOLO_Boxes"]) == []
    assert (tmp_path / "out/metrics.json").is_file() and (tmp_path / "out/individual_scores.csv").is_file()
    assert any("YOLO model: m.pt" in line for line in log) and any("Post-processing:" in line for line in log)
    scores = [float(row["Score"]) for row in rows]
    assert scores[2] > scores[0] and scores[3] > scores[1]                          # the bad ones score higher


# -- the request ---------------------------------------------------------------------------------------


@pytest.fixture()
def evaluating(client, admin, data_root, classes_read):
    from conftest import create_project, make_checkpoint, make_ready_dataset
    project = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project"
    make_checkpoint(root / "checkpoints/m.pth", {"backbone": "dinov2reg_vit_small_14"})
    make_ready_dataset(root / "datasets", "DS")
    (root / "yolo_models").mkdir(exist_ok=True)
    (root / "yolo_models/zones.pt").write_bytes(b"model")
    return {"id": project["id"], "root": root, "dataset": str(root / "datasets/DS")}


def start(client, evaluating, **extra):
    return client.post("/api/evaluate", json={"project_id": evaluating["id"], "checkpoint": "m.pth",
                                              "dataset_path": evaluating["dataset"], **extra})


def config_of(response):
    return json.loads((Path(response.json()["job"]["output_dir"]) / "config.json").read_text())


def test_the_project_lists_its_yolo_models_for_the_form(client, evaluating):
    body = client.get("/api/yolo-models", params={"project_id": evaluating["id"]}).json()
    assert [(m["name"], m["classes"]) for m in body["models"]] == [("zones.pt", ["zone_b", "zone_a", "DataMatrix"])]


def test_a_new_project_has_a_yolo_models_folder(client, admin):
    from conftest import create_project
    project = create_project(admin, "Another", "poc")
    assert client.get("/api/yolo-models", params={"project_id": project["id"]}).json() == {"models": []}


def test_the_chosen_post_processing_is_recorded_for_the_worker(client, evaluating):
    response = start(client, evaluating, postprocess={"zones": {"model": "zones.pt", "confidence": 0.5, "classes": ["zone_b"]},
                                                      "green": True, "closing_radius": 4, "closing_iterations": 3})
    assert response.status_code == 200, response.text
    saved = config_of(response)["postprocess"]
    assert saved["zones"] == {"model": "zones.pt", "confidence": 0.5, "classes": ["zone_b"], "boxes_per_class": {"zone_b": 1},
                              "ignored_classes": ["zone_a", "DataMatrix"],
                              "yolo_classes": ["zone_b", "zone_a", "DataMatrix"], "path": str((evaluating["root"] / "yolo_models/zones.pt").resolve())}
    assert (saved["green"], saved["closing_radius"], saved["closing_iterations"]) == (True, 4, 3)
    assert "zones.pt" in saved["label"] and "closing radius 4, 3 iterations" in saved["label"]


def test_the_default_classes_are_settled_when_the_run_starts(client, evaluating):
    saved = config_of(start(client, evaluating, postprocess={"zones": {"model": "zones.pt"}}))["postprocess"]
    assert saved["zones"]["classes"] == ["zone_b", "zone_a"] and saved["zones"]["ignored_classes"] == ["DataMatrix"]
    assert saved["zones"]["confidence"] == 0.4 and saved["green"] is False


def test_a_class_is_matched_without_regard_to_case(client, evaluating):
    saved = config_of(start(client, evaluating, postprocess={"zones": {"model": "zones.pt", "classes": ["DATAMATRIX", "ZONE_B"]}}))
    assert saved["postprocess"]["zones"]["classes"] == ["DataMatrix", "zone_b"]


def test_a_request_cannot_choose_a_file_outside_the_project(client, evaluating):
    outside = evaluating["root"].parent / "elsewhere.pt"
    outside.write_bytes(b"x")
    for model in (str(outside), "../elsewhere.pt", "missing.pt"):
        refused = start(client, evaluating, postprocess={"zones": {"model": model}})
        assert refused.status_code == 400 and "Choose a YOLO model of this project" in refused.json()["error"], model
    sneaky = config_of(start(client, evaluating, postprocess={"zones": {"model": "zones.pt", "path": str(outside)}}))
    assert sneaky["postprocess"]["zones"]["path"].endswith("yolo_models/zones.pt")


def test_without_post_processing_nothing_changes(client, evaluating):
    for body in ({}, {"postprocess": None}, {"postprocess": {"zones": False, "green": False}}):
        response = start(client, evaluating, **body)
        assert response.status_code == 200, response.text
        assert "postprocess" not in config_of(response)
        client.post("/api/evaluation/stop", json={})


@pytest.mark.parametrize("bad", [{"green": True, "closing_radius": 99}, {"green": True, "closing_iterations": 9}, "zones",
                                 {"zones": True}, {"zones": {"model": "zones.pt", "classes": []}},
                                 {"zones": {"model": "zones.pt", "classes": ["nope"]}}, {"zones": {"model": "zones.pt", "confidence": 2}},
                                 {"zones": {"model": "broken.pt"}}])
def test_invalid_options_are_refused(client, evaluating, bad):
    (evaluating["root"] / "yolo_models/broken.pt").write_bytes(b"x")
    response = start(client, evaluating, postprocess=bad)
    assert response.status_code == 400
    assert not (evaluating["root"] / "checkpoints/evaluations").exists()


def test_an_unknown_class_says_what_the_model_detects(client, evaluating):
    refused = start(client, evaluating, postprocess={"zones": {"model": "zones.pt", "classes": ["3Tubes"]}})
    assert refused.status_code == 400 and "no class 3Tubes" in refused.json()["error"] and "zone_b, zone_a, DataMatrix" in refused.json()["error"]


def test_a_converted_dataset_cannot_be_post_processed(client, evaluating):
    (Path(evaluating["dataset"]) / "hs_conversion_summary.json").write_text("{}")
    refused = start(client, evaluating, postprocess={"zones": {"model": "zones.pt"}})
    assert refused.status_code == 400 and "plain RGB" in refused.json()["error"]
    assert start(client, evaluating).status_code == 200                      # a plain evaluation of it still works


def test_the_yolo_model_adds_to_what_an_evaluation_needs(client, evaluating):
    plain = client.get("/api/evaluation/readiness", params={"project_id": evaluating["id"], "checkpoint": "m.pth"}).json()
    with_yolo = client.get("/api/evaluation/readiness", params={"project_id": evaluating["id"], "checkpoint": "m.pth", "zones": "1"}).json()
    from backend.app.services.gpu_service import YOLO_EVALUATION_MIB
    assert with_yolo["need_mib"] == plain["need_mib"] + YOLO_EVALUATION_MIB
