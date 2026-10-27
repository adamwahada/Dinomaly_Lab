"""Dataset uploads: a zip, loose images, or a folder of images, checked before anything is kept.

Nothing in an upload is trusted. Each request carries one file; the file is written
to a hidden staging folder inside the project's datasets folder (the same disk, so the
last step is one rename) and checked as it arrives:

- the dataset name and every path inside it are plain, relative and short (no `..`,
  absolute paths, hidden files, control characters); macOS/Windows junk files are dropped;
- only images (JPEG, PNG, BMP, TIFF, WebP) and bounding-box `.json` files are accepted,
  and each image must actually decode as the format its extension claims, within a
  pixel limit; each `.json` must parse;
- zip files are inspected before and while they are extracted: encrypted archives, links
  and special entries, nested archives, other file types, unreasonable compression ratios
  and sizes that differ from the header are all refused; extraction never leaves the
  staging folder and never overwrites;
- limits on file count, bytes per file and in total, and on free disk space left.

Only when every file passed does `finish` rename the staging folder to the dataset's
name (refusing an existing one). Files are stored exactly as sent, with their folders.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
import zipfile
import zlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from starlette.concurrency import run_in_threadpool

from backend.app.services.project_service import ProjectError
from backend.app.storage import ProjectStorage
from dataset_ops.layout import (
    BAD_NAMES, GOOD_NAMES, dataset_state, image_count, inside, list_ready_datasets, named_child,
)

IMAGE_FORMATS = {
    ".jpg": {"JPEG", "MPO"}, ".jpeg": {"JPEG", "MPO"}, ".png": {"PNG"}, ".bmp": {"BMP"},
    ".tif": {"TIFF"}, ".tiff": {"TIFF"}, ".webp": {"WEBP"},
}
MANIFEST_SUFFIX = ".json"
ARCHIVE_SUFFIX = ".zip"

MAX_FILES = 20_000
MAX_TOTAL_BYTES = 4 << 30
MAX_IMAGE_BYTES = 40 << 20
MAX_JSON_BYTES = 2 << 20
MAX_PIXELS = 60_000_000
MAX_RATIO = 200          # uncompressed / compressed, for members above 1 MiB
MIN_FREE_BYTES = 6 << 30  # disk space that must remain after an upload
MAX_DEPTH = 8
MAX_PART = 120
MAX_PATH = 400
CHUNK = 1 << 20
STALE_SECONDS = 24 * 3600

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STAGING_RE = re.compile(r"^\.upload-[0-9a-f]{16}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{16}$")
DRIVE_RE = re.compile(r"^[A-Za-z]:")
IGNORED = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}


class UploadError(ValueError):
    """A refused upload (HTTP 400): a short message that says why."""


class NotAccepted(UploadError):
    """A file that is not an image, a box file or a zip."""

    def __init__(self, rel: str) -> None:
        super().__init__(f"{rel}: not an accepted format. Use images, .json box files or one .zip.")
        self.suffix = Path(rel).suffix.lower() or "(no extension)"


def check_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not NAME_RE.match(cleaned) or ".." in cleaned:
        raise UploadError("Dataset names use letters, digits, '.', '_' and '-' (up to 64 characters, starting with a letter or digit).")
    return cleaned


def clean_path(raw: str) -> str | None:
    """A safe relative path with '/' separators, or None for a folder entry or junk file to ignore."""
    text = str(raw or "").replace("\\", "/")
    if not text or len(text) > MAX_PATH or any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise UploadError("A file has an empty, too long or invalid name.")
    if text.startswith("/") or DRIVE_RE.match(text):
        raise UploadError(f"{text}: absolute paths are not allowed.")
    parts = text.split("/")
    if parts[-1] == "":
        return None  # a folder entry
    if any(part in IGNORED for part in parts):
        return None
    for part in parts:
        if part in ("", ".", ".."):
            raise UploadError(f"{text}: '..', '.' and empty path parts are not allowed.")
        if part.startswith("."):
            raise UploadError(f"{text}: hidden files and folders are not allowed.")
        if len(part) > MAX_PART:
            raise UploadError(f"{text}: a name in this path is too long.")
    if len(parts) > MAX_DEPTH:
        raise UploadError(f"{text}: folders are nested more than {MAX_DEPTH} levels deep.")
    return "/".join(parts)


def file_kind(rel: str) -> str:
    suffix = Path(rel).suffix.lower()
    if suffix in IMAGE_FORMATS:
        return "image"
    if suffix == MANIFEST_SUFFIX:
        return "manifest"
    if suffix == ARCHIVE_SUFFIX:
        return "archive"
    raise NotAccepted(rel)


def check_image(path: Path, rel: str) -> None:
    suffix = Path(rel).suffix.lower()
    try:
        with Image.open(path) as image:
            if image.format not in IMAGE_FORMATS[suffix]:
                raise UploadError(f"{rel}: the content is {image.format}, which does not match its '{suffix}' extension.")
            width, height = image.size
            if width < 1 or height < 1 or width * height > MAX_PIXELS:
                raise UploadError(f"{rel}: image dimensions {width}x{height} are not acceptable.")
            image.load()  # decodes every pixel: refuses truncated and corrupt files
    except UploadError:
        raise
    except Exception:  # noqa: BLE001 - anything PIL cannot read is not a usable image
        raise UploadError(f"{rel}: this is not a valid image file.") from None


def check_manifest(path: Path, rel: str) -> None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        raise UploadError(f"{rel}: this is not valid JSON.") from None
    if not isinstance(loaded, (dict, list)):
        raise UploadError(f"{rel}: a box file must hold a JSON object or list.")


@dataclass
class Session:
    token: str
    name: str
    user_id: int
    staging: Path
    files: int = 0
    bytes: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def data(self) -> Path:
        return self.staging / "data"

    def reserve(self, size: int, *, file: bool = False) -> None:
        with self.lock:
            if self.bytes + size > MAX_TOTAL_BYTES:
                raise ProjectError(413, "UPLOAD_TOO_LARGE", f"An upload is limited to {MAX_TOTAL_BYTES >> 30} GB in total.")
            if file and self.files + 1 > MAX_FILES:
                raise ProjectError(413, "UPLOAD_TOO_MANY_FILES", f"An upload is limited to {MAX_FILES} files.")
            self.bytes += size
            self.files += 1 if file else 0

    def release(self, size: int, *, file: bool = False) -> None:
        with self.lock:
            self.bytes = max(0, self.bytes - size)
            self.files = max(0, self.files - (1 if file else 0))


class UploadService:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    # -- sessions ------------------------------------------------------------------------

    @staticmethod
    def _staging(datasets: Path, token: str) -> Path:
        if not TOKEN_RE.match(str(token or "")):
            raise UploadError("Unknown upload.")
        return datasets / f".upload-{token}"

    def _session(self, storage: ProjectStorage, token: str, user_id: int) -> Session:
        staging = self._staging(storage.datasets, token)
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                # The server restarted in the middle of an upload: rebuild the session from its folder.
                try:
                    meta = json.loads((staging / "meta.json").read_text())
                    data = staging / "data"
                    files = [item for item in data.rglob("*") if item.is_file()]
                    session = Session(token, meta["name"], int(meta["user_id"]), staging, len(files),
                                      sum(item.stat().st_size for item in files))
                except (OSError, ValueError, KeyError):
                    raise UploadError("This upload has expired. Start it again.") from None
                self._sessions[token] = session
        if session.user_id != user_id or session.staging != staging:
            raise UploadError("Unknown upload.")
        return session

    def _sweep(self, datasets: Path) -> None:
        """Remove abandoned staging folders (older than a day)."""
        if not datasets.is_dir():
            return
        for item in datasets.iterdir():
            if not (STAGING_RE.match(item.name) and item.is_dir() and not item.is_symlink()):
                continue
            try:
                created = float(json.loads((item / "meta.json").read_text()).get("created", 0))
            except (OSError, ValueError):
                created = item.stat().st_mtime
            if time.time() - created > STALE_SECONDS:
                shutil.rmtree(item, ignore_errors=True)
                with self._lock:
                    self._sessions.pop(item.name.removeprefix(".upload-"), None)

    @staticmethod
    def _free_check(datasets: Path, incoming: int = 0) -> None:
        if shutil.disk_usage(datasets).free - incoming < MIN_FREE_BYTES:
            raise ProjectError(507, "NO_SPACE", "The server does not have enough free disk space for this upload.")

    # -- operations ------------------------------------------------------------------------

    def start(self, storage: ProjectStorage, name: str, user_id: int) -> str:
        name = check_name(name)
        datasets = storage.ensure().datasets
        if any(item.name.lower() == name.lower() for item in datasets.iterdir()):
            raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {name}.")
        self._free_check(datasets)
        self._sweep(datasets)
        token = secrets.token_hex(8)
        staging = self._staging(datasets, token)
        (staging / "data").mkdir(parents=True, mode=0o2775)
        staging.chmod(0o2775)
        (staging / "data").chmod(0o2775)
        (staging / "meta.json").write_text(json.dumps({"name": name, "user_id": user_id, "created": time.time()}))
        with self._lock:
            self._sessions[token] = Session(token, name, user_id, staging)
        return token

    async def add_file(self, storage: ProjectStorage, token: str, user_id: int, raw_path: str,
                       chunks: AsyncIterator[bytes], declared: int | None = None) -> dict:
        session = self._session(storage, token, user_id)
        rel = clean_path(raw_path)
        if rel is None:
            return {"skipped": True, "path": raw_path}
        kind = file_kind(rel)
        if kind == "archive" and "/" in rel:
            raise UploadError(f"{rel}: a zip must be uploaded on its own, not inside a folder.")
        limit = {"image": MAX_IMAGE_BYTES, "manifest": MAX_JSON_BYTES, "archive": MAX_TOTAL_BYTES}[kind]
        if declared is not None and declared > limit:
            raise ProjectError(413, "UPLOAD_TOO_LARGE", f"{rel} is larger than the {limit >> 20} MB allowed for this file type.")
        self._free_check(storage.datasets, declared or 0)
        if kind == "archive":
            target = session.staging / f"incoming-{secrets.token_hex(4)}.zip"
        else:
            target = inside(session.data / rel, session.data.resolve())
            if target.exists():
                raise UploadError(f"{rel}: this file was already uploaded.")
            target.parent.mkdir(parents=True, exist_ok=True)
        size = await self._receive(session, chunks, target, limit, count_file=kind != "archive")
        try:
            if kind == "image":
                await run_in_threadpool(check_image, target, rel)
            elif kind == "manifest":
                await run_in_threadpool(check_manifest, target, rel)
            else:
                return await run_in_threadpool(self._extract, session, target)
        except BaseException:
            if kind != "archive":
                target.unlink(missing_ok=True)
                session.release(size, file=True)
            raise
        finally:
            if kind == "archive":  # the zip itself is never kept, only what it holds
                target.unlink(missing_ok=True)
                session.release(size)
        target.chmod(0o664)
        return {"path": rel, "kind": kind, "bytes": size}

    @staticmethod
    async def _receive(session: Session, chunks: AsyncIterator[bytes], target: Path, limit: int, *, count_file: bool) -> int:
        written = 0
        reserved_file = False
        try:
            with open(target, "xb") as out:  # "x": never overwrites
                async for chunk in chunks:
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > limit:
                        raise ProjectError(413, "UPLOAD_TOO_LARGE", f"{target.name} is larger than the {limit >> 20} MB allowed for this file type.")
                    session.reserve(len(chunk), file=count_file and not reserved_file)
                    reserved_file = reserved_file or count_file
                    await run_in_threadpool(out.write, chunk)
        except BaseException:
            session.release(written, file=reserved_file)
            target.unlink(missing_ok=True)
            raise
        if written == 0:
            target.unlink(missing_ok=True)
            raise UploadError("The file is empty.")
        return written

    def _extract(self, session: Session, archive: Path) -> dict:
        """Check a zip's entries, then extract them (staying inside the staging folder, never overwriting)."""
        try:
            zf = zipfile.ZipFile(archive)
        except zipfile.BadZipFile:
            raise UploadError("The zip file is damaged or not a zip file.") from None
        plan: list[tuple[zipfile.ZipInfo, str, str]] = []
        problems: list[str] = []
        unaccepted: list[str] = []  # file types that are not images, counted instead of listed
        seen: set[str] = set()
        with zf:
            for info in zf.infolist():
                try:
                    rel = clean_path(info.filename)
                    if rel is None:
                        continue
                    if info.flag_bits & 0x1:
                        raise UploadError("Encrypted zip files are not accepted.")
                    # Only entries explicitly marked as links, devices, etc. are refused; some tools set no type bits.
                    if stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
                        raise UploadError(f"{rel}: links and special files are not allowed in a zip.")
                    kind = file_kind(rel)
                    if kind == "archive":
                        raise UploadError(f"{rel}: zip files inside a zip are not accepted.")
                    cap = MAX_IMAGE_BYTES if kind == "image" else MAX_JSON_BYTES
                    if info.file_size > cap:
                        raise UploadError(f"{rel}: larger than the {cap >> 20} MB allowed for this file type.")
                    if info.file_size > (1 << 20) and info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
                        raise UploadError(f"{rel}: its compression ratio is suspicious.")
                    if rel.lower() in seen:
                        raise UploadError(f"{rel}: appears twice in the zip.")
                    seen.add(rel.lower())
                    plan.append((info, rel, kind))
                except NotAccepted as error:
                    unaccepted.append(error.suffix)
                except UploadError as error:
                    problems.append(str(error))
                    if len(problems) >= 3:
                        break
            if unaccepted:
                kinds = sorted(set(unaccepted))
                shown = ", ".join(kinds[:4]) + (", …" if len(kinds) > 4 else "")
                problems.insert(0, f"Not accepted: the zip has {len(unaccepted)} file(s) that are not images ({shown}).")
            if problems:
                raise UploadError(" ".join(problems))
            if not plan:
                raise UploadError("The zip has no images.")
            if session.files + len(plan) > MAX_FILES:
                raise ProjectError(413, "UPLOAD_TOO_MANY_FILES", f"An upload is limited to {MAX_FILES} files.")
            data = session.data.resolve()
            written_total = 0
            for info, rel, kind in plan:
                target = inside(session.data / rel, data)
                if target.exists():
                    raise UploadError(f"{rel}: this file was already uploaded.")
                target.parent.mkdir(parents=True, exist_ok=True)
                size = 0
                session.reserve(0, file=True)
                try:
                    with zf.open(info) as source, open(target, "xb") as out:
                        while chunk := source.read(CHUNK):
                            size += len(chunk)
                            if size > info.file_size:
                                raise UploadError(f"{rel}: its real size is larger than the zip header says.")
                            session.reserve(len(chunk))
                            out.write(chunk)
                    if kind == "image":
                        check_image(target, rel)
                    else:
                        check_manifest(target, rel)
                except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
                    target.unlink(missing_ok=True)
                    session.release(size, file=True)
                    raise UploadError(f"{rel}: this zip entry is damaged, its size or checksum is wrong, "
                                      "or it uses an unsupported format.") from None
                except BaseException:
                    target.unlink(missing_ok=True)
                    session.release(size, file=True)
                    raise
                target.chmod(0o664)
                written_total += size
        return {"path": archive.name, "kind": "archive", "files": len(plan), "bytes": written_total}

    def finish(self, storage: ProjectStorage, token: str, user_id: int) -> dict:
        session = self._session(storage, token, user_id)
        data, datasets = session.data, storage.datasets
        files = [item for item in data.rglob("*") if item.is_file()]
        images = [item for item in files if item.suffix.lower() in IMAGE_FORMATS]
        if not images:
            raise UploadError("The upload has no images.")
        if any(item.is_symlink() for item in data.rglob("*")):
            raise UploadError("The upload contains links.")
        total = sum(item.stat().st_size for item in files)  # before the rename: these paths move
        final = datasets / session.name
        if any(item.name.lower() == session.name.lower() for item in datasets.iterdir() if not STAGING_RE.match(item.name)):
            raise ProjectError(409, "DATASET_EXISTS", f"This project already has a dataset folder named {session.name}.")
        os.rename(data, final)  # one atomic step: the dataset appears complete or not at all
        final.chmod(0o2775)
        os.utime(final)  # the list orders by this: the dataset is as new as the moment it was completed
        shutil.rmtree(session.staging, ignore_errors=True)
        with self._lock:
            self._sessions.pop(token, None)
        return self.describe(final, len(images), total)

    @staticmethod
    def describe(folder: Path, images: int, size: int) -> dict:
        state = dataset_state(folder)
        result = {"name": folder.name, "state": state, "images": images, "bytes": size}
        if state == "ready":
            result["counts"] = {
                "train_good": image_count(folder / "train" / "good"), "test_good": image_count(folder / "test" / "good"),
                "test_bad": image_count(folder / "test" / "bad"), "masks": image_count(folder / "ground_truth" / "bad"),
            }
        elif state == "needs_split":
            good, bad = named_child(folder, GOOD_NAMES), named_child(folder, BAD_NAMES)
            result["counts"] = {"good": image_count(good), "bad": image_count(bad)}
        else:
            nested = [item["relative"] for item in list_ready_datasets(folder)]
            if nested:
                result["nested_ready"] = nested[:5]
        return result

    def abort(self, storage: ProjectStorage, token: str, user_id: int) -> None:
        try:
            session = self._session(storage, token, user_id)
        except UploadError:
            return  # unknown or expired: nothing to remove that this user owns
        shutil.rmtree(session.staging, ignore_errors=True)
        with self._lock:
            self._sessions.pop(token, None)
