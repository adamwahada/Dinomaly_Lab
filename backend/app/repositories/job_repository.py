"""PostgreSQL persistence for the training queue, training jobs, and evaluations."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.app.db.models import EvaluationJob, Project, QueueState, TrainingJob

ACTIVE_STATUSES = ("starting", "running", "stopping")
QUEUED_STATUSES = ("waiting", "frozen")
STOPPED_STATUSES = ("stopping", "stopped")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class JobRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # -- queue --------------------------------------------------------------------------

    def lock_queue(self) -> QueueState:
        """Lock the queue row for this transaction; every queue change goes through it."""
        self.session.execute(
            insert(QueueState).values(id=1, frozen=False, updated_at=now()).on_conflict_do_nothing()
        )
        return self.session.scalars(select(QueueState).where(QueueState.id == 1).with_for_update()).one()

    def queue_state(self) -> QueueState:
        state = self.session.get(QueueState, 1)
        return state or QueueState(id=1, frozen=False, updated_at=now())

    def queued_jobs(self) -> list[TrainingJob]:
        query = select(TrainingJob).where(TrainingJob.status.in_(QUEUED_STATUSES)).order_by(TrainingJob.position)
        return list(self.session.scalars(query))

    def next_position(self) -> int:
        return (self.session.scalar(select(func.max(TrainingJob.position))) or 0) + 1

    # -- training jobs -----------------------------------------------------------------------

    def add(self, job: TrainingJob) -> TrainingJob:
        self.session.add(job)
        self.session.flush()
        return job

    def get(self, job_id: str) -> TrainingJob | None:
        return self.session.get(TrainingJob, job_id)

    def current(self) -> TrainingJob | None:
        """The most recently launched training job, as current_job.json held."""
        job_id = self.queue_state().current_job_id
        return self.get(job_id) if job_id else None

    def set_current(self, job_id: str | None) -> None:
        self.lock_queue().current_job_id = job_id

    def active(self) -> list[TrainingJob]:
        return list(self.session.scalars(select(TrainingJob).where(TrainingJob.status.in_(ACTIVE_STATUSES))))

    def history(self, project_id: int | None = None, client_id: int | None = None,
                limit: int = 500) -> tuple[list[TrainingJob], list[EvaluationJob]]:
        """Training and evaluation jobs of a project (or of a client's projects), newest first."""
        def scoped(statement, model):
            if project_id is not None:
                statement = statement.where(model.project_id == project_id)
            if client_id is not None:
                statement = statement.where(model.project_id.in_(select(Project.id).where(Project.client_id == client_id)))
            return statement

        trainings = scoped(select(TrainingJob), TrainingJob).order_by(
            func.coalesce(TrainingJob.started_at, TrainingJob.created_at).desc()).limit(limit)
        evaluations = scoped(select(EvaluationJob).where(EvaluationJob.kind == "evaluation"), EvaluationJob).order_by(
            EvaluationJob.started_at.desc()).limit(limit)
        return list(self.session.scalars(trainings)), list(self.session.scalars(evaluations))

    def delete(self, job_id: str) -> None:
        self.session.execute(delete(TrainingJob).where(TrainingJob.id == job_id))

    def update_unless_stopped(self, job_id: str, **values) -> bool:
        """Worker status updates never overwrite a stop requested by the API."""
        result = self.session.execute(
            update(TrainingJob)
            .where(TrainingJob.id == job_id, TrainingJob.status.not_in(STOPPED_STATUSES))
            .values(**values)
        )
        return result.rowcount == 1

    # -- evaluations ---------------------------------------------------------------------------

    def add_evaluation(self, job: EvaluationJob) -> EvaluationJob:
        self.session.add(job)
        self.session.flush()
        return job

    def get_evaluation(self, job_id: int) -> EvaluationJob | None:
        return self.session.get(EvaluationJob, job_id)

    def current_evaluation(self) -> EvaluationJob | None:
        query = select(EvaluationJob).order_by(EvaluationJob.started_at.desc(), EvaluationJob.id.desc()).limit(1)
        return self.session.scalars(query).first()

    def active_evaluations(self) -> list[EvaluationJob]:
        return list(self.session.scalars(select(EvaluationJob).where(EvaluationJob.status.in_(ACTIVE_STATUSES))))

    def update_evaluation_unless_stopped(self, job_id: int, **values) -> bool:
        result = self.session.execute(
            update(EvaluationJob)
            .where(EvaluationJob.id == job_id, EvaluationJob.status.not_in(STOPPED_STATUSES))
            .values(**values)
        )
        return result.rowcount == 1
