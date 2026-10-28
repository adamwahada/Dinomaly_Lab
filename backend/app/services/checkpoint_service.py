"""Checkpoint files of one project, their metadata, and the evaluations saved for them."""

from __future__ import annotations

import io
import pickle
import re
import threading
import time
import zipfile
from pathlib import Path

from backend.app.services.change_feed import CHECKPOINT_SETTLE_SECONDS
from dataset_ops.layout import inside
from dinomaly_core.runner import dataset_summary, resolve_dataset_root
from training.execution.evaluate import evaluations_dir
from training.execution.train import read_json


def checkpoint_file(name: str, root: Path) -> Path:
    """A `.pth` file directly in the checkpoints folder, named without folders."""
    cleaned = str(name or "").strip()
    if not cleaned or cleaned != Path(cleaned).name or cleaned in {".", ".."}:
        raise ValueError("Choose a checkpoint on this server.")
    if not cleaned.lower().endswith(".pth"):
        raise ValueError("Choose a Dinomaly checkpoint.")
    path = inside(root / cleaned, root.resolve())
    if not path.is_file():
        raise FileNotFoundError(f"Checkpoint not found: {cleaned}")
    return path


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    convert = getattr(value, "item", None)
    if callable(convert):
        try:
            return json_safe(convert())
        except Exception:  # noqa: BLE001
            pass
    return str(value)


class _MetadataUnpickler(pickle.Unpickler):
    """Read checkpoint metadata without loading the weight tensors."""

    def find_class(self, module, name):
        if module == "torch._utils" and name.startswith("_rebuild"):
            return lambda *_args, **_kwargs: None
        return super().find_class(module, name)

    def persistent_load(self, pid):
        return None


def _load_metadata(path: Path) -> dict:
    if not zipfile.is_zipfile(path):
        return {}
    with zipfile.ZipFile(path) as archive:
        name = next((item for item in archive.namelist() if item == "data.pkl" or item.endswith("/data.pkl")), None)
        if not name or archive.getinfo(name).file_size > 20 * 1024 * 1024:
            return {}
        payload = archive.read(name)
    loaded = _MetadataUnpickler(io.BytesIO(payload)).load()
    if isinstance(loaded, dict) and isinstance(loaded.get("metadata"), dict):
        return loaded["metadata"]
    return {}


# Checkpoint metadata by (path, mtime, size), shared by every project's service.
EVALUATION_RUN = re.compile(r"^evaluation_v\d+$")
_METADATA_LOCK = threading.Lock()
_METADATA: dict[tuple, dict] = {}


