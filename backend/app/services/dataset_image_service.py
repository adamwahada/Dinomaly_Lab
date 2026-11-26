"""Editing the images of a dataset: move an image to another group, delete it into the deleted box, restore it, wipe it.

A dataset keeps its images in three groups, `train/good`, `test/good` and `test/bad` (a multi-category dataset has them
inside each category). The masks of the defect images are in `ground_truth/bad`.

* **Move** puts an image in another group of the same dataset (the same category). A defect image (with a mask) that
  leaves `test/bad` leaves its mask behind in the deleted box, because a mask means nothing for a good image.
* **Delete** does not remove anything: the image and its mask go to the dataset's deleted box, a hidden
  `.trash/<id>/` folder inside the dataset (hidden, so training, evaluation, merges and clones never see it).
* **Restore** puts them back where they were. **Wipe** (administrators) removes them from the server for good.

Every move, deletion, restore and wipe is written to `dataset_image_events` with who did it and between which groups,
and the box is listed by `dataset_trash`. Like every change to a dataset, these take the queue lock and are refused
while a run or evaluation uses the dataset.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.engine import transaction
from backend.app.db.models import DatasetImageEvent, DatasetTrash, User
from backend.app.repositories.job_repository import JobRepository
from backend.app.services.asset_service import AssetService, tree_stats
from backend.app.services.clone_service import CloneService
from backend.app.services.project_service import ProjectError, ProjectScope
from dataset_ops.image_groups import GROUPS, TRASH, group_directory, group_of, mask_folder, trash_count  # noqa: F401
from dataset_ops.layout import IMAGE_SUFFIXES, dataset_categories, dataset_is_ready, image_count
from dataset_ops.masks import mask_directory
from dataset_ops.previews import MAX_IMAGE_BYTES, webp_view

MAX_ITEMS = 5000


@dataclass
class Located:
    """An image of a dataset: where it is, in which category (None for a plain dataset) and group."""

    image: Path
    layout: Path          # the folder holding train/ and test/: the dataset, or one of its categories
    category: str | None
    group: str


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _group_name(value: object) -> str:
    group = str(value or "")
    if group not in GROUPS:
        raise ProjectError(400, "INVALID_GROUP", "Choose train/good, test/good or test/bad.")
    return group


class DatasetImageService:
    def __init__(self, assets: AssetService, cache_dir: Path | None = None) -> None:
        self.assets = assets
        self.sessions = assets.sessions
        self.cache_dir = cache_dir

    # -- finding things --------------------------------------------------------------------------------------

    @staticmethod
    def _dataset(scope: ProjectScope, name: str) -> Path:
        folder, datasets = CloneService._dataset(scope, name)
        if (datasets / folder.name).is_symlink() or (datasets / str(name)).is_symlink():
            raise ProjectError(400, "INVALID_SOURCE", "A dataset that is a link cannot be edited.")
        if not dataset_is_ready(folder):
            raise ProjectError(409, "DATASET_NOT_READY", "Only a dataset with train/good images can be edited.")
        return folder

    @staticmethod
    def _items(items: object) -> list[str]:
        if not isinstance(items, list) or not items:
            raise ProjectError(400, "NO_IMAGES", "Choose at least one image.")
        if len(items) > MAX_ITEMS:
            raise ProjectError(400, "TOO_MANY", f"Choose at most {MAX_ITEMS} images at a time.")
        unique: list[str] = []
        for item in items:
            text = str(item or "")
            if text and text not in unique:
                unique.append(text)
        if not unique:
            raise ProjectError(400, "NO_IMAGES", "Choose at least one image.")
        return unique

    @staticmethod
    def _locate(folder: Path, relative: str) -> Located:
        """The image named by `relative` (a path under the project's datasets folder), if it is a plain file in one
        of the three groups of `folder`."""
        parts = Path(relative).parts
        if Path(relative).is_absolute() or ".." in parts or len(parts) < 4 or parts[0] != folder.name \
                or any(part.startswith(".") for part in parts):
            raise ProjectError(400, "INVALID_IMAGE", "That is not an image of this dataset.")
        image = folder.joinpath(*parts[1:])
        try:
            image.parent.resolve().relative_to(folder.resolve())
        except (ValueError, OSError):
            raise ProjectError(400, "INVALID_IMAGE", "That is not an image of this dataset.") from None
        if image.is_symlink():
            raise ProjectError(400, "IS_A_LINK", "That image is a link, so it is not moved or deleted.")
        if not image.is_file() or image.suffix.lower() not in IMAGE_SUFFIXES:
            raise ProjectError(404, "IMAGE_NOT_FOUND", "That image does not exist any more.")
        category, inner = None, parts[1:]
        layout = folder
        categories = dataset_categories(folder)
        if categories:
            if inner[0] not in categories:
                raise ProjectError(400, "INVALID_IMAGE", "That is not an image of this dataset.")
            category, inner = inner[0], inner[1:]
            layout = folder / category
        group = group_of(inner[:-1]) if len(inner) == 3 else None
        if group is None:
            raise ProjectError(400, "INVALID_IMAGE", "Only images in train/good, test/good or test/bad can be changed.")
        return Located(image=image, layout=layout, category=category, group=group)

    @staticmethod
    def _mask_of(located: Located) -> Path | None:
        """The ground-truth mask of a defect image, if it has one."""
        if located.group != "test/bad":
            return None
        masks = mask_directory(located.layout)
        if masks is None:
            return None
        # Exactly this image's mask (its name, or its name + "_mask"), never a look-alike: a wrong guess would
        # delete the mask of another image.
        for suffix in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", "_mask.png", "_mask.jpg"):
            candidate = masks / f"{located.image.stem}{suffix}"
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
        return None

    @staticmethod
    def _keep_training_images(leaving: dict[Path, int], arriving: dict[Path, int]) -> None:
        for layout, count in leaving.items():
            left = image_count(layout / "train" / "good") - count + arriving.get(layout, 0)
            if left < 1:
                raise ProjectError(409, "NO_TRAINING_IMAGES", "That would leave train/good without any image. "
                                                              "A dataset needs training images.")

    # -- writing ---------------------------------------------------------------------------------------------

    def _event(self, session: Session, scope: ProjectScope, folder: Path, *, category, image: str, action: str,
               from_group, to_group, user_id: int, note: str | None = None, trash_id: str | None = None) -> None:
        session.add(DatasetImageEvent(project_id=scope.id, dataset=folder.name, category=category, image_name=image,
                                      action=action, from_group=from_group, to_group=to_group, mask_note=note,
                                      trash_id=trash_id, user_id=user_id))

    def _to_box(self, session: Session, scope: ProjectScope, folder: Path, located: Located, *, image: Path | None,
                mask: Path | None, user_id: int, undo: list) -> str:
        """Put an image and/or its mask in a new entry of the deleted box."""
        entry_id = secrets.token_hex(8)
        entry = folder / TRASH / entry_id
        entry.mkdir(parents=True)
        undo.append(lambda: shutil.rmtree(entry, ignore_errors=True))
        size = 0
        meta = {"id": entry_id, "dataset": folder.name, "category": located.category, "group": located.group,
                "image": located.image.name, "mask": mask.name if mask else None,
                "kind": "image" if image else "mask", "trashed_at": _now().isoformat(), "trashed_by": user_id}
        for kind, path in (("image", image), ("mask", mask)):
            if path is None:
                continue
            (entry / kind).mkdir()
            size += path.stat().st_size
            target = entry / kind / path.name
            os.rename(path, target)
            undo.append(lambda target=target, path=path: os.rename(target, path))
        (entry / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        session.add(DatasetTrash(id=entry_id, project_id=scope.id, dataset=folder.name, category=located.category,
                                 kind="image" if image else "mask", image_name=located.image.name,
                                 from_group=located.group, mask_name=mask.name if mask else None, bytes=size,
                                 trashed_by=user_id, trashed_at=datetime.now(timezone.utc)))
        return entry_id

    @staticmethod
    def _touch(folder: Path) -> None:
        os.utime(folder)  # the dataset changed: other open browsers see it, and the list's "modified" moves

    def _run(self, scope: ProjectScope, folder: Path, work) -> dict:
        undo: list = []
        with self.assets.busy(scope.id, folder.name), transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            self.assets._refuse_dataset_in_use(session, scope, folder, folder.name)
            try:
                result = work(session, undo)
                session.flush()
            except BaseException:
                for step in reversed(undo):
                    try:
                        step()
                    except OSError:
                        pass
                raise
        self._touch(folder)
        return result

    # -- move and delete ---------------------------------------------------------------------------------------

    def move(self, scope: ProjectScope, dataset: str, items: object, to: object, user_id: int) -> dict:
        target = _group_name(to)
        names = self._items(items)
        folder = self._dataset(scope, dataset)

        def work(session: Session, undo: list) -> dict:
            plan: list[tuple[str, Located, Path, Path | None]] = []
            skipped: list[dict] = []
            planned: set[Path] = set()
            leaving: dict[Path, int] = {}
            arriving: dict[Path, int] = {}
            for relative in names:
                try:
                    located = self._locate(folder, relative)
                except ProjectError as error:
                    skipped.append({"relative": relative, "reason": error.message})
                    continue
                if located.group == target:
                    skipped.append({"relative": relative, "reason": f"It is already in {target}."})
                    continue
                destination = group_directory(located.layout, target) / located.image.name
                if destination.exists() or destination in planned:
                    skipped.append({"relative": relative, "reason": f"{target} already has a file named {located.image.name}."})
                    continue
                planned.add(destination)
                if located.group == "train/good":
                    leaving[located.layout] = leaving.get(located.layout, 0) + 1
                if target == "train/good":
                    arriving[located.layout] = arriving.get(located.layout, 0) + 1
                plan.append((relative, located, destination, self._mask_of(located)))
            self._keep_training_images(leaving, arriving)
            moved = []
            for relative, located, destination, mask in plan:
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.rename(located.image, destination)
                undo.append(lambda destination=destination, source=located.image: os.rename(destination, source))
                note, state = None, "none"
                if mask is not None and target != "test/bad":  # a mask means nothing for a good image
                    box = self._to_box(session, scope, folder, located, image=None, mask=mask, user_id=user_id, undo=undo)
                    note, state = f"mask moved to the deleted box ({box})", "removed"
                elif mask is not None:
                    state = "kept"
                self._event(session, scope, folder, category=located.category, image=located.image.name, action="moved",
                            from_group=located.group, to_group=target, user_id=user_id, note=note)
                moved.append({"relative": relative, "name": located.image.name, "from": located.group, "to": target,
                              "category": located.category, "mask": state,
                              "new_relative": str(destination.relative_to(folder.parent))})
            return {"moved": moved, "skipped": skipped}

        return self._run(scope, folder, work)

    def delete(self, scope: ProjectScope, dataset: str, items: object, user_id: int) -> dict:
        names = self._items(items)
        folder = self._dataset(scope, dataset)

        def work(session: Session, undo: list) -> dict:
            plan: list[tuple[str, Located, Path | None]] = []
            skipped: list[dict] = []
            leaving: dict[Path, int] = {}
            for relative in names:
                try:
                    located = self._locate(folder, relative)
                except ProjectError as error:
                    skipped.append({"relative": relative, "reason": error.message})
                    continue
                if located.group == "train/good":
                    leaving[located.layout] = leaving.get(located.layout, 0) + 1
                plan.append((relative, located, self._mask_of(located)))
            self._keep_training_images(leaving, {})
            trashed = []
            for relative, located, mask in plan:
                box = self._to_box(session, scope, folder, located, image=located.image, mask=mask, user_id=user_id,
                                   undo=undo)
                self._event(session, scope, folder, category=located.category, image=located.image.name,
                            action="deleted", from_group=located.group, to_group=None, user_id=user_id,
                            note="mask deleted with it" if mask else None, trash_id=box)
                trashed.append({"relative": relative, "name": located.image.name, "trash_id": box,
                                "from": located.group, "category": located.category, "mask": mask is not None})
            return {"trashed": trashed, "skipped": skipped}

        return self._run(scope, folder, work)

    # -- the deleted box -----------------------------------------------------------------------------------------

    def _entries(self, session: Session, scope: ProjectScope, folder: Path, ids: object, everything: bool) -> list[DatasetTrash]:
        query = select(DatasetTrash).where(DatasetTrash.project_id == scope.id, DatasetTrash.dataset == folder.name,
                                           DatasetTrash.state == "in_box").order_by(DatasetTrash.trashed_at, DatasetTrash.id)
        if not everything:
            if not isinstance(ids, list) or not ids:
                raise ProjectError(400, "NO_ENTRIES", "Choose what to restore or wipe.")
            query = query.where(DatasetTrash.id.in_([str(item) for item in ids]))
        return list(session.scalars(query))

    def trash(self, scope: ProjectScope, dataset: str) -> dict:
        folder, _ = CloneService._dataset(scope, dataset)
        with transaction(self.sessions) as session:
            rows = session.execute(
                select(DatasetTrash, User.name).outerjoin(User, User.id == DatasetTrash.trashed_by)
                .where(DatasetTrash.project_id == scope.id, DatasetTrash.dataset == folder.name,
                       DatasetTrash.state == "in_box").order_by(DatasetTrash.trashed_at.desc(), DatasetTrash.id)).all()
            base = f"/api/projects/{scope.id}/datasets/{folder.name}/trash"
            entries = [{"id": row.id, "name": row.image_name, "category": row.category, "from": row.from_group,
                        "kind": row.kind, "has_mask": bool(row.mask_name) or row.kind == "mask",
                        "trashed_by": who or "unknown", "trashed_at": row.trashed_at.isoformat(), "bytes": row.bytes,
                        "preview": f"{base}/{row.id}/image"} for row, who in rows]
        return {"dataset": folder.name, "entries": entries, "total_bytes": sum(item["bytes"] for item in entries)}

    def trash_preview(self, scope: ProjectScope, dataset: str, entry_id: str) -> bytes:
        folder, _ = CloneService._dataset(scope, dataset)
        with transaction(self.sessions) as session:
            row = session.get(DatasetTrash, str(entry_id))
            if row is None or row.project_id != scope.id or row.dataset != folder.name or row.state != "in_box":
                raise ProjectError(404, "ENTRY_NOT_FOUND", "That entry is not in the deleted box.")
            kind, name = ("image", row.image_name) if row.kind == "image" else ("mask", row.mask_name or row.image_name)
        path = folder / TRASH / str(entry_id) / kind / name
        if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES or self.cache_dir is None:
            raise ProjectError(404, "ENTRY_NOT_FOUND", "That file is no longer in the deleted box.")
        return webp_view(path, self.cache_dir)

    def restore(self, scope: ProjectScope, dataset: str, ids: object, everything: bool, user_id: int) -> dict:
        folder = self._dataset(scope, dataset)
        emptied: list[Path] = []

        def work(session: Session, undo: list) -> dict:
            restored, skipped = [], []
            for row in self._entries(session, scope, folder, ids, everything):
                reason = self._restore_one(session, scope, folder, row, user_id, undo)
                if reason:
                    skipped.append({"id": row.id, "name": row.image_name, "reason": reason})
                else:
                    restored.append(row.id)
                    emptied.append(folder / TRASH / row.id)
            return {"restored": restored, "skipped": skipped}

        result = self._run(scope, folder, work)
        for entry in emptied:  # only the empty folders and meta.json are left; removed once the records are saved
            shutil.rmtree(entry, ignore_errors=True)
        try:
            (folder / TRASH).rmdir()
        except OSError:
            pass
        return result

    def _restore_one(self, session: Session, scope: ProjectScope, folder: Path, row: DatasetTrash, user_id: int,
                     undo: list) -> str | None:
        entry = folder / TRASH / row.id
        layout = folder / row.category if row.category else folder
        if not entry.is_dir():
            return "Its files are no longer in the box."
        if row.category and row.category not in dataset_categories(folder):
            return f"The category {row.category} no longer exists."
        moves: list[tuple[Path, Path]] = []
        if row.kind == "image":
            destination = group_directory(layout, row.from_group) / row.image_name
            if destination.exists():
                return f"{row.from_group} already has a file named {row.image_name}."
            moves.append((entry / "image" / row.image_name, destination))
        if row.mask_name:
            image_in_place = group_directory(layout, "test/bad") / row.image_name
            if row.kind == "mask" and not image_in_place.is_file():
                return "Its image is no longer in test/bad, so the mask has nowhere to go."
            mask = mask_folder(layout) / row.mask_name
            if mask.exists():
                return f"A mask named {row.mask_name} already exists."
            moves.append((entry / "mask" / row.mask_name, mask))
        if any(not source.is_file() for source, _ in moves):
            return "Its files are no longer in the box."
        for source, destination in moves:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source, destination)
            undo.append(lambda source=source, destination=destination: os.rename(destination, source))
        row.state, row.resolved_by, row.resolved_at = "restored", user_id, func.now()
        self._event(session, scope, folder, category=row.category, image=row.image_name, action="restored",
                    from_group=None, to_group=row.from_group if row.kind == "image" else "test/bad", user_id=user_id,
                    note="mask restored" if row.mask_name else None, trash_id=row.id)
        return None

    def purge(self, scope: ProjectScope, dataset: str, ids: object, everything: bool, user_id: int) -> dict:
        """Remove entries of the deleted box from the server for good. Cannot be undone."""
        folder, _ = CloneService._dataset(scope, dataset)
        files = size = count = 0
        with self.assets.busy(scope.id, folder.name), transaction(self.sessions) as session:
            JobRepository(session).lock_queue()
            self.assets._refuse_dataset_in_use(session, scope, folder, folder.name)
            for row in self._entries(session, scope, folder, ids, everything):
                entry = folder / TRASH / row.id
                if entry.is_dir():
                    entry_files, entry_bytes = tree_stats(entry)
                    files += entry_files
                    size += entry_bytes
                    shutil.rmtree(entry)
                row.state, row.resolved_by, row.resolved_at = "wiped", user_id, func.now()
                self._event(session, scope, folder, category=row.category, image=row.image_name, action="purged",
                            from_group=row.from_group, to_group=None, user_id=user_id, trash_id=row.id,
                            note="wiped from the server")
                count += 1
        box = folder / TRASH
        try:
            box.rmdir()  # gone with its last entry
        except OSError:
            pass
        self._touch(folder)
        return {"purged": count, "files": files, "bytes": size}

    # -- history ---------------------------------------------------------------------------------------------------

    def history(self, scope: ProjectScope, dataset: str, limit: int = 100, offset: int = 0) -> dict:
        folder, _ = CloneService._dataset(scope, dataset)
        limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
        where = (DatasetImageEvent.project_id == scope.id, DatasetImageEvent.dataset == folder.name)
        with transaction(self.sessions) as session:
            total = session.scalar(select(func.count()).select_from(DatasetImageEvent).where(*where)) or 0
            rows = session.execute(
                select(DatasetImageEvent, User.name).outerjoin(User, User.id == DatasetImageEvent.user_id)
                .where(*where).order_by(DatasetImageEvent.created_at.desc(), DatasetImageEvent.id.desc())
                .limit(limit).offset(offset)).all()
            events = [{"id": event.id, "action": event.action, "image": event.image_name, "category": event.category,
                       "from": event.from_group, "to": event.to_group, "mask_note": event.mask_note,
                       "user": who or "unknown", "at": event.created_at.isoformat()} for event, who in rows]
        return {"dataset": folder.name, "total": total, "events": events}
