"""Training queue lifecycle: queue, launch when the GPU is ready, stop, delete.

Every change runs in one transaction that first locks the queue row, so two
requests (or the background poller) can never launch two runs.
"""

from __future__ import annotations

import secrets
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from backend.app.config_loader import Settings
from backend.app.db.engine import transaction
from backend.app.db.models import TrainingJob
from backend.app.repositories.job_repository import ACTIVE_STATUSES, JobRepository, now
from backend.app.services.gpu_service import GpuService
from backend.app.services.project_service import ProjectError, ProjectScope, ProjectService, project_scope
from backend.app.services.worker_launcher import WorkerLauncher, kill_process_tree, pid_alive, wait_until
from dataset_ops.layout import inside
from training.execution.train import (
    checkpoint_files, clean_checkpoint_stem, create_run, read_json, unique_checkpoint_stem, validate_run,
)


def iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def tail_text(path: Path, max_lines: int = 120) -> str:
    if not path.is_file():
        return ""
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, size - 65536))
        data = handle.read().decode(errors="replace")
    return "\n".join(data.splitlines()[-max_lines:])


def user_attribution(user: dict | None) -> dict:
    """Who did it, as stored on jobs, tags and run configs. Records written
    before e-mail logins hold the old username here; newer ones the e-mail."""
    if not user:
        return {"username": "unknown", "fullName": "Unknown"}
    return {
        "username": str(user.get("email") or "unknown"),
        "fullName": str(user.get("name") or user.get("email") or "Unknown"),
    }


# -- API shapes (the legacy JSON records, plus the project) --------------------------------


def project_summary(project) -> dict | None:
    """The owning project of a job row, for labels and filters."""
    if project is None:
        return None
    return {"id": project.id, "name": project.name, "client_id": project.client_id,
            "client_name": project.client.name}


def job_record(job: TrainingJob) -> dict:
    record = {
        "status": job.status,
        "pid": job.pid,
        "experiment_dir": job.experiment_dir,
        "log_path": job.log_path,
        "progress_path": job.progress_path,
        "checkpoint_copy": job.checkpoint_copy,
        "checkpoint_name": job.checkpoint_name,
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "error": job.error,
        "config": job.config,
        "created_by": job.created_by,
        "queue_job_id": job.id,
        "project": project_summary(job.project),
    }
    if job.checkpoint_saved:
        record["checkpoint_saved"] = job.checkpoint_saved
    return record


def decorate_job(record: dict | None) -> dict | None:
    if not record:
        return None
    record = dict(record)
    record["progress"] = read_json(Path(record["progress_path"])) if record.get("progress_path") else None
    record["log_tail"] = tail_text(Path(record["log_path"]), 120) if record.get("log_path") else ""
    return record


def job_active(record: dict | None) -> bool:
    return bool(record and record.get("status") in ACTIVE_STATUSES)


def queue_job_summary(job: TrainingJob) -> dict:
    config = job.config or {}
    return {
        "id": job.id,
        "project": project_summary(job.project),
        "status": job.status,
        "created_at": iso(job.created_at),
        "created_by": job.created_by or {},
        "dataset_path": config.get("dataset_path"),
        "dataset": Path(str(config.get("dataset_path") or "")).name,
        "backbone": config.get("backbone"),
        "family": config.get("family"),
        "size": config.get("size"),
        "requested_checkpoint_name": job.requested_checkpoint_name or config.get("requested_checkpoint_name"),
        "checkpoint_name": job.resolved_checkpoint_name or config.get("checkpoint_name"),
        "total_iters": config.get("total_iters"),
        "batch_size": config.get("batch_size"),
        "image_size": config.get("image_size"),
        "crop_size": config.get("crop_size"),
        "lc": config.get("lc", 2),
        "input_mode": config.get("input_mode"),
        "dropout": config.get("dropout"),
        "loose_ratio": config.get("loose_ratio"),
        "seed": config.get("seed"),
        "workers": config.get("workers"),
        "config": config,
    }


def active_job_summary(record: dict | None) -> dict | None:
    if not job_active(record):
        return None
    config = record.get("config") or {}
    return {
        "status": record.get("status"),
        "started_at": record.get("started_at"),
        "experiment_dir": record.get("experiment_dir"),
        "checkpoint_name": record.get("checkpoint_name") or config.get("checkpoint_name"),
        "dataset_path": config.get("dataset_path"),
        "dataset": Path(str(config.get("dataset_path") or "")).name,
        "backbone": config.get("backbone"),
        "created_by": record.get("created_by") or config.get("created_by"),
        "queue_job_id": record.get("queue_job_id"),
        "project": record.get("project"),
        "progress": record.get("progress"),
        "config": config,
    }


