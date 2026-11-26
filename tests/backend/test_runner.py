"""Jobs run by the runner service (workers.mode "runner"): the backend only schedules, the runner claims, reports,
stops and records how each process ended, and a restart of the backend does not touch a running job."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.config_loader import parse_settings
from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob, TrainingJob
from backend.app.main import create_app
from backend.app.services.worker_launcher import WorkerLauncher
from conftest import ORIGIN, create_project, free_gpu, make_ready_dataset, sign_in, write_settings
from training import runner as runner_module
from training.runner import Runner

TRAIN = {"family": "dinov2reg", "size": "small", "total_iters": 10, "batch_size": 2, "image_size": 448,
         "crop_size": 392, "lc": 2, "input_mode": "rgb", "checkpoint_name": "model"}


@pytest.fixture()
def settings(tmp_path, database, data_root):
    """The same settings as everywhere, with the jobs handed to the runner service."""
    written = write_settings(tmp_path, database, data_root)
    written["data"]["workers"] = {"mode": "runner", "heartbeat_timeout_seconds": 30, "claim_timeout_seconds": 60,
                                  "stop_wait_seconds": 1.5, "runner_poll_seconds": 0.05}
    return parse_settings(written["data"], written["path"])


class Process:
    """A worker process the test controls: `code` is what poll() answers (None while it runs)."""

    def __init__(self, pid=None):
        self.pid = pid or os.getpid()   # kill_process_tree never kills the test's own process
        self.code = None

    def poll(self):
        return self.code


class Spawned(list):
    def __call__(self, args, **kwargs):
        process = Process()
        self.append({"args": args, "process": process, **kwargs})
        return process


@pytest.fixture()
def spawned():
    return Spawned()


@pytest.fixture()
def runner(app, settings, spawned):
    return Runner(app.state.sessions, WorkerLauncher(settings, popen=spawned), settings.paths.data_root, settings.workers,
                  runner_id="runner-test")


@pytest.fixture()
def project(admin, data_root):
    created = create_project(admin, "Globex", "demo_project")
    make_ready_dataset(data_root / "Globex/demo_project/datasets", "DS")
    return {"id": created["id"], "dataset": str(data_root / "Globex/demo_project/datasets/DS")}


def start_training(client, project) -> str:
    response = client.post("/api/train", json={**TRAIN, "project_id": project["id"], "dataset_path": project["dataset"]})
    assert response.status_code == 200, response.text
    with transaction(client.app.state.sessions) as session:        # the API record does not show the id
        return session.query(TrainingJob.id).order_by(TrainingJob.created_at.desc()).first()[0]


def row(app, job_id, model=TrainingJob):
    with transaction(app.state.sessions) as session:
        found = session.get(model, job_id)
        return {column: getattr(found, column) for column in
                ("status", "pid", "runner_id", "heartbeat_at", "exit_code", "error", "finished_at")}


def set_row(app, job_id, model=TrainingJob, **values):
    with transaction(app.state.sessions) as session:
        found = session.get(model, job_id)
        for key, value in values.items():
            setattr(found, key, value)


def worker_reports_running(app, job_id, model=TrainingJob):
    """What the worker module does when it starts."""
    set_row(app, job_id, model, status="running")


# -- handing over and claiming -----------------------------------------------------------------------------

def test_the_backend_only_schedules_and_the_runner_starts_the_worker(app, client, project, runner, spawned, launches):
    job_id = start_training(client, project)
    assert launches == []                                                   # the backend started nothing itself
    assert row(app, job_id)["status"] == "starting" and row(app, job_id)["pid"] is None
    assert runner.tick() is None and len(spawned) == 1
    started = spawned[0]
    assert started["args"][-3:] == ["training.workers.train_worker", "--job-id", job_id]
    assert started["start_new_session"] is True
    assert started["env"]["DINOMALY_CHECKPOINT_ROOT"].endswith("Globex/demo_project/checkpoints")
    claimed = row(app, job_id)
    assert claimed["runner_id"] == "runner-test" and claimed["heartbeat_at"] is not None and claimed["pid"] == os.getpid()
    runner.tick()
    assert len(spawned) == 1                                                # claimed once
    second = Runner(app.state.sessions, WorkerLauncher(app.state.settings, popen=spawned), app.state.settings.paths.data_root,
                    app.state.settings.workers, runner_id="another")
    assert second.claim() == []                                             # nobody else takes it
    worker_reports_running(app, job_id)
    assert client.get("/api/job").json()["job"]["status"] == "running"


def test_a_backend_restart_does_not_touch_a_running_job(app, client, project, runner, spawned, settings):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    # A new backend (a deploy) while the job runs: it is still running for the new app, and the runner carries on.
    fresh = create_app(settings, gpu_query=free_gpu, queue_poller=False, live_updates=False)
    with TestClient(fresh, base_url=ORIGIN, headers={"Origin": ORIGIN}) as again:
        sign_in(again, "member@test")
        assert again.get("/api/job").json()["job"]["status"] == "running"
        runner.tick()
        set_row(app, job_id, status="finished", finished_at=datetime.now(timezone.utc))   # the worker records its result
        spawned[0]["process"].code = 0
        runner.tick()
        assert row(app, job_id)["status"] == "finished" and row(app, job_id)["exit_code"] == 0
        assert again.get("/api/job").json()["job"]["status"] == "finished"
    assert runner.children == {}


# -- how a job ends ------------------------------------------------------------------------------------------

def test_a_process_that_dies_without_a_result_is_recorded_failed_with_its_exit_code(app, client, project, runner, spawned):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    spawned[0]["process"].code = -9
    runner.tick()
    ended = row(app, job_id)
    assert ended["status"] == "failed" and ended["exit_code"] == -9 and ended["finished_at"] is not None
    assert "exit code -9, killed by the system, often for lack of memory" in ended["error"]


def test_a_job_whose_runner_stopped_reporting_is_failed_by_the_backend(app, client, project, runner):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    set_row(app, job_id, heartbeat_at=datetime.now(timezone.utc) - timedelta(seconds=120))
    job = client.get("/api/job").json()["job"]
    assert job["status"] == "failed" and "the runner service stopped reporting on it" in job["error"]


def test_a_job_nobody_claims_fails_with_a_clear_reason(app, client, project):
    job_id = start_training(client, project)
    assert client.get("/api/job").json()["job"]["status"] == "starting"     # waiting for the runner: fine
    set_row(app, job_id, started_at=datetime.now(timezone.utc) - timedelta(seconds=600))
    job = client.get("/api/job").json()["job"]
    assert job["status"] == "failed" and job["error"] == "No runner picked up this job: the runner service is not running."


def test_a_new_runner_records_the_jobs_of_the_previous_one_as_ended(app, client, project, runner, settings, spawned):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    restarted = Runner(app.state.sessions, WorkerLauncher(settings, popen=spawned), settings.paths.data_root, settings.workers,
                       runner_id="runner-2")
    assert restarted.recover() == 1
    ended = row(app, job_id)
    assert ended["status"] == "failed" and ended["error"] == "The runner service restarted while this training ran."


def test_the_next_waiting_run_starts_after_the_current_one_ends(app, client, project, runner, spawned):
    first = start_training(client, project)
    second = client.post("/api/train", json={**TRAIN, "project_id": project["id"], "dataset_path": project["dataset"]}).json()
    assert second["queued"]
    runner.tick()
    worker_reports_running(app, first)
    set_row(app, first, status="finished", finished_at=datetime.now(timezone.utc))
    spawned[0]["process"].code = 0
    runner.tick()
    app.state.queue_service.advance()
    assert row(app, second["queued"])["status"] == "starting"
    runner.tick()
    assert [item["args"][-1] for item in spawned] == [first, second["queued"]]


# -- stopping -----------------------------------------------------------------------------------------------

def test_a_stop_is_carried_out_by_the_runner_and_confirmed(app, client, project, runner, spawned, monkeypatch):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    killed = []
    monkeypatch.setattr(runner_module, "STOP_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(runner_module, "end_process", lambda process: (killed.append(process.pid), setattr(process, "code", -15)))
    stop = threading.Event()
    thread = threading.Thread(target=lambda: [runner.tick() for _ in iter(lambda: stop.wait(0.05), True)], daemon=True)
    thread.start()
    try:
        response = client.post("/api/stop", json={})
    finally:
        stop.set()
        thread.join(5)
    assert response.status_code == 200, response.text
    ended = row(app, job_id)
    assert ended["status"] == "stopped" and ended["exit_code"] == -15 and ended["error"] == "Stopped from the training page."
    assert killed == [os.getpid()]                                          # the worker did not stop by itself in time


def test_a_worker_that_stops_by_itself_is_not_killed(app, client, project, runner, spawned, monkeypatch):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    monkeypatch.setattr(runner_module, "end_process", lambda process: pytest.fail("no kill was needed"))

    def tick():
        if row(app, job_id)["status"] == "stopping":
            spawned[0]["process"].code = 0                                  # the worker saw the stop and returned
        runner.tick()

    stop = threading.Event()
    thread = threading.Thread(target=lambda: [tick() for _ in iter(lambda: stop.wait(0.05), True)], daemon=True)
    thread.start()
    try:
        assert client.post("/api/stop", json={}).status_code == 200
    finally:
        stop.set()
        thread.join(5)
    assert row(app, job_id)["status"] == "stopped" and row(app, job_id)["exit_code"] == 0


def test_a_stop_the_runner_does_not_confirm_is_recorded_after_the_wait(app, client, project, runner):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    response = client.post("/api/stop", json={})                           # nobody ticks: no confirmation comes
    assert response.status_code == 200, response.text
    assert row(app, job_id)["status"] == "stopped"


def test_deleting_the_running_experiment_waits_for_the_process_to_end(app, client, project, runner, spawned):
    job_id = start_training(client, project)
    runner.tick()
    worker_reports_running(app, job_id)
    experiment = client.get("/api/job").json()["job"]["experiment_dir"]

    def tick():
        if row(app, job_id)["status"] == "stopping":
            spawned[0]["process"].code = 0
        runner.tick()

    stop = threading.Event()
    thread = threading.Thread(target=lambda: [tick() for _ in iter(lambda: stop.wait(0.05), True)], daemon=True)
    thread.start()
    try:
        response = client.post("/api/delete", json={"experiment_dir": experiment})
    finally:
        stop.set()
        thread.join(5)
    assert response.status_code == 200, response.text
    assert not os.path.exists(experiment)
    with transaction(app.state.sessions) as session:
        assert session.get(TrainingJob, job_id) is None


# -- evaluations --------------------------------------------------------------------------------------------

def test_evaluations_are_run_and_stopped_by_the_runner_too(app, client, project, runner, spawned, data_root):
    output = data_root / "Globex/demo_project/checkpoints/evaluations/m/evaluation_v1"
    output.mkdir(parents=True)
    with transaction(app.state.sessions) as session:
        job = EvaluationJob(project_id=project["id"], status="starting", checkpoint="/x/m.pth", checkpoint_name="m.pth",
                            dataset_path=project["dataset"], output_dir=str(output), log_path=str(output / "test.log"),
                            started_at=datetime.now(timezone.utc))
        session.add(job)
        session.flush()
        evaluation_id = job.id
    runner.tick()
    assert spawned[0]["args"][-3:] == ["training.workers.evaluation_worker", "--job-id", str(evaluation_id)]
    worker_reports_running(app, evaluation_id, EvaluationJob)

    def tick():
        if row(app, evaluation_id, EvaluationJob)["status"] == "stopping":
            spawned[0]["process"].code = 0
        runner.tick()

    stop = threading.Event()
    thread = threading.Thread(target=lambda: [tick() for _ in iter(lambda: stop.wait(0.05), True)], daemon=True)
    thread.start()
    try:
        response = client.post("/api/evaluation/stop", json={})
    finally:
        stop.set()
        thread.join(5)
    assert response.status_code == 200, response.text
    assert row(app, evaluation_id, EvaluationJob)["status"] == "stopped"


def test_ending_a_process_stops_at_term_when_it_is_enough(monkeypatch):
    sent = []
    process = Process(pid=12345)
    monkeypatch.setattr(runner_module.os, "killpg", lambda pid, number: (sent.append(number), setattr(process, "code", -number)))
    runner_module.end_process(process)
    assert sent == [runner_module.signal.SIGTERM]                       # not KILL: it ended (poll() sees it)


def test_a_real_child_is_ended_and_collected(tmp_path):
    import subprocess
    import sys
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    started = __import__("time").monotonic()
    runner_module.end_process(process)
    assert process.poll() == -15 and __import__("time").monotonic() - started < 2
