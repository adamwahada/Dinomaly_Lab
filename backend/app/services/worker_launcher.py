"""Start and stop worker processes for queued training and evaluation jobs.

Two ways to run them (`workers.mode` in the YAML):

- WorkerLauncher ("inline"): the backend starts each worker as its own child process. Restarting the backend
  stops them.
- RunnerHandoff ("runner"): the backend only marks the job `starting`; the runner service (training/runner.py)
  claims it, starts the same worker module, reports every few seconds that it is alive, and carries out stops.
  The backend and the web app can then be restarted while a job runs.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from backend.app.config_loader import CONFIG_ENV, PROJECT_ROOT, Settings, WorkersConfig


def runtime_environment(settings: Settings) -> dict[str, str]:
    """Settings every worker reads from the environment."""
    environment = {"DINOMALY_WEIGHTS_DIR": str(settings.paths.weights)}
    if settings.source is not None:
        environment[CONFIG_ENV] = str(settings.source)
    return environment


def project_environment(storage) -> dict[str, str]:
    """The job's project folders, for the core training code's defaults (ProjectStorage)."""
    return {
        "DINOMALY_CHECKPOINT_ROOT": str(storage.checkpoints),
        "DINOMALY_EXPERIMENTS_ROOT": str(storage.experiments),
    }


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def wait_until(done, seconds: float, step: float = 0.25) -> bool:
    """Call `done()` until it is true or `seconds` have passed."""
    deadline = time.monotonic() + seconds
    while True:
        if done():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)


def kill_process_tree(pid: int | None) -> None:
    """TERM, then KILL, the worker's process group."""
    if not pid or pid == os.getpid() or not pid_alive(pid):
        return
    for signal in (15, 9):
        try:
            os.killpg(int(pid), signal)
        except ProcessLookupError:
            return
        except PermissionError:
            try:
                os.kill(int(pid), signal)
            except ProcessLookupError:
                return
        for _ in range(20):
            if not pid_alive(pid):
                return
            time.sleep(0.25)


class WorkerLauncher:
    external = False  # the backend owns the processes

    def __init__(self, settings: Settings, popen=subprocess.Popen) -> None:
        self.environment = runtime_environment(settings)
        self.popen = popen

    def spawn(self, worker: str, job_id: str | int, log_path: Path, storage=None):
        """Run `python -m training.workers.<worker> --job-id <id>`, logging to `log_path`, in its own process group.
        `storage` (the job's ProjectStorage) points the core code's default folders at the project."""
        environment = {**self.environment, **(project_environment(storage) if storage is not None else {})}
        with open(log_path, "a") as log_handle:
            return self.popen(
                [sys.executable, "-m", f"training.workers.{worker}", "--job-id", str(job_id)],
                cwd=str(PROJECT_ROOT),
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={**os.environ, **environment},
            )

    def start(self, worker: str, job_id: str | int, log_path: Path, storage=None) -> int:
        process = self.spawn(worker, job_id, log_path, storage)
        # Reap the worker when it exits so its pid is not mistaken for a live one.
        threading.Thread(target=process.wait, name=f"reap-{worker}-{job_id}", daemon=True).start()
        return process.pid

    def dead_reason(self, job, default: str) -> str | None:
        """Why a running job's worker is gone, or None while it lives."""
        if job.status == "running" and not pid_alive(job.pid):
            return default
        return None

    def stop(self, job) -> None:
        kill_process_tree(job.pid)


class RunnerHandoff:
    """The runner service runs the jobs; the backend only hands them over (status `starting`) and reads the
    runner's reports."""

    external = True

    def __init__(self, workers: WorkersConfig) -> None:
        self.workers = workers

    def start(self, worker: str, job_id: str | int, log_path: Path, storage=None) -> None:
        return None  # the runner claims `starting` jobs and fills in the process

    def silent(self, job) -> bool:
        """The runner claimed the job but stopped reporting on it."""
        now = datetime.now(timezone.utc)
        return job.runner_id is not None and (
            job.heartbeat_at is None or (now - job.heartbeat_at).total_seconds() > self.workers.heartbeat_timeout_seconds)

    def dead_reason(self, job, default: str) -> str | None:
        if job.status not in ("starting", "running"):
            return None
        if job.runner_id is None:
            since = job.started_at or datetime.now(timezone.utc)
            if (datetime.now(timezone.utc) - since).total_seconds() > self.workers.claim_timeout_seconds:
                return "No runner picked up this job: the runner service is not running."
            return None
        if self.silent(job):
            return f"{default} (the runner service stopped reporting on it)"
        return None

    def stop(self, job) -> None:
        return None  # the runner sees the stop on the job and ends the process
