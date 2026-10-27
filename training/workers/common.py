"""Shared plumbing for worker processes: settings, database, and log lines."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from backend.app.config_loader import load_settings
from backend.app.db.engine import create_db_engine, session_factory
from dinomaly_core.runner import utc_now


def parse_job_id(description: str, argv: list[str] | None) -> str:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--job-id", required=True)
    return parser.parse_args(argv).job_id


def open_database() -> tuple:
    """Settings from DINOMALY_CONFIG (set by the launcher) and a session factory."""
    settings = load_settings()
    engine = create_db_engine(settings.database)
    return settings, session_factory(engine), engine


def file_logger(path: Path) -> Callable[[str], None]:
    def log(message: str) -> None:
        with path.open("a") as handle:
            handle.write(f"[{utc_now()}] {message}\n")

    return log


SessionFactory = sessionmaker[Session]
