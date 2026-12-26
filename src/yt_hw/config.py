"""Local runtime configuration loaded after entry, never at import time."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from platformdirs import user_data_dir
from pydantic import SecretStr

from yt_hw.domain.errors import ConfigError, UnsupportedDeployment
from yt_hw.domain.model.proposal import PolicySettings

VERIFIED_BASE_URL = "https://www.yuketang.cn"
VERIFIED_HOST = "www.yuketang.cn"
DEFAULT_BROWSER_CHANNEL = "auto"
ALLOWED_BROWSER_CHANNELS: tuple[str, ...] = ("auto", "chrome", "chromium", "msedge")


@dataclass(frozen=True, slots=True)
class DataPaths:
    """All mutable local state lives under one user-data directory."""

    home: Path

    @property
    def database_path(self) -> Path:
        return self.home / "state.db"

    @property
    def blobs_dir(self) -> Path:
        return self.home / "blobs"

    @property
    def browser_profile_dir(self) -> Path:
        return self.home / "chrome-profile"

    @property
    def previews_dir(self) -> Path:
        return self.home / "previews"

    @property
    def free_dir(self) -> Path:
        """Free-mode sessions and control files; never the default state ledger.

        Free mode shares ``browser_profile_dir`` (and its lock) with default
        mode; no separate free-mode browser profile is created.
        """

        return self.home / "free"

    @property
    def free_sessions_dir(self) -> Path:
        return self.free_dir / "sessions"

    @property
    def free_session_file(self) -> Path:
        return self.free_dir / "session.json"

    @property
    def free_broker_log(self) -> Path:
        return self.free_dir / "broker.log"


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Non-secret configuration plus optional in-memory LLM credential."""

    paths: DataPaths
    base_url: str = VERIFIED_BASE_URL
    headless: bool = True
    browser_channel: str = DEFAULT_BROWSER_CHANNEL
    min_confidence: float = 0.75
    max_submissions_per_run: int = 20
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_timeout_s: float = 120.0
    library_max_file_bytes: int = 128 * 1024 * 1024
    library_max_sync_bytes: int = 512 * 1024 * 1024
    library_max_resources: int = 2000
    library_timeout_s: float = 30.0

    @property
    def policy(self) -> PolicySettings:
        return PolicySettings(
            min_confidence=self.min_confidence,
            max_submissions_per_run=self.max_submissions_per_run,
        )

    def require_llm(self) -> tuple[str, str, str]:
        """Return (api_key, base_url, model) or explain what is missing."""

        missing: list[str] = []
        api_key = self.llm_api_key.get_secret_value() if self.llm_api_key else ""
        if not api_key:
            missing.append("YT_HW_LLM_API_KEY")
        if not self.llm_base_url:
            missing.append("YT_HW_LLM_BASE_URL")
        if not self.llm_model:
            missing.append("YT_HW_LLM_MODEL")
        if missing:
            raise ConfigError(
                "LLM 求解器尚未配置，请设置环境变量: "
                + "、".join(missing)
                + "；也可以改用 --solver manual 或 --solver agent 搭配 "
                "--answers <答案单.json>"
            )
        assert self.llm_base_url is not None
        assert self.llm_model is not None
        return api_key, self.llm_base_url, self.llm_model