class QueueService:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings, gpu: GpuService,
                 launcher: WorkerLauncher, projects: ProjectService) -> None:
        self.sessions = sessions
        self.settings = settings
        self.gpu = gpu
        self.launcher = launcher
        self.projects = projects

    def job_scope(self, job: TrainingJob) -> ProjectScope:
        return project_scope(job.project, self.projects.data_root)

    # -- helpers used inside a locked transaction ------------------------------------------------

    @staticmethod
    def active_job_list(repository: JobRepository) -> list[tuple[int, str, str | None]]:
        jobs = [(job.pid, "training", (job.config or {}).get("dataset_path")) for job in repository.active()]
        jobs += [(job.pid, "evaluation", job.dataset_path) for job in repository.active_evaluations()]
        return [job for job in jobs if job[0]]

    def readiness(self, repository: JobRepository, config: dict | None = None) -> dict:
        return self.gpu.readiness(config, active_jobs=self.active_job_list(repository))

    def _refresh(self, repository: JobRepository) -> TrainingJob | None:
        """Mark the current run failed if its worker died. Returns the current job."""
        job = repository.current()
        reason = self.launcher.dead_reason(job, "The training process stopped before it finished.") if job else None
        if reason:
            job.status = "failed"
            job.error = job.error or reason
            job.finished_at = job.finished_at or now()
            repository.session.flush()
            return job
        return job

    def reserved_stems(self, repository: JobRepository, scope: ProjectScope,
                       exclude_id: str | None = None) -> set[str]:
        """Checkpoint names taken in this project: files, running and queued runs."""
        reserved = checkpoint_files(scope.storage.checkpoints)
        for job in repository.active():
            if job.project_id != scope.id:
                continue
            if job.checkpoint_name:
                reserved.add(Path(job.checkpoint_name).stem if job.checkpoint_name.lower().endswith(".pth")
                             else job.checkpoint_name)
        for job in repository.queued_jobs():
            if job.id == exclude_id or job.project_id != scope.id:
                continue
            value = (job.resolved_checkpoint_name or job.requested_checkpoint_name
                     or (job.config or {}).get("checkpoint_name") or "").strip()
            if value:
                reserved.add(Path(value).stem if value.lower().endswith(".pth") else value)
        return reserved

    def _launch(self, repository: JobRepository, job: TrainingJob) -> TrainingJob:
        scope = self.job_scope(job)
        storage = scope.storage.ensure()
        checkpoints = storage.checkpoints.resolve()
        reserved = self.reserved_stems(repository, scope, exclude_id=job.id)
        base = dict(job.config or {})
        requested = job.requested_checkpoint_name or base.get("requested_checkpoint_name") or base.get("checkpoint_name")
        stem = unique_checkpoint_stem(str(requested), reserved)
        destination = inside(checkpoints / f"{stem}.pth", checkpoints)
        base.update({
            "checkpoint_name": stem,
            "checkpoint_copy": str(destination),
            "requested_checkpoint_name": clean_checkpoint_stem(str(requested)),
        })
        config = create_run(base, storage.experiments.resolve(), command="dashboard", created_by=job.created_by)
        experiment = Path(config["experiment_dir"])
        job.config = config
        job.position = None
        job.status = "starting"
        job.experiment_dir = str(experiment)
        job.log_path = str(experiment / "train.log")
        job.progress_path = config["progress_path"]
        job.checkpoint_copy = config["checkpoint_copy"]
        job.checkpoint_name = config["checkpoint_name"]
        job.resolved_checkpoint_name = stem
        job.started_at = now()
        repository.session.flush()
        repository.set_current(job.id)
        pid = self.launcher.start("train_worker", job.id, experiment / "train.log", storage=storage)
        if pid is not None:  # started here; with the runner service the job stays `starting` until it claims it
            job.pid = pid
            job.status = "running"
        repository.session.flush()
        return job

    def _try_advance(self, repository: JobRepository) -> TrainingJob | None:
        self._refresh(repository)
        if repository.active() or repository.active_evaluations():
            return None
        if repository.queue_state().frozen:
            return None
        eligible = next((job for job in repository.queued_jobs() if job.status == "waiting"), None)
        if eligible is None:
            return None
        if not self.readiness(repository, dict(eligible.config or {}))["ready"]:
            return None
        return self._launch(repository, eligible)

    def _snapshot(self, repository: JobRepository, readiness: dict | None = None) -> dict:
        state = repository.queue_state()
        current = repository.current()
        record = decorate_job(job_record(current)) if current else None
        active = record if job_active(record) else None
        return {
            "frozen": bool(state.frozen),
            "updated_at": iso(state.updated_at),
            "jobs": [queue_job_summary(job) for job in repository.queued_jobs()],
            "active": active_job_summary(active),
            "readiness": readiness or self.readiness(repository, (active or {}).get("config")),
        }

    def _touch(self, repository: JobRepository) -> None:
        repository.lock_queue().updated_at = now()

    # -- public operations --------------------------------------------------------------------

    def snapshot(self) -> dict:
        with transaction(self.sessions) as session:
            return self._snapshot(JobRepository(session))

    def current_job(self, *, advance: bool = True) -> dict | None:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            current = repository.current()
            was_running = current is not None and current.status in ("starting", "running")
            job = self._refresh(repository)
            if advance and was_running and job.status == "failed":
                self._try_advance(repository)
                job = repository.current()
            return decorate_job(job_record(job)) if job else None

    def advance(self) -> dict | None:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            started = self._try_advance(repository)
            return job_record(started) if started else None

    def enqueue(self, payload: dict, user: dict | None, scope: ProjectScope) -> dict:
        """Queue a run of `scope`'s project (resolved with new_assets=True by the caller)."""
        config = validate_run(payload, self.settings.training, scope.storage, self.settings.paths.weights)
        fit = self.gpu.fit_check(config)
        if fit["fits"] is False:  # it would only crash with "CUDA out of memory": say so now, with what would fit
            raise ProjectError(400, "DOES_NOT_FIT", fit["message"])
        created_by = user_attribution(user)
        config["created_by"] = created_by
        config["project"] = scope.provenance()
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            self._touch(repository)
            entry = repository.add(TrainingJob(
                id=secrets.token_hex(8), project_id=scope.id, status="waiting", position=repository.next_position(),
                created_at=now(), created_by=created_by,
                requested_checkpoint_name=config["requested_checkpoint_name"], config=config,
            ))
            started = self._try_advance(repository)
            current = repository.current()
            live = decorate_job(job_record(current)) if current else None
            still_queued = entry.status in ("waiting", "frozen")
            snapshot = self._snapshot(repository, self.readiness(repository, config))
            return {
                "queued": entry.id if still_queued else None,
                "started": bool(started and started.id == entry.id),
                "job": live if job_active(live) else None,
                "queue_job": queue_job_summary(entry) if still_queued else None,
                "queue": snapshot,
            }

    def set_frozen(self, frozen: bool) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            state = repository.lock_queue()
            state.frozen = bool(frozen)
            state.updated_at = now()
            if not frozen:
                self._try_advance(repository)
            return self._snapshot(repository)

    def reorder(self, job_ids: list[str]) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            self._touch(repository)
            queued = {job.id: job for job in repository.queued_jobs()}
            if len(job_ids) != len(set(job_ids)) or set(job_ids) != set(queued):
                raise ValueError("Queue order must include every waiting job exactly once.")
            for position, job_id in enumerate(job_ids, start=1):
                queued[job_id].position = position
            session.flush()
            return self._snapshot(repository)

    def cancel(self, job_id: str) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            self._touch(repository)
            job = next((job for job in repository.queued_jobs() if job.id == job_id), None)
            if job is None:
                raise FileNotFoundError("That waiting job was not found.")
            repository.delete(job.id)
            session.flush()
            return self._snapshot(repository)

    def set_job_frozen(self, job_id: str, frozen: bool) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            self._touch(repository)
            job = next((job for job in repository.queued_jobs() if job.id == job_id), None)
            if job is None:
                raise FileNotFoundError("That waiting job was not found.")
            job.status = "frozen" if frozen else "waiting"
            session.flush()
            if not frozen:
                self._try_advance(repository)
            return self._snapshot(repository)

    def stop(self) -> dict:
        if self.launcher.external:
            job_id = self._request_stop("Stopped from the training page.")
            with transaction(self.sessions) as session:
                repository = JobRepository(session)
                repository.lock_queue()
                self._settle_stop(repository, job_id)
                self._try_advance(repository)
                return decorate_job(job_record(repository.current()))
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.current()
            if job is None or job.status not in ("starting", "running"):
                raise ValueError("No training is running.")
            job.status = "stopping"
            session.flush()
            kill_process_tree(job.pid)
            job.status = "stopped"
            job.finished_at = now()
            job.error = "Stopped from the training page."
            session.flush()
            self._try_advance(repository)
            return decorate_job(job_record(repository.current()))

    # -- stopping a job the runner service runs ------------------------------------------------------------

    def _request_stop(self, error: str, job_id: str | None = None) -> str:
        """Ask the runner to end the current run and wait until it says the process ended (or the wait is over).
        The request is committed first: the runner reads it from the job."""
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.current()
            if job is None or job.status not in ("starting", "running") or (job_id and job.id != job_id):
                raise ValueError("No training is running.")
            job.status, job.error, job_id = "stopping", error, job.id
        wait_until(lambda: self._status(job_id) != "stopping" or self._unclaimed_or_silent(job_id),
                   self.settings.workers.stop_wait_seconds)
        return job_id

    def _status(self, job_id: str) -> str | None:
        with transaction(self.sessions) as session:
            job = JobRepository(session).get(job_id)
            return job.status if job else None

    def _unclaimed_or_silent(self, job_id: str) -> bool:
        """Nobody runs it any more: never claimed, or the runner stopped reporting."""
        with transaction(self.sessions) as session:
            job = JobRepository(session).get(job_id)
            if job is None or job.runner_id is None:
                return True
            return self.launcher.silent(job)

    @staticmethod
    def _settle_stop(repository: JobRepository, job_id: str) -> None:
        """The run is stopped (the runner normally recorded it; if it did not answer, say so here)."""
        job = repository.get(job_id)
        if job is not None and job.status == "stopping":
            job.status = "stopped"
            job.finished_at = now()
            repository.session.flush()

    def delete_experiment(self, payload: dict) -> dict:
        """Stop the current run and delete its experiment folder (only that run's, in its own project)."""
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.current()
            if job is None:
                raise ValueError("This experiment can only be removed while training is still running.")
            experiments = self.job_scope(job).storage.experiments.resolve()
            experiment = inside(Path(payload.get("experiment_dir", "")), experiments)
            if experiment == experiments:
                raise ValueError("That folder cannot be deleted from this page.")
            same_job = bool(job.experiment_dir and Path(job.experiment_dir).resolve() == experiment)
            if not same_job or job.status not in ACTIVE_STATUSES:
                raise ValueError("This experiment can only be removed while training is still running.")
            handed_over = job.id if self.launcher.external else None
            if handed_over is None:
                return self._delete_inline(repository, job, experiment)
        self._request_stop("Deleted from the training page.", handed_over)
        return self._delete_stopped_experiment(handed_over, experiment)

    def _delete_inline(self, repository: JobRepository, job: TrainingJob, experiment: Path) -> dict:
        """The backend's own worker: end it, then remove the folder and the run (inside the caller's transaction)."""
        job.status = "stopping"
        repository.session.flush()
        kill_process_tree(job.pid)
        if experiment.is_dir():
            shutil.rmtree(experiment)
        repository.set_current(None)
        repository.delete(job.id)
        repository.session.flush()
        self._try_advance(repository)
        current = repository.current()
        return {"deleted": str(experiment), "job": decorate_job(job_record(current)) if current else None}

    def _delete_stopped_experiment(self, job_id: str, experiment: Path) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.get(job_id)
            if job is not None and job.status in ACTIVE_STATUSES and job.status != "stopping":
                raise ValueError("The run did not stop, so its experiment was not deleted.")
            if experiment.is_dir():
                shutil.rmtree(experiment)
            if job is not None:
                if repository.current() is not None and repository.current().id == job_id:
                    repository.set_current(None)
                repository.delete(job_id)
            session.flush()
            self._try_advance(repository)
            current = repository.current()
            return {"deleted": str(experiment), "job": decorate_job(job_record(current)) if current else None}

    def project_of_job(self, job_id: str) -> dict | None:
        """The project reference of a queued or running job (None when there is no such job)."""
        with transaction(self.sessions) as session:
            job = JobRepository(session).get(str(job_id))
            return project_summary(job.project) if job is not None else None

    def history(self, project_id: int | None = None, client_id: int | None = None) -> dict:
        with transaction(self.sessions) as session:
            trainings, evaluations = JobRepository(session).history(project_id, client_id)
            return {
                "runs": [{**queue_job_summary(job), "started_at": iso(job.started_at),
                          "finished_at": iso(job.finished_at), "error": job.error,
                          "experiment_dir": job.experiment_dir, "checkpoint_saved": job.checkpoint_saved}
                         for job in trainings],
                "evaluations": [{
                    "id": job.id, "project": project_summary(job.project), "status": job.status,
                    "checkpoint_name": job.checkpoint_name, "dataset_path": job.dataset_path,
                    "output_dir": job.output_dir, "started_at": iso(job.started_at),
                    "finished_at": iso(job.finished_at), "error": job.error, "metrics": job.metrics,
                } for job in evaluations],
            }

    def active_jobs(self) -> list[tuple[int, str, str | None]]:
        with transaction(self.sessions) as session:
            return self.active_job_list(JobRepository(session))
