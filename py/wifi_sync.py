"""Zero-dependency Direct Home Wi-Fi End-to-End Encrypted Sync for MyNetWorth.

Syncs Desktop and Android devices directly over local home Wi-Fi / LAN with:
  1. Zero cloud dependency and zero external servers.
  2. Strict LAN security:
     - Dedicated opt-in sync listener (default port 8785) exposing ONLY
       `/wifi-sync/ping` (non-sensitive device name/ID) and `/wifi-sync/exchange`
       (encrypted authenticated merge).
     - Main MyNetWorth UI server remains strictly bound to 127.0.0.1.
     - Every byte of vault/config payload is compressed and authenticated-encrypted
       client-side using MNWENC1 (PBKDF2-HMAC-SHA256 + SHA-256-CTR + Encrypt-then-MAC
       HMAC-SHA256) with a shared Pairing Passphrase.
     - Per-IP failed authentication rate limiting (5 failures / 60s -> HTTP 429).
  3. Structured conflict-free multi-device merge (reusing `merge_vaults_for_sync`
     and `merge_provider_configs` from `py/gdrive_sync.py`) + rolling local
     pre-merge backups in `backups/`.
  4. Automatic UDP LAN discovery (port 48785) + 1-line `mnw-wifi://IP:PORT#KEY`
     pairing code fallback.
"""

from __future__ import annotations

import copy
import datetime as dt
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import unquote, urlparse
import urllib.request

from py.gdrive_sync import (
    DEFAULT_KDF_ITERATIONS,
    GDriveCryptoError,
    _is_vault_effectively_empty,
    decrypt_sync_payload,
    encrypt_sync_payload,
    ensure_sync_meta,
    merge_provider_configs,
    merge_vaults_for_sync,
)
from py.io_utils import write_json_atomic

DEFAULT_WIFI_SYNC_PORT = 8785
DEFAULT_DISCOVERY_PORT = 48785
WIFI_BUNDLE_FORMAT = "mynetworth_wifi_sync_v1"
MAX_WIFI_EXCHANGE_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_PRE_MERGE_BACKUPS = 5
AUTH_RATE_LIMIT_MAX = 5
AUTH_RATE_LIMIT_WINDOW_SEC = 60.0


class WifiSyncError(Exception):
  """Raised when Direct Home Wi-Fi sync fails."""

  def __init__(self, message: str, *, status: int = 0, unreachable: bool = False) -> None:
    super().__init__(message)
    self.status = int(status or 0)
    self.unreachable = bool(unreachable)


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_device_name(*, android_mode: bool = False) -> str:
  if android_mode:
    return "MyNetWorth Android"
  try:
    host = socket.gethostname().split(".")[0].strip()
    if host:
      return f"{host} Desktop"
  except Exception:
    pass
  return "MyNetWorth Desktop"


def generate_pairing_passphrase() -> str:
  """Generate an easy-to-type high-entropy pairing key (e.g. K7M9-P4R2-W8X3-T5N6)."""
  alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
  groups = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4)]
  return "-".join(groups)


def _ip_priority(ip_str: str) -> tuple[int, str]:
  """Rank real home LAN IPv4 addresses ahead of virtual bridges (Docker/libvirt)."""
  if ip_str.startswith(("192.168.122.", "172.17.", "172.18.", "10.0.2.")):
    return (3, ip_str)
  if ip_str.startswith("192.168."):
    return (0, ip_str)
  if ip_str.startswith("10."):
    return (1, ip_str)
  if ip_str.startswith("172.") or ip_str.startswith("100."):
    return (2, ip_str)
  return (4, ip_str)


def detect_local_lan_ips() -> list[str]:
  """Return non-loopback local IPv4 addresses suitable for Home Wi-Fi sync."""
  found: list[str] = []
  seen: set[str] = set()

  def _add(cand: str) -> None:
    s = str(cand or "").strip()
    if not s or s in seen:
      return
    try:
      addr = ipaddress.IPv4Address(s)
    except ValueError:
      return
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
      return
    seen.add(s)
    found.append(s)

  # 1. Primary routing interface probe (UDP connect never transmits a packet)
  for target in (("192.168.1.1", 80), ("10.0.0.1", 80), ("8.8.8.8", 80)):
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(target)
        _add(s.getsockname()[0])
    except OSError:
      pass

  # 2. Supplementary hostname resolution
  try:
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
      if info and info[4]:
        _add(str(info[4][0]))
  except OSError:
    pass

  # Keep primary probed IP first unless it is a virtual bridge, then sort rest cleanly
  if len(found) > 1:
    primary = found[0]
    rest = sorted(found[1:], key=_ip_priority)
    if _ip_priority(primary)[0] <= 2:
      return [primary] + rest
    return sorted(found, key=_ip_priority)
  return found


def parse_peer_input(raw: str) -> tuple[str, str | None]:
  """Parse a peer address (`192.168.1.42:8785`, `http://...`) or `mnw-wifi://IP:PORT#KEY` pairing code.

  Returns `(normalized_http_base_url, extracted_passphrase_or_none)`.
  """
  text = str(raw or "").strip()
  if not text:
    raise ValueError("Peer address or pairing code is required.")

  extracted_pass: str | None = None
  if text.lower().startswith("mnw-wifi://"):
    parsed = urlparse(text)
    host = (parsed.hostname or "").strip()
    if not host:
      raise ValueError("Invalid mnw-wifi:// pairing code (missing host IP).")
    port = parsed.port or DEFAULT_WIFI_SYNC_PORT
    if parsed.fragment:
      extracted_pass = unquote(parsed.fragment)
    return (f"http://{host}:{port}", extracted_pass)

  if "://" not in text:
    text = f"http://{text}"
  parsed = urlparse(text)
  scheme = (parsed.scheme or "http").lower()
  if scheme not in ("http", "https"):
    raise ValueError("Peer URL must use http://, https://, or mnw-wifi://.")
  host = (parsed.hostname or "").strip()
  if not host:
    raise ValueError("Invalid peer address (missing IP or hostname).")
  try:
    port = parsed.port or DEFAULT_WIFI_SYNC_PORT
  except ValueError as exc:
    raise ValueError("Invalid port number in peer address.") from exc
  if not (1 <= port <= 65535):
    raise ValueError("Port must be between 1 and 65535.")
  return (f"{scheme}://{host}:{port}", None)


