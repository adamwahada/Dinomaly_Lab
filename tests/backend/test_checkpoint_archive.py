"""Downloading checkpoints, and putting them away (archiving) without touching the files."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.db.engine import transaction
from backend.app.db.models import CheckpointArchive
from conftest import ORIGIN, create_project, make_checkpoint


@pytest.fixture()
def world(client, admin, data_root):
    pcb = create_project(admin, "Globex", "demo_project")
    other = create_project(admin, "Acme", "welding")
    roots = {"pcb": data_root / "Globex/demo_project/checkpoints", "other": data_root / "Acme/welding/checkpoints"}
    for root in roots.values():
        make_checkpoint(root / "parts_a.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": "/x/datasets/PARTS_A"})
        make_checkpoint(root / "f2_top.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": "/x/datasets/F2_TOP"})
        (root / "parts_a.json").write_text("{}")
    return {"pcb": pcb, "other": other, "roots": roots}


def listing(who, project):
    items = who.get("/api/checkpoints", params={"project_id": project["id"]}).json()["checkpoints"]
    return {item["name"]: item for item in items}


def archive(who, project, name="parts_a.pth", path="archive"):
    return who.post(f"/api/checkpoints/{path}", json={"project_id": project["id"], "name": name})


def rows(app):
    with transaction(app.state.sessions) as session:
        return sorted((row.project_id, row.name) for row in session.query(CheckpointArchive))


# -- what has been done with each checkpoint ------------------------------------------------------------------


def test_the_list_says_which_checkpoints_have_evaluations_and_visualizations(client, world):
    results = world["roots"]["pcb"] / "evaluations/parts_a"
    for name, extra in (("evaluation_v1", {"Sample_AUROC": 0.7}), ("evaluation_v2", {"Sample_AUROC": 0.8})):
        (results / name).mkdir(parents=True)
        (results / name / "metrics.json").write_text(__import__("json").dumps({"checkpoint_path": "x", **extra}))
        (results / name / "config.json").write_text("{}")
    (results / "evaluation_v3").mkdir()                                              # started, nothing saved yet
    (results / "visualization_v1").mkdir()
    (results / "visualization_v1/visualization.json").write_text("{}")               # a finished visualisation
    (results / "visualization_v2").mkdir()                                           # one still running: no result file yet
    items = listing(client, world["pcb"])
    assert (items["parts_a.pth"]["evaluation_count"], items["parts_a.pth"]["visualization_count"]) == (2, 1)
    assert (items["f2_top.pth"]["evaluation_count"], items["f2_top.pth"]["visualization_count"]) == (0, 0)
    assert listing(client, world["other"])["parts_a.pth"]["evaluation_count"] == 0     # another project's checkpoint of that name


# -- archive ------------------------------------------------------------------------------------------------


def test_every_checkpoint_starts_active_and_archiving_only_marks_it(client, world):
    before = (world["roots"]["pcb"] / "parts_a.pth").read_bytes()
    assert all(item["archived"] is False and item["archived_at"] is None for item in listing(client, world["pcb"]).values())
    done = archive(client, world["pcb"])                                   # any member may put one away
    assert done.status_code == 200 and done.json() == {"ok": True, "name": "parts_a.pth", "archived": True}
    items = listing(client, world["pcb"])
    assert items["parts_a.pth"]["archived"] is True and items["parts_a.pth"]["archived_at"].endswith("Z")
    assert items["f2_top.pth"]["archived"] is False
    assert (world["roots"]["pcb"] / "parts_a.pth").read_bytes() == before and (world["roots"]["pcb"] / "parts_a.json").is_file()
    assert listing(client, world["other"])["parts_a.pth"]["archived"] is False   # the same name in another project is its own


def test_archiving_twice_and_bringing_a_checkpoint_back(client, app, world):
    assert archive(client, world["pcb"]).status_code == 200 and archive(client, world["pcb"]).status_code == 200
    assert rows(app) == [(world["pcb"]["id"], "parts_a.pth")]
    back = archive(client, world["pcb"], path="unarchive")
    assert back.status_code == 200 and back.json()["archived"] is False
    assert rows(app) == [] and listing(client, world["pcb"])["parts_a.pth"]["archived"] is False
    assert archive(client, world["pcb"], path="unarchive").status_code == 200   # nothing to undo is fine


@pytest.mark.parametrize("name", ["", "nothing.pth", "notes.txt", "parts_a.json", "../parts_a.pth", "a/b.pth", "..", None])
def test_only_an_existing_checkpoint_can_be_archived(client, app, world, name):
    assert archive(client, world["pcb"], name=name).status_code == 404
    assert rows(app) == []


def test_a_restricted_account_and_an_archived_project_cannot_archive(client, admin, app, world):
    people = {user["email"]: user["id"] for user in admin.get("/api/admin/users").json()["users"]}
    cid = world["other"]["clientId"]
    assert admin.put(f"/api/admin/users/{people['member@test']}/access", json={"deniedClients": [cid], "deniedProjects": []}).status_code == 200
    assert archive(client, world["other"]).status_code == 403
    assert client.get("/api/checkpoints", params={"project_id": world["other"]["id"]}).status_code == 403
    assert admin.post(f"/api/projects/{world['pcb']['id']}/archive").status_code == 200
    assert archive(client, world["pcb"]).status_code in (400, 409)
    assert rows(app) == []


def test_deleting_a_checkpoint_or_a_project_forgets_its_archive_mark(admin, app, world):
    assert archive(admin, world["pcb"]).status_code == 200 and archive(admin, world["other"], name="f2_top.pth").status_code == 200
    assert admin.delete(f"/api/projects/{world['pcb']['id']}/checkpoints/parts_a.pth").status_code == 200
    assert rows(app) == [(world["other"]["id"], "f2_top.pth")]
    make_checkpoint(world["roots"]["pcb"] / "parts_a.pth")                  # a new checkpoint with the same name starts active
    assert listing(admin, world["pcb"])["parts_a.pth"]["archived"] is False
    assert admin.delete(f"/api/projects/{world['other']['id']}", params={"confirm": "welding"}).status_code == 200
    assert rows(app) == []


# -- download ----------------------------------------------------------------------------------------------


def test_a_checkpoint_downloads_as_the_exact_file(client, world):
    path = world["roots"]["pcb"] / "parts_a.pth"
    response = client.get("/api/checkpoints/download", params={"project_id": world["pcb"]["id"], "name": "parts_a.pth"})
    assert response.status_code == 200 and response.content == path.read_bytes()
    assert 'filename="parts_a.pth"' in response.headers["content-disposition"] and response.headers["content-disposition"].startswith("attachment")
    assert response.headers["content-length"] == str(path.stat().st_size)
    assert response.headers["content-type"] == "application/octet-stream" and "no-store" in response.headers["cache-control"]
    other = client.get("/api/checkpoints/download", params={"project_id": world["other"]["id"], "name": "parts_a.pth"})
    assert other.content == (world["roots"]["other"] / "parts_a.pth").read_bytes()          # each project's own file


def test_only_checkpoint_files_of_the_project_download(client, world, data_root):
    (world["roots"]["pcb"] / "only_pcb.pth").write_bytes(b"x")
    for name in ("parts_a.json", "../../welding/checkpoints/parts_a.pth", "../parts_a.pth", "nothing.pth", "", ".."):
        response = client.get("/api/checkpoints/download", params={"project_id": world["pcb"]["id"], "name": name})
        assert response.status_code in (400, 404), (name, response.status_code)
        assert b"torch" not in response.content[:200]
    assert client.get("/api/checkpoints/download", params={"project_id": world["other"]["id"], "name": "only_pcb.pth"}).status_code == 404


def test_downloads_need_a_signed_in_account_with_access(app, client, admin, world):
    with TestClient(app, base_url=ORIGIN) as stranger:
        assert stranger.get("/api/checkpoints/download", params={"project_id": world["pcb"]["id"], "name": "parts_a.pth"}).status_code == 401
        assert stranger.post("/api/checkpoints/archive", json={"project_id": world["pcb"]["id"], "name": "parts_a.pth"},
                             headers={"Origin": ORIGIN}).status_code == 401
    people = {user["email"]: user["id"] for user in admin.get("/api/admin/users").json()["users"]}
    assert admin.put(f"/api/admin/users/{people['member@test']}/access", json={"deniedClients": [world["pcb"]["clientId"]], "deniedProjects": []}).status_code == 200
    assert client.get("/api/checkpoints/download", params={"project_id": world["pcb"]["id"], "name": "parts_a.pth"}).status_code == 403
