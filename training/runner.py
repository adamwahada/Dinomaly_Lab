"""The runner service: python -m training.runner

Runs the trainings and evaluations the backend schedules (`workers.mode: runner` in the YAML), in its own
container, so the backend and the web app can be restarted while a job runs. The backend decides what starts and
when, and marks the job `starting`; the runner:

- claims it (one runner per job: SELECT ... FOR UPDATE SKIP LOCKED) and starts the same worker module the backend
  used to start (training/workers/), in its own process group, logging to the job's log;
- reports every few seconds that the process is alive (`heartbeat_at`); the backend takes a job whose reports stop
  as dead;
- ends a job whose status became `stopping` (the worker normally stops by itself when it sees it; the process group
  is ended after a short grace) and records it `stopped`;
- records how each process ended (`exit_code`), and marks a job failed when its process ended without the worker
  recording a result (a crash, out of memory).

One runner is expected. When it starts, jobs claimed by an earlier runner are failed: its processes ended with it.
"""

from __future__ import annotations

import os
import signal
import socket
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, update

from backend.app.config_loader import WorkersConfig, load_settings
from backend.app.db.engine import create_db_engine, session_factory, transaction
from backend.app.db.models import EvaluationJob, TrainingJob
from backend.app.services.worker_launcher import WorkerLauncher
from backend.app.storage import ProjectStorage

ACTIVE = ("starting", "running", "stopping")
KINDS = {"training": (TrainingJob, "train_worker"), "evaluation": (EvaluationJob, "evaluation_worker")}
STOP_GRACE_SECONDS = 3.0
KILL_WAIT_SECONDS = 5.0
HEALTH_FILE = Path(os.environ.get("DINOMALY_RUNNER_HEALTH_FILE", "/tmp/runner-alive"))


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


@dataclass
class Child:
    kind: str
    job_id: str | int
    process: object
    stop_seen: float | None = None
    killed: bool = False


def end_process(process) -> None:
    """TERM, then KILL, the worker's process group. Ended means poll() has an exit code: an ended child stays a
    zombie (and looks alive to a signal check) until it is collected, which poll() does."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + KILL_WAIT_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.1)


class Runner:
    def __init__(self, sessions, launcher: WorkerLauncher, data_root: Path, workers: WorkersConfig,
                 runner_id: str | None = None) -> None:
        self.sessions = sessions
        self.launcher = launcher
        self.data_root = Path(data_root)
        self.workers = workers
        self.id = runner_id or f"{socket.gethostname()}:{os.getpid()}:{int(time.time())}"
        self.children: dict[tuple[str, str | int], Child] = {}

    # -- start-up ------------------------------------------------------------------------------------

    def recover(self) -> int:
        """Jobs an earlier runner claimed ended with it: record that (once, when this runner starts)."""
        settled = 0
        with transaction(self.sessions) as session:
            for kind, (model, _worker) in KINDS.items():
                rows = session.scalars(select(model).where(model.status.in_(ACTIVE), model.runner_id.is_not(None),
                                                           model.runner_id != self.id).with_for_update(of=model))
                for row in rows:
                    if row.status == "stopping":
                        row.status = "stopped"
                    else:
                        row.status = "failed"
                        row.error = row.error or f"The runner service restarted while this {kind} ran."
                    row.finished_at = row.finished_at or now()
                    settled += 1
        return settled

    # -- one round -------------------------------------------------------------------------------------

    def tick(self) -> None:
        self.claim()
        self.reap()
        self.enforce_stops()
        self.heartbeat()

    def claim(self) -> list[tuple[str, str | int]]:
        claimed = []
        for kind, (model, worker) in KINDS.items():
            with transaction(self.sessions) as session:
                rows = list(session.scalars(select(model).where(model.status == "starting", model.runner_id.is_(None))
                                            .with_for_update(of=model, skip_locked=True)))
                plans = []
                for row in rows:
                    row.runner_id, row.heartbeat_at = self.id, now()
                    storage = ProjectStorage.at(self.data_root, row.project.client.slug, row.project.slug)
                    plans.append((row.id, Path(row.log_path), storage))
            for job_id, log_path, storage in plans:
                try:
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    process = self.launcher.spawn(worker, job_id, log_path, storage)
                except Exception as error:  # noqa: BLE001 - the job records why it could not start
                    self._finish(model, job_id, status="failed", error=f"The runner could not start the {kind}: {error}")
                    continue
                self.children[(kind, job_id)] = Child(kind, job_id, process)
                with transaction(self.sessions) as session:  # the worker sets `running` and its pid when it starts
                    session.execute(update(model).where(model.id == job_id, model.pid.is_(None)).values(pid=process.pid))
                claimed.append((kind, job_id))
        return claimed

    def heartbeat(self) -> None:
        for kind, (model, _worker) in KINDS.items():
            ids = [child.job_id for child in self.children.values() if child.kind == kind]
            if ids:
                with transaction(self.sessions) as session:
                    session.execute(update(model).where(model.id.in_(ids)).values(heartbeat_at=now()))
        try:
            HEALTH_FILE.write_text(str(time.time()))
        except OSError:
            pass

    def reap(self) -> None:
        for key, child in list(self.children.items()):
            code = child.process.poll()
            if code is None:
                continue
            model = KINDS[child.kind][0]
            with transaction(self.sessions) as session:
                row = session.scalars(select(model).where(model.id == child.job_id).with_for_update(of=model)).first()
                if row is not None:
                    row.exit_code, row.heartbeat_at = code, now()
                    if row.status == "stopping":
                        row.status, row.finished_at = "stopped", row.finished_at or now()
                    elif row.status in ("starting", "running"):  # ended without recording a result
                        row.status, row.finished_at = "failed", row.finished_at or now()
                        row.error = row.error or (f"The {child.kind} process ended unexpectedly (exit code {code}"
                                                  f"{', killed by the system, often for lack of memory' if code in (-9, 137) else ''}).")
            del self.children[key]

    def enforce_stops(self) -> None:
        for child in self.children.values():
            model = KINDS[child.kind][0]
            with transaction(self.sessions) as session:
                row = session.get(model, child.job_id)
                wanted_stop = row is None or row.status in ("stopping", "stopped")
            if not wanted_stop:
                continue
            child.stop_seen = child.stop_seen or time.monotonic()
            if not child.killed and time.monotonic() - child.stop_seen >= STOP_GRACE_SECONDS:
                end_process(child.process)  # the worker did not stop by itself in time
                child.killed = True

    def _finish(self, model, job_id, **values) -> None:
        with transaction(self.sessions) as session:
            session.execute(update(model).where(model.id == job_id).values(finished_at=now(), **values))

    # -- the service ---------------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> None:
        settled = self.recover()
        print(f"[runner] {self.id} started; {settled} job(s) of an earlier runner recorded as ended", flush=True)
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep serving; the error is in the container log
                traceback.print_exc()
            stop.wait(self.workers.runner_poll_seconds)


def main() -> None:
    settings = load_settings()
    engine = create_db_engine(settings.database)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        Runner(session_factory(engine), WorkerLauncher(settings), settings.paths.data_root, settings.workers).run(stop)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
