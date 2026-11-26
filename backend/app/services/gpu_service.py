"""GPU status and launch readiness from `nvidia-smi` and the host's /proc."""

from __future__ import annotations

import csv
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from backend.app.services.training_memory import TRAINING_PEAK_MIB, estimate_mib
from dinomaly_core.runner import utc_now

GPU_QUERY = ["--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"]
APP_QUERY = ["--query-compute-apps=pid,process_name,used_gpu_memory", "--format=csv,noheader,nounits"]
TRAINING_MARKERS = (
    "dinomaly", "train", "torch", "pytorch", "cuda", "pcb_scripts", "dashboard.py", "dinov2", "dinov3",
)
CLOCK_TICKS = 100  # /proc counts process start times in 1/100 s on every Linux the platform runs on
DATASET_FLAGS = ("--data_path", "--dataset_path", "--dataset", "--data")


def nvidia_rows(args: list[str]) -> list[list[str]]:
    completed = subprocess.run(["nvidia-smi", *args], check=False, capture_output=True, text=True, timeout=3)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "nvidia-smi failed")
    return [row for row in csv.reader(completed.stdout.splitlines()) if any(cell.strip() for cell in row)]


MAX_BATCH_SEARCHED = 512


def _training_key(backbone: str | None) -> str:
    name = EVALUATION_ALIASES.get(str(backbone or ""), str(backbone or ""))   # "small" DINOv3 loads the base weights
    return name if name in TRAINING_PEAK_MIB else "dinov2reg_vit_large_14"     # unknown: treated like the largest model


def estimate_training_mib(config: dict | None) -> int:
    """What a training run needs on the GPU: the measured peak for its backbone, crop size and batch size
    (services/training_memory.py), interpolated between measured points, plus a small margin."""
    config = config or {}
    backbone = config.get("backbone")
    if not backbone:
        backbone = {"small": "dinov2reg_vit_small_14", "base": "dinov2reg_vit_base_14", "large": "dinov2reg_vit_large_14"}.get(
            str(config.get("size") or "base"))
    key = _training_key(backbone)
    patch = 16 if key.endswith("_16") else 14
    crop = int(config.get("crop_size") or config.get("image_size") or 392)
    batch = max(1, int(config.get("batch_size") or 16))
    return estimate_mib(key, crop, batch, patch)


estimate_peak_mib = estimate_training_mib  # the name the launch check has always used


# Peak GPU memory of one evaluation (MiB, the process as nvidia-smi shows it), measured on the server's V100 with the
# platform's own evaluation code (batch 16), per backbone and crop size. Trained and untrained weights use the same.
EVALUATION_PEAK_MIB: dict[str, list[tuple[int, int]]] = {
    "dinov2reg_vit_small_14": [(224, 974), (392, 1808), (448, 2508), (560, 3906)],
    "dinov2reg_vit_base_14": [(224, 2112), (392, 3782), (448, 5212), (560, 7954)],
    "dinov2reg_vit_large_14": [(224, 4226), (392, 6430), (448, 8290), (560, 12036)],
    "dinov3_vit_base_16": [(224, 2038), (392, 2684), (448, 3060), (560, 3858), (640, 4534)],
}
# "small" DINOv3 loads the base weights; anything unknown is treated like the largest model (the safe side).
EVALUATION_ALIASES = {"dinov3_vit_small_16": "dinov3_vit_base_16", "dinov3_vit_large_16": "dinov2reg_vit_large_14"}
YOLO_EVALUATION_MIB = 256              # what the YOLO zone detector adds to an evaluation: measured +128 (ViT-base 560: 7,954 -> 8,082)
EVALUATION_MARGIN_RATIO = 0.20        # on top of the measured need
EVALUATION_MARGIN_MIB = 512
TRAINING_HEADROOM_RATIO = 0.10       # a training's memory moves a little while it runs: leave it room
TRAINING_SETTLE_SECONDS = 180        # a training that just started is still growing to its working size


def estimate_evaluation_mib(backbone: str | None, crop_size: int | None) -> int:
    """The measured peak of an evaluation, interpolated on the number of image patches (extrapolated beyond)."""
    name = EVALUATION_ALIASES.get(str(backbone or ""), str(backbone or ""))
    points = EVALUATION_PEAK_MIB.get(name, EVALUATION_PEAK_MIB["dinov2reg_vit_large_14"])
    patch = 16 if name.endswith("_16") else 14
    crop = int(crop_size or 392)
    tokens = (crop / patch) ** 2
    measured = [((size / patch) ** 2, mib) for size, mib in points]
    if tokens <= measured[0][0]:
        return measured[0][1]
    for (t0, m0), (t1, m1) in zip(measured, measured[1:]):
        if tokens <= t1:
            return int(m0 + (m1 - m0) * (tokens - t0) / (t1 - t0))
    (t0, m0), (t1, m1) = measured[-2], measured[-1]
    growth = (m1 - m0) / (t1 - t0)  # the steepest measured slope, grown with the patches (attention is quadratic)
    return int(m1 + growth * (tokens - t1) * (tokens / t1))


