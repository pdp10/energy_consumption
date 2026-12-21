"""End-to-end integration tests exercising real HTTP, .env loading, and analytics."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from energy_consumption.analytics import (
    combine_daily_consumption,
    summarize_consumption,
)
from energy_consumption.config import MANAGED_ENV_VARS, load_settings
from energy_consumption.melcloud_client import (
    MelCloudConfig,
    fetch_atw_energy_consumption,
)
from energy_consumption.octopus_client import (
    OctopusAPIError,
    OctopusConfig,
    aggregate_daily_consumption,
    fetch_half_hourly_consumption,
)


def _build_octopus_handler(
    expected_api_key: str,
    expected_mpan: str,
    expected_serial: str,
    pages: list[list[dict[str, Any]]],
    recorded_requests: list[dict[str, Any]],
) -> type[BaseHTTPRequestHandler]:
    expected_auth = "Basic " + base64.b64encode(f"{expected_api_key}:".encode()).decode()
    expected_path = (
        f"/v1/electricity-meter-points/{expected_mpan}/meters/{expected_serial}/consumption/"
    )

    class _OctopusStubHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            recorded_requests.append(
                {
                    "path": parsed.path,
                    "query": query,
                    "authorization": self.headers.get("Authorization"),
                }
            )

            if self.headers.get("Authorization") != expected_auth:
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"detail":"Invalid API key"}')
                return

            if parsed.path != expected_path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"detail":"Meter not found"}')
                return

            page_idx = int(query.get("page", ["1"])[0]) - 1
            results = pages[page_idx] if 0 <= page_idx < len(pages) else []
            next_url = None
            if page_idx + 1 < len(pages):
                host = self.headers.get("Host")
                next_url = f"http://{host}{expected_path}?page={page_idx + 2}"

            body = json.dumps(
                {
                    "count": sum(len(p) for p in pages),
                    "next": next_url,
                    "previous": None,
                    "results": results,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return _OctopusStubHandler


class _FakeAtwDevice:
    def __init__(self, device_id: int, building_id: int, name: str) -> None:
        self.device_id = device_id
        self.building_id = building_id
        self.name = name

    def get_device_prop(self, key: str) -> Any:
        return None


class _FakeAsyncResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.status = 200
        self._payload = payload

    async def __aenter__(self) -> _FakeAsyncResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self) -> dict[str, Any]:
        return self._payload

    async def text(self) -> str:
        return json.dumps(self._payload)


class _FakeMelCloudSession:
    def __init__(self, daily_values: dict[date, tuple[float, float]]) -> None:
        self._daily_values = daily_values
        self.requests: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeAsyncResponse:
        payload = kwargs["json"]
        self.requests.append({"url": url, "headers": kwargs["headers"], "json": payload})
        from_d = date.fromisoformat(payload["FromDate"][:10])
        to_d = date.fromisoformat(payload["ToDate"][:10])

        labels: list[int] = []
        heating: list[float] = []
        hot_water: list[float] = []
        cursor = from_d
        while cursor <= to_d:
            h, dhw = self._daily_values.get(cursor, (0.0, 0.0))
            labels.append(cursor.day)
            heating.append(h)
            hot_water.append(dhw)
            cursor += timedelta(days=1)

        return _FakeAsyncResponse(
            {
                "LabelType": 2,
                "FromDate": f"{from_d.isoformat()}T00:00:00",
                "ToDate": f"{to_d.isoformat()}T00:00:00",
                "Labels": labels,
                "Heating": heating,
                "HotWater": hot_water,
                "Cooling": [0.0] * len(labels),
            }
        )

    async def close(self) -> None:
        return None


class _FakePyMelCloud:
    DEVICE_TYPE_ATW = "atw"

    def __init__(self, device: _FakeAtwDevice) -> None:
        self._device = device

    async def login(self, email: str, password: str, session: Any = None) -> str:
        return "integration-context-key"

    async def get_devices(self, token: str, session: Any = None) -> dict[str, list[Any]]:
        return {"atw": [self._device]}


class TestEndToEndPipelineIntegration(unittest.TestCase):
    """Integration tests running real HTTP requests against a local Octopus stub
    and combining them with multi-chunk MELCloud ATW energy reports."""

    def test_full_pipeline_from_dotenv_to_summary(self) -> None:
        start = date(2026, 1, 1)
        end = date(2026, 2, 4)  # 35 days -> exercises 2 MELCloud chunks (28d + 7d)

        # Build 2 paginated pages of real Octopus half-hourly intervals (2 slots/day = 20 kWh/day).
        all_intervals: list[dict[str, Any]] = []
        mel_daily_truth: dict[date, tuple[float, float]] = {}
        cursor = start
        while cursor <= end:
            all_intervals.append(
                {
                    "consumption": 12.0,
                    "interval_start": f"{cursor.isoformat()}T08:00:00Z",
                    "interval_end": f"{cursor.isoformat()}T08:30:00Z",
                }
            )
            all_intervals.append(
                {
                    "consumption": 8.0,
                    "interval_start": f"{cursor.isoformat()}T18:00:00Z",
                    "interval_end": f"{cursor.isoformat()}T18:30:00Z",
                }
            )
            mel_daily_truth[cursor] = (9.5, 2.5)  # 12.0 kWh heat pump / day
            cursor += timedelta(days=1)

        split_idx = len(all_intervals) // 2
        pages = [all_intervals[:split_idx], all_intervals[split_idx:]]
        recorded_http: list[dict[str, Any]] = []

        handler_cls = _build_octopus_handler(
            expected_api_key="sk_live_integration",
            expected_mpan="1111222233334",
            expected_serial="MET987654",
            pages=pages,
            recorded_requests=recorded_http,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                env_path = Path(tmp) / ".env"
                env_path.write_text(
                    "\n".join(
                        [
                            "OCTOPUS_API_KEY=sk_live_integration",
                            "OCTOPUS_MPAN=1111222233334",
                            "OCTOPUS_SERIAL=MET987654",
                            "MELCLOUD_EMAIL=owner@example.com",
                            "MELCLOUD_PASSWORD=supersecret",
                            "LOCAL_TIMEZONE=Europe/London",
                        ]
                    ),
                    encoding="utf-8",
                )

                clean_env = {k: v for k, v in os.environ.items() if k not in MANAGED_ENV_VARS}
                clean_env["ENERGY_CONSUMPTION_DISABLE_KEYRING"] = "1"
                with patch.dict(os.environ, clean_env, clear=True):
                    settings = load_settings(env_file=env_path)

                self.assertTrue(settings.is_live_ready)
                assert settings.octopus is not None
                assert settings.melcloud is not None

                local_oct_cfg = OctopusConfig(
                    api_key=settings.octopus.api_key,
                    mpan=settings.octopus.mpan,
                    serial=settings.octopus.serial,
                    timezone_name=settings.octopus.timezone_name,
                    base_url=f"http://127.0.0.1:{port}/v1",
                )

                # 1. Real HTTP fetch against local Octopus server (with 2-page pagination).
                hh_records = fetch_half_hourly_consumption(local_oct_cfg, start, end)
                oct_daily = aggregate_daily_consumption(hh_records)

                self.assertEqual(len(recorded_http), 2)
                self.assertEqual(len(hh_records), 35 * 2)
                self.assertEqual(len(oct_daily), 35)

                # 2. Multi-chunk MELCloud ATW fetch (28d + 7d = 2 report POSTs).
                mel_session = _FakeMelCloudSession(mel_daily_truth)
                fake_pymel = _FakePyMelCloud(_FakeAtwDevice(555, 1, "Ecodan 8.5kW"))
                mel_result = fetch_atw_energy_consumption(
                    MelCloudConfig(
                        email=settings.melcloud.email,
                        password=settings.melcloud.password,
                    ),
                    start,
                    end,
                    chunk_delay_seconds=0.0,
                    session=mel_session,
                    melcloud_module=fake_pymel,
                )

                self.assertEqual(mel_result["report_requests_made"], 2)
                self.assertEqual(len(mel_result["daily"]), 35)
                self.assertEqual(
                    mel_session.requests[0]["headers"]["X-MitsContextKey"],
                    "integration-context-key",
                )

                # 3. Combine & summarize end-to-end.
                combined = combine_daily_consumption(oct_daily, mel_result["daily"], start, end)
                summary = summarize_consumption(combined)

                self.assertEqual(summary["days"], 35)
                self.assertAlmostEqual(summary["total_house_kwh"], 35 * 20.0)
                self.assertAlmostEqual(summary["heat_pump_kwh"], 35 * 12.0)
                self.assertAlmostEqual(summary["heating_kwh"], 35 * 9.5)
                self.assertAlmostEqual(summary["hot_water_kwh"], 35 * 2.5)
                self.assertAlmostEqual(summary["remaining_household_kwh"], 35 * 8.0)
                self.assertAlmostEqual(summary["heat_pump_share_pct"], 60.0)

                # 4. Verify real HTTP 401 rejection on wrong API key.
                bad_cfg = OctopusConfig(
                    api_key="wrong_key",
                    mpan=settings.octopus.mpan,
                    serial=settings.octopus.serial,
                    base_url=f"http://127.0.0.1:{port}/v1",
                )
                with self.assertRaises(OctopusAPIError):
                    fetch_half_hourly_consumption(bad_cfg, start, start)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
