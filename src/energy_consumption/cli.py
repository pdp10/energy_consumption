"""Command-line entry point for launching and managing the Energy Dashboard."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Mapping, Sequence
from pathlib import Path

from energy_consumption._version import __version__


def _dashboard_script_path() -> Path:
    """Return the absolute path to the packaged Streamlit dashboard script."""
    return Path(__file__).resolve().parent / "dashboard.py"


def default_pid_file(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return the platform-native runtime PID file path (Linux/macOS/Windows)."""
    env = os.environ if environ is None else environ
    plat = platform_name if platform_name is not None else sys.platform
    explicit = env.get("ENERGY_CONSUMPTION_PID_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()

    home_dir = home if home is not None else Path.home()

    if plat.startswith("win"):
        local_app = env.get("LOCALAPPDATA", "").strip()
        base = Path(local_app) if local_app else home_dir / "AppData" / "Local"
        return base / "energy-consumption" / "dashboard.pid"

    if plat == "darwin":
        return home_dir / "Library" / "Caches" / "energy-consumption" / "dashboard.pid"

    xdg_runtime = env.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_runtime:
        return Path(xdg_runtime) / "energy-consumption" / "dashboard.pid"

    return home_dir / ".cache" / "energy-consumption" / "dashboard.pid"


def _is_pid_running(pid: int) -> bool:
    """Return True if a process with the given PID exists (POSIX & Windows)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process_query_limited_info = 0x1000
        still_active = 259
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is None:
            return False
        handle = kernel32.kernel32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return bool(exit_code.value == still_active)
            return False
        finally:
            kernel32.kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def read_running_pid(pid_file: Path | None = None) -> int | None:
    """Read the recorded dashboard PID if the process is still alive."""
    target = pid_file if pid_file is not None else default_pid_file()
    if not target.is_file():
        return None
    try:
        pid = int(target.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if _is_pid_running(pid):
        return pid
    target.unlink(missing_ok=True)
    return None


def write_pid_file(pid: int, pid_file: Path | None = None) -> Path:
    """Write the active dashboard PID to disk."""
    target = pid_file if pid_file is not None else default_pid_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{pid}\n", encoding="utf-8")
    return target


def stop_running_dashboard(pid_file: Path | None = None) -> bool:
    """Terminate a running dashboard recorded in pid_file (Linux/macOS/Windows).

    Returns True if a running process was signaled, False if none was running.
    """
    target = pid_file if pid_file is not None else default_pid_file()
    pid = read_running_pid(target)
    if pid is None:
        return False

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            target.unlink(missing_ok=True)
            return False

    target.unlink(missing_ok=True)
    return True


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return True if a TCP server is already accepting connections on host:port."""
    check_host = "127.0.0.1" if host in ("0.0.0.0", "localhost", "") else host
    try:
        with socket.create_connection((check_host, port), timeout=timeout):
            return True
    except OSError:
        return False


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="energy-dashboard",
        description=(
            "Launch or manage the local Octopus Energy & MELCloud Air-to-Water "
            "Heat Pump Streamlit dashboard."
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
    parser.add_argument(
        "--open-if-running",
        action="store_true",
        help=(
            "If the dashboard is already listening on the target port, open it "
            "in the default browser and exit cleanly (ideal for desktop launchers)."
        ),
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop a running energy-dashboard background server and exit.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print whether an energy-dashboard server is currently running.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning a process exit code."""
    parser = build_parser()
    args, extra_streamlit_args = parser.parse_known_args(argv)
    pid_file = default_pid_file()

    if args.status:
        pid = read_running_pid(pid_file)
        if pid is not None:
            print(f"energy-dashboard is running (PID {pid}).")
            return 0
        print("energy-dashboard is not running.")
        return 1

    if args.stop:
        if stop_running_dashboard(pid_file):
            print("Stopped energy-dashboard.")
            return 0
        print("energy-dashboard is not running.")
        return 0

    if args.open_if_running and _is_port_open(args.address, args.port):
        browser_host = "localhost" if args.address in ("0.0.0.0", "") else args.address
        webbrowser.open(f"http://{browser_host}:{args.port}")
        return 0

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

    proc = subprocess.Popen(cmd)
    write_pid_file(proc.pid, pid_file)
    try:
        return int(proc.wait())
    except KeyboardInterrupt:
        proc.terminate()
        return int(proc.wait())
    finally:
        pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
