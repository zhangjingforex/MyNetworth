#!/usr/bin/env python3
"""Sync built networth_dashboard.html and embedded Python backend into the Android APK project."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ASSETS_DEST = ROOT / "android" / "app" / "src" / "main" / "assets"
DEFAULT_PYTHON_DEST = ROOT / "android" / "app" / "src" / "main" / "python"

_SKIP_PY_FILES = {"sync_android_assets.py", "desktop_app.py"}


def sync_android_assets(
    dest: Path = DEFAULT_ASSETS_DEST,
    root: Path = ROOT,
    python_dest: Path | None = None,
) -> dict[str, int]:
  """Copy networth_dashboard.html into assets/ and py/*.py into python/ for Chaquopy."""
  html_src = root / "networth_dashboard.html"
  if not html_src.is_file():
    raise FileNotFoundError(
        f"Missing built dashboard HTML: {html_src}. Run python3 -m py.builder first."
    )

  if dest.exists():
    shutil.rmtree(dest)
  dest.mkdir(parents=True, exist_ok=True)

  dst_html = dest / "networth_dashboard.html"
  shutil.copy2(html_src, dst_html)

  py_dir = root / "py"
  eff_py_dest = python_dest if python_dest is not None else (dest.parent / "python")
  if eff_py_dest.exists():
    shutil.rmtree(eff_py_dest)
  eff_py_dest.mkdir(parents=True, exist_ok=True)

  py_files_copied = 0
  if py_dir.is_dir():
    pkg_dst = eff_py_dest / "py"
    pkg_dst.mkdir(parents=True, exist_ok=True)
    for src_file in sorted(py_dir.glob("*.py")):
      if src_file.name in _SKIP_PY_FILES:
        continue
      shutil.copy2(src_file, pkg_dst / src_file.name)
      py_files_copied += 1

    # Ensure py/__init__.py exists so `import py.server` always works inside Chaquopy zipimport
    init_dst = pkg_dst / "__init__.py"
    if not init_dst.is_file():
      init_dst.write_text('"""MyNetWorth embedded Python backend package."""\n', encoding="utf-8")
      py_files_copied += 1

    # Expose top-level android_server module for Chaquopy Python.getInstance().getModule("android_server")
    entry_src = py_dir / "android_server.py"
    if entry_src.is_file():
      shutil.copy2(entry_src, eff_py_dest / "android_server.py")
      py_files_copied += 1

  return {
      "files": 1 + py_files_copied,
      "html_bytes": dst_html.stat().st_size,
      "python_files": py_files_copied,
  }


def main(argv: list[str] | None = None) -> int:
  ap = argparse.ArgumentParser(description="Sync MyNetWorth HTML & Python backend into Android project")
  ap.add_argument("--dest", type=Path, default=DEFAULT_ASSETS_DEST, help="Destination Android assets directory")
  ap.add_argument("--python-dest", type=Path, default=None, help="Destination Android python/ directory")
  args = ap.parse_args(argv)
  stats = sync_android_assets(dest=args.dest, python_dest=args.python_dest)
  print(
      f"Synced networth_dashboard.html ({stats['html_bytes']:,} bytes) + "
      f"{stats['python_files']} Python backend file(s) into {args.dest.parent}"
  )
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
