"""Modular single-file HTML builder for MyNetWorth (stdlib-only Python 3).

Assembles:
  - src/html/*.html (shell + partials via <!--__INCLUDE:name.html__-->)
  - src/css/*.css (ordered stylesheets)
  - src/js/manifest.json -> src/js/**/*.js (ordered JS modules inside one IIFE)
  - Shared schema payload from py/state_schema.py

Output is a single zero-dependency standalone networth_dashboard.html runnable
directly from file:// on any modern browser or served via serve_networth.py.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import webbrowser

from py.io_utils import write_text_atomic
from py.state_schema import client_schema_payload

BASE_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BASE_DIR / "src"
HTML_DIR = SRC_DIR / "html"
CSS_DIR = SRC_DIR / "css"
JS_DIR = SRC_DIR / "js"
JS_MANIFEST = JS_DIR / "manifest.json"
DEFAULT_OUTPUT = BASE_DIR / "networth_dashboard.html"

_INCLUDE_RE = re.compile(r"<!--__INCLUDE:([A-Za-z0-9_.\-/]+)__-->")
_LEFTOVER_TOKEN_RE = re.compile(r"__[A-Z0-9_]+(?:_JSON|_TEXT|_BUNDLE)__")


def _safe_json(obj: object) -> str:
  return (
      json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
      .replace("</", "<\\/")
      .replace("\u2028", "\\u2028")
      .replace("\u2029", "\\u2029")
  )


def assemble_html_shell(html_dir: Path = HTML_DIR) -> str:
  shell_path = html_dir / "shell.html"
  shell = shell_path.read_text(encoding="utf-8")
  root = html_dir.resolve()

  def _replace(match: re.Match[str]) -> str:
    rel = match.group(1)
    part_path = (html_dir / rel).resolve()
    if not part_path.is_relative_to(root) or not part_path.is_file():
      raise FileNotFoundError(f"HTML partial not found: {rel}")
    return part_path.read_text(encoding="utf-8").rstrip("\n")

  return _INCLUDE_RE.sub(_replace, shell)


def assemble_css(css_dir: Path = CSS_DIR) -> str:
  files = sorted(p for p in css_dir.glob("*.css") if p.is_file())
  if not files:
    raise FileNotFoundError(f"No CSS files found in {css_dir}")
  parts = []
  for p in files:
    parts.append(f"/* === {p.name} === */\n" + p.read_text(encoding="utf-8").rstrip())
  return "\n\n".join(parts)


def assemble_js(js_dir: Path = JS_DIR, manifest_path: Path = JS_MANIFEST) -> str:
  manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
  if not isinstance(manifest, list) or not manifest:
    raise ValueError(f"Invalid JS manifest: {manifest_path}")
  root = js_dir.resolve()
  parts = ['"use strict";\n(() => {']
  for rel in manifest:
    mod_path = (js_dir / rel).resolve()
    if not mod_path.is_relative_to(root) or not mod_path.is_file():
      raise FileNotFoundError(f"JS module listed in manifest not found: {rel}")
    body = mod_path.read_text(encoding="utf-8").rstrip()
    parts.append(f"\n  /* === {rel} === */\n{body}")
  parts.append("\n})();")
  return "\n".join(parts)


def build_html(output_path: Path = DEFAULT_OUTPUT) -> Path:
  shell = assemble_html_shell()
  css_bundle = assemble_css()
  js_bundle = assemble_js()
  schema_json = _safe_json(client_schema_payload())

  html = shell.replace("__CSS_BUNDLE__", css_bundle)
  html = html.replace("__SCHEMA_JSON__", schema_json)
  html = html.replace("__JS_BUNDLE__", js_bundle)

  leftover = _LEFTOVER_TOKEN_RE.findall(html)
  if leftover:
    raise ValueError(f"Unreplaced template tokens in built HTML: {sorted(set(leftover))}")

  write_text_atomic(output_path, html, mode=0o644)
  return output_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  p = argparse.ArgumentParser(description="Build standalone networth_dashboard.html")
  p.add_argument("-o", "--output", type=Path, default=DEFAULT_OUTPUT, help="Output HTML path")
  p.add_argument("--open", action="store_true", help="Open built HTML in default browser")
  return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  args = parse_args(argv)
  out = build_html(args.output)
  size_kb = out.stat().st_size / 1024.0
  print(f"Built {out} ({size_kb:.1f} KiB)")
  if args.open:
    webbrowser.open(out.resolve().as_uri())
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
