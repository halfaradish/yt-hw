from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from yt_hw.adapters import profile_lock
from yt_hw.adapters.browser_env import BrowserResolution, BrowserResolutionError
from yt_hw.adapters.yuketang import browser_session as browser_session_module
from yt_hw.adapters.yuketang.browser_session import BrowserSession
from yt_hw.domain.errors import ProfileInUseError, SessionUnavailable


class FakePage:
    def __init__(self) -> None:
        self.default_timeout: float | None = None
        self.urls: list[str] = []

    def set_default_timeout(self, timeout: float) -> None:
        self.default_timeout = timeout

    def goto(self, url: str, **kwargs: Any) -> None:
        self.urls.append(url)


class FakeContext:
    def __init__(self) -> None:
        self.pages = [FakePage()]
        self.closed = False

    def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page

    def close(self) -> None:
        self.closed = True


class FakeChromium:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []
        self.context = FakeContext()

    def launch_persistent_context(self, **kwargs: Any) -> FakeContext:
        self.calls.append(kwargs)
        if self.fail:
            raise PlaywrightError("fake launch failure")
        return self.context


class FakePlaywright:
    def __init__(self, *, fail: bool = False) -> None:
        self.chromium = FakeChromium(fail=fail)
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeSyncPlaywright:
    def __init__(self, *, fail: bool = False) -> None:
        self.playwright = FakePlaywright(fail=fail)

    def start(self) -> FakePlaywright:
        return self.playwright


def _fake_factory(instances: list[FakeSyncPlaywright], *, fail: bool = False) -> Any:
    def make() -> FakeSyncPlaywright:
        instance = FakeSyncPlaywright(fail=fail)
        instances.append(instance)
        return instance

    return make


def _bundled_resolver(
    requested: str = "auto",
    *,
    playwright: Any = None,
) -> BrowserResolution:
    return BrowserResolution(
        requested=requested,
        channel="chromium",
        source="test",
        executable=str(Path("bundled") / "chrome"),
        version="test-version",
    )


def _channel_resolver(
    *,
    channel: str = "chrome",
    launch_channel: str | None = "chrome",
    launch_executable: str | None = None,
) -> Any:
    def resolve(requested: str, *, playwright: Any = None) -> BrowserResolution:
        return BrowserResolution(
            requested=requested,
            channel=channel,
            source="test",
            executable=launch_executable or "/opt/test/browser",
            launch_channel=launch_channel,
            launch_executable=launch_executable,
        )

    return resolve


def test_browser_session_holds_shared_profile_lock_and_blocks_other_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPLAY", ":0")
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))
    profile_dir = tmp_path / "browser-profile"

    first = BrowserSession(profile_dir, resolver=_bundled_resolver)
    first.start()
    try:
        info = profile_lock.inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.owner == "default"
        assert info.pid == os.getpid()
        assert profile_lock.profile_lock_path(profile_dir).exists()
        launch = instances[0].playwright.chromium.calls[0]
        assert launch["user_data_dir"] == str(profile_dir)
        assert launch["headless"] is True
        # Bundled Chromium is launched without channel/executable overrides.
        assert "channel" not in launch
        assert "executable_path" not in launch
        resolution = first.resolution
        assert resolution is not None
        assert resolution.channel == "chromium"

        second = BrowserSession(
            profile_dir,
            lock_owner="free",
            lock_session_id="sid-other",
            resolver=_bundled_resolver,
        )
        with pytest.raises(ProfileInUseError, match="默认模式") as exc_info:
            second.start()
        assert "yt-hw free open" in str(exc_info.value)
        assert len(instances) == 1
    finally:
        first.close()

    assert profile_lock.inspect_profile_lock(profile_dir) is None
    assert not profile_lock.profile_lock_path(profile_dir).exists()
    assert first.resolution is None

    third = BrowserSession(
        profile_dir,
        headless=False,
        lock_owner="free",
        lock_session_id="sid-shared",
        resolver=_bundled_resolver,
    )
    third.start()
    try:
        info = profile_lock.inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.owner == "free"
        assert info.session_id == "sid-shared"
        assert info.pid == os.getpid()
        with pytest.raises(ProfileInUseError, match="自由模式") as exc_info:
            BrowserSession(profile_dir, resolver=_bundled_resolver).start()
        assert "sid-shared" in str(exc_info.value)
        assert "yt-hw free close" in str(exc_info.value)
    finally:
        third.close()
    assert profile_lock.inspect_profile_lock(profile_dir) is None


