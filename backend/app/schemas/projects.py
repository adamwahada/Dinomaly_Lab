"""Request shapes for clients and projects."""

from __future__ import annotations

import json

from pydantic import BaseModel

NAME_MAX_LENGTH = 120
DESCRIPTION_MAX_LENGTH = 4000
METADATA_MAX_BYTES = 16 * 1024
STATUSES = ("active", "archived")


def _name(payload: dict, required: bool) -> str | None:
    value = payload.get("name")
    if value is None and not required:
        return None
    text = " ".join(str(value or "").split())
    if not text:
        raise ValueError("Enter a name.")
    if len(text) > NAME_MAX_LENGTH:
        raise ValueError(f"Names are at most {NAME_MAX_LENGTH} characters.")
    return text


def _description(payload: dict) -> str | None:
    """None when absent; "" clears it."""
    if "description" not in payload:
        return None
    text = str(payload.get("description") or "").strip()
    if len(text) > DESCRIPTION_MAX_LENGTH:
        raise ValueError(f"Descriptions are at most {DESCRIPTION_MAX_LENGTH} characters.")
    return text


def _status(payload: dict) -> str | None:
    value = payload.get("status")
    if value is None:
        return None
    status = str(value).strip().lower()
    if status not in STATUSES:
        raise ValueError("Status must be Active or Archived.")
    return status


def _metadata(payload: dict) -> dict | None:
    value = payload.get("metadata")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("metadata must be a JSON object.")
    if len(json.dumps(value)) > METADATA_MAX_BYTES:
        raise ValueError("metadata is too large.")
    return value


class RecordInput(BaseModel):
    """Create (name required, status defaults to active) or update (only the fields sent)."""

    name: str | None
    description: str | None
    status: str | None
    metadata: dict | None

    @classmethod
    def from_payload(cls, payload: dict, *, create: bool) -> "RecordInput":
        return cls(name=_name(payload, required=create), description=_description(payload),
                   status=_status(payload), metadata=_metadata(payload))


def client_id_of(payload: dict) -> int:
    value = payload.get("client_id", payload.get("clientId"))
    try:
        client_id = int(value)
    except (TypeError, ValueError):
        raise ValueError("Choose a client.") from None
    if isinstance(value, bool) or client_id < 1:
        raise ValueError("Choose a client.")
    return client_id
