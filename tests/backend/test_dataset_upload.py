"""Dataset uploads: what is accepted, and everything that must be refused."""

from __future__ import annotations

import io
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.app.services import upload_service
from conftest import ORIGIN, PASSWORD, create_project, sign_in

OCTET = {"Content-Type": "application/octet-stream"}


def png(color=(10, 120, 60), size=(16, 16)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def jpg(color=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buffer, "JPEG")
    return buffer.getvalue()


def make_zip(entries: dict, *, links: dict | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        for name, target in (links or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, target)
    return buffer.getvalue()


@pytest.fixture()
def project(client, data_root):
    return create_project(client, "Globex", "pcb_demo")


def start(client, project, name="uploaded"):
    return client.post("/api/datasets/upload", json={"project_id": project["id"], "name": name})


def put(client, project, token, path, data, **kwargs):
    return client.post(f"/api/datasets/upload/{token}/file", params={"project_id": project["id"], "path": path},
                       content=data, headers=OCTET, **kwargs)


def finish(client, project, token):
    return client.post(f"/api/datasets/upload/{token}/finish", json={"project_id": project["id"]})


def upload_all(client, project, name, files: dict):
    token = start(client, project, name).json()["upload_id"]
    for path, data in files.items():
        response = put(client, project, token, path, data)
        assert response.status_code == 200, (path, response.text)
    return token, finish(client, project, token)


def datasets_dir(data_root: Path) -> Path:
    return data_root / "Globex" / "pcb_demo" / "datasets"


def staging(data_root: Path) -> list[str]:
    return [item.name for item in datasets_dir(data_root).iterdir() if item.name.startswith(".upload-")]


def ready_files() -> dict:
    files = {f"train/good/g{i}.png": png() for i in range(3)}
    files.update({"test/good/t0.png": png(), "test/bad/b0.jpg": jpg(), "ground_truth/bad/b0.png": png((255, 255, 255))})
    return files


def test_a_ready_dataset_is_stored_exactly_as_sent(client, project, data_root):
    token, response = upload_all(client, project, "F1_new", ready_files())
    assert response.status_code == 200, response.text
    dataset = response.json()["dataset"]
    assert dataset["state"] == "ready" and dataset["counts"] == {"train_good": 3, "test_good": 1, "test_bad": 1, "masks": 1}
    folder = datasets_dir(data_root) / "F1_new"
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()) == sorted(ready_files())
    assert (folder / "train/good/g0.png").read_bytes() == ready_files()["train/good/g0.png"]
    assert staging(data_root) == []                       # nothing left behind
    listed = client.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]
    assert [(f["name"], f["state"]) for f in listed] == [("F1_new", "ready")]
    assert [d["name"] for d in client.get("/api/ready", params={"project_id": project["id"]}).json()["datasets"]] == ["F1_new"]


def test_good_and_bad_folders_need_a_split(client, project):
    files = {**{f"good/g{i}.png": png() for i in range(5)}, "anomaly/a0.png": png((250, 0, 0))}
    _, response = upload_all(client, project, "raw_batch", files)
    assert response.json()["dataset"]["state"] == "needs_split"
    assert response.json()["dataset"]["counts"] == {"good": 5, "bad": 1}
    listed = client.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]
    assert listed[0]["state"] == "needs_split"


def test_unarranged_images_are_accepted_but_reported(client, project):
    _, response = upload_all(client, project, "loose", {"a.png": png(), "b.png": png()})
    assert response.json()["dataset"]["state"] == "other"


def test_a_wrapper_folder_in_a_zip_reports_the_dataset_inside(client, project):
    files = {f"wrapped/{k}": v for k, v in ready_files().items()}
    _, response = upload_all(client, project, "zipped", {"data.zip": make_zip(files)})
    dataset = response.json()["dataset"]
    assert dataset["state"] == "other" and dataset["nested_ready"] == ["wrapped"]


