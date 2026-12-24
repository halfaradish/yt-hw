"""File-backed task packets for handing one assignment to an external agent."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError

from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.agent_task import AgentTask

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,79}$")
_TASK_FILE = "task.json"
_MANUAL_SHEET_FILE = "manual_answers.json"


class FileAgentTaskStore:
    """Store one self-contained task directory per handoff under ``root``."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def _validate_id(self, task_id: str) -> str:
        if _TASK_ID_RE.fullmatch(task_id) is None:
            raise StorageError("agent 任务 ID 无效")
        return task_id

    def task_dir(self, task_id: str) -> Path:
        return self._root / self._validate_id(task_id)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
        except OSError as exc:
            raise StorageError(f"无法写入 agent 任务文件 {path.name}: {exc}") from exc
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

    @staticmethod
    def _write_json(path: Path, payload: object, *, indent: int = 2) -> None:
        rendered = json.dumps(payload, ensure_ascii=False, indent=indent, sort_keys=False)
        FileAgentTaskStore._atomic_write(path, rendered + "\n")

    def _write_image(self, task_dir: Path, relative_path: str, data: bytes) -> None:
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise StorageError("agent 任务图片路径无效")
        target = task_dir / relative
        if not target.resolve().is_relative_to(task_dir.resolve()):
            raise StorageError("agent 任务图片路径越界")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
        except OSError as exc:
            raise StorageError(f"无法写入 agent 任务图片 {relative_path}: {exc}") from exc
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

    def create(
        self,
        task: AgentTask,
        *,
        prompt: str,
        answer_template: str,
        images: Mapping[str, bytes],
    ) -> None:
        directory = self.task_dir(task.task_id)
        if directory.exists():
            raise StorageError(f"agent 任务 {task.task_id} 已存在，拒绝覆盖")
        try:
            directory.mkdir(parents=True, exist_ok=False)
            self._atomic_write(directory / "prompt.md", prompt)
            self._atomic_write(directory / "answer.template.json", answer_template)
            for relative_path, data in images.items():
                self._write_image(directory, relative_path, data)
            # task.json is written last and acts as the commit marker for list().
            self._write_json(directory / _TASK_FILE, task.model_dump(mode="json"))
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def save(self, task: AgentTask) -> None:
        directory = self.task_dir(task.task_id)
        if not (directory / _TASK_FILE).is_file():
            raise StorageError(f"agent 任务 {task.task_id} 不存在，无法更新")
        self._write_json(directory / _TASK_FILE, task.model_dump(mode="json"))

    def get(self, task_id: str) -> AgentTask | None:
        path = self.task_dir(task_id) / _TASK_FILE
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StorageError(f"无法读取 agent 任务 {task_id}: {exc}") from exc
        try:
            task = AgentTask.model_validate_json(raw)
        except ValidationError as exc:
            raise StorageError(f"agent 任务 {task_id} 的 task.json 已损坏") from exc
        if task.task_id != task_id:
            raise StorageError(f"agent 任务 {task_id} 的 task.json 与目录不一致")
        return task

    def list(self, limit: int = 50) -> list[AgentTask]:
        if limit < 0:
            raise ValueError("limit must be non-negative")
        if limit == 0:
            return []
        tasks: list[AgentTask] = []
        try:
            entries = list(self._root.iterdir())
        except OSError as exc:
            raise StorageError(f"无法列出 agent 任务目录: {exc}") from exc
        for entry in entries:
            if not entry.is_dir() or _TASK_ID_RE.fullmatch(entry.name) is None:
                continue
            task = self.get(entry.name)
            if task is not None:
                tasks.append(task)
        tasks.sort(key=lambda item: (item.created_at, item.task_id), reverse=True)
        return tasks[:limit]

    def write_manual_answers(self, task_id: str, sheet: Mapping[str, object]) -> Path:
        directory = self.task_dir(task_id)
        if not (directory / _TASK_FILE).is_file():
            raise StorageError(f"agent 任务 {task_id} 不存在，无法写入答案单")
        path = directory / _MANUAL_SHEET_FILE
        self._write_json(path, dict(sheet))
        return path
