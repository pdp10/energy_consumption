"""Optional live API smoke tests gated behind RUN_LIVE_INTEGRATION_TESTS=1."""

from __future__ import annotations

import os
import unittest
from datetime import date, timedelta
from pathlib import Path

from energy_consumption.config import load_settings
from energy_consumption.melcloud_client import fetch_atw_energy_consumption
from energy_consumption.octopus_client import (
    aggregate_daily_consumption,
    fetch_half_hourly_consumption,
)

LIVE_ENABLED = os.getenv("RUN_LIVE_INTEGRATION_TESTS") == "1"


@unittest.skipUnless(
    LIVE_ENABLED,
    "Set RUN_LIVE_INTEGRATION_TESTS=1 with a valid .env to run live API smoke tests.",
)
class TestLiveApis(unittest.TestCase):
    def setUp(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        self.settings = load_settings(env_file=repo_root / ".env")
        if not self.settings.is_live_ready:
            self.skipTest(f"Missing live credentials: {self.settings.missing_env_vars}")

    def test_live_octopus_two_day_fetch(self) -> None:
        assert self.settings.octopus is not None
        end = date.today() - timedelta(days=2)
        start = end - timedelta(days=1)
        hh = fetch_half_hourly_consumption(self.settings.octopus, start, end)
        daily = aggregate_daily_consumption(hh)
        self.assertIsInstance(hh, list)
        self.assertIsInstance(daily, list)

    def test_live_melcloud_two_day_fetch(self) -> None:
        assert self.settings.melcloud is not None
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=1)
        result = fetch_atw_energy_consumption(self.settings.melcloud, start, end)
        self.assertGreaterEqual(len(result["devices"]), 1)
        self.assertIsInstance(result["daily"], list)


if __name__ == "__main__":
    unittest.main()
