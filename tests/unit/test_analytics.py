"""Unit tests for data alignment, KPI summaries, and demo data generation."""

from __future__ import annotations

import unittest
from datetime import date

from energy_consumption.analytics import (
    combine_daily_consumption,
    generate_demo_data,
    summarize_consumption,
)


class TestAnalytics(unittest.TestCase):
    def test_combine_and_summarize_including_clamping_and_missing_days(self) -> None:
        octopus_daily = [
            {"date": date(2026, 4, 1), "total_house_kwh": 25.0, "octopus_intervals": 48},
            {"date": date(2026, 4, 2), "total_house_kwh": 10.0, "octopus_intervals": 24},
        ]
        melcloud_daily = [
            {
                "date": date(2026, 4, 1),
                "heating_kwh": 12.0,
                "hot_water_kwh": 3.0,
                "cooling_kwh": 0.0,
                "other_kwh": 0.0,
                "heat_pump_kwh": 15.0,
            },
            {
                "date": date(2026, 4, 2),
                "heating_kwh": 9.0,
                "hot_water_kwh": 2.0,
                "cooling_kwh": 0.0,
                "other_kwh": 0.0,
                "heat_pump_kwh": 11.0,
            },
        ]

        combined = combine_daily_consumption(
            octopus_daily, melcloud_daily, date(2026, 4, 1), date(2026, 4, 3)
        )
        self.assertEqual(len(combined), 3)

        # Day 1: normal full day
        self.assertAlmostEqual(combined[0]["remaining_household_kwh"], 10.0)
        self.assertAlmostEqual(combined[0]["heat_pump_share_pct"], 60.0)
        self.assertFalse(combined[0]["exceeds_total"])

        # Day 2: MELCloud exceeds partial Octopus day -> clamped to 0
        self.assertAlmostEqual(combined[1]["remaining_household_kwh"], 0.0)
        self.assertAlmostEqual(combined[1]["raw_remaining_kwh"], -1.0)
        self.assertTrue(combined[1]["exceeds_total"])

        # Day 3: missing both sources -> zero values, no division by zero
        self.assertEqual(combined[2]["total_house_kwh"], 0.0)
        self.assertEqual(combined[2]["heat_pump_share_pct"], 0.0)
        self.assertFalse(combined[2]["has_octopus"])
        self.assertFalse(combined[2]["has_melcloud"])

        summary = summarize_consumption(combined)
        self.assertEqual(summary["days"], 3)
        self.assertEqual(summary["days_with_octopus"], 2)
        self.assertEqual(summary["days_with_melcloud"], 2)
        self.assertEqual(summary["days_exceeding_total"], 1)
        self.assertEqual(summary["partial_octopus_days"], 1)
        self.assertAlmostEqual(summary["total_house_kwh"], 35.0)
        self.assertAlmostEqual(summary["heat_pump_kwh"], 26.0)
        self.assertAlmostEqual(summary["remaining_household_kwh"], 10.0)

    def test_summarize_empty_list(self) -> None:
        summary = summarize_consumption([])
        self.assertEqual(summary["days"], 0)
        self.assertEqual(summary["total_house_kwh"], 0.0)
        self.assertEqual(summary["heat_pump_share_pct"], 0.0)

    def test_invalid_date_ranges_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            combine_daily_consumption([], [], date(2026, 4, 5), date(2026, 4, 1))
        with self.assertRaises(ValueError):
            generate_demo_data(date(2026, 4, 5), date(2026, 4, 1))

    def test_demo_data_is_deterministic_and_consistent(self) -> None:
        hh1, oct1, mel1, wx1 = generate_demo_data(date(2026, 1, 1), date(2026, 1, 5))
        hh2, oct2, mel2, wx2 = generate_demo_data(date(2026, 1, 1), date(2026, 1, 5))
        self.assertEqual(oct1, oct2)
        self.assertEqual(mel1, mel2)
        self.assertEqual(wx1, wx2)
        self.assertEqual(len(hh1), 5 * 48)
        self.assertEqual(len(hh2), 5 * 48)

        combined = combine_daily_consumption(
            oct1, mel1, date(2026, 1, 1), date(2026, 1, 5), weather_daily=wx1
        )
        for row in combined:
            self.assertGreater(row["total_house_kwh"], row["heat_pump_kwh"])
            self.assertGreater(row["remaining_household_kwh"], 0.0)
            self.assertIsNotNone(row["daily_cop"])
            self.assertIsNotNone(row["total_cost_gbp"])
            self.assertIsNotNone(row["temp_mean_c"])

        summary = summarize_consumption(combined)
        self.assertIsNotNone(summary["scop"])
        self.assertGreater(summary["scop"] or 0.0, 2.0)
        self.assertIsNotNone(summary["total_cost_gbp"])
        self.assertIsNotNone(summary["avg_temp_c"])


if __name__ == "__main__":
    unittest.main()
