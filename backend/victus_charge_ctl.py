#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Victus VoltGuard / Charge Guard cross-platform controller (Linux & Windows 11)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import victus_wmi_win as win_backend  # noqa: E402

APP_NAME = "victus-charge-guard"
APP_VERSION = "1.2.0"
DKMS_NAME = "victus-charge-guard"
DKMS_VERSION = "1.0.0"

DEFAULT_STOP = 80
DEFAULT_START = 75


def is_windows() -> bool:
    """Return True when running on Windows (or forced via VCG_FORCE_PLATFORM=win32)."""
    forced = os.environ.get("VCG_FORCE_PLATFORM")
    if forced:
        return forced == "win32"
    return sys.platform == "win32"


def _default_config_path() -> Path:
    env_cfg = os.environ.get("VCG_CONFIG_PATH")
    if env_cfg:
        return Path(env_cfg)
    if is_windows():
        return win_backend.WIN_PROGRAM_DATA / "victus-charge-guard.conf"
    return Path("/etc/victus-charge-guard.conf")


POWER_SUPPLY_ROOT = Path(os.environ.get("VCG_POWER_SUPPLY_ROOT", "/sys/class/power_supply"))
DMI_ROOT = Path(os.environ.get("VCG_DMI_ROOT", "/sys/class/dmi/id"))
CONFIG_PATH = _default_config_path()
DKMS_SRC_DIR = Path(f"/usr/src/{DKMS_NAME}-{DKMS_VERSION}")

INSTALLED_CTL_CANDIDATES = (
    Path("/usr/local/bin/victus-charge-ctl"),
    Path("/usr/bin/victus-charge-ctl"),
)
INSTALLED_CTL_PATH = Path("/usr/local/bin/victus-charge-ctl")
INSTALLED_TOGGLE_CANDIDATES = (
    Path("/usr/local/libexec/victus-charge-guard-toggle"),
    Path("/usr/libexec/victus-charge-guard/victus-charge-guard-toggle"),
)
INSTALLED_TOGGLE_PATH = Path("/usr/local/libexec/victus-charge-guard-toggle")
SYSTEMD_DIRS = (Path("/etc/systemd/system"), Path("/lib/systemd/system"), Path("/usr/lib/systemd/system"))
SYSTEMD_DIR = Path("/etc/systemd/system")
SLEEP_HOOK_PATH = Path("/usr/lib/systemd/system-sleep/victus-charge-guard")
UDEV_RULE_PATH = Path("/etc/udev/rules.d/99-victus-charge-guard.rules")
POLKIT_POLICY_PATH = Path("/usr/share/polkit-1/actions/com.victus.chargeguard.policy")
GLOBAL_SHARE_DIR = Path("/usr/share/victus-charge-guard")

ALLOWED_BOARDS = {("HP", "8DCD")}
AC_SUPPLY_TYPES = {"Mains", "USB", "USB_PD", "USB_DCP", "USB_CDP", "USB_ACA"}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _run(cmd: list[str], check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, text=True, capture_output=capture)


def _require_admin() -> None:
    if os.environ.get("VCG_SKIP_ROOT_CHECK") == "1":
        return
    if is_windows():
        if not win_backend.is_admin():
            raise PermissionError("Administrator privileges are required for this action on Windows.")
        return
    if os.geteuid() != 0:
        raise PermissionError("Root privileges are required for this action.")


def parse_charge_behaviour(raw: str | None) -> tuple[str | None, list[str]]:
    """Parse sysfs charge_behaviour string like 'auto [inhibit-charge] force-discharge'."""
    if not raw:
        return None, []
    available: list[str] = []
    active: str | None = None
    for token in raw.split():
        if token.startswith("[") and token.endswith("]") and len(token) > 2:
            name = token[1:-1]
            active = name
            available.append(name)
        else:
            available.append(token)
    return active, available


def _format_power_input_display(
    ac_online: bool | None,
    ac_source_type: str,
    ac_power_w: float | None,
    ac_negotiated_w: float | None,
    bat_status: str,
    battery_power_w: float | None,
) -> tuple[float | None, str]:
    """Produce uniform Power Input (W) value and human-readable display string."""
    if ac_power_w is not None and ac_power_w > 0:
        return ac_power_w, f"{ac_power_w:.1f} W ({ac_source_type})"
    if ac_online is True and bat_status == "Charging" and battery_power_w is not None and battery_power_w > 0:
        return battery_power_w, f"+{battery_power_w:.1f} W (Charging)"
    if ac_online is True and ac_negotiated_w is not None:
        return None, f"PD {ac_negotiated_w:.0f} W (Direct AC)"
    if ac_online is True:
        return None, "Direct AC (0.0 W to Battery)"
    if ac_online is False and battery_power_w is not None:
        return None, f"-{battery_power_w:.1f} W (Battery Draw)"
    if battery_power_w is not None:
        return None, f"{battery_power_w:.1f} W"
    return None, "Unavailable"


