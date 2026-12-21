# Security Policy

## Credential Hygiene

This application accesses personal utility and HVAC accounts using credentials stored locally in `.env`:

- `OCTOPUS_API_KEY`, `OCTOPUS_MPAN`, `OCTOPUS_SERIAL`
- `MELCLOUD_EMAIL`, `MELCLOUD_PASSWORD`

Guidelines for users and contributors:

- **Never commit `.env`** or paste real credentials into issues, screenshots, logs, or pull requests.
- Run the dashboard bound to `localhost` (the default) unless you intentionally place it behind an authenticated reverse proxy.
- Treat your Octopus API key and MELCloud password like banking credentials; rotate them immediately if accidentally exposed.

## Reporting a Vulnerability

If you discover a security vulnerability in this repository:

1. **Do not** open a public GitHub issue with exploit details.
2. Use GitHub's **Private Vulnerability Reporting** feature on the repository's **Security** tab (or contact the repository maintainer privately).
3. Include steps to reproduce, affected versions, and any suggested mitigation.

We aim to acknowledge reports within 72 hours and provide a fix or mitigation plan promptly.
