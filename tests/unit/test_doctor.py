from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typer.testing import CliRunner

from yt_hw import bootstrap
from yt_hw.adapters.browser_env import BrowserEnvironment, BrowserResolution
from yt_hw.adapters.profile_lock import acquire_profile_lock, inspect_profile_lock
from yt_hw.adapters.yuketang import browser_session as browser_session_module
from yt_hw.domain.errors import SessionUnavailable
from yt_hw.interfaces.cli.main import app

runner = CliRunner()

BUNDLED = "/home/test/.cache/ms-playwright/chromium-1260/chrome-linux64/chrome"
OLD_DOCTOR_KEYS = {
    "home",
    "database_ok",
    "browser_ok",
    "session_ok",
    "session_error",
    "selected_course",
    "pending_confirmations",
    "unresolved_attempts",
}
NEW_DOCTOR_KEYS = {
    "state_dir_writable",
    "state_dir_error",
    "browser_channel_requested",
    "browser_channel_resolved",
    "browser_executable",
    "browser_version",
    "playwright_chromium_available",
    "playwright_chromium_path",
    "display",
    "wayland_display",
    "profile_lock",
}


@pytest.fixture(autouse=True)
def _clean_browser_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "YT_HW_BROWSER_CHANNEL",
        "YT_HW_HEADLESS",
        "YT_HW_BASE_URL",
        "YT_HW_LLM_API_KEY",
        "YT_HW_LLM_BASE_URL",
        "YT_HW_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def _combined_output(result: Any) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _fake_environment(requested: str = "auto", *, resolved: bool = True) -> BrowserEnvironment:
    if resolved:
        resolution: BrowserResolution | None = BrowserResolution(
            requested=requested,
            channel="chromium",
            source="auto",
            executable=BUNDLED,
            launch_channel=None,
            launch_executable=None,
            version="161.0.8219.4",
        )
        error: str | None = None
    else:
        resolution = None
        error = "无法启动专用浏览器会话；未找到可用的 Chromium 系浏览器"
    return BrowserEnvironment(
        channel_requested=requested,
        resolution=resolution,
        resolution_error=error,
        playwright_chromium_available=resolved,
        playwright_chromium_path=BUNDLED if resolved else None,
        display=":0",
        wayland_display=None,
    )


def _patch_inspector(monkeypatch: pytest.MonkeyPatch, *, resolved: bool = True) -> None:
    def inspect(requested: str = "auto", **kwargs: Any) -> BrowserEnvironment:
        return _fake_environment(requested, resolved=resolved)

    monkeypatch.setattr(bootstrap, "inspect_browser_environment", inspect)


