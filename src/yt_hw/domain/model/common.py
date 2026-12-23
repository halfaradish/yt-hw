"""Small shared model base and helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict


class DomainModel(BaseModel):
    """Immutable, strict domain DTO."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=False)


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""

    return datetime.now(UTC)
