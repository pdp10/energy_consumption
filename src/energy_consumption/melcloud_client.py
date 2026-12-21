"""MELCloud Air-to-Water (ATW) heat pump energy client powered by pymelcloud."""

from __future__ import annotations

import asyncio
import calendar
from collections import defaultdict
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, TypeVar

T = TypeVar("T")

MELCLOUD_BASE_URL = "https://app.melcloud.com/Mitsubishi.Wifi.Client"
# MELCloud switches EnergyCost/Report from daily to monthly buckets past ~31 days.
MAX_DAILY_REPORT_DAYS = 28
CHUNK_DELAY_SECONDS = 0.5

CONSUMPTION_MODE_KEYS: dict[str, str] = {
    "Heating": "heating_kwh",
    "HotWater": "hot_water_kwh",
    "Cooling": "cooling_kwh",
    "Auto": "other_kwh",
    "Dry": "other_kwh",
    "Fan": "other_kwh",
    "Other": "other_kwh",
}

PRODUCTION_MODE_KEYS: dict[str, tuple[str, ...]] = {
    "heating_produced_kwh": ("ProducedHeating", "HeatingProduced"),
    "hot_water_produced_kwh": ("ProducedHotWater", "HotWaterProduced"),
    "cooling_produced_kwh": ("ProducedCooling", "CoolingProduced"),
}


class MelCloudAPIError(RuntimeError):
    """Raised when MELCloud authentication, device discovery, or reporting fails."""


@dataclass(frozen=True)
class MelCloudConfig:
    """Credentials for MELCloud authentication."""

    email: str
    password: str
    base_url: str = MELCLOUD_BASE_URL


@dataclass(frozen=True)
class MelCloudDeviceSummary:
    """Basic metadata for a discovered Air-to-Water heat pump."""

    device_id: int
    building_id: int
    name: str


def _melcloud_headers(token: str) -> dict[str, str]:
    """Build MELCloud API headers, reusing pymelcloud's helper when available."""
    try:
        from pymelcloud.client import _headers as pymelcloud_headers

        return dict(pymelcloud_headers(token))
    except Exception:
        return {
            "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64; rv:73.0) Gecko/20100101 Firefox/73.0"),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "en-US,en;q=0.5",
            "X-MitsContextKey": token,
            "X-Requested-With": "XMLHttpRequest",
            "Cookie": "policyaccepted=true",
        }


def chunk_date_range(
    start_date: date,
    end_date: date,
    max_days: int = MAX_DAILY_REPORT_DAYS,
) -> list[tuple[date, date]]:
    """Split an inclusive [start_date, end_date] range into daily-report-sized chunks."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")
    if max_days < 1:
        raise ValueError("max_days must be at least 1.")

    chunks: list[tuple[date, date]] = []
    cursor = start_date
    while cursor <= end_date:
        chunk_end = min(cursor + timedelta(days=max_days - 1), end_date)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def _parse_report_date(value: str | None, fallback: date) -> date:
    """Parse MELCloud report FromDate/ToDate strings like '2026-01-05T00:00:00'."""
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            return fallback


def _safe_float(value: Any) -> float:
    """Coerce a report array element to float, treating None/invalid as 0.0."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _resolve_daily_dates(
    report_from: date,
    labels: list[Any] | None,
    series_length: int,
) -> list[date]:
    """Map MELCloud daily report Labels (day-of-month integers) to calendar dates."""
    if series_length == 0:
        return []

    if not labels or len(labels) != series_length:
        return [report_from + timedelta(days=i) for i in range(series_length)]

    int_labels: list[int] = []
    for lbl in labels:
        try:
            day_num = int(lbl)
        except (TypeError, ValueError):
            return [report_from + timedelta(days=i) for i in range(series_length)]
        if not (1 <= day_num <= 31):
            return [report_from + timedelta(days=i) for i in range(series_length)]
        int_labels.append(day_num)

    # Walk forward from report_from matching each day-of-month label, handling
    # month and year rollovers cleanly.
    resolved: list[date] = []
    year, month = report_from.year, report_from.month

    first_day = int_labels[0]
    if first_day != report_from.day:
        candidates = [report_from + timedelta(days=offset) for offset in (-1, 1, -2, 2)]
        matched = next((c for c in candidates if c.day == first_day), None)
        if matched is not None:
            year, month = matched.year, matched.month

    prev_day: int | None = None
    for day_num in int_labels:
        if prev_day is not None and day_num < prev_day:
            month += 1
            if month > 12:
                month = 1
                year += 1
        max_day = calendar.monthrange(year, month)[1]
        clamped_day = min(day_num, max_day)
        resolved.append(date(year, month, clamped_day))
        prev_day = day_num

    return resolved


