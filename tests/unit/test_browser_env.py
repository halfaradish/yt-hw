from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from yt_hw.adapters.browser_env import (
    BrowserEnvironment,
    BrowserResolution,
    BrowserResolutionError,
    detect_bundled_chromium,
    ensure_headed_display,
    inspect_browser_environment,
    resolve_browser,
)
from yt_hw.domain.errors import ConfigError, SessionUnavailable

BUNDLED = "/home/test/.cache/ms-playwright/chromium-1260/chrome-linux64/chrome"
CHROME_LINUX = (
    "/opt/google/chrome/chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
)
EDGE_LINUX = (
    "/opt/microsoft/msedge/msedge",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
)
SYSTEM_CHROMIUM_LINUX = (
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
    "/usr/lib/chromium/chromium",
)


def _probe(*present: str) -> Any:
    allowed = set(present)
    return lambda path: path in allowed


def _bundled_probe(*, available: bool = True, path: str | None = BUNDLED) -> Any:
    def probe(playwright: Any) -> tuple[bool, str | None]:
        return available, path

    return probe


def _fake_playwright(executable_path: str = BUNDLED) -> Any:
    return SimpleNamespace(chromium=SimpleNamespace(executable_path=executable_path))


def _version_probe(version: str = "161.0.8219.4") -> Any:
    seen: list[str] = []

    def probe(executable: str) -> str:
        seen.append(executable)
        return version

    return probe, seen


def test_auto_prefers_chrome_over_edge_and_chromium() -> None:
    version_probe, seen = _version_probe()

    def fail_bundled(playwright: Any) -> tuple[bool, str | None]:
        raise AssertionError("bundled Chromium should not be probed when a system browser exists")

    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe(
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            BUNDLED,
        ),
        version_probe=version_probe,
        bundled_probe=fail_bundled,
    )
    assert resolution == BrowserResolution(
        requested="auto",
        channel="chrome",
        source="auto",
        executable="/usr/bin/google-chrome",
        launch_channel=None,
        launch_executable="/usr/bin/google-chrome",
        version="161.0.8219.4",
    )
    assert seen == ["/usr/bin/google-chrome"]


def test_auto_uses_channel_for_default_chrome_install() -> None:
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe("/opt/google/chrome/chrome"),
        version_probe=lambda executable: "161.0.8219.4",
        bundled_probe=_bundled_probe(),
    )
    assert resolution.channel == "chrome"
    assert resolution.executable == "/opt/google/chrome/chrome"
    assert resolution.launch_channel == "chrome"
    assert resolution.launch_executable is None
    assert resolution.source == "auto"


def test_auto_uses_edge_when_chrome_absent() -> None:
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe("/usr/bin/microsoft-edge"),
        version_probe=lambda executable: "161.0.1.0",
        bundled_probe=lambda playwright: (_ for _ in ()).throw(
            AssertionError("bundled should not be probed")
        ),
    )
    assert resolution.channel == "msedge"
    assert resolution.executable == "/usr/bin/microsoft-edge"
    assert resolution.launch_channel is None
    assert resolution.launch_executable == "/usr/bin/microsoft-edge"


def test_auto_uses_system_chromium_via_executable_path() -> None:
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe("/usr/bin/chromium-browser"),
        version_probe=lambda executable: "161.0.8219.4",
        bundled_probe=lambda playwright: (_ for _ in ()).throw(
            AssertionError("bundled should not be probed")
        ),
    )
    assert resolution.channel == "chromium"
    assert resolution.source == "auto"
    assert resolution.executable == "/usr/bin/chromium-browser"
    assert resolution.launch_channel is None
    assert resolution.launch_executable == "/usr/bin/chromium-browser"


