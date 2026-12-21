"""Authenticated local encryption (AES-256-GCM + Scrypt) for stored credentials."""

from __future__ import annotations

import base64
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from energy_consumption.secrets_store import (
    delete_secret,
    get_secret,
    is_keyring_available,
    set_secret,
)

ENC_PREFIX = "enc:v1:"
KEY_BYTES = 32  # 256-bit AES-GCM key
NONCE_BYTES = 12  # 96-bit GCM nonce
SALT_BYTES = 16
SCRYPT_N = 2**15  # 32 MiB memory-hard KDF
SCRYPT_R = 8
SCRYPT_P = 1

MASTER_KEY_SECRET_NAME = "MASTER_ENCRYPTION_KEY_V1"
VERIFICATION_FIELD = "ENCRYPTION_CHECK"
VERIFICATION_PLAINTEXT = "energy-consumption-vault-ok"

ENCRYPTED_ENV_KEYS: tuple[str, ...] = (
    "OCTOPUS_API_KEY",
    "OCTOPUS_MPAN",
    "OCTOPUS_SERIAL",
    "OCTOPUS_ACCOUNT_NUMBER",
    "MELCLOUD_EMAIL",
    "MELCLOUD_PASSWORD",
)


class CredentialCryptoError(RuntimeError):
    """Base error for credential encryption or decryption failures."""


class CredentialUnlockRequiredError(CredentialCryptoError):
    """Raised when passphrase-encrypted credentials require unlocking."""


class InvalidPassphraseError(CredentialCryptoError):
    """Raised when decryption fails due to an invalid passphrase, key, or tampering."""


def is_encrypted_value(value: str) -> bool:
    """Return True if a stored value uses the ``enc:v1:`` ciphertext envelope."""
    return value.strip().startswith(ENC_PREFIX)


def generate_master_key() -> bytes:
    """Generate a cryptographically secure 256-bit master key."""
    return os.urandom(KEY_BYTES)


def generate_salt() -> str:
    """Generate a URL-safe base64-encoded 128-bit KDF salt."""
    return base64.urlsafe_b64encode(os.urandom(SALT_BYTES)).decode("ascii")


def derive_key_from_passphrase(passphrase: str, salt_b64: str) -> bytes:
    """Derive a 256-bit AES key from a user passphrase using memory-hard Scrypt."""
    if not passphrase:
        raise ValueError("Passphrase cannot be empty.")
    try:
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
    except Exception as exc:
        raise CredentialCryptoError("Invalid encryption salt format.") from exc
    if len(salt) < 8:
        raise CredentialCryptoError("Encryption salt is too short.")

    kdf = Scrypt(salt=salt, length=KEY_BYTES, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(passphrase.encode("utf-8"))


def _aad_for_field(field_name: str) -> bytes:
    return f"energy-consumption:v1:{field_name}".encode()


def encrypt_value(plaintext: str, key: bytes, *, field_name: str) -> str:
    """Encrypt a plaintext string with AES-256-GCM bound to ``field_name`` via AAD."""
    if len(key) != KEY_BYTES:
        raise ValueError(f"AES-256-GCM key must be exactly {KEY_BYTES} bytes.")
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _aad_for_field(field_name))
    encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return f"{ENC_PREFIX}{encoded}"


def decrypt_value(token: str, key: bytes, *, field_name: str) -> str:
    """Decrypt an ``enc:v1:`` AES-256-GCM ciphertext and verify integrity + AAD."""
    if len(key) != KEY_BYTES:
        raise ValueError(f"AES-256-GCM key must be exactly {KEY_BYTES} bytes.")
    cleaned = token.strip()
    if not cleaned.startswith(ENC_PREFIX):
        raise CredentialCryptoError("Value is not an encrypted enc:v1: token.")

    encoded = cleaned[len(ENC_PREFIX) :]
    try:
        raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
    except Exception as exc:
        raise InvalidPassphraseError("Encrypted credential payload is corrupted.") from exc

    if len(raw) <= NONCE_BYTES + 16:
        raise InvalidPassphraseError("Encrypted credential payload is truncated.")

    nonce = raw[:NONCE_BYTES]
    ciphertext = raw[NONCE_BYTES:]
    try:
        plaintext_bytes = AESGCM(key).decrypt(nonce, ciphertext, _aad_for_field(field_name))
    except InvalidTag as exc:
        raise InvalidPassphraseError(
            "Decryption failed: invalid passphrase/key or tampered credential data."
        ) from exc
    return plaintext_bytes.decode("utf-8")


def create_verification_token(key: bytes) -> str:
    """Create an encrypted verification sentinel to validate passphrases quickly."""
    return encrypt_value(VERIFICATION_PLAINTEXT, key, field_name=VERIFICATION_FIELD)


def verify_key_against_token(token: str, key: bytes) -> bool:
    """Return True if ``key`` validly decrypts ``token`` to the expected sentinel."""
    try:
        return decrypt_value(token, key, field_name=VERIFICATION_FIELD) == VERIFICATION_PLAINTEXT
    except CredentialCryptoError:
        return False


def _decode_key_b64(encoded: str) -> bytes | None:
    try:
        raw = base64.urlsafe_b64decode(encoded.strip().encode("ascii"))
    except Exception:
        return None
    return raw if len(raw) == KEY_BYTES else None


def _write_key_file(key_file: Path, key_b64: str) -> None:
    key_file.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(key_file.parent, stat.S_IRWXU)
        except OSError:
            pass

    fd, tmp_name = tempfile.mkstemp(prefix=".master.key.tmp.", dir=str(key_file.parent), text=True)
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{key_b64}\n")
        os.replace(tmp_path, key_file)
        if os.name == "posix":
            os.chmod(key_file, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_auto_master_key(
    key_file: Path,
    *,
    keyring_module: Any | None = None,
) -> tuple[bytes, str] | None:
    """Load an existing automatic 256-bit master key from OS Keyring or local keyfile."""
    if is_keyring_available(keyring_module=keyring_module):
        kr_val = get_secret(MASTER_KEY_SECRET_NAME, keyring_module=keyring_module)
        if kr_val:
            decoded = _decode_key_b64(kr_val)
            if decoded is not None:
                return decoded, "keyring"

    if key_file.is_file():
        decoded = _decode_key_b64(key_file.read_text(encoding="utf-8"))
        if decoded is not None:
            return decoded, "keyfile"

    return None


def get_or_create_auto_master_key(
    key_file: Path,
    *,
    keyring_module: Any | None = None,
) -> tuple[bytes, str]:
    """Retrieve or generate the 256-bit automatic master key.

    Prefers storing the key in the native OS Keyring (GNOME Keyring, macOS
    Keychain, Windows Credential Manager); falls back to an owner-only (0600)
    local keyfile on headless environments.
    """
    existing = load_auto_master_key(key_file, keyring_module=keyring_module)
    if existing is not None:
        return existing

    new_key = generate_master_key()
    key_b64 = base64.urlsafe_b64encode(new_key).decode("ascii")

    if is_keyring_available(keyring_module=keyring_module) and set_secret(
        MASTER_KEY_SECRET_NAME, key_b64, keyring_module=keyring_module
    ):
        return new_key, "keyring"

    _write_key_file(key_file, key_b64)
    return new_key, "keyfile"


def delete_auto_master_key(
    key_file: Path,
    *,
    keyring_module: Any | None = None,
) -> None:
    """Remove any stored automatic master key from OS Keyring and local keyfile."""
    delete_secret(MASTER_KEY_SECRET_NAME, keyring_module=keyring_module)
    key_file.unlink(missing_ok=True)
