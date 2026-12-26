from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from yt_hw.adapters import profile_lock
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


def test_browser_session_holds_shared_profile_lock_and_blocks_other_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instances: list[FakeSyncPlaywright] = []
    monkeypatch.setattr(browser_session_module, "sync_playwright", _fake_factory(instances))
    profile_dir = tmp_path / "chrome-profile"

    first = BrowserSession(profile_dir)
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

        second = BrowserSession(profile_dir, lock_owner="free", lock_session_id="sid-other")
        with pytest.raises(ProfileInUseError, match="默认模式") as exc_info:
            second.start()
        assert "yt-hw free open" in str(exc_info.value)
        assert len(instances) == 1
    finally:
        first.close()

    assert profile_lock.inspect_profile_lock(profile_dir) is None
    assert not profile_lock.profile_lock_path(profile_dir).exists()

    third = BrowserSession(
        profile_dir,
        headless=False,
        lock_owner="free",
        lock_session_id="sid-shared",
    )
    third.start()
    try:
        info = profile_lock.inspect_profile_lock(profile_dir)
        assert info is not None
        assert info.owner == "free"
        assert info.session_id == "sid-shared"
        assert info.pid == os.getpid()
        with pytest.raises(ProfileInUseError, match="自由模式") as exc_info:
            BrowserSession(profile_dir).start()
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
    profile_dir = tmp_path / "chrome-profile"
    session = BrowserSession(profile_dir)

    with pytest.raises(SessionUnavailable, match="无法启动专用 Chrome 会话"):
        session.start()

    assert profile_lock.inspect_profile_lock(profile_dir) is None
    assert not profile_lock.profile_lock_path(profile_dir).exists()
    assert instances[0].playwright.stopped is True
    # A later session can acquire the profile again.
    lock = profile_lock.acquire_profile_lock(profile_dir, owner="default")
    lock.release()
