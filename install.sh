#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
SHARE_DIR="${HOME}/.local/share/meeting-rec"
STATE_DIR="${HOME}/.local/state/meeting-rec"
APP_DIR="${HOME}/.local/share/applications"
AUTOSTART_DIR="${HOME}/.config/autostart"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
TRANSCRIPTS_DIR="${HOME}/Downloads/Transcripts"
VENV_DIR="${SHARE_DIR}/venv"

USE_SYMLINK=0
SKIP_VENV=0
UPGRADE_VENV=0
SKIP_SHORTCUTS=0
SKIP_START=0
CHECK_ONLY=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Installs MeetingRec Studio into the current user's home directory (~/.local and ~/.config)
without requiring sudo/root privileges.

Options:
  --symlink        Symlink scripts to this repository (developer mode)
  --no-venv        Skip creating/updating the isolated faster-whisper virtualenv
  --upgrade-venv   Upgrade Python packages inside ~/.local/share/meeting-rec/venv
  --no-shortcuts   Skip configuring MATE desktop global shortcuts (Ctrl+Alt+R / Ctrl+Alt+N)
  --no-start       Install without starting/restarting meeting-rec-tray.service
  --check-only     Check required system dependencies and exit
  -h, --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --symlink) USE_SYMLINK=1 ;;
    --no-venv) SKIP_VENV=1 ;;
    --upgrade-venv) UPGRADE_VENV=1 ;;
    --no-shortcuts) SKIP_SHORTCUTS=1 ;;
    --no-start) SKIP_START=1 ;;
    --check-only) CHECK_ONLY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

