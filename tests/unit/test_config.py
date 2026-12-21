"""Unit tests for configuration and .env loading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from energy_consumption.config import (
    REQUIRED_ENV_VARS,
    _parse_dotenv_fallback,
    load_dotenv_file,
    load_settings,
)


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
            with patch.dict(os.environ, {}, clear=True):
                settings = load_settings(env_file=env_path)
                self.assertTrue(settings.is_live_ready)
                assert settings.octopus is not None
                self.assertEqual(settings.octopus.mpan, "9999999999999")


if __name__ == "__main__":
    unittest.main()
