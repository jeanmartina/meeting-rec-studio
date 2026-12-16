#!/usr/bin/env bash
set -euo pipefail

BIN_DIR="${HOME}/.local/bin"
SHARE_DIR="${HOME}/.local/share/meeting-rec"
STATE_DIR="${HOME}/.local/state/meeting-rec"
APP_DIR="${HOME}/.local/share/applications"
AUTOSTART_DIR="${HOME}/.config/autostart"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"

PURGE_VENV=0
PURGE_CONFIG=0

usage() {
  cat <<'EOF'
Usage: ./uninstall.sh [options]

Uninstalls MeetingRec Studio binaries, desktop entries, and systemd user service.
Never deletes your recordings or transcripts in ~/Downloads/Transcripts.

Options:
  --purge-venv    Also remove the faster-whisper virtualenv (~/.local/share/meeting-rec/venv)
  --purge-config  Also remove config, logs, and history (~/.local/state/meeting-rec)
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --purge-venv) PURGE_VENV=1 ;;
    --purge-config) PURGE_CONFIG=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user stop meeting-rec-tray.service >/dev/null 2>&1 || true
  systemctl --user disable meeting-rec-tray.service >/dev/null 2>&1 || true
fi

rm -f "${SYSTEMD_USER_DIR}/meeting-rec-tray.service"
rm -f "${AUTOSTART_DIR}/meeting-rec-tray.desktop"
rm -f "${APP_DIR}/meeting-rec.desktop"
rm -f "${BIN_DIR}/meeting-rec" "${BIN_DIR}/meeting-rec-tray" "${BIN_DIR}/meeting-rec-ui"
rm -f "${SHARE_DIR}/config_utils.py" \
      "${SHARE_DIR}/transcribe_worker.py" \
      "${SHARE_DIR}/clipboard_helper.py" \
      "${SHARE_DIR}/studio_library.py" "${SHARE_DIR}/studio_integrations.py" \
      "${SHARE_DIR}/ai_summarizer.py" "${SHARE_DIR}/pdf_exporter.py" \
      "${SHARE_DIR}/gdrive_sync.py" "${SHARE_DIR}/gdrive_worker.py" \
      "${SHARE_DIR}/plaud_importer.py" "${SHARE_DIR}/plaud_ble_worker.py" \
      "${SHARE_DIR}/plaud_ble_protocol.py"
rm -f "${SHARE_DIR}/templates/"*.md

if [[ "$PURGE_VENV" -eq 1 ]]; then
  rm -rf "${SHARE_DIR}"
fi

if [[ "$PURGE_CONFIG" -eq 1 ]]; then
  rm -rf "${STATE_DIR}"
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

echo "MeetingRec Studio uninstalled."
echo "Your recordings and transcripts in ~/Downloads/Transcripts were preserved."
