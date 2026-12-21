"""Unit tests for the Octopus Energy REST API client."""

from __future__ import annotations

import unittest
from datetime import UTC, date, timedelta
from typing import Any
from unittest.mock import MagicMock

import requests

from energy_consumption.octopus_client import (
    OctopusAPIError,
    OctopusConfig,
    aggregate_daily_consumption,
    apply_tariff_costs,
    extract_product_code,
    fetch_account_electricity_tariff,
    fetch_half_hourly_consumption,
    fetch_standing_charge,
    fetch_tariff_unit_rates,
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


class TestOctopusClient(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = OctopusConfig(
            api_key="sk_live_test",
            mpan="1234567890123",
            serial="12A3456789",
            timezone_name="Europe/London",
        )

    def test_invalid_date_range_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            fetch_half_hourly_consumption(self.cfg, date(2026, 6, 5), date(2026, 6, 1))

    def test_invalid_max_pages_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            fetch_half_hourly_consumption(self.cfg, date(2026, 6, 1), date(2026, 6, 2), max_pages=0)

    def test_pagination_timezone_dedup_and_daily_aggregation(self) -> None:
        page1 = {
            "count": 4,
            "next": "https://api.octopus.energy/v1/next-page",
            "results": [
                {
                    "consumption": 0.4,
                    "interval_start": "2026-06-01T22:30:00Z",  # 23:30 BST (June 1)
                    "interval_end": "2026-06-01T23:00:00Z",
                },
                {
                    "consumption": 0.6,
                    "interval_start": "2026-06-01T23:00:00Z",  # 00:00 BST (June 2)
                    "interval_end": None,  # Tests default +30 min fallback
                },
                {
                    "consumption": 9.9,
                    "interval_start": "2026-05-31T20:00:00Z",  # Out of range -> ignored
                    "interval_end": "2026-05-31T20:30:00Z",
                },
            ],
        }
        page2 = {
            "count": 4,
            "next": None,
            "results": [
                {
                    "consumption": 99.0,  # Duplicate UTC timestamp of 23:00Z -> skipped
                    "interval_start": "2026-06-02T00:00:00+01:00",
                    "interval_end": "2026-06-02T00:30:00+01:00",
                },
                {
                    "consumption": 1.5,
                    "interval_start": "2026-06-02T00:30:00+01:00",
                    "interval_end": "2026-06-02T01:00:00+01:00",
                },
                {
                    "consumption": None,  # Malformed record -> skipped
                    "interval_start": "2026-06-02T01:00:00+01:00",
                },
            ],
        }

        mock_session = MagicMock()
        mock_session.get.side_effect = [
            _FakeResponse(200, page1),
            _FakeResponse(200, page2),
        ]

        hh = fetch_half_hourly_consumption(
            self.cfg, date(2026, 6, 1), date(2026, 6, 2), session=mock_session
        )

        self.assertEqual(len(hh), 3)
        self.assertEqual(hh[0]["date"], date(2026, 6, 1))
        self.assertEqual(hh[0]["time_slot"], "23:30")
        self.assertEqual(hh[1]["date"], date(2026, 6, 2))
        self.assertEqual(hh[1]["interval_end"] - hh[1]["interval_start"], timedelta(minutes=30))
        self.assertEqual(hh[2]["time_slot"], "00:30")

        daily = aggregate_daily_consumption(hh)
        self.assertEqual(len(daily), 2)
        self.assertAlmostEqual(daily[0]["total_house_kwh"], 0.4)
        self.assertEqual(daily[0]["octopus_intervals"], 1)
        self.assertAlmostEqual(daily[1]["total_house_kwh"], 2.1)
        self.assertEqual(daily[1]["octopus_intervals"], 2)

    def test_http_error_statuses_raise_actionable_errors(self) -> None:
        for status_code, expected_fragment in [
            (401, "authentication failed"),
            (403, "authentication failed"),
            (404, "not found"),
            (429, "rate limit"),
            (500, "HTTP 500"),
        ]:
            mock_session = MagicMock()
            mock_session.get.return_value = _FakeResponse(status_code, text="error body")
            with self.subTest(status_code=status_code):
                with self.assertRaises(OctopusAPIError) as ctx:
                    fetch_half_hourly_consumption(
                        self.cfg, date(2026, 6, 1), date(2026, 6, 1), session=mock_session
                    )
                self.assertIn(expected_fragment, str(ctx.exception))

    def test_network_error_and_malformed_payloads(self) -> None:
        mock_session = MagicMock()
        mock_session.get.side_effect = requests.ConnectionError("dns failure")
        with self.assertRaises(OctopusAPIError):
            fetch_half_hourly_consumption(
                self.cfg, date(2026, 6, 1), date(2026, 6, 1), session=mock_session
            )

        mock_session = MagicMock()
        mock_session.get.return_value = _FakeResponse(200, payload=None)
        with self.assertRaises(OctopusAPIError):
            fetch_half_hourly_consumption(
                self.cfg, date(2026, 6, 1), date(2026, 6, 1), session=mock_session
            )

        mock_session = MagicMock()
        mock_session.get.return_value = _FakeResponse(200, payload={"unexpected": []})
        with self.assertRaises(OctopusAPIError):
            fetch_half_hourly_consumption(
                self.cfg, date(2026, 6, 1), date(2026, 6, 1), session=mock_session
            )

    def test_max_pages_guard_triggers(self) -> None:
        mock_session = MagicMock()
        mock_session.get.return_value = _FakeResponse(
            200, {"next": "https://api.octopus.energy/v1/loop", "results": []}
        )
        with self.assertRaises(OctopusAPIError):
            fetch_half_hourly_consumption(
                self.cfg,
                date(2026, 6, 1),
                date(2026, 6, 1),
                session=mock_session,
                max_pages=2,
            )

    def test_tariff_discovery_rates_standing_charge_and_cost_calculation(self) -> None:
        self.assertEqual(extract_product_code("E-1R-COSY-22-12-08-C"), "COSY-22-12-08")
        with self.assertRaises(ValueError):
            extract_product_code("BAD")

        cfg = OctopusConfig(
            api_key="sk_live_test",
            mpan="1234567890123",
            serial="12A3456789",
            account_number="A-1234ABCD",
        )
        mock_session = MagicMock()
        mock_session.get.return_value = _FakeResponse(
            200,
            {
                "properties": [
                    {
                        "electricity_meter_points": [
                            {
                                "mpan": "1234567890123",
                                "agreements": [
                                    {
                                        "tariff_code": "E-1R-COSY-22-12-08-C",
                                        "valid_from": "2026-01-01T00:00:00Z",
                                        "valid_to": None,
                                    }
                                ],
                            }
                        ]
                    }
                ]
            },
        )
        tariff = fetch_account_electricity_tariff(cfg, session=mock_session)
        assert tariff is not None
        self.assertEqual(tariff.product_code, "COSY-22-12-08")
        self.assertEqual(tariff.tariff_code, "E-1R-COSY-22-12-08-C")

        mock_session.get.return_value = _FakeResponse(
            200,
            {
                "next": None,
                "results": [
                    {
                        "valid_from": "2026-06-01T00:00:00Z",
                        "valid_to": "2026-06-01T01:00:00Z",
                        "value_inc_vat": 10.0,
                    },
                    {
                        "valid_from": "2026-06-01T01:00:00Z",
                        "valid_to": None,
                        "value_inc_vat": 30.0,
                    },
                ],
            },
        )
        rates = fetch_tariff_unit_rates(
            "COSY-22-12-08",
            "E-1R-COSY-22-12-08-C",
            date(2026, 6, 1),
            date(2026, 6, 1),
            session=mock_session,
        )
        self.assertEqual(len(rates), 2)

        mock_session.get.return_value = _FakeResponse(
            200,
            {
                "results": [
                    {
                        "valid_from": "2026-01-01T00:00:00Z",
                        "valid_to": None,
                        "value_inc_vat": 60.0,
                    }
                ]
            },
        )
        sc = fetch_standing_charge("COSY-22-12-08", "E-1R-COSY-22-12-08-C", session=mock_session)
        self.assertAlmostEqual(sc or 0.0, 60.0)

        from datetime import datetime

        hh_sample: list[dict[str, Any]] = [
            {
                "date": date(2026, 6, 1),
                "interval_start_utc": datetime(2026, 6, 1, 0, 30, tzinfo=UTC),
                "consumption_kwh": 2.0,  # @ 10p = £0.20
            },
            {
                "date": date(2026, 6, 1),
                "interval_start_utc": datetime(2026, 6, 1, 1, 30, tzinfo=UTC),
                "consumption_kwh": 2.0,  # @ 30p = £0.60
            },
        ]
        enriched = apply_tariff_costs(hh_sample, unit_rates=rates)
        daily = aggregate_daily_consumption(enriched, standing_charge_p=60.0)
        self.assertAlmostEqual(daily[0]["usage_cost_gbp"], 0.80)
        self.assertAlmostEqual(daily[0]["standing_charge_gbp"], 0.60)
        self.assertAlmostEqual(daily[0]["total_cost_gbp"], 1.40)
        self.assertAlmostEqual(daily[0]["avg_unit_rate_p"], 20.0)

    def test_tariff_handles_fixed_agreement_direct_debit_and_day_rate_fallback(self) -> None:
        cfg = OctopusConfig(
            api_key="sk_live_test",
            mpan="1234567890123",
            serial="12A3456789",
            account_number="A-1234ABCD",
        )
        mock_session = MagicMock()
        mock_session.get.return_value = _FakeResponse(
            200,
            {
                "properties": [
                    {
                        "electricity_meter_points": [
                            {
                                "mpan": "1234567890123",
                                "agreements": [
                                    {
                                        "tariff_code": "E-1R-FIX-OLD-24-01-01-C",
                                        "valid_from": "2024-01-01T00:00:00Z",
                                        "valid_to": "2025-01-01T00:00:00Z",
                                    },
                                    {
                                        "tariff_code": "E-1R-FIX-ACTIVE-25-01-01-C",
                                        "valid_from": "2025-01-01T00:00:00Z",
                                        "valid_to": "2028-01-01T00:00:00Z",
                                    },
                                    {
                                        "tariff_code": "E-1R-FUTURE-RENEWAL-28-01-01-C",
                                        "valid_from": "2028-01-01T00:00:00Z",
                                        "valid_to": None,
                                    },
                                ],
                            }
                        ]
                    }
                ]
            },
        )
        tariff = fetch_account_electricity_tariff(cfg, session=mock_session)
        assert tariff is not None
        self.assertEqual(tariff.tariff_code, "E-1R-FIX-ACTIVE-25-01-01-C")

        # 404 on standard-unit-rates -> falls back to day-unit-rates and prefers DIRECT_DEBIT.
        mock_session.get.side_effect = [
            _FakeResponse(404, text="not found"),
            _FakeResponse(
                200,
                {
                    "next": None,
                    "results": [
                        {
                            "valid_from": "2026-06-01T00:00:00Z",
                            "valid_to": None,
                            "value_inc_vat": 28.0,
                            "payment_method": "NON_DIRECT_DEBIT",
                        },
                        {
                            "valid_from": "2026-06-01T00:00:00Z",
                            "valid_to": None,
                            "value_inc_vat": 25.0,
                            "payment_method": "DIRECT_DEBIT",
                        },
                    ],
                },
            ),
        ]
        rates = fetch_tariff_unit_rates(
            "VAR-22-11-01",
            "E-2R-VAR-22-11-01-C",
            date(2026, 6, 1),
            date(2026, 6, 1),
            session=mock_session,
        )
        self.assertEqual(len(rates), 1)
        self.assertAlmostEqual(rates[0]["value_inc_vat_p"], 25.0)


if __name__ == "__main__":
    unittest.main()