def test_a_zip_is_extracted_with_its_folders(client, project, data_root):
    _, response = upload_all(client, project, "from_zip", {"set.zip": make_zip(ready_files())})
    assert response.json()["dataset"]["state"] == "ready"
    assert (datasets_dir(data_root) / "from_zip/test/bad/b0.jpg").is_file()
    assert not list((datasets_dir(data_root) / "from_zip").rglob("*.zip"))


def test_mac_and_windows_junk_in_a_zip_is_dropped(client, project, data_root):
    files = {**ready_files(), "__MACOSX/._g0.png": b"junk", ".DS_Store": b"x", "train/good/Thumbs.db": b"x"}
    _, response = upload_all(client, project, "junky", {"x.zip": make_zip(files)})
    assert response.json()["dataset"]["images"] == 6
    assert not (datasets_dir(data_root) / "junky/__MACOSX").exists()


def test_box_files_must_be_valid_json(client, project):
    token = start(client, project).json()["upload_id"]
    assert put(client, project, token, "boxes.json", b'{"a.png": []}').status_code == 200
    bad = put(client, project, token, "other.json", b"not json")
    assert bad.status_code == 400 and "valid JSON" in bad.json()["error"]


@pytest.mark.parametrize("path", ["../escape.png", "a/../../escape.png", "/etc/x.png", "C:/x.png", ".hidden/x.png", "a/.x.png",
                                  "a//b.png", "x\x00.png", "a/" * 9 + "x.png"])
def test_unsafe_paths_are_refused(client, project, data_root, path):
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, path, png())
    assert response.status_code == 400, path
    assert not (data_root / "escape.png").exists() and not (datasets_dir(data_root).parent / "escape.png").exists()


@pytest.mark.parametrize(("path", "data"), [
    ("run.sh", b"#!/bin/sh\nrm -rf /"), ("evil.py", b"print(1)"), ("notes.txt", b"hi"), ("a.exe", b"MZ"),
    ("noextension", png()), ("x.svg", b"<svg/>"), ("x.gif", b"GIF89a"),
])
def test_other_file_types_are_refused(client, project, path, data):
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, path, data)
    assert response.status_code == 400 and "not an accepted format" in response.json()["error"]


def test_images_must_really_be_images(client, project):
    token = start(client, project).json()["upload_id"]
    assert "not a valid image" in put(client, project, token, "fake.png", b"<?php echo 1; ?>").json()["error"]
    assert "not a valid image" in put(client, project, token, "truncated.png", png()[:60]).json()["error"]
    mismatch = put(client, project, token, "wrong.jpg", png())
    assert mismatch.status_code == 400 and "does not match" in mismatch.json()["error"]
    assert put(client, project, token, "empty.png", b"").status_code == 400


def test_images_with_absurd_dimensions_are_refused(client, project, monkeypatch):
    monkeypatch.setattr(upload_service, "MAX_PIXELS", 100)
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, "big.png", png(size=(16, 16)))
    assert response.status_code == 400 and "dimensions" in response.json()["error"]


def test_a_failed_file_leaves_no_trace_and_the_upload_can_continue(client, project, data_root):
    token = start(client, project).json()["upload_id"]
    assert put(client, project, token, "train/good/a.png", png()).status_code == 200
    assert put(client, project, token, "train/good/bad.png", b"nope").status_code == 400
    staged = datasets_dir(data_root) / f".upload-{token}" / "data" / "train/good"
    assert sorted(p.name for p in staged.iterdir()) == ["a.png"]


def test_the_same_file_twice_is_refused(client, project):
    token = start(client, project).json()["upload_id"]
    assert put(client, project, token, "a.png", png()).status_code == 200
    assert "already uploaded" in put(client, project, token, "a.png", png()).json()["error"]


def test_oversized_files_are_refused_while_streaming(client, project, monkeypatch):
    monkeypatch.setattr(upload_service, "MAX_IMAGE_BYTES", 100)
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, "big.png", png(size=(200, 200)))
    assert response.status_code == 413