def parse_energy_report(
    report: dict[str, Any],
    requested_start: date,
    requested_end: date,
) -> list[dict[str, Any]]:
    """Parse a MELCloud EnergyCost/Report JSON payload into daily kWh records.

    Supports both daily reports (LabelType == 2) and single-day hourly reports
    (LabelType == 1). Sums Heating, HotWater, Cooling, and auxiliary modes so
    Air-to-Water (Ecodan) space heating and DHW consumption are both captured.
    """
    if not isinstance(report, dict):
        return []

    label_type = report.get("LabelType")
    if label_type == 3:
        raise MelCloudAPIError(
            "MELCloud returned a monthly aggregated energy report (LabelType=3) "
            "instead of daily granularity. Try selecting a shorter date range."
        )

    mode_series: dict[str, list[float]] = {}
    max_len = 0
    for api_key in CONSUMPTION_MODE_KEYS:
        raw_values = report.get(api_key)
        if isinstance(raw_values, list):
            parsed_values = [_safe_float(v) for v in raw_values]
            mode_series[api_key] = parsed_values
            max_len = max(max_len, len(parsed_values))

    prod_series: dict[str, list[float]] = {}
    for target_col, candidate_keys in PRODUCTION_MODE_KEYS.items():
        for api_key in candidate_keys:
            raw_values = report.get(api_key)
            if isinstance(raw_values, list):
                parsed_values = [_safe_float(v) for v in raw_values]
                prod_series[target_col] = parsed_values
                max_len = max(max_len, len(parsed_values))
                break

    if max_len == 0:
        return []

    report_from = _parse_report_date(report.get("FromDate"), requested_start)

    # LabelType == 1 indicates hourly buckets for a single day.
    if label_type == 1:
        if not (requested_start <= report_from <= requested_end):
            return []
        buckets: dict[str, float] = {
            "heating_kwh": 0.0,
            "hot_water_kwh": 0.0,
            "cooling_kwh": 0.0,
            "other_kwh": 0.0,
        }
        for api_key, target_col in CONSUMPTION_MODE_KEYS.items():
            buckets[target_col] += sum(mode_series.get(api_key, []))
        prod_buckets = {col: sum(prod_series.get(col, [])) for col in PRODUCTION_MODE_KEYS}
        total_hp = sum(buckets.values())
        total_prod = sum(prod_buckets.values())
        return [
            {
                "date": report_from,
                "heating_kwh": round(buckets["heating_kwh"], 4),
                "hot_water_kwh": round(buckets["hot_water_kwh"], 4),
                "cooling_kwh": round(buckets["cooling_kwh"], 4),
                "other_kwh": round(buckets["other_kwh"], 4),
                "heat_pump_kwh": round(total_hp, 4),
                "heating_produced_kwh": round(prod_buckets["heating_produced_kwh"], 4),
                "hot_water_produced_kwh": round(prod_buckets["hot_water_produced_kwh"], 4),
                "cooling_produced_kwh": round(prod_buckets["cooling_produced_kwh"], 4),
                "heat_produced_kwh": round(total_prod, 4),
            }
        ]

    # Default / LabelType == 2: daily buckets.
    labels = report.get("Labels") if isinstance(report.get("Labels"), list) else None
    dates = _resolve_daily_dates(report_from, labels, max_len)

    records: list[dict[str, Any]] = []
    for idx, day in enumerate(dates):
        if not (requested_start <= day <= requested_end):
            continue

        buckets = {
            "heating_kwh": 0.0,
            "hot_water_kwh": 0.0,
            "cooling_kwh": 0.0,
            "other_kwh": 0.0,
        }
        for api_key, target_col in CONSUMPTION_MODE_KEYS.items():
            series = mode_series.get(api_key)
            if series and idx < len(series):
                buckets[target_col] += series[idx]

        prod_buckets = {col: 0.0 for col in PRODUCTION_MODE_KEYS}
        for col, series in prod_series.items():
            if series and idx < len(series):
                prod_buckets[col] += series[idx]

        total_hp = sum(buckets.values())
        total_prod = sum(prod_buckets.values())
        records.append(
            {
                "date": day,
                "heating_kwh": round(buckets["heating_kwh"], 4),
                "hot_water_kwh": round(buckets["hot_water_kwh"], 4),
                "cooling_kwh": round(buckets["cooling_kwh"], 4),
                "other_kwh": round(buckets["other_kwh"], 4),
                "heat_pump_kwh": round(total_hp, 4),
                "heating_produced_kwh": round(prod_buckets["heating_produced_kwh"], 4),
                "hot_water_produced_kwh": round(prod_buckets["hot_water_produced_kwh"], 4),
                "cooling_produced_kwh": round(prod_buckets["cooling_produced_kwh"], 4),
                "heat_produced_kwh": round(total_prod, 4),
            }
        )

    return records


