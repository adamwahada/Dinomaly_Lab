"""Reading a run's or an evaluation's log from the dashboard: only the project's own files, tail or whole."""

from __future__ import annotations

import pytest

from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob
from backend.app.services import log_service
from conftest import create_project
from test_deletes import add_job


@pytest.fixture()
def world(app, client, admin, data_root):
    pcb = create_project(admin, "Globex", "demo_project")
    other = create_project(admin, "Acme", "welding")
    experiments = data_root / "Globex/demo_project/experiments"
    session = experiments / "PARTS_A_v1"
    session.mkdir(parents=True)
    log = session / "train.log"
    log.write_text("starting\nTraining failed: CUDA out of memory.\n")
    job = add_job(app, pcb, "failed", log_path=str(log), experiment_dir=str(session), error="CUDA out of memory.")
    return {"pcb": pcb, "other": other, "job": job, "log": log, "experiments": experiments, "data_root": data_root}


def get_log(who, project, job, **params):
    return who.get(f"/api/projects/{project['id']}/runs/{job}/log", params=params)


def test_a_member_reads_the_end_of_a_run_log(client, world):
    response = get_log(client, world["pcb"], world["job"])
    assert response.status_code == 200
    body = response.json()
    assert body["text"].endswith("Training failed: CUDA out of memory.\n") and body["truncated"] is False and body["name"] == "train.log"


def test_a_long_log_shows_its_end_from_a_line_start_and_downloads_whole(client, world, monkeypatch):
    world["log"].write_text("".join(f"line {n}\n" for n in range(5000)))
    monkeypatch.setattr(log_service, "TAIL_BYTES", 1000)
    monkeypatch.setattr(log_service.LogService.tail, "__defaults__", (1000,))
    body = get_log(client, world["pcb"], world["job"]).json()
    assert body["truncated"] is True and body["text"].startswith("line ") and body["text"].endswith("line 4999\n")
    assert len(body["text"]) <= 1000 and body["size"] == world["log"].stat().st_size
    whole = get_log(client, world["pcb"], world["job"], download="1")
    assert whole.status_code == 200 and whole.content == world["log"].read_bytes()
    assert whole.headers["content-disposition"].startswith("attachment") and "train.log" in whole.headers["content-disposition"]


def test_records_of_the_older_layout_find_their_log_in_this_project(client, app, world):
    legacy = add_job(app, world["pcb"], "finished", id="legacy-1", log_path="/app/experiments/PARTS_A_v1/train.log",
                     experiment_dir="/app/experiments/PARTS_A_v1")
    assert get_log(client, world["pcb"], legacy).json()["text"].startswith("starting")


def test_a_record_pointing_outside_the_project_reads_nothing(client, app, world, tmp_path):
    secret = tmp_path / "secret.log"
    secret.write_text("password=hunter2\n")
    outside = add_job(app, world["pcb"], "failed", id="evil-1", log_path=str(secret), experiment_dir=str(tmp_path))
    response = get_log(client, world["pcb"], outside)
    assert response.status_code == 404 and response.json()["code"] == "LOG_NOT_FOUND" and "hunter2" not in response.text
    other_project = add_job(app, world["pcb"], "failed", id="cross-1",
                            log_path=str(world["data_root"] / "Acme/welding/experiments/x/train.log"))
    assert get_log(client, world["pcb"], other_project).status_code == 404


def test_a_run_is_only_read_through_its_own_project_and_by_accounts_that_may(client, admin, world):
    assert get_log(client, world["other"], world["job"]).status_code == 404
    assert get_log(client, world["pcb"], "nothing").status_code == 404
    people = {user["email"]: user["id"] for user in admin.get("/api/admin/users").json()["users"]}
    assert admin.put(f"/api/admin/users/{people['member@test']}/access",
                     json={"deniedClients": [world["pcb"]["clientId"]], "deniedProjects": []}).status_code == 200
    assert get_log(client, world["pcb"], world["job"]).status_code == 403


def test_a_run_without_a_log_says_so(client, app, world):
    nolog = add_job(app, world["pcb"], "failed", id="nolog-1", experiment_dir=str(world["experiments"] / "missing"))
    response = get_log(client, world["pcb"], nolog)
    assert response.status_code == 404 and "no log" in response.json()["error"]


def test_an_evaluation_log_is_read_the_same_way(client, app, world, data_root):
    folder = data_root / "Globex/demo_project/checkpoints/evaluations/model/evaluation_v1"
    folder.mkdir(parents=True)
    (folder / "evaluation.log").write_text("Image AUROC 0.9\n")
    with transaction(app.state.sessions) as session:
        session.query(EvaluationJob).delete()
    evaluation = add_job(app, world["pcb"], "finished", evaluation=True)
    with transaction(app.state.sessions) as session:
        session.get(EvaluationJob, evaluation).log_path = "/app/checkpoints/evaluations/model/evaluation_v1/evaluation.log"
    response = client.get(f"/api/projects/{world['pcb']['id']}/evaluations/{evaluation}/log")
    assert response.status_code == 200 and response.json()["text"] == "Image AUROC 0.9\n"
    assert client.get(f"/api/projects/{world['other']['id']}/evaluations/{evaluation}/log").status_code == 404
