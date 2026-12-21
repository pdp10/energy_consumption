# Home Energy & Heat Pump Dashboard (`energy-consumption`)

[![CI](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml/badge.svg)](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue?logo=python&logoColor=white)](pyproject.toml)
[![OS](https://img.shields.io/badge/OS-Linux%20%7C%20macOS%20%7C%20Windows-informational)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-261230.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.2.0-brightgreen)](CHANGELOG.md)

A local, on-demand Python Streamlit web dashboard (runs in Chrome or any browser at `http://localhost:8501`) that correlates whole-house electricity usage from the **Octopus Energy REST API** with Air-to-Water (ATW / Ecodan) heat pump consumption from **Mitsubishi Electric MELCloud** (via `pymelcloud`).

Works cross-platform on **Linux (Ubuntu LTS), macOS, and Windows** with Python **3.12, 3.13, and 3.14**.

---

## Highlights

- **Clear Energy & Efficiency Breakdown**: Displays **Total House kWh**, **Heat Pump kWh** (Space Heating vs. Domestic Hot Water), **Remaining Household kWh**, **Heat Pump Share (%)**, and **COP / SCOP** (`Heat Produced ÷ Electricity Consumed`).
- **Octopus Tariff Cost Analysis**: Automatically fetches half-hourly Octopus unit rates (e.g., Cosy, Agile, Intelligent, Flexible) and standing charges—or uses an optional flat rate—to compute daily £ cost and effective p/kWh.
- **Outdoor Temperature Overlay**: Optional free **Open-Meteo** weather overlay (°C) on the daily comparison chart plus a **COP vs. Outdoor Temperature** efficiency scatter plot.
- **MELCloud Rate-Limit Safe & Persistent Local SQLite Cache**:
  - Persists completed past days locally in a platform-native SQLite cache so reopening days later fetches only missing/recent delta days.
  - Adjusting date filters inside cached history makes **zero** network calls.
  - Ranges `> 28` days are chunked automatically with polite delays, plus a 60-second cooldown guard on manual refreshes.
- **Strong Local Encryption (AES-256-GCM + Scrypt) & GUI Settings**: Configure credentials, tariff options, and weather coordinates right inside **⚙️ Settings** in the browser. All sensitive credentials are encrypted locally with **AES-256-GCM** (random 96-bit nonces + field-bound AAD) using either an automatic 256-bit master key in your native OS Keyring (GNOME Keyring, macOS Keychain, Windows Credential Manager) or an optional **Master Passphrase** derived with memory-hard **Scrypt** (zero key stored on disk).
- **Demo Mode**: Explore the full UI (including COP, Octopus Cosy pricing, and outdoor weather) before connecting accounts.

---

## Prerequisites

- Python **3.12+** (`3.12`, `3.13`, or `3.14`)
  - **Ubuntu / Debian**: `sudo apt update && sudo apt install -y python3-venv python3-pip`
  - **macOS**: Install Python 3.12+ from [python.org](https://www.python.org/downloads/macos/) or `brew install python@3.13`
  - **Windows**: Install Python 3.12+ from [python.org](https://www.python.org/downloads/windows/) (check *"Add python.exe to PATH"*)

---

## Quick Start (Linux, macOS & Windows)

### Option A: One-command install with `pipx` (Recommended)

```bash
pipx install git+https://github.com/pdp10/energy_consumption.git
energy-dashboard
```

### Option B: Local virtual environment from source

1. **Clone the repository**
   ```bash
   git clone git@github.com:pdp10/energy_consumption.git
   cd energy_consumption
   ```

2. **Create and activate a virtual environment**
   - **Linux / macOS**:
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```
   - **Windows (PowerShell)**:
     ```powershell
     py -m venv .venv
     .\.venv\Scripts\Activate.ps1
     ```

3. **Install the package**
   ```bash
   python -m pip install --upgrade pip
   pip install -e .
   ```
   *(Alternatively: `pip install -r requirements.txt`.)*

4. **Launch in your browser**
   ```bash
   energy-dashboard
   # Or directly via Streamlit:
   streamlit run app.py
   ```
   Your browser opens `http://localhost:8501`.

5. **Configure credentials**
   - Open **⚙️ Settings** in the left sidebar to enter and save your Octopus Energy and MELCloud credentials (plus optional tariff & weather settings), **or**
   - Copy `.env.example` to `.env` in the repository directory and edit it manually (see [docs/configuration.md](docs/configuration.md)).

> **Tip (Chrome App Mode):** In Google Chrome, open `http://localhost:8501` and choose **⋮ → Cast, save, and share → Install page as app** for a clean standalone app window on Linux, macOS, or Windows. Use the **⏻ Stop Dashboard** button in the sidebar (or `energy-dashboard --stop`) to shut down the local server cleanly.

---

## Documentation

- [Configuration Guide](docs/configuration.md) — GUI Settings, `.env` search paths on Linux/macOS/Windows, OS Keyring, Octopus Energy & MELCloud setup.
- [Architecture & Rate-Limit Strategy](docs/architecture.md) — Module layout, API contracts, SQLite caching behavior, and edge-case handling.
- [Development & Testing Guide](docs/development.md) — Local dev setup, running unit/integration/live tests, linting, type-checking, and releasing.
- [Contributing Guidelines](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [Security Policy](SECURITY.md)

---

## Testing & Quality Checks

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run unit & integration tests with coverage
pytest tests/unit tests/integration --cov=energy_consumption --cov-report=term-missing

# Lint, format check, and static type check
ruff check src tests
ruff format --check src tests
mypy src tests
```

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.
