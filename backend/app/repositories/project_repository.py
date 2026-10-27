"""PostgreSQL persistence for clients and projects."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.app.db.models import Client, EvaluationJob, Project, SessionTag, TrainingJob


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class ProjectRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # -- clients ---------------------------------------------------------------------------

    def clients(self, query: str = "", status: str | None = None) -> list[tuple[Client, int, int]]:
        """Clients by name with (all projects, active projects), in one query."""
        counts = (
            select(Project.client_id, func.count().label("total"),
                   func.count().filter(Project.status == "active").label("active"))
            .group_by(Project.client_id).subquery()
        )
        statement = (
            select(Client, func.coalesce(counts.c.total, 0), func.coalesce(counts.c.active, 0))
            .outerjoin(counts, counts.c.client_id == Client.id)
            .order_by(func.lower(Client.name))
        )
        if query:
            statement = statement.where(Client.name.ilike(_like(query), escape="\\"))
        if status:
            statement = statement.where(Client.status == status)
        return [(client, int(total), int(active)) for client, total, active in self.session.execute(statement)]

    def client(self, client_id: int, *, lock: bool = False) -> Client | None:
        if lock:
            return self.session.scalars(select(Client).where(Client.id == client_id).with_for_update(of=Client)).first()
        return self.session.get(Client, client_id)

    def client_named(self, name: str) -> Client | None:
        return self.session.scalars(select(Client).where(func.lower(Client.name) == name.lower())).first()

    def client_slugs(self) -> set[str]:
        return {slug.lower() for slug in self.session.scalars(select(Client.slug))}

    def add(self, row: Client | Project) -> Client | Project:
        self.session.add(row)
        self.session.flush()
        return row

    def delete(self, row: Client | Project) -> None:
        self.session.delete(row)
        self.session.flush()

    # -- projects ------------------------------------------------------------------------------

    def projects(self, client_id: int | None = None, query: str = "", status: str | None = None) -> list[Project]:
        statement = select(Project).join(Project.client).order_by(func.lower(Client.name), func.lower(Project.name))
        if client_id is not None:
            statement = statement.where(Project.client_id == client_id)
        if query:
            pattern = _like(query)
            statement = statement.where(or_(Project.name.ilike(pattern, escape="\\"),
                                            Client.name.ilike(pattern, escape="\\")))
        if status:
            statement = statement.where(Project.status == status)
        return list(self.session.scalars(statement).unique())

    def project(self, project_id: int) -> Project | None:
        return self.session.get(Project, project_id)

    def project_named(self, client_id: int, name: str) -> Project | None:
        statement = select(Project).where(Project.client_id == client_id, func.lower(Project.name) == name.lower())
        return self.session.scalars(statement).first()

    def project_slugs(self, client_id: int) -> set[str]:
        return {slug.lower() for slug in self.session.scalars(select(Project.slug).where(Project.client_id == client_id))}

    def record_counts(self, project_ids: list[int]) -> dict[int, dict[str, int]]:
        """Training runs, evaluations and tagged sessions per project (one query per table)."""
        counts = {project_id: {"runs": 0, "evaluations": 0, "tags": 0} for project_id in project_ids}
        if not project_ids:
            return counts
        for key, model in (("runs", TrainingJob), ("evaluations", EvaluationJob), ("tags", SessionTag)):
            statement = (select(model.project_id, func.count()).where(model.project_id.in_(project_ids))
                         .group_by(model.project_id))
            for project_id, count in self.session.execute(statement):
                counts[project_id][key] = int(count)
        return counts
