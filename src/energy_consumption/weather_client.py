"""Open-Meteo outdoor temperature client (free, no API key required)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import requests

OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"


class WeatherAPIError(RuntimeError):
    """Raised when Open-Meteo geocoding or weather retrieval fails."""


@dataclass(frozen=True)
class WeatherLocation:
    """Resolved geographic coordinates for outdoor temperature lookup."""

    name: str
    latitude: float
    longitude: float
    country: str = ""


def geocode_location(
    query: str,
    *,
    session: requests.Session | None = None,
    timeout_seconds: int = 15,
    base_url: str = OPEN_METEO_GEOCODE_URL,
) -> WeatherLocation:
    """Resolve a city, town, or postcode query into latitude/longitude via Open-Meteo."""
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("Location query cannot be empty.")

    owns_session = session is None
    http = session or requests.Session()
    try:
        try:
            resp = http.get(
                base_url,
                params={"name": cleaned, "count": "1", "language": "en", "format": "json"},
                timeout=timeout_seconds,
            )
        except requests.RequestException as exc:
            raise WeatherAPIError(f"Network error contacting Open-Meteo geocoding: {exc}") from exc

        if resp.status_code >= 400:
            raise WeatherAPIError(
                f"Open-Meteo geocoding failed (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise WeatherAPIError("Open-Meteo geocoding returned invalid JSON.") from exc

        results = payload.get("results")
        if not isinstance(results, list) or not results:
            raise WeatherAPIError(
                f"Could not find location '{cleaned}'. Try a nearby town or enter "
                "latitude and longitude directly."
            )

        top = results[0]
        return WeatherLocation(
            name=str(top.get("name", cleaned)),
            latitude=float(top["latitude"]),
            longitude=float(top["longitude"]),
            country=str(top.get("country", "")),
        )
    finally:
        if owns_session:
            http.close()


def _parse_open_meteo_daily(
    payload: dict[str, Any],
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    daily = payload.get("daily")
    if not isinstance(daily, dict):
        return []

    times = daily.get("time")
    means = daily.get("temperature_2m_mean") or []
    mins = daily.get("temperature_2m_min") or []
    maxs = daily.get("temperature_2m_max") or []
    if not isinstance(times, list):
        return []

    records: list[dict[str, Any]] = []
    for idx, day_str in enumerate(times):
        try:
            day = date.fromisoformat(str(day_str)[:10])
        except ValueError:
            continue
        if not (start_date <= day <= end_date):
            continue

        mean_val = means[idx] if idx < len(means) else None
        min_val = mins[idx] if idx < len(mins) else None
        max_val = maxs[idx] if idx < len(maxs) else None

        records.append(
            {
                "date": day,
                "temp_mean_c": round(float(mean_val), 1) if mean_val is not None else None,
                "temp_min_c": round(float(min_val), 1) if min_val is not None else None,
                "temp_max_c": round(float(max_val), 1) if max_val is not None else None,
            }
        )
    return records


def fetch_daily_weather(
    latitude: float,
    longitude: float,
    start_date: date,
    end_date: date,
    *,
    timezone_name: str = "Europe/London",
    session: requests.Session | None = None,
    timeout_seconds: int = 15,
    archive_url: str = OPEN_METEO_ARCHIVE_URL,
    forecast_url: str = OPEN_METEO_FORECAST_URL,
    today_override: date | None = None,
) -> list[dict[str, Any]]:
    """Fetch daily mean/min/max outdoor temperatures (°C) from Open-Meteo.

    Uses the Historical Archive endpoint for dates older than 5 days and the
    Forecast endpoint for the most recent days so recent data has no archive lag.
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    today = today_override if today_override is not None else date.today()
    recent_cutoff = today - timedelta(days=5)

    owns_session = session is None
    http = session or requests.Session()
    by_day: dict[date, dict[str, Any]] = {}

    try:
        # 1. Historical archive portion
        if start_date <= recent_cutoff:
            arch_end = min(end_date, recent_cutoff)
            try:
                resp = http.get(
                    archive_url,
                    params={
                        "latitude": f"{latitude:.4f}",
                        "longitude": f"{longitude:.4f}",
                        "start_date": start_date.isoformat(),
                        "end_date": arch_end.isoformat(),
                        "daily": "temperature_2m_mean,temperature_2m_min,temperature_2m_max",
                        "timezone": timezone_name,
                    },
                    timeout=timeout_seconds,
                )
            except requests.RequestException as exc:
                raise WeatherAPIError(
                    f"Network error contacting Open-Meteo archive API: {exc}"
                ) from exc

            if resp.status_code >= 400:
                raise WeatherAPIError(
                    f"Open-Meteo archive API failed (HTTP {resp.status_code}): {resp.text[:200]}"
                )
            for rec in _parse_open_meteo_daily(resp.json(), start_date, arch_end):
                by_day[rec["date"]] = rec

        # 2. Recent / today portion via forecast endpoint
        if end_date > recent_cutoff:
            fc_start = max(start_date, recent_cutoff + timedelta(days=1))
            fc_end = min(end_date, today)
            if fc_start <= fc_end:
                try:
                    resp = http.get(
                        forecast_url,
                        params={
                            "latitude": f"{latitude:.4f}",
                            "longitude": f"{longitude:.4f}",
                            "start_date": fc_start.isoformat(),
                            "end_date": fc_end.isoformat(),
                            "daily": "temperature_2m_mean,temperature_2m_min,temperature_2m_max",
                            "timezone": timezone_name,
                        },
                        timeout=timeout_seconds,
                    )
                except requests.RequestException as exc:
                    raise WeatherAPIError(
                        f"Network error contacting Open-Meteo forecast API: {exc}"
                    ) from exc

                if resp.status_code >= 400:
                    raise WeatherAPIError(
                        f"Open-Meteo forecast API failed (HTTP {resp.status_code}): "
                        f"{resp.text[:200]}"
                    )
                for rec in _parse_open_meteo_daily(resp.json(), fc_start, fc_end):
                    by_day[rec["date"]] = rec
    finally:
        if owns_session:
            http.close()

    return [by_day[d] for d in sorted(by_day)]
