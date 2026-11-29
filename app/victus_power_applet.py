#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Linux Mint Cinnamon / XApp system tray applet for Victus VoltGuard power tuning."""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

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

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp  # noqa: E402
except Exception:
    XApp = None  # type: ignore[assignment]

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3  # noqa: E402
except Exception:
    AyatanaAppIndicator3 = None  # type: ignore[assignment]


def format_panel_badge(diag: dict[str, Any]) -> tuple[str, str, str]:
    """Compute (icon_name, short_panel_label, tooltip_text) from diagnostics."""
    st = diag["ctl"]
    cap = st.get("capacity")
    cap_txt = f"{cap}%" if cap is not None else "?%"
    ac_online = st.get("ac_online")
    pwr = st.get("power_now_w")

    if ac_online is True:
        if st.get("feature_enabled") and st.get("current_behaviour") == "inhibit-charge":
            icon = "battery-full-charged-symbolic"
            label = f"{cap_txt} • AC"
        elif st.get("battery_status") == "Charging":
            icon = "battery-good-charging-symbolic"
            label = f"{cap_txt} ⚡"
        else:
            icon = "battery-full-symbolic"
            label = f"{cap_txt} • AC"
    else:
        icon = "battery-caution-symbolic" if (cap is not None and cap <= 25) else "battery-good-symbolic"
        pwr_txt = f"{pwr:.1f}W" if isinstance(pwr, (int, float)) else "BAT"
        label = f"{cap_txt} • {pwr_txt}"

    rate = diag["display"].get("current_rate")
    rate_txt = f"{round(rate)} Hz" if rate else "N/A"
    gpu = diag["gpu"]
    gpu_txt = f"{gpu.get('prime_mode') or 'N/A'} ({gpu.get('power_state') or 'N/A'}"
    if gpu.get("gpu_watts") is not None:
        gpu_txt += f", {gpu['gpu_watts']}W"
    gpu_txt += ")"

    lines = [
        f"Victus VoltGuard — {cap_txt} ({st.get('battery_status', 'Unknown')})",
        f"Power Input: {st.get('power_input_display', 'Unavailable')}",
        f"80% Charge Guard: {'ON' if st.get('feature_enabled') else 'OFF'} ({st.get('current_behaviour') or 'N/A'})",
        f"Profile: {diag.get('power_profile') or 'N/A'} | Display: {rate_txt}",
        f"NVIDIA GPU: {gpu_txt}",
    ]
    if diag.get("hidamari_installed"):
        lines.append(f"Hidamari Wallpaper: {'Running' if diag['hidamari_running'] else 'Paused'}")
    if diag.get("warnings"):
        lines.append("Drain Alerts: " + "; ".join(diag["warnings"]))

    return icon, label, "\n".join(lines)


