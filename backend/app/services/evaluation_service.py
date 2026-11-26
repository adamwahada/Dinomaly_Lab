"""Evaluation job lifecycle: start, status, stop.

Evaluations share the GPU with training and use the same queue lock. One may run while a training runs, but only when
its measured memory need plus a safety margin fits in what the GPU has free (GpuService.evaluation_readiness); a
waiting training starts only after a running evaluation ends. One evaluation at a time.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import EvaluationJob
from backend.app.repositories.job_repository import ACTIVE_STATUSES, JobRepository, now
from backend.app.services.asset_service import tree_stats
from backend.app.services.checkpoint_service import EVALUATION_RUN, _load_metadata, checkpoint_file
from backend.app.services.gpu_service import YOLO_EVALUATION_MIB, estimate_evaluation_mib
from backend.app.services.project_service import ProjectError, ProjectScope
from backend.app.services.queue_service import QueueService, iso, project_summary, tail_text
from backend.app.services.worker_launcher import kill_process_tree, wait_until
from backend.app.services.yolo_models import YoloModels
from dataset_ops.clone import detect_color_mode
from dataset_ops.layout import inside
from dataset_ops.postprocess import PostProcess
from dataset_ops.layout import dataset_categories
from dinomaly_core.runner import dataset_layout_root, resolve_dataset_root
from training.execution.evaluate import create_evaluation, evaluations_dir


VISUALIZATION_MODES = ("heatmap", "boxes")


class EvaluationConflict(RuntimeError):
    """The GPU is busy or another evaluation is running (HTTP 409)."""


def evaluation_record(job: EvaluationJob) -> dict:
    return {
        "status": job.status,
        "kind": job.kind,
        "pid": job.pid,
        "checkpoint": job.checkpoint,
        "checkpoint_name": job.checkpoint_name,
        "dataset_path": job.dataset_path,
        "output_dir": job.output_dir,
        "log_path": job.log_path,
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "error": job.error,
        "metrics": job.metrics,
        "project": project_summary(job.project),
    }


class EvaluationService:
    def __init__(self, sessions: sessionmaker[Session], queue: QueueService) -> None:
        self.sessions = sessions
        self.queue = queue

    def _refresh(self, repository: JobRepository) -> EvaluationJob | None:
        job = repository.current_evaluation()
        reason = None
        if job is not None:
            reason = self.queue.launcher.dead_reason(job, "The evaluation process stopped before it finished.")
        if reason:
            job.status = "failed"
            job.error = job.error or reason
            job.finished_at = job.finished_at or now()
            repository.session.flush()
        return job

    @staticmethod
    def _with_log(job: EvaluationJob | None) -> dict | None:
        if job is None:
            return None
        record = evaluation_record(job)
        record["log_tail"] = tail_text(Path(job.log_path), 120)
        return record

    def current(self) -> dict | None:
        with transaction(self.sessions) as session:
            return self._with_log(self._refresh(JobRepository(session)))

    def start(self, payload: dict, scope: ProjectScope) -> dict:
        """Evaluate one of the project's checkpoints on one of the project's datasets."""
        checkpoints = scope.storage.checkpoints.resolve()
        checkpoint = checkpoint_file(str(payload.get("checkpoint", "")), checkpoints)
        post = PostProcess.from_dict(payload.get("postprocess"))  # raises ValueError (400) when it is not valid
        if post is not None and post.zones:
            post = self._with_yolo_model(post, scope)
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            readiness = self._readiness(repository, checkpoint, zones=bool(post and post.zones))
            if not readiness["ready"]:
                raise EvaluationConflict(readiness["reason"])
            try:
                dataset = inside(Path(str(payload.get("dataset_path", ""))), scope.storage.datasets.resolve())
            except ValueError:
                raise ValueError("Choose a dataset of this project.") from None
            try:
                dataset = resolve_dataset_root(dataset)
            except FileNotFoundError as error:
                raise ValueError("Choose a dataset that already has train/good, test/good, and test/bad.") from error
            if post is not None and detect_color_mode(dataset):
                raise ValueError("Post-processing works on plain RGB images; this dataset's images are converted "
                                 f"({detect_color_mode(dataset).upper()}).")
            output_dir = create_evaluation(checkpoint, dataset, checkpoints, command="dashboard",
                                           extra={"project": scope.provenance(),
                                                  **({"postprocess": post.as_dict()} if post else {})})
            job = repository.add_evaluation(EvaluationJob(
                project_id=scope.id, status="starting", checkpoint=str(checkpoint), checkpoint_name=checkpoint.name,
                dataset_path=str(dataset), output_dir=str(output_dir), log_path=str(output_dir / "test.log"),
                started_at=now(),
            ))
            pid = self.queue.launcher.start("evaluation_worker", job.id, output_dir / "test.log", storage=scope.storage)
            if pid is not None:  # started here; with the runner service it stays `starting` until claimed
                job.pid = pid
                job.status = "running"
            session.flush()
            return self._with_log(job)

    @staticmethod
    def _valid_threshold(value, category: str | None = None) -> float:
        what = f"The threshold of {category}" if category else "The threshold"
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{what} must be a number (or empty for the best one).") from None
        if not number > 0 or number == float("inf"):
            raise ValueError(f"{what} must be a positive number (or empty for the best one).")
        return number

    def start_visualization(self, payload: dict, scope: ProjectScope) -> dict:
        """Render a checkpoint's test images on one of the project's datasets, as heatmaps or red boxes. It takes the
        evaluation's place on the GPU (one at a time, the same room check) and is run by the same worker slot."""
        checkpoints = scope.storage.checkpoints.resolve()
        checkpoint = checkpoint_file(str(payload.get("checkpoint", "")), checkpoints)
        mode = str(payload.get("mode") or "")
        if mode not in VISUALIZATION_MODES:
            raise ValueError("Choose what to draw: the heatmap or the red bounding boxes.")
        post = PostProcess.from_dict(payload.get("postprocess"))  # the evaluation's options; raises ValueError (400) when not valid
        if post is not None and post.zones:
            post = self._with_yolo_model(post, scope)
        threshold = payload.get("threshold")
        if threshold in (None, ""):
            threshold = None
        else:
            try:
                threshold = float(threshold)
            except (TypeError, ValueError):
                raise ValueError("The threshold must be a number (or empty for the best one).") from None
            threshold = self._valid_threshold(threshold)
        per_category = payload.get("thresholds")
        if per_category in (None, "", {}):
            per_category = None
        elif not isinstance(per_category, dict):
            raise ValueError("The thresholds per category must be a list of category and number.")
        else:
            per_category = {str(name): self._valid_threshold(value, name) for name, value in per_category.items()
                            if value not in (None, "")}
        limit = payload.get("limit")
        if limit in (None, ""):
            limit = None
        else:
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                raise ValueError("The number of images must be a whole number (or empty for all).") from None
            if limit < 1:
                raise ValueError("The number of images must be at least 1 (or empty for all).")
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            readiness = self._readiness(repository, checkpoint, zones=bool(post and post.zones))
            if not readiness["ready"]:
                raise EvaluationConflict(readiness["reason"])
            try:
                dataset = inside(Path(str(payload.get("dataset_path", ""))), scope.storage.datasets.resolve())
            except ValueError:
                raise ValueError("Choose a dataset of this project.") from None
            try:
                dataset = resolve_dataset_root(dataset)
            except FileNotFoundError as error:
                raise ValueError("Choose a dataset that already has train/good, test/good, and test/bad.") from error
            if post is not None and detect_color_mode(dataset):
                raise ValueError("Post-processing works on plain RGB images; this dataset's images are converted "
                                 f"({detect_color_mode(dataset).upper()}).")
            categories = dataset_categories(dataset_layout_root(dataset))
            unknown = sorted(set(per_category or {}) - set(categories))
            if unknown:
                raise ValueError(f"{', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not "
                                 + ("a category of this dataset." if categories else "usable: this dataset has no categories."))
            output_dir = create_evaluation(checkpoint, dataset, checkpoints, command="dashboard", prefix="visualization",
                                           extra={"project": scope.provenance(),
                                                  "visualize": {"mode": mode, "threshold": threshold, "limit": limit,
                                                                "thresholds": per_category or None},
                                                  **({"postprocess": post.as_dict()} if post else {})})
            job = repository.add_evaluation(EvaluationJob(
                project_id=scope.id, status="starting", kind="visualization", checkpoint=str(checkpoint),
                checkpoint_name=checkpoint.name, dataset_path=str(dataset), output_dir=str(output_dir),
                log_path=str(output_dir / "test.log"), started_at=now(),
            ))
            pid = self.queue.launcher.start("evaluation_worker", job.id, output_dir / "test.log", storage=scope.storage)
            if pid is not None:
                job.pid = pid
                job.status = "running"
            session.flush()
            return self._with_log(job)

    @staticmethod
    def _with_yolo_model(post: PostProcess, scope: ProjectScope) -> PostProcess:
        """The chosen YOLO model must be one of this project's, and its classes known: the options carry its file and
        the classes it detects, and the kept ones are checked against them."""
        path, classes = YoloModels(scope.storage.yolo_models).resolve(post.zones.model)
        by_lower = {name.lower(): name for name in classes}
        if post.zones.classes is not None:
            unknown = [name for name in post.zones.classes if name.lower() not in by_lower]
            if unknown:
                raise ValueError(f"{post.zones.model} has no class {', '.join(unknown)}; it detects {', '.join(classes)}.")
            post = replace(post, zones=replace(post.zones, classes=tuple(by_lower[name.lower()] for name in post.zones.classes)))
        return post.with_model(path, classes)

    def need_mib(self, checkpoint: Path, zones: bool = False) -> int:
        """What evaluating this checkpoint takes on the GPU (its backbone and crop size, measured), plus the YOLO model
        that finds the zones when post-processing uses one."""
        try:
            metadata = _load_metadata(checkpoint)
        except Exception:  # noqa: BLE001 - unreadable metadata: assume the largest model
            metadata = {}
        return estimate_evaluation_mib(metadata.get("backbone"), metadata.get("crop_size")) + (YOLO_EVALUATION_MIB if zones else 0)

    def _readiness(self, repository: JobRepository, checkpoint: Path, zones: bool = False) -> dict:
        current = self._refresh(repository)
        if current is not None and current.status in ACTIVE_STATUSES:
            return {"ready": False, "reason": "An evaluation or visualization is already running. Wait for it to finish."}
        training = self.queue._refresh(repository)
        started = training.started_at.timestamp() if training is not None and training.status in ACTIVE_STATUSES \
            and training.started_at else None
        return self.queue.gpu.evaluation_readiness(self.need_mib(checkpoint, zones),
                                                   active_jobs=self.queue.active_job_list(repository),
                                                   training_started_at=started)

    def readiness(self, scope: ProjectScope, checkpoint_name: str, zones: bool = False) -> dict:
        """For the page: may this checkpoint be evaluated now, and if not, why."""
        checkpoint = checkpoint_file(str(checkpoint_name or ""), scope.storage.checkpoints.resolve())
        with transaction(self.sessions) as session:
            return self._readiness(JobRepository(session), checkpoint, zones)

    @staticmethod
    def yolo_models(scope: ProjectScope) -> list[dict]:
        """The project's YOLO zone detectors, for the post-processing choice."""
        return YoloModels(scope.storage.yolo_models).listing()

    def delete_run(self, scope: ProjectScope, checkpoint_name: str, run: str) -> dict:
        """Remove a saved evaluation of a checkpoint (`evaluations/<checkpoint>/evaluation_vN`); refused while one is writing it."""
        root = scope.storage.checkpoints.resolve()
        try:
            checkpoint = checkpoint_file(str(checkpoint_name or ""), root)
        except (ValueError, FileNotFoundError):
            raise ProjectError(404, "CHECKPOINT_NOT_FOUND", "That checkpoint does not exist.") from None
        missing = ProjectError(404, "EVALUATION_NOT_FOUND", "That evaluation does not exist (it may still be running).")
        if not EVALUATION_RUN.match(str(run or "")):
            raise missing
        folder = inside(evaluations_dir(checkpoint, root) / run, root)
        if folder.is_symlink() or not (folder / "metrics.json").is_file():
            raise missing
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            if any(Path(job.output_dir).resolve() == folder.resolve() for job in repository.active_evaluations()):
                raise ProjectError(409, "IN_USE", f"{run} is still being made. Stop it first.")
            files, size = tree_stats(folder)
            shutil.rmtree(folder)
        return {"deleted": run, "files": files, "bytes": size}

    def stop(self) -> dict:
        if self.queue.launcher.external:
            return self._stop_handed_over()
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.current_evaluation()
            if job is None or job.status not in ACTIVE_STATUSES:
                raise ValueError("No evaluation is running.")
            job.status = "stopping"
            session.flush()
            kill_process_tree(job.pid)
            job.status = "stopped"
            job.finished_at = now()
            job.error = "Stopped from the checkpoints page."
            session.flush()
            return self._with_log(job)

    def _stop_handed_over(self) -> dict:
        """Ask the runner to end the evaluation, wait for it, and record it stopped."""
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.current_evaluation()
            if job is None or job.status not in ACTIVE_STATUSES or job.status == "stopping":
                raise ValueError("No evaluation is running.")
            job.status, job.error, job_id = "stopping", "Stopped from the checkpoints page.", job.id

        def ended() -> bool:
            with transaction(self.sessions) as session:
                current = JobRepository(session).get_evaluation(job_id)
                return current is None or current.status != "stopping" or self.queue.launcher.silent(current) \
                    or current.runner_id is None

        wait_until(ended, self.queue.settings.workers.stop_wait_seconds)
        with transaction(self.sessions) as session:
            repository = JobRepository(session)
            repository.lock_queue()
            job = repository.get_evaluation(job_id)
            if job is not None and job.status == "stopping":
                job.status, job.finished_at = "stopped", job.finished_at or now()
            session.flush()
            return self._with_log(job)

    def training_active(self) -> bool:
        record = self.queue.current_job()
        return bool(record and record.get("status") in ACTIVE_STATUSES)