def evaluate_hysteresis_target(
    ac_online: bool,
    capacity: int,
    start_threshold: int,
    stop_threshold: int,
) -> str | None:
    """Return target charge behaviour ('auto', 'inhibit-charge', or None to keep current)."""
    if not ac_online:
        return "auto"
    if capacity >= stop_threshold:
        return "inhibit-charge"
    if capacity <= start_threshold:
        return "auto"
    return None


def read_config(path: Path | None = None) -> dict[str, int]:
    """Read key=value configuration with safe defaults."""
    cfg_path = path if path is not None else _default_config_path()
    cfg = {
        "ENABLED": 0,
        "STOP_THRESHOLD": DEFAULT_STOP,
        "START_THRESHOLD": DEFAULT_START,
    }
    raw = _read_text(cfg_path)
    if not raw:
        return cfg
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key in cfg and val.isdigit():
            cfg[key] = int(val)
    if not (20 <= cfg["START_THRESHOLD"] < cfg["STOP_THRESHOLD"] <= 100):
        cfg["START_THRESHOLD"] = DEFAULT_START
        cfg["STOP_THRESHOLD"] = DEFAULT_STOP
    cfg["ENABLED"] = 1 if cfg["ENABLED"] else 0
    return cfg


def write_config(
    enabled: bool,
    start_threshold: int,
    stop_threshold: int,
    path: Path | None = None,
) -> None:
    """Atomically write configuration file."""
    if not (20 <= start_threshold < stop_threshold <= 100):
        raise ValueError(f"Invalid thresholds: start={start_threshold}, stop={stop_threshold}")
    cfg_path = path if path is not None else _default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".tmp")
    content = (
        "# Victus VoltGuard / Charge Guard configuration\n"
        f"ENABLED={1 if enabled else 0}\n"
        f"STOP_THRESHOLD={stop_threshold}\n"
        f"START_THRESHOLD={start_threshold}\n"
    )
    tmp_path.write_text(content, encoding="utf-8")
    if not is_windows():
        os.chmod(tmp_path, 0o644)
    tmp_path.replace(cfg_path)


def _find_battery_dir() -> Path:
    """Locate the primary battery directory in Linux sysfs power_supply."""
    preferred = POWER_SUPPLY_ROOT / "BAT0"
    if preferred.is_dir():
        return preferred
    if POWER_SUPPLY_ROOT.is_dir():
        candidates: list[Path] = []
        for entry in sorted(POWER_SUPPLY_ROOT.iterdir()):
            if not entry.is_dir():
                continue
            if _read_text(entry / "type") == "Battery" or entry.name.startswith("BAT"):
                if _read_text(entry / "present") != "0":
                    return entry
                candidates.append(entry)
        if candidates:
            return candidates[0]
    return preferred


def _find_ac_supplies() -> list[Path]:
    """Locate all AC mains and USB-PD adapter directories in Linux sysfs power_supply."""
    supplies: list[Path] = []
    if POWER_SUPPLY_ROOT.is_dir():
        for entry in sorted(POWER_SUPPLY_ROOT.iterdir()):
            if not entry.is_dir():
                continue
            stype = _read_text(entry / "type")
            if stype in AC_SUPPLY_TYPES or entry.name.startswith(("ADP", "AC")):
                supplies.append(entry)
    if not supplies:
        fallback = POWER_SUPPLY_ROOT / "ADP1"
        if fallback.exists():
            supplies.append(fallback)
    return supplies


def _read_supply_power_w(supply_dir: Path) -> float | None:
    """Read instantaneous power in Watts from power_now, hwmon, or voltage*current."""
    power_uw = _read_int(supply_dir / "power_now")
    if power_uw is not None:
        return round(abs(power_uw) / 1_000_000, 2)

    cur_ua = _read_int(supply_dir / "current_now")
    volt_uv = _read_int(supply_dir / "voltage_now")
    if cur_ua is not None and volt_uv is not None:
        return round((abs(cur_ua) * abs(volt_uv)) / 1_000_000_000_000, 2)

    for hwmon_file in sorted(supply_dir.glob("hwmon*/power*_input")):
        hw_uw = _read_int(hwmon_file)
        if hw_uw is not None:
            return round(abs(hw_uw) / 1_000_000, 2)

    return None


