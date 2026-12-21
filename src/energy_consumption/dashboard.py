"""Local on-demand Streamlit dashboard for Octopus Energy + MELCloud ATW Heat Pump."""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from energy_consumption._version import __version__
from energy_consumption.analytics import (
    classify_half_hourly_bands,
    combine_daily_consumption,
    generate_demo_data,
    summarize_consumption,
    summarize_daily_tariff_bands,
)
from energy_consumption.cache_store import (
    EnergyCacheStore,
    compute_missing_ranges,
)
from energy_consumption.cli import default_pid_file
from energy_consumption.config import (
    AppSettings,
    WeatherSettings,
    clear_env_credentials,
    default_writable_env_path,
    discover_env_file,
    load_settings,
    save_env_settings,
)
from energy_consumption.melcloud_client import (
    MelCloudAPIError,
    MelCloudConfig,
    fetch_atw_energy_consumption,
)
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
from energy_consumption.secrets_store import is_keyring_available
from energy_consumption.weather_client import (
    WeatherAPIError,
    fetch_daily_weather,
    geocode_location,
)

DEFAULT_PREFETCH_DAYS = 28
DEFAULT_VIEW_DAYS = 14
CACHE_TTL_SECONDS = 3600  # 1 hour
MELCLOUD_REFRESH_COOLDOWN_SECONDS = 60


def _default_env_path() -> Path | None:
    """Resolve the .env file from CWD, XDG user config, /etc, or repo root."""
    return discover_env_file(repo_root=Path(__file__).resolve().parents[2])


def _writable_env_path() -> Path:
    """Resolve the user-writable .env destination for saving GUI settings."""
    return default_writable_env_path(repo_root=Path(__file__).resolve().parents[2])


def _get_cache_store() -> EnergyCacheStore:
    """Return the persistent local SQLite cache store."""
    return EnergyCacheStore()


def _os_keyring_label() -> str:
    """Return a human-friendly name for the current platform's OS keyring."""
    if sys.platform == "darwin":
        return "macOS Keychain"
    if sys.platform.startswith("win"):
        return "Windows Credential Manager"
    return "Linux Secret Service / GNOME Keyring"