class CheckpointService:
    """The checkpoints of one project. Recorded dataset and experiment paths are only
    looked up inside the same project's folders."""

    def __init__(self, *, checkpoints: Path, experiments: Path, datasets: Path, state: Path) -> None:
        self.root = checkpoints.resolve()
        self.experiments = experiments.resolve()
        self.datasets = datasets.resolve()
        self.state = state.resolve()
        self._lock = _METADATA_LOCK
        self._metadata = _METADATA

    def file(self, name: str) -> Path:
        return checkpoint_file(name, self.root)

    def metadata(self, path: Path) -> dict:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._metadata.get(key)
        if cached is not None:
            return cached
        try:
            metadata = _load_metadata(path)
        except Exception:  # noqa: BLE001 - unreadable metadata is shown as empty
            metadata = {}
        metadata = json_safe(metadata if isinstance(metadata, dict) else {})
        with self._lock:
            self._metadata[key] = metadata
        return metadata

    def locate(self, root: Path, recorded, anchors: tuple[str, ...]) -> Path | None:
        """Map a path stored in a checkpoint onto a folder under the current root."""
        if not isinstance(recorded, str) or not recorded.strip():
            return None
        raw = Path(recorded)
        candidates: list[Path] = []

        def add(path: Path) -> None:
            try:
                resolved = inside(path, root)
            except ValueError:
                return
            if resolved == root or resolved == self.state or self.state in resolved.parents:
                return
            if resolved not in candidates:
                candidates.append(resolved)

        add(raw)
        for anchor in anchors:
            if anchor in raw.parts:
                relative = Path(*raw.parts[raw.parts.index(anchor) + 1:])
                if relative.parts and ".." not in relative.parts:
                    add(root / relative)
        if raw.name and raw.name not in {".", ".."}:
            add(root / raw.name)
        return next((candidate for candidate in candidates if candidate.exists()), None)

    # -- listing and detail ----------------------------------------------------------------

    def list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        items = []
        now = time.time()
        for path in self.root.glob("*.pth"):
            if path.name.startswith(".") or not path.is_file():  # hidden: a copy still on its way
                continue
            stat = path.stat()
            sidecar = read_json(path.with_suffix(".json")) or {}
            sidecar = sidecar if isinstance(sidecar, dict) else {}
            # Older checkpoints have no sidecar but record their training inside the .pth (cached after the first read).
            embedded = {} if sidecar.get("dataset_path") and sidecar.get("backbone") else self.metadata(path)
            stored = embedded.get("dataset") if isinstance(embedded.get("dataset"), dict) else {}
            dataset_path = sidecar.get("dataset_path") or embedded.get("dataset_path") or stored.get("dataset_root")
            items.append({
                "name": path.name,
                "size_bytes": stat.st_size,
                "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
                "backbone": sidecar.get("backbone") or embedded.get("backbone"),
                "dataset_name": Path(dataset_path).name if isinstance(dataset_path, str) and dataset_path else None,
                # Not ready while the file is still changing (a run saving it from the terminal): no download yet.
                "ready": now - stat.st_mtime >= CHECKPOINT_SETTLE_SECONDS,
                # What has been done with it: saved evaluations (as the checkpoint view lists them) and finished visualisations.
                "evaluation_count": len(self._evaluations(path, self.metadata(path))),
                "visualization_count": self._visualization_count(path),
                "_modified": stat.st_mtime,
            })
        items.sort(key=lambda item: item["_modified"], reverse=True)
        for item in items:
            item.pop("_modified")
        return items

    def _dataset(self, metadata: dict) -> dict:
        recorded = metadata.get("dataset_path")
        stored = metadata.get("dataset") if isinstance(metadata.get("dataset"), dict) else {}
        if not recorded and stored.get("dataset_root"):
            recorded = stored.get("dataset_root")
        located = self.locate(self.datasets, recorded, ("dataset", "Dataset", "data"))
        resolved = None
        if located and located.is_dir():
            try:
                resolved = resolve_dataset_root(located)
            except FileNotFoundError:
                resolved = None
        counts = dataset_summary(resolved) if resolved else stored
        return {
            "recorded_path": recorded if isinstance(recorded, str) else None,
            "path": str(resolved) if resolved else None,
            "relative": str(resolved.relative_to(self.datasets)) if resolved else None,
            "available": resolved is not None,
            "train_good": counts.get("train_good"),
            "test_good": counts.get("test_good"),
            "test_bad": counts.get("test_bad"),
            "ground_truth_bad": counts.get("ground_truth_bad"),
        }

    def _training(self, metadata: dict) -> dict:
        fields = (
            "backbone", "family", "size", "lc", "input_mode", "total_iters", "batch_size",
            "image_size", "crop_size", "dropout", "loose_ratio", "seed", "workers",
            "final_loss", "created_at_utc", "completed_at_utc",
        )
        training = {key: metadata[key] for key in fields if metadata.get(key) not in (None, "")}
        if metadata.get("input_mode_resolved"):
            training["input_mode"] = metadata["input_mode_resolved"]
        recorded = metadata.get("experiment_dir")
        located = self.locate(self.experiments, recorded, ("experiments",))
        if isinstance(recorded, str) and recorded:
            training["experiment_dir"] = str(located) if located and located.is_dir() else recorded
            training["experiment_exists"] = bool(located and located.is_dir())
        return training

    def _add_metrics(self, found: dict[Path, dict], metrics_path: Path, label: str) -> None:
        if not metrics_path.is_file():
            return
        resolved = metrics_path.resolve()
        if not any(root == resolved or root in resolved.parents for root in (self.root, self.experiments)):
            return
        if resolved in found:
            return
        payload = read_json(resolved)
        if isinstance(payload, dict):
            found[resolved] = {
                "label": label,
                "created_at_utc": payload.get("created_at_utc"),
                "dataset_path": payload.get("dataset_path"),
                "metrics": json_safe(payload),
            }

    def _same_checkpoint(self, recorded, checkpoint: Path) -> bool:
        if not isinstance(recorded, str) or not recorded.strip():
            return False
        raw = Path(recorded)
        if raw.name != checkpoint.name or raw.parent.name not in {"checkpoints", "Checkpoint"}:
            return False
        try:
            if raw.expanduser().resolve() == checkpoint.resolve():
                return True
        except OSError:
            pass
        located = self.locate(self.root, recorded, ("checkpoints", "Checkpoint"))
        return bool(located and located.resolve() == checkpoint.resolve())

    def _saved_metrics(self, root: Path, depth: int = 2):
        if depth < 0 or not root.is_dir() or root == self.state or self.state in root.parents:
            return
        if (root / "metrics.json").is_file():
            yield root / "metrics.json"
        if depth == 0:
            return
        for child in root.iterdir():
            if child.is_dir() and not child.name.startswith(".") and "visual" not in child.name:
                yield from self._saved_metrics(child, depth - 1)

    def _visualization_count(self, checkpoint: Path) -> int:
        """Finished visualisations of this checkpoint (`evaluations/<checkpoint>/visualization_vN` with its visualization.json)."""
        local = evaluations_dir(checkpoint, self.root)
        if not local.is_dir():
            return 0
        return sum(1 for child in local.iterdir()
                   if child.is_dir() and child.name.startswith("visualization") and (child / "visualization.json").is_file())

    def _evaluations(self, checkpoint: Path, metadata: dict) -> list[dict]:
        found: dict[Path, dict] = {}
        local = evaluations_dir(checkpoint, self.root)
        if local.is_dir():
            for child in local.iterdir():
                if child.is_dir():
                    self._add_metrics(found, child / "metrics.json", child.name)
                    saved = found.get((child / "metrics.json").resolve())
                    if saved is not None and EVALUATION_RUN.match(child.name):
                        saved["run"] = child.name    # an evaluation of the platform: the one kind that can be deleted
        experiment = self.locate(self.experiments, metadata.get("experiment_dir"), ("experiments",))
        if experiment and experiment.is_dir():
            self._add_metrics(found, experiment / "metrics.json", experiment.name)
            for child in experiment.iterdir():
                if child.is_dir() and child.name.startswith("evaluation"):
                    self._add_metrics(found, child / "metrics.json", child.name)
        for metrics_path in self._saved_metrics(self.experiments):
            payload = read_json(metrics_path)
            if isinstance(payload, dict) and self._same_checkpoint(payload.get("checkpoint_path"), checkpoint):
                self._add_metrics(found, metrics_path, metrics_path.parent.name)
        items = list(found.values())
        items.sort(key=lambda item: (item.get("created_at_utc") or "", item.get("label") or ""), reverse=True)
        return items

    def detail(self, name: str) -> dict:
        """Everything but the live job fields, which the route adds."""
        path = self.file(name)
        metadata = self.metadata(path)
        sidecar = read_json(path.with_suffix(".json")) or {}
        if isinstance(sidecar, dict):
            metadata = {**metadata, **sidecar}
        stat = path.stat()
        return {
            "name": path.name,
            "path": str(path),
            "size_bytes": stat.st_size,
            "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
            "dataset": self._dataset(metadata),
            "training": self._training(metadata),
            "evaluations": self._evaluations(path, metadata),
        }