class _FailingSession:
    instances: ClassVar[list[_FailingSession]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs
        self.closed = False
        self.__class__.instances.append(self)

    def start(self) -> None:
        raise SessionUnavailable("无法启动专用浏览器会话；未找到可用的 Chromium 系浏览器")

    def close(self) -> None:
        self.closed = True


class _FakeSession:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs
        self.closed = False
        self.resolution = BrowserResolution(
            requested="auto",
            channel="chromium",
            source="auto",
            executable=BUNDLED,
            version="161.0.8219.4",
        )

    def start(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeGateway:
    def __init__(self, *, check_session: bool) -> None:
        self.check_session_value = check_session
        self.ensure_ready_calls = 0

    def ensure_ready(self) -> None:
        self.ensure_ready_calls += 1

    def check_session(self) -> bool:
        return self.check_session_value


def _patch_healthy_browser(monkeypatch: pytest.MonkeyPatch, *, check_session: bool) -> None:
    monkeypatch.setattr(bootstrap, "BrowserSession", _FakeSession)

    def gateway_factory(**kwargs: Any) -> _FakeGateway:
        return _FakeGateway(check_session=check_session)

    monkeypatch.setattr(bootstrap, "YuketangClient", gateway_factory)


def _payload(result: Any) -> Any:
    return json.loads(result.stdout)


def test_doctor_json_on_empty_writable_home_keeps_old_fields_and_adds_browser_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    _patch_inspector(monkeypatch, resolved=True)
    _FailingSession.instances.clear()
    monkeypatch.setattr(bootstrap, "BrowserSession", _FailingSession)

    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 1, _combined_output(result)
    payload = _payload(result)
    assert OLD_DOCTOR_KEYS.issubset(payload)
    assert NEW_DOCTOR_KEYS.issubset(payload)
    assert payload["home"] == str(home.resolve())
    assert payload["database_ok"] is True
    assert payload["browser_ok"] is False
    assert payload["session_ok"] is False
    assert "未找到可用的 Chromium 系浏览器" in payload["session_error"]
    assert payload["selected_course"] is None
    assert payload["pending_confirmations"] == 0
    assert payload["unresolved_attempts"] == 0
    assert payload["state_dir_writable"] is True
    assert payload["state_dir_error"] is None
    assert payload["browser_channel_requested"] == "auto"
    assert payload["browser_channel_resolved"] == "chromium"
    assert payload["browser_executable"] == BUNDLED
    assert payload["browser_version"] == "161.0.8219.4"
    assert payload["playwright_chromium_available"] is True
    assert payload["playwright_chromium_path"] == BUNDLED
    assert payload["display"] == ":0"
    assert payload["wayland_display"] is None
    assert payload["profile_lock"] is None
    assert (home / "state.db").exists()
    assert not (home / "chrome-profile").exists()
    assert len(_FailingSession.instances) == 1
    session = _FailingSession.instances[0]
    assert session.kwargs["headless"] is True
    assert session.kwargs["channel"] == "auto"
    assert session.closed is True


def test_doctor_json_reports_configured_channel_and_no_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    monkeypatch.setenv("YT_HW_BROWSER_CHANNEL", "chromium")
    _patch_inspector(monkeypatch, resolved=False)
    monkeypatch.setattr(bootstrap, "BrowserSession", _FailingSession)

    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 1, _combined_output(result)
    payload = _payload(result)
    assert payload["browser_channel_requested"] == "chromium"
    assert payload["browser_channel_resolved"] is None
    assert payload["browser_executable"] is None
    assert payload["browser_version"] is None
    assert payload["playwright_chromium_available"] is False
    assert payload["playwright_chromium_path"] is None
    assert "未找到可用的 Chromium 系浏览器" in payload["session_error"]


def test_doctor_json_unwritable_file_home_still_produces_structured_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("file, not a state home", encoding="utf-8")
    monkeypatch.setenv("YT_HW_HOME", str(blocked))
    _patch_inspector(monkeypatch, resolved=True)

    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 1, _combined_output(result)
    payload = _payload(result)
    assert OLD_DOCTOR_KEYS.issubset(payload)
    assert NEW_DOCTOR_KEYS.issubset(payload)
    assert payload["home"] == str(blocked.resolve())
    assert payload["state_dir_writable"] is False
    assert "状态目录不可写" in payload["state_dir_error"]
    assert payload["database_ok"] is False
    assert payload["browser_ok"] is False
    assert payload["session_ok"] is False
    assert payload["session_error"].startswith("状态目录不可写，未启动浏览器会话")
    assert payload["browser_channel_requested"] == "auto"
    assert payload["browser_channel_resolved"] == "chromium"
    assert payload["browser_executable"] == BUNDLED
    assert payload["browser_version"] == "161.0.8219.4"
    assert payload["playwright_chromium_available"] is True
    assert payload["display"] == ":0"
    assert payload["profile_lock"] is None
    assert payload["selected_course"] is None
    assert payload["pending_confirmations"] == 0
    assert payload["unresolved_attempts"] == 0
    assert blocked.read_text(encoding="utf-8") == "file, not a state home"
    assert not (blocked / "state.db").exists()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="read-only directory semantics differ for Windows/root",
)
def test_doctor_json_readonly_state_dir_still_produces_structured_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "readonly-home"
    home.mkdir()
    home.chmod(stat.S_IRUSR | stat.S_IXUSR)
    monkeypatch.setenv("YT_HW_HOME", str(home))
    _patch_inspector(monkeypatch, resolved=True)
    try:
        result = runner.invoke(app, ["doctor", "--json"])
        assert result.exit_code == 1, _combined_output(result)
        payload = _payload(result)
        assert payload["state_dir_writable"] is False
        assert payload["state_dir_error"] is not None
        assert "状态目录不可写" in payload["state_dir_error"]
        assert "Traceback" not in _combined_output(result)
        assert payload["database_ok"] is False
        assert payload["browser_ok"] is False
        assert payload["session_ok"] is False
        assert payload["browser_channel_resolved"] == "chromium"
        assert list(home.iterdir()) == []
    finally:
        home.chmod(stat.S_IRWXU)


def test_doctor_human_output_on_unwritable_home_explains_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("file", encoding="utf-8")
    monkeypatch.setenv("YT_HW_HOME", str(blocked))
    _patch_inspector(monkeypatch, resolved=True)

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    output = _combined_output(result)
    assert "状态目录：" + str(blocked.resolve()) in output
    assert "状态目录可写：否" in output
    assert "状态目录说明：状态目录不可写" in output
    assert "修复建议：将 YT_HW_HOME 设置为可写目录后重试。" in output
    assert "SQLite：异常" in output
    assert "浏览器：不可用" in output
    assert "浏览器通道：请求 auto｜解析 chromium" in output
    assert f"浏览器可执行文件：{BUNDLED}（版本 161.0.8219.4）" in output
    assert "Playwright 自带 Chromium：可用" in output
    assert "图形显示：DISPLAY=:0｜WAYLAND_DISPLAY=未设置" in output
    assert "登录 profile 锁：无" in output
    assert "会话说明：状态目录不可写，未启动浏览器会话" in output
    assert "错误：" not in output
    assert "Traceback" not in output


def test_doctor_human_output_renders_browser_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    _patch_inspector(monkeypatch, resolved=True)
    monkeypatch.setattr(bootstrap, "BrowserSession", _FailingSession)

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    output = _combined_output(result)
    assert "状态目录可写：是" in output
    assert "SQLite：正常" in output
    assert "浏览器：不可用" in output
    assert "浏览器通道：请求 auto｜解析 chromium" in output
    assert f"浏览器可执行文件：{BUNDLED}（版本 161.0.8219.4）" in output
    assert "Playwright 自带 Chromium：可用" in output
    assert "图形显示：DISPLAY=:0｜WAYLAND_DISPLAY=未设置" in output
    assert "登录 profile 锁：无" in output
    assert "登录态：无效" in output
    assert "会话说明：无法启动专用浏览器会话" in output
    assert "错误：" not in output


def test_doctor_json_healthy_browser_but_logged_out_returns_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    _patch_inspector(monkeypatch, resolved=True)
    _patch_healthy_browser(monkeypatch, check_session=False)

    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 2, _combined_output(result)
    payload = _payload(result)
    assert payload["database_ok"] is True
    assert payload["browser_ok"] is True
    assert payload["session_ok"] is False
    assert payload["session_error"] == "登录态检查未通过；请运行 yt-hw login"
    assert payload["browser_channel_resolved"] == "chromium"
    assert payload["profile_lock"] is None


def test_doctor_json_healthy_browser_and_session_returns_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    _patch_inspector(monkeypatch, resolved=True)
    _patch_healthy_browser(monkeypatch, check_session=True)

    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, _combined_output(result)
    payload = _payload(result)
    assert payload["database_ok"] is True
    assert payload["browser_ok"] is True
    assert payload["session_ok"] is True
    assert payload["session_error"] is None
    assert payload["browser_channel_resolved"] == "chromium"


def test_doctor_reports_profile_lock_held_by_free_session_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    _patch_inspector(monkeypatch, resolved=True)
    profile_dir = home / "chrome-profile"
    lock = acquire_profile_lock(profile_dir, owner="free", session_id="sid-held")
    try:
        result = runner.invoke(app, ["doctor", "--json"])
        assert result.exit_code == 1, _combined_output(result)
        payload = _payload(result)
        assert payload["database_ok"] is True
        assert payload["browser_ok"] is False
        assert payload["session_ok"] is False
        assert "自由模式" in payload["session_error"]
        assert "sid-held" in payload["session_error"]
        assert payload["profile_lock"] == {
            "pid": os.getpid(),
            "owner": "free",
            "session_id": "sid-held",
            "started_at": lock.info.started_at,
        }
        # Doctor must never release or overwrite someone else's live lock.
        still_locked = inspect_profile_lock(profile_dir)
        assert still_locked is not None
        assert still_locked.session_id == "sid-held"
    finally:
        lock.release()

    monkeypatch.setattr(bootstrap, "BrowserSession", _FailingSession)
    human = runner.invoke(app, ["doctor"])
    assert human.exit_code == 1
    assert "登录 profile 锁：无" in _combined_output(human)


def test_doctor_rejects_invalid_browser_channel_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("YT_HW_HOME", str(home))
    monkeypatch.setenv("YT_HW_BROWSER_CHANNEL", "firefox")
    _patch_inspector(monkeypatch, resolved=True)

    json_result = runner.invoke(app, ["doctor", "--json"])
    assert json_result.exit_code == 1, _combined_output(json_result)
    payload = _payload(json_result)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ConfigError"
    message = payload["error"]["message"]
    for value in ("auto", "chrome", "chromium", "msedge"):
        assert value in message
    assert not home.exists()

    human_result = runner.invoke(app, ["doctor"])
    assert human_result.exit_code == 1
    output = _combined_output(human_result)
    assert "错误：" in output
    assert "YT_HW_BROWSER_CHANNEL" in output
    assert "Traceback" not in output


def test_unwritable_home_fails_fast_for_regular_and_free_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("file", encoding="utf-8")
    monkeypatch.setenv("YT_HW_HOME", str(blocked))
    for name in (
        "YT_HW_BROWSER_CHANNEL",
        "YT_HW_LLM_API_KEY",
        "YT_HW_LLM_BASE_URL",
        "YT_HW_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)

    def fail_login(*args: Any, **kwargs: Any) -> bool:
        raise AssertionError("login must fail before touching the browser")

    monkeypatch.setattr(
        browser_session_module.BrowserSession,
        "interactive_login",
        classmethod(fail_login),
    )

    for command in (
        ["free", "open", "--json"],
        ["report", "--json"],
        ["login", "--json"],
    ):
        result = runner.invoke(app, command)
        assert result.exit_code == 1, (command, _combined_output(result))
        payload = _payload(result)
        assert payload["ok"] is False
        assert payload["error"]["type"] == "ConfigError"
        assert "状态目录不可写" in payload["error"]["message"]
        assert "Traceback" not in _combined_output(result)
        assert blocked.read_text(encoding="utf-8") == "file"

    human = runner.invoke(app, ["login"])
    assert human.exit_code == 1
    assert "错误：" in _combined_output(human)
    assert "状态目录不可写" in _combined_output(human)
    assert "即将打开可见浏览器窗口" not in _combined_output(human)


def test_login_uses_browser_neutral_copy_and_reports_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    seen: list[dict[str, Any]] = []

    def fake_login(cls: type, *args: Any, **kwargs: Any) -> bool:
        seen.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.setattr(
        browser_session_module.BrowserSession,
        "interactive_login",
        classmethod(fake_login),
    )

    result = runner.invoke(app, ["login"])
    assert result.exit_code == 0, _combined_output(result)
    output = _combined_output(result)
    assert "即将打开可见浏览器窗口，请扫码登录雨课堂。登录成功后会自动检测并关闭窗口。" in output
    assert "本工具不会绕过滑块或验证码；若出现验证，请在窗口内手动完成。" in output
    assert "登录成功，已保存专用浏览器资料。" in output
    assert "Chrome" not in output
    assert len(seen) == 1
    assert seen[0]["kwargs"]["channel"] == "auto"
    assert seen[0]["kwargs"]["timeout_s"] == 900


def test_login_json_failure_returns_2_without_human_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YT_HW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        browser_session_module.BrowserSession,
        "interactive_login",
        classmethod(lambda cls, *args, **kwargs: False),
    )

    result = runner.invoke(app, ["login", "--json"])
    assert result.exit_code == 2, _combined_output(result)
    assert _payload(result) == {"ok": False, "logged_in": False}
    assert "即将打开" not in result.stdout
