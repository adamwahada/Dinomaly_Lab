"""Prompts and log teeing shared by the terminal commands."""

from __future__ import annotations

import contextlib
import getpass
import io
import sys
from collections.abc import Iterator
from pathlib import Path

from backend.app.config_loader import ConfigError, Settings, load_settings
from backend.app.storage import ProjectStorage, project_containing
from dinomaly_core.runner import utc_now
from training.execution.train import use_weights_dir


class Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
            stream.flush()
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def ask(prompt: str, default=None, cast=str, required: bool = True):
    suffix = f" [{default}]" if default is not None else ""
    while True:
        value = input(f"{prompt}{suffix}: ").strip()
        if not value and default is not None:
            return default
        if not value and not required:
            return None
        if value:
            try:
                return cast(value)
            except ValueError:
                print(f"Please enter a valid {cast.__name__}.")
        else:
            print("This value is required.")


def ask_choice(prompt: str, choices: tuple[str, ...] | list[str], default: str) -> str:
    choices_text = "/".join(choices)
    while True:
        value = (input(f"{prompt} ({choices_text}) [{default}]: ").strip().lower() or default)
        if value in choices:
            return value
        print(f"Choose one of: {choices_text}")


def settings_or_exit() -> Settings:
    try:
        settings = load_settings()
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    use_weights_dir(settings.paths.weights)
    return settings


def project_of(settings: Settings, path: Path, kind: str) -> ProjectStorage:
    """The project a dataset ("datasets") or checkpoint ("checkpoints") belongs to; runs and
    evaluations are saved in that same project."""
    storage = project_containing(settings.paths.data_root, path, kind)
    if storage is None:
        raise SystemExit(
            f"{path} is not in a project's {kind} folder "
            f"({settings.paths.data_root}/<client>/<project>/{kind}/)."
        )
    print(f"Project folder: {storage.root}")
    return storage


def terminal_user() -> dict:
    name = getpass.getuser()
    return {"username": name, "fullName": f"{name} (terminal)"}


def log(message: str) -> None:
    print(f"[{utc_now()}] {message}")


@contextlib.contextmanager
def tee_to(path: Path, mode: str = "a") -> Iterator[None]:
    with path.open(mode) as handle, contextlib.redirect_stdout(Tee(sys.stdout, handle)), \
            contextlib.redirect_stderr(Tee(sys.stderr, handle)):
        yield


def default_device() -> str:
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"
