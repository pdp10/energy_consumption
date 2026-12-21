"""Octopus Energy REST API client for half-hourly and daily electricity consumption."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

OCTOPUS_API_BASE = "https://api.octopus.energy/v1"
DEFAULT_TIMEZONE = "Europe/London"
MAX_PAGES = 50


class OctopusAPIError(RuntimeError):
    """Raised when the Octopus Energy API returns an error or invalid response."""


@dataclass(frozen=True)
class OctopusConfig:
    """Credentials and meter identifiers for the Octopus Energy REST API."""

    api_key: str
    mpan: str
    serial: str
    timezone_name: str = DEFAULT_TIMEZONE
    base_url: str = OCTOPUS_API_BASE


def _parse_iso_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string (supporting trailing 'Z')."""
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _local_day_bounds_utc(
    start_date: date,
    end_date: date,
    tz: ZoneInfo,
) -> tuple[str, str]:
    """Convert inclusive local [start_date, end_date] into UTC ISO-8601 bounds."""
    start_local = datetime.combine(start_date, time.min, tzinfo=tz)
    end_exclusive_local = datetime.combine(
        end_date + timedelta(days=1), time.min, tzinfo=tz
    )
    period_from = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    period_to = end_exclusive_local.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return period_from, period_to


def _raise_for_octopus_status(response: requests.Response) -> None:
    """Translate Octopus HTTP errors into helpful, actionable messages."""
    status = response.status_code
    if 200 <= status < 300:
        return
    if status in (401, 403):
        raise OctopusAPIError(
            "Octopus Energy authentication failed (HTTP "
            f"{status}). Check OCTOPUS_API_KEY in your .env file."
        )
    if status == 404:
        raise OctopusAPIError(
            "Octopus Energy meter endpoint not found (HTTP 404). "
            "Verify OCTOPUS_MPAN and OCTOPUS_SERIAL in your .env file."
        )
    if status == 429:
        raise OctopusAPIError(
            "Octopus Energy API rate limit exceeded (HTTP 429). "
            "Please wait a moment before refreshing."
        )
    detail = response.text[:300].strip()
    raise OctopusAPIError(
        f"Octopus Energy API request failed (HTTP {status}): {detail}"
    )


def fetch_half_hourly_consumption(
    config: OctopusConfig,
    start_date: date,
    end_date: date,
    *,
    session: requests.Session | None = None,
    timeout_seconds: int = 20,
    max_pages: int = MAX_PAGES,
) -> list[dict[str, Any]]:
    """Fetch half-hourly electricity consumption (kWh) for an inclusive date range.

    Handles Octopus API pagination automatically and maps each interval to the
    configured local timezone (default: Europe/London) so daily rollups align
    with UK/local midnight boundaries.
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")
    if max_pages < 1:
        raise ValueError("max_pages must be at least 1.")

    tz = ZoneInfo(config.timezone_name)
    period_from, period_to = _local_day_bounds_utc(start_date, end_date, tz)

    base = config.base_url.rstrip("/")
    url: str | None = (
        f"{base}/electricity-meter-points/{config.mpan}/"
        f"meters/{config.serial}/consumption/"
    )
    params: dict[str, Any] | None = {
        "period_from": period_from,
        "period_to": period_to,
        "order_by": "period",
        "page_size": 25000,
    }

    owns_session = session is None
    http = session or requests.Session()
    raw_results: list[dict[str, Any]] = []

    try:
        pages_fetched = 0
        while url is not None:
            if pages_fetched >= max_pages:
                raise OctopusAPIError(
                    f"Exceeded maximum pagination depth ({max_pages} pages) "
                    "while fetching Octopus Energy consumption."
                )
            try:
                response = http.get(
                    url,
                    auth=(config.api_key, ""),
                    params=params,
                    timeout=timeout_seconds,
                )
            except requests.RequestException as exc:
                raise OctopusAPIError(
                    f"Network error contacting Octopus Energy API: {exc}"
                ) from exc

            _raise_for_octopus_status(response)

            try:
                payload = response.json()
            except ValueError as exc:
                raise OctopusAPIError(
                    "Octopus Energy API returned invalid JSON."
                ) from exc

            page_results = payload.get("results")
            if not isinstance(page_results, list):
                raise OctopusAPIError(
                    "Unexpected Octopus Energy API response format: missing 'results' list."
                )

            raw_results.extend(page_results)
            next_url = payload.get("next")
            url = str(next_url) if next_url else None
            # Subsequent paginated URLs already include query parameters.
            params = None
            pages_fetched += 1
    finally:
        if owns_session:
            http.close()

    normalized: list[dict[str, Any]] = []
    seen_starts: set[datetime] = set()

    for item in raw_results:
        interval_start_raw = item.get("interval_start")
        interval_end_raw = item.get("interval_end")
        consumption = item.get("consumption")
        if interval_start_raw is None or consumption is None:
            continue

        start_dt = _parse_iso_timestamp(str(interval_start_raw))
        if start_dt in seen_starts:
            continue
        seen_starts.add(start_dt)

        local_start = start_dt.astimezone(tz)
        local_date = local_start.date()
        if not (start_date <= local_date <= end_date):
            continue

        end_dt = (
            _parse_iso_timestamp(str(interval_end_raw))
            if interval_end_raw
            else start_dt + timedelta(minutes=30)
        )
        local_end = end_dt.astimezone(tz)

        normalized.append(
            {
                "interval_start": local_start,
                "interval_end": local_end,
                "interval_start_utc": start_dt.astimezone(timezone.utc),
                "date": local_date,
                "time_slot": local_start.strftime("%H:%M"),
                "consumption_kwh": float(consumption),
            }
        )

    normalized.sort(key=lambda r: r["interval_start_utc"])
    return normalized


def aggregate_daily_consumption(
    half_hourly_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate normalized half-hourly Octopus records into daily totals."""
    daily_totals: dict[date, float] = defaultdict(float)
    daily_counts: dict[date, int] = defaultdict(int)

    for rec in half_hourly_records:
        day = rec["date"]
        daily_totals[day] += float(rec["consumption_kwh"])
        daily_counts[day] += 1

    return [
        {
            "date": day,
            "total_house_kwh": round(daily_totals[day], 4),
            "octopus_intervals": daily_counts[day],
        }
        for day in sorted(daily_totals)
    ]
