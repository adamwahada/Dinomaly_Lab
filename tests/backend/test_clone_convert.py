"""Cloning a dataset, and giving a clone a colour conversion (originals are never converted)."""

from __future__ import annotations

import hashlib
import json
import os
import time

import pytest
from PIL import Image

from backend.app.services import clone_service
from conftest import create_project, make_ready_dataset
from test_deletes import add_job


@pytest.fixture()
def project(client, admin, data_root):
    created = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_ready_dataset(root, "raw")
    return {"id": created["id"], "datasets": root}


def clone(who, project, source="raw", name="raw_v1"):
    return who.post("/api/datasets/clone", json={"project_id": project["id"], "source": source, "name": name})


def convert(who, project, name="raw_v1", mode="hsv"):
    return who.post("/api/datasets/convert", json={"project_id": project["id"], "name": name, "mode": mode})


def listed(who, project):
    return {item["name"]: item for item in who.get("/api/browse", params={"project_id": project["id"]}).json()["folders"]}


def digest(folder):
    """Every file of a folder with its content hash (hidden marker files left out)."""
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file() and not path.name.startswith(".")}


def leftovers(project):
    return [item.name for item in project["datasets"].iterdir() if item.name.startswith(".")]


# -- clone -----------------------------------------------------------------------------------------------


def test_a_member_clones_a_dataset_completely_and_the_original_is_untouched(client, project):
    before = digest(project["datasets"] / "raw")
    done = clone(client, project)
    assert done.status_code == 200, done.text
    assert done.json()["cloned_from"] == "raw" and done.json()["files"] == 6
    assert digest(project["datasets"] / "raw_v1") == before == digest(project["datasets"] / "raw")   # masks included
    assert leftovers(project) == []
    folders = listed(client, project)
    assert folders["raw"]["clone"] is None
    assert folders["raw_v1"]["clone"] == {"from": "raw", "converted_to": None}
    assert time.time() - os.stat(project["datasets"] / "raw_v1").st_mtime < 120        # new, so it sorts as the latest


def test_the_clone_marker_cannot_come_from_an_upload_and_names_are_checked(client, project):
    marker = project["datasets"] / "raw/.dinomaly-clone.json"
    marker.write_text(json.dumps({"cloned_from": "x", "converted_to": "hsv"}))
    assert listed(client, project)["raw"]["clone"] == {"from": "x", "converted_to": "hsv"}   # a hand-made marker is a marker...
    marker.write_text("{not json")
    assert listed(client, project)["raw"]["clone"] is None                                    # ...a damaged one is nothing
    marker.unlink()
    for bad in ("", " ", ".hidden", "a/b", "../x", "x" * 65, "a b"):
        assert clone(client, project, name=bad).status_code == 400, bad
    assert clone(client, project, name="RAW").status_code == 409                               # same name, other case
    assert clone(client, project, source="nothing").status_code == 404
    assert clone(client, project, source="../..").status_code == 400
    assert leftovers(project) == [] and sorted(p.name for p in project["datasets"].iterdir()) == ["raw"]


def test_a_clone_of_a_clone_remembers_the_conversion_and_each_clone_has_its_own_files(client, project):
    assert clone(client, project).status_code == 200
    assert convert(client, project, "raw_v1", "hs").status_code == 200
    assert clone(client, project, source="raw_v1", name="raw_v1_v1").status_code == 200
    assert listed(client, project)["raw_v1_v1"]["clone"] == {"from": "raw_v1", "converted_to": "hs"}
    assert digest(project["datasets"] / "raw_v1_v1") == digest(project["datasets"] / "raw_v1")
    assert digest(project["datasets"] / "raw") != digest(project["datasets"] / "raw_v1")


def test_links_are_followed_inside_the_project_but_never_outside(client, project, data_root, tmp_path):
    outside = tmp_path / "secret.png"
    Image.new("RGB", (16, 16)).save(outside)
    (project["datasets"] / "raw/train/good/link.png").symlink_to(outside)
    assert clone(client, project).status_code == 400
    (project["datasets"] / "raw/train/good/link.png").unlink()
    (project["datasets"] / "raw/train/good/inner.png").symlink_to(project["datasets"] / "raw/train/good/g0.png")
    assert clone(client, project).status_code == 200
    assert not (project["datasets"] / "raw_v1/train/good/inner.png").is_symlink()              # copied as a real file
    (project["datasets"] / "raw/loop").symlink_to(project["datasets"] / "raw")
    assert clone(client, project, name="raw_v2").status_code == 400                            # a link to a folder: no loops
    assert leftovers(project) == []


