"""Linux P0 smoke checks: auto browser channel, state home, doctor, copy and locks.

Offline tests drive the real CLI in subprocesses with an isolated ``YT_HW_HOME``
and an empty working directory, so personal state is never touched and any CWD
fallback is visible.  ``live`` tests launch the resolved browser and reach
Yuketang; the default suite excludes them via ``-m 'not live'``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from yt_hw.adapters.browser_env import inspect_browser_environment
from yt_hw.adapters.profile_lock import acquire_profile_lock
from yt_hw.config import (
    ALLOWED_BROWSER_CHANNELS,
    DEFAULT_BROWSER_CHANNEL,
    ensure_writable_state_dir,
    load_config,
    validate_browser_channel,
)
from yt_hw.domain.errors import ConfigError

_SYSTEM_BROWSER_PATHS = (
    "/opt/google/chrome/chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)
_SYSTEM_BROWSER_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "microsoft-edge",
    "microsoft-edge-stable",
    "chromium",
    "chromium-browser",
)
_CHROME_ONLY_WORDING = (
    "仅支持Chrome",
    "只支持Chrome",
    "只支持GoogleChrome",
    "需要GoogleChrome",
    "必须安装GoogleChrome",
    "请确认已安装GoogleChrome",
    "专用Chrome",
    "Chrome窗口",
    "Chrome会话",
)


def _has_system_browser() -> bool:
    if sys.platform == "darwin":
        return any(
            Path(path).exists()
            for path in (
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
            )
        )
    if os.name == "nt":
        roots = (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        )
        relatives = (
            Path("Google/Chrome/Application/chrome.exe"),
            Path("Microsoft/Edge/Application/msedge.exe"),
            Path("Chromium/Application/chrome.exe"),
        )
        return any(root and (Path(root) / rel).exists() for root in roots for rel in relatives)
    if any(Path(path).exists() for path in _SYSTEM_BROWSER_PATHS):
        return True
    return any(shutil.which(name) for name in _SYSTEM_BROWSER_NAMES)


def _bundled_chromium_available() -> bool:
    try:
        return inspect_browser_environment("chromium").playwright_chromium_available
    except Exception:
        return False


def _squash(text: str) -> str:
    return "".join(text.split())


def _run_cli(
    args: list[str],
    *,
    home: Path,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[subprocess.CompletedProcess[str], float]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("YT_HW_")}
    env["YT_HW_HOME"] = str(home)
    env["NO_COLOR"] = "1"
    env["COLUMNS"] = "200"
    # Windows CI 的系统代码页不是 UTF-8：强制子进程按 UTF-8 解码/输出，避免中文
    # 人类可读输出与 --json 载荷在管道里被 cp1252 破坏（父进程固定 encoding="utf-8"）。
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "yt_hw.interfaces.cli.main", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(
            f"命令超时（{timeout:.0f}s）：{args}\nstdout={exc.stdout!r}\nstderr={exc.stderr!r}",
            pytrace=False,
        )
    return proc, time.monotonic() - started


def _payload(proc: subprocess.CompletedProcess[str]) -> dict[str, object]:
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        pytest.fail(
            f"stdout 不是合法 JSON：{exc}\nstdout={proc.stdout!r}\nstderr={proc.stderr!r}",
            pytrace=False,
        )
    assert isinstance(data, dict)
    return data


def _assert_no_traceback(proc: subprocess.CompletedProcess[str]) -> None:
    combined = proc.stdout + proc.stderr
    for marker in (
        "Traceback (most recent call last)",
        "During handling of the above exception",
        "playwright._impl",
    ):
        assert marker not in combined, f"不应泄漏内部堆栈（{marker!r}）：\n{combined}"


def _assert_clean_cwd(cwd: Path) -> None:
    assert list(cwd.iterdir()) == [], f"CLI 不应在 CWD 写入文件：{list(cwd.iterdir())}"


def _assert_empty_dir(directory: Path) -> None:
    assert list(directory.iterdir()) == [], f"目录不应被写入：{list(directory.iterdir())}"


@pytest.fixture()
def isolated(tmp_path: Path) -> tuple[Path, Path]:
    home = (tmp_path / "state-home").resolve()
    cwd = (tmp_path / "cwd").resolve()
    cwd.mkdir()
    return home, cwd


@pytest.fixture()
def readonly_home(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    home = (tmp_path / "state-home").resolve()
    cwd = (tmp_path / "cwd").resolve()
    cwd.mkdir()
    home.mkdir()
    if os.name != "posix":
        pytest.skip("只读目录语义仅在 POSIX 上构造")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root 会绕过目录权限位；请用文件型 YT_HW_HOME 场景验证不可写")
    home.chmod(0o500)
    try:
        yield home, cwd
    finally:
        home.chmod(0o700)


def test_browser_channel_defaults_and_validation(tmp_path: Path) -> None:
    unused_home = str(tmp_path / "unused-home")
    config = load_config({"YT_HW_HOME": unused_home})
    assert DEFAULT_BROWSER_CHANNEL == "auto"
    assert config.browser_channel == "auto"
    assert set(ALLOWED_BROWSER_CHANNELS) == {"auto", "chrome", "chromium", "msedge"}
    assert validate_browser_channel(" Chromium ") == "chromium"

    with pytest.raises(ConfigError) as excinfo:
        load_config({"YT_HW_HOME": unused_home, "YT_HW_BROWSER_CHANNEL": "firefox"})
    message = str(excinfo.value)
    assert "YT_HW_BROWSER_CHANNEL" in message
    assert "firefox" in message
    for value in ("auto", "chrome", "chromium", "msedge"):
        assert value in message


def test_auto_channel_resolves_installed_or_bundled_chromium() -> None:
    environment = inspect_browser_environment("auto")
    if environment.resolution is None:
        pytest.skip(
            f"当前环境无系统浏览器且未安装 Playwright 自带 Chromium：{environment.resolution_error}"
        )
    resolution = environment.resolution
    assert resolution.requested == "auto"
    assert resolution.channel in {"chrome", "msedge", "chromium"}
    assert resolution.executable is not None and Path(resolution.executable).exists()
    if not _has_system_browser():
        assert resolution.channel == "chromium"
        assert resolution.source == "auto"
        assert resolution.launch_channel is None
        assert resolution.launch_executable is None
        assert environment.playwright_chromium_available is True
        assert environment.playwright_chromium_path is not None
        assert Path(environment.playwright_chromium_path).exists()


def test_explicit_chromium_resolves_bundled_only() -> None:
    environment = inspect_browser_environment("chromium")
    if not environment.playwright_chromium_available:
        pytest.skip("Playwright 自带 Chromium 未安装，无法验证显式 chromium 通道")
    assert environment.resolution is not None, environment.resolution_error
    resolution = environment.resolution
    assert resolution.requested == "chromium"
    assert resolution.channel == "chromium"
    assert resolution.source == "explicit"
    assert resolution.launch_channel is None
    assert resolution.launch_executable is None
    assert resolution.executable is not None and Path(resolution.executable).exists()


def test_ensure_writable_state_dir_rejects_unwritable_home(tmp_path: Path) -> None:
    target = (tmp_path / "state-home").resolve()
    ensure_writable_state_dir(target)
    assert target.is_dir()
    assert list(target.iterdir()) == []

    blocker = (tmp_path / "state-file").resolve()
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        ensure_writable_state_dir(blocker)
    message = str(excinfo.value)
    assert "状态目录不可写" in message
    assert str(blocker) in message
    assert "YT_HW_HOME" in message
    assert "不会回退到当前目录" in message
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_doctor_json_on_readonly_home_is_flat_report(readonly_home: tuple[Path, Path]) -> None:
    home, cwd = readonly_home
    proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert payload["home"] == str(home)
    assert payload["state_dir_writable"] is False
    state_error = payload["state_dir_error"]
    assert isinstance(state_error, str)
    assert "状态目录不可写" in state_error
    assert str(home) in state_error
    assert "YT_HW_HOME" in state_error
    assert "不会回退到当前目录" in state_error
    assert payload["database_ok"] is False
    assert payload["browser_ok"] is False
    assert payload["session_ok"] is False
    session_error = payload["session_error"]
    assert isinstance(session_error, str)
    assert "状态目录不可写" in session_error
    assert "未启动浏览器会话" in session_error
    assert payload["selected_course"] is None
    assert payload["pending_confirmations"] == 0
    assert payload["unresolved_attempts"] == 0
    assert payload["browser_channel_requested"] == "auto"
    assert payload["profile_lock"] is None
    assert payload["display"] == (os.environ.get("DISPLAY") or None)
    assert payload["wayland_display"] == (os.environ.get("WAYLAND_DISPLAY") or None)
    if _has_system_browser() or _bundled_chromium_available():
        assert payload["browser_channel_resolved"] in {"chrome", "msedge", "chromium"}
        executable = payload["browser_executable"]
        assert isinstance(executable, str) and Path(executable).exists()
        if not _has_system_browser():
            assert payload["browser_channel_resolved"] == "chromium"
            assert payload["playwright_chromium_available"] is True
            bundled = payload["playwright_chromium_path"]
            assert isinstance(bundled, str) and Path(bundled).exists()
        if sys.platform.startswith("linux"):
            assert payload["browser_version"], "Linux 上自带 Chromium 版本应可探测"
    else:
        assert payload["browser_channel_resolved"] is None
        assert payload["browser_executable"] is None
        assert payload["browser_version"] is None
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_doctor_human_on_readonly_home_prints_report(readonly_home: tuple[Path, Path]) -> None:
    home, cwd = readonly_home
    proc, elapsed = _run_cli(["doctor"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "状态目录可写：否" in proc.stdout
    assert "状态目录说明" in proc.stdout
    assert "修复建议" in proc.stdout
    assert "YT_HW_HOME" in proc.stdout
    assert "错误：" not in proc.stderr
    assert "会话说明：状态目录不可写" in proc.stdout
    assert "浏览器通道：请求 auto｜解析 " in proc.stdout
    assert "浏览器可执行文件：" in proc.stdout
    if _bundled_chromium_available():
        assert "Playwright 自带 Chromium：可用（" in proc.stdout
    else:
        assert "Playwright 自带 Chromium：不可用（" in proc.stdout
    display = os.environ.get("DISPLAY") or "未设置"
    wayland = os.environ.get("WAYLAND_DISPLAY") or "未设置"
    assert f"图形显示：DISPLAY={display}｜WAYLAND_DISPLAY={wayland}" in proc.stdout
    assert "登录 profile 锁：无" in proc.stdout
    assert "登录态：无效" in proc.stdout
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_doctor_unwritable_home_with_explicit_chrome_merges_errors(
    readonly_home: tuple[Path, Path],
) -> None:
    home, cwd = readonly_home
    if _has_system_browser():
        pytest.skip("本机已安装系统浏览器，显式 chrome 缺失分支不成立")
    env = {"YT_HW_BROWSER_CHANNEL": "chrome"}
    proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, extra_env=env, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["state_dir_writable"] is False
    assert payload["browser_channel_requested"] == "chrome"
    assert payload["browser_channel_resolved"] is None
    assert payload["browser_executable"] is None
    assert payload["browser_version"] is None
    assert payload["browser_ok"] is False
    session_error = payload["session_error"]
    assert isinstance(session_error, str)
    assert session_error.startswith("状态目录不可写，未启动浏览器会话；")
    assert "YT_HW_BROWSER_CHANNEL=chrome" in session_error
    assert "未找到 Google Chrome" in session_error
    assert "已检查" in session_error
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)

    human, _ = _run_cli(["doctor"], home=home, cwd=cwd, extra_env=env, timeout=20)
    _assert_no_traceback(human)
    assert human.returncode == 1
    assert "状态目录可写：否" in human.stdout
    assert "浏览器通道：请求 chrome｜解析 未解析" in human.stdout
    assert "浏览器可执行文件：未找到" in human.stdout
    assert "会话说明：状态目录不可写，未启动浏览器会话；" in human.stdout
    assert "YT_HW_BROWSER_CHANNEL=chrome" in human.stdout
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_free_open_unwritable_home_checks_state_before_browser(
    readonly_home: tuple[Path, Path],
) -> None:
    home, cwd = readonly_home
    env = {"YT_HW_BROWSER_CHANNEL": "chrome"}
    proc, elapsed = _run_cli(
        ["free", "open", "--json"], home=home, cwd=cwd, extra_env=env, timeout=20
    )
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "ConfigError", error
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith(f"状态目录不可写：{home}")
    assert "YT_HW_BROWSER_CHANNEL=chrome" not in message
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_doctor_json_ignores_stale_lock_without_modifying_it(
    readonly_home: tuple[Path, Path],
) -> None:
    home, cwd = readonly_home
    if not sys.platform.startswith("linux"):
        pytest.skip("通过 /proc 挑选未使用 PID 仅适用于 Linux")
    dead_pid = next(
        (pid for pid in range(2_000_000, 2_000_100) if not Path(f"/proc/{pid}").exists()),
        None,
    )
    if dead_pid is None:
        pytest.skip("无法找到未使用 PID 构造陈旧锁")
    home.chmod(0o700)
    lock_path = home / "chrome-profile.lock"
    stale = (
        '{"version":1,"pid":' + str(dead_pid) + ',"owner":"default","session_id":null,'
        '"started_at":"2026-01-01T00:00:00.000Z","token":"stale-token"}'
    )
    lock_path.write_text(stale, encoding="utf-8")
    home.chmod(0o500)
    proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["profile_lock"] is None
    assert payload["state_dir_writable"] is False
    environment = inspect_browser_environment("auto")
    expected_session_error = "状态目录不可写，未启动浏览器会话"
    if environment.resolution is None:
        expected_session_error = f"{expected_session_error}；{environment.resolution_error}"
    assert payload["session_error"] == expected_session_error
    assert lock_path.read_text(encoding="utf-8") == stale
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_doctor_json_on_file_home_is_flat_report(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    home.write_text("not a directory", encoding="utf-8")
    proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert payload["home"] == str(home)
    assert payload["state_dir_writable"] is False
    state_error = payload["state_dir_error"]
    assert isinstance(state_error, str)
    assert "状态目录不可写" in state_error
    assert str(home) in state_error
    assert "YT_HW_HOME" in state_error
    assert "不会回退到当前目录" in state_error
    assert payload["database_ok"] is False
    assert payload["browser_ok"] is False
    assert payload["session_ok"] is False
    assert payload["profile_lock"] is None
    assert home.read_text(encoding="utf-8") == "not a directory"
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_free_open_json_on_readonly_home_fails_fast(readonly_home: tuple[Path, Path]) -> None:
    home, cwd = readonly_home
    proc, elapsed = _run_cli(["free", "open", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "ConfigError"
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith(f"状态目录不可写：{home}")
    assert "请将 YT_HW_HOME 设置为可写目录后重试" in message
    assert "不会回退到当前目录" in message
    assert "Chrome" not in message
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_free_open_human_on_readonly_home_prints_error(readonly_home: tuple[Path, Path]) -> None:
    home, cwd = readonly_home
    proc, elapsed = _run_cli(["free", "open"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert proc.stdout == ""
    assert "错误：" in proc.stderr
    assert "状态目录不可写" in proc.stderr
    assert "YT_HW_HOME" in proc.stderr
    assert "不会回退到当前目录" in proc.stderr
    assert elapsed < 8.0
    _assert_empty_dir(home)
    _assert_clean_cwd(cwd)


def test_free_open_json_on_file_home_fails_fast(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    home.write_text("not a directory", encoding="utf-8")
    proc, elapsed = _run_cli(["free", "open", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "ConfigError"
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith(f"状态目录不可写：{home}")
    assert "YT_HW_HOME" in message
    assert "不会回退到当前目录" in message
    assert home.read_text(encoding="utf-8") == "not a directory"
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_invalid_browser_channel_fails_before_report_or_state(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    env = {"YT_HW_BROWSER_CHANNEL": "firefox"}
    proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, extra_env=env, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "ConfigError"
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith("YT_HW_BROWSER_CHANNEL 只能是 auto、chrome、chromium、msedge")
    assert "firefox" in message
    assert not home.exists()
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)

    human, _ = _run_cli(["doctor"], home=home, cwd=cwd, extra_env=env, timeout=20)
    _assert_no_traceback(human)
    assert human.returncode == 1
    assert human.stdout == ""
    assert "错误：" in human.stderr
    assert "YT_HW_BROWSER_CHANNEL" in human.stderr
    assert not home.exists()
    _assert_clean_cwd(cwd)


@pytest.mark.skipif(
    _has_system_browser(),
    reason="本机已安装系统 Chrome/Edge/Chromium，显式 chrome 缺失场景不成立",
)
def test_explicit_chrome_without_install_reports_checked_paths(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    proc, elapsed = _run_cli(
        ["doctor", "--json"],
        home=home,
        cwd=cwd,
        extra_env={"YT_HW_BROWSER_CHANNEL": "chrome"},
        timeout=20,
    )
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert payload["browser_channel_requested"] == "chrome"
    assert payload["browser_channel_resolved"] is None
    assert payload["browser_executable"] is None
    assert payload["browser_ok"] is False
    assert payload["database_ok"] is True
    session_error = payload["session_error"]
    assert isinstance(session_error, str)
    assert "YT_HW_BROWSER_CHANNEL=chrome" in session_error
    assert "未找到" in session_error
    assert "已检查" in session_error
    assert "playwright install chromium" in session_error
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_explicit_chromium_missing_does_not_fall_back_to_auto_or_system(
    isolated: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    home, cwd = isolated
    empty_browsers = (tmp_path / "empty-ms-playwright").resolve()
    empty_browsers.mkdir()
    proc, elapsed = _run_cli(
        ["doctor", "--json"],
        home=home,
        cwd=cwd,
        extra_env={
            "YT_HW_BROWSER_CHANNEL": "chromium",
            "PLAYWRIGHT_BROWSERS_PATH": str(empty_browsers),
        },
        timeout=20,
    )
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert payload["browser_channel_requested"] == "chromium"
    assert payload["browser_channel_resolved"] is None
    assert payload["browser_executable"] is None
    assert payload["browser_ok"] is False
    assert payload["playwright_chromium_available"] is False
    assert payload["database_ok"] is True
    session_error = payload["session_error"]
    assert isinstance(session_error, str)
    # 即使 auto 在本机可回退到系统浏览器，显式 chromium 也只认自带 Chromium。
    assert "YT_HW_BROWSER_CHANNEL=chromium" in session_error
    assert "playwright install chromium" in session_error
    assert str(empty_browsers) in session_error
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


@pytest.mark.skipif(
    _has_system_browser(),
    reason="本机已安装系统浏览器，auto 仍可解析系统浏览器",
)
def test_auto_without_any_browser_reports_actionable_error(
    isolated: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    home, cwd = isolated
    empty_browsers = (tmp_path / "empty-ms-playwright").resolve()
    empty_browsers.mkdir()
    proc, elapsed = _run_cli(
        ["doctor", "--json"],
        home=home,
        cwd=cwd,
        extra_env={
            "YT_HW_BROWSER_CHANNEL": "auto",
            "PLAYWRIGHT_BROWSERS_PATH": str(empty_browsers),
        },
        timeout=20,
    )
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["browser_channel_requested"] == "auto"
    assert payload["browser_channel_resolved"] is None
    assert payload["browser_ok"] is False
    assert payload["database_ok"] is True
    session_error = payload["session_error"]
    assert isinstance(session_error, str)
    assert "未找到可用的 Chromium 系浏览器" in session_error
    assert "playwright install chromium" in session_error
    assert "YT_HW_BROWSER_CHANNEL" in session_error
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_free_open_explicit_chromium_missing_fails_fast_with_actionable_error(
    isolated: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    home, cwd = isolated
    empty_browsers = (tmp_path / "empty-ms-playwright").resolve()
    empty_browsers.mkdir()
    proc, elapsed = _run_cli(
        ["free", "open", "--json"],
        home=home,
        cwd=cwd,
        extra_env={
            "YT_HW_BROWSER_CHANNEL": "chromium",
            "PLAYWRIGHT_BROWSERS_PATH": str(empty_browsers),
        },
        timeout=25,
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "FreeModeError"
    message = error["message"]
    assert isinstance(message, str)
    assert "YT_HW_BROWSER_CHANNEL=chromium" in message
    assert "playwright install chromium" in message
    assert "BrowserResolutionError:" in message, message[:160]
    assert "完整日志：" in message and "broker.log" in message
    assert "\ufffd" not in message, f"日志尾部不应出现乱码替换字符：{message[:120]!r}"
    assert message.startswith("自由模式会话启动失败（退出码 1）："), message[:80]
    # 用户可见失败信息只保留 broker 的简洁失败行，不泄漏内部堆栈；
    # 原始 traceback 仍应保留在 broker.log 里供排查。
    assert "Traceback" not in message and "raceback" not in message, message
    assert '".py", line' not in message, message
    assert (home / "free" / "broker.log").is_file()
    broker_log = (home / "free" / "broker.log").read_text(encoding="utf-8", errors="replace")
    assert "Traceback (most recent call last)" in broker_log
    assert "session " in broker_log and "failed: BrowserResolutionError:" in broker_log
    assert elapsed < 15.0, f"显式通道缺失应立即失败，实际耗时 {elapsed:.2f}s"
    assert not (home / "chrome-profile.lock").exists()
    _assert_clean_cwd(cwd)


@pytest.mark.skipif(
    _has_system_browser(),
    reason="本机已安装系统 Chrome/Edge/Chromium，显式 chrome 缺失场景不成立",
)
def test_free_open_missing_system_chrome_reports_concise_failure_without_traceback(
    isolated: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    home, cwd = isolated
    empty_browsers = (tmp_path / "empty-ms-playwright").resolve()
    empty_browsers.mkdir()
    proc, elapsed = _run_cli(
        ["free", "open", "--json"],
        home=home,
        cwd=cwd,
        extra_env={
            "YT_HW_BROWSER_CHANNEL": "chrome",
            "PLAYWRIGHT_BROWSERS_PATH": str(empty_browsers),
        },
        timeout=25,
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "FreeModeError"
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith("自由模式会话启动失败（退出码 1）："), message[:80]
    assert "BrowserResolutionError:" in message, message[:160]
    assert "YT_HW_BROWSER_CHANNEL=chrome" in message
    assert "未找到 Google Chrome" in message
    assert "playwright install chromium" in message
    assert "完整日志：" in message and "broker.log" in message
    assert "\ufffd" not in message, f"日志尾部不应出现乱码替换字符：{message[:120]!r}"
    assert "Traceback" not in message and "raceback" not in message, message
    assert '".py", line' not in message, message
    broker_log = (home / "free" / "broker.log").read_text(encoding="utf-8", errors="replace")
    assert "Traceback (most recent call last)" in broker_log
    assert "session " in broker_log and "failed: BrowserResolutionError:" in broker_log
    assert elapsed < 15.0, f"显式 chrome 缺失应立即失败，实际耗时 {elapsed:.2f}s"
    assert not (home / "chrome-profile.lock").exists()
    _assert_clean_cwd(cwd)


def test_free_open_refuses_profile_lock_held_by_default_mode(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    lock = acquire_profile_lock(home / "chrome-profile", owner="default")
    try:
        proc, elapsed = _run_cli(["free", "open", "--json"], home=home, cwd=cwd, timeout=20)
        remaining = sorted(path.name for path in home.iterdir())
        sessions_dir = home / "free" / "sessions"
        session_entries = sorted(sessions_dir.iterdir()) if sessions_dir.is_dir() else []
        broker_log = (home / "free" / "broker.log").exists()
    finally:
        lock.release()
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "FreeModeError"
    message = error["message"]
    assert isinstance(message, str)
    assert "登录 profile 正被默认模式占用" in message
    assert f"PID {os.getpid()}" in message
    assert "等待该命令结束" in message
    assert "yt-hw free open" in message
    assert "chrome-profile.lock" in remaining
    assert set(remaining) <= {"chrome-profile.lock", "free"}
    assert session_entries == []
    assert broker_log is False
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_free_open_refuses_profile_lock_held_by_free_mode(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    lock = acquire_profile_lock(home / "chrome-profile", owner="free", session_id="sid-other")
    try:
        proc, elapsed = _run_cli(["free", "open", "--json"], home=home, cwd=cwd, timeout=20)
        session_entries = sorted((home / "free" / "sessions").iterdir())
        broker_log = (home / "free" / "broker.log").exists()
    finally:
        lock.release()
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "FreeModeError"
    message = error["message"]
    assert isinstance(message, str)
    assert "登录 profile 正被自由模式（会话 sid-other）占用" in message
    assert f"PID {os.getpid()}" in message
    assert "yt-hw free close" in message
    assert session_entries == []
    assert broker_log is False
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


@pytest.mark.parametrize(
    ("owner", "session_id", "expected"),
    [
        ("default", None, "正被默认模式占用"),
        ("free", "sid-lock", "正被自由模式（会话 sid-lock）占用"),
    ],
)
def test_doctor_json_reports_live_profile_lock_without_touching_it(
    isolated: tuple[Path, Path],
    owner: str,
    session_id: str | None,
    expected: str,
) -> None:
    home, cwd = isolated
    profile_dir = home / "chrome-profile"
    lock = acquire_profile_lock(profile_dir, owner=owner, session_id=session_id)  # type: ignore[arg-type]
    lock_path = profile_dir.with_name(f"{profile_dir.name}.lock")
    try:
        before = lock_path.read_text(encoding="utf-8")
        proc, elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, timeout=20)
        after = lock_path.read_text(encoding="utf-8")
    finally:
        lock.release()
    _assert_no_traceback(proc)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert expected in str(payload["session_error"])
    assert payload["browser_ok"] is False
    lock_info = payload["profile_lock"]
    assert isinstance(lock_info, dict)
    assert lock_info["pid"] == os.getpid()
    assert lock_info["owner"] == owner
    assert lock_info["session_id"] == session_id
    assert lock_info["started_at"]
    assert "token" not in lock_info
    assert before == after, "doctor 不应修改其他进程持有的 profile 锁"
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


def test_login_help_uses_browser_generic_copy(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    proc, _ = _run_cli(["login", "--help"], home=home, cwd=cwd, timeout=20)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert _squash("打开可见浏览器窗口，由本人扫码登录；本工具不处理验证码。") in _squash(
        proc.stdout
    )
    assert "Chrome" not in proc.stdout + proc.stderr
    assert not home.exists()
    _assert_clean_cwd(cwd)


def test_login_under_profile_lock_prints_browser_generic_copy(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    lock = acquire_profile_lock(home / "chrome-profile", owner="default")
    lock_path = home / "chrome-profile.lock"
    try:
        before = lock_path.read_text(encoding="utf-8")
        proc, elapsed = _run_cli(["login"], home=home, cwd=cwd, timeout=20)
        after = lock_path.read_text(encoding="utf-8")
    finally:
        lock.release()
    _assert_no_traceback(proc)
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "即将打开可见浏览器窗口，请扫码登录雨课堂。登录成功后会自动检测并关闭窗口。" in (
        proc.stdout
    )
    assert "本工具不会绕过滑块或验证码；若出现验证，请在窗口内手动完成。" in proc.stdout
    combined = proc.stdout + proc.stderr
    assert "Chrome" not in combined
    assert "错误：" in proc.stderr
    assert "登录 profile 正被默认模式占用" in proc.stderr
    assert before == after, "login 不应修改其他进程持有的 profile 锁"
    assert elapsed < 10.0
    _assert_clean_cwd(cwd)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="仅 Linux 有可见桌面前置检查")
def test_login_without_headed_display_fails_fast_with_desktop_hint(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    env = {"DISPLAY": "", "WAYLAND_DISPLAY": ""}
    proc, elapsed = _run_cli(["login", "--json"], home=home, cwd=cwd, extra_env=env, timeout=20)
    _assert_no_traceback(proc)
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "SessionUnavailable"
    message = error["message"]
    assert isinstance(message, str)
    assert message.startswith("无法启动专用浏览器会话；当前 Linux 环境未检测到可见图形桌面")
    assert "DISPLAY 和 WAYLAND_DISPLAY 均为空" in message
    assert "yt-hw login" in message
    assert "yt-hw free open" in message
    assert "Chrome" not in message
    assert not (home / "chrome-profile.lock").exists()
    assert not (home / "chrome-profile").exists()
    assert elapsed < 8.0
    _assert_clean_cwd(cwd)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="仅 Linux 有可见桌面前置检查")
def test_free_open_without_headed_display_reports_desktop_hint_and_stays_closed(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    env = {"DISPLAY": "", "WAYLAND_DISPLAY": ""}
    proc, elapsed = _run_cli(
        ["free", "open", "--json"], home=home, cwd=cwd, extra_env=env, timeout=45
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    payload = _payload(proc)
    assert payload["ok"] is False
    error = payload["error"]
    assert isinstance(error, dict)
    assert error["type"] == "FreeModeError"
    message = error["message"]
    assert isinstance(message, str)
    assert "自由模式会话启动失败" in message
    assert "未检测到可见图形桌面" in message
    assert "DISPLAY 和 WAYLAND_DISPLAY 均为空" in message
    assert "yt-hw free open" in message
    assert f"完整日志：{home / 'free' / 'broker.log'}" in message
    broker_log = home / "free" / "broker.log"
    assert broker_log.is_file()
    log_text = broker_log.read_text(encoding="utf-8", errors="replace")
    assert "SessionUnavailable" in log_text
    assert "未检测到可见图形桌面" in log_text
    assert not (home / "chrome-profile.lock").exists()
    assert elapsed < 40.0
    _assert_clean_cwd(cwd)

    status, _ = _run_cli(["free", "status", "--json"], home=home, cwd=cwd, timeout=20)
    _assert_no_traceback(status)
    assert status.returncode == 0, (status.stdout, status.stderr)
    status_payload = _payload(status)
    assert status_payload["ok"] is True
    assert status_payload["open"] is False


@pytest.mark.parametrize(
    "args",
    [
        ["free", "--help"],
        ["free", "open", "--help"],
        ["free", "close", "--help"],
        ["free", "tabs", "--help"],
    ],
)
def test_free_help_has_no_chrome_only_wording(args: list[str], isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    proc, _ = _run_cli(args, home=home, cwd=cwd, timeout=20)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    output = _squash(proc.stdout + proc.stderr)
    for phrase in _CHROME_ONLY_WORDING:
        assert phrase not in output, f"帮助文案仍含仅 Chrome 措辞 {phrase!r}：\n{proc.stdout}"
    if args == ["free", "open", "--help"]:
        assert "浏览器" in proc.stdout
    assert not home.exists()
    _assert_clean_cwd(cwd)


def test_free_cli_exposes_p1_options(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    expectations: list[tuple[list[str], tuple[str, ...]]] = [
        (["free", "snapshot", "--help"], ("--grep", "--selector")),
        (["free", "click", "--help"], ("--ref", "--x", "--y", "--text")),
        (
            ["free", "wait", "--help"],
            ("--ready", "--selector", "--text", "--ms", "--url"),
        ),
        (["free", "frame", "--help"], ("FRAME",)),
        (["free", "goto", "--help"], ("--url",)),
    ]
    for args, needles in expectations:
        proc, _ = _run_cli(args, home=home, cwd=cwd, timeout=20)
        assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
        output = _squash(proc.stdout + proc.stderr).upper()
        for needle in needles:
            assert needle.upper() in output, f"{args} 帮助缺少 {needle}：\n{proc.stdout}"
    assert not home.exists()
    _assert_clean_cwd(cwd)


@pytest.mark.live
def test_live_doctor_json_auto_launches_bundled_chromium(isolated: tuple[Path, Path]) -> None:
    home, cwd = isolated
    environment = inspect_browser_environment("auto")
    if environment.resolution is None:
        pytest.skip(f"当前环境没有可用浏览器：{environment.resolution_error}")
    proc, _elapsed = _run_cli(["doctor", "--json"], home=home, cwd=cwd, timeout=180)
    _assert_no_traceback(proc)
    payload = _payload(proc)
    assert "ok" not in payload and "error" not in payload
    assert proc.returncode == 2, (proc.returncode, payload, proc.stderr)
    assert payload["home"] == str(home)
    assert payload["state_dir_writable"] is True
    assert payload["database_ok"] is True
    assert payload["browser_ok"] is True, payload
    assert payload["browser_channel_requested"] == "auto"
    assert payload["browser_channel_resolved"] == environment.resolution.channel
    executable = payload["browser_executable"]
    assert isinstance(executable, str) and Path(executable).exists()
    assert payload["playwright_chromium_available"] is environment.playwright_chromium_available
    assert payload["profile_lock"] is None
    assert payload["session_ok"] is False
    session_error = payload["session_error"]
    assert isinstance(session_error, str) and session_error
    assert "Google Chrome" not in session_error
    assert "登录" in session_error
    assert (home / "state.db").exists()
    assert (home / "chrome-profile").is_dir()
    _assert_clean_cwd(cwd)


@pytest.mark.live
def test_live_free_open_snapshot_close_uses_bundled_browser(
    isolated: tuple[Path, Path],
) -> None:
    home, cwd = isolated
    if sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        pytest.skip("自由模式需要可见图形桌面（DISPLAY/WAYLAND_DISPLAY）")
    opened, _ = _run_cli(["free", "open", "--json"], home=home, cwd=cwd, timeout=120)
    _assert_no_traceback(opened)
    assert opened.returncode == 0, (opened.stdout, opened.stderr)
    open_payload = _payload(opened)
    assert open_payload["ok"] is True
    assert open_payload["open"] is True
    assert open_payload["already_open"] is False
    session_id = open_payload["session_id"]
    assert isinstance(session_id, str) and session_id
    try:
        status, _ = _run_cli(["free", "status", "--json"], home=home, cwd=cwd, timeout=30)
        assert status.returncode == 0, (status.stdout, status.stderr)
        status_payload = _payload(status)
        assert status_payload["open"] is True
        assert status_payload["session_id"] == session_id

        tabs, _ = _run_cli(["free", "tabs", "--json"], home=home, cwd=cwd, timeout=30)
        assert tabs.returncode == 0, (tabs.stdout, tabs.stderr)
        tabs_payload = _payload(tabs)
        tab_entries = tabs_payload["tabs"]
        assert isinstance(tab_entries, list) and tab_entries
        first_tab = tab_entries[0]
        assert isinstance(first_tab, dict)
        assert first_tab["tab_id"] == "t1"
        assert "yuketang" in str(first_tab.get("url", ""))

        frames_proc, _ = _run_cli(["free", "frames", "--json"], home=home, cwd=cwd, timeout=30)
        assert frames_proc.returncode == 0, (frames_proc.stdout, frames_proc.stderr)
        frames_payload = _payload(frames_proc)
        assert frames_payload.get("ok") is True, frames_payload
        frame_entries = frames_payload["frames"]
        assert isinstance(frame_entries, list) and frame_entries
        main_frame = frame_entries[0]
        assert isinstance(main_frame, dict)
        assert main_frame["frame_id"] == "f0"
        assert frames_payload["active_frame_id"] == "f0"

        snapshot_proc, _ = _run_cli(
            ["free", "snapshot", "--json", "--grep", "登录"],
            home=home,
            cwd=cwd,
            timeout=60,
        )
        _assert_no_traceback(snapshot_proc)
        assert snapshot_proc.returncode == 0, (snapshot_proc.stdout, snapshot_proc.stderr)
        snapshot_payload = _payload(snapshot_proc)
        assert snapshot_payload.get("ok") is True, snapshot_payload
        assert "yuketang" in str(snapshot_payload.get("url", ""))
        assert isinstance(snapshot_payload.get("text"), str)
        elements = snapshot_payload.get("elements")
        assert isinstance(elements, list)
        for element in elements:
            if isinstance(element, dict) and element.get("ref") is not None:
                assert re.fullmatch(r"e[1-9][0-9]*", str(element["ref"])), element
        grep_matches = snapshot_payload.get("grep_matches")
        assert isinstance(grep_matches, int), snapshot_payload
        assert grep_matches >= 0
        text_hits = snapshot_payload.get("text_hits")
        assert isinstance(text_hits, list), snapshot_payload
        assert isinstance(snapshot_payload.get("grep_hint"), str)
        assert snapshot_payload.get("frame_id") == "f0"
    finally:
        closed, _ = _run_cli(["free", "close", "--json"], home=home, cwd=cwd, timeout=60)
        assert closed.returncode == 0, (closed.stdout, closed.stderr)
        close_payload = _payload(closed)
        assert close_payload["ok"] is True
        assert close_payload["open"] is False
    after, _ = _run_cli(["free", "status", "--json"], home=home, cwd=cwd, timeout=30)
    assert after.returncode == 0, (after.stdout, after.stderr)
    assert _payload(after)["open"] is False
    broker_log = home / "free" / "broker.log"
    log_text = (
        broker_log.read_text(encoding="utf-8", errors="replace") if broker_log.exists() else ""
    )
    assert "Google Chrome" not in log_text, log_text[-2000:]
    assert "is not found" not in log_text, log_text[-2000:]
    assert "Traceback" not in log_text, log_text[-2000:]
    _assert_clean_cwd(cwd)
