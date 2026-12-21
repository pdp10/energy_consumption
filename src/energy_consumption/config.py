"""Configuration, .env persistence, and optional OS keyring support."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from energy_consumption.melcloud_client import MelCloudConfig
from energy_consumption.octopus_client import DEFAULT_TIMEZONE, OctopusConfig
from energy_consumption.secrets_store import (
    SECRET_ENV_KEYS,
    delete_secret,
    get_secret,
    is_keyring_available,
    set_secret,
)

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "OCTOPUS_API_KEY",
    "OCTOPUS_MPAN",
    "OCTOPUS_SERIAL",
    "MELCLOUD_EMAIL",
    "MELCLOUD_PASSWORD",
)

MANAGED_ENV_VARS: tuple[str, ...] = (
    *REQUIRED_ENV_VARS,
    "OCTOPUS_ACCOUNT_NUMBER",
    "OCTOPUS_TARIFF_CODE",
    "OCTOPUS_UNIT_RATE_P",
    "OCTOPUS_STANDING_CHARGE_P",
    "WEATHER_LOCATION",
    "WEATHER_LATITUDE",
    "WEATHER_LONGITUDE",
    "LOCAL_TIMEZONE",
    "USE_SYSTEM_KEYRING",
)


@dataclass(frozen=True)
class WeatherSettings:
    """Optional outdoor temperature lookup settings (Open-Meteo)."""

    location_name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class AppSettings:
    """Validated application settings loaded from .env / environment / keyring."""

    octopus: OctopusConfig | None
    melcloud: MelCloudConfig | None
    missing_env_vars: tuple[str, ...]
    timezone_name: str
    weather: WeatherSettings | None = None
    use_system_keyring: bool = False

    @property
    def is_live_ready(self) -> bool:
        """Return True when all required Octopus and MELCloud credentials exist."""
        return len(self.missing_env_vars) == 0


def _parse_optional_float(raw: str) -> float | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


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
            value = value.replace('\\"', '"').replace("\\\\", "\\")
        if key:
            parsed[key] = value
    return parsed


def default_config_dir(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return the platform-native user configuration directory.

    - Windows: ``%APPDATA%\\energy-consumption``
    - macOS:   ``~/Library/Application Support/energy-consumption``
    - Linux:   ``$XDG_CONFIG_HOME/energy-consumption`` or ``~/.config/energy-consumption``
    """
    env = os.environ if environ is None else environ
    plat = platform_name if platform_name is not None else sys.platform
    home_dir = home if home is not None else Path.home()

    if plat.startswith("win"):
        appdata = env.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else home_dir / "AppData" / "Roaming"
        return base / "energy-consumption"

    if plat == "darwin":
        return home_dir / "Library" / "Application Support" / "energy-consumption"

    xdg_raw = env.get("XDG_CONFIG_HOME", "").strip()
    xdg_config = Path(xdg_raw).expanduser() if xdg_raw else home_dir / ".config"
    return xdg_config / "energy-consumption"


