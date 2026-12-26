from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from yt_hw.config import (
    DEFAULT_BROWSER_CHANNEL,
    VERIFIED_BASE_URL,
    ensure_writable_state_dir,
    load_config,
    validate_base_url,
    validate_browser_channel,
)
from yt_hw.domain.errors import ConfigError, UnsupportedDeployment


def test_defaults_use_isolated_home(tmp_path: Path) -> None:
    config = load_config({}, home_override=tmp_path)
    assert config.paths.home == tmp_path.resolve()
    assert config.base_url == VERIFIED_BASE_URL
    assert config.headless is True
    assert config.browser_channel == "auto"
    assert config.browser_channel == DEFAULT_BROWSER_CHANNEL
    assert config.min_confidence == 0.75
    assert config.llm_api_key is None
    assert config.library_max_file_bytes == 128 * 1024 * 1024
    assert config.library_max_sync_bytes == 512 * 1024 * 1024
    assert config.library_max_resources == 2000
    assert config.library_timeout_s == 30.0


def test_env_overrides_are_validated(tmp_path: Path) -> None:
    config = load_config(
        {
            "YT_HW_HOME": str(tmp_path / "nested"),
            "YT_HW_HEADLESS": "false",
            "YT_HW_BROWSER_CHANNEL": " MSEDGE ",
            "YT_HW_MIN_CONFIDENCE": "0.9",
            "YT_HW_MAX_SUBMISSIONS": "3",
            "YT_HW_LLM_API_KEY": "fake-key-for-test",
            "YT_HW_LLM_BASE_URL": "https://llm.example.invalid/v1",
            "YT_HW_LLM_MODEL": "fake-model",
            "YT_HW_LIBRARY_MAX_FILE_BYTES": "2048",
            "YT_HW_LIBRARY_MAX_SYNC_BYTES": "4096",
            "YT_HW_LIBRARY_MAX_RESOURCES": "7",
            "YT_HW_LIBRARY_TIMEOUT": "12.5",
        }
    )
    assert config.paths.home == (tmp_path / "nested").resolve()
    assert config.headless is False
    assert config.browser_channel == "msedge"
    assert config.min_confidence == 0.9
    assert config.max_submissions_per_run == 3
    assert config.library_max_file_bytes == 2048
    assert config.library_max_sync_bytes == 4096
    assert config.library_max_resources == 7
    assert config.library_timeout_s == 12.5
    assert config.llm_api_key is not None
    assert config.llm_api_key.get_secret_value() == "fake-key-for-test"
    assert config.require_llm() == (
        "fake-key-for-test",
        "https://llm.example.invalid/v1",
        "fake-model",
    )


def test_bad_values_raise_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config({"YT_HW_MIN_CONFIDENCE": "1.5"}, home_override=tmp_path)
    with pytest.raises(ConfigError):
        load_config({"YT_HW_MAX_SUBMISSIONS": "0"}, home_override=tmp_path)
    with pytest.raises(ConfigError):
        load_config({"YT_HW_HEADLESS": "maybe"}, home_override=tmp_path)
    with pytest.raises(ConfigError, match="YT_HW_BROWSER_CHANNEL"):
        load_config({"YT_HW_BROWSER_CHANNEL": "firefox"}, home_override=tmp_path)
    for name, value in (
        ("YT_HW_LIBRARY_MAX_FILE_BYTES", "100"),
        ("YT_HW_LIBRARY_MAX_SYNC_BYTES", "100"),
        ("YT_HW_LIBRARY_MAX_RESOURCES", "0"),
        ("YT_HW_LIBRARY_TIMEOUT", "0.1"),
        ("YT_HW_LIBRARY_MAX_RESOURCES", "many"),
    ):
        with pytest.raises(ConfigError):
            load_config({name: value}, home_override=tmp_path)


def test_unverified_deployment_is_rejected() -> None:
    with pytest.raises(UnsupportedDeployment):
        validate_base_url("https://other.example.edu")
    assert validate_base_url("https://www.yuketang.cn/") == VERIFIED_BASE_URL


def test_missing_llm_config_explains_env_names(tmp_path: Path) -> None:
    config = load_config({}, home_override=tmp_path)
    with pytest.raises(ConfigError) as error:
        config.require_llm()
    text = str(error.value)
    assert "YT_HW_LLM_API_KEY" in text
    assert "YT_HW_LLM_BASE_URL" in text
    assert "YT_HW_LLM_MODEL" in text


@pytest.mark.parametrize("channel", ["auto", "chrome", "chromium", "msedge", " AUTO "])
def test_browser_channel_values_are_normalized(channel: str) -> None:
    assert validate_browser_channel(channel) == channel.strip().lower()


def test_invalid_browser_channel_lists_allowed_values() -> None:
    with pytest.raises(ConfigError) as error:
        validate_browser_channel("opera")
    text = str(error.value)
    for value in ("auto", "chrome", "chromium", "msedge"):
        assert value in text
    assert "收到 'opera'" in text


def test_ensure_writable_state_dir_creates_home_and_leaves_no_probe(tmp_path: Path) -> None:
    home = tmp_path / "nested" / "home"
    ensure_writable_state_dir(home)
    assert home.is_dir()
    assert list(home.iterdir()) == []


def test_ensure_writable_state_dir_rejects_file_home_without_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "state"
    blocked.write_text("not a directory", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    with pytest.raises(ConfigError) as error:
        ensure_writable_state_dir(blocked)

    text = str(error.value)
    assert "状态目录不可写" in text
    assert str(blocked) in text
    assert "YT_HW_HOME" in text
    assert "不会回退到当前目录" in text
    assert list(cwd.iterdir()) == []


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="read-only directory permissions are not enforced for root or on Windows",
)
def test_ensure_writable_state_dir_rejects_readonly_directory(tmp_path: Path) -> None:
    home = tmp_path / "readonly"
    home.mkdir()
    home.chmod(0o500)
    try:
        with pytest.raises(ConfigError) as error:
            ensure_writable_state_dir(home)
        text = str(error.value)
        assert "状态目录不可写" in text
        assert "YT_HW_HOME" in text
    finally:
        home.chmod(0o700)