def _env(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None or not value.strip():
        return None
    return value.strip()


def validate_browser_channel(value: str) -> str:
    """Return a normalized channel or fail with the supported values."""

    normalized = value.strip().lower()
    if normalized not in ALLOWED_BROWSER_CHANNELS:
        allowed = "、".join(ALLOWED_BROWSER_CHANNELS)
        raise ConfigError(
            f"YT_HW_BROWSER_CHANNEL 只能是 {allowed}；收到 {value!r}"
            "（auto 自动探测已安装的 Chrome、Edge、系统 Chromium 与 Playwright 自带 Chromium；"
            "chromium 使用 Playwright 自带 Chromium）"
        )
    return normalized


def ensure_writable_state_dir(paths: DataPaths | Path) -> None:
    """Create the state home and prove it is writable; never fall back to CWD."""

    home = paths.home if isinstance(paths, DataPaths) else paths
    try:
        home.mkdir(parents=True, exist_ok=True)
        # Opening and closing a real file catches read-only directories more
        # reliably than os.access (which is optimistic for root and ACLs).
        with tempfile.NamedTemporaryFile(dir=home, prefix=".write-probe-", delete=True):
            pass
    except OSError as exc:
        reason = exc.strerror or str(exc) or type(exc).__name__
        raise ConfigError(
            f"状态目录不可写：{home}（{reason}）；请将 YT_HW_HOME 设置为可写目录后重试"
            "（本工具不会回退到当前目录）"
        ) from exc


def _parse_bool(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} 必须是 true/false（或 1/0）")


def _parse_float(value: str, name: str, *, low: float, high: float) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是数字") from exc
    if not low <= parsed <= high:
        raise ConfigError(f"{name} 必须在 {low} 到 {high} 之间")
    return parsed


def _parse_int(value: str, name: str, *, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数") from exc
    if not low <= parsed <= high:
        raise ConfigError(f"{name} 必须在 {low} 到 {high} 之间")
    return parsed


def validate_base_url(value: str) -> str:
    """Only claim support for the deployment that was actually verified."""

    normalized = value.strip().rstrip("/")
    parsed = urlsplit(normalized)
    if (
        parsed.scheme != "https"
        or parsed.hostname != VERIFIED_HOST
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise UnsupportedDeployment(
            "当前版本仅适配并验证了 https://www.yuketang.cn；"
            "学校私有部署或其他域名需要单独的 DeploymentAdapter，未验证前不会发送请求"
        )
    return VERIFIED_BASE_URL


def load_config(
    environ: Mapping[str, str] | None = None,
    *,
    home_override: Path | None = None,
) -> AppConfig:
    """Read configuration from environment variables with strict validation."""

    env: Mapping[str, str] = os.environ if environ is None else environ
    raw_home: Path | None
    if home_override is not None:
        raw_home = home_override
    elif env_home := _env(env, "YT_HW_HOME"):
        raw_home = Path(env_home)
    else:
        raw_home = None
    if raw_home is None:
        home = Path(user_data_dir("yt-hw", appauthor=False))
    else:
        home = raw_home.expanduser().resolve()
    paths = DataPaths(home=home)

    base_url = validate_base_url(_env(env, "YT_HW_BASE_URL") or VERIFIED_BASE_URL)
    headless = True
    if raw_headless := _env(env, "YT_HW_HEADLESS"):
        headless = _parse_bool(raw_headless, "YT_HW_HEADLESS")
    channel = validate_browser_channel(
        _env(env, "YT_HW_BROWSER_CHANNEL") or DEFAULT_BROWSER_CHANNEL
    )

    min_confidence = 0.75
    if raw_conf := _env(env, "YT_HW_MIN_CONFIDENCE"):
        min_confidence = _parse_float(raw_conf, "YT_HW_MIN_CONFIDENCE", low=0.0, high=1.0)
    max_submissions = 20
    if raw_max := _env(env, "YT_HW_MAX_SUBMISSIONS"):
        max_submissions = _parse_int(raw_max, "YT_HW_MAX_SUBMISSIONS", low=1, high=200)
    timeout_s = 120.0
    if raw_timeout := _env(env, "YT_HW_LLM_TIMEOUT"):
        timeout_s = _parse_float(raw_timeout, "YT_HW_LLM_TIMEOUT", low=1.0, high=3600.0)
    library_max_file = 128 * 1024 * 1024
    if raw_file := _env(env, "YT_HW_LIBRARY_MAX_FILE_BYTES"):
        library_max_file = _parse_int(
            raw_file,
            "YT_HW_LIBRARY_MAX_FILE_BYTES",
            low=1024,
            high=2 * 1024 * 1024 * 1024,
        )
    library_max_sync = 512 * 1024 * 1024
    if raw_sync := _env(env, "YT_HW_LIBRARY_MAX_SYNC_BYTES"):
        library_max_sync = _parse_int(
            raw_sync,
            "YT_HW_LIBRARY_MAX_SYNC_BYTES",
            low=1024,
            high=10 * 1024 * 1024 * 1024,
        )
    library_max_resources = 2000
    if raw_resources := _env(env, "YT_HW_LIBRARY_MAX_RESOURCES"):
        library_max_resources = _parse_int(
            raw_resources,
            "YT_HW_LIBRARY_MAX_RESOURCES",
            low=1,
            high=100_000,
        )
    library_timeout = 30.0
    if raw_library_timeout := _env(env, "YT_HW_LIBRARY_TIMEOUT"):
        library_timeout = _parse_float(
            raw_library_timeout,
            "YT_HW_LIBRARY_TIMEOUT",
            low=1.0,
            high=300.0,
        )

    api_key_raw = _env(env, "YT_HW_LLM_API_KEY")
    api_key = SecretStr(api_key_raw) if api_key_raw else None
    return AppConfig(
        paths=paths,
        base_url=base_url,
        headless=headless,
        browser_channel=channel,
        min_confidence=min_confidence,
        max_submissions_per_run=max_submissions,
        llm_api_key=api_key,
        llm_base_url=_env(env, "YT_HW_LLM_BASE_URL"),
        llm_model=_env(env, "YT_HW_LLM_MODEL"),
        llm_timeout_s=timeout_s,
        library_max_file_bytes=library_max_file,
        library_max_sync_bytes=library_max_sync,
        library_max_resources=library_max_resources,
        library_timeout_s=library_timeout,
    )
