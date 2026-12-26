"""Locate and export the Agent skill bundled with the installed package."""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path

from yt_hw.domain.errors import ConfigError

SKILL_NAME = "yt-hw-homework"
LIBRARY_SKILL_NAME = "yt-hw-library"
FREE_SKILL_NAME = "yt-hw-free"
SKILL_NAMES = frozenset({SKILL_NAME, LIBRARY_SKILL_NAME, FREE_SKILL_NAME})


class SkillBundleError(ConfigError):
    """The bundled skill is missing or could not be exported safely."""


def _validate_name(name: str) -> None:
    if name not in SKILL_NAMES:
        allowed = "、".join(sorted(SKILL_NAMES))
        raise SkillBundleError(f"未知的内置 skill：{name!r}；可选：{allowed}")


def bundled_skill_dir(name: str = SKILL_NAME) -> Path:
    """Return the installed package's skill copy, or the checkout's fallback."""

    _validate_name(name)
    package_root = Path(__file__).resolve().parent.parent
    packaged = package_root / "skills" / name
    if (packaged / "SKILL.md").is_file():
        return packaged
    checkout = package_root.parents[1] / "skills" / name
    if (checkout / "SKILL.md").is_file():
        return checkout
    raise SkillBundleError(f"当前安装缺少内置 Agent skill {name}；请重新安装 yt-hw")


def export_bundled_skill(destination: Path, name: str = SKILL_NAME) -> Path:
    """Copy the bundled skill into ``destination / <skill-name>``.

    ``destination`` is the Agent's skills directory (created if absent). Existing
    targets are never overwritten; partial copies are removed on failure.
    """

    _validate_name(name)
    source = bundled_skill_dir(name)
    root = Path(destination).expanduser().resolve()
    target = root / name
    if root.exists() and not root.is_dir():
        raise SkillBundleError(f"skill 导出目标不是目录：{root}")
    if target.exists() or target.is_symlink():
        raise SkillBundleError(f"skill 目标已存在：{target}；请先删除旧目录或选择其他 skills 目录")

    created_root = not root.exists()
    try:
        root.mkdir(parents=True, exist_ok=True)
        target.mkdir()
        for source_path in sorted(source.rglob("*")):
            relative = source_path.relative_to(source)
            destination_path = target / relative
            if source_path.is_dir():
                destination_path.mkdir(parents=True, exist_ok=True)
            elif source_path.is_file():
                destination_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, destination_path)
    except OSError as exc:
        shutil.rmtree(target, ignore_errors=True)
        if created_root:
            with contextlib.suppress(OSError):
                root.rmdir()
        raise SkillBundleError(f"导出 Agent skill 失败：{exc}") from exc
    return target
