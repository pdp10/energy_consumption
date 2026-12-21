# Development & Testing Guide

## Local Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
```

## Running Tests

### Unit & Integration Tests (Default — No Credentials Required)

```bash
pytest tests/unit tests/integration --cov=energy_consumption --cov-report=term-missing
```

All unit tests and local-server integration tests also run under Python's built-in `unittest` runner without external test packages:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### Optional Live API Smoke Tests

To verify your real `.env` credentials against Octopus Energy and MELCloud (fetches a minimal 2-day window once):

```bash
RUN_LIVE_INTEGRATION_TESTS=1 pytest tests/integration/test_live_apis.py -v
```

Live tests are automatically skipped unless `RUN_LIVE_INTEGRATION_TESTS=1` is set, so CI never attempts external network calls.

---

## Linting, Formatting, and Type Checking

```bash
ruff check src tests
ruff format --check src tests
mypy src tests
```

To auto-format code:

```bash
ruff format src tests
ruff check --fix src tests
```

---

## Building & Releasing

1. Update `__version__` in `src/energy_consumption/_version.py`.
2. Update `CHANGELOG.md` with the new version section and release date.
3. Verify the Python and Ubuntu `.deb` packages build cleanly:
   ```bash
   python -m build
   twine check dist/*
   bash packaging/deb/build_deb.sh
   ```
4. Commit, tag, and push the version tag to trigger the GitHub Actions release workflow:
   ```bash
   git tag v0.1.0
   git push origin main --tags
   ```
