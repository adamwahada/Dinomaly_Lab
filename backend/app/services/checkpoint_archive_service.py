"""Putting checkpoints away (archiving) and bringing them back.

An archived checkpoint stays exactly where it is on disk, so terminal scripts and earlier evaluations keep
working; the platform only leaves it out of the checkpoints list unless archived ones are asked for.
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import CheckpointArchive


class CheckpointArchiveService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def archived(self, project_id: int) -> dict[str, str]:
        """{checkpoint file name: when it was archived (UTC, ISO)} for a project."""
        with transaction(self.sessions) as session:
            rows = session.execute(select(CheckpointArchive.name, CheckpointArchive.archived_at)
                                   .where(CheckpointArchive.project_id == project_id)).all()
            return {name: when.strftime("%Y-%m-%dT%H:%M:%SZ") for name, when in rows}

    def archive(self, project_id: int, name: str, user_id: int | None) -> None:
        with transaction(self.sessions) as session:
            if session.get(CheckpointArchive, (project_id, name)) is None:
                session.add(CheckpointArchive(project_id=project_id, name=name, archived_by=user_id))

    def unarchive(self, project_id: int, name: str) -> None:
        with transaction(self.sessions) as session:
            session.execute(delete(CheckpointArchive).where(CheckpointArchive.project_id == project_id,
                                                            CheckpointArchive.name == name))
