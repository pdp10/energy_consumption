# Security Policy

## Credential Encryption & Hygiene

This application accesses personal utility and HVAC accounts (`OCTOPUS_API_KEY`, `OCTOPUS_MPAN`, `OCTOPUS_SERIAL`, `OCTOPUS_ACCOUNT_NUMBER`, `MELCLOUD_EMAIL`, `MELCLOUD_PASSWORD`).

When saved through **⚙️ Settings** (or `save_env_settings(..., encrypt=True)`), all sensitive credentials are encrypted locally at rest using **AES-256-GCM** (authenticated encryption with random 96-bit nonces and field-bound associated data):

- **Automatic mode (default)**: Uses a cryptographically random 256-bit master key stored in the native OS Keyring (GNOME Keyring / SecretService, macOS Keychain, Windows Credential Manager), falling back to an owner-only (`0600`) `.master.key` file on headless environments.
- **Master Passphrase mode (strongest)**: Derives the 256-bit key via memory-hard **Scrypt** (`N=32768, r=8, p=1`) with a random 128-bit salt; no key material is stored on disk.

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
