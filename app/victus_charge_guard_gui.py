#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Victus Charge Guard GTK3 desktop application."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_ROOT / "backend"
if BACKEND_DIR.is_dir() and str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
elif str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

try:
    import victus_charge_ctl as ctl  # noqa: E402
except ImportError:
    from backend import victus_charge_ctl as ctl  # noqa: E402

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

