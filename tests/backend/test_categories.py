"""Multi-class datasets as in the official Dinomaly2 repository: a folder of category folders, each with its own
train/good, test/good and test/bad. One model trains on all the categories; each category is evaluated on its own."""

from __future__ import annotations

import csv
import json

import numpy as np
import pytest

from conftest import create_project, make_image, make_ready_dataset
from dataset_ops.categories import mark_categories
from dataset_ops.layout import CATEGORIES_MARKER, dataset_categories, dataset_counts, dataset_is_ready, list_ready_datasets
from dinomaly_core import runner


def make_multiclass(root, name="multi", categories=("zone_a", "zone_b")):
    folder = root / name
    for category in categories:
        make_ready_dataset(folder, category)
    mark_categories(folder)
    return folder


@pytest.fixture()
def project(client, admin, data_root):
    created = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_multiclass(root)
    return {"id": created["id"], "datasets": root}


def listed(who, project):
    return {item["name"]: item for item in who.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]}


# -- what counts as a multi-class dataset ----------------------------------------------------------------

def test_a_folder_of_ready_datasets_is_multi_class_only_with_the_marker(tmp_path):
    for name in ("a", "b"):
        make_ready_dataset(tmp_path / "group", name)
    assert dataset_categories(tmp_path / "group") == [] and not dataset_is_ready(tmp_path / "group")
    assert [item["name"] for item in list_ready_datasets(tmp_path)] == ["a", "b"]      # still two datasets
    assert mark_categories(tmp_path / "group") == ["a", "b"]
    assert dataset_is_ready(tmp_path / "group")
    assert [item["name"] for item in list_ready_datasets(tmp_path)] == ["group"]       # now one, its categories inside


def test_the_marker_only_counts_for_real_ready_categories_and_never_over_a_train_folder(tmp_path):
    folder = make_multiclass(tmp_path, "multi", ("a", "b"))
    (folder / "b" / "train" / "good" / "g0.png").unlink(), (folder / "b" / "train" / "good" / "g1.png").unlink()
    (folder / "b" / "train" / "good" / "g2.png").unlink()
    assert dataset_categories(folder) == ["a"]                                          # b is no longer ready
    (folder / CATEGORIES_MARKER).write_text(json.dumps({"categories": ["a", "../a", ".hidden", "a", 7, "missing"]}))
    assert dataset_categories(folder) == ["a"]
    (folder / CATEGORIES_MARKER).write_text("not json")
    assert dataset_categories(folder) == []
    (folder / CATEGORIES_MARKER).write_text(json.dumps({"categories": ["a"]}))
    make_image(folder / "train" / "good" / "own.png")                                   # a plain dataset of its own
    assert dataset_categories(folder) == []


def test_a_marker_that_is_a_link_is_ignored(tmp_path):
    folder = make_multiclass(tmp_path, "multi")
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"categories": ["zone_a"]}))
    (folder / CATEGORIES_MARKER).unlink()
    (folder / CATEGORIES_MARKER).symlink_to(real)
    assert dataset_categories(folder) == []


def test_marking_refuses_what_cannot_be_multi_class(tmp_path):
    make_ready_dataset(tmp_path, "plain")
    with pytest.raises(ValueError, match="own train folder"):
        mark_categories(tmp_path / "plain")
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="no subfolder"):
        mark_categories(tmp_path / "empty")
    make_ready_dataset(tmp_path / "group", "a")
    with pytest.raises(ValueError, match="Not ready datasets .*: nope"):
        mark_categories(tmp_path / "group", ["a", "nope"])
    assert mark_categories(tmp_path / "group", ["a"]) == ["a"]


def test_counts_add_the_categories_up_and_list_each(tmp_path):
    folder = make_multiclass(tmp_path)
    make_image(folder / "zone_b" / "train" / "good" / "extra.png")
    counts = dataset_counts(folder)
    assert (counts["train_good"], counts["test_good"], counts["test_bad"], counts["masks"]) == (7, 2, 2, 2)
    assert counts["categories"] == [{"name": "zone_a", "train_good": 3, "test_good": 1, "test_bad": 1, "masks": 1},
                                    {"name": "zone_b", "train_good": 4, "test_good": 1, "test_bad": 1, "masks": 1}]
    assert dataset_counts(folder / "zone_a")["categories"] == []


# -- the platform's lists ------------------------------------------------------------------------------------

