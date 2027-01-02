"""Zero-dependency End-to-End Encrypted Google Drive Cloud Sync for MyNetWorth.

Provides:
  1. Pure-stdlib Authenticated Encryption (MNWENC1):
     - PBKDF2-HMAC-SHA256 (310,000 iterations, random 16-byte salt)
     - Domain-separated encryption & MAC subkeys via HMAC-SHA256
     - Zlib-compressed canonical JSON encrypted with SHA-256-CTR sandwich PRF
     - Encrypt-then-MAC (HMAC-SHA256 over header || ciphertext) verified in
       constant time before decryption
  2. Structured Multi-Device Conflict-Free Vault Merge:
     - Per-account freshness & Fidelity intraday CSV preservation
     - Per-(date, accountId) balanceHistory priority merge
     - ID-keyed union for transactions, orders, statements, imports, snapshots
     - Per-key LWW + delete tombstones for spending overrides/rules, holding
       class overrides, fixed assets, AI trading reports, and settings
     - Post-merge cross-provider account deduplication & anomaly repair
  3. Google Drive REST API v3 client (appDataFolder scope, OAuth 2.0 + PKCE)
     and atomic Compare-And-Swap (CAS) background sync manager working
     identically on Desktop Python 3 and Android Chaquopy Python 3.12.
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import struct
import threading
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import parse_qs, urlencode, urlparse
import urllib.request
import zlib

from py.fidelity_parser import (
    _bal_point_priority,
    deduplicate_cross_provider_accounts,
)
from py.fixed_assets import normalize_fixed_asset, sync_fixed_assets_into_vault
from py.io_utils import write_json_atomic
from py.snaptrade_client import repair_snaptrade_vault_anomalies
from py.state_schema import empty_vault, sanitize_spending_category_settings

MAGIC_V1 = b"MNWENC1\x01"
HEADER_FMT = ">8sI16s24s"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 52 bytes
TAG_SIZE = 32
DEFAULT_KDF_ITERATIONS = 310_000
MIN_KDF_ITERATIONS = 10_000
MAX_KDF_ITERATIONS = 5_000_000

DRIVE_APP_SCOPE = "https://www.googleapis.com/auth/drive.appdata"
GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
GOOGLE_DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"
CLOUD_SYNC_FILENAME = "mynetworth_vault.enc"
CLOUD_BUNDLE_FORMAT = "mynetworth_cloud_sync_v1"

LOCAL_ONLY_SETTINGS = frozenset({"watchDownloads", "watchDirs"})
TOMBSTONE_TTL_DAYS = 180
MAX_PRE_MERGE_BACKUPS = 5


class GDriveCryptoError(Exception):
  """Raised when cloud sync encryption/decryption or authentication fails."""


class GDriveApiError(Exception):
  """Raised when Google OAuth or Google Drive REST API returns an error."""

  def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
    super().__init__(message)
    self.status = int(status or 0)
    self.code = str(code or "")


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_ts(val: Any) -> float:
  """Parse ISO-8601 date or timestamp into UTC epoch seconds (0.0 if invalid)."""
  s = str(val or "").strip()
  if not s:
    return 0.0
  try:
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
      return dt.datetime(int(s[:4]), int(s[5:7]), int(s[8:10]), tzinfo=dt.timezone.utc).timestamp()
    if s.endswith("Z"):
      s = s[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(s)
    if parsed.tzinfo is None:
      parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()
  except Exception:
    return 0.0


def _iso_max(a: Any, b: Any) -> str:
  sa = str(a or "").strip()
  sb = str(b or "").strip()
  if not sa:
    return sb
  if not sb:
    return sa
  return sa if _parse_iso_ts(sa) >= _parse_iso_ts(sb) else sb


def _b64url_no_pad(raw: bytes) -> str:
  return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _generate_pkce_pair() -> tuple[str, str]:
  verifier = _b64url_no_pad(secrets.token_bytes(32))
  challenge = _b64url_no_pad(hashlib.sha256(verifier.encode("ascii")).digest())
  return (verifier, challenge)


# ---------------------------------------------------------------------------
# 1. Zero-Dependency Authenticated Encryption (MNWENC1)
# ---------------------------------------------------------------------------

def _derive_subkeys(passphrase: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
  pw_bytes = str(passphrase or "").encode("utf-8")
  if not pw_bytes:
    raise GDriveCryptoError("Encryption passphrase is required.")
  master = hashlib.pbkdf2_hmac("sha256", pw_bytes, salt, iterations, dklen=64)
  enc_key = hmac.new(master, b"mynetworth-enc-v1", hashlib.sha256).digest()
  mac_key = hmac.new(master, b"mynetworth-mac-v1", hashlib.sha256).digest()
  return (enc_key, mac_key)


def _sha256_ctr_xor(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
  """Stream cipher XOR using SHA-256 sandwich PRF in counter mode (pure C hashlib)."""
  n = len(data)
  if n == 0:
    return b""
  base = hashlib.sha256(enc_key + nonce)
  pack_u64 = struct.pack
  blocks = (n + 31) // 32
  ks = bytearray(blocks * 32)
  offset = 0
  for ctr in range(blocks):
    h = base.copy()
    h.update(pack_u64(">Q", ctr))
    h.update(enc_key)
    ks[offset:offset + 32] = h.digest()
    offset += 32
  ks_bytes = bytes(ks[:n])
  xored = int.from_bytes(data, "big") ^ int.from_bytes(ks_bytes, "big")
  return xored.to_bytes(n, "big")


def encrypt_sync_payload(
    payload: dict[str, Any],
    passphrase: str,
    *,
    kdf_iterations: int = DEFAULT_KDF_ITERATIONS,
) -> bytes:
  """Serialize, compress, encrypt, and authenticate a cloud sync JSON bundle."""
  if not isinstance(payload, dict):
    raise GDriveCryptoError("Sync payload must be a JSON object.")
  if not isinstance(passphrase, str) or len(passphrase) < 1:
    raise GDriveCryptoError("Encryption passphrase cannot be empty.")
  iters = int(kdf_iterations)
  if iters < MIN_KDF_ITERATIONS or iters > MAX_KDF_ITERATIONS:
    raise GDriveCryptoError(f"Invalid KDF iteration count: {iters}")

  raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
  compressed = zlib.compress(raw_json, level=6)
  salt = secrets.token_bytes(16)
  nonce = secrets.token_bytes(24)
  enc_key, mac_key = _derive_subkeys(passphrase, salt, iters)

  header = struct.pack(HEADER_FMT, MAGIC_V1, iters, salt, nonce)
  ciphertext = _sha256_ctr_xor(compressed, enc_key, nonce)
  tag = hmac.new(mac_key, header + ciphertext, hashlib.sha256).digest()
  return header + ciphertext + tag


def decrypt_sync_payload(blob: bytes, passphrase: str) -> dict[str, Any]:
  """Verify MAC tag in constant time, decrypt, decompress, and parse cloud sync bundle."""
  if not isinstance(blob, (bytes, bytearray)) or len(blob) < HEADER_SIZE + TAG_SIZE:
    raise GDriveCryptoError("Cloud sync file is truncated or invalid.")
  if not isinstance(passphrase, str) or not passphrase:
    raise GDriveCryptoError("Encryption passphrase is required to decrypt cloud sync data.")

  raw = bytes(blob)
  header = raw[:HEADER_SIZE]
  ciphertext = raw[HEADER_SIZE:-TAG_SIZE]
  tag = raw[-TAG_SIZE:]

  magic, iters, salt, nonce = struct.unpack(HEADER_FMT, header)
  if magic != MAGIC_V1:
    raise GDriveCryptoError("Unsupported or unrecognized encrypted cloud sync format.")
  if iters < MIN_KDF_ITERATIONS or iters > MAX_KDF_ITERATIONS:
    raise GDriveCryptoError("Encrypted cloud sync header has invalid KDF parameters.")

  enc_key, mac_key = _derive_subkeys(passphrase, salt, iters)
  expected_tag = hmac.new(mac_key, header + ciphertext, hashlib.sha256).digest()
  if not hmac.compare_digest(tag, expected_tag):
    raise GDriveCryptoError(
        "Decryption failed: wrong encryption passphrase or corrupted cloud sync file."
    )

  try:
    compressed = _sha256_ctr_xor(ciphertext, enc_key, nonce)
    raw_json = zlib.decompress(compressed)
    parsed = json.loads(raw_json.decode("utf-8"))
  except Exception as exc:
    raise GDriveCryptoError(f"Decrypted cloud payload could not be parsed: {exc}") from exc

  if not isinstance(parsed, dict):
    raise GDriveCryptoError("Decrypted cloud payload is not a valid object.")
  return parsed


# ---------------------------------------------------------------------------
# 2. Sync Metadata Tracking & Structured Conflict-Free Multi-Device Merge
# ---------------------------------------------------------------------------

def ensure_sync_meta(vault: dict[str, Any], device_id: str = "") -> dict[str, Any]:
  """Ensure vault['_syncMeta'] exists with canonical sub-structures."""
  meta = vault.get("_syncMeta")
  if not isinstance(meta, dict):
    meta = {}
    vault["_syncMeta"] = meta
  if device_id and not meta.get("deviceId"):
    meta["deviceId"] = str(device_id)

  s_upd = meta.get("settingsUpdatedAt")
  if not isinstance(s_upd, dict):
    s_upd = {}
    meta["settingsUpdatedAt"] = s_upd
  for sub in (
      "spendingCategoryOverrides",
      "spendingCategoryOverridesDeleted",
      "spendingCategoryRulesDeleted",
      "spendingAnomalyStatuses",
      "spendingAnomalyStatusesDeleted",
      "spendingTrustedMerchants",
      "spendingTrustedMerchantsDeleted",
      "holdingClassOverrides",
      "holdingClassOverridesDeleted",
      "keys",
  ):
    if not isinstance(s_upd.get(sub), dict):
      s_upd[sub] = {}

  for sub in (
      "deletedFixedAssets",
      "deletedAiReports",
      "deletedAccounts",
      "accountClearedAt",
      "accountMetaUpdatedAt",
  ):
    if not isinstance(meta.get(sub), dict):
      meta[sub] = {}
  return meta


def _prune_tombstones(tombstones: dict[str, Any], now_ts: float) -> dict[str, str]:
  cutoff = now_ts - (TOMBSTONE_TTL_DAYS * 86400.0)
  out: dict[str, str] = {}
  for k, v in tombstones.items():
    ks = str(k or "").strip()
    vs = str(v or "").strip()
    if ks and vs:
      ts = _parse_iso_ts(vs)
      if ts <= 0.0 or ts >= cutoff:
        out[ks] = vs
  return out


def record_settings_mutation(
    vault: dict[str, Any],
    old_settings: dict[str, Any] | None,
    new_settings: dict[str, Any] | None,
    *,
    now_iso: str | None = None,
) -> None:
  """Diff old vs new vault settings and stamp per-key timestamps & delete tombstones."""
  if not isinstance(new_settings, dict):
    return
  old_s = old_settings if isinstance(old_settings, dict) else {}
  now = now_iso or _now_iso()
  meta = ensure_sync_meta(vault)
  s_upd = meta["settingsUpdatedAt"]

  # 1. spendingCategoryOverrides (per-tx-key LWW + delete tombstones)
  old_ov = old_s.get("spendingCategoryOverrides") if isinstance(old_s.get("spendingCategoryOverrides"), dict) else {}
  new_ov = new_settings.get("spendingCategoryOverrides") if isinstance(new_settings.get("spendingCategoryOverrides"), dict) else {}
  ov_ts = s_upd["spendingCategoryOverrides"]
  ov_del = s_upd["spendingCategoryOverridesDeleted"]
  for k, v in new_ov.items():
    if old_ov.get(k) != v:
      ov_ts[str(k)] = now
      ov_del.pop(str(k), None)
  for k in old_ov:
    if k not in new_ov:
      ov_del[str(k)] = now
      ov_ts.pop(str(k), None)

  # 2. spendingCategoryRules (per-pattern delete tombstones; additions already carry updatedAt)
  old_rules = {
      str(r.get("pattern") or "").strip().lower(): r
      for r in (old_s.get("spendingCategoryRules") or [])
      if isinstance(r, dict) and r.get("pattern")
  }
  new_rules = {
      str(r.get("pattern") or "").strip().lower(): r
      for r in (new_settings.get("spendingCategoryRules") or [])
      if isinstance(r, dict) and r.get("pattern")
  }
  r_del = s_upd["spendingCategoryRulesDeleted"]
  for pat, rule in new_rules.items():
    r_del.pop(pat, None)
    if not rule.get("updatedAt") or old_rules.get(pat, {}).get("category") != rule.get("category"):
      rule["updatedAt"] = now
  for pat in old_rules:
    if pat not in new_rules:
      r_del[pat] = now

  # 3. spendingAnomalyStatuses & spendingTrustedMerchants (per-key LWW + delete tombstones)
  for fld, del_fld in (
      ("spendingAnomalyStatuses", "spendingAnomalyStatusesDeleted"),
      ("spendingTrustedMerchants", "spendingTrustedMerchantsDeleted"),
  ):
    old_m = old_s.get(fld) if isinstance(old_s.get(fld), dict) else {}
    new_m = new_settings.get(fld) if isinstance(new_settings.get(fld), dict) else {}
    m_ts = s_upd[fld]
    m_del = s_upd[del_fld]
    for k, v in new_m.items():
      if old_m.get(k) != v:
        m_ts[str(k)] = now
        m_del.pop(str(k), None)
    for k in old_m:
      if k not in new_m:
        m_del[str(k)] = now
        m_ts.pop(str(k), None)

  # 4. holdingClassOverrides (per-key LWW + delete tombstones)
  old_hc = old_s.get("holdingClassOverrides") if isinstance(old_s.get("holdingClassOverrides"), dict) else {}
  new_hc = new_settings.get("holdingClassOverrides") if isinstance(new_settings.get("holdingClassOverrides"), dict) else {}
  hc_ts = s_upd["holdingClassOverrides"]
  hc_del = s_upd["holdingClassOverridesDeleted"]
  for k, v in new_hc.items():
    if old_hc.get(k) != v:
      hc_ts[str(k)] = now
      hc_del.pop(str(k), None)
  for k in old_hc:
    if k not in new_hc:
      hc_del[str(k)] = now
      hc_ts.pop(str(k), None)

  # 5. All other non-local-only scalar/object settings
  key_ts = s_upd["keys"]
  special = {
      "spendingCategoryOverrides",
      "spendingCategoryRules",
      "spendingAnomalyStatuses",
      "spendingTrustedMerchants",
      "holdingClassOverrides",
  } | LOCAL_ONLY_SETTINGS
  for k in set(old_s.keys()) | set(new_settings.keys()):
    if k in special:
      continue
    if old_s.get(k) != new_settings.get(k):
      key_ts[str(k)] = now


def record_fixed_asset_deletion(vault: dict[str, Any], asset_id: str, *, now_iso: str | None = None) -> None:
  aid = str(asset_id or "").strip()
  if not aid:
    return
  meta = ensure_sync_meta(vault)
  meta["deletedFixedAssets"][aid] = now_iso or _now_iso()


def record_fixed_asset_upsert(vault: dict[str, Any], asset_id: str) -> None:
  aid = str(asset_id or "").strip()
  if not aid:
    return
  meta = ensure_sync_meta(vault)
  meta["deletedFixedAssets"].pop(aid, None)


def record_ai_report_deletion(vault: dict[str, Any], report_id: str, *, now_iso: str | None = None) -> None:
  rid = str(report_id or "").strip()
  if not rid:
    return
  meta = ensure_sync_meta(vault)
  meta["deletedAiReports"][rid] = now_iso or _now_iso()


def record_account_clear_or_delete(
    vault: dict[str, Any],
    account_id: str,
    *,
    removed: bool,
    now_iso: str | None = None,
) -> None:
  aid = str(account_id or "").strip()
  if not aid:
    return
  ts = now_iso or _now_iso()
  meta = ensure_sync_meta(vault)
  if removed:
    meta["deletedAccounts"][aid] = ts
  else:
    meta["accountClearedAt"][aid] = ts


def record_account_meta_edit(vault: dict[str, Any], account_id: str, *, now_iso: str | None = None) -> None:
  aid = str(account_id or "").strip()
  if not aid:
    return
  meta = ensure_sync_meta(vault)
  meta["accountMetaUpdatedAt"][aid] = now_iso or _now_iso()


def _is_vault_effectively_empty(vault: dict[str, Any]) -> bool:
  if not isinstance(vault, dict):
    return True
  if vault.get("isDemo"):
    return True
  has_any = bool(
      (vault.get("accounts") or {})
      or (vault.get("positions") or [])
      or (vault.get("transactions") or [])
      or (vault.get("orders") or [])
      or (vault.get("balanceHistory") or [])
      or (vault.get("statements") or [])
      or (vault.get("fixedAssets") or [])
      or (vault.get("aiTradingReports") or [])
  )
  return not has_any


def _account_freshness_tuple(acct: dict[str, Any], vault_updated_at: Any) -> tuple[float, float, float]:
  """Return comparable freshness tuple for one account across devices."""
  csv_ts = _parse_iso_ts(acct.get("csvOverrideAt"))
  broker_ts = _parse_iso_ts(acct.get("brokerSyncedAt"))
  asof_ts = _parse_iso_ts(acct.get("asOf"))
  upd_ts = _parse_iso_ts(acct.get("updatedAt")) or _parse_iso_ts(vault_updated_at)
  primary = max(csv_ts, broker_ts, asof_ts)
  return (primary, csv_ts, upd_ts)


def _should_preserve_csv_side(
    csv_acct: dict[str, Any],
    other_acct: dict[str, Any],
) -> bool:
  """Preserve an intraday Fidelity Positions CSV override over stale delayed Akoya data."""
  csv_at = str(csv_acct.get("csvOverrideAt") or "").strip()
  if not csv_at:
    return False
  other_csv_at = str(other_acct.get("csvOverrideAt") or "").strip()
  if other_csv_at:
    return _parse_iso_ts(csv_at) >= _parse_iso_ts(other_csv_at)
  csv_day = csv_at[:10]
  other_day = str(other_acct.get("brokerSyncedAt") or other_acct.get("asOf") or "")[:10]
  if other_day and other_day > csv_day:
    # Check if delayed Akoya is still serving the exact pre-trade holdings snapshot
    pre_sig = str(csv_acct.get("csvPreTradeSnapSig") or "").strip()
    other_sig = str(other_acct.get("lastSnapTradeHoldingsSig") or "").strip()
    if pre_sig and other_sig and pre_sig == other_sig:
      return True
    return False
  return True


def _merge_single_account(
    aid: str,
    local_a: dict[str, Any],
    remote_a: dict[str, Any],
    *,
    local_vault_upd: Any,
    remote_vault_upd: Any,
    local_meta_ts: float,
    remote_meta_ts: float,
) -> tuple[dict[str, Any], str]:
  """Merge two versions of account `aid` and return `(merged_account, winner_side)`."""
  l_csv_win = _should_preserve_csv_side(local_a, remote_a)
  r_csv_win = _should_preserve_csv_side(remote_a, local_a)

  if l_csv_win and not r_csv_win:
    winner = "local"
  elif r_csv_win and not l_csv_win:
    winner = "remote"
  else:
    lf = _account_freshness_tuple(local_a, local_vault_upd)
    rf = _account_freshness_tuple(remote_a, remote_vault_upd)
    if rf > lf:
      winner = "remote"
    elif lf > rf:
      winner = "local"
    else:
      # Tie-break: prefer non-cleared account with richer balance data
      l_cleared = bool(local_a.get("clearedAt"))
      r_cleared = bool(remote_a.get("clearedAt"))
      if l_cleared != r_cleared:
        winner = "remote" if l_cleared else "local"
      else:
        winner = "local"

  primary = copy.deepcopy(local_a if winner == "local" else remote_a)
  secondary = remote_a if winner == "local" else local_a

  # Preserve cross-provider identity links from both devices (e.g. Desktop SnapTrade + Android Plaid)
  for link_key in (
      "snapTradeId",
      "snapTradeAuthId",
      "plaidAccountId",
      "plaidItemId",
      "maskedNumber",
      "institution",
      "institutionFreshness",
      "color",
      "currency",
      "accountNumber",
      "csvOverrideAt",
      "csvPreTradeSnapSig",
  ):
    if not primary.get(link_key) and secondary.get(link_key):
      primary[link_key] = copy.deepcopy(secondary[link_key])

  # Respect explicit manual edits to account name/type/taxBucket
  if remote_meta_ts > local_meta_ts:
    for mk in ("name", "type", "taxBucket"):
      if remote_a.get(mk):
        primary[mk] = remote_a[mk]
  elif local_meta_ts > remote_meta_ts:
    for mk in ("name", "type", "taxBucket"):
      if local_a.get(mk):
        primary[mk] = local_a[mk]

  return (primary, winner)


def _tx_dedup_key(t: dict[str, Any]) -> str:
  tid = str(t.get("id") or "").strip()
  if tid:
    return f"id:{tid}"
  return "|".join((
      str(t.get("date") or "")[:10],
      str(t.get("accountId") or ""),
      str(t.get("symbol") or "").upper(),
      str(t.get("action") or "").upper(),
      f"{float(t.get('amount') or 0.0):.2f}",
      f"{float(t.get('quantity') or 0.0):.4f}",
      str(t.get("description") or "")[:64].strip().lower(),
  ))


def _merge_tx_pair(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
  """Merge two records with the same transaction ID, preferring posted & richer metadata."""
  a_pending = bool(a.get("pending"))
  b_pending = bool(b.get("pending"))
  if a_pending and not b_pending:
    primary, secondary = copy.deepcopy(b), a
  elif b_pending and not a_pending:
    primary, secondary = copy.deepcopy(a), b
  else:
    a_score = sum(1 for k in ("category", "merchant", "plaidCategory", "symbol", "description", "price") if a.get(k))
    b_score = sum(1 for k in ("category", "merchant", "plaidCategory", "symbol", "description", "price") if b.get(k))
    primary, secondary = (copy.deepcopy(b), a) if b_score > a_score else (copy.deepcopy(a), b)
  for k, v in secondary.items():
    if (k not in primary or primary[k] in (None, "", 0)) and v not in (None, ""):
      primary[k] = copy.deepcopy(v)
  return primary


def _canonical_vault_digest(vault: dict[str, Any]) -> str:
  """Stable SHA-256 digest of vault content ignoring ephemeral timestamps & deviceId."""
  cleaned = {k: v for k, v in vault.items() if k not in ("updatedAt", "_syncMeta")}
  if isinstance(cleaned.get("settings"), dict):
    s = {sk: sv for sk, sv in cleaned["settings"].items() if sk not in LOCAL_ONLY_SETTINGS}
    cleaned["settings"] = s
  raw = json.dumps(cleaned, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
  return hashlib.sha256(raw).hexdigest()


def _merge_settings(
    local_s: dict[str, Any],
    remote_s: dict[str, Any],
    local_meta: dict[str, Any],
    remote_meta: dict[str, Any],
    *,
    local_vault_upd: Any,
    remote_vault_upd: Any,
    now_ts: float,
) -> tuple[dict[str, Any], dict[str, Any], int]:
  """Merge settings with per-key LWW & delete tombstones; preserve local-only watcher paths."""
  merged_s = copy.deepcopy(empty_vault()["settings"])
  ls = local_s if isinstance(local_s, dict) else {}
  rs = remote_s if isinstance(remote_s, dict) else {}
  l_su = local_meta.get("settingsUpdatedAt") if isinstance(local_meta.get("settingsUpdatedAt"), dict) else {}
  r_su = remote_meta.get("settingsUpdatedAt") if isinstance(remote_meta.get("settingsUpdatedAt"), dict) else {}

  l_def_ts = _parse_iso_ts(local_vault_upd)
  r_def_ts = _parse_iso_ts(remote_vault_upd)
  merged_su: dict[str, dict[str, str]] = {
      "spendingCategoryOverrides": {},
      "spendingCategoryOverridesDeleted": {},
      "spendingCategoryRulesDeleted": {},
      "spendingAnomalyStatuses": {},
      "spendingAnomalyStatusesDeleted": {},
      "spendingTrustedMerchants": {},
      "spendingTrustedMerchantsDeleted": {},
      "holdingClassOverrides": {},
      "holdingClassOverridesDeleted": {},
      "keys": {},
  }
  overrides_merged = 0

  # Helper for per-key string override maps with tombstones
  def _merge_kv_map(field: str, del_field: str) -> dict[str, str]:
    nonlocal overrides_merged
    lm = ls.get(field) if isinstance(ls.get(field), dict) else {}
    rm = rs.get(field) if isinstance(rs.get(field), dict) else {}
    lts = l_su.get(field) if isinstance(l_su.get(field), dict) else {}
    rts = r_su.get(field) if isinstance(r_su.get(field), dict) else {}
    ldel = l_su.get(del_field) if isinstance(l_su.get(del_field), dict) else {}
    rdel = r_su.get(del_field) if isinstance(r_su.get(del_field), dict) else {}

    out_map: dict[str, str] = {}
    out_ts: dict[str, str] = {}
    out_del: dict[str, str] = {}
    all_keys = set(lm.keys()) | set(rm.keys()) | set(ldel.keys()) | set(rdel.keys())
    for k in all_keys:
      ks = str(k)
      lv = lm.get(k)
      rv = rm.get(k)
      l_val_iso = str(lts.get(ks) or "")
      r_val_iso = str(rts.get(ks) or "")
      l_val_t = _parse_iso_ts(l_val_iso) or (l_def_ts if lv is not None else 0.0)
      r_val_t = _parse_iso_ts(r_val_iso) or (r_def_ts if rv is not None else 0.0)
      del_iso = _iso_max(ldel.get(ks), rdel.get(ks))
      del_t = _parse_iso_ts(del_iso)

      best_val = None
      best_t = 0.0
      best_iso = ""
      if lv is not None and rv is not None:
        if r_val_t > l_val_t:
          best_val, best_t, best_iso = str(rv), r_val_t, r_val_iso or str(remote_vault_upd or "")
        else:
          best_val, best_t, best_iso = str(lv), l_val_t, l_val_iso or str(local_vault_upd or "")
      elif lv is not None:
        best_val, best_t, best_iso = str(lv), l_val_t, l_val_iso or str(local_vault_upd or "")
      elif rv is not None:
        best_val, best_t, best_iso = str(rv), r_val_t, r_val_iso or str(remote_vault_upd or "")

      if del_t > best_t and del_iso:
        out_del[ks] = del_iso
      elif best_val is not None:
        out_map[ks] = best_val
        if best_iso:
          out_ts[ks] = best_iso
        if lv != rv:
          overrides_merged += 1

    merged_su[field] = out_ts
    merged_su[del_field] = _prune_tombstones(out_del, now_ts)
    return out_map

  merged_s["spendingCategoryOverrides"] = _merge_kv_map(
      "spendingCategoryOverrides", "spendingCategoryOverridesDeleted"
  )
  merged_s["spendingAnomalyStatuses"] = _merge_kv_map(
      "spendingAnomalyStatuses", "spendingAnomalyStatusesDeleted"
  )
  merged_s["spendingTrustedMerchants"] = _merge_kv_map(
      "spendingTrustedMerchants", "spendingTrustedMerchantsDeleted"
  )
  merged_s["holdingClassOverrides"] = _merge_kv_map(
      "holdingClassOverrides", "holdingClassOverridesDeleted"
  )

  # spendingCategoryRules (list of {pattern, category, updatedAt})
  l_rules = {
      " ".join(str(r.get("pattern") or "").strip().lower().split()): r
      for r in (ls.get("spendingCategoryRules") or [])
      if isinstance(r, dict) and r.get("pattern")
  }
  r_rules = {
      " ".join(str(r.get("pattern") or "").strip().lower().split()): r
      for r in (rs.get("spendingCategoryRules") or [])
      if isinstance(r, dict) and r.get("pattern")
  }
  l_rdel = l_su.get("spendingCategoryRulesDeleted") if isinstance(l_su.get("spendingCategoryRulesDeleted"), dict) else {}
  r_rdel = r_su.get("spendingCategoryRulesDeleted") if isinstance(r_su.get("spendingCategoryRulesDeleted"), dict) else {}
  out_rules: list[dict[str, str]] = []
  out_rdel: dict[str, str] = {}
  for pat in sorted(set(l_rules.keys()) | set(r_rules.keys()) | set(l_rdel.keys()) | set(r_rdel.keys())):
    lr = l_rules.get(pat)
    rr = r_rules.get(pat)
    lt = _parse_iso_ts(lr.get("updatedAt")) if lr else 0.0
    if lr and lt <= 0.0:
      lt = l_def_ts
    rt = _parse_iso_ts(rr.get("updatedAt")) if rr else 0.0
    if rr and rt <= 0.0:
      rt = r_def_ts
    del_iso = _iso_max(l_rdel.get(pat), r_rdel.get(pat))
    del_t = _parse_iso_ts(del_iso)
    best_r = None
    best_t = 0.0
    if lr and rr:
      best_r, best_t = (rr, rt) if rt > lt else (lr, lt)
    elif lr:
      best_r, best_t = lr, lt
    elif rr:
      best_r, best_t = rr, rt
    if del_t > best_t and del_iso:
      out_rdel[pat] = del_iso
    elif best_r:
      out_rules.append({
          "pattern": pat,
          "category": str(best_r.get("category") or "").strip(),
          "updatedAt": str(best_r.get("updatedAt") or ""),
      })
      if lr != rr:
        overrides_merged += 1
  merged_s["spendingCategoryRules"] = out_rules
  merged_su["spendingCategoryRulesDeleted"] = _prune_tombstones(out_rdel, now_ts)

  # All other scalar / structured settings (per-key LWW)
  l_kts = l_su.get("keys") if isinstance(l_su.get("keys"), dict) else {}
  r_kts = r_su.get("keys") if isinstance(r_su.get("keys"), dict) else {}
  default_s = empty_vault()["settings"]
  special = {
      "spendingCategoryOverrides",
      "spendingCategoryRules",
      "spendingAnomalyStatuses",
      "spendingTrustedMerchants",
      "holdingClassOverrides",
  } | LOCAL_ONLY_SETTINGS
  all_scalar_keys = (set(default_s.keys()) | set(ls.keys()) | set(rs.keys())) - special
  for k in all_scalar_keys:
    has_l = k in ls
    has_r = k in rs
    lv = ls.get(k, default_s.get(k))
    rv = rs.get(k, default_s.get(k))
    if lv == rv:
      merged_s[k] = copy.deepcopy(lv)
      ts_iso = _iso_max(l_kts.get(k), r_kts.get(k))
      if ts_iso:
        merged_su["keys"][k] = ts_iso
      continue
    l_iso = str(l_kts.get(k) or "")
    r_iso = str(r_kts.get(k) or "")
    lt = _parse_iso_ts(l_iso)
    rt = _parse_iso_ts(r_iso)
    # If only one side explicitly stamped a change timestamp, prefer that side
    if lt > 0.0 or rt > 0.0:
      if rt > lt:
        merged_s[k] = copy.deepcopy(rv)
        merged_su["keys"][k] = r_iso
      else:
        merged_s[k] = copy.deepcopy(lv)
        merged_su["keys"][k] = l_iso
    else:
      # Fallback when legacy vaults lack per-key timestamps: prefer non-default, else newer vault
      def_v = default_s.get(k)
      if has_r and rv != def_v and lv == def_v:
        merged_s[k] = copy.deepcopy(rv)
      elif has_l and lv != def_v and rv == def_v:
        merged_s[k] = copy.deepcopy(lv)
      elif r_def_ts > l_def_ts and has_r:
        merged_s[k] = copy.deepcopy(rv)
      else:
        merged_s[k] = copy.deepcopy(lv)

  # Always preserve device-local watcher settings
  for lk in LOCAL_ONLY_SETTINGS:
    if lk in ls:
      merged_s[lk] = copy.deepcopy(ls[lk])

  sanitize_spending_category_settings(merged_s)
  return (merged_s, merged_su, overrides_merged)


def merge_vaults_for_sync(
    local_vault: dict[str, Any],
    remote_vault: dict[str, Any],
    *,
    device_id: str = "",
    mode: str = "merge",
) -> tuple[dict[str, Any], dict[str, Any]]:
  """Deterministically merge local and remote vaults without losing concurrent edits.

  When `mode == "pull_override"`, unconditionally adopts `remote_vault` (overriding all local
  data and non-local settings) and marks `remoteChanged = False` so the remote store is never
  modified. Likewise, when `local_vault` is empty or contains demo/sample data (`isDemo=True`),
  adopts `remote_vault` with `remoteChanged = False` so fresh installs never push back over remote.

  Returns `(merged_vault, summary)` where `summary` contains counts and boolean flags
  `localChanged` and `remoteChanged` indicating whether local disk or remote cloud
  differs from the merged result.
  """
  lv = copy.deepcopy(local_vault if isinstance(local_vault, dict) else empty_vault())
  rv = copy.deepcopy(remote_vault if isinstance(remote_vault, dict) else empty_vault())

  local_digest_before = _canonical_vault_digest(lv)
  remote_digest_before = _canonical_vault_digest(rv)

  l_empty = _is_vault_effectively_empty(lv)
  r_empty = _is_vault_effectively_empty(rv)
  is_pull_override = str(mode or "merge").strip().lower() == "pull_override"

  if (is_pull_override and not r_empty) or (l_empty and not r_empty):
    # Fresh device / sample demo portfolio OR explicit "Use Remote (Override Local)":
    # Adopt remote vault & settings verbatim (preserving only device-local folder watcher paths)
    # and NEVER mark remoteChanged=True so remote saved data is untouched.
    merged = copy.deepcopy(empty_vault())
    merged.update(rv)
    ls = lv.get("settings") if isinstance(lv.get("settings"), dict) else {}
    ms = dict(empty_vault()["settings"])
    if isinstance(rv.get("settings"), dict):
      ms.update(rv["settings"])
    for lk in LOCAL_ONLY_SETTINGS:
      if lk in ls:
        ms[lk] = copy.deepcopy(ls[lk])
    sanitize_spending_category_settings(ms)
    merged["settings"] = ms
    merged["isDemo"] = False
    ensure_sync_meta(merged, device_id=device_id)
    deduplicate_cross_provider_accounts(merged)
    repair_snaptrade_vault_anomalies(merged)
    merged_digest = _canonical_vault_digest(merged)
    return (merged, {
        "mode": "pulled_override" if is_pull_override else "adopted_remote",
        "accountsCount": len(merged.get("accounts") or {}),
        "positionsCount": len(merged.get("positions") or []),
        "transactionsCount": len(merged.get("transactions") or []),
        "fixedAssetsCount": len(merged.get("fixedAssets") or []),
        "overridesMerged": 0,
        "localChanged": is_pull_override or (merged_digest != local_digest_before) or bool(lv.get("isDemo")),
        "remoteChanged": False,
    })

  if r_empty and not l_empty:
    merged = copy.deepcopy(empty_vault())
    merged.update(lv)
    if isinstance(lv.get("settings"), dict):
      ms = dict(empty_vault()["settings"])
      ms.update(lv["settings"])
      sanitize_spending_category_settings(ms)
      merged["settings"] = ms
    ensure_sync_meta(merged, device_id=device_id)
    deduplicate_cross_provider_accounts(merged)
    repair_snaptrade_vault_anomalies(merged)
    merged_digest = _canonical_vault_digest(merged)
    return (merged, {
        "mode": "kept_local",
        "accountsCount": len(merged.get("accounts") or {}),
        "positionsCount": len(merged.get("positions") or []),
        "transactionsCount": len(merged.get("transactions") or []),
        "fixedAssetsCount": len(merged.get("fixedAssets") or []),
        "overridesMerged": 0,
        "localChanged": merged_digest != local_digest_before,
        "remoteChanged": merged_digest != remote_digest_before,
    })

  now_ts = time.time()
  l_meta = ensure_sync_meta(lv, device_id=device_id)
  r_meta = ensure_sync_meta(rv)
  l_upd = lv.get("updatedAt")
  r_upd = rv.get("updatedAt")

  # Merge tombstones & account metadata timestamps
  merged_del_accts: dict[str, str] = {}
  for aid in set(l_meta["deletedAccounts"].keys()) | set(r_meta["deletedAccounts"].keys()):
    ts = _iso_max(l_meta["deletedAccounts"].get(aid), r_meta["deletedAccounts"].get(aid))
    if ts:
      merged_del_accts[aid] = ts
  merged_del_accts = _prune_tombstones(merged_del_accts, now_ts)

  merged_cleared: dict[str, str] = {}
  for aid in set(l_meta["accountClearedAt"].keys()) | set(r_meta["accountClearedAt"].keys()):
    ts = _iso_max(l_meta["accountClearedAt"].get(aid), r_meta["accountClearedAt"].get(aid))
    if ts:
      merged_cleared[aid] = ts
  # Also harvest inline clearedAt from accounts
  for src_v in (lv, rv):
    for aid, acct in (src_v.get("accounts") or {}).items():
      if isinstance(acct, dict) and acct.get("clearedAt"):
        merged_cleared[aid] = _iso_max(merged_cleared.get(aid), acct.get("clearedAt"))
  merged_cleared = _prune_tombstones(merged_cleared, now_ts)

  merged_acct_meta_ts: dict[str, str] = {}
  for aid in set(l_meta["accountMetaUpdatedAt"].keys()) | set(r_meta["accountMetaUpdatedAt"].keys()):
    ts = _iso_max(l_meta["accountMetaUpdatedAt"].get(aid), r_meta["accountMetaUpdatedAt"].get(aid))
    if ts:
      merged_acct_meta_ts[aid] = ts

  merged = empty_vault()
  merged["isDemo"] = bool(lv.get("isDemo") and rv.get("isDemo"))
  merged["updatedAt"] = _iso_max(l_upd, r_upd) or _now_iso()

  # 1. Accounts & Positions (per-account freshness + Fidelity CSV preservation + tombstones)
  l_accts = lv.get("accounts") if isinstance(lv.get("accounts"), dict) else {}
  r_accts = rv.get("accounts") if isinstance(rv.get("accounts"), dict) else {}
  l_pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  for p in (lv.get("positions") or []):
    if isinstance(p, dict) and p.get("accountId"):
      l_pos_by_aid.setdefault(str(p["accountId"]), []).append(p)
  r_pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  for p in (rv.get("positions") or []):
    if isinstance(p, dict) and p.get("accountId"):
      r_pos_by_aid.setdefault(str(p["accountId"]), []).append(p)

  merged_accts: dict[str, dict[str, Any]] = {}
  merged_positions: list[dict[str, Any]] = []
  active_cleared_cutoff: dict[str, float] = {}
  deleted_aid_set: set[str] = set()

  all_aids = sorted(set(l_accts.keys()) | set(r_accts.keys()))
  for aid in all_aids:
    if str(aid).startswith("FA_"):
      # Fixed asset synthetic accounts are regenerated from merged fixedAssets below
      continue
    la = l_accts.get(aid) if isinstance(l_accts.get(aid), dict) else None
    ra = r_accts.get(aid) if isinstance(r_accts.get(aid), dict) else None
    del_t = _parse_iso_ts(merged_del_accts.get(aid))
    clear_t = _parse_iso_ts(merged_cleared.get(aid))

    # Filter out sides superseded by account deletion tombstone
    if la and del_t > 0.0:
      lt = max(_account_freshness_tuple(la, l_upd)[0], _parse_iso_ts(la.get("updatedAt")))
      if lt <= del_t:
        la = None
    if ra and del_t > 0.0:
      rt = max(_account_freshness_tuple(ra, r_upd)[0], _parse_iso_ts(ra.get("updatedAt")))
      if rt <= del_t:
        ra = None
    if la is None and ra is None:
      deleted_aid_set.add(aid)
      continue

    if la is not None and ra is not None:
      # Respect clear_t if one side was cleared more recently than the other side's sync
      la_data_t = _account_freshness_tuple(la, l_upd)[0]
      ra_data_t = _account_freshness_tuple(ra, r_upd)[0]
      if clear_t > 0.0 and la_data_t <= clear_t and ra_data_t <= clear_t:
        # Both sides older than clear: keep cleared shell
        winner_acct = copy.deepcopy(la if la.get("clearedAt") else ra)
        winner_acct["clearedAt"] = merged_cleared[aid]
        winner_acct["currentValue"] = 0.0
        winner_acct["cashValue"] = 0.0
        winner_acct["investedValue"] = 0.0
        winner_acct["costBasis"] = 0.0
        winner_acct["dayGain"] = 0.0
        winner_acct["totalGain"] = 0.0
        merged_accts[aid] = winner_acct
        active_cleared_cutoff[aid] = clear_t
        continue
      ma, winner = _merge_single_account(
          aid,
          la,
          ra,
          local_vault_upd=l_upd,
          remote_vault_upd=r_upd,
          local_meta_ts=_parse_iso_ts(l_meta["accountMetaUpdatedAt"].get(aid)),
          remote_meta_ts=_parse_iso_ts(r_meta["accountMetaUpdatedAt"].get(aid)),
      )
      merged_accts[aid] = ma
      win_pos = l_pos_by_aid.get(aid, []) if winner == "local" else r_pos_by_aid.get(aid, [])
      if not win_pos and not ma.get("clearedAt"):
        # Fallback if winning side had balance shell without positions
        alt_pos = r_pos_by_aid.get(aid, []) if winner == "local" else l_pos_by_aid.get(aid, [])
        if alt_pos and float(ma.get("investedValue") or 0.0) > 0.0:
          win_pos = alt_pos
      merged_positions.extend(copy.deepcopy(win_pos))
    else:
      only_side = "local" if la is not None else "remote"
      acct_obj = copy.deepcopy(la if la is not None else ra)  # type: ignore[arg-type]
      merged_accts[aid] = acct_obj
      if not acct_obj.get("clearedAt"):
        src_pos = l_pos_by_aid.get(aid, []) if only_side == "local" else r_pos_by_aid.get(aid, [])
        merged_positions.extend(copy.deepcopy(src_pos))
      else:
        active_cleared_cutoff[aid] = _parse_iso_ts(acct_obj.get("clearedAt"))

  merged["accounts"] = merged_accts
  merged["positions"] = merged_positions

  # 2. Balance History: per (date, accountId) using _bal_point_priority
  bh_map: dict[tuple[str, str], dict[str, Any]] = {}
  for src_idx, src_v in enumerate((lv, rv)):
    src_upd_t = _parse_iso_ts(src_v.get("updatedAt"))
    for pt in (src_v.get("balanceHistory") or []):
      if not isinstance(pt, dict):
        continue
      aid = str(pt.get("accountId") or "").strip()
      d = str(pt.get("date") or "")[:10]
      if not aid or not d or aid.startswith("FA_") or aid in deleted_aid_set:
        continue
      if aid in active_cleared_cutoff and _parse_iso_ts(d) <= active_cleared_cutoff[aid]:
        continue
      key = (d, aid)
      existing = bh_map.get(key)
      if existing is None:
        bh_map[key] = copy.deepcopy(pt)
        continue
      p_old = _bal_point_priority(existing)
      p_new = _bal_point_priority(pt)
      if p_new > p_old:
        bh_map[key] = copy.deepcopy(pt)
      elif p_new == p_old:
        def _cd_san_rank(p_item: dict[str, Any]) -> int:
          ver = int(p_item.get("cdSweepShiftVersion") or 0)
          if ver >= 2:
            return ver
          sh = p_item.get("cdSweepShiftApplied")
          if sh is not None:
            try:
              # Never let an unversioned v1 negative shift override a clean point
              return 1 if float(sh) > 0.0 else -1
            except (TypeError, ValueError):
              return 0
          return 0

        san_old = _cd_san_rank(existing)
        san_new = _cd_san_rank(pt)
        if san_new > san_old:
          bh_map[key] = copy.deepcopy(pt)
        elif san_new == san_old:
          t_old = _parse_iso_ts(existing.get("updatedAt") or existing.get("asOf"))
          t_new = _parse_iso_ts(pt.get("updatedAt") or pt.get("asOf"))
          if t_new > t_old or (t_new == t_old and src_idx == 1 and src_upd_t > _parse_iso_ts(l_upd) and pt != existing):
            bh_map[key] = copy.deepcopy(pt)
  merged["balanceHistory"] = [bh_map[k] for k in sorted(bh_map.keys())]

  # 3. Transactions (union by ID + posted/richer merge)
  tx_map: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for t in (src_v.get("transactions") or []):
      if not isinstance(t, dict):
        continue
      aid = str(t.get("accountId") or "").strip()
      if aid in deleted_aid_set:
        continue
      if aid in active_cleared_cutoff and _parse_iso_ts(t.get("date")) <= active_cleared_cutoff[aid]:
        continue
      k = _tx_dedup_key(t)
      if k not in tx_map:
        tx_map[k] = copy.deepcopy(t)
      else:
        tx_map[k] = _merge_tx_pair(tx_map[k], t)
  merged["transactions"] = sorted(
      tx_map.values(),
      key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")),
      reverse=True,
  )

  # 4. Orders (union by ID)
  ord_map: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for o in (src_v.get("orders") or []):
      if not isinstance(o, dict):
        continue
      aid = str(o.get("accountId") or "").strip()
      if aid in deleted_aid_set:
        continue
      if aid in active_cleared_cutoff and _parse_iso_ts(o.get("date")) <= active_cleared_cutoff[aid]:
        continue
      oid = str(o.get("id") or "").strip()
      key = f"id:{oid}" if oid else "|".join((
          str(o.get("date") or "")[:10],
          aid,
          str(o.get("symbol") or "").upper(),
          str(o.get("action") or "").upper(),
          f"{float(o.get('quantity') or 0.0):.4f}",
          f"{float(o.get('price') or 0.0):.4f}",
      ))
      if key not in ord_map:
        ord_map[key] = copy.deepcopy(o)
  merged["orders"] = sorted(
      ord_map.values(),
      key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")),
      reverse=True,
  )

  # 5. Statements (union by ID, preferring archivedPdf presence)
  stmt_map: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for st in (src_v.get("statements") or []):
      if not isinstance(st, dict):
        continue
      sid = str(st.get("id") or "").strip() or f"{st.get('endDate','')}|{st.get('filename','')}"
      if sid not in stmt_map:
        stmt_map[sid] = copy.deepcopy(st)
      else:
        if not stmt_map[sid].get("archivedPdf") and st.get("archivedPdf"):
          stmt_map[sid]["archivedPdf"] = st["archivedPdf"]
  merged["statements"] = sorted(
      stmt_map.values(),
      key=lambda x: (str(x.get("endDate") or ""), str(x.get("id") or "")),
      reverse=True,
  )

  # 6. Imports log (union, cap at 100 newest)
  imp_map: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for im in (src_v.get("imports") or []):
      if not isinstance(im, dict):
        continue
      k = f"{im.get('importedAt','')}|{im.get('filename','')}|{im.get('kind','')}"
      if k not in imp_map:
        imp_map[k] = copy.deepcopy(im)
  merged["imports"] = sorted(
      imp_map.values(),
      key=lambda x: str(x.get("importedAt") or ""),
      reverse=True,
  )[:100]

  # 7. Position Snapshots (merge per date, combining account maps)
  snap_by_date: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for sn in (src_v.get("positionSnapshots") or []):
      if not isinstance(sn, dict):
        continue
      dt_s = str(sn.get("date") or "")[:10]
      if not dt_s:
        continue
      ac_map = sn.get("accounts") if isinstance(sn.get("accounts"), dict) else {}
      clean_ac = {
          k: v for k, v in ac_map.items()
          if k not in deleted_aid_set
          and not (k in active_cleared_cutoff and _parse_iso_ts(dt_s) <= active_cleared_cutoff[k])
      }
      if not clean_ac:
        continue
      if dt_s not in snap_by_date:
        s_copy = copy.deepcopy(sn)
        s_copy["accounts"] = dict(clean_ac)
        snap_by_date[dt_s] = s_copy
      else:
        snap_by_date[dt_s]["accounts"].update(clean_ac)
  merged_snaps: list[dict[str, Any]] = []
  for dt_s in sorted(snap_by_date.keys()):
    s_obj = snap_by_date[dt_s]
    ac_m = s_obj["accounts"]
    s_obj["totalValue"] = round(sum(float(v or 0.0) for v in ac_m.values()), 2)
    s_obj["key"] = f"{dt_s}|" + ",".join(sorted(ac_m.keys()))
    merged_snaps.append(s_obj)
  merged["positionSnapshots"] = merged_snaps

  # 8. Price Snapshots (deep merge date -> symbol)
  merged_prices: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    ps = src_v.get("priceSnapshots")
    if not isinstance(ps, dict):
      continue
    for d, sym_map in ps.items():
      if not isinstance(sym_map, dict):
        continue
      dst_m = merged_prices.setdefault(str(d), {})
      for sym, val in sym_map.items():
        if sym not in dst_m or dst_m[sym] in (None, 0, 0.0):
          dst_m[sym] = copy.deepcopy(val)
        elif isinstance(val, dict) and isinstance(dst_m[sym], dict):
          if float(val.get("close") or val.get("price") or 0.0) > 0.0 and float(dst_m[sym].get("close") or dst_m[sym].get("price") or 0.0) <= 0.0:
            dst_m[sym] = copy.deepcopy(val)
  merged["priceSnapshots"] = merged_prices

  # 9. Fixed Assets (per-ID LWW + delete tombstones)
  merged_del_fa: dict[str, str] = {}
  for fid in set(l_meta["deletedFixedAssets"].keys()) | set(r_meta["deletedFixedAssets"].keys()):
    ts = _iso_max(l_meta["deletedFixedAssets"].get(fid), r_meta["deletedFixedAssets"].get(fid))
    if ts:
      merged_del_fa[fid] = ts
  merged_del_fa = _prune_tombstones(merged_del_fa, now_ts)

  l_fa = {str(a.get("id")): a for a in (lv.get("fixedAssets") or []) if isinstance(a, dict) and a.get("id")}
  r_fa = {str(a.get("id")): a for a in (rv.get("fixedAssets") or []) if isinstance(a, dict) and a.get("id")}
  merged_fa: list[dict[str, Any]] = []
  for fid in sorted(set(l_fa.keys()) | set(r_fa.keys())):
    la = l_fa.get(fid)
    ra = r_fa.get(fid)
    lt = _parse_iso_ts((la or {}).get("updatedAt") or (la or {}).get("asOf")) if la else 0.0
    rt = _parse_iso_ts((ra or {}).get("updatedAt") or (ra or {}).get("asOf")) if ra else 0.0
    del_t = _parse_iso_ts(merged_del_fa.get(fid))
    best_a = None
    best_t = 0.0
    if la and ra:
      best_a, best_t = (ra, rt) if rt > lt else (la, lt)
    elif la:
      best_a, best_t = la, lt
    elif ra:
      best_a, best_t = ra, rt
    if del_t > best_t and del_t > 0.0:
      continue
    if best_a:
      merged_fa.append(normalize_fixed_asset(copy.deepcopy(best_a)))
  merged["fixedAssets"] = merged_fa

  # 10. AI Trading Reports (per-ID union + delete tombstones + merge translations)
  merged_del_ai: dict[str, str] = {}
  for rid in set(l_meta["deletedAiReports"].keys()) | set(r_meta["deletedAiReports"].keys()):
    ts = _iso_max(l_meta["deletedAiReports"].get(rid), r_meta["deletedAiReports"].get(rid))
    if ts:
      merged_del_ai[rid] = ts
  merged_del_ai = _prune_tombstones(merged_del_ai, now_ts)

  ai_map: dict[str, dict[str, Any]] = {}
  for src_v in (lv, rv):
    for rep in (src_v.get("aiTradingReports") or []):
      if not isinstance(rep, dict):
        continue
      rid = str(rep.get("id") or "").strip()
      if not rid:
        continue
      rep_t = _parse_iso_ts(rep.get("createdAt"))
      del_t = _parse_iso_ts(merged_del_ai.get(rid))
      if del_t > rep_t and del_t > 0.0:
        continue
      if rid not in ai_map:
        ai_map[rid] = copy.deepcopy(rep)
      else:
        existing = ai_map[rid]
        tr_e = existing.get("translations") if isinstance(existing.get("translations"), dict) else {}
        tr_n = rep.get("translations") if isinstance(rep.get("translations"), dict) else {}
        if tr_n:
          combined_tr = dict(tr_e)
          combined_tr.update(tr_n)
          existing["translations"] = combined_tr
  merged["aiTradingReports"] = sorted(
      ai_map.values(),
      key=lambda x: str(x.get("createdAt") or ""),
      reverse=True,
  )[:12]

  # 11. Settings (per-key LWW + delete tombstones; local-only watcher preserved)
  merged_s, merged_su, overrides_merged = _merge_settings(
      lv.get("settings") or {},
      rv.get("settings") or {},
      l_meta,
      r_meta,
      local_vault_upd=l_upd,
      remote_vault_upd=r_upd,
      now_ts=now_ts,
  )
  merged["settings"] = merged_s

  # 12. Rebuild fixed asset accounts/balanceHistory & enforce cross-provider + anomaly invariants
  if merged_fa or any(str(k).startswith("FA_") for k in merged_accts):
    sync_fixed_assets_into_vault(merged)
  deduped_accts = deduplicate_cross_provider_accounts(merged)
  repaired = repair_snaptrade_vault_anomalies(merged)

  # Re-canonicalize collection ordering after dedup/repair so merges are strictly idempotent
  merged["balanceHistory"] = sorted(
      [pt for pt in (merged.get("balanceHistory") or []) if isinstance(pt, dict)],
      key=lambda x: (str(x.get("date") or ""), str(x.get("accountId") or "")),
  )
  merged["transactions"] = sorted(
      [t for t in (merged.get("transactions") or []) if isinstance(t, dict)],
      key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")),
      reverse=True,
  )
  merged["orders"] = sorted(
      [o for o in (merged.get("orders") or []) if isinstance(o, dict)],
      key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")),
      reverse=True,
  )
  merged["statements"] = sorted(
      [st for st in (merged.get("statements") or []) if isinstance(st, dict)],
      key=lambda x: (str(x.get("endDate") or ""), str(x.get("id") or "")),
      reverse=True,
  )

  merged["_syncMeta"] = {
      "deviceId": str(device_id or l_meta.get("deviceId") or r_meta.get("deviceId") or ""),
      "settingsUpdatedAt": merged_su,
      "deletedFixedAssets": merged_del_fa,
      "deletedAiReports": merged_del_ai,
      "deletedAccounts": merged_del_accts,
      "accountClearedAt": merged_cleared,
      "accountMetaUpdatedAt": merged_acct_meta_ts,
  }

  merged_digest = _canonical_vault_digest(merged)
  summary: dict[str, Any] = {
      "mode": "merged",
      "accountsCount": len(merged.get("accounts") or {}),
      "positionsCount": len(merged.get("positions") or []),
      "transactionsCount": len(merged.get("transactions") or []),
      "fixedAssetsCount": len(merged.get("fixedAssets") or []),
      "aiReportsCount": len(merged.get("aiTradingReports") or []),
      "overridesMerged": overrides_merged,
      "duplicateAccountsMerged": int(deduped_accts or 0),
      "anomaliesRepaired": bool(any(repaired.values())) if isinstance(repaired, dict) else False,
      "localChanged": merged_digest != local_digest_before,
      "remoteChanged": merged_digest != remote_digest_before,
  }
  return (merged, summary)


def merge_provider_configs(
    local_cfgs: dict[str, Any],
    remote_cfgs: dict[str, Any],
    *,
    override_local: bool = False,
) -> tuple[dict[str, Any], list[str]]:
  """Merge optional encrypted API configs (SnapTrade, Plaid, AI) across devices.

  When `override_local=True`, adopts remote provider configs verbatim over local configs
  (used by "Use GitHub Data (Override Local)").
  Returns `(merged_configs, updated_local_keys)` where `updated_local_keys` lists
  which local provider configs should be updated from the merge.
  """
  merged: dict[str, Any] = {}
  updated_local: list[str] = []

  if override_local:
    for key in ("snaptrade", "plaid", "ai"):
      rem = remote_cfgs.get(key) if isinstance(remote_cfgs.get(key), dict) else None
      if rem:
        merged[key] = copy.deepcopy(rem)
        updated_local.append(key)
    return (merged, updated_local)

  for key in ("snaptrade", "plaid", "ai"):
    loc = local_cfgs.get(key) if isinstance(local_cfgs.get(key), dict) else None
    rem = remote_cfgs.get(key) if isinstance(remote_cfgs.get(key), dict) else None
    if not loc and not rem:
      continue
    if loc and not rem:
      merged[key] = copy.deepcopy(loc)
      continue
    if rem and not loc:
      merged[key] = copy.deepcopy(rem)
      updated_local.append(key)
      continue

    assert loc is not None and rem is not None
    if key == "plaid":
      # Union Plaid linked items by itemId so banks linked on Desktop & Android both survive
      lt = _parse_iso_ts(loc.get("updatedAt"))
      rt = _parse_iso_ts(rem.get("updatedAt"))
      base = copy.deepcopy(rem if rt > lt else loc)
      other = loc if rt > lt else rem
      by_item: dict[str, dict[str, Any]] = {}
      for src in (other, base):
        for it in (src.get("items") or []):
          if not isinstance(it, dict) or not it.get("itemId"):
            continue
          iid = str(it["itemId"])
          prev = by_item.get(iid)
          if prev is None or _parse_iso_ts(it.get("lastSyncAt")) >= _parse_iso_ts(prev.get("lastSyncAt")):
            by_item[iid] = copy.deepcopy(it)
      base["items"] = list(by_item.values())
      if not base.get("clientId") and other.get("clientId"):
        base["clientId"] = other["clientId"]
      if not base.get("secret") and other.get("secret"):
        base["secret"] = other["secret"]
      merged[key] = base
      if base != loc:
        updated_local.append(key)
    else:
      lt = _parse_iso_ts(loc.get("updatedAt"))
      rt = _parse_iso_ts(rem.get("updatedAt"))
      if rt > lt:
        merged[key] = copy.deepcopy(rem)
        if rem != loc:
          updated_local.append(key)
      else:
        merged[key] = copy.deepcopy(loc)

  return (merged, updated_local)


# ---------------------------------------------------------------------------
# 3. Google Drive REST API v3 Client (appDataFolder, zero dependencies)
# ---------------------------------------------------------------------------

def _default_http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
  req = urllib.request.Request(url, data=body, headers=headers or {}, method=method.upper())
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      resp_headers = {k.lower(): v for k, v in resp.headers.items()}
      return (int(resp.status), resp_headers, resp.read())
  except urllib.error.HTTPError as exc:
    raw = b""
    try:
      raw = exc.read()
    except Exception:
      pass
    resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
    return (int(exc.code), resp_headers, raw)
  except urllib.error.URLError as exc:
    raise GDriveApiError(f"Network error contacting Google Drive: {exc.reason}") from exc
  except Exception as exc:
    raise GDriveApiError(f"Google Drive request error: {exc}") from exc


class GoogleDriveClient:
  """Minimal stdlib-only Google OAuth 2.0 + Google Drive v3 appDataFolder client."""

  def __init__(
      self,
      *,
      auth_url: str = GOOGLE_OAUTH_AUTH_URL,
      token_url: str = GOOGLE_OAUTH_TOKEN_URL,
      api_base: str = GOOGLE_DRIVE_API_BASE,
      upload_base: str = GOOGLE_DRIVE_UPLOAD_BASE,
      http_requester: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
  ) -> None:
    self.auth_url = auth_url.rstrip("/")
    self.token_url = token_url.rstrip("/")
    self.api_base = api_base.rstrip("/")
    self.upload_base = upload_base.rstrip("/")
    self._request = http_requester or _default_http_request

  def build_auth_url(
      self,
      *,
      client_id: str,
      redirect_uri: str,
      state: str,
      code_challenge: str,
  ) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": DRIVE_APP_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{self.auth_url}?{urlencode(params)}"

  def _parse_json_error(self, status: int, body: bytes, fallback: str) -> GDriveApiError:
    code = ""
    msg = fallback
    try:
      data = json.loads(body.decode("utf-8", errors="replace"))
      if isinstance(data, dict):
        if isinstance(data.get("error"), dict):
          err = data["error"]
          msg = str(err.get("message") or fallback)
          code = str(err.get("status") or err.get("code") or "")
        elif data.get("error_description") or data.get("error"):
          code = str(data.get("error") or "")
          msg = str(data.get("error_description") or data.get("error") or fallback)
    except Exception:
      pass
    return GDriveApiError(f"{msg} (HTTP {status})" if status else msg, status=status, code=code)

  def exchange_code(
      self,
      *,
      client_id: str,
      client_secret: str,
      code: str,
      redirect_uri: str,
      code_verifier: str,
  ) -> dict[str, Any]:
    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }
    if client_secret:
      form["client_secret"] = client_secret
    status, _, body = self._request(
        "POST",
        self.token_url,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        body=urlencode(form).encode("utf-8"),
        timeout=25.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, body, "Google OAuth token exchange failed")
    return json.loads(body.decode("utf-8"))

  def refresh_access_token(
      self,
      *,
      client_id: str,
      client_secret: str,
      refresh_token: str,
  ) -> dict[str, Any]:
    form: dict[str, str] = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
    }
    if client_secret:
      form["client_secret"] = client_secret
    status, _, body = self._request(
        "POST",
        self.token_url,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        body=urlencode(form).encode("utf-8"),
        timeout=25.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, body, "Google OAuth token refresh failed")
    return json.loads(body.decode("utf-8"))

  def get_user_info(self, access_token: str) -> dict[str, str]:
    url = f"{self.api_base}/about?fields=user(emailAddress,displayName)"
    status, _, body = self._request(
        "GET",
        url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        timeout=15.0,
    )
    if status < 200 or status >= 300:
      return {}
    try:
      data = json.loads(body.decode("utf-8"))
      user = data.get("user") if isinstance(data, dict) else None
      if isinstance(user, dict):
        return {
            "email": str(user.get("emailAddress") or ""),
            "displayName": str(user.get("displayName") or ""),
        }
    except Exception:
      pass
    return {}

  def list_app_files(self, access_token: str, filename: str = CLOUD_SYNC_FILENAME) -> list[dict[str, Any]]:
    safe_name = filename.replace("'", "\\'")
    qs = urlencode({
        "spaces": "appDataFolder",
        "q": f"name='{safe_name}' and trashed=false",
        "orderBy": "modifiedTime desc",
        "pageSize": "10",
        "fields": "files(id,name,modifiedTime,size,version,headRevisionId,md5Checksum)",
    })
    url = f"{self.api_base}/files?{qs}"
    status, _, body = self._request(
        "GET",
        url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        timeout=25.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, body, "Failed to list Google Drive appDataFolder")
    data = json.loads(body.decode("utf-8"))
    files = data.get("files") if isinstance(data, dict) else []
    return [f for f in (files or []) if isinstance(f, dict) and f.get("id")]

  def get_file_metadata(self, access_token: str, file_id: str) -> dict[str, Any]:
    url = f"{self.api_base}/files/{file_id}?fields=id,name,modifiedTime,size,version,headRevisionId,md5Checksum"
    status, _, body = self._request(
        "GET",
        url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        timeout=20.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, body, "Failed to fetch Drive file metadata")
    return json.loads(body.decode("utf-8"))

  def download_file(self, access_token: str, file_id: str) -> bytes:
    url = f"{self.api_base}/files/{file_id}?alt=media"
    status, _, body = self._request(
        "GET",
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=60.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, body, "Failed to download encrypted vault from Google Drive")
    return body

  def create_app_file(
      self,
      access_token: str,
      filename: str,
      data: bytes,
  ) -> dict[str, Any]:
    boundary = f"mnw_{secrets.token_hex(12)}"
    meta_bytes = json.dumps(
        {"name": filename, "parents": ["appDataFolder"]},
        separators=(",", ":"),
    ).encode("utf-8")
    body = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta_bytes + (
        f"\r\n--{boundary}\r\n"
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")

    qs = urlencode({
        "uploadType": "multipart",
        "fields": "id,name,modifiedTime,size,version,headRevisionId,md5Checksum",
    })
    url = f"{self.upload_base}/files?{qs}"
    status, _, resp_body = self._request(
        "POST",
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
            "Accept": "application/json",
        },
        body=body,
        timeout=60.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, resp_body, "Failed to create encrypted sync file on Google Drive")
    return json.loads(resp_body.decode("utf-8"))

  def update_app_file(
      self,
      access_token: str,
      file_id: str,
      data: bytes,
  ) -> dict[str, Any]:
    qs = urlencode({
        "uploadType": "media",
        "fields": "id,name,modifiedTime,size,version,headRevisionId,md5Checksum",
    })
    url = f"{self.upload_base}/files/{file_id}?{qs}"
    status, _, resp_body = self._request(
        "PATCH",
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/octet-stream",
            "Accept": "application/json",
        },
        body=data,
        timeout=60.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_json_error(status, resp_body, "Failed to upload encrypted sync file to Google Drive")
    return json.loads(resp_body.decode("utf-8"))

  def delete_file(self, access_token: str, file_id: str) -> None:
    url = f"{self.api_base}/files/{file_id}"
    status, _, resp_body = self._request(
        "DELETE",
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=20.0,
    )
    if status not in (200, 204, 404):
      raise self._parse_json_error(status, resp_body, "Failed to delete remote sync file on Google Drive")


# ---------------------------------------------------------------------------
# 4. GDriveSyncManager (CAS Loop, Auto-Sync, Debounced Push, Local Backups)
# ---------------------------------------------------------------------------

class GDriveSyncManager:
  """Manages local OAuth credentials, encryption passphrase, CAS sync loop & scheduler."""

  def __init__(
      self,
      *,
      config_path: Path,
      vault_store: Any,
      backup_dir: Path | None = None,
      client: GoogleDriveClient | None = None,
      config_providers: dict[str, Any] | None = None,
      kdf_iterations: int = DEFAULT_KDF_ITERATIONS,
      debounce_sec: float = 8.0,
      android_mode: bool = False,
  ) -> None:
    self.config_path = config_path.resolve()
    self._store = vault_store
    self._backup_dir = (backup_dir or (self.config_path.parent / "backups")).resolve()
    self._client = client or GoogleDriveClient()
    self._config_providers = config_providers or {}
    self._kdf_iterations = int(kdf_iterations)
    self._debounce_sec = max(0.05, float(debounce_sec))
    self._android_mode = bool(android_mode)

    self._lock = threading.RLock()
    self._cfg: dict[str, Any] = self._default_cfg()
    self._load_locked()

    # In-memory OAuth PKCE pending state (never persisted to disk)
    self._pending_oauth: dict[str, Any] | None = None

    # Live sync progress & background scheduler state
    self._syncing = False
    self._sync_progress: dict[str, Any] | None = None
    self._last_error: str | None = None
    self._last_summary: dict[str, Any] | None = None
    self._consecutive_errors = 0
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
        "deviceId": f"mnw_{secrets.token_hex(6)}",
        "clientId": "",
        "clientSecret": "",
        "passphrase": "",
        "accessToken": "",
        "refreshToken": "",
        "tokenExpiresAt": 0.0,
        "userEmail": "",
        "userName": "",
        "fileId": "",
        "remoteVersion": "",
        "remoteHeadRevisionId": "",
        "remoteMd5": "",
        "remoteModifiedTime": "",
        "remoteSize": 0,
        "lastSyncedLocalRev": 0,
        "lastSyncAt": None,
        "autoSyncMinutes": 15,
        "syncOnEdit": True,
        "syncConfigs": False,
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
          base["deviceId"] = f"mnw_{secrets.token_hex(6)}"
        self._cfg = base
    except Exception:
      self._cfg = self._default_cfg()

  def _save_locked(self) -> None:
    self._cfg["updatedAt"] = _now_iso()
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def device_id(self) -> str:
    with self._lock:
      return str(self._cfg.get("deviceId") or "")

  def public_status(self) -> dict[str, Any]:
    """Return UI-safe status with all secrets, tokens & passphrase redacted."""
    with self._lock:
      c = self._cfg
      has_client = bool(str(c.get("clientId") or "").strip())
      has_secret = bool(str(c.get("clientSecret") or "").strip())
      has_pass = bool(str(c.get("passphrase") or ""))
      connected = bool(has_client and str(c.get("refreshToken") or "").strip())
      ready = bool(connected and has_pass)
      return {
          "deviceId": str(c.get("deviceId") or ""),
          "configured": has_client,
          "clientId": str(c.get("clientId") or ""),
          "hasClientSecret": has_secret,
          "hasPassphrase": has_pass,
          "connected": connected,
          "ready": ready,
          "userEmail": str(c.get("userEmail") or ""),
          "userName": str(c.get("userName") or ""),
          "autoSyncMinutes": int(c.get("autoSyncMinutes") or 0),
          "syncOnEdit": bool(c.get("syncOnEdit", True)),
          "syncConfigs": bool(c.get("syncConfigs", False)),
          "fileId": str(c.get("fileId") or ""),
          "remoteModifiedTime": str(c.get("remoteModifiedTime") or ""),
          "remoteSize": int(c.get("remoteSize") or 0),
          "lastSyncAt": c.get("lastSyncAt"),
          "nextAutoSyncAt": self._next_auto_sync_at if ready else None,
          "syncing": bool(self._syncing),
          "syncProgress": copy.deepcopy(self._sync_progress),
          "lastError": self._last_error,
          "lastSummary": copy.deepcopy(self._last_summary),
          "consecutiveErrors": self._consecutive_errors,
          "oauthPending": bool(self._pending_oauth and (time.time() - float(self._pending_oauth.get("createdAt") or 0.0) < 900.0)),
      }

  def configure(
      self,
      *,
      client_id: Any = None,
      client_secret: Any = None,
      passphrase: Any = None,
      auto_sync_minutes: Any = None,
      sync_on_edit: Any = None,
      sync_configs: Any = None,
  ) -> dict[str, Any]:
    with self._lock:
      if client_id is not None:
        cid = str(client_id).strip()
        if not cid:
          raise ValueError("Google OAuth Client ID is required.")
        if cid != self._cfg.get("clientId"):
          # Reset OAuth tokens if switching Client ID
          self._cfg["accessToken"] = ""
          self._cfg["refreshToken"] = ""
          self._cfg["tokenExpiresAt"] = 0.0
          self._cfg["userEmail"] = ""
          self._cfg["userName"] = ""
        self._cfg["clientId"] = cid

      if client_secret is not None:
        cs = str(client_secret).strip()
        if cs:
          self._cfg["clientSecret"] = cs

      if passphrase is not None:
        pw = str(passphrase)
        if pw:
          if len(pw) < 6:
            raise ValueError("Encryption passphrase must be at least 6 characters.")
          self._cfg["passphrase"] = pw
          self._last_error = None

      if auto_sync_minutes is not None:
        mins = max(0, min(1440, int(auto_sync_minutes)))
        self._cfg["autoSyncMinutes"] = mins

      if sync_on_edit is not None:
        self._cfg["syncOnEdit"] = bool(sync_on_edit)

      if sync_configs is not None:
        self._cfg["syncConfigs"] = bool(sync_configs)

      self._save_locked()
      self._schedule_next_auto_locked(failed=False)
      self._auto_wake.set()
      return self.public_status()

  def start_oauth(self, *, redirect_uri: str) -> dict[str, Any]:
    with self._lock:
      cid = str(self._cfg.get("clientId") or "").strip()
      if not cid:
        raise ValueError("Save your Google OAuth Client ID in Step 1 before signing in.")
      state = _b64url_no_pad(secrets.token_bytes(24))
      verifier, challenge = _generate_pkce_pair()
      self._pending_oauth = {
          "state": state,
          "verifier": verifier,
          "redirectUri": redirect_uri,
          "createdAt": time.time(),
      }
      auth_url = self._client.build_auth_url(
          client_id=cid,
          redirect_uri=redirect_uri,
          state=state,
          code_challenge=challenge,
      )
      return {
          "authUrl": auth_url,
          "state": state,
          "redirectUri": redirect_uri,
          "gdrive": self.public_status(),
      }

  def complete_oauth_callback(
      self,
      *,
      code: str,
      state: str = "",
      redirect_uri: str = "",
      manual_exchange: bool = False,
  ) -> dict[str, Any]:
    """Exchange Google OAuth authorization code + PKCE verifier for tokens."""
    code_clean = str(code or "").strip()
    # Allow pasting either a raw authorization code or the full callback URL
    if code_clean.startswith(("http://", "https://")):
      parsed_u = urlparse(code_clean)
      q = parse_qs(parsed_u.query)
      code_clean = (q.get("code") or [""])[0].strip()
      if not state and q.get("state"):
        state = (q.get("state") or [""])[0].strip()
    if not code_clean:
      raise ValueError("Missing Google authorization code.")

    with self._lock:
      cid = str(self._cfg.get("clientId") or "").strip()
      csec = str(self._cfg.get("clientSecret") or "").strip()
      pend = self._pending_oauth
      if not cid:
        raise ValueError("Google OAuth Client ID is not configured.")
      if not pend:
        raise ValueError("No active Google Sign-In session. Click 'Sign in with Google' first.")
      if time.time() - float(pend.get("createdAt") or 0.0) > 900.0:
        self._pending_oauth = None
        raise ValueError("Google Sign-In session expired. Please click 'Sign in with Google' again.")
      if not manual_exchange:
        if not state or not hmac.compare_digest(str(state), str(pend.get("state") or "")):
          raise ValueError("OAuth state mismatch. Please retry signing in from MyNetWorth.")
      verifier = str(pend.get("verifier") or "")
      eff_redirect = str(redirect_uri or pend.get("redirectUri") or "")

    tok = self._client.exchange_code(
        client_id=cid,
        client_secret=csec,
        code=code_clean,
        redirect_uri=eff_redirect,
        code_verifier=verifier,
    )
    access_token = str(tok.get("access_token") or "").strip()
    refresh_token = str(tok.get("refresh_token") or "").strip()
    expires_in = float(tok.get("expires_in") or 3500)
    if not access_token:
      raise GDriveApiError("Google OAuth response did not include an access_token.")

    user_info = self._client.get_user_info(access_token)

    with self._lock:
      self._pending_oauth = None
      self._cfg["accessToken"] = access_token
      if refresh_token:
        self._cfg["refreshToken"] = refresh_token
      self._cfg["tokenExpiresAt"] = time.time() + max(60.0, expires_in - 60.0)
      if user_info.get("email"):
        self._cfg["userEmail"] = user_info["email"]
      if user_info.get("displayName"):
        self._cfg["userName"] = user_info["displayName"]
      self._last_error = None
      self._consecutive_errors = 0
      self._save_locked()
      self._schedule_next_auto_locked(failed=False)
      self._auto_wake.set()
      return self.public_status()

  def _ensure_access_token(self, *, force_refresh: bool = False) -> str:
    with self._lock:
      cid = str(self._cfg.get("clientId") or "").strip()
      csec = str(self._cfg.get("clientSecret") or "").strip()
      at = str(self._cfg.get("accessToken") or "").strip()
      rt = str(self._cfg.get("refreshToken") or "").strip()
      exp = float(self._cfg.get("tokenExpiresAt") or 0.0)
    if not cid or not rt:
      raise ValueError("Google Drive is not connected. Sign in with Google first.")
    if not force_refresh and at and time.time() < exp - 30.0:
      return at

    tok = self._client.refresh_access_token(
        client_id=cid,
        client_secret=csec,
        refresh_token=rt,
    )
    new_at = str(tok.get("access_token") or "").strip()
    if not new_at:
      raise GDriveApiError("Google OAuth refresh did not return an access_token.")
    expires_in = float(tok.get("expires_in") or 3500)
    with self._lock:
      self._cfg["accessToken"] = new_at
      if tok.get("refresh_token"):
        self._cfg["refreshToken"] = str(tok["refresh_token"]).strip()
      self._cfg["tokenExpiresAt"] = time.time() + max(60.0, expires_in - 60.0)
      self._save_locked()
    return new_at

  def _set_progress(self, phase: str, message: str, percent: int) -> None:
    with self._lock:
      self._sync_progress = {
          "phase": phase,
          "message": message,
          "percent": max(0, min(100, int(percent))),
          "updatedAt": _now_iso(),
      }

  def _write_pre_merge_backup(self, vault_snap: dict[str, Any]) -> None:
    """Save a rolling local pre-merge snapshot (max 5 files, 0600) before overwriting local vault."""
    try:
      if _is_vault_effectively_empty(vault_snap):
        return
      self._backup_dir.mkdir(parents=True, exist_ok=True)
      stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
      dst = self._backup_dir / f"pre_cloud_sync_{stamp}.json"
      write_json_atomic(dst, vault_snap, indent=None, sort_keys=False, mode=0o600, fsync=False)
      existing = sorted(
          self._backup_dir.glob("pre_cloud_sync_*.json"),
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

  def sync_now(self, *, force: bool = False) -> tuple[dict[str, Any], int]:
    """Execute atomic Pull -> Decrypt -> Merge -> Encrypt -> CAS Upload cycle."""
    with self._lock:
      if self._syncing:
        raise ValueError("Cloud sync is already in progress.")
      passphrase = str(self._cfg.get("passphrase") or "")
      if not passphrase:
        raise ValueError("Set your Encryption Passphrase in Step 1 before syncing.")
      if not str(self._cfg.get("refreshToken") or "").strip():
        raise ValueError("Sign in with Google Drive in Step 2 before syncing.")
      device_id = str(self._cfg.get("deviceId") or "")
      sync_configs = bool(self._cfg.get("syncConfigs", False))
      prev_remote_md5 = str(self._cfg.get("remoteMd5") or "")
      prev_remote_ver = str(self._cfg.get("remoteHeadRevisionId") or self._cfg.get("remoteVersion") or "")
      prev_local_rev = int(self._cfg.get("lastSyncedLocalRev") or 0)
      self._syncing = True
      self._last_error = None
      self._sync_progress = {
          "phase": "auth",
          "message": "Connecting to Google Drive…",
          "percent": 10,
          "updatedAt": _now_iso(),
      }

    try:
      access_token = self._ensure_access_token()
      max_attempts = 3
      final_summary: dict[str, Any] = {}
      final_rev = int(self._store.rev())

      for attempt in range(1, max_attempts + 1):
        self._set_progress("check", "Checking encrypted cloud vault on Google Drive…", 20)
        try:
          files = self._client.list_app_files(access_token, CLOUD_SYNC_FILENAME)
        except GDriveApiError as exc:
          if exc.status == 401:
            access_token = self._ensure_access_token(force_refresh=True)
            files = self._client.list_app_files(access_token, CLOUD_SYNC_FILENAME)
          else:
            raise

        primary_file = files[0] if files else None
        extra_dup_files = files[1:] if len(files) > 1 else []
        local_rev_before, local_vault = self._store.snapshot()
        ensure_sync_meta(local_vault, device_id=device_id)

        remote_etag = ""
        if primary_file:
          remote_etag = str(
              primary_file.get("headRevisionId")
              or primary_file.get("version")
              or primary_file.get("md5Checksum")
              or ""
          )

        # Fast path: neither remote nor local changed since last successful sync
        if (
            not force
            and attempt == 1
            and primary_file is not None
            and not extra_dup_files
            and prev_local_rev > 0
            and local_rev_before == prev_local_rev
            and (
                (remote_etag and prev_remote_ver and remote_etag == prev_remote_ver)
                or (
                    primary_file.get("md5Checksum")
                    and prev_remote_md5
                    and str(primary_file.get("md5Checksum")) == prev_remote_md5
                )
            )
        ):
          final_summary = {
              "mode": "up_to_date",
              "action": "up_to_date",
              "accountsCount": len(local_vault.get("accounts") or {}),
              "positionsCount": len(local_vault.get("positions") or []),
              "transactionsCount": len(local_vault.get("transactions") or []),
              "fixedAssetsCount": len(local_vault.get("fixedAssets") or []),
              "localChanged": False,
              "remoteChanged": False,
              "uploaded": False,
              "attempts": attempt,
          }
          final_rev = local_rev_before
          with self._lock:
            self._cfg["fileId"] = str(primary_file.get("id") or "")
            self._cfg["remoteModifiedTime"] = str(primary_file.get("modifiedTime") or "")
            self._cfg["remoteSize"] = int(primary_file.get("size") or 0)
            self._cfg["lastSyncAt"] = _now_iso()
            self._save_locked()
          break

        remote_bundle: dict[str, Any] | None = None
        remote_vault: dict[str, Any] | None = None
        remote_cfgs: dict[str, Any] = {}

        if primary_file is not None:
          self._set_progress("download", "Downloading & decrypting cloud vault…", 40)
          cipher_bytes = self._client.download_file(access_token, str(primary_file["id"]))
          remote_bundle = decrypt_sync_payload(cipher_bytes, passphrase)
          remote_vault = remote_bundle.get("vault") if isinstance(remote_bundle.get("vault"), dict) else remote_bundle
          if isinstance(remote_bundle.get("configs"), dict):
            remote_cfgs = remote_bundle["configs"]

          # If duplicate files ever occurred from concurrent first-time creations, merge them all
          for dup_f in extra_dup_files:
            try:
              dup_bytes = self._client.download_file(access_token, str(dup_f["id"]))
              dup_bundle = decrypt_sync_payload(dup_bytes, passphrase)
              dup_vault = dup_bundle.get("vault") if isinstance(dup_bundle.get("vault"), dict) else dup_bundle
              if isinstance(remote_vault, dict) and isinstance(dup_vault, dict):
                remote_vault, _ = merge_vaults_for_sync(remote_vault, dup_vault, device_id=device_id)
              if isinstance(dup_bundle.get("configs"), dict):
                remote_cfgs, _ = merge_provider_configs(remote_cfgs, dup_bundle["configs"])
            except Exception:
              pass

        self._set_progress("merge", "Merging multi-device changes conflict-free…", 60)
        if remote_vault is not None:
          merged_vault, merge_summary = merge_vaults_for_sync(
              local_vault, remote_vault, device_id=device_id
          )
        else:
          merged_vault = copy.deepcopy(local_vault)
          ensure_sync_meta(merged_vault, device_id=device_id)
          deduplicate_cross_provider_accounts(merged_vault)
          repair_snaptrade_vault_anomalies(merged_vault)
          merge_summary = {
              "mode": "initial_upload",
              "accountsCount": len(merged_vault.get("accounts") or {}),
              "positionsCount": len(merged_vault.get("positions") or []),
              "transactionsCount": len(merged_vault.get("transactions") or []),
              "fixedAssetsCount": len(merged_vault.get("fixedAssets") or []),
              "overridesMerged": 0,
              "localChanged": False,
              "remoteChanged": True,
          }

        # Optional encrypted API config sync
        merged_cfgs: dict[str, Any] = {}
        updated_cfg_keys: list[str] = []
        configs_remote_changed = False
        if sync_configs:
          local_cfgs = self._collect_local_provider_configs()
          merged_cfgs, updated_cfg_keys = merge_provider_configs(local_cfgs, remote_cfgs)
          configs_remote_changed = merged_cfgs != remote_cfgs

        # If local vault changed concurrently while downloading, restart loop so zero local edits are lost!
        if self._store.rev() != local_rev_before and attempt < max_attempts:
          continue

        # Commit merged vault locally if remote brought new data
        final_rev = local_rev_before
        if merge_summary.get("localChanged"):
          self._write_pre_merge_backup(local_vault)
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

        if updated_cfg_keys:
          self._apply_merged_provider_configs(merged_cfgs, updated_cfg_keys)

        need_upload = (
            primary_file is None
            or bool(merge_summary.get("remoteChanged"))
            or configs_remote_changed
            or bool(extra_dup_files)
        )

        uploaded_meta: dict[str, Any] | None = primary_file
        if need_upload:
          # Compare-And-Swap (CAS) check right before upload: ensure no other device uploaded mid-merge
          if primary_file is not None:
            latest_meta = self._client.get_file_metadata(access_token, str(primary_file["id"]))
            latest_etag = str(
                latest_meta.get("headRevisionId")
                or latest_meta.get("version")
                or latest_meta.get("md5Checksum")
                or ""
            )
            if remote_etag and latest_etag and latest_etag != remote_etag:
              if attempt < max_attempts:
                self._set_progress("retry", "Concurrent update detected on another device — re-merging…", 50)
                continue
              raise GDriveApiError("Concurrent update conflict on Google Drive; please retry sync.")

          self._set_progress("upload", "Encrypting & uploading to Google Drive…", 82)
          out_bundle: dict[str, Any] = {
              "format": CLOUD_BUNDLE_FORMAT,
              "deviceId": device_id,
              "syncedAt": _now_iso(),
              "vault": merged_vault,
          }
          if sync_configs and merged_cfgs:
            out_bundle["configs"] = merged_cfgs
          encrypted_bytes = encrypt_sync_payload(
              out_bundle, passphrase, kdf_iterations=self._kdf_iterations
          )
          if primary_file is None:
            uploaded_meta = self._client.create_app_file(
                access_token, CLOUD_SYNC_FILENAME, encrypted_bytes
            )
          else:
            uploaded_meta = self._client.update_app_file(
                access_token, str(primary_file["id"]), encrypted_bytes
            )
          # Clean up any duplicate files after merging their data into primary
          for dup_f in extra_dup_files:
            try:
              self._client.delete_file(access_token, str(dup_f["id"]))
            except Exception:
              pass

        action = (
            "initial_upload"
            if primary_file is None
            else (
                "merged_both"
                if (merge_summary.get("localChanged") and need_upload)
                else ("pulled" if merge_summary.get("localChanged") else ("pushed" if need_upload else "up_to_date"))
            )
        )
        final_summary = dict(merge_summary)
        final_summary.update({
            "action": action,
            "uploaded": bool(need_upload),
            "configsUpdated": updated_cfg_keys,
            "attempts": attempt,
        })

        with self._lock:
          if uploaded_meta:
            self._cfg["fileId"] = str(uploaded_meta.get("id") or self._cfg.get("fileId") or "")
            self._cfg["remoteVersion"] = str(uploaded_meta.get("version") or "")
            self._cfg["remoteHeadRevisionId"] = str(
                uploaded_meta.get("headRevisionId") or uploaded_meta.get("version") or ""
            )
            self._cfg["remoteMd5"] = str(uploaded_meta.get("md5Checksum") or "")
            self._cfg["remoteModifiedTime"] = str(uploaded_meta.get("modifiedTime") or _now_iso())
            self._cfg["remoteSize"] = int(uploaded_meta.get("size") or 0)
          self._cfg["lastSyncedLocalRev"] = int(final_rev)
          self._cfg["lastSyncAt"] = _now_iso()
          self._last_summary = copy.deepcopy(final_summary)
          self._last_error = None
          self._consecutive_errors = 0
          self._save_locked()
          self._schedule_next_auto_locked(failed=False)
        break

      self._set_progress("done", "Cloud sync complete.", 100)
      return (final_summary, final_rev)
    except Exception as exc:
      with self._lock:
        self._consecutive_errors += 1
        self._last_error = str(exc) or exc.__class__.__name__
        self._schedule_next_auto_locked(failed=True)
      raise
    finally:
      with self._lock:
        self._syncing = False

  def start_sync_async(self, *, force: bool = False) -> tuple[bool, dict[str, Any]]:
    with self._lock:
      if self._syncing:
        return (False, self.public_status())
      if not str(self._cfg.get("passphrase") or ""):
        raise ValueError("Set your Encryption Passphrase in Step 1 before syncing.")
      if not str(self._cfg.get("refreshToken") or "").strip():
        raise ValueError("Sign in with Google Drive in Step 2 before syncing.")

    def _runner() -> None:
      try:
        self.sync_now(force=force)
      except Exception:
        pass

    t = threading.Thread(target=_runner, name="mynetworth-gdrive-sync", daemon=True)
    t.start()
    time.sleep(0.02)
    return (True, self.public_status())

  def notify_local_change(self) -> None:
    """Schedule a debounced background sync after local edits if enabled and ready."""
    if self._suppress_local_notify:
      return
    with self._lock:
      c = self._cfg
      ready = bool(
          str(c.get("clientId") or "").strip()
          and str(c.get("refreshToken") or "").strip()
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
            self.start_sync_async(force=False)
        except Exception:
          pass

      timer = threading.Timer(self._debounce_sec, _fire)
      timer.daemon = True
      timer.name = "mynetworth-gdrive-debounce"
      self._debounce_timer = timer
      timer.start()

  def disconnect(self, *, delete_remote: bool = False) -> dict[str, Any]:
    if delete_remote:
      try:
        with self._lock:
          fid = str(self._cfg.get("fileId") or "").strip()
        if fid:
          tok = self._ensure_access_token()
          self._client.delete_file(tok, fid)
      except Exception:
        pass

    with self._lock:
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()
        self._debounce_timer = None
      self._pending_oauth = None
      self._last_error = None
      self._last_summary = None
      self._sync_progress = None
      self._consecutive_errors = 0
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
    """Return full local Google Drive sync config (0600) for full-device backup export."""
    with self._lock:
      if not (self._cfg.get("clientId") or self._cfg.get("refreshToken")):
        return None
      return copy.deepcopy(self._cfg)

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid gdriveConfig object.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      # Preserve this device's unique deviceId
      if self._cfg.get("deviceId"):
        base["deviceId"] = self._cfg["deviceId"]
      self._cfg = base
      self._pending_oauth = None
      self._last_error = None
      self._save_locked()
      self._schedule_next_auto_locked(failed=False)
      self._auto_wake.set()
      return self.public_status()

  def _schedule_next_auto_locked(self, *, failed: bool = False) -> None:
    c = self._cfg
    mins = int(c.get("autoSyncMinutes") or 0)
    ready = bool(
        str(c.get("clientId") or "").strip()
        and str(c.get("refreshToken") or "").strip()
        and str(c.get("passphrase") or "")
    )
    if not ready or mins <= 0:
      self._next_auto_ts = None
      self._next_auto_sync_at = None
      return
    now = time.time()
    if failed:
      delay = min(float(mins * 60), max(30.0, 30.0 * (2 ** min(4, max(0, self._consecutive_errors - 1)))))
    else:
      delay = float(mins * 60)
    self._next_auto_ts = now + delay
    self._next_auto_sync_at = dt.datetime.fromtimestamp(
        self._next_auto_ts, dt.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

  def start_auto_sync(self, *, initial_pull: bool = True) -> None:
    with self._lock:
      if self._auto_thread and self._auto_thread.is_alive():
        return
      self._auto_stop.clear()
      self._auto_wake.clear()
      self._schedule_next_auto_locked(failed=False)
      ready = bool(
          str(self._cfg.get("clientId") or "").strip()
          and str(self._cfg.get("refreshToken") or "").strip()
          and str(self._cfg.get("passphrase") or "")
      )
      if initial_pull and ready:
        # Quick startup pull/merge so freshly opened Desktop/Android picks up changes from the other device
        self._next_auto_ts = time.time() + 3.0
        self._next_auto_sync_at = dt.datetime.fromtimestamp(
            self._next_auto_ts, dt.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
      t = threading.Thread(
          target=self._auto_sync_loop,
          name="mynetworth-gdrive-autosync",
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

  def _auto_sync_loop(self) -> None:
    while not self._auto_stop.is_set():
      with self._lock:
        nxt = self._next_auto_ts
        mins = int(self._cfg.get("autoSyncMinutes") or 0)
        ready = bool(
            str(self._cfg.get("clientId") or "").strip()
            and str(self._cfg.get("refreshToken") or "").strip()
            and str(self._cfg.get("passphrase") or "")
        )
      if not ready or mins <= 0 or nxt is None:
        self._auto_wake.wait(timeout=10.0)
        self._auto_wake.clear()
        continue
      now = time.time()
      if now >= nxt:
        try:
          self.sync_now(force=False)
        except Exception:
          pass
        continue
      self._auto_wake.wait(timeout=max(0.5, min(10.0, nxt - now)))
      self._auto_wake.clear()
