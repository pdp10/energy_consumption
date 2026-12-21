"""Unit tests for the MELCloud Air-to-Water (ATW) client and report parser."""

from __future__ import annotations

import asyncio
import unittest
from datetime import date
from typing import Any

from energy_consumption.melcloud_client import (
    MelCloudAPIError,
    MelCloudConfig,
    _extract_device_today_fallback,
    _fetch_atw_energy_async,
    chunk_date_range,
    fetch_atw_energy_consumption,
    parse_energy_report,
)


class _FakeAtwDevice:
    def __init__(
        self,
        device_id: int,
        building_id: int,
        name: str,
        props: dict[str, Any] | None = None,
    ) -> None:
        self.device_id = device_id
        self.building_id = building_id
        self.name = name
        self._props = props or {}

    def get_device_prop(self, key: str) -> Any:
        return self._props.get(key)


class _FakeAsyncResponse:
    def __init__(self, status: int, payload: dict[str, Any] | None = None, text: str = "") -> None:
        self.status = status
        self._payload = payload or {}
        self._text = text

    async def __aenter__(self) -> _FakeAsyncResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self) -> dict[str, Any]:
        return self._payload

    async def text(self) -> str:
        return self._text


class _FakeAsyncSession:
    def __init__(self, responses: list[_FakeAsyncResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeAsyncResponse:
        self.calls.append({"url": url, **kwargs})
        return self._responses.pop(0)

    async def close(self) -> None:
        return None


class _FakeMelCloudModule:
    DEVICE_TYPE_ATW = "atw"
    DEVICE_TYPE_ATA = "ata"

    def __init__(
        self,
        *,
        token: str | None = "ctx-token-123",
        login_exc: Exception | None = None,
        devices: dict[str, list[Any]] | None = None,
    ) -> None:
        self._token = token
        self._login_exc = login_exc
        self._devices = devices if devices is not None else {}

    async def login(self, email: str, password: str, session: Any = None) -> str | None:
        if self._login_exc is not None:
            raise self._login_exc
        return self._token

    async def get_devices(self, token: str, session: Any = None) -> dict[str, list[Any]]:
        return self._devices


class TestMelCloudParser(unittest.TestCase):
    def test_chunk_date_range_behavior(self) -> None:
        self.assertEqual(
            chunk_date_range(date(2026, 1, 1), date(2026, 1, 28), max_days=28),
            [(date(2026, 1, 1), date(2026, 1, 28))],
        )
        self.assertEqual(
            chunk_date_range(date(2026, 1, 1), date(2026, 2, 15), max_days=28),
            [
                (date(2026, 1, 1), date(2026, 1, 28)),
                (date(2026, 1, 29), date(2026, 2, 15)),
            ],
        )
        with self.assertRaises(ValueError):
            chunk_date_range(date(2026, 2, 1), date(2026, 1, 1))
        with self.assertRaises(ValueError):
            chunk_date_range(date(2026, 1, 1), date(2026, 1, 2), max_days=0)

    def test_parse_daily_report_month_and_year_rollover(self) -> None:
        report = {
            "LabelType": 2,
            "FromDate": "2025-12-30T00:00:00",
            "ToDate": "2026-01-02T00:00:00",
            "Labels": [30, 31, 1, 2],
            "Heating": [10.0, 12.5, 9.0, None],
            "HotWater": [2.0, 2.5, 3.0, 1.5],
            "Cooling": [0.0, 0.0, 0.2, 0.0],
            "Auto": [0.5, 0.0, 0.0, 0.0],
            "ProducedHeating": [35.0, 40.0, 30.0, 0.0],
            "ProducedHotWater": [5.0, 6.0, 7.5, 3.0],
        }
        rows = parse_energy_report(report, date(2025, 12, 30), date(2026, 1, 2))
        self.assertEqual(
            [r["date"] for r in rows],
            [date(2025, 12, 30), date(2025, 12, 31), date(2026, 1, 1), date(2026, 1, 2)],
        )
        self.assertAlmostEqual(rows[0]["heat_pump_kwh"], 12.5)
        self.assertAlmostEqual(rows[0]["other_kwh"], 0.5)
        self.assertAlmostEqual(rows[0]["heating_produced_kwh"], 35.0)
        self.assertAlmostEqual(rows[0]["hot_water_produced_kwh"], 5.0)
        self.assertAlmostEqual(rows[0]["heat_produced_kwh"], 40.0)
        self.assertAlmostEqual(rows[2]["cooling_kwh"], 0.2)
        self.assertAlmostEqual(rows[3]["heat_pump_kwh"], 1.5)

    def test_parse_hourly_single_day_and_monthly_error(self) -> None:
        hourly = {
            "LabelType": 1,
            "FromDate": "2026-03-10T00:00:00",
            "Heating": [0.5] * 24,
            "HotWater": [1.0, 1.5] + [0.0] * 22,
        }
        rows = parse_energy_report(hourly, date(2026, 3, 10), date(2026, 3, 10))
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["heat_pump_kwh"], 14.5)

        monthly = {"LabelType": 3, "Labels": [202601], "Heating": [100.0]}
        with self.assertRaises(MelCloudAPIError):
            parse_energy_report(monthly, date(2026, 1, 1), date(2026, 1, 31))

    def test_parse_empty_or_missing_labels_fallback(self) -> None:
        self.assertEqual(parse_energy_report({}, date(2026, 1, 1), date(2026, 1, 2)), [])
        report_no_labels = {
            "LabelType": 2,
            "FromDate": "2026-05-01T00:00:00",
            "Heating": [4.0, 5.0],
        }
        rows = parse_energy_report(report_no_labels, date(2026, 5, 1), date(2026, 5, 2))
        self.assertEqual([r["date"] for r in rows], [date(2026, 5, 1), date(2026, 5, 2)])
        self.assertAlmostEqual(rows[1]["heat_pump_kwh"], 5.0)

    def test_device_today_fallback_daily_and_rate_fields(self) -> None:
        dev_daily = _FakeAtwDevice(
            1,
            10,
            "Ecodan",
            {
                "DailyEnergyConsumedDate": "2026-06-05T00:00:00",
                "DailyHeatingEnergyConsumed": 6.2,
                "DailyHotWaterEnergyConsumed": 2.3,
                "DailyCoolingEnergyConsumed": 0.0,
            },
        )
        fb = _extract_device_today_fallback(dev_daily)
        assert fb is not None
        self.assertEqual(fb["date"], date(2026, 6, 5))
        self.assertAlmostEqual(fb["heat_pump_kwh"], 8.5)

        dev_rates = _FakeAtwDevice(
            2,
            10,
            "Ecodan Rates",
            {
                "DailyEnergyConsumedDate": "2026-06-05T00:00:00",
                "HeatingEnergyConsumedRate1": 3.0,
                "HeatingEnergyConsumedRate2": 1.0,
                "HotWaterEnergyConsumedRate1": 1.5,
            },
        )
        fb2 = _extract_device_today_fallback(dev_rates)
        assert fb2 is not None
        self.assertAlmostEqual(fb2["heat_pump_kwh"], 5.5)


class TestMelCloudAsyncFetch(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = MelCloudConfig(email="user@example.com", password="secret")

    def test_fetch_atw_combines_devices_and_applies_today_fallback(self) -> None:
        dev1 = _FakeAtwDevice(
            101,
            1,
            "Main Ecodan",
            {
                "DailyEnergyConsumedDate": "2026-06-03T00:00:00",
                "DailyHeatingEnergyConsumed": 2.0,
                "DailyHotWaterEnergyConsumed": 1.0,
            },
        )
        dev2 = _FakeAtwDevice(102, 1, "Annexe Ecodan")
        fake_mod = _FakeMelCloudModule(devices={"atw": [dev1, dev2]})
        session = _FakeAsyncSession(
            [
                _FakeAsyncResponse(
                    200,
                    {
                        "LabelType": 2,
                        "FromDate": "2026-06-01T00:00:00",
                        "Labels": [1, 2],
                        "Heating": [5.0, 6.0],
                        "HotWater": [1.0, 2.0],
                    },
                ),
                _FakeAsyncResponse(
                    200,
                    {
                        "LabelType": 2,
                        "FromDate": "2026-06-01T00:00:00",
                        "Labels": [1, 2],
                        "Heating": [2.0, 3.0],
                        "HotWater": [0.5, 0.5],
                    },
                ),
            ]
        )

        result = fetch_atw_energy_consumption(
            self.cfg,
            date(2026, 6, 1),
            date(2026, 6, 3),
            chunk_delay_seconds=0.0,
            session=session,
            melcloud_module=fake_mod,
        )
        self.assertEqual(len(result["devices"]), 2)
        self.assertEqual(result["report_requests_made"], 2)
        by_day = {r["date"]: r for r in result["daily"]}
        self.assertAlmostEqual(by_day[date(2026, 6, 1)]["heat_pump_kwh"], 8.5)
        self.assertAlmostEqual(by_day[date(2026, 6, 2)]["heat_pump_kwh"], 11.5)
        # June 3 came from dev1's zero-extra-call fallback!
        self.assertAlmostEqual(by_day[date(2026, 6, 3)]["heat_pump_kwh"], 3.0)

    def test_fetch_error_paths(self) -> None:
        # Invalid credentials -> AttributeError from pymelcloud
        with self.assertRaises(MelCloudAPIError):
            asyncio.run(
                _fetch_atw_energy_async(
                    self.cfg,
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    session=_FakeAsyncSession([]),
                    melcloud_module=_FakeMelCloudModule(login_exc=AttributeError("NoneType")),
                )
            )

        # No ATW devices found
        with self.assertRaises(MelCloudAPIError) as ctx:
            asyncio.run(
                _fetch_atw_energy_async(
                    self.cfg,
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    session=_FakeAsyncSession([]),
                    melcloud_module=_FakeMelCloudModule(devices={"ata": [object()], "atw": []}),
                )
            )
        self.assertIn("ata: 1", str(ctx.exception))

        # HTTP 429 rate limit on EnergyCost/Report
        dev = _FakeAtwDevice(101, 1, "Ecodan")
        with self.assertRaises(MelCloudAPIError) as ctx429:
            asyncio.run(
                _fetch_atw_energy_async(
                    self.cfg,
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    chunk_delay_seconds=0.0,
                    session=_FakeAsyncSession([_FakeAsyncResponse(429, text="throttled")]),
                    melcloud_module=_FakeMelCloudModule(devices={"atw": [dev]}),
                )
            )
        self.assertIn("429", str(ctx429.exception))

        # Unknown device_id
        with self.assertRaises(MelCloudAPIError):
            asyncio.run(
                _fetch_atw_energy_async(
                    self.cfg,
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    device_id=99999,
                    session=_FakeAsyncSession([]),
                    melcloud_module=_FakeMelCloudModule(devices={"atw": [dev]}),
                )
            )


if __name__ == "__main__":
    unittest.main()
