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


def test_a_process_outside_the_platform_is_described_not_only_numbered(tmp_path):
    proc = tmp_path / "4242"
    proc.mkdir()
    (proc / "cmdline").write_bytes(b"/opt/envs/vision/bin/python3.11\0/opt/envs/vision/bin/uvicorn\0app:app\0--port\08100\0")
    (proc / "cgroup").write_text("0::/system.slice/vision-api.service\n")
    # start tick 100 s after boot, host up for 1 day and 100 s -> running for a day
    (proc / "stat").write_text("4242 (python3.11) S " + " ".join(["1"] * 18) + " 10000 1\n")
    (tmp_path / "uptime").write_text("86500.00 1000.00\n")
    item = service([["4242", "/opt/envs/vision/bin/python3.11", "498"]], tmp_path).report(fresh=True)["processes"][0]
    assert item["command"] == "uvicorn app:app --port 8100"
    assert item["owner"] == "vision-api"
    assert item["running_for_s"] == 86400
    assert "dataset" not in item
    # and a process that cannot be read still gets a row, with nothing invented
    gone = service([["7", "python3", "474"]], tmp_path).report(fresh=True)["processes"][0]
    assert "owner" not in gone and "running_for_s" not in gone
