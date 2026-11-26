"""Administrators delete datasets, checkpoints, sessions, run records and projects; nobody else does,
and nothing that is in use is deleted."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob, SessionTag, TrainingJob
from conftest import create_project, make_checkpoint, make_ready_dataset

TRAIN = {"family": "dinov2reg", "size": "small", "total_iters": 10, "batch_size": 2, "image_size": 448,
         "crop_size": 392, "lc": 2, "input_mode": "rgb"}


@pytest.fixture()
def two(client, admin, data_root):
    pcb = create_project(admin, "Globex", "demo_project")
    other = create_project(admin, "Acme", "welding")
    roots = {"pcb": data_root / "Globex/demo_project", "other": data_root / "Acme/welding"}
    for root in roots.values():
        make_ready_dataset(root / "datasets", "DS")
        make_checkpoint(root / "checkpoints" / "model.pth")
        (root / "checkpoints" / "model.json").write_text("{}")
        evaluation = root / "checkpoints" / "evaluations" / "model" / "evaluation_v1"
        evaluation.mkdir(parents=True)
        (evaluation / "metrics.json").write_text("{}")
        session = root / "experiments" / "DS_v1"
        session.mkdir(parents=True)
        (session / "config.json").write_text("{}")
        (session / "train.log").write_text("x")
    return {"pcb": pcb, "other": other, "roots": roots}


def url(project, kind, name):
    return f"/api/projects/{project['id']}/{kind}/{name}"


def add_job(app, project, status, *, evaluation=False, **values):
    with transaction(app.state.sessions) as session:
        if evaluation:
            row = EvaluationJob(project_id=project["id"], status=status, checkpoint=values.get("checkpoint", "/x/model.pth"),
                                checkpoint_name=values.get("checkpoint_name", "model.pth"), dataset_path=values.get("dataset_path", "/x"),
                                output_dir="/x/out", log_path="/x/log", started_at=datetime.now(timezone.utc))
        else:
            row = TrainingJob(id=values.pop("id", "job1"), project_id=project["id"], status=status, created_at=datetime.now(timezone.utc),
                              requested_checkpoint_name=values.get("checkpoint_name", "c"), config=values.pop("config", {}), **values)
        session.add(row)
        session.flush()
        return row.id


@pytest.mark.parametrize("kind", ["datasets", "checkpoints", "sessions", "runs", "evaluations"])
def test_only_administrators_delete(client, two, kind):
    assert client.delete(url(two["pcb"], kind, "x")).status_code == 403


def test_deleting_a_dataset_removes_only_that_one(admin, two):
    result = admin.delete(url(two["pcb"], "datasets", "DS"))
    assert result.status_code == 200 and result.json()["files"] == 6 and result.json()["bytes"] > 0
    assert not (two["roots"]["pcb"] / "datasets/DS").exists()
    assert (two["roots"]["other"] / "datasets/DS").is_dir()          # same name in another project: untouched
    assert admin.delete(url(two["pcb"], "datasets", "DS")).status_code == 404
    assert admin.delete(url(two["pcb"], "datasets", ".hidden")).status_code == 400
    # a ".." is normalised by the client into the project's own delete route, which needs the project's name
    assert admin.delete(url(two["pcb"], "datasets", "..")).status_code == 409
    assert admin.get(f"/api/projects/{two['pcb']['id']}").status_code == 200


def test_a_dataset_in_use_is_not_deleted(app, admin, two, launches):
    dataset = str(two["roots"]["pcb"] / "datasets/DS")
    assert admin.post("/api/train", json={**TRAIN, "checkpoint_name": "a", "project_id": two["pcb"]["id"], "dataset_path": dataset}).json()["started"]
    refused = admin.delete(url(two["pcb"], "datasets", "DS"))
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE"
    assert (two["roots"]["pcb"] / "datasets/DS").is_dir()
    assert admin.delete(url(two["other"], "datasets", "DS")).status_code == 200   # another project's is free


def test_deleting_a_checkpoint_takes_its_sidecar_and_evaluations(admin, two):
    result = admin.delete(url(two["pcb"], "checkpoints", "model.pth"))
    assert result.status_code == 200 and result.json()["files"] == 3
    root = two["roots"]["pcb"] / "checkpoints"
    assert not (root / "model.pth").exists() and not (root / "model.json").exists() and not (root / "evaluations/model").exists()
    assert (two["roots"]["other"] / "checkpoints/model.pth").is_file()
    assert admin.delete(url(two["pcb"], "checkpoints", "model.pth")).status_code == 404
    assert admin.delete(url(two["pcb"], "checkpoints", "notes.txt")).status_code == 404


def test_a_checkpoint_in_use_is_not_deleted(app, admin, two, launches):
    dataset = str(two["roots"]["pcb"] / "datasets/DS")
    admin.post("/api/train", json={**TRAIN, "checkpoint_name": "model_v2", "project_id": two["pcb"]["id"], "dataset_path": dataset})
    # the running run will publish model_v2; a checkpoint with that name cannot be deleted from under it
    make_checkpoint(two["roots"]["pcb"] / "checkpoints" / "model_v2.pth")
    assert admin.delete(url(two["pcb"], "checkpoints", "model_v2.pth")).status_code == 409
    add_job(app, two["other"], "running", evaluation=True, checkpoint_name="model.pth")
    assert admin.delete(url(two["other"], "checkpoints", "model.pth")).status_code == 409


def test_deleting_a_session_removes_its_folder_and_tags(app, admin, two):
    with transaction(app.state.sessions) as session:
        session.add(SessionTag(project_id=two["pcb"]["id"], experiment_name="DS_v1", tags=["a"]))
    assert admin.delete(url(two["pcb"], "sessions", "DS_v1")).status_code == 200
    assert not (two["roots"]["pcb"] / "experiments/DS_v1").exists() and (two["roots"]["other"] / "experiments/DS_v1").is_dir()
    with transaction(app.state.sessions) as session:
        assert session.query(SessionTag).count() == 0
    assert admin.delete(url(two["pcb"], "sessions", "DS_v1")).status_code == 404
    (two["roots"]["pcb"] / "experiments/loose_folder").mkdir()
    assert admin.delete(url(two["pcb"], "sessions", "loose_folder")).status_code == 404    # not a session (no config.json)


def test_a_running_sessions_folder_is_not_deleted(app, admin, two, launches):
    dataset = str(two["roots"]["pcb"] / "datasets/DS")
    job = admin.post("/api/train", json={**TRAIN, "checkpoint_name": "a", "project_id": two["pcb"]["id"], "dataset_path": dataset}).json()["job"]
    name = Path(job["experiment_dir"]).name
    refused = admin.delete(url(two["pcb"], "sessions", name))
    assert refused.status_code == 409 and Path(job["experiment_dir"]).is_dir()


def test_run_and_evaluation_records(app, admin, two):
    add_job(app, two["pcb"], "finished", id="done1")
    add_job(app, two["pcb"], "waiting", id="wait1", position=1)
    add_job(app, two["other"], "finished", id="theirs")
    assert admin.delete(url(two["pcb"], "runs", "wait1")).status_code == 409          # cancel it from the queue instead
    assert admin.delete(url(two["pcb"], "runs", "theirs")).status_code == 404         # not this project's
    assert admin.delete(url(two["pcb"], "runs", "done1")).status_code == 200
    assert admin.delete(url(two["pcb"], "runs", "done1")).status_code == 404
    finished = add_job(app, two["pcb"], "finished", evaluation=True)
    running = add_job(app, two["pcb"], "running", evaluation=True)
    assert admin.delete(url(two["pcb"], "evaluations", running)).status_code == 409
    assert admin.delete(url(two["pcb"], "evaluations", finished)).status_code == 200
    assert admin.delete(url(two["pcb"], "evaluations", 99999)).status_code == 404
    history = admin.get("/api/runs", params={"project_id": two["pcb"]["id"]}).json()
    assert [r["id"] for r in history["runs"]] == ["wait1"] and [e["id"] for e in history["evaluations"]] == [running]


def test_deleting_a_project_needs_its_name_and_takes_everything_with_it(app, admin, two):
    add_job(app, two["pcb"], "finished", id="done1")
    with transaction(app.state.sessions) as session:
        session.add(SessionTag(project_id=two["pcb"]["id"], experiment_name="DS_v1", tags=[]))
    pid, root = two["pcb"]["id"], two["roots"]["pcb"]
    refused = admin.delete(f"/api/projects/{pid}")
    assert refused.status_code == 409 and refused.json()["code"] == "PROJECT_HAS_ASSETS" and root.is_dir()
    assert admin.delete(f"/api/projects/{pid}", params={"confirm": "wrong"}).status_code == 409
    assert admin.delete(f"/api/projects/{pid}", params={"confirm": "demo_project"}).status_code == 200
    assert not root.exists() and [p.name for p in root.parent.iterdir()] == []        # no ".deleting" leftovers
    assert admin.get(f"/api/projects/{pid}").status_code == 404
    with transaction(app.state.sessions) as session:
        assert session.query(TrainingJob).count() == 0 and session.query(SessionTag).count() == 0
    assert (two["roots"]["other"] / "datasets/DS").is_dir()                           # the other project is untouched
    assert admin.get("/api/runs", params={"project_id": two["other"]["id"]}).status_code == 200


def test_a_project_with_a_waiting_or_running_run_is_not_deleted(app, admin, two):
    add_job(app, two["pcb"], "waiting", id="wait1", position=1)
    refused = admin.delete(f"/api/projects/{two['pcb']['id']}", params={"confirm": "demo_project"})
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE" and two["roots"]["pcb"].is_dir()


def test_a_failed_project_delete_puts_the_folder_back(app, admin, two, monkeypatch):
    from backend.app.services import asset_service

    def boom(*_args, **_kwargs):
        raise RuntimeError("database trouble")

    monkeypatch.setattr(asset_service, "delete", boom)
    failed = admin.delete(f"/api/projects/{two['pcb']['id']}", params={"confirm": "demo_project"})
    assert failed.status_code == 400 and "database trouble" in failed.json()["error"]
    assert (two["roots"]["pcb"] / "datasets/DS/train/good/g0.png").is_file()
    assert [p.name for p in two["roots"]["pcb"].parent.iterdir()] == ["demo_project"]
    assert admin.get(f"/api/projects/{two['pcb']['id']}").status_code == 200


def test_an_empty_project_is_deleted_without_confirmation(admin, data_root):
    empty = create_project(admin, "Globex", "empty_one")
    assert admin.delete(f"/api/projects/{empty['id']}").status_code == 200
    assert admin.get(f"/api/projects/{empty['id']}").status_code == 404


def test_archived_projects_can_still_be_cleaned_up(admin, two):
    admin.post(f"/api/projects/{two['pcb']['id']}/archive")
    assert admin.delete(url(two["pcb"], "datasets", "DS")).status_code == 200
