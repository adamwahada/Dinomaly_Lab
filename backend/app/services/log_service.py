"""The log of a training run or an evaluation, read from the project's folder.

A run's record keeps the path of its log. Older records were written by the previous layout (`/app/experiments/...`),
so a log that is not at its recorded place is looked for in the project's own experiments folder under the same
session name. Whatever the record says, only a file inside the project's folder is ever read.
"""

from __future__ import annotations

import time
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.repositories.job_repository import JobRepository
from backend.app.services.project_service import ProjectError, ProjectScope

TAIL_BYTES = 256 * 1024  # what the dialog shows; the whole file can be downloaded


def _inside(path: Path, root: Path) -> Path | None:
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return resolved if resolved.is_file() else None


class LogService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def run_log(self, scope: ProjectScope, job_id: str) -> Path:
        with transaction(self.sessions) as session:
            job = JobRepository(session).get(str(job_id))
            if job is None or job.project_id != scope.id:
                raise ProjectError(404, "RUN_NOT_FOUND", "That run does not exist.")
            recorded, experiment = job.log_path, job.experiment_dir
        storage = scope.storage
        candidates = []
        if recorded:
            candidates.append(Path(recorded))
        for folder in (experiment, str(Path(recorded).parent) if recorded else None):
            if folder:  # the same session in this project's experiments folder (records of the older layout)
                candidates.append(storage.experiments / Path(folder).name / (Path(recorded).name if recorded else "train.log"))
        return self._first(candidates, storage.root, "This run has no log on the server.")

    def evaluation_log(self, scope: ProjectScope, evaluation_id: int) -> Path:
        with transaction(self.sessions) as session:
            job = JobRepository(session).get_evaluation(int(evaluation_id))
            if job is None or job.project_id != scope.id:
                raise ProjectError(404, "EVALUATION_NOT_FOUND", "That evaluation does not exist.")
            recorded = job.log_path
        storage = scope.storage
        candidates = [Path(recorded)] if recorded else []
        if recorded and "evaluations" in Path(recorded).parts:  # older layout: same place under this project's checkpoints
            parts = Path(recorded).parts
            candidates.append(storage.checkpoints.joinpath(*parts[parts.index("evaluations"):]))
        return self._first(candidates, storage.root, "This evaluation has no log on the server.")

    @staticmethod
    def _first(candidates: list[Path], root: Path, missing: str) -> Path:
        for candidate in candidates:
            found = _inside(candidate, root)
            if found is not None:
                return found
        raise ProjectError(404, "LOG_NOT_FOUND", missing)

    @staticmethod
    def tail(path: Path, limit: int = TAIL_BYTES) -> dict:
        """The end of a log as text, cut at a line start when it does not fit."""
        stat = path.stat()
        with path.open("rb") as handle:
            if stat.st_size > limit:
                handle.seek(stat.st_size - limit)
            data = handle.read(limit)
        truncated = stat.st_size > limit
        text = data.decode("utf-8", errors="replace")
        if truncated and "\n" in text:
            text = text[text.index("\n") + 1:]
        return {"text": text, "size": stat.st_size, "truncated": truncated,
                "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime))}
