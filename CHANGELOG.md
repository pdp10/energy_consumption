# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-21

### Added
- Initial public release of the `energy-consumption` package and Streamlit dashboard.
- Octopus Energy REST API client (`energy_consumption.octopus_client`) with HTTP Basic Auth, automatic pagination, timezone-aware (`Europe/London`) daily rollups, and half-hourly records.
- MELCloud Air-to-Water (ATW) heat pump client (`energy_consumption.melcloud_client`) built on `pymelcloud`, with ≤28-day daily-granularity chunking, Heating + Hot Water + Cooling breakdown, and today's fallback support.
- Data alignment and summary analytics (`energy_consumption.analytics`) calculating Total House kWh, Heat Pump kWh, Remaining Household kWh, Heat Pump Share %, and Demo Mode synthetic data.
- Interactive Streamlit dashboard (`energy_consumption.dashboard` & root `app.py`) with 1-hour response caching, local date-filter slicing, 60-second MELCloud refresh cooldown guard, Plotly charts, and CSV export.
- CLI entry point (`energy-dashboard`) with `--version`, `--port`, `--address`, and `--headless` options.
- Comprehensive unit and integration test suites, documentation under `docs/`, MIT License, and GitHub Actions CI/CD workflows.

[Unreleased]: https://github.com/pdp10/energy_consumption/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/pdp10/energy_consumption/releases/tag/v0.1.0
