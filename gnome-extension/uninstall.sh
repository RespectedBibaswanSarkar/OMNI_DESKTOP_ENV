#!/usr/bin/env bash
set -euo pipefail

UUID="omni-bridge@omni.local"
DEST_DIR="${HOME}/.local/share/gnome-shell/extensions/${UUID}"
BACKUP_FILE="${HOME}/.config/omni/keybinding-backup.json"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions disable "${UUID}" || true
fi

rm -rf "${DEST_DIR}"

if [[ -f "${BACKUP_FILE}" ]] && command -v gsettings >/dev/null 2>&1; then
    ORIG_KB="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["toggle-application-view"])' "${BACKUP_FILE}" 2>/dev/null || true)"
    if [[ -n "${ORIG_KB}" ]]; then
        gsettings set org.gnome.shell.keybindings toggle-application-view "${ORIG_KB}" || true
        echo "Restored toggle-application-view to ${ORIG_KB}."
    fi
    rm -f "${BACKUP_FILE}"
fi

echo "Uninstalled ${UUID}. Log out and log back in once to complete removal."