def _read_supply_max_power_w(supply_dir: Path) -> float | None:
    """Read negotiated maximum power in Watts (USB-C PD voltage_max * current_max)."""
    cur_max = _read_int(supply_dir / "current_max")
    volt_max = _read_int(supply_dir / "voltage_max")
    if cur_max and volt_max and cur_max > 0 and volt_max > 0:
        return round((cur_max * volt_max) / 1_000_000_000_000, 1)
    return None


def _is_module_loaded(mod_name: str = "hp_wmi") -> bool:
    proc_modules = _read_text(Path("/proc/modules"))
    if not proc_modules:
        return False
    return any(line.split(" ", 1)[0] == mod_name for line in proc_modules.splitlines())


def _is_dkms_installed() -> bool:
    dkms_dir = Path(f"/var/lib/dkms/{DKMS_NAME}/{DKMS_VERSION}")
    if not dkms_dir.exists() or not shutil.which("dkms"):
        return False
    res = _run(["dkms", "status", f"{DKMS_NAME}/{DKMS_VERSION}"], check=False, capture=True)
    return res.returncode == 0 and "installed" in res.stdout.lower()


def _is_timer_active() -> bool:
    if os.environ.get("VCG_SKIP_SYSTEMCTL") == "1":
        return bool(read_config().get("ENABLED", 0))
    if not shutil.which("systemctl"):
        return False
    res = _run(["systemctl", "is-active", "--quiet", f"{APP_NAME}.timer"], check=False)
    return res.returncode == 0


def _is_system_installed() -> bool:
    if is_windows():
        return win_backend.is_task_installed()
    ctl_ok = any(p.exists() for p in INSTALLED_CTL_CANDIDATES)
    timer_ok = any((d / f"{APP_NAME}.timer").exists() for d in SYSTEMD_DIRS)
    return ctl_ok and timer_ok


def get_installed_ctl() -> Path | None:
    """Return the installed CLI path if present."""
    for path in INSTALLED_CTL_CANDIDATES:
        if path.exists():
            return path
    return None


def get_installed_toggle() -> Path | None:
    """Return the installed polkit toggle wrapper path if present."""
    for path in INSTALLED_TOGGLE_CANDIDATES:
        if path.exists():
            return path
    return None


def _detect_control_mode(bat: Path) -> tuple[str | None, str | None, list[str], int | None]:
    raw_behaviour = _read_text(bat / "charge_behaviour")
    current_behaviour, available_behaviours = parse_charge_behaviour(raw_behaviour)
    if (
        current_behaviour is not None
        and "auto" in available_behaviours
        and "inhibit-charge" in available_behaviours
    ):
        return "charge_behaviour", current_behaviour, available_behaviours, None

    end_thresh = _read_int(bat / "charge_control_end_threshold")
    if end_thresh is not None:
        return "threshold", f"threshold:{end_thresh}%", ["threshold"], end_thresh

    return None, current_behaviour, available_behaviours, None


def _get_status_windows() -> dict[str, Any]:
    hw = win_backend.query_hardware_status()
    cfg = read_config()
    task_installed = win_backend.is_task_installed()
    task_enabled = win_backend.is_task_enabled() if task_installed else False

    wmi_ready = bool(hw.get("wmi_ready"))
    cur_beh = hw.get("current_behaviour")
    ac_online = hw.get("ac_online")
    bat_status = hw.get("battery_status") or "Unknown"
    battery_power_w = hw.get("power_now_w")
    ac_source_type = "Mains AC" if ac_online is True else ("Unplugged" if ac_online is False else "Unknown")

    power_input_w, power_input_display = _format_power_input_display(
        ac_online, ac_source_type, None, None, bat_status, battery_power_w
    )
    board_vendor = hw.get("board_vendor") or "Unknown"
    board_name = hw.get("board_name") or "Unknown"
    board_supported = wmi_ready or ("HP" in board_vendor.upper() and board_name == "8DCD")
    feature_enabled = bool(cfg["ENABLED"]) and (task_enabled if task_installed else True)

    return {
        "platform": "windows",
        "board_vendor": board_vendor,
        "board_name": board_name,
        "product_name": hw.get("product_name") or "Unknown",
        "bios_version": hw.get("bios_version") or "Unknown",
        "board_supported": board_supported,
        "driver_loaded": wmi_ready,
        "dkms_installed": task_installed,
        "system_installed": task_installed,
        "charge_control_ready": wmi_ready,
        "wmi_error": hw.get("wmi_error"),
        "control_mode": "hp_wmi_win" if wmi_ready else None,
        "battery_name": "BAT0",
        "current_behaviour": cur_beh,
        "available_behaviours": ["auto", "inhibit-charge", "force-discharge"] if wmi_ready else [],
        "hardware_end_threshold": None,
        "capacity": hw.get("capacity"),
        "ac_online": ac_online,
        "ac_source_type": ac_source_type,
        "ac_power_w": None,
        "ac_negotiated_w": None,
        "battery_status": bat_status,
        "power_now_w": battery_power_w,
        "battery_power_w": battery_power_w,
        "power_input_w": power_input_w,
        "power_input_display": power_input_display,
        "battery_voltage_v": hw.get("battery_voltage_v"),
        "battery_health_pct": hw.get("battery_health_pct"),
        "cycle_count": hw.get("cycle_count"),
        "config_enabled": bool(cfg["ENABLED"]),
        "timer_active": task_enabled,
        "feature_enabled": feature_enabled,
        "stop_threshold": cfg["STOP_THRESHOLD"],
        "start_threshold": cfg["START_THRESHOLD"],
    }