def _extract_device_today_fallback(device: Any) -> dict[str, Any] | None:
    """Read daily energy fields already present on the AtwDevice config payload.

    Uses zero extra HTTP requests and provides a helpful fallback if today's
    bucket hasn't appeared in EnergyCost/Report yet.
    """
    date_raw = device.get_device_prop("DailyEnergyConsumedDate")
    if not date_raw:
        return None
    consumed_date = _parse_report_date(str(date_raw), date.today())

    heating = _safe_float(device.get_device_prop("DailyHeatingEnergyConsumed"))
    hot_water = _safe_float(device.get_device_prop("DailyHotWaterEnergyConsumed"))
    cooling = _safe_float(device.get_device_prop("DailyCoolingEnergyConsumed"))

    if heating == 0.0 and hot_water == 0.0 and cooling == 0.0:
        heating = _safe_float(device.get_device_prop("HeatingEnergyConsumedRate1")) + _safe_float(
            device.get_device_prop("HeatingEnergyConsumedRate2")
        )
        hot_water = _safe_float(
            device.get_device_prop("HotWaterEnergyConsumedRate1")
        ) + _safe_float(device.get_device_prop("HotWaterEnergyConsumedRate2"))
        cooling = _safe_float(device.get_device_prop("CoolingEnergyConsumedRate1")) + _safe_float(
            device.get_device_prop("CoolingEnergyConsumedRate2")
        )

    heating_prod = _safe_float(device.get_device_prop("DailyHeatingEnergyProduced"))
    hot_water_prod = _safe_float(device.get_device_prop("DailyHotWaterEnergyProduced"))
    cooling_prod = _safe_float(device.get_device_prop("DailyCoolingEnergyProduced"))

    if heating_prod == 0.0 and hot_water_prod == 0.0 and cooling_prod == 0.0:
        heating_prod = _safe_float(
            device.get_device_prop("HeatingEnergyProducedRate1")
        ) + _safe_float(device.get_device_prop("HeatingEnergyProducedRate2"))
        hot_water_prod = _safe_float(
            device.get_device_prop("HotWaterEnergyProducedRate1")
        ) + _safe_float(device.get_device_prop("HotWaterEnergyProducedRate2"))
        cooling_prod = _safe_float(
            device.get_device_prop("CoolingEnergyProducedRate1")
        ) + _safe_float(device.get_device_prop("CoolingEnergyProducedRate2"))

    total = heating + hot_water + cooling
    total_prod = heating_prod + hot_water_prod + cooling_prod
    if total <= 0.0 and total_prod <= 0.0:
        return None

    return {
        "date": consumed_date,
        "heating_kwh": round(heating, 4),
        "hot_water_kwh": round(hot_water, 4),
        "cooling_kwh": round(cooling, 4),
        "other_kwh": 0.0,
        "heat_pump_kwh": round(total, 4),
        "heating_produced_kwh": round(heating_prod, 4),
        "hot_water_produced_kwh": round(hot_water_prod, 4),
        "cooling_produced_kwh": round(cooling_prod, 4),
        "heat_produced_kwh": round(total_prod, 4),
    }


