"""A training's GPU memory grows with the batch: it is estimated that way, a run that cannot fit the GPU is refused
with what would fit, and the Train form can ask for the estimate."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.services import training_memory
from backend.app.services.gpu_service import GpuService, estimate_training_mib
from conftest import create_project, make_ready_dataset
from test_deletes import TRAIN


def service(processes=(), total=16384, used=478):
    def query(args):
        if any("query-gpu" in arg for arg in args):
            return [["Tesla V100-PCIE-16GB", str(used), str(total), "0"]]
        return [list(map(str, row)) for row in processes]
    return GpuService(host_proc=Path("/nonexistent"), data_root=Path("/data"), display_root="", minimum_free_mib=3500,
                      blocker_vram_mib=512, active_jobs=lambda: [], query=query)


BASE = {"backbone": "dinov2reg_vit_base_14", "crop_size": 560}
# a table where every image costs 2 GB at this crop size: 16 GB for 8, 32 GB for 16 (what fits is easy to state)
EXPENSIVE = {560: {1: 2000, 2: 4000, 4: 8000, 8: 16000, 16: 32000}}


def expensive(monkeypatch, backbone="dinov2reg_vit_base_14"):
    monkeypatch.setitem(training_memory.TRAINING_PEAK_MIB, backbone, EXPENSIVE)


def test_the_estimate_grows_with_the_batch_the_crop_and_the_model():
    sizes = [estimate_training_mib({**BASE, "batch_size": batch}) for batch in (1, 2, 4, 8, 16, 32)]
    assert sizes == sorted(sizes) and len(set(sizes)) == len(sizes)                 # every doubling costs memory
    assert estimate_training_mib({**BASE, "batch_size": 16}) > estimate_training_mib({**BASE, "batch_size": 8}) + 1000
    assert estimate_training_mib({**BASE, "crop_size": 448, "batch_size": 8}) < estimate_training_mib({**BASE, "batch_size": 8})
    small = estimate_training_mib({"backbone": "dinov2reg_vit_small_14", "crop_size": 392, "batch_size": 8})
    large = estimate_training_mib({"backbone": "dinov2reg_vit_large_14", "crop_size": 392, "batch_size": 8})
    assert small < large
    assert estimate_training_mib({"backbone": "dinov3_vit_small_16", "crop_size": 448, "batch_size": 8}) == \
        estimate_training_mib({"backbone": "dinov3_vit_base_16", "crop_size": 448, "batch_size": 8})   # small DINOv3 is base
    assert estimate_training_mib({"backbone": "something_new", "crop_size": 392, "batch_size": 8}) == \
        estimate_training_mib({"backbone": "dinov2reg_vit_large_14", "crop_size": 392, "batch_size": 8})  # unknown: the largest
    assert estimate_training_mib({"size": "base", "batch_size": 8}) == estimate_training_mib({"backbone": "dinov2reg_vit_base_14", "batch_size": 8})
    assert estimate_training_mib({}) > 0 and estimate_training_mib(None) > 0


def test_the_margin_depends_on_how_well_the_setting_is_known(monkeypatch):
    table = {392: {1: 1000, 4: 4000}, 560: {1: 2000, 2: 4000}}
    monkeypatch.setitem(training_memory.TRAINING_PEAK_MIB, "dinov2reg_vit_base_14", table)
    kind = lambda crop, batch: training_memory.knowledge("dinov2reg_vit_base_14", crop, batch)
    assert kind(392, 4) == "measured" and kind(560, 2) == "measured"
    assert kind(392, 2) == "interpolated" and kind(476, 2) == "interpolated"     # between measured batches / crops
    assert kind(476, 3) == "extrapolated" and kind(476, 4) == "extrapolated"      # the neighbour at 560 was only measured up to 2
    assert kind(392, 8) == "extrapolated" and kind(700, 1) == "extrapolated"      # beyond what was measured
    assert kind(224, 1) == "interpolated"                                         # smaller than the smallest: it is an upper bound
    sure, unsure = (training_memory.estimate_mib("dinov2reg_vit_base_14", 392, batch, 14) for batch in (4, 2))
    assert sure == int(4000 * 1.04) + 200 and unsure > 2000 * 1.04 + 200          # the same data point costs more when guessed


def test_the_table_is_never_below_a_real_measurement():
    """Every point the table was built from, and the settings measured afterwards to check it, stay below the estimate."""
    for backbone, by_crop in training_memory.TRAINING_PEAK_MIB.items():
        patch = 16 if backbone.endswith("_16") else 14
        for crop, by_batch in by_crop.items():
            for batch, peak in by_batch.items():
                assert training_memory.estimate_mib(backbone, crop, batch, patch) >= peak
    # measured on the V100 after the table was made, in a fresh process each
    for backbone, crop, batch, peak in (("dinov2reg_vit_base_14", 490, 12, 12884), ("dinov2reg_vit_base_14", 392, 12, 8368),
                                         ("dinov2reg_vit_base_14", 420, 6, 5368), ("dinov2reg_vit_large_14", 392, 6, 7898),
                                         ("dinov3_vit_base_16", 480, 12, 8826), ("dinov3_vit_base_16", 400, 24, 11750),
                                         ("dinov2reg_vit_small_14", 392, 48, 13702), ("dinov2reg_vit_small_14", 700, 4, 4968)):
        assert training_memory.estimate_mib(backbone, crop, batch, 16 if backbone.endswith("_16") else 14) > peak, (backbone, crop, batch)
    assert training_memory.estimate_mib("dinov2reg_vit_base_14", 644, 10, 14) > 16150           # that one ran out of memory


def test_a_run_that_fits_the_gpu_is_not_refused(monkeypatch):
    expensive(monkeypatch)
    check = service([[1795052, "python3", 474]]).fit_check({**BASE, "batch_size": 6})
    assert check["fits"] is True and check["message"] == "" and check["max_batch"] == 7       # and how far it could go
    assert check["total_mib"] == 16384 and check["usable_mib"] == 16384 - 474          # the small permanent process is held


def test_a_run_that_cannot_fit_is_refused_with_what_would_fit(monkeypatch):
    expensive(monkeypatch)
    gpu = service([[1795052, "python3", 474]])
    big = gpu.fit_check({**BASE, "batch_size": 16})
    assert big["fits"] is False and big["max_batch"] is not None and 1 <= big["max_batch"] < 16
    assert f"batch size of {big['max_batch']} or less" in big["message"] and "GB of GPU memory" in big["message"]
    assert gpu.fit_check({**BASE, "batch_size": big["max_batch"]})["fits"] is True       # the advice itself fits
    assert gpu.fit_check({**BASE, "batch_size": big["max_batch"] + 1})["fits"] is False   # and it is the largest that does
    hopeless = service(total=2000).fit_check({**BASE, "batch_size": 4})
    assert hopeless["fits"] is False and hopeless["max_batch"] is None and "even with a batch size of 1" in hopeless["message"]


def test_nothing_is_refused_when_the_gpu_cannot_be_asked():
    def broken(args):
        raise RuntimeError("no nvidia-smi")
    gpu = GpuService(host_proc=Path("/x"), data_root=Path("/data"), display_root="", minimum_free_mib=0, blocker_vram_mib=512,
                     active_jobs=lambda: [], query=broken)
    assert gpu.fit_check({**BASE, "batch_size": 4096})["fits"] is None


def test_a_training_sized_process_does_not_shrink_what_the_gpu_can_offer(monkeypatch):
    expensive(monkeypatch)
    check = service([[1795052, "python3", 474], [2460284, "python", 11784]]).fit_check({**BASE, "batch_size": 8})
    assert check["usable_mib"] == 16384 - 474            # a running training is a job, not permanent: only the small one counts


# -- the request ----------------------------------------------------------------------------------------


@pytest.fixture()
def training(client, admin, data_root):
    project = create_project(admin, "Globex", "demo_project")
    root = data_root / "Globex/demo_project"
    make_ready_dataset(root / "datasets", "DS")
    return {"id": project["id"], "dataset": str(root / "datasets/DS")}


def test_the_estimate_endpoint_answers_for_the_form(client, training, monkeypatch):
    expensive(monkeypatch)                                  # 16 images need 32 GB: a few fit 24 GB
    body = client.get("/api/training/estimate", params={"family": "dinov2reg", "size": "base", "crop_size": 560, "batch_size": 16}).json()
    assert body["backbone"] == "dinov2reg_vit_base_14" and body["fits"] is False and body["need_mib"] > 24000 and 1 <= body["max_batch"] < 16
    ok = client.get("/api/training/estimate", params={"family": "dinov2reg", "size": "small", "crop_size": 392, "batch_size": 2}).json()
    assert ok["fits"] is True and ok["usable_mib"] == 24000
    assert client.get("/api/training/estimate").json()["need_mib"] > 0                                  # the defaults
    for bad in ({"family": "nope"}, {"size": "huge"}, {"batch_size": "x"}, {"batch_size": 0}, {"crop_size": -5}):
        assert client.get("/api/training/estimate", params=bad).status_code == 400, bad


def test_a_run_that_cannot_fit_is_refused_when_it_is_submitted(client, training, monkeypatch):
    body = {**TRAIN, "checkpoint_name": "a", "project_id": training["id"], "dataset_path": training["dataset"]}
    expensive(monkeypatch, "dinov2reg_vit_small_14")      # 16 images need 32 GB, a few fit
    refused = client.post("/api/train", json={**body, "batch_size": 16})
    assert refused.status_code == 400 and refused.json()["code"] == "DOES_NOT_FIT"
    assert "batch size of" in refused.json()["error"] and "this GPU has" in refused.json()["error"]
    runs = client.get("/api/runs", params={"project_id": training["id"]}).json()["runs"]
    assert runs == []                                                                           # nothing was created
    advised = refused.json()["error"].split("batch size of ")[1].split(" ")[0]
    fine = client.post("/api/train", json={**body, "batch_size": int(advised)})
    assert fine.status_code == 200, fine.text                                                   # what it suggests is accepted
