"""Content-addressed evidence storage boundary."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class BlobStore(Protocol):
    """Stores immutable bytes by SHA-256 digest."""

    def put(self, data: bytes) -> str:
        """Store bytes and return their lowercase SHA-256 hex digest."""

        ...

    def get(self, sha256: str) -> bytes:
        """Read bytes by digest or raise ``KeyError``."""

        ...

    def path(self, sha256: str) -> Path:
        """Return the local path for an existing digest."""

        ...
