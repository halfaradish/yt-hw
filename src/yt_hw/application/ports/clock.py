"""Time and sleeping abstractions for deterministic tests."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Returns timezone-aware timestamps."""

    def now(self) -> datetime:
        """Return the current instant in UTC."""

        ...


class Sleeper(Protocol):
    """Waits between requests; replaced in tests."""

    def sleep(self, seconds: float) -> None:
        """Block for ``seconds`` (may be zero in tests)."""

        ...
