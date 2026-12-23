#!/usr/bin/env python3
"""Sync built networth_dashboard.html into the Android APK project's assets/."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = ROOT / "android" / "app" / "src" / "main" / "assets"


def sync_android_assets(dest: Path = DEFAULT_DEST, root: Path = ROOT) -> dict[str, int]:
  """Copy built networth_dashboard.html into android/app/src/main/assets/."""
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
  return {"files": 1, "bytes": dst_html.stat().st_size}


def main(argv: list[str] | None = None) -> int:
  ap = argparse.ArgumentParser(description="Sync MyNetWorth HTML bundle into Android app assets/")
  ap.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="Destination Android assets directory")
  args = ap.parse_args(argv)
  stats = sync_android_assets(dest=args.dest)
  print(f"Synced {stats['files']} asset file(s) ({stats['bytes']:,} bytes) to {args.dest}")
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
