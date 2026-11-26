"""Construct the FastAPI application."""

from __future__ import annotations

import threading
import traceback
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.routing import iter_route_contexts

from backend.app.api.dependencies import ACTING_GUARDS, READ_GUARDS
from backend.app.api.errors import install_error_handlers
from backend.app.api.router import api_router
from backend.app.config_loader import Settings, load_settings
from backend.app.db.engine import create_db_engine, session_factory
from backend.app.services.access_service import AccessService
from backend.app.services.account_service import AccountService
from backend.app.services.asset_service import AssetService
from backend.app.services.checkpoint_archive_service import CheckpointArchiveService
from backend.app.services.clone_service import CloneService
from backend.app.services.dataset_image_service import DatasetImageService
from backend.app.services.merge_service import MergeService
from backend.app.services.rename_service import RenameService
from backend.app.services.visualization_service import VisualizationService
from backend.app.services.auth_service import AuthService
from backend.app.services.change_feed import ChangeWatcher, EventHub
from backend.app.services.evaluation_service import EvaluationService
from backend.app.services.gpu_service import GpuService, nvidia_rows
from backend.app.services.log_service import LogService
from backend.app.services.project_service import ProjectService
from backend.app.services.queue_service import QueueService
from backend.app.services.upload_service import UploadService
from backend.app.services.worker_launcher import RunnerHandoff, WorkerLauncher

# Same headers the legacy dashboard sends on every response.
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    ),
}


# The only /api routes that answer without a signed-in user.
PUBLIC_ROUTES = frozenset({("POST", "/api/auth/login"), ("GET", "/api/health/live"), ("GET", "/api/health/ready")})


def check_route_guards(app: FastAPI) -> None:
    """Refuse to start when an /api route has no sign-in guard, or changes
    something without the same-origin (acting_*) guard."""
    problems = []
    checked = 0
    # Included routers are not flattened into app.routes; walk their effective routes.
    for route in iter_route_contexts(app.routes):
        path = route.path or ""
        if not path.startswith("/api"):
            continue
        dependant = getattr(route, "dependant", None)
        calls = {dependency.call for dependency in dependant.dependencies} if dependant else set()
        for method in sorted(route.methods or ()):
            checked += 1
            if (method, path) in PUBLIC_ROUTES:
                continue
            allowed = READ_GUARDS | ACTING_GUARDS if method in ("GET", "HEAD") else ACTING_GUARDS
            if not calls & allowed:
                problems.append(f"{method} {path}")
    if not checked:
        raise RuntimeError("No /api route found to check: the route guard check cannot see the routes.")
    if problems:
        raise RuntimeError("API routes without the required sign-in guard: " + ", ".join(problems))


def start_queue_poller(queue: QueueService, interval: float) -> threading.Event:
    """Advance the queue periodically so waiting runs start when the GPU frees up."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval):
            try:
                queue.advance()
            except Exception:  # noqa: BLE001 - keep polling; the error is logged
                traceback.print_exc()

    threading.Thread(target=loop, name="queue-poller", daemon=True).start()
    return stop


def live_subject(auth: AuthService, access: AccessService):
    """For the event hub: an account's public record and access now, or None when it can no longer sign in."""
    def load(user_id: int):
        user = auth.public_user_by_id(user_id)
        if user is None or not user["isActive"]:
            return None
        return user, access.for_user(user)
    return load


class PokeAfterChanges:
    """After a successful API change (any non-GET /api/ request), have the change watcher look at once, so other
    browsers hear about it within moments. Plain ASGI, so it leaves streamed responses alone."""

    def __init__(self, app, poke) -> None:
        self.app = app
        self.poke = poke

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS") or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        status = 0

        async def watch(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            if 200 <= status < 400:
                self.poke()


def create_app(settings: Settings | None = None, *, gpu_query=None, popen=None,
               queue_poller: bool = True, live_updates: bool = True) -> FastAPI:
    """Build the app.

    Tests pass `gpu_query` (in place of nvidia-smi), `popen` (in place of
    starting workers), `queue_poller=False`, and `live_updates=False` (the
    change watcher is then built but not started: tests call its scan()).
    """
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = create_db_engine(settings.database)
        app.state.sessions = session_factory(app.state.engine)
        app.state.auth_service = AuthService(app.state.sessions, settings.auth)
        app.state.account_service = AccountService(app.state.sessions)
        paths = settings.paths
        # Datasets, checkpoints and sessions are served per project (api/project_scope.py).
        app.state.project_service = ProjectService(app.state.sessions, paths.data_root, paths.data_display_root)
        app.state.upload_service = UploadService()
        app.state.access_service = AccessService(app.state.sessions)
        app.state.asset_service = AssetService(app.state.sessions, paths.data_root)
        app.state.clone_service = CloneService(app.state.asset_service)
        app.state.merge_service = MergeService(app.state.asset_service)
        app.state.rename_service = RenameService(app.state.asset_service)
        app.state.dataset_image_service = DatasetImageService(app.state.asset_service, paths.state / "views")
        app.state.visualization_service = VisualizationService()
        app.state.checkpoint_archive_service = CheckpointArchiveService(app.state.sessions)
        app.state.log_service = LogService(app.state.sessions)
        # "runner": the runner service runs the jobs, so restarting this app does not stop them (deploy/README.md).
        launcher = (RunnerHandoff(settings.workers) if settings.workers.mode == "runner"
                    else WorkerLauncher(settings, **({"popen": popen} if popen is not None else {})))
        gpu = GpuService(
            host_proc=paths.host_proc, data_root=paths.data_root,
            display_root=paths.data_display_root, minimum_free_mib=settings.gpu.minimum_free_mib,
            blocker_vram_mib=settings.gpu.blocker_vram_mib, active_jobs=lambda: queue.active_jobs(),
            query=gpu_query or nvidia_rows,
        )
        queue = QueueService(app.state.sessions, settings, gpu, launcher, app.state.project_service)
        app.state.gpu_service = gpu
        app.state.queue_service = queue
        app.state.evaluation_service = EvaluationService(app.state.sessions, queue)
        poller = start_queue_poller(queue, settings.gpu.queue_poll_seconds) if queue_poller else None
        # Live updates: who changed what in shared resources, pushed to the open browsers (GET /api/events).
        app.state.event_hub = EventHub(live_subject(app.state.auth_service, app.state.access_service))
        app.state.change_watcher = ChangeWatcher(app.state.event_hub, app.state.sessions, paths.data_root)
        if live_updates:
            app.state.change_watcher.start()
        try:
            yield
        finally:
            app.state.change_watcher.stop()
            if poller is not None:
                poller.set()
            app.state.engine.dispose()

    app = FastAPI(title="Dinomaly platform", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            if name not in response.headers:
                response.headers[name] = value
        if request.url.scheme == "https" and "Strict-Transport-Security" not in response.headers:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def poke() -> None:
        watcher = getattr(app.state, "change_watcher", None)
        if watcher is not None:
            watcher.poke()

    app.add_middleware(PokeAfterChanges, poke=poke)
    install_error_handlers(app)
    app.include_router(api_router)
    check_route_guards(app)
    return app
