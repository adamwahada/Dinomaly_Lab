"""The visualisation functions: the map lands on the right pixels of the photo, and the box rule picks the reddest zone
that is big enough."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from dinomaly_core import visualization as viz
from dinomaly_core.runner import MultiCategoryTestDataset


MARGIN = 2 * 4 + 3      # the script's dilation (a 9x9 kernel, twice) grows a zone by 8 px each side; a few more for the resampling


def wraps(box, obj, margin=MARGIN):
    """The box contains the object and sticks out of it by no more than the margin on any side."""
    return (box[0] <= obj[0] + 2 and box[1] <= obj[1] + 2 and box[2] >= obj[2] - 2 and box[3] >= obj[3] - 2
            and obj[0] - box[0] <= margin and obj[1] - box[1] <= margin and box[2] - obj[2] <= margin and box[3] - obj[3] <= margin)


def box_iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def what_the_model_sees(object_box, width, height, image_size, crop_size):
    """The map of a model that lights up exactly the object, in the model's own space: the photo resized to a square
    (the aspect ratio is not kept) and centre-cropped."""
    photo = np.zeros((height, width), np.float32)
    x1, y1, x2, y2 = object_box
    photo[y1:y2, x1:x2] = 1.0
    square = cv2.resize(photo, (image_size, image_size), interpolation=cv2.INTER_LINEAR)
    margin = (image_size - crop_size) // 2
    return square[margin:margin + crop_size, margin:margin + crop_size]


@pytest.mark.parametrize("width,height,image_size,crop_size", [
    (447, 157, 448, 392), (447, 157, 560, 560), (1000, 600, 448, 392), (300, 300, 224, 224), (800, 200, 560, 448)])
def test_a_box_lands_on_the_object_whatever_the_photo_shape_and_the_crop(width, height, image_size, crop_size):
    obj = (int(width * 0.55), int(height * 0.30), int(width * 0.70), int(height * 0.55))
    crop_map = what_the_model_sees(obj, width, height, image_size, crop_size)
    placed, inside = viz.place_in_original(viz.normalised_u8(crop_map), image_size, crop_size, width, height)
    box = viz.hottest_box(placed, inside)
    # around the object (the hot pixels are dilated), never shifted
    assert wraps(box, obj), (box, obj)
    centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    assert abs(centre[0] - (obj[0] + obj[2]) / 2) <= 0.03 * width and abs(centre[1] - (obj[1] + obj[3]) / 2) <= 0.03 * height


def test_the_map_covers_exactly_the_crop_of_the_photo():
    placed, inside = viz.place_in_original(np.full((28, 28), 200, np.uint8), image_size=56, crop_size=28, width=200, height=100)
    ys, xs = np.nonzero(inside)
    # margin 14 of 56: the crop spans a quarter to three quarters of the photo, in both directions
    assert abs(xs.min() - 50) <= 1 and abs(xs.max() + 1 - 150) <= 1 and abs(ys.min() - 25) <= 1 and abs(ys.max() + 1 - 75) <= 1
    assert placed[:, :45].max() == 0 and placed[:, 155:].max() == 0 and placed[:20].max() == 0   # clear of the crop: no heat
    assert placed[30:70, 60:140].min() >= 199                                                   # inside it: the map


def test_the_reddest_zone_wins_not_the_biggest():
    placed = np.zeros((200, 400), np.uint8)
    placed[100:160, 250:330] = 215          # a large zone, a little less hot
    placed[40:100, 50:110] = 255            # the reddest
    box = viz.hottest_box(placed, np.full_like(placed, 255))
    assert wraps(box, (50, 40, 110, 100)) and box[0] < 150


def test_a_lower_heat_level_is_used_when_the_hottest_pixels_do_not_make_a_zone_big_enough(monkeypatch):
    monkeypatch.setattr(viz, "MIN_AREA_RATIO", 0.2)                # a box must cover a fifth of the photo
    placed = np.zeros((100, 100), np.uint8)
    placed[10:20, 10:20] = 255                                      # hot but small
    placed[40:90, 40:90] = 140                                      # big enough only at a lower level
    box = viz.hottest_box(placed, np.full_like(placed, 255))
    assert wraps(box, (40, 40, 90, 90))


def test_heat_outside_the_crop_is_ignored_and_a_flat_map_still_gives_a_valid_box():
    placed = np.zeros((100, 200), np.uint8)
    mask = np.zeros_like(placed)
    mask[:, 50:150] = 255
    placed[10:40, 0:30] = 255                                       # hot, but the model never saw this part
    placed[60:90, 100:130] = 200
    box = viz.hottest_box(placed, mask)
    assert box[0] >= 90 and box[2] <= 140
    flat = viz.hottest_box(np.zeros((100, 200), np.uint8), np.full((100, 200), 255, np.uint8))
    assert 0 <= flat[0] < flat[2] <= 200 and 0 <= flat[1] < flat[3] <= 100


def test_the_overlay_changes_only_what_the_model_looked_at():
    original = np.full((60, 120, 3), 90, np.uint8)
    placed = np.full((60, 120), 255, np.uint8)
    mask = np.zeros((60, 120), np.uint8)
    mask[:, 30:90] = 255
    out = viz.heatmap_overlay(original, placed, mask)
    assert (out[:, :30] == 90).all() and (out[:, 90:] == 90).all() and (out[:, 30:90] != 90).any()


def test_a_box_is_drawn_red_with_no_text_unless_asked_and_a_label_stays_inside_the_picture():
    image = np.zeros((100, 200, 3), np.uint8)
    for box in [(40, 30, 120, 80), (0, 0, 60, 40), (150, 70, 200, 100)]:        # also at the edges
        plain = viz.draw_box(image, box)
        labelled = viz.draw_box(image, box, "ANOMALY")
        assert plain.shape == image.shape and (plain[..., 2] == 255).any() and (plain[..., :2] == 0).all()
        assert labelled.shape == image.shape and (labelled != plain).any()          # the text is only there when asked
        # without a label only the rectangle outline is drawn: nothing in the middle of the box is touched
        assert (plain[box[1] + 8:box[3] - 8, box[0] + 8:box[2] - 8] == 0).all() or box[2] - box[0] < 20
    assert (image == 0).all()                                                    # the input is not changed


def test_the_threshold_of_each_category_is_its_own_unless_one_is_given():
    labels = np.array([0, 0, 1, 1, 0, 0, 1, 1])
    scores = np.array([0.1, 0.2, 0.8, 0.9, 0.5, 0.6, 1.5, 1.9])
    categories = ["a"] * 4 + ["b"] * 4
    chosen = viz.thresholds_per_category(labels, scores, categories, None, None)
    assert 0.2 < chosen["a"][0] <= 0.8 and 0.6 < chosen["b"][0] <= 1.5                       # each separates its own images
    assert chosen["a"][1] == "best F1 over this category's test images"
    given = viz.thresholds_per_category(labels, scores, categories, None, {"b": 1.0})
    assert given["b"] == (1.0, "set for this category") and given["a"][1].startswith("best F1")
    everywhere = viz.thresholds_per_category(labels, scores, categories, 0.7, {"b": 1.0})
    assert everywhere["a"] == (0.7, "set for this visualisation") and everywhere["b"] == (1.0, "set for this category")
    flat = viz.thresholds_per_category(labels, scores, [None] * 8, None, None)
    assert list(flat) == [None] and flat[None][1] == "best F1 over the test images"
    only_good = viz.thresholds_per_category(np.zeros(4, int), np.array([1., 2., 3., 4.]), [None] * 4, None, None)
    assert only_good[None][1].startswith("mean + 3 standard deviations")


def test_the_confusion_matrix_counts_the_four_cases():
    labels = np.array([0, 0, 0, 1, 1, 1, 1])
    decisions = np.array([0, 0, 1, 0, 1, 1, 1])
    assert viz.confusion(labels, decisions) == {"tn": 2, "fp": 1, "fn": 1, "tp": 3, "total": 7}
    assert viz.confusion(np.array([], int), np.array([], bool))["total"] == 0


def test_folder_and_category_of_an_image(tmp_path):
    assert viz.folder_of("/d/Project/datasets/X/test/bad/a.png") == "test/bad"
    assert viz.folder_of("/d/Project/datasets/X/zone_a/test/good/a.png") == "test/good"
    assert viz.folder_of("/d/test/datasets/X/test/good/a.png") == "test/good"

    class Part(list):
        pass
    data = MultiCategoryTestDataset(["zone_a", "zone_b"], [[0] * 3, [0] * 2])
    assert [viz.category_of(data, i) for i in range(5)] == ["zone_a"] * 3 + ["zone_b"] * 2
    assert viz.category_of([1, 2], 0) is None


def test_the_panel_has_an_optional_banner_and_the_old_default_is_unchanged():
    from dinomaly_core.runner import compose_side_by_side_visualization as compose
    original = np.full((50, 80, 3), 120, np.uint8)
    result = np.full((50, 80, 3), 60, np.uint8)
    kwargs = dict(original_rgb=original, heatmap_bgr=result, filename="a.png", gt_label="BAD", decision="ANOMALY",
                  score=0.5, threshold=0.4, correct=True)
    plain = compose(**kwargs, banner=False)
    with_banner = compose(**kwargs)
    assert plain.shape == (50, 80 + 12 + 80, 3) and with_banner.shape == (96 + 50, 172, 3)
    assert (with_banner[96:] == plain).all()                      # the same picture under the banner
    assert (compose(**kwargs, right_label="ANOMALY BOX", banner=False) != plain).any()   # the label names the right picture


def test_the_panel_can_be_left_without_any_text():
    from dinomaly_core.runner import compose_side_by_side_visualization as compose
    original = np.full((200, 300, 3), 120, np.uint8)
    result = np.full((200, 300, 3), 60, np.uint8)
    kwargs = dict(original_rgb=original, heatmap_bgr=result, filename="a.png", gt_label="BAD", decision="ANOMALY",
                  score=0.5, threshold=0.4, correct=True, banner=False)
    bare = compose(**kwargs, labels=False)
    assert bare.shape == (200, 300 + 12 + 300, 3)
    assert set(np.unique(bare[:, :300])) == {120} and set(np.unique(bare[:, 312:])) == {60}      # nothing drawn on either picture
    assert (compose(**kwargs) != bare).any()                                                   # the default still labels them


def test_the_best_threshold_reproduces_its_own_f1_when_images_at_it_count_as_anomalous():
    from sklearn.metrics import f1_score
    rng = np.random.default_rng(5)
    labels = rng.integers(0, 2, 60)
    scores = np.round(rng.normal(labels * 1.0, 0.7), 1)                 # rounded, so some scores equal the threshold
    value, _ = viz.choose_threshold(labels, scores)
    matrix = viz.confusion(labels, scores >= value)
    assert matrix["tp"] + matrix["fn"] == int(labels.sum())
    expected = 2 * matrix["tp"] / (2 * matrix["tp"] + matrix["fp"] + matrix["fn"])
    assert abs(expected - f1_score(labels, scores >= value)) < 1e-9
    assert (scores == value).any()                                      # the tie case is really there