async def _post_energy_report(
    session: Any,
    token: str,
    device_id: int,
    from_date: date,
    to_date: date,
    *,
    base_url: str = MELCLOUD_BASE_URL,
) -> dict[str, Any]:
    """POST to MELCloud EnergyCost/Report for a single date chunk."""
    try:
        import aiohttp

        timeout_arg: Any = aiohttp.ClientTimeout(total=25)
    except ImportError:
        timeout_arg = 25

    payload = {
        "DeviceId": device_id,
        "UseCurrency": False,
        "FromDate": f"{from_date.isoformat()}T00:00:00",
        "ToDate": f"{to_date.isoformat()}T00:00:00",
    }
    endpoint = f"{base_url.rstrip('/')}/EnergyCost/Report"
    try:
        async with session.post(
            endpoint,
            headers=_melcloud_headers(token),
            json=payload,
            timeout=timeout_arg,
        ) as resp:
            if resp.status == 429:
                raise MelCloudAPIError(
                    "MELCloud rate limit reached (HTTP 429). "
                    "Please wait a few minutes before clicking Refresh again."
                )
            if resp.status in (401, 403):
                raise MelCloudAPIError(
                    f"MELCloud session rejected (HTTP {resp.status}). "
                    "Verify MELCLOUD_EMAIL and MELCLOUD_PASSWORD in .env."
                )
            if resp.status >= 400:
                body = (await resp.text())[:300].strip()
                raise MelCloudAPIError(
                    f"MELCloud EnergyCost/Report failed (HTTP {resp.status}): {body}"
                )
            data = await resp.json()
            return dict(data) if isinstance(data, dict) else {}
    except MelCloudAPIError:
        raise
    except Exception as exc:
        raise MelCloudAPIError(f"Network error fetching MELCloud energy report: {exc}") from exc


