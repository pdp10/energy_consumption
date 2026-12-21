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
        fake_proc = MagicMock(pid=4242)
        fake_proc.wait.return_value = 0
        with (
            patch("energy_consumption.cli.subprocess.Popen", return_value=fake_proc) as mock_popen,
            patch("energy_consumption.cli.write_pid_file"),
        ):
            exit_code = cli.main(["--port", "8502", "--address", "0.0.0.0", "--headless"])

        self.assertEqual(exit_code, 0)
        mock_popen.assert_called_once()
        cmd = mock_popen.call_args[0][0]
        self.assertIn("streamlit", cmd)
        self.assertIn("run", cmd)
        self.assertIn("8502", cmd)
        self.assertIn("0.0.0.0", cmd)
        self.assertIn("--server.headless", cmd)
        self.assertTrue(any(str(arg).endswith("dashboard.py") for arg in cmd))

    def test_cli_open_if_running_opens_browser_without_spawning_streamlit(self) -> None:
        with (
            patch("energy_consumption.cli._is_port_open", return_value=True),
            patch("energy_consumption.cli.webbrowser.open") as mock_open,
            patch("energy_consumption.cli.subprocess.Popen") as mock_popen,
        ):
            exit_code = cli.main(["--open-if-running", "--port", "8501"])

        self.assertEqual(exit_code, 0)
        mock_open.assert_called_once_with("http://localhost:8501")
        mock_popen.assert_not_called()

    def test_cli_status_and_stop_flags(self) -> None:
        with patch("energy_consumption.cli.read_running_pid", return_value=12345):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["--status"])
            self.assertEqual(rc, 0)
            self.assertIn("12345", buf.getvalue())

        with patch("energy_consumption.cli.stop_running_dashboard", return_value=True):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["--stop"])
            self.assertEqual(rc, 0)
            self.assertIn("Stopped", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
