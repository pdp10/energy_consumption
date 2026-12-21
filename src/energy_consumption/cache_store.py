"""Persistent local SQLite cache to minimize repeated MELCloud & Octopus API calls."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import sys
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any


def default_cache_db_path(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return the platform-native local SQLite cache path (Linux/macOS/Windows)."""
    env = os.environ if environ is None else environ
    plat = platform_name if platform_name is not None else sys.platform
    explicit = env.get("ENERGY_CONSUMPTION_CACHE_DB", "").strip()
    if explicit:
        return Path(explicit).expanduser()

    home_dir = home if home is not None else Path.home()

    if plat.startswith("win"):
        local_app = env.get("LOCALAPPDATA", "").strip()
        base = Path(local_app) if local_app else home_dir / "AppData" / "Local"
        return base / "energy-consumption" / "cache.db"

    if plat == "darwin":
        return home_dir / "Library" / "Application Support" / "energy-consumption" / "cache.db"

    xdg_data = env.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data).expanduser() if xdg_data else home_dir / ".local" / "share"
    return base / "energy-consumption" / "cache.db"


def compute_missing_ranges(
    covered_dates: set[date],
    start_date: date,
    end_date: date,
    *,
    always_refresh_from: date | None = None,
) -> list[tuple[date, date]]:
    """Compute minimal contiguous date ranges missing from cache.

    Any date on or after ``always_refresh_from`` (for example, yesterday/today
    when smart-meter or MELCloud totals are still settling) is treated as
    needing a fresh fetch even if already cached.
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")

    missing_days: list[date] = []
    cursor = start_date
    while cursor <= end_date:
        must_refresh = always_refresh_from is not None and cursor >= always_refresh_from
        if must_refresh or cursor not in covered_dates:
            missing_days.append(cursor)
        cursor += timedelta(days=1)

    if not missing_days:
        return []

    ranges: list[tuple[date, date]] = []
    range_start = missing_days[0]
    prev = missing_days[0]
    for day in missing_days[1:]:
        if day == prev + timedelta(days=1):
            prev = day
        else:
            ranges.append((range_start, prev))
            range_start = day
            prev = day
    ranges.append((range_start, prev))
    return ranges


class EnergyCacheStore:
    """Lightweight SQLite store for historical Octopus, MELCloud, and weather data."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = (
            Path(db_path).expanduser() if db_path is not None else default_cache_db_path()
        )
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self.db_path.parent, stat.S_IRWXU)
            except OSError:
                pass

        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS octopus_half_hourly (
                    meter_key TEXT NOT NULL,
                    interval_start_utc TEXT NOT NULL,
                    interval_start_local TEXT NOT NULL,
                    interval_end_local TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    time_slot TEXT NOT NULL,
                    consumption_kwh REAL NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (meter_key, interval_start_utc)
                );
                CREATE INDEX IF NOT EXISTS idx_oct_hh_date
                    ON octopus_half_hourly (meter_key, local_date);

                CREATE TABLE IF NOT EXISTS melcloud_daily (
                    device_key TEXT NOT NULL,
                    day TEXT NOT NULL,
                    heating_kwh REAL NOT NULL,
                    hot_water_kwh REAL NOT NULL,
                    cooling_kwh REAL NOT NULL,
                    other_kwh REAL NOT NULL,
                    heat_pump_kwh REAL NOT NULL,
                    heating_produced_kwh REAL NOT NULL DEFAULT 0.0,
                    hot_water_produced_kwh REAL NOT NULL DEFAULT 0.0,
                    cooling_produced_kwh REAL NOT NULL DEFAULT 0.0,
                    heat_produced_kwh REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (device_key, day)
                );

                CREATE TABLE IF NOT EXISTS weather_daily (
                    location_key TEXT NOT NULL,
                    day TEXT NOT NULL,
                    temp_mean_c REAL,
                    temp_min_c REAL,
                    temp_max_c REAL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (location_key, day)
                );

                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

        if os.name == "posix":
            try:
                os.chmod(self.db_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _meter_key(mpan: str, serial: str) -> str:
        return f"{mpan}:{serial}"

    @staticmethod
    def _location_key(latitude: float, longitude: float) -> str:
        return f"{latitude:.3f},{longitude:.3f}"

    # --- Octopus Half-Hourly ---

    def put_octopus_half_hourly(
        self,
        mpan: str,
        serial: str,
        records: list[dict[str, Any]],
    ) -> int:
        if not records:
            return 0
        mkey = self._meter_key(mpan, serial)
        now = self._now_iso()
        rows = [
            (
                mkey,
                r["interval_start_utc"].isoformat(),
                r["interval_start"].isoformat(),
                r["interval_end"].isoformat(),
                r["date"].isoformat(),
                r["time_slot"],
                float(r["consumption_kwh"]),
                now,
            )
            for r in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO octopus_half_hourly (
                    meter_key, interval_start_utc, interval_start_local,
                    interval_end_local, local_date, time_slot, consumption_kwh, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(meter_key, interval_start_utc) DO UPDATE SET
                    interval_start_local = excluded.interval_start_local,
                    interval_end_local = excluded.interval_end_local,
                    local_date = excluded.local_date,
                    time_slot = excluded.time_slot,
                    consumption_kwh = excluded.consumption_kwh,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def get_octopus_half_hourly(
        self,
        mpan: str,
        serial: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        mkey = self._meter_key(mpan, serial)
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT interval_start_utc, interval_start_local, interval_end_local,
                       local_date, time_slot, consumption_kwh
                FROM octopus_half_hourly
                WHERE meter_key = ? AND local_date >= ? AND local_date <= ?
                ORDER BY interval_start_utc ASC
                """,
                (mkey, start_date.isoformat(), end_date.isoformat()),
            )
            rows = cur.fetchall()

        return [
            {
                "interval_start": datetime.fromisoformat(row["interval_start_local"]),
                "interval_end": datetime.fromisoformat(row["interval_end_local"]),
                "interval_start_utc": datetime.fromisoformat(row["interval_start_utc"]),
                "date": date.fromisoformat(row["local_date"]),
                "time_slot": str(row["time_slot"]),
                "consumption_kwh": float(row["consumption_kwh"]),
            }
            for row in rows
        ]

    def get_octopus_complete_dates(
        self,
        mpan: str,
        serial: str,
        start_date: date,
        end_date: date,
        *,
        min_intervals: int = 46,
    ) -> set[date]:
        """Return dates in range that already have a complete day of Octopus slots."""
        mkey = self._meter_key(mpan, serial)
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT local_date, COUNT(*) AS cnt
                FROM octopus_half_hourly
                WHERE meter_key = ? AND local_date >= ? AND local_date <= ?
                GROUP BY local_date
                HAVING cnt >= ?
                """,
                (mkey, start_date.isoformat(), end_date.isoformat(), min_intervals),
            )
            return {date.fromisoformat(row["local_date"]) for row in cur.fetchall()}

    # --- MELCloud Daily ---

    def put_melcloud_daily(
        self,
        device_key: str,
        records: list[dict[str, Any]],
    ) -> int:
        if not records:
            return 0
        now = self._now_iso()
        rows = [
            (
                device_key,
                r["date"].isoformat(),
                float(r.get("heating_kwh", 0.0)),
                float(r.get("hot_water_kwh", 0.0)),
                float(r.get("cooling_kwh", 0.0)),
                float(r.get("other_kwh", 0.0)),
                float(r.get("heat_pump_kwh", 0.0)),
                float(r.get("heating_produced_kwh", 0.0)),
                float(r.get("hot_water_produced_kwh", 0.0)),
                float(r.get("cooling_produced_kwh", 0.0)),
                float(r.get("heat_produced_kwh", 0.0)),
                now,
            )
            for r in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO melcloud_daily (
                    device_key, day, heating_kwh, hot_water_kwh, cooling_kwh,
                    other_kwh, heat_pump_kwh, heating_produced_kwh,
                    hot_water_produced_kwh, cooling_produced_kwh,
                    heat_produced_kwh, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_key, day) DO UPDATE SET
                    heating_kwh = excluded.heating_kwh,
                    hot_water_kwh = excluded.hot_water_kwh,
                    cooling_kwh = excluded.cooling_kwh,
                    other_kwh = excluded.other_kwh,
                    heat_pump_kwh = excluded.heat_pump_kwh,
                    heating_produced_kwh = excluded.heating_produced_kwh,
                    hot_water_produced_kwh = excluded.hot_water_produced_kwh,
                    cooling_produced_kwh = excluded.cooling_produced_kwh,
                    heat_produced_kwh = excluded.heat_produced_kwh,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def get_melcloud_daily(
        self,
        device_key: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT day, heating_kwh, hot_water_kwh, cooling_kwh, other_kwh,
                       heat_pump_kwh, heating_produced_kwh, hot_water_produced_kwh,
                       cooling_produced_kwh, heat_produced_kwh
                FROM melcloud_daily
                WHERE device_key = ? AND day >= ? AND day <= ?
                ORDER BY day ASC
                """,
                (device_key, start_date.isoformat(), end_date.isoformat()),
            )
            rows = cur.fetchall()

        return [
            {
                "date": date.fromisoformat(row["day"]),
                "heating_kwh": float(row["heating_kwh"]),
                "hot_water_kwh": float(row["hot_water_kwh"]),
                "cooling_kwh": float(row["cooling_kwh"]),
                "other_kwh": float(row["other_kwh"]),
                "heat_pump_kwh": float(row["heat_pump_kwh"]),
                "heating_produced_kwh": float(row["heating_produced_kwh"]),
                "hot_water_produced_kwh": float(row["hot_water_produced_kwh"]),
                "cooling_produced_kwh": float(row["cooling_produced_kwh"]),
                "heat_produced_kwh": float(row["heat_produced_kwh"]),
            }
            for row in rows
        ]

    def get_melcloud_covered_dates(
        self,
        device_key: str,
        start_date: date,
        end_date: date,
    ) -> set[date]:
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT day FROM melcloud_daily
                WHERE device_key = ? AND day >= ? AND day <= ?
                """,
                (device_key, start_date.isoformat(), end_date.isoformat()),
            )
            return {date.fromisoformat(row["day"]) for row in cur.fetchall()}

    # --- Weather Daily ---

    def put_weather_daily(
        self,
        latitude: float,
        longitude: float,
        records: list[dict[str, Any]],
    ) -> int:
        if not records:
            return 0
        lkey = self._location_key(latitude, longitude)
        now = self._now_iso()
        rows = [
            (
                lkey,
                r["date"].isoformat(),
                r.get("temp_mean_c"),
                r.get("temp_min_c"),
                r.get("temp_max_c"),
                now,
            )
            for r in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO weather_daily (
                    location_key, day, temp_mean_c, temp_min_c, temp_max_c, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(location_key, day) DO UPDATE SET
                    temp_mean_c = excluded.temp_mean_c,
                    temp_min_c = excluded.temp_min_c,
                    temp_max_c = excluded.temp_max_c,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def get_weather_daily(
        self,
        latitude: float,
        longitude: float,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        lkey = self._location_key(latitude, longitude)
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT day, temp_mean_c, temp_min_c, temp_max_c
                FROM weather_daily
                WHERE location_key = ? AND day >= ? AND day <= ?
                ORDER BY day ASC
                """,
                (lkey, start_date.isoformat(), end_date.isoformat()),
            )
            rows = cur.fetchall()

        return [
            {
                "date": date.fromisoformat(row["day"]),
                "temp_mean_c": (
                    float(row["temp_mean_c"]) if row["temp_mean_c"] is not None else None
                ),
                "temp_min_c": (float(row["temp_min_c"]) if row["temp_min_c"] is not None else None),
                "temp_max_c": (float(row["temp_max_c"]) if row["temp_max_c"] is not None else None),
            }
            for row in rows
        ]

    def get_weather_covered_dates(
        self,
        latitude: float,
        longitude: float,
        start_date: date,
        end_date: date,
    ) -> set[date]:
        lkey = self._location_key(latitude, longitude)
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT day FROM weather_daily
                WHERE location_key = ? AND day >= ? AND day <= ?
                """,
                (lkey, start_date.isoformat(), end_date.isoformat()),
            )
            return {date.fromisoformat(row["day"]) for row in cur.fetchall()}

    # --- Metadata & Maintenance ---

    def set_metadata(self, key: str, value: Any) -> None:
        encoded = json.dumps(value)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, encoded, self._now_iso()),
            )

    def get_metadata(self, key: str) -> Any | None:
        with self._connect() as conn:
            cur = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,))
            row = cur.fetchone()
        if row is None:
            return None
        return json.loads(row["value"])

    def get_stats(self) -> dict[str, Any]:
        """Return row counts and file size for diagnostics."""
        with self._connect() as conn:
            oct_rows = int(conn.execute("SELECT COUNT(*) FROM octopus_half_hourly").fetchone()[0])
            mel_rows = int(conn.execute("SELECT COUNT(*) FROM melcloud_daily").fetchone()[0])
            weather_rows = int(conn.execute("SELECT COUNT(*) FROM weather_daily").fetchone()[0])
        size_kb = round(self.db_path.stat().st_size / 1024.0, 1) if self.db_path.is_file() else 0.0
        return {
            "db_path": str(self.db_path),
            "size_kb": size_kb,
            "octopus_intervals_cached": oct_rows,
            "melcloud_days_cached": mel_rows,
            "weather_days_cached": weather_rows,
        }

    def clear(self) -> None:
        """Delete all cached records from the local SQLite database."""
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM octopus_half_hourly;
                DELETE FROM melcloud_daily;
                DELETE FROM weather_daily;
                DELETE FROM metadata;
                """
            )
