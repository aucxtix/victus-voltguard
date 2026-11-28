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
"""

