"""Queued evaluation worker: python -m training.workers.evaluation_worker --job-id ID

Runs the shared evaluation execution (dinomaly_core.runner.evaluate_model) for
one evaluation job and records the outcome on its row.
"""

from __future__ import annotations

import json
import os
import traceback
from pathlib import Path

from backend.app.db.engine import transaction
from backend.app.repositories.job_repository import STOPPED_STATUSES, JobRepository, now
from training.execution.evaluate import WORKER_OVERRIDES, run_evaluation, run_visualization
from training.workers.common import SessionFactory, file_logger, open_database, parse_job_id


def json_safe(value):
    return json.loads(json.dumps(value, default=lambda item: item.item() if hasattr(item, "item") else str(item)))


def run(job_id: int, sessions: SessionFactory) -> None:
    with transaction(sessions) as session:
        job = JobRepository(session).get_evaluation(job_id)
        if job is None:
            return
        checkpoint, dataset, output_dir = job.checkpoint, job.dataset_path, Path(job.output_dir)
        log = file_logger(Path(job.log_path))

    def update(**values) -> bool:
        with transaction(sessions) as session:
            return JobRepository(session).update_evaluation_unless_stopped(job_id, **values)

    def stopped() -> bool:
        with transaction(sessions) as session:
            current = JobRepository(session).get_evaluation(job_id)
            return current is None or current.status in STOPPED_STATUSES

    if not update(status="running", pid=os.getpid()):
        return
    try:
        log(f"Checkpoint: {checkpoint}")
        log(f"Dataset: {dataset}")
        overrides = dict(WORKER_OVERRIDES)
        try:  # what was chosen when the job was started is in its config.json
            chosen = json.loads((output_dir / "config.json").read_text())
        except (OSError, ValueError):
            chosen = {}
        if chosen.get("postprocess"):  # the optional post-processing chosen for this run (evaluation and visualisation alike)
            overrides["postprocess"] = chosen["postprocess"]
        if chosen.get("visualize"):  # a visualisation: pictures of the test images, not metrics
            metrics = run_visualization(checkpoint, dataset, output_dir, chosen["visualize"], overrides, log)
        else:
            metrics = run_evaluation(checkpoint, dataset, output_dir, overrides, log)
        if stopped():
            return
        update(status="finished", metrics=json_safe(metrics), finished_at=now())
        log("Evaluation complete")
    except Exception as error:  # noqa: BLE001 - every failure is recorded on the job
        if stopped():
            return
        update(status="failed", error=str(error), finished_at=now())
        log(f"Evaluation failed: {error}")
        log(traceback.format_exc())


def main(argv: list[str] | None = None) -> None:
    job_id = int(parse_job_id("Run one Dinomaly evaluation job.", argv))
    _settings, sessions, engine = open_database()
    try:
        run(job_id, sessions)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
