# Architecture & Data Flow

## Package Layout

The project follows the PyPA-recommended `src/` layout:

```text
src/energy_consumption/
├── _version.py          # Single source of truth for package version (PEP 621 dynamic)
├── config.py            # .env & environment variable loader -> AppSettings
├── octopus_client.py    # Octopus Energy REST API client (half-hourly + daily rollup)
├── melcloud_client.py   # MELCloud ATW client via pymelcloud + EnergyCost/Report
├── analytics.py         # Daily alignment, remaining household kWh, summaries, demo data
├── dashboard.py         # Streamlit UI, caching, rate-limit cooldown, Plotly charts
└── cli.py               # `energy-dashboard` CLI launcher
```

A thin root `app.py` delegates to `energy_consumption.dashboard:main` so `streamlit run app.py` works out of the box even without an editable install.

---

## Data Pipeline

```text
Octopus Energy REST API                    MELCloud (pymelcloud + EnergyCost/Report)
  GET /electricity-meter-points/             login() -> get_devices() -> ATW devices
      {mpan}/meters/{serial}/consumption/    POST /EnergyCost/Report (<= 28-day chunks)
                 │                                            │
                 ▼                                            ▼
    Half-hourly records (local TZ)                 Daily ATW breakdown (kWh):
    + aggregate_daily_consumption()                Heating + HotWater + Cooling + Other
                 │                                            │
                 └──────────────────┬─────────────────────────┘
                                    ▼
                     analytics.combine_daily_consumption()
                     - remaining_household_kwh = max(0, total - heat_pump)
                     - heat_pump_share_pct = heat_pump / total * 100
                     - partial-day & estimation-variance flags
                                    │
                                    ▼
                     Streamlit Dashboard (dashboard.py)
```

---

## MELCloud Rate-Limit & Caching Strategy

MELCloud enforces strict rate limits (`HTTP 429`) against frequent polling. The dashboard protects your account through four layers:

1. **On-Demand Execution Only**: No background polling loops or scheduled daemons. Requests happen only when the dashboard loads or when the user explicitly clicks **Refresh Data**.
2. **Prefetch + Local Slicing**: On first load, the dashboard fetches a 28-day window once (1 MELCloud `EnergyCost/Report` POST + 1 Octopus GET) and caches both with `@st.cache_data(ttl=3600)`. Changing the date range picker inside that cached window slices locally with **zero** API calls.
3. **28-Day Chunking with Polite Delay**: MELCloud switches `EnergyCost/Report` from daily (`LabelType=2`) to monthly (`LabelType=3`) buckets past ~31 days. Ranges longer than 28 days are automatically split into ≤28-day chunks separated by a 0.5-second pause.
4. **Manual Refresh Cooldown**: Clicking **Refresh Data** clears the Streamlit cache and enforces a 60-second cooldown before another manual MELCloud refresh is permitted.

---

## Data Alignment Notes

- **Timezone Alignment**: Octopus half-hourly timestamps are returned in UTC/ISO-8601 and converted into `LOCAL_TIMEZONE` (default `Europe/London`) before grouping into calendar days so UK BST/GMT boundaries match MELCloud's midnight reset.
- **Partial Smart Meter Days**: DCC/Octopus smart meter readings typically trail by 24–48 hours. Days with fewer than 46 half-hourly slots are flagged in the UI.
- **Estimation Variance**: Some Mitsubishi Ecodan units report estimated rather than externally metered electricity consumption. If MELCloud slightly exceeds Octopus on a partial or low-usage day, `remaining_household_kwh` is clamped to `0.0` for clean stacked charts while `raw_remaining_kwh` and `exceeds_total` preserve full transparency.