def discover_env_file(
    *,
    cwd: Path | None = None,
    home: Path | None = None,
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path | None:
    """Locate the first existing .env file using cross-platform search precedence.

    Search order:
    1. ``ENERGY_CONSUMPTION_ENV_FILE`` environment variable (if set and exists)
    2. ``./.env`` (current working directory)
    3. Platform user config dir (Linux XDG, macOS Application Support, Windows APPDATA)
    4. ``~/.config/energy-consumption/.env`` (CLI-friendly fallback on macOS/Windows)
    5. Repository/source root ``.env`` (if provided)
    """
    env = os.environ if environ is None else environ
    plat = platform_name if platform_name is not None else sys.platform
    explicit = env.get("ENERGY_CONSUMPTION_ENV_FILE", "").strip()
    if explicit:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return explicit_path

    current_dir = cwd if cwd is not None else Path.cwd()
    home_dir = home if home is not None else Path.home()
    platform_cfg_dir = default_config_dir(home=home_dir, environ=env, platform_name=plat)

    candidates: list[Path] = [
        current_dir / ".env",
        platform_cfg_dir / ".env",
    ]
    xdg_fallback = home_dir / ".config" / "energy-consumption" / ".env"
    if xdg_fallback != platform_cfg_dir / ".env":
        candidates.append(xdg_fallback)
    if repo_root is not None:
        candidates.append(repo_root / ".env")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _is_writable_path(path: Path) -> bool:
    """Return True if path (or its nearest existing parent) is writable."""
    if path.exists():
        return os.access(path, os.W_OK)
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return os.access(parent, os.W_OK)


def default_writable_env_path(
    *,
    cwd: Path | None = None,
    home: Path | None = None,
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Choose the best user-writable .env destination for saving GUI settings."""
    existing = discover_env_file(
        cwd=cwd,
        home=home,
        repo_root=repo_root,
        environ=environ,
        platform_name=platform_name,
    )
    if existing is not None and _is_writable_path(existing):
        return existing

    return default_config_dir(home=home, environ=environ, platform_name=platform_name) / ".env"


def _format_env_value(value: str) -> str:
    """Format an environment value safely for a .env file."""
    needs_quotes = (
        any(ch.isspace() for ch in value)
        or "#" in value
        or '"' in value
        or "'" in value
        or "=" in value
    )
    if not needs_quotes:
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def save_env_settings(
    env_path: Path | str,
    updates: Mapping[str, str],
    *,
    update_process_env: bool = False,
    use_system_keyring: bool = False,
    keyring_module: Any | None = None,
) -> Path:
    """Persist settings into a .env file (0600) and optionally OS keyring.

    When ``use_system_keyring=True`` and a working keyring backend is available,
    secret keys (``OCTOPUS_API_KEY``, ``MELCLOUD_PASSWORD``) are stored in the OS
    keyring instead of being written in plaintext to ``.env`` (and removed from
    ``.env`` if previously stored there).
    """
    target = Path(env_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target.parent, stat.S_IRWXU)
        except OSError:
            pass

    clean_updates = {k.strip(): v.strip() for k, v in updates.items() if k.strip()}
    keys_to_strip_from_file: set[str] = set()

    if use_system_keyring and is_keyring_available(keyring_module=keyring_module):
        clean_updates["USE_SYSTEM_KEYRING"] = "true"
        for secret_key in SECRET_ENV_KEYS:
            if secret_key in clean_updates:
                secret_val = clean_updates[secret_key]
                if set_secret(secret_key, secret_val, keyring_module=keyring_module):
                    del clean_updates[secret_key]
                    keys_to_strip_from_file.add(secret_key)
                    if update_process_env:
                        os.environ[secret_key] = secret_val
    elif "USE_SYSTEM_KEYRING" not in clean_updates and use_system_keyring is False:
        clean_updates.setdefault("USE_SYSTEM_KEYRING", "false")

    existing_lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []

    output_lines: list[str] = []
    written_keys: set[str] = set()

    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            output_lines.append(raw_line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in keys_to_strip_from_file:
            continue
        if key in clean_updates:
            output_lines.append(f"{key}={_format_env_value(clean_updates[key])}")
            written_keys.add(key)
        else:
            output_lines.append(raw_line)

    for key, val in clean_updates.items():
        if key not in written_keys:
            output_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(output_lines) + ("\n" if output_lines else "")

    fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(target.parent), text=True)
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
        if os.name == "posix":
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    if update_process_env:
        for key, val in clean_updates.items():
            os.environ[key] = val

    return target


def clear_env_credentials(
    env_path: Path | str,
    *,
    keys: tuple[str, ...] = REQUIRED_ENV_VARS,
    update_process_env: bool = False,
    keyring_module: Any | None = None,
) -> Path:
    """Remove saved credential keys from .env and OS keyring while keeping other lines."""
    target = Path(env_path).expanduser()
    key_set = set(keys)

    if target.is_file():
        kept_lines: list[str] = []
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key in key_set:
                    continue
            kept_lines.append(raw_line)

        content = "\n".join(kept_lines) + ("\n" if kept_lines else "")
        fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(target.parent), text=True)
        tmp_path = Path(tmp_name)
        try:
            if os.name == "posix":
                os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.replace(tmp_path, target)
            if os.name == "posix":
                os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    for secret_key in SECRET_ENV_KEYS:
        if secret_key in key_set:
            delete_secret(secret_key, keyring_module=keyring_module)

    if update_process_env:
        for key in key_set:
            os.environ.pop(key, None)

    return target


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
    keyring_module: Any | None = None,
) -> AppSettings:
    """Load and validate Octopus Energy, MELCloud, tariff, and weather settings."""
    if environ is None:
        if env_file is not None:
            load_dotenv_file(env_file, override=override_dotenv)
        env: Mapping[str, str] = os.environ
    else:
        env = environ

    use_keyring = _parse_bool(env.get("USE_SYSTEM_KEYRING", ""))

    def _get(name: str) -> str:
        val = env.get(name, "").strip()
        if not val and use_keyring and name in SECRET_ENV_KEYS:
            kr_val = get_secret(name, keyring_module=keyring_module)
            if kr_val:
                return kr_val.strip()
        return val

    missing = tuple(var for var in REQUIRED_ENV_VARS if not _get(var))
    tz_name = _get("LOCAL_TIMEZONE") or DEFAULT_TIMEZONE

    octopus_cfg: OctopusConfig | None = None
    if _get("OCTOPUS_API_KEY") and _get("OCTOPUS_MPAN") and _get("OCTOPUS_SERIAL"):
        octopus_cfg = OctopusConfig(
            api_key=_get("OCTOPUS_API_KEY"),
            mpan=_get("OCTOPUS_MPAN"),
            serial=_get("OCTOPUS_SERIAL"),
            timezone_name=tz_name,
            account_number=_get("OCTOPUS_ACCOUNT_NUMBER") or None,
            tariff_code=_get("OCTOPUS_TARIFF_CODE") or None,
            flat_unit_rate_p=_parse_optional_float(_get("OCTOPUS_UNIT_RATE_P")),
            standing_charge_p=_parse_optional_float(_get("OCTOPUS_STANDING_CHARGE_P")),
        )

    melcloud_cfg: MelCloudConfig | None = None
    if _get("MELCLOUD_EMAIL") and _get("MELCLOUD_PASSWORD"):
        melcloud_cfg = MelCloudConfig(
            email=_get("MELCLOUD_EMAIL"),
            password=_get("MELCLOUD_PASSWORD"),
        )

    weather_cfg: WeatherSettings | None = None
    lat = _parse_optional_float(_get("WEATHER_LATITUDE"))
    lon = _parse_optional_float(_get("WEATHER_LONGITUDE"))
    if lat is not None and lon is not None:
        weather_cfg = WeatherSettings(
            location_name=_get("WEATHER_LOCATION") or f"{lat:.2f}, {lon:.2f}",
            latitude=lat,
            longitude=lon,
        )

    return AppSettings(
        octopus=octopus_cfg,
        melcloud=melcloud_cfg,
        missing_env_vars=missing,
        timezone_name=tz_name,
        weather=weather_cfg,
        use_system_keyring=use_keyring,
    )
