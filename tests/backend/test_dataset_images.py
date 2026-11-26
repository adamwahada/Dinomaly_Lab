"""Editing the images of a dataset: move between groups, delete into the deleted box, restore, wipe, history."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.db.engine import transaction
from backend.app.db.models import DatasetImageEvent, DatasetTrash
from conftest import create_project, make_image
from dataset_ops.layout import dataset_counts
from test_categories import make_multiclass
from test_deletes import TRAIN, add_job


def make_dataset(root, name="DS"):
    dataset = root / name
    for index in range(4):
        make_image(dataset / "train" / "good" / f"g{index}.png")
    for index in range(2):
        make_image(dataset / "test" / "good" / f"t{index}.png")
    make_image(dataset / "test" / "bad" / "b0.png", (250, 0, 0))
    make_image(dataset / "ground_truth" / "bad" / "b0.png", (255, 255, 255))
    make_image(dataset / "test" / "bad" / "b1.png", (250, 0, 0))
    make_image(dataset / "ground_truth" / "bad" / "b1_mask.png", (255, 255, 255))
    make_image(dataset / "test" / "bad" / "b2.png", (250, 0, 0))                    # a defect image without a mask
    return dataset


@pytest.fixture()
def world(client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_dataset(root)
    return {"project": project, "root": root, "ds": root / "DS", "id": project["id"]}


def base(world, dataset="DS"):
    return f"/api/projects/{world['id']}/datasets/{dataset}"


def move(who, world, items, to, dataset="DS"):
    return who.post(f"{base(world, dataset)}/images/move", json={"items": items, "to": to})


def delete(who, world, items, dataset="DS"):
    return who.post(f"{base(world, dataset)}/images/delete", json={"items": items})


def events(app):
    with transaction(app.state.sessions) as session:
        return [(e.action, e.image_name, e.from_group, e.to_group, e.mask_note)
                for e in session.scalars(select(DatasetImageEvent).order_by(DatasetImageEvent.id))]


def names(folder):
    return sorted(item.name for item in folder.iterdir() if item.is_file())


# -- what the browser is told -----------------------------------------------------------------------------------

def test_a_group_folder_of_a_ready_dataset_can_be_edited(client, world):
    listing = client.get("/api/browse", params={"project_id": world["id"], "path": "DS/test/good"}).json()
    assert listing["image_edit"] == {"dataset": "DS", "category": None, "group": "test/good",
                                     "targets": ["train/good", "test/bad"], "trash": 0}
    for path in ("DS", "DS/test", "DS/ground_truth/bad"):
        assert client.get("/api/browse", params={"project_id": world["id"], "path": path}).json()["image_edit"] is None
    review = client.get("/api/browse", params={"project_id": world["id"], "path": "DS", "review": "anomalies"}).json()
    assert review["image_edit"]["group"] == "test/bad" and review["image_edit"]["targets"] == ["train/good", "test/good"]


# -- moving -------------------------------------------------------------------------------------------------------

def test_an_image_moves_to_another_group(app, client, world):
    response = move(client, world, ["DS/test/good/t0.png", "DS/train/good/g0.png"], "test/bad")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(m["name"], m["from"], m["to"], m["mask"]) for m in body["moved"]] == [
        ("t0.png", "test/good", "test/bad", "none"), ("g0.png", "train/good", "test/bad", "none")]
    assert body["moved"][0]["new_relative"] == "DS/test/bad/t0.png" and body["skipped"] == []
    assert names(world["ds"] / "test/bad") == ["b0.png", "b1.png", "b2.png", "g0.png", "t0.png"]
    assert names(world["ds"] / "test/good") == ["t1.png"] and not (world["ds"] / "train/good/g0.png").exists()
    assert events(app) == [("moved", "t0.png", "test/good", "test/bad", None), ("moved", "g0.png", "train/good", "test/bad", None)]


def test_a_defect_image_moved_to_a_good_group_leaves_its_mask_in_the_box(app, client, world):
    body = move(client, world, ["DS/test/bad/b0.png", "DS/test/bad/b1.png", "DS/test/bad/b2.png"], "test/good").json()
    assert [m["mask"] for m in body["moved"]] == ["removed", "removed", "none"]
    assert names(world["ds"] / "test/good") == ["b0.png", "b1.png", "b2.png", "t0.png", "t1.png"]
    assert not (world["ds"] / "test/bad").exists() or names(world["ds"] / "test/bad") == []
    assert not (world["ds"] / "ground_truth/bad/b0.png").exists() and not (world["ds"] / "ground_truth/bad/b1_mask.png").exists()
    box = client.get(f"{base(world)}/trash").json()
    assert sorted((e["name"], e["kind"], e["from"]) for e in box["entries"]) == [("b0.png", "mask", "test/bad"), ("b1.png", "mask", "test/bad")]
    assert all(e["has_mask"] for e in box["entries"])
    assert [e[4] is not None for e in events(app)] == [True, True, False]


def test_moving_to_test_bad_keeps_a_mask_where_it_is(client, world):
    assert move(client, world, ["DS/test/bad/b0.png"], "train/good").json()["moved"][0]["mask"] == "removed"
    # a defect image that stays a defect image keeps its mask (here moved from one bad group name to itself: refused)
    skipped = move(client, world, ["DS/test/bad/b1.png"], "test/bad").json()
    assert skipped["moved"] == [] and "already in test/bad" in skipped["skipped"][0]["reason"]
    assert (world["ds"] / "ground_truth/bad/b1_mask.png").is_file()


def test_names_that_clash_and_paths_that_are_not_images_are_skipped(client, world):
    make_image(world["ds"] / "test/bad/t0.png", (250, 0, 0))
    body = move(client, world, ["DS/test/good/t0.png", "DS/test/good/t1.png", "DS/test/good/nothing.png", "DS/../DS/test/good/t1.png",
                                "DS/test/good/../good/t1.png", "/etc/passwd", "Other/test/good/t1.png",
                                "DS/ground_truth/bad/b0.png", "DS/.trash/x/image/a.png"], "test/bad").json()
    assert [m["name"] for m in body["moved"]] == ["t1.png"]
    reasons = {item["relative"]: item["reason"] for item in body["skipped"]}
    assert "already has a file named t0.png" in reasons["DS/test/good/t0.png"]
    assert len(reasons) == 8 and all(reasons.values())
    assert (world["ds"] / "test/good/t0.png").is_file()                      # the clashing one did not move


def test_the_last_training_image_cannot_leave_train_good(app, client, world):
    refused = delete(client, world, [f"DS/train/good/g{index}.png" for index in range(4)])
    assert refused.status_code == 409 and refused.json()["code"] == "NO_TRAINING_IMAGES"
    assert names(world["ds"] / "train/good") == ["g0.png", "g1.png", "g2.png", "g3.png"] and events(app) == []
    assert delete(client, world, [f"DS/train/good/g{index}.png" for index in range(3)]).status_code == 200
    again = move(client, world, ["DS/train/good/g3.png"], "test/good")
    assert again.status_code == 409 and again.json()["code"] == "NO_TRAINING_IMAGES"
    # moving another image *into* train/good is fine
    assert move(client, world, ["DS/test/good/t0.png"], "train/good").status_code == 200


def test_a_bad_request_is_refused(client, world):
    assert move(client, world, ["DS/test/good/t0.png"], "validation/good").json()["code"] == "INVALID_GROUP"
    assert move(client, world, [], "test/bad").json()["code"] == "NO_IMAGES"
    assert client.post(f"{base(world)}/images/move", json={"to": "test/bad"}).json()["code"] == "NO_IMAGES"
    assert move(client, world, ["DS/test/good/t0.png"], "test/bad", dataset="Missing").status_code == 404


# -- the deleted box --------------------------------------------------------------------------------------------

def test_deleting_sends_the_image_and_its_mask_to_the_box(app, client, world):
    body = delete(client, world, ["DS/test/bad/b0.png", "DS/test/good/t0.png"]).json()
    assert [(t["name"], t["mask"]) for t in body["trashed"]] == [("b0.png", True), ("t0.png", False)]
    assert not (world["ds"] / "test/bad/b0.png").exists() and not (world["ds"] / "ground_truth/bad/b0.png").exists()
    assert dataset_counts(world["ds"])["test_bad"] == 2 and dataset_counts(world["ds"])["masks"] == 1
    entry = world["ds"] / ".trash" / body["trashed"][0]["trash_id"]
    assert (entry / "image/b0.png").is_file() and (entry / "mask/b0.png").is_file() and (entry / "meta.json").is_file()
    box = client.get(f"{base(world)}/trash").json()
    assert [(e["name"], e["from"], e["has_mask"], e["trashed_by"]) for e in box["entries"]] == [
        ("t0.png", "test/good", False, "Member"), ("b0.png", "test/bad", True, "Member")]
    assert box["total_bytes"] > 0
    preview = client.get(box["entries"][1]["preview"])
    assert preview.status_code == 200 and preview.headers["content-type"] == "image/webp"
    listing = client.get("/api/browse", params={"project_id": world["id"], "path": "DS/test/good"}).json()
    assert listing["image_edit"]["trash"] == 2 and [i["name"] for i in listing["images"]] == ["t1.png"]
    assert [e[0] for e in events(app)] == ["deleted", "deleted"]


def test_the_box_is_invisible_to_the_dataset(world, client):
    delete(client, world, ["DS/test/good/t0.png", "DS/test/bad/b0.png"])
    folders = client.get("/api/browse", params={"project_id": world["id"], "path": "DS"}).json()["folders"]
    assert [f["name"] for f in folders] == ["ground_truth", "test", "train"]
    assert client.get("/api/ready", params={"project_id": world["id"]}).json()["datasets"][0]["test_good"] == 1


def test_restoring_puts_everything_back_and_conflicts_are_reported(app, client, world):
    first, second = (t["trash_id"] for t in delete(client, world, ["DS/test/bad/b0.png", "DS/test/good/t0.png"]).json()["trashed"])
    make_image(world["ds"] / "test/good/t0.png")                                # a new file took the name meanwhile
    body = client.post(f"{base(world)}/trash/restore", json={"ids": [first, second, "nope"]}).json()
    assert body["restored"] == [first]
    assert body["skipped"][0]["id"] == second and "already has a file named t0.png" in body["skipped"][0]["reason"]
    assert (world["ds"] / "test/bad/b0.png").is_file() and (world["ds"] / "ground_truth/bad/b0.png").is_file()
    assert not (world["ds"] / ".trash" / first).exists() and (world["ds"] / ".trash" / second).is_dir()
    assert [e["id"] for e in client.get(f"{base(world)}/trash").json()["entries"]] == [second]
    again = client.post(f"{base(world)}/trash/restore", json={"all": True}).json()
    assert again["restored"] == [] and len(again["skipped"]) == 1
    assert events(app)[-1][0] == "restored"
    assert client.post(f"{base(world)}/trash/restore", json={}).json()["code"] == "NO_ENTRIES"


def test_a_moved_images_mask_is_restored_only_next_to_its_image(client, world):
    move(client, world, ["DS/test/bad/b0.png"], "test/good")
    mask = client.get(f"{base(world)}/trash").json()["entries"][0]["id"]
    refused = client.post(f"{base(world)}/trash/restore", json={"ids": [mask]}).json()
    assert refused["restored"] == [] and "no longer in test/bad" in refused["skipped"][0]["reason"]
    move(client, world, ["DS/test/good/b0.png"], "test/bad")                       # the image goes back to test/bad
    assert client.post(f"{base(world)}/trash/restore", json={"ids": [mask]}).json()["restored"] == [mask]
    assert (world["ds"] / "ground_truth/bad/b0.png").is_file()


def test_only_an_administrator_wipes_the_box_for_good(app, client, admin, world):
    ids = [t["trash_id"] for t in delete(client, world, ["DS/test/bad/b0.png", "DS/test/good/t0.png", "DS/test/good/t1.png"]).json()["trashed"]]
    assert client.post(f"{base(world)}/trash/purge", json={"ids": ids}).status_code == 403
    assert (world["ds"] / ".trash" / ids[0]).is_dir()
    body = admin.post(f"{base(world)}/trash/purge", json={"ids": ids[:2]}).json()
    assert body["purged"] == 2 and body["files"] == 5 and body["bytes"] > 0       # b0, its mask, t0 and two meta.json
    assert not (world["ds"] / ".trash" / ids[0]).exists() and (world["ds"] / ".trash" / ids[2]).is_dir()
    assert [e["id"] for e in client.get(f"{base(world)}/trash").json()["entries"]] == [ids[2]]
    assert admin.post(f"{base(world)}/trash/purge", json={"all": True}).json()["purged"] == 1
    assert not (world["ds"] / ".trash").exists()                                  # gone with its last entry
    with transaction(app.state.sessions) as session:
        assert sorted(row.state for row in session.scalars(select(DatasetTrash))) == ["wiped"] * 3
    assert [e[0] for e in events(app)].count("purged") == 3
    assert client.post(f"{base(world)}/trash/restore", json={"all": True}).json()["restored"] == []


def test_history_lists_what_moved_from_where_to_where(client, world):
    move(client, world, ["DS/test/good/t0.png"], "train/good")
    delete(client, world, ["DS/test/bad/b2.png"])
    history = client.get(f"{base(world)}/images/history").json()
    assert history["total"] == 2
    newest, oldest = history["events"]
    assert (newest["action"], newest["image"], newest["from"], newest["to"], newest["user"]) == ("deleted", "b2.png", "test/bad", None, "Member")
    assert (oldest["action"], oldest["image"], oldest["from"], oldest["to"]) == ("moved", "t0.png", "test/good", "train/good")
    assert client.get(f"{base(world)}/images/history", params={"limit": 1, "offset": 1}).json()["events"][0]["image"] == "t0.png"


# -- the rules every change to a dataset follows ----------------------------------------------------------------

def test_a_dataset_in_use_is_not_edited(app, client, admin, world, launches):
    assert admin.post("/api/train", json={**TRAIN, "checkpoint_name": "a", "project_id": world["id"],
                                          "dataset_path": str(world["ds"])}).json()["started"]
    for refused in (move(client, world, ["DS/test/good/t0.png"], "test/bad"), delete(client, world, ["DS/test/good/t0.png"])):
        assert refused.status_code == 409 and refused.json()["code"] == "IN_USE"
    assert (world["ds"] / "test/good/t0.png").is_file()
    add_job(app, world["project"], "finished", id="old")                            # a finished run does not block


def test_an_archived_project_takes_no_edits_but_can_be_read(client, admin, world):
    delete(client, world, ["DS/test/good/t0.png"])
    client.post(f"/api/projects/{world['id']}/archive")
    for refused in (move(client, world, ["DS/test/good/t1.png"], "test/bad"), delete(client, world, ["DS/test/good/t1.png"]),
                    client.post(f"{base(world)}/trash/restore", json={"all": True})):
        assert refused.status_code == 409 and refused.json()["code"] == "PROJECT_ARCHIVED"
    assert client.get(f"{base(world)}/trash").status_code == 200 and client.get(f"{base(world)}/images/history").status_code == 200
    assert admin.post(f"{base(world)}/trash/purge", json={"all": True}).json()["purged"] == 1   # cleaning up is still allowed


def test_a_member_hidden_from_the_project_cannot_edit_it(client, admin, world):
    people = {p["email"]: p["id"] for p in admin.get("/api/admin/users").json()["users"]}
    assert admin.put(f"/api/admin/users/{people['member@test']}/access",
                     json={"deniedClients": [world["project"]["clientId"]], "deniedProjects": []}).status_code == 200
    assert move(client, world, ["DS/test/good/t0.png"], "test/bad").status_code == 403
    assert client.get(f"{base(world)}/trash").status_code == 403
    assert (world["ds"] / "test/good/t0.png").is_file()


def test_the_box_follows_a_rename_and_stays_out_of_clones_and_is_deleted_with_the_dataset(app, admin, client, world):
    trash_id = delete(client, world, ["DS/test/bad/b0.png"]).json()["trashed"][0]["trash_id"]
    assert admin.post(f"{base(world)}/rename", json={"new_name": "DS2"}).status_code == 200
    box = client.get(f"{base(world, 'DS2')}/trash").json()
    assert [e["id"] for e in box["entries"]] == [trash_id] and client.get(box["entries"][0]["preview"]).status_code == 200
    assert client.get(f"{base(world, 'DS2')}/images/history").json()["total"] == 1
    assert admin.post("/api/datasets/clone", json={"project_id": world["id"], "source": "DS2", "name": "DS3"}).status_code == 200
    assert not (world["root"] / "DS3/.trash").exists()
    assert (world["root"] / "DS2/.trash" / trash_id).is_dir()
    assert admin.delete(f"/api/projects/{world['id']}/datasets/DS2").status_code == 200
    with transaction(app.state.sessions) as session:
        assert session.scalars(select(DatasetTrash)).all() == []
        assert len(session.scalars(select(DatasetImageEvent)).all()) == 1          # the history stays


# -- multi-category datasets and odd names ----------------------------------------------------------------------

def test_a_category_dataset_moves_images_inside_their_category(client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_multiclass(root, "multi")
    world = {"id": project["id"], "ds": root / "multi", "project": project}
    listing = client.get("/api/browse", params={"project_id": world["id"], "path": "multi/zone_b/test/good"}).json()
    assert listing["image_edit"]["category"] == "zone_b" and listing["image_edit"]["dataset"] == "multi"
    body = move(client, world, ["multi/zone_b/test/good/t0.png", "multi/zone_a/test/bad/b0.png"], "test/bad", dataset="multi").json()
    assert [(m["category"], m["to"]) for m in body["moved"]] == [("zone_b", "test/bad")] and len(body["skipped"]) == 1
    assert (world["ds"] / "zone_b/test/bad/t0.png").is_file() and not (world["ds"] / "zone_a/test/bad/t0.png").exists()
    trashed = delete(client, world, ["multi/zone_a/test/bad/b0.png"], dataset="multi").json()["trashed"][0]
    assert trashed["category"] == "zone_a" and (world["ds"] / ".trash" / trashed["trash_id"] / "mask/b0_mask.png").is_file()
    assert client.post(f"{base(world, 'multi')}/trash/restore", json={"all": True}).json()["restored"] == [trashed["trash_id"]]
    assert (world["ds"] / "zone_a/test/bad/b0.png").is_file() and (world["ds"] / "zone_a/ground_truth/bad/b0_mask.png").is_file()
    assert events_for(client, world, "multi")[0]["category"] == "zone_a"


def events_for(client, world, dataset):
    return client.get(f"{base(world, dataset)}/images/history").json()["events"]


def test_an_image_that_is_a_link_is_not_touched(client, world, tmp_path):
    outside = make_image(tmp_path / "outside.png")
    (world["ds"] / "test/good/link.png").symlink_to(outside)
    body = delete(client, world, ["DS/test/good/link.png"]).json()
    assert body["trashed"] == [] and "link" in body["skipped"][0]["reason"] and outside.is_file()


def test_a_look_alike_mask_is_never_taken(client, world):
    make_image(world["ds"] / "test/bad/b.png", (250, 0, 0))
    make_image(world["ds"] / "ground_truth/bad/b_2.png", (255, 255, 255))         # the mask of another image
    body = delete(client, world, ["DS/test/bad/b.png"]).json()
    assert body["trashed"][0]["mask"] is False and (world["ds"] / "ground_truth/bad/b_2.png").is_file()


def test_a_colour_conversion_converts_images_in_the_box_but_not_masks(admin, client, world):
    from PIL import Image

    assert admin.post("/api/datasets/clone", json={"project_id": world["id"], "source": "DS", "name": "C"}).status_code == 200
    clone = world["root"] / "C"
    for path in (clone / "test/bad/b0.png",):
        Image.new("RGB", (16, 16), (250, 0, 0)).save(path)
    delete(client, world, ["C/test/bad/b0.png"], dataset="C")
    entry = next((clone / ".trash").iterdir())
    mask_before = (entry / "mask/b0.png").read_bytes()
    assert admin.post("/api/datasets/convert", json={"project_id": world["id"], "name": "C", "mode": "hsv"}).status_code == 200
    assert (entry / "mask/b0.png").read_bytes() == mask_before                    # a mask is copied unchanged
    assert Image.open(entry / "image/b0.png").getpixel((0, 0)) != (250, 0, 0)     # the image follows the dataset's colours
    assert client.post(f"{base(world, 'C')}/trash/restore", json={"all": True}).json()["restored"] == [entry.name]
