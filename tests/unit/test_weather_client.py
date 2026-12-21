"""Unit tests for the Open-Meteo outdoor weather client."""

from __future__ import annotations

import unittest
from datetime import date
from typing import Any
from unittest.mock import MagicMock

import requests

from energy_consumption.weather_client import (
    WeatherAPIError,
    fetch_daily_weather,
    geocode_location,
)


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: dict[str, Any] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> dict[str, Any]:
        if self._payload is None:
            raise ValueError("Invalid JSON")
        return self._payload


class TestWeatherClient(unittest.TestCase):
    def test_geocode_location_success_and_errors(self) -> None:
        session = MagicMock()
        session.get.return_value = _FakeResponse(
            200,
            {
                "results": [
                    {
                        "name": "Oxford",
                        "latitude": 51.7520,
                        "longitude": -1.2577,
                        "country": "United Kingdom",
                    }
                ]
            },
        )
        loc = geocode_location("Oxford", session=session)
        self.assertEqual(loc.name, "Oxford")
        self.assertAlmostEqual(loc.latitude, 51.7520)
        self.assertEqual(loc.country, "United Kingdom")

        with self.assertRaises(ValueError):
            geocode_location("   ", session=session)

        session.get.return_value = _FakeResponse(200, {"results": []})
        with self.assertRaises(WeatherAPIError):
            geocode_location("NowhereXYZ", session=session)

        session.get.side_effect = requests.ConnectionError("offline")
        with self.assertRaises(WeatherAPIError):
            geocode_location("Oxford", session=session)

    def test_fetch_daily_weather_splits_archive_and_forecast(self) -> None:
        archive_payload = {
            "daily": {
                "time": ["2026-01-01", "2026-01-02"],
                "temperature_2m_mean": [3.5, 4.1],
                "temperature_2m_min": [0.2, 1.0],
                "temperature_2m_max": [6.8, 7.2],
            }
        }
        forecast_payload = {
            "daily": {
                "time": ["2026-01-07", "2026-01-08"],
                "temperature_2m_mean": [5.0, 6.2],
                "temperature_2m_min": [2.0, 3.1],
                "temperature_2m_max": [8.0, 9.4],
            }
        }

        session = MagicMock()
        session.get.side_effect = [
            _FakeResponse(200, archive_payload),
            _FakeResponse(200, forecast_payload),
        ]

        rows = fetch_daily_weather(
            51.752,
            -1.2577,
            date(2026, 1, 1),
            date(2026, 1, 8),
            session=session,
            today_override=date(2026, 1, 10),
        )
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(
            [r["date"] for r in rows],
            [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 7), date(2026, 1, 8)],
        )
        self.assertAlmostEqual(rows[0]["temp_mean_c"], 3.5)
        self.assertAlmostEqual(rows[-1]["temp_max_c"], 9.4)


if __name__ == "__main__":
    unittest.main()
