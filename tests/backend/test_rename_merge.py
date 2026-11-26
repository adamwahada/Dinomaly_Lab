"""Renaming datasets and checkpoints (every record of them follows), and merging datasets of the same structure."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.app.db.engine import transaction
from backend.app.db.models import CheckpointArchive, EvaluationJob, SessionTag, TrainingJob
from backend.app.services import rename_service
from conftest import create_project, make_checkpoint, make_image
from dataset_ops.layout import dataset_categories
from dataset_ops.merge import inspect_source, plan_merge


def make_flat(root: Path, name: str, *, train=3, good=1, bad=1, masks=True, prefix="") -> Path:
    folder = root / name
    for index in range(train):
        make_image(folder / "train" / "good" / f"{prefix}g{index}.png")
    for index in range(good):
        make_image(folder / "test" / "good" / f"{prefix}t{index}.png")
    for index in range(bad):
        make_image(folder / "test" / "bad" / f"{prefix}b{index}.png", (250, 0, 0))
        if masks:
            make_image(folder / "ground_truth" / "bad" / f"{prefix}b{index}.png", (255, 255, 255))
    return folder


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


# -- a project with a dataset, its session, checkpoints and evaluations -------------------------------------------

@pytest.fixture()
def world(app, client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    other = create_project(admin, "Acme", "welding")
    root, foreign = data_root / "Globex/demo_project", data_root / "Acme/welding"
    ds = lambda base, name: str(base / "datasets" / name)       # noqa: E731
    for base in (root, foreign):
        make_flat(base / "datasets", "A")
    make_flat(root / "datasets", "B")
    session = root / "experiments" / "A_v1"
    write(session / "config.json", {
        "dataset_path": ds(root, "A"), "dataset": {"dataset_root": ds(root, "A"), "train_path": ds(root, "A") + "/train/good", "train_good": 3},
        "checkpoint_name": "A", "requested_checkpoint_name": "A", "checkpoint_path": str(root / "checkpoints/A.pth"),
        "experiment_dir": str(session), "progress_path": str(session / "progress.json"),
        "note": ds(foreign, "A"), "title": "A"})
    write(session / "progress.json", {"iteration": 10})
    (session / "train.log").write_text(f"Dataset: {ds(root, 'A')}\n")
    make_checkpoint(root / "checkpoints/A.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": ds(root, "A")})
    write(root / "checkpoints/A.json", {"checkpoint": str(root / "checkpoints/A.pth"), "checkpoint_path": str(root / "checkpoints/A.pth"),
                                        "checkpoint_name": "A", "experiment_dir": str(session), "dataset_path": ds(root, "A"),
                                        "backbone": "dinov2reg_vit_small_14"})
    make_checkpoint(root / "checkpoints/legacy.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": ds(root, "A")})   # no details file
    make_checkpoint(root / "checkpoints/onB.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": ds(root, "B")})
    evaluation = root / "checkpoints/evaluations/A/evaluation_v1"
    write(evaluation / "config.json", {"checkpoint": str(root / "checkpoints/A.pth"), "dataset": ds(root, "A"), "output_dir": str(evaluation)})
    write(evaluation / "metrics.json", {"checkpoint_path": str(root / "checkpoints/A.pth"), "dataset_path": ds(root, "A"), "Sample_AUROC": 0.9})
    with transaction(app.state.sessions) as db:
        db.add(TrainingJob(id="run1", project_id=project["id"], status="finished", created_at=datetime.now(timezone.utc),
                           requested_checkpoint_name="A", resolved_checkpoint_name="A", checkpoint_name="A",
                           experiment_dir=str(session), log_path=str(session / "train.log"), progress_path=str(session / "progress.json"),
                           checkpoint_copy=str(root / "checkpoints/A.pth"),
                           config={"dataset_path": ds(root, "A"), "checkpoint_name": "A", "requested_checkpoint_name": "A",
                                   "experiment_dir": str(session), "checkpoint_copy": str(root / "checkpoints/A.pth")}))
        db.add(EvaluationJob(project_id=project["id"], status="finished", checkpoint=str(root / "checkpoints/A.pth"), checkpoint_name="A.pth",
                             dataset_path=ds(root, "A"), output_dir=str(evaluation), log_path=str(evaluation / "test.log"),
                             started_at=datetime.now(timezone.utc),
                             metrics={"checkpoint_path": str(root / "checkpoints/A.pth"), "dataset_path": ds(root, "A"), "Sample_AUROC": 0.9}))
        db.add(SessionTag(project_id=project["id"], experiment_name="A_v1", tags=["good"]))
        db.add(CheckpointArchive(project_id=project["id"], name="A.pth"))
    return {"id": project["id"], "root": root, "foreign": foreign, "other": other, "ds": ds}


def rename_url(world, kind, name):
    return f"/api/projects/{world['id']}/{kind}/{name}/rename"


def rows(app):
    with transaction(app.state.sessions) as db:
        run = db.get(TrainingJob, "run1")
        evaluation = db.query(EvaluationJob).one()
        return {"run": {"config": dict(run.config), "experiment_dir": run.experiment_dir, "log_path": run.log_path,
                        "progress_path": run.progress_path, "checkpoint_copy": run.checkpoint_copy,
                        "checkpoint_name": run.checkpoint_name, "resolved": run.resolved_checkpoint_name,
                        "requested": run.requested_checkpoint_name},
                "evaluation": {"checkpoint": evaluation.checkpoint, "checkpoint_name": evaluation.checkpoint_name,
                               "dataset_path": evaluation.dataset_path, "output_dir": evaluation.output_dir,
                               "log_path": evaluation.log_path, "metrics": dict(evaluation.metrics)},
                "tags": sorted(row.experiment_name for row in db.query(SessionTag)),
                "archives": sorted(row.name for row in db.query(CheckpointArchive))}


# -- renaming a dataset -------------------------------------------------------------------------------------------------

def test_renaming_a_dataset_updates_every_record_that_names_it(app, client, admin, world):
    root, ds = world["root"], world["ds"]
    weights = {name: sha(root / "checkpoints" / name) for name in ("A.pth", "legacy.pth", "onB.pth")}
    done = admin.post(rename_url(world, "datasets", "A"), json={"new_name": "Renamed"})
    assert done.status_code == 200, done.text
    assert done.json()["name"] == "Renamed" and done.json()["runs"] == 1 and done.json()["evaluations"] == 1
    assert done.json()["sessions_renamed"] == [{"from": "A_v1", "to": "Renamed_v1"}]
    assert not (root / "datasets/A").exists() and (root / "datasets/Renamed/train/good/g0.png").is_file()
    # the training session follows: its folder, its files, its tag
    session = root / "experiments/Renamed_v1"
    assert session.is_dir() and not (root / "experiments/A_v1").exists()
    config = json.loads((session / "config.json").read_text())
    assert config["dataset_path"] == ds(root, "Renamed") and config["dataset"]["train_path"] == ds(root, "Renamed") + "/train/good"
    assert config["experiment_dir"] == str(session) and config["progress_path"] == str(session / "progress.json")
    assert config["note"] == ds(world["foreign"], "A") and config["title"] == "A"          # another project's path, free text: untouched
    assert config["checkpoint_name"] == "A"                                                   # the checkpoint is a different asset
    assert "Dataset: " + ds(root, "A") in (session / "train.log").read_text()                 # logs are history
    # the database
    found = rows(app)
    assert found["run"]["config"]["dataset_path"] == ds(root, "Renamed") and found["run"]["experiment_dir"] == str(session)
    assert found["run"]["log_path"] == str(session / "train.log") and found["run"]["checkpoint_name"] == "A"
    assert found["evaluation"]["dataset_path"] == ds(root, "Renamed") and found["evaluation"]["metrics"]["dataset_path"] == ds(root, "Renamed")
    assert found["evaluation"]["metrics"]["Sample_AUROC"] == 0.9 and found["tags"] == ["Renamed_v1"]
    # checkpoints: the details file is rewritten, a checkpoint that only records it inside the .pth gets one, weights untouched
    assert json.loads((root / "checkpoints/A.json").read_text())["dataset_path"] == ds(root, "Renamed")
    assert json.loads((root / "checkpoints/legacy.json").read_text()) == {"dataset_path": ds(root, "Renamed")}
    assert not (root / "checkpoints/onB.json").exists()
    assert weights == {name: sha(root / "checkpoints" / name) for name in weights}
    assert json.loads((root / "checkpoints/evaluations/A/evaluation_v1/metrics.json").read_text())["dataset_path"] == ds(root, "Renamed")
    listed = {item["name"]: item["dataset_name"] for item in client.get("/api/checkpoints", params={"project_id": world["id"]}).json()["checkpoints"]}
    assert listed == {"A.pth": "Renamed", "legacy.pth": "Renamed", "onB.pth": "B"}
    sessions = {item["name"]: item["dataset"] for item in client.get("/api/sessions", params={"project_id": world["id"]}).json()["sessions"]}
    assert sessions == {"Renamed_v1": "Renamed"}
    # the other project has a dataset with the same name: untouched
    assert (world["foreign"] / "datasets/A").is_dir()


def test_a_details_file_without_the_dataset_gets_it_in_the_same_write_as_its_other_paths(admin, world):
    root = world["root"]
    make_checkpoint(root / "checkpoints/old2.pth", {"backbone": "dinov2reg_vit_small_14", "dataset_path": world["ds"](root, "A")})
    write(root / "checkpoints/old2.json", {"experiment_dir": str(root / "experiments/A_v1"), "backbone": "dinov2reg_vit_small_14"})
    assert admin.post(rename_url(world, "datasets", "A"), json={"new_name": "Renamed"}).status_code == 200
    assert json.loads((root / "checkpoints/old2.json").read_text()) == {
        "experiment_dir": str(root / "experiments/Renamed_v1"), "backbone": "dinov2reg_vit_small_14",
        "dataset_path": world["ds"](root, "Renamed")}


def test_a_session_whose_new_name_is_taken_keeps_its_name_but_follows_the_dataset(admin, world):
    root = world["root"]
    write(root / "experiments/Renamed_v1/config.json", {"dataset_path": "/elsewhere"})
    done = admin.post(rename_url(world, "datasets", "A"), json={"new_name": "Renamed"})
    assert done.status_code == 200 and done.json()["sessions_renamed"] == []
    assert done.json()["sessions_kept"] == [{"name": "A_v1", "reason": "Renamed_v1 already exists"}]
    config = json.loads((root / "experiments/A_v1/config.json").read_text())
    assert config["dataset_path"] == world["ds"](root, "Renamed")
    assert json.loads((root / "experiments/Renamed_v1/config.json").read_text()) == {"dataset_path": "/elsewhere"}


@pytest.mark.parametrize("kind", ["datasets", "checkpoints"])
def test_only_administrators_rename(client, world, kind):
    name = "A" if kind == "datasets" else "A.pth"
    assert client.post(rename_url(world, kind, name), json={"new_name": "x"}).status_code == 403


def test_a_dataset_rename_checks_the_names(admin, world):
    def attempt(name, new):
        return admin.post(rename_url(world, "datasets", name), json={"new_name": new})
    assert attempt("A", "A").json()["code"] == "SAME_NAME"
    assert attempt("A", "b").status_code == 409 and attempt("A", "b").json()["code"] == "DATASET_EXISTS"   # B, without regard to case
    for bad in ("", "a b", ".hidden", "x/y", "-x", "x" * 65):
        assert attempt("A", bad).status_code == 400, bad
    assert attempt("missing", "fine").status_code == 404
    assert attempt(".hidden", "fine").status_code == 400
    assert (world["root"] / "datasets/A").is_dir()
    assert admin.post(rename_url(world, "datasets", "A"), json={"new_name": "a"}).status_code == 200    # only the case changes
    assert (world["root"] / "datasets/a").is_dir()


def test_a_dataset_in_use_is_not_renamed(app, admin, world):
    with transaction(app.state.sessions) as db:
        db.add(TrainingJob(id="run2", project_id=world["id"], status="running", created_at=datetime.now(timezone.utc),
                           requested_checkpoint_name="x", config={"dataset_path": world["ds"](world["root"], "A")}))
    refused = admin.post(rename_url(world, "datasets", "A"), json={"new_name": "Renamed"})
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE"
    assert (world["root"] / "datasets/A").is_dir() and (world["root"] / "experiments/A_v1").is_dir()
    assert admin.post(rename_url(world, "datasets", "B"), json={"new_name": "Bee"}).status_code == 200   # others are fine


def test_a_failed_dataset_rename_puts_everything_back(app, admin, world, monkeypatch):
    root = world["root"]
    before = rows(app)
    files = {path: path.read_bytes() for path in root.rglob("*.json")}

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(rename_service.RenameService, "_rewrite_rows", staticmethod(boom))
    assert "disk full" in admin.post(rename_url(world, "datasets", "A"), json={"new_name": "Renamed"}).json()["error"]
    assert (root / "datasets/A").is_dir() and not (root / "datasets/Renamed").exists()
    assert (root / "experiments/A_v1").is_dir() and not (root / "experiments/Renamed_v1").exists()
    assert not (root / "checkpoints/legacy.json").exists()
    assert {path: path.read_bytes() for path in root.rglob("*.json")} == files
    assert rows(app) == before


# -- renaming a checkpoint ------------------------------------------------------------------------------------------------

def test_renaming_a_checkpoint_updates_every_record_that_names_it(app, client, admin, world):
    root = world["root"]
    weights = sha(root / "checkpoints/A.pth")
    done = admin.post(rename_url(world, "checkpoints", "A.pth"), json={"new_name": "Best.pth"})
    assert done.status_code == 200, done.text
    assert done.json()["name"] == "Best.pth" and done.json()["runs"] == 1 and done.json()["evaluations"] == 1
    assert not (root / "checkpoints/A.pth").exists() and sha(root / "checkpoints/Best.pth") == weights
    assert not (root / "checkpoints/A.json").exists() and not (root / "checkpoints/evaluations/A").exists()
    sidecar = json.loads((root / "checkpoints/Best.json").read_text())
    assert sidecar["checkpoint"] == str(root / "checkpoints/Best.pth") and sidecar["checkpoint_name"] == "Best"
    assert sidecar["dataset_path"] == world["ds"](root, "A")                                    # the dataset is another asset
    evaluation = root / "checkpoints/evaluations/Best/evaluation_v1"
    assert json.loads((evaluation / "config.json").read_text())["checkpoint"] == str(root / "checkpoints/Best.pth")
    assert json.loads((evaluation / "config.json").read_text())["output_dir"] == str(evaluation)
    assert json.loads((evaluation / "metrics.json").read_text())["checkpoint_path"] == str(root / "checkpoints/Best.pth")
    session = json.loads((root / "experiments/A_v1/config.json").read_text())
    assert session["checkpoint_name"] == "Best" and session["checkpoint_path"] == str(root / "checkpoints/Best.pth")
    assert session["requested_checkpoint_name"] == "A" and session["title"] == "A"             # what was asked stays as it was
    found = rows(app)
    assert found["run"]["checkpoint_name"] == "Best" and found["run"]["resolved"] == "Best" and found["run"]["requested"] == "A"
    assert found["run"]["checkpoint_copy"] == str(root / "checkpoints/Best.pth")
    assert found["run"]["config"]["checkpoint_name"] == "Best" and found["run"]["config"]["requested_checkpoint_name"] == "A"
    assert found["evaluation"]["checkpoint"] == str(root / "checkpoints/Best.pth") and found["evaluation"]["checkpoint_name"] == "Best.pth"
    assert found["evaluation"]["output_dir"] == str(evaluation) and found["evaluation"]["metrics"]["checkpoint_path"] == str(root / "checkpoints/Best.pth")
    assert found["archives"] == ["Best.pth"]
    listed = client.get("/api/checkpoints", params={"project_id": world["id"], "archived": "all"}).json()["checkpoints"]
    assert "Best.pth" in {item["name"] for item in listed} and "A.pth" not in {item["name"] for item in listed}
    detail = client.get("/api/checkpoint", params={"project_id": world["id"], "name": "Best.pth"}).json()
    assert [item["label"] for item in detail["evaluations"]] == ["evaluation_v1"]
    session_list = {item["name"]: item for item in client.get("/api/sessions", params={"project_id": world["id"]}).json()["sessions"]}
    assert "Best.pth" in session_list["A_v1"]["note"]


def test_a_checkpoint_rename_checks_the_names(app, admin, world):
    def attempt(name, new):
        return admin.post(rename_url(world, "checkpoints", name), json={"new_name": new})
    assert attempt("A.pth", "A").json()["code"] == "SAME_NAME" and attempt("A.pth", "a.pth").status_code == 200   # A -> a: only the case
    assert attempt("legacy.pth", "ONB").status_code == 409 and attempt("legacy.pth", "ONB").json()["code"] == "CHECKPOINT_EXISTS"
    assert attempt("legacy.pth", "onB.pth").json()["code"] == "CHECKPOINT_EXISTS"
    for bad in ("", "a b", "x/y", ".pth", "-x", "x" * 81):
        assert attempt("legacy.pth", bad).status_code == 400, bad
    assert attempt("missing.pth", "fine").status_code == 404
    assert attempt("../x.pth", "fine").status_code in (400, 404)


def test_a_checkpoint_in_use_is_not_renamed(app, admin, world):
    with transaction(app.state.sessions) as db:
        db.add(TrainingJob(id="run3", project_id=world["id"], status="waiting", created_at=datetime.now(timezone.utc),
                           requested_checkpoint_name="onB", checkpoint_name="onB", config={}))
    refused = admin.post(rename_url(world, "checkpoints", "onB.pth"), json={"new_name": "x"})
    assert refused.status_code == 409 and refused.json()["code"] == "IN_USE" and (world["root"] / "checkpoints/onB.pth").is_file()
    with transaction(app.state.sessions) as db:
        db.add(EvaluationJob(project_id=world["id"], status="running", checkpoint="/x", checkpoint_name="legacy.pth", dataset_path="/x",
                             output_dir="/x", log_path="/x", started_at=datetime.now(timezone.utc)))
    assert admin.post(rename_url(world, "checkpoints", "legacy.pth"), json={"new_name": "y"}).json()["code"] == "IN_USE"
    assert admin.post(rename_url(world, "checkpoints", "A.pth"), json={"new_name": "z"}).status_code == 200


def test_a_failed_checkpoint_rename_puts_everything_back(app, admin, world, monkeypatch):
    root = world["root"]
    before, files = rows(app), {path: path.read_bytes() for path in root.rglob("*.json")}
    monkeypatch.setattr(rename_service.RenameService, "_rewrite_rows", staticmethod(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))))
    assert admin.post(rename_url(world, "checkpoints", "A.pth"), json={"new_name": "Best"}).json()["error"] == "x"
    assert (root / "checkpoints/A.pth").is_file() and (root / "checkpoints/evaluations/A").is_dir() and not (root / "checkpoints/Best.pth").exists()
    assert {path: path.read_bytes() for path in root.rglob("*.json")} == files and rows(app) == before


# -- merging datasets ---------------------------------------------------------------------------------------------------------

@pytest.fixture()
def merging(client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project/datasets"
    make_flat(root, "d1", prefix="one_")
    make_flat(root, "d2", train=2, good=2, bad=2, prefix="two_")
    make_flat(root, "d3", masks=False)                              # no masks: another structure
    make_flat(root, "d4", train=4, prefix="four_")
    return {"id": project["id"], "root": root}


def merge(who, merging, sources, name="merged", **values):
    return who.post("/api/datasets/merge", json={"project_id": merging["id"], "sources": sources, "name": name, **values})


def digest(folder: Path) -> dict:
    return {str(path.relative_to(folder)): sha(path) for path in sorted(folder.rglob("*")) if path.is_file()}


def test_datasets_with_the_same_structure_are_merged_and_the_others_reported(client, merging):
    root = merging["root"]
    before = {name: digest(root / name) for name in ("d1", "d2", "d3", "d4")}
    done = merge(client, merging, ["d1", "d2", "d3", "d4"])
    assert done.status_code == 200, done.text
    result = done.json()
    assert [item["name"] for item in result["merged"]] == ["d1", "d2", "d4"]
    assert result["not_merged"] == [{"name": "d3", "reason": "its masks differ: it is a single dataset, RGB colours, without masks, "
                                                              "the merged ones are a single dataset, RGB colours, with masks"}]
    assert result["counts"] == {"train_good": 9, "test_good": 4, "test_bad": 4, "masks": 4} and result["files_renamed"] == 0
    merged = root / "merged"
    assert len(list((merged / "train/good").iterdir())) == 9 and len(list((merged / "ground_truth/bad").iterdir())) == 4
    for image in (merged / "test/bad").iterdir():
        assert (merged / "ground_truth/bad" / f"{image.stem}.png").is_file()                # every bad image keeps its mask
    audit = json.loads((merged / "merge_audit.json").read_text())
    assert [item["name"] for item in audit["merged"]] == ["d1", "d2", "d4"] and audit["not_merged"][0]["name"] == "d3"
    assert {name: digest(root / name) for name in before} == before                          # the sources are untouched
    assert [item for item in root.iterdir() if item.name.startswith(".")] == []
    listing = {item["name"]: item for item in client.get("/api/browse", params={"project_id": merging["id"]}).json()["folders"]}
    assert listing["merged"]["state"] == "ready" and listing["merged"]["train_good"] == 9 and listing["merged"]["masks"] == 4


def test_a_file_name_used_twice_is_prefixed_with_its_dataset_and_its_mask_follows(client, merging):
    root = merging["root"]
    make_flat(root, "x1")
    make_flat(root, "x2")                                           # same file names as x1
    done = merge(client, merging, ["x1", "x2"], name="xx")
    assert done.status_code == 200 and done.json()["files_renamed"] == 5 and done.json()["not_merged"] == []
    names = sorted(path.name for path in (root / "xx/test/bad").iterdir())
    assert names == ["b0.png", "x2__b0.png"]
    assert sorted(path.name for path in (root / "xx/ground_truth/bad").iterdir()) == names
    assert sorted(path.name for path in (root / "xx/train/good").iterdir()) == sorted(["g0.png", "g1.png", "g2.png"] + [f"x2__g{i}.png" for i in range(3)])


def test_the_biggest_group_wins_and_the_first_listed_wins_a_tie(client, merging):
    root = merging["root"]
    make_flat(root, "odd", masks=False)
    make_flat(root, "odd2", masks=False)
    # two with masks (d1, d2) against two without (odd, odd2): the group of the dataset listed first
    first = merge(client, merging, ["odd", "d1", "d2", "odd2"], name="m1")
    assert [item["name"] for item in first.json()["merged"]] == ["odd", "odd2"]
    second = merge(client, merging, ["d1", "odd", "d2", "odd2"], name="m2")
    assert [item["name"] for item in second.json()["merged"]] == ["d1", "d2"]
    third = merge(client, merging, ["d1", "odd", "odd2"], name="m3")                         # the bigger group wins
    assert [item["name"] for item in third.json()["merged"]] == ["odd", "odd2"]


def test_nothing_is_made_when_no_two_datasets_match(client, merging):
    root = merging["root"]
    (root / "d4/extra_folder").mkdir()
    (root / "d4/extra_folder/x.txt").write_text("x")
    refused = merge(client, merging, ["d3", "d4"])
    assert refused.status_code == 400 and refused.json()["code"] == "NOTHING_TO_MERGE"
    assert "d4: it has folders a merge cannot carry over (extra_folder)" in refused.json()["error"]
    assert not (root / "merged").exists()
    assert merge(client, merging, ["d1"]).status_code == 400
    assert merge(client, merging, ["d1", "nope"]).status_code == 404
    assert merge(client, merging, ["d1", "d2"], name="d1").status_code == 409
    assert merge(client, merging, ["d1", "d2"], name="bad name").status_code == 400
    raw = root / "raw"
    (raw / "good").mkdir(parents=True)
    make_image(raw / "good/a.png")
    assert "not a ready dataset" in merge(client, merging, ["d1", "raw"], name="r").json()["error"]


def test_a_dry_run_reports_without_making_anything(client, merging):
    done = merge(client, merging, ["d1", "d2", "d3"], name="", dry_run=True)
    assert done.status_code == 200 and done.json()["merged"] is False
    assert [item["name"] for item in done.json()["plan"]["merged"]] == ["d1", "d2"]
    assert [item["name"] for item in done.json()["plan"]["not_merged"]] == ["d3"]
    assert sorted(item.name for item in merging["root"].iterdir()) == ["d1", "d2", "d3", "d4"]


def test_multi_class_datasets_merge_category_by_category(client, merging):
    root = merging["root"]
    from dataset_ops.categories import mark_categories
    for name, offset in (("m_a", "a_"), ("m_b", "b_")):
        for category in ("zone_a", "zone_b"):
            make_flat(root / name, category, prefix=f"{offset}{category}_")
        mark_categories(root / name)
    make_flat(root / "m_c", "zone_a", prefix="c_")
    mark_categories(root / "m_c")                                    # one category only: another structure
    done = merge(client, merging, ["m_a", "m_c", "m_b"], name="mm")
    assert done.status_code == 200, done.text
    assert [item["name"] for item in done.json()["merged"]] == ["m_a", "m_b"]
    assert "categories (zone_a) differ from the merged ones (zone_a, zone_b)" in done.json()["not_merged"][0]["reason"]
    assert dataset_categories(root / "mm") == ["zone_a", "zone_b"]
    assert len(list((root / "mm/zone_a/train/good").iterdir())) == 6 and len(list((root / "mm/zone_b/test/bad").iterdir())) == 2


def test_converted_datasets_merge_only_with_the_same_conversion(client, merging):
    root = merging["root"]
    for name in ("h1", "h2"):
        make_flat(root, name, prefix=f"{name}_")
        (root / name / "hue_conversion_summary.json").write_text("{}")
    make_flat(root, "s1", prefix="s_")
    (root / "s1" / "hsv_conversion_summary.json").write_text("{}")
    done = merge(client, merging, ["s1", "h1", "d1", "h2"], name="hh")
    assert [item["name"] for item in done.json()["merged"]] == ["h1", "h2"] and done.json()["color_mode"] == "hue"
    reasons = {item["name"]: item["reason"] for item in done.json()["not_merged"]}
    assert reasons["s1"] == "its images are HSV, the merged ones are HUE" and reasons["d1"] == "its images are RGB, the merged ones are HUE"
    listing = {item["name"]: item for item in client.get("/api/browse", params={"project_id": merging["id"]}).json()["folders"]}
    assert listing["hh"]["color_mode"] == "hue"


def test_the_plan_names_why_a_dataset_is_left_out(tmp_path):
    make_flat(tmp_path, "a")
    make_flat(tmp_path, "b")
    make_flat(tmp_path, "c", masks=False)
    make_flat(tmp_path, "d")
    (tmp_path / "d/ground_truth/bad/b0.png").unlink()
    plan = plan_merge([inspect_source(name, tmp_path / name) for name in "abcd"])
    assert [item.name for item in plan.merged] == ["a", "b"]
    assert {item.name: reason for item, reason in plan.skipped}["d"] == (
        "its masks differ: it is a single dataset, RGB colours, without masks, the merged ones are a single dataset, RGB colours, with masks")
