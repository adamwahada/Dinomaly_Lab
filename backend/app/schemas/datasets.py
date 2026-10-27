"""Dataset split request shape."""

from __future__ import annotations

from pydantic import BaseModel


class SplitRequest(BaseModel):
    """Documented fields of POST /api/split; values are coerced by the service."""

    source: str
    destination_name: str
    train_percent: float
    seed: int = 1
    good_folder: str | None = None
    bad_folder: str | None = None