def test_the_listing_shows_one_ready_dataset_with_its_categories(client, project):
    entry = listed(client, project)["multi"]
    assert entry["state"] == "ready" and entry["train_good"] == 6 and entry["test_good"] == 2 and entry["test_bad"] == 2
    assert [item["name"] for item in entry["categories"]] == ["zone_a", "zone_b"]
    browsed = client.get("/api/browse", params={"project_id": project["id"], "path": "multi"}).json()
    assert browsed["ready"] and browsed["summary"]["train_good"] == 6
    assert set(browsed["summary"]["categories"]) == {"zone_a", "zone_b"}
    ready = client.get("/api/ready", params={"project_id": project["id"]}).json()["datasets"]
    assert [item["name"] for item in ready] == ["multi"] and ready[0]["train_good"] == 6
    assert [item["name"] for item in ready[0]["categories"]] == ["zone_a", "zone_b"]


def test_a_plain_dataset_lists_no_categories(client, admin, data_root):
    created = create_project(admin, "Globex", "demo_project")
    make_ready_dataset(data_root / "Globex/demo_project/datasets", "plain")
    entry = {item["name"]: item for item in client.get("/api/browse", params={"project_id": created["id"]}).json()["folders"]}["plain"]
    assert entry["categories"] == [] and entry["train_good"] == 3


# -- training and evaluation -----------------------------------------------------------------------------------

def test_the_trainer_sees_every_categorys_training_images(tmp_path):
    folder = make_multiclass(tmp_path)
    root = runner.resolve_dataset_root(folder)                                         # accepted: it has categories
    summary = runner.dataset_summary(root)
    assert (summary["train_good"], summary["test_good"], summary["test_bad"], summary["ground_truth_bad"]) == (6, 2, 2, 2)
    assert summary["categories"]["zone_b"] == {"train_good": 3, "test_good": 1, "test_bad": 1, "ground_truth_bad": 1}
    transform, gt_transform = runner.get_data_transforms(32, 32)
    train = runner.make_train_dataset(root, transform, "rgb")
    assert len(train) == 6
    paths = {str(path) for path, _ in (item for part in train.datasets for item in part.samples)}
    assert {str(folder / c / "train" / "good" / f"g{i}.png") for c in ("zone_a", "zone_b") for i in range(3)} == paths
    image, _ = train[0]
    assert tuple(image.shape) == (3, 32, 32)
    test = runner.make_test_dataset(root, transform, gt_transform, "rgb")
    labels = [int(label) for label in test.labels]
    assert len(test) == 4 and sorted(labels) == [0, 0, 1, 1] and len(test.gt_paths) == 4
    assert sorted(labels[:2]) == [0, 1] and sorted(labels[2:]) == [0, 1]               # one good and one bad per category
    assert [test[i][2] for i in range(4)] == labels                                    # and indexing agrees with them
    assert [("zone_a" in test[i][3]) for i in range(4)] == [True, True, False, False]   # the second category follows


def test_a_plain_dataset_is_unchanged(tmp_path):
    make_ready_dataset(tmp_path, "plain")
    root = runner.resolve_dataset_root(tmp_path / "plain")
    assert "categories" not in runner.dataset_summary(root)
    transform, gt_transform = runner.get_data_transforms(32, 32)
    assert len(runner.make_train_dataset(root, transform, "rgb")) == 3
    assert len(runner.make_test_dataset(root, transform, gt_transform, "rgb")) == 2