def test_browser_session_releases_lock_when_chrome_launch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(
        browser_session_module,
        "sync_playwright",
        _fake_factory(instances, fail=True),
    )
    profile_dir = tmp_path / "browser-profile"
    session = BrowserSession(profile_dir, resolver=_bundled_resolver)

    with pytest.raises(SessionUnavailable, match="无法启动专用浏览器会话"):
        session.start()

    assert profile_lock.inspect_profile_lock(profile_dir) is None
    assert not profile_lock.profile_lock_path(profile_dir).exists()
    assert instances[0].playwright.stopped is True
    # A later session can acquire the profile again.
    lock = profile_lock.acquire_profile_lock(profile_dir, owner="default")
    lock.release()


def test_browser_session_propagates_resolution_failure_and_releases_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))
    profile_dir = tmp_path / "browser-profile"

    def unresolvable(requested: str, *, playwright: Any = None) -> BrowserResolution:
        raise BrowserResolutionError("无法启动专用浏览器会话；未找到可用的 Chromium 系浏览器")

    session = BrowserSession(profile_dir, resolver=unresolvable)
    with pytest.raises(SessionUnavailable, match="未找到可用的 Chromium 系浏览器"):
        session.start()

    assert profile_lock.inspect_profile_lock(profile_dir) is None
    assert instances[0].playwright.stopped is True
    assert instances[0].playwright.chromium.calls == []


def test_browser_launch_kwargs_follow_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))

    bundled = BrowserSession(tmp_path / "p1", channel="auto", resolver=_bundled_resolver)
    bundled.start()
    bundled.close()

    chrome = BrowserSession(
        tmp_path / "p2",
        channel="auto",
        resolver=_channel_resolver(channel="chrome", launch_channel="chrome"),
    )
    chrome.start()
    chrome.close()

    system_chromium = BrowserSession(
        tmp_path / "p3",
        channel="auto",
        resolver=_channel_resolver(
            channel="chromium",
            launch_channel=None,
            launch_executable="/usr/bin/chromium",
        ),
    )
    system_chromium.start()
    system_chromium.close()

    bundled_launch = instances[0].playwright.chromium.calls[0]
    assert "channel" not in bundled_launch
    assert "executable_path" not in bundled_launch
    chrome_launch = instances[1].playwright.chromium.calls[0]
    assert chrome_launch["channel"] == "chrome"
    assert "executable_path" not in chrome_launch
    chromium_launch = instances[2].playwright.chromium.calls[0]
    assert chromium_launch["executable_path"] == "/usr/bin/chromium"
    assert "channel" not in chromium_launch


def test_browser_session_passes_configured_channel_to_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))
    seen: list[tuple[str, Any]] = []

    def resolver(requested: str, *, playwright: Any = None) -> BrowserResolution:
        seen.append((requested, playwright))
        return _bundled_resolver(requested, playwright=playwright)

    session = BrowserSession(tmp_path / "profile", channel="msedge", resolver=resolver)
    session.start()
    session.close()
    assert seen == [("msedge", instances[0].playwright)]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux display detection only")
def test_headed_session_fails_fast_without_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))
    profile_dir = tmp_path / "browser-profile"

    session = BrowserSession(profile_dir, headless=False, resolver=_bundled_resolver)
    with pytest.raises(SessionUnavailable, match="未检测到可见图形桌面"):
        session.start()

    assert instances == []
    assert not profile_dir.exists()
    assert not profile_lock.profile_lock_path(profile_dir).exists()
