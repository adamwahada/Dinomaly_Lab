"""Renaming a dataset or a checkpoint, and keeping every record of it true.

A dataset or checkpoint is named in many places: the run and evaluation records in the database, the training
sessions' files, the checkpoint detail files, the saved evaluations. A rename changes the folder or file and
rewrites all of those to the new name, so a run or an evaluation always shows the asset it really used, and nothing
points at an old name. Renaming a dataset also renames the training sessions that were named after it
(`<dataset>_v1`, `_v2`, ...) when the new session name is free. Logs are history and stay as they were written.

Administrators only (the route requires it). It takes the queue lock and is refused (nothing changes) while a run or
evaluation uses the asset. The files are changed first, each one written whole or not at all, and put back if
anything fails; the database rows change in the same transaction.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import update

from backend.app.db.engine import transaction
from backend.app.db.models import CheckpointArchive, DatasetImageEvent, DatasetTrash, EvaluationJob, SessionTag, TrainingJob
from backend.app.repositories.job_repository import JobRepository
from backend.app.services.asset_service import AssetService, _inside, single_name
from backend.app.services.checkpoint_service import _load_metadata, checkpoint_file
from backend.app.services.project_service import ProjectError, ProjectScope
from backend.app.services.references import FileChange, Renaming, apply_changes, json_files, plan_json_changes
from dataset_ops.layout import inside
from training.execution.evaluate import evaluations_dir
from training.execution.train import read_json

DATASET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CHECKPOINT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
JOB_PATH_COLUMNS = ("experiment_dir", "log_path", "progress_path", "checkpoint_copy", "checkpoint_saved")
NAME_COLUMNS = ("resolved_checkpoint_name", "checkpoint_name")   # requested_checkpoint_name is what was asked: history


def _clean(value: str, pattern: re.Pattern, what: str, longest: int) -> str:
    name = str(value or "").strip()
    if not pattern.match(name) or name.endswith("."):
        raise ProjectError(400, "INVALID_NAME", f"A {what} name uses letters, digits, '.', '_' and '-' (the first one a "
                                                f"letter or digit, up to {longest} characters).")
    return name


def _taken(folder: Path, name: str, own: str) -> bool:
    """Another entry of `folder` has this name (compared without regard to case)?"""
    return any(item.name.lower() == name.lower() and item.name != own
               for item in folder.iterdir() if not item.name.startswith("."))


class RenameService:
    def __init__(self, assets: AssetService) -> None:
        self.assets = assets

    @staticmethod
    def _renaming(scope: ProjectScope, components=(), names=None) -> Renaming:
        return Renaming(components=list(components), names=dict(names or {}), data_root=str(scope.storage.data_root),
                        project_root=str(scope.storage.root))

    @staticmethod
    def _run(undo: list[Callable[[], None]]) -> None:
        for step in reversed(undo):
            try:
                step()
            except Exception:  # noqa: BLE001 - keep putting the rest back
                continue

    # -- database rows ---------------------------------------------------------------------------------

    @staticmethod
    def _rewrite_rows(session, scope: ProjectScope, renaming: Renaming) -> dict:
        """Run, evaluation and archive rows of the project, rewritten; the counts of what changed."""
        runs = evaluations = 0
        for job in session.query(TrainingJob).filter(TrainingJob.project_id == scope.id):
            changed = False
            config = renaming.value(job.config or {})
            if config != (job.config or {}):
                job.config, changed = config, True
            for column in JOB_PATH_COLUMNS:
                value = getattr(job, column)
                if isinstance(value, str) and renaming.path(value) != value:
                    setattr(job, column, renaming.path(value))
                    changed = True
            for column in NAME_COLUMNS:
                value = getattr(job, column)
                if isinstance(value, str) and value in renaming.names:
                    setattr(job, column, renaming.names[value])
                    changed = True
            runs += changed
        for job in session.query(EvaluationJob).filter(EvaluationJob.project_id == scope.id):
            changed = False
            for column in ("checkpoint", "dataset_path", "output_dir", "log_path"):
                value = getattr(job, column)
                if renaming.path(value) != value:
                    setattr(job, column, renaming.path(value))
                    changed = True
            if job.checkpoint_name in renaming.names:
                job.checkpoint_name, changed = renaming.names[job.checkpoint_name], True
            if job.metrics:
                metrics = renaming.value(job.metrics)
                if metrics != job.metrics:
                    job.metrics, changed = metrics, True
            evaluations += changed
        return {"runs": runs, "evaluations": evaluations}

    # -- a dataset -------------------------------------------------------------------------------------

    def _sessions_named_after(self, scope: ProjectScope, old: str, new: str, probe: Renaming) -> tuple[list, list]:
        """The training sessions `<old>_vN` that were trained on this dataset, and the new name of each; those whose
        new name is taken are returned apart."""
        experiments = scope.storage.experiments
        renames, kept = [], []
        if not experiments.is_dir():
            return renames, kept
        pattern = re.compile(rf"^{re.escape(old)}_v\d+$")
        for item in sorted(experiments.iterdir()):
            if not item.is_dir() or item.is_symlink() or not pattern.match(item.name):
                continue
            config = read_json(item / "config.json") if (item / "config.json").is_file() else None
            recorded = (config or {}).get("dataset_path")
            if not isinstance(recorded, str) or probe.path(recorded) == recorded:
                continue  # trained on another dataset that happens to share the name's start
            target = new + item.name[len(old):]
            (kept if _taken(experiments, target, item.name) else renames).append((item.name, target))
        return renames, kept

    def rename_dataset(self, scope: ProjectScope, name: str, new_name: str) -> dict:
        old = single_name(name)
        new = _clean(new_name, DATASET_NAME, "dataset", 64)
        if new == old:
            raise ProjectError(400, "SAME_NAME", "That is already the name of this dataset.")
        datasets, experiments = scope.storage.datasets, scope.storage.experiments
        checkpoints = scope.storage.checkpoints
        undo: list[Callable[[], None]] = []
        with self.assets.busy(scope.id, old, new), transaction(self.assets.sessions) as session:
            JobRepository(session).lock_queue()
            link = datasets / old
            if link.is_symlink():
                raise ProjectError(400, "INVALID_SOURCE", "A dataset that is a link cannot be renamed.")
            if not link.is_dir():
                raise ProjectError(404, "DATASET_NOT_FOUND", "That dataset does not exist.")
            folder = inside(link, datasets.resolve())
            self.assets._refuse_dataset_in_use(session, scope, folder, old)
            if _taken(datasets, new, old):
                raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {new}.")
            probe = self._renaming(scope, [("datasets", old, new)])
            sessions, kept = self._sessions_named_after(scope, old, new, probe)
            for session_name, _target in sessions:
                if any(_inside(job.experiment_dir, experiments / session_name) for job in self.assets._busy_trainings(session, scope.id)):
                    raise self.assets._in_use(f"Session {session_name}", "a training run")
            renaming = self._renaming(scope, [("datasets", old, new), *(("experiments", a, b) for a, b in sessions)])
            try:
                changes = plan_json_changes(json_files([(experiments, 2), (checkpoints, 3)]), renaming)
                changes += self._checkpoint_overrides(scope, renaming, changes)
                os.rename(folder, datasets / new)
                undo.append(lambda: os.rename(datasets / new, folder))
                for before, after in sessions:
                    os.rename(experiments / before, experiments / after)
                    undo.append(lambda before=before, after=after: os.rename(experiments / after, experiments / before))
                changes = self._after_session_renames(changes, experiments, sessions)
                apply_changes(changes, undo)
                counts = self._rewrite_rows(session, scope, renaming)
                for before, after in sessions:
                    session.execute(update(SessionTag).where(SessionTag.project_id == scope.id,
                                                              SessionTag.experiment_name == before)
                                    .values(experiment_name=after))
                for table in (DatasetTrash, DatasetImageEvent):  # the deleted box and the history follow the new name
                    session.execute(update(table).where(table.project_id == scope.id, table.dataset == old)
                                    .values(dataset=new))
                session.flush()
            except BaseException:
                self._run(undo)
                raise
        return {"renamed": old, "name": new, "files": len(changes), **counts,
                "sessions_renamed": [{"from": a, "to": b} for a, b in sessions],
                "sessions_kept": [{"name": a, "reason": f"{b} already exists"} for a, b in kept]}

    @staticmethod
    def _after_session_renames(changes: list[FileChange], experiments: Path, sessions: list[tuple[str, str]]) -> list[FileChange]:
        """Files inside a renamed session folder are now at the new path."""
        moved = {before: after for before, after in sessions}
        result = []
        for change in changes:
            try:
                relative = change.path.relative_to(experiments)
            except ValueError:
                result.append(change)
                continue
            if relative.parts and relative.parts[0] in moved:
                change = FileChange(experiments / moved[relative.parts[0]] / Path(*relative.parts[1:]), change.before, change.after)
            result.append(change)
        return result

    def _checkpoint_overrides(self, scope: ProjectScope, renaming: Renaming, planned: list[FileChange]) -> list[FileChange]:
        """A checkpoint that records its dataset only inside its .pth (older ones have no details file, or one without
        the dataset) gets the dataset's new path in its details file: the weights file is never rewritten, and the
        details file wins when read. A details file that is already going to be rewritten is changed in the same write."""
        added = []
        checkpoints = scope.storage.checkpoints
        if not checkpoints.is_dir():
            return added
        by_path = {change.path: change for change in planned}
        for path in sorted(checkpoints.glob("*.pth")):
            if path.name.startswith(".") or not path.is_file():
                continue
            sidecar_path = path.with_suffix(".json")
            sidecar = read_json(sidecar_path) if sidecar_path.is_file() else None
            sidecar = sidecar if isinstance(sidecar, dict) else {}
            if sidecar.get("dataset_path"):
                continue  # its details file is rewritten with the other files
            try:
                embedded = _load_metadata(path)
            except Exception:  # noqa: BLE001 - unreadable: nothing to carry over
                continue
            recorded = embedded.get("dataset_path") or (embedded.get("dataset") or {}).get("dataset_root")
            if not isinstance(recorded, str) or renaming.path(recorded) == recorded:
                continue
            pending = by_path.get(sidecar_path)
            if pending is not None:
                pending.after = _dump({**json.loads(pending.after), "dataset_path": renaming.path(recorded)})
            else:
                added.append(FileChange(sidecar_path, sidecar_path.read_bytes() if sidecar_path.is_file() else None,
                                        _dump({**sidecar, "dataset_path": renaming.path(recorded)})))
        return added

    # -- a checkpoint ------------------------------------------------------------------------------------

    def rename_checkpoint(self, scope: ProjectScope, name: str, new_name: str) -> dict:
        root = scope.storage.checkpoints.resolve()
        experiments = scope.storage.experiments
        stem_new = _clean(str(new_name or "").strip().removesuffix(".pth"), CHECKPOINT_NAME, "checkpoint", 80)
        undo: list[Callable[[], None]] = []
        with self.assets.busy(scope.id, "checkpoint:" + str(name), "checkpoint:" + stem_new + ".pth"), transaction(self.assets.sessions) as session:
            JobRepository(session).lock_queue()
            try:
                path = checkpoint_file(name, root)
            except (ValueError, FileNotFoundError):
                raise ProjectError(404, "CHECKPOINT_NOT_FOUND", "That checkpoint does not exist.") from None
            old_stem, new_file = path.stem, root / f"{stem_new}.pth"
            if stem_new == old_stem:
                raise ProjectError(400, "SAME_NAME", "That is already the name of this checkpoint.")
            for job in self.assets._busy_trainings(session, scope.id):
                names = {Path(str(value)).stem for value in (job.checkpoint_name, job.resolved_checkpoint_name,
                                                              job.requested_checkpoint_name, job.checkpoint_copy) if value}
                if old_stem in names or stem_new in names:
                    raise self.assets._in_use(f"Checkpoint {path.name}", "a training run")
            for job in self.assets._active_evaluations(session, scope.id):
                if job.checkpoint_name == path.name:
                    raise self.assets._in_use(f"Checkpoint {path.name}", "an evaluation")
            sidecar, evaluations = path.with_suffix(".json"), evaluations_dir(path, root)
            new_sidecar, new_evaluations = new_file.with_suffix(".json"), evaluations_dir(new_file, root)
            if any(item.name.lower() in {new_file.name.lower(), new_sidecar.name.lower()} and item.name != path.name
                   and item.name != sidecar.name for item in root.iterdir() if not item.name.startswith(".")) \
                    or (new_evaluations.exists() and new_evaluations != evaluations):
                raise ProjectError(409, "CHECKPOINT_EXISTS", f"This project already has a checkpoint named {stem_new}.")
            renaming = self._renaming(scope, [("checkpoints", path.name, new_file.name), ("checkpoints", sidecar.name, new_sidecar.name),
                                              ("evaluations", old_stem, stem_new)],
                                      names={old_stem: stem_new, path.name: new_file.name})
            try:
                changes = plan_json_changes(json_files([(experiments, 2), (root, 3)]), renaming)
                os.rename(path, new_file)
                undo.append(lambda: os.rename(new_file, path))
                if sidecar.is_file():
                    os.rename(sidecar, new_sidecar)
                    undo.append(lambda: os.rename(new_sidecar, sidecar))
                if evaluations.is_dir():
                    os.rename(evaluations, new_evaluations)
                    undo.append(lambda: os.rename(new_evaluations, evaluations))
                changes = [self._moved(change, root, path.name, new_file.name, sidecar.name, new_sidecar.name, old_stem, stem_new)
                           for change in changes]
                apply_changes(changes, undo)
                counts = self._rewrite_rows(session, scope, renaming)
                session.execute(update(CheckpointArchive).where(CheckpointArchive.project_id == scope.id,
                                                                 CheckpointArchive.name == path.name)
                                .values(name=new_file.name))
                session.flush()
            except BaseException:
                self._run(undo)
                raise
        return {"renamed": path.name, "name": new_file.name, "files": len(changes), **counts}

    @staticmethod
    def _moved(change: FileChange, root: Path, old_file: str, new_file: str, old_sidecar: str, new_sidecar: str,
               old_stem: str, new_stem: str) -> FileChange:
        """A file that moved with the checkpoint (its details file, the evaluations folder) is written at its new place."""
        try:
            relative = change.path.relative_to(root)
        except ValueError:
            return change
        parts = list(relative.parts)
        if parts == [old_sidecar]:
            parts = [new_sidecar]
        elif len(parts) > 2 and parts[0] == "evaluations" and parts[1] == old_stem:
            parts[1] = new_stem
        else:
            return change
        return FileChange(root.joinpath(*parts), change.before, change.after)


def _dump(payload: dict) -> str:
    return json.dumps(payload, indent=2) + "\n"
