"""PostgreSQL persistence for session tags, keyed by project and experiment folder name."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.app.db.models import SessionTag


class TagRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, project_id: int, experiment_name: str) -> SessionTag | None:
        return self.session.get(SessionTag, (project_id, experiment_name))

    def all(self, project_id: int) -> dict[str, SessionTag]:
        rows = self.session.scalars(select(SessionTag).where(SessionTag.project_id == project_id))
        return {row.experiment_name: row for row in rows}

    def put(self, project_id: int, experiment_name: str, tags: list[str], updated_at: datetime,
            updated_by: dict | None) -> None:
        values = {"tags": tags, "updated_at": updated_at, "updated_by": updated_by}
        self.session.execute(
            insert(SessionTag).values(project_id=project_id, experiment_name=experiment_name, **values)
            .on_conflict_do_update(index_elements=["project_id", "experiment_name"], set_=values)
        )
