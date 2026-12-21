"""Unit tests for the local SQLite persistent cache store."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from energy_consumption.cache_store import (
    EnergyCacheStore,
    compute_missing_ranges,
    default_cache_db_path,
)


class TestCacheStore(unittest.TestCase):
    def test_default_cache_db_path_respects_platforms_and_explicit(self) -> None:
        p = default_cache_db_path(
            home=Path("/tmp/u"),
            environ={"XDG_DATA_HOME": "/tmp/xdg_data"},
            platform_name="linux",
        )
        self.assertEqual(p, Path("/tmp/xdg_data") / "energy-consumption" / "cache.db")

        p_mac = default_cache_db_path(
            home=Path("/Users/u"),
            environ={},
            platform_name="darwin",
        )
        self.assertEqual(
            p_mac,
            Path("/Users/u")
            / "Library"
            / "Application Support"
            / "energy-consumption"
            / "cache.db",
        )

        p_win = default_cache_db_path(
            home=Path("/Users/u"),
            environ={"LOCALAPPDATA": "/Users/u/AppData/Local"},
            platform_name="win32",
        )
        self.assertEqual(
            p_win,
            Path("/Users/u/AppData/Local") / "energy-consumption" / "cache.db",
        )

        p2 = default_cache_db_path(environ={"ENERGY_CONSUMPTION_CACHE_DB": "/tmp/custom.db"})
        self.assertEqual(p2, Path("/tmp/custom.db"))

    def test_compute_missing_ranges(self) -> None:
        covered = {date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 5)}
        ranges = compute_missing_ranges(
            covered,
            date(2026, 1, 1),
            date(2026, 1, 7),
            always_refresh_from=date(2026, 1, 6),
        )
        self.assertEqual(
            ranges,
            [
                (date(2026, 1, 1), date(2026, 1, 1)),
                (date(2026, 1, 4), date(2026, 1, 4)),
                (date(2026, 1, 6), date(2026, 1, 7)),
            ],
        )

        # Fully covered range with no always_refresh returns empty list
        self.assertEqual(
            compute_missing_ranges(
                {date(2026, 1, 1), date(2026, 1, 2)},
                date(2026, 1, 1),
                date(2026, 1, 2),
            ),
            [],
        )

    def test_roundtrip_octopus_melcloud_weather_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cache.db"
            store = EnergyCacheStore(db_path)

            # Owner-only permissions on db file (POSIX)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)

            # Octopus half-hourly
            start_dt = datetime.combine(date(2026, 1, 1), time(0, 0), tzinfo=UTC)
            oct_rows: list[dict[str, Any]] = [
                {
                    "interval_start": start_dt + timedelta(minutes=30 * i),
                    "interval_end": start_dt + timedelta(minutes=30 * (i + 1)),
                    "interval_start_utc": start_dt + timedelta(minutes=30 * i),
                    "date": date(2026, 1, 1),
                    "time_slot": f"{i // 2:02d}:{(i % 2) * 30:02d}",
                    "consumption_kwh": 0.5,
                }
                for i in range(48)
            ]
            self.assertEqual(store.put_octopus_half_hourly("111", "S1", oct_rows), 48)
            got_oct = store.get_octopus_half_hourly("111", "S1", date(2026, 1, 1), date(2026, 1, 2))
            self.assertEqual(len(got_oct), 48)
            self.assertEqual(
                store.get_octopus_complete_dates("111", "S1", date(2026, 1, 1), date(2026, 1, 2)),
                {date(2026, 1, 1)},
            )

            # MELCloud daily including produced heat
            mel_rows: list[dict[str, Any]] = [
                {
                    "date": date(2026, 1, 1),
                    "heating_kwh": 10.0,
                    "hot_water_kwh": 2.0,
                    "cooling_kwh": 0.0,
                    "other_kwh": 0.0,
                    "heat_pump_kwh": 12.0,
                    "heating_produced_kwh": 35.0,
                    "hot_water_produced_kwh": 5.0,
                    "cooling_produced_kwh": 0.0,
                    "heat_produced_kwh": 40.0,
                }
            ]
            store.put_melcloud_daily("all", mel_rows)
            got_mel = store.get_melcloud_daily("all", date(2026, 1, 1), date(2026, 1, 2))
            self.assertEqual(len(got_mel), 1)
            self.assertAlmostEqual(got_mel[0]["heat_produced_kwh"], 40.0)
            self.assertEqual(
                store.get_melcloud_covered_dates("all", date(2026, 1, 1), date(2026, 1, 2)),
                {date(2026, 1, 1)},
            )

            # Weather daily
            store.put_weather_daily(
                51.75,
                -1.25,
                [
                    {
                        "date": date(2026, 1, 1),
                        "temp_mean_c": 4.2,
                        "temp_min_c": 1.0,
                        "temp_max_c": 7.5,
                    }
                ],
            )
            got_wx = store.get_weather_daily(51.75, -1.25, date(2026, 1, 1), date(2026, 1, 2))
            self.assertEqual(len(got_wx), 1)
            self.assertAlmostEqual(got_wx[0]["temp_mean_c"], 4.2)

            # Metadata & stats
            store.set_metadata("melcloud_devices", [{"device_id": 1, "name": "Ecodan"}])
            meta = store.get_metadata("melcloud_devices")
            assert isinstance(meta, list)
            self.assertEqual(meta[0]["name"], "Ecodan")

            stats = store.get_stats()
            self.assertEqual(stats["octopus_intervals_cached"], 48)
            self.assertEqual(stats["melcloud_days_cached"], 1)
            self.assertEqual(stats["weather_days_cached"], 1)

            store.clear()
            self.assertEqual(store.get_stats()["octopus_intervals_cached"], 0)
            self.assertIsNone(store.get_metadata("melcloud_devices"))


if __name__ == "__main__":
    unittest.main()
