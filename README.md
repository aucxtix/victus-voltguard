# ⚡ Victus VoltGuard

**Stop charging at 80% and run directly from your charger on both Linux (Mint / Ubuntu) and Windows 11 — with a single ON/OFF switch.**

Built for **HP Victus 15** (tested on **Board ID `8DCD`, BIOS `F.07`**), **Victus VoltGuard** bridges consumer HP firmware limitations to a sleek desktop toggle app, CLI, and automated background controller across both OSes.

---

## 🚀 Run & Install in One Command

### 🐧 Linux Mint / Ubuntu
```bash
bash <(curl -fsSL https://raw.githubusercontent.com/aucxtix/victus-voltguard/main/quick-start.sh)
```
*(Checks dependencies, sets up the menu launcher, verifies hardware, and opens the GTK3 app. Inside the app, click **Install Hardware Driver & Service** once.)*

### 🪟 Windows 11 (PowerShell)
```powershell
irm https://raw.githubusercontent.com/aucxtix/victus-voltguard/main/windows/install.ps1 | iex
```
*(Auto-elevates UAC, installs Python 3.12 via `winget` if missing, compiles the native `.NET` `VictusWmiBridge.exe`, registers the background Windows Scheduled Task for boot/AC/wake triggers, creates Desktop & Start Menu shortcuts, and launches the app!)*

### 📦 Pre-Built Release Downloads ([Releases](https://github.com/aucxtix/victus-voltguard/releases/latest))
- **Linux Mint / Ubuntu / Debian (`.deb`):**
  ```bash
  sudo apt install ./victus-charge-guard_1.2.0_all.deb
  victus-charge-guard
  ```
- **Windows 11 Portable Bundle (`.zip`):** Extract `victus-voltguard-1.2.0-windows.zip` and double-click **`windows\quick-start.bat`**.
- **Linux Portable Tarball (`.tar.gz`):** Extract and run `sudo ./install.sh` (or `./install.sh --user`).

---

## ✨ Features

- **Cross-Platform (Linux & Windows 11):**
  - **Linux:** DKMS-packaged `hp-wmi` kernel module (`0x2B` `GBCO`/`SBCO`) + `systemd` 20s timer + `ADP1` `udev` rule + `systemd-sleep` wake hook + PolicyKit + GTK3 UI. (Also supports standard kernel `charge_behaviour` / `charge_control_end_threshold` on non-HP laptops.)
  - **Windows 11:** Direct `root\wmi:hpqBIntM` (`0x2B` `GBCC`/`SBCC`) via compiled `.NET` `VictusWmiBridge.exe` (with PowerShell CIM fallback) + `SYSTEM` Scheduled Task triggered on boot, every 1 min, on AC plug/unplug (`Kernel-Power` Event 105), and on wake (`Power-Troubleshooter` Event 1) + dark-themed Tkinter UI.
- **Single ON / OFF Switch:** Turn the **80% Charge Limit (Direct AC Power)** on or off with one click.
- **Direct AC Power Path (`inhibit-charge`):** At `≥ 80%` on AC, halts battery charging so your laptop draws power directly from the charger instead of sitting at 100%.
- **Smart `75%–80%` Hysteresis Window:** Keeps current state between `76%–79%` and resumes charging at `≤ 75%` (customizable in the app) to avoid rapid charge cycling.
- **Live Power & Battery Telemetry:** Battery %, Charging State, AC Source (Mains AC / USB-C PD), Power Input (W), Hardware Mode, Voltage, Battery Health %, and Cycle Count.
- **100% Reversible:** Cleanly restores `auto` charging on disable or uninstall.

---

## 🛠️ Actual Problems Faced & How We Solved Them

1. **No Native 80% Cap in Consumer HP Victus BIOS / Linux Sysfs:**
   - **Problem:** `BAT0` lacked `charge_control_end_threshold` and `hp-bioscfg` exposed only `Sure_Start`/malformed attributes.
   - **Solution:** Bridged HP WMI `0x2B` (`GBCO`/`SBCO` on Linux via DKMS `hp-wmi`; `hpqBIntM` `GBCC`/`SBCC` on Windows 11 via `hpqBIOSInt4`/`hpqBIOSInt0`).
2. **Linux Kernel `7.0.0-44-generic` Compile Failure (`ACPI_AC_CLASS` Undeclared):**
   - **Solution:** Added an `#ifndef ACPI_AC_CLASS` compatibility guard (`"ac_adapter"`) in [driver/hp-wmi.c](driver/hp-wmi.c).
3. **EC Firmware Latches `inhibit-charge` Across Reboots:**
   - **Solution:** `disable` and AC-unplug events explicitly write `auto` back to firmware so charging is never left stuck off.
4. **Smooth GTK3 `Gtk.Switch` Animation Glitch on Linux Mint (`Mint-Y-Dark-Aqua`):**
   - **Problem:** Returning `True` from `state-set` and immediately calling `set_sensitive(False)` mid-200ms CSS slide caused `active`/`state` desync and grey flicker.
   - **Solution:** Sync both `get_active()` and `get_state()` in `refresh_status()` and keep the switch sensitive during sub-150ms PolicyKit toggles.
5. **Windows 11 Zero-Dependency Execution & Instant AC/Wake Triggers:**
   - **Solution:** Used Windows 11's built-in `.NET Framework 4.x csc.exe` to compile `VictusWmiBridge.exe` (with PowerShell fallback), standard `tkinter` UI (with `ShellExecuteExW` UAC waiting), and Task Scheduler XML subscribing directly to `Kernel-Power` Event 105 and `Power-Troubleshooter` Event 1.

---

## 📂 Project Structure

```text
victus-voltguard/
├── quick-start.sh                 # One-command Linux Mint / Ubuntu setup & launcher
├── install.sh                     # Global (/usr/local) or --user Linux installer
├── driver/                        # Linux DKMS hp-wmi driver (0x2B + Kernel 7.0 fix)
├── backend/
│   ├── victus_charge_ctl.py       # Unified Linux & Windows 11 CLI / hysteresis engine
│   ├── victus_wmi_win.py          # Windows 11 WMI, UAC ShellExecuteExW & Task XML
│   └── victus-charge-guard-toggle # Narrow Linux PolicyKit toggle wrapper
├── app/
│   ├── victus_charge_guard_gui.py # Unified launcher (GTK3 on Linux, Tkinter on Win11)
│   └── victus_win_gui.py          # Windows 11 dark-slate Tkinter GUI
├── windows/
│   ├── VictusWmiBridge.cs         # Native .NET WMI 0x2B + battery telemetry bridge
│   ├── install.ps1                # One-command Windows 11 installer & UAC bootstrap
│   ├── uninstall.ps1              # Clean Windows 11 uninstaller (restores auto charge)
│   └── quick-start.bat            # Double-click Windows 11 launcher
├── system/                        # systemd timer/service/sleep hook, udev, PolicyKit
├── package/build-release.sh       # Builds .deb, Linux .tar.gz, and Windows .zip
└── tests/test_victus_charge_guard.py
```

---

## 🧪 Run Tests

```bash
python3 -m unittest discover -s tests -v
```

## 📜 License

Licensed under **GPL-2.0-or-later** — see [LICENSE](LICENSE).
