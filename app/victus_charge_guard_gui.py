#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Victus Charge Guard GTK3 desktop application."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
APP_ROOT = APP_DIR.parent
BACKEND_DIR = APP_ROOT / "backend"
for path_entry in (APP_DIR, BACKEND_DIR):
    if path_entry.is_dir() and str(path_entry) not in sys.path:
        sys.path.insert(0, str(path_entry))
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

try:
    import victus_charge_ctl as ctl  # noqa: E402
    import victus_power_tune as tune  # noqa: E402
except ImportError:
    from backend import victus_charge_ctl as ctl  # noqa: E402
    from backend import victus_power_tune as tune  # noqa: E402

_USE_WIN_GUI = sys.platform == "win32" or "--win-gui" in sys.argv
if not _USE_WIN_GUI:
    import gi  # noqa: E402

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk  # noqa: E402
else:
    Gdk = GLib = Gtk = None  # type: ignore[assignment]

CSS = b"""
window.vcg-window {
    background-color: #161a20;
    color: #eef2f7;
}
.vcg-title {
    font-size: 19px;
    font-weight: 700;
    color: #f8fafc;
}
.vcg-subtitle {
    font-size: 12px;
    color: #9aa5b5;
}
.vcg-card {
    background-color: #1f252e;
    border: 1px solid #2e3744;
    border-radius: 12px;
    padding: 16px;
}
.vcg-banner-warn {
    background-color: #2b2316;
    border: 1px solid #8a5a19;
    border-radius: 12px;
    padding: 14px;
}
.vcg-pill {
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 11px;
    font-weight: 700;
}
.vcg-pill-on {
    background-color: #143d2b;
    color: #5eeaa4;
    border: 1px solid #236e4c;
}
.vcg-pill-off {
    background-color: #272d38;
    color: #b4becb;
    border: 1px solid #3c4657;
}
.vcg-pill-warn {
    background-color: #3d2c12;
    color: #fbbf24;
    border: 1px solid #785319;
}
.vcg-metric-label {
    font-size: 11px;
    color: #8b96a7;
}
.vcg-metric-value {
    font-size: 14px;
    font-weight: 700;
    color: #f1f5f9;
}
.vcg-metric-accent {
    font-size: 14px;
    font-weight: 700;
    color: #5eeaa4;
}
.vcg-log {
    font-family: monospace;
    font-size: 11px;
    background-color: #101419;
    color: #cbd5e1;
}
button.vcg-saver-on {
    background-image: none;
    background-color: #143d2b;
    color: #5eeaa4;
    border: 1px solid #236e4c;
    font-weight: 700;
}
button.vcg-saver-off {
    background-image: none;
    background-color: #272d38;
    color: #eef2f7;
    border: 1px solid #3c4657;
    font-weight: 700;
}
"""


_GtkBase = Gtk.Window if Gtk is not None else object


