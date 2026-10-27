"""When an evaluation may run: measured need plus a safety margin must fit in the free GPU memory, also next to a
training (which keeps room to move and must have settled); otherwise wait. One evaluation at a time."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.app.services.gpu_service import GpuService, estimate_evaluation_mib


def gpu(processes, used_mib):
    def query(args):
        if any("query-gpu" in arg for arg in args):
            return [["Tesla V100-PCIE-16GB", str(used_mib), "16384", "0"]]
        return processes
    return GpuService(host_proc=Path("/nonexistent"), data_root=Path("/data"), display_root="", minimum_free_mib=3500,
                      blocker_vram_mib=512, active_jobs=lambda: [], query=query)


SMALL_392 = estimate_evaluation_mib("dinov2reg_vit_small_14", 392)
BASE_392 = estimate_evaluation_mib("dinov2reg_vit_base_14", 392)
TRAINING = [["1795052", "python3", "474"], ["2460284", "python", "11784"]]   # yesterday's base 560 batch 8 run
RUNNING = [(2460284, "training", "/data/x")]


def test_the_estimate_follows_the_measurements():
    assert SMALL_392 == 1808 and BASE_392 == 3782
    assert estimate_evaluation_mib("dinov2reg_vit_base_14", 560) == 7954
    assert 3782 < estimate_evaluation_mib("dinov2reg_vit_base_14", 420) < 5212            # between two measurements
    assert estimate_evaluation_mib("dinov2reg_vit_large_14", 700) > 12036                # beyond: grows, never less
    assert estimate_evaluation_mib("dinov3_vit_small_16", 448) == 3060                   # small DINOv3 is base
    assert estimate_evaluation_mib("something_new", 392) == estimate_evaluation_mib("dinov2reg_vit_large_14", 392)


def test_an_idle_gpu_with_the_small_unrelated_process_is_ready():
    result = gpu([["1795052", "python3", "474"]], 478).evaluation_readiness(BASE_392, active_jobs=[], training_started_at=None)
    assert result["ready"] is True and "Ready to run" in result["reason"]


def test_a_small_evaluation_runs_next_to_a_settled_training_when_it_fits_with_the_margin():
    result = gpu(TRAINING, 12262).evaluation_readiness(SMALL_392, active_jobs=RUNNING, training_started_at=time.time() - 600)
    assert result["ready"] is True and "alongside the training" in result["reason"]
    assert result["required_mib"] == int(SMALL_392 * 1.2) + 512 + 1178 <= result["free_mib"] == 16384 - 12262


def test_a_bigger_one_is_told_to_wait_for_the_training():
    result = gpu(TRAINING, 12262).evaluation_readiness(BASE_392, active_jobs=RUNNING, training_started_at=time.time() - 600)
    assert result["ready"] is False and result["reason"].startswith("Wait for the training to finish")
    assert "3.7 GB" in result["reason"] and "4.0 GB" in result["reason"]


def test_nothing_runs_next_to_a_training_that_just_started():
    result = gpu(TRAINING, 12262).evaluation_readiness(SMALL_392, active_jobs=RUNNING, training_started_at=time.time() - 30)
    assert result["ready"] is False and "less than 3 minutes" in result["reason"]


def test_an_outside_process_leaves_too_little_room():
    big = [["777", "python", "13000"]]
    result = gpu(big, 13000).evaluation_readiness(SMALL_392, active_jobs=[], training_started_at=None)
    assert result["ready"] is False and result["reason"].startswith("Wait until the GPU is free")


def test_the_page_asks_through_the_api(client, admin, data_root):
    from conftest import create_project, make_checkpoint
    project = create_project(admin, "Globex", "pcb_demo")
    make_checkpoint(data_root / "Globex/pcb_demo/checkpoints/m.pth", {"backbone": "dinov2reg_vit_small_14", "crop_size": 392})
    body = client.get("/api/evaluation/readiness", params={"project_id": project["id"], "checkpoint": "m.pth"}).json()
    assert body["ready"] is True and body["need_mib"] == 1808
    assert client.get("/api/evaluation/readiness", params={"project_id": project["id"], "checkpoint": "../x.pth"}).status_code in (400, 404)
