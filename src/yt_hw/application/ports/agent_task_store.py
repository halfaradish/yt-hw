"""Local file boundary for external-agent task packets and their status."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from yt_hw.domain.model.agent_task import AgentTask


class AgentTaskStore(Protocol):
    """Create task directories, persist status, and list handoff tasks."""

    def create(
        self,
        task: AgentTask,
        *,
        prompt: str,
        answer_template: str,
        images: Mapping[str, bytes],
    ) -> None:
        """Create a new task directory and its local-only supporting files."""

        ...

    def save(self, task: AgentTask) -> None:
        """Atomically rewrite the mutable task status/metadata."""

        ...

    def get(self, task_id: str) -> AgentTask | None:
        """Load a task or return None when it does not exist."""

        ...

    def list(self, limit: int = 50) -> list[AgentTask]:
        """List tasks newest first."""

        ...

    def task_dir(self, task_id: str) -> Path:
        """Return the task directory path, validating the task identifier."""

        ...

    def write_manual_answers(self, task_id: str, sheet: Mapping[str, object]) -> Path:
        """Write the normalized manual answer sheet inside the task directory."""

        ...
