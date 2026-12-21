"""Octopus Energy REST API client for half-hourly and daily electricity consumption."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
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
    account_number: str | None = None
    tariff_code: str | None = None
    flat_unit_rate_p: float | None = None
    standing_charge_p: float | None = None


@dataclass(frozen=True)
class TariffInfo:
    """Resolved Octopus electricity tariff identifiers and standing charge."""

    product_code: str
    tariff_code: str
    standing_charge_p: float | None = None


def _parse_iso_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string (supporting trailing 'Z')."""
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _local_day_bounds_utc(
    start_date: date,
    end_date: date,
    tz: ZoneInfo,
) -> tuple[str, str]:
    """Convert inclusive local [start_date, end_date] into UTC ISO-8601 bounds."""
    start_local = datetime.combine(start_date, time.min, tzinfo=tz)
    end_exclusive_local = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz)
    period_from = start_local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    period_to = end_exclusive_local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    raise OctopusAPIError(f"Octopus Energy API request failed (HTTP {status}): {detail}")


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
        f"{base}/electricity-meter-points/{config.mpan}/meters/{config.serial}/consumption/"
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
                raise OctopusAPIError("Octopus Energy API returned invalid JSON.") from exc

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
                "interval_start_utc": start_dt.astimezone(UTC),
                "date": local_date,
                "time_slot": local_start.strftime("%H:%M"),
                "consumption_kwh": float(consumption),
            }
        )

    normalized.sort(key=lambda r: r["interval_start_utc"])
    return normalized


def extract_product_code(tariff_code: str) -> str:
    """Derive an Octopus product code from a tariff code.

    Example: ``E-1R-COSY-22-12-08-C`` -> ``COSY-22-12-08``.
    """
    parts = tariff_code.strip().split("-")
    if len(parts) < 4:
        raise ValueError(f"Unrecognized Octopus tariff code format: '{tariff_code}'")
    return "-".join(parts[2:-1])


def fetch_account_electricity_tariff(
    config: OctopusConfig,
    *,
    session: requests.Session | None = None,
    timeout_seconds: int = 20,
) -> TariffInfo | None:
    """Discover the active electricity tariff code from the Octopus account endpoint."""
    if not config.account_number:
        return None

    base = config.base_url.rstrip("/")
    url = f"{base}/accounts/{config.account_number}/"
    owns_session = session is None
    http = session or requests.Session()
    try:
        try:
            response = http.get(url, auth=(config.api_key, ""), timeout=timeout_seconds)
        except requests.RequestException as exc:
            raise OctopusAPIError(f"Network error fetching Octopus account details: {exc}") from exc

        _raise_for_octopus_status(response)
        payload = response.json()

        matched_agreements: list[dict[str, Any]] = []
        fallback_import_agreements: list[dict[str, Any]] = []
        target_mpan = config.mpan.replace(" ", "").strip()
        for prop in payload.get("properties", []):
            for emp in prop.get("electricity_meter_points", []):
                emp_mpan = str(emp.get("mpan", "")).replace(" ", "").strip()
                agreements = emp.get("agreements") or []
                if emp_mpan == target_mpan:
                    matched_agreements.extend(agreements)
                elif not emp.get("is_export", False):
                    fallback_import_agreements.extend(agreements)

        candidates = matched_agreements or fallback_import_agreements
        if not candidates:
            return None

        now_utc = datetime.now(UTC)

        def _agreement_window(ag: dict[str, Any]) -> tuple[datetime, datetime | None]:
            vf = (
                _parse_iso_timestamp(str(ag["valid_from"])).astimezone(UTC)
                if ag.get("valid_from")
                else datetime.min.replace(tzinfo=UTC)
            )
            vt = (
                _parse_iso_timestamp(str(ag["valid_to"])).astimezone(UTC)
                if ag.get("valid_to")
                else None
            )
            return vf, vt

        # Prefer agreements currently active at now_utc (handles both open-ended
        # variable tariffs and fixed-term tariffs with a future valid_to, while
        # ignoring upcoming future renewals that haven't started yet).
        currently_active = [
            ag
            for ag in candidates
            if (win := _agreement_window(ag))[0] <= now_utc and (win[1] is None or win[1] > now_utc)
        ]
        pool = currently_active or candidates
        chosen = sorted(pool, key=lambda ag: _agreement_window(ag)[0])[-1]
        tariff_code = str(chosen.get("tariff_code", "")).strip()
        if not tariff_code:
            return None
        return TariffInfo(
            product_code=extract_product_code(tariff_code),
            tariff_code=tariff_code,
        )
    finally:
        if owns_session:
            http.close()