def test_a_failed_clone_leaves_nothing_behind(client, project, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("disk exploded")
    monkeypatch.setattr(clone_service.shutil, "copytree", boom)
    assert clone(client, project).status_code == 400
    assert sorted(p.name for p in project["datasets"].iterdir()) == ["raw"]


def test_cloning_needs_a_project_that_takes_new_assets_and_one_the_account_may_use(client, admin, project):
    assert admin.post(f"/api/projects/{project['id']}/archive").status_code == 200
    assert clone(client, project).status_code in (400, 409)
    assert not (project["datasets"] / "raw_v1").exists()


# -- convert ---------------------------------------------------------------------------------------------


def test_an_original_cannot_be_converted(client, project):
    before = digest(project["datasets"] / "raw")
    refused = convert(client, project, name="raw")
    assert refused.status_code == 409 and refused.json()["code"] == "NOT_A_CLONE"
    assert digest(project["datasets"] / "raw") == before and leftovers(project) == []


@pytest.mark.parametrize("mode", ["hsv", "hs", "lab_a", "hue"])
def test_a_clone_is_converted_in_place_and_only_its_images_change(client, project, mode):
    assert clone(client, project).status_code == 200
    original = digest(project["datasets"] / "raw")
    done = convert(client, project, mode=mode)
    assert done.status_code == 200, done.text
    assert done.json()["converted"] == 5 and done.json()["copied"] >= 1
    converted = digest(project["datasets"] / "raw_v1")
    changed = {name for name in original if converted.get(name) != original[name]}
    assert changed == {name for name in original if not name.startswith("ground_truth")}      # every image, no mask
    assert (project["datasets"] / f"raw_v1/{mode}_conversion_summary.json").is_file()
    assert digest(project["datasets"] / "raw") == original                                     # the original is untouched
    assert listed(client, project)["raw_v1"]["clone"] == {"from": "raw", "converted_to": mode}
    assert leftovers(project) == []
    source = Image.open(project["datasets"] / "raw/train/good/g0.png").convert("RGB")
    result = Image.open(project["datasets"] / "raw_v1/train/good/g0.png")
    assert result.mode == "RGB" and result.size == source.size
    if mode == "hsv":
        assert result.tobytes() == Image.merge("RGB", source.convert("HSV").split()).tobytes()
    if mode == "hs":
        assert set(result.tobytes()[2::3]) == {255}                                              # Value fixed
    if mode == "hue":
        assert result.tobytes() == hue_reference(source).tobytes()                              # the reference transform_hue, exactly
    if mode == "lab_a":
        data = result.tobytes()
        assert data[0::3] == data[1::3] == data[2::3]                                            # A repeated as R, G and B


def hue_reference(image):
    """transform_data_yolo.py (the reference hue script): transform_hue, verbatim (it reads the image with OpenCV, as BGR)."""
    import cv2
    import numpy as np
    image_bgr = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2HSV)
    H, S, V = cv2.split(hsv)
    H_visual_hsv = cv2.merge([H, np.full_like(H, 255), np.full_like(H, 255)])
    H_visual_bgr = cv2.cvtColor(H_visual_hsv, cv2.COLOR_HSV2BGR)
    return Image.fromarray(cv2.cvtColor(H_visual_bgr, cv2.COLOR_BGR2RGB))


def test_hue_keeps_the_colour_and_drops_saturation_and_brightness():
    import numpy as np
    from dataset_ops.conversion.hue import rgb_to_hue_image
    rng = np.random.default_rng(3)
    source = Image.fromarray(rng.integers(0, 256, (40, 60, 3), dtype=np.uint8))
    out = rgb_to_hue_image(source)
    assert out.mode == "RGB" and out.size == source.size and out.tobytes() == hue_reference(source).tobytes()
    dark, pale = Image.new("RGB", (4, 4), (10, 40, 10)), Image.new("RGB", (4, 4), (200, 250, 200))
    assert rgb_to_hue_image(dark).tobytes() == rgb_to_hue_image(pale).tobytes()                 # same hue, same result
    assert max(np.asarray(rgb_to_hue_image(dark))[0, 0]) == 255                                 # fully bright


def test_a_clone_is_converted_once(client, project):
    assert clone(client, project).status_code == 200
    assert convert(client, project, mode="hs").status_code == 200
    again = convert(client, project, mode="hsv")
    assert again.status_code == 409 and again.json()["code"] == "ALREADY_CONVERTED"
    assert listed(client, project)["raw_v1"]["clone"]["converted_to"] == "hs"


