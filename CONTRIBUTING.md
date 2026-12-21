# Contributing to `energy-consumption`

Thank you for considering contributing! This guide explains how to propose changes, run checks locally, and submit a pull request.

## Getting Started

1. Fork the repository and create a topic branch from `main`:
   ```bash
   git checkout -b feat/your-feature-name
   ```
2. Set up a local development environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -e ".[dev]"
   ```

## Coding Standards

- Follow PEP 8 formatting enforced by `ruff format` and `ruff check` (line length 100).
- Add complete type annotations for all new functions and classes (`mypy src tests` must pass).
- Never commit `.env` files, real API keys, MPANs, meter serial numbers, or MELCloud credentials.
- Keep API clients (`octopus_client.py`, `melcloud_client.py`) and analytics (`analytics.py`) decoupled from Streamlit UI code (`dashboard.py`) so logic remains fast and easy to test.

## Testing Expectations

Before opening a pull request, ensure all checks pass:

```bash
ruff check src tests
ruff format --check src tests
mypy src tests
pytest tests/unit tests/integration --cov=energy_consumption --cov-report=term-missing
```

- New functionality or bug fixes should include unit tests in `tests/unit/` and, where appropriate, integration tests in `tests/integration/`.
- Update `CHANGELOG.md` under `[Unreleased]` for user-visible changes.

## Pull Request Process

1. Open a pull request against `main` using the PR template.
2. Ensure all GitHub Actions CI checks (`lint-and-typecheck`, `test`, `build`) are green.
3. Keep PRs focused and small where possible.
