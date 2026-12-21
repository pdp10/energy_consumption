# Configuration Guide

The dashboard reads credentials from a `.env` file (or standard environment variables), and you can configure them either directly in the **GUI (`⚙️ Settings`)** or by editing `.env` manually.

## Configuring via GUI (`⚙️ Settings`)

1. Launch the dashboard (`energy-dashboard`, `streamlit run app.py`, or via the Ubuntu Applications menu).
2. Select **⚙️ Settings** in the left sidebar.
3. Fill in your Octopus Energy and MELCloud credentials and click **Save Settings**.
   - Credentials are written atomically to your user `.env` file (default `~/.config/energy-consumption/.env`, or your active writable `.env`) with owner-only permissions (`0600`).
   - Existing secret fields (`OCTOPUS_API_KEY`, `MELCLOUD_PASSWORD`) are never echoed back into the UI; leave them blank to keep saved values when editing other fields.
   - Use **Test Connections** to verify Octopus Energy and MELCloud credentials on demand.

## `.env` Search Order

When starting the dashboard, it automatically loads the first existing `.env` file in this order:

1. `ENERGY_CONSUMPTION_ENV_FILE` environment variable (if set)
2. `./.env` (current working directory — ideal when running from a source checkout)
3. Platform user config directory:
   - **Linux**: `$XDG_CONFIG_HOME/energy-consumption/.env` (default `~/.config/energy-consumption/.env`)
   - **macOS**: `~/Library/Application Support/energy-consumption/.env`
   - **Windows**: `%APPDATA%\energy-consumption\.env`
4. `~/.config/energy-consumption/.env` (CLI-friendly fallback on macOS/Windows)
5. Repository root `.env` (fallback for editable/source installs)

### Local SQLite Cache Location

Completed historical days are cached locally to minimize MELCloud and Octopus API calls:
- **Linux**: `~/.local/share/energy-consumption/cache.db` (override via `XDG_DATA_HOME` or `ENERGY_CONSUMPTION_CACHE_DB`)
- **macOS**: `~/Library/Application Support/energy-consumption/cache.db`
- **Windows**: `%LOCALAPPDATA%\energy-consumption\cache.db`

## Environment Variables

Copy `.env.example` to `.env` in the repository root and populate:

| Variable | Required | Description |
| --- | --- | --- |
| `OCTOPUS_API_KEY` | Yes (live mode) | Your Octopus Energy personal API key (starts with `sk_live_...`). Used as HTTP Basic Auth username with a blank password. |
| `OCTOPUS_MPAN` | Yes (live mode) | 13-digit electricity Meter Point Administration Number (MPAN). |
| `OCTOPUS_SERIAL` | Yes (live mode) | Smart electricity meter serial number. |
| `MELCLOUD_EMAIL` | Yes (live mode) | Email address for your Mitsubishi Electric MELCloud account. |
| `MELCLOUD_PASSWORD` | Yes (live mode) | Password for your MELCloud account. |
| `LOCAL_TIMEZONE` | No | IANA timezone name for daily boundary alignment (default: `Europe/London`). |

---

## Finding Your Octopus Energy Details

1. Sign in to your Octopus Energy online account.
2. Open **Personal Details → API Access** (`https://octopus.energy/dashboard/new/accounts/personal-details/api-access`).
3. Copy your **API Key**, electricity **MPAN**, and electricity **Meter Serial Number**.

> Note: Half-hourly consumption data requires a smart meter (SMETS1/SMETS2) with half-hourly readings enabled in your Octopus account.

---

## MELCloud Requirements

- Your heat pump must be registered in MELCloud as an **Air-to-Water (`ATW`)** device (e.g., Mitsubishi Ecodan).
- If your MELCloud account contains multiple ATW heat pumps, the dashboard automatically displays a selector in the sidebar to inspect all units combined or an individual unit.

---

## Demo Mode

If `.env` is missing or incomplete, the dashboard automatically starts in **Demo Mode** with realistic synthetic UK household and heat pump data so you can explore every chart without external accounts.
