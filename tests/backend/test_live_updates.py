"""Live updates: shared-resource changes are detected (API or terminal), numbered, and delivered only to the
streams whose account may see them; the stream itself replays, resyncs, heart-beats and ends on sign-out."""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from backend.app.api.routes.events import event_stream
from backend.app.services.access_service import ADMIN_ACCESS, Access
from backend.app.services.change_feed import CLOSE, EventHub
from conftest import create_project, make_checkpoint, make_ready_dataset
from test_deletes import add_job


@pytest.fixture()
def world(app, client, admin, data_root):
    pcb = create_project(admin, "Globex", "demo_project")
    initech = create_project(admin, "Initech", "line")
    watcher = app.state.change_watcher
    watcher.scan()  # the first look only records the state
    return {"pcb": pcb, "initech": initech, "watcher": watcher, "root": data_root}


def kinds(changes, project=None):
    return [(c.type, c.name) for c in changes if project is None or c.project_id == project["id"]]


# -- detecting changes ---------------------------------------------------------------------------------------


def test_nothing_changed_means_no_events_and_the_first_look_only_records(world):
    assert world["watcher"].scan() == []


def test_datasets_made_by_the_api_or_the_terminal_are_announced(world, client, data_root):
    datasets = data_root / "Globex/demo_project/datasets"
    make_ready_dataset(datasets, "from_terminal")
    (datasets / ".upload-0123456789abcdef").mkdir()           # an upload in progress is not a dataset yet
    changes = world["watcher"].scan()
    assert kinds(changes) == [("dataset.created", "from_terminal")]
    assert changes[0].project_id == world["pcb"]["id"] and changes[0].client_id == world["pcb"]["clientId"]
    assert client.post("/api/datasets/clone", json={"project_id": world["pcb"]["id"], "source": "from_terminal", "name": "copy"}).status_code == 200
    assert kinds(world["watcher"].scan()) == [("dataset.created", "copy")]
    os.utime(datasets / "copy", (time.time() + 5, time.time() + 5))
    assert kinds(world["watcher"].scan()) == [("dataset.updated", "copy")]
    import shutil
    shutil.rmtree(datasets / "copy")
    assert kinds(world["watcher"].scan()) == [("dataset.deleted", "copy")]


def test_a_checkpoint_is_created_then_ready_once_it_stops_changing(world, data_root, app):
    checkpoints = data_root / "Globex/demo_project/checkpoints"
    now = [time.time()]
    world["watcher"].clock = lambda: now[0]
    path = make_checkpoint(checkpoints / "fresh.pth")
    assert kinds(world["watcher"].scan()) == [("checkpoint.created", "fresh.pth")]      # still being written: not ready
    assert world["watcher"].scan() == []
    now[0] += 6
    assert kinds(world["watcher"].scan()) == [("checkpoint.ready", "fresh.pth")]
    old = make_checkpoint(checkpoints / "published.pth")
    os.utime(old, (time.time() - 60, time.time() - 60))                                   # moved in complete (a finished run)
    assert kinds(world["watcher"].scan()) == [("checkpoint.created", "published.pth"), ("checkpoint.ready", "published.pth")]
    path.unlink()
    assert kinds(world["watcher"].scan()) == [("checkpoint.deleted", "fresh.pth")]


def test_the_checkpoint_list_says_whether_a_file_is_ready(world, client, data_root):
    checkpoints = data_root / "Globex/demo_project/checkpoints"
    make_checkpoint(checkpoints / "saving.pth")
    old = make_checkpoint(checkpoints / "done.pth")
    os.utime(old, (time.time() - 60, time.time() - 60))
    (checkpoints / ".partial.pth").write_bytes(b"x")
    items = {item["name"]: item for item in client.get("/api/checkpoints", params={"project_id": world["pcb"]["id"]}).json()["checkpoints"]}
    assert set(items) == {"saving.pth", "done.pth"} and items["saving.pth"]["ready"] is False and items["done.pth"]["ready"] is True


