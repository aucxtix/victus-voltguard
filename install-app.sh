#!/usr/bin/env bash
# Installs the desktop application menu entry for Victus Charge Guard (current user).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DESKTOP_DIR"

chmod +x "$APP_DIR/app/victus_charge_guard_gui.py" "$APP_DIR/backend/victus_charge_ctl.py" "$APP_DIR/backend/victus-charge-guard-toggle"

cat > "$DESKTOP_DIR/victus-charge-guard.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus Charge Guard
Comment=Toggle 80% battery charge limit and direct AC power mode
Exec=/usr/bin/python3 "$APP_DIR/app/victus_charge_guard_gui.py"
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;charge;limit;hp;victus;ac;
StartupNotify=true
EOF

chmod +x "$DESKTOP_DIR/victus-charge-guard.desktop"
echo "Desktop launcher installed at: $DESKTOP_DIR/victus-charge-guard.desktop"