class VictusPowerApplet:
    """Native Cinnamon XApp (or AyatanaAppIndicator3 fallback) battery-saver applet."""

    def __init__(self) -> None:
        self._busy = False
        self._prefs = tune.read_applet_prefs()
        self._last_ac_online: bool | None = None
        self._diag: dict[str, Any] = {}
        self._last_menu_key: tuple[Any, ...] | None = None

        if XApp is not None:
            self._backend = "xapp"
            self._status_icon = XApp.StatusIcon()
            self._status_icon.set_name("victus-voltguard")
            self._indicator = None
        elif AyatanaAppIndicator3 is not None:
            self._backend = "ayatana"
            self._status_icon = None
            self._indicator = AyatanaAppIndicator3.Indicator.new(
                "victus-voltguard",
                "battery-good-symbolic",
                AyatanaAppIndicator3.IndicatorCategory.HARDWARE,
            )
            self._indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
        else:
            raise RuntimeError("Neither XApp.StatusIcon nor AyatanaAppIndicator3 is available.")

        self._menu = Gtk.Menu()
        if self._status_icon is not None:
            self._status_icon.set_primary_menu(self._menu)
            self._status_icon.set_secondary_menu(self._menu)
        elif self._indicator is not None:
            self._indicator.set_menu(self._menu)

        self.refresh()
        GLib.timeout_add_seconds(3, self._on_tick)

    def _notify(self, title: str, body: str) -> None:
        if shutil.which("notify-send"):
            subprocess.Popen(
                ["notify-send", "-i", "battery", title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _run_async(self, fn: Any, title: str) -> None:
        if self._busy:
            return
        self._busy = True

        def worker() -> None:
            ok = True
            msg = ""
            try:
                res = fn()
                msg = ", ".join(res) if isinstance(res, list) else str(res)
            except Exception as exc:
                ok = False
                msg = str(exc)
            GLib.idle_add(self._on_action_done, ok, title, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_action_done(self, ok: bool, title: str, msg: str) -> None:
        self._busy = False
        if msg:
            self._notify(title if ok else f"{title} Failed", msg)
        self.refresh()

    def _on_tick(self) -> bool:
        if not self._busy:
            self.refresh()
        return True

    def refresh(self) -> None:
        diag = tune.collect_power_diagnostics(ctl)
        self._diag = diag
        ac_now = diag["ctl"].get("ac_online")

        # Handle optional Auto-On-Battery Smart Mode transitions
        if (
            self._prefs.get("auto_battery_saver")
            and self._last_ac_online is not None
            and ac_now is not None
            and ac_now != self._last_ac_online
            and not self._busy
        ):
            if ac_now is False:
                self._run_async(
                    lambda: tune.enable_true_battery_saver(
                        ctl, battery_rate=int(self._prefs.get("battery_rate", 60))
                    ),
                    "Auto Battery Saver",
                )
            else:
                self._run_async(
                    lambda: tune.restore_ac_profile(
                        profile=str(self._prefs.get("ac_profile", "balanced")),
                        ac_rate=int(self._prefs.get("ac_rate", 144)),
                    ),
                    "AC Profile Restored",
                )

        if ac_now is not None:
            self._last_ac_online = ac_now

        icon, label, tooltip = format_panel_badge(diag)
        if self._status_icon is not None:
            self._status_icon.set_icon_name(icon)
            self._status_icon.set_label(f" {label}")
            self._status_icon.set_tooltip_text(tooltip)
        elif self._indicator is not None:
            self._indicator.set_icon_full(icon, "Victus VoltGuard")
            self._indicator.set_label(label, "100% • 99.9W")

        st = diag["ctl"]
        menu_key = (
            st.get("capacity"),
            st.get("power_input_display"),
            st.get("feature_enabled"),
            st.get("charge_control_ready"),
            diag.get("power_profile"),
            tuple(diag.get("available_profiles", [])),
            diag["display"].get("current_rate"),
            tuple(diag["display"].get("available_rates", [])),
            diag.get("hidamari_installed"),
            diag.get("hidamari_running"),
            diag["gpu"].get("prime_mode"),
            diag.get("true_saver_active"),
            bool(self._prefs.get("auto_battery_saver")),
            tuple(diag.get("warnings", [])),
        )
        if not self._menu.get_visible() and menu_key != self._last_menu_key:
            self._rebuild_menu(diag)
            self._last_menu_key = menu_key

    def _rebuild_menu(self, diag: dict[str, Any]) -> None:
        for child in self._menu.get_children():
            self._menu.remove(child)
            child.destroy()

        st = diag["ctl"]
        cap = st.get("capacity")
        hdr_txt = f"{cap if cap is not None else '?'}% • {st.get('power_input_display', 'N/A')}"
        hdr = Gtk.MenuItem(label=hdr_txt)
        hdr.set_sensitive(False)
        self._menu.append(hdr)

        for warn in diag.get("warnings", []):
            w_item = Gtk.MenuItem(label=f"⚠ {warn}")
            w_item.set_sensitive(False)
            self._menu.append(w_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        # 1. One-click True Battery Saver toggle
        saver_item = Gtk.CheckMenuItem(label="⚡ True Battery Saver (60Hz + PowerSaver + Pause Video)")
        saver_item.set_active(bool(diag["true_saver_active"]))
        saver_item.connect("toggled", self._on_toggle_true_saver)
        self._menu.append(saver_item)

        # 2. 80% Charge Guard toggle
        guard_item = Gtk.CheckMenuItem(label="🔋 80% Charge Guard (Direct AC Mode)")
        guard_item.set_active(bool(st.get("feature_enabled")))
        guard_item.set_sensitive(bool(st.get("charge_control_ready")))
        guard_item.connect("toggled", self._on_toggle_charge_guard)
        self._menu.append(guard_item)

        # 3. Power Profile submenu
        if diag.get("available_profiles"):
            prof_root = Gtk.MenuItem(label=f"⚙ Power Profile ({diag.get('power_profile') or 'N/A'})")
            prof_sub = Gtk.Menu()
            for prof in diag["available_profiles"]:
                p_item = Gtk.CheckMenuItem(label=prof)
                p_item.set_active(prof == diag.get("power_profile"))
                p_item.connect("toggled", self._on_select_profile, prof)
                prof_sub.append(p_item)
            prof_root.set_submenu(prof_sub)
            self._menu.append(prof_root)

        # 4. Refresh Rate submenu
        disp = diag["display"]
        if disp.get("output") and disp.get("available_rates"):
            cur_r = round(disp["current_rate"]) if disp.get("current_rate") else "?"
            rate_root = Gtk.MenuItem(label=f"🖥 Refresh Rate ({cur_r} Hz)")
            rate_sub = Gtk.Menu()
            for rate in sorted({round(r) for r in disp["available_rates"]}):
                r_item = Gtk.CheckMenuItem(label=f"{rate} Hz")
                r_item.set_active(cur_r == rate)
                r_item.connect("toggled", self._on_select_rate, rate)
                rate_sub.append(r_item)
            rate_root.set_submenu(rate_sub)
            self._menu.append(rate_root)

        # 5. Hidamari live wallpaper toggle
        if diag.get("hidamari_installed"):
            h_running = bool(diag.get("hidamari_running"))
            h_label = "⏸ Pause Hidamari Wallpaper (Saves GPU)" if h_running else "▶ Resume Hidamari Wallpaper"
            h_item = Gtk.MenuItem(label=h_label)
            h_item.connect("activate", lambda _w: self._run_async(
                lambda: tune.set_hidamari_running(not h_running),
                "Hidamari Wallpaper",
            ))
            self._menu.append(h_item)

        # 6. NVIDIA PRIME switcher if stuck in 'nvidia' mode
        gpu = diag["gpu"]
        if gpu.get("prime_mode") == "nvidia" and shutil.which("prime-select"):
            nv_item = Gtk.MenuItem(label="🎮 Switch GPU to On-Demand (Saves ~12W, Reboot)")
            nv_item.connect("activate", self._on_switch_prime_ondemand)
            self._menu.append(nv_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        # 7. Auto Battery Saver on unplug
        auto_item = Gtk.CheckMenuItem(label="🔄 Auto Battery Saver When Unplugged")
        auto_item.set_active(bool(self._prefs.get("auto_battery_saver")))
        auto_item.connect("toggled", self._on_toggle_auto_unplug)
        self._menu.append(auto_item)

        # 8. Open Full Dashboard
        dash_item = Gtk.MenuItem(label="📊 Open VoltGuard Dashboard")
        dash_item.connect("activate", self._on_open_dashboard)
        self._menu.append(dash_item)

        quit_item = Gtk.MenuItem(label="✕ Quit Applet")
        quit_item.connect("activate", lambda _w: Gtk.main_quit())
        self._menu.append(quit_item)

        self._menu.show_all()

    def _on_toggle_true_saver(self, item: Gtk.CheckMenuItem) -> None:
        if item.get_active() == bool(self._diag.get("true_saver_active")):
            return
        if item.get_active():
            self._run_async(
                lambda: tune.enable_true_battery_saver(
                    ctl, battery_rate=int(self._prefs.get("battery_rate", 60))
                ),
                "True Battery Saver",
            )
        else:
            self._run_async(
                lambda: tune.restore_ac_profile(
                    profile=str(self._prefs.get("ac_profile", "balanced")),
                    ac_rate=int(self._prefs.get("ac_rate", 144)),
                ),
                "Balanced / AC Profile",
            )

    def _on_toggle_charge_guard(self, item: Gtk.CheckMenuItem) -> None:
        current = bool(self._diag.get("ctl", {}).get("feature_enabled"))
        if item.get_active() == current:
            return
        action = "enable" if item.get_active() else "disable"

        def do_toggle() -> str:
            toggle = ctl.get_installed_toggle()
            if toggle is not None:
                cmd = ["pkexec", str(toggle), action]
            else:
                cmd = ["pkexec", sys.executable, str(Path(ctl.__file__).resolve()), action]
            res = subprocess.run(cmd, text=True, capture_output=True, check=False)
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or f"pkexec exited {res.returncode}")
            return res.stdout.strip() or f"Charge Guard {action}d"

        self._run_async(do_toggle, "80% Charge Guard")

    def _on_select_profile(self, item: Gtk.CheckMenuItem, prof: str) -> None:
        if not item.get_active() or prof == self._diag.get("power_profile"):
            return
        if prof in ("balanced", "performance"):
            self._prefs["ac_profile"] = prof
            tune.write_applet_prefs(self._prefs)
        self._run_async(lambda: tune.set_power_profile(prof), "Power Profile")

    def _on_select_rate(self, item: Gtk.CheckMenuItem, rate: int) -> None:
        cur = self._diag.get("display", {}).get("current_rate")
        if not item.get_active() or (cur is not None and round(cur) == rate):
            return
        if rate >= 100:
            self._prefs["ac_rate"] = rate
            tune.write_applet_prefs(self._prefs)
        self._run_async(lambda: tune.set_display_rate(rate), "Display Refresh Rate")

    def _on_switch_prime_ondemand(self, _item: Gtk.MenuItem) -> None:
        def do_prime() -> str:
            res = subprocess.run(
                ["pkexec", "prime-select", "on-demand"],
                text=True,
                capture_output=True,
                check=False,
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or f"prime-select exited {res.returncode}")
            return "NVIDIA PRIME switched to on-demand. Reboot once to save ~12W idle!"

        self._run_async(do_prime, "NVIDIA PRIME")

    def _on_toggle_auto_unplug(self, item: Gtk.CheckMenuItem) -> None:
        self._prefs["auto_battery_saver"] = bool(item.get_active())
        tune.write_applet_prefs(self._prefs)

    def _on_open_dashboard(self, _item: Gtk.MenuItem) -> None:
        subprocess.Popen(
            [sys.executable, str(APP_DIR / "victus_charge_guard_gui.py")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def main() -> int:
    if "--check" in sys.argv:
        diag = tune.collect_power_diagnostics(ctl)
        icon, label, _ = format_panel_badge(diag)
        print(
            f"Applet check OK: badge={label!r} icon={icon} "
            f"xapp={XApp is not None} ayatana={AyatanaAppIndicator3 is not None} "
            f"warnings={len(diag['warnings'])}"
        )
        return 0

    lock_path = Path(f"/tmp/victus-voltguard-applet-{os.getuid()}.lock")
    lock_fh = lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Victus VoltGuard Applet is already running.")
        return 0

    VictusPowerApplet()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
