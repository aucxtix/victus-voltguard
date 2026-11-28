#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Victus Charge Guard backend controller and DKMS driver manager."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

APP_NAME = "victus-charge-guard"
APP_VERSION = "1.1.0"
DKMS_NAME = "victus-charge-guard"
DKMS_VERSION = "1.0.0"

DEFAULT_STOP = 80
DEFAULT_START = 75

POWER_SUPPLY_ROOT = Path(os.environ.get("VCG_POWER_SUPPLY_ROOT", "/sys/class/power_supply"))
DMI_ROOT = Path(os.environ.get("VCG_DMI_ROOT", "/sys/class/dmi/id"))
CONFIG_PATH = Path(os.environ.get("VCG_CONFIG_PATH", "/etc/victus-charge-guard.conf"))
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
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        capture_output=capture,
    )


def _require_root() -> None:
    if os.environ.get("VCG_SKIP_ROOT_CHECK") == "1":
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


def _find_battery_dir() -> Path:
    """Locate the primary battery directory in sysfs power_supply."""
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
    """Locate all AC mains and USB-PD adapter directories in sysfs power_supply."""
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
    """Read negotiated maximum power in Watts (e.g., USB-C PD voltage_max * current_max)."""
    cur_max = _read_int(supply_dir / "current_max")
    volt_max = _read_int(supply_dir / "voltage_max")
    if cur_max and volt_max and cur_max > 0 and volt_max > 0:
        return round((cur_max * volt_max) / 1_000_000_000_000, 1)
    return None


def read_config(path: Path = CONFIG_PATH) -> dict[str, int]:
    """Read key=value configuration with safe defaults."""
    cfg = {
        "ENABLED": 0,
        "STOP_THRESHOLD": DEFAULT_STOP,
        "START_THRESHOLD": DEFAULT_START,
    }
    raw = _read_text(path)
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


def write_config(enabled: bool, start_threshold: int, stop_threshold: int, path: Path = CONFIG_PATH) -> None:
    """Atomically write configuration file."""
    if not (20 <= start_threshold < stop_threshold <= 100):
        raise ValueError(f"Invalid thresholds: start={start_threshold}, stop={stop_threshold}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    content = (
        "# Victus Charge Guard configuration\n"
        f"ENABLED={1 if enabled else 0}\n"
        f"STOP_THRESHOLD={stop_threshold}\n"
        f"START_THRESHOLD={start_threshold}\n"
    )
    tmp_path.write_text(content, encoding="utf-8")
    os.chmod(tmp_path, 0o644)
    tmp_path.replace(path)


def _is_module_loaded(mod_name: str = "hp_wmi") -> bool:
    proc_modules = _read_text(Path("/proc/modules"))
    if not proc_modules:
        return False
    return any(line.split(" ", 1)[0] == mod_name for line in proc_modules.splitlines())


def _is_dkms_installed() -> bool:
    dkms_dir = Path(f"/var/lib/dkms/{DKMS_NAME}/{DKMS_VERSION}")
    if not dkms_dir.exists():
        return False
    if not shutil.which("dkms"):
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