def _compute_broadcast_targets(lan_ips: list[str]) -> list[str]:
  targets = ["255.255.255.255"]
  for ip_s in lan_ips:
    parts = ip_s.split(".")
    if len(parts) == 4:
      bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
      if bcast not in targets:
        targets.append(bcast)
  return targets


def discover_lan_peers(
    *,
    timeout_sec: float = 1.2,
    discovery_port: int = DEFAULT_DISCOVERY_PORT,
    self_device_id: str = "",
    broadcast_targets: list[str] | None = None,
) -> list[dict[str, Any]]:
  """Broadcast a lightweight UDP discovery beacon on Home Wi-Fi and collect MyNetWorth peers."""
  nonce = secrets.token_hex(8)
  req_bytes = json.dumps({"mnw_discover": 1, "nonce": nonce}, separators=(",", ":")).encode("utf-8")
  targets = broadcast_targets or _compute_broadcast_targets(detect_local_lan_ips())
  peers_by_id: dict[str, dict[str, Any]] = {}

  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
      sock.settimeout(0.2)
      for tgt in targets:
        try:
          sock.sendto(req_bytes, (tgt, int(discovery_port)))
        except OSError:
          pass

      deadline = time.monotonic() + max(0.15, float(timeout_sec))
      while time.monotonic() < deadline:
        rem = deadline - time.monotonic()
        if rem <= 0:
          break
        sock.settimeout(min(0.2, rem))
        try:
          data, addr = sock.recvfrom(4096)
        except socket.timeout:
          continue
        except OSError:
          break
        try:
          msg = json.loads(data.decode("utf-8", errors="replace"))
        except Exception:
          continue
        if not isinstance(msg, dict) or msg.get("mnw_peer") != 1:
          continue
        if msg.get("nonce") and msg.get("nonce") != nonce:
          continue
        did = str(msg.get("deviceId") or "").strip()
        if not did or (self_device_id and did == self_device_id):
          continue
        port = int(msg.get("port") or DEFAULT_WIFI_SYNC_PORT)
        sender_ip = str(addr[0] or "").strip()
        ips = [str(x) for x in (msg.get("ips") or []) if isinstance(x, str) and x.strip()]
        best_ip = sender_ip if (sender_ip and not sender_ip.startswith("127.")) else (ips[0] if ips else sender_ip)
        if not best_ip:
          continue
        peers_by_id[did] = {
            "deviceId": did,
            "deviceName": str(msg.get("deviceName") or f"MyNetWorth ({best_ip})"),
            "platform": str(msg.get("platform") or "desktop"),
            "ip": best_ip,
            "port": port,
            "url": f"http://{best_ip}:{port}",
        }
  except OSError:
    return []

  return sorted(peers_by_id.values(), key=lambda p: str(p.get("deviceName") or "").lower())


# ---------------------------------------------------------------------------
# Dedicated LAN Sync HTTP Server + UDP Discovery Responder
# ---------------------------------------------------------------------------

class _WifiSyncHTTPServer(ThreadingHTTPServer):
  allow_reuse_address = True
  daemon_threads = True

  def __init__(self, server_address: tuple[str, int], manager: "WifiSyncManager") -> None:
    super().__init__(server_address, _WifiSyncHandler)
    self.manager = manager


class _WifiSyncHandler(BaseHTTPRequestHandler):
  server: _WifiSyncHTTPServer

  def log_message(self, format: str, *args: object) -> None:  # noqa: A002
    return

  def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
    self.send_response(status)
    self.send_header("Content-Type", content_type)
    self.send_header("Content-Length", str(len(body)))
    self.send_header("Cache-Control", "no-store")
    self.send_header("X-Content-Type-Options", "nosniff")
    try:
      self.end_headers()
      self.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
      pass

  def _send_json(self, status: int, obj: object) -> None:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    self._send_bytes(status, "application/json; charset=utf-8", raw)

  def do_GET(self) -> None:  # noqa: N802
    path = urlparse(self.path).path
    if path == "/wifi-sync/ping":
      self._send_json(HTTPStatus.OK, self.server.manager.ping_info())
      return
    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

  def do_POST(self) -> None:  # noqa: N802
    path = urlparse(self.path).path
    if path != "/wifi-sync/exchange":
      self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
      return

    client_ip = str(self.client_address[0] if self.client_address else "")
    if self.server.manager.is_rate_limited(client_ip):
      self._send_json(
          HTTPStatus.TOO_MANY_REQUESTS,
          {"error": "Too many failed pairing passphrase attempts. Wait 60 seconds and retry."},
      )
      return

    raw_len = self.headers.get("Content-Length", "0")
    try:
      length = int(raw_len)
    except ValueError:
      self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
      return
    if length <= 0 or length > MAX_WIFI_EXCHANGE_BYTES:
      self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Encrypted sync payload exceeds size limit"})
      return
    cipher_bytes = self.rfile.read(length)

    try:
      resp_cipher = self.server.manager.handle_incoming_exchange(cipher_bytes, client_ip=client_ip)
      self._send_bytes(HTTPStatus.OK, "application/octet-stream", resp_cipher)
    except GDriveCryptoError as exc:
      self.server.manager.record_auth_failure(client_ip)
      self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
    except ValueError as exc:
      self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
    except Exception as exc:
      self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) or "Wi-Fi sync merge error"})


