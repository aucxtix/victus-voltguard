# ⚡ Victus VoltGuard

**Stop charging at 80% and run directly from your charger on Linux — with a single ON/OFF switch.**

Built for **HP Victus 15 (Board ID `8DCD`)** on **Linux Mint / Ubuntu** (and compatible with any Linux laptop exposing `charge_behaviour` or `charge_control_end_threshold`), **Victus VoltGuard** bridges consumer HP firmware limitations to a sleek GTK3 desktop app, CLI, and `systemd` controller.

---

## 🚀 Run the Whole App in One Command

Paste this single command into your Linux Mint / Ubuntu terminal — it checks dependencies, sets up the menu launcher, verifies your hardware, and opens the app:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/aucxtix/victus-voltguard/main/quick-start.sh)
```

Or clone and run in one command:

```bash
git clone https://github.com/aucxtix/victus-voltguard.git && cd victus-voltguard && ./quick-start.sh
```

> **First-time driver step:** Once the app opens, click **Install Hardware Driver & Service** (one-time admin prompt) to compile and load the DKMS `hp-wmi` kernel module. After that, toggling **ON / OFF** is instant!

### Other Easy Ways to Install (Linux Mint / Ubuntu)

- **Debian / Mint `.deb` Package (from [Releases](https://github.com/aucxtix/victus-voltguard/releases/latest)):**
  ```bash
  sudo apt install ./victus-charge-guard_1.1.0_all.deb
  victus-charge-guard
  ```
- **Portable Tarball Release:**
  ```bash
  tar -xzf victus-charge-guard-1.1.0-linux.tar.gz && cd victus-charge-guard-1.1.0 && sudo ./install.sh
  ```
- **Python Package (`pip`):**
  ```bash
  pip install .
  ```

---

## ✨ Features

- **Single ON / OFF Switch:** Turn the **80% Charge Limit (Direct AC Power)** on or off with one click — no terminal juggling required.
- **Direct AC Power Path (`inhibit-charge`):** At `≥ 80%` on AC, instructs the HP Embedded Controller (EC) to halt battery charging so your laptop draws power from the charger instead of cooking the battery at 100%.
- **Smart `75%–80%` Hysteresis Window:** Keeps current state between `76%–79%` and resumes charging at `≤ 75%` (customizable inside the app) so the charger never rapidly cycles at the boundary.
- **Live Power & Battery Telemetry:** Real-time **Battery %**, **Charging State**, **AC Source** (Mains AC / USB-C PD), **Power Input (W)**, **Hardware Mode**, **Voltage**, **Battery Health %**, and **Cycle Count**.
- **Event-Driven + Sleep-Safe:**
  - `udev` rule reacts immediately when you plug/unplug `ADP1`.
  - `systemd` 20-second timer keeps charge level bounded while plugged in.
  - `systemd-sleep` hook re-syncs policy immediately on wake from suspend/hibernate.
- **Zero-Friction PolicyKit Toggling:** Narrow root wrapper (`victus-charge-guard-toggle`) allows smooth passwordless ON/OFF switching for the active desktop user, while keeping driver install/uninstall admin-authenticated.
- **100% Reversible DKMS Driver:** Builds into `/updates/dkms` without overwriting your distro's stock `hp-wmi.ko.zst`. Clicking **Uninstall Driver** restores `auto` charging and reverts cleanly to the stock driver.

---

## 🛠️ Actual Problems Faced & How We Solved Them

Building this for an **HP Victus 15-fa2xxx (Board `8DCD`, BIOS `F.07`)** on **Linux Mint 22.3 (`Kernel 7.0.0-44-generic`)** uncovered several real hardware and kernel hurdles:

### 1. No Native Charge Threshold in BIOS or Linux Sysfs
- **Problem:** Unlike ThinkPads or HP business notebooks (ProBook/EliteBook), consumer HP Victus laptops do **not** expose `charge_control_end_threshold` in `/sys/class/power_supply/BAT0/`, and `/sys/class/firmware-attributes/hp-bioscfg/attributes/` only exposed `Sure_Start` and a broken `\016` entry. Generic tools like `tlp` failed immediately.
- **Solution:** Used the HP WMI command `0x2B` (`GBCO` read / `SBCO` write) inside a DKMS-packaged `hp-wmi` kernel module for board `8DCD`, exposing the standard Linux `power_supply` attribute `/sys/class/power_supply/BAT0/charge_behaviour` (`auto`, `inhibit-charge`, `force-discharge`).

### 2. Compile Failure on Linux Kernel `7.0.0-44-generic` (`ACPI_AC_CLASS` Undeclared)
- **Problem:** Upstream/community `hp-wmi.c` patches failed to compile against Ubuntu/Mint's HWE Kernel `7.0.0-44-generic` with:
  ```text
  error: ‘ACPI_AC_CLASS’ undeclared (first use in this function)
  ```
  because `ACPI_AC_CLASS` was refactored out of public ACPI headers in newer kernels.
- **Solution:** Added a clean compatibility guard in [driver/hp-wmi.c](driver/hp-wmi.c):
  ```c
  #ifndef ACPI_AC_CLASS
  #define ACPI_AC_CLASS "ac_adapter"
  #endif
  ```
  allowing `hp-wmi.ko` to compile with zero errors on both Kernel 7.0+ and older kernels.

### 3. Firmware Latches `inhibit-charge` Across Reboots & Lacks a Numeric Cap
- **Problem:** The HP EC only exposes a binary switch (`auto` vs `inhibit-charge`) rather than an automatic `80%` hardware cutoff — and worse, `inhibit-charge` persists in EC firmware across reboots even if the daemon is stopped.
- **Solution:** Built a `75%–80%` hysteresis controller in [backend/victus_charge_ctl.py](backend/victus_charge_ctl.py) AND programmed `disable` (and AC unplug) to **explicitly write `auto`** back to `charge_behaviour`, ensuring the battery is never left stuck unable to charge.

### 4. `udev` Event Storms vs. Instant Charger Reaction
- **Problem:** Listening to all `BAT0` udev `change` events fires constantly on every battery telemetry tick, whereas waiting solely for a timer feels sluggish when unplugging/plugging the charger.
- **Solution:** Scoped [system/99-victus-charge-guard.rules](system/99-victus-charge-guard.rules) strictly to `KERNEL=="ADP1"` for instantaneous AC plug/unplug response, paired with a lightweight 20-second `systemd` timer and a `systemd-sleep` wake hook.

### 5. Frozen GTK Threads & Password Fatigue on Toggle
- **Problem:** Running `pkexec` synchronously locks up GTK3 UI painting, and prompting for a password on every ON/OFF click ruins usability.
- **Solution:**
  - Split PolicyKit permissions in [system/com.victus.chargeguard.policy](system/com.victus.chargeguard.policy): `auth_admin_keep` for DKMS driver install/uninstall, and `allow_active=yes` strictly for the narrow `enable|disable` wrapper ([backend/victus-charge-guard-toggle](backend/victus-charge-guard-toggle)).
  - Executed privileged actions in a background thread streaming logs via `GLib.idle_add`, guarded by `_updating_ui` in `Gtk.Switch::state-set` so periodic 2-second refreshes never re-trigger toggles.

### 6. Missing `power_now` Telemetry Across Chargers
- **Problem:** Some adapters and USB-C PD ports don't populate `power_now`, showing blank wattage in UI monitors.
- **Solution:** Implemented layered power discovery (`power_now` → `current_now * voltage_now` → `hwmon*/power*_input` → USB-C PD `current_max * voltage_max`) so live power draw and negotiated PD wattage display cleanly.

---

## 📂 Project Structure

```text
victus-voltguard/
├── quick-start.sh                # One-command Mint/Ubuntu setup & launcher
├── install.sh                    # Global (/usr/local) or --user installer
├── install-app.sh                # Desktop menu entry helper
├── driver/
│   ├── hp-wmi.c                  # Patched hp-wmi driver (0x2B + Linux 7.0 fix)
│   ├── build-module.sh           # Kernel compiler auto-detection (GCC/Clang)
│   ├── dkms.conf                 # DKMS packaging (/updates/dkms)
│   └── Makefile
├── backend/
│   ├── victus_charge_ctl.py      # Controller CLI & DKMS manager
│   └── victus-charge-guard-toggle# Narrow root wrapper for PolicyKit toggle
├── app/
│   └── victus_charge_guard_gui.py# GTK3 desktop app (ON/OFF + telemetry)
├── system/
│   ├── victus-charge-guard.service
│   ├── victus-charge-guard.timer
│   ├── victus-charge-guard-sleep
│   ├── 99-victus-charge-guard.rules
│   └── com.victus.chargeguard.policy
├── package/
│   └── build-release.sh          # Builds .deb and .tar.gz releases
└── tests/
    └── test_victus_charge_guard.py
```

---

## 💻 CLI Reference

```bash
victus-charge-ctl status --json      # Inspect hardware, telemetry & guard state
sudo victus-charge-ctl enable        # Turn 80% Charge Guard ON immediately
sudo victus-charge-ctl disable       # Turn OFF and restore normal 100% charging
sudo victus-charge-ctl set-thresholds 75 80
sudo victus-charge-ctl uninstall-driver
```

## 🧪 Run Tests

```bash
python3 -m unittest discover -s tests -v
```

## ⚠️ Hardware & Firmware Notes

- **Tested Hardware:** HP Victus 15-fa2xxx, Board `8DCD`, BIOS `F.07`, Linux Mint 22.3, Kernel `7.0.0-44-generic` (Secure Boot disabled).
- **Secure Boot:** DKMS unsigned modules require Secure Boot disabled (or a configured MOK signing key).
- **Hybrid Power Under Heavy Gaming:** If combined CPU + GPU draw exceeds your AC adapter's wattage, the HP EC may still briefly draw supplemental battery power as a hardware safety mechanism.

## 📜 License

Licensed under **GPL-2.0-or-later** — see [LICENSE](LICENSE).