def test_the_total_size_and_file_count_are_limited(client, project, monkeypatch):
    monkeypatch.setattr(upload_service, "MAX_FILES", 2)
    token = start(client, project).json()["upload_id"]
    assert put(client, project, token, "a.png", png()).status_code == 200
    assert put(client, project, token, "b.png", png()).status_code == 200
    assert put(client, project, token, "c.png", png()).status_code == 413
    monkeypatch.setattr(upload_service, "MAX_FILES", 100)
    monkeypatch.setattr(upload_service, "MAX_TOTAL_BYTES", len(png()) + 10)
    assert put(client, project, token, "d.png", png()).status_code == 413


@pytest.mark.parametrize(("entries", "links", "message"), [
    ({"../evil.png": png()}, None, "'..'"),
    ({"/abs/evil.png": png()}, None, "absolute"),
    ({"a.png": png(), "A.PNG": png()}, None, "twice"),
    ({"run.sh": b"x", "a.png": png()}, None, "Not accepted"),
    ({"inner.zip": b"PK"}, None, "inside a zip"),
    ({"a.png": png()}, {"link.png": "/etc/passwd"}, "links"),
    ({"fake.png": b"not an image"}, None, "not a valid image"),
])
def test_hostile_zips_are_refused_and_leave_nothing(client, project, data_root, entries, links, message):
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, "bad.zip", make_zip(entries, links=links))
    assert response.status_code == 400 and message in response.json()["error"], response.text
    client.delete(f"/api/datasets/upload/{token}", params={"project_id": project["id"]})
    assert staging(data_root) == []
    assert not (datasets_dir(data_root).parent / "evil.png").exists() and not (data_root / "evil.png").exists()


def test_a_zip_bomb_is_refused(client, project):
    bomb = make_zip({"huge.png": b"\x00" * (30 << 20)})
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, "bomb.zip", bomb)
    assert response.status_code == 400 and "compression ratio" in response.json()["error"]


def test_a_lying_zip_header_is_caught_while_extracting(client, project, monkeypatch):
    data = make_zip({"a.png": png(size=(300, 300))})
    real = zipfile.ZipInfo.__init__
    token = start(client, project).json()["upload_id"]
    original = upload_service.zipfile.ZipFile.infolist

    def lying(self):
        infos = original(self)
        for info in infos:
            info.file_size = 10  # the header claims 10 bytes, the member is larger
        return infos

    monkeypatch.setattr(upload_service.zipfile.ZipFile, "infolist", lying)
    response = put(client, project, token, "x.zip", data)
    assert response.status_code == 400 and "damaged" in response.json()["error"]
    assert real is not None


def test_encrypted_and_damaged_zips_are_refused(client, project):
    token = start(client, project).json()["upload_id"]
    assert "damaged" in put(client, project, token, "x.zip", b"this is not a zip").json()["error"]
    data = bytearray(make_zip({"a.png": png()}))
    pos = data.find(b"PK\x01\x02")
    data[pos + 8] |= 0x01  # set the "encrypted" flag in the central directory
    assert "Encrypted" in put(client, project, token, "y.zip", bytes(data)).json()["error"]


def test_a_zip_cannot_be_hidden_in_a_folder(client, project):
    token = start(client, project).json()["upload_id"]
    assert "on its own" in put(client, project, token, "sub/x.zip", make_zip({"a.png": png()})).json()["error"]


@pytest.mark.parametrize("name", ["", "..", "a/b", ".hidden", "x y", "a" * 65, "é", "-start"])
def test_dataset_names_are_checked(client, project, name):
    assert start(client, project, name).status_code == 400


def test_an_existing_dataset_is_never_overwritten(client, project, data_root):
    upload_all(client, project, "same", {"a.png": png()})
    assert start(client, project, "same").status_code == 409
    assert start(client, project, "SAME").status_code == 409
    # the name could also be taken between start and finish
    token = start(client, project, "racing").json()["upload_id"]
    put(client, project, token, "a.png", png())
    (datasets_dir(data_root) / "racing").mkdir()
    assert finish(client, project, token).status_code == 409


def test_finish_needs_at_least_one_image(client, project):
    token = start(client, project).json()["upload_id"]
    assert finish(client, project, token).status_code == 400
    put(client, project, token, "boxes.json", b"{}")
    assert finish(client, project, token).status_code == 400