def _flag(args: list[str], names: tuple[str, ...]) -> str | None:
    for index, arg in enumerate(args):
        if arg in names and index + 1 < len(args):
            return args[index + 1]
        for name in names:
            if arg.startswith(f"{name}="):
                return arg[len(name) + 1:]
    return None


class GpuService:
    """`active_jobs()` returns (pid, activity, dataset_path) for platform jobs that are running."""

    def __init__(self, *, host_proc: Path, data_root: Path, display_root: str, minimum_free_mib: int,
                 blocker_vram_mib: int, active_jobs: Callable[[], list[tuple[int, str, str | None]]],
                 query: Callable[[list[str]], list[list[str]]] = nvidia_rows) -> None:
        self.host_proc = host_proc
        self.data_root = data_root.resolve()
        self.display_root = display_root
        self.minimum_free_mib = minimum_free_mib
        self.blocker_vram_mib = blocker_vram_mib
        self.active_jobs = active_jobs
        self.query = query
        self._lock = threading.Lock()
        self._cache: dict = {"at": 0.0, "report": None}

    # -- /proc --------------------------------------------------------------------------

    def _proc_text(self, pid: int, name: str) -> str:
        try:
            return (self.host_proc / str(pid) / name).read_text(errors="replace")
        except OSError:
            return ""

    def _cmdline(self, pid: int) -> list[str]:
        try:
            raw = (self.host_proc / str(pid) / "cmdline").read_bytes()
        except OSError:
            return []
        return [part for part in raw.decode(errors="replace").split("\0") if part]

    def ancestors(self, pid: int, limit: int = 12) -> list[int]:
        chain: list[int] = []
        current = pid
        while current and current not in chain and len(chain) < limit:
            chain.append(current)
            parent = None
            for line in self._proc_text(current, "status").splitlines():
                if line.startswith("PPid:"):
                    try:
                        parent = int(line.split()[1])
                    except (IndexError, ValueError):
                        parent = None
                    break
            if not parent:
                break
            current = parent
        return chain

    def _dataset_for_display(self, path: str) -> str:
        candidate = Path(path)
        try:
            relative = candidate.resolve().relative_to(self.data_root)
        except ValueError:
            return str(candidate)
        return str(Path(self.display_root) / relative) if self.display_root else str(relative)

    def describe_compute_process(self, pid: int, active_jobs: list | None = None) -> dict:
        """Dataset behind a GPU process, from its command line or a platform job."""
        ancestors = self.ancestors(pid)
        dataset = activity = None
        for ancestor in ancestors:
            args = self._cmdline(ancestor)
            found = _flag(args, DATASET_FLAGS)
            if not found:
                continue
            dataset = found
            script = args[1] if len(args) > 1 and Path(args[0]).name.startswith("python") else args[0]
            name = Path(script).name.lower()
            activity = "evaluation" if any(token in name for token in ("test", "eval", "infer")) else "training"
            break
        if not dataset:
            chain = set(ancestors)
            for job_pid, job_activity, job_dataset in (self.active_jobs() if active_jobs is None else active_jobs):
                if job_pid in chain and job_dataset:
                    dataset, activity = str(job_dataset), job_activity
                    break
        if not dataset:
            return {}
        shown = self._dataset_for_display(dataset)
        return {"dataset_path": shown, "dataset": Path(shown).name, "activity": activity or "training"}

    def _owner(self, pid: int) -> str | None:
        """The systemd service or container a process runs in, from its cgroup (readable without privileges)."""
        for line in self._proc_text(pid, "cgroup").splitlines():
            unit = line.rsplit("/", 1)[-1].strip()
            if unit.startswith(("docker-", "containerd-", "cri-containerd-")) and unit.endswith(".scope"):
                return "container " + unit.split("-", 1)[-1].removesuffix(".scope")[:12]
            if unit.endswith(".service"):
                return unit.removesuffix(".service")
        return None

    def _running_for(self, pid: int) -> int | None:
        """Seconds since the process started (its start tick against the host's uptime)."""
        try:
            started = int(self._proc_text(pid, "stat").rsplit(")", 1)[1].split()[19])
            uptime = float((self.host_proc / "uptime").read_text().split()[0])
        except (IndexError, ValueError, OSError):
            return None
        return max(0, int(uptime - started / CLOCK_TICKS))

    def describe_other(self, pid: int) -> dict:
        """What a GPU process that is not a platform job is: the program and its arguments (paths cut to file names),
        the service or container it belongs to, and for how long it has been running."""
        args: list[str] = []
        for ancestor in self.ancestors(pid):
            args = self._cmdline(ancestor)
            if args:
                break
        words = [Path(args[0]).name] if args else []
        if args and words[0].lower().startswith("python") and len(args) > 1:
            words = [Path(args[1]).name if not args[1].startswith("-") else args[1]] + args[2:]
        command = " ".join(word if len(word) < 60 else word[:57] + "…" for word in words)
        described = {key: value for key, value in (
            ("command", command[:160] or None), ("owner", self._owner(pid)), ("running_for_s", self._running_for(pid))) if value}
        return described

    def _training_like(self, pid: int, memory_mib: int, process_name: str) -> bool:
        if memory_mib >= self.blocker_vram_mib:
            return True
        args = self._cmdline(pid)
        for ancestor in self.ancestors(pid):
            args = args or self._cmdline(ancestor)
            if args:
                break
        joined = " ".join(args).lower() if args else process_name.lower()
        return any(marker in joined for marker in TRAINING_MARKERS)

    # -- reports ---------------------------------------------------------------------------

    def report(self, fresh: bool = False) -> dict:
        if not fresh:
            with self._lock:
                cached = self._cache["report"]
                if cached and time.time() - self._cache["at"] < 15:
                    return cached
        gpus = [{
            "name": row[0].strip(),
            "memory_used_mib": int(float(row[1])),
            "memory_total_mib": int(float(row[2])),
            "utilization_percent": int(float(row[3])),
        } for row in self.query(GPU_QUERY)]
        processes = []
        for row in self.query(APP_QUERY):
            pid = int(row[0])
            name = Path(row[1].strip()).name
            memory_mib = int(float(row[2]))
            work = self.describe_compute_process(pid)
            processes.append({
                "pid": pid,
                "name": name,
                "memory_mib": memory_mib,
                # Same rule as a launch (readiness): a small process that is not a training does not hold the GPU.
                "blocking": self._training_like(pid, memory_mib, name),
                **work,
                # What a process outside the platform's jobs is (the program, its service, how long it has run).
                **({} if work else self.describe_other(pid)),
            })
        report = {"gpus": gpus, "processes": processes, "busy": any(item["blocking"] for item in processes),
                  "source": "nvidia-smi", "sampled_at": utc_now()}
        with self._lock:
            self._cache.update({"at": time.time(), "report": report})
        return report

    def fit_check(self, config: dict) -> dict:
        """Can this run ever fit the GPU? Compares its estimate with what an otherwise idle GPU offers: its memory
        minus what small, permanent processes hold. `fits` is None when the GPU cannot be queried (then nothing is refused);
        `max_batch` is the largest batch size that fits at this backbone and crop size (None: not even 1)."""
        need = estimate_training_mib(config)
        result: dict = {"need_mib": need, "total_mib": None, "usable_mib": None, "fits": None, "max_batch": None, "message": ""}
        try:
            gpu_rows = self.query(GPU_QUERY)
            app_rows = self.query(APP_QUERY)
        except Exception:  # noqa: BLE001
            return result
        if not gpu_rows:
            return result
        total = min(int(float(row[2])) for row in gpu_rows)
        held = sum(int(float(row[2])) for row in app_rows
                   if not self._training_like(int(row[0]), int(float(row[2])), Path(row[1].strip()).name))
        usable = max(0, total - held)
        fits = need <= usable
        largest = 0  # the largest batch size that fits this GPU at this backbone and crop size (the estimate only grows with it)
        for batch in range(1, MAX_BATCH_SEARCHED + 1):
            if estimate_training_mib({**config, "batch_size": batch}) > usable:
                break
            largest = batch
        gb = lambda mib: f"{mib / 1024:.1f} GB"  # noqa: E731
        message = ""
        if not fits:
            advice = (f"Use a batch size of {largest} or less, a smaller image size or a smaller model." if largest else
                      "It does not fit even with a batch size of 1: choose a smaller image size or a smaller model.")
            message = (f"This run needs about {gb(need)} of GPU memory (with a safety margin) and this GPU has {gb(total)}, "
                       f"{gb(usable)} of it usable. {advice}")
        result.update(total_mib=total, usable_mib=usable, fits=fits, max_batch=largest or None, message=message)
        return result

    def readiness(self, config: dict | None = None, *, active_jobs: list | None = None,
                  ignore_platform_jobs: bool = True) -> dict:
        """Fresh check before every launch. Fails closed when the GPU cannot be queried.

        `active_jobs` lets a caller holding the queue lock pass the running jobs.
        """
        active = self.active_jobs() if active_jobs is None else active_jobs
        required = estimate_peak_mib(config)
        try:
            gpu_rows = self.query(GPU_QUERY)
            app_rows = self.query(APP_QUERY)
        except Exception as error:  # noqa: BLE001
            return self._not_ready(f"Could not query the GPU: {error}", None, required)
        if not gpu_rows:
            return self._not_ready("No GPU was visible to nvidia-smi.", None, required)
        gpus = []
        for row in gpu_rows:
            used, total = int(float(row[1])), int(float(row[2]))
            gpus.append({
                "name": row[0].strip(), "memory_used_mib": used, "memory_total_mib": total,
                "memory_free_mib": max(0, total - used), "utilization_percent": int(float(row[3])),
            })
        free_mib = min(item["memory_free_mib"] for item in gpus)
        required = max(self.minimum_free_mib, required)
        platform_pids: set[int] = set()
        for pid, _activity, _dataset in active:
            if pid:
                platform_pids.update(self.ancestors(pid))
        blockers = []
        for row in app_rows:
            pid = int(row[0])
            name = Path(row[1].strip()).name
            memory_mib = int(float(row[2]))
            owned = bool(platform_pids and (pid in platform_pids or set(self.ancestors(pid)) & platform_pids))
            if owned and ignore_platform_jobs:
                continue
            if not self._training_like(pid, memory_mib, name):
                continue
            blockers.append({"pid": pid, "name": name, "memory_mib": memory_mib, "owned_by_dashboard": owned,
                             **self.describe_compute_process(pid, active)})
        if blockers:
            labels = ", ".join(f"{item.get('dataset') or item['name']} (pid {item['pid']})" for item in blockers)
            return {"ready": False, "reason": f"GPU is in use by {labels}.", "free_mib": free_mib,
                    "required_mib": required, "blockers": blockers, "gpus": gpus}
        if free_mib < required:
            return {"ready": False, "reason": f"Need about {required} MiB free VRAM; only {free_mib} MiB is free.",
                    "free_mib": free_mib, "required_mib": required, "blockers": [], "gpus": gpus}
        return {"ready": True, "reason": "GPU is ready.", "free_mib": free_mib, "required_mib": required,
                "blockers": [], "gpus": gpus}

    def evaluation_readiness(self, need_mib: int, *, active_jobs: list, training_started_at: float | None) -> dict:
        """May an evaluation needing `need_mib` start now? Only if it fits in the free memory with a safety margin, and
        a running training (which keeps the GPU) keeps room to move. Otherwise: wait for the training (or the GPU)."""
        required = int(need_mib * (1 + EVALUATION_MARGIN_RATIO)) + EVALUATION_MARGIN_MIB
        try:
            gpu_rows = self.query(GPU_QUERY)
            app_rows = self.query(APP_QUERY)
        except Exception as error:  # noqa: BLE001
            return self._not_ready(f"Could not query the GPU: {error}", None, required)
        if not gpu_rows:
            return self._not_ready("No GPU was visible to nvidia-smi.", None, required)
        free_mib = min(max(0, int(float(row[2])) - int(float(row[1]))) for row in gpu_rows)
        working = [int(float(row[2])) for row in app_rows
                   if self._training_like(int(row[0]), int(float(row[2])), Path(row[1].strip()).name)]
        headroom = int(sum(working) * TRAINING_HEADROOM_RATIO)
        training = any(activity == "training" for _pid, activity, _dataset in active_jobs)
        result = {"need_mib": need_mib, "required_mib": required + headroom, "free_mib": free_mib, "gpus": []}
        gb = lambda mib: f"{mib / 1024:.1f} GB"  # noqa: E731
        if training and training_started_at is not None and time.time() - training_started_at < TRAINING_SETTLE_SECONDS:
            return {**result, "ready": False, "reason": "Wait for the training: it started less than 3 minutes ago and is "
                                                        "still taking its GPU memory. Try again in a moment."}
        if free_mib < required + headroom:
            wait = "Wait for the training to finish" if training else \
                "Wait until the GPU is free" if working else "Not enough GPU memory"
            return {**result, "ready": False,
                    "reason": f"{wait}: this evaluation needs about {gb(need_mib)} ({gb(required + headroom)} with the "
                              f"safety margin) and only {gb(free_mib)} of the GPU is free."}
        alongside = " alongside the training" if training else ""
        return {**result, "ready": True,
                "reason": f"Ready to run{alongside}: needs about {gb(need_mib)}, {gb(free_mib)} free."}

    @staticmethod
    def _not_ready(reason: str, free_mib, required: int) -> dict:
        return {"ready": False, "reason": reason, "free_mib": free_mib, "required_mib": required,
                "blockers": [], "gpus": []}
