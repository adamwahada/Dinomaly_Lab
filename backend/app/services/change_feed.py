"""Live updates: which shared resources changed, pushed to every open browser allowed to see them.

Shared state lives in two places: the database (clients, projects, training runs, evaluations, archive marks,
session tags, accounts, access) and the data folder (datasets, checkpoints, training sessions), which people also
change from the terminal. `ChangeWatcher` keeps a small snapshot of both, compares it every few seconds (and at
once after any API change, see `poke`) and turns the differences into events such as `dataset.created`,
`checkpoint.ready` or `training.completed`. `EventHub` hands each event to the open event streams
(GET /api/events) whose account may see the project or client it concerns.

An event only says *what* changed (type, project, client, name). Browsers then reload the affected list through the
normal access-checked API, so each person's selection, filters, sorting and unsaved forms stay their own.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import (
    AccessDenial, CheckpointArchive, Client, EvaluationJob, Project, SessionTag, TrainingJob, User,
)
from backend.app.services.access_service import Access
from backend.app.storage import ProjectStorage

# A checkpoint is "ready" once its file has not changed for this long (a terminal run may still be writing it).
CHECKPOINT_SETTLE_SECONDS = 5.0
RECENT_EVENTS = 2000          # replayed to a browser that reconnects (Last-Event-ID)
QUEUE_LIMIT = 500             # per open stream; beyond that the browser is told to reload everything


@dataclass(frozen=True)
class Change:
    id: int
    type: str                       # "<resource>.<what>", e.g. "dataset.created"
    project_id: int | None = None
    client_id: int | None = None
    name: str | None = None         # the resource: folder or file name, run or evaluation id
    user_id: int | None = None      # user.* and access.updated: the account concerned
    admin_only: bool = False

    def payload(self) -> dict:
        data = {"type": self.type, "project_id": self.project_id, "client_id": self.client_id, "name": self.name}
        if self.user_id is not None:
            data["user_id"] = self.user_id
        return data


CLOSE = object()  # put in a subscriber's queue when its account can no longer use the platform


@dataclass(eq=False)
class Subscriber:
    """One open event stream: who is listening, what they may see, and what is waiting to be sent."""

    loop: asyncio.AbstractEventLoop
    user: dict
    access: Access
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_LIMIT))
    overflowed: bool = False
    closed: bool = False

    def visible(self, change: Change) -> bool:
        if change.type.startswith("access.") and change.user_id is not None:
            return bool(self.user.get("isAdmin")) or change.user_id == self.user.get("id")
        if change.admin_only:
            return bool(self.user.get("isAdmin"))
        if change.project_id is not None:
            return self.access.allows(change.client_id, change.project_id) if change.client_id is not None \
                else self.access.unrestricted
        if change.client_id is not None:
            return self.access.allows(change.client_id)
        return True

    def offer(self, item) -> None:  # in the stream's event loop
        if self.closed and item is not CLOSE:
            return
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self.overflowed = True


class EventHub:
    """Fan-out of changes to the open streams, with the recent ones kept for reconnecting browsers."""

    def __init__(self, reload_subject: Callable[[int], tuple[dict, Access] | None] | None = None) -> None:
        # reload_subject(user_id) -> (public user, access) of a live account, or None when it may no longer sign in.
        self.reload_subject = reload_subject
        self._lock = threading.Lock()
        self._subscribers: set[Subscriber] = set()
        self._recent: deque[Change] = deque(maxlen=RECENT_EVENTS)
        self._next_id = 1

    @property
    def last_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    def subscribe(self, loop: asyncio.AbstractEventLoop, user: dict, access: Access) -> Subscriber:
        subscriber = Subscriber(loop=loop, user=user, access=access)
        with self._lock:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        with self._lock:
            self._subscribers.discard(subscriber)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def since(self, last_id: int) -> list[Change] | None:
        """The changes after `last_id`, or None when they are no longer all known (the browser reloads instead)."""
        with self._lock:
            newest = self._next_id - 1
            if last_id == newest:
                return []
            if last_id > newest:            # the server restarted since: ids started again
                return None
            oldest = self._recent[0].id if self._recent else self._next_id
            if last_id < oldest - 1:
                return None
            return [change for change in self._recent if change.id > last_id]

    def publish(self, events: list[dict]) -> list[Change]:
        """Number the changes and hand them to every stream allowed to see them. Safe from any thread."""
        if not events:
            return []
        with self._lock:
            changes = []
            for event in events:
                change = Change(id=self._next_id, **event)
                self._next_id += 1
                self._recent.append(change)
                changes.append(change)
            subscribers = list(self._subscribers)
        for change in changes:
            # Someone's account or access changed: decide what they may see from now on before anything else.
            if change.user_id is not None and change.type.startswith(("user.", "access.")):
                for subscriber in subscribers:
                    if subscriber.user.get("id") == change.user_id:
                        self._refresh(subscriber)
            for subscriber in subscribers:
                if not subscriber.closed and subscriber.visible(change):
                    self._deliver(subscriber, change)
        return changes

    def _refresh(self, subscriber: Subscriber) -> None:
        if self.reload_subject is None:
            return
        try:
            subject = self.reload_subject(subscriber.user["id"])
        except Exception:  # noqa: BLE001 - on doubt, stop sending rather than send too much
            traceback.print_exc()
            subject = None
        if subject is None:
            subscriber.closed = True
            self._deliver(subscriber, CLOSE)
        else:
            subscriber.user, subscriber.access = subject

    def _deliver(self, subscriber: Subscriber, item) -> None:
        try:
            subscriber.loop.call_soon_threadsafe(subscriber.offer, item)
        except RuntimeError:  # its event loop is gone (shutdown)
            self.unsubscribe(subscriber)


# -- watching for changes ------------------------------------------------------------------------------------


def _entries(folder: Path, *, files_ending: str | None = None) -> dict:
    """Folder entries, hidden ones (uploads, copies in progress) left out: sub-folders as {name: mtime_ns}, or
    files ending with `files_ending` as {name: (size, mtime_ns)}."""
    found: dict = {}
    try:
        with os.scandir(folder) as items:
            for item in items:
                if item.name.startswith("."):
                    continue
                try:
                    if files_ending is None:
                        if item.is_dir():
                            found[item.name] = item.stat().st_mtime_ns
                    elif item.name.lower().endswith(files_ending) and item.is_file():
                        stat = item.stat()
                        found[item.name] = (stat.st_size, stat.st_mtime_ns)
                except OSError:
                    continue
    except OSError:
        pass
    return found


@dataclass
class Snapshot:
    clients: dict[int, tuple]
    projects: dict[int, tuple]                       # id -> (client_id, name, status, updated_at)
    datasets: dict[int, dict[str, int]]
    checkpoints: dict[int, dict[str, tuple[int, int]]]
    sessions: dict[int, dict[str, int]]
    trainings: dict[str, tuple]                      # id -> (project_id, status, position)
    evaluations: dict[int, tuple]                    # id -> (project_id, status)
    archives: set[tuple[int, str]]
    tags: dict[tuple[int, str], object]
    users: dict[int, tuple]
    denials: dict[int, frozenset]


class ChangeWatcher:
    def __init__(self, hub: EventHub, sessions: sessionmaker[Session], data_root: Path, interval: float = 2.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.hub = hub
        self.sessions = sessions
        self.data_root = Path(data_root)
        self.interval = interval
        self.clock = clock
        self._previous: Snapshot | None = None
        self._unsettled: dict[tuple[int, str], tuple[int, int]] = {}   # checkpoints seen but still being written
        self._scan_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- running -------------------------------------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="change-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def poke(self) -> None:
        """Look now (after an API change) instead of at the next tick."""
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan()
            except Exception:  # noqa: BLE001 - keep watching; the error is logged
                traceback.print_exc()
            self._wake.wait(self.interval)
            self._wake.clear()

    # -- looking -------------------------------------------------------------------------------------------

    def scan(self) -> list[Change]:
        """Compare with the last look and publish what changed (the first look only records the state)."""
        with self._scan_lock:
            current = self._snapshot()
            previous, self._previous = self._previous, current
            if previous is None:
                return []
            return self.hub.publish(self._differences(previous, current))

    def _snapshot(self) -> Snapshot:
        with transaction(self.sessions) as session:
            clients = {cid: (name, status, updated, slug) for cid, name, status, updated, slug in session.execute(
                select(Client.id, Client.name, Client.status, Client.updated_at, Client.slug))}
            projects = {pid: (cid, name, status, updated, slug) for pid, cid, name, status, updated, slug in session.execute(
                select(Project.id, Project.client_id, Project.name, Project.status, Project.updated_at, Project.slug))}
            trainings = {str(jid): (pid, status, position) for jid, pid, status, position in session.execute(
                select(TrainingJob.id, TrainingJob.project_id, TrainingJob.status, TrainingJob.position))}
            evaluations = {eid: (pid, status) for eid, pid, status in session.execute(
                select(EvaluationJob.id, EvaluationJob.project_id, EvaluationJob.status))}
            archives = {(pid, name) for pid, name in session.execute(select(CheckpointArchive.project_id, CheckpointArchive.name))}
            tags = {(pid, name): updated for pid, name, updated in session.execute(
                select(SessionTag.project_id, SessionTag.experiment_name, SessionTag.updated_at))}
            users = {uid: rest for uid, *rest in session.execute(
                select(User.id, User.name, User.email, User.is_admin, User.is_active, User.must_change_password, User.deleted_at))}
            denied: dict[int, set] = {}
            for uid, cid, pid in session.execute(select(AccessDenial.user_id, AccessDenial.client_id, AccessDenial.project_id)):
                denied.setdefault(uid, set()).add((cid, pid))
        datasets, checkpoints, sessions_on_disk = {}, {}, {}
        for pid, (cid, _name, _status, _updated, slug) in projects.items():
            client = clients.get(cid)
            try:
                storage = ProjectStorage.at(self.data_root, client[3], slug) if client else None
            except ValueError:
                storage = None
            if storage is None:
                continue
            datasets[pid] = _entries(storage.datasets)
            checkpoints[pid] = _entries(storage.checkpoints, files_ending=".pth")
            sessions_on_disk[pid] = _entries(storage.experiments)
        return Snapshot(
            clients={cid: value[:3] for cid, value in clients.items()},
            projects={pid: value[:4] for pid, value in projects.items()},
            datasets=datasets, checkpoints=checkpoints, sessions=sessions_on_disk, trainings=trainings,
            evaluations=evaluations, archives=archives, tags=tags, users=users,
            denials={uid: frozenset(rows) for uid, rows in denied.items()},
        )

    def _differences(self, before: Snapshot, after: Snapshot) -> list[dict]:
        events: list[dict] = []

        def client_of(pid: int) -> int | None:
            found = after.projects.get(pid) or before.projects.get(pid)
            return found[0] if found else None

        def add(kind: str, pid: int | None = None, name=None, *, client_id: int | None = None,
                user_id: int | None = None, admin_only: bool = False) -> None:
            events.append({"type": kind, "project_id": pid, "client_id": client_of(pid) if pid is not None else client_id,
                           "name": None if name is None else str(name), "user_id": user_id, "admin_only": admin_only})

        # accounts and access first: who may see what is settled before the rest goes out
        for uid in after.users.keys() - before.users.keys():
            add("user.created", name=uid, user_id=uid, admin_only=True)
        for uid in before.users.keys() - after.users.keys():
            add("user.deleted", name=uid, user_id=uid, admin_only=True)
        for uid in after.users.keys() & before.users.keys():
            if after.users[uid] != before.users[uid]:
                add("user.updated", name=uid, user_id=uid, admin_only=True)
        for uid in after.denials.keys() | before.denials.keys():
            if after.denials.get(uid, frozenset()) != before.denials.get(uid, frozenset()):
                add("access.updated", name=uid, user_id=uid)

        for cid in after.clients.keys() - before.clients.keys():
            add("client.created", name=cid, client_id=cid)
        for cid in before.clients.keys() - after.clients.keys():
            add("client.deleted", name=cid, client_id=cid)
        for cid in after.clients.keys() & before.clients.keys():
            if after.clients[cid] != before.clients[cid]:
                add("client.updated", name=cid, client_id=cid)
        for pid in after.projects.keys() - before.projects.keys():
            add("project.created", pid, pid)
        for pid in before.projects.keys() - after.projects.keys():
            add("project.deleted", pid, pid)
        for pid in after.projects.keys() & before.projects.keys():
            if after.projects[pid] != before.projects[pid]:
                add("project.updated", pid, pid)

        for pid in after.projects.keys() | before.projects.keys():
            self._folders(add, "dataset", pid, before.datasets.get(pid, {}), after.datasets.get(pid, {}))
            self._folders(add, "session", pid, before.sessions.get(pid, {}), after.sessions.get(pid, {}))
            self._checkpoints(add, pid, before.checkpoints.get(pid, {}), after.checkpoints.get(pid, {}))
        for pid, name in after.archives ^ before.archives:
            add("checkpoint.updated", pid, name)
        for (pid, name) in after.tags.keys() | before.tags.keys():
            if after.tags.get((pid, name)) != before.tags.get((pid, name)):
                add("session.updated", pid, name)

        for jid in after.trainings.keys() | before.trainings.keys():
            new, old = after.trainings.get(jid), before.trainings.get(jid)
            if old is None:
                add("training.created", new[0], jid)
            elif new is None:
                add("training.deleted", old[0], jid)
            elif new != old:
                status = new[1]
                kind = "training.completed" if status == "finished" and old[1] != "finished" \
                    else "training.failed" if status == "failed" and old[1] != "failed" else "training.updated"
                add(kind, new[0], jid)
        for eid in after.evaluations.keys() | before.evaluations.keys():
            new, old = after.evaluations.get(eid), before.evaluations.get(eid)
            if old is None:
                add("evaluation.created", new[0], eid)
            elif new is None:
                add("evaluation.deleted", old[0], eid)
            elif new != old:
                status = new[1]
                kind = "evaluation.completed" if status == "finished" and old[1] != "finished" \
                    else "evaluation.failed" if status == "failed" and old[1] != "failed" else "evaluation.updated"
                add(kind, new[0], eid)
        return events

    @staticmethod
    def _folders(add, kind: str, pid: int, before: dict, after: dict) -> None:
        for name in after.keys() - before.keys():
            add(f"{kind}.created", pid, name)
        for name in before.keys() - after.keys():
            add(f"{kind}.deleted", pid, name)
        for name in after.keys() & before.keys():
            if after[name] != before[name]:
                add(f"{kind}.updated", pid, name)

    def _checkpoints(self, add, pid: int, before: dict, after: dict) -> None:
        """created when a .pth appears; ready once it has stopped changing (as the list marks it too)."""
        now = self.clock()

        def settled(entry: tuple[int, int]) -> bool:
            return now - entry[1] / 1e9 >= CHECKPOINT_SETTLE_SECONDS

        for name in before.keys() - after.keys():
            self._unsettled.pop((pid, name), None)
            add("checkpoint.deleted", pid, name)
        for name, entry in after.items():
            key = (pid, name)
            old = before.get(name)
            if old is None:
                add("checkpoint.created", pid, name)
                if settled(entry):
                    add("checkpoint.ready", pid, name)
                else:
                    self._unsettled[key] = entry
            elif key in self._unsettled:
                if entry == old and settled(entry):
                    del self._unsettled[key]
                    add("checkpoint.ready", pid, name)
                else:
                    self._unsettled[key] = entry
            elif entry != old:
                if settled(entry):
                    add("checkpoint.updated", pid, name)
                else:
                    self._unsettled[key] = entry
                    add("checkpoint.updated", pid, name)
