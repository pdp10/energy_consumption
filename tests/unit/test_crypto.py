"""Unit tests for AES-256-GCM + Scrypt local credential encryption."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from energy_consumption.crypto import (
    ENC_PREFIX,
    InvalidPassphraseError,
    create_verification_token,
    decrypt_value,
    delete_auto_master_key,
    derive_key_from_passphrase,
    encrypt_value,
    generate_master_key,
    generate_salt,
    get_or_create_auto_master_key,
    is_encrypted_value,
    load_auto_master_key,
    verify_key_against_token,
)


class _WorkingBackend:
    pass


class _FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_keyring(self) -> object:
        return _WorkingBackend()

    def set_password(self, service: str, key: str, value: str) -> None:
        self.store[(service, key)] = value

    def get_password(self, service: str, key: str) -> str | None:
        return self.store.get((service, key))

    def delete_password(self, service: str, key: str) -> None:
        self.store.pop((service, key), None)


class _NoKeyring:
    def get_keyring(self) -> object:
        class _FailBackend:
            pass

        return _FailBackend()


class TestCrypto(unittest.TestCase):
    def test_aes_gcm_roundtrip_random_nonce_and_aad_binding(self) -> None:
        key = generate_master_key()
        tok1 = encrypt_value("sk_live_secret", key, field_name="OCTOPUS_API_KEY")
        tok2 = encrypt_value("sk_live_secret", key, field_name="OCTOPUS_API_KEY")

        self.assertTrue(is_encrypted_value(tok1))
        self.assertTrue(tok1.startswith(ENC_PREFIX))
        # Fresh random 96-bit nonce produces distinct ciphertexts for identical plaintext.
        self.assertNotEqual(tok1, tok2)

        self.assertEqual(decrypt_value(tok1, key, field_name="OCTOPUS_API_KEY"), "sk_live_secret")
        self.assertEqual(decrypt_value(tok2, key, field_name="OCTOPUS_API_KEY"), "sk_live_secret")

        # Field-swapping attack rejected via GCM AAD.
        with self.assertRaises(InvalidPassphraseError):
            decrypt_value(tok1, key, field_name="MELCLOUD_PASSWORD")

        # Tampered ciphertext rejected via GCM authentication tag.
        tampered = tok1[:-4] + ("AAAA" if not tok1.endswith("AAAA") else "BBBB")
        with self.assertRaises(InvalidPassphraseError):
            decrypt_value(tampered, key, field_name="OCTOPUS_API_KEY")

        # Wrong key rejected.
        with self.assertRaises(InvalidPassphraseError):
            decrypt_value(tok1, generate_master_key(), field_name="OCTOPUS_API_KEY")

    def test_scrypt_passphrase_derivation_and_verification_token(self) -> None:
        salt = generate_salt()
        key = derive_key_from_passphrase("correct-horse-battery-staple", salt)
        wrong_key = derive_key_from_passphrase("wrong-passphrase", salt)
        self.assertEqual(len(key), 32)
        self.assertNotEqual(key, wrong_key)

        sentinel = create_verification_token(key)
        self.assertTrue(verify_key_against_token(sentinel, key))
        self.assertFalse(verify_key_against_token(sentinel, wrong_key))

    def test_auto_master_key_keyring_and_keyfile_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / ".master.key"
            kr = _FakeKeyring()

            # Uses keyring when available -> does not write keyfile.
            k1, storage1 = get_or_create_auto_master_key(key_file, keyring_module=kr)
            self.assertEqual(storage1, "keyring")
            self.assertFalse(key_file.exists())

            loaded = load_auto_master_key(key_file, keyring_module=kr)
            assert loaded is not None
            self.assertEqual(loaded, (k1, "keyring"))

            delete_auto_master_key(key_file, keyring_module=kr)
            self.assertIsNone(load_auto_master_key(key_file, keyring_module=kr))

            # Falls back to 0600 local keyfile when no OS keyring is available.
            k2, storage2 = get_or_create_auto_master_key(key_file, keyring_module=_NoKeyring())
            self.assertEqual(storage2, "keyfile")
            self.assertTrue(key_file.is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)

            loaded2 = load_auto_master_key(key_file, keyring_module=_NoKeyring())
            assert loaded2 is not None
            self.assertEqual(loaded2, (k2, "keyfile"))


if __name__ == "__main__":
    unittest.main()
