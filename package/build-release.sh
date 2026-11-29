#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build globally deployable .deb package and portable Linux .tar.gz bundle in dist/.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="1.2.0"
PKG_NAME="victus-charge-guard"
DIST_DIR="$ROOT_DIR/dist"
STAGE_DEB="$ROOT_DIR/.build-deb"
STAGE_TAR="$ROOT_DIR/.build-tar"
STAGE_WIN="$ROOT_DIR/.build-win"

rm -rf "$STAGE_DEB" "$STAGE_TAR" "$STAGE_WIN"
mkdir -p "$DIST_DIR"

# --- 1. Build Debian (.deb) package ---
mkdir -p \
    "$STAGE_DEB/DEBIAN" \
    "$STAGE_DEB/usr/bin" \
    "$STAGE_DEB/usr/local/bin" \
    "$STAGE_DEB/usr/local/libexec" \
    "$STAGE_DEB/usr/share/$PKG_NAME" \
    "$STAGE_DEB/usr/share/applications" \
    "$STAGE_DEB/usr/share/polkit-1/actions" \
    "$STAGE_DEB/lib/systemd/system" \
    "$STAGE_DEB/usr/lib/systemd/system-sleep" \
    "$STAGE_DEB/etc/udev/rules.d"

cp -a "$ROOT_DIR/app" "$ROOT_DIR/backend" "$ROOT_DIR/driver" "$ROOT_DIR/system" "$STAGE_DEB/usr/share/$PKG_NAME/"
find "$STAGE_DEB/usr/share/$PKG_NAME" -name "__pycache__" -type d -exec rm -rf {} +

install -m 755 "$ROOT_DIR/backend/victus_charge_ctl.py" "$STAGE_DEB/usr/bin/victus-charge-ctl"
install -m 644 "$ROOT_DIR/backend/victus_wmi_win.py" "$STAGE_DEB/usr/bin/victus_wmi_win.py"
install -m 644 "$ROOT_DIR/backend/victus_power_tune.py" "$STAGE_DEB/usr/bin/victus_power_tune.py"
ln -sf "/usr/bin/victus-charge-ctl" "$STAGE_DEB/usr/local/bin/victus-charge-ctl"
install -m 755 "$ROOT_DIR/backend/victus-charge-guard-toggle" "$STAGE_DEB/usr/local/libexec/victus-charge-guard-toggle"

cat > "$STAGE_DEB/usr/bin/$PKG_NAME" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/victus-charge-guard/app/victus_charge_guard_gui.py "$@"
EOF
cat > "$STAGE_DEB/usr/bin/victus-voltguard-applet" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/victus-charge-guard/app/victus_power_applet.py "$@"
EOF
chmod 755 "$STAGE_DEB/usr/bin/$PKG_NAME" "$STAGE_DEB/usr/bin/victus-voltguard-applet"

cat > "$STAGE_DEB/usr/share/applications/$PKG_NAME.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus Charge Guard
Comment=Battery charge limit controller and live power input monitor
Exec=/usr/bin/victus-charge-guard
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;charge;limit;hp;victus;ac;power;
StartupNotify=true
EOF
cat > "$STAGE_DEB/usr/share/applications/victus-voltguard-applet.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Victus VoltGuard Tray Applet
Comment=Panel battery saver applet (80% Charge Guard, 60Hz, Power Saver, GPU status)
Exec=/usr/bin/victus-voltguard-applet
Icon=battery
Terminal=false
Categories=System;HardwareSettings;
Keywords=battery;tray;applet;power;saver;victus;
StartupNotify=false
EOF
chmod 644 "$STAGE_DEB/usr/share/applications/$PKG_NAME.desktop" "$STAGE_DEB/usr/share/applications/victus-voltguard-applet.desktop"

install -m 644 "$ROOT_DIR/system/$PKG_NAME.service" "$STAGE_DEB/lib/systemd/system/$PKG_NAME.service"
install -m 644 "$ROOT_DIR/system/$PKG_NAME.timer" "$STAGE_DEB/lib/systemd/system/$PKG_NAME.timer"
install -m 755 "$ROOT_DIR/system/$PKG_NAME-sleep" "$STAGE_DEB/usr/lib/systemd/system-sleep/$PKG_NAME"
install -m 644 "$ROOT_DIR/system/99-$PKG_NAME.rules" "$STAGE_DEB/etc/udev/rules.d/99-$PKG_NAME.rules"
install -m 644 "$ROOT_DIR/system/com.victus.chargeguard.policy" "$STAGE_DEB/usr/share/polkit-1/actions/com.victus.chargeguard.policy"

