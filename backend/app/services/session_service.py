"""Training sessions (experiment folders of one project): listing, details, and tags."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.repositories.job_repository import now
from backend.app.repositories.tag_repository import TagRepository
from backend.app.services.queue_service import iso, tail_text, user_attribution
from dataset_ops.layout import inside
from training.execution.train import checkpoint_file_name, experiment_weight_file, read_json

MAX_TAGS = 20
MAX_TAG_LENGTH = 40


def _clean_tags(tags) -> list[str]:
    cleaned, seen = [], set()
    for tag in tags if isinstance(tags, list) else []:
        text = str(tag or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            cleaned.append(text)
    return cleaned


class SessionService:
    """One project's sessions. `current_job()` returns the platform's current training run
    record (or None); it only counts here when it belongs to this project."""

    def __init__(self, sessions: sessionmaker[Session], *, project_id: int, experiments: Path, checkpoints: Path,
                 state: Path, current_job: Callable[[], dict | None]) -> None:
        self.sessions = sessions
        self.project_id = project_id
        self.experiments = experiments.resolve()
        self.checkpoints = checkpoints.resolve()
        self.state = state.resolve()
        self.current_job = current_job

    def _project_job(self) -> dict | None:
        job = self.current_job()
        return job if job and (job.get("project") or {}).get("id") == self.project_id else None

    def session_dir(self, name: str) -> Path:
        cleaned = str(name or "").strip()
        if not cleaned or cleaned != Path(cleaned).name or cleaned in {".", ".."} or cleaned.startswith("."):
            raise ValueError("Choose a training session.")
        experiment = inside(self.experiments / cleaned, self.experiments)
        if experiment == self.experiments or experiment == self.state or self.state in experiment.parents:
            raise ValueError("That folder is not a training session.")
        if not (experiment / "config.json").is_file():
            raise FileNotFoundError(f"Training session not found: {cleaned}")
        return experiment

    # -- tags ---------------------------------------------------------------------------------

    def _tags_record(self, row) -> dict:
        if row is None:
            return {"tags": [], "updated_at": None, "updated_by": None}
        return {"tags": _clean_tags(row.tags), "updated_at": iso(row.updated_at), "updated_by": row.updated_by}

    def tags(self, name: str) -> dict:
        experiment = self.session_dir(name)
        with transaction(self.sessions) as session:
            row = TagRepository(session).get(self.project_id, experiment.name)
            return {"name": experiment.name, **self._tags_record(row)}

    def set_tags(self, name: str, tags, user: dict | None) -> dict:
        experiment = self.session_dir(name)
        if not isinstance(tags, list):
            raise ValueError("Send a tags list.")
        cleaned, seen = [], set()
        for tag in tags:
            text = str(tag or "").strip()
            if not text or len(text) > MAX_TAG_LENGTH:
                raise ValueError("Tags must be 1-40 characters.")
            if text.lower() in seen:
                continue
            seen.add(text.lower())
            cleaned.append(text)
            if len(cleaned) > MAX_TAGS:
                raise ValueError("Use at most 20 tags.")
        updated_at = now()
        updated_by = user_attribution(user)
        with transaction(self.sessions) as session:
            TagRepository(session).put(self.project_id, experiment.name, cleaned, updated_at, updated_by)
        return {"name": experiment.name, "tags": cleaned, "updated_at": iso(updated_at), "updated_by": updated_by}

    # -- listing --------------------------------------------------------------------------------

    def _record(self, experiment: Path, job: dict | None, tags: list[str]) -> dict:
        config = read_json(experiment / "config.json") or {}
        progress = read_json(experiment / "progress.json") or {}
        same_job = bool(job) and Path(str(job.get("experiment_dir") or "")).name == experiment.name
        if same_job and job.get("status"):
            status = job["status"]
        elif config.get("completed_at_utc") or (
            progress.get("iteration") and progress.get("total") and progress.get("iteration") >= progress.get("total")
        ):
            status = "finished"
        elif progress.get("iteration"):
            status = "incomplete"
        else:
            status = "unfinished"
        checkpoint_name = checkpoint_file_name(config)
        weights = experiment_weight_file(experiment, checkpoint_name)
        listed = bool(checkpoint_name and (self.checkpoints / checkpoint_name).is_file())
        copy = str(config.get("checkpoint_copy") or "").strip()
        dataset = str(config.get("dataset_path") or "")
        created = str(config.get("created_at_utc") or "")
        finished = str(config.get("completed_at_utc") or "")
        if same_job and not finished:
            finished = str(job.get("finished_at") or "")
        weight_name = weights.name if weights else "checkpoint.pth"
        if weights and listed:
            note = (f"The weights are on the Checkpoints page as {checkpoint_name}; "
                    f"this session also has a legacy copy ({weight_name}).")
        elif weights and checkpoint_name and not listed:
            recorded = f" The copy recorded for this run is {copy}." if copy else ""
            finished_text = "This training finished. " if status == "finished" else ""
            note = (
                f"{finished_text}The weights were not deleted: {weight_name} is still in the experiment folder. "
                f"Its checkpoint name is {checkpoint_name}, which is not in the folder the Checkpoints page lists.{recorded}"
            )
        elif listed:
            note = (f"Weights are stored once in Checkpoints as {checkpoint_name}. "
                    "This session keeps its logs and training details.")
        else:
            note = "This session has no weights file, and it is not on the Checkpoints page."
        if status in ("failed", "stopped") and same_job and job.get("error"):
            note = f"{job.get('error')} {note}".strip()
        created_by = config.get("created_by") if isinstance(config.get("created_by"), dict) else None
        if same_job and isinstance(job.get("created_by"), dict):
            created_by = job.get("created_by")
        modified = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(experiment.stat().st_mtime))
        return {
            "name": experiment.name,
            "status": status,
            "dataset": Path(dataset).name if dataset else "",
            "dataset_path": dataset,
            "backbone": config.get("backbone") or "",
            "total_iters": config.get("total_iters"),
            "iteration": progress.get("iteration") or 0,
            "final_loss": config.get("final_loss"),
            "created_at": created,
            "finished_at": finished,
            "checkpoint_name": checkpoint_name,
            "experiment_weights": bool(weights),
            "experiment_weights_bytes": weights.stat().st_size if weights else 0,
            "checkpoints_page": listed,
            "note": note,
            "created_by": created_by,
            "tags": tags,
            "sort_at": finished or created or modified,
        }

    def list(self) -> list[dict]:
        if not self.experiments.is_dir():
            return []
        job = self._project_job()
        with transaction(self.sessions) as session:
            tags = {name: _clean_tags(row.tags) for name, row in TagRepository(session).all(self.project_id).items()}
        items = []
        for child in self.experiments.iterdir():
            if not child.is_dir() or child.name.startswith("."):
                continue
            if child == self.state or self.state in child.parents:
                continue
            if not (child / "config.json").is_file() or not (child / "train.log").is_file():
                continue
            items.append(self._record(child, job, tags.get(child.name, [])))
        items.sort(key=lambda item: item["sort_at"], reverse=True)
        for item in items:
            item.pop("sort_at")
        return items

    def detail(self, name: str) -> dict:
        experiment = self.session_dir(name)
        with transaction(self.sessions) as session:
            row = TagRepository(session).get(self.project_id, experiment.name)
        record = self._record(experiment, self._project_job(), self._tags_record(row)["tags"])
        config = read_json(experiment / "config.json") or {}
        # Keeps the legacy response, which includes the internal "sort_at" key.
        record.update({
            "experiment_dir": str(experiment),
            "image_size": config.get("image_size"),
            "crop_size": config.get("crop_size"),
            "batch_size": config.get("batch_size"),
            "lc": config.get("lc", 2),
            "log_tail": tail_text(experiment / "train.log", 80),
        })
        return record
