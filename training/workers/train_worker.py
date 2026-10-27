"""Queued training worker: python -m training.workers.train_worker --job-id ID

Started by the API's worker launcher, never interactive. Reads the job from
PostgreSQL, runs the shared training execution (which calls
dinomaly_core.runner.train_model), and records the outcome on the job row.
"""

from __future__ import annotations

import os
import traceback
from pathlib import Path

from backend.app.db.engine import transaction
from backend.app.repositories.job_repository import STOPPED_STATUSES, JobRepository, now
from backend.app.storage import ProjectStorage
from training.execution.train import run_training
from training.workers.common import SessionFactory, file_logger, open_database, parse_job_id


def run(job_id: str, sessions: SessionFactory, data_root: Path) -> None:
    """The checkpoint is published into the job's own project's checkpoints folder."""
    with transaction(sessions) as session:
        job = JobRepository(session).get(job_id)
        if job is None:
            return
        config = dict(job.config)
        log = file_logger(Path(job.log_path or "train.log"))
        checkpoints_root = ProjectStorage.at(
            data_root, job.project.client.slug, job.project.slug,
        ).checkpoints.resolve()

    def update(**values) -> bool:
        with transaction(sessions) as session:
            return JobRepository(session).update_unless_stopped(job_id, **values)

    def still_wanted() -> bool:
        with transaction(sessions) as session:
            current = JobRepository(session).get(job_id)
            return current is not None and current.status not in STOPPED_STATUSES

    if not update(status="running", pid=os.getpid()):
        return
    try:
        destination = run_training(config, log, checkpoints_root, still_wanted=still_wanted)
        if destination is None:
            return
        update(status="finished", checkpoint_saved=str(destination), finished_at=now())
        log(f"Checkpoint saved once in Checkpoints: {destination}")
    except Exception as error:  # noqa: BLE001 - every failure is recorded on the job
        if not still_wanted():
            return
        update(status="failed", error=str(error), finished_at=now())
        log(f"Training failed: {error}")
        log(traceback.format_exc())


def main(argv: list[str] | None = None) -> None:
    job_id = parse_job_id("Run one queued Dinomaly training job.", argv)
    settings, sessions, engine = open_database()
    try:
        run(job_id, sessions, settings.paths.data_root)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
