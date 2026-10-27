"""Per-account access: everything is open by default; an administrator can take projects or whole clients away,
and the account then neither sees them nor reaches them by id, link or API call."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.services.access_service import Access
from backend.app.services.account_service import AccountService
from conftest import ORIGIN, PASSWORD, create_project, make_checkpoint, make_ready_dataset, sign_in

TRAIN = {"family": "dinov2reg", "size": "small", "total_iters": 10, "batch_size": 2, "image_size": 448,
         "crop_size": 392, "lc": 2, "input_mode": "rgb"}


@pytest.fixture()
def world(app, client, admin, data_root):
    """Two clients (Globex: pcb + connectors, Initech: line), each project with a dataset and a checkpoint,
    and a second member, Sam, who starts with full access."""
    projects = {
        "pcb": create_project(admin, "Globex", "pcb_demo"),
        "connectors": create_project(admin, "Globex", "connectors"),
        "line": create_project(admin, "Initech", "line_1"),
    }
    for key, folder in (("pcb", "Globex/pcb_demo"), ("connectors", "Globex/connectors"), ("line", "Initech/line_1")):
        root = data_root / folder
        make_ready_dataset(root / "datasets", "DS")
        make_checkpoint(root / "checkpoints" / "model.pth")
    AccountService(app.state.sessions).create_user("sam@test", PASSWORD, name="Sam", must_change_password=False)
    sam = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    sam.__enter__()
    sign_in(sam, "sam@test")
    users = {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}
    yield {"projects": projects, "sam": sam, "sam_id": users["sam@test"], "member_id": users["member@test"], "root": data_root}
    sam.__exit__(None, None, None)


def deny(admin, user_id, clients=(), projects=()):
    response = admin.put(f"/api/admin/users/{user_id}/access", json={"deniedClients": list(clients), "deniedProjects": list(projects)})
    assert response.status_code == 200, response.text
    return response.json()


def names(response, key):
    return sorted(item["name"] for item in response.json()[key])


def test_by_default_everybody_sees_everything(world):
    sam = world["sam"]
    assert names(sam.get("/api/clients"), "clients") == ["Globex", "Initech"]
    assert names(sam.get("/api/projects"), "projects") == ["connectors", "line_1", "pcb_demo"]
    for project in world["projects"].values():
        assert sam.get("/api/ready", params={"project_id": project["id"]}).status_code == 200


def test_a_denied_client_disappears_and_is_refused_by_id_and_link(world, admin):
    sam, line = world["sam"], world["projects"]["line"]
    initech = line["clientId"]
    deny(admin, world["sam_id"], clients=[initech])
    assert names(sam.get("/api/clients"), "clients") == ["Globex"]
    assert names(sam.get("/api/projects"), "projects") == ["connectors", "pcb_demo"]
    assert sam.get("/api/projects", params={"client_id": initech}).json()["projects"] == []
    for response in (sam.get(f"/api/clients/{initech}"), sam.get(f"/api/projects/{line['id']}"),
                     sam.patch(f"/api/clients/{initech}", json={"name": "X"}), sam.post(f"/api/clients/{initech}/archive"),
                     sam.post(f"/api/projects/{line['id']}/archive"), sam.patch(f"/api/projects/{line['id']}", json={"name": "X"}),
                     sam.post("/api/projects", json={"client_id": initech, "name": "sneaky"}),
                     sam.post(f"/api/clients/{initech}/projects", json={"name": "sneaky"})):
        assert response.status_code == 403 and response.json()["code"] == "ACCESS_DENIED", response.text
    # the administrator still sees and uses everything
    assert names(admin.get("/api/clients"), "clients") == ["Globex", "Initech"]
    assert admin.get(f"/api/projects/{line['id']}").status_code == 200


def test_every_asset_route_of_a_denied_project_is_refused(world, admin):
    sam, line = world["sam"], world["projects"]["line"]
    deny(admin, world["sam_id"], clients=[line["clientId"]])
    pid = line["id"]
    dataset = str(world["root"] / "Initech/line_1/datasets/DS")
    gets = [("/api/ready", {}), ("/api/browse", {}), ("/api/checkpoints", {}), ("/api/sessions", {}), ("/api/defaults", {}),
            ("/api/checkpoint", {"name": "model.pth"}), ("/api/session", {"name": "x"}), ("/api/session/tags", {"name": "x"}),
            ("/api/dataset-image", {"path": "DS/train/good/g0.png"}), ("/api/runs", {})]
    for path, params in gets:
        response = sam.get(path, params={"project_id": pid, **params})
        assert response.status_code == 403, (path, response.status_code, response.text)
    posts = [("/api/train", {**TRAIN, "checkpoint_name": "c", "dataset_path": dataset}),
             ("/api/evaluate", {"checkpoint": "model.pth", "dataset_path": dataset}),
             ("/api/split", {"source": dataset, "destination_name": "s", "train_percent": 50}),
             ("/api/session/tags", {"name": "x", "tags": []}), ("/api/datasets/upload", {"name": "x"}),
             (f"/api/datasets/upload/0123456789abcdef/finish", {})]
    for path, body in posts:
        response = sam.post(path, json={"project_id": pid, **body})
        assert response.status_code == 403, (path, response.status_code, response.text)
    put = sam.post("/api/datasets/upload/0123456789abcdef/file", params={"project_id": pid, "path": "a.png"}, content=b"x",
                    headers={"Content-Type": "application/octet-stream"})
    assert put.status_code == 403
    assert sam.delete(f"/api/datasets/upload/0123456789abcdef", params={"project_id": pid}).status_code == 403
    assert sam.get("/api/runs", params={"client_id": line["clientId"]}).status_code == 403


def test_a_denied_project_only_hides_that_project_and_counts_follow(world, admin):
    sam, connectors, pcb = world["sam"], world["projects"]["connectors"], world["projects"]["pcb"]
    deny(admin, world["sam_id"], projects=[connectors["id"]])
    clients = {c["name"]: c for c in sam.get("/api/clients").json()["clients"]}
    assert clients["Globex"]["projectCount"] == 1 and clients["Initech"]["projectCount"] == 1
    detail = sam.get(f"/api/clients/{pcb['clientId']}").json()["client"]
    assert [p["name"] for p in detail["projects"]] == ["pcb_demo"]
    assert sam.get(f"/api/projects/{connectors['id']}").status_code == 403
    assert sam.get("/api/ready", params={"project_id": connectors["id"]}).status_code == 403
    assert sam.get("/api/ready", params={"project_id": pcb["id"]}).status_code == 200
    # he can still add a project to the client he is only partly kept away from
    assert sam.post(f"/api/clients/{pcb['clientId']}/projects", json={"name": "new_one"}).status_code == 201


def test_a_new_project_under_a_denied_client_is_denied_too(world, admin):
    deny(admin, world["sam_id"], clients=[world["projects"]["line"]["clientId"]])
    later = create_project(admin, "Initech", "line_2")
    assert world["sam"].get(f"/api/projects/{later['id']}").status_code == 403
    assert "line_2" not in names(world["sam"].get("/api/projects"), "projects")


def test_access_can_be_given_back(world, admin):
    line = world["projects"]["line"]
    deny(admin, world["sam_id"], clients=[line["clientId"]])
    assert world["sam"].get(f"/api/projects/{line['id']}").status_code == 403
    deny(admin, world["sam_id"])
    assert world["sam"].get(f"/api/projects/{line['id']}").status_code == 200


def test_one_account_is_restricted_and_the_other_is_not(world, admin, client):
    deny(admin, world["sam_id"], clients=[world["projects"]["line"]["clientId"]])
    assert names(client.get("/api/clients"), "clients") == ["Globex", "Initech"]   # the other member is unaffected


def test_the_queue_shows_and_allows_only_what_the_account_may_use(world, admin, client, launches):
    pcb, line = world["projects"]["pcb"], world["projects"]["line"]
    dataset = lambda folder: str(world["root"] / folder / "datasets/DS")
    first = admin.post("/api/train", json={**TRAIN, "checkpoint_name": "a", "project_id": line["id"], "dataset_path": dataset("Initech/line_1")})
    assert first.json()["started"] is True
    second = admin.post("/api/train", json={**TRAIN, "checkpoint_name": "b", "project_id": pcb["id"], "dataset_path": dataset("Globex/pcb_demo")})
    waiting = second.json()["queued"]
    assert waiting
    deny(admin, world["sam_id"], clients=[line["clientId"]])
    sam = world["sam"]
    snapshot = sam.get("/api/queue").json()
    assert snapshot["active"] is None                                   # the running Initech job is not his to see
    assert [job["project"]["name"] for job in snapshot["jobs"]] == ["pcb_demo"]
    full = client.get("/api/queue").json()
    assert full["active"]["project"]["name"] == "line_1" and len(full["jobs"]) == 1
    job = sam.get("/api/job").json()
    assert job["job"] is None and job["queue"]["active"] is None
    # he may act on his own project's waiting job, not on the other project's running job or on the whole queue
    assert sam.post("/api/stop", json={}).status_code == 403
    assert sam.post("/api/queue/reorder", json={"job_ids": [waiting]}).status_code == 403
    assert sam.post("/api/queue/freeze", json={}).status_code == 403
    assert sam.post("/api/queue/freeze-job", json={"id": waiting}).status_code == 200
    assert sam.post("/api/queue/unfreeze-job", json={"id": waiting}).status_code == 200
    assert client.post("/api/queue/freeze", json={}).status_code == 200      # an unrestricted member still may
    client.post("/api/queue/unfreeze", json={})


def test_a_restricted_account_cannot_touch_a_job_of_a_denied_project(world, admin, client, launches):
    line = world["projects"]["line"]
    dataset = str(world["root"] / "Initech/line_1/datasets/DS")
    admin.post("/api/train", json={**TRAIN, "checkpoint_name": "a", "project_id": line["id"], "dataset_path": dataset})
    queued = admin.post("/api/train", json={**TRAIN, "checkpoint_name": "b", "project_id": line["id"], "dataset_path": dataset}).json()["queued"]
    deny(admin, world["sam_id"], clients=[line["clientId"]])
    sam = world["sam"]
    for path in ("/api/queue/cancel", "/api/queue/freeze-job", "/api/queue/unfreeze-job"):
        assert sam.post(path, json={"id": queued}).status_code == 403, path
    assert sam.post("/api/delete", json={"experiment_dir": "/x"}).status_code == 403
    assert client.post("/api/queue/cancel", json={"id": queued}).status_code == 200


def test_gpu_information_about_a_denied_project_is_hidden():
    view = Access(False, frozenset({7}), frozenset(), ("Initech",))
    assert view.hides_path("Initech/line_1/datasets/DS") and view.hides_path("/data/dinomaly/Initech/line_1/datasets/DS")
    assert not view.hides_path("Globex/pcb_demo/datasets/DS") and not view.hides_path("/home/user/set")
    assert not view.hides_path("InitechX/a") and not Access().hides_path("Initech/x")
    from backend.app.api.access import mask_gpu_report

    report = {"processes": [{"pid": 1, "dataset": "DS", "dataset_path": "Initech/line_1/datasets/DS"},
                            {"pid": 2, "dataset": "set", "dataset_path": "/home/user/set"}],
              "readiness": {"ready": False, "reason": "GPU is in use by DS (pid 1).", "blockers": [
                  {"pid": 1, "dataset": "DS", "dataset_path": "Initech/line_1/datasets/DS"}]}}
    masked = mask_gpu_report(report, view)
    assert masked["processes"][0]["dataset"] == "another project" and masked["processes"][1]["dataset"] == "set"
    assert masked["readiness"]["reason"] == "GPU is in use by another project's job."
    assert mask_gpu_report(report, Access()) is report


def test_denials_can_only_be_managed_by_an_administrator_for_ordinary_accounts(world, admin, client):
    uid = world["sam_id"]
    assert client.get(f"/api/admin/users/{uid}/access").status_code == 403
    assert client.put(f"/api/admin/users/{uid}/access", json={"deniedClients": [], "deniedProjects": []}).status_code == 403
    assert client.get("/api/admin/access").status_code == 403
    admin_id = next(u["id"] for u in admin.get("/api/admin/users").json()["users"] if u["email"] == "admin@test")
    refused = admin.put(f"/api/admin/users/{admin_id}/access", json={"deniedClients": [1], "deniedProjects": []})
    assert refused.status_code == 400 and refused.json()["code"] == "ADMIN_UNRESTRICTED"
    assert admin.put(f"/api/admin/users/999/access", json={"deniedClients": [], "deniedProjects": []}).status_code == 404
    assert admin.put(f"/api/admin/users/{uid}/access", json={"deniedClients": [999], "deniedProjects": []}).status_code == 400
    assert admin.put(f"/api/admin/users/{uid}/access", json={"deniedClients": [], "deniedProjects": [999]}).status_code == 400
    assert admin.put(f"/api/admin/users/{uid}/access", json={"deniedClients": "x", "deniedProjects": []}).status_code == 400


def test_the_access_matrix_and_summary(world, admin):
    uid, projects = world["sam_id"], world["projects"]
    result = deny(admin, uid, clients=[projects["line"]["clientId"]], projects=[projects["connectors"]["id"], projects["line"]["id"]])
    matrix = {c["name"]: c for c in result["clients"]}
    assert matrix["Initech"]["denied"] is True and matrix["Globex"]["denied"] is False
    flags = {p["name"]: p["denied"] for p in matrix["Globex"]["projects"]}
    assert flags == {"connectors": True, "pcb_demo": False}
    # the project under a denied client is not stored separately: the client covers it
    assert admin.get("/api/admin/access").json()["access"][str(uid)] == {"clients": 1, "projects": 1}
    deny(admin, uid)
    assert str(uid) not in admin.get("/api/admin/access").json()["access"]