def test_conversion_rejects_unknown_modes_and_missing_datasets(client, project):
    assert clone(client, project).status_code == 200
    for mode in ("", "rgb", "HSV", "../x", None):
        assert convert(client, project, mode=mode).status_code == 400, mode
    assert convert(client, project, name="nothing").status_code == 404
    assert digest(project["datasets"] / "raw_v1") == digest(project["datasets"] / "raw")


def test_a_clone_in_use_is_not_converted_and_nothing_is_left(app, client, project):
    assert clone(client, project).status_code == 200
    before = digest(project["datasets"] / "raw_v1")
    add_job(app, project, "running", config={"dataset_path": str(project["datasets"] / "raw_v1")})
    refused = convert(client, project)
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE"
    assert digest(project["datasets"] / "raw_v1") == before and leftovers(project) == []


def test_a_failed_conversion_leaves_the_clone_as_it_was(client, project, monkeypatch):
    assert clone(client, project).status_code == 200
    before = digest(project["datasets"] / "raw_v1")

    def boom(*args, **kwargs):
        raise OSError("disk exploded")
    monkeypatch.setattr(clone_service, "convert_tree", boom)
    assert convert(client, project).status_code == 400
    assert digest(project["datasets"] / "raw_v1") == before and leftovers(project) == []
    assert listed(client, project)["raw_v1"]["clone"]["converted_to"] is None                  # still convertible


def test_two_operations_on_one_dataset_do_not_run_together(app, client, project):
    with app.state.asset_service.busy(project["id"], "raw"):
        refused = clone(client, project)
        assert refused.status_code == 409 and refused.json()["code"] == "DATASET_BUSY"
        assert client.post("/api/split", json={"project_id": project["id"], "source": "raw", "destination_name": "s",
                                                "train_percent": 50, "replace_original": True}).status_code == 403   # members: no replace
    assert clone(client, project).status_code == 200


def test_a_restricted_account_can_neither_clone_nor_convert(app, client, admin, project):
    people = {user["email"]: user["id"] for user in admin.get("/api/admin/users").json()["users"]}
    cid = admin.get(f"/api/projects/{project['id']}").json()["project"]["clientId"]
    assert admin.put(f"/api/admin/users/{people['member@test']}/access", json={"deniedClients": [cid], "deniedProjects": []}).status_code == 200
    assert clone(client, project).status_code == 403
    assert convert(client, project).status_code == 403
    assert not (project["datasets"] / "raw_v1").exists()


# -- the colour type of a dataset ----------------------------------------------------------------------


def test_every_dataset_has_a_colour_type_even_when_it_was_converted_with_the_terminal_commands(client, project):
    make_ready_dataset(project["datasets"], "made_by_script_hs")
    (project["datasets"] / "made_by_script_hs/hs_conversion_summary.json").write_text("{}")
    make_ready_dataset(project["datasets"], "twice")
    first, second = project["datasets"] / "twice/hsv_conversion_summary.json", project["datasets"] / "twice/lab_a_conversion_summary.json"
    first.write_text("{}"); second.write_text("{}")
    os.utime(first, (1_700_000_000, 1_700_000_000)); os.utime(second, (1_800_000_000, 1_800_000_000))   # the newest one counts
    folders = listed(client, project)
    assert {name: item["color_mode"] for name, item in folders.items()} == {"raw": "rgb", "made_by_script_hs": "hs", "twice": "lab_a"}
    assert clone(client, project, name="raw_v1").status_code == 200
    assert listed(client, project)["raw_v1"]["color_mode"] == "rgb"
    assert convert(client, project, mode="hsv").status_code == 200
    assert listed(client, project)["raw_v1"]["color_mode"] == "hsv"


def test_a_clone_of_a_script_converted_dataset_cannot_be_converted_again(client, project):
    make_ready_dataset(project["datasets"], "made_by_script_hs")
    (project["datasets"] / "made_by_script_hs/hs_conversion_summary.json").write_text("{}")
    assert clone(client, project, source="made_by_script_hs", name="again").status_code == 200
    assert listed(client, project)["again"]["clone"] == {"from": "made_by_script_hs", "converted_to": "hs"}
    refused = convert(client, project, name="again", mode="hsv")
    assert refused.status_code == 409 and refused.json()["code"] == "ALREADY_CONVERTED"
    assert digest(project["datasets"] / "again") == digest(project["datasets"] / "made_by_script_hs")
