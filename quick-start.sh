#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One-command setup & launcher for Victus VoltGuard (Linux Mint / Ubuntu / Debian).
set -euo pipefail

REPO_URL="${VCG_REPO_URL:-https://github.com/aucxtix/victus-voltguard.git}"
TARGET_DIR="${VCG_INSTALL_DIR:-$HOME/victus-voltguard}"

GLOBAL_INSTALL=0
LAUNCH_GUI=1
for arg in "$@"; do
    case "$arg" in
        --global) GLOBAL_INSTALL=1 ;;
        --no-gui) LAUNCH_GUI=0 ;;
        -h|--help)
            cat <<EOF
Usage: ./quick-start.sh [--global] [--no-gui]
  --global   Install system-wide to /usr/local/bin and /usr/share/victus-charge-guard (uses sudo)
  --no-gui   Install dependencies and launchers without opening the GUI window
EOF
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 2
            ;;
    esac
done

# Bootstrap if piped via curl/bash outside the cloned repository.
SCRIPT_PATH="${BASH_SOURCE[0]:-}"
SCRIPT_DIR=""
if [[ -n "$SCRIPT_PATH" && -e "$SCRIPT_PATH" ]]; then
    SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
fi

if [[ -z "$SCRIPT_DIR" || ! -f "$SCRIPT_DIR/app/victus_charge_guard_gui.py" || ! -f "$SCRIPT_DIR/driver/hp-wmi.c" ]]; then
    echo "==> Bootstrapping Victus VoltGuard into $TARGET_DIR..."
    if ! command -v git >/dev/null 2>&1; then
        echo "==> Installing git first..."
        sudo apt-get update && sudo apt-get install -y git
    fi
    if [[ -d "$TARGET_DIR/.git" ]]; then
        git -C "$TARGET_DIR" pull --ff-only
    else
        git clone "$REPO_URL" "$TARGET_DIR"
    fi
    exec bash "$TARGET_DIR/quick-start.sh" "$@"
fi

echo "==> Checking Linux Mint / Ubuntu dependencies..."
MISSING_PKGS=()

check_cmd() {
    command -v "$1" >/dev/null 2>&1 || MISSING_PKGS+=("$2")
}

check_cmd python3 python3
check_cmd dkms dkms
check_cmd gcc build-essential
check_cmd make build-essential
check_cmd pkexec policykit-1
check_cmd git git

if ! python3 -c "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
    MISSING_PKGS+=(python3-gi gir1.2-gtk-3.0)
fi

KVER="$(uname -r)"
if [[ ! -r "/lib/modules/$KVER/build/include/config/auto.conf" ]]; then
    MISSING_PKGS+=("linux-headers-$KVER")
fi

if (( ${#MISSING_PKGS[@]} > 0 )); then
    # Deduplicate package list
    mapfile -t UNIQUE_PKGS < <(printf '%s\n' "${MISSING_PKGS[@]}" | awk '!seen[$0]++')
    if command -v apt-get >/dev/null 2>&1; then
        echo "==> Installing missing packages: ${UNIQUE_PKGS[*]}"
        sudo apt-get update
        sudo apt-get install -y "${UNIQUE_PKGS[@]}"
    else
        echo "Missing dependencies: ${UNIQUE_PKGS[*]} (non-APT distro detected; install them manually)." >&2
        exit 1
    fi
fi

echo "==> Registering desktop launcher & CLI wrappers..."
if (( GLOBAL_INSTALL == 1 )); then
    sudo "$SCRIPT_DIR/install.sh"
else
    "$SCRIPT_DIR/install.sh" --user
fi

echo "==> Running quick verification..."
python3 "$SCRIPT_DIR/app/victus_charge_guard_gui.py" --check

if (( LAUNCH_GUI == 1 )); then
    if [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]]; then
        echo "==> Launching Victus Charge Guard..."
        exec python3 "$SCRIPT_DIR/app/victus_charge_guard_gui.py"
    else
        echo "No graphical display detected. Run later with: python3 $SCRIPT_DIR/app/victus_charge_guard_gui.py"
    fi
fi
