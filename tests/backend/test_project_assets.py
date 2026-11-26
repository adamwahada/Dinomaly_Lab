"""Datasets, checkpoints, runs, evaluations and sessions belong to one project; the backend refuses
cross-project use."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob, TrainingJob
from conftest import create_project, make_checkpoint, make_raw_folder, make_ready_dataset

TRAIN = {"family": "dinov2reg", "size": "small", "total_iters": 10, "batch_size": 2, "image_size": 448,
         "crop_size": 392, "lc": 2, "input_mode": "rgb", "checkpoint_name": "parts_a"}


@pytest.fixture()
def two_projects(client, data_root):
    pcb = create_project(client, "Globex", "demo_project")
    other = create_project(client, "Acme", "welding")
    pcb_root = data_root / "Globex" / "demo_project"
    other_root = data_root / "Acme" / "welding"
    make_ready_dataset(pcb_root / "datasets", "PARTS_A")
    make_raw_folder(pcb_root / "datasets", "raw_batch")
    make_ready_dataset(other_root / "datasets", "WELD")
    make_checkpoint(pcb_root / "checkpoints" / "parts_a.pth")
    make_checkpoint(other_root / "checkpoints" / "weld.pth")
    return {"pcb": pcb, "other": other, "pcb_root": pcb_root, "other_root": other_root}


def test_ready_datasets_and_browsing_are_per_project(client, two_projects):
    pcb, other = two_projects["pcb"]["id"], two_projects["other"]["id"]
    assert [d["name"] for d in client.get("/api/ready", params={"project_id": pcb}).json()["datasets"]] == ["PARTS_A"]
    assert [d["name"] for d in client.get("/api/ready", params={"project_id": other}).json()["datasets"]] == ["WELD"]
    listing = client.get("/api/browse", params={"project_id": pcb}).json()
    assert [folder["name"] for folder in listing["folders"]] == ["PARTS_A", "raw_batch"]
    assert listing["project"]["client_name"] == "Globex"
    escape = client.get("/api/browse", params={"project_id": pcb, "path": "../../../Acme/welding/datasets"})
    assert escape.status_code == 400
    image = client.get("/api/dataset-image", params={"project_id": pcb, "path": "PARTS_A/train/good/g0.png"})
    assert image.status_code == 200 and image.headers["content-type"] == "image/webp"
    foreign = client.get("/api/dataset-image", params={"project_id": other, "path": "PARTS_A/train/good/g0.png"})
    assert foreign.status_code == 400


def test_asset_routes_require_a_project(client, two_projects):
    for path in ("/api/ready", "/api/browse", "/api/checkpoints", "/api/sessions"):
        response = client.get(path)
        assert response.status_code == 400 and response.json()["code"] == "PROJECT_REQUIRED", path
    assert client.get("/api/ready", params={"project_id": 999}).status_code == 404


def test_split_creates_the_dataset_inside_the_project(client, two_projects):
    pcb = two_projects["pcb"]["id"]
    source = two_projects["pcb_root"] / "datasets" / "raw_batch"
    response = client.post("/api/split", json={"project_id": pcb, "source": str(source),
                                               "destination_name": "raw_split", "train_percent": 60})
    assert response.status_code == 200, response.text
    assert (two_projects["pcb_root"] / "datasets" / "raw_split" / "train" / "good").is_dir()
    other = client.post("/api/split", json={"project_id": two_projects["other"]["id"], "source": str(source),
                                            "destination_name": "stolen", "train_percent": 60})
    assert other.status_code == 400
    assert not (two_projects["other_root"] / "datasets" / "stolen").exists()


def test_checkpoints_are_listed_and_opened_per_project(client, two_projects):
    pcb, other = two_projects["pcb"]["id"], two_projects["other"]["id"]
    listed = client.get("/api/checkpoints", params={"project_id": pcb}).json()
    assert [item["name"] for item in listed["checkpoints"]] == ["parts_a.pth"]
    assert listed["checkpoint_root"].endswith("Globex/demo_project/checkpoints")
    assert client.get("/api/checkpoint", params={"project_id": pcb, "name": "parts_a.pth"}).status_code == 200
    assert client.get("/api/checkpoint", params={"project_id": other, "name": "parts_a.pth"}).status_code == 400
    assert client.get("/api/checkpoint", params={"project_id": pcb, "name": "../../Acme/welding/checkpoints/weld.pth"}
                      ).status_code == 400


def test_training_runs_belong_to_their_project(app, client, two_projects, launches):
    pcb, other = two_projects["pcb"], two_projects["other"]
    weld = two_projects["other_root"] / "datasets" / "WELD"
    refused = client.post("/api/train", json={**TRAIN, "project_id": pcb["id"], "dataset_path": str(weld)})
    assert refused.status_code == 400 and refused.json()["error"] == "Choose a dataset of this project."
    dataset = two_projects["pcb_root"] / "datasets" / "PARTS_A"
    response = client.post("/api/train", json={**TRAIN, "project_id": pcb["id"], "dataset_path": str(dataset)})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["started"] is True
    job = body["job"]
    assert job["project"] == {"id": pcb["id"], "name": "demo_project", "client_id": pcb["clientId"],
                              "client_name": "Globex"}
    root = two_projects["pcb_root"].resolve()
    # parts_a.pth already exists in this project, so the run gets the next free name.
    assert job["checkpoint_name"] == "parts_a_v2"
    assert Path(job["checkpoint_copy"]) == root / "checkpoints" / "parts_a_v2.pth"
    assert Path(job["experiment_dir"]).parent == root / "experiments"
    config = json.loads((Path(job["experiment_dir"]) / "config.json").read_text())
    assert config["project"]["folder"] == "Globex/demo_project"
    environment = launches[-1]["env"]
    assert environment["DINOMALY_CHECKPOINT_ROOT"] == str(root / "checkpoints")
    assert environment["DINOMALY_EXPERIMENTS_ROOT"] == str(root / "experiments")
    with transaction(app.state.sessions) as session:
        assert session.scalars(select(TrainingJob.project_id)).all() == [pcb["id"]]
    queued = client.post("/api/train", json={**TRAIN, "project_id": other["id"], "dataset_path": str(weld)}).json()
    # Names are reserved per project: "parts_a" is free in the other project.
    assert queued["queue_job"]["project"]["id"] == other["id"]
    assert queued["queue_job"]["checkpoint_name"] == "parts_a"


def test_archived_projects_are_readable_but_take_no_new_assets(client, two_projects):
    pcb = two_projects["pcb"]["id"]
    client.post(f"/api/projects/{pcb}/archive")
    dataset = two_projects["pcb_root"] / "datasets" / "PARTS_A"
    for path, body in (
        ("/api/train", {**TRAIN, "project_id": pcb, "dataset_path": str(dataset)}),
        ("/api/split", {"project_id": pcb, "source": str(dataset), "destination_name": "x", "train_percent": 50}),
        ("/api/evaluate", {"project_id": pcb, "checkpoint": "parts_a.pth", "dataset_path": str(dataset)}),
    ):
        response = client.post(path, json=body)
        assert response.status_code == 409 and response.json()["code"] == "PROJECT_ARCHIVED", path
    assert client.get("/api/checkpoints", params={"project_id": pcb}).status_code == 200
    assert client.get("/api/ready", params={"project_id": pcb}).status_code == 200


def test_evaluation_uses_the_projects_checkpoint_and_dataset(app, client, two_projects):
    pcb = two_projects["pcb"]["id"]
    weld = two_projects["other_root"] / "datasets" / "WELD"
    refused = client.post("/api/evaluate", json={"project_id": pcb, "checkpoint": "parts_a.pth",
                                                 "dataset_path": str(weld)})
    assert refused.status_code == 400
    foreign = client.post("/api/evaluate", json={"project_id": pcb, "checkpoint": "weld.pth",
                                                 "dataset_path": str(two_projects["pcb_root"] / "datasets" / "PARTS_A")})
    assert foreign.status_code == 400
    response = client.post("/api/evaluate", json={
        "project_id": pcb, "checkpoint": "parts_a.pth",
        "dataset_path": str(two_projects["pcb_root"] / "datasets" / "PARTS_A")})
    assert response.status_code == 200, response.text
    job = response.json()["job"]
    assert job["project"]["id"] == pcb
    output = Path(job["output_dir"])
    assert output.parent == (two_projects["pcb_root"] / "checkpoints" / "evaluations" / "parts_a").resolve()
    assert json.loads((output / "config.json").read_text())["project"]["folder"] == "Globex/demo_project"
    with transaction(app.state.sessions) as session:
        assert session.scalars(select(EvaluationJob.project_id)).all() == [pcb]
    history = client.get("/api/runs", params={"project_id": pcb}).json()
    assert [item["checkpoint_name"] for item in history["evaluations"]] == ["parts_a.pth"]
    assert client.get("/api/runs", params={"project_id": two_projects["other"]["id"]}).json()["evaluations"] == []
    assert len(client.get("/api/runs", params={"client_id": two_projects["pcb"]["clientId"]}).json()["evaluations"]) == 1


def write_session(root: Path, name: str) -> Path:
    folder = root / "experiments" / name
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"dataset_path": "x", "checkpoint_name": "c", "total_iters": 5}))
    (folder / "train.log").write_text("log line\n")
    return folder


def test_sessions_and_tags_are_per_project(client, two_projects):
    pcb, other = two_projects["pcb"]["id"], two_projects["other"]["id"]
    write_session(two_projects["pcb_root"], "PARTS_A_v1")
    write_session(two_projects["other_root"], "PARTS_A_v1")  # same folder name in another project
    assert [s["name"] for s in client.get("/api/sessions", params={"project_id": pcb}).json()["sessions"]] == ["PARTS_A_v1"]
    client.post("/api/session/tags", json={"project_id": pcb, "name": "PARTS_A_v1", "tags": ["baseline"]})
    client.post("/api/session/tags", json={"project_id": other, "name": "PARTS_A_v1", "tags": ["weld"]})
    assert client.get("/api/session/tags", params={"project_id": pcb, "name": "PARTS_A_v1"}).json()["tags"] == ["baseline"]
    assert client.get("/api/session/tags", params={"project_id": other, "name": "PARTS_A_v1"}).json()["tags"] == ["weld"]
    assert client.get("/api/session", params={"project_id": pcb, "name": "../../Acme"}).status_code == 400


def test_train_worker_publishes_into_the_runs_project(app, client, two_projects, settings, monkeypatch):
    from training.execution import train as execution
    from training.workers import train_worker

    pcb = two_projects["pcb"]
    dataset = two_projects["pcb_root"] / "datasets" / "PARTS_A"
    job = client.post("/api/train", json={**TRAIN, "checkpoint_name": "fresh", "project_id": pcb["id"],
                                          "dataset_path": str(dataset)}).json()["job"]

    def fake_train(config, log):
        make_checkpoint(Path(config["checkpoint_copy"]))
        return Path(config["checkpoint_copy"])

    monkeypatch.setattr(execution.runner, "train_model", fake_train)
    train_worker.run(job["queue_job_id"], app.state.sessions, settings.paths.data_root)
    with transaction(app.state.sessions) as session:
        row = session.get(TrainingJob, job["queue_job_id"])
        assert row.status == "finished"
        saved = Path(row.checkpoint_saved)
    assert saved == (two_projects["pcb_root"] / "checkpoints" / "fresh.pth").resolve()
    sidecar = json.loads(saved.with_suffix(".json").read_text())
    assert sidecar["project"]["folder"] == "Globex/demo_project"
    assert sidecar["experiment_dir"] == job["experiment_dir"]
    listed = client.get("/api/checkpoints", params={"project_id": pcb["id"]}).json()["checkpoints"]
    assert "fresh.pth" in [item["name"] for item in listed]
    detail = client.get("/api/checkpoint", params={"project_id": pcb["id"], "name": "fresh.pth"}).json()
    assert detail["dataset"]["available"] is True and detail["training"]["experiment_exists"] is True


def test_checkpoint_list_uses_the_training_record_inside_the_weights(client, two_projects):
    pcb = two_projects["pcb"]["id"]
    make_checkpoint(two_projects["pcb_root"] / "checkpoints" / "older.pth",
                    {"backbone": "dinov2reg_vit_base_14", "dataset_path": "/home/someone/Dinomaly2/dataset/PARTS_A_18-09-2026"})
    import torch

    torch.save({"w": torch.zeros(2)}, two_projects["pcb_root"] / "checkpoints" / "bare.pth")  # a bare state dict, as the oldest files are
    listed = {item["name"]: item for item in client.get("/api/checkpoints", params={"project_id": pcb}).json()["checkpoints"]}
    assert listed["older.pth"]["dataset_name"] == "PARTS_A_18-09-2026" and listed["older.pth"]["backbone"] == "dinov2reg_vit_base_14"
    assert listed["bare.pth"]["dataset_name"] is None and listed["bare.pth"]["backbone"] is None
    assert listed["parts_a.pth"]["backbone"] == "dinov2reg_vit_small_14"  # the fixture's embedded record