async def _fetch_atw_energy_async(
    config: MelCloudConfig,
    start_date: date,
    end_date: date,
    *,
    device_id: int | None = None,
    chunk_delay_seconds: float = CHUNK_DELAY_SECONDS,
    session: Any | None = None,
    melcloud_module: Any | None = None,
) -> dict[str, Any]:
    """Authenticate via pymelcloud, discover ATW heat pumps, and fetch daily kWh."""
    if melcloud_module is None:
        import pymelcloud as melcloud_module

    owns_session = session is None
    if owns_session:
        import aiohttp

        session = aiohttp.ClientSession()

    try:
        try:
            token = await melcloud_module.login(config.email, config.password, session=session)
        except AttributeError as exc:
            # pymelcloud raises AttributeError when LoginData is None (bad creds).
            raise MelCloudAPIError("MELCloud login failed: invalid email or password.") from exc
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status == 429:
                raise MelCloudAPIError(
                    "MELCloud rate limit reached during login (HTTP 429). "
                    "Please wait a few minutes before retrying."
                ) from exc
            if status is not None:
                raise MelCloudAPIError(
                    f"MELCloud login failed (HTTP {status}). "
                    "Check MELCLOUD_EMAIL and MELCLOUD_PASSWORD in .env."
                ) from exc
            raise MelCloudAPIError(f"MELCloud login error: {exc}") from exc

        if not token:
            raise MelCloudAPIError(
                "MELCloud login returned an empty token. Check your credentials."
            )

        try:
            devices_by_type = await melcloud_module.get_devices(token, session=session)
        except Exception as exc:
            raise MelCloudAPIError(f"Failed to list MELCloud devices: {exc}") from exc

        atw_devices = devices_by_type.get(melcloud_module.DEVICE_TYPE_ATW, [])
        if not atw_devices:
            found_types = [
                f"{dtype}: {len(devs)}" for dtype, devs in devices_by_type.items() if devs
            ]
            found_summary = ", ".join(found_types) if found_types else "none"
            raise MelCloudAPIError(
                "No Air-to-Water (ATW) heat pump devices found in your MELCloud "
                f"account (devices found: {found_summary})."
            )

        device_summaries = [
            MelCloudDeviceSummary(
                device_id=dev.device_id,
                building_id=dev.building_id,
                name=dev.name,
            )
            for dev in atw_devices
        ]

        if device_id is not None:
            selected_devices = [d for d in atw_devices if d.device_id == device_id]
            if not selected_devices:
                raise MelCloudAPIError(f"Requested MELCloud device ID {device_id} was not found.")
        else:
            selected_devices = atw_devices

        chunks = chunk_date_range(start_date, end_date, max_days=MAX_DAILY_REPORT_DAYS)

        aggregated_by_day: dict[date, dict[str, float]] = defaultdict(
            lambda: {
                "heating_kwh": 0.0,
                "hot_water_kwh": 0.0,
                "cooling_kwh": 0.0,
                "other_kwh": 0.0,
                "heat_pump_kwh": 0.0,
                "heating_produced_kwh": 0.0,
                "hot_water_produced_kwh": 0.0,
                "cooling_produced_kwh": 0.0,
                "heat_produced_kwh": 0.0,
            }
        )

        request_count = 0
        for dev in selected_devices:
            dev_days_seen: set[date] = set()
            for chunk_start, chunk_end in chunks:
                if request_count > 0 and chunk_delay_seconds > 0:
                    await asyncio.sleep(chunk_delay_seconds)

                api_from = (
                    chunk_start - timedelta(days=1) if chunk_start == chunk_end else chunk_start
                )
                report = await _post_energy_report(
                    session,
                    token,
                    dev.device_id,
                    api_from,
                    chunk_end,
                    base_url=config.base_url,
                )
                request_count += 1

                parsed_rows = parse_energy_report(report, chunk_start, chunk_end)
                for row in parsed_rows:
                    day = row["date"]
                    dev_days_seen.add(day)
                    agg = aggregated_by_day[day]
                    for field in agg:
                        agg[field] += row.get(field, 0.0)

            fallback = _extract_device_today_fallback(dev)
            if (
                fallback is not None
                and start_date <= fallback["date"] <= end_date
                and fallback["date"] not in dev_days_seen
            ):
                agg = aggregated_by_day[fallback["date"]]
                for field in agg:
                    agg[field] += fallback.get(field, 0.0)

        daily_records = [
            {
                "date": day,
                "heating_kwh": round(vals["heating_kwh"], 4),
                "hot_water_kwh": round(vals["hot_water_kwh"], 4),
                "cooling_kwh": round(vals["cooling_kwh"], 4),
                "other_kwh": round(vals["other_kwh"], 4),
                "heat_pump_kwh": round(vals["heat_pump_kwh"], 4),
                "heating_produced_kwh": round(vals["heating_produced_kwh"], 4),
                "hot_water_produced_kwh": round(vals["hot_water_produced_kwh"], 4),
                "cooling_produced_kwh": round(vals["cooling_produced_kwh"], 4),
                "heat_produced_kwh": round(vals["heat_produced_kwh"], 4),
            }
            for day, vals in sorted(aggregated_by_day.items())
        ]

        return {
            "devices": [
                {
                    "device_id": d.device_id,
                    "building_id": d.building_id,
                    "name": d.name,
                }
                for d in device_summaries
            ],
            "daily": daily_records,
            "report_requests_made": request_count,
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        if owns_session and session is not None:
            await session.close()


def _run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine safely from synchronous Streamlit code."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def fetch_atw_energy_consumption(
    config: MelCloudConfig,
    start_date: date,
    end_date: date,
    *,
    device_id: int | None = None,
    chunk_delay_seconds: float = CHUNK_DELAY_SECONDS,
    session: Any | None = None,
    melcloud_module: Any | None = None,
) -> dict[str, Any]:
    """Synchronously fetch daily MELCloud Air-to-Water heat pump consumption."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")
    return _run_async(
        _fetch_atw_energy_async(
            config,
            start_date,
            end_date,
            device_id=device_id,
            chunk_delay_seconds=chunk_delay_seconds,
            session=session,
            melcloud_module=melcloud_module,
        )
    )
