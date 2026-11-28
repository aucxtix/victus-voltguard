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
