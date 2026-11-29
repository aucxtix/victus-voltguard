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
    import victus_power_tune as tune  # noqa: E402
    import victus_wmi_win as win_backend  # noqa: E402
except ImportError:
    from backend import victus_charge_ctl as ctl  # noqa: E402
    from backend import victus_power_tune as tune  # noqa: E402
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
        self.root.geometry("510x625")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)

        self._busy = False
        self._thresholds_initialized = False
        self._switch_on = False
        self._saver_on = False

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
        self.val_plan = self._add_metric(stats_card, 0, 3, "Power Plan & Display")

        self.saver_btn = tk.Button(
            stats_card, text="⚡ True Battery Saver: OFF", bg="#2c3543", fg=FG,
            font=("Segoe UI", 9, "bold"), relief="flat", padx=8, pady=5,
            command=self._on_toggle_true_saver,
        )
        self.saver_btn.grid(row=3, column=1, sticky="ew", padx=4, pady=4)

        # Feedback
        self.feedback_label = tk.Label(
            outer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", wraplength=460
        )
        self.feedback_label.pack(fill="x", pady=(0, 8))

        # Thresholds & Maintenance Card
        maint = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=10
        )
        maint.pack(fill="both", expand=True)

        t_row = tk.Frame(maint, bg=CARD)
        t_row.pack(fill="x", pady=(0, 8))
        tk.Label(t_row, text="Resume %:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.start_var = tk.IntVar(value=75)
        self.spin_start = ttk.Spinbox(t_row, from_=20, to=99, textvariable=self.start_var, width=5)
        self.spin_start.pack(side="left", padx=(4, 12))

        tk.Label(t_row, text="Stop %:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.stop_var = tk.IntVar(value=80)
        self.spin_stop = ttk.Spinbox(t_row, from_=21, to=100, textvariable=self.stop_var, width=5)
        self.spin_stop.pack(side="left", padx=(4, 12))

        self.apply_btn = tk.Button(
            t_row, text="Apply Limits", bg="#2c3543", fg=FG, relief="flat", padx=10, pady=3,
            command=self._on_apply_thresholds,
        )
        self.apply_btn.pack(side="right")

        btn_row = tk.Frame(maint, bg=CARD)
        btn_row.pack(fill="x")
        self.install_btn = tk.Button(
            btn_row, text="Install / Repair Background Task", bg="#2c3543", fg=FG,
            relief="flat", padx=8, pady=5, command=self._on_install_service,
        )
        self.install_btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.uninstall_btn = tk.Button(
            btn_row, text="Uninstall Background Task", bg="#3d2428", fg="#fca5a5",
            relief="flat", padx=8, pady=5, command=self._on_uninstall_service,
        )
        self.uninstall_btn.pack(side="right", fill="x", expand=True, padx=(4, 0))

    def _add_metric(
        self, parent: tk.Frame, col: int, row: int, label: str, accent: bool = False
    ) -> tk.Label:
        cell = tk.Frame(parent, bg=CARD)
        cell.grid(row=row, column=col, sticky="ew", padx=4, pady=4)
        tk.Label(cell, text=label, bg=CARD, fg=MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")
        val = tk.Label(
            cell, text="—", bg=CARD, fg=ACCENT if accent else FG,
            font=("Segoe UI", 10, "bold"), anchor="w",
        )
        val.pack(fill="x")
        return val

    def _on_tick(self) -> None:
        if not self._busy:
            self.refresh_status()
        self.root.after(2000, self._on_tick)

    def refresh_status(self) -> None:
        try:
            st = ctl.get_status()
        except Exception as exc:
            self.feedback_label.configure(text=f"Status error: {exc}")
            return

        self.hw_label.configure(
            text=f"{st['product_name']}  •  Board {st['board_name']}  •  BIOS {st['bios_version']}"
        )
        self.toggle_title.configure(text=f"{st['stop_threshold']}% Charge Limit (Direct AC Power)")

        if not self._thresholds_initialized:
            self.start_var.set(st["start_threshold"])
            self.stop_var.set(st["stop_threshold"])
            self._thresholds_initialized = True

        self.val_capacity.configure(
            text=f"{st['capacity']}%" if st["capacity"] is not None else "Unknown"
        )
        self.val_bat_status.configure(text=st["battery_status"])
        self.val_ac.configure(text=format_ac_label(st))
        self.val_power_input.configure(text=st.get("power_input_display") or "Unavailable")
        self.val_behaviour.configure(text=st["current_behaviour"] or "Unavailable")
        self.val_health.configure(text=format_health_label(st))

        prof, _ = tune.get_power_profile()
        disp = tune.get_display_state()
        rate = disp.get("current_rate")
        rate_txt = f"{round(rate)} Hz" if rate else "N/A"
        self.val_plan.configure(text=f"{prof or 'N/A'} • {rate_txt}")
        self._saver_on = (prof == "power-saver") and (rate is None or rate <= 65)
        if self._saver_on:
            self.saver_btn.configure(text="⚡ Battery Saver: ON", bg=ACCENT_BG, fg=ACCENT)
        else:
            self.saver_btn.configure(text="⚡ Battery Saver: OFF", bg="#2c3543", fg=FG)

        ready = bool(st["charge_control_ready"])
        self._switch_on = bool(st["feature_enabled"]) and ready
        self.toggle_btn.configure(state="normal" if (ready and not self._busy) else "disabled")
        if self._switch_on:
            self.toggle_btn.configure(text="ON", bg=ACCENT_BG, fg=ACCENT)
        else:
            self.toggle_btn.configure(text="OFF", bg=OFF_BG, fg=FG)

        if not ready:
            self.banner_frame.pack(fill="x", pady=(0, 10))
            err = st.get("wmi_error") or "Run as Administrator on an HP Victus Windows 11 laptop."
            self.banner_msg.configure(text=f"HP WMI 0x2B not ready: {err}")
            self.pill_label.configure(text="SETUP / ADMIN", bg=WARN_BG, fg=WARN_FG)
        elif not st["system_installed"]:
            self.banner_frame.pack(fill="x", pady=(0, 10))
            self.banner_msg.configure(
                text="Background Windows Scheduled Task is not installed yet (click below to enable auto-limit on boot/AC/wake)."
            )
            self.pill_label.configure(
                text="ON • MANUAL" if self._switch_on else "OFF • SETUP",
                bg=ACCENT_BG if self._switch_on else WARN_BG,
                fg=ACCENT if self._switch_on else WARN_FG,
            )
        else:
            self.banner_frame.pack_forget()
            if self._switch_on:
                if st["ac_online"] and st["current_behaviour"] == "inhibit-charge":
                    self.pill_label.configure(text="ON • DIRECT AC", bg=ACCENT_BG, fg=ACCENT)
                    self.toggle_desc.configure(
                        text=f"Charging stopped at {st['stop_threshold']}%. Running directly from AC power."
                    )
                elif st["ac_online"]:
                    self.pill_label.configure(text=f"ON • LIMIT {st['stop_threshold']}%", bg=ACCENT_BG, fg=ACCENT)
                    self.toggle_desc.configure(
                        text=f"Charging up to {st['stop_threshold']}% (resumes below {st['start_threshold']}%)."
                    )
                else:
                    self.pill_label.configure(text="ON • BATTERY", bg=ACCENT_BG, fg=ACCENT)
                    self.toggle_desc.configure(
                        text=f"On battery power. Will cap charging at {st['stop_threshold']}% when plugged in."
                    )
            else:
                self.pill_label.configure(text="OFF • NORMAL 100%", bg=OFF_BG, fg=MUTED)
                self.toggle_desc.configure(text="Disabled. Laptop charges normally up to 100%.")

    def _run_ctl_async(self, args: list[str], start_msg: str) -> None:
        self._busy = True
        self.feedback_label.configure(text=start_msg)
        self.toggle_btn.configure(state="disabled")
        self.apply_btn.configure(state="disabled")
        self.saver_btn.configure(state="disabled")
        self.install_btn.configure(state="disabled")
        self.uninstall_btn.configure(state="disabled")

        def worker() -> None:
            try:
                if win_backend.is_admin() or sys.platform != "win32":
                    rc = ctl.main(args)
                    msg = "Completed." if rc == 0 else f"Action failed (code {rc})."
                else:
                    rc = win_backend.run_elevated_ctl(args, Path(ctl.__file__).resolve())
                    msg = "Completed with Administrator privileges." if rc == 0 else f"Failed (code {rc})."
            except Exception as exc:
                rc = 1
                msg = str(exc)
            self.root.after(0, lambda: self._on_action_done(rc, msg))

        threading.Thread(target=worker, daemon=True).start()

    def _on_action_done(self, rc: int, msg: str) -> None:
        self._busy = False
        self._thresholds_initialized = False
        self.apply_btn.configure(state="normal")
        self.saver_btn.configure(state="normal")
        self.install_btn.configure(state="normal")
        self.uninstall_btn.configure(state="normal")
        self.feedback_label.configure(text=msg if rc == 0 else f"Error: {msg}")
        self.refresh_status()

    def _on_toggle_clicked(self) -> None:
        if self._busy:
            return
        action = "disable" if self._switch_on else "enable"
        self._run_ctl_async(
            [action],
            "Turning Charge Guard OFF..." if action == "disable" else "Turning Charge Guard ON...",
        )

    def _on_toggle_true_saver(self) -> None:
        if self._busy:
            return
        state = "off" if self._saver_on else "on"
        self._run_ctl_async(
            ["true-saver", state],
            "Enabling True Battery Saver (Power Saver + 60Hz)..." if state == "on" else "Restoring Balanced + 144Hz...",
        )

    def _on_apply_thresholds(self) -> None:
        start_val = int(self.start_var.get())
        stop_val = int(self.stop_var.get())
        if not (20 <= start_val < stop_val <= 100):
            self.feedback_label.configure(
                text="Invalid limits: Resume % must be >= 20 and strictly less than Stop % (<= 100)."
            )
            return
        self._run_ctl_async(
            ["set-thresholds", str(start_val), str(stop_val)],
            f"Updating limits to {start_val}%..{stop_val}%...",
        )

    def _on_install_service(self) -> None:
        self._run_ctl_async(
            ["install-service", "--source", str(APP_ROOT)],
            "Installing Windows Scheduled Task & WMI bridge...",
        )

    def _on_uninstall_service(self) -> None:
        self._run_ctl_async(
            ["uninstall-service"],
            "Uninstalling Windows Scheduled Task & restoring normal charging...",
        )


def main() -> int:
    if "--check" in sys.argv:
        st = ctl.get_status()
        print(
            f"Win GUI check OK: platform={st.get('platform')} board={st['board_name']} "
            f"ready={st['charge_control_ready']} power_input={st['power_input_display']!r}"
        )
        return 0

    if tk is None:
        print("Error: tkinter is required for the Windows desktop UI.", file=sys.stderr)
        return 1

    root = tk.Tk()
    VictusWinGuardApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
