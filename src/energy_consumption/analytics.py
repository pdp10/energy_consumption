"""Data alignment, COP/SCOP, cost estimation, and demo-data helpers."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo


def _safe_cop(produced_kwh: float, consumed_kwh: float) -> float | None:
    if consumed_kwh <= 0.05 or produced_kwh <= 0.0:
        return None
    return round(produced_kwh / consumed_kwh, 2)


def combine_daily_consumption(
    octopus_daily: list[dict[str, Any]],
    melcloud_daily: list[dict[str, Any]],
    start_date: date,
    end_date: date,
    *,
    weather_daily: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Align daily Octopus, MELCloud (consumed + produced), and outdoor weather."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    oct_by_date = {row["date"]: row for row in octopus_daily}
    mel_by_date = {row["date"]: row for row in melcloud_daily}
    wx_by_date = {row["date"]: row for row in (weather_daily or [])}

    # Compute a period fallback rate (p/kWh) for days where MELCloud has kWh
    # but Octopus smart meter data hasn't settled yet.
    rated_days = [
        (float(r["total_house_kwh"]), float(r["usage_cost_gbp"]))
        for r in octopus_daily
        if r.get("usage_cost_gbp") is not None and float(r.get("total_house_kwh", 0.0)) > 0.0
    ]
    period_fallback_rate_p: float | None = None
    if rated_days:
        sum_kwh = sum(k for k, _ in rated_days)
        sum_cost = sum(c for _, c in rated_days)
        if sum_kwh > 0.0:
            period_fallback_rate_p = sum_cost * 100.0 / sum_kwh

    combined: list[dict[str, Any]] = []
    cursor = start_date
    while cursor <= end_date:
        oct_row = oct_by_date.get(cursor)
        mel_row = mel_by_date.get(cursor)
        wx_row = wx_by_date.get(cursor)

        has_octopus = oct_row is not None
        has_melcloud = mel_row is not None

        total_house = float(oct_row["total_house_kwh"]) if oct_row else 0.0
        intervals = int(oct_row.get("octopus_intervals", 0)) if oct_row else 0

        heating = float(mel_row.get("heating_kwh", 0.0)) if mel_row else 0.0
        hot_water = float(mel_row.get("hot_water_kwh", 0.0)) if mel_row else 0.0
        cooling = float(mel_row.get("cooling_kwh", 0.0)) if mel_row else 0.0
        other = float(mel_row.get("other_kwh", 0.0)) if mel_row else 0.0
        heat_pump = float(mel_row["heat_pump_kwh"]) if mel_row else 0.0

        heating_prod = float(mel_row.get("heating_produced_kwh", 0.0)) if mel_row else 0.0
        hot_water_prod = float(mel_row.get("hot_water_produced_kwh", 0.0)) if mel_row else 0.0
        cooling_prod = float(mel_row.get("cooling_produced_kwh", 0.0)) if mel_row else 0.0
        heat_produced = float(mel_row.get("heat_produced_kwh", 0.0)) if mel_row else 0.0

        raw_remaining = total_house - heat_pump
        remaining = max(0.0, raw_remaining)
        exceeds_total = has_octopus and has_melcloud and raw_remaining < -0.05
        hp_share = (heat_pump / total_house * 100.0) if total_house > 0.0 else 0.0

        # Tariff costs (when available from Octopus rates or flat rate)
        usage_cost_gbp = oct_row.get("usage_cost_gbp") if oct_row else None
        standing_charge_gbp = oct_row.get("standing_charge_gbp") if oct_row else None
        total_cost_gbp = oct_row.get("total_cost_gbp") if oct_row else None
        avg_unit_rate_p = oct_row.get("avg_unit_rate_p") if oct_row else None

        effective_rate_p = (
            float(avg_unit_rate_p) if avg_unit_rate_p is not None else period_fallback_rate_p
        )
        hp_est_cost_gbp: float | None = None
        rem_est_cost_gbp: float | None = None
        if usage_cost_gbp is not None and effective_rate_p is not None:
            hp_est_cost_gbp = round(heat_pump * effective_rate_p / 100.0, 3)
            rem_est_cost_gbp = round(max(0.0, float(usage_cost_gbp) - hp_est_cost_gbp), 3)
        elif has_melcloud and heat_pump > 0.0 and effective_rate_p is not None:
            hp_est_cost_gbp = round(heat_pump * effective_rate_p / 100.0, 3)

        combined.append(
            {
                "date": cursor,
                "total_house_kwh": round(total_house, 3),
                "heat_pump_kwh": round(heat_pump, 3),
                "heating_kwh": round(heating, 3),
                "hot_water_kwh": round(hot_water, 3),
                "cooling_kwh": round(cooling, 3),
                "other_kwh": round(other, 3),
                "heat_produced_kwh": round(heat_produced, 3),
                "heating_produced_kwh": round(heating_prod, 3),
                "hot_water_produced_kwh": round(hot_water_prod, 3),
                "cooling_produced_kwh": round(cooling_prod, 3),
                "daily_cop": _safe_cop(heat_produced, heat_pump),
                "heating_cop": _safe_cop(heating_prod, heating),
                "hot_water_cop": _safe_cop(hot_water_prod, hot_water),
                "remaining_household_kwh": round(remaining, 3),
                "raw_remaining_kwh": round(raw_remaining, 3),
                "heat_pump_share_pct": round(hp_share, 1),
                "exceeds_total": exceeds_total,
                "octopus_intervals": intervals,
                "has_octopus": has_octopus,
                "has_melcloud": has_melcloud,
                "usage_cost_gbp": (
                    round(float(usage_cost_gbp), 3) if usage_cost_gbp is not None else None
                ),
                "standing_charge_gbp": (
                    round(float(standing_charge_gbp), 3)
                    if standing_charge_gbp is not None
                    else None
                ),
                "total_cost_gbp": (
                    round(float(total_cost_gbp), 3) if total_cost_gbp is not None else None
                ),
                "avg_unit_rate_p": (
                    round(float(avg_unit_rate_p), 2) if avg_unit_rate_p is not None else None
                ),
                "heat_pump_est_cost_gbp": hp_est_cost_gbp,
                "remaining_est_cost_gbp": rem_est_cost_gbp,
                "temp_mean_c": wx_row.get("temp_mean_c") if wx_row else None,
                "temp_min_c": wx_row.get("temp_min_c") if wx_row else None,
                "temp_max_c": wx_row.get("temp_max_c") if wx_row else None,
            }
        )
        cursor += timedelta(days=1)

    return combined


def summarize_consumption(combined_daily: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute aggregate KPIs (kWh, SCOP, cost, and weather) over daily rows."""
    total_house = sum(row["total_house_kwh"] for row in combined_daily)
    total_hp = sum(row["heat_pump_kwh"] for row in combined_daily)
    total_heating = sum(row["heating_kwh"] for row in combined_daily)
    total_hot_water = sum(row["hot_water_kwh"] for row in combined_daily)
    total_remaining = sum(row["remaining_household_kwh"] for row in combined_daily)

    total_produced = sum(row.get("heat_produced_kwh", 0.0) for row in combined_daily)
    total_heating_prod = sum(row.get("heating_produced_kwh", 0.0) for row in combined_daily)
    total_dhw_prod = sum(row.get("hot_water_produced_kwh", 0.0) for row in combined_daily)

    num_days = len(combined_daily)
    days_with_octopus = sum(1 for row in combined_daily if row["has_octopus"])
    days_with_melcloud = sum(1 for row in combined_daily if row["has_melcloud"])
    days_exceeding_total = sum(1 for row in combined_daily if row["exceeds_total"])
    partial_octopus_days = sum(
        1 for row in combined_daily if row["has_octopus"] and 0 < row["octopus_intervals"] < 46
    )

    hp_share = (total_hp / total_house * 100.0) if total_house > 0.0 else 0.0
    avg_divisor = max(days_with_octopus, num_days, 1)

    cost_rows = [r for r in combined_daily if r.get("total_cost_gbp") is not None]
    has_cost = len(cost_rows) > 0
    total_cost_gbp = (
        round(sum(float(r["total_cost_gbp"]) for r in cost_rows), 2) if has_cost else None
    )
    usage_cost_gbp = (
        round(sum(float(r["usage_cost_gbp"] or 0.0) for r in cost_rows), 2) if has_cost else None
    )
    hp_est_cost_gbp = (
        round(sum(float(r["heat_pump_est_cost_gbp"] or 0.0) for r in cost_rows), 2)
        if has_cost
        else None
    )
    avg_unit_rate_p = (
        round(usage_cost_gbp * 100.0 / total_house, 2)
        if (usage_cost_gbp is not None and total_house > 0.0)
        else None
    )

    temps = [float(r["temp_mean_c"]) for r in combined_daily if r.get("temp_mean_c") is not None]
    avg_temp_c = round(sum(temps) / len(temps), 1) if temps else None

    return {
        "days": num_days,
        "days_with_octopus": days_with_octopus,
        "days_with_melcloud": days_with_melcloud,
        "days_exceeding_total": days_exceeding_total,
        "partial_octopus_days": partial_octopus_days,
        "total_house_kwh": round(total_house, 2),
        "heat_pump_kwh": round(total_hp, 2),
        "heating_kwh": round(total_heating, 2),
        "hot_water_kwh": round(total_hot_water, 2),
        "remaining_household_kwh": round(total_remaining, 2),
        "heat_pump_share_pct": round(hp_share, 1),
        "avg_daily_house_kwh": round(total_house / avg_divisor, 2),
        "avg_daily_heat_pump_kwh": round(total_hp / max(days_with_melcloud, num_days, 1), 2),
        "avg_daily_remaining_kwh": round(total_remaining / avg_divisor, 2),
        "heat_produced_kwh": round(total_produced, 2),
        "scop": _safe_cop(total_produced, total_hp),
        "heating_scop": _safe_cop(total_heating_prod, total_heating),
        "hot_water_scop": _safe_cop(total_dhw_prod, total_hot_water),
        "total_cost_gbp": total_cost_gbp,
        "usage_cost_gbp": usage_cost_gbp,
        "heat_pump_est_cost_gbp": hp_est_cost_gbp,
        "avg_unit_rate_p": avg_unit_rate_p,
        "avg_temp_c": avg_temp_c,
    }


