"""Clients and projects, and the project scope every asset operation runs in.

A client has projects; a project owns its datasets, checkpoints, experiments,
training runs and evaluations, all kept in its own folder (backend/app/storage.py).
Archived clients and projects stay readable but take no new assets. A client
is deleted once it has no projects; deleting a project with data is the
administrator's explicit act (services/asset_service.py).

Every method that shows or opens something takes the caller's `access`
(services/access_service.py): what the account is kept away from is left out
of lists and counts and refused with 403 when asked for by id.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import Client, Project, User
from backend.app.repositories.project_repository import ProjectRepository
from backend.app.schemas.projects import RecordInput
from backend.app.storage import RESERVED_CLIENT_SLUGS, ProjectStorage, slugify

if TYPE_CHECKING:  # access_service imports ProjectError from here
    from backend.app.services.access_service import Access

DENIED_MESSAGE = "You do not have access to this project."


class ProjectError(Exception):
    """A refused client/project operation: HTTP status, stable code, message for people."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def creator_record(user: User | None) -> dict | None:
    """Who created a record, for the avatar on its card (a deleted account keeps its name)."""
    return {"id": user.id, "name": user.name, "email": user.email} if user else None


def _free_slug(name: str, taken: set[str], exists_on_disk) -> str:
    """The name's folder, or `<folder>_2`, `_3`... when another record or a stray folder has it."""
    base = slugify(name)
    candidate, number = base, 2
    while candidate.lower() in taken or exists_on_disk(candidate):
        suffix = f"_{number}"
        candidate = base[:64 - len(suffix)] + suffix
        number += 1
    return candidate


@dataclass(frozen=True)
class ProjectScope:
    """A project resolved for one request: who owns it and where its files are."""

    id: int
    name: str
    status: str
    client_id: int
    client_name: str
    client_status: str
    storage: ProjectStorage

    @property
    def accepts_new_assets(self) -> bool:
        return self.status == "active" and self.client_status == "active"

    def summary(self) -> dict:
        return {"id": self.id, "name": self.name, "client_id": self.client_id, "client_name": self.client_name}

    def provenance(self) -> dict:
        """Stored with run configs and checkpoint sidecars: who the files belong to."""
        return {**self.summary(), "folder": f"{self.storage.client_slug}/{self.storage.project_slug}"}


def project_scope(project: Project, data_root: Path) -> ProjectScope:
    client = project.client
    return ProjectScope(
        id=project.id, name=project.name, status=project.status, client_id=client.id, client_name=client.name,
        client_status=client.status, storage=ProjectStorage.at(data_root, client.slug, project.slug),
    )


def folder_counts(storage: ProjectStorage) -> dict[str, int]:
    """Datasets (top-level folders), checkpoints (.pth) and sessions (experiment folders) on disk."""
    def folders(root: Path, marker: str | None = None) -> int:
        if not root.is_dir():
            return 0
        return sum(1 for item in root.iterdir() if item.is_dir() and not item.name.startswith(".")
                   and (marker is None or (item / marker).is_file()))

    checkpoints = storage.checkpoints
    return {
        "datasets": folders(storage.datasets),
        "checkpoints": sum(1 for item in checkpoints.glob("*.pth") if item.is_file()) if checkpoints.is_dir() else 0,
        "sessions": folders(storage.experiments, "config.json"),
    }


