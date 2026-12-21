"""Optional OS keyring integration (GNOME Keyring / SecretService) for secrets."""

from __future__ import annotations

import os
from typing import Any

KEYRING_SERVICE_NAME = "energy-consumption-dashboard"
SECRET_ENV_KEYS: tuple[str, ...] = (
    "OCTOPUS_API_KEY",
    "MELCLOUD_PASSWORD",
)


def _import_keyring() -> Any | None:
    try:
        import keyring

        return keyring
    except Exception:
        return None


def is_keyring_available(*, keyring_module: Any | None = None) -> bool:
    """Return True when a functional system keyring backend is available."""
    if keyring_module is None and os.environ.get(
        "ENERGY_CONSUMPTION_DISABLE_KEYRING", ""
    ).strip().lower() in ("1", "true", "yes"):
        return False
    kr = keyring_module if keyring_module is not None else _import_keyring()
    if kr is None:
        return False
    try:
        backend = kr.get_keyring()
        backend_name = type(backend).__name__.lower()
        # Reject fail/null/chainer-without-backends fallbacks.
        if "fail" in backend_name or "null" in backend_name:
            return False
        return True
    except Exception:
        return False


def get_secret(
    key: str,
    *,
    service_name: str = KEYRING_SERVICE_NAME,
    keyring_module: Any | None = None,
) -> str | None:
    """Retrieve a secret from the OS keyring, returning None if unavailable."""
    kr = keyring_module if keyring_module is not None else _import_keyring()
    if kr is None or not is_keyring_available(keyring_module=kr):
        return None
    try:
        value = kr.get_password(service_name, key)
        return str(value) if value else None
    except Exception:
        return None


def set_secret(
    key: str,
    value: str,
    *,
    service_name: str = KEYRING_SERVICE_NAME,
    keyring_module: Any | None = None,
) -> bool:
    """Store a secret in the OS keyring. Returns True on success."""
    kr = keyring_module if keyring_module is not None else _import_keyring()
    if kr is None or not is_keyring_available(keyring_module=kr):
        return False
    try:
        kr.set_password(service_name, key, value)
        return True
    except Exception:
        return False


def delete_secret(
    key: str,
    *,
    service_name: str = KEYRING_SERVICE_NAME,
    keyring_module: Any | None = None,
) -> bool:
    """Delete a secret from the OS keyring if present."""
    kr = keyring_module if keyring_module is not None else _import_keyring()
    if kr is None or not is_keyring_available(keyring_module=kr):
        return False
    try:
        kr.delete_password(service_name, key)
        return True
    except Exception:
        return False
