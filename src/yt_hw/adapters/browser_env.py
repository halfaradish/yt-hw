"""Chromium-family browser discovery and launch selection.

The default browser channel is ``auto``.  Resolution order is:

1. installed Google Chrome (Playwright ``channel="chrome"``);
2. installed Microsoft Edge (Playwright ``channel="msedge"``);
3. installed system Chromium (``executable_path=<system binary>``);
4. the Chromium bundled with Playwright (launched without ``channel``).

Explicit channels are strict: ``chrome`` and ``msedge`` require that browser,
and ``chromium`` means the Playwright-bundled Chromium (never a system
binary), which keeps CI and manual verification deterministic.  Resolution is
pure ``(requested, platform, environ, probes) -> BrowserResolution`` so it can
be unit-tested without launching a browser; ``inspect_browser_environment``
reuses it for ``yt-hw doctor``.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from yt_hw.config import (
    ALLOWED_BROWSER_CHANNELS,
    DEFAULT_BROWSER_CHANNEL,
    validate_browser_channel,
)
from yt_hw.domain.errors import ConfigError, SessionUnavailable

PathProbe = Callable[[str], bool]
VersionProbe = Callable[[str], str | None]
BundledProbe = Callable[[Any], tuple[bool, str | None]]

_VERSION_PATTERN = re.compile(r"(\d+(?:\.\d+)+)")
_INSTALL_CHROMIUM_HINT = (
    "请运行 `uv run playwright install chromium`（或 `uvx playwright install chromium`）"
    "安装 Playwright 自带 Chromium，或设置 YT_HW_BROWSER_CHANNEL 为 chrome、msedge 或 chromium "
    "指定已安装的浏览器"
)
_BROWSER_LABELS = {
    "chrome": "Google Chrome",
    "msedge": "Microsoft Edge",
    "chromium": "系统 Chromium",
}


class BrowserResolutionError(SessionUnavailable):
    """No usable Chromium-family browser could be resolved."""


@dataclass(frozen=True, slots=True)
class BrowserResolution:
    """How Playwright should launch the browser for one session."""

    requested: str
    channel: str
    source: str
    executable: str | None = None
    launch_channel: str | None = None
    launch_executable: str | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserEnvironment:
    """Structured browser/display diagnostics for ``doctor``."""

    channel_requested: str
    resolution: BrowserResolution | None
    resolution_error: str | None
    playwright_chromium_available: bool
    playwright_chromium_path: str | None
    display: str | None
    wayland_display: str | None


def _clean_env(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    if value is None or not value.strip():
        return None
    return value.strip()


def _env_value(environ: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = _clean_env(environ, name)
        if value is not None:
            return value
    return None


def _normalize_platform(platform: str | None) -> str:
    value = (platform or sys.platform).strip().lower()
    if value.startswith("win"):
        return "win32"
    if value == "darwin":
        return "darwin"
    return "linux"


def _default_path_probe(path: str) -> bool:
    return os.path.isfile(path)


def _short_version(output: str) -> str | None:
    text = " ".join(output.split())
    if not text:
        return None
    match = _VERSION_PATTERN.search(text)
    if match is not None:
        return match.group(1)
    return text[:200]


def _default_version_probe(
    executable: str,
    *,
    environ: Mapping[str, str],
    platform: str,
) -> str | None:
    """Read ``<exe> --version`` on POSIX; Windows installs keep version unknown."""

    if platform == "win32":
        return None
    try:
        completed = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=dict(environ),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _short_version(completed.stdout or "")


def _candidates(
    browser: str,
    platform: str,
    environ: Mapping[str, str],
) -> tuple[tuple[str, str | None], ...]:
    """Return ``(path, launch_channel)`` candidates for a browser family."""

    if platform == "win32":
        program_files = _env_value(environ, "PROGRAMFILES", "ProgramFiles") or r"C:\Program Files"
        program_files_x86 = (
            _env_value(environ, "PROGRAMFILES(X86)", "ProgramFiles(x86)", "ProgramFilesX86")
            or r"C:\Program Files (x86)"
        )
        local_app_data = (
            _env_value(environ, "LOCALAPPDATA", "LocalAppData") or r"C:\Users\Default\AppData\Local"
        )
        if browser == "chrome":
            candidates: list[tuple[str, str | None]] = [
                (
                    str(PureWindowsPath(root) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    channel,
                )
                for root, channel in (
                    (program_files, "chrome"),
                    (program_files_x86, "chrome"),
                    (local_app_data, None),
                )
            ]
            return tuple(candidates)
        if browser == "msedge":
            edge_candidates: list[tuple[str, str | None]] = [
                (
                    str(
                        PureWindowsPath(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                    ),
                    channel,
                )
                for root, channel in (
                    (program_files_x86, "msedge"),
                    (program_files, "msedge"),
                    (local_app_data, None),
                )
            ]
            return tuple(edge_candidates)
        return tuple(
            (
                str(PureWindowsPath(root) / "Chromium" / "Application" / "chrome.exe"),
                None,
            )
            for root in (program_files, local_app_data)
        )

    if platform == "darwin":
        home = _env_value(environ, "HOME") or str(Path.home())
        if browser == "chrome":
            return (
                ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "chrome"),
                (
                    str(
                        PurePosixPath(home)
                        / "Applications"
                        / "Google Chrome.app"
                        / "Contents"
                        / "MacOS"
                        / "Google Chrome"
                    ),
                    None,
                ),
            )
        if browser == "msedge":
            return (("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "msedge"),)
        return (("/Applications/Chromium.app/Contents/MacOS/Chromium", None),)

    if browser == "chrome":
        return (
            ("/opt/google/chrome/chrome", "chrome"),
            ("/usr/bin/google-chrome", None),
            ("/usr/bin/google-chrome-stable", None),
        )
    if browser == "msedge":
        return (
            ("/opt/microsoft/msedge/msedge", "msedge"),
            ("/usr/bin/microsoft-edge", None),
            ("/usr/bin/microsoft-edge-stable", None),
        )
    return (
        ("/usr/bin/chromium", None),
        ("/usr/bin/chromium-browser", None),
        ("/snap/bin/chromium", None),
        ("/usr/lib/chromium/chromium", None),
    )


def _first_match(
    browser: str,
    platform: str,
    environ: Mapping[str, str],
    probe: PathProbe,
) -> tuple[str, str | None] | None:
    for path, launch_channel in _candidates(browser, platform, environ):
        try:
            if probe(path):
                return path, launch_channel
        except OSError:
            continue
    return None


def detect_bundled_chromium(
    playwright: Any | None = None,
    *,
    path_probe: PathProbe | None = None,
) -> tuple[bool, str | None]:
    """Return ``(available, expected_path)`` for Playwright's bundled Chromium."""

    probe = path_probe or _default_path_probe
    started: Any | None = None
    instance = playwright
    try:
        if instance is None:
            from playwright.sync_api import sync_playwright

            started = sync_playwright().start()
            instance = started
        raw_path = instance.chromium.executable_path
    except Exception:
        return False, None
    finally:
        if started is not None:
            with contextlib.suppress(Exception):
                started.stop()
    if not isinstance(raw_path, str) or not raw_path:
        return False, None
    try:
        available = bool(probe(raw_path))
    except OSError:
        available = False
    return available, raw_path


