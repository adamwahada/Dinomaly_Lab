"""Clients and projects: create, edit, list, search, archive, safe delete, folders."""

from __future__ import annotations

from conftest import ORIGIN, create_project, make_image


def new_client(client, name="Globex", **extra):
    response = client.post("/api/clients", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()["client"]


def test_create_client_keeps_capitalisation_defaults_to_active_and_makes_its_folder(client, data_root):
    record = new_client(client, "Globex", description="visual inspection")
    assert record["name"] == "Globex" and record["slug"] == "Globex"
    assert record["status"] == "active" and record["description"] == "visual inspection"
    assert record["metadata"] == {} and record["projectCount"] == 0
    assert record["createdAt"] and record["updatedAt"]
    assert (data_root / "Globex").is_dir()


def test_create_client_ignores_a_requested_status(client):
    assert new_client(client, "Acme", status="archived")["status"] == "active"


def test_client_name_is_required_and_unique_regardless_of_case(client):
    assert client.post("/api/clients", json={"name": "   "}).status_code == 400
    assert client.post("/api/clients", json={}).json()["error"] == "Enter a name."
    new_client(client, "Globex")
    duplicate = client.post("/api/clients", json={"name": "GLOBEX"})
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "CLIENT_EXISTS"


def test_writes_need_a_same_origin_request_and_a_sign_in(app, client):
    from fastapi.testclient import TestClient

    assert client.post("/api/clients", json={"name": "X"}, headers={"Origin": "https://evil"}).status_code == 403
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as anonymous:
        assert anonymous.get("/api/clients").status_code == 401


def test_list_and_search_clients_with_project_counts(client):
    globex = new_client(client, "Globex")
    new_client(client, "Acme Robotics")
    client.post("/api/projects", json={"client_id": globex["id"], "name": "demo_project"})
    client.post("/api/projects", json={"client_id": globex["id"], "name": "connectors"})
    listed = client.get("/api/clients").json()["clients"]
    assert [item["name"] for item in listed] == ["Acme Robotics", "Globex"]
    assert {item["name"]: item["projectCount"] for item in listed} == {"Acme Robotics": 0, "Globex": 2}
    assert [item["name"] for item in client.get("/api/clients", params={"q": "glob"}).json()["clients"]] == ["Globex"]
    assert client.get("/api/clients", params={"q": "100%_"}).json()["clients"] == []


def test_edit_archive_and_reactivate_a_client(client):
    record = new_client(client, "Globex")
    edited = client.patch(f"/api/clients/{record['id']}", json={"name": "Globex SA", "description": "new"})
    assert edited.status_code == 200
    assert edited.json()["client"]["name"] == "Globex SA"
    assert edited.json()["client"]["slug"] == "Globex"  # the folder never moves
    archived = client.post(f"/api/clients/{record['id']}/archive").json()["client"]
    assert archived["status"] == "archived"
    assert [item["name"] for item in client.get("/api/clients", params={"status": "active"}).json()["clients"]] == []
    assert client.post(f"/api/clients/{record['id']}/reactivate").json()["client"]["status"] == "active"
    bad = client.patch(f"/api/clients/{record['id']}", json={"status": "deleted"})
    assert bad.status_code == 400
    assert client.get("/api/clients/999").status_code == 404


def test_projects_are_created_under_the_chosen_client(client, data_root):
    globex = new_client(client, "Globex")
    acme = new_client(client, "Acme")
    response = client.post(f"/api/clients/{globex['id']}/projects", json={"name": "demo_project",
                                                                             "description": "sample cards"})
    assert response.status_code == 201
    project = response.json()["project"]
    assert project["clientId"] == globex["id"] and project["clientName"] == "Globex"
    assert project["status"] == "active" and project["acceptsNewAssets"] is True
    for kind in ("datasets", "checkpoints", "experiments"):
        assert (data_root / "Globex" / "demo_project" / kind).is_dir()
    same_name_elsewhere = client.post("/api/projects", json={"clientId": acme["id"], "name": "demo_project"})
    assert same_name_elsewhere.status_code == 201
    assert same_name_elsewhere.json()["project"]["clientId"] == acme["id"]
    duplicate = client.post("/api/projects", json={"client_id": globex["id"], "name": "DEMO_PROJECT"})
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "PROJECT_EXISTS"
    assert client.post("/api/projects", json={"name": "x"}).json()["error"] == "Choose a client."
    assert client.post("/api/projects", json={"client_id": 999, "name": "x"}).status_code == 404
    detail = client.get(f"/api/clients/{globex['id']}").json()["client"]
    assert [item["name"] for item in detail["projects"]] == ["demo_project"]
    assert detail["projects"][0]["counts"] == {"runs": 0, "evaluations": 0, "tags": 0, "datasets": 0,
                                               "checkpoints": 0, "sessions": 0}


def test_list_projects_filters_by_client_status_and_accepting(client):
    globex = new_client(client, "Globex")
    acme = new_client(client, "Acme")
    first = create_project(client, "Globex", "demo_project")
    create_project(client, "Acme", "welding")
    names = lambda **params: [item["name"] for item in client.get("/api/projects", params=params).json()["projects"]]  # noqa: E731
    assert names(client_id=globex["id"]) == ["demo_project"]
    assert names(q="weld") == ["welding"] and names(q="acme") == ["welding"]
    client.post(f"/api/projects/{first['id']}/archive")
    assert names(status="archived") == ["demo_project"]
    assert names(accepting="1") == ["welding"]
    client.post(f"/api/clients/{acme['id']}/archive")
    assert names(accepting="1") == []
    assert names() == ["welding", "demo_project"] or set(names()) == {"welding", "demo_project"}


def test_a_project_cannot_move_to_another_client(client):
    project = create_project(client, "Globex", "demo_project")
    acme = new_client(client, "Acme")
    response = client.patch(f"/api/projects/{project['id']}", json={"client_id": acme["id"]})
    assert response.status_code == 400 and response.json()["code"] == "PROJECT_CLIENT_FIXED"


def test_archived_clients_take_no_new_projects(client):
    record = new_client(client, "Globex")
    client.post(f"/api/clients/{record['id']}/archive")
    response = client.post("/api/projects", json={"client_id": record["id"], "name": "new"})
    assert response.status_code == 409 and response.json()["code"] == "CLIENT_ARCHIVED"


def test_names_cannot_escape_the_data_root_or_take_reserved_folders(client, data_root):
    escaped = new_client(client, "../../etc")
    assert escaped["slug"] == "etc" and (data_root / "etc").is_dir()
    reserved = new_client(client, "Datasets")
    assert reserved["slug"] == "Datasets_2"
    (data_root / "Stray").mkdir()
    (data_root / "Stray" / "file.txt").write_text("not ours")
    stray = new_client(client, "Stray")
    assert stray["slug"] == "Stray_2"  # an unknown folder on disk is never adopted
    assert (data_root / "Stray" / "file.txt").read_text() == "not ours"


def test_delete_is_admin_only_and_refused_while_history_exists(client, admin, data_root):
    project = create_project(client, "Globex", "demo_project")
    client_id = project["clientId"]
    assert client.delete(f"/api/projects/{project['id']}").status_code == 403
    make_image(data_root / "Globex" / "demo_project" / "datasets" / "raw" / "a.png")
    refused = admin.delete(f"/api/projects/{project['id']}")
    assert refused.status_code == 409 and refused.json()["code"] == "PROJECT_HAS_ASSETS"
    assert admin.delete(f"/api/clients/{client_id}").json()["code"] == "CLIENT_HAS_PROJECTS"
    (data_root / "Globex" / "demo_project" / "datasets" / "raw" / "a.png").unlink()
    assert admin.delete(f"/api/projects/{project['id']}").status_code == 200
    assert not (data_root / "Globex" / "demo_project").exists()
    assert admin.delete(f"/api/clients/{client_id}").status_code == 200
    assert not (data_root / "Globex").exists()


def test_metadata_is_kept_for_later_use(client):
    record = new_client(client, "Globex", metadata={"documents": [{"kind": "pdf", "ref": "contract"}]})
    assert record["metadata"] == {"documents": [{"kind": "pdf", "ref": "contract"}]}
    assert client.post("/api/clients", json={"name": "Bad", "metadata": [1]}).status_code == 400


def test_readiness_checks_the_database_and_the_data_root(app, client, data_root):
    response = client.get("/api/health/ready")
    assert response.status_code == 200 and response.json()["checks"] == {"database": "ok", "data_root": "ok"}


def test_records_show_who_created_them(client, admin):
    record = new_client(client, "Globex")
    assert record["createdBy"]["name"] == "Member" and record["createdBy"]["email"] == "member@test"
    response = admin.post(f"/api/clients/{record['id']}/projects", json={"name": "demo_project"})
    project = response.json()["project"]
    assert project["createdBy"]["name"] == "Admin"
    listed = client.get(f"/api/clients/{record['id']}").json()["client"]
    assert listed["createdBy"]["name"] == "Member" and listed["projects"][0]["createdBy"]["name"] == "Admin"
    assert client.get("/api/projects").json()["projects"][0]["createdBy"]["email"] == "admin@test"
