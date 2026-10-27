"""Who may see which clients and projects.

Everybody has access to everything by default. An administrator can take projects, or whole
clients, away from an account; that account then neither sees them in any list nor can reach
them by link or API call (every asset request resolves its project through `ProjectService.scope`,
which checks this). Administrators are never restricted.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import AccessDenial, Client, Project, User
from backend.app.services.project_service import ProjectError


@dataclass(frozen=True)
class Access:
    """What one account is kept away from."""

    admin: bool = False
    denied_clients: frozenset[int] = frozenset()
    denied_projects: frozenset[int] = frozenset()
    # "<client folder>" and "<client folder>/<project folder>" of what is denied, to hide such paths in shared views.
    denied_prefixes: tuple[str, ...] = ()

    @property
    def unrestricted(self) -> bool:
        return self.admin or not (self.denied_clients or self.denied_projects)

    def allows(self, client_id: int, project_id: int | None = None) -> bool:
        if self.admin:
            return True
        if client_id in self.denied_clients:
            return False
        return project_id is None or project_id not in self.denied_projects

    def allows_ref(self, project: dict | None) -> bool:
        """A job's `project` reference ({id, client_id, ...}); a record without one is not hidden."""
        return project is None or self.allows(project["client_id"], project["id"])

    def hides_path(self, path: object) -> bool:
        """True when a path (absolute or relative to the data root) lies in a denied client or project folder."""
        if not self.denied_prefixes or not path:
            return False
        padded = "/" + str(path).strip("/") + "/"
        return any(f"/{prefix}/" in padded for prefix in self.denied_prefixes)


ADMIN_ACCESS = Access(admin=True)
DENIED = "You do not have access to this project."


class AccessService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def for_user(self, user: dict) -> Access:
        if user.get("isAdmin"):
            return ADMIN_ACCESS
        with transaction(self.sessions) as session:
            rows = session.execute(select(AccessDenial.client_id, AccessDenial.project_id)
                                   .where(AccessDenial.user_id == user["id"])).all()
            if not rows:
                return Access()
            clients = frozenset(client for client, project in rows if project is None)
            projects = frozenset(project for _client, project in rows if project is not None)
            slugs = dict(session.execute(select(Client.id, Client.slug).where(Client.id.in_({c for c, _p in rows}))).all())
            project_slugs = dict(session.execute(select(Project.id, Project.slug).where(Project.id.in_(projects))).all()) \
                if projects else {}
            prefixes = [slugs[client] for client in clients if client in slugs]
            prefixes += [f"{slugs[client]}/{project_slugs[project]}" for client, project in rows
                         if project is not None and client in slugs and project in project_slugs]
            return Access(False, clients, projects, tuple(prefixes))

    # -- administration -----------------------------------------------------------------------

    def matrix(self, user_id: int) -> dict:
        """Every client and project with what this account is denied (for the administrator's checkbox list)."""
        with transaction(self.sessions) as session:
            self._user(session, user_id)
            rows = session.execute(select(AccessDenial.client_id, AccessDenial.project_id)
                                   .where(AccessDenial.user_id == user_id)).all()
            denied_clients = {client for client, project in rows if project is None}
            denied_projects = {project for _client, project in rows if project is not None}
            projects = session.execute(
                select(Project.id, Project.client_id, Project.name, Project.status).order_by(func.lower(Project.name))).all()
            by_client: dict[int, list[dict]] = {}
            for project_id, client_id, name, status in projects:
                by_client.setdefault(client_id, []).append(
                    {"id": project_id, "name": name, "status": status, "denied": project_id in denied_projects})
            clients = session.execute(select(Client.id, Client.name, Client.status).order_by(func.lower(Client.name))).all()
            return {"clients": [{"id": cid, "name": name, "status": status, "denied": cid in denied_clients,
                                 "projects": by_client.get(cid, [])} for cid, name, status in clients]}

    def set_denials(self, user_id: int, denied_clients: list[int], denied_projects: list[int]) -> dict:
        """Replace what this account is denied. A denied client covers all its projects, now and later."""
        with transaction(self.sessions) as session:
            user = self._user(session, user_id)
            if user.is_admin:
                raise ProjectError(400, "ADMIN_UNRESTRICTED", "Administrators always have access to everything.")
            wanted_clients = {int(value) for value in denied_clients}
            wanted_projects = {int(value) for value in denied_projects}
            known_clients = set(session.scalars(select(Client.id).where(Client.id.in_(wanted_clients)))) if wanted_clients else set()
            if known_clients != wanted_clients:
                raise ProjectError(400, "UNKNOWN_CLIENT", "One of the clients does not exist.")
            owners = dict(session.execute(select(Project.id, Project.client_id).where(Project.id.in_(wanted_projects))).all()) \
                if wanted_projects else {}
            if set(owners) != wanted_projects:
                raise ProjectError(400, "UNKNOWN_PROJECT", "One of the projects does not exist.")
            session.execute(delete(AccessDenial).where(AccessDenial.user_id == user_id))
            for client in sorted(wanted_clients):
                session.add(AccessDenial(user_id=user_id, client_id=client, project_id=None))
            for project in sorted(wanted_projects):
                if owners[project] not in wanted_clients:  # a denied client already covers its projects
                    session.add(AccessDenial(user_id=user_id, client_id=owners[project], project_id=project))
            session.flush()
        return self.matrix(user_id)

    def summary(self) -> dict[int, dict]:
        """Per account: how many whole clients and single projects are denied (accounts with none are left out)."""
        with transaction(self.sessions) as session:
            rows = session.execute(
                select(AccessDenial.user_id,
                       func.count().filter(AccessDenial.project_id.is_(None)),
                       func.count().filter(AccessDenial.project_id.is_not(None))).group_by(AccessDenial.user_id)).all()
            return {user: {"clients": int(clients), "projects": int(projects)} for user, clients, projects in rows}

    @staticmethod
    def _user(session: Session, user_id: int) -> User:
        user = session.scalars(select(User).where(and_(User.id == user_id, User.deleted_at.is_(None)))).first()
        if user is None:
            raise ProjectError(404, "USER_NOT_FOUND", "That account does not exist.")
        return user