def _bundled_info(
    playwright: Any | None,
    bundled_probe: BundledProbe | None,
    path_probe: PathProbe | None,
) -> tuple[bool, str | None]:
    if bundled_probe is not None:
        return bundled_probe(playwright)
    return detect_bundled_chromium(playwright, path_probe=path_probe)


def _no_browser_message(bundled_path: str | None) -> str:
    expected = f"（预期路径：{bundled_path}）" if bundled_path else ""
    return (
        "无法启动专用浏览器会话；未找到可用的 Chromium 系浏览器；已检查 Google Chrome、"
        "Microsoft Edge、"
        f"系统 Chromium 与 Playwright 自带 Chromium{expected}。"
        f"{_INSTALL_CHROMIUM_HINT}。"
    )


def _explicit_missing_message(
    browser: str,
    platform: str,
    environ: Mapping[str, str],
    bundled_path: str | None,
) -> str:
    if browser == "chromium":
        expected = f"（预期路径：{bundled_path}）" if bundled_path else ""
        return (
            "无法启动专用浏览器会话；已设置 YT_HW_BROWSER_CHANNEL=chromium，"
            "但未找到 Playwright 自带 Chromium"
            f"{expected}。请运行 `uv run playwright install chromium`（或 `uvx playwright install "
            "chromium`）；若想使用系统已安装的浏览器，请设置 YT_HW_BROWSER_CHANNEL 为 "
            "auto、chrome 或 msedge。"
        )
    label = _BROWSER_LABELS[browser]
    checked = "、".join(path for path, _ in _candidates(browser, platform, environ))
    alternatives = "、".join(
        name for name in ("auto", "chrome", "msedge", "chromium") if name != browser
    )
    return (
        "无法启动专用浏览器会话；"
        f"已设置 YT_HW_BROWSER_CHANNEL={browser}，但未找到 {label}。已检查：{checked}。"
        f"请安装 {label}，或设置 YT_HW_BROWSER_CHANNEL 为 {alternatives}"
        "（chromium 使用 Playwright 自带 Chromium，可运行 `uv run playwright install chromium`）。"
    )