def _get_status_linux() -> dict[str, Any]:
    bat = _find_battery_dir()
    ac_supplies = _find_ac_supplies()

    board_vendor = _read_text(DMI_ROOT / "board_vendor") or "Unknown"
    board_name = _read_text(DMI_ROOT / "board_name") or "Unknown"
    product_name = _read_text(DMI_ROOT / "product_name") or "Unknown"
    bios_version = _read_text(DMI_ROOT / "bios_version") or "Unknown"

    capacity = _read_int(bat / "capacity")
    if capacity is not None and not (0 <= capacity <= 100):
        capacity = None

    online_states: list[tuple[Path, str | None]] = []
    for supply in ac_supplies:
        val = _read_text(supply / "online")
        if val in ("0", "1"):
            online_states.append((supply, val))

    online_supplies = [s for s, v in online_states if v == "1"]
    if online_supplies:
        ac_online: bool | None = True
    elif online_states:
        ac_online = False
    else:
        ac_online = None

    ac_source_type = "Unplugged"
    ac_power_samples: list[float] = []
    ac_pd_max_samples: list[float] = []
    if ac_online is True:
        types = {_read_text(s / "type") or "" for s in online_supplies}
        ac_source_type = "USB-C PD" if any("USB" in t for t in types) else "Mains AC"
        for supply in online_supplies:
            p_w = _read_supply_power_w(supply)
            if p_w is not None and p_w > 0:
                ac_power_samples.append(p_w)
            pd_w = _read_supply_max_power_w(supply)
            if pd_w is not None and pd_w > 0:
                ac_pd_max_samples.append(pd_w)
    elif ac_online is None:
        ac_source_type = "Unknown"

    ac_power_w = round(sum(ac_power_samples), 2) if ac_power_samples else None
    ac_negotiated_w = round(max(ac_pd_max_samples), 1) if ac_pd_max_samples else None

    bat_status = _read_text(bat / "status") or "Unknown"
    battery_power_w = _read_supply_power_w(bat)

    volt_uv = _read_int(bat / "voltage_now")
    battery_voltage_v = round(abs(volt_uv) / 1_000_000, 2) if volt_uv is not None else None

    e_full = _read_int(bat / "energy_full") or _read_int(bat / "charge_full")
    e_design = _read_int(bat / "energy_full_design") or _read_int(bat / "charge_full_design")
    battery_health_pct: float | None = None
    if e_full is not None and e_design is not None and e_design > 0 and e_full > 0:
        battery_health_pct = round(min(100.0, (e_full / e_design) * 100.0), 1)

    cycle_count = _read_int(bat / "cycle_count")
    if cycle_count is not None and cycle_count < 0:
        cycle_count = None

    control_mode, current_behaviour, available_behaviours, end_thresh = _detect_control_mode(bat)
    charge_control_ready = control_mode is not None

    power_input_w, power_input_display = _format_power_input_display(
        ac_online, ac_source_type, ac_power_w, ac_negotiated_w, bat_status, battery_power_w
    )

    cfg = read_config()
    timer_active = _is_timer_active()
    system_installed = _is_system_installed()
    feature_enabled = bool(cfg["ENABLED"]) and (timer_active if system_installed else True)

    return {
        "platform": "linux",
        "board_vendor": board_vendor,
        "board_name": board_name,
        "product_name": product_name,
        "bios_version": bios_version,
