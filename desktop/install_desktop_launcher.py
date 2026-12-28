#!/usr/bin/env python3
"""Install or uninstall the 1-click MyNetWorth standalone Desktop App shortcut.

Linux:
  - Installs scalable SVG icon to ~/.local/share/icons/hicolor/scalable/apps/mynetworth.svg
  - Installs app menu launcher to ~/.local/share/applications/mynetworth.desktop
  - Installs desktop icon to ~/Desktop/MyNetWorth.desktop (if ~/Desktop exists)
  - Refreshes desktop database & marks launcher trusted when supported

macOS:
  - Creates ~/Applications/MyNetWorth.app bundle launching mynetworth_app.py
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shlex
import shutil
import stat
import subprocess
import sys

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
  sys.path.insert(0, str(PROJECT_DIR))

try:
  from py.desktop_app import APP_WM_CLASS
except Exception:
  APP_WM_CLASS = "chrome-127.0.0.1__mynetworth-Default"

ICON_SRC = PROJECT_DIR / "desktop" / "mynetworth.svg"
ENTRYPOINT = PROJECT_DIR / "mynetworth_app.py"


def _desktop_entry_content(python_bin: str, entrypoint: Path, icon_name_or_path: str) -> str:
  exec_cmd = f"{shlex.quote(python_bin)} {shlex.quote(str(entrypoint))}"
  return "\n".join([
      "[Desktop Entry]",
      "Version=1.0",
      "Type=Application",
      "Name=MyNetWorth",
      "GenericName=Personal Net Worth & Portfolio Dashboard",
      "Comment=100% local & private multi-institution Net Worth, Holdings, Spending & Retirement dashboard",
      f"Exec={exec_cmd}",
      f"Path={entrypoint.parent}",
      f"Icon={icon_name_or_path}",
      "Terminal=false",
      "Categories=Finance;Office;",
      "Keywords=networth;portfolio;fidelity;schwab;finance;investing;retirement;",
      "StartupNotify=true",
      f"StartupWMClass={APP_WM_CLASS}",
      "",
  ])


def install_linux(
    *,
    home_dir: Path | None = None,
    python_bin: str | None = None,
    entrypoint: Path = ENTRYPOINT,
    icon_src: Path = ICON_SRC,
    skip_desktop: bool = False,
) -> dict[str, str]:
  home = (home_dir or Path.home()).resolve()
  py_exec = python_bin or sys.executable or shutil.which("python3") or "python3"
  ep = entrypoint.resolve()

  icon_dir = home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
  apps_dir = home / ".local" / "share" / "applications"
  icon_dir.mkdir(parents=True, exist_ok=True)
  apps_dir.mkdir(parents=True, exist_ok=True)

  icon_dst = icon_dir / "mynetworth.svg"
  if icon_src.is_file():
    shutil.copy2(icon_src, icon_dst)

  entry_txt = _desktop_entry_content(py_exec, ep, str(icon_dst if icon_dst.is_file() else "mynetworth"))

  app_desktop = apps_dir / "mynetworth.desktop"
  app_desktop.write_text(entry_txt, encoding="utf-8")
  app_desktop.chmod(0o755)

  installed: dict[str, str] = {
      "icon": str(icon_dst),
      "appMenu": str(app_desktop),
  }

  desktop_dir = home / "Desktop"
  if not skip_desktop and desktop_dir.is_dir():
    desk_shortcut = desktop_dir / "MyNetWorth.desktop"
    desk_shortcut.write_text(entry_txt, encoding="utf-8")
    desk_shortcut.chmod(0o755)
    installed["desktopShortcut"] = str(desk_shortcut)
    # Mark GNOME/Cinnamon desktop file as trusted if `gio` is available
    gio = shutil.which("gio")
    if gio:
      try:
        subprocess.run(
            [gio, "set", str(desk_shortcut), "metadata::trusted", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
      except Exception:
        pass

  # Ensure mynetworth_app.py itself is executable
  if ep.is_file():
    try:
      st = ep.stat()
      ep.chmod(st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
      pass

  upd = shutil.which("update-desktop-database")
  if upd and home == Path.home().resolve():
    try:
      subprocess.run([upd, str(apps_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
      pass

  icon_cache = shutil.which("gtk-update-icon-cache")
  if icon_cache and home == Path.home().resolve():
    try:
      hicolor_dir = home / ".local" / "share" / "icons" / "hicolor"
      subprocess.run([icon_cache, "-f", "-t", str(hicolor_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
      pass

  return installed


def uninstall_linux(*, home_dir: Path | None = None) -> list[str]:
  home = (home_dir or Path.home()).resolve()
  removed: list[str] = []
  targets = [
      home / ".local" / "share" / "applications" / "mynetworth.desktop",
      home / "Desktop" / "MyNetWorth.desktop",
      home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "mynetworth.svg",
  ]
  for p in targets:
    if p.is_file():
      try:
        p.unlink()
        removed.append(str(p))
      except OSError:
        pass
  return removed


def install_macos(
    *,
    home_dir: Path | None = None,
    python_bin: str | None = None,
    entrypoint: Path = ENTRYPOINT,
) -> dict[str, str]:
  home = (home_dir or Path.home()).resolve()
  py_exec = python_bin or sys.executable or shutil.which("python3") or "/usr/bin/python3"
  ep = entrypoint.resolve()

  app_dir = home / "Applications" / "MyNetWorth.app"
  mac_dir = app_dir / "Contents" / "MacOS"
  mac_dir.mkdir(parents=True, exist_ok=True)

  plist = app_dir / "Contents" / "Info.plist"
  plist.write_text(
      """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>MyNetWorth</string>
  <key>CFBundleDisplayName</key><string>MyNetWorth</string>
  <key>CFBundleIdentifier</key><string>com.mynetworth.desktop</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleExecutable</key><string>MyNetWorth</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict>
</plist>
""",
      encoding="utf-8",
  )

  launcher = mac_dir / "MyNetWorth"
  launcher.write_text(
      f"#!/bin/sh\nexec {shlex.quote(py_exec)} {shlex.quote(str(ep))} \"$@\"\n",
      encoding="utf-8",
  )
  launcher.chmod(0o755)
  return {"appBundle": str(app_dir)}


def main(argv: list[str] | None = None) -> int:
  ap = argparse.ArgumentParser(description="Install/uninstall the 1-click MyNetWorth Desktop App launcher.")
  ap.add_argument("--uninstall", action="store_true", help="Remove installed desktop shortcuts")
  ap.add_argument("--no-desktop", action="store_true", help="Install only in Applications menu (skip ~/Desktop)")
  args = ap.parse_args(argv)

  sys_name = platform.system()
  if args.uninstall:
    if sys_name == "Darwin":
      app_dir = Path.home() / "Applications" / "MyNetWorth.app"
      if app_dir.exists():
        shutil.rmtree(app_dir)
        print(f"Removed {app_dir}")
      return 0
    removed = uninstall_linux()
    print(f"Removed {len(removed)} file(s):" if removed else "No installed shortcuts found.")
    for r in removed:
      print(f"  - {r}")
    return 0

  if sys_name == "Darwin":
    res = install_macos()
  else:
    res = install_linux(skip_desktop=args.no_desktop)

  print("Installed MyNetWorth Standalone Desktop App launcher:")
  for k, v in res.items():
    print(f"  {k}: {v}")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
