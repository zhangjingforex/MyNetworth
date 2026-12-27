#!/usr/bin/env python3
"""1-Click Standalone Desktop App entrypoint for MyNetWorth.

Starts the embedded local loopback engine automatically, opens MyNetWorth in a
clean desktop application window (Chrome/Chromium app mode), and cleanly stops
the embedded engine when the window is closed — no manual serve_networth.py step.
"""

from __future__ import annotations

from py.desktop_app import main

if __name__ == "__main__":
  raise SystemExit(main())
