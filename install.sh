#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Global installer for Victus Charge Guard (system-wide or current user).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${1:-}" == "--user" ]] || [[ "$(id -u)" -ne 0 ]]; then
    DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
    BIN_DIR="${HOME}/.local/bin"
    mkdir -p "$DESKTOP_DIR" "$AUTOSTART_DIR" "$BIN_DIR"
    chmod +x "$APP_DIR/app/victus_charge_guard_gui.py" "$APP_DIR/app/victus_power_applet.py" "$APP_DIR/backend/victus_charge_ctl.py" "$APP_DIR/backend/victus-charge-guard-toggle"

    cat > "$BIN_DIR/victus-charge-guard" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$APP_DIR/app/victus_charge_guard_gui.py" "\$@"
EOF
    cat > "$BIN_DIR/victus-voltguard-applet" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$APP_DIR/app/victus_power_applet.py" "\$@"
EOF
    cat > "$BIN_DIR/victus-charge-ctl" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$APP_DIR/backend/victus_charge_ctl.py" "\$@"
EOF
    chmod +x "$BIN_DIR/victus-charge-guard" "$BIN_DIR/victus-voltguard-applet" "$BIN_DIR/victus-charge-ctl"

    cat > "$DESKTOP_DIR/victus-charge-guard.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus Charge Guard
Comment=Battery charge limit controller and live power input monitor
Exec=/usr/bin/python3 "$APP_DIR/app/victus_charge_guard_gui.py"
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;charge;limit;hp;victus;ac;power;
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
    echo "Installed for current user ($BIN_DIR + $DESKTOP_DIR + autostart)."
    exit 0
fi

# System-wide global installation (root)
SHARE_DIR="/usr/share/victus-charge-guard"
rm -rf "$SHARE_DIR"
mkdir -p "$SHARE_DIR"
cp -a "$APP_DIR/app" "$APP_DIR/backend" "$APP_DIR/driver" "$APP_DIR/system" "$SHARE_DIR/"
install -m 755 "$APP_DIR/backend/victus_charge_ctl.py" /usr/local/bin/victus-charge-ctl
install -m 644 "$APP_DIR/backend/victus_wmi_win.py" /usr/local/bin/victus_wmi_win.py
install -m 644 "$APP_DIR/backend/victus_power_tune.py" /usr/local/bin/victus_power_tune.py
install -m 755 "$APP_DIR/backend/victus-charge-guard-toggle" /usr/local/libexec/victus-charge-guard-toggle

cat > /usr/local/bin/victus-charge-guard <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/victus-charge-guard/app/victus_charge_guard_gui.py "$@"
EOF
cat > /usr/local/bin/victus-voltguard-applet <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/victus-charge-guard/app/victus_power_applet.py "$@"
EOF
chmod 755 /usr/local/bin/victus-charge-guard /usr/local/bin/victus-voltguard-applet

cat > /usr/share/applications/victus-charge-guard.desktop <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus Charge Guard
Comment=Battery charge limit controller and live power input monitor
Exec=/usr/local/bin/victus-charge-guard
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;charge;limit;hp;victus;ac;power;
StartupNotify=true
EOF

install -Dm644 "$APP_DIR/system/victus-charge-guard.service" /etc/systemd/system/victus-charge-guard.service
install -Dm644 "$APP_DIR/system/victus-charge-guard.timer" /etc/systemd/system/victus-charge-guard.timer
install -Dm755 "$APP_DIR/system/victus-charge-guard-sleep" /usr/lib/systemd/system-sleep/victus-charge-guard
install -Dm644 "$APP_DIR/system/99-victus-charge-guard.rules" /etc/udev/rules.d/99-victus-charge-guard.rules
install -Dm644 "$APP_DIR/system/com.victus.chargeguard.policy" /usr/share/polkit-1/actions/com.victus.chargeguard.policy

if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload || true
fi
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications || true
fi

echo "Victus Charge Guard installed globally to /usr/local/bin and /usr/share/victus-charge-guard."
