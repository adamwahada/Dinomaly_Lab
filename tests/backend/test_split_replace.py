"""Splitting a dataset that needs it: next to the original, or in its place (administrators only)."""

from __future__ import annotations

import json
import os
import time

import pytest

from conftest import create_project, make_raw_folder
from test_deletes import add_job


@pytest.fixture()
def project(client, admin, data_root):
    created = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_raw_folder(root, "raw")
    return {"id": created["id"], "datasets": root}


def split(who, project, **values):
    body = {"project_id": project["id"], "source": str(project["datasets"] / "raw"), "destination_name": "raw_split",
            "train_percent": 60, **values}
    return who.post("/api/split", json=body)


def listed(who, project):
    return {item["name"]: item for item in who.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]}


def test_the_listing_gives_every_dataset_a_modified_date(admin, project):
    folder = project["datasets"] / "raw"
    os.utime(folder, (1_700_000_000, 1_700_000_000))
    assert listed(admin, project)["raw"]["modified_at"] == "2023-11-14T22:13:20Z"


def test_a_split_keeps_the_original_by_default(client, project):
    done = split(client, project)                                    # any member may split
    assert done.status_code == 200, done.text
    assert (project["datasets"] / "raw/good").is_dir() and (project["datasets"] / "raw_split/train/good").is_dir()
    folders = listed(client, project)
    assert folders["raw"]["state"] == "needs_split" and folders["raw_split"]["state"] == "ready"
    assert time.time() - os.stat(project["datasets"] / "raw_split").st_mtime < 120   # new, so it sorts as the latest


def test_only_an_administrator_may_replace_the_original(client, project):
    refused = split(client, project, replace_original=True)
    assert refused.status_code == 403 and refused.json()["code"] == "ADMIN_ONLY"
    assert (project["datasets"] / "raw/good").is_dir() and not (project["datasets"] / "raw_split").exists()


def test_replacing_leaves_only_the_split_dataset_under_the_original_name(admin, project):
    done = split(admin, project, replace_original=True, destination_name="ignored_name")
    assert done.status_code == 200, done.text
    folders = listed(admin, project)
    assert list(folders) == ["raw"] and folders["raw"]["state"] == "ready"          # the typed name does not matter
    assert (folders["raw"]["train_good"], folders["raw"]["test_good"], folders["raw"]["test_bad"]) == (3, 2, 2)
    assert not (project["datasets"] / "raw/good").exists() and not (project["datasets"] / "raw/bad").exists()
    assert [item.name for item in project["datasets"].iterdir()] == ["raw"]         # no leftovers, hidden or not
    audit = json.loads((project["datasets"] / "raw/source_audit.json").read_text())
    assert audit["destination"] == str(project["datasets"] / "raw") and audit["replaced_original"] is True
    assert split(admin, project, replace_original=True).status_code == 400          # it is no longer a dataset to split


def test_replacing_is_refused_while_a_run_uses_the_original(app, admin, project):
    add_job(app, project, "running", config={"dataset_path": str(project["datasets"] / "raw")})
    refused = split(admin, project, replace_original=True)
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE"
    assert (project["datasets"] / "raw/good").is_dir()
    assert [item.name for item in project["datasets"].iterdir()] == ["raw"]         # the half-made split was cleaned up


def test_a_failed_replace_changes_nothing(admin, project):
    (project["datasets"] / "raw/bad").rename(project["datasets"] / "raw/other")       # no bad folder any more
    failed = split(admin, project, replace_original=True)
    assert failed.status_code == 400
    assert sorted(item.name for item in project["datasets"].iterdir()) == ["raw"]
    assert (project["datasets"] / "raw/good").is_dir()


def test_only_a_dataset_folder_of_the_project_can_replace_itself(admin, project, data_root):
    nested = project["datasets"] / "raw" / "good"
    assert split(admin, project, replace_original=True, source=str(nested)).status_code == 400
    assert split(admin, project, replace_original=True, source=str(data_root)).status_code == 400
    assert split(admin, project, replace_original=True, source="").status_code == 400
    assert (project["datasets"] / "raw/good").is_dir()


def test_the_source_may_be_given_relative_to_the_datasets_folder(client, admin, project):
    done = client.post("/api/split", json={"project_id": project["id"], "source": "raw", "destination_name": "by_name", "train_percent": 60})
    assert done.status_code == 200, done.text
    assert (project["datasets"] / "by_name/train/good").is_dir()
    assert client.post("/api/split", json={"project_id": project["id"], "source": "../../..", "destination_name": "x",
                                           "train_percent": 60}).status_code == 400
    assert not (project["datasets"] / "x").exists()
    replaced = split(admin, project, replace_original=True, source="raw")
    assert replaced.status_code == 200 and listed(admin, project)["raw"]["state"] == "ready"