INSTALLED_KB=$(du -sk "$STAGE_DEB/usr" "$STAGE_DEB/lib" "$STAGE_DEB/etc" | awk '{s+=$1} END {print s}')

cat > "$STAGE_DEB/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Installed-Size: $INSTALLED_KB
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, policykit-1 | pkexec, systemd, udev
Recommends: dkms, build-essential, gir1.2-xapp-1.0 | gir1.2-ayatanaappindicator3-0.1
Maintainer: Victus Charge Guard Contributors <noreply@example.com>
Description: Battery charge limit controller and live power input monitor
 GTK3 desktop app and systemd controller for enforcing battery charge
 thresholds (75%-80% hysteresis) via kernel charge_behaviour or
 charge_control_end_threshold, with live AC/USB-PD power input telemetry
 and optional DKMS hp-wmi driver support for HP Victus 8DCD.
EOF

cat > "$STAGE_DEB/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
EOF
chmod 755 "$STAGE_DEB/DEBIAN/postinst"

cat > "$STAGE_DEB/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "remove" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now victus-charge-guard.timer >/dev/null 2>&1 || true
    systemctl stop victus-charge-guard.service >/dev/null 2>&1 || true
fi
EOF
chmod 755 "$STAGE_DEB/DEBIAN/prerm"

DEB_OUT="$DIST_DIR/${PKG_NAME}_${VERSION}_all.deb"
dpkg-deb --build --root-owner-group "$STAGE_DEB" "$DEB_OUT"

# --- 2. Build portable Linux .tar.gz release ---
BUNDLE_DIR="$STAGE_TAR/${PKG_NAME}-${VERSION}"
mkdir -p "$BUNDLE_DIR"
cp -a "$ROOT_DIR/app" "$ROOT_DIR/backend" "$ROOT_DIR/driver" "$ROOT_DIR/system" \
      "$ROOT_DIR/windows" "$ROOT_DIR/tests" "$ROOT_DIR/install.sh" "$ROOT_DIR/install-app.sh" \
      "$ROOT_DIR/quick-start.sh" "$ROOT_DIR/LICENSE" \
      "$ROOT_DIR/pyproject.toml" "$ROOT_DIR/README.md" "$BUNDLE_DIR/"
find "$BUNDLE_DIR" -name "__pycache__" -type d -exec rm -rf {} +
chmod +x "$BUNDLE_DIR/install.sh" "$BUNDLE_DIR/install-app.sh" "$BUNDLE_DIR/quick-start.sh"

TAR_OUT="$DIST_DIR/${PKG_NAME}-${VERSION}-linux.tar.gz"
tar -C "$STAGE_TAR" -czf "$TAR_OUT" "${PKG_NAME}-${VERSION}"

# --- 3. Build portable Windows 11 ZIP bundle ---
WIN_DIR="$STAGE_WIN/victus-voltguard-${VERSION}-windows"
mkdir -p "$WIN_DIR"
cp -a "$ROOT_DIR/app" "$ROOT_DIR/backend" "$ROOT_DIR/windows" \
      "$ROOT_DIR/LICENSE" "$ROOT_DIR/pyproject.toml" "$ROOT_DIR/README.md" "$WIN_DIR/"
find "$WIN_DIR" -name "__pycache__" -type d -exec rm -rf {} +

WIN_OUT="$DIST_DIR/victus-voltguard-${VERSION}-windows.zip"
if command -v zip >/dev/null 2>&1; then
    (cd "$STAGE_WIN" && zip -rq "$WIN_OUT" "victus-voltguard-${VERSION}-windows")
else
    python3 -c "import shutil; shutil.make_archive('${WIN_OUT%.zip}', 'zip', '$STAGE_WIN', 'victus-voltguard-${VERSION}-windows')"
fi

rm -rf "$STAGE_DEB" "$STAGE_TAR" "$STAGE_WIN"
echo "Built: $DEB_OUT"
echo "Built: $TAR_OUT"
echo "Built: $WIN_OUT"