def test_an_evaluation_scores_each_category_on_its_own_and_reports_the_mean(tmp_path, monkeypatch):
    folder = make_multiclass(tmp_path)
    calls = []
    results = {"zone_a": {"Sample_AUROC": 1.0, "Sample_AP": 1.0, "Pixel_AUROC": 0.9, "test_good": 1, "test_bad": 1, "test_samples": 2,
                         "input_mode": "rgb"},
               "zone_b": {"Sample_AUROC": 0.5, "Sample_AP": 0.7, "Pixel_AUROC": 0.7, "test_good": 1, "test_bad": 1, "test_samples": 2,
                          "input_mode": "rgb"}}

    def fake(checkpoint, dataset, output_dir, config_override=None, log=print):
        name = dataset.name
        calls.append((name, output_dir.relative_to(tmp_path / "out").as_posix()))
        output_dir.mkdir(parents=True)
        (output_dir / "individual_scores.csv").write_text(f"Image,Label,Score\n{name}_a.png,0,0.1\n{name}_b.png,1,0.9\n")
        return results[name]

    monkeypatch.setattr(runner, "evaluate_model", fake)
    metrics = runner._evaluate_categories("ckpt.pth", folder, ["zone_a", "zone_b"], tmp_path / "out", None, lambda _text: None)
    assert calls == [("zone_a", "categories/zone_a"), ("zone_b", "categories/zone_b")]
    assert metrics["multi_class"] is True and metrics["category_names"] == ["zone_a", "zone_b"]
    assert metrics["Sample_AUROC"] == pytest.approx(0.75) and metrics["Sample_AP"] == pytest.approx(0.85)
    assert metrics["Pixel_AUROC"] == pytest.approx(0.8) and "Pixel_AP" not in metrics
    assert metrics["test_samples"] == 4 and metrics["test_good"] == 2 and metrics["test_bad"] == 2
    assert metrics["categories"]["zone_b"]["Sample_AUROC"] == 0.5 and "evaluation" not in metrics
    saved = json.loads((tmp_path / "out/metrics.json").read_text())
    assert saved["Sample_AUROC"] == pytest.approx(0.75) and set(saved["categories"]) == {"zone_a", "zone_b"}
    rows = list(csv.reader((tmp_path / "out/metrics_by_category.csv").open()))
    assert rows[0][:2] == ["Category", "Sample_AUROC"] and [row[0] for row in rows[1:]] == ["zone_a", "zone_b", "mean"]
    pooled = (tmp_path / "out/individual_scores.csv").read_text().splitlines()
    assert pooled[0] == "Image,Label,Score,Category" and pooled[1].endswith(",zone_a") and pooled[-1].endswith(",zone_b")
    assert "{" not in (tmp_path / "out/metrics.csv").read_text()                       # only plain numbers in the csv


def test_without_masks_the_mean_is_image_level_only(tmp_path, monkeypatch):
    folder = make_multiclass(tmp_path)

    def fake(checkpoint, dataset, output_dir, config_override=None, log=print):
        output_dir.mkdir(parents=True)
        (output_dir / "individual_scores.csv").write_text("Image,Label,Score\n")
        return {"evaluation": "image_level_only", "reason": "pixel ground-truth masks are missing for one or more test/bad images",
                "Sample_AUROC": 0.6, "test_good": 1, "test_bad": 1, "test_samples": 2, "input_mode": "rgb"}

    monkeypatch.setattr(runner, "evaluate_model", fake)
    metrics = runner._evaluate_categories("ckpt.pth", folder, ["zone_a", "zone_b"], tmp_path / "out", None, lambda _text: None)
    assert metrics["evaluation"] == "image_level_only" and "masks are missing" in metrics["reason"]
    assert metrics["Sample_AUROC"] == pytest.approx(0.6)


def test_evaluate_model_hands_a_multi_class_dataset_to_the_category_run(tmp_path, monkeypatch):
    folder = make_multiclass(tmp_path)
    seen = {}
    monkeypatch.setattr(runner, "_evaluate_categories", lambda *args: seen.update(categories=args[2]) or {"ok": True})
    monkeypatch.setattr(runner, "load_checkpoint", lambda *a, **k: pytest.fail("the checkpoint is loaded per category"))
    assert runner.evaluate_model("ckpt.pth", folder, tmp_path / "out", {"device": "cpu"}) == {"ok": True}
    assert seen["categories"] == ["zone_a", "zone_b"]


def test_category_means_skip_missing_metrics():
    means = runner.category_mean_metrics({"a": {"Sample_AUROC": 1.0}, "b": {"Sample_AUROC": 0.0, "Pixel_AP": 0.4}, "c": {"evaluation": "x"}})
    assert means == {"Sample_AUROC": 0.5, "Pixel_AP": 0.4}


# -- clone and convert keep the categories ------------------------------------------------------------------------

def test_a_clone_and_a_conversion_of_a_multi_class_dataset_stay_multi_class(client, project):
    done = client.post("/api/datasets/clone", json={"project_id": project["id"], "source": "multi", "name": "multi_v1"})
    assert done.status_code == 200, done.text
    clone = project["datasets"] / "multi_v1"
    assert dataset_categories(clone) == ["zone_a", "zone_b"]
    converted = client.post("/api/datasets/convert", json={"project_id": project["id"], "name": "multi_v1", "mode": "hsv"})
    assert converted.status_code == 200, converted.text
    assert dataset_categories(clone) == ["zone_a", "zone_b"] and dataset_counts(clone)["train_good"] == 6
    assert listed(client, project)["multi_v1"]["color_mode"] == "hsv"
    assert np.asarray(__import__("PIL.Image", fromlist=["Image"]).open(clone / "zone_a/train/good/g0.png")).shape[2] == 3
