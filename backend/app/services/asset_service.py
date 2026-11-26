"""Deleting a project's assets: datasets, checkpoints, sessions, run records, and whole projects.

Administrators only (the routes require it). Every delete takes the queue lock first, so it cannot
interleave with a run starting, and refuses what is in use: a dataset, checkpoint or session that a
running or waiting run or a running evaluation is using, and a project with any such run. Deleting
is permanent for files; run and evaluation *records* are separate from the files they describe
(deleting a checkpoint keeps the run that made it as history, and the other way round).
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import AccessDenial, CheckpointArchive, DatasetTrash, EvaluationJob, SessionTag, TrainingJob
from backend.app.repositories.job_repository import ACTIVE_STATUSES, QUEUED_STATUSES, JobRepository
from backend.app.repositories.project_repository import ProjectRepository
from backend.app.repositories.tag_repository import TagRepository
from backend.app.services.checkpoint_service import checkpoint_file
from backend.app.services.project_service import ProjectError, ProjectScope, project_scope
from dataset_ops.layout import inside
from training.execution.evaluate import evaluations_dir

if TYPE_CHECKING:
    from backend.app.services.dataset_service import DatasetService

BUSY = ACTIVE_STATUSES + QUEUED_STATUSES


def tree_stats(path: Path) -> tuple[int, int]:
    """(files, bytes) under `path`, links not followed."""
    files = size = 0
    for current, _dirs, names in os.walk(path):
        for name in names:
            try:
                size += (Path(current) / name).lstat().st_size
                files += 1
            except OSError:
                continue
    return files, size


def single_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not cleaned or cleaned != Path(cleaned).name or cleaned in {".", ".."} or cleaned.startswith("."):
        raise ProjectError(400, "INVALID_NAME", "That is not a valid name.")
    return cleaned


def _inside(child: str | None, folder: Path) -> bool:
    if not child:
        return False
    try:
        Path(child).resolve().relative_to(folder.resolve())
    except (ValueError, OSError):
        return False
    return True


class AssetService:
    def __init__(self, sessions: sessionmaker[Session], data_root: Path) -> None:
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self._busy: set[tuple[int, str]] = set()
        self._busy_lock = threading.Lock()

    # -- helpers ---------------------------------------------------------------------------------

    @contextmanager
    def busy(self, project_id: int, *names: str) -> Iterator[None]:
        """One long operation (a clone, a conversion, a split that replaces, a delete) per dataset name at a time."""
        keys = {(project_id, name.lower()) for name in names}
        with self._busy_lock:
            if keys & self._busy:
                raise ProjectError(409, "DATASET_BUSY", "Another operation on this dataset is still running. "
                                                         "Try again when it has finished.")
            self._busy |= keys
        try:
            yield
        finally:
            with self._busy_lock:
                self._busy -= keys

    @staticmethod
    def _busy_trainings(session: Session, project_id: int) -> list[TrainingJob]:
        return [job for job in session.query(TrainingJob).filter(TrainingJob.project_id == project_id,
                                                                  TrainingJob.status.in_(BUSY))]

    @staticmethod
    def _active_evaluations(session: Session, project_id: int) -> list[EvaluationJob]:
        return [job for job in session.query(EvaluationJob).filter(EvaluationJob.project_id == project_id,
                                                                    EvaluationJob.status.in_(ACTIVE_STATUSES))]

    @staticmethod
    def _in_use(what: str, reason: str) -> ProjectError:
        return ProjectError(409, "IN_USE", f"{what} is in use by {reason}. Stop or cancel it first.")

    def swap_dataset(self, scope: ProjectScope, folder: Path, replacement: Path, token: str) -> Path:
        """Put `replacement` (a folder made beside it) where `folder` is. Takes the queue lock for the two renames
        only, and refuses (nothing changes) when a run or evaluation uses `folder`. Returns where the old folder
        now is, hidden, for the caller to delete."""
        aside = folder.parent / f".replaced-{token}"
        with transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            self._refuse_dataset_in_use(session, scope, folder, folder.name)
            os.rename(folder, aside)
            try:
                os.rename(replacement, folder)
            except OSError:
                os.rename(aside, folder)  # nothing was lost: put the original back
                raise
        return aside

    def _refuse_dataset_in_use(self, session: Session, scope: ProjectScope, folder: Path, name: str) -> None:
        for job in self._busy_trainings(session, scope.id):
            if _inside((job.config or {}).get("dataset_path"), folder):
                raise self._in_use(f"Dataset {name}", "a training run")
        for job in self._active_evaluations(session, scope.id):
            if _inside(job.dataset_path, folder):
                raise self._in_use(f"Dataset {name}", "an evaluation")

    # -- datasets, checkpoints, sessions -----------------------------------------------------------

    def delete_dataset(self, scope: ProjectScope, name: str) -> dict:
        name = single_name(name)
        datasets = scope.storage.datasets
        with self.busy(scope.id, name), transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            link = datasets / name
            if not (link.is_dir() or link.is_symlink()):
                raise ProjectError(404, "DATASET_NOT_FOUND", "That dataset does not exist.")
            if link.is_symlink():
                link.unlink()
                return {"deleted": name, "files": 0, "bytes": 0}
            folder = inside(link, datasets.resolve())
            self._refuse_dataset_in_use(session, scope, folder, name)
            files, size = tree_stats(folder)
            # Its deleted box goes with it (the history of moves and deletions is kept).
            session.execute(delete(DatasetTrash).where(DatasetTrash.project_id == scope.id, DatasetTrash.dataset == folder.name))
            shutil.rmtree(folder)
        return {"deleted": name, "files": files, "bytes": size}

    def split_replacing(self, scope: ProjectScope, service: DatasetService, payload: dict) -> dict:
        """Split a dataset and put the result where the original was: afterwards the dataset has the original's
        name and only the split version exists. The split is made beside it first, out of sight; only the swap
        takes the queue lock, and it is refused (nothing changes) when a run or evaluation uses the original."""
        datasets = scope.storage.datasets.resolve()
        try:
            original = service.resolve_source(payload.get("source"))
        except ValueError:
            raise ProjectError(400, "INVALID_SOURCE", "That folder is not in this project.") from None
        if original.parent != datasets or not original.is_dir():
            raise ProjectError(400, "INVALID_SOURCE", "Only a dataset folder of the project can replace itself.")
        token = secrets.token_hex(4)
        building = datasets / f".splitting-{token}"
        with self.busy(scope.id, original.name):
            try:
                audit = service.split({**payload, "source": str(original), "destination_name": building.name})
                audit["destination"] = str(original)
                audit["replaced_original"] = True
                (building / "source_audit.json").write_text(json.dumps(audit, indent=2) + "\n")
                aside = self.swap_dataset(scope, original, building, token)
            except BaseException:
                shutil.rmtree(building, ignore_errors=True)
                raise
            shutil.rmtree(aside, ignore_errors=True)
        return audit

    def delete_checkpoint(self, scope: ProjectScope, name: str) -> dict:
        root = scope.storage.checkpoints.resolve()
        with transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            try:
                path = checkpoint_file(name, root)
            except (ValueError, FileNotFoundError):
                raise ProjectError(404, "CHECKPOINT_NOT_FOUND", "That checkpoint does not exist.") from None
            for job in self._busy_trainings(session, scope.id):
                names = {Path(str(value)).stem for value in (job.checkpoint_name, job.resolved_checkpoint_name,
                                                              job.requested_checkpoint_name, job.checkpoint_copy) if value}
                if path.stem in names:
                    raise self._in_use(f"Checkpoint {path.name}", "a training run")
            for job in self._active_evaluations(session, scope.id):
                if job.checkpoint_name == path.name:
                    raise self._in_use(f"Checkpoint {path.name}", "an evaluation")
            files, size = 1, path.stat().st_size
            session.execute(delete(CheckpointArchive).where(CheckpointArchive.project_id == scope.id,
                                                            CheckpointArchive.name == path.name))
            path.unlink()
            sidecar = path.with_suffix(".json")
            if sidecar.is_file():
                files += 1
                size += sidecar.stat().st_size
                sidecar.unlink()
            evaluations = evaluations_dir(path, root)  # what was measured for this checkpoint goes with it
            if evaluations.is_dir():
                extra_files, extra_size = tree_stats(evaluations)
                files, size = files + extra_files, size + extra_size
                shutil.rmtree(evaluations)
        return {"deleted": path.name, "files": files, "bytes": size}

    def delete_session(self, scope: ProjectScope, name: str) -> dict:
        name = single_name(name)
        experiments = scope.storage.experiments.resolve()
        with transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            folder = inside(scope.storage.experiments / name, experiments)
            if folder == experiments or not (folder / "config.json").is_file():
                raise ProjectError(404, "SESSION_NOT_FOUND", "That training session does not exist.")
            for job in self._busy_trainings(session, scope.id):
                if _inside(job.experiment_dir, folder):
                    raise self._in_use(f"Session {name}", "a training run")
            files, size = tree_stats(folder)
            shutil.rmtree(folder)
            row = TagRepository(session).get(scope.id, name)
            if row is not None:
                session.delete(row)
        return {"deleted": name, "files": files, "bytes": size}

    # -- run and evaluation records ----------------------------------------------------------------------

    def delete_run(self, scope: ProjectScope, job_id: str) -> dict:
        """The record of a training run (its session folder and checkpoint are separate)."""
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.get(str(job_id))
            if job is None or job.project_id != scope.id:
                raise ProjectError(404, "RUN_NOT_FOUND", "That run does not exist.")
            if job.status in BUSY:
                raise ProjectError(409, "IN_USE", "This run is waiting or running. Cancel or stop it first.")
            repository.delete(job.id)
        return {"deleted": str(job_id)}

    def delete_evaluation(self, scope: ProjectScope, evaluation_id: int) -> dict:
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.get_evaluation(int(evaluation_id))
            if job is None or job.project_id != scope.id:
                raise ProjectError(404, "EVALUATION_NOT_FOUND", "That evaluation does not exist.")
            if job.status in ACTIVE_STATUSES:
                raise ProjectError(409, "IN_USE", "This evaluation is running. Stop it first.")
            session.delete(job)
        return {"deleted": int(evaluation_id)}

    # -- a whole project ---------------------------------------------------------------------------------

    def delete_project(self, project_id: int, confirm: str = "") -> dict:
        """Delete a project, its files and its records. A project that holds anything needs its exact name
        as `confirm`. The folder is renamed aside first, so the records and the files go together or not at all."""
        aside: Path | None = None
        root: Path | None = None
        try:
            with transaction(self.sessions) as session:
                repository = ProjectRepository(session)
                jobs = JobRepository(session)
                jobs.lock_queue()
                project = repository.project(int(project_id))
                if project is None:
                    raise ProjectError(404, "PROJECT_NOT_FOUND", "That project does not exist.")
                storage = project_scope(project, self.data_root).storage
                counts = repository.record_counts([project.id])[project.id]
                holds_data = any(counts.values()) or storage.has_files()
                if holds_data and confirm != project.name:
                    raise ProjectError(409, "PROJECT_HAS_ASSETS",
                                       "This project holds datasets, checkpoints, runs or tags. "
                                       "Type its exact name to delete it with everything in it.")
                if self._busy_trainings(session, project.id) or self._active_evaluations(session, project.id):
                    raise ProjectError(409, "IN_USE", "A run or evaluation of this project is waiting or running. "
                                                      "Stop or cancel it first.")
                root = storage.root
                if root.is_dir():
                    aside = root.parent / f".deleting-{project.slug}-{secrets.token_hex(4)}"
                    os.rename(root, aside)
                for model in (TrainingJob, EvaluationJob, SessionTag, AccessDenial, CheckpointArchive):
                    session.execute(delete(model).where(model.project_id == project.id))
                session.delete(project)
                session.flush()
                summary = {"deleted": project.name, "records": sum(counts.values())}
        except BaseException:
            if aside is not None and root is not None and aside.exists() and not root.exists():
                os.rename(aside, root)  # nothing was lost: put the folder back
            raise
        if aside is not None:
            shutil.rmtree(aside, ignore_errors=True)
        return summary
