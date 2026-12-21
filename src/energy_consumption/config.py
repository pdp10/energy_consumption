"""Configuration and .env credential loading for the energy dashboard."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from energy_consumption.melcloud_client import MelCloudConfig
from energy_consumption.octopus_client import DEFAULT_TIMEZONE, OctopusConfig

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "OCTOPUS_API_KEY",
    "OCTOPUS_MPAN",
    "OCTOPUS_SERIAL",
    "MELCLOUD_EMAIL",
    "MELCLOUD_PASSWORD",
)


@dataclass(frozen=True)
class AppSettings:
    """Validated application settings loaded from environment variables."""

    octopus: OctopusConfig | None
    melcloud: MelCloudConfig | None
    missing_env_vars: tuple[str, ...]
    timezone_name: str

    @property
    def is_live_ready(self) -> bool:
        """Return True when all required Octopus and MELCloud credentials exist."""
        return len(self.missing_env_vars) == 0


def _parse_dotenv_fallback(env_path: Path) -> dict[str, str]:
    """Minimal .env parser used only if python-dotenv is not installed."""
    parsed: dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


def load_dotenv_file(env_file: Path | str | None = None, *, override: bool = False) -> bool:
    """Load environment variables from a .env file if it exists."""
    target = Path(env_file) if env_file is not None else Path.cwd() / ".env"
    if not target.is_file():
        return False

    try:
        from dotenv import load_dotenv

        return bool(load_dotenv(dotenv_path=target, override=override))
    except ImportError:
        values = _parse_dotenv_fallback(target)
        for key, value in values.items():
            if override or key not in os.environ:
                os.environ[key] = value
        return True


def load_settings(
    *,
    env_file: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    override_dotenv: bool = False,
) -> AppSettings:
    """Load and validate Octopus Energy and MELCloud settings.

    When ``environ`` is supplied explicitly, it is read directly (ideal for tests)
    without mutating ``os.environ``. Otherwise, ``env_file`` (if provided) is
    loaded into ``os.environ`` before reading.
    """
    if environ is None:
        if env_file is not None:
            load_dotenv_file(env_file, override=override_dotenv)
        env: Mapping[str, str] = os.environ
    else:
        env = environ

    def _get(name: str) -> str:
        return env.get(name, "").strip()

    missing = tuple(var for var in REQUIRED_ENV_VARS if not _get(var))
    tz_name = _get("LOCAL_TIMEZONE") or DEFAULT_TIMEZONE

    octopus_cfg: OctopusConfig | None = None
    if _get("OCTOPUS_API_KEY") and _get("OCTOPUS_MPAN") and _get("OCTOPUS_SERIAL"):
        octopus_cfg = OctopusConfig(
            api_key=_get("OCTOPUS_API_KEY"),
            mpan=_get("OCTOPUS_MPAN"),
            serial=_get("OCTOPUS_SERIAL"),
            timezone_name=tz_name,
        )

    melcloud_cfg: MelCloudConfig | None = None
    if _get("MELCLOUD_EMAIL") and _get("MELCLOUD_PASSWORD"):
        melcloud_cfg = MelCloudConfig(
            email=_get("MELCLOUD_EMAIL"),
            password=_get("MELCLOUD_PASSWORD"),
        )

    return AppSettings(
        octopus=octopus_cfg,
        melcloud=melcloud_cfg,
        missing_env_vars=missing,
        timezone_name=tz_name,
    )
