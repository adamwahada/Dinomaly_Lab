"""The GPU report's `busy` follows the launch rule: a small process that is not a training does not hold the GPU."""

from __future__ import annotations

from pathlib import Path

from backend.app.services.gpu_service import GpuService


def service(processes, tmp_path):
    def query(args):
        if any("query-gpu" in arg for arg in args):
            return [["Tesla V100-PCIE-16GB", "478", "16384", "0"]]
        return processes
    return GpuService(host_proc=tmp_path, data_root=Path("/data"), display_root="", minimum_free_mib=3500,
                      blocker_vram_mib=512, active_jobs=lambda: [], query=query)


def test_a_small_unrelated_process_does_not_make_the_gpu_busy(tmp_path):
    gpu = service([["1795052", "python3", "474"]], tmp_path)
    report = gpu.report(fresh=True)
    assert report["busy"] is False and report["processes"][0]["blocking"] is False
    assert gpu.readiness()["ready"] is True          # and a launch agrees


def test_a_training_sized_process_does(tmp_path):
    gpu = service([["1795052", "python3", "474"], ["2460284", "python", "11784"]], tmp_path)
    report = gpu.report(fresh=True)
    assert report["busy"] is True and [p["blocking"] for p in report["processes"]] == [False, True]
    assert gpu.readiness()["ready"] is False