def _resolve_browser(
    requested: str,
    *,
    playwright: Any | None,
    platform: str,
    environ: Mapping[str, str],
    path_probe: PathProbe | None,
    version_probe: VersionProbe | None,
    bundled_probe: BundledProbe | None,
    bundled_info: tuple[bool, str | None] | None,
) -> BrowserResolution:
    normalized = validate_browser_channel(requested)
    plat = _normalize_platform(platform)
    probe = path_probe or _default_path_probe

    def version_of(executable: str) -> str | None:
        if version_probe is not None:
            try:
                return version_probe(executable)
            except Exception:
                return None
        return _default_version_probe(executable, environ=environ, platform=plat)

    resolved_bundled: tuple[bool, str | None] | None = bundled_info

    def bundled() -> tuple[bool, str | None]:
        nonlocal resolved_bundled
        if resolved_bundled is None:
            resolved_bundled = _bundled_info(playwright, bundled_probe, probe)
        return resolved_bundled

    def system_resolution(browser: str, source: str) -> BrowserResolution:
        found = _first_match(browser, plat, environ, probe)
        if found is None:
            raise AssertionError(f"unreachable: {browser} was matched")
        executable, launch_channel = found
        return BrowserResolution(
            requested=normalized,
            channel=browser,
            source=source,
            executable=executable,
            launch_channel=launch_channel,
            launch_executable=None if launch_channel is not None else executable,
            version=version_of(executable),
        )

    def bundled_resolution(source: str, executable: str) -> BrowserResolution:
        return BrowserResolution(
            requested=normalized,
            channel="chromium",
            source=source,
            executable=executable,
            launch_channel=None,
            launch_executable=None,
            version=version_of(executable),
        )

    if normalized in {"chrome", "msedge"}:
        if _first_match(normalized, plat, environ, probe) is not None:
            return system_resolution(normalized, "explicit")
        # Strict channel: never consult Playwright's bundled Chromium as a
        # fallback (or even start Playwright just to enrich the error copy).
        raise BrowserResolutionError(_explicit_missing_message(normalized, plat, environ, None))

    if normalized == "chromium":
        available, bundled_path = bundled()
        if available and bundled_path:
            return bundled_resolution("explicit", bundled_path)
        raise BrowserResolutionError(
            _explicit_missing_message("chromium", plat, environ, bundled_path)
        )

    for browser in ("chrome", "msedge", "chromium"):
        if _first_match(browser, plat, environ, probe) is not None:
            return system_resolution(browser, "auto")

    available, bundled_path = bundled()
    if available and bundled_path:
        return bundled_resolution("auto", bundled_path)
    raise BrowserResolutionError(_no_browser_message(bundled_path))