def _demo_cosy_rate_p(hour: float) -> float:
    """Return a realistic Octopus Cosy-style half-hourly tariff rate (p/kWh)."""
    if (4.0 <= hour < 7.0) or (13.0 <= hour < 16.0) or (22.0 <= hour < 24.0):
        return 12.8  # Cosy dip
    if 16.0 <= hour < 19.0:
        return 38.5  # Evening peak
    return 25.2  # Standard day rate


def generate_demo_data(
    start_date: date,
    end_date: date,
    timezone_name: str = "Europe/London",
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Generate deterministic UK house + Ecodan ATW + Cosy tariff + weather demo data."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    tz = ZoneInfo(timezone_name)
    half_hourly: list[dict[str, Any]] = []
    octopus_daily: list[dict[str, Any]] = []
    melcloud_daily: list[dict[str, Any]] = []
    weather_daily: list[dict[str, Any]] = []
    standing_charge_gbp = 0.60

    cursor = start_date
    while cursor <= end_date:
        day_ordinal = cursor.toordinal()
        day_of_year = cursor.timetuple().tm_yday
        winter_factor = 0.5 + 0.5 * math.cos(2 * math.pi * (day_of_year - 15) / 365.25)
        weather_ripple = 0.85 + 0.30 * math.sin(day_ordinal * 0.7)
        weekend_boost = 1.12 if cursor.weekday() >= 5 else 1.0

        temp_mean = round(17.5 - 12.5 * winter_factor - 2.2 * math.sin(day_ordinal * 0.7), 1)
        temp_min = round(temp_mean - 3.0, 1)
        temp_max = round(temp_mean + 3.2, 1)
        weather_daily.append(
            {
                "date": cursor,
                "temp_mean_c": temp_mean,
                "temp_min_c": temp_min,
                "temp_max_c": temp_max,
            }
        )

        heating_kwh = round((4.0 + 14.5 * winter_factor) * weather_ripple, 2)
        hot_water_kwh = round(2.2 + 0.6 * math.sin(day_ordinal * 1.3), 2)
        hp_total = round(heating_kwh + hot_water_kwh, 2)

        # Higher outdoor temp -> higher COP
        heating_cop = max(2.4, min(4.5, 2.9 + 0.09 * temp_mean))
        dhw_cop = max(2.0, min(3.2, 2.3 + 0.04 * temp_mean))
        heating_prod = round(heating_kwh * heating_cop, 2)
        dhw_prod = round(hot_water_kwh * dhw_cop, 2)

        melcloud_daily.append(
            {
                "date": cursor,
                "heating_kwh": heating_kwh,
                "hot_water_kwh": hot_water_kwh,
                "cooling_kwh": 0.0,
                "other_kwh": 0.0,
                "heat_pump_kwh": hp_total,
                "heating_produced_kwh": heating_prod,
                "hot_water_produced_kwh": dhw_prod,
                "cooling_produced_kwh": 0.0,
                "heat_produced_kwh": round(heating_prod + dhw_prod, 2),
            }
        )

        base_household_daily = (8.5 + 2.5 * math.cos(day_ordinal * 0.9)) * weekend_boost
        weights: list[float] = []
        for slot in range(48):
            hour = slot / 2.0
            if 4.0 <= hour < 7.0 or 13.0 <= hour < 16.0:
                w = 1.9  # Heat pump + DHW scheduled in Cosy cheap dips
            elif 17.0 <= hour < 21.0:
                w = 1.8
            elif 7.0 <= hour < 13.0:
                w = 0.95
            else:
                w = 0.60
            weights.append(w)

        weight_sum = sum(weights)
        target_total = hp_total + base_household_daily
        day_sum = 0.0
        day_usage_cost = 0.0

        for slot, weight in enumerate(weights):
            hour = slot / 2.0
            local_start = datetime.combine(cursor, time(slot // 2, (slot % 2) * 30), tzinfo=tz)
            local_end = local_start + timedelta(minutes=30)
            kwh = round(target_total * (weight / weight_sum), 3)
            rate_p = _demo_cosy_rate_p(hour)
            slot_cost = round(kwh * rate_p / 100.0, 5)
            day_sum += kwh
            day_usage_cost += slot_cost
            half_hourly.append(
                {
                    "interval_start": local_start,
                    "interval_end": local_end,
                    "interval_start_utc": local_start.astimezone(UTC),
                    "date": cursor,
                    "time_slot": local_start.strftime("%H:%M"),
                    "consumption_kwh": kwh,
                    "unit_rate_p": rate_p,
                    "cost_gbp": slot_cost,
                }
            )

        octopus_daily.append(
            {
                "date": cursor,
                "total_house_kwh": round(day_sum, 3),
                "octopus_intervals": 48,
                "usage_cost_gbp": round(day_usage_cost, 4),
                "standing_charge_gbp": standing_charge_gbp,
                "total_cost_gbp": round(day_usage_cost + standing_charge_gbp, 4),
                "avg_unit_rate_p": round(day_usage_cost * 100.0 / day_sum, 2),
            }
        )
        cursor += timedelta(days=1)

    return half_hourly, octopus_daily, melcloud_daily, weather_daily


def classify_half_hourly_bands(
    half_hourly_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Annotate each half-hourly record with a tariff band ('Off-Peak', 'Standard', 'Peak').

    Adapts automatically to flat (1-rate), dual-rate (e.g. Intelligent Go / E7),
    3-tier (e.g. Octopus Cosy), and dynamic (e.g. Octopus Agile) tariffs.
    """
    rates = sorted(
        {
            round(float(r["unit_rate_p"]), 4)
            for r in half_hourly_records
            if r.get("unit_rate_p") is not None
        }
    )

    if len(rates) <= 1:
        low_cutoff = float("-inf")
        high_cutoff = float("inf")
    elif len(rates) == 2:
        low_cutoff = rates[0]
        high_cutoff = float("inf")
    elif len(rates) == 3:
        low_cutoff = rates[0]
        high_cutoff = rates[2]
    else:
        all_rates = sorted(
            float(r["unit_rate_p"]) for r in half_hourly_records if r.get("unit_rate_p") is not None
        )
        n = len(all_rates)
        low_cutoff = all_rates[max(0, n // 4 - 1)]
        high_cutoff = all_rates[min(n - 1, (3 * n) // 4)]

    annotated: list[dict[str, Any]] = []
    for rec in half_hourly_records:
        item = dict(rec)
        rate_val = rec.get("unit_rate_p")
        if rate_val is None:
            item["tariff_band"] = "Unknown"
        else:
            r_float = round(float(rate_val), 4)
            if r_float <= low_cutoff:
                item["tariff_band"] = "Off-Peak"
            elif r_float >= high_cutoff:
                item["tariff_band"] = "Peak"
            else:
                item["tariff_band"] = "Standard"
        annotated.append(item)

    return annotated


def summarize_daily_tariff_bands(
    half_hourly_records: list[dict[str, Any]],
    *,
    standing_charge_p: float | None = None,
) -> list[dict[str, Any]]:
    """Aggregate exact half-hourly costs (kWh × rate) into daily £ totals by tariff band."""
    banded = classify_half_hourly_bands(half_hourly_records)
    by_day: dict[date, dict[str, float]] = {}

    for rec in banded:
        day: date = rec["date"]
        if day not in by_day:
            by_day[day] = {
                "total_kwh": 0.0,
                "off_peak_kwh": 0.0,
                "standard_kwh": 0.0,
                "peak_kwh": 0.0,
                "off_peak_cost_gbp": 0.0,
                "standard_cost_gbp": 0.0,
                "peak_cost_gbp": 0.0,
                "usage_cost_gbp": 0.0,
                "has_cost": 0.0,
            }
        bucket = by_day[day]
        kwh = float(rec.get("consumption_kwh", 0.0))
        cost = rec.get("cost_gbp")
        band = rec.get("tariff_band", "Standard")

        bucket["total_kwh"] += kwh
        if band == "Off-Peak":
            bucket["off_peak_kwh"] += kwh
        elif band == "Peak":
            bucket["peak_kwh"] += kwh
        else:
            bucket["standard_kwh"] += kwh

        if cost is not None:
            c_float = float(cost)
            bucket["has_cost"] = 1.0
            bucket["usage_cost_gbp"] += c_float
            if band == "Off-Peak":
                bucket["off_peak_cost_gbp"] += c_float
            elif band == "Peak":
                bucket["peak_cost_gbp"] += c_float
            else:
                bucket["standard_cost_gbp"] += c_float

    sc_gbp = (float(standing_charge_p) / 100.0) if standing_charge_p is not None else 0.0
    rows: list[dict[str, Any]] = []
    for day in sorted(by_day):
        b = by_day[day]
        has_cost = b["has_cost"] > 0.0
        usage_gbp = b["usage_cost_gbp"] if has_cost else None
        total_gbp = (usage_gbp + sc_gbp) if usage_gbp is not None else None
        avg_p = (
            (usage_gbp * 100.0 / b["total_kwh"])
            if (usage_gbp is not None and b["total_kwh"] > 0.0)
            else None
        )
        rows.append(
            {
                "date": day,
                "total_kwh": round(b["total_kwh"], 3),
                "off_peak_kwh": round(b["off_peak_kwh"], 3),
                "standard_kwh": round(b["standard_kwh"], 3),
                "peak_kwh": round(b["peak_kwh"], 3),
                "off_peak_cost_gbp": round(b["off_peak_cost_gbp"], 3) if has_cost else None,
                "standard_cost_gbp": round(b["standard_cost_gbp"], 3) if has_cost else None,
                "peak_cost_gbp": round(b["peak_cost_gbp"], 3) if has_cost else None,
                "usage_cost_gbp": round(usage_gbp, 2) if usage_gbp is not None else None,
                "standing_charge_gbp": round(sc_gbp, 2) if has_cost else None,
                "total_cost_gbp": round(total_gbp, 2) if total_gbp is not None else None,
                "avg_unit_rate_p": round(avg_p, 2) if avg_p is not None else None,
            }
        )
    return rows
