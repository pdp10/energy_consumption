"""Command-line entry point for launching the Home Energy & Heat Pump Dashboard."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from energy_consumption._version import __version__


def _dashboard_script_path() -> Path:
    """Return the absolute path to the packaged Streamlit dashboard script."""
    return Path(__file__).resolve().parent / "dashboard.py"


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="energy-dashboard",
        description=(
            "Launch the local Octopus Energy & MELCloud Air-to-Water Heat Pump "
            "Streamlit dashboard."
        ),
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8501,
        help="Local port for the Streamlit server (default: 8501).",
    )
    parser.add_argument(
        "--address",
        default="localhost",
        help="Host interface to bind Streamlit to (default: localhost).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Streamlit without automatically opening a browser window.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning a process exit code."""
    parser = build_parser()
    args, extra_streamlit_args = parser.parse_known_args(argv)

    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(_dashboard_script_path()),
        "--server.port",
        str(args.port),
        "--server.address",
        args.address,
    ]
    if args.headless:
        cmd.extend(["--server.headless", "true"])
    cmd.extend(extra_streamlit_args)

    completed = subprocess.run(cmd, check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
