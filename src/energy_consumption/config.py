"""Configuration, AES-256-GCM encrypted .env persistence, and OS keyring support."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from energy_consumption.crypto import (
    ENCRYPTED_ENV_KEYS,
    VERIFICATION_FIELD,
    CredentialCryptoError,
    InvalidPassphraseError,
    create_verification_token,
    decrypt_value,
    delete_auto_master_key,
    derive_key_from_passphrase,
    encrypt_value,
    generate_salt,
    get_or_create_auto_master_key,
    is_encrypted_value,
    load_auto_master_key,
    verify_key_against_token,
)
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
    "ENCRYPTION_MODE",
    "ENCRYPTION_SALT",
    VERIFICATION_FIELD,
)


@dataclass(frozen=True)
class WeatherSettings:
    """Optional outdoor temperature lookup settings (Open-Meteo)."""

    location_name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class AppSettings:
    """Validated application settings loaded from encrypted .env / env / keyring."""

    octopus: OctopusConfig | None
    melcloud: MelCloudConfig | None
    missing_env_vars: tuple[str, ...]
    timezone_name: str
    weather: WeatherSettings | None = None
    use_system_keyring: bool = False
    encryption_mode: str = "none"  # "auto", "passphrase", or "none"
    key_storage: str = "none"  # "keyring", "keyfile", "passphrase", or "none"
    credentials_locked: bool = False
    encryption_error: str | None = None

    @property
    def is_live_ready(self) -> bool:
        """Return True when credentials are unlocked and all required values exist."""
        return not self.credentials_locked and len(self.missing_env_vars) == 0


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


def default_master_key_path(
    env_file: Path | None = None,
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return the fallback local master key path (used only when no OS keyring exists)."""
    if env_file is not None:
        return env_file.parent / ".master.key"
    return (
        default_config_dir(home=home, environ=environ, platform_name=platform_name) / ".master.key"
    )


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
    encrypt: bool = True,
    passphrase: str | None = None,
    key_file: Path | None = None,
    keyring_module: Any | None = None,
) -> Path:
    """Persist settings into a .env file (0600) with AES-256-GCM encryption by default.

    Encryption modes:
    - ``encrypt=True, passphrase="..."``: Derives a 256-bit AES-GCM key via Scrypt
      with a fresh random salt (no key stored on disk) and encrypts all sensitive
      credential fields in ``.env``.
    - ``encrypt=True, passphrase=None`` (default): Encrypts all sensitive fields
      with AES-256-GCM using a 256-bit random master key stored in the native OS
      Keyring (or an owner-only ``.master.key`` file on headless environments).
    - ``encrypt=False``: Writes plaintext values (or stores secrets in OS Keyring
      when ``use_system_keyring=True``).
    """
    target = Path(env_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target.parent, stat.S_IRWXU)
        except OSError:
            pass

    resolved_key_file = key_file if key_file is not None else default_master_key_path(target)
    clean_updates = {k.strip(): v.strip() for k, v in updates.items() if k.strip()}
    keys_to_strip_from_file: set[str] = set()
    plaintext_for_process_env = dict(clean_updates)

    if encrypt:
        if passphrase:
            salt_b64 = generate_salt()
            aes_key = derive_key_from_passphrase(passphrase, salt_b64)
            # Remove any automatic key so zero key material remains on disk.
            delete_auto_master_key(resolved_key_file, keyring_module=keyring_module)
            clean_updates["ENCRYPTION_MODE"] = "passphrase"
            clean_updates["ENCRYPTION_SALT"] = salt_b64
            clean_updates[VERIFICATION_FIELD] = create_verification_token(aes_key)
            clean_updates["USE_SYSTEM_KEYRING"] = "false"
        else:
            aes_key, _storage = get_or_create_auto_master_key(
                resolved_key_file, keyring_module=keyring_module
            )
            clean_updates["ENCRYPTION_MODE"] = "auto"
            clean_updates[VERIFICATION_FIELD] = create_verification_token(aes_key)
            keys_to_strip_from_file.add("ENCRYPTION_SALT")
            clean_updates["USE_SYSTEM_KEYRING"] = "true" if _storage == "keyring" else "false"

        # Encrypt all sensitive credential fields (skipping empty strings).
        for field in ENCRYPTED_ENV_KEYS:
            val = clean_updates.get(field)
            if val and not is_encrypted_value(val):
                clean_updates[field] = encrypt_value(val, aes_key, field_name=field)
                # Ensure legacy raw secrets in keyring are cleaned up.
                if field in SECRET_ENV_KEYS:
                    delete_secret(field, keyring_module=keyring_module)
    else:
        keys_to_strip_from_file.update({"ENCRYPTION_MODE", "ENCRYPTION_SALT", VERIFICATION_FIELD})
        if use_system_keyring and is_keyring_available(keyring_module=keyring_module):
            clean_updates["USE_SYSTEM_KEYRING"] = "true"
            for secret_key in SECRET_ENV_KEYS:
                if secret_key in clean_updates:
                    secret_val = clean_updates[secret_key]
                    if set_secret(secret_key, secret_val, keyring_module=keyring_module):
                        del clean_updates[secret_key]
                        keys_to_strip_from_file.add(secret_key)
        else:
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
        # Keep encrypted tokens in os.environ so load_settings() always tracks mode cleanly,
        # while avoiding leaving plaintext secrets in environment variables when encrypted.
        for key in keys_to_strip_from_file:
            os.environ.pop(key, None)
        if encrypt:
            for key, val in clean_updates.items():
                os.environ[key] = val
        else:
            for key, val in plaintext_for_process_env.items():
                os.environ[key] = val

    return target