def test_auto_falls_back_to_bundled_chromium_without_launch_overrides() -> None:
    version_probe, seen = _version_probe()
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe(),
        version_probe=version_probe,
        bundled_probe=_bundled_probe(),
    )
    assert resolution == BrowserResolution(
        requested="auto",
        channel="chromium",
        source="auto",
        executable=BUNDLED,
        launch_channel=None,
        launch_executable=None,
        version="161.0.8219.4",
    )
    assert seen == [BUNDLED]


def test_auto_without_any_browser_explains_expected_path_and_fix() -> None:
    with pytest.raises(BrowserResolutionError) as error:
        resolve_browser(
            "auto",
            platform="linux",
            environ={},
            path_probe=_probe(),
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(available=False, path=BUNDLED),
        )
    message = str(error.value)
    assert isinstance(error.value, SessionUnavailable)
    for expected in (
        "无法启动专用浏览器会话",
        "Google Chrome",
        "Microsoft Edge",
        "系统 Chromium",
        "Playwright 自带 Chromium",
        f"预期路径：{BUNDLED}",
        "playwright install chromium",
        "YT_HW_BROWSER_CHANNEL",
    ):
        assert expected in message


def test_auto_without_browser_and_unknown_bundled_path_omits_expected_path() -> None:
    with pytest.raises(BrowserResolutionError) as error:
        resolve_browser(
            "auto",
            platform="linux",
            environ={},
            path_probe=_probe(),
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(available=False, path=None),
        )
    assert "预期路径" not in str(error.value)


def test_explicit_chrome_is_strict_and_never_falls_back() -> None:
    with pytest.raises(BrowserResolutionError) as error:
        resolve_browser(
            "chrome",
            platform="linux",
            environ={},
            path_probe=_probe(),
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(),
        )
    message = str(error.value)
    assert "已设置 YT_HW_BROWSER_CHANNEL=chrome" in message
    assert "未找到 Google Chrome" in message
    assert "已检查：" + "、".join(CHROME_LINUX) in message
    assert "auto、msedge、chromium" in message
    assert "playwright install chromium" in message


def test_explicit_chrome_uses_google_chrome_channel() -> None:
    resolution = resolve_browser(
        "chrome",
        platform="linux",
        environ={},
        path_probe=_probe("/opt/google/chrome/chrome", "/usr/bin/chromium"),
        version_probe=lambda executable: "161.0.8219.4",
        bundled_probe=lambda playwright: (_ for _ in ()).throw(
            AssertionError("bundled should not be probed")
        ),
    )
    assert resolution.channel == "chrome"
    assert resolution.source == "explicit"
    assert resolution.executable == "/opt/google/chrome/chrome"
    assert resolution.launch_channel == "chrome"
    assert resolution.launch_executable is None


def test_explicit_edge_requires_edge_and_uses_channel() -> None:
    resolution = resolve_browser(
        "msedge",
        platform="linux",
        environ={},
        path_probe=_probe("/opt/microsoft/msedge/msedge"),
        version_probe=lambda executable: "161.0.1.0",
        bundled_probe=lambda playwright: (_ for _ in ()).throw(
            AssertionError("bundled should not be probed")
        ),
    )
    assert resolution.channel == "msedge"
    assert resolution.source == "explicit"
    assert resolution.executable == "/opt/microsoft/msedge/msedge"
    assert resolution.launch_channel == "msedge"
    assert resolution.launch_executable is None

    with pytest.raises(BrowserResolutionError) as error:
        resolve_browser(
            "msedge",
            platform="linux",
            environ={},
            path_probe=_probe("/opt/google/chrome/chrome", "/usr/bin/chromium"),
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(),
        )
    message = str(error.value)
    assert "已设置 YT_HW_BROWSER_CHANNEL=msedge" in message
    assert "未找到 Microsoft Edge" in message
    assert "已检查：" + "、".join(EDGE_LINUX) in message


