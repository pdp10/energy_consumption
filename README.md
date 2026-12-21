# Home Energy & Heat Pump Dashboard (`energy-consumption`)

[![CI](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml/badge.svg)](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-261230.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.2.0-brightgreen)](CHANGELOG.md)

A local, on-demand Python Streamlit dashboard that correlates whole-house electricity usage from the **Octopus Energy REST API** with Air-to-Water (ATW / Ecodan) heat pump consumption from **Mitsubishi Electric MELCloud** (via `pymelcloud`).

---

## Highlights

- **Clear Energy & Efficiency Breakdown**: Displays **Total House kWh**, **Heat Pump kWh** (Space Heating vs. Domestic Hot Water), **Remaining Household kWh**, **Heat Pump Share (%)**, and **COP / SCOP** (`Heat Produced ÷ Electricity Consumed`).
- **Octopus Tariff Cost Analysis**: Automatically fetches half-hourly Octopus unit rates (e.g., Cosy, Agile, Intelligent, Flexible) and standing charges—or uses an optional flat rate—to compute daily £ cost and effective p/kWh.
- **Outdoor Temperature Overlay**: Optional free **Open-Meteo** weather overlay (°C) on the daily comparison chart plus a **COP vs. Outdoor Temperature** efficiency scatter plot.
- **MELCloud Rate-Limit Safe & Persistent Local SQLite Cache**:
  - Persists completed past days in `~/.local/share/energy-consumption/cache.db` (mode `0600`) so reopening days later fetches only missing/recent delta days.
  - Adjusting date filters inside cached history makes **zero** network calls.
  - Ranges `> 28` days are chunked automatically with polite delays, plus a 60-second cooldown guard on manual refreshes.
- **Ubuntu Desktop Ready**: Lightweight `.deb` installer, Ubuntu Applications menu launcher + SVG icon, GUI **⚙️ Settings** page (with optional GNOME Keyring secret storage & connection tester), and 1-click **⏻ Stop Dashboard** (`energy-dashboard --stop` / `--status`).
- **Demo Mode**: Explore the full UI (including COP, Octopus Cosy pricing, and outdoor weather) before connecting accounts.

---

## Prerequisites

- Python **3.12+** (`3.12`, `3.13`, `3.14`) with `venv` and `pip`
  - On Ubuntu / Debian, if `venv` or `pip` is not yet installed:
    ```bash
    sudo apt update && sudo apt install -y python3-venv python3-pip
    ```

---

## Install on Ubuntu LTS (`.deb` Package)

A lightweight `.deb` package (`Architecture: all`, compatible with Ubuntu 24.04 / 26.04 LTS on `amd64` and `arm64`) is built automatically on every GitHub Release and can also be built locally with `bash packaging/deb/build_deb.sh`.

1. **Install the `.deb` package** (requires internet access during install to populate `/opt/energy-consumption/venv`):
   ```bash
   sudo apt update
   sudo apt install ./energy-consumption_0.2.0-1_all.deb
   ```

2. **Launch and configure credentials in the GUI**
   - Open **Home Energy & Heat Pump Dashboard** from the Ubuntu Applications menu (or run `energy-dashboard` in a terminal).
   - Switch to **⚙️ Settings** in the sidebar, enter your Octopus Energy and MELCloud credentials, and click **Save Settings** (stored locally in `~/.config/energy-consumption/.env` with `0600` owner-only permissions).
   - *(Optional)* You can also test your connections right inside **⚙️ Settings**, or configure `.env` manually from `/etc/energy-consumption/env.example`.

To uninstall cleanly (including `/opt/energy-consumption/venv`):
```bash
sudo apt purge energy-consumption
```

---

## Quick Start (From Source)

1. **Clone the repository and enter the directory**
   ```bash
   git clone git@github.com:pdp10/energy_consumption.git
   cd energy_consumption
   ```

2. **Create and activate a virtual environment**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. **Install the package**
   ```bash
   pip install --upgrade pip
   pip install -e .
   ```
   *(Alternatively, install via `pip install -r requirements.txt`.)*

4. **Configure credentials**
   ```bash
   cp .env.example .env
   ```
   Populate `.env` with your Octopus Energy and MELCloud credentials (see [docs/configuration.md](docs/configuration.md)).

5. **Run the dashboard**
   ```bash
   # Using the installed CLI entry point:
   energy-dashboard

   # Or directly via Streamlit:
   streamlit run app.py
   ```
   The dashboard opens locally at `http://localhost:8501`.

---

## Documentation

- [Configuration Guide](docs/configuration.md) — Obtaining Octopus Energy & MELCloud credentials, `.env` variables, and timezone alignment.
- [Architecture & Rate-Limit Strategy](docs/architecture.md) — Module layout, API contracts, caching behavior, and edge-case handling.
- [Development & Testing Guide](docs/development.md) — Local dev environment, running unit/integration/live tests, linting, type-checking, and releasing.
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

# Or run with Python's built-in unittest (zero extra test dependencies)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Lint, format check, and static type check
ruff check src tests
ruff format --check src tests
mypy src tests
```

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.
