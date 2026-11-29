#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Power diagnostics, tuning, and hardware-safe helpers for Victus VoltGuard Applet."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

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


def get_display_state(runner: Runner = default_runner) -> dict[str, Any]:
    """Return internal display output, mode, current Hz, and available Hz."""
    if not shutil.which("xrandr"):
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}
    res = runner(["xrandr", "--current"])
    if res.returncode != 0:
        return {"output": None, "mode": None, "current_rate": None, "available_rates": []}
    return parse_xrandr_edp(res.stdout)


def set_display_rate(target_hz: int, runner: Runner = default_runner) -> str:
    """Switch internal eDP display refresh rate to nearest matching target_hz (e.g. 60 or 144)."""
    info = get_display_state(runner=runner)
    out = info["output"]
    mode = info["mode"]
    rates: list[float] = info["available_rates"]
    if not out or not mode or not rates:
        raise RuntimeError("No internal eDP display found via xrandr.")

    chosen = min(rates, key=lambda r: abs(r - target_hz))
    if abs(chosen - target_hz) > 5:
        raise RuntimeError(f"Refresh rate {target_hz} Hz not available (available: {rates}).")

    res = runner(["xrandr", "--output", out, "--mode", mode, "--rate", f"{chosen:.2f}"])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"xrandr failed ({res.returncode})")
    return f"Display {out} set to {round(chosen)} Hz"


def get_power_profile(runner: Runner = default_runner) -> tuple[str | None, list[str]]:
    """Return (active_profile, available_profiles) from powerprofilesctl."""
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
    """Switch power-profiles-daemon profile (power-saver, balanced, performance)."""
    if profile not in ("power-saver", "balanced", "performance"):
        raise ValueError(f"Invalid power profile: {profile}")
    if not shutil.which("powerprofilesctl"):
        raise RuntimeError("powerprofilesctl is not installed.")
    res = runner(["powerprofilesctl", "set", profile])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"powerprofilesctl failed ({res.returncode})")
    return f"Power profile set to {profile}"


def get_nvidia_gpu_state(runner: Runner = default_runner) -> dict[str, Any]:
    """Read NVIDIA GPU PRIME mode and PCI D-state via sysfs without waking sleeping dGPU."""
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
    if shutil.which("hidamari"):
        return True
    if shutil.which("flatpak"):
        res = runner(["flatpak", "info", "io.github.jeffshee.Hidamari"])
        return res.returncode == 0
    return False


def is_hidamari_running(runner: Runner = default_runner) -> bool:
    """Return True if a Hidamari video wallpaper player process is active."""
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
            actions.append(set_display_rate(battery_rate, runner=runner))

    if is_hidamari_running(runner=runner):
        actions.append(set_hidamari_running(False, runner=runner))

    # Enable Charge Guard if driver is ready and not yet active
    st = ctl_module.get_status()
    if st.get("charge_control_ready") and not st.get("feature_enabled"):
        toggle = ctl_module.get_installed_toggle()
        if toggle is not None and shutil.which("pkexec"):
            res = runner(["pkexec", str(toggle), "enable"])
            if res.returncode == 0:
                actions.append("80% Charge Guard enabled")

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
            actions.append(set_display_rate(ac_rate, runner=runner))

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