def test_explicit_chromium_means_playwright_bundled_even_if_system_exists() -> None:
    version_probe, seen = _version_probe()
    resolution = resolve_browser(
        "chromium",
        platform="linux",
        environ={},
        path_probe=_probe(*CHROME_LINUX, *EDGE_LINUX, *SYSTEM_CHROMIUM_LINUX),
        version_probe=version_probe,
        bundled_probe=_bundled_probe(),
    )
    assert resolution == BrowserResolution(
        requested="chromium",
        channel="chromium",
        source="explicit",
        executable=BUNDLED,
        launch_channel=None,
        launch_executable=None,
        version="161.0.8219.4",
    )
    assert seen == [BUNDLED]


def test_explicit_chromium_missing_does_not_fall_back_to_system_browser() -> None:
    with pytest.raises(BrowserResolutionError) as error:
        resolve_browser(
            "chromium",
            platform="linux",
            environ={},
            path_probe=_probe(*CHROME_LINUX, *EDGE_LINUX, *SYSTEM_CHROMIUM_LINUX),
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(available=False, path=BUNDLED),
        )
    message = str(error.value)
    assert "已设置 YT_HW_BROWSER_CHANNEL=chromium" in message
    assert "未找到 Playwright 自带 Chromium" in message
    assert f"预期路径：{BUNDLED}" in message
    assert "playwright install chromium" in message
    assert "auto、chrome 或 msedge" in message


def test_windows_candidates_use_environment_and_channel_only_for_default_roots() -> None:
    environ = {
        "PROGRAMFILES": r"D:\Apps",
        "PROGRAMFILES(X86)": r"D:\Apps86",
        "LOCALAPPDATA": r"D:\Local",
    }
    default_chrome = r"D:\Apps\Google\Chrome\Application\chrome.exe"
    user_chrome = r"D:\Local\Google\Chrome\Application\chrome.exe"
    default_edge = r"D:\Apps86\Microsoft\Edge\Application\msedge.exe"
    user_edge = r"D:\Local\Microsoft\Edge\Application\msedge.exe"

    resolution = resolve_browser(
        "auto",
        platform="win32",
        environ=environ,
        path_probe=_probe(default_chrome),
        version_probe=lambda executable: None,
        bundled_probe=lambda playwright: (_ for _ in ()).throw(AssertionError),
    )
    assert resolution.executable == default_chrome
    assert resolution.launch_channel == "chrome"
    assert resolution.launch_executable is None

    user_resolution = resolve_browser(
        "auto",
        platform="win32",
        environ=environ,
        path_probe=_probe(user_chrome),
        version_probe=lambda executable: None,
        bundled_probe=lambda playwright: (_ for _ in ()).throw(AssertionError),
    )
    assert user_resolution.executable == user_chrome
    assert user_resolution.launch_channel is None
    assert user_resolution.launch_executable == user_chrome

    edge_resolution = resolve_browser(
        "auto",
        platform="win32",
        environ=environ,
        path_probe=_probe(default_edge),
        version_probe=lambda executable: None,
        bundled_probe=lambda playwright: (_ for _ in ()).throw(AssertionError),
    )
    assert edge_resolution.channel == "msedge"
    assert edge_resolution.launch_channel == "msedge"
    assert edge_resolution.launch_executable is None

    user_edge_resolution = resolve_browser(
        "auto",
        platform="win32",
        environ=environ,
        path_probe=_probe(user_edge),
        version_probe=lambda executable: None,
        bundled_probe=lambda playwright: (_ for _ in ()).throw(AssertionError),
    )
    assert user_edge_resolution.channel == "msedge"
    assert user_edge_resolution.launch_channel is None
    assert user_edge_resolution.launch_executable == user_edge


def test_macos_candidates_and_bundled_fallback() -> None:
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    resolution = resolve_browser(
        "auto",
        platform="darwin",
        environ={"HOME": "/Users/test"},
        path_probe=_probe(chrome),
        version_probe=lambda executable: "161.0.8219.4",
        bundled_probe=lambda playwright: (_ for _ in ()).throw(AssertionError),
    )
    assert resolution.channel == "chrome"
    assert resolution.launch_channel == "chrome"
    assert resolution.executable == chrome

    bundled = resolve_browser(
        "auto",
        platform="darwin",
        environ={"HOME": "/Users/test"},
        path_probe=_probe(),
        version_probe=lambda executable: "161.0.8219.4",
        bundled_probe=_bundled_probe(),
    )
    assert bundled.channel == "chromium"
    assert bundled.launch_channel is None
    assert bundled.launch_executable is None
    assert bundled.executable == BUNDLED