def test_archive_marks_tags_runs_and_evaluations_are_announced(world, app, client, data_root):
    checkpoints = data_root / "Globex/demo_project/checkpoints"
    old = make_checkpoint(checkpoints / "model.pth")
    os.utime(old, (time.time() - 60, time.time() - 60))
    world["watcher"].scan()
    assert client.post("/api/checkpoints/archive", json={"project_id": world["pcb"]["id"], "name": "model.pth"}).status_code == 200
    assert kinds(world["watcher"].scan()) == [("checkpoint.updated", "model.pth")]
    job = add_job(app, world["pcb"], "waiting")
    assert kinds(world["watcher"].scan()) == [("training.created", job)]
    from backend.app.db.engine import transaction
    from backend.app.db.models import TrainingJob
    for status, expected in (("running", "training.updated"), ("finished", "training.completed")):
        with transaction(app.state.sessions) as session:
            session.get(TrainingJob, job).status = status
        assert kinds(world["watcher"].scan()) == [(expected, job)]
    evaluation = add_job(app, world["pcb"], "running", evaluation=True)
    assert kinds(world["watcher"].scan()) == [("evaluation.created", str(evaluation))]


def test_clients_projects_accounts_and_access_are_announced(world, admin, app):
    assert admin.post("/api/projects", json={"client_id": world["pcb"]["clientId"], "name": "second"}).status_code == 201
    created = world["watcher"].scan()
    assert [c.type for c in created] == ["project.created"] and created[0].client_id == world["pcb"]["clientId"]
    assert admin.post(f"/api/projects/{world['pcb']['id']}/archive").status_code == 200
    assert [c.type for c in world["watcher"].scan()] == ["project.updated"]
    member = next(u for u in admin.get("/api/admin/users").json()["users"] if u["email"] == "member@test")
    assert admin.put(f"/api/admin/users/{member['id']}/access", json={"deniedClients": [world["initech"]["clientId"]], "deniedProjects": []}).status_code == 200
    changes = world["watcher"].scan()
    assert [(c.type, c.user_id) for c in changes] == [("access.updated", member["id"])]


# -- who receives what ---------------------------------------------------------------------------------------


class Recorder:
    """A subscriber whose deliveries are run at once (no event loop needed in the tests)."""

    def __init__(self, hub, user, access):
        loop = asyncio.new_event_loop()
        self.loop = loop
        self.sub = hub.subscribe(loop, user, access)

    def received(self):
        self.loop.run_until_complete(asyncio.sleep(0))
        items = []
        while not self.sub.queue.empty():
            items.append(self.sub.queue.get_nowait())
        return items


def test_events_reach_only_the_accounts_allowed_to_see_them(world, admin):
    hub = EventHub()
    pcb, initech = world["pcb"], world["initech"]
    everyone = Recorder(hub, {"id": 10, "isAdmin": False}, Access())
    kept_out = Recorder(hub, {"id": 11, "isAdmin": False}, Access(False, frozenset({initech["clientId"]}), frozenset(), ()))
    boss = Recorder(hub, {"id": 1, "isAdmin": True}, ADMIN_ACCESS)
    hub.publish([
        {"type": "dataset.created", "project_id": pcb["id"], "client_id": pcb["clientId"], "name": "a"},
        {"type": "dataset.created", "project_id": initech["id"], "client_id": initech["clientId"], "name": "secret"},
        {"type": "client.updated", "client_id": initech["clientId"], "name": str(initech["clientId"])},
        {"type": "user.created", "name": "12", "user_id": 12, "admin_only": True},
        {"type": "access.updated", "name": "11", "user_id": 11},
    ])
    names = lambda r: [(c.type, c.name) for c in r.received()]
    assert names(everyone) == [("dataset.created", "a"), ("dataset.created", "secret"), ("client.updated", str(initech["clientId"]))]
    assert names(kept_out) == [("dataset.created", "a"), ("access.updated", "11")]           # nothing about Initech
    assert len(names(boss)) == 5


