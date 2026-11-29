#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Windows 11 Tkinter desktop application for Victus VoltGuard."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # Allows --check and headless testing where Tk is absent
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

APP_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_ROOT / "backend"
if BACKEND_DIR.is_dir() and str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
elif str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

try:
    import victus_charge_ctl as ctl  # noqa: E402
    import victus_wmi_win as win_backend  # noqa: E402
except ImportError:
    from backend import victus_charge_ctl as ctl  # noqa: E402
    from backend import victus_wmi_win as win_backend  # noqa: E402

BG = "#161a20"
CARD = "#1f252e"
BORDER = "#2e3744"
FG = "#f1f5f9"
MUTED = "#9aa5b5"
ACCENT = "#5eeaa4"
ACCENT_BG = "#143d2b"
WARN_FG = "#fbbf24"
WARN_BG = "#2b2316"
OFF_BG = "#272d38"


def format_ac_label(st: dict) -> str:
    if st.get("ac_online") is True:
        src = st.get("ac_source_type") or "Mains AC"
        return f"Connected ({src})"
    if st.get("ac_online") is False:
        return "Unplugged"
    return "Unknown"


def format_health_label(st: dict) -> str:
    parts: list[str] = []
    if st.get("battery_voltage_v") is not None:
        parts.append(f"{st['battery_voltage_v']:.2f} V")
    if st.get("battery_health_pct") is not None:
        parts.append(f"{st['battery_health_pct']:.1f}% Health")
    if st.get("cycle_count") is not None:
        parts.append(f"{st['cycle_count']} cycles")
    return "  •  ".join(parts) if parts else "Unavailable"


class VictusWinGuardApp:
    """Dark-themed Windows 11 Tkinter UI with smooth ON/OFF toggle and UAC support."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Victus VoltGuard")
        self.root.geometry("510x560")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)

        self._busy = False
        self._thresholds_initialized = False
        self._switch_on = False

        self._build_ui()
        self.refresh_status()
        self.root.after(2000, self._on_tick)

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG, padx=18, pady=16)
        outer.pack(fill="both", expand=True)

        # Header
        hdr = tk.Frame(outer, bg=BG)
        hdr.pack(fill="x", pady=(0, 12))

        title_col = tk.Frame(hdr, bg=BG)
        title_col.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_col, text="Victus VoltGuard", bg=BG, fg=FG,
            font=("Segoe UI", 15, "bold"), anchor="w",
        ).pack(fill="x")
        self.hw_label = tk.Label(
            title_col, text="Detecting hardware...", bg=BG, fg=MUTED,
            font=("Segoe UI", 9), anchor="w",
        )
        self.hw_label.pack(fill="x")

        self.pill_label = tk.Label(
            hdr, text="CHECKING", bg=OFF_BG, fg=MUTED,
            font=("Segoe UI", 8, "bold"), padx=10, pady=4,
        )
        self.pill_label.pack(side="right")

        # Setup / Admin warning banner
        self.banner_frame = tk.Frame(
            outer, bg=WARN_BG, highlightbackground="#8a5a19", highlightthickness=1, padx=12, pady=10
        )
        self.banner_msg = tk.Label(
            self.banner_frame, text="", bg=WARN_BG, fg=WARN_FG,
            font=("Segoe UI", 9), justify="left", wraplength=440, anchor="w",
        )
        self.banner_msg.pack(fill="x", pady=(0, 6))
        self.banner_btn = tk.Button(
            self.banner_frame, text="Install Windows Service & Shortcuts",
            bg="#3b2f17", fg=FG, relief="flat", padx=10, pady=5,
            command=self._on_install_service,
        )
        self.banner_btn.pack(fill="x")

        # Main Toggle Card
        toggle_card = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=14
        )
        toggle_card.pack(fill="x", pady=(0, 12))

        t_left = tk.Frame(toggle_card, bg=CARD)
        t_left.pack(side="left", fill="x", expand=True)
        self.toggle_title = tk.Label(
            t_left, text="80% Charge Limit (Direct AC Power)", bg=CARD, fg=FG,
            font=("Segoe UI", 11, "bold"), anchor="w",
        )
        self.toggle_title.pack(fill="x")
        self.toggle_desc = tk.Label(
            t_left, text="Stops battery charging at 80% and runs from charger.",
            bg=CARD, fg=MUTED, font=("Segoe UI", 9), wraplength=330, justify="left", anchor="w",
        )
        self.toggle_desc.pack(fill="x", pady=(3, 0))

        self.toggle_btn = tk.Button(
            toggle_card, text="OFF", width=8, bg=OFF_BG, fg=FG,
            font=("Segoe UI", 10, "bold"), relief="flat", pady=6,
            command=self._on_toggle_clicked,
        )
        self.toggle_btn.pack(side="right", padx=(10, 0))

        # Telemetry 3x2 grid
        stats_card = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12
        )
        stats_card.pack(fill="x", pady=(0, 10))
        stats_card.columnconfigure(0, weight=1, uniform="col")
        stats_card.columnconfigure(1, weight=1, uniform="col")

        self.val_capacity = self._add_metric(stats_card, 0, 0, "Battery Level")
        self.val_bat_status = self._add_metric(stats_card, 1, 0, "Battery State")
        self.val_ac = self._add_metric(stats_card, 0, 1, "AC Adapter")
        self.val_power_input = self._add_metric(stats_card, 1, 1, "Power Input", accent=True)
        self.val_behaviour = self._add_metric(stats_card, 0, 2, "Hardware Mode")
        self.val_health = self._add_metric(stats_card, 1, 2, "Voltage & Health")