def test_version_probe_failure_is_reported_as_unknown() -> None:
    def broken(executable: str) -> str:
        raise OSError("boom")

    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe("/usr/bin/chromium"),
        version_probe=broken,
        bundled_probe=_bundled_probe(),
    )
    assert resolution.version is None


def test_default_version_probe_parses_browser_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> SimpleNamespace:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(stdout="Google Chrome 161.0.8219.4 \n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={"DISPLAY": ":0"},
        path_probe=_probe("/opt/google/chrome/chrome"),
        version_probe=None,
        bundled_probe=_bundled_probe(),
    )
    assert resolution.version == "161.0.8219.4"
    assert captured["args"] == ["/opt/google/chrome/chrome", "--version"]
    assert captured["kwargs"]["timeout"] == 10


def test_default_version_probe_is_skipped_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("windows version probe must not spawn a process")

    monkeypatch.setattr(subprocess, "run", fail_run)
    resolution = resolve_browser(
        "auto",
        platform="win32",
        environ={"PROGRAMFILES": r"C:\Program Files"},
        path_probe=_probe(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        version_probe=None,
        bundled_probe=_bundled_probe(),
    )
    assert resolution.version is None


def test_resolution_uses_injected_environ_not_host_environment() -> None:
    resolution = resolve_browser(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe(),
        version_probe=lambda executable: "1.2",
        bundled_probe=_bundled_probe(),
    )
    assert resolution.channel == "chromium"
    assert resolution.executable == BUNDLED


@pytest.mark.parametrize("requested", ["firefox", "safari", "chrome-beta", ""])
def test_invalid_channel_is_rejected(requested: str) -> None:
    with pytest.raises(ConfigError):
        resolve_browser(
            requested,
            platform="linux",
            environ={},
            path_probe=lambda path: True,
            version_probe=lambda executable: None,
        )


def test_detect_bundled_chromium_with_injected_playwright() -> None:
    playwright = _fake_playwright()
    assert detect_bundled_chromium(playwright, path_probe=_probe(BUNDLED)) == (True, BUNDLED)
    assert detect_bundled_chromium(playwright, path_probe=_probe()) == (False, BUNDLED)


def test_detect_bundled_chromium_handles_missing_playwright_api() -> None:
    broken = SimpleNamespace(chromium=SimpleNamespace())
    assert detect_bundled_chromium(broken, path_probe=_probe()) == (False, None)


def test_inspect_browser_environment_reports_bundled_chromium() -> None:
    environment = inspect_browser_environment(
        "auto",
        platform="linux",
        environ={"DISPLAY": ":0", "WAYLAND_DISPLAY": " "},
        path_probe=_probe(BUNDLED),
        version_probe=lambda executable: "161.0.8219.4",
        playwright=_fake_playwright(),
    )
    assert isinstance(environment, BrowserEnvironment)
    assert environment.channel_requested == "auto"
    assert environment.resolution is not None
    assert environment.resolution.channel == "chromium"
    assert environment.resolution.source == "auto"
    assert environment.resolution.executable == BUNDLED
    assert environment.resolution.launch_channel is None
    assert environment.resolution.launch_executable is None
    assert environment.resolution.version == "161.0.8219.4"
    assert environment.resolution_error is None
    assert environment.playwright_chromium_available is True
    assert environment.playwright_chromium_path == BUNDLED
    assert environment.display == ":0"
    assert environment.wayland_display is None


def test_inspect_browser_environment_reports_missing_explicit_browser() -> None:
    environment = inspect_browser_environment(
        "chrome",
        platform="linux",
        environ={"DISPLAY": ":1"},
        path_probe=_probe(BUNDLED),
        version_probe=lambda executable: "161.0.8219.4",
        playwright=_fake_playwright(),
    )
    assert environment.channel_requested == "chrome"
    assert environment.resolution is None
    assert environment.resolution_error is not None
    assert "未找到 Google Chrome" in environment.resolution_error
    assert environment.playwright_chromium_available is True
    assert environment.playwright_chromium_path == BUNDLED
    assert environment.display == ":1"
    assert environment.wayland_display is None


def test_inspect_browser_environment_reports_no_browser_at_all() -> None:
    environment = inspect_browser_environment(
        "auto",
        platform="linux",
        environ={},
        path_probe=_probe(),
        version_probe=lambda executable: None,
        playwright=_fake_playwright(executable_path="/missing/chrome"),
    )
    assert environment.resolution is None
    assert environment.resolution_error is not None
    assert "未找到可用的 Chromium 系浏览器" in environment.resolution_error
    assert environment.playwright_chromium_available is False
    assert environment.playwright_chromium_path == "/missing/chrome"
    assert environment.display is None
    assert environment.wayland_display is None


def test_inspect_browser_environment_rejects_invalid_channel_without_probing() -> None:
    probed: list[str] = []

    def path_probe(path: str) -> bool:
        probed.append(path)
        raise AssertionError("invalid channel must not probe paths")

    environment = inspect_browser_environment(
        "firefox",
        platform="linux",
        environ={"DISPLAY": ":0"},
        path_probe=path_probe,
        playwright=_fake_playwright(),
    )
    assert environment.channel_requested == "firefox"
    assert environment.resolution is None
    assert environment.resolution_error is not None
    assert "YT_HW_BROWSER_CHANNEL" in environment.resolution_error
    assert environment.playwright_chromium_available is False
    assert environment.playwright_chromium_path is None
    assert probed == []


def test_inspect_browser_environment_reports_windows_paths() -> None:
    executable = r"D:\Apps\Google\Chrome\Application\chrome.exe"
    environment = inspect_browser_environment(
        "auto",
        platform="win32",
        environ={"PROGRAMFILES": r"D:\Apps"},
        path_probe=_probe(executable),
        version_probe=lambda path: None,
        playwright=_fake_playwright(executable_path=r"D:\pw\chrome.exe"),
    )
    assert environment.resolution is not None
    assert environment.resolution.executable == executable
    assert environment.resolution.launch_channel == "chrome"
    assert environment.playwright_chromium_available is False
    assert environment.playwright_chromium_path == r"D:\pw\chrome.exe"


def test_ensure_headed_display_linux() -> None:
    ensure_headed_display(environ={"DISPLAY": ":0"}, platform="linux")
    ensure_headed_display(environ={"WAYLAND_DISPLAY": "wayland-0"}, platform="linux")
    with pytest.raises(SessionUnavailable) as error:
        ensure_headed_display(environ={}, platform="linux")
    message = str(error.value)
    assert "未检测到可见图形桌面" in message
    assert "DISPLAY" in message
    assert "WAYLAND_DISPLAY" in message
    assert "YT_HW_HEADLESS" in message
    with pytest.raises(SessionUnavailable):
        ensure_headed_display(environ={"DISPLAY": "  "}, platform="linux")


def test_ensure_headed_display_is_noop_off_linux() -> None:
    ensure_headed_display(environ={}, platform="win32")
    ensure_headed_display(environ={}, platform="darwin")


def test_default_path_probe_uses_isfile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os.path, "isfile", lambda path: False)
    with pytest.raises(BrowserResolutionError):
        resolve_browser(
            "auto",
            platform="linux",
            environ={},
            path_probe=None,
            version_probe=lambda executable: None,
            bundled_probe=_bundled_probe(available=False, path=None),
        )
