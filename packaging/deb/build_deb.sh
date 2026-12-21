#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

PKG_NAME="energy-consumption"
DEB_REVISION="${DEB_REVISION:-1}"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/dist}"

if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "Error: dpkg-deb is required to build a .deb package." >&2
    exit 1
fi

VERSION="$(python3 -c "
import pathlib, re
text = pathlib.Path('${REPO_ROOT}/src/energy_consumption/_version.py').read_text(encoding='utf-8')
m = re.search(r'__version__\s*=\s*[\"\']([^\"\']+)[\"\']', text)
if not m:
    raise SystemExit('Could not parse __version__')
print(m.group(1))
")"

DEB_VERSION="${VERSION}-${DEB_REVISION}"
DEB_FILENAME="${PKG_NAME}_${DEB_VERSION}_all.deb"

STAGING_DIR="$(mktemp -d)"
trap 'rm -rf "${STAGING_DIR}"' EXIT

PKG_ROOT="${STAGING_DIR}/${PKG_NAME}_${DEB_VERSION}_all"

# Directory layout
mkdir -p \
    "${PKG_ROOT}/DEBIAN" \
    "${PKG_ROOT}/opt/${PKG_NAME}/src/src" \
    "${PKG_ROOT}/usr/bin" \
    "${PKG_ROOT}/etc/${PKG_NAME}" \
    "${PKG_ROOT}/usr/share/applications" \
    "${PKG_ROOT}/usr/share/icons/hicolor/scalable/apps" \
    "${PKG_ROOT}/usr/share/doc/${PKG_NAME}"

# Copy clean Python package source (excluding caches)
cp "${REPO_ROOT}/pyproject.toml" "${PKG_ROOT}/opt/${PKG_NAME}/src/"
cp "${REPO_ROOT}/README.md" "${PKG_ROOT}/opt/${PKG_NAME}/src/"
cp "${REPO_ROOT}/LICENSE" "${PKG_ROOT}/opt/${PKG_NAME}/src/"
cp "${REPO_ROOT}/requirements.txt" "${PKG_ROOT}/opt/${PKG_NAME}/src/"
cp -R "${REPO_ROOT}/src/energy_consumption" "${PKG_ROOT}/opt/${PKG_NAME}/src/src/"
find "${PKG_ROOT}/opt/${PKG_NAME}/src" -type d -name "__pycache__" -exec rm -rf {} +
find "${PKG_ROOT}/opt/${PKG_NAME}/src" -type f -name "*.pyc" -delete

# CLI wrapper script
cat > "${PKG_ROOT}/usr/bin/energy-dashboard" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec /opt/energy-consumption/venv/bin/energy-dashboard "$@"
EOF
chmod 0755 "${PKG_ROOT}/usr/bin/energy-dashboard"

# Configuration template
cp "${REPO_ROOT}/.env.example" "${PKG_ROOT}/etc/${PKG_NAME}/env.example"
chmod 0644 "${PKG_ROOT}/etc/${PKG_NAME}/env.example"

# Desktop entry & scalable icon
cp "${SCRIPT_DIR}/energy-dashboard.desktop" \
    "${PKG_ROOT}/usr/share/applications/energy-dashboard.desktop"
chmod 0644 "${PKG_ROOT}/usr/share/applications/energy-dashboard.desktop"

cp "${SCRIPT_DIR}/energy-dashboard.svg" \
    "${PKG_ROOT}/usr/share/icons/hicolor/scalable/apps/energy-dashboard.svg"
chmod 0644 "${PKG_ROOT}/usr/share/icons/hicolor/scalable/apps/energy-dashboard.svg"

# Debian copyright file
cat > "${PKG_ROOT}/usr/share/doc/${PKG_NAME}/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: ${PKG_NAME}
Source: https://github.com/pdp10/energy_consumption

Files: *
Copyright: 2026 pdp10
License: MIT

$(sed 's/^/ /; s/^ $/ ./' "${REPO_ROOT}/LICENSE")
EOF
chmod 0644 "${PKG_ROOT}/usr/share/doc/${PKG_NAME}/copyright"

# Compute Installed-Size (KiB)
INSTALLED_SIZE="$(du -sk "${PKG_ROOT}" | awk '{print $1}')"

# DEBIAN control metadata & maintainer scripts
cat > "${PKG_ROOT}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${DEB_VERSION}
Section: utils
Priority: optional
Architecture: all
Installed-Size: ${INSTALLED_SIZE}
Maintainer: pdp10 <https://github.com/pdp10/energy_consumption>
Homepage: https://github.com/pdp10/energy_consumption
Depends: python3 (>= 3.10), python3-venv, python3-pip, xdg-utils
Description: Local Octopus Energy & MELCloud Heat Pump Streamlit dashboard
 On-demand local Streamlit web dashboard that correlates whole-house
 half-hourly and daily electricity usage from the Octopus Energy REST API
 with Mitsubishi Electric MELCloud Air-to-Water (ATW / Ecodan) heat pump
 energy consumption.
 .
 Creates an isolated Python virtual environment under
 /opt/energy-consumption/venv during installation and provides both the
 energy-dashboard CLI command and an Ubuntu desktop application launcher.
EOF
chmod 0644 "${PKG_ROOT}/DEBIAN/control"

cat > "${PKG_ROOT}/DEBIAN/conffiles" <<EOF
/etc/${PKG_NAME}/env.example
EOF
chmod 0644 "${PKG_ROOT}/DEBIAN/conffiles"

cp "${SCRIPT_DIR}/postinst" "${PKG_ROOT}/DEBIAN/postinst"
cp "${SCRIPT_DIR}/prerm" "${PKG_ROOT}/DEBIAN/prerm"
cp "${SCRIPT_DIR}/postrm" "${PKG_ROOT}/DEBIAN/postrm"
chmod 0755 \
    "${PKG_ROOT}/DEBIAN/postinst" \
    "${PKG_ROOT}/DEBIAN/prerm" \
    "${PKG_ROOT}/DEBIAN/postrm"

find "${PKG_ROOT}" -type d -exec chmod 0755 {} +
mkdir -p "${OUT_DIR}"
OUTPUT_DEB="${OUT_DIR}/${DEB_FILENAME}"
dpkg-deb --root-owner-group --build "${PKG_ROOT}" "${OUTPUT_DEB}"

echo "Built: ${OUTPUT_DEB}"
dpkg-deb --info "${OUTPUT_DEB}"