class ProjectService:
    def __init__(self, sessions: sessionmaker[Session], data_root: Path, display_root: str = "") -> None:
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.display_root = display_root

    # -- records ------------------------------------------------------------------------------

    def _shown(self, path: Path) -> str:
        """A project folder as the person sees it on the server (host path when configured)."""
        if not self.display_root:
            return str(path)
        return str(Path(self.display_root) / path.relative_to(self.data_root))

    @staticmethod
    def client_record(client: Client, project_count: int = 0, active_projects: int = 0) -> dict:
        return {
            "id": client.id, "name": client.name, "slug": client.slug, "description": client.description or "",
            "status": client.status, "createdBy": creator_record(client.creator),
            "createdAt": _iso(client.created_at), "updatedAt": _iso(client.updated_at),
            "metadata": client.meta or {}, "projectCount": project_count, "activeProjectCount": active_projects,
        }

    def project_record(self, project: Project, counts: dict | None = None, *, with_files: bool = True) -> dict:
        scope = project_scope(project, self.data_root)
        record = {
            "id": project.id, "clientId": project.client_id, "clientName": project.client.name,
            "clientStatus": project.client.status, "name": project.name, "slug": project.slug,
            "description": project.description or "", "status": project.status,
            "createdBy": creator_record(project.creator), "acceptsNewAssets": scope.accepts_new_assets,
            "createdAt": _iso(project.created_at), "updatedAt": _iso(project.updated_at),
            "metadata": project.meta or {}, "storagePath": self._shown(scope.storage.root),
        }
        counts = dict(counts or {})
        if with_files:
            counts.update(folder_counts(scope.storage))
        record["counts"] = counts
        return record

    # -- clients ---------------------------------------------------------------------------------

    def list_clients(self, query: str = "", status: str | None = None, access: "Access | None" = None) -> list[dict]:
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            rows = repository.clients(query.strip(), status)
            if access is None or access.unrestricted:
                return [self.client_record(client, total, active) for client, total, active in rows]
            # A restricted account sees only its clients, counting only the projects it can reach.
            counts: dict[int, list[int]] = {}
            for project in repository.projects():
                if access.allows(project.client_id, project.id):
                    entry = counts.setdefault(project.client_id, [0, 0])
                    entry[0] += 1
                    entry[1] += project.status == "active"
            return [self.client_record(client, *counts.get(client.id, [0, 0]))
                    for client, _total, _active in rows if access.allows(client.id)]

    def check_client(self, client_id: int, access: "Access | None") -> None:
        """404 when the client does not exist, 403 when the account is kept away from it."""
        with transaction(self.sessions) as session:
            self._client(ProjectRepository(session), client_id)
        if access is not None and not access.allows(client_id):
            raise ProjectError(403, "ACCESS_DENIED", DENIED_MESSAGE)

    def check_project(self, project_id: int, access: "Access | None") -> None:
        with transaction(self.sessions) as session:
            project = self._project(ProjectRepository(session), project_id)
            client_id = project.client_id
        if access is not None and not access.allows(client_id, project_id):
            raise ProjectError(403, "ACCESS_DENIED", DENIED_MESSAGE)

    def _client(self, repository: ProjectRepository, client_id: int, *, lock: bool = False) -> Client:
        client = repository.client(client_id, lock=lock)
        if client is None:
            raise ProjectError(404, "CLIENT_NOT_FOUND", "That client does not exist.")
        return client

    def get_client(self, client_id: int, access: "Access | None" = None) -> dict:
        self.check_client(client_id, access)
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            client = self._client(repository, client_id)
            projects = [project for project in repository.projects(client_id=client.id)
                        if access is None or access.allows(project.client_id, project.id)]
            counts = repository.record_counts([project.id for project in projects])
            active = sum(1 for project in projects if project.status == "active")
            record = self.client_record(client, len(projects), active)
            record["projects"] = [self.project_record(project, counts[project.id]) for project in projects]
            return record

    def create_client(self, payload: dict, created_by: int | None = None) -> dict:
        data = RecordInput.from_payload(payload, create=True)
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            if repository.client_named(data.name):
                raise ProjectError(409, "CLIENT_EXISTS", f"A client named {data.name} already exists.")
            slug = _free_slug(data.name, repository.client_slugs() | RESERVED_CLIENT_SLUGS,
                              lambda candidate: (self.data_root / candidate).exists())
            now = _now()
            client = Client(name=data.name, slug=slug, description=data.description or None, status="active",
                            created_by=created_by, created_at=now, updated_at=now, meta=data.metadata or {})
            try:
                repository.add(client)
            except IntegrityError:
                raise ProjectError(409, "CLIENT_EXISTS", f"A client named {data.name} already exists.") from None
            folder = self.data_root / slug
            if not folder.exists():
                folder.mkdir(parents=True)
                folder.chmod(self.data_root.stat().st_mode & 0o7777)
            return self.client_record(client)

    def update_client(self, client_id: int, payload: dict) -> dict:
        data = RecordInput.from_payload(payload, create=False)
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            client = self._client(repository, client_id, lock=True)
            if data.name is not None and data.name != client.name:
                other = repository.client_named(data.name)
                if other is not None and other.id != client.id:
                    raise ProjectError(409, "CLIENT_EXISTS", f"A client named {data.name} already exists.")
                client.name = data.name
            if data.description is not None:
                client.description = data.description or None
            if data.status is not None:
                client.status = data.status
            if data.metadata is not None:
                client.meta = data.metadata
            client.updated_at = _now()
            try:
                session.flush()
            except IntegrityError:
                raise ProjectError(409, "CLIENT_EXISTS", f"A client named {data.name} already exists.") from None
            projects = repository.projects(client_id=client.id)
            return self.client_record(client, len(projects), sum(1 for p in projects if p.status == "active"))

    def delete_client(self, client_id: int) -> None:
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            client = self._client(repository, client_id, lock=True)
            if repository.projects(client_id=client.id):
                raise ProjectError(409, "CLIENT_HAS_PROJECTS",
                                   "This client has projects. Archive it instead; its history stays available.")
            folder = self.data_root / client.slug
            repository.delete(client)
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()

    # -- projects ----------------------------------------------------------------------------------

    def list_projects(self, client_id: int | None = None, query: str = "", status: str | None = None,
                      *, accepting: bool = False, access: "Access | None" = None) -> list[dict]:
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            projects = [project for project in repository.projects(client_id, query.strip(), status)
                        if access is None or access.allows(project.client_id, project.id)]
            counts = repository.record_counts([project.id for project in projects])
            records = [self.project_record(project, counts[project.id]) for project in projects]
        return [record for record in records if record["acceptsNewAssets"]] if accepting else records

    def _project(self, repository: ProjectRepository, project_id: int) -> Project:
        project = repository.project(project_id)
        if project is None:
            raise ProjectError(404, "PROJECT_NOT_FOUND", "That project does not exist.")
        return project

    def get_project(self, project_id: int, access: "Access | None" = None) -> dict:
        self.check_project(project_id, access)
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            project = self._project(repository, project_id)
            return self.project_record(project, repository.record_counts([project.id])[project.id])

    def create_project(self, client_id: int, payload: dict, created_by: int | None = None) -> dict:
        data = RecordInput.from_payload(payload, create=True)
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            client = self._client(repository, client_id, lock=True)
            if client.status != "active":
                raise ProjectError(409, "CLIENT_ARCHIVED",
                                   f"{client.name} is archived. Reactivate the client to add projects.")
            if repository.project_named(client.id, data.name):
                raise ProjectError(409, "PROJECT_EXISTS", f"{client.name} already has a project named {data.name}.")
            client_folder = self.data_root / client.slug
            slug = _free_slug(data.name, repository.project_slugs(client.id),
                              lambda candidate: (client_folder / candidate).exists())
            now = _now()
            project = Project(client_id=client.id, name=data.name, slug=slug, description=data.description or None,
                              status="active", created_by=created_by, created_at=now, updated_at=now,
                              meta=data.metadata or {})
            try:
                repository.add(project)
            except IntegrityError:
                raise ProjectError(409, "PROJECT_EXISTS",
                                   f"{client.name} already has a project named {data.name}.") from None
            session.refresh(project)
            # Inside the transaction: if the folders cannot be made, no project is saved.
            project_scope(project, self.data_root).storage.ensure()
            return self.project_record(project, {"runs": 0, "evaluations": 0, "tags": 0})

    def update_project(self, project_id: int, payload: dict) -> dict:
        data = RecordInput.from_payload(payload, create=False)
        if "client_id" in payload or "clientId" in payload:
            raise ProjectError(400, "PROJECT_CLIENT_FIXED",
                               "A project stays with its client; its files and history belong to that client.")
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            project = self._project(repository, project_id)
            if data.name is not None and data.name != project.name:
                other = repository.project_named(project.client_id, data.name)
                if other is not None and other.id != project.id:
                    raise ProjectError(409, "PROJECT_EXISTS",
                                       f"{project.client.name} already has a project named {data.name}.")
                project.name = data.name
            if data.description is not None:
                project.description = data.description or None
            if data.status is not None:
                project.status = data.status
            if data.metadata is not None:
                project.meta = data.metadata
            project.updated_at = _now()
            try:
                session.flush()
            except IntegrityError:
                raise ProjectError(409, "PROJECT_EXISTS", "Another project of this client has that name.") from None
            return self.project_record(project, repository.record_counts([project.id])[project.id])

    # -- scope for asset operations -----------------------------------------------------------------

    def scope(self, project_id, *, new_assets: bool = False, access: "Access | None" = None) -> ProjectScope:
        """The project an asset request runs in. `new_assets` refuses archived projects and clients;
        `access` refuses (403) what the account is kept away from."""
        try:
            project_id = int(project_id)
        except (TypeError, ValueError):
            raise ProjectError(400, "PROJECT_REQUIRED", "Choose a project.") from None
        with transaction(self.sessions) as session:
            scope = project_scope(self._project(ProjectRepository(session), project_id), self.data_root)
        if access is not None and not access.allows(scope.client_id, scope.id):
            raise ProjectError(403, "ACCESS_DENIED", DENIED_MESSAGE)
        if new_assets and not scope.accepts_new_assets:
            what = "client" if scope.client_status != "active" else "project"
            raise ProjectError(409, "PROJECT_ARCHIVED",
                               f"This {what} is archived: its assets stay available, but nothing new can be added. "
                               f"Reactivate it first.")
        return scope

    def scopes(self, project_ids) -> dict[int, ProjectScope]:
        ids = sorted({int(project_id) for project_id in project_ids if project_id is not None})
        if not ids:
            return {}
        with transaction(self.sessions) as session:
            repository = ProjectRepository(session)
            return {project.id: project_scope(project, self.data_root)
                    for project in (repository.project(project_id) for project_id in ids) if project is not None}