def fetch_tariff_unit_rates(
    product_code: str,
    tariff_code: str,
    start_date: date,
    end_date: date,
    *,
    timezone_name: str = DEFAULT_TIMEZONE,
    base_url: str = OCTOPUS_API_BASE,
    session: requests.Session | None = None,
    timeout_seconds: int = 20,
    max_pages: int = MAX_PAGES,
) -> list[dict[str, Any]]:
    """Fetch Octopus half-hourly/standard electricity unit rates (p/kWh inc. VAT)."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    tz = ZoneInfo(timezone_name)
    period_from, period_to = _local_day_bounds_utc(start_date, end_date, tz)

    url: str | None = (
        f"{base_url.rstrip('/')}/products/{product_code}/"
        f"electricity-tariffs/{tariff_code}/standard-unit-rates/"
    )
    params: dict[str, Any] | None = {
        "period_from": period_from,
        "period_to": period_to,
        "page_size": 1500,
    }

    owns_session = session is None
    http = session or requests.Session()
    raw_rates: list[dict[str, Any]] = []
    try:
        pages = 0
        tried_day_fallback = False
        while url is not None:
            if pages >= max_pages:
                break
            try:
                resp = http.get(url, params=params, timeout=timeout_seconds)
            except requests.RequestException as exc:
                raise OctopusAPIError(
                    f"Network error fetching Octopus tariff rates: {exc}"
                ) from exc
            if resp.status_code == 404 and pages == 0 and not tried_day_fallback:
                # 2-register tariffs (E-2R-...) expose day-unit-rates/ instead of
                # standard-unit-rates/.
                tried_day_fallback = True
                url = (
                    f"{base_url.rstrip('/')}/products/{product_code}/"
                    f"electricity-tariffs/{tariff_code}/day-unit-rates/"
                )
                continue
            _raise_for_octopus_status(resp)
            data = resp.json()
            results = data.get("results")
            if isinstance(results, list):
                raw_rates.extend(results)
            next_url = data.get("next")
            url = str(next_url) if next_url else None
            params = None
            pages += 1
    finally:
        if owns_session:
            http.close()

    # Prefer DIRECT_DEBIT (or unspecified) when Octopus returns duplicate rows
    # for DIRECT_DEBIT vs NON_DIRECT_DEBIT on the same validity window.
    has_dd = any(item.get("payment_method") == "DIRECT_DEBIT" for item in raw_rates)
    filtered_rates = (
        [item for item in raw_rates if item.get("payment_method") in (None, "DIRECT_DEBIT")]
        if has_dd
        else raw_rates
    )

    normalized: list[dict[str, Any]] = []
    for item in filtered_rates:
        vf_raw = item.get("valid_from")
        val = item.get("value_inc_vat")
        if vf_raw is None or val is None:
            continue
        vf_dt = _parse_iso_timestamp(str(vf_raw)).astimezone(UTC)
        vt_raw = item.get("valid_to")
        vt_dt = _parse_iso_timestamp(str(vt_raw)).astimezone(UTC) if vt_raw else None
        normalized.append(
            {
                "valid_from_utc": vf_dt,
                "valid_to_utc": vt_dt,
                "value_inc_vat_p": float(val),
            }
        )
    normalized.sort(key=lambda r: r["valid_from_utc"])
    return normalized


def fetch_standing_charge(
    product_code: str,
    tariff_code: str,
    *,
    base_url: str = OCTOPUS_API_BASE,
    session: requests.Session | None = None,
    timeout_seconds: int = 20,
) -> float | None:
    """Fetch the current electricity standing charge (p/day inc. VAT)."""
    url = (
        f"{base_url.rstrip('/')}/products/{product_code}/"
        f"electricity-tariffs/{tariff_code}/standing-charges/"
    )
    owns_session = session is None
    http = session or requests.Session()
    try:
        try:
            resp = http.get(url, params={"page_size": 5}, timeout=timeout_seconds)
        except requests.RequestException as exc:
            raise OctopusAPIError(f"Network error fetching Octopus standing charge: {exc}") from exc
        _raise_for_octopus_status(resp)
        results = resp.json().get("results") or []
        if not results:
            return None
        active = [r for r in results if not r.get("valid_to")]
        chosen = active[0] if active else results[0]
        val = chosen.get("value_inc_vat")
        return float(val) if val is not None else None
    finally:
        if owns_session:
            http.close()


def apply_tariff_costs(
    half_hourly_records: list[dict[str, Any]],
    *,
    unit_rates: list[dict[str, Any]] | None = None,
    flat_unit_rate_p: float | None = None,
) -> list[dict[str, Any]]:
    """Annotate half-hourly consumption records with unit_rate_p and cost_gbp."""
    sorted_rates = sorted(unit_rates, key=lambda r: r["valid_from_utc"]) if unit_rates else []
    enriched: list[dict[str, Any]] = []

    for rec in half_hourly_records:
        ts_utc = rec["interval_start_utc"]
        rate_p: float | None = None
        if sorted_rates:
            for rate in sorted_rates:
                vf = rate["valid_from_utc"]
                vt = rate["valid_to_utc"]
                if ts_utc >= vf and (vt is None or ts_utc < vt):
                    rate_p = float(rate["value_inc_vat_p"])
                    break
        if rate_p is None and flat_unit_rate_p is not None:
            rate_p = float(flat_unit_rate_p)

        updated = dict(rec)
        if rate_p is not None:
            updated["unit_rate_p"] = round(rate_p, 4)
            updated["cost_gbp"] = round(float(rec["consumption_kwh"]) * rate_p / 100.0, 5)
        else:
            updated["unit_rate_p"] = None
            updated["cost_gbp"] = None
        enriched.append(updated)

    return enriched


def aggregate_daily_consumption(
    half_hourly_records: list[dict[str, Any]],
    *,
    standing_charge_p: float | None = None,
) -> list[dict[str, Any]]:
    """Aggregate normalized half-hourly Octopus records into daily totals and costs."""
    daily_totals: dict[date, float] = defaultdict(float)
    daily_counts: dict[date, int] = defaultdict(int)
    daily_usage_cost: dict[date, float] = defaultdict(float)
    daily_has_cost: dict[date, bool] = defaultdict(bool)

    for rec in half_hourly_records:
        day = rec["date"]
        daily_totals[day] += float(rec["consumption_kwh"])
        daily_counts[day] += 1
        cost_val = rec.get("cost_gbp")
        if cost_val is not None:
            daily_usage_cost[day] += float(cost_val)
            daily_has_cost[day] = True

    sc_gbp = (float(standing_charge_p) / 100.0) if standing_charge_p is not None else 0.0

    results: list[dict[str, Any]] = []
    for day in sorted(daily_totals):
        kwh = daily_totals[day]
        has_cost = daily_has_cost[day]
        usage_gbp = daily_usage_cost[day] if has_cost else None
        total_gbp = (usage_gbp + sc_gbp) if usage_gbp is not None else None
        avg_rate_p = (usage_gbp * 100.0 / kwh) if (usage_gbp is not None and kwh > 0.0) else None
        results.append(
            {
                "date": day,
                "total_house_kwh": round(kwh, 4),
                "octopus_intervals": daily_counts[day],
                "usage_cost_gbp": round(usage_gbp, 4) if usage_gbp is not None else None,
                "standing_charge_gbp": round(sc_gbp, 4) if has_cost else None,
                "total_cost_gbp": round(total_gbp, 4) if total_gbp is not None else None,
                "avg_unit_rate_p": (round(avg_rate_p, 2) if avg_rate_p is not None else None),
            }
        )
    return results