check_dependencies() {
  local missing_cmds=()
  for cmd in python3 pw-record ffmpeg ffprobe pactl wpctl notify-send zenity; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      missing_cmds+=("$cmd")
    fi
  done

  local missing_py=()
  if ! python3 -m venv --help >/dev/null 2>&1; then
    missing_py+=("python3-venv")
  fi
  if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0")' >/dev/null 2>&1; then
    missing_py+=("python3-gi + gir1.2-gtk-3.0")
  fi
  if ! python3 -c '
import gi
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
except ValueError:
    gi.require_version("AppIndicator3", "0.1")
' >/dev/null 2>&1; then
    missing_py+=("gir1.2-ayatanaappindicator3-0.1")
  fi

  if [[ ${#missing_cmds[@]} -gt 0 || ${#missing_py[@]} -gt 0 ]]; then
    echo "Missing required system dependencies:" >&2
    [[ ${#missing_cmds[@]} -gt 0 ]] && echo "  Commands: ${missing_cmds[*]}" >&2
    [[ ${#missing_py[@]} -gt 0 ]] && echo "  Python/GI: ${missing_py[*]}" >&2
    echo "" >&2
    echo "On Ubuntu 24.04 / Debian, install them with:" >&2
    echo "  sudo apt update && sudo apt install -y pipewire-bin wireplumber pulseaudio-utils ffmpeg python3-venv python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libnotify-bin zenity xclip" >&2
    return 1
  fi

  if ! command -v xclip >/dev/null 2>&1 && ! command -v xsel >/dev/null 2>&1; then
    echo "Note: neither 'xclip' nor 'xsel' found; clipboard auto-copy will use GTK fallback."
  fi
  echo "All system dependencies satisfied."
  return 0
}

install_file() {
  local src="$1"
  local dst="$2"
  local mode="$3"
  rm -f "$dst"
  if [[ "$USE_SYMLINK" -eq 1 ]]; then
    ln -s "$src" "$dst"
  else
    install -m "$mode" "$src" "$dst"
  fi
}

render_template() {
  local tpl="$1"
  local dst="$2"
  sed "s|__BIN_DIR__|${BIN_DIR}|g" "$tpl" > "$dst"
}

configure_mate_shortcut() {
  local target_cmd="$1"
  local binding="$2"

  if ! command -v gsettings >/dev/null 2>&1; then
    return 1
  fi
  if ! gsettings list-schemas 2>/dev/null | grep -qx "org.mate.Marco.keybinding-commands"; then
    return 1
  fi

  local slot=""
  local i current
  # Reuse slot if already bound to target_cmd
  for i in $(seq 1 12); do
    current="$(gsettings get org.mate.Marco.keybinding-commands "command-${i}" 2>/dev/null | tr -d "'")"
    if [[ "$current" == "$target_cmd" ]]; then
      slot="$i"
      break
    fi
  done

  # Otherwise pick first free slot
  if [[ -z "$slot" ]]; then
    for i in $(seq 1 12); do
      current="$(gsettings get org.mate.Marco.keybinding-commands "command-${i}" 2>/dev/null | tr -d "'")"
      if [[ -z "${current// /}" ]]; then
        slot="$i"
        break
      fi
    done
  fi

  if [[ -z "$slot" ]]; then
    echo "Warning: No free MATE Marco keybinding slot (command-1..12) for ${target_cmd}." >&2
    return 0
  fi

  gsettings set org.mate.Marco.keybinding-commands "command-${slot}" "$target_cmd"
  gsettings set org.mate.Marco.global-keybindings "run-command-${slot}" "$binding"
  echo "Configured MATE shortcut: ${binding} -> ${target_cmd} (command-${slot})"
  return 0
}

echo "==> Checking system dependencies..."
check_dependencies
if [[ "$CHECK_ONLY" -eq 1 ]]; then
  exit 0
fi

echo "==> Creating user directories..."
mkdir -p "$BIN_DIR" "$SHARE_DIR" "$STATE_DIR" "$APP_DIR" "$AUTOSTART_DIR" "$SYSTEMD_USER_DIR" "$TRANSCRIPTS_DIR"

echo "==> Installing executables to ${BIN_DIR}..."
install_file "${REPO_DIR}/bin/meeting-rec" "${BIN_DIR}/meeting-rec" 0755
install_file "${REPO_DIR}/bin/meeting-rec-tray" "${BIN_DIR}/meeting-rec-tray" 0755
install_file "${REPO_DIR}/bin/meeting-rec-ui" "${BIN_DIR}/meeting-rec-ui" 0755

echo "==> Installing Python modules to ${SHARE_DIR}..."
install_file "${REPO_DIR}/src/meeting_rec/config_utils.py" "${SHARE_DIR}/config_utils.py" 0644
install_file "${REPO_DIR}/src/meeting_rec/transcribe_worker.py" "${SHARE_DIR}/transcribe_worker.py" 0755
install_file "${REPO_DIR}/src/meeting_rec/clipboard_helper.py" "${SHARE_DIR}/clipboard_helper.py" 0644
install_file "${REPO_DIR}/src/meeting_rec/studio_library.py" "${SHARE_DIR}/studio_library.py" 0644
for module in ai_summarizer pdf_exporter gdrive_sync gdrive_worker plaud_importer plaud_ble_worker plaud_ble_protocol studio_integrations; do
  install_file "${REPO_DIR}/src/meeting_rec/${module}.py" "${SHARE_DIR}/${module}.py" 0644
done
mkdir -p "${SHARE_DIR}/templates"
for template in "${REPO_DIR}"/src/meeting_rec/templates/*.md; do
  install_file "$template" "${SHARE_DIR}/templates/${template##*/}" 0644
done

if [[ "$SKIP_VENV" -eq 0 ]]; then
  if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    echo "==> Creating isolated faster-whisper virtualenv at ${VENV_DIR}..."
    python3 -m venv "$VENV_DIR"
    "${VENV_DIR}/bin/pip" install --upgrade pip
    "${VENV_DIR}/bin/pip" install -r "${REPO_DIR}/requirements.txt"
  elif [[ "$UPGRADE_VENV" -eq 1 ]]; then
    echo "==> Upgrading packages in ${VENV_DIR}..."
    "${VENV_DIR}/bin/pip" install --upgrade -r "${REPO_DIR}/requirements.txt"
  elif ! "${VENV_DIR}/bin/python" -c "import faster_whisper, numpy, google_auth_oauthlib, googleapiclient, keyring, secretstorage, markdown_it, weasyprint, bleak, cryptography" >/dev/null 2>&1; then
    echo "==> Installing missing packages into ${VENV_DIR}..."
    "${VENV_DIR}/bin/pip" install -r "${REPO_DIR}/requirements.txt"
  else
    echo "==> Existing faster-whisper virtualenv verified at ${VENV_DIR} (use --upgrade-venv to upgrade)."
  fi
fi

echo "==> Installing desktop entries and systemd user service..."
render_template "${REPO_DIR}/packaging/meeting-rec.desktop.in" "${APP_DIR}/meeting-rec.desktop"
render_template "${REPO_DIR}/packaging/meeting-rec-tray.desktop.in" "${AUTOSTART_DIR}/meeting-rec-tray.desktop"
render_template "${REPO_DIR}/packaging/meeting-rec-tray.service.in" "${SYSTEMD_USER_DIR}/meeting-rec-tray.service"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

if [[ "$SKIP_SHORTCUTS" -eq 0 ]]; then
  echo "==> Configuring desktop global shortcuts..."
  if configure_mate_shortcut "${BIN_DIR}/meeting-rec toggle" "<Control><Alt>r"; then
    configure_mate_shortcut "${BIN_DIR}/meeting-rec note-toggle" "<Control><Alt>n" || true
  else
    echo "Non-MATE desktop detected. Bind these commands manually in your DE keyboard settings:"
    echo "  Ctrl+Alt+R -> ${BIN_DIR}/meeting-rec toggle"
    echo "  Ctrl+Alt+N -> ${BIN_DIR}/meeting-rec note-toggle"
  fi
fi

if [[ "$SKIP_START" -eq 0 ]] && command -v systemctl >/dev/null 2>&1; then
  echo "==> Enabling and starting meeting-rec-tray.service..."
  if [[ -n "${DISPLAY:-}" ]]; then
    systemctl --user import-environment DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS >/dev/null 2>&1 || true
  fi
  systemctl --user daemon-reload
  systemctl --user enable meeting-rec-tray.service
  if [[ -n "${DISPLAY:-}" ]]; then
    systemctl --user restart meeting-rec-tray.service
    systemctl --user is-active --quiet meeting-rec-tray.service && echo "meeting-rec-tray.service is active (running)."
  else
    echo "No DISPLAY set in current shell; tray service enabled and will start on graphical login."
  fi
fi

if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
  echo ""
  echo "Note: ${BIN_DIR} is not in your current PATH. Add this to ~/.bashrc or ~/.profile:"
  echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
fi

echo ""
echo "MeetingRec Studio installed successfully!"
echo "  - Panel indicator: active in system tray"
echo "  - Studio UI:       ${BIN_DIR}/meeting-rec-ui (also in Applications menu)"
echo "  - Transcripts dir: ${TRANSCRIPTS_DIR}"
echo "  - Shortcuts:       Ctrl+Alt+R (Meeting: Mic+System) | Ctrl+Alt+N (Quick Note: Mic only)"