class VictusChargeGuardWindow(_GtkBase):  # type: ignore[misc,valid-type]
    """Main GTK3 window providing a clean ON/OFF toggle, power telemetry, and driver setup."""

    def __init__(self) -> None:
        super().__init__(title="Victus Charge Guard")
        self.set_default_size(510, 585)
        self.set_resizable(False)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.get_style_context().add_class("vcg-window")

        self._updating_ui = False
        self._busy = False
        self._busy_lock_switch = False
        self._thresholds_initialized = False
        self._saver_on = False

        self._apply_css()
        self._build_ui()
        self.refresh_status()
        GLib.timeout_add_seconds(2, self._on_tick)

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _build_ui(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_border_width(18)
        self.add(outer)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title = Gtk.Label(label="Victus Charge Guard", xalign=0)
        title.get_style_context().add_class("vcg-title")
        self.hw_label = Gtk.Label(label="Detecting hardware...", xalign=0)
        self.hw_label.get_style_context().add_class("vcg-subtitle")
        title_box.pack_start(title, False, False, 0)
        title_box.pack_start(self.hw_label, False, False, 0)
        header.pack_start(title_box, True, True, 0)

        self.status_pill = Gtk.Label(label="CHECKING")
        self.status_pill.get_style_context().add_class("vcg-pill")
        self.status_pill.set_valign(Gtk.Align.CENTER)
        header.pack_end(self.status_pill, False, False, 0)
        outer.pack_start(header, False, False, 0)

        # Setup / Driver Banner (hidden once charge control is ready)
        self.setup_banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.setup_banner.get_style_context().add_class("vcg-banner-warn")
        self.setup_msg = Gtk.Label(xalign=0)
        self.setup_msg.set_line_wrap(True)
        self.setup_btn = Gtk.Button(label="Install Hardware Driver & Service")
        self.setup_btn.connect("clicked", self._on_install_driver)
        self.setup_banner.pack_start(self.setup_msg, False, False, 0)
        self.setup_banner.pack_start(self.setup_btn, False, False, 0)
        outer.pack_start(self.setup_banner, False, False, 0)

        # Main Toggle Card
        toggle_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        toggle_card.get_style_context().add_class("vcg-card")

        toggle_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.toggle_title = Gtk.Label(label="80% Charge Limit (Direct AC Power)", xalign=0)
        self.toggle_title.set_markup("<b>80% Charge Limit (Direct AC Power)</b>")
        self.toggle_desc = Gtk.Label(
            label="Stops battery charging at limit and runs from charger.",
            xalign=0,
        )
        self.toggle_desc.set_line_wrap(True)
        self.toggle_desc.get_style_context().add_class("vcg-subtitle")
        toggle_text.pack_start(self.toggle_title, False, False, 0)
        toggle_text.pack_start(self.toggle_desc, False, False, 0)

        self.guard_switch = Gtk.Switch()
        self.guard_switch.set_valign(Gtk.Align.CENTER)
        self.guard_switch.connect("state-set", self._on_switch_toggled)

        toggle_card.pack_start(toggle_text, True, True, 0)
        toggle_card.pack_end(self.guard_switch, False, False, 0)
        outer.pack_start(toggle_card, False, False, 0)

        # Live Telemetry Card (3x2 grid with dedicated Power Input display)
        stats_card = Gtk.Grid()
        stats_card.get_style_context().add_class("vcg-card")
        stats_card.set_row_spacing(12)
        stats_card.set_column_spacing(18)
        stats_card.set_column_homogeneous(True)

        self.val_capacity = self._add_metric(stats_card, 0, 0, "Battery Level")
        self.val_bat_status = self._add_metric(stats_card, 1, 0, "Battery State")
        self.val_ac = self._add_metric(stats_card, 0, 1, "AC Adapter")
        self.val_power_input = self._add_metric(stats_card, 1, 1, "Power Input", accent=True)
        self.val_behaviour = self._add_metric(stats_card, 0, 2, "Hardware Mode")
        self.val_health = self._add_metric(stats_card, 1, 2, "Voltage & Health")
        self.val_plan = self._add_metric(stats_card, 0, 3, "Power Profile & Display")

        self.saver_btn = Gtk.Button(label="⚡ Battery Saver: OFF")
        self.saver_btn.set_valign(Gtk.Align.CENTER)
        self.saver_btn.get_style_context().add_class("vcg-saver-off")
        self.saver_btn.connect("clicked", self._on_toggle_true_saver)
        stats_card.attach(self.saver_btn, 1, 3, 1, 1)
        outer.pack_start(stats_card, False, False, 0)

        # Feedback line
        self.feedback_label = Gtk.Label(label="", xalign=0)
        self.feedback_label.set_line_wrap(True)
        self.feedback_label.get_style_context().add_class("vcg-subtitle")
        outer.pack_start(self.feedback_label, False, False, 0)

        # Maintenance / Thresholds / Log Expander
        self.expander = Gtk.Expander(label="Thresholds, Driver & Maintenance")
        exp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        thresh_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_start = Gtk.Label(label="Resume %:", xalign=0)
        self.spin_start = Gtk.SpinButton.new_with_range(20, 99, 1)
        lbl_stop = Gtk.Label(label="Stop %:", xalign=0)
        self.spin_stop = Gtk.SpinButton.new_with_range(21, 100, 1)
        self.apply_thresh_btn = Gtk.Button(label="Apply Limits")
        self.apply_thresh_btn.connect("clicked", self._on_apply_thresholds)
        thresh_row.pack_start(lbl_start, False, False, 0)
        thresh_row.pack_start(self.spin_start, False, False, 0)
        thresh_row.pack_start(lbl_stop, False, False, 0)
        thresh_row.pack_start(self.spin_stop, False, False, 0)
        thresh_row.pack_end(self.apply_thresh_btn, False, False, 0)
        exp_box.pack_start(thresh_row, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.reinstall_btn = Gtk.Button(label="Rebuild / Update Driver")
        self.reinstall_btn.connect("clicked", self._on_install_driver)
        self.uninstall_btn = Gtk.Button(label="Uninstall Driver")
        self.uninstall_btn.connect("clicked", self._on_uninstall_driver)
        self.applet_btn = Gtk.Button(label="Launch Tray Applet")
        self.applet_btn.connect("clicked", self._on_launch_applet)
        btn_row.pack_start(self.reinstall_btn, True, True, 0)
        btn_row.pack_start(self.uninstall_btn, True, True, 0)
        btn_row.pack_start(self.applet_btn, True, True, 0)
        exp_box.pack_start(btn_row, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(100)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.get_style_context().add_class("vcg-log")
        scroll.add(self.log_view)
        exp_box.pack_start(scroll, True, True, 0)

        self.expander.add(exp_box)
        outer.pack_start(self.expander, True, True, 0)

    def _add_metric(
        self, grid: Gtk.Grid, col: int, row: int, label_text: str, accent: bool = False
    ) -> Gtk.Label:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl = Gtk.Label(label=label_text, xalign=0)
        lbl.get_style_context().add_class("vcg-metric-label")
        val = Gtk.Label(label="—", xalign=0)
        val.set_line_wrap(True)
        val.get_style_context().add_class("vcg-metric-accent" if accent else "vcg-metric-value")
        box.pack_start(lbl, False, False, 0)
        box.pack_start(val, False, False, 0)
        grid.attach(box, col, row, 1, 1)
        return val

    def _set_pill(self, text: str, style_class: str) -> None:
        ctx = self.status_pill.get_style_context()
        for cls in ("vcg-pill-on", "vcg-pill-off", "vcg-pill-warn"):
            ctx.remove_class(cls)
        ctx.add_class(style_class)
        self.status_pill.set_text(text)

    def _append_log(self, text: str) -> None:
        buf = self.log_view.get_buffer()
        end = buf.get_end_iter()
        buf.insert(end, text)

    def _set_busy(self, busy: bool, lock_switch: bool = True) -> None:
        self._busy = busy
        self._busy_lock_switch = busy and lock_switch
        self.setup_btn.set_sensitive(not busy)
        self.reinstall_btn.set_sensitive(not busy)
        self.uninstall_btn.set_sensitive(not busy)
        self.apply_thresh_btn.set_sensitive(not busy)
        self.saver_btn.set_sensitive(not busy)
        if self._busy_lock_switch:
            self.guard_switch.set_sensitive(False)

    def _on_tick(self) -> bool:
        if not self._busy:
            self.refresh_status()
        return True

    @staticmethod
    def format_ac_label(st: dict) -> str:
        if st["ac_online"] is True:
            src = st.get("ac_source_type") or "Mains AC"
            return f"Connected ({src})"
        if st["ac_online"] is False:
            return "Unplugged"
        return "Unknown"

    @staticmethod
    def format_health_label(st: dict) -> str:
        parts: list[str] = []
        if st.get("battery_voltage_v") is not None:
            parts.append(f"{st['battery_voltage_v']:.2f} V")
        if st.get("battery_health_pct") is not None:
            parts.append(f"{st['battery_health_pct']:.1f}% Health")
        if st.get("cycle_count") is not None:
            parts.append(f"{st['cycle_count']} cycles")
        return "  •  ".join(parts) if parts else "Unavailable"

    def refresh_status(self) -> None:
        st = ctl.get_status()
        self.hw_label.set_text(
            f"{st['product_name']}  •  Board {st['board_name']}  •  BIOS {st['bios_version']}"
        )
        self.toggle_title.set_markup(
            f"<b>{st['stop_threshold']}% Charge Limit (Direct AC Power)</b>"
        )

        if not self._thresholds_initialized:
            self.spin_start.set_value(st["start_threshold"])
            self.spin_stop.set_value(st["stop_threshold"])
            self._thresholds_initialized = True

        cap = f"{st['capacity']}%" if st["capacity"] is not None else "Unknown"
        self.val_capacity.set_text(cap)
        self.val_bat_status.set_text(st["battery_status"])
        self.val_ac.set_text(self.format_ac_label(st))
        self.val_power_input.set_text(st.get("power_input_display") or "Unavailable")

        beh = st["current_behaviour"] or "Not active (stock driver)"
        self.val_behaviour.set_text(beh)
        self.val_health.set_text(self.format_health_label(st))

        prof, _ = tune.get_power_profile()
        disp = tune.get_display_state()
        rate = disp.get("current_rate")
        rate_txt = f"{round(rate)} Hz" if rate else "N/A"
        self.val_plan.set_text(f"{prof or 'N/A'} • {rate_txt}")
        self._saver_on = (prof == "power-saver") and (rate is None or rate <= 65) and not tune.is_hidamari_running()
        s_ctx = self.saver_btn.get_style_context()
        if self._saver_on:
            self.saver_btn.set_label("⚡ Battery Saver: ON")
            s_ctx.remove_class("vcg-saver-off")
            s_ctx.add_class("vcg-saver-on")
        else:
            self.saver_btn.set_label("⚡ Battery Saver: OFF")
            s_ctx.remove_class("vcg-saver-on")
            s_ctx.add_class("vcg-saver-off")

        can_toggle = bool(st["charge_control_ready"])
        self._updating_ui = True
        try:
            self.guard_switch.set_sensitive(can_toggle and not self._busy_lock_switch)
            target_active = bool(st["feature_enabled"]) if can_toggle else False
            if self.guard_switch.get_active() != target_active:
                self.guard_switch.set_active(target_active)
            if self.guard_switch.get_state() != target_active:
                self.guard_switch.set_state(target_active)
        finally:
            self._updating_ui = False

        if not st["charge_control_ready"]:
            self.setup_banner.show()
            if not st["board_supported"]:
                self.setup_btn.set_sensitive(False)
                self.setup_msg.set_text(
                    f"Unsupported board ({st['board_vendor']} / {st['board_name']}) without kernel "
                    "charge_behaviour or charge_control_end_threshold support."
                )
                self._set_pill("UNSUPPORTED", "vcg-pill-warn")
            elif st["dkms_installed"] and st["system_installed"]:
                self.setup_btn.set_sensitive(not self._busy)
                self.setup_msg.set_text(
                    "Kernel driver is installed, but not yet loaded. Please reboot once to activate it."
                )
                self.setup_btn.set_label("Re-run Driver Setup")
                self._set_pill("REBOOT NEEDED", "vcg-pill-warn")
            else:
                self.setup_btn.set_sensitive(not self._busy)
                self.setup_msg.set_text(
                    "One-time setup needed: installs the patched hp-wmi DKMS driver & systemd service."
                )
                self.setup_btn.set_label("Install Hardware Driver & Service")
                self._set_pill("SETUP NEEDED", "vcg-pill-warn")
        else:
            self.setup_banner.hide()
            if st["feature_enabled"]:
                if st["ac_online"] and st["current_behaviour"] == "inhibit-charge":
                    self._set_pill("ON • DIRECT AC", "vcg-pill-on")
                    self.toggle_desc.set_text(
                        f"Charging stopped at {st['stop_threshold']}%. Running directly from AC power."
                    )
                elif st["ac_online"]:
                    self._set_pill(f"ON • LIMIT {st['stop_threshold']}%", "vcg-pill-on")
                    self.toggle_desc.set_text(
                        f"Charging up to {st['stop_threshold']}% (resumes below {st['start_threshold']}%)."
                    )
                else:
                    self._set_pill("ON • BATTERY", "vcg-pill-on")
                    self.toggle_desc.set_text(
                        f"On battery power. Will cap charging at {st['stop_threshold']}% when plugged in."
                    )
            else:
                self._set_pill("OFF • NORMAL 100%", "vcg-pill-off")
                self.toggle_desc.set_text(
                    "Disabled. Laptop charges normally up to 100%."
                )

        self.reinstall_btn.set_sensitive(not self._busy and st["board_supported"])
        self.uninstall_btn.set_sensitive(
            not self._busy and (st["dkms_installed"] or st["system_installed"])
        )

    def _ctl_pkexec_prefix(self) -> list[str]:
        installed_ctl = ctl.get_installed_ctl()
        if installed_ctl is not None:
            return ["pkexec", str(installed_ctl)]
        return ["pkexec", sys.executable, str(Path(ctl.__file__).resolve())]

    def _run_privileged_async(
        self,
        cmd: list[str],
        start_msg: str,
        expand_log: bool = False,
        lock_switch: bool = True,
    ) -> None:
        self._set_busy(True, lock_switch=lock_switch)
        self.feedback_label.set_text(start_msg)
        if expand_log:
            self.expander.set_expanded(True)
            self.log_view.get_buffer().set_text("")

        def worker() -> None:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            assert proc.stdout is not None
            lines: list[str] = []
            for line in proc.stdout:
                lines.append(line)
                GLib.idle_add(self._append_log, line)
            rc = proc.wait()
            summary = lines[-1].strip() if lines else f"Exited with code {rc}"
            GLib.idle_add(self._on_cmd_finished, rc, summary)

        threading.Thread(target=worker, daemon=True).start()

    def _on_cmd_finished(self, rc: int, summary: str) -> None:
        self._set_busy(False)
        self._thresholds_initialized = False
        if rc == 0:
            self.feedback_label.set_text(summary)
        else:
            self.feedback_label.set_text(f"Action failed (code {rc}): {summary}")
        self.refresh_status()

    def _on_switch_toggled(self, _switch: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        if self._busy:
            return True
        action = "enable" if state else "disable"
        toggle_path = ctl.get_installed_toggle()
        if toggle_path is not None:
            cmd = ["pkexec", str(toggle_path), action]
        else:
            cmd = [*self._ctl_pkexec_prefix(), action]
        # Let GTK perform one smooth native slide animation while running toggle without grey flicker.
        self._run_privileged_async(
            cmd,
            "Turning Charge Guard ON..." if state else "Turning Charge Guard OFF...",
            lock_switch=False,
        )
        return False

    def _on_apply_thresholds(self, _button: Gtk.Button) -> None:
        start_val = int(self.spin_start.get_value())
        stop_val = int(self.spin_stop.get_value())
        if not (20 <= start_val < stop_val <= 100):
            self.feedback_label.set_text(
                "Invalid limits: Resume % must be >= 20 and strictly less than Stop % (<= 100)."
            )
            return
        cmd = [*self._ctl_pkexec_prefix(), "set-thresholds", str(start_val), str(stop_val)]
        self._run_privileged_async(
            cmd,
            f"Updating limits to {start_val}%..{stop_val}%...",
        )

    def _on_install_driver(self, _button: Gtk.Button) -> None:
        source_root = APP_ROOT if (APP_ROOT / "driver" / "hp-wmi.c").is_file() else ctl.GLOBAL_SHARE_DIR
        cmd = [
            "pkexec",
            sys.executable,
            str(Path(ctl.__file__).resolve()),
            "install-driver",
            "--source",
            str(source_root),
        ]
        self._run_privileged_async(
            cmd,
            "Installing DKMS hp-wmi driver and system service...",
            expand_log=True,
        )

    def _on_uninstall_driver(self, _button: Gtk.Button) -> None:
        cmd = [*self._ctl_pkexec_prefix(), "uninstall-driver"]
        self._run_privileged_async(
            cmd,
            "Uninstalling driver and restoring stock hp-wmi...",
            expand_log=True,
        )

    def _on_toggle_true_saver(self, _button: Gtk.Button) -> None:
        if self._busy:
            return
        turning_on = not self._saver_on
        self._set_busy(True, lock_switch=False)
        self.feedback_label.set_text(
            "Enabling True Battery Saver (Power Saver + 60 Hz)..."
            if turning_on
            else "Restoring Balanced + 144 Hz..."
        )

        def worker() -> None:
            rc = 0
            try:
                prefs = tune.read_applet_prefs()
                if turning_on:
                    msgs = tune.enable_true_battery_saver(
                        ctl, battery_rate=int(prefs.get("battery_rate", 60))
                    )
                else:
                    msgs = tune.restore_ac_profile(
                        profile=str(prefs.get("ac_profile", "balanced")),
                        ac_rate=int(prefs.get("ac_rate", 144)),
                    )
                summary = "; ".join(msgs)
            except Exception as exc:
                rc = 1
                summary = str(exc)
            GLib.idle_add(self._on_cmd_finished, rc, summary)

        threading.Thread(target=worker, daemon=True).start()

    def _on_launch_applet(self, _button: Gtk.Button) -> None:
        applet_script = APP_DIR / "victus_power_applet.py"
        if applet_script.is_file():
            subprocess.Popen(
                [sys.executable, str(applet_script)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.feedback_label.set_text("Tray applet launched in panel.")


def main() -> int:
    if _USE_WIN_GUI:
        try:
            import victus_win_gui  # noqa: E402
        except ImportError:
            from app import victus_win_gui  # noqa: E402
        return victus_win_gui.main()

    if "--check" in sys.argv:
        st = ctl.get_status()
        print(
            f"GUI check OK: board={st['board_name']} ready={st['charge_control_ready']} "
            f"power_input={st['power_input_display']!r}"
        )
        return 0

    win = VictusChargeGuardWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    win.refresh_status()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
