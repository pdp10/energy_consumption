# Home Energy & Heat Pump Dashboard (`energy-consumption`)

[![CI](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml/badge.svg)](https://github.com/pdp10/energy_consumption/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-261230.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.1.0-brightgreen)](CHANGELOG.md)

A local, on-demand Python Streamlit dashboard that correlates whole-house electricity usage from the **Octopus Energy REST API** with Air-to-Water (ATW / Ecodan) heat pump consumption from **Mitsubishi Electric MELCloud** (via `pymelcloud`).

---

## Highlights

- **Clear Energy Breakdown**: Displays **Total House kWh**, **Heat Pump kWh** (with Space Heating vs. Domestic Hot Water breakdown), **Remaining Household kWh**, and **Heat Pump Share (%)**.
- **Interactive Visualizations**: Stacked or side-by-side daily comparison charts, heat pump share trend, half-hourly Octopus smart meter timeline, and average 30-minute daily load profile, plus CSV export.
- **MELCloud Rate-Limit Safe**:
  - Prefetches a 28-day window once on demand and caches responses in Streamlit (`@st.cache_data`, 1-hour TTL).
  - Adjusting date filters inside the cached window slices locally with **zero** network requests.
  - Longer date spans are automatically chunked into ≤ 28-day requests so MELCloud stays at daily granularity, with a polite delay between chunks.
  - Includes a 60-second cooldown guard on the manual **Refresh Data** button.
- **Demo Mode**: Explore the full UI with deterministic synthetic data before adding your credentials.
- **Packaged & Tested**: PEP 621 `src/` package layout, CLI entry point (`energy-dashboard`), unit + integration tests, static typing (`mypy`), linting (`ruff`), and GitHub Actions CI/CD.

---

## Prerequisites

- Python **3.10+** with `venv` and `pip`
  - On Ubuntu / Debian, if `venv` or `pip` is not yet installed:
    ```bash
    sudo apt update && sudo apt install -y python3-venv python3-pip
    ```

---

## Quick Start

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
