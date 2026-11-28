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
