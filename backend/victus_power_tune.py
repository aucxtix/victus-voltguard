#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Power diagnostics, tuning, and hardware-safe helpers for Victus VoltGuard Applet."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

WIN_POWER_SCHEMES = {
    "power-saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
}


def is_windows() -> bool:
    forced = os.environ.get("VCG_FORCE_PLATFORM")
    if forced:
        return forced == "win32"
    return sys.platform == "win32"

APPLET_CONFIG_PATH = Path(
    os.environ.get(
        "VCG_APPLET_CONFIG",
        str(Path.home() / ".config" / "victus-voltguard" / "applet.json"),
    )
)
PCI_ROOT = Path(os.environ.get("VCG_PCI_ROOT", "/sys/bus/pci/devices"))

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=False)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_applet_prefs(path: Path = APPLET_CONFIG_PATH) -> dict[str, Any]:
    """Read user preferences for the tray applet."""
    prefs: dict[str, Any] = {
        "auto_battery_saver": False,
        "ac_profile": "balanced",
        "ac_rate": 144,
        "battery_rate": 60,
    }
    raw = _read_text(path)
    if not raw:
        return prefs
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            prefs.update(parsed)
    except json.JSONDecodeError:
        pass
    return prefs


def write_applet_prefs(prefs: dict[str, Any], path: Path = APPLET_CONFIG_PATH) -> None:
    """Atomically save tray applet preferences."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def parse_xrandr_edp(raw_output: str) -> dict[str, Any]:
    """Parse `xrandr --current` output to find the internal eDP panel, mode, and rates."""
    current_output: str | None = None
    best_mode: str | None = None
    current_rate: float | None = None
    rates: list[float] = []

    for line in raw_output.splitlines():
        if not line.startswith((" ", "\t")):
            m = re.match(r"^(\S+)\s+connected\b", line)
            if m and m.group(1).startswith(("eDP", "LVDS", "DSI")):
                current_output = m.group(1)
                best_mode = None
                current_rate = None
                rates = []
            elif current_output and m is None:
                # Reached next output header after our eDP block
                break
            elif current_output:
                break
            continue

        if current_output is None:
            continue

        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split()
        mode_name = parts[0]
        if not re.match(r"^\d+x\d+$", mode_name):
            continue

        mode_rates: list[float] = []
        mode_current: float | None = None
        for tok in parts[1:]:
            is_cur = "*" in tok
            cleaned = tok.replace("*", "").replace("+", "")
            try:
                val = float(cleaned)
            except ValueError:
                continue
            if val not in mode_rates:
                mode_rates.append(val)
            if is_cur:
                mode_current = val

        if mode_current is not None or best_mode is None:
            best_mode = mode_name
            rates = sorted(mode_rates)
            if mode_current is not None:
                current_rate = mode_current

    return {
        "output": current_output,
        "mode": best_mode,
        "current_rate": current_rate,
        "available_rates": rates,
    }


def _win_display_info(target_hz: int | None = None) -> dict[str, Any]:
    """Query or switch Windows primary display refresh rate via user32 DEVMODEW."""
    if sys.platform != "win32":
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}

    from ctypes import wintypes

    class DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32),
            ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD),
            ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD),
            ("dmFields", wintypes.DWORD),
            ("dmPositionX", ctypes.c_long),
            ("dmPositionY", ctypes.c_long),
            ("dmDisplayOrientation", wintypes.DWORD),
            ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short),
            ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short),
            ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short),
            ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD),
            ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD),
            ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD),
            ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD),
            ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD),
            ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD),
            ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD),
            ("dmPanningHeight", wintypes.DWORD),
        ]

    ENUM_CURRENT_SETTINGS = -1
    DM_DISPLAYFREQUENCY = 0x00400000
    CDS_UPDATEREGISTRY = 0x00000001
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]

    cur = DEVMODEW()
    cur.dmSize = ctypes.sizeof(DEVMODEW)
    if not user32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(cur)):
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}

    cur_w, cur_h = cur.dmPelsWidth, cur.dmPelsHeight
    rates: set[float] = set()
    idx = 0
    probe = DEVMODEW()
    probe.dmSize = ctypes.sizeof(DEVMODEW)
    while user32.EnumDisplaySettingsW(None, idx, ctypes.byref(probe)):
        if probe.dmPelsWidth == cur_w and probe.dmPelsHeight == cur_h and probe.dmDisplayFrequency > 1:
            rates.add(float(probe.dmDisplayFrequency))
        idx += 1

    if target_hz is not None:
        if not rates:
            raise RuntimeError("No display modes available.")
        chosen = min(rates, key=lambda r: abs(r - target_hz))
        if abs(chosen - target_hz) > 5:
            raise RuntimeError(f"Refresh rate {target_hz} Hz not available (available: {sorted(rates)}).")
        cur.dmFields = DM_DISPLAYFREQUENCY
        cur.dmDisplayFrequency = int(round(chosen))
        rc = user32.ChangeDisplaySettingsW(ctypes.byref(cur), CDS_UPDATEREGISTRY)
        if rc != 0:
            raise RuntimeError(f"ChangeDisplaySettingsW failed with code {rc}")
        return {"output": "Primary", "mode": f"{cur_w}x{cur_h}", "current_rate": chosen, "available_rates": sorted(rates)}

    return {
        "output": "Primary",
        "mode": f"{cur_w}x{cur_h}",
        "current_rate": float(cur.dmDisplayFrequency),
        "available_rates": sorted(rates),
    }


def get_display_state(runner: Runner = default_runner) -> dict[str, Any]:
    """Return internal display output, mode, current Hz, and available Hz."""
    if is_windows():
        win_disp = os.environ.get("VCG_WIN_DISPLAY_JSON")
        if win_disp:
            return json.loads(Path(win_disp).read_text(encoding="utf-8"))
        return _win_display_info()
    if not shutil.which("xrandr"):
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}
    res = runner(["xrandr", "--current"])
    if res.returncode != 0:
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}
    return parse_xrandr_edp(res.stdout)


def set_display_rate(target_hz: int, runner: Runner = default_runner) -> str:
    """Switch internal display refresh rate to nearest matching target_hz (e.g. 60 or 144)."""
    if is_windows():
        if os.environ.get("VCG_WIN_DISPLAY_JSON"):
            info = get_display_state(runner=runner)
            rates = info["available_rates"]
            chosen = min(rates, key=lambda r: abs(r - target_hz))
            if abs(chosen - target_hz) > 5:
                raise RuntimeError(f"Refresh rate {target_hz} Hz not available.")
            info["current_rate"] = chosen
            Path(os.environ["VCG_WIN_DISPLAY_JSON"]).write_text(json.dumps(info), encoding="utf-8")
            return f"Display Primary set to {round(chosen)} Hz"
        res_info = _win_display_info(target_hz=target_hz)
        return f"Display {res_info['output']} set to {round(res_info['current_rate'])} Hz"

    info = get_display_state(runner=runner)
    out = info["output"]
    mode = info["mode"]
    rates = info["available_rates"]
    if not out or not mode or not rates:
        raise RuntimeError("No internal eDP display found via xrandr.")

    chosen = min(rates, key=lambda r: abs(r - target_hz))
    if abs(chosen - target_hz) > 5:
        raise RuntimeError(f"Refresh rate {target_hz} Hz not available (available: {rates}).")

    res = runner(["xrandr", "--output", out, "--mode", mode, "--rate", f"{chosen:.2f}"])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"xrandr failed ({res.returncode})")
    return f"Display {out} set to {round(chosen)} Hz"


def _parse_powercfg_list(raw: str) -> tuple[str | None, dict[str, str]]:
    """Parse `powercfg /list` into (active_profile, {profile_name: guid})."""
    active: str | None = None
    mapping: dict[str, str] = {}
    for line in raw.splitlines():
        m = re.search(r"GUID:\s*([0-9a-fA-F-]+)\s*\(([^)]+)\)\s*(\*?)", line)
        if not m:
            continue
        guid, name, star = m.group(1).lower(), m.group(2).strip().lower(), m.group(3)
        norm: str | None = None
        if "saver" in name or guid == WIN_POWER_SCHEMES["power-saver"]:
            norm = "power-saver"
        elif "balanced" in name or guid == WIN_POWER_SCHEMES["balanced"]:
            norm = "balanced"
        elif "high performance" in name or "ultimate" in name or guid == WIN_POWER_SCHEMES["performance"]:
            norm = "performance"
        if norm:
            mapping[norm] = guid
            if star == "*":
                active = norm
    return active, mapping


def get_power_profile(runner: Runner = default_runner) -> tuple[str | None, list[str]]:
    """Return (active_profile, available_profiles) from powerprofilesctl or Windows powercfg."""
    if is_windows():
        if not shutil.which("powercfg") and not os.environ.get("VCG_WIN_POWERCFG_MOCK"):
            return None, []
        lst = runner(["powercfg", "/list"])
        if lst.returncode != 0:
            return None, []
        active, mapping = _parse_powercfg_list(lst.stdout)
        avail = [p for p in ("power-saver", "balanced", "performance") if p in mapping]
        return active, avail

    if not shutil.which("powerprofilesctl"):
        return None, []
    cur = runner(["powerprofilesctl", "get"])
    active = cur.stdout.strip() if cur.returncode == 0 and cur.stdout.strip() else None

    lst = runner(["powerprofilesctl", "list"])
    available: list[str] = []
    if lst.returncode == 0:
        for line in lst.stdout.splitlines():
            m = re.match(r"^\s*\*?\s*(power-saver|balanced|performance)\s*:\s*$", line)
            if m and m.group(1) not in available:
                available.append(m.group(1))
    return active, available


def set_power_profile(profile: str, runner: Runner = default_runner) -> str:
    """Switch power profile on Linux (powerprofilesctl) or Windows 11 (powercfg)."""
    if profile not in ("power-saver", "balanced", "performance"):
        raise ValueError(f"Invalid power profile: {profile}")

    if is_windows():
        lst = runner(["powercfg", "/list"])
        _, mapping = _parse_powercfg_list(lst.stdout if lst.returncode == 0 else "")
        guid = mapping.get(profile) or WIN_POWER_SCHEMES[profile]
        res = runner(["powercfg", "/setactive", guid])
        if res.returncode != 0:
            # Create standard scheme from built-in alias if hidden on Modern Standby systems
            runner(["powercfg", "/duplicatescheme", guid])
            res = runner(["powercfg", "/setactive", guid])
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or f"powercfg /setactive failed ({res.returncode})")
        return f"Power plan set to {profile}"

    if not shutil.which("powerprofilesctl"):
        raise RuntimeError("powerprofilesctl is not installed.")
    res = runner(["powerprofilesctl", "set", profile])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"powerprofilesctl failed ({res.returncode})")
    return f"Power profile set to {profile}"


def get_nvidia_gpu_state(runner: Runner = default_runner) -> dict[str, Any]:
    """Read NVIDIA GPU PRIME mode and PCI D-state via sysfs without waking sleeping dGPU."""
    if is_windows():
        return {
            "present": False,
            "pci_addr": None,
            "prime_mode": None,
            "power_state": None,
            "runtime_status": None,
            "power_control": None,
            "gpu_watts": None,
        }
    prime_mode: str | None = None
    if shutil.which("prime-select"):
        res = runner(["prime-select", "query"])
        if res.returncode == 0 and res.stdout.strip():
            prime_mode = res.stdout.strip()

    pci_addr: str | None = None
    power_state: str | None = None
    runtime_status: str | None = None
    power_control: str | None = None

    if PCI_ROOT.is_dir():
        for dev in sorted(PCI_ROOT.iterdir()):
            cls = _read_text(dev / "class") or ""
            vendor = _read_text(dev / "vendor") or ""
            if cls.startswith("0x03") and vendor.lower() == "0x10de":
                pci_addr = dev.name
                power_state = _read_text(dev / "power_state")
                runtime_status = _read_text(dev / "power" / "runtime_status")
                power_control = _read_text(dev / "power" / "control")
                break

    # Only query nvidia-smi if GPU is already awake (D0 + active); never wake a D3cold GPU!
    gpu_watts: float | None = None
    if power_state == "D0" and runtime_status == "active" and shutil.which("nvidia-smi"):
        res = runner(
            ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"]
        )
        if res.returncode == 0 and res.stdout.strip():
            try:
                gpu_watts = round(float(res.stdout.strip().splitlines()[0]), 1)
            except ValueError:
                pass

    return {
        "present": pci_addr is not None,
        "pci_addr": pci_addr,
        "prime_mode": prime_mode,
        "power_state": power_state,
        "runtime_status": runtime_status,
        "power_control": power_control,
        "gpu_watts": gpu_watts,
    }


def is_hidamari_installed(runner: Runner = default_runner) -> bool:
    """Return True if Hidamari (Flatpak or native) is installed."""
    if is_windows():
        return False
    if shutil.which("hidamari"):
        return True
    if shutil.which("flatpak"):
        res = runner(["flatpak", "info", "io.github.jeffshee.Hidamari"])
        return res.returncode == 0
    return False


def is_hidamari_running(runner: Runner = default_runner) -> bool:
    """Return True if a Hidamari video wallpaper player process is active."""
    if is_windows():
        return False
    res = runner(["pgrep", "-f", "hidamari-player|hidamari-server"])
    return res.returncode == 0


def set_hidamari_running(running: bool, runner: Runner = default_runner) -> str:
    """Stop or start Hidamari live wallpaper cleanly."""
    if not running:
        runner(["pkill", "-TERM", "-f", "hidamari-player|hidamari-server|/app/bin/hidamari"])
        return "Hidamari live wallpaper paused"

    if is_hidamari_running(runner=runner):
        return "Hidamari live wallpaper already running"

    if shutil.which("flatpak"):
        subprocess.Popen(
            ["flatpak", "run", "io.github.jeffshee.Hidamari"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return "Hidamari live wallpaper started"
    if shutil.which("hidamari"):
        subprocess.Popen(
            ["hidamari"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return "Hidamari live wallpaper started"
    raise RuntimeError("Hidamari is not installed.")


def enable_true_battery_saver(
    ctl_module: Any,
    runner: Runner = default_runner,
    battery_rate: int = 60,
) -> list[str]:
    """Apply safe, reversible battery saver stack (power-saver + 60Hz + pause Hidamari)."""
    actions: list[str] = []

    active_prof, avail_prof = get_power_profile(runner=runner)
    if "power-saver" in avail_prof and active_prof != "power-saver":
        actions.append(set_power_profile("power-saver", runner=runner))

    disp = get_display_state(runner=runner)
    if disp["output"] and disp["current_rate"] and abs(disp["current_rate"] - battery_rate) > 5:
        if any(abs(r - battery_rate) <= 5 for r in disp["available_rates"]):
            try:
                actions.append(set_display_rate(battery_rate, runner=runner))
            except RuntimeError as exc:
                actions.append(f"Display Hz unchanged ({exc})")

    if is_hidamari_running(runner=runner):
        actions.append(set_hidamari_running(False, runner=runner))

    # Enable Charge Guard if driver is ready and not yet active
    st = ctl_module.get_status()
    if st.get("charge_control_ready") and not st.get("feature_enabled"):
        if is_windows() or (hasattr(os, "geteuid") and os.geteuid() == 0):
            ctl_module.enable_guard()
            actions.append("80% Charge Guard enabled")
        else:
            toggle = ctl_module.get_installed_toggle()
            if toggle is not None and shutil.which("pkexec"):
                res = runner(["pkexec", str(toggle), "enable"])
                if res.returncode == 0:
                    actions.append("80% Charge Guard enabled")
                else:
                    actions.append("Charge Guard toggle skipped (auth cancelled)")

    if not actions:
        actions.append("True Battery Saver already active")
    return actions


def restore_ac_profile(
    profile: str = "balanced",
    ac_rate: int = 144,
    runner: Runner = default_runner,
) -> list[str]:
    """Restore higher refresh rate and balanced/performance profile on AC."""
    actions: list[str] = []
    active_prof, avail_prof = get_power_profile(runner=runner)
    if profile in avail_prof and active_prof != profile:
        actions.append(set_power_profile(profile, runner=runner))

    disp = get_display_state(runner=runner)
    if disp["output"] and disp["current_rate"] and abs(disp["current_rate"] - ac_rate) > 5:
        if any(abs(r - ac_rate) <= 5 for r in disp["available_rates"]):
            try:
                actions.append(set_display_rate(ac_rate, runner=runner))
            except RuntimeError as exc:
                actions.append(f"Display Hz unchanged ({exc})")

    if not actions:
        actions.append("AC profile already active")
    return actions


def collect_power_diagnostics(ctl_module: Any, runner: Runner = default_runner) -> dict[str, Any]:
    """Collect unified battery, Charge Guard, profile, display, GPU, and Hidamari snapshot."""
    st = ctl_module.get_status()
    prof, avail_profs = get_power_profile(runner=runner)
    disp = get_display_state(runner=runner)
    gpu = get_nvidia_gpu_state(runner=runner)
    hidamari_run = is_hidamari_running(runner=runner)

    is_saver = (
        prof == "power-saver"
        and (disp["current_rate"] is None or disp["current_rate"] <= 65)
        and not hidamari_run
    )

    warnings: list[str] = []
    if gpu.get("prime_mode") == "nvidia":
        w_txt = f" ({gpu['gpu_watts']} W)" if gpu.get("gpu_watts") is not None else ""
        warnings.append(f"NVIDIA PRIME is 'nvidia' — dGPU stays in {gpu.get('power_state')}{w_txt}")
    if hidamari_run:
        warnings.append("Hidamari live wallpaper is running on GPU/CPU")
    if disp.get("current_rate") and disp["current_rate"] > 65:
        warnings.append(f"Display running at {round(disp['current_rate'])} Hz")
    if prof == "performance" and not st.get("ac_online"):
        warnings.append("Power profile is 'performance' on battery")

    return {
        "ctl": st,
        "power_profile": prof,
        "available_profiles": avail_profs,
        "display": disp,
        "gpu": gpu,
        "hidamari_installed": is_hidamari_installed(runner=runner),
        "hidamari_running": hidamari_run,
        "true_saver_active": is_saver,
        "warnings": warnings,
    }
