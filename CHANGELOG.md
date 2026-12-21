# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-21

### Added
- **Cross-Platform Support (Linux, macOS & Windows)** targeting Python **3.12, 3.13, and 3.14**, verified in GitHub Actions across `ubuntu-latest`, `macos-latest`, and `windows-latest`.
- **Heat Pump COP & SCOP Tracking**: Extracts thermal energy produced (`ProducedHeating`, `ProducedHotWater`, `ProducedCooling`) from MELCloud reports to calculate daily COP and period SCOP (overall, space heating, and hot water).
- **Octopus Tariff & Cost Breakdown (£/day & p/kWh)**: Supports auto-discovery of Octopus electricity tariffs (Cosy, Agile, Intelligent, Flexible) via `OCTOPUS_ACCOUNT_NUMBER`, tariff code overrides, or fallback flat rates to compute daily electricity costs and effective average p/kWh.
- **Outdoor Temperature Overlay (Open-Meteo)**: Free, keyless weather client (`energy_consumption.weather_client`) with town/postcode geocoding, daily temperature overlay on the comparison chart, and a COP vs. Outdoor Temperature scatter plot.
- **Persistent Local SQLite Delta Cache**: Stores completed historical Octopus, MELCloud, and weather days in platform-native local storage so subsequent launches only fetch missing/recent days.
- **Strong Local Credential Encryption (AES-256-GCM + Scrypt)**: All sensitive credentials saved via **⚙️ Settings** (or `save_env_settings`) are encrypted at rest as `enc:v1:` AES-256-GCM ciphertexts with random 96-bit nonces and field-bound AAD—supporting both automatic 256-bit master keys (stored in OS Keyring: GNOME Keyring, macOS Keychain, Windows Credential Manager) and optional memory-hard **Scrypt** Master Passphrase mode (zero key stored on disk, with session unlock/lock UI).
- **Server Lifecycle Controls**: Added sidebar **⏻ Stop Dashboard** button and CLI `--open-if-running`, `--stop`, and `--status` flags across Linux, macOS, and Windows.

## [0.1.0] - 2026-12-21

### Added
- Initial public release of the `energy-consumption` package and Streamlit dashboard.
- Octopus Energy REST API client (`energy_consumption.octopus_client`) with HTTP Basic Auth, automatic pagination, and timezone-aware (`Europe/London`) half-hourly & daily rollups.
- MELCloud Air-to-Water (ATW) heat pump client (`energy_consumption.melcloud_client`) built on `pymelcloud` with ≤28-day chunking and Heating + Hot Water + Cooling breakdown.
- Data alignment & summary analytics (`energy_consumption.analytics`), interactive Streamlit dashboard, CLI launcher, unit & integration tests, MIT License, and GitHub Actions CI/CD.

[Unreleased]: https://github.com/pdp10/energy_consumption/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/pdp10/energy_consumption/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/pdp10/energy_consumption/releases/tag/v0.1.0
