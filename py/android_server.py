"""On-device embedded server bootstrap for the standalone MyNetWorth Android APK.

Runs the full MyNetWorth backend (SnapTrade OAuth sync, Plaid Trial OAuth sync,
Yahoo live quotes, Federal Reserve US Rank auto-updates, Fixed Assets valuation,
and CSV/PDF importing) directly inside the Android process on 127.0.0.1 with
zero desktop computer or external server dependency.
"""

from __future__ import annotations

import os
from pathlib import Path
import ssl
import threading
from typing import Any


def _configure_android_ssl() -> None:
  """Ensure urllib HTTPS calls use certifi's Mozilla CA bundle inside Android."""
  try:
    import certifi  # type: ignore[import-not-found]
  except ImportError:
    return
  ca_path = certifi.where()
  if not ca_path or not os.path.isfile(ca_path):
    return
  os.environ["SSL_CERT_FILE"] = ca_path
  os.environ["REQUESTS_CA_BUNDLE"] = ca_path
  if not getattr(ssl, "_mnw_certifi_patched", False):
    orig_create = ssl.create_default_context

    def _create_ctx_with_certifi(*args: Any, **kwargs: Any) -> ssl.SSLContext:
      if "cafile" not in kwargs and not kwargs.get("capath") and not kwargs.get("cadata"):
        kwargs["cafile"] = ca_path
      return orig_create(*args, **kwargs)

    ssl.create_default_context = _create_ctx_with_certifi  # type: ignore[assignment]
    ssl._create_default_https_context = _create_ctx_with_certifi  # type: ignore[assignment]
    setattr(ssl, "_mnw_certifi_patched", True)


_LOCK = threading.Lock()
_SERVER: Any = None
_SERVER_THREAD: threading.Thread | None = None
_SERVER_PORT: int = 0


def start_embedded_server(
    data_dir: str,
    html_path: str,
    app_version_code: int = 0,
    app_version_name: str = "",
    *,
    start_background_jobs: bool = True,
) -> int:
  """Start (or reuse) the on-device 127.0.0.1 MyNetWorth server and return its port."""
  global _SERVER, _SERVER_THREAD, _SERVER_PORT
  with _LOCK:
    if _SERVER is not None and _SERVER_PORT > 0:
      return _SERVER_PORT

    _configure_android_ssl()

    base_dir = Path(data_dir).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = base_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HOME", str(base_dir))
    os.environ.setdefault("TMPDIR", str(tmp_dir))

    from py.market_quotes import fetch_market_quotes
    from py.server import create_server

    srv = create_server(
        host="127.0.0.1",
        port=0,
        html_path=Path(html_path).resolve(),
        vault_path=base_dir / "vault.json",
        imports_dir=base_dir / "imports",
        archive_dir=base_dir / "statements_archive",
        snaptrade_config_path=base_dir / "snaptrade_config.json",
        plaid_config_path=base_dir / "plaid_config.json",
        ai_config_path=base_dir / "ai_config.json",
        gdrive_config_path=base_dir / "gdrive_sync_config.json",
        wifi_config_path=base_dir / "wifi_sync_config.json",
        github_config_path=base_dir / "github_sync_config.json",
        fed_cache_path=base_dir / "fed_benchmarks.json",
        watch_downloads=False,
        quote_fetcher=fetch_market_quotes,
        android_mode=True,
        app_version_code=int(app_version_code or 0),
        app_version_name=str(app_version_name or ""),
    )

    if start_background_jobs:
      srv.snaptrade_mgr.start_auto_sync()
      srv.plaid_mgr.start_auto_sync()
      srv.fed_mgr.start_auto_refresh()
      srv.ext_quote_mgr.start_auto_sync()
      srv.gdrive_mgr.start_auto_sync()
      srv.wifi_mgr.start_auto_sync()
      srv.github_mgr.start_auto_sync()
      threading.Thread(
          target=lambda: srv.vault_store.enrich_market_quotes(fetch_market_quotes, force=False),
          name="android-startup-quote-enricher",
          daemon=True,
      ).start()

    thread = threading.Thread(
        target=srv.serve_forever,
        name="mynetworth-android-httpd",
        daemon=True,
    )
    thread.start()

    _SERVER = srv
    _SERVER_THREAD = thread
    _SERVER_PORT = int(srv.server_address[1])
    return _SERVER_PORT


def get_server_url() -> str:
  with _LOCK:
    return f"http://127.0.0.1:{_SERVER_PORT}/" if _SERVER_PORT > 0 else ""


def stop_embedded_server() -> None:
  global _SERVER, _SERVER_THREAD, _SERVER_PORT
  with _LOCK:
    srv = _SERVER
    _SERVER = None
    _SERVER_THREAD = None
    _SERVER_PORT = 0
  if srv is not None:
    try:
      srv.github_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.wifi_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.gdrive_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.ext_quote_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.fed_mgr.stop_auto_refresh()
    except Exception:
      pass
    try:
      srv.plaid_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.snaptrade_mgr.stop_auto_sync()
    except Exception:
      pass
    try:
      srv.watcher.stop()
    except Exception:
      pass
    try:
      srv.shutdown()
      srv.server_close()
    except Exception:
      pass
