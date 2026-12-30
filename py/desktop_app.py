"""Standalone zero-dependency Desktop App launcher for MyNetWorth.

Embeds the local 127.0.0.1 MyNetWorth engine (same architecture as the standalone
Android app) inside a single 1-click desktop application lifecycle:
  1. Checks if a MyNetWorth instance is already running locally (single-instance
     guard) — if healthy, opens/focuses a window to the existing instance without
     spawning a duplicate server.
  2. Otherwise starts the embedded loopback server (preferred port 8780 with
     automatic fallback to any free local port), folder watcher, SnapTrade/Plaid
     auto-sync, Federal Reserve benchmarks, and live quote enricher.
  3. Opens a clean, chromeless desktop app window via Chrome/Chromium/Brave/Edge
     `--app=<url>/mynetworth` with a dedicated persistent browser profile and
     Wayland/X11 WM class `chrome-127.0.0.1__mynetworth-Default` so GNOME/Wayland
     and X11 match the running window to the pinned `mynetworth.desktop` icon
     (or falls back gracefully to pywebview / system default browser).
  4. Automatically stops all background jobs and shuts down the embedded server
     as soon as the app window closes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import urlsplit, urlunsplit
import urllib.request
import webbrowser

try:
  import fcntl
except ImportError:  # Windows
  fcntl = None  # type: ignore[assignment]

from py.builder import build_html
from py.market_quotes import fetch_market_quotes
from py.server import (
    DEFAULT_AI_CFG,
    DEFAULT_ARCHIVE,
    DEFAULT_GDRIVE_CFG,
    DEFAULT_GITHUB_CFG,
    DEFAULT_HOST,
    DEFAULT_HTML,
    DEFAULT_IMPORTS,
    DEFAULT_PLAID_CFG,
    DEFAULT_PORT,
    DEFAULT_SNAPTRADE_CFG,
    DEFAULT_VAULT,
    DEFAULT_WIFI_CFG,
    PROJECT_DIR,
    create_server,
)

APP_URL_PATH = "/mynetworth"
APP_PROFILE_NAME = "Default"
APP_WM_CLASS = "chrome-127.0.0.1__mynetworth-Default"
DEFAULT_WINDOW_WIDTH = 1480
DEFAULT_WINDOW_HEIGHT = 920


def compute_app_window_url(url: str) -> str:
  """Normalize a root loopback URL to `/mynetworth` so Chrome Wayland emits a unique,
  port-independent `xdg_toplevel.app_id` (`chrome-127.0.0.1__mynetworth-Default`)."""
  parts = urlsplit(str(url or "").strip())
  if not parts.scheme or not parts.netloc:
    return url
  path = parts.path or ""
  if path in ("", "/"):
    path = APP_URL_PATH
  return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def default_runtime_dir() -> Path:
  """Return per-user runtime/cache directory for instance lockfile & logs."""
  sys_name = platform.system()
  if sys_name == "Darwin":
    base = Path.home() / "Library" / "Caches" / "MyNetWorth"
  elif sys_name == "Windows":
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "MyNetWorth"
  else:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "mynetworth"
  return base.resolve()


def default_browser_profile_dir() -> Path:
  """Return persistent browser profile directory for Chrome/Chromium --app mode."""
  sys_name = platform.system()
  if sys_name == "Darwin":
    base = Path.home() / "Library" / "Application Support" / "MyNetWorth" / "browser-profile"
  elif sys_name == "Windows":
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "MyNetWorth" / "browser-profile"
  else:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "mynetworth" / "browser-profile"
  return base.resolve()


def find_app_mode_browser() -> str | None:
  """Locate an installed Chromium-based browser supporting native `--app=<url>` windows."""
  env_override = os.environ.get("MYNETWORTH_BROWSER", "").strip()
  if env_override:
    p = shutil.which(env_override) or (env_override if os.path.isfile(env_override) else None)
    if p:
      return p

  sys_name = platform.system()
  candidates: list[str] = []
  if sys_name == "Darwin":
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
  elif sys_name == "Windows":
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    la = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(la, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ]
  else:
    for bin_name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "brave-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
    ):
      found = shutil.which(bin_name)
      if found:
        return found

  for cand in candidates:
    if cand and os.path.isfile(cand):
      return cand
  return None


def build_app_browser_cmd(
    browser_bin: str,
    url: str,
    profile_dir: Path,
    *,
    width: int = DEFAULT_WINDOW_WIDTH,
    height: int = DEFAULT_WINDOW_HEIGHT,
) -> list[str]:
  """Build command line for a clean, chromeless desktop app window."""
  app_url = compute_app_window_url(url)
  return [
      browser_bin,
      f"--app={app_url}",
      f"--user-data-dir={profile_dir}",
      f"--profile-directory={APP_PROFILE_NAME}",
      f"--class={APP_WM_CLASS}",
      f"--window-size={int(width)},{int(height)}",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-sync",
  ]


def is_server_healthy(url: str, *, timeout: float = 1.5) -> bool:
  """Return True if a local MyNetWorth engine is actively serving `url`."""
  parts = urlsplit(str(url or "").strip())
  if parts.scheme and parts.netloc:
    check_url = f"{parts.scheme}://{parts.netloc}/api/vault?since=0"
  else:
    check_url = url.rstrip("/") + "/api/vault?since=0"
  try:
    req = urllib.request.Request(check_url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      if resp.status != 200:
        return False
      data = json.loads(resp.read().decode("utf-8", errors="replace"))
      return isinstance(data, dict) and "rev" in data
  except Exception:
    return False


def _choose_bind_port(host: str, preferred_port: int) -> int:
  """Use preferred_port if available, otherwise fall back to an ephemeral free port (0)."""
  if preferred_port <= 0:
    return 0
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
      sock.bind((host, preferred_port))
      return preferred_port
    except OSError:
      return 0


def compute_backend_code_fingerprint() -> str:
  """Return a lightweight fingerprint of `py/*.py` so stale running engines auto-restart on relaunch."""
  py_dir = Path(__file__).resolve().parent
  parts: list[str] = []
  if py_dir.is_dir():
    for p in sorted(py_dir.glob("*.py")):
      try:
        st = p.stat()
        parts.append(f"{p.name}:{st.st_size}:{int(st.st_mtime)}")
      except OSError:
        pass
  return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def read_running_instance_url(
    runtime_dir: Path,
    *,
    preferred_host: str = DEFAULT_HOST,
    preferred_port: int = DEFAULT_PORT,
    require_fresh_code: bool = False,
) -> str | None:
  """Return the URL of an already-running healthy local MyNetWorth instance, if any.
  When `require_fresh_code=True` and the existing desktop instance was started before backend
  Python files changed on disk, gracefully stops the stale PID so a fresh engine launches."""
  inst_file = runtime_dir / "desktop_instance.json"
  if inst_file.is_file():
    try:
      info = json.loads(inst_file.read_text(encoding="utf-8"))
      url = str(info.get("url") or "").strip()
      if url and is_server_healthy(url, timeout=1.0):
        cur_fp = compute_backend_code_fingerprint()
        old_fp = str(info.get("codeFingerprint") or "")
        pid = int(info.get("pid") or 0)
        if require_fresh_code and old_fp != cur_fp and pid > 1 and pid != os.getpid():
          try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and is_server_healthy(url, timeout=0.3):
              time.sleep(0.15)
          except OSError:
            pass
          if not is_server_healthy(url, timeout=0.3):
            return None
        return url
    except Exception:
      pass
  # Also detect a manually started serve_networth.py on the default port
  if preferred_port > 0:
    cand = f"http://{preferred_host}:{preferred_port}/"
    if is_server_healthy(cand, timeout=0.8):
      return cand
  return None


class DesktopAppSession:
  """Manages embedded loopback engine lifecycle & single-instance coordination."""

  def __init__(
      self,
      *,
      host: str = DEFAULT_HOST,
      preferred_port: int = DEFAULT_PORT,
      html_path: Path = DEFAULT_HTML,
      vault_path: Path = DEFAULT_VAULT,
      snaptrade_config_path: Path = DEFAULT_SNAPTRADE_CFG,
      plaid_config_path: Path = DEFAULT_PLAID_CFG,
      ai_config_path: Path = DEFAULT_AI_CFG,
      gdrive_config_path: Path = DEFAULT_GDRIVE_CFG,
      wifi_config_path: Path = DEFAULT_WIFI_CFG,
      github_config_path: Path = DEFAULT_GITHUB_CFG,
      imports_dir: Path = DEFAULT_IMPORTS,
      archive_dir: Path = DEFAULT_ARCHIVE,
      runtime_dir: Path | None = None,
      watch_downloads: bool = False,
      rebuild: bool = False,
      quote_fetcher: object = fetch_market_quotes,
      start_background_jobs: bool = True,
  ) -> None:
    self.host = host
    self.preferred_port = int(preferred_port)
    self.html_path = html_path.resolve()
    self.vault_path = vault_path.resolve()
    self.snaptrade_config_path = snaptrade_config_path.resolve()
    self.plaid_config_path = plaid_config_path.resolve()
    self.ai_config_path = ai_config_path.resolve()
    self.gdrive_config_path = gdrive_config_path.resolve()
    self.wifi_config_path = wifi_config_path.resolve()
    self.github_config_path = github_config_path.resolve()
    self.imports_dir = imports_dir.resolve()
    self.archive_dir = archive_dir.resolve()
    self.runtime_dir = (runtime_dir or default_runtime_dir()).resolve()
    self.watch_downloads = bool(watch_downloads)
    self.rebuild = bool(rebuild)
    self.quote_fetcher = quote_fetcher
    self.start_background_jobs = bool(start_background_jobs)

    self._lock_fh: Any = None
    self._server: Any = None
    self._server_thread: threading.Thread | None = None
    self.url: str = ""
    self.reused_existing: bool = False

  def _acquire_lock(self) -> bool:
    self.runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_path = self.runtime_dir / "desktop_instance.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    if fcntl is not None:
      try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
      except OSError:
        fh.close()
        return False
    self._lock_fh = fh
    return True

  def _write_instance_file(self, port: int) -> None:
    inst_path = self.runtime_dir / "desktop_instance.json"
    payload = {
        "pid": os.getpid(),
        "host": self.host,
        "port": port,
        "url": self.url,
        "vault": str(self.vault_path),
        "codeFingerprint": compute_backend_code_fingerprint(),
        "startedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    inst_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
      os.chmod(inst_path, 0o600)
    except OSError:
      pass

  def _remove_instance_file(self) -> None:
    inst_path = self.runtime_dir / "desktop_instance.json"
    try:
      if inst_path.is_file():
        info = json.loads(inst_path.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
          inst_path.unlink()
    except Exception:
      pass

  def start(self) -> str:
    """Start embedded loopback server or attach to an already-running healthy instance."""
    existing = read_running_instance_url(
        self.runtime_dir,
        preferred_host=self.host,
        preferred_port=self.preferred_port,
        require_fresh_code=True,
    )
    if existing:
      self.url = existing
      self.reused_existing = True
      return self.url

    got_lock = self._acquire_lock()
    if not got_lock:
      # Another launcher instance is mid-startup — wait briefly for it to come up
      deadline = time.monotonic() + 6.0
      while time.monotonic() < deadline:
        existing = read_running_instance_url(
            self.runtime_dir,
            preferred_host=self.host,
            preferred_port=self.preferred_port,
        )
        if existing:
          self.url = existing
          self.reused_existing = True
          return self.url
        time.sleep(0.15)

    if self.rebuild or not self.html_path.is_file():
      build_html(self.html_path)

    bind_port = _choose_bind_port(self.host, self.preferred_port)
    srv = create_server(
        host=self.host,
        port=bind_port,
        html_path=self.html_path,
        vault_path=self.vault_path,
        imports_dir=self.imports_dir,
        archive_dir=self.archive_dir,
        snaptrade_config_path=self.snaptrade_config_path,
        plaid_config_path=self.plaid_config_path,
        ai_config_path=self.ai_config_path,
        gdrive_config_path=self.gdrive_config_path,
        wifi_config_path=self.wifi_config_path,
        github_config_path=self.github_config_path,
        watch_downloads=self.watch_downloads,
        quote_fetcher=self.quote_fetcher,
    )

    if self.start_background_jobs:
      srv.watcher.start()
      srv.snaptrade_mgr.start_auto_sync()
      srv.plaid_mgr.start_auto_sync()
      srv.fed_mgr.start_auto_refresh()
      srv.ext_quote_mgr.start_auto_sync()
      srv.gdrive_mgr.start_auto_sync()
      srv.wifi_mgr.start_auto_sync()
      srv.github_mgr.start_auto_sync()
      if self.quote_fetcher is not None:
        qf = self.quote_fetcher
        threading.Thread(
            target=lambda: srv.vault_store.enrich_market_quotes(qf, force=False),
            name="desktop-startup-quote-enricher",
            daemon=True,
        ).start()

    thread = threading.Thread(
        target=srv.serve_forever,
        name="mynetworth-desktop-httpd",
        daemon=True,
    )
    thread.start()

    actual_port = int(srv.server_address[1])
    self._server = srv
    self._server_thread = thread
    self.url = f"http://{self.host}:{actual_port}/"
    self.reused_existing = False
    self._write_instance_file(actual_port)
    return self.url

  def stop(self) -> None:
    """Cleanly stop embedded engine, background sync threads, and release instance lock."""
    srv = self._server
    self._server = None
    self._server_thread = None
    if srv is not None:
      for stop_fn in (
          srv.github_mgr.stop_auto_sync,
          srv.wifi_mgr.stop_auto_sync,
          srv.gdrive_mgr.stop_auto_sync,
          srv.ext_quote_mgr.stop_auto_sync,
          srv.fed_mgr.stop_auto_refresh,
          srv.plaid_mgr.stop_auto_sync,
          srv.snaptrade_mgr.stop_auto_sync,
          srv.watcher.stop,
      ):
        try:
          stop_fn()
        except Exception:
          pass
      try:
        srv.shutdown()
        srv.server_close()
      except Exception:
        pass
    self._remove_instance_file()
    if self._lock_fh is not None:
      try:
        if fcntl is not None:
          fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
        self._lock_fh.close()
      except Exception:
        pass
      self._lock_fh = None


def launch_desktop_window(
    url: str,
    *,
    profile_dir: Path | None = None,
    use_system_browser: bool = False,
    wait_for_close: bool = True,
    browser_finder: Callable[[], str | None] = find_app_mode_browser,
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> tuple[str, int]:
  """Launch MyNetWorth in a standalone desktop app window and optionally wait for close.

  Returns `(mode, exit_code)` where mode is `'chrome_app'`, `'pywebview'`, or `'system_browser'`.
  """
  if not use_system_browser:
    browser_bin = browser_finder()
    if browser_bin:
      prof = (profile_dir or default_browser_profile_dir()).resolve()
      prof.mkdir(parents=True, exist_ok=True)
      cmd = build_app_browser_cmd(browser_bin, url, prof)
      proc = popen_fn(
          cmd,
          stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL,
      )
      if not wait_for_close:
        return ("chrome_app", 0)
      rc = int(proc.wait() or 0)
      return ("chrome_app", rc)

    # Optional native WebView fallback if pywebview is installed
    try:
      import webview  # type: ignore[import-not-found]
      webview.create_window(
          "MyNetWorth",
          url,
          width=DEFAULT_WINDOW_WIDTH,
          height=DEFAULT_WINDOW_HEIGHT,
          min_size=(960, 640),
      )
      webview.start()
      return ("pywebview", 0)
    except Exception:
      pass

  webbrowser.open(url)
  return ("system_browser", 0)


def _configure_log_file(runtime_dir: Path) -> None:
  """When launched GUI-only (no TTY stdout), redirect diagnostics to a local log file."""
  if sys.stdout and sys.stdout.isatty():
    return
  try:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    log_path = runtime_dir / "desktop_app.log"
    fh = open(log_path, "w", encoding="utf-8")
    os.chmod(log_path, 0o600)
    sys.stdout = fh  # type: ignore[assignment]
    sys.stderr = fh  # type: ignore[assignment]
  except Exception:
    pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  p = argparse.ArgumentParser(
      description="Launch MyNetWorth as a standalone 1-click desktop application (no separate server needed)."
  )
  p.add_argument("--host", default=DEFAULT_HOST, help="Loopback bind host (default 127.0.0.1)")
  p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Preferred loopback port (default 8780; auto-falls back if busy)")
  p.add_argument("--vault", type=Path, default=DEFAULT_VAULT, help="Vault JSON path")
  p.add_argument("--snaptrade-config", type=Path, default=DEFAULT_SNAPTRADE_CFG, help="SnapTrade local 0600 config JSON")
  p.add_argument("--plaid-config", type=Path, default=DEFAULT_PLAID_CFG, help="Plaid local 0600 config JSON")
  p.add_argument("--ai-config", type=Path, default=DEFAULT_AI_CFG, help="AI provider local 0600 config JSON")
  p.add_argument("--gdrive-config", type=Path, default=DEFAULT_GDRIVE_CFG, help="Google Drive encrypted sync local 0600 config JSON")
  p.add_argument("--wifi-config", type=Path, default=DEFAULT_WIFI_CFG, help="Direct Home Wi-Fi encrypted sync local 0600 config JSON")
  p.add_argument("--github-config", type=Path, default=DEFAULT_GITHUB_CFG, help="GitHub private-repo encrypted sync local 0600 config JSON")
  p.add_argument("--imports", type=Path, default=DEFAULT_IMPORTS, help="Watched imports folder")
  p.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE, help="Archived statement PDF folder")
  p.add_argument("--watch-downloads", action="store_true", help="Also watch ~/Downloads for CSV/PDF exports")
  p.add_argument("--rebuild", action="store_true", help="Rebuild networth_dashboard.html before opening")
  p.add_argument("--use-system-browser", action="store_true", help="Open in default browser tab instead of isolated app window")
  p.add_argument("--profile-dir", type=Path, default=None, help="Override persistent Chrome/Chromium app profile directory")
  return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  args = parse_args(argv)
  rt_dir = default_runtime_dir()
  _configure_log_file(rt_dir)

  session = DesktopAppSession(
      host=args.host,
      preferred_port=args.port,
      html_path=DEFAULT_HTML,
      vault_path=args.vault,
      snaptrade_config_path=args.snaptrade_config,
      plaid_config_path=args.plaid_config,
      ai_config_path=args.ai_config,
      gdrive_config_path=args.gdrive_config,
      wifi_config_path=args.wifi_config,
      github_config_path=args.github_config,
      imports_dir=args.imports,
      archive_dir=args.archive,
      runtime_dir=rt_dir,
      watch_downloads=args.watch_downloads,
      rebuild=args.rebuild,
  )

  stop_event = threading.Event()

  def _handle_sig(_signum: int, _frame: Any) -> None:
    stop_event.set()
    session.stop()
    raise SystemExit(0)

  for sig_name in ("SIGINT", "SIGTERM"):
    sig = getattr(signal, sig_name, None)
    if sig is not None:
      try:
        signal.signal(sig, _handle_sig)
      except Exception:
        pass

  url = session.start()
  print(
      f"MyNetWorth Desktop App {'attached to existing engine' if session.reused_existing else 'engine started'} at {url}",
      flush=True,
  )

  try:
    # If reusing an already-running engine, simply open/focus a window and exit launcher immediately
    wait_close = not session.reused_existing
    mode, _ = launch_desktop_window(
        url,
        profile_dir=args.profile_dir,
        use_system_browser=args.use_system_browser,
        wait_for_close=wait_close,
    )
    if mode == "system_browser" and not session.reused_existing:
      # System browser does not block on tab close; stay alive until SIGINT/SIGTERM
      print("Running with system browser. Close via Ctrl+C or desktop session end.", flush=True)
      while not stop_event.wait(1.0):
        pass
  except (KeyboardInterrupt, SystemExit):
    pass
  finally:
    if not session.reused_existing:
      session.stop()
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