def resolve_browser(
    requested: str = DEFAULT_BROWSER_CHANNEL,
    *,
    playwright: Any | None = None,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    path_probe: PathProbe | None = None,
    version_probe: VersionProbe | None = None,
    bundled_probe: BundledProbe | None = None,
) -> BrowserResolution:
    """Resolve the browser to launch for ``requested`` without launching it."""

    return _resolve_browser(
        requested,
        playwright=playwright,
        platform=platform or sys.platform,
        environ=os.environ if environ is None else environ,
        path_probe=path_probe,
        version_probe=version_probe,
        bundled_probe=bundled_probe,
        bundled_info=None,
    )


def inspect_browser_environment(
    requested: str = DEFAULT_BROWSER_CHANNEL,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
    path_probe: PathProbe | None = None,
    version_probe: VersionProbe | None = None,
    bundled_probe: BundledProbe | None = None,
    playwright: Any | None = None,
) -> BrowserEnvironment:
    """Collect browser/display diagnostics for ``doctor`` without launching a browser."""

    env = os.environ if environ is None else environ
    plat = _normalize_platform(platform)
    display = _clean_env(env, "DISPLAY")
    wayland_display = _clean_env(env, "WAYLAND_DISPLAY")
    normalized = requested.strip().lower()
    try:
        normalized = validate_browser_channel(requested)
    except ConfigError as exc:
        return BrowserEnvironment(
            channel_requested=requested,
            resolution=None,
            resolution_error=str(exc),
            playwright_chromium_available=False,
            playwright_chromium_path=None,
            display=display,
            wayland_display=wayland_display,
        )

    started: Any | None = None
    instance = playwright
    if instance is None:
        try:
            from playwright.sync_api import sync_playwright

            started = sync_playwright().start()
            instance = started
        except Exception:
            instance = None
    try:
        probe = path_probe or _default_path_probe
        bundled_info = _bundled_info(instance, bundled_probe, probe)
        bundled_available, bundled_path = bundled_info
        resolution: BrowserResolution | None = None
        resolution_error: str | None = None
        try:
            resolution = _resolve_browser(
                normalized,
                playwright=instance,
                platform=plat,
                environ=env,
                path_probe=path_probe,
                version_probe=version_probe,
                bundled_probe=bundled_probe,
                bundled_info=bundled_info,
            )
        except (BrowserResolutionError, ConfigError) as exc:
            resolution_error = str(exc)
        return BrowserEnvironment(
            channel_requested=normalized,
            resolution=resolution,
            resolution_error=resolution_error,
            playwright_chromium_available=bundled_available,
            playwright_chromium_path=bundled_path,
            display=display,
            wayland_display=wayland_display,
        )
    finally:
        if started is not None:
            with contextlib.suppress(Exception):
                started.stop()


def ensure_headed_display(
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> None:
    """Fail fast when a visible window cannot be shown (Linux without a display)."""

    if _normalize_platform(platform) != "linux":
        return
    env = os.environ if environ is None else environ
    if _clean_env(env, "DISPLAY") or _clean_env(env, "WAYLAND_DISPLAY"):
        return
    raise SessionUnavailable(
        "无法启动专用浏览器会话；当前 Linux 环境未检测到可见图形桌面"
        "（DISPLAY 和 WAYLAND_DISPLAY 均为空）。请在图形桌面会话中运行 "
        "yt-hw login 或 yt-hw free open；若只需无头访问，可设置 YT_HW_HEADLESS=true"
        "（登录与扫码仍需要可见窗口）。"
    )


__all__ = [
    "ALLOWED_BROWSER_CHANNELS",
    "DEFAULT_BROWSER_CHANNEL",
    "BrowserEnvironment",
    "BrowserResolution",
    "BrowserResolutionError",
    "detect_bundled_chromium",
    "ensure_headed_display",
    "inspect_browser_environment",
    "resolve_browser",
    "validate_browser_channel",
]
