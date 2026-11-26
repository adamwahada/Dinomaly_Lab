"""Measure how much GPU memory the platform's training step needs, to regenerate `backend/app/services/training_memory.py`.

Each setting (backbone, crop size, batch size) is measured in its own fresh process, as a real run is: reusing one process
makes the allocator remember earlier, larger settings and lowers the peaks by about 8%. The step is the platform's own
(model, loss and optimizer from `dinomaly_core`) on random images of the right shape; the peak is the process's memory as
nvidia-smi shows it. It only runs while the platform is completely idle, waits for that, and stops within a second (freeing
the GPU) if a training or evaluation appears.

    python -m backend.cli.measure_training_memory measure grid.jsonl                   # the whole grid (about 1 hour)
    python -m backend.cli.measure_training_memory measure check.jsonl --backbone dinov2reg_vit_base_14 --crop 490 --batch 12
    python -m backend.cli.measure_training_memory table grid.jsonl                     # the TRAINING_PEAK_MIB literal

Settings that run out of memory are recorded with `"ok": false` and end that crop size's row (larger batches cannot fit).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SMALL_PROCESS_MIB = 512            # what the platform's own blocker threshold ignores (a small permanent process)
STEPS, RAMP = 8, 8                 # training steps per setting, and the steps over which the loss's hard-mining ramps up
BATCHES = [1, 2, 4, 8, 16, 32]
CROPS = [224, 336, 392, 448, 518, 560, 644]
GRID = {
    "dinov2reg_vit_small_14": (CROPS, BATCHES),
    "dinov3_vit_base_16": (CROPS, BATCHES),
    "dinov2reg_vit_base_14": (CROPS, BATCHES),
    "dinov2reg_vit_large_14": (CROPS[:-1], BATCHES[:-1]),     # the large model does not fit 32 images at any size
}
DB_COMMAND = ["docker", "exec", "dinomaly-postgres-1", "psql", "-U", "dinomaly", "-d", "dinomaly", "-Atc"]
JOBS_SQL = ("select (select count(*) from training_jobs where status in ('starting','running','stopping','waiting')) + "
            "(select count(*) from evaluation_jobs where status in ('starting','running','stopping'))")


def gpu_processes() -> list[tuple[int, int]]:
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout
    return [(int(pid), int(mib)) for pid, mib in (line.split(",") for line in out.splitlines() if "," in line)]


def platform_busy(check_database: bool) -> bool:
    if any(mib >= SMALL_PROCESS_MIB and pid != os.getpid() for pid, mib in gpu_processes()):
        return True
    if not check_database:
        return False
    done = subprocess.run([*DB_COMMAND, JOBS_SQL], capture_output=True, text=True)
    return done.returncode != 0 or done.stdout.strip() != "0"           # when it cannot be asked, assume it is busy


# -- one setting, in this process ---------------------------------------------------------------------------


def measure_here(backbone: str, crop: int, batch: int, check_database: bool) -> dict:
    import torch
    import torch.nn as nn
    sys.path.insert(0, str(REPO))
    from dinomaly_core.optimizers import StableAdamW
    from dinomaly_core.runner import build_model
    from dinomaly_core.utils import global_cosine_hm_percent

    torch.backends.cudnn.deterministic, torch.backends.cudnn.benchmark = True, False
    if platform_busy(check_database):
        return {"stopped": "platform not idle"}
    peak, stop = [0], [False]

    def watch():                                          # every second: leave the GPU the moment anyone needs it
        while not stop[0]:
            if platform_busy(check_database):
                print(json.dumps({"stopped": "a job appeared"}), flush=True)
                os._exit(3)
            time.sleep(1)

    def sample():
        while not stop[0]:
            peak[0] = max([peak[0], *(mib for pid, mib in gpu_processes() if pid == os.getpid())])
            time.sleep(0.1)

    threading.Thread(target=watch, daemon=True).start()
    threading.Thread(target=sample, daemon=True).start()
    device = torch.device("cuda")
    model = build_model(backbone, 0.4, 2).to(device)
    model.init_weights()
    model.train()
    trainable = nn.ModuleList([model.bottleneck, model.decoder])
    result = {"backbone": backbone, "crop": crop, "batch": batch}
    try:
        optimizer = StableAdamW([{"params": model.bottleneck[0].parameters(), "lr": 2e-4}, {"params": model.bottleneck[1].parameters()},
                                 {"params": model.decoder.parameters()}], lr=2e-3, betas=(0.9, 0.999), weight_decay=1e-4, eps=1e-10)
        for step in range(STEPS):
            x = torch.randn(batch, 3, crop, crop, device=device)         # held through the backward pass, as a real batch is
            en, de = model(x)
            loss = global_cosine_hm_percent(en, de, p=min(0.9 * step / RAMP, 0.9), factor=0.1)
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(trainable.parameters(), max_norm=0.1)
            optimizer.step()
        torch.cuda.synchronize()
        time.sleep(0.4)
        result.update(ok=True, smi_peak_mib=peak[0], torch_reserved_mib=torch.cuda.max_memory_reserved() // 2**20)
    except torch.OutOfMemoryError:
        result.update(ok=False)
    stop[0] = True
    return result


# -- the driver: one process per setting ------------------------------------------------------------------------


def measure(args) -> int:
    settings = {args.backbone: ([args.crop], [args.batch])} if args.backbone else GRID
    check_database = not args.no_database_check
    while platform_busy(check_database):
        print("platform busy, waiting...", flush=True)
        time.sleep(30)
    time.sleep(20)
    if platform_busy(check_database):
        return 3
    with open(args.output, "w") as out:
        for backbone, (crops, batches) in settings.items():
            for crop in crops:
                for batch in batches:
                    command = [sys.executable, "-m", "backend.cli.measure_training_memory", "one", backbone, str(crop), str(batch)]
                    done = subprocess.run(command + (["--no-database-check"] if args.no_database_check else []),
                                          capture_output=True, text=True, cwd=REPO)
                    line = next((l for l in done.stdout.splitlines() if l.startswith("{")), "")
                    result = json.loads(line) if line else {"backbone": backbone, "crop": crop, "batch": batch, "failed": done.stderr[-300:]}
                    out.write(json.dumps(result) + "\n")
                    out.flush()
                    print(json.dumps(result), flush=True)
                    if "stopped" in result:
                        return 3
                    if result.get("ok") is False:
                        break                                              # a larger batch cannot fit either
    return 0


def table(args) -> int:
    peaks: dict[str, dict[int, dict[int, int]]] = {}
    for line in Path(args.grid).read_text().splitlines():
        row = json.loads(line)
        if row.get("ok"):
            peaks.setdefault(row["backbone"], {}).setdefault(row["crop"], {})[row["batch"]] = row["smi_peak_mib"]
    print("TRAINING_PEAK_MIB: dict[str, dict[int, dict[int, int]]] = {")
    for backbone, by_crop in peaks.items():
        print(f'    "{backbone}": {{')
        for crop, by_batch in sorted(by_crop.items()):
            print(f"        {crop}: {{{', '.join(f'{b}: {mib}' for b, mib in sorted(by_batch.items()))}}},")
        print("    },")
    print("}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("measure", help="measure the grid (or one setting), one fresh process per setting")
    run.add_argument("output", help="JSON lines file to write")
    run.add_argument("--backbone")
    run.add_argument("--crop", type=int)
    run.add_argument("--batch", type=int)
    run.add_argument("--no-database-check", action="store_true", help="only look at the GPU, not at the platform's job tables")
    one = sub.add_parser("one", help="(internal) measure one setting in this process")
    one.add_argument("backbone")
    one.add_argument("crop", type=int)
    one.add_argument("batch", type=int)
    one.add_argument("--no-database-check", action="store_true")
    fmt = sub.add_parser("table", help="print the TRAINING_PEAK_MIB literal for a measured grid")
    fmt.add_argument("grid")
    args = parser.parse_args()
    if args.command == "measure":
        if bool(args.backbone) != bool(args.crop) or bool(args.crop) != bool(args.batch):
            parser.error("--backbone, --crop and --batch go together")
        return measure(args)
    if args.command == "one":
        result = measure_here(args.backbone, args.crop, args.batch, not args.no_database_check)
        print(json.dumps(result), flush=True)
        return 3 if "stopped" in result else 0
    return table(args)


if __name__ == "__main__":
    sys.exit(main())
