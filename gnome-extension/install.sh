#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UUID="omni-bridge@omni.local"
SRC_DIR="${SCRIPT_DIR}/${UUID}"
DEST_DIR="${HOME}/.local/share/gnome-shell/extensions/${UUID}"
BACKUP_DIR="${HOME}/.config/omni"
BACKUP_FILE="${BACKUP_DIR}/keybinding-backup.json"

if command -v gsettings >/dev/null 2>&1; then
    CURRENT_KB="$(gsettings get org.gnome.shell.keybindings toggle-application-view 2>/dev/null || true)"
    if [[ "${CURRENT_KB}" == *"<Super>a"* ]]; then
        mkdir -p "${BACKUP_DIR}"
        python3 -c 'import json, sys; print(json.dumps({"toggle-application-view": sys.argv[1]}))' "${CURRENT_KB}" > "${BACKUP_FILE}"
        gsettings set org.gnome.shell.keybindings toggle-application-view '[]'
        echo "Backed up toggle-application-view (${CURRENT_KB}) to ${BACKUP_FILE} and cleared <Super>a."
    fi
fi

mkdir -p "${DEST_DIR}"
cp -r "${SRC_DIR}/." "${DEST_DIR}/"
glib-compile-schemas "${DEST_DIR}/schemas"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions enable "${UUID}" || true
fi

echo "Installed ${UUID} to ${DEST_DIR}."
echo "NOTE: On GNOME Wayland, log out and log back in once so GNOME Shell loads the updated extension."
