"""Unit tests for configuration and .env loading."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from energy_consumption.config import (
    MANAGED_ENV_VARS,
    REQUIRED_ENV_VARS,
    _parse_dotenv_fallback,
    clear_env_credentials,
    default_config_dir,
    default_writable_env_path,
    discover_env_file,
    load_dotenv_file,
    load_settings,
    save_env_settings,
)


def _isolated_env(*, disable_keyring: bool = True) -> dict[str, str]:
    """Return a copy of os.environ with app variables removed (preserving OS vars on Windows)."""
    cleaned = {k: v for k, v in os.environ.items() if k not in MANAGED_ENV_VARS}
    if disable_keyring:
        cleaned["ENERGY_CONSUMPTION_DISABLE_KEYRING"] = "1"
    return cleaned


class TestConfig(unittest.TestCase):
    def test_load_settings_complete_environ(self) -> None:
        env = {
            "OCTOPUS_API_KEY": " sk_live_abc ",
            "OCTOPUS_MPAN": "1234567890123",
            "OCTOPUS_SERIAL": "12A3456789",
            "MELCLOUD_EMAIL": "user@example.com",
            "MELCLOUD_PASSWORD": "secret",
            "LOCAL_TIMEZONE": "UTC",
        }
        settings = load_settings(environ=env)
        self.assertTrue(settings.is_live_ready)
        self.assertEqual(settings.missing_env_vars, ())
        self.assertEqual(settings.timezone_name, "UTC")
        assert settings.octopus is not None
        assert settings.melcloud is not None
        self.assertEqual(settings.octopus.api_key, "sk_live_abc")
        self.assertEqual(settings.octopus.timezone_name, "UTC")
        self.assertEqual(settings.melcloud.email, "user@example.com")

    def test_load_settings_missing_vars(self) -> None:
        settings = load_settings(environ={"OCTOPUS_API_KEY": "only_key"})
        self.assertFalse(settings.is_live_ready)
        self.assertIsNone(settings.octopus)
        self.assertIsNone(settings.melcloud)
        self.assertEqual(
            settings.missing_env_vars,
            tuple(v for v in REQUIRED_ENV_VARS if v != "OCTOPUS_API_KEY"),
        )
        self.assertEqual(settings.timezone_name, "Europe/London")

    def test_parse_dotenv_fallback_handles_comments_and_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# Comment line",
                        "",
                        "OCTOPUS_API_KEY='sk_live_quoted'",
                        'MELCLOUD_PASSWORD="pass=with=equals"',
                        "LOCAL_TIMEZONE=Europe/London",
                        "INVALID_LINE_WITHOUT_EQUALS",
                    ]
                ),
                encoding="utf-8",
            )
            parsed = _parse_dotenv_fallback(env_path)
            self.assertEqual(parsed["OCTOPUS_API_KEY"], "sk_live_quoted")
            self.assertEqual(parsed["MELCLOUD_PASSWORD"], "pass=with=equals")
            self.assertEqual(parsed["LOCAL_TIMEZONE"], "Europe/London")
            self.assertNotIn("INVALID_LINE_WITHOUT_EQUALS", parsed)

    def test_load_dotenv_file_missing_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(load_dotenv_file(Path(tmp) / "does_not_exist.env"))

    def test_load_settings_reads_env_file_into_environ(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "OCTOPUS_API_KEY=sk_live_file",
                        "OCTOPUS_MPAN=9999999999999",
                        "OCTOPUS_SERIAL=SER001",
                        "MELCLOUD_EMAIL=file@example.com",
                        "MELCLOUD_PASSWORD=filepass",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, _isolated_env(), clear=True):
                settings = load_settings(env_file=env_path)
                self.assertTrue(settings.is_live_ready)
                self.assertEqual(settings.encryption_mode, "auto")
                assert settings.octopus is not None and settings.melcloud is not None
                self.assertEqual(settings.octopus.api_key, "sk_live_file")
                self.assertEqual(settings.octopus.mpan, "9999999999999")
                self.assertEqual(settings.melcloud.password, "filepass")

            # Plaintext .env was automatically encrypted in place on first load!
            encrypted_text = env_path.read_text(encoding="utf-8")
            self.assertIn("ENCRYPTION_MODE=auto", encrypted_text)
            self.assertIn("enc:v1:", encrypted_text)
            self.assertNotIn("sk_live_file", encrypted_text)
            self.assertNotIn("filepass", encrypted_text)

    def test_discover_env_file_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd_dir = root / "cwd"
            home_dir = root / "home"
            xdg_dir = root / "xdg"
            repo_dir = root / "repo"
            explicit_file = root / "custom.env"

            cwd_dir.mkdir()
            (xdg_dir / "energy-consumption").mkdir(parents=True)
            repo_dir.mkdir()

            # 1. Nothing exists -> None
            self.assertIsNone(
                discover_env_file(
                    cwd=cwd_dir,
                    home=home_dir,
                    repo_root=repo_dir,
                    environ={},
                    platform_name="linux",
                )
            )

            # 2. Repo root fallback
            repo_env = repo_dir / ".env"
            repo_env.write_text("OCTOPUS_API_KEY=repo\n", encoding="utf-8")
            self.assertEqual(
                discover_env_file(
                    cwd=cwd_dir,
                    home=home_dir,
                    repo_root=repo_dir,
                    environ={},
                    platform_name="linux",
                ),
                repo_env,
            )

            # 3. XDG config overrides repo root
            xdg_env = xdg_dir / "energy-consumption" / ".env"
            xdg_env.write_text("OCTOPUS_API_KEY=xdg\n", encoding="utf-8")
            self.assertEqual(
                discover_env_file(
                    cwd=cwd_dir,
                    home=home_dir,
                    repo_root=repo_dir,
                    environ={"XDG_CONFIG_HOME": str(xdg_dir)},
                    platform_name="linux",
                ),
                xdg_env,
            )

            # 4. CWD .env overrides XDG config
            cwd_env = cwd_dir / ".env"
            cwd_env.write_text("OCTOPUS_API_KEY=cwd\n", encoding="utf-8")
            self.assertEqual(
                discover_env_file(
                    cwd=cwd_dir,
                    home=home_dir,
                    repo_root=repo_dir,
                    environ={"XDG_CONFIG_HOME": str(xdg_dir)},
                    platform_name="linux",
                ),
                cwd_env,
            )

            # 5. ENERGY_CONSUMPTION_ENV_FILE overrides everything
            explicit_file.write_text("OCTOPUS_API_KEY=explicit\n", encoding="utf-8")
            self.assertEqual(
                discover_env_file(
                    cwd=cwd_dir,
                    home=home_dir,
                    repo_root=repo_dir,
                    environ={
                        "XDG_CONFIG_HOME": str(xdg_dir),
                        "ENERGY_CONSUMPTION_ENV_FILE": str(explicit_file),
                    },
                    platform_name="linux",
                ),
                explicit_file,
            )

    def test_cross_platform_config_dirs(self) -> None:
        home = Path("/Users/tester")
        self.assertEqual(
            default_config_dir(home=home, environ={}, platform_name="darwin"),
            home / "Library" / "Application Support" / "energy-consumption",
        )
        self.assertEqual(
            default_config_dir(
                home=home,
                environ={"APPDATA": "/Users/tester/AppData/Roaming"},
                platform_name="win32",
            ),
            Path("/Users/tester/AppData/Roaming") / "energy-consumption",
        )
        self.assertEqual(
            default_config_dir(home=home, environ={}, platform_name="linux"),
            home / ".config" / "energy-consumption",
        )

    def test_default_writable_env_path_and_save_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd_dir = root / "cwd"
            home_dir = root / "home"
            xdg_dir = root / "xdg"
            cwd_dir.mkdir()
            home_dir.mkdir()

            # When nothing exists yet, defaults to $XDG_CONFIG_HOME/energy-consumption/.env on Linux
            target = default_writable_env_path(
                cwd=cwd_dir,
                home=home_dir,
                repo_root=None,
                environ={"XDG_CONFIG_HOME": str(xdg_dir)},
                platform_name="linux",
            )
            self.assertEqual(target, xdg_dir / "energy-consumption" / ".env")

            # Seed an unrelated comment & custom variable, then save credentials.
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# My custom note\nCUSTOM_VAR=keep_me\n", encoding="utf-8")

            with patch.dict(os.environ, _isolated_env(), clear=True):
                saved = save_env_settings(
                    target,
                    {
                        "OCTOPUS_API_KEY": "sk_live_abc#123",
                        "OCTOPUS_MPAN": "1234567890123",
                        "OCTOPUS_SERIAL": "12A3456789",
                        "MELCLOUD_EMAIL": "user@example.com",
                        "MELCLOUD_PASSWORD": "my pass=word",
                        "LOCAL_TIMEZONE": "Europe/London",
                    },
                )
                self.assertEqual(saved, target)

                # Verify owner-only permissions (0600) on POSIX.
                if os.name == "posix":
                    mode = stat.S_IMODE(target.stat().st_mode)
                    self.assertEqual(mode, 0o600)

                raw_text = target.read_text(encoding="utf-8")
                self.assertIn("# My custom note", raw_text)
                self.assertIn("CUSTOM_VAR=keep_me", raw_text)
                # Encrypted by default: no plaintext credentials on disk!
                self.assertNotIn("sk_live_abc#123", raw_text)
                self.assertNotIn("my pass=word", raw_text)
                self.assertIn("enc:v1:", raw_text)

                # Verify clean decrypted round-trip through load_settings().
                settings = load_settings(env_file=target)
                self.assertTrue(settings.is_live_ready)
                self.assertEqual(settings.encryption_mode, "auto")
                assert settings.octopus is not None and settings.melcloud is not None
                self.assertEqual(settings.octopus.api_key, "sk_live_abc#123")
                self.assertEqual(settings.melcloud.password, "my pass=word")

                # Verify clearing credentials removes only managed credential keys.
                clear_env_credentials(target)
                after_clear = target.read_text(encoding="utf-8")
                self.assertIn("CUSTOM_VAR=keep_me", after_clear)
                self.assertIn("LOCAL_TIMEZONE=Europe/London", after_clear)
                self.assertNotIn("OCTOPUS_API_KEY", after_clear)
                self.assertNotIn("MELCLOUD_PASSWORD", after_clear)

    def test_passphrase_encrypted_save_lock_and_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            with patch.dict(os.environ, _isolated_env(), clear=True):
                save_env_settings(
                    env_path,
                    {
                        "OCTOPUS_API_KEY": "sk_live_vault",
                        "OCTOPUS_MPAN": "1234567890123",
                        "OCTOPUS_SERIAL": "12A3456789",
                        "MELCLOUD_EMAIL": "vault@example.com",
                        "MELCLOUD_PASSWORD": "ultra-secret-password",
                    },
                    encrypt=True,
                    passphrase="strong-master-passphrase",
                )

            raw_text = env_path.read_text(encoding="utf-8")
            self.assertIn("ENCRYPTION_MODE=passphrase", raw_text)
            self.assertNotIn("sk_live_vault", raw_text)
            self.assertNotIn("ultra-secret-password", raw_text)
            self.assertFalse((Path(tmp) / ".master.key").exists())

            # Without passphrase -> locked cleanly.
            with patch.dict(os.environ, _isolated_env(), clear=True):
                locked = load_settings(env_file=env_path)
            self.assertTrue(locked.credentials_locked)
            self.assertFalse(locked.is_live_ready)

            # Wrong passphrase -> locked with clear error.
            with patch.dict(os.environ, _isolated_env(), clear=True):
                wrong = load_settings(env_file=env_path, passphrase="wrong-password")
            self.assertTrue(wrong.credentials_locked)
            self.assertIsNotNone(wrong.encryption_error)

            # Correct passphrase -> unlocked in memory.
            with patch.dict(os.environ, _isolated_env(), clear=True):
                unlocked = load_settings(env_file=env_path, passphrase="strong-master-passphrase")
            self.assertFalse(unlocked.credentials_locked)
            self.assertTrue(unlocked.is_live_ready)
            assert unlocked.octopus is not None and unlocked.melcloud is not None
            self.assertEqual(unlocked.octopus.api_key, "sk_live_vault")
            self.assertEqual(unlocked.melcloud.password, "ultra-secret-password")

    def test_keyring_backed_save_strips_secrets_from_dotenv_and_loads_them(self) -> None:
        class _Backend:
            pass

        class _FakeKeyring:
            def __init__(self) -> None:
                self.data: dict[tuple[str, str], str] = {}

            def get_keyring(self) -> object:
                return _Backend()

            def set_password(self, service: str, key: str, value: str) -> None:
                self.data[(service, key)] = value

            def get_password(self, service: str, key: str) -> str | None:
                return self.data.get((service, key))

            def delete_password(self, service: str, key: str) -> None:
                self.data.pop((service, key), None)

        fake_kr = _FakeKeyring()
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            save_env_settings(
                env_path,
                {
                    "OCTOPUS_API_KEY": "sk_live_kr",
                    "OCTOPUS_MPAN": "1234567890123",
                    "OCTOPUS_SERIAL": "12A3456789",
                    "MELCLOUD_EMAIL": "kr@example.com",
                    "MELCLOUD_PASSWORD": "kr_password",
                    "WEATHER_LOCATION": "Oxford",
                    "WEATHER_LATITUDE": "51.7520",
                    "WEATHER_LONGITUDE": "-1.2577",
                },
                encrypt=True,
                keyring_module=fake_kr,
            )

            raw_text = env_path.read_text(encoding="utf-8")
            self.assertNotIn("sk_live_kr", raw_text)
            self.assertNotIn("kr_password", raw_text)
            self.assertIn("ENCRYPTION_MODE=auto", raw_text)
            self.assertIn("USE_SYSTEM_KEYRING=true", raw_text)
            self.assertFalse((Path(tmp) / ".master.key").exists())

            with patch.dict(os.environ, _isolated_env(disable_keyring=False), clear=True):
                settings = load_settings(env_file=env_path, keyring_module=fake_kr)
            self.assertTrue(settings.is_live_ready)
            self.assertEqual(settings.key_storage, "keyring")
            assert settings.octopus is not None and settings.melcloud is not None
            assert settings.weather is not None
            self.assertEqual(settings.octopus.api_key, "sk_live_kr")
            self.assertEqual(settings.melcloud.password, "kr_password")
            self.assertEqual(settings.weather.location_name, "Oxford")


if __name__ == "__main__":
    unittest.main()