def test_only_signed_in_same_origin_requests_on_active_projects_upload(app, client, project):
    assert client.post("/api/datasets/upload", json={"project_id": project["id"], "name": "x"},
                       headers={"Origin": "https://evil"}).status_code == 403
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as anonymous:
        assert anonymous.post("/api/datasets/upload", json={"project_id": project["id"], "name": "x"}).status_code == 401
    token = start(client, project).json()["upload_id"]
    wrong_type = client.post(f"/api/datasets/upload/{token}/file", params={"project_id": project["id"], "path": "a.png"},
                             content=png(), headers={"Content-Type": "image/png"})
    assert wrong_type.status_code == 415
    client.post(f"/api/projects/{project['id']}/archive")
    refused = start(client, project)
    assert refused.status_code == 409 and refused.json()["code"] == "PROJECT_ARCHIVED"
    assert put(client, project, token, "a.png", png()).status_code == 409


def test_an_upload_belongs_to_its_user_and_its_project(app, client, admin, project):
    other = create_project(client, "Acme", "welding")
    token = start(client, project).json()["upload_id"]
    assert "Unknown upload" in put(admin, project, token, "a.png", png()).json()["error"]       # another user
    assert "Unknown upload" in put(client, other, token, "a.png", png()).json()["error"]        # another project
    assert finish(admin, project, token).status_code == 400
    assert put(client, project, "../../etc", "a.png", png()).status_code == 400                 # not a token


def test_abort_removes_everything_and_stale_uploads_are_swept(client, project, data_root, monkeypatch):
    token = start(client, project).json()["upload_id"]
    put(client, project, token, "a.png", png())
    assert client.delete(f"/api/datasets/upload/{token}", params={"project_id": project["id"]}).status_code == 200
    assert staging(data_root) == []
    old = start(client, project, "old").json()["upload_id"]
    monkeypatch.setattr(upload_service, "STALE_SECONDS", -1)
    start(client, project, "new")
    assert f".upload-{old}" not in staging(data_root)


def test_a_restart_in_the_middle_of_an_upload_does_not_lose_it(app, client, project):
    token = start(client, project).json()["upload_id"]
    put(client, project, token, "train/good/a.png", png())
    app.state.upload_service._sessions.clear()                  # the server restarted
    assert put(client, project, token, "train/good/b.png", png()).status_code == 200
    assert finish(client, project, token).json()["dataset"]["images"] == 2


def test_the_free_disk_space_is_protected(client, project, monkeypatch):
    monkeypatch.setattr(upload_service, "MIN_FREE_BYTES", 1 << 62)
    assert start(client, project).status_code == 507


def test_a_website_zip_gets_one_short_message_not_one_line_per_file(client, project):
    page = {f"smart/document/assets/css/file{i}.css": b"body{}" for i in range(40)}
    page.update({"smart/apex.html": b"<html/>", "smart/fonts/icons.woff2": b"x", "smart/app.js": b"1", "smart/logo.svg": b"<svg/>",
                 "smart/a.map": b"{}"})
    token = start(client, project).json()["upload_id"]
    response = put(client, project, token, "site.zip", make_zip(page))
    message = response.json()["error"]
    assert response.status_code == 400 and message.startswith("Not accepted: the zip has 45 file(s) that are not images")
    assert len(message) < 160 and "smart/" not in message and ".css" in message


def test_the_listing_shows_how_each_dataset_is_split(client, project):
    upload_all(client, project, "ready_one", ready_files())
    upload_all(client, project, "raw_one", {**{f"good/g{i}.png": png() for i in range(5)}, "anomaly/a0.png": png((250, 0, 0)),
                                           "anomaly/a1.png": png((240, 0, 0))})
    folders = {f["name"]: f for f in client.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]}
    ready, raw = folders["ready_one"], folders["raw_one"]
    assert (ready["images"], ready["train_good"], ready["test_good"], ready["test_bad"], ready["masks"]) == (5, 3, 1, 1, 1)
    assert (raw["images"], raw["source_good"], raw["source_bad"], raw["train_good"]) == (7, 5, 2, 0)
