"""Data alignment, aggregation, and demo-data helpers for energy consumption."""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo


def combine_daily_consumption(
    octopus_daily: list[dict[str, Any]],
    melcloud_daily: list[dict[str, Any]],
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """Align daily Octopus total electricity with MELCloud heat pump electricity.

    Produces one row per calendar day in [start_date, end_date] with:
    - total_house_kwh
    - heat_pump_kwh (plus heating_kwh, hot_water_kwh, cooling_kwh, other_kwh)
    - remaining_household_kwh (clamped at >= 0 for clean stacked visuals)
    - raw_remaining_kwh (unclamped total - heat_pump for transparency)
    - heat_pump_share_pct
    - exceeds_total (True when MELCloud > Octopus by > 0.05 kWh)
    - octopus_intervals (number of 30-min intervals reported that day)
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    oct_by_date = {row["date"]: row for row in octopus_daily}
    mel_by_date = {row["date"]: row for row in melcloud_daily}

    combined: list[dict[str, Any]] = []
    cursor = start_date
    while cursor <= end_date:
        oct_row = oct_by_date.get(cursor)
        mel_row = mel_by_date.get(cursor)

        has_octopus = oct_row is not None
        has_melcloud = mel_row is not None

        total_house = float(oct_row["total_house_kwh"]) if oct_row else 0.0
        intervals = int(oct_row.get("octopus_intervals", 0)) if oct_row else 0

        heating = float(mel_row.get("heating_kwh", 0.0)) if mel_row else 0.0
        hot_water = float(mel_row.get("hot_water_kwh", 0.0)) if mel_row else 0.0
        cooling = float(mel_row.get("cooling_kwh", 0.0)) if mel_row else 0.0
        other = float(mel_row.get("other_kwh", 0.0)) if mel_row else 0.0
        heat_pump = float(mel_row["heat_pump_kwh"]) if mel_row else 0.0

        raw_remaining = total_house - heat_pump
        remaining = max(0.0, raw_remaining)
        exceeds_total = has_octopus and has_melcloud and raw_remaining < -0.05
        hp_share = (heat_pump / total_house * 100.0) if total_house > 0.0 else 0.0

        combined.append(
            {
                "date": cursor,
                "total_house_kwh": round(total_house, 3),
                "heat_pump_kwh": round(heat_pump, 3),
                "heating_kwh": round(heating, 3),
                "hot_water_kwh": round(hot_water, 3),
                "cooling_kwh": round(cooling, 3),
                "other_kwh": round(other, 3),
                "remaining_household_kwh": round(remaining, 3),
                "raw_remaining_kwh": round(raw_remaining, 3),
                "heat_pump_share_pct": round(hp_share, 1),
                "exceeds_total": exceeds_total,
                "octopus_intervals": intervals,
                "has_octopus": has_octopus,
                "has_melcloud": has_melcloud,
            }
        )
        cursor += timedelta(days=1)

    return combined


def summarize_consumption(combined_daily: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute aggregate KPIs over a combined daily consumption list."""
    total_house = sum(row["total_house_kwh"] for row in combined_daily)
    total_hp = sum(row["heat_pump_kwh"] for row in combined_daily)
    total_heating = sum(row["heating_kwh"] for row in combined_daily)
    total_hot_water = sum(row["hot_water_kwh"] for row in combined_daily)
    total_remaining = sum(row["remaining_household_kwh"] for row in combined_daily)

    num_days = len(combined_daily)
    days_with_octopus = sum(1 for row in combined_daily if row["has_octopus"])
    days_with_melcloud = sum(1 for row in combined_daily if row["has_melcloud"])
    days_exceeding_total = sum(1 for row in combined_daily if row["exceeds_total"])
    partial_octopus_days = sum(
        1
        for row in combined_daily
        if row["has_octopus"] and 0 < row["octopus_intervals"] < 46
    )

    hp_share = (total_hp / total_house * 100.0) if total_house > 0.0 else 0.0
    avg_divisor = max(days_with_octopus, num_days, 1)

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
        "avg_daily_heat_pump_kwh": round(
            total_hp / max(days_with_melcloud, num_days, 1), 2
        ),
        "avg_daily_remaining_kwh": round(total_remaining / avg_divisor, 2),
    }


def generate_demo_data(
    start_date: date,
    end_date: date,
    timezone_name: str = "Europe/London",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate deterministic, realistic UK house + Ecodan ATW heat pump data."""
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    tz = ZoneInfo(timezone_name)
    half_hourly: list[dict[str, Any]] = []
    octopus_daily: list[dict[str, Any]] = []
    melcloud_daily: list[dict[str, Any]] = []

    cursor = start_date
    while cursor <= end_date:
        day_ordinal = cursor.toordinal()
        day_of_year = cursor.timetuple().tm_yday
        winter_factor = 0.5 + 0.5 * math.cos(2 * math.pi * (day_of_year - 15) / 365.25)
        weather_ripple = 0.85 + 0.30 * math.sin(day_ordinal * 0.7)
        weekend_boost = 1.12 if cursor.weekday() >= 5 else 1.0

        heating_kwh = round((4.0 + 14.5 * winter_factor) * weather_ripple, 2)
        hot_water_kwh = round(2.2 + 0.6 * math.sin(day_ordinal * 1.3), 2)
        hp_total = round(heating_kwh + hot_water_kwh, 2)

        melcloud_daily.append(
            {
                "date": cursor,
                "heating_kwh": heating_kwh,
                "hot_water_kwh": hot_water_kwh,
                "cooling_kwh": 0.0,
                "other_kwh": 0.0,
                "heat_pump_kwh": hp_total,
            }
        )

        base_household_daily = (8.5 + 2.5 * math.cos(day_ordinal * 0.9)) * weekend_boost
        weights: list[float] = []
        for slot in range(48):
            hour = slot / 2.0
            if 2.0 <= hour < 4.5:
                w = 1.5
            elif 6.5 <= hour < 9.0:
                w = 1.8
            elif 17.0 <= hour < 21.0:
                w = 2.4
            elif 9.0 <= hour < 17.0:
                w = 0.95
            else:
                w = 0.55
            weights.append(w)

        weight_sum = sum(weights)
        target_total = hp_total + base_household_daily
        day_sum = 0.0

        for slot, weight in enumerate(weights):
            local_start = datetime.combine(
                cursor, time(slot // 2, (slot % 2) * 30), tzinfo=tz
            )
            local_end = local_start + timedelta(minutes=30)
            kwh = round(target_total * (weight / weight_sum), 3)
            day_sum += kwh
            half_hourly.append(
                {
                    "interval_start": local_start,
                    "interval_end": local_end,
                    "interval_start_utc": local_start.astimezone(timezone.utc),
                    "date": cursor,
                    "time_slot": local_start.strftime("%H:%M"),
                    "consumption_kwh": kwh,
                }
            )

        octopus_daily.append(
            {
                "date": cursor,
                "total_house_kwh": round(day_sum, 3),
                "octopus_intervals": 48,
            }
        )
        cursor += timedelta(days=1)

    return half_hourly, octopus_daily, melcloud_daily
