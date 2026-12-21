"""Unit tests for package versioning, public exports, and CLI launcher."""

from __future__ import annotations

import io
import re
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import energy_consumption
from energy_consumption import cli


class TestVersionAndCli(unittest.TestCase):
    def test_version_follows_semver(self) -> None:
        self.assertRegex(
            energy_consumption.__version__,
            re.compile(r"^\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.]+)?$"),
        )

    def test_public_exports_exist(self) -> None:
        for symbol in energy_consumption.__all__:
            self.assertTrue(hasattr(energy_consumption, symbol), f"Missing export: {symbol}")

    def test_cli_version_flag(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(energy_consumption.__version__, buf.getvalue())

    def test_cli_builds_streamlit_command(self) -> None:
        completed = MagicMock(returncode=0)
        with patch("energy_consumption.cli.subprocess.run", return_value=completed) as mock_run:
            exit_code = cli.main(["--port", "8502", "--address", "0.0.0.0", "--headless"])

        self.assertEqual(exit_code, 0)
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        self.assertIn("streamlit", cmd)
        self.assertIn("run", cmd)
        self.assertIn("8502", cmd)
        self.assertIn("0.0.0.0", cmd)
        self.assertIn("--server.headless", cmd)
        self.assertTrue(any(str(arg).endswith("dashboard.py") for arg in cmd))


if __name__ == "__main__":
    unittest.main()
