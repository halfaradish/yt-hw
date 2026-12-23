"""Append-only attempt intent records."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, JsonValue

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import AttemptStatus


class AttemptRecord(DomainModel):
    """One POST attempt. Rows are written before the request is sent."""

    id: str
    problem_id: str
    leaf_id: str
    proposal_id: str
    snapshot_before_id: str
    payload_json: dict[str, JsonValue]
    payload_hash: str
    status: AttemptStatus
    started_at: datetime
    responded_at: datetime | None = None
    http_status: int | None = None
    response_blob_sha: str | None = None
    error: str | None = None
    retry_count: int = Field(default=0, ge=0)

    def with_changes(self, **changes: Any) -> AttemptRecord:
        """Return a copy with validated updates (Pydantic still checks types)."""

        return self.model_copy(update=changes)