# ---------------------------------------------------------------------------
# WifiSyncManager
# ---------------------------------------------------------------------------

class WifiSyncManager:
  """Manages Direct Home Wi-Fi encrypted LAN listener, UDP discovery & peer sync."""

  def __init__(
      self,
      *,
      config_path: Path,
      vault_store: Any,
      backup_dir: Path | None = None,
      config_providers: dict[str, Any] | None = None,
      kdf_iterations: int = DEFAULT_KDF_ITERATIONS,
      debounce_sec: float = 6.0,
      android_mode: bool = False,
      bind_host: str = "0.0.0.0",
      discovery_port: int = DEFAULT_DISCOVERY_PORT,
      enable_discovery_socket: bool = True,
  ) -> None:
    self.config_path = config_path.resolve()
    self._store = vault_store
    self._backup_dir = (backup_dir or (self.config_path.parent / "backups")).resolve()
    self._config_providers = config_providers or {}
    self._kdf_iterations = int(kdf_iterations)
    self._debounce_sec = max(0.05, float(debounce_sec))
    self._android_mode = bool(android_mode)
    self._bind_host = bind_host
    self._discovery_port = int(discovery_port)
    self._enable_discovery_socket = bool(enable_discovery_socket)

    self._lock = threading.RLock()
    self._exchange_lock = threading.Lock()
    self._cfg: dict[str, Any] = self._default_cfg()
    self._load_locked()

    self._http_server: _WifiSyncHTTPServer | None = None
    self._http_thread: threading.Thread | None = None
    self._actual_port: int = 0
    self._host_error: str | None = None

    self._udp_stop = threading.Event()
    self._udp_sock: socket.socket | None = None
    self._udp_thread: threading.Thread | None = None

    self._auth_failures: dict[str, list[float]] = {}

    self._syncing = False
    self._sync_progress: dict[str, Any] | None = None
    self._last_error: str | None = None
    self._last_summary: dict[str, Any] | None = None
    self._next_auto_sync_at: str | None = None
    self._next_auto_ts: float | None = None

    self._auto_stop = threading.Event()
    self._auto_wake = threading.Event()
    self._auto_thread: threading.Thread | None = None
    self._debounce_timer: threading.Timer | None = None
    self._suppress_local_notify = False
    self._on_vault_merged: Callable[[], None] | None = None

  def set_on_vault_merged(self, cb: Callable[[], None] | None) -> None:
    self._on_vault_merged = cb

  def _default_cfg(self) -> dict[str, Any]:
    return {
        "deviceId": f"mnw_lan_{secrets.token_hex(6)}",
        "deviceName": _default_device_name(android_mode=self._android_mode),
        "hostEnabled": False,
        "port": DEFAULT_WIFI_SYNC_PORT,
        "passphrase": "",
        "peerUrl": "",
        "peerName": "",
        "peerDeviceId": "",
        "autoSyncMinutes": 15,
        "syncOnEdit": True,
        "syncConfigs": False,
        "lastSyncAt": None,
        "lastPeerSyncAt": None,
        "updatedAt": None,
    }

  def _load_locked(self) -> None:
    if not self.config_path.is_file():
      self._cfg = self._default_cfg()
      return
    try:
      raw = json.loads(self.config_path.read_text(encoding="utf-8"))
      if isinstance(raw, dict):
        base = self._default_cfg()
        base.update(raw)
        if not base.get("deviceId"):
          base["deviceId"] = f"mnw_lan_{secrets.token_hex(6)}"
        if not base.get("deviceName"):
          base["deviceName"] = _default_device_name(android_mode=self._android_mode)
        self._cfg = base
    except Exception:
      self._cfg = self._default_cfg()

  def _save_locked(self) -> None:
    self._cfg["updatedAt"] = _now_iso()
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def actual_listen_port(self) -> int:
    with self._lock:
      return int(self._actual_port or 0)

  def ping_info(self) -> dict[str, Any]:
    with self._lock:
      return {
          "ok": True,
          "app": "MyNetWorth",
          "protocol": 1,
          "deviceId": str(self._cfg.get("deviceId") or ""),
          "deviceName": str(self._cfg.get("deviceName") or _default_device_name(android_mode=self._android_mode)),
          "platform": "android" if self._android_mode else "desktop",
          "port": int(self._actual_port or self._cfg.get("port") or DEFAULT_WIFI_SYNC_PORT),
      }

  def is_rate_limited(self, ip: str) -> bool:
    now = time.monotonic()
    with self._lock:
      hist = [t for t in self._auth_failures.get(ip, []) if now - t < AUTH_RATE_LIMIT_WINDOW_SEC]
      self._auth_failures[ip] = hist
      return len(hist) >= AUTH_RATE_LIMIT_MAX

  def record_auth_failure(self, ip: str) -> None:
    now = time.monotonic()
    with self._lock:
      hist = [t for t in self._auth_failures.get(ip, []) if now - t < AUTH_RATE_LIMIT_WINDOW_SEC]
      hist.append(now)
      self._auth_failures[ip] = hist

  def public_status(self) -> dict[str, Any]:
    """Return UI-safe Wi-Fi sync status with pairing passphrase strictly redacted."""
    with self._lock:
      c = self._cfg
      has_pass = bool(str(c.get("passphrase") or ""))
      host_en = bool(c.get("hostEnabled"))
      listening = bool(self._http_server is not None and self._actual_port > 0)
      peer_url = str(c.get("peerUrl") or "").strip()
      port = int(self._actual_port or c.get("port") or DEFAULT_WIFI_SYNC_PORT)
      lan_ips = detect_local_lan_ips() if (host_en or listening) else []
      lan_urls = [f"http://{ip}:{port}" for ip in lan_ips]
      peer_ready = bool(peer_url and has_pass)
      host_ready = bool(listening and has_pass)
      return {
          "deviceId": str(c.get("deviceId") or ""),
          "deviceName": str(c.get("deviceName") or ""),
          "platform": "android" if self._android_mode else "desktop",
          "hostEnabled": host_en,
          "hostListening": listening,
          "hostReady": host_ready,
          "hostError": self._host_error,
          "port": port,
          "lanIps": lan_ips,
          "lanUrls": lan_urls,
          "hasPassphrase": has_pass,
          "peerUrl": peer_url,
          "peerName": str(c.get("peerName") or ""),
          "peerDeviceId": str(c.get("peerDeviceId") or ""),
          "peerReady": peer_ready,
          "ready": bool(peer_ready or host_ready),
          "autoSyncMinutes": int(c.get("autoSyncMinutes") or 0),
          "syncOnEdit": bool(c.get("syncOnEdit", True)),
          "syncConfigs": bool(c.get("syncConfigs", False)),
          "lastSyncAt": c.get("lastSyncAt"),
          "lastPeerSyncAt": c.get("lastPeerSyncAt"),
          "nextAutoSyncAt": self._next_auto_sync_at if peer_ready else None,
          "syncing": bool(self._syncing),
          "syncProgress": copy.deepcopy(self._sync_progress),
          "lastError": self._last_error,
          "lastSummary": copy.deepcopy(self._last_summary),
      }

  def build_pairing_code(self) -> dict[str, Any]:
    """Return 1-line `mnw-wifi://IP:PORT#PASSPHRASE` pairing string (only via explicit local POST)."""
    with self._lock:
      pw = str(self._cfg.get("passphrase") or "")
      if not pw:
        raise ValueError("Set a Pairing Passphrase first before generating a pairing code.")
      port = int(self._actual_port or self._cfg.get("port") or DEFAULT_WIFI_SYNC_PORT)
      ips = detect_local_lan_ips()
      host_ip = ips[0] if ips else "127.0.0.1"
      code = f"mnw-wifi://{host_ip}:{port}#{pw}"
      return {
          "pairingCode": code,
          "lanUrl": f"http://{host_ip}:{port}",
          "lanIps": ips,
          "port": port,
      }

  def configure(
      self,
      *,
      device_name: Any = None,
      host_enabled: Any = None,
      port: Any = None,
      passphrase: Any = None,
      peer_url: Any = None,
      auto_sync_minutes: Any = None,
      sync_on_edit: Any = None,
      sync_configs: Any = None,
  ) -> dict[str, Any]:
    restart_host = False
    with self._lock:
      if device_name is not None:
        dn = str(device_name).strip()[:64]
        if dn:
          self._cfg["deviceName"] = dn

      extracted_pw: str | None = None
      if peer_url is not None:
        raw_peer = str(peer_url).strip()
        if not raw_peer:
          self._cfg["peerUrl"] = ""
          self._cfg["peerName"] = ""
          self._cfg["peerDeviceId"] = ""
        else:
          norm_url, extracted_pw = parse_peer_input(raw_peer)
          if norm_url != self._cfg.get("peerUrl"):
            self._cfg["peerName"] = ""
            self._cfg["peerDeviceId"] = ""
          self._cfg["peerUrl"] = norm_url

      eff_pw = passphrase if (passphrase is not None and str(passphrase)) else extracted_pw
      if eff_pw is not None and str(eff_pw):
        pw = str(eff_pw)
        if len(pw) < 6:
          raise ValueError("Pairing passphrase must be at least 6 characters.")
        self._cfg["passphrase"] = pw
        self._last_error = None

      if port is not None:
        p_int = int(port)
        if p_int != 0 and not (1024 <= p_int <= 65535):
          raise ValueError("Wi-Fi Sync port must be between 1024 and 65535.")
        if p_int != int(self._cfg.get("port") or DEFAULT_WIFI_SYNC_PORT):
          self._cfg["port"] = p_int
          restart_host = True

      if host_enabled is not None:
        en = bool(host_enabled)
        if en != bool(self._cfg.get("hostEnabled")):
          self._cfg["hostEnabled"] = en
          restart_host = True

      if auto_sync_minutes is not None:
        self._cfg["autoSyncMinutes"] = max(0, min(1440, int(auto_sync_minutes)))

      if sync_on_edit is not None:
        self._cfg["syncOnEdit"] = bool(sync_on_edit)

      if sync_configs is not None:
        self._cfg["syncConfigs"] = bool(sync_configs)

      self._save_locked()
      want_host = bool(self._cfg.get("hostEnabled"))
      self._schedule_next_auto_locked()
      self._auto_wake.set()

    if restart_host or (want_host and self._http_server is None):
      self._stop_host_listener()
      if want_host:
        self._start_host_listener()
    elif not want_host and self._http_server is not None:
      self._stop_host_listener()

    return self.public_status()

  def _start_host_listener(self) -> None:
    with self._lock:
      if self._http_server is not None:
        return
      port = int(self._cfg.get("port") or DEFAULT_WIFI_SYNC_PORT)
      self._host_error = None
    try:
      srv = _WifiSyncHTTPServer((self._bind_host, port), self)
      actual_p = int(srv.server_address[1])
      t = threading.Thread(
          target=srv.serve_forever,
          name="mynetworth-wifi-sync-httpd",
          daemon=True,
      )
      t.start()
      with self._lock:
        self._http_server = srv
        self._http_thread = t
        self._actual_port = actual_p
        self._host_error = None
    except OSError as exc:
      with self._lock:
        self._http_server = None
        self._http_thread = None
        self._actual_port = 0
        self._host_error = f"Could not bind Wi-Fi Sync port {port}: {exc}"
      return

    if self._enable_discovery_socket:
      self._start_udp_responder()

  def _stop_host_listener(self) -> None:
    self._stop_udp_responder()
    with self._lock:
      srv = self._http_server
      self._http_server = None
      self._http_thread = None
      self._actual_port = 0
    if srv is not None:
      try:
        srv.shutdown()
        srv.server_close()
      except Exception:
        pass

  def _start_udp_responder(self) -> None:
    with self._lock:
      if self._udp_thread and self._udp_thread.is_alive():
        return
      self._udp_stop.clear()
    try:
      sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      if hasattr(socket, "SO_REUSEPORT"):
        try:
          sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
          pass
      sock.bind(("", self._discovery_port))
      sock.settimeout(0.5)
    except OSError:
      return

    def _loop() -> None:
      while not self._udp_stop.is_set():
        try:
          data, addr = sock.recvfrom(2048)
        except socket.timeout:
          continue
        except OSError:
          break
        try:
          msg = json.loads(data.decode("utf-8", errors="replace"))
        except Exception:
          continue
        if not isinstance(msg, dict) or msg.get("mnw_discover") != 1:
          continue
        info = self.ping_info()
        reply = {
            "mnw_peer": 1,
            "nonce": str(msg.get("nonce") or ""),
            "deviceId": info["deviceId"],
            "deviceName": info["deviceName"],
            "platform": info["platform"],
            "port": info["port"],
            "ips": detect_local_lan_ips(),
        }
        try:
          sock.sendto(json.dumps(reply, separators=(",", ":")).encode("utf-8"), addr)
        except OSError:
          pass
      try:
        sock.close()
      except OSError:
        pass

    t = threading.Thread(target=_loop, name="mynetworth-wifi-udp-discovery", daemon=True)
    with self._lock:
      self._udp_sock = sock
      self._udp_thread = t
    t.start()

  def _stop_udp_responder(self) -> None:
    self._udp_stop.set()
    with self._lock:
      sock = self._udp_sock
      t = self._udp_thread
      self._udp_sock = None
      self._udp_thread = None
    if sock is not None:
      try:
        sock.close()
      except OSError:
        pass
    if t and t.is_alive():
      t.join(timeout=1.5)

  def discover_peers(self, *, timeout_sec: float = 1.2) -> list[dict[str, Any]]:
    with self._lock:
      my_id = str(self._cfg.get("deviceId") or "")
    return discover_lan_peers(
        timeout_sec=timeout_sec,
        discovery_port=self._discovery_port,
        self_device_id=my_id,
    )

  def ping_peer(self, peer_url: str | None = None) -> dict[str, Any]:
    raw = str(peer_url or self._cfg.get("peerUrl") or "").strip()
    if not raw:
      raise ValueError("Enter a peer IP address or pairing code first.")
    norm_url, _ = parse_peer_input(raw)
    url = f"{norm_url}/wifi-sync/ping"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
      with urllib.request.urlopen(req, timeout=4.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict) or data.get("app") != "MyNetWorth":
          raise WifiSyncError("Target device is not running MyNetWorth Home Wi-Fi Sync.")
        with self._lock:
          if norm_url == self._cfg.get("peerUrl"):
            self._cfg["peerName"] = str(data.get("deviceName") or "")
            self._cfg["peerDeviceId"] = str(data.get("deviceId") or "")
            self._save_locked()
        return {
            "ok": True,
            "peerUrl": norm_url,
            "deviceId": str(data.get("deviceId") or ""),
            "deviceName": str(data.get("deviceName") or norm_url),
            "platform": str(data.get("platform") or "desktop"),
            "port": int(data.get("port") or DEFAULT_WIFI_SYNC_PORT),
        }
    except urllib.error.URLError as exc:
      raise WifiSyncError(
          f"Could not reach {norm_url} on Home Wi-Fi ({exc.reason}). Make sure both devices are on the same Wi-Fi and Host mode is enabled on the target device.",
          unreachable=True,
      ) from exc
    except WifiSyncError:
      raise
    except Exception as exc:
      raise WifiSyncError(f"Ping failed for {norm_url}: {exc}") from exc

  def _write_pre_merge_backup(self, vault_snap: dict[str, Any]) -> None:
    try:
      if _is_vault_effectively_empty(vault_snap):
        return
      self._backup_dir.mkdir(parents=True, exist_ok=True)
      stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
      dst = self._backup_dir / f"pre_wifi_sync_{stamp}.json"
      write_json_atomic(dst, vault_snap, indent=None, sort_keys=False, mode=0o600, fsync=False)
      existing = sorted(
          self._backup_dir.glob("pre_wifi_sync_*.json"),
          key=lambda p: p.stat().st_mtime,
          reverse=True,
      )
      for old_p in existing[MAX_PRE_MERGE_BACKUPS:]:
        try:
          old_p.unlink()
        except OSError:
          pass
    except Exception:
      pass

  def _collect_local_provider_configs(self) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("snaptrade", "plaid", "ai"):
      mgr = self._config_providers.get(key)
      if mgr is not None and hasattr(mgr, "export_raw_config"):
        try:
          cfg = mgr.export_raw_config()
          if isinstance(cfg, dict) and cfg:
            out[key] = cfg
        except Exception:
          pass
    return out

  def _apply_merged_provider_configs(self, merged_cfgs: dict[str, Any], keys: list[str]) -> None:
    for key in keys:
      mgr = self._config_providers.get(key)
      cfg = merged_cfgs.get(key)
      if mgr is not None and isinstance(cfg, dict) and hasattr(mgr, "import_raw_config"):
        try:
          mgr.import_raw_config(cfg)
        except Exception:
          pass

  def handle_incoming_exchange(self, cipher_bytes: bytes, *, client_ip: str = "") -> bytes:
    """Server-side handler: authenticate, decrypt, conflict-free merge, save & return encrypted merged bundle."""
    with self._lock:
      passphrase = str(self._cfg.get("passphrase") or "")
      device_id = str(self._cfg.get("deviceId") or "")
      device_name = str(self._cfg.get("deviceName") or "")
      sync_configs = bool(self._cfg.get("syncConfigs", False))
    if not passphrase:
      raise ValueError("Host device does not have a Pairing Passphrase configured.")

    incoming = decrypt_sync_payload(cipher_bytes, passphrase)
    if incoming.get("format") != WIFI_BUNDLE_FORMAT or not isinstance(incoming.get("vault"), dict):
      raise ValueError("Invalid MyNetWorth Wi-Fi sync payload.")

    remote_vault = incoming["vault"]
    remote_cfgs = incoming.get("configs") if isinstance(incoming.get("configs"), dict) else {}
    remote_wants_cfgs = bool(incoming.get("syncConfigs", False))
    remote_name = str(incoming.get("deviceName") or client_ip or "Peer")

    with self._exchange_lock:
      _, local_vault = self._store.snapshot()
      ensure_sync_meta(local_vault, device_id=device_id)
      merged_vault, merge_summary = merge_vaults_for_sync(
          local_vault, remote_vault, device_id=device_id
      )

      merged_cfgs: dict[str, Any] = {}
      updated_cfg_keys: list[str] = []
      do_cfgs = sync_configs and remote_wants_cfgs
      if do_cfgs:
        local_cfgs = self._collect_local_provider_configs()
        merged_cfgs, updated_cfg_keys = merge_provider_configs(local_cfgs, remote_cfgs)

      if merge_summary.get("localChanged"):
        self._write_pre_merge_backup(local_vault)
        self._suppress_local_notify = True
        try:
          self._store.apply_cloud_merged_vault(merged_vault)
        finally:
          self._suppress_local_notify = False
        if callable(self._on_vault_merged):
          try:
            self._on_vault_merged()
          except Exception:
            pass

      if updated_cfg_keys:
        self._apply_merged_provider_configs(merged_cfgs, updated_cfg_keys)

      now_iso = _now_iso()
      action = (
          "merged_both"
          if (merge_summary.get("localChanged") and merge_summary.get("remoteChanged"))
          else (
              "pulled"
              if merge_summary.get("localChanged")
              else ("pushed" if merge_summary.get("remoteChanged") else "up_to_date")
          )
      )
      host_summary = dict(merge_summary)
      host_summary.update({
          "action": action,
          "peerName": remote_name,
          "direction": "incoming",
          "configsUpdated": updated_cfg_keys,
      })
      with self._lock:
        self._cfg["lastPeerSyncAt"] = now_iso
        self._cfg["lastSyncAt"] = now_iso
        self._last_summary = copy.deepcopy(host_summary)
        self._last_error = None
        self._save_locked()

      resp_bundle: dict[str, Any] = {
          "format": WIFI_BUNDLE_FORMAT,
          "deviceId": device_id,
          "deviceName": device_name,
          "syncedAt": now_iso,
          "vault": merged_vault,
          "syncConfigs": do_cfgs,
          "summary": {
              "accountsCount": merge_summary.get("accountsCount", 0),
              "positionsCount": merge_summary.get("positionsCount", 0),
              "transactionsCount": merge_summary.get("transactionsCount", 0),
              "fixedAssetsCount": merge_summary.get("fixedAssetsCount", 0),
              "overridesMerged": merge_summary.get("overridesMerged", 0),
              "peerChanged": bool(merge_summary.get("localChanged")),
              "clientChanged": bool(merge_summary.get("remoteChanged")),
          },
      }
      if do_cfgs and merged_cfgs:
        resp_bundle["configs"] = merged_cfgs
      return encrypt_sync_payload(resp_bundle, passphrase, kdf_iterations=self._kdf_iterations)

  def _set_progress(self, phase: str, message: str, percent: int) -> None:
    with self._lock:
      self._sync_progress = {
          "phase": phase,
          "message": message,
          "percent": max(0, min(100, int(percent))),
          "updatedAt": _now_iso(),
      }

  def sync_with_peer_now(
      self,
      *,
      peer_url: str | None = None,
      quiet_unreachable: bool = False,
  ) -> tuple[dict[str, Any], int]:
    """Client-side two-way encrypted sync with paired peer over Home Wi-Fi."""
    with self._lock:
      if self._syncing:
        raise ValueError("Home Wi-Fi sync is already in progress.")
      passphrase = str(self._cfg.get("passphrase") or "")
      if not passphrase:
        raise ValueError("Set your Pairing Passphrase before syncing over Home Wi-Fi.")
      raw_peer = str(peer_url or self._cfg.get("peerUrl") or "").strip()
      if not raw_peer:
        raise ValueError("Select a discovered peer or enter your Desktop/Android LAN address first.")
      norm_peer, _ = parse_peer_input(raw_peer)
      device_id = str(self._cfg.get("deviceId") or "")
      device_name = str(self._cfg.get("deviceName") or "")
      sync_configs = bool(self._cfg.get("syncConfigs", False))
      self._syncing = True
      self._last_error = None
      self._sync_progress = {
          "phase": "encrypt",
          "message": f"Encrypting vault for {norm_peer}…",
          "percent": 20,
          "updatedAt": _now_iso(),
      }

    try:
      local_rev_before, local_vault = self._store.snapshot()
      ensure_sync_meta(local_vault, device_id=device_id)
      local_cfgs = self._collect_local_provider_configs() if sync_configs else {}

      req_bundle: dict[str, Any] = {
          "format": WIFI_BUNDLE_FORMAT,
          "deviceId": device_id,
          "deviceName": device_name,
          "syncedAt": _now_iso(),
          "vault": local_vault,
          "syncConfigs": sync_configs,
      }
      if sync_configs and local_cfgs:
        req_bundle["configs"] = local_cfgs

      req_cipher = encrypt_sync_payload(req_bundle, passphrase, kdf_iterations=self._kdf_iterations)
      self._set_progress("exchange", f"Exchanging encrypted changes with {norm_peer}…", 55)

      url = f"{norm_peer}/wifi-sync/exchange"
      req = urllib.request.Request(
          url,
          data=req_cipher,
          headers={"Content-Type": "application/octet-stream", "Accept": "application/octet-stream"},
          method="POST",
      )
      try:
        with urllib.request.urlopen(req, timeout=45.0) as resp:
          resp_cipher = resp.read()
      except urllib.error.HTTPError as exc:
        err_msg = f"HTTP {exc.code}"
        try:
          ed = json.loads(exc.read().decode("utf-8", errors="replace"))
          if isinstance(ed, dict) and ed.get("error"):
            err_msg = str(ed["error"])
        except Exception:
          pass
        raise WifiSyncError(err_msg, status=int(exc.code)) from exc
      except urllib.error.URLError as exc:
        raise WifiSyncError(
            f"Peer {norm_peer} is unreachable on current Wi-Fi ({exc.reason}).",
            unreachable=True,
        ) from exc

      self._set_progress("apply", "Decrypting & applying conflict-free merged vault…", 82)
      resp_bundle = decrypt_sync_payload(resp_cipher, passphrase)
      merged_vault = resp_bundle.get("vault")
      if not isinstance(merged_vault, dict):
        raise WifiSyncError("Peer returned invalid merged vault.")

      # If local vault changed mid-flight, re-merge once locally so zero concurrent edits are lost
      cur_rev, cur_local = self._store.snapshot()
      if cur_rev != local_rev_before:
        merged_vault, merge_check = merge_vaults_for_sync(cur_local, merged_vault, device_id=device_id)
        local_changed = bool(merge_check.get("localChanged"))
      else:
        _, merge_check = merge_vaults_for_sync(local_vault, merged_vault, device_id=device_id)
        local_changed = bool(merge_check.get("localChanged"))

      final_rev = cur_rev
      if local_changed:
        self._write_pre_merge_backup(cur_local)
        self._suppress_local_notify = True
        try:
          final_rev = int(self._store.apply_cloud_merged_vault(merged_vault))
        finally:
          self._suppress_local_notify = False
        if callable(self._on_vault_merged):
          try:
            self._on_vault_merged()
          except Exception:
            pass

      updated_cfg_keys: list[str] = []
      if sync_configs and isinstance(resp_bundle.get("configs"), dict):
        merged_cfgs, updated_cfg_keys = merge_provider_configs(local_cfgs, resp_bundle["configs"])
        if updated_cfg_keys:
          self._apply_merged_provider_configs(merged_cfgs, updated_cfg_keys)

      srv_sum = resp_bundle.get("summary") if isinstance(resp_bundle.get("summary"), dict) else {}
      peer_changed = bool(srv_sum.get("peerChanged"))
      action = (
          "merged_both"
          if (local_changed and peer_changed)
          else ("pulled" if local_changed else ("pushed" if peer_changed else "up_to_date"))
      )
      peer_name = str(resp_bundle.get("deviceName") or norm_peer)
      peer_did = str(resp_bundle.get("deviceId") or "")
      summary: dict[str, Any] = {
          "action": action,
          "peerName": peer_name,
          "peerUrl": norm_peer,
          "direction": "outgoing",
          "accountsCount": len(merged_vault.get("accounts") or {}),
          "positionsCount": len(merged_vault.get("positions") or []),
          "transactionsCount": len(merged_vault.get("transactions") or []),
          "fixedAssetsCount": len(merged_vault.get("fixedAssets") or []),
          "localChanged": local_changed,
          "peerChanged": peer_changed,
          "configsUpdated": updated_cfg_keys,
      }

      with self._lock:
        self._cfg["peerUrl"] = norm_peer
        if peer_name:
          self._cfg["peerName"] = peer_name
        if peer_did:
          self._cfg["peerDeviceId"] = peer_did
        self._cfg["lastSyncAt"] = _now_iso()
        self._last_summary = copy.deepcopy(summary)
        self._last_error = None
        self._save_locked()
        self._schedule_next_auto_locked()

      self._set_progress("done", "Home Wi-Fi sync complete.", 100)
      return (summary, final_rev)
    except WifiSyncError as exc:
      with self._lock:
        if not (quiet_unreachable and exc.unreachable):
          self._last_error = str(exc)
        self._schedule_next_auto_locked()
      raise
    except Exception as exc:
      with self._lock:
        self._last_error = str(exc) or exc.__class__.__name__
        self._schedule_next_auto_locked()
      raise
    finally:
      with self._lock:
        self._syncing = False

  def start_sync_async(self, *, peer_url: str | None = None, quiet_unreachable: bool = False) -> tuple[bool, dict[str, Any]]:
    with self._lock:
      if self._syncing:
        return (False, self.public_status())
      if not str(self._cfg.get("passphrase") or ""):
        raise ValueError("Set your Pairing Passphrase before syncing over Home Wi-Fi.")
      if not str(peer_url or self._cfg.get("peerUrl") or "").strip():
        raise ValueError("Select a discovered peer or enter a peer LAN address first.")

    def _runner() -> None:
      try:
        self.sync_with_peer_now(peer_url=peer_url, quiet_unreachable=quiet_unreachable)
      except Exception:
        pass

    t = threading.Thread(target=_runner, name="mynetworth-wifi-sync", daemon=True)
    t.start()
    time.sleep(0.02)
    return (True, self.public_status())

  def notify_local_change(self) -> None:
    if self._suppress_local_notify:
      return
    with self._lock:
      c = self._cfg
      ready = bool(
          str(c.get("peerUrl") or "").strip()
          and str(c.get("passphrase") or "")
          and bool(c.get("syncOnEdit", True))
      )
      if not ready or self._auto_stop.is_set():
        return
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()

      def _fire() -> None:
        try:
          with self._lock:
            self._debounce_timer = None
          if not self._auto_stop.is_set():
            self.start_sync_async(quiet_unreachable=True)
        except Exception:
          pass

      timer = threading.Timer(self._debounce_sec, _fire)
      timer.daemon = True
      timer.name = "mynetworth-wifi-debounce"
      self._debounce_timer = timer
      timer.start()

  def disconnect(self) -> dict[str, Any]:
    self._stop_host_listener()
    with self._lock:
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()
        self._debounce_timer = None
      self._last_error = None
      self._last_summary = None
      self._sync_progress = None
      self._next_auto_sync_at = None
      self._next_auto_ts = None
      dev_id = str(self._cfg.get("deviceId") or "")
      self._cfg = self._default_cfg()
      if dev_id:
        self._cfg["deviceId"] = dev_id
      if self.config_path.is_file():
        try:
          self.config_path.unlink()
        except OSError:
          pass
      return self.public_status()

  def export_raw_config(self) -> dict[str, Any] | None:
    with self._lock:
      if not (self._cfg.get("passphrase") or self._cfg.get("peerUrl") or self._cfg.get("hostEnabled")):
        return None
      return copy.deepcopy(self._cfg)

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid wifiSyncConfig object.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      if self._cfg.get("deviceId"):
        base["deviceId"] = self._cfg["deviceId"]
      self._cfg = base
      self._last_error = None
      self._save_locked()
      want_host = bool(self._cfg.get("hostEnabled"))
      self._schedule_next_auto_locked()
      self._auto_wake.set()
    self._stop_host_listener()
    if want_host:
      self._start_host_listener()
    return self.public_status()

  def _schedule_next_auto_locked(self) -> None:
    c = self._cfg
    mins = int(c.get("autoSyncMinutes") or 0)
    ready = bool(str(c.get("peerUrl") or "").strip() and str(c.get("passphrase") or ""))
    if not ready or mins <= 0:
      self._next_auto_ts = None
      self._next_auto_sync_at = None
      return
    self._next_auto_ts = time.time() + float(mins * 60)
    self._next_auto_sync_at = dt.datetime.fromtimestamp(
        self._next_auto_ts, dt.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

  def start_auto_sync(self, *, initial_pull: bool = True) -> None:
    with self._lock:
      want_host = bool(self._cfg.get("hostEnabled"))
    if want_host:
      self._start_host_listener()

    with self._lock:
      if self._auto_thread and self._auto_thread.is_alive():
        return
      self._auto_stop.clear()
      self._auto_wake.clear()
      self._schedule_next_auto_locked()
      ready = bool(str(self._cfg.get("peerUrl") or "").strip() and str(self._cfg.get("passphrase") or ""))
      if initial_pull and ready:
        self._next_auto_ts = time.time() + 3.0
        self._next_auto_sync_at = dt.datetime.fromtimestamp(
            self._next_auto_ts, dt.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
      t = threading.Thread(
          target=self._auto_sync_loop,
          name="mynetworth-wifi-autosync",
          daemon=True,
      )
      self._auto_thread = t
      t.start()

  def stop_auto_sync(self) -> None:
    self._auto_stop.set()
    self._auto_wake.set()
    with self._lock:
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()
        self._debounce_timer = None
      t = self._auto_thread
      self._auto_thread = None
    if t and t.is_alive():
      t.join(timeout=2.0)
    self._stop_host_listener()

  def _auto_sync_loop(self) -> None:
    while not self._auto_stop.is_set():
      with self._lock:
        nxt = self._next_auto_ts
        mins = int(self._cfg.get("autoSyncMinutes") or 0)
        ready = bool(str(self._cfg.get("peerUrl") or "").strip() and str(self._cfg.get("passphrase") or ""))
      if not ready or mins <= 0 or nxt is None:
        self._auto_wake.wait(timeout=10.0)
        self._auto_wake.clear()
        continue
      now = time.time()
      if now >= nxt:
        try:
          # Quietly ignore unreachable peer when phone is away from home Wi-Fi
          self.sync_with_peer_now(quiet_unreachable=True)
        except Exception:
          pass
        continue
      self._auto_wake.wait(timeout=max(0.5, min(10.0, nxt - now)))
      self._auto_wake.clear()
