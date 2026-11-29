#!/usr/bin/env bash
# Installs the desktop application menu entry for Victus Charge Guard (current user).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
mkdir -p "$DESKTOP_DIR" "$AUTOSTART_DIR"

chmod +x "$APP_DIR/app/victus_charge_guard_gui.py" "$APP_DIR/app/victus_power_applet.py" "$APP_DIR/backend/victus_charge_ctl.py" "$APP_DIR/backend/victus-charge-guard-toggle"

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

cat > "$DESKTOP_DIR/victus-voltguard-applet.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus VoltGuard Tray Applet
Comment=Panel battery saver applet (80% Charge Guard, 60Hz, Power Saver, GPU status)
Exec=/usr/bin/python3 "$APP_DIR/app/victus_power_applet.py"
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;tray;applet;power;saver;victus;
StartupNotify=false
EOF

cp "$DESKTOP_DIR/victus-voltguard-applet.desktop" "$AUTOSTART_DIR/victus-voltguard-applet.desktop"
chmod +x "$DESKTOP_DIR/victus-charge-guard.desktop" "$DESKTOP_DIR/victus-voltguard-applet.desktop" "$AUTOSTART_DIR/victus-voltguard-applet.desktop"
echo "Desktop launchers installed at: $DESKTOP_DIR and autostart enabled."
