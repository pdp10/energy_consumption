# Configuration Guide

The dashboard reads credentials from a local `.env` file (or standard environment variables).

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
