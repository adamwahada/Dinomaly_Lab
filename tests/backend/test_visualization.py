"""Visualisation jobs (heatmap or red boxes of a checkpoint's test images) and the saved results: starting one, its
place in the worker slot, listing and reading the results, serving the pictures, deleting a run."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob
from conftest import create_project, make_checkpoint, make_ready_dataset
from training.workers import evaluation_worker


@pytest.fixture()
def world(app, client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    other = create_project(admin, "Acme", "welding")
    root = data_root / "Globex/demo_project"
    make_ready_dataset(root / "datasets", "DS")
    make_checkpoint(root / "checkpoints/model.pth")
    make_checkpoint(data_root / "Acme/welding/checkpoints/weld.pth")
    return {"id": project["id"], "other": other["id"], "root": root, "dataset": str(root / "datasets/DS")}


def start(who, world, **values):
    return who.post("/api/visualize", json={"project_id": world["id"], "checkpoint": "model.pth",
                                            "dataset_path": world["dataset"], "mode": "heatmap", **values})


def make_run(world, name="visualization_v1", mode="boxes"):
    folder = world["root"] / "checkpoints/evaluations/model" / name
    (folder / "panels").mkdir(parents=True)
    Image.fromarray(np.zeros((20, 40, 3), np.uint8)).save(folder / "panels/00001_a.jpg")
    records = [
        {"id": 1, "image": "a.png", "category": None, "folder": "test/bad", "label": 1, "ground_truth": "bad", "score": 0.9,
         "decision": "bad", "correct": True, "panel": "panels/00001_a.jpg", "box": [1, 2, 3, 4], "size": [40, 20]},
        {"id": 2, "image": "b.png", "category": None, "folder": "test/good", "label": 0, "ground_truth": "good", "score": 0.1,
         "decision": "good", "correct": True, "panel": "panels/00001_a.jpg", "box": None, "size": [40, 20]}]
    (folder / "records.json").write_text(json.dumps(records))
    (folder / "visualization.json").write_text(json.dumps({
        "mode": mode, "threshold": 0.5, "threshold_source": "best F1 over the test images", "samples": 2, "rendered": 2,
        "thresholds": [{"category": None, "value": 0.5, "source": "best F1 over the test images"}],
        "matrix": {"all": {"tn": 1, "fp": 0, "fn": 0, "tp": 1, "total": 2}, "categories": {}},
        "limit": None, "counts": {"true_bad": 1, "missed_bad": 0, "true_good": 1, "false_alarm": 0}, "categories": [],
        "dataset_path": world["dataset"], "input_mode": "rgb", "created_at_utc": "2026-10-27T20:00:00+00:00"}))
    return folder


# -- starting -------------------------------------------------------------------------------------------------

def test_a_visualization_is_a_job_of_its_own_kind_in_the_worker_slot(app, client, world, launches):
    done = start(client, world, mode="boxes", threshold="0.4", limit="20")
    assert done.status_code == 200, done.text
    job = done.json()["job"]
    assert job["kind"] == "visualization" and job["status"] == "running"
    assert Path(job["output_dir"]).name == "visualization_v1" and Path(job["output_dir"]).parent.name == "model"
    config = json.loads((Path(job["output_dir"]) / "config.json").read_text())
    assert config["visualize"] == {"mode": "boxes", "threshold": 0.4, "limit": 20, "thresholds": None}
    assert launches[-1]["args"][-3:] == ["training.workers.evaluation_worker", "--job-id", str(_job_id(app))]
    status = client.get("/api/evaluation").json()["job"]
    assert status["kind"] == "visualization"
    # one at a time on the GPU, with an evaluation as well
    again = start(client, world)
    assert again.status_code == 409 and "evaluation or visualization is already running" in again.json()["error"]
    evaluation = client.post("/api/evaluate", json={"project_id": world["id"], "checkpoint": "model.pth", "dataset_path": world["dataset"]})
    assert evaluation.status_code == 409


def _job_id(app):
    with transaction(app.state.sessions) as session:
        return session.query(EvaluationJob.id).order_by(EvaluationJob.id.desc()).first()[0]


def test_the_choices_are_checked(client, world):
    assert start(client, world, mode="").status_code == 400
    assert start(client, world, mode="both").status_code == 400
    for bad in ("abc", "0", "-1", "nan"):
        assert start(client, world, threshold=bad).status_code == 400, bad
    for bad in ("x", "0", "-3", "2.5"):
        assert start(client, world, limit=bad).status_code == 400, bad
    assert start(client, world, dataset_path=str(world["root"] / "datasets/nope")).status_code == 400
    assert client.post("/api/visualize", json={"project_id": world["id"], "checkpoint": "weld.pth", "dataset_path": world["dataset"],
                                               "mode": "heatmap"}).status_code == 400          # another project's checkpoint
    assert start(client, world, threshold="", limit="").status_code == 200                      # empty = best threshold, all images


def test_a_multi_class_dataset_takes_a_threshold_per_category(app, client, world):
    from dataset_ops.categories import mark_categories
    multi = world["root"] / "datasets/MULTI"
    for category in ("zone_a", "zone_b"):
        make_ready_dataset(multi, category)
    mark_categories(multi)
    base = {"dataset_path": str(multi), "mode": "heatmap"}
    done = start(client, world, **base, thresholds={"zone_a": "0.03", "zone_b": ""})
    assert done.status_code == 200, done.text
    config = json.loads((Path(done.json()["job"]["output_dir"]) / "config.json").read_text())
    assert config["visualize"]["thresholds"] == {"zone_a": 0.03}                  # the empty one is left to its own best threshold
    with transaction(app.state.sessions) as session:
        session.query(EvaluationJob).delete()
    for bad, why in (({"nope": "0.1"}, "not a category"), ({"zone_a": "x"}, "must be a number"), ({"zone_a": "-1"}, "positive"), ("abc", "list of category")):
        refused = start(client, world, **base, thresholds=bad)
        assert refused.status_code == 400 and why in refused.json()["error"], (bad, refused.text)
    plain = start(client, world, thresholds={"zone_a": "0.1"})                     # a dataset without categories
    assert plain.status_code == 400 and "no categories" in plain.json()["error"]


def test_visualizations_are_not_listed_as_evaluations(app, client, admin, world):
    assert start(client, world).status_code == 200
    history = admin.get("/api/runs", params={"project_id": world["id"]})
    assert history.status_code == 200 and history.json()["evaluations"] == []


def test_the_worker_renders_a_visualization_and_keeps_evaluations_as_they_were(app, world, monkeypatch, client):
    assert start(client, world, mode="boxes", limit="5").status_code == 200
    job_id = _job_id(app)
    calls = []
    monkeypatch.setattr(evaluation_worker, "run_visualization",
                        lambda checkpoint, dataset, output, options, overrides, log: calls.append(options) or {"rendered": 5})
    monkeypatch.setattr(evaluation_worker, "run_evaluation", lambda *a, **k: pytest.fail("an evaluation was run"))
    evaluation_worker.run(job_id, app.state.sessions)
    assert calls == [{"mode": "boxes", "threshold": None, "limit": 5, "thresholds": None}]
    with transaction(app.state.sessions) as session:
        job = session.get(EvaluationJob, job_id)
        assert job.status == "finished" and job.metrics == {"rendered": 5}


# -- reading the results ------------------------------------------------------------------------------------------

def test_saved_visualizations_are_listed_read_and_their_pictures_served(client, world):
    make_run(world, "visualization_v1", "heatmap")
    make_run(world, "visualization_v2", "boxes")
    params = {"project_id": world["id"], "checkpoint": "model.pth"}
    listed = client.get("/api/visualizations", params=params).json()["visualizations"]
    assert [item["run"] for item in listed] == ["visualization_v2", "visualization_v1"] or {item["run"] for item in listed} == {
        "visualization_v1", "visualization_v2"}
    assert {item["run"]: item["mode"] for item in listed} == {"visualization_v1": "heatmap", "visualization_v2": "boxes"}
    assert listed[0]["dataset"] == "DS" and listed[0]["threshold"] == 0.5 and listed[0]["counts"]["true_bad"] == 1
    assert listed[0]["matrix"]["all"]["tp"] == 1 and listed[0]["thresholds"][0]["category"] is None
    result = client.get("/api/visualization", params={**params, "name": "visualization_v2"}).json()
    assert result["summary"]["mode"] == "boxes" and [r["image"] for r in result["records"]] == ["a.png", "b.png"]
    assert result["records"][0]["box"] == [1, 2, 3, 4] and result["records"][0]["folder"] == "test/bad"
    picture = client.get("/api/visualization-image", params={**params, "name": "visualization_v2", "panel": "00001_a.jpg"})
    assert picture.status_code == 200 and picture.headers["content-type"] == "image/jpeg" and picture.content[:2] == b"\xff\xd8"


def test_a_run_that_is_still_being_made_is_not_listed_and_paths_cannot_escape(client, world):
    folder = world["root"] / "checkpoints/evaluations/model/visualization_v1"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")                                            # started, not finished
    params = {"project_id": world["id"], "checkpoint": "model.pth"}
    assert client.get("/api/visualizations", params=params).json()["visualizations"] == []
    assert client.get("/api/visualization", params={**params, "name": "visualization_v1"}).status_code == 404
    make_run(world, "visualization_v2")
    (world["root"] / "secret.jpg").write_bytes(b"x")
    for panel in ("../../../../secret.jpg", "..%2Fx.jpg", "panels/00001_a.jpg", ".hidden.jpg", "00001_a.png", "nope.jpg"):
        assert client.get("/api/visualization-image", params={**params, "name": "visualization_v2", "panel": panel}).status_code == 404, panel
    for name in ("../model", "visualization_v2/../x", "evaluation_v1", ""):
        assert client.get("/api/visualization", params={**params, "name": name}).status_code == 404, name
    assert client.get("/api/visualizations", params={"project_id": world["id"], "checkpoint": "weld.pth"}).status_code == 404   # not this project's


def test_a_run_is_deleted_by_an_administrator_only_and_not_while_it_is_written(app, client, admin, world):
    folder = make_run(world)
    url = f"/api/projects/{world['id']}/checkpoints/model.pth/visualizations/visualization_v1"
    assert client.delete(url).status_code == 403 and folder.is_dir()
    with transaction(app.state.sessions) as session:
        session.add(EvaluationJob(project_id=world["id"], status="running", kind="visualization", checkpoint="/x", checkpoint_name="model.pth",
                                  dataset_path="/x", output_dir=str(folder), log_path="/x", started_at=datetime.now(timezone.utc)))
    assert admin.delete(url).status_code == 409 and folder.is_dir()
    with transaction(app.state.sessions) as session:
        session.query(EvaluationJob).delete()
    done = admin.delete(url)
    assert done.status_code == 200 and done.json()["files"] == 3 and not folder.exists()
    assert admin.delete(url).status_code == 404


def test_visualizations_follow_a_renamed_checkpoint(admin, client, world):
    make_run(world)
    done = admin.post(f"/api/projects/{world['id']}/checkpoints/model.pth/rename", json={"new_name": "Best"})
    assert done.status_code == 200, done.text
    listed = client.get("/api/visualizations", params={"project_id": world["id"], "checkpoint": "Best.pth"}).json()["visualizations"]
    assert [item["run"] for item in listed] == ["visualization_v1"]
    picture = client.get("/api/visualization-image", params={"project_id": world["id"], "checkpoint": "Best.pth",
                                                             "name": "visualization_v1", "panel": "00001_a.jpg"})
    assert picture.status_code == 200


def make_evaluation(world, name="evaluation_v1"):
    folder = world["root"] / "checkpoints/evaluations/model" / name
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    (folder / "metrics.json").write_text(json.dumps({"Sample_AUROC": 0.7, "created_at_utc": "2026-10-28T10:00:00Z"}))
    return folder


def test_an_evaluation_is_deleted_by_an_administrator_only_and_not_while_it_is_written(app, client, admin, world):
    keep, folder = make_evaluation(world, "evaluation_v1"), make_evaluation(world, "evaluation_v2")
    run = make_run(world)                                                                  # a visualisation of the same checkpoint
    params = {"project_id": world["id"], "name": "model.pth"}
    runs = {item["label"]: item.get("run") for item in client.get("/api/checkpoint", params=params).json()["evaluations"]}
    assert runs == {"evaluation_v1": "evaluation_v1", "evaluation_v2": "evaluation_v2"}   # each one says which run it is
    url = f"/api/projects/{world['id']}/checkpoints/model.pth/evaluations/evaluation_v2"
    assert client.delete(url).status_code == 403 and folder.is_dir()
    with transaction(app.state.sessions) as session:
        session.add(EvaluationJob(project_id=world["id"], status="running", kind="evaluation", checkpoint="/x", checkpoint_name="model.pth",
                                  dataset_path="/x", output_dir=str(folder), log_path="/x", started_at=datetime.now(timezone.utc)))
    assert admin.delete(url).status_code == 409 and folder.is_dir()
    with transaction(app.state.sessions) as session:
        session.query(EvaluationJob).delete()
    done = admin.delete(url)
    assert done.status_code == 200 and done.json()["files"] == 2 and not folder.exists()
    assert keep.is_dir() and run.is_dir()                                                  # nothing else is touched
    assert admin.delete(url).status_code == 404
    for name in ("visualization_v1", "../model", "evaluation_v1/../x", "evaluation_v9", "evaluation_vx"):
        assert admin.delete(f"/api/projects/{world['id']}/checkpoints/model.pth/evaluations/{name}").status_code == 404, name
    assert admin.delete(f"/api/projects/{world['other']}/checkpoints/model.pth/evaluations/evaluation_v1").status_code == 404   # not this project's
    assert keep.is_dir()


def test_a_run_saved_without_a_matrix_gets_one_made_from_its_records(client, world):
    folder = make_run(world)
    summary = json.loads((folder / "visualization.json").read_text())
    del summary["matrix"]                                             # as the runs made before the matrix was saved
    records = json.loads((folder / "records.json").read_text())
    records += [
        {**records[0], "id": 3, "image": "c.png", "score": 0.2, "decision": "good", "correct": False},   # a missed anomaly
        {**records[1], "id": 4, "image": "d.png", "score": 0.8, "decision": "bad", "correct": False}]    # a false alarm
    (folder / "records.json").write_text(json.dumps(records))
    (folder / "visualization.json").write_text(json.dumps({**summary, "samples": 4, "rendered": 4}))
    params = {"project_id": world["id"], "checkpoint": "model.pth", "name": "visualization_v1"}
    result = client.get("/api/visualization", params=params).json()
    assert result["summary"]["matrix"] == {"all": {"tn": 1, "fp": 1, "fn": 1, "tp": 1, "total": 4}, "categories": {}}
    assert result["summary"]["matrix_from_records"] is True
    # drawn images only (a sample of the test images): no matrix is invented
    (folder / "visualization.json").write_text(json.dumps({**summary, "samples": 40, "rendered": 4}))
    assert client.get("/api/visualization", params=params).json()["summary"]["matrix"] is None


def test_a_stored_matrix_is_kept_and_categories_are_counted_each(client, world):
    folder = make_run(world)
    params = {"project_id": world["id"], "checkpoint": "model.pth", "name": "visualization_v1"}
    kept = client.get("/api/visualization", params=params).json()["summary"]
    assert kept["matrix"]["all"]["total"] == 2 and "matrix_from_records" not in kept
    summary = json.loads((folder / "visualization.json").read_text())
    del summary["matrix"]
    records = json.loads((folder / "records.json").read_text())
    for item, name in zip(records, ("zone_a", "zone_b")):
        item["category"] = name
    (folder / "records.json").write_text(json.dumps(records))
    (folder / "visualization.json").write_text(json.dumps({**summary, "categories": ["zone_a", "zone_b"]}))
    matrix = client.get("/api/visualization", params=params).json()["summary"]["matrix"]
    assert matrix["categories"] == {"zone_a": {"tn": 0, "fp": 0, "fn": 0, "tp": 1, "total": 1},
                                    "zone_b": {"tn": 1, "fp": 0, "fn": 0, "tp": 0, "total": 1}}


# -- post-processing (the evaluation's options, applied to the map before it is scored and drawn) -------------------

@pytest.fixture()
def yolo(world, monkeypatch):
    from backend.app.services import yolo_models
    monkeypatch.setattr(yolo_models, "read_classes", lambda path: ["zone_b", "zone_a", "DataMatrix"])
    (world["root"] / "yolo_models").mkdir(exist_ok=True)
    (world["root"] / "yolo_models/zones.pt").write_bytes(b"model")
    return world


def config_of(response):
    return json.loads((Path(response.json()["job"]["output_dir"]) / "config.json").read_text())


def test_the_post_processing_is_recorded_like_an_evaluations_and_reaches_the_worker(app, client, yolo, monkeypatch):
    post = {"zones": {"model": "zones.pt", "confidence": 0.5, "classes": ["zone_b"]}, "green": True,
            "closing_radius": 4, "closing_iterations": 3}
    done = start(client, yolo, mode="boxes", postprocess=post)
    assert done.status_code == 200, done.text
    saved = config_of(done)["postprocess"]
    assert saved["zones"]["model"] == "zones.pt" and saved["zones"]["classes"] == ["zone_b"]
    assert saved["zones"]["path"] == str((yolo["root"] / "yolo_models/zones.pt").resolve())   # set by the platform
    assert (saved["green"], saved["closing_radius"], saved["closing_iterations"]) == (True, 4, 3)
    seen = []
    monkeypatch.setattr(evaluation_worker, "run_visualization",
                        lambda checkpoint, dataset, output, options, overrides, log: seen.append(overrides) or {"rendered": 1})
    evaluation_worker.run(_job_id(app), app.state.sessions)
    assert seen[0]["postprocess"] == saved


def test_without_post_processing_a_visualization_is_as_it_was(app, client, world, monkeypatch):
    for body in ({}, {"postprocess": None}, {"postprocess": {"zones": False, "green": False}}):
        done = start(client, world, **body)
        assert done.status_code == 200, done.text
        assert "postprocess" not in config_of(done)
        seen = []
        monkeypatch.setattr(evaluation_worker, "run_visualization",
                            lambda checkpoint, dataset, output, options, overrides, log: seen.append(overrides) or {"rendered": 1})
        evaluation_worker.run(_job_id(app), app.state.sessions)
        assert "postprocess" not in seen[0]


@pytest.mark.parametrize("bad", [{"green": True, "closing_radius": 99}, {"zones": {"model": "missing.pt"}},
                                 {"zones": {"model": "zones.pt", "classes": ["nope"]}}, {"zones": {"model": "zones.pt", "confidence": 2}}])
def test_invalid_post_processing_is_refused_before_anything_is_made(client, yolo, bad):
    refused = start(client, yolo, postprocess=bad)
    assert refused.status_code == 400
    assert not (yolo["root"] / "checkpoints/evaluations").exists()


def test_a_converted_dataset_cannot_be_visualized_with_post_processing(client, yolo):
    (Path(yolo["dataset"]) / "hs_conversion_summary.json").write_text("{}")
    refused = start(client, yolo, postprocess={"green": True})
    assert refused.status_code == 400 and "plain RGB" in refused.json()["error"]
    assert start(client, yolo).status_code == 200                       # without post-processing it is allowed, as before


def test_a_saved_run_shows_its_post_processing_without_the_models_server_path(client, world):
    folder = make_run(world)
    summary = json.loads((folder / "visualization.json").read_text())
    summary["postprocess"] = {"label": "green ignored (no closing)", "green": True,
                              "zones": {"model": "zones.pt", "classes": ["zone_b"], "path": "/srv/secret/zones.pt"}}
    summary["postprocess_summary"] = {"images": 2, "green_zeroed": 2}
    (folder / "visualization.json").write_text(json.dumps(summary))
    run = client.get("/api/visualization", params={"project_id": world["id"], "checkpoint": "model.pth", "name": "visualization_v1"}).json()
    shown = run["summary"]["postprocess"]
    assert shown["label"] == "green ignored (no closing)" and "path" not in shown["zones"] and shown["zones"]["model"] == "zones.pt"
    assert run["summary"]["postprocess_summary"] == {"images": 2, "green_zeroed": 2}
    plain = client.get("/api/visualizations", params={"project_id": world["id"], "checkpoint": "model.pth"}).json()["visualizations"][0]
    assert plain["postprocess"]["label"] == "green ignored (no closing)" and "/srv/secret" not in json.dumps(plain)