def _schedule_server_shutdown(delay_seconds: float = 0.6) -> None:
    """Terminate the current Streamlit server process cleanly after a short delay."""

    def _shutdown() -> None:
        time.sleep(delay_seconds)
        default_pid_file().unlink(missing_ok=True)
        if os.name == "nt":
            os._exit(0)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_shutdown, daemon=True).start()


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def cached_fetch_octopus(
    _config: OctopusConfig,
    fetch_start: date,
    fetch_end: date,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch Octopus half-hourly usage & tariff costs using persistent SQLite delta cache."""
    store = _get_cache_store()
    today = date.today()
    always_refresh_from = today - timedelta(days=2)

    if force_refresh:
        missing_ranges = [(fetch_start, fetch_end)]
    else:
        complete_dates = store.get_octopus_complete_dates(
            _config.mpan, _config.serial, fetch_start, fetch_end
        )
        missing_ranges = compute_missing_ranges(
            complete_dates,
            fetch_start,
            fetch_end,
            always_refresh_from=always_refresh_from,
        )

    api_calls = 0
    for rng_start, rng_end in missing_ranges:
        fetched = fetch_half_hourly_consumption(_config, rng_start, rng_end)
        store.put_octopus_half_hourly(_config.mpan, _config.serial, fetched)
        api_calls += 1

    half_hourly = store.get_octopus_half_hourly(
        _config.mpan, _config.serial, fetch_start, fetch_end
    )

    # Resolve optional tariff rates & standing charge
    tariff_label: str | None = None
    tariff_error: str | None = None
    unit_rates: list[dict[str, Any]] | None = None
    standing_charge_p: float | None = _config.standing_charge_p

    tariff_code = _config.tariff_code
    product_code: str | None = None
    if not tariff_code and _config.account_number:
        try:
            tariff_info = fetch_account_electricity_tariff(_config)
            if tariff_info is not None:
                tariff_code = tariff_info.tariff_code
                product_code = tariff_info.product_code
            else:
                tariff_error = (
                    f"No active electricity tariff agreement found on Octopus "
                    f"account `{_config.account_number}`."
                )
        except OctopusAPIError as exc:
            tariff_error = str(exc)
            tariff_code = None

    if tariff_code and not product_code:
        try:
            product_code = extract_product_code(tariff_code)
        except ValueError as exc:
            tariff_error = (
                f"{exc}. Use a full Octopus tariff code such as "
                "`E-1R-COSY-22-12-08-C`, or set a fallback flat rate."
            )
            product_code = None

    if product_code and tariff_code:
        tariff_label = tariff_code
        try:
            unit_rates = fetch_tariff_unit_rates(
                product_code,
                tariff_code,
                fetch_start,
                fetch_end,
                timezone_name=_config.timezone_name,
                base_url=_config.base_url,
            )
            if not unit_rates:
                tariff_error = (
                    f"Octopus returned 0 unit-rate intervals for `{tariff_code}` "
                    f"({fetch_start} → {fetch_end})."
                )
        except OctopusAPIError as exc:
            tariff_error = str(exc)
            unit_rates = None

        # Fetch standing charge independently so a failure never clears unit_rates.
        if standing_charge_p is None:
            try:
                standing_charge_p = fetch_standing_charge(
                    product_code, tariff_code, base_url=_config.base_url
                )
            except OctopusAPIError:
                pass
    elif _config.flat_unit_rate_p is not None:
        tariff_label = f"Flat rate ({_config.flat_unit_rate_p:.2f} p/kWh)"

    enriched_hh = apply_tariff_costs(
        half_hourly,
        unit_rates=unit_rates,
        flat_unit_rate_p=_config.flat_unit_rate_p,
    )
    daily = aggregate_daily_consumption(enriched_hh, standing_charge_p=standing_charge_p)

    return {
        "half_hourly": enriched_hh,
        "daily": daily,
        "tariff_label": tariff_label,
        "tariff_error": tariff_error,
        "standing_charge_p": standing_charge_p,
        "api_calls_made": api_calls,
        "fetched_at_utc": datetime.now(UTC).isoformat(),
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def cached_fetch_melcloud(
    _config: MelCloudConfig,
    fetch_start: date,
    fetch_end: date,
    device_id: int | None = None,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch MELCloud ATW daily consumption + COP using persistent SQLite delta cache."""
    store = _get_cache_store()
    device_key = f"device:{device_id}" if device_id is not None else "all"
    today = date.today()
    always_refresh_from = today - timedelta(days=1)

    if force_refresh:
        missing_ranges = [(fetch_start, fetch_end)]
    else:
        covered = store.get_melcloud_covered_dates(device_key, fetch_start, fetch_end)
        missing_ranges = compute_missing_ranges(
            covered,
            fetch_start,
            fetch_end,
            always_refresh_from=always_refresh_from,
        )

    devices_meta: list[dict[str, Any]] = store.get_metadata("melcloud_devices") or []
    report_requests = 0

    for rng_start, rng_end in missing_ranges:
        fetched = fetch_atw_energy_consumption(
            _config,
            rng_start,
            rng_end,
            device_id=device_id,
        )
        devices_meta = fetched.get("devices", devices_meta)
        store.set_metadata("melcloud_devices", devices_meta)
        store.put_melcloud_daily(device_key, fetched.get("daily", []))
        report_requests += int(fetched.get("report_requests_made", 0))

    daily = store.get_melcloud_daily(device_key, fetch_start, fetch_end)
    return {
        "devices": devices_meta,
        "daily": daily,
        "report_requests_made": report_requests,
        "fetched_at_utc": datetime.now(UTC).isoformat(),
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def cached_fetch_weather(
    weather_cfg: WeatherSettings,
    fetch_start: date,
    fetch_end: date,
    timezone_name: str,
    *,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Fetch daily outdoor temperature from Open-Meteo backed by SQLite cache."""
    store = _get_cache_store()
    today = date.today()
    if force_refresh:
        missing_ranges = [(fetch_start, fetch_end)]
    else:
        covered = store.get_weather_covered_dates(
            weather_cfg.latitude, weather_cfg.longitude, fetch_start, fetch_end
        )
        missing_ranges = compute_missing_ranges(
            covered,
            fetch_start,
            fetch_end,
            always_refresh_from=today - timedelta(days=1),
        )

    for rng_start, rng_end in missing_ranges:
        try:
            fetched = fetch_daily_weather(
                weather_cfg.latitude,
                weather_cfg.longitude,
                rng_start,
                rng_end,
                timezone_name=timezone_name,
            )
            store.put_weather_daily(weather_cfg.latitude, weather_cfg.longitude, fetched)
        except WeatherAPIError:
            break

    return store.get_weather_daily(
        weather_cfg.latitude, weather_cfg.longitude, fetch_start, fetch_end
    )


def _format_fetched_time(iso_timestamp: str | None) -> str:
    """Format an ISO UTC timestamp into a compact readable string."""
    if not iso_timestamp:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_timestamp


def build_daily_comparison_chart(
    df: pd.DataFrame,
    chart_mode: str,
    split_heat_pump_modes: bool,
    show_temperature_overlay: bool,
) -> go.Figure:
    """Build the interactive Plotly daily comparison chart with optional temp overlay."""
    has_temp = (
        show_temperature_overlay and "temp_mean_c" in df.columns and df["temp_mean_c"].notna().any()
    )
    fig = make_subplots(specs=[[{"secondary_y": has_temp}]])
    dates = df["date"].astype(str)

    if chart_mode == "Stacked Breakdown":
        if split_heat_pump_modes:
            fig.add_trace(
                go.Bar(
                    name="Heat Pump — Space Heating",
                    x=dates,
                    y=df["heating_kwh"],
                    marker_color="#E07A5F",
                    hovertemplate="%{x}<br>Space Heating: %{y:.2f} kWh<extra></extra>",
                ),
                secondary_y=False,
            )
            fig.add_trace(
                go.Bar(
                    name="Heat Pump — Hot Water",
                    x=dates,
                    y=df["hot_water_kwh"],
                    marker_color="#F2A65A",
                    hovertemplate="%{x}<br>Hot Water: %{y:.2f} kWh<extra></extra>",
                ),
                secondary_y=False,
            )
            other_hp = df["cooling_kwh"] + df["other_kwh"]
            if other_hp.sum() > 0:
                fig.add_trace(
                    go.Bar(
                        name="Heat Pump — Cooling / Other",
                        x=dates,
                        y=other_hp,
                        marker_color="#81B29A",
                        hovertemplate="%{x}<br>Cooling/Other: %{y:.2f} kWh<extra></extra>",
                    ),
                    secondary_y=False,
                )
        else:
            fig.add_trace(
                go.Bar(
                    name="Heat Pump (MELCloud)",
                    x=dates,
                    y=df["heat_pump_kwh"],
                    marker_color="#E07A5F",
                    hovertemplate="%{x}<br>Heat Pump: %{y:.2f} kWh<extra></extra>",
                ),
                secondary_y=False,
            )

        fig.add_trace(
            go.Bar(
                name="Remaining Household",
                x=dates,
                y=df["remaining_household_kwh"],
                marker_color="#3D5A80",
                hovertemplate="%{x}<br>Remaining Household: %{y:.2f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )
        fig.add_trace(
            go.Scatter(
                name="Total House (Octopus)",
                x=dates,
                y=df["total_house_kwh"],
                mode="lines+markers",
                line=dict(color="#1D3557", width=2, dash="dot"),
                marker=dict(size=6),
                hovertemplate="%{x}<br>Total House: %{y:.2f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )
        fig.update_layout(barmode="stack")
    else:
        fig.add_trace(
            go.Bar(
                name="Total House (Octopus)",
                x=dates,
                y=df["total_house_kwh"],
                marker_color="#1D3557",
                hovertemplate="%{x}<br>Total House: %{y:.2f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )
        fig.add_trace(
            go.Bar(
                name="Heat Pump (MELCloud)",
                x=dates,
                y=df["heat_pump_kwh"],
                marker_color="#E07A5F",
                hovertemplate="%{x}<br>Heat Pump: %{y:.2f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )
        fig.add_trace(
            go.Bar(
                name="Remaining Household",
                x=dates,
                y=df["remaining_household_kwh"],
                marker_color="#3D5A80",
                hovertemplate="%{x}<br>Remaining Household: %{y:.2f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )
        fig.update_layout(barmode="group")

    if has_temp:
        fig.add_trace(
            go.Scatter(
                name="Outdoor Temp (°C)",
                x=dates,
                y=df["temp_mean_c"],
                mode="lines+markers",
                line=dict(color="#2A9D8F", width=2.5),
                marker=dict(size=6, symbol="diamond"),
                hovertemplate="%{x}<br>Mean Outdoor Temp: %{y:.1f} °C<extra></extra>",
            ),
            secondary_y=True,
        )
        fig.update_yaxes(title_text="Outdoor Temperature (°C)", secondary_y=True)

    fig.update_yaxes(title_text="Electricity Consumption (kWh)", secondary_y=False)
    fig.update_layout(
        xaxis_title="Date",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0,
        ),
        hovermode="x unified",
        margin=dict(l=20, r=20, t=40, b=20),
        height=450,
    )
    return fig


def build_cop_chart(df: pd.DataFrame) -> go.Figure:
    """Build a daily COP trend chart (overall, space heating, hot water)."""
    fig = go.Figure()
    dates = df["date"].astype(str)
    fig.add_trace(
        go.Scatter(
            name="Overall Daily COP",
            x=dates,
            y=df["daily_cop"],
            mode="lines+markers",
            line=dict(color="#2A9D8F", width=3),
            hovertemplate="%{x}<br>Overall COP: %{y:.2f}<extra></extra>",
        )
    )
    if df["heating_cop"].notna().any():
        fig.add_trace(
            go.Scatter(
                name="Space Heating COP",
                x=dates,
                y=df["heating_cop"],
                mode="lines+markers",
                line=dict(color="#E07A5F", width=2, dash="dash"),
                hovertemplate="%{x}<br>Heating COP: %{y:.2f}<extra></extra>",
            )
        )
    if df["hot_water_cop"].notna().any():
        fig.add_trace(
            go.Scatter(
                name="Hot Water COP",
                x=dates,
                y=df["hot_water_cop"],
                mode="lines+markers",
                line=dict(color="#F2A65A", width=2, dash="dot"),
                hovertemplate="%{x}<br>Hot Water COP: %{y:.2f}<extra></extra>",
            )
        )
    fig.update_layout(
        xaxis_title="Date",
        yaxis_title="COP (Heat Produced / Electricity Consumed)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        hovermode="x unified",
        margin=dict(l=20, r=20, t=35, b=20),
        height=340,
    )
    return fig


def build_cop_vs_temp_chart(df: pd.DataFrame) -> go.Figure:
    """Build a scatter plot of Daily COP vs. Mean Outdoor Temperature."""
    valid = df.dropna(subset=["daily_cop", "temp_mean_c"])
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            name="Daily COP vs Temp",
            x=valid["temp_mean_c"],
            y=valid["daily_cop"],
            mode="markers",
            text=valid["date"].astype(str),
            marker=dict(
                size=10,
                color=valid["heat_pump_kwh"],
                colorscale="YlOrRd",
                showscale=True,
                colorbar=dict(title="HP kWh"),
            ),
            hovertemplate=("%{text}<br>Temp: %{x:.1f} °C<br>COP: %{y:.2f}<extra></extra>"),
        )
    )
    fig.update_layout(
        xaxis_title="Mean Outdoor Temperature (°C)",
        yaxis_title="Daily COP",
        margin=dict(l=20, r=20, t=20, b=20),
        height=320,
    )
    return fig


def build_daily_cost_chart(df: pd.DataFrame) -> go.Figure:
    """Build a stacked daily cost chart (Heat Pump est. + Remaining + Standing Charge)."""
    fig = go.Figure()
    dates = df["date"].astype(str)
    fig.add_trace(
        go.Bar(
            name="Heat Pump Est. Cost (£)",
            x=dates,
            y=df["heat_pump_est_cost_gbp"],
            marker_color="#E07A5F",
            hovertemplate="%{x}<br>Heat Pump Est.: £%{y:.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Remaining Household Est. (£)",
            x=dates,
            y=df["remaining_est_cost_gbp"],
            marker_color="#3D5A80",
            hovertemplate="%{x}<br>Remaining Household: £%{y:.2f}<extra></extra>",
        )
    )
    if df["standing_charge_gbp"].notna().any() and df["standing_charge_gbp"].sum() > 0:
        fig.add_trace(
            go.Bar(
                name="Standing Charge (£)",
                x=dates,
                y=df["standing_charge_gbp"],
                marker_color="#ADB5BD",
                hovertemplate="%{x}<br>Standing Charge: £%{y:.2f}<extra></extra>",
            )
        )
    fig.update_layout(
        barmode="stack",
        xaxis_title="Date",
        yaxis_title="Daily Cost (£)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        hovermode="x unified",
        margin=dict(l=20, r=20, t=35, b=20),
        height=360,
    )
    return fig


def build_hp_share_chart(df: pd.DataFrame) -> go.Figure:
    """Build a daily Heat Pump % share trend chart."""
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            name="Heat Pump Share (%)",
            x=df["date"].astype(str),
            y=df["heat_pump_share_pct"],
            mode="lines+markers",
            fill="tozeroy",
            line=dict(color="#E07A5F", width=2.5),
            fillcolor="rgba(224, 122, 95, 0.18)",
            hovertemplate="%{x}<br>Heat Pump Share: %{y:.1f}%<extra></extra>",
        )
    )
    fig.update_layout(
        xaxis_title="Date",
        yaxis_title="Heat Pump Share (%)",
        yaxis=dict(range=[0, max(100, float(df["heat_pump_share_pct"].max() or 100))]),
        margin=dict(l=20, r=20, t=20, b=20),
        height=260,
    )
    return fig


def build_daily_tariff_band_cost_chart(band_df: pd.DataFrame) -> go.Figure:
    """Build a daily £ cost chart split by tariff tier with printed daily £ totals."""
    fig = go.Figure()
    dates = band_df["date"].astype(str)

    if band_df["off_peak_cost_gbp"].notna().any() and band_df["off_peak_cost_gbp"].sum() > 0:
        fig.add_trace(
            go.Bar(
                name="Off-Peak / Dip (£)",
                x=dates,
                y=band_df["off_peak_cost_gbp"],
                marker_color="#2A9D8F",
                hovertemplate="%{x}<br>Off-Peak: £%{y:.2f}<extra></extra>",
            )
        )
    if band_df["standard_cost_gbp"].notna().any() and band_df["standard_cost_gbp"].sum() > 0:
        fig.add_trace(
            go.Bar(
                name="Standard Rate (£)",
                x=dates,
                y=band_df["standard_cost_gbp"],
                marker_color="#3D5A80",
                hovertemplate="%{x}<br>Standard: £%{y:.2f}<extra></extra>",
            )
        )
    if band_df["peak_cost_gbp"].notna().any() and band_df["peak_cost_gbp"].sum() > 0:
        fig.add_trace(
            go.Bar(
                name="Peak Rate (£)",
                x=dates,
                y=band_df["peak_cost_gbp"],
                marker_color="#E63946",
                hovertemplate="%{x}<br>Peak: £%{y:.2f}<extra></extra>",
            )
        )
    if band_df["standing_charge_gbp"].notna().any() and band_df["standing_charge_gbp"].sum() > 0:
        fig.add_trace(
            go.Bar(
                name="Standing Charge (£)",
                x=dates,
                y=band_df["standing_charge_gbp"],
                marker_color="#ADB5BD",
                hovertemplate="%{x}<br>Standing Charge: £%{y:.2f}<extra></extra>",
            )
        )

    # Invisible scatter trace prints exact daily £ totals cleanly above each stacked bar.
    fig.add_trace(
        go.Scatter(
            name="Daily Total (£)",
            x=dates,
            y=band_df["total_cost_gbp"],
            mode="text",
            text=[f"£{val:.2f}" if pd.notna(val) else "" for val in band_df["total_cost_gbp"]],
            textposition="top center",
            textfont=dict(size=11, color="#1D3557"),
            showlegend=False,
            hovertemplate="%{x}<br><b>Daily Total: £%{y:.2f}</b><extra></extra>",
        )
    )

    max_total = float(band_df["total_cost_gbp"].max() or 1.0)
    fig.update_layout(
        barmode="stack",
        xaxis_title="Date",
        yaxis_title="Exact Daily Cost (£)",
        yaxis=dict(range=[0, max_total * 1.16]),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        hovermode="x unified",
        margin=dict(l=20, r=20, t=40, b=20),
        height=380,
    )
    return fig


def build_half_hourly_chart(
    hh_df: pd.DataFrame,
    *,
    metric: str = "kwh",
) -> go.Figure:
    """Build a half-hourly Octopus chart (Cost £ or Usage kWh) colored by tariff band."""
    has_rates = "unit_rate_p" in hh_df.columns and hh_df["unit_rate_p"].notna().any()
    has_cost = "cost_gbp" in hh_df.columns and hh_df["cost_gbp"].notna().any()
    show_cost = metric == "cost" and has_cost

    fig = make_subplots(specs=[[{"secondary_y": has_rates}]])

    band_colors = {
        "Off-Peak": "#2A9D8F",
        "Standard": "#3D5A80",
        "Peak": "#E63946",
        "Unknown": "#2A9D8F",
    }

    if "tariff_band" in hh_df.columns and has_rates:
        for band in ("Off-Peak", "Standard", "Peak"):
            subset = hh_df[hh_df["tariff_band"] == band]
            if subset.empty:
                continue
            y_vals = subset["cost_gbp"] if show_cost else subset["consumption_kwh"]
            custom = list(
                zip(
                    subset["consumption_kwh"].fillna(0.0),
                    subset["unit_rate_p"].fillna(0.0),
                    subset["cost_gbp"].fillna(0.0),
                    strict=False,
                )
            )
            hover = (
                "%{x|%Y-%m-%d %H:%M} (" + band + ")<br>"
                "Cost: £%{customdata[2]:.3f}<br>"
                "Usage: %{customdata[0]:.3f} kWh @ %{customdata[1]:.2f} p/kWh"
                "<extra></extra>"
            )
            fig.add_trace(
                go.Bar(
                    name=f"{band} ({'£' if show_cost else 'kWh'})",
                    x=subset["interval_start"],
                    y=y_vals,
                    marker_color=band_colors[band],
                    customdata=custom,
                    hovertemplate=hover,
                ),
                secondary_y=False,
            )
        fig.update_layout(barmode="overlay")
    else:
        fig.add_trace(
            go.Bar(
                name="Half-Hourly Usage (kWh)",
                x=hh_df["interval_start"],
                y=hh_df["consumption_kwh"],
                marker_color="#2A9D8F",
                hovertemplate="%{x|%Y-%m-%d %H:%M}<br>%{y:.3f} kWh<extra></extra>",
            ),
            secondary_y=False,
        )

    if has_rates:
        fig.add_trace(
            go.Scatter(
                name="Tariff Rate (p/kWh)",
                x=hh_df["interval_start"],
                y=hh_df["unit_rate_p"],
                mode="lines",
                line=dict(color="#F4A261", width=2, shape="hv"),
                hovertemplate="%{x|%Y-%m-%d %H:%M}<br>Rate: %{y:.2f} p/kWh<extra></extra>",
            ),
            secondary_y=True,
        )
        fig.update_yaxes(title_text="Unit Rate (p/kWh)", secondary_y=True)

    fig.update_yaxes(
        title_text="Half-Hourly Cost (£)" if show_cost else "Consumption per 30 min (kWh)",
        secondary_y=False,
    )
    fig.update_layout(
        xaxis_title="Timestamp",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        margin=dict(l=20, r=20, t=35, b=20),
        height=390,
    )
    return fig


def build_daily_profile_chart(hh_df: pd.DataFrame) -> go.Figure:
    """Build an average daily load profile by 30-minute time-of-day slot."""
    profile = (
        hh_df.groupby("time_slot", as_index=False)["consumption_kwh"]
        .mean()
        .sort_values("time_slot")
    )
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Average Half-Hourly Usage",
            x=profile["time_slot"],
            y=profile["consumption_kwh"],
            marker_color="#3D5A80",
            hovertemplate="Slot %{x}<br>Avg: %{y:.3f} kWh<extra></extra>",
        )
    )
    fig.update_layout(
        xaxis_title="Time of Day (30-min intervals)",
        yaxis_title="Average Consumption (kWh)",
        margin=dict(l=20, r=20, t=20, b=20),
        height=300,
    )
    return fig


def _encryption_status_label(app_settings: AppSettings) -> str:
    """Return a readable summary of the active credential encryption mode."""
    if app_settings.encryption_mode == "passphrase":
        return "AES-256-GCM + Scrypt Master Passphrase (zero key on disk)"
    if app_settings.encryption_mode == "auto":
        if app_settings.key_storage == "keyring":
            return f"AES-256-GCM (256-bit key in {_os_keyring_label()})"
        return "AES-256-GCM (256-bit key in owner-only .master.key)"
    return "Plaintext .env (save in Settings to encrypt with AES-256-GCM)"


def render_unlock_prompt(app_settings: AppSettings) -> None:
    """Render an unlock screen for passphrase-encrypted credentials."""
    st.subheader("🔐 Unlock Encrypted Credentials")
    st.info(
        "Your credentials are encrypted locally with **AES-256-GCM + Scrypt**. "
        "Enter your master passphrase to unlock them in memory for this session."
    )
    if app_settings.encryption_error:
        st.error(app_settings.encryption_error)

    with st.form("unlock_vault_form"):
        entered = (
            st.text_input(
                "Master Passphrase",
                value="",
                type="password",
                placeholder="Enter your master passphrase",
            )
            or ""
        )
        unlock_clicked = st.form_submit_button(
            "🔓 Unlock Credentials", type="primary", use_container_width=True
        )

    if unlock_clicked:
        if not entered:
            st.warning("Please enter your master passphrase.")
        else:
            st.session_state["vault_passphrase"] = entered
            st.rerun()

    st.caption(
        "You can also switch to **Demo Mode** or manage/reset credentials in **⚙️ Settings**."
    )


def render_settings_page(app_settings: AppSettings) -> None:
    """Render the GUI Settings page for encrypted credentials, tariff, and weather."""
    st.subheader("⚙️ Settings & Encrypted Credentials")
    target_env = _writable_env_path()
    active_env = _default_env_path()
    keyring_ready = is_keyring_available()

    st.caption(
        f"Credentials are encrypted locally with **AES-256-GCM** before being written "
        f"to `{target_env}` (mode `0600` on Linux/macOS) and are sent only to "
        "Octopus Energy and MELCloud."
    )
    st.caption(f"🔒 Active protection: **{_encryption_status_label(app_settings)}**")

    if app_settings.credentials_locked:
        render_unlock_prompt(app_settings)
        with st.expander("Forgot Passphrase? Reset Saved Credentials", expanded=False):
            st.warning(
                f"Clears encrypted credentials from `{target_env}` so you can "
                "re-enter them with a new passphrase or automatic key."
            )
            if st.button("🗑️ Reset Encrypted Credentials", type="secondary"):
                clear_env_credentials(target_env, update_process_env=True)
                st.session_state.pop("vault_passphrase", None)
                cached_fetch_octopus.clear()
                cached_fetch_melcloud.clear()
                st.rerun()
        return

    if active_env is not None and active_env != target_env:
        st.info(
            f"Currently reading read-only config from `{active_env}`. "
            f"Saving here writes user overrides to `{target_env}`."
        )

    status_col1, status_col2, status_col3 = st.columns(3)
    with status_col1:
        if app_settings.octopus is not None:
            st.success("Octopus Energy: Configured")
        else:
            st.warning("Octopus Energy: Not configured")
    with status_col2:
        if app_settings.melcloud is not None:
            st.success("MELCloud: Configured")
        else:
            st.warning("MELCloud: Not configured")
    with status_col3:
        if app_settings.weather is not None:
            st.success(f"Weather: {app_settings.weather.location_name}")
        else:
            st.info("Weather: Optional (not set)")

    existing_oct = app_settings.octopus
    existing_mel = app_settings.melcloud
    existing_wx = app_settings.weather

    # Optional quick coordinate lookup helper outside the main form
    with st.expander("🔍 Look up Weather Coordinates by Town / Postcode (Open-Meteo)"):
        geo_col1, geo_col2 = st.columns([3, 1])
        with geo_col1:
            geo_query = (
                st.text_input(
                    "Town, city, or UK postcode prefix",
                    value=existing_wx.location_name if existing_wx else "",
                    placeholder="e.g. Oxford, Bristol, Edinburgh",
                    key="geo_lookup_query",
                )
                or ""
            )
        with geo_col2:
            st.write("")
            st.write("")
            if st.button("Lookup", use_container_width=True):
                try:
                    loc = geocode_location(geo_query)
                    st.session_state["pending_weather_loc"] = (
                        f"{loc.name}, {loc.country}" if loc.country else loc.name
                    )
                    st.session_state["pending_weather_lat"] = f"{loc.latitude:.4f}"
                    st.session_state["pending_weather_lon"] = f"{loc.longitude:.4f}"
                    st.success(
                        f"Found {loc.name} ({loc.latitude:.4f}, {loc.longitude:.4f}). "
                        "Values pre-filled below — click Save Settings."
                    )
                except (ValueError, WeatherAPIError) as exc:
                    st.error(str(exc))

    default_wx_name = str(
        st.session_state.get(
            "pending_weather_loc", existing_wx.location_name if existing_wx else ""
        )
    )
    default_wx_lat = str(
        st.session_state.get(
            "pending_weather_lat",
            f"{existing_wx.latitude:.4f}" if existing_wx else "",
        )
    )
    default_wx_lon = str(
        st.session_state.get(
            "pending_weather_lon",
            f"{existing_wx.longitude:.4f}" if existing_wx else "",
        )
    )

    with st.form("credentials_settings_form"):
        st.markdown("#### Octopus Energy REST API")
        oct_api_key = (
            st.text_input(
                "Octopus API Key (`OCTOPUS_API_KEY`)",
                value="",
                type="password",
                placeholder=(
                    "Encrypted & saved — leave blank to keep current key"
                    if existing_oct is not None
                    else "sk_live_..."
                ),
            )
            or ""
        )
        oct_col1, oct_col2 = st.columns(2)
        with oct_col1:
            oct_mpan = (
                st.text_input(
                    "Electricity MPAN (`OCTOPUS_MPAN`)",
                    value=existing_oct.mpan if existing_oct is not None else "",
                    placeholder="13-digit MPAN",
                )
                or ""
            )
        with oct_col2:
            oct_serial = (
                st.text_input(
                    "Meter Serial Number (`OCTOPUS_SERIAL`)",
                    value=existing_oct.serial if existing_oct is not None else "",
                    placeholder="e.g. 12A3456789",
                )
                or ""
            )

        st.markdown("##### Optional Tariff & Cost Settings (£/day)")
        t_col1, t_col2 = st.columns(2)
        with t_col1:
            oct_account = (
                st.text_input(
                    "Octopus Account Number (`OCTOPUS_ACCOUNT_NUMBER`)",
                    value=(existing_oct.account_number or "" if existing_oct is not None else ""),
                    placeholder="e.g. A-1234ABCD (auto-detects Cosy/Agile/Flexible)",
                )
                or ""
            )
            flat_rate = (
                st.text_input(
                    "Fallback Flat Unit Rate p/kWh (`OCTOPUS_UNIT_RATE_P`)",
                    value=(
                        str(existing_oct.flat_unit_rate_p)
                        if (existing_oct and existing_oct.flat_unit_rate_p is not None)
                        else ""
                    ),
                    placeholder="Optional, e.g. 24.5",
                )
                or ""
            )
        with t_col2:
            oct_tariff = (
                st.text_input(
                    "Tariff Code Override (`OCTOPUS_TARIFF_CODE`)",
                    value=(existing_oct.tariff_code or "" if existing_oct is not None else ""),
                    placeholder="Optional, e.g. E-1R-COSY-22-12-08-C",
                )
                or ""
            )
            standing_chg = (
                st.text_input(
                    "Standing Charge p/day (`OCTOPUS_STANDING_CHARGE_P`)",
                    value=(
                        str(existing_oct.standing_charge_p)
                        if (existing_oct and existing_oct.standing_charge_p is not None)
                        else ""
                    ),
                    placeholder="Optional, e.g. 60.0",
                )
                or ""
            )

        st.divider()
        st.markdown("#### Mitsubishi Electric MELCloud")
        mel_col1, mel_col2 = st.columns(2)
        with mel_col1:
            mel_email = (
                st.text_input(
                    "MELCloud Email (`MELCLOUD_EMAIL`)",
                    value=existing_mel.email if existing_mel is not None else "",
                    placeholder="you@example.com",
                )
                or ""
            )
        with mel_col2:
            mel_password = (
                st.text_input(
                    "MELCloud Password (`MELCLOUD_PASSWORD`)",
                    value="",
                    type="password",
                    placeholder=(
                        "Encrypted & saved — leave blank to keep current password"
                        if existing_mel is not None
                        else "Your MELCloud password"
                    ),
                )
                or ""
            )

        st.divider()
        st.markdown("#### Outdoor Weather & Regional Settings")
        w_col1, w_col2, w_col3 = st.columns(3)
        with w_col1:
            wx_loc_input = (
                st.text_input(
                    "Location Label (`WEATHER_LOCATION`)",
                    value=default_wx_name,
                    placeholder="e.g. Oxford, UK",
                )
                or ""
            )
        with w_col2:
            wx_lat_input = (
                st.text_input(
                    "Latitude (`WEATHER_LATITUDE`)",
                    value=default_wx_lat,
                    placeholder="e.g. 51.7520",
                )
                or ""
            )
        with w_col3:
            wx_lon_input = (
                st.text_input(
                    "Longitude (`WEATHER_LONGITUDE`)",
                    value=default_wx_lon,
                    placeholder="e.g. -1.2577",
                )
                or ""
            )

        tz_input = (
            st.text_input(
                "Local Timezone (`LOCAL_TIMEZONE`)",
                value=app_settings.timezone_name,
                help="IANA timezone used to group half-hourly Octopus readings into days.",
            )
            or ""
        )

        st.caption(
            f"🔒 Automatic **AES-256-GCM** encryption is always active "
            f"(256-bit key managed via "
            f"{_os_keyring_label() if keyring_ready else 'owner-only .master.key'})."
        )

        with st.expander("Optional: Protect with a Master Passphrase (Zero Key on Disk)"):
            use_passphrase_mode = st.checkbox(
                "Require a Master Passphrase on launch (AES-256-GCM + Scrypt)",
                value=app_settings.encryption_mode == "passphrase",
            )
            p_col1, p_col2 = st.columns(2)
            with p_col1:
                new_passphrase = (
                    st.text_input(
                        "Master Passphrase",
                        value="",
                        type="password",
                        placeholder=(
                            "Leave blank to keep current session passphrase"
                            if app_settings.encryption_mode == "passphrase"
                            else "At least 8 characters"
                        ),
                    )
                    or ""
                )
            with p_col2:
                confirm_passphrase = (
                    st.text_input(
                        "Confirm Master Passphrase",
                        value="",
                        type="password",
                        placeholder="Re-enter passphrase",
                    )
                    or ""
                )

        save_submitted = st.form_submit_button(
            "💾 Save Settings", type="primary", use_container_width=True
        )

    if save_submitted:
        tz_clean = tz_input.strip() or "Europe/London"
        try:
            ZoneInfo(tz_clean)
        except ZoneInfoNotFoundError:
            st.error(
                f"Invalid timezone `{tz_clean}`. Use an IANA timezone such as "
                "`Europe/London` or `UTC`."
            )
            return

        for label, raw in [
            ("Flat Unit Rate", flat_rate),
            ("Standing Charge", standing_chg),
            ("Weather Latitude", wx_lat_input),
            ("Weather Longitude", wx_lon_input),
        ]:
            if raw.strip():
                try:
                    float(raw.strip())
                except ValueError:
                    st.error(f"{label} must be a valid number (got `{raw}`).")
                    return

        effective_passphrase: str | None = None
        if use_passphrase_mode:
            if new_passphrase:
                if len(new_passphrase) < 8:
                    st.error("Master passphrase must be at least 8 characters long.")
                    return
                if new_passphrase != confirm_passphrase:
                    st.error("Master passphrases do not match.")
                    return
                effective_passphrase = new_passphrase
            else:
                session_pw = str(st.session_state.get("vault_passphrase") or "")
                if not session_pw:
                    st.error("Please enter and confirm a master passphrase.")
                    return
                effective_passphrase = session_pw

        resolved_oct_key = oct_api_key.strip() or (
            existing_oct.api_key if existing_oct is not None else ""
        )
        resolved_mel_pw = mel_password.strip() or (
            existing_mel.password if existing_mel is not None else ""
        )

        updates: dict[str, str] = {
            "LOCAL_TIMEZONE": tz_clean,
            "OCTOPUS_ACCOUNT_NUMBER": oct_account.strip(),
            "OCTOPUS_TARIFF_CODE": oct_tariff.strip(),
            "OCTOPUS_UNIT_RATE_P": flat_rate.strip(),
            "OCTOPUS_STANDING_CHARGE_P": standing_chg.strip(),
            "WEATHER_LOCATION": wx_loc_input.strip(),
            "WEATHER_LATITUDE": wx_lat_input.strip(),
            "WEATHER_LONGITUDE": wx_lon_input.strip(),
        }
        if resolved_oct_key:
            updates["OCTOPUS_API_KEY"] = resolved_oct_key
        if oct_mpan.strip():
            updates["OCTOPUS_MPAN"] = oct_mpan.strip()
        if oct_serial.strip():
            updates["OCTOPUS_SERIAL"] = oct_serial.strip()
        if mel_email.strip():
            updates["MELCLOUD_EMAIL"] = mel_email.strip()
        if resolved_mel_pw:
            updates["MELCLOUD_PASSWORD"] = resolved_mel_pw

        try:
            saved_path = save_env_settings(
                target_env,
                updates,
                update_process_env=True,
                encrypt=True,
                passphrase=effective_passphrase,
            )
        except OSError as exc:
            st.error(f"Could not save settings to `{target_env}`: {exc}")
            return

        if effective_passphrase is not None:
            st.session_state["vault_passphrase"] = effective_passphrase
        else:
            st.session_state.pop("vault_passphrase", None)

        for k in ("pending_weather_loc", "pending_weather_lat", "pending_weather_lon"):
            st.session_state.pop(k, None)

        cached_fetch_octopus.clear()
        cached_fetch_melcloud.clear()
        cached_fetch_weather.clear()

        updated_settings = load_settings(
            env_file=saved_path,
            override_dotenv=True,
            passphrase=effective_passphrase,
        )
        if updated_settings.is_live_ready:
            st.session_state["demo_mode_toggle"] = False
            st.session_state["settings_saved_notice"] = (
                f"Encrypted & saved all credentials to `{saved_path}` "
                f"({_encryption_status_label(updated_settings)})."
            )
        else:
            missing_str = ", ".join(updated_settings.missing_env_vars)
            st.session_state["settings_saved_notice"] = (
                f"Encrypted & saved partial settings to `{saved_path}`. "
                f"Still missing: {missing_str}."
            )
        st.rerun()

    if "settings_saved_notice" in st.session_state:
        st.success(st.session_state.pop("settings_saved_notice"))

    st.divider()
    action_col1, action_col2 = st.columns(2)
    with action_col1:
        if st.button("← Back to Dashboard", use_container_width=True):
            st.session_state["pending_nav_view"] = "📊 Dashboard"
            st.rerun()
    with action_col2:
        test_clicked = st.button(
            "🔌 Test Connections",
            use_container_width=True,
            disabled=not app_settings.is_live_ready,
            help=(
                "Runs a minimal 2-day check against Octopus Energy and MELCloud. "
                "Avoid clicking repeatedly to respect MELCloud rate limits."
            ),
        )

    if test_clicked and app_settings.is_live_ready:
        assert app_settings.octopus is not None and app_settings.melcloud is not None
        test_end = date.today() - timedelta(days=1)
        test_start = test_end - timedelta(days=1)
        with st.spinner("Testing Octopus Energy & MELCloud connections..."):
            try:
                hh = fetch_half_hourly_consumption(app_settings.octopus, test_start, test_end)
                st.success(
                    f"Octopus Energy connected — retrieved {len(hh)} half-hourly "
                    f"interval(s) for {test_start} → {test_end}."
                )
            except OctopusAPIError as exc:
                st.error(f"Octopus Energy check failed: {exc}")

            try:
                mel = fetch_atw_energy_consumption(app_settings.melcloud, test_start, test_end)
                dev_names = ", ".join(d["name"] for d in mel.get("devices", []))
                st.success(f"MELCloud connected — found Air-to-Water heat pump(s): {dev_names}.")
            except MelCloudAPIError as exc:
                st.error(f"MELCloud check failed: {exc}")

    with st.expander("Danger Zone — Clear Saved Credentials", expanded=False):
        st.warning(
            f"Removes saved Octopus & MELCloud credentials from `{target_env}` "
            "(and OS Keyring if used) and clears cached data."
        )
        if st.button("🗑️ Clear Saved Credentials", type="secondary"):
            clear_env_credentials(target_env, update_process_env=True)
            cached_fetch_octopus.clear()
            cached_fetch_melcloud.clear()
            cached_fetch_weather.clear()
            st.session_state["demo_mode_toggle"] = True
            st.session_state["settings_saved_notice"] = (
                f"Cleared saved credentials from `{target_env}`."
            )
            st.rerun()


def main(settings: AppSettings | None = None) -> None:
    """Run the Streamlit Home Energy & Heat Pump Dashboard."""
    st.set_page_config(
        page_title="Home Energy & Heat Pump Dashboard",
        page_icon="⚡",
        layout="wide",
    )

    st.title("⚡ Home Energy & Heat Pump Dashboard")
    st.caption(
        f"v{__version__} · On-demand electricity, COP/SCOP, cost & weather dashboard "
        "for Octopus Energy + MELCloud Air-to-Water heat pumps."
    )

    session_passphrase = st.session_state.get("vault_passphrase")
    app_settings = settings or load_settings(
        env_file=_default_env_path(),
        passphrase=str(session_passphrase) if session_passphrase else None,
    )
    has_live_creds = app_settings.is_live_ready
    tz_name = app_settings.timezone_name

    today = date.today()
    default_end = today - timedelta(days=1)
    default_start = default_end - timedelta(days=DEFAULT_VIEW_DAYS - 1)

    if "fetch_window" not in st.session_state:
        st.session_state["fetch_window"] = (
            today - timedelta(days=DEFAULT_PREFETCH_DAYS - 1),
            today,
        )
    if "last_valid_range" not in st.session_state:
        st.session_state["last_valid_range"] = (default_start, default_end)
    if "last_manual_refresh_ts" not in st.session_state:
        st.session_state["last_manual_refresh_ts"] = 0.0
    if "force_next_refresh" not in st.session_state:
        st.session_state["force_next_refresh"] = False
    if "nav_view" not in st.session_state:
        st.session_state["nav_view"] = "📊 Dashboard"
    if "pending_nav_view" in st.session_state:
        st.session_state["nav_view"] = st.session_state.pop("pending_nav_view")
    if "demo_mode_toggle" not in st.session_state:
        st.session_state["demo_mode_toggle"] = not has_live_creds

    with st.sidebar:
        nav_view = st.radio(
            "Navigation",
            options=["📊 Dashboard", "⚙️ Settings"],
            key="nav_view",
            label_visibility="collapsed",
        )
        st.divider()

    if nav_view == "⚙️ Settings":
        render_settings_page(app_settings)
        return

    with st.sidebar:
        st.header("Controls")

        demo_mode = st.toggle(
            "Demo Mode (sample data)",
            key="demo_mode_toggle",
            help=(
                "Preview the dashboard using synthetic UK household, Ecodan COP, "
                "Octopus Cosy tariff, and outdoor weather data."
            ),
        )

        if not has_live_creds and not demo_mode:
            st.error("Missing credentials — open ⚙️ Settings")

        st.subheader("Date Range")
        preset_col1, preset_col2, preset_col3 = st.columns(3)
        if preset_col1.button("7d", use_container_width=True, help="Last 7 complete days"):
            st.session_state["last_valid_range"] = (
                today - timedelta(days=7),
                today - timedelta(days=1),
            )
            st.session_state["date_picker"] = st.session_state["last_valid_range"]
        if preset_col2.button("14d", use_container_width=True, help="Last 14 complete days"):
            st.session_state["last_valid_range"] = (
                today - timedelta(days=14),
                today - timedelta(days=1),
            )
            st.session_state["date_picker"] = st.session_state["last_valid_range"]
        if preset_col3.button("28d", use_container_width=True, help="Last 28 days incl. today"):
            st.session_state["last_valid_range"] = (
                today - timedelta(days=27),
                today,
            )
            st.session_state["date_picker"] = st.session_state["last_valid_range"]

        if "date_picker" not in st.session_state:
            st.session_state["date_picker"] = st.session_state["last_valid_range"]

        date_selection = st.date_input(
            "Select start and end dates",
            key="date_picker",
            max_value=today,
            help=(
                "Historical days are stored in a local SQLite cache; adjusting dates "
                "within cached history makes zero MELCloud or Octopus API requests."
            ),
        )

        if isinstance(date_selection, tuple) and len(date_selection) == 2:
            selected_start, selected_end = date_selection
            if selected_start <= selected_end:
                st.session_state["last_valid_range"] = (selected_start, selected_end)
            else:
                st.warning("Start date must be on or before end date.")
                selected_start, selected_end = st.session_state["last_valid_range"]
        else:
            st.info("Pick an end date to complete your range.")
            selected_start, selected_end = st.session_state["last_valid_range"]

        st.divider()
        st.subheader("Chart Options")
        chart_mode = st.radio(
            "Daily chart style",
            options=["Stacked Breakdown", "Side-by-Side Comparison"],
            index=0,
        )
        split_hp_modes = st.checkbox(
            "Split Heat Pump (Heating vs Hot Water)",
            value=True,
            disabled=(chart_mode != "Stacked Breakdown"),
        )
        show_temp_overlay = st.checkbox(
            "Overlay Outdoor Temp (°C)",
            value=True,
        )

        st.divider()
        st.subheader("Data Refresh & Server")
        refresh_clicked = st.button(
            "🔄 Refresh Data",
            use_container_width=True,
            type="primary",
            disabled=demo_mode,
        )
        if refresh_clicked and not demo_mode:
            elapsed = time.monotonic() - st.session_state["last_manual_refresh_ts"]
            if elapsed < MELCLOUD_REFRESH_COOLDOWN_SECONDS:
                wait_left = int(MELCLOUD_REFRESH_COOLDOWN_SECONDS - elapsed) + 1
                st.warning(
                    f"Rate-limit guard: please wait {wait_left}s before refreshing MELCloud again."
                )
            else:
                cached_fetch_octopus.clear()
                cached_fetch_melcloud.clear()
                cached_fetch_weather.clear()
                st.session_state["force_next_refresh"] = True
                st.session_state["last_manual_refresh_ts"] = time.monotonic()
                st.rerun()

        if app_settings.encryption_mode == "passphrase" and not app_settings.credentials_locked:
            if st.button("🔒 Lock Credentials", use_container_width=True):
                st.session_state.pop("vault_passphrase", None)
                st.rerun()

        if st.button(
            "⏻ Stop Dashboard",
            use_container_width=True,
            help="Cleanly shut down the local background Streamlit server.",
        ):
            st.info("Dashboard server is stopping — you may close this browser tab.")
            _schedule_server_shutdown()
            st.stop()

        st.caption(
            "Completed past days are persisted in local SQLite so reopening "
            "the app only fetches new days."
        )

    if not demo_mode and app_settings.credentials_locked:
        render_unlock_prompt(app_settings)
        st.stop()

    if not demo_mode and not has_live_creds:
        st.warning(
            "Live mode requires all 5 credentials. Configure them directly in "
            "**⚙️ Settings**, or toggle **Demo Mode** in the sidebar to preview."
        )
        if st.button("⚙️ Open Settings", type="primary"):
            st.session_state["pending_nav_view"] = "⚙️ Settings"
            st.rerun()
        st.markdown("**Missing environment variables:**")
        for var in app_settings.missing_env_vars:
            st.markdown(f"- `{var}`")
        st.stop()

    win_start, win_end = st.session_state["fetch_window"]
    if selected_start < win_start or selected_end > win_end:
        win_start = min(win_start, selected_start)
        win_end = max(win_end, selected_end)
        st.session_state["fetch_window"] = (win_start, win_end)

    force_refresh = bool(st.session_state.pop("force_next_refresh", False))

    devices_meta: list[dict[str, Any]] = []
    selected_device_id: int | None = None
    octopus_fetched_at: str | None = None
    melcloud_fetched_at: str | None = None
    melcloud_requests = 0
    octopus_calls = 0
    tariff_label: str | None = None
    tariff_error: str | None = None
    standing_charge_p: float | None = None
    weather_daily_all: list[dict[str, Any]] = []

    if demo_mode:
        st.info(
            "Showing **Demo Mode** synthetic data (with Ecodan COP, Octopus Cosy "
            "pricing & outdoor weather). Open **⚙️ Settings** to connect your accounts."
        )
        hh_all, oct_daily_all, mel_daily_all, weather_daily_all = generate_demo_data(
            win_start, win_end, timezone_name=tz_name
        )
        devices_meta = [
            {"device_id": 100001, "building_id": 1, "name": "Demo Ecodan ATW Heat Pump"}
        ]
        tariff_label = "Demo Octopus Cosy (Time-of-Use)"
        standing_charge_p = 60.0
        now_iso = datetime.now(UTC).isoformat()
        octopus_fetched_at = now_iso
        melcloud_fetched_at = now_iso
    else:
        assert app_settings.octopus is not None and app_settings.melcloud is not None
        with st.spinner(
            f"Loading energy data ({win_start.isoformat()} to {win_end.isoformat()})..."
        ):
            try:
                oct_payload = cached_fetch_octopus(
                    app_settings.octopus,
                    win_start,
                    win_end,
                    force_refresh=force_refresh,
                )
            except OctopusAPIError as exc:
                st.error(f"Octopus Energy error: {exc}")
                st.stop()

            try:
                mel_payload = cached_fetch_melcloud(
                    app_settings.melcloud,
                    win_start,
                    win_end,
                    device_id=None,
                    force_refresh=force_refresh,
                )
            except MelCloudAPIError as exc:
                st.error(f"MELCloud error: {exc}")
                st.stop()

            if app_settings.weather is not None:
                weather_daily_all = cached_fetch_weather(
                    app_settings.weather,
                    win_start,
                    win_end,
                    tz_name,
                    force_refresh=force_refresh,
                )

        devices_meta = mel_payload.get("devices", [])
        if len(devices_meta) > 1:
            with st.sidebar:
                device_options = {"All ATW Heat Pumps (Combined)": None} | {
                    f"{d['name']} (ID {d['device_id']})": d["device_id"] for d in devices_meta
                }
                chosen_label = st.selectbox(
                    "MELCloud Heat Pump",
                    options=list(device_options.keys()),
                )
                selected_device_id = device_options[chosen_label]

            if selected_device_id is not None:
                with st.spinner("Loading selected heat pump report..."):
                    try:
                        mel_payload = cached_fetch_melcloud(
                            app_settings.melcloud,
                            win_start,
                            win_end,
                            device_id=selected_device_id,
                            force_refresh=force_refresh,
                        )
                    except MelCloudAPIError as exc:
                        st.error(f"MELCloud error: {exc}")
                        st.stop()

        hh_all = oct_payload["half_hourly"]
        oct_daily_all = oct_payload["daily"]
        mel_daily_all = mel_payload["daily"]
        tariff_label = oct_payload.get("tariff_label")
        tariff_error = oct_payload.get("tariff_error")
        standing_charge_p = oct_payload.get("standing_charge_p")
        octopus_calls = int(oct_payload.get("api_calls_made", 0))
        octopus_fetched_at = oct_payload.get("fetched_at_utc")
        melcloud_fetched_at = mel_payload.get("fetched_at_utc")
        melcloud_requests = int(mel_payload.get("report_requests_made", 0))

    hh_filtered = classify_half_hourly_bands(
        [row for row in hh_all if selected_start <= row["date"] <= selected_end]
    )
    band_daily = summarize_daily_tariff_bands(hh_filtered, standing_charge_p=standing_charge_p)
    band_df = pd.DataFrame(band_daily)
    oct_daily_filtered = [
        row for row in oct_daily_all if selected_start <= row["date"] <= selected_end
    ]
    mel_daily_filtered = [
        row for row in mel_daily_all if selected_start <= row["date"] <= selected_end
    ]
    weather_filtered = [
        row for row in weather_daily_all if selected_start <= row["date"] <= selected_end
    ]

    combined_daily = combine_daily_consumption(
        oct_daily_filtered,
        mel_daily_filtered,
        selected_start,
        selected_end,
        weather_daily=weather_filtered,
    )
    summary = summarize_consumption(combined_daily)

    daily_df = pd.DataFrame(combined_daily)
    hh_df = pd.DataFrame(hh_filtered)

    # --- Primary KPI Row ---
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric(
        label="Total House Electricity",
        value=f"{summary['total_house_kwh']:,.2f} kWh",
        delta=(
            f"£{summary['total_cost_gbp']:,.2f} · {summary['avg_unit_rate_p']:.1f}p/kWh"
            if summary["total_cost_gbp"] is not None
            else f"Avg {summary['avg_daily_house_kwh']:.2f} kWh/day"
        ),
        delta_color="off",
    )
    col2.metric(
        label="Heat Pump (MELCloud)",
        value=f"{summary['heat_pump_kwh']:,.2f} kWh",
        delta=(f"Heat {summary['heating_kwh']:.1f} · DHW {summary['hot_water_kwh']:.1f} kWh"),
        delta_color="off",
    )
    col3.metric(
        label="Remaining Household",
        value=f"{summary['remaining_household_kwh']:,.2f} kWh",
        delta=f"Avg {summary['avg_daily_remaining_kwh']:.2f} kWh/day",
        delta_color="off",
    )
    col4.metric(
        label="Heat Pump Share",
        value=f"{summary['heat_pump_share_pct']:.1f}%",
        delta=f"Across {summary['days']} day(s)",
        delta_color="off",
    )
    col5.metric(
        label="Heat Pump SCOP",
        value=f"{summary['scop']:.2f}" if summary["scop"] is not None else "—",
        delta=(
            f"Produced {summary['heat_produced_kwh']:,.1f} kWh"
            if summary["heat_produced_kwh"] > 0
            else (
                f"Avg {summary['avg_temp_c']:.1f} °C"
                if summary["avg_temp_c"] is not None
                else "No production data"
            )
        ),
        delta_color="off",
    )

    notes: list[str] = []
    if summary["partial_octopus_days"] > 0:
        notes.append(
            f"{summary['partial_octopus_days']} day(s) have incomplete Octopus "
            "half-hourly smart meter readings (<46 intervals, often today or yesterday)."
        )
    if summary["days_exceeding_total"] > 0:
        notes.append(
            f"On {summary['days_exceeding_total']} day(s), MELCloud's reported heat "
            "pump kWh slightly exceeded the Octopus smart meter total; remaining "
            "household kWh is clamped to 0 kWh in the stacked chart."
        )
    if notes:
        st.caption("ℹ️ " + " ".join(notes))

    tab_daily, tab_cop, tab_cost, tab_hh, tab_diag = st.tabs(
        [
            "📊 Daily Comparison",
            "🔥 Heat Pump COP & Weather",
            "💷 Tariff & Cost",
            "⏱️ Half-Hourly (Octopus)",
            "🔧 Cache & Diagnostics",
        ]
    )

    with tab_daily:
        st.subheader(
            f"Daily Electricity Comparison "
            f"({selected_start.isoformat()} → {selected_end.isoformat()})"
        )
        if daily_df.empty:
            st.info("No data available for the selected date range.")
        else:
            st.plotly_chart(
                build_daily_comparison_chart(
                    daily_df, chart_mode, split_hp_modes, show_temp_overlay
                ),
                use_container_width=True,
            )

            with st.expander("Heat Pump Share Trend (%)", expanded=False):
                st.plotly_chart(
                    build_hp_share_chart(daily_df),
                    use_container_width=True,
                )

            st.subheader("Daily Breakdown Table")
            display_cols = [
                "date",
                "total_house_kwh",
                "heat_pump_kwh",
                "heating_kwh",
                "hot_water_kwh",
                "remaining_household_kwh",
                "heat_pump_share_pct",
                "daily_cop",
                "total_cost_gbp",
                "heat_pump_est_cost_gbp",
                "temp_mean_c",
                "octopus_intervals",
            ]
            display_df = daily_df[display_cols].rename(
                columns={
                    "date": "Date",
                    "total_house_kwh": "Total House (kWh)",
                    "heat_pump_kwh": "Heat Pump (kWh)",
                    "heating_kwh": "Space Heating (kWh)",
                    "hot_water_kwh": "Hot Water (kWh)",
                    "remaining_household_kwh": "Remaining Household (kWh)",
                    "heat_pump_share_pct": "HP Share (%)",
                    "daily_cop": "Daily COP",
                    "total_cost_gbp": "Total Cost (£)",
                    "heat_pump_est_cost_gbp": "HP Est. Cost (£)",
                    "temp_mean_c": "Outdoor Temp (°C)",
                    "octopus_intervals": "Octopus Slots",
                }
            )
            st.dataframe(display_df, use_container_width=True, hide_index=True)

            csv_bytes = display_df.to_csv(index=False).encode("utf-8")
            st.download_button(
                label="⬇️ Download Daily CSV",
                data=csv_bytes,
                file_name=f"energy_consumption_{selected_start}_{selected_end}.csv",
                mime="text/csv",
            )

    with tab_cop:
        st.subheader("Heat Pump Efficiency (COP / SCOP) & Outdoor Weather")
        if daily_df.empty or summary["heat_produced_kwh"] <= 0:
            st.info(
                "No thermal production data (`ProducedHeating` / `ProducedHotWater`) "
                "was returned by MELCloud for this range. Some heat pump firmware "
                "models only report electrical consumption."
            )
        else:
            c1, c2, c3, c4 = st.columns(4)
            c1.metric(
                "Overall SCOP",
                f"{summary['scop']:.2f}" if summary["scop"] is not None else "—",
            )
            c2.metric(
                "Space Heating SCOP",
                (f"{summary['heating_scop']:.2f}" if summary["heating_scop"] is not None else "—"),
            )
            c3.metric(
                "Hot Water SCOP",
                (
                    f"{summary['hot_water_scop']:.2f}"
                    if summary["hot_water_scop"] is not None
                    else "—"
                ),
            )
            c4.metric(
                "Total Heat Produced",
                f"{summary['heat_produced_kwh']:,.1f} kWh",
                delta=(
                    f"Avg Outdoor {summary['avg_temp_c']:.1f} °C"
                    if summary["avg_temp_c"] is not None
                    else None
                ),
                delta_color="off",
            )

            st.plotly_chart(build_cop_chart(daily_df), use_container_width=True)

            if daily_df["temp_mean_c"].notna().any():
                st.subheader("Daily COP vs. Outdoor Temperature")
                st.plotly_chart(build_cop_vs_temp_chart(daily_df), use_container_width=True)
            else:
                st.info(
                    "Set your location in **⚙️ Settings** to overlay Open-Meteo "
                    "outdoor temperatures and plot COP vs. Outdoor Temperature."
                )

    with tab_cost:
        st.subheader("Electricity Tariff & Cost Breakdown")
        if tariff_error:
            st.warning(f"Tariff lookup issue: {tariff_error}")
        if summary["total_cost_gbp"] is None:
            st.info(
                "Add your **Octopus Account Number** (auto-detects Cosy/Agile/Flexible "
                "rates), a **Tariff Code**, or a **Fallback Flat Unit Rate** in "
                "**⚙️ Settings** to enable £/day cost calculations."
            )
            if st.button("⚙️ Configure Tariff in Settings", key="open_tariff_settings"):
                st.session_state["pending_nav_view"] = "⚙️ Settings"
                st.rerun()
        else:
            st.caption(f"Active tariff source: `{tariff_label or 'Configured rate'}`")
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Total Cost (incl. standing)", f"£{summary['total_cost_gbp']:,.2f}")
            k2.metric("Usage Cost", f"£{summary['usage_cost_gbp']:,.2f}")
            k3.metric(
                "Heat Pump Est. Cost",
                f"£{summary['heat_pump_est_cost_gbp']:,.2f}",
            )
            k4.metric(
                "Effective Avg Rate",
                (
                    f"{summary['avg_unit_rate_p']:.2f} p/kWh"
                    if summary["avg_unit_rate_p"] is not None
                    else "—"
                ),
            )
            st.subheader("Daily £ Cost by Tariff Tier (Exact Half-Hourly Rate × Usage)")
            if not band_df.empty and band_df["total_cost_gbp"].notna().any():
                st.plotly_chart(
                    build_daily_tariff_band_cost_chart(band_df),
                    use_container_width=True,
                )

            st.subheader("Daily Cost Split: Heat Pump Est. vs. Remaining Household")
            st.plotly_chart(build_daily_cost_chart(daily_df), use_container_width=True)

            if not band_df.empty and band_df["total_cost_gbp"].notna().any():
                st.subheader("Daily £ Totals Breakdown")
                band_display = band_df[
                    [
                        "date",
                        "total_kwh",
                        "off_peak_cost_gbp",
                        "standard_cost_gbp",
                        "peak_cost_gbp",
                        "usage_cost_gbp",
                        "standing_charge_gbp",
                        "total_cost_gbp",
                        "avg_unit_rate_p",
                    ]
                ].rename(
                    columns={
                        "date": "Date",
                        "total_kwh": "Total kWh",
                        "off_peak_cost_gbp": "Off-Peak (£)",
                        "standard_cost_gbp": "Standard (£)",
                        "peak_cost_gbp": "Peak (£)",
                        "usage_cost_gbp": "Usage Cost (£)",
                        "standing_charge_gbp": "Standing (£)",
                        "total_cost_gbp": "Daily Total (£)",
                        "avg_unit_rate_p": "Avg p/kWh",
                    }
                )
                st.dataframe(band_display, use_container_width=True, hide_index=True)

    with tab_hh:
        st.subheader("Half-Hourly Smart Meter Consumption & Exact Cost (Octopus Energy)")
        if hh_df.empty:
            st.info(
                "No half-hourly Octopus Energy readings were returned for this "
                "date range. Smart meter readings typically settle 24–48 hours behind."
            )
        else:
            has_hh_cost = "cost_gbp" in hh_df.columns and hh_df["cost_gbp"].notna().any()
            available_days = sorted(hh_df["date"].unique())
            day_filter_options = ["All selected days"] + [d.isoformat() for d in available_days]

            hh_ctrl1, hh_ctrl2 = st.columns([2, 1])
            with hh_ctrl1:
                chosen_day = st.selectbox(
                    "Inspect half-hourly timeline",
                    options=day_filter_options,
                    index=0,
                )
            with hh_ctrl2:
                hh_metric_choice = st.radio(
                    "Bar metric",
                    options=["Cost (£)", "Usage (kWh)"] if has_hh_cost else ["Usage (kWh)"],
                    index=0,
                    horizontal=True,
                )

            if chosen_day == "All selected days":
                chart_hh_df = hh_df
                selected_band_df = band_df
            else:
                target_day = date.fromisoformat(chosen_day)
                chart_hh_df = hh_df[hh_df["date"] == target_day]
                selected_band_df = (
                    band_df[band_df["date"] == target_day] if not band_df.empty else band_df
                )

            if has_hh_cost and not selected_band_df.empty:
                period_total_gbp = float(selected_band_df["total_cost_gbp"].fillna(0.0).sum())
                period_usage_gbp = float(selected_band_df["usage_cost_gbp"].fillna(0.0).sum())
                period_offpeak_gbp = float(selected_band_df["off_peak_cost_gbp"].fillna(0.0).sum())
                period_std_gbp = float(selected_band_df["standard_cost_gbp"].fillna(0.0).sum())
                period_peak_gbp = float(selected_band_df["peak_cost_gbp"].fillna(0.0).sum())

                m1, m2, m3, m4 = st.columns(4)
                m1.metric(
                    "Selected Total (£)"
                    if chosen_day == "All selected days"
                    else f"{chosen_day} Total",
                    f"£{period_total_gbp:,.2f}",
                    delta=f"Usage £{period_usage_gbp:,.2f}",
                    delta_color="off",
                )
                m2.metric("Off-Peak / Dip (£)", f"£{period_offpeak_gbp:,.2f}")
                m3.metric("Standard Rate (£)", f"£{period_std_gbp:,.2f}")
                m4.metric("Peak Rate (£)", f"£{period_peak_gbp:,.2f}")

            st.plotly_chart(
                build_half_hourly_chart(
                    chart_hh_df,
                    metric="cost" if hh_metric_choice == "Cost (£)" else "kwh",
                ),
                use_container_width=True,
            )

            if has_hh_cost and not selected_band_df.empty:
                st.subheader("Daily £ Totals (Sum of Half-Hourly kWh × Exact Tariff Rate)")
                hh_daily_tbl = selected_band_df[
                    [
                        "date",
                        "total_kwh",
                        "off_peak_cost_gbp",
                        "standard_cost_gbp",
                        "peak_cost_gbp",
                        "usage_cost_gbp",
                        "standing_charge_gbp",
                        "total_cost_gbp",
                        "avg_unit_rate_p",
                    ]
                ].rename(
                    columns={
                        "date": "Date",
                        "total_kwh": "Total kWh",
                        "off_peak_cost_gbp": "Off-Peak (£)",
                        "standard_cost_gbp": "Standard (£)",
                        "peak_cost_gbp": "Peak (£)",
                        "usage_cost_gbp": "Usage (£)",
                        "standing_charge_gbp": "Standing (£)",
                        "total_cost_gbp": "Daily Total (£)",
                        "avg_unit_rate_p": "Avg p/kWh",
                    }
                )
                st.dataframe(hh_daily_tbl, use_container_width=True, hide_index=True)

            st.subheader("Average Daily Half-Hourly Load Profile")
            st.caption(
                f"Mean kWh per 30-minute slot across {len(available_days)} day(s) "
                f"in timezone `{tz_name}`."
            )
            st.plotly_chart(
                build_daily_profile_chart(hh_df),
                use_container_width=True,
            )

    with tab_diag:
        st.subheader("Cache & Source Diagnostics")
        store_stats = _get_cache_store().get_stats()
        diag_col1, diag_col2 = st.columns(2)
        with diag_col1:
            st.markdown("**Package Version**")
            st.write(f"`v{__version__}`")
            st.markdown("**Cached Fetch Window**")
            st.write(f"`{win_start.isoformat()}` → `{win_end.isoformat()}`")
            st.markdown("**Selected View Window**")
            st.write(f"`{selected_start.isoformat()}` → `{selected_end.isoformat()}`")
            st.markdown("**Timezone**")
            st.write(f"`{tz_name}`")
            st.markdown("**Local SQLite Cache**")
            st.write(
                f"`{store_stats['db_path']}` ({store_stats['size_kb']} KB · "
                f"{store_stats['octopus_intervals_cached']} Octopus slots · "
                f"{store_stats['melcloud_days_cached']} MELCloud days · "
                f"{store_stats['weather_days_cached']} weather days)"
            )
        with diag_col2:
            st.markdown("**Octopus Last Fetched**")
            st.write(f"{_format_fetched_time(octopus_fetched_at)} ({octopus_calls} live call(s))")
            st.markdown("**MELCloud Last Fetched**")
            st.write(
                f"{_format_fetched_time(melcloud_fetched_at)} "
                f"({melcloud_requests} live report call(s))"
            )
            st.markdown("**Credential Encryption**")
            st.write(_encryption_status_label(app_settings))

        if st.button("🧹 Clear Local SQLite Disk Cache"):
            _get_cache_store().clear()
            cached_fetch_octopus.clear()
            cached_fetch_melcloud.clear()
            cached_fetch_weather.clear()
            st.success("Cleared local disk cache and in-memory Streamlit cache.")
            st.rerun()

        st.markdown("**Detected MELCloud Air-to-Water (ATW) Devices**")
        if devices_meta:
            st.dataframe(pd.DataFrame(devices_meta), use_container_width=True, hide_index=True)
        else:
            st.write("None")


if __name__ == "__main__":
    main()
