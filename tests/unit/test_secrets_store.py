"""Unit tests for optional OS keyring secret storage."""

from __future__ import annotations

import unittest

from energy_consumption.secrets_store import (
    delete_secret,
    get_secret,
    is_keyring_available,
    set_secret,
)


class _WorkingBackend:
    pass


class _FailKeyringBackend:
    pass


class _FakeKeyringModule:
    def __init__(self, *, working: bool = True) -> None:
        self._working = working
        self._store: dict[tuple[str, str], str] = {}

    def get_keyring(self) -> object:
        return _WorkingBackend() if self._working else _FailKeyringBackend()

    def set_password(self, service: str, key: str, value: str) -> None:
        self._store[(service, key)] = value

    def get_password(self, service: str, key: str) -> str | None:
        return self._store.get((service, key))

    def delete_password(self, service: str, key: str) -> None:
        self._store.pop((service, key), None)


class TestSecretsStore(unittest.TestCase):
    def test_working_keyring_roundtrip(self) -> None:
        kr = _FakeKeyringModule(working=True)
        self.assertTrue(is_keyring_available(keyring_module=kr))
        self.assertTrue(set_secret("OCTOPUS_API_KEY", "sk_live_secret", keyring_module=kr))
        self.assertEqual(get_secret("OCTOPUS_API_KEY", keyring_module=kr), "sk_live_secret")
        self.assertTrue(delete_secret("OCTOPUS_API_KEY", keyring_module=kr))
        self.assertIsNone(get_secret("OCTOPUS_API_KEY", keyring_module=kr))

    def test_fail_backend_is_rejected_cleanly(self) -> None:
        kr = _FakeKeyringModule(working=False)
        self.assertFalse(is_keyring_available(keyring_module=kr))
        self.assertFalse(set_secret("OCTOPUS_API_KEY", "x", keyring_module=kr))
        self.assertIsNone(get_secret("OCTOPUS_API_KEY", keyring_module=kr))


if __name__ == "__main__":
    unittest.main()