def test_an_access_change_applies_before_the_next_event_goes_out(world):
    pcb = world["pcb"]
    access = {"now": Access()}
    hub = EventHub(lambda uid: ({"id": uid, "isAdmin": False, "isActive": True}, access["now"]))
    member = Recorder(hub, {"id": 11, "isAdmin": False}, Access())
    access["now"] = Access(False, frozenset({pcb["clientId"]}), frozenset(), ())
    hub.publish([{"type": "access.updated", "name": "11", "user_id": 11},
                 {"type": "dataset.created", "project_id": pcb["id"], "client_id": pcb["clientId"], "name": "now-hidden"}])
    assert [c.type for c in member.received()] == ["access.updated"]


def test_a_banned_or_deleted_account_has_its_stream_closed(world):
    hub = EventHub(lambda uid: None)
    member = Recorder(hub, {"id": 11, "isAdmin": False}, Access())
    hub.publish([{"type": "user.updated", "name": "11", "user_id": 11, "admin_only": True}])
    assert member.received() == [CLOSE] and member.sub.closed


def test_reconnecting_browsers_get_what_they_missed_or_a_resync(world):
    hub = EventHub()
    hub.publish([{"type": "dataset.created", "project_id": 1, "client_id": 1, "name": str(n)} for n in range(5)])
    assert [c.name for c in hub.since(3)] == ["3", "4"] and hub.since(5) == []
    assert hub.since(99) is None                     # ids from before a server restart
    import backend.app.services.change_feed as feed
    small = EventHub()
    small._recent = feed.deque(maxlen=3)
    small.publish([{"type": "x.y", "name": str(n)} for n in range(6)])
    assert small.since(1) is None and [c.name for c in small.since(4)] == ["4", "5"]


# -- the stream --------------------------------------------------------------------------------------------


def run_stream(hub, sub, backlog, *, allowed=True, actions=(), heartbeat=0.05, limit=8):
    async def go():
        sub.loop = asyncio.get_running_loop()
        async def still_allowed():
            return (sub.user, sub.access) if allowed else None
        async def disconnected():
            return False
        out = []
        stream = event_stream(hub, sub, backlog, still_allowed, disconnected, heartbeat=heartbeat)
        async for chunk in stream:
            out.append(chunk)
            if out and len(out) == 2:
                for action in actions:
                    action()
            if len(out) >= limit or "event: bye" in chunk:
                await stream.aclose()
                break
        return out
    return asyncio.run(go())


def test_the_stream_says_hello_replays_sends_changes_and_beats(world):
    hub = EventHub()
    hub.publish([{"type": "dataset.created", "project_id": 1, "client_id": 1, "name": "missed"}])
    sub = hub.subscribe(asyncio.new_event_loop(), {"id": 10, "isAdmin": False}, Access())
    out = run_stream(hub, sub, hub.since(0), actions=[lambda: hub.publish([{"type": "dataset.deleted", "project_id": 1, "client_id": 1, "name": "live"}])], limit=6)
    text = "".join(out)
    assert out[0].startswith("retry: 3000") and "event: hello" in out[1]
    assert 'id: 1\nevent: change\ndata: {"type":"dataset.created","project_id":1,"client_id":1,"name":"missed"}' in text
    assert '"name":"live"' in text and ": keep-alive" in text
    assert hub.subscriber_count() == 0              # gone once the stream ended


def test_the_stream_asks_for_a_full_reload_when_it_cannot_replay_and_ends_on_sign_out(world):
    hub = EventHub()
    sub = hub.subscribe(asyncio.new_event_loop(), {"id": 10, "isAdmin": False}, Access())
    out = run_stream(hub, sub, None, allowed=False)
    assert "event: resync" in "".join(out) and out[-1].startswith("event: bye")


def test_the_stream_needs_a_signed_in_account(app):
    from fastapi.testclient import TestClient
    from conftest import ORIGIN
    with TestClient(app, base_url=ORIGIN) as stranger:
        response = stranger.get("/api/events")
        assert response.status_code == 401 and response.json()["code"] == "NOT_SIGNED_IN"


def test_browsing_a_folder_that_is_gone_says_404(world, client):
    response = client.get("/api/browse", params={"project_id": world["pcb"]["id"], "path": "no_such_dataset"})
    assert response.status_code == 404 and response.json()["code"] == "FOLDER_NOT_FOUND"
