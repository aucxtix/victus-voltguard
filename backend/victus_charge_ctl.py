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