def clear_env_credentials(
    env_path: Path | str,
    *,
    keys: tuple[str, ...] = (
        *ENCRYPTED_ENV_KEYS,
        "ENCRYPTION_MODE",
        "ENCRYPTION_SALT",
        VERIFICATION_FIELD,
    ),
    update_process_env: bool = False,
    key_file: Path | None = None,
    keyring_module: Any | None = None,
) -> Path:
    """Remove saved credentials and encryption keys while preserving unrelated lines."""
    target = Path(env_path).expanduser()
    resolved_key_file = key_file if key_file is not None else default_master_key_path(target)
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
    if "ENCRYPTION_MODE" in key_set:
        delete_auto_master_key(resolved_key_file, keyring_module=keyring_module)

    if update_process_env:
        for key in key_set:
            os.environ.pop(key, None)

    return target


def auto_encrypt_env_file(
    env_path: Path | str,
    *,
    update_process_env: bool = False,
    key_file: Path | None = None,
    keyring_module: Any | None = None,
) -> bool:
    """Automatically encrypt any plaintext credentials found in a writable .env file.

    Returns True if plaintext credentials were migrated to AES-256-GCM ``enc:v1:``
    ciphertexts in place, False if nothing needed migration.
    """
    target = Path(env_path).expanduser()
    if not target.is_file() or not _is_writable_path(target):
        return False

    parsed = _parse_dotenv_fallback(target)
    if parsed.get("ENCRYPTION_MODE", "").strip().lower() == "passphrase":
        return False

    plaintext_updates = {
        key: val
        for key in ENCRYPTED_ENV_KEYS
        if (val := parsed.get(key, "").strip()) and not is_encrypted_value(val)
    }
    if not plaintext_updates:
        return False

    save_env_settings(
        target,
        plaintext_updates,
        update_process_env=update_process_env,
        encrypt=True,
        passphrase=None,
        key_file=key_file,
        keyring_module=keyring_module,
    )
    return True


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
    auto_encrypt_plaintext: bool = True,
    passphrase: str | None = None,
    key_file: Path | None = None,
    keyring_module: Any | None = None,
) -> AppSettings:
    """Load, automatically encrypt plaintext .env files, decrypt, and validate settings."""
    env_path = Path(env_file).expanduser() if env_file is not None else None

    if environ is None:
        if env_path is not None:
            if auto_encrypt_plaintext:
                migrated = auto_encrypt_env_file(
                    env_path,
                    update_process_env=False,
                    key_file=key_file,
                    keyring_module=keyring_module,
                )
                load_dotenv_file(env_path, override=override_dotenv or migrated)
            else:
                load_dotenv_file(env_path, override=override_dotenv)
        env: Mapping[str, str] = os.environ
    else:
        env = environ

    use_keyring = _parse_bool(env.get("USE_SYSTEM_KEYRING", ""))
    tz_name = env.get("LOCAL_TIMEZONE", "").strip() or DEFAULT_TIMEZONE

    raw_mode = env.get("ENCRYPTION_MODE", "").strip().lower()
    has_encrypted_values = any(
        is_encrypted_value(env.get(k, "")) for k in (*ENCRYPTED_ENV_KEYS, VERIFICATION_FIELD)
    )
    encryption_mode = (
        raw_mode
        if raw_mode in ("auto", "passphrase")
        else ("auto" if has_encrypted_values else "none")
    )

    aes_key: bytes | None = None
    key_storage = "none"
    credentials_locked = False
    encryption_error: str | None = None

    if encryption_mode == "passphrase":
        key_storage = "passphrase"
        salt_b64 = env.get("ENCRYPTION_SALT", "").strip()
        check_tok = env.get(VERIFICATION_FIELD, "").strip()
        if not passphrase:
            credentials_locked = True
        elif not salt_b64:
            credentials_locked = True
            encryption_error = "Missing ENCRYPTION_SALT in .env file."
        else:
            try:
                candidate_key = derive_key_from_passphrase(passphrase, salt_b64)
                if check_tok and not verify_key_against_token(check_tok, candidate_key):
                    credentials_locked = True
                    encryption_error = "Incorrect master passphrase."
                else:
                    aes_key = candidate_key
            except CredentialCryptoError as exc:
                credentials_locked = True
                encryption_error = str(exc)
    elif encryption_mode == "auto" and has_encrypted_values:
        resolved_key_file = key_file if key_file is not None else default_master_key_path(env_path)
        loaded = load_auto_master_key(resolved_key_file, keyring_module=keyring_module)
        if loaded is None:
            credentials_locked = True
            encryption_error = (
                "Encrypted credentials found, but the local master key was not "
                "found in the OS Keyring or local keyfile."
            )
        else:
            candidate_key, key_storage = loaded
            check_tok = env.get(VERIFICATION_FIELD, "").strip()
            if check_tok and not verify_key_against_token(check_tok, candidate_key):
                credentials_locked = True
                encryption_error = "Local master key does not match encrypted .env file."
            else:
                aes_key = candidate_key

    def _get(name: str) -> str:
        nonlocal credentials_locked, encryption_error
        val = env.get(name, "").strip()
        if val and is_encrypted_value(val):
            if aes_key is None:
                credentials_locked = True
                return ""
            try:
                return decrypt_value(val, aes_key, field_name=name).strip()
            except InvalidPassphraseError as exc:
                credentials_locked = True
                encryption_error = str(exc)
                return ""
        if not val and use_keyring and encryption_mode == "none" and name in SECRET_ENV_KEYS:
            kr_val = get_secret(name, keyring_module=keyring_module)
            if kr_val:
                return kr_val.strip()
        return val

    # Decrypt weather/regional values (never encrypted)
    weather_cfg: WeatherSettings | None = None
    lat = _parse_optional_float(env.get("WEATHER_LATITUDE", ""))
    lon = _parse_optional_float(env.get("WEATHER_LONGITUDE", ""))
    if lat is not None and lon is not None:
        weather_cfg = WeatherSettings(
            location_name=env.get("WEATHER_LOCATION", "").strip() or f"{lat:.2f}, {lon:.2f}",
            latitude=lat,
            longitude=lon,
        )

    if credentials_locked:
        return AppSettings(
            octopus=None,
            melcloud=None,
            missing_env_vars=REQUIRED_ENV_VARS,
            timezone_name=tz_name,
            weather=weather_cfg,
            use_system_keyring=use_keyring,
            encryption_mode=encryption_mode,
            key_storage=key_storage,
            credentials_locked=True,
            encryption_error=encryption_error,
        )

    oct_key = _get("OCTOPUS_API_KEY")
    oct_mpan = _get("OCTOPUS_MPAN")
    oct_serial = _get("OCTOPUS_SERIAL")
    oct_acct = _get("OCTOPUS_ACCOUNT_NUMBER")
    mel_email = _get("MELCLOUD_EMAIL")
    mel_pw = _get("MELCLOUD_PASSWORD")

    resolved_required = {
        "OCTOPUS_API_KEY": oct_key,
        "OCTOPUS_MPAN": oct_mpan,
        "OCTOPUS_SERIAL": oct_serial,
        "MELCLOUD_EMAIL": mel_email,
        "MELCLOUD_PASSWORD": mel_pw,
    }
    missing = tuple(var for var in REQUIRED_ENV_VARS if not resolved_required[var])

    octopus_cfg: OctopusConfig | None = None
    if oct_key and oct_mpan and oct_serial:
        octopus_cfg = OctopusConfig(
            api_key=oct_key,
            mpan=oct_mpan,
            serial=oct_serial,
            timezone_name=tz_name,
            account_number=oct_acct or None,
            tariff_code=env.get("OCTOPUS_TARIFF_CODE", "").strip() or None,
            flat_unit_rate_p=_parse_optional_float(env.get("OCTOPUS_UNIT_RATE_P", "")),
            standing_charge_p=_parse_optional_float(env.get("OCTOPUS_STANDING_CHARGE_P", "")),
        )

    melcloud_cfg: MelCloudConfig | None = None
    if mel_email and mel_pw:
        melcloud_cfg = MelCloudConfig(email=mel_email, password=mel_pw)

    return AppSettings(
        octopus=octopus_cfg,
        melcloud=melcloud_cfg,
        missing_env_vars=missing,
        timezone_name=tz_name,
        weather=weather_cfg,
        use_system_keyring=use_keyring,
        encryption_mode=encryption_mode,
        key_storage=key_storage,
        credentials_locked=credentials_locked,
        encryption_error=encryption_error,
    )
