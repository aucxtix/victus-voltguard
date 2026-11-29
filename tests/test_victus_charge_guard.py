#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Comprehensive unit, brute-force, CLI, and GTK GUI tests for Victus Charge Guard."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
APP_DIR = ROOT / "app"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(APP_DIR))


class TestVictusChargeController(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.psy = self.base / "power_supply"
        self.bat = self.psy / "BAT0"
        self.ac = self.psy / "ADP1"
        self.dmi = self.base / "dmi"
        self.cfg = self.base / "victus-charge-guard.conf"

        self.bat.mkdir(parents=True)
        self.ac.mkdir(parents=True)
        self.dmi.mkdir(parents=True)

        (self.dmi / "board_vendor").write_text("HP\n")
        (self.dmi / "board_name").write_text("8DCD\n")
        (self.dmi / "product_name").write_text("Victus by HP Gaming Laptop 15-fa2xxx\n")
        (self.dmi / "bios_version").write_text("F.07\n")

        (self.bat / "type").write_text("Battery\n")
        (self.bat / "present").write_text("1\n")
        (self.bat / "capacity").write_text("80\n")
        (self.bat / "status").write_text("Charging\n")
        (self.bat / "power_now").write_text("15000000\n")
        (self.bat / "voltage_now").write_text("12150000\n")
        (self.bat / "energy_full").write_text("45680000\n")
        (self.bat / "energy_full_design").write_text("52552000\n")
        (self.bat / "cycle_count").write_text("199\n")
        (self.bat / "charge_behaviour").write_text("[auto] inhibit-charge force-discharge\n")

        (self.ac / "type").write_text("Mains\n")
        (self.ac / "online").write_text("1\n")

        os.environ["VCG_POWER_SUPPLY_ROOT"] = str(self.psy)
        os.environ["VCG_DMI_ROOT"] = str(self.dmi)
        os.environ["VCG_CONFIG_PATH"] = str(self.cfg)
        os.environ["VCG_SKIP_ROOT_CHECK"] = "1"
        os.environ["VCG_SKIP_SYSTEMCTL"] = "1"

        import victus_charge_ctl as ctl
        self.ctl = importlib.reload(ctl)

    def tearDown(self) -> None:
        for key in (
            "VCG_POWER_SUPPLY_ROOT",
            "VCG_DMI_ROOT",
            "VCG_CONFIG_PATH",
            "VCG_SKIP_ROOT_CHECK",
            "VCG_SKIP_SYSTEMCTL",
        ):
            os.environ.pop(key, None)
        self.tmp.cleanup()

    def _set_behaviour(self, active: str) -> None:
        opts = ["auto", "inhibit-charge", "force-discharge"]
        rendered = " ".join(f"[{o}]" if o == active else o for o in opts)
        (self.bat / "charge_behaviour").write_text(rendered + "\n")

    def test_enable_immediately_inhibits_at_80_on_ac(self) -> None:
        msg = self.ctl.enable_guard()
        self.assertIn("inhibit-charge", msg)
        self.assertEqual((self.bat / "charge_behaviour").read_text().strip(), "inhibit-charge")
        self.assertEqual(self.ctl.read_config()["ENABLED"], 1)

    def test_disable_immediately_restores_auto(self) -> None:
        self.ctl.enable_guard()
        self._set_behaviour("inhibit-charge")
        msg = self.ctl.disable_guard()
        self.assertIn("auto", msg)
        self.assertEqual((self.bat / "charge_behaviour").read_text().strip(), "auto")
        self.assertEqual(self.ctl.read_config()["ENABLED"], 0)

    def test_hysteresis_brute_force_sweep(self) -> None:
        self.ctl.write_config(True, 75, 80)
        for cap in range(0, 101):
            (self.bat / "capacity").write_text(f"{cap}\n")
            for ac_val in ("0", "1"):
                (self.ac / "online").write_text(f"{ac_val}\n")
                for initial in ("auto", "inhibit-charge"):
                    self._set_behaviour(initial)
                    self.ctl.apply_policy()
                    raw = (self.bat / "charge_behaviour").read_text().strip()
                    result = raw if raw in ("auto", "inhibit-charge") else self.ctl.parse_charge_behaviour(raw)[0]
                    if ac_val == "0":
                        self.assertEqual(result, "auto", f"cap={cap} ac=0 init={initial}")
                    elif cap >= 80:
                        self.assertEqual(result, "inhibit-charge", f"cap={cap} ac=1 init={initial}")
                    elif cap <= 75:
                        self.assertEqual(result, "auto", f"cap={cap} ac=1 init={initial}")
                    else:
                        self.assertEqual(result, initial, f"cap={cap} ac=1 init={initial}")

    def test_power_input_all_modes(self) -> None:
        # 1. AC connected & Charging -> +15.0 W (Charging)
        st = self.ctl.get_status()
        self.assertEqual(st["power_input_w"], 15.0)
        self.assertEqual(st["power_input_display"], "+15.0 W (Charging)")
        self.assertEqual(st["battery_voltage_v"], 12.15)
        self.assertEqual(st["battery_health_pct"], 86.9)
        self.assertEqual(st["cycle_count"], 199)

        # 2. AC connected & Full / inhibit-charge (power_now=0) -> Direct AC (0.0 W to Battery)
        (self.bat / "status").write_text("Full\n")
        (self.bat / "power_now").write_text("0\n")
        self._set_behaviour("inhibit-charge")
        st = self.ctl.get_status()
        self.assertIsNone(st["power_input_w"])
        self.assertEqual(st["power_input_display"], "Direct AC (0.0 W to Battery)")

        # 3. AC unplugged & negative signed power_now -> -34.1 W (Battery Draw)
        (self.ac / "online").write_text("0\n")
        (self.bat / "status").write_text("Discharging\n")
        (self.bat / "power_now").write_text("-34095000\n")
        st = self.ctl.get_status()
        self.assertEqual(st["battery_power_w"], 34.09)
        self.assertEqual(st["power_input_display"], "-34.1 W (Battery Draw)")

        # 4. USB-C PD adapter online reporting real current_now & voltage_now -> 65.0 W (USB-C PD)
        usbc = self.psy / "ucsi-source-psy-USBC000:001"
        usbc.mkdir()
        (usbc / "type").write_text("USB\n")
        (usbc / "online").write_text("1\n")
        (usbc / "voltage_now").write_text("20000000\n")
        (usbc / "current_now").write_text("3250000\n")
        st = self.ctl.get_status()
        self.assertTrue(st["ac_online"])
        self.assertEqual(st["ac_source_type"], "USB-C PD")
        self.assertEqual(st["ac_power_w"], 65.0)
        self.assertEqual(st["power_input_w"], 65.0)
        self.assertEqual(st["power_input_display"], "65.0 W (USB-C PD)")

        # 5. USB-C PD with only negotiated max -> PD 100 W (Direct AC)
        (usbc / "voltage_now").write_text("0\n")
        (usbc / "current_now").write_text("0\n")
        (usbc / "voltage_max").write_text("20000000\n")
        (usbc / "current_max").write_text("5000000\n")
        (self.bat / "status").write_text("Not charging\n")
        (self.bat / "power_now").write_text("0\n")
        st = self.ctl.get_status()
        self.assertEqual(st["ac_negotiated_w"], 100.0)
        self.assertEqual(st["power_input_display"], "PD 100 W (Direct AC)")

    def test_power_fallbacks_current_and_hwmon(self) -> None:
        # Remove power_now, supply current_now * voltage_now
        (self.bat / "power_now").unlink()
        (self.bat / "current_now").write_text("-2500000\n")
        (self.bat / "voltage_now").write_text("12000000\n")
        st = self.ctl.get_status()
        self.assertEqual(st["battery_power_w"], 30.0)

        # Remove current_now, supply hwmon3/power1_input
        (self.bat / "current_now").unlink()
        hw = self.bat / "hwmon3"
        hw.mkdir()
        (hw / "power1_input").write_text("22400000\n")
        st = self.ctl.get_status()
        self.assertEqual(st["battery_power_w"], 22.4)

    def test_non_bat0_and_threshold_mode(self) -> None:
        shutil.rmtree(self.bat)
        shutil.rmtree(self.ac)
        bat1 = self.psy / "BAT1"
        ac0 = self.psy / "AC0"
        bat1.mkdir()
        ac0.mkdir()
        (self.dmi / "board_vendor").write_text("LENOVO\n")
        (self.dmi / "board_name").write_text("ThinkPad\n")
        (bat1 / "type").write_text("Battery\n")
        (bat1 / "present").write_text("1\n")
        (bat1 / "capacity").write_text("60\n")
        (bat1 / "status").write_text("Charging\n")
        (bat1 / "power_now").write_text("25000000\n")
        (bat1 / "charge_control_end_threshold").write_text("100\n")
        (bat1 / "charge_control_start_threshold").write_text("0\n")
        (ac0 / "type").write_text("Mains\n")
        (ac0 / "online").write_text("1\n")

        st = self.ctl.get_status()
        self.assertTrue(st["charge_control_ready"])
        self.assertEqual(st["control_mode"], "threshold")
        self.assertEqual(st["battery_name"], "BAT1")

        msg = self.ctl.enable_guard()
        self.assertIn("80%", msg)
        self.assertEqual((bat1 / "charge_control_end_threshold").read_text().strip(), "80")
        self.assertEqual((bat1 / "charge_control_start_threshold").read_text().strip(), "75")

        msg_off = self.ctl.disable_guard()
        self.assertIn("100%", msg_off)
        self.assertEqual((bat1 / "charge_control_end_threshold").read_text().strip(), "100")

    def test_corrupt_sysfs_never_crashes_status_and_invalid_inputs_fail(self) -> None:
        (self.bat / "capacity").write_text("not-a-number\n")
        (self.bat / "power_now").write_text("N/A\n")
        (self.bat / "voltage_now").write_text("bad\n")
        (self.bat / "cycle_count").write_text("-9\n")
        st = self.ctl.get_status()
        self.assertIsNone(st["capacity"])
        self.assertIsNone(st["battery_power_w"])
        self.assertIsNone(st["battery_voltage_v"])
        self.assertIsNone(st["cycle_count"])

        self.ctl.write_config(True, 75, 80)
        (self.bat / "capacity").write_text("150\n")
        with self.assertRaises(RuntimeError):
            self.ctl.apply_policy()

        with self.assertRaises(ValueError):
            self.ctl.write_config(True, 85, 80)
        with self.assertRaises(ValueError):
            self.ctl.write_config(True, 10, 80)
        with self.assertRaises(ValueError):
            self.ctl.write_config(True, 75, 105)

    def test_disabled_guard_does_not_touch_hardware(self) -> None:
        self.ctl.write_config(False, 75, 80)
        self._set_behaviour("auto")
        (self.bat / "capacity").write_text("95\n")
        res = self.ctl.apply_policy()
        self.assertIn("disabled", res)
        self.assertIn("[auto]", (self.bat / "charge_behaviour").read_text())

    def test_cli_end_to_end(self) -> None:
        env = dict(os.environ)
        cli = [sys.executable, str(BACKEND_DIR / "victus_charge_ctl.py")]

        r_status = subprocess.run([*cli, "status", "--json"], env=env, capture_output=True, text=True)
        self.assertEqual(r_status.returncode, 0, r_status.stderr)
        data = json.loads(r_status.stdout)
        self.assertEqual(data["power_input_display"], "+15.0 W (Charging)")

        r_bad = subprocess.run([*cli, "set-thresholds", "90", "80"], env=env, capture_output=True, text=True)
        self.assertNotEqual(r_bad.returncode, 0)

        r_thresh = subprocess.run([*cli, "set-thresholds", "65", "85"], env=env, capture_output=True, text=True)
        self.assertEqual(r_thresh.returncode, 0, r_thresh.stderr)
        self.assertEqual(self.ctl.read_config()["STOP_THRESHOLD"], 85)

        r_en = subprocess.run([*cli, "enable"], env=env, capture_output=True, text=True)
        self.assertEqual(r_en.returncode, 0, r_en.stderr)

        r_dis = subprocess.run([*cli, "disable"], env=env, capture_output=True, text=True)
        self.assertEqual(r_dis.returncode, 0, r_dis.stderr)

    def test_root_check_enforced_when_not_skipped(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("Running as root")
        os.environ.pop("VCG_SKIP_ROOT_CHECK", None)
        with self.assertRaises(PermissionError):
            self.ctl.enable_guard()


class TestGtkGui(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.psy = self.base / "power_supply"
        self.bat = self.psy / "BAT0"
        self.ac = self.psy / "ADP1"
        self.dmi = self.base / "dmi"
        self.cfg = self.base / "victus-charge-guard.conf"
        self.bat.mkdir(parents=True)
        self.ac.mkdir(parents=True)
        self.dmi.mkdir(parents=True)

        (self.dmi / "board_vendor").write_text("HP\n")
        (self.dmi / "board_name").write_text("8DCD\n")
        (self.dmi / "product_name").write_text("Victus by HP\n")
        (self.dmi / "bios_version").write_text("F.07\n")
        (self.bat / "type").write_text("Battery\n")
        (self.bat / "capacity").write_text("100\n")
        (self.bat / "status").write_text("Full\n")
        (self.bat / "power_now").write_text("0\n")
        (self.bat / "voltage_now").write_text("12140000\n")
        (self.bat / "energy_full").write_text("45680000\n")
        (self.bat / "energy_full_design").write_text("52552000\n")
        (self.bat / "charge_behaviour").write_text("auto [inhibit-charge] force-discharge\n")
        (self.ac / "type").write_text("Mains\n")
        (self.ac / "online").write_text("1\n")

        os.environ["VCG_POWER_SUPPLY_ROOT"] = str(self.psy)
        os.environ["VCG_DMI_ROOT"] = str(self.dmi)
        os.environ["VCG_CONFIG_PATH"] = str(self.cfg)
        os.environ["VCG_SKIP_ROOT_CHECK"] = "1"
        os.environ["VCG_SKIP_SYSTEMCTL"] = "1"

        import victus_charge_ctl as ctl
        import victus_charge_guard_gui as gui
        self.ctl = importlib.reload(ctl)
        self.gui = importlib.reload(gui)

    def tearDown(self) -> None:
        for key in (
            "VCG_POWER_SUPPLY_ROOT",
            "VCG_DMI_ROOT",
            "VCG_CONFIG_PATH",
            "VCG_SKIP_ROOT_CHECK",
            "VCG_SKIP_SYSTEMCTL",
        ):
            os.environ.pop(key, None)
        self.tmp.cleanup()

    def test_gui_displays_power_input_and_states(self) -> None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            self.skipTest("No display server for GTK window test")

        self.ctl.write_config(True, 75, 80)
        win = self.gui.VictusChargeGuardWindow()
        try:
            self.assertEqual(win.val_capacity.get_text(), "100%")
            self.assertEqual(win.val_bat_status.get_text(), "Full")
            self.assertEqual(win.val_ac.get_text(), "Connected (Mains AC)")
            self.assertEqual(win.val_power_input.get_text(), "Direct AC (0.0 W to Battery)")
            self.assertIn("12.14 V", win.val_health.get_text())
            self.assertIn("86.9% Health", win.val_health.get_text())
            self.assertTrue(win.guard_switch.get_sensitive())
            self.assertTrue(win.guard_switch.get_active())

            # Simulate Charging at 42.5 W
            (self.bat / "status").write_text("Charging\n")
            (self.bat / "power_now").write_text("42500000\n")
            (self.bat / "charge_behaviour").write_text("[auto] inhibit-charge force-discharge\n")
            win.refresh_status()
            self.assertEqual(win.val_power_input.get_text(), "+42.5 W (Charging)")

            # Simulate Unplugged drawing 28.2 W
            (self.ac / "online").write_text("0\n")
            (self.bat / "status").write_text("Discharging\n")
            (self.bat / "power_now").write_text("28200000\n")
            win.refresh_status()
            self.assertEqual(win.val_ac.get_text(), "Unplugged")
            self.assertEqual(win.val_power_input.get_text(), "-28.2 W (Battery Draw)")

            # Invalid threshold input rejected safely
            win.spin_start.set_value(90)
            win.spin_stop.set_value(80)
            win._on_apply_thresholds(win.apply_thresh_btn)
            self.assertIn("Invalid limits", win.feedback_label.get_text())

            # Linux Power Profile & Display telemetry + True Battery Saver button present
            self.assertIn("•", win.val_plan.get_text())
            self.assertTrue(win.saver_btn.get_sensitive())
            self.assertIn("Battery Saver:", win.saver_btn.get_label())
        finally:
            win.destroy()

    def test_switch_toggle_sync_and_revert(self) -> None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            self.skipTest("No display server for GTK window test")

        self.ctl.write_config(False, 75, 80)
        win = self.gui.VictusChargeGuardWindow()
        try:
            self.assertFalse(win.guard_switch.get_active())
            self.assertFalse(win.guard_switch.get_state())

            captured_cmds: list[tuple[list[str], bool]] = []
            win._run_privileged_async = lambda cmd, _msg, expand_log=False, lock_switch=True: (  # type: ignore[method-assign]
                captured_cmds.append((cmd, lock_switch))
            )

            # User toggles ON -> single smooth transition (returns False) & does not lock switch
            win.guard_switch.set_active(True)
            self.assertEqual(len(captured_cmds), 1)
            self.assertEqual(captured_cmds[0][0][-1], "enable")
            self.assertFalse(captured_cmds[0][1])

            # Simulate backend succeeding -> both active and state stay True
            self.ctl.write_config(True, 75, 80)
            win._on_cmd_finished(0, "Guard enabled.")
            self.assertTrue(win.guard_switch.get_active())
            self.assertTrue(win.guard_switch.get_state())

            # Simulate failed toggle OFF -> reverts both active and state back to True
            win.guard_switch.set_active(False)
            win._on_cmd_finished(126, "Dismissed")
            self.assertTrue(win.guard_switch.get_active())
            self.assertTrue(win.guard_switch.get_state())
        finally:
            win.destroy()


class TestStaticAssets(unittest.TestCase):
    def test_polkit_xml_valid(self) -> None:
        tree = ET.parse(ROOT / "system" / "com.victus.chargeguard.policy")
        actions = [el.attrib["id"] for el in tree.findall(".//action")]
        self.assertIn("com.victus.chargeguard.toggle", actions)
        self.assertIn("com.victus.chargeguard.manage", actions)

    def test_shell_scripts_syntax(self) -> None:
        for script in ROOT.glob("**/*.sh"):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=f"{script}: {res.stderr}")
        for script in (
            ROOT / "backend" / "victus-charge-guard-toggle",
            ROOT / "system" / "victus-charge-guard-sleep",
        ):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=f"{script}: {res.stderr}")


class TestWindowsSupport(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.status_file = self.base / "win_status.json"
        self.mode_file = self.base / "win_mode.txt"
        self.cfg = self.base / "win.conf"

        self._write_hw(capacity=82, ac_online=True, mode="auto", bat_status="Charging")

        os.environ["VCG_FORCE_PLATFORM"] = "win32"
        os.environ["VCG_WIN_STATUS_FILE"] = str(self.status_file)
        os.environ["VCG_WIN_MODE_FILE"] = str(self.mode_file)
        os.environ["VCG_CONFIG_PATH"] = str(self.cfg)
        os.environ["VCG_SKIP_ROOT_CHECK"] = "1"
        os.environ["VCG_SKIP_SYSTEMCTL"] = "1"

        import victus_wmi_win as win_mod
        import victus_charge_ctl as ctl
        self.win = importlib.reload(win_mod)
        self.ctl = importlib.reload(ctl)

    def tearDown(self) -> None:
        for key in (
            "VCG_FORCE_PLATFORM",
            "VCG_WIN_STATUS_FILE",
            "VCG_WIN_MODE_FILE",
            "VCG_CONFIG_PATH",
            "VCG_SKIP_ROOT_CHECK",
            "VCG_SKIP_SYSTEMCTL",
        ):
            os.environ.pop(key, None)
        import victus_charge_ctl as ctl
        importlib.reload(ctl)
        self.tmp.cleanup()

    def _write_hw(
        self,
        capacity: int = 80,
        ac_online: bool = True,
        mode: str = "auto",
        bat_status: str = "Not charging",
        wmi_ready: bool = True,
    ) -> None:
        payload = {
            "board_vendor": "HP",
            "board_name": "8DCD",
            "product_name": "Victus by HP Gaming Laptop 15-fa2xxx",
            "bios_version": "F.07",
            "wmi_ready": wmi_ready,
            "wmi_error": None if wmi_ready else "hpqBIntM WMI interface not found",
            "current_behaviour": mode if wmi_ready else None,
            "capacity": capacity,
            "ac_online": ac_online,
            "battery_status": bat_status,
            "power_now_w": 0.0,
            "battery_voltage_v": 12.6,
            "battery_health_pct": 86.9,
            "cycle_count": 199,
        }
        self.status_file.write_text(json.dumps(payload), encoding="utf-8")

    def test_windows_status_enable_disable_and_hysteresis(self) -> None:
        st = self.ctl.get_status()
        self.assertEqual(st["platform"], "windows")
        self.assertTrue(st["charge_control_ready"])
        self.assertEqual(st["power_input_display"], "Direct AC (0.0 W to Battery)")

        # Enable at 82% on AC -> immediately sets inhibit-charge
        msg = self.ctl.enable_guard()
        self.assertIn("inhibit-charge", msg)
        self.assertEqual(self.mode_file.read_text().strip(), "inhibit-charge")

        # Update reported mode to inhibit-charge; at 77% it stays inhibited
        self._write_hw(capacity=77, ac_online=True, mode="inhibit-charge")
        res = self.ctl.apply_policy()
        self.assertIn("kept inhibit-charge", res)

        # Drop to 75% -> switches back to auto
        self._write_hw(capacity=75, ac_online=True, mode="inhibit-charge")
        res = self.ctl.apply_policy()
        self.assertIn("set auto", res)
        self.assertEqual(self.mode_file.read_text().strip(), "auto")

        # Unplugged at 90% -> sets auto
        self._write_hw(capacity=90, ac_online=False, mode="inhibit-charge", bat_status="Discharging")
        res = self.ctl.apply_policy()
        self.assertIn("set auto", res)
        self.assertEqual(self.mode_file.read_text().strip(), "auto")

        # Disable -> forces auto
        self._write_hw(capacity=85, ac_online=True, mode="inhibit-charge")
        msg = self.ctl.disable_guard()
        self.assertIn("auto", msg)
        self.assertEqual(self.mode_file.read_text().strip(), "auto")

    def test_windows_wmi_unavailable_fails_safely(self) -> None:
        self._write_hw(wmi_ready=False)
        with self.assertRaises(RuntimeError):
            self.ctl.enable_guard()

    def test_windows_task_xml_valid_and_has_triggers(self) -> None:
        xml_str = self.win.build_task_xml(r"C:\Python312\pythonw.exe", r"C:\Program Files\VictusVoltGuard\backend\victus_charge_ctl.py")
        root = ET.fromstring(xml_str.encode("utf-8"))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertIsNotNone(root.find(".//t:BootTrigger", ns))
        self.assertIsNotNone(root.find(".//t:TimeTrigger", ns))
        self.assertEqual(len(root.findall(".//t:EventTrigger", ns)), 2)
        self.assertEqual(root.findtext(".//t:UserId", namespaces=ns), "S-1-5-18")
        self.assertIn("apply", root.findtext(".//t:Arguments", namespaces=ns) or "")

    def test_windows_gui_dispatch_check_without_gi(self) -> None:
        env = dict(os.environ)
        env["VCG_FORCE_PLATFORM"] = "win32"
        env["VCG_WIN_STATUS_FILE"] = str(self.status_file)
        env["VCG_CONFIG_PATH"] = str(self.cfg)
        # Run with a shadow empty gi blocker to prove Windows dispatch never imports GTK/gi
        blocker_dir = self.base / "no_gi"
        blocker_dir.mkdir()
        (blocker_dir / "gi.py").write_text("raise AssertionError('gi must not be imported on Windows')\n")
        env["PYTHONPATH"] = f"{blocker_dir}{os.pathsep}{ROOT}"
        res = subprocess.run(
            [sys.executable, str(ROOT / "app" / "victus_charge_guard_gui.py"), "--win-gui", "--check"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("Win GUI check OK: platform=windows", res.stdout)

    def test_windows_gui_formatting_and_elevated_toggle_logic(self) -> None:
        import victus_win_gui as win_gui

        self.assertEqual(win_gui.format_ac_label({"ac_online": True, "ac_source_type": "Mains AC"}), "Connected (Mains AC)")
        self.assertEqual(win_gui.format_ac_label({"ac_online": False}), "Unplugged")
        self.assertIn("12.60 V", win_gui.format_health_label({"battery_voltage_v": 12.6, "battery_health_pct": 86.9, "cycle_count": 199}))

    def test_windows_assets_present(self) -> None:
        for rel in (
            "windows/VictusWmiBridge.cs",
            "windows/install.ps1",
            "windows/uninstall.ps1",
            "windows/quick-start.bat",
            "app/victus_win_gui.py",
            "backend/victus_wmi_win.py",
        ):
            self.assertTrue((ROOT / rel).is_file(), msg=f"Missing {rel}")
        cs_src = (ROOT / "windows" / "VictusWmiBridge.cs").read_text(encoding="utf-8")
        self.assertIn("hpqBIntM", cs_src)
        self.assertIn("0x2B", cs_src)
        self.assertIn("hpqBIOSInt4", cs_src)
        self.assertIn("hpqBIOSInt0", cs_src)


class TestPowerApplet(unittest.TestCase):
    XRANDR_SAMPLE = (
        "Screen 0: minimum 8 x 8, current 1920 x 1080, maximum 32767 x 32767\n"
        "HDMI-0 disconnected (normal left inverted right x axis y axis)\n"
        "eDP-1-1 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 344mm x 193mm\n"
        "   1920x1080    144.00*+ 144.00 + 144.00    60.00  \n"
        "DP-1-1 disconnected (normal left inverted right x axis y axis)\n"
    )

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.pci = self.base / "pci"
        self.gpu_dev = self.pci / "0000:01:00.0"
        (self.gpu_dev / "power").mkdir(parents=True)
        (self.gpu_dev / "class").write_text("0x030000\n")
        (self.gpu_dev / "vendor").write_text("0x10de\n")
        (self.gpu_dev / "power_state").write_text("D3cold\n")
        (self.gpu_dev / "power" / "runtime_status").write_text("suspended\n")
        (self.gpu_dev / "power" / "control").write_text("auto\n")

        self.prefs_file = self.base / "applet.json"
        os.environ["VCG_PCI_ROOT"] = str(self.pci)
        os.environ["VCG_APPLET_CONFIG"] = str(self.prefs_file)

        import victus_power_tune as tune
        self.tune = importlib.reload(tune)

    def tearDown(self) -> None:
        os.environ.pop("VCG_PCI_ROOT", None)
        os.environ.pop("VCG_APPLET_CONFIG", None)
        self.tmp.cleanup()

    def test_xrandr_parser_and_rate_switching(self) -> None:
        info = self.tune.parse_xrandr_edp(self.XRANDR_SAMPLE)
        self.assertEqual(info["output"], "eDP-1-1")
        self.assertEqual(info["mode"], "1920x1080")
        self.assertEqual(info["current_rate"], 144.0)
        self.assertEqual(info["available_rates"], [60.0, 144.0])

        calls: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["xrandr", "--current"]:
                return subprocess.CompletedProcess(cmd, 0, self.XRANDR_SAMPLE, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        res = self.tune.set_display_rate(60, runner=fake_runner)
        self.assertIn("60 Hz", res)
        self.assertIn(["xrandr", "--output", "eDP-1-1", "--mode", "1920x1080", "--rate", "60.00"], calls)

        with self.assertRaises(RuntimeError):
            self.tune.set_display_rate(90, runner=fake_runner)

    def test_d3cold_gpu_never_wakes_with_nvidia_smi(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[0] == "prime-select":
                return subprocess.CompletedProcess(cmd, 0, "on-demand\n", "")
            return subprocess.CompletedProcess(cmd, 0, "11.5\n", "")

        gpu = self.tune.get_nvidia_gpu_state(runner=fake_runner)
        self.assertEqual(gpu["power_state"], "D3cold")
        self.assertIsNone(gpu["gpu_watts"])
        self.assertFalse(any(c[0] == "nvidia-smi" for c in calls))

        # When D0/active, nvidia-smi is queried safely
        (self.gpu_dev / "power_state").write_text("D0\n")
        (self.gpu_dev / "power" / "runtime_status").write_text("active\n")
        gpu2 = self.tune.get_nvidia_gpu_state(runner=fake_runner)
        self.assertEqual(gpu2["gpu_watts"], 11.5)

    def test_true_battery_saver_and_restore(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["powerprofilesctl", "get"]:
                return subprocess.CompletedProcess(cmd, 0, "performance\n", "")
            if cmd == ["powerprofilesctl", "list"]:
                return subprocess.CompletedProcess(cmd, 0, "* performance:\n  balanced:\n  power-saver:\n", "")
            if cmd == ["xrandr", "--current"]:
                return subprocess.CompletedProcess(cmd, 0, self.XRANDR_SAMPLE, "")
            if cmd[0] == "pgrep":
                return subprocess.CompletedProcess(cmd, 0, "2964\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        class FakeCtl:
            @staticmethod
            def get_status() -> dict:
                return {"charge_control_ready": True, "feature_enabled": False}

            @staticmethod
            def get_installed_toggle() -> Path:
                return Path("/usr/local/libexec/victus-charge-guard-toggle")

        actions = self.tune.enable_true_battery_saver(FakeCtl, runner=fake_runner, battery_rate=60)
        self.assertTrue(any("power-saver" in a for a in actions))
        self.assertTrue(any("60 Hz" in a for a in actions))
        self.assertTrue(any("Hidamari" in a for a in actions))
        self.assertIn(["powerprofilesctl", "set", "power-saver"], calls)
        self.assertIn(["xrandr", "--output", "eDP-1-1", "--mode", "1920x1080", "--rate", "60.00"], calls)

        restore_calls: list[list[str]] = []

        def restore_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            restore_calls.append(cmd)
            if cmd == ["powerprofilesctl", "get"]:
                return subprocess.CompletedProcess(cmd, 0, "power-saver\n", "")
            if cmd == ["powerprofilesctl", "list"]:
                return subprocess.CompletedProcess(cmd, 0, "  performance:\n  balanced:\n* power-saver:\n", "")
            if cmd == ["xrandr", "--current"]:
                x60 = self.XRANDR_SAMPLE.replace("144.00*+", "144.00 +").replace("60.00  ", "60.00* ")
                return subprocess.CompletedProcess(cmd, 0, x60, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        restored = self.tune.restore_ac_profile("balanced", 144, runner=restore_runner)
        self.assertTrue(any("balanced" in a for a in restored))
        self.assertTrue(any("144 Hz" in a for a in restored))

        # Wayland / xrandr failure should NOT block power-saver from applying
        def wayland_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            if cmd == ["powerprofilesctl", "get"]:
                return subprocess.CompletedProcess(cmd, 0, "performance\n", "")
            if cmd == ["powerprofilesctl", "list"]:
                return subprocess.CompletedProcess(cmd, 0, "* performance:\n  balanced:\n  power-saver:\n", "")
            if cmd == ["xrandr", "--current"]:
                return subprocess.CompletedProcess(cmd, 0, self.XRANDR_SAMPLE, "")
            if cmd[0] == "xrandr" and "--rate" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "xrandr: Configure crtc 0 failed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        wl_actions = self.tune.enable_true_battery_saver(FakeCtl, runner=wayland_runner, battery_rate=60)
        self.assertTrue(any("power-saver" in a for a in wl_actions))
        self.assertTrue(any("Display Hz unchanged" in a for a in wl_actions))

    def test_prefs_roundtrip_and_badge_formatting(self) -> None:
        self.tune.write_applet_prefs({"auto_battery_saver": True, "ac_profile": "balanced", "ac_rate": 144, "battery_rate": 60})
        loaded = self.tune.read_applet_prefs()
        self.assertTrue(loaded["auto_battery_saver"])

        import victus_power_applet as applet
        icon, label, tip = applet.format_panel_badge({
            "ctl": {
                "capacity": 72,
                "ac_online": False,
                "power_now_w": 8.4,
                "battery_status": "Discharging",
                "power_input_display": "-8.4 W (Battery Draw)",
                "feature_enabled": True,
                "current_behaviour": "auto",
            },
            "power_profile": "power-saver",
            "display": {"current_rate": 60.0},
            "gpu": {"prime_mode": "on-demand", "power_state": "D3cold", "gpu_watts": None},
            "hidamari_installed": True,
            "hidamari_running": False,
            "warnings": [],
        })
        self.assertEqual(label, "72% • 8.4W")
        self.assertEqual(icon, "battery-good-symbolic")
        self.assertIn("D3cold", tip)

    def test_applet_headless_check_and_gtk_instantiation(self) -> None:
        res = subprocess.run(
            [sys.executable, str(ROOT / "app" / "victus_power_applet.py"), "--check"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("Applet check OK:", res.stdout)

        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            import victus_power_applet as applet
            app = applet.VictusPowerApplet()
            self.assertGreater(len(app._menu.get_children()), 4)
            app.refresh()

    def test_windows_power_tuner_powercfg_and_display(self) -> None:
        win_disp = self.base / "win_disp.json"
        win_disp.write_text(json.dumps({
            "output": "Primary",
            "mode": "1920x1080",
            "current_rate": 144.0,
            "available_rates": [60.0, 144.0],
        }))
        os.environ["VCG_FORCE_PLATFORM"] = "win32"
        os.environ["VCG_WIN_DISPLAY_JSON"] = str(win_disp)
        os.environ["VCG_WIN_POWERCFG_MOCK"] = "1"
        try:
            tune_win = importlib.reload(self.tune)
            powercfg_out = (
                "Existing Power Schemes (* Active)\n"
                "-----------------------------------\n"
                "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced) *\n"
                "Power Scheme GUID: a1841308-3541-4fab-bc81-f71556f20b4a  (Power saver)\n"
                "Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (High performance)\n"
            )
            calls: list[list[str]] = []

            def fake_win_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd == ["powercfg", "/list"]:
                    return subprocess.CompletedProcess(cmd, 0, powercfg_out, "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            active, avail = tune_win.get_power_profile(runner=fake_win_runner)
            self.assertEqual(active, "balanced")
            self.assertEqual(avail, ["power-saver", "balanced", "performance"])

            class FakeWinCtl:
                @staticmethod
                def get_status() -> dict:
                    return {"charge_control_ready": True, "feature_enabled": False}

                @staticmethod
                def enable_guard() -> str:
                    return "enabled"

            actions = tune_win.enable_true_battery_saver(FakeWinCtl, runner=fake_win_runner, battery_rate=60)
            self.assertTrue(any("Power plan set to power-saver" in a for a in actions))
            self.assertTrue(any("60 Hz" in a for a in actions))
            self.assertTrue(any("80% Charge Guard enabled" in a for a in actions))
            self.assertIn(["powercfg", "/setactive", "a1841308-3541-4fab-bc81-f71556f20b4a"], calls)
            self.assertEqual(json.loads(win_disp.read_text())["current_rate"], 60.0)
        finally:
            os.environ.pop("VCG_FORCE_PLATFORM", None)
            os.environ.pop("VCG_WIN_DISPLAY_JSON", None)
            os.environ.pop("VCG_WIN_POWERCFG_MOCK", None)
            importlib.reload(self.tune)


if __name__ == "__main__":
    unittest.main(verbosity=2)
