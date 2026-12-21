"""Local on-demand Streamlit dashboard for Octopus Energy + MELCloud ATW Heat Pump."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from energy_consumption._version import __version__
from energy_consumption.analytics import (
    combine_daily_consumption,
    generate_demo_data,
    summarize_consumption,
)
from energy_consumption.config import AppSettings, load_settings
from energy_consumption.melcloud_client import (
    MelCloudAPIError,
    MelCloudConfig,
    fetch_atw_energy_consumption,
)
from energy_consumption.octopus_client import (
    OctopusAPIError,
    OctopusConfig,
    aggregate_daily_consumption,
    fetch_half_hourly_consumption,
)

DEFAULT_PREFETCH_DAYS = 28
DEFAULT_VIEW_DAYS = 14
CACHE_TTL_SECONDS = 3600  # 1 hour
MELCLOUD_REFRESH_COOLDOWN_SECONDS = 60


def _default_env_path() -> Path:
    """Resolve the .env file in the current working directory or repo root."""
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        return cwd_env
    return Path(__file__).resolve().parents[2] / ".env"


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def cached_fetch_octopus(
    _config: OctopusConfig,
    fetch_start: date,
    fetch_end: date,
) -> dict[str, Any]:
    """Fetch and cache Octopus half-hourly & daily electricity consumption."""
    half_hourly = fetch_half_hourly_consumption(_config, fetch_start, fetch_end)
    daily = aggregate_daily_consumption(half_hourly)
    return {
        "half_hourly": half_hourly,
        "daily": daily,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def cached_fetch_melcloud(
    _config: MelCloudConfig,
    fetch_start: date,
    fetch_end: date,
    device_id: int | None = None,
) -> dict[str, Any]:
    """Fetch and cache MELCloud Air-to-Water heat pump daily consumption."""
    return fetch_atw_energy_consumption(
        _config,
        fetch_start,
        fetch_end,
        device_id=device_id,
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
) -> go.Figure:
    """Build the interactive Plotly daily comparison chart."""
    fig = go.Figure()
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
                )
            )
            fig.add_trace(
                go.Bar(
                    name="Heat Pump — Hot Water",
                    x=dates,
                    y=df["hot_water_kwh"],
                    marker_color="#F2A65A",
                    hovertemplate="%{x}<br>Hot Water: %{y:.2f} kWh<extra></extra>",
                )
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
                    )
                )
        else:
            fig.add_trace(
                go.Bar(
                    name="Heat Pump (MELCloud)",
                    x=dates,
                    y=df["heat_pump_kwh"],
                    marker_color="#E07A5F",
                    hovertemplate="%{x}<br>Heat Pump: %{y:.2f} kWh<extra></extra>",
                )
            )

        fig.add_trace(
            go.Bar(
                name="Remaining Household",
                x=dates,
                y=df["remaining_household_kwh"],
                marker_color="#3D5A80",
                hovertemplate="%{x}<br>Remaining Household: %{y:.2f} kWh<extra></extra>",
            )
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
            )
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
            )
        )
        fig.add_trace(
            go.Bar(
                name="Heat Pump (MELCloud)",
                x=dates,
                y=df["heat_pump_kwh"],
                marker_color="#E07A5F",
                hovertemplate="%{x}<br>Heat Pump: %{y:.2f} kWh<extra></extra>",
            )
        )
        fig.add_trace(
            go.Bar(
                name="Remaining Household",
                x=dates,
                y=df["remaining_household_kwh"],
                marker_color="#3D5A80",
                hovertemplate="%{x}<br>Remaining Household: %{y:.2f} kWh<extra></extra>",
            )
        )
        fig.update_layout(barmode="group")

    fig.update_layout(
        xaxis_title="Date",
        yaxis_title="Electricity Consumption (kWh)",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0,
        ),
        hovermode="x unified",
        margin=dict(l=20, r=20, t=40, b=20),
        height=440,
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


def build_half_hourly_chart(hh_df: pd.DataFrame) -> go.Figure:
    """Build a half-hourly Octopus electricity consumption bar chart."""
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Half-Hourly Usage",
            x=hh_df["interval_start"],
            y=hh_df["consumption_kwh"],
            marker_color="#2A9D8F",
            hovertemplate="%{x|%Y-%m-%d %H:%M}<br>%{y:.3f} kWh<extra></extra>",
        )
    )
    fig.update_layout(
        xaxis_title="Timestamp",
        yaxis_title="Consumption per 30 min (kWh)",
        margin=dict(l=20, r=20, t=20, b=20),
        height=360,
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


def main(settings: AppSettings | None = None) -> None:
    """Run the Streamlit Home Energy & Heat Pump Dashboard."""
    st.set_page_config(
        page_title="Home Energy & Heat Pump Dashboard",
        page_icon="⚡",
        layout="wide",
    )

    st.title("⚡ Home Energy & Heat Pump Dashboard")
    st.caption(
        f"v{__version__} · On-demand electricity breakdown comparing total house "
        "consumption (Octopus Energy) against Air-to-Water heat pump usage (MELCloud)."
    )

    app_settings = settings or load_settings(env_file=_default_env_path())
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

    with st.sidebar:
        st.header("Controls")

        demo_mode = st.toggle(
            "Demo Mode (sample data)",
            value=not has_live_creds,
            help=(
                "Preview the dashboard using realistic synthetic UK household "
                "and Ecodan heat pump data without calling external APIs."
            ),
        )

        if not has_live_creds and not demo_mode:
            st.error("Missing `.env` credentials")

        st.subheader("Date Range")
        preset_col1, preset_col2, preset_col3 = st.columns(3)
        if preset_col1.button("7d", use_container_width=True, help="Last 7 complete days"):
            st.session_state["last_valid_range"] = (
                today - timedelta(days=7),
                today - timedelta(days=1),
            )
            st.session_state["date_picker"] = st.session_state["last_valid_range"]
        if preset_col2.button(
            "14d", use_container_width=True, help="Last 14 complete days"
        ):
            st.session_state["last_valid_range"] = (
                today - timedelta(days=14),
                today - timedelta(days=1),
            )
            st.session_state["date_picker"] = st.session_state["last_valid_range"]
        if preset_col3.button(
            "28d", use_container_width=True, help="Last 28 days incl. today"
        ):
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
                "Adjusting dates inside the cached window slices locally with "
                "zero MELCloud or Octopus API requests."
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

        st.divider()
        st.subheader("Data Refresh & Cache")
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
                    f"Rate-limit guard: please wait {wait_left}s before "
                    "refreshing MELCloud again."
                )
            else:
                cached_fetch_octopus.clear()
                cached_fetch_melcloud.clear()
                st.session_state["last_manual_refresh_ts"] = time.monotonic()
                st.rerun()

        st.caption(
            f"Results are cached for {CACHE_TTL_SECONDS // 60} minutes so "
            "filtering dates never spams MELCloud."
        )

    if not demo_mode and not has_live_creds:
        st.warning(
            "Live mode requires all 5 credentials in `.env`. "
            "Copy `.env.example` to `.env`, fill in your values, and restart — "
            "or toggle **Demo Mode** in the sidebar to preview the dashboard."
        )
        st.markdown("**Missing environment variables:**")
        for var in app_settings.missing_env_vars:
            st.markdown(f"- `{var}`")
        st.stop()

    win_start, win_end = st.session_state["fetch_window"]
    if selected_start < win_start or selected_end > win_end:
        win_start = min(win_start, selected_start)
        win_end = max(win_end, selected_end)
        st.session_state["fetch_window"] = (win_start, win_end)

    devices_meta: list[dict[str, Any]] = []
    selected_device_id: int | None = None
    octopus_fetched_at: str | None = None
    melcloud_fetched_at: str | None = None
    melcloud_requests = 0

    if demo_mode:
        st.info(
            "Showing **Demo Mode** synthetic data. Configure `.env` and switch off "
            "Demo Mode in the sidebar to connect to Octopus Energy & MELCloud."
        )
        hh_all, oct_daily_all, mel_daily_all = generate_demo_data(
            win_start, win_end, timezone_name=tz_name
        )
        devices_meta = [
            {"device_id": 100001, "building_id": 1, "name": "Demo Ecodan ATW Heat Pump"}
        ]
        now_iso = datetime.now(timezone.utc).isoformat()
        octopus_fetched_at = now_iso
        melcloud_fetched_at = now_iso
    else:
        assert app_settings.octopus is not None and app_settings.melcloud is not None
        with st.spinner(
            f"Fetching energy data ({win_start.isoformat()} to {win_end.isoformat()})..."
        ):
            try:
                oct_payload = cached_fetch_octopus(
                    app_settings.octopus, win_start, win_end
                )
            except OctopusAPIError as exc:
                st.error(f"Octopus Energy error: {exc}")
                st.stop()

            try:
                mel_payload = cached_fetch_melcloud(
                    app_settings.melcloud, win_start, win_end, device_id=None
                )
            except MelCloudAPIError as exc:
                st.error(f"MELCloud error: {exc}")
                st.stop()

        devices_meta = mel_payload.get("devices", [])
        if len(devices_meta) > 1:
            with st.sidebar:
                device_options = {"All ATW Heat Pumps (Combined)": None} | {
                    f"{d['name']} (ID {d['device_id']})": d["device_id"]
                    for d in devices_meta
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
                        )
                    except MelCloudAPIError as exc:
                        st.error(f"MELCloud error: {exc}")
                        st.stop()

        hh_all = oct_payload["half_hourly"]
        oct_daily_all = oct_payload["daily"]
        mel_daily_all = mel_payload["daily"]
        octopus_fetched_at = oct_payload.get("fetched_at_utc")
        melcloud_fetched_at = mel_payload.get("fetched_at_utc")
        melcloud_requests = int(mel_payload.get("report_requests_made", 0))

    hh_filtered = [
        row for row in hh_all if selected_start <= row["date"] <= selected_end
    ]
    oct_daily_filtered = [
        row for row in oct_daily_all if selected_start <= row["date"] <= selected_end
    ]
    mel_daily_filtered = [
        row for row in mel_daily_all if selected_start <= row["date"] <= selected_end
    ]

    combined_daily = combine_daily_consumption(
        oct_daily_filtered, mel_daily_filtered, selected_start, selected_end
    )
    summary = summarize_consumption(combined_daily)

    daily_df = pd.DataFrame(combined_daily)
    hh_df = pd.DataFrame(hh_filtered)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric(
        label="Total House Electricity",
        value=f"{summary['total_house_kwh']:,.2f} kWh",
        delta=f"Avg {summary['avg_daily_house_kwh']:.2f} kWh/day",
        delta_color="off",
    )
    col2.metric(
        label="Heat Pump (MELCloud)",
        value=f"{summary['heat_pump_kwh']:,.2f} kWh",
        delta=(
            f"Heat {summary['heating_kwh']:.1f} · DHW {summary['hot_water_kwh']:.1f} kWh"
        ),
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

    notes: list[str] = []
    if summary["partial_octopus_days"] > 0:
        notes.append(
            f"{summary['partial_octopus_days']} day(s) have incomplete Octopus "
            "half-hourly smart meter readings (<46 intervals, often today or yesterday)."
        )
    if summary["days_exceeding_total"] > 0:
        notes.append(
            f"On {summary['days_exceeding_total']} day(s), MELCloud's reported heat "
            "pump kWh slightly exceeded the Octopus smart meter total (this can occur "
            "on partial days or when MELCloud uses estimated consumption); remaining "
            "household kWh is clamped to 0 kWh in the stacked chart."
        )
    if notes:
        st.caption("ℹ️ " + " ".join(notes))

    tab_daily, tab_hh, tab_diag = st.tabs(
        [
            "📊 Daily Comparison",
            "⏱️ Half-Hourly Electricity (Octopus)",
            "🔧 Data & Cache Diagnostics",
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
                build_daily_comparison_chart(daily_df, chart_mode, split_hp_modes),
                use_container_width=True,
            )

            with st.expander("Heat Pump Share Trend (%)", expanded=False):
                st.plotly_chart(
                    build_hp_share_chart(daily_df),
                    use_container_width=True,
                )

            st.subheader("Daily Breakdown Table")
            display_df = daily_df[
                [
                    "date",
                    "total_house_kwh",
                    "heat_pump_kwh",
                    "heating_kwh",
                    "hot_water_kwh",
                    "remaining_household_kwh",
                    "heat_pump_share_pct",
                    "octopus_intervals",
                ]
            ].rename(
                columns={
                    "date": "Date",
                    "total_house_kwh": "Total House (kWh)",
                    "heat_pump_kwh": "Heat Pump (kWh)",
                    "heating_kwh": "Space Heating (kWh)",
                    "hot_water_kwh": "Hot Water (kWh)",
                    "remaining_household_kwh": "Remaining Household (kWh)",
                    "heat_pump_share_pct": "Heat Pump Share (%)",
                    "octopus_intervals": "Octopus 30-min Slots",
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

    with tab_hh:
        st.subheader("Half-Hourly Smart Meter Consumption (Octopus Energy)")
        if hh_df.empty:
            st.info(
                "No half-hourly Octopus Energy readings were returned for this "
                "date range. Smart meter readings typically settle 24–48 hours behind."
            )
        else:
            available_days = sorted(hh_df["date"].unique())
            day_filter_options = ["All selected days"] + [
                d.isoformat() for d in available_days
            ]
            chosen_day = st.selectbox(
                "Inspect half-hourly timeline",
                options=day_filter_options,
                index=0,
            )

            if chosen_day == "All selected days":
                chart_hh_df = hh_df
            else:
                target_day = date.fromisoformat(chosen_day)
                chart_hh_df = hh_df[hh_df["date"] == target_day]

            st.plotly_chart(
                build_half_hourly_chart(chart_hh_df),
                use_container_width=True,
            )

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
        with diag_col2:
            st.markdown("**Octopus Last Fetched**")
            st.write(_format_fetched_time(octopus_fetched_at))
            st.markdown("**MELCloud Last Fetched**")
            st.write(_format_fetched_time(melcloud_fetched_at))
            st.markdown("**MELCloud Report Calls for Current Window**")
            st.write(
                f"{melcloud_requests} request(s)" if not demo_mode else "0 (Demo Mode)"
            )

        st.markdown("**Detected MELCloud Air-to-Water (ATW) Devices**")
        if devices_meta:
            st.dataframe(
                pd.DataFrame(devices_meta), use_container_width=True, hide_index=True
            )
        else:
            st.write("None")


if __name__ == "__main__":
    main()
