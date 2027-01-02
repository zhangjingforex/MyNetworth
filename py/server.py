"""Local loopback HTTP server for MyNetWorth with atomic vault sync & auto-watcher.

Serves standalone networth_dashboard.html over http://127.0.0.1:8780, hydrates
local vault state, parses uploaded Fidelity CSV/PDF files (via pdftotext), and
runs the background folder auto-ingest watcher.
"""

from __future__ import annotations

import argparse
import base64
from collections import deque
import datetime as dt
import gzip
import html as html_lib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, unquote, urlparse
import webbrowser

from py.ai_client import AIApiError, AIConfigManager
from py.app_updater import AndroidAppUpdateManager, DEFAULT_GITHUB_REPO, GitHubReleaseUpdaterClient
from py.builder import build_html
from py.fed_benchmarks import FedBenchmarkManager
from py.fidelity_parser import (
    deduplicate_cross_provider_accounts,
    merge_parsed_into_vault,
    parse_fidelity_file,
)
from py.fixed_assets import (
    decode_vin_nhtsa,
    estimate_car_value,
    estimate_house_value,
    list_vehicle_models_nhtsa,
    normalize_fixed_asset,
    sync_fixed_assets_into_vault,
)
from py.gdrive_sync import (
    GDriveApiError,
    GDriveCryptoError,
    GDriveSyncManager,
    GoogleDriveClient,
    record_account_clear_or_delete,
    record_account_meta_edit,
    record_ai_report_deletion,
    record_fixed_asset_deletion,
    record_fixed_asset_upsert,
    record_settings_mutation,
)
from py.io_utils import write_bytes_atomic, write_json_atomic
from py.market_quotes import (
    enrich_positions_with_quotes,
    fetch_extended_market_quotes,
    fetch_market_quotes,
    is_us_extended_hours_window,
    is_us_regular_market_open,
    is_us_weekend_or_holiday_closed,
    next_us_extended_hours_ts,
    reconcile_stale_position_prices,
)
from py.plaid_client import PlaidApiError, PlaidManager
from py.snaptrade_client import (
    DEFAULT_SNAPTRADE_BASE_URL,
    SnapTradeApiError,
    SnapTradeManager,
    repair_snaptrade_vault_anomalies,
)
from py.state_schema import empty_vault, sanitize_spending_category_settings
from py.trading_analysis import build_ai_trading_prompt, compute_trading_analysis_metrics
from py.watcher import FidelityFolderWatcher
from py.github_sync import GitHubContentsClient, GitHubSyncError, GitHubSyncManager
from py.wifi_sync import WifiSyncError, WifiSyncManager, generate_pairing_passphrase

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HTML = PROJECT_DIR / "networth_dashboard.html"
DEFAULT_VAULT = PROJECT_DIR / "vault.json"
DEFAULT_SNAPTRADE_CFG = PROJECT_DIR / "snaptrade_config.json"
DEFAULT_PLAID_CFG = PROJECT_DIR / "plaid_config.json"
DEFAULT_AI_CFG = PROJECT_DIR / "ai_config.json"
DEFAULT_GDRIVE_CFG = PROJECT_DIR / "gdrive_sync_config.json"
DEFAULT_WIFI_CFG = PROJECT_DIR / "wifi_sync_config.json"
DEFAULT_GITHUB_CFG = PROJECT_DIR / "github_sync_config.json"
DEFAULT_FED_CACHE = PROJECT_DIR / "fed_benchmarks.json"
DEFAULT_IMPORTS = PROJECT_DIR / "imports"
DEFAULT_ARCHIVE = PROJECT_DIR / "statements_archive"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8780
MAX_BODY_BYTES = 50 * 1024 * 1024  # 50 MiB
STATE_MARKER = b"<!--__SERVER_STATE__-->"

_STMT_ID_RE = re.compile(r"^[a-f0-9]{8,24}$")
_LOCAL_ORIGIN_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?$", re.IGNORECASE)


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _escape_inline_json_bytes(raw: bytes) -> bytes:
  return (
      raw.replace(b"</", b"<\\/")
      .replace("\u2028".encode("utf-8"), b"\\u2028")
      .replace("\u2029".encode("utf-8"), b"\\u2029")
  )


def _safe_inline_json(obj: object) -> bytes:
  raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
  return _escape_inline_json_bytes(raw)


class VaultStore:
  """Thread-safe, crash-safe JSON vault store with monotonic revision counter."""

  def __init__(self, path: Path) -> None:
    self.path = path.resolve()
    self._lock = threading.Lock()
    self._vault: dict[str, object] = empty_vault()
    self._cached_vault_json: bytes = b""
    self._rev = 1
    self._on_change_callbacks: list[object] = []
    self._load_locked()

  def add_on_change(self, callback: object) -> None:
    if callable(callback):
      with self._lock:
        self._on_change_callbacks.append(callback)

  def _notify_change_listeners(self) -> None:
    with self._lock:
      cbs = list(self._on_change_callbacks)
    for cb in cbs:
      try:
        cb()  # type: ignore[operator]
      except Exception:
        pass

  def _refresh_cache_locked(self) -> None:
    self._cached_vault_json = json.dumps(
        self._vault, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")

  def _load_locked(self) -> None:
    if not self.path.is_file():
      self._vault = empty_vault()
      self._refresh_cache_locked()
      return
    try:
      raw = json.loads(self.path.read_text(encoding="utf-8"))
      if isinstance(raw, dict) and "accounts" in raw:
        base = empty_vault()
        base.update(raw)
        if isinstance(raw.get("settings"), dict):
          merged_settings = dict(empty_vault()["settings"])
          merged_settings.update(raw["settings"])
          base["settings"] = merged_settings
        self._vault = base
        rep = repair_snaptrade_vault_anomalies(self._vault)
        rec = reconcile_stale_position_prices(
            self._vault.get("accounts") or {},
            self._vault.get("positions") or [],
            self._vault.get("balanceHistory") or [],
            orders=self._vault.get("orders") or [],
            transactions=self._vault.get("transactions") or [],
            price_snapshots=self._vault.setdefault("priceSnapshots", {}),
        )
        if any(rep.values()) or rec["positionsAdjusted"] or rec["accountsAdjusted"]:
          self._save_locked(notify_change=False)
          return
    except Exception:
      self._vault = empty_vault()
    self._refresh_cache_locked()

  def _save_locked(self, *, notify_change: bool = True) -> None:
    self._vault["updatedAt"] = _now_iso()
    self._refresh_cache_locked()
    txs = self._vault.get("transactions")
    if isinstance(txs, list) and len(txs) > 1000:
      # Compact single-line JSON for multi-thousand-row vaults (fast writes & ~35% smaller)
      write_bytes_atomic(self.path, self._cached_vault_json + b"\n", mode=0o600, fsync=True)
    else:
      write_json_atomic(self.path, self._vault, mode=0o600, fsync=True)
    self._rev += 1
    if notify_change and self._on_change_callbacks:
      cbs = list(self._on_change_callbacks)
      threading.Thread(
          target=lambda: [cb() for cb in cbs],  # type: ignore[operator]
          name="vault-change-notify",
          daemon=True,
      ).start()

  def apply_cloud_merged_vault(self, merged_vault: dict[str, object]) -> int:
    """Atomically apply a cloud-merged vault without re-triggering cloud push debounce."""
    with self._lock:
      base = empty_vault()
      for k in (
          "isDemo",
          "accounts",
          "positions",
          "positionSnapshots",
          "priceSnapshots",
          "transactions",
          "orders",
          "balanceHistory",
          "statements",
          "fixedAssets",
          "aiTradingReports",
          "imports",
          "_syncMeta",
      ):
        if k in merged_vault:
          base[k] = merged_vault[k]
      if isinstance(merged_vault.get("settings"), dict):
        s = dict(base["settings"])
        s.update(merged_vault["settings"])
        sanitize_spending_category_settings(s)
        base["settings"] = s
      self._vault = base
      self._save_locked(notify_change=False)
      return self._rev

  def snapshot(self) -> tuple[int, dict[str, object]]:
    with self._lock:
      return (self._rev, json.loads(self._cached_vault_json.decode("utf-8")))

  def snapshot_json_bytes(self) -> tuple[int, bytes]:
    with self._lock:
      return (self._rev, self._cached_vault_json)

  def rev(self) -> int:
    with self._lock:
      return self._rev

  def ingest_parsed(self, parsed: dict[str, object]) -> tuple[dict[str, object], int]:
    with self._lock:
      summary = merge_parsed_into_vault(self._vault, parsed)
      if parsed.get("kind") == "snaptrade_api":
        # Propagate fresh live quotes already fetched during this SnapTrade sync onto
        # preserved intraday Fidelity Positions CSV holdings of the same ticker so all
        # brokerages stay marked to the exact same live price timestamp!
        if summary.get("preservedCsvAccounts"):
          _sync_ext_keys = (
              "extPrice", "extBasePrice", "extChange", "extChangePct",
              "extGain", "extSession", "extTime", "extDate", "extNextTradeDate", "extSource", "extProxy",
          )
          live_by_sym: dict[str, dict[str, object]] = {}
          for p_in in parsed.get("positions") or []:
            if not isinstance(p_in, dict) or p_in.get("isCoreCash"):
              continue
            s_in = str(p_in.get("symbol") or "").strip().upper()
            if s_in and float(p_in.get("marketQuotePrice") or 0.0) > 0.0 and p_in.get("quoteTradeDate"):
              live_by_sym[s_in] = p_in
          if live_by_sym:
            preserved_set = set(summary["preservedCsvAccounts"])
            for p_cur in self._vault.get("positions") or []:
              if not isinstance(p_cur, dict) or p_cur.get("isCoreCash"):
                continue
              if p_cur.get("accountId") not in preserved_set or p_cur.get("dayGainSource") != "broker":
                continue
              s_cur = str(p_cur.get("symbol") or "").strip().upper()
              q_ref = live_by_sym.get(s_cur)
              if not q_ref:
                continue
              q_dt = str(q_ref.get("quoteTradeDate") or "")[:10]
              p_dt = str(p_cur.get("asOf") or "")[:10]
              if q_dt and p_dt and q_dt == p_dt:
                p_cur["marketQuotePrice"] = q_ref["marketQuotePrice"]
                p_cur["quoteTradeDate"] = q_dt
                if q_ref.get("prevClose") and not p_cur.get("prevClose"):
                  p_cur["prevClose"] = q_ref["prevClose"]
              if q_ref.get("extSession") and q_ref.get("extPrice"):
                qty_c = float(p_cur.get("quantity") or 0.0)
                epx = float(q_ref.get("extPrice") or 0.0)
                ebase = float(q_ref.get("extBasePrice") or q_ref.get("marketQuotePrice") or p_cur.get("lastPrice") or 0.0)
                for ek in _sync_ext_keys:
                  if ek in q_ref:
                    p_cur[ek] = q_ref[ek]
                  else:
                    p_cur.pop(ek, None)
                if ebase > 0.0 and qty_c > 1e-8:
                  p_cur["extGain"] = round(qty_c * (epx - ebase), 2)
        repair_snaptrade_vault_anomalies(self._vault)
        reconcile_stale_position_prices(
            self._vault.get("accounts") or {},
            self._vault.get("positions") or [],
            self._vault.get("balanceHistory") or [],
            orders=self._vault.get("orders") or [],
            transactions=self._vault.get("transactions") or [],
            price_snapshots=self._vault.setdefault("priceSnapshots", {}),
        )
      elif parsed.get("kind") in ("plaid_api", "positions_csv"):
        merged_dups = deduplicate_cross_provider_accounts(self._vault)
        if merged_dups:
          summary["duplicateAccountsMerged"] = merged_dups
      self._save_locked()
      return (summary, self._rev)

  def replace_or_update(self, payload: dict[str, object]) -> int:
    with self._lock:
      if payload.get("replaceFull") and isinstance(payload.get("vault"), dict):
        base = empty_vault()
        incoming = payload["vault"]
        for k in ("isDemo", "accounts", "positions", "positionSnapshots", "priceSnapshots", "transactions", "orders", "balanceHistory", "statements", "fixedAssets", "aiTradingReports", "imports", "_syncMeta"):
          if k in incoming:
            base[k] = incoming[k]
        if isinstance(incoming.get("settings"), dict):
          s = dict(base["settings"])
          s.update(incoming["settings"])
          sanitize_spending_category_settings(s)
          base["settings"] = s
        self._vault = base
        deduplicate_cross_provider_accounts(self._vault)
        if base.get("fixedAssets"):
          sync_fixed_assets_into_vault(self._vault)
      else:
        if isinstance(payload.get("settings"), dict):
          old_s = dict(self._vault.get("settings") or {})
          cur_s = dict(old_s)
          prev_inc_fa = bool(cur_s.get("includeFixedAssetsInNetWorth", True))
          cur_s.update(payload["settings"])
          sanitize_spending_category_settings(cur_s)
          record_settings_mutation(self._vault, old_s, cur_s)
          self._vault["settings"] = cur_s
          if bool(cur_s.get("includeFixedAssetsInNetWorth", True)) != prev_inc_fa:
            sync_fixed_assets_into_vault(self._vault)
        if isinstance(payload.get("accounts"), dict):
          cur_a = dict(self._vault.get("accounts") or {})
          for aid, patch in payload["accounts"].items():
            if isinstance(patch, dict) and aid in cur_a and isinstance(cur_a[aid], dict):
              changed_meta = False
              for allowed in ("name", "type", "taxBucket"):
                if allowed in patch and cur_a[aid].get(allowed) != patch[allowed]:
                  cur_a[aid][allowed] = patch[allowed]
                  changed_meta = True
              if changed_meta:
                record_account_meta_edit(self._vault, str(aid))
          self._vault["accounts"] = cur_a
        if isinstance(payload.get("balanceHistory"), list):
          self._vault["balanceHistory"] = payload["balanceHistory"]
        if isinstance(payload.get("statements"), list):
          self._vault["statements"] = payload["statements"]
        if isinstance(payload.get("fixedAssets"), list):
          now_fa = _now_iso()
          fa_list = []
          for a in payload["fixedAssets"]:
            if isinstance(a, dict):
              norm = normalize_fixed_asset(a)
              if not norm.get("updatedAt"):
                norm["updatedAt"] = now_fa
              record_fixed_asset_upsert(self._vault, str(norm.get("id") or ""))
              fa_list.append(norm)
          self._vault["fixedAssets"] = fa_list
          sync_fixed_assets_into_vault(self._vault)
      self._save_locked()
      return self._rev

  def upsert_fixed_asset(self, raw_asset: dict[str, object]) -> tuple[dict[str, object], int]:
    with self._lock:
      asset = normalize_fixed_asset(raw_asset)
      asset["updatedAt"] = _now_iso()
      assets = self._vault.setdefault("fixedAssets", [])
      if not isinstance(assets, list):
        assets = []
        self._vault["fixedAssets"] = assets
      replaced = False
      for i, existing in enumerate(assets):
        if isinstance(existing, dict) and existing.get("id") == asset["id"]:
          assets[i] = asset
          replaced = True
          break
      if not replaced:
        assets.append(asset)
      record_fixed_asset_upsert(self._vault, str(asset.get("id") or ""))
      sync_fixed_assets_into_vault(self._vault)
      self._save_locked()
      return (asset, self._rev)

  def delete_fixed_asset(self, asset_id: str) -> tuple[bool, int]:
    with self._lock:
      assets = self._vault.get("fixedAssets")
      if not isinstance(assets, list):
        return (False, self._rev)
      before = len(assets)
      self._vault["fixedAssets"] = [a for a in assets if not (isinstance(a, dict) and a.get("id") == asset_id)]
      removed = len(self._vault["fixedAssets"]) < before
      if removed:
        record_fixed_asset_deletion(self._vault, asset_id)
        sync_fixed_assets_into_vault(self._vault)
        self._save_locked()
      return (removed, self._rev)

  def save_ai_trading_report(self, report: dict[str, object]) -> int:
    with self._lock:
      reports = self._vault.get("aiTradingReports")
      if not isinstance(reports, list):
        reports = []
      rid = str(report.get("id") or "")
      filtered = [r for r in reports if isinstance(r, dict) and str(r.get("id") or "") != rid]
      filtered.insert(0, report)
      self._vault["aiTradingReports"] = filtered[:12]
      self._save_locked()
      return self._rev

  def delete_ai_trading_report(self, report_id: str) -> tuple[bool, int]:
    rid = str(report_id or "").strip()
    if not rid:
      return (False, self.rev())
    with self._lock:
      reports = self._vault.get("aiTradingReports")
      if not isinstance(reports, list):
        return (False, self._rev)
      before = len(reports)
      self._vault["aiTradingReports"] = [
          r for r in reports if not (isinstance(r, dict) and str(r.get("id") or "") == rid)
      ]
      removed = len(self._vault["aiTradingReports"]) < before
      if removed:
        record_ai_report_deletion(self._vault, rid)
        self._save_locked()
      return (removed, self._rev)

  def save_ai_trading_report_translation(
      self,
      report_id: str,
      target_lang: str,
      translated_md: str,
  ) -> tuple[dict[str, object] | None, int]:
    rid = str(report_id or "").strip()
    tgt = "zh" if str(target_lang or "zh").strip().lower().startswith("zh") else "en"
    if not rid or not translated_md:
      return (None, self.rev())
    with self._lock:
      reports = self._vault.get("aiTradingReports")
      if not isinstance(reports, list):
        return (None, self._rev)
      for r in reports:
        if isinstance(r, dict) and str(r.get("id") or "") == rid:
          tr_map = r.get("translations")
          if not isinstance(tr_map, dict):
            tr_map = {}
          orig_lang = "zh" if str(r.get("language") or "en").lower().startswith("zh") else "en"
          if orig_lang not in tr_map and r.get("markdown"):
            tr_map[orig_lang] = str(r["markdown"])
          tr_map[tgt] = translated_md
          r["translations"] = tr_map
          self._save_locked()
          return (dict(r), self._rev)
      return (None, self._rev)

  def refresh_fixed_assets(
      self,
      *,
      asset_id: str | None = None,
      fetcher: object = None,
      stream_opener: object = None,
  ) -> tuple[int, list[str], int]:
    with self._lock:
      src_list = [dict(a) for a in (self._vault.get("fixedAssets") or []) if isinstance(a, dict)]
    targets = [
        a for a in src_list
        if (asset_id and a.get("id") == asset_id)
        or (not asset_id and a.get("valuationMode") != "manual" and a.get("kind") in ("house", "car"))
    ]
    if not targets:
      return (0, [], self.rev())

    refreshed_by_id: dict[str, dict[str, object]] = {}
    errors: list[str] = []
    for a in targets:
      aid = str(a.get("id") or "")
      kind = str(a.get("kind") or "")
      meta = a.get("valuationMeta") if isinstance(a.get("valuationMeta"), dict) else {}
      try:
        if kind == "house":
          est = estimate_house_value(
              address=str(meta.get("address") or a.get("name") or ""),
              property_type=str(meta.get("propertyType") or "sfr"),
              bedrooms=int(meta.get("bedrooms") or 0),
              sqft=float(meta.get("sqft") or 0),
              purchase_price=float(a.get("purchasePrice") or 0),
              purchase_date=str(a.get("purchaseDate") or ""),
              fetcher=fetcher,  # type: ignore[arg-type]
              stream_opener=stream_opener,  # type: ignore[arg-type]
          )
        elif kind == "car":
          est = estimate_car_value(
              year=int(meta.get("year") or 0),
              make=str(meta.get("make") or ""),
              model=str(meta.get("model") or ""),
              trim_tier=str(meta.get("trimTier") or "standard"),
              mileage=float(meta.get("mileage") if meta.get("mileage") is not None else -1),
              condition=str(meta.get("condition") or "good"),
              vin=str(meta.get("vin") or ""),
              purchase_price=float(a.get("purchasePrice") or 0),
              purchase_date=str(a.get("purchaseDate") or ""),
              fetcher=fetcher,  # type: ignore[arg-type]
          )
        else:
          continue
        merged = dict(a)
        merged["estimatedValue"] = est["estimatedValue"]
        merged["asOf"] = est["asOf"]
        merged["valuationSource"] = est["valuationSource"]
        merged["valuationMeta"] = est["valuationMeta"]
        merged["history"] = est["history"]
        merged["valuationMode"] = "auto"
        refreshed_by_id[aid] = normalize_fixed_asset(merged)
      except Exception as exc:
        errors.append(f"{a.get('name') or aid}: {exc}")

    if not refreshed_by_id:
      return (0, errors, self.rev())

    with self._lock:
      cur_assets = self._vault.get("fixedAssets")
      if not isinstance(cur_assets, list):
        return (0, errors, self._rev)
      updated = 0
      for i, existing in enumerate(cur_assets):
        if isinstance(existing, dict) and existing.get("id") in refreshed_by_id:
          cur_assets[i] = refreshed_by_id[str(existing["id"])]
          updated += 1
      if updated:
        sync_fixed_assets_into_vault(self._vault)
        self._save_locked()
      return (updated, errors, self._rev)

  def reset(self) -> int:
    with self._lock:
      saved_settings = dict(self._vault.get("settings") or {})
      self._vault = empty_vault()
      self._vault["settings"].update(saved_settings)
      self._save_locked()
      return self._rev

  def clear_account_data(
      self,
      account_id: str,
      *,
      remove_account: bool = False,
  ) -> tuple[dict[str, object], int]:
    """Clear holdings, transactions, orders, history & snapshots for ONE account only.

    By default (`remove_account=False`), retains a blank account shell (identity,
    institution, type, snapTradeId) marked with `clearedAt` and zeroed balances so
    the next SnapTrade sync or CSV/PDF import repopulates it with completely fresh
    data while leaving every other account untouched.
    """
    aid = str(account_id or "").strip()
    if not aid:
      raise ValueError("Missing accountId")
    with self._lock:
      accts = self._vault.get("accounts")
      if not isinstance(accts, dict) or aid not in accts:
        raise ValueError(f"Account not found: {aid}")
      acct = accts[aid]
      acct_name = str(acct.get("name") or aid) if isinstance(acct, dict) else aid

      # 1. Remove positions, transactions, orders, and balanceHistory for this account only
      old_pos = self._vault.get("positions") or []
      new_pos = [p for p in old_pos if not (isinstance(p, dict) and p.get("accountId") == aid)]
      removed_pos = len(old_pos) - len(new_pos)
      self._vault["positions"] = new_pos

      old_txs = self._vault.get("transactions") or []
      new_txs = [t for t in old_txs if not (isinstance(t, dict) and t.get("accountId") == aid)]
      removed_txs = len(old_txs) - len(new_txs)
      self._vault["transactions"] = new_txs

      old_ord = self._vault.get("orders") or []
      new_ord = [o for o in old_ord if not (isinstance(o, dict) and o.get("accountId") == aid)]
      removed_ord = len(old_ord) - len(new_ord)
      self._vault["orders"] = new_ord

      old_bh = self._vault.get("balanceHistory") or []
      new_bh = [pt for pt in old_bh if not (isinstance(pt, dict) and pt.get("accountId") == aid)]
      removed_bh = len(old_bh) - len(new_bh)
      self._vault["balanceHistory"] = new_bh

      # 2. Strip this account from positionSnapshots without disturbing other accounts
      new_snaps: list[dict[str, object]] = []
      for snap in self._vault.get("positionSnapshots") or []:
        if not isinstance(snap, dict):
          continue
        snap_accts = snap.get("accounts")
        if isinstance(snap_accts, dict) and aid in snap_accts:
          rem_accts = {k: v for k, v in snap_accts.items() if k != aid}
          if rem_accts:
            s_copy = dict(snap)
            s_copy["accounts"] = rem_accts
            s_copy["totalValue"] = round(sum(float(v or 0.0) for v in rem_accts.values()), 2)
            s_copy["key"] = f"{s_copy.get('date', '')}|" + ",".join(sorted(rem_accts.keys()))
            new_snaps.append(s_copy)
        else:
          new_snaps.append(snap)
      self._vault["positionSnapshots"] = new_snaps

      # 3. Strip this account from statement account breakdowns (drop only single-account statements for aid)
      old_stmts = self._vault.get("statements") or []
      new_stmts: list[dict[str, object]] = []
      removed_stmts = 0
      for st in old_stmts:
        if not isinstance(st, dict):
          continue
        sa_list = st.get("accounts")
        if isinstance(sa_list, list) and any(isinstance(sa, dict) and sa.get("accountId") == aid for sa in sa_list):
          rem_sa = [sa for sa in sa_list if not (isinstance(sa, dict) and sa.get("accountId") == aid)]
          if rem_sa:
            st_copy = dict(st)
            st_copy["accounts"] = rem_sa
            st_copy["beginningValue"] = round(sum(float(sa.get("beginningValue") or 0.0) for sa in rem_sa if isinstance(sa, dict)), 2)
            st_copy["endingValue"] = round(sum(float(sa.get("endingValue") or 0.0) for sa in rem_sa if isinstance(sa, dict)), 2)
            new_stmts.append(st_copy)
          else:
            removed_stmts += 1
        else:
          new_stmts.append(st)
      self._vault["statements"] = new_stmts

      # 4. Reset account shell (or remove completely if fixed asset / remove_account=True)
      if aid.startswith("FA_"):
        fa_list = self._vault.get("fixedAssets")
        if isinstance(fa_list, list):
          self._vault["fixedAssets"] = [a for a in fa_list if not (isinstance(a, dict) and a.get("id") == aid)]
        record_fixed_asset_deletion(self._vault, aid)
        sync_fixed_assets_into_vault(self._vault)
        kept_shell = False
      elif remove_account:
        accts.pop(aid, None)
        record_account_clear_or_delete(self._vault, aid, removed=True)
        kept_shell = False
      else:
        clear_ts = _now_iso()
        if isinstance(acct, dict):
          acct["currentValue"] = 0.0
          acct["cashValue"] = 0.0
          acct["investedValue"] = 0.0
          acct["costBasis"] = 0.0
          acct["dayGain"] = 0.0
          acct["totalGain"] = 0.0
          acct["asOf"] = ""
          acct.pop("dayPrevDate", None)
          acct.pop("dayGainSource", None)
          acct.pop("valuationSource", None)
          acct["clearedAt"] = clear_ts
        record_account_clear_or_delete(self._vault, aid, removed=False, now_iso=clear_ts)
        kept_shell = True

      self._save_locked()
      summary: dict[str, object] = {
          "accountId": aid,
          "accountName": acct_name,
          "removedPositions": removed_pos,
          "removedTransactions": removed_txs,
          "removedOrders": removed_ord,
          "removedBalancePoints": removed_bh,
          "removedStatements": removed_stmts,
          "keptShell": kept_shell,
      }
      return (summary, self._rev)

  def enrich_market_quotes(self, fetcher: object = None, *, force: bool = False) -> tuple[int, int]:
    """Fetch live daily market returns outside the lock and apply atomically to vault positions."""
    with self._lock:
      pos_copy = [dict(p) for p in (self._vault.get("positions") or []) if isinstance(p, dict)]
      ord_copy = list(self._vault.get("orders") or [])
      tx_copy = list(self._vault.get("transactions") or [])
      snaps_copy = {
          str(d): dict(m)
          for d, m in (self._vault.get("priceSnapshots") or {}).items()
          if isinstance(m, dict)
      }
    if not pos_copy:
      return (0, self.rev())

    updated = enrich_positions_with_quotes(
        pos_copy,
        orders=ord_copy,
        transactions=tx_copy,
        price_snapshots=snaps_copy,
        fetcher=fetcher,  # type: ignore[arg-type]
        force=force,
    )

    # Key enriched results per (accountId, symbol) so intraday-buy & extended-hours P&L stay exact per account
    _ext_keys = (
        "extPrice", "extBasePrice", "extChange", "extChangePct",
        "extGain", "extSession", "extTime", "extDate", "extNextTradeDate", "extSource", "extProxy",
    )
    by_acct_sym: dict[tuple[str, str], dict[str, object]] = {}
    for p in pos_copy:
      aid = str(p.get("accountId") or "")
      sym = str(p.get("symbol") or "").strip().upper()
      if aid and sym and (p.get("dayGainSource") == "market_quote" or p.get("extSession") or not p.get("isCoreCash")):
        by_acct_sym[(aid, sym)] = p

    with self._lock:
      applied = 0
      if updated and by_acct_sym:
        for p in self._vault.get("positions") or []:
          if not isinstance(p, dict) or p.get("isCoreCash"):
            continue
          aid = str(p.get("accountId") or "")
          sym = str(p.get("symbol") or "").strip().upper()
          ep = by_acct_sym.get((aid, sym))
          if not ep:
            continue
          row_changed = False
          # Sync Pre-Market / After-Hours extended-hours fields on ALL quotable holdings
          if ep.get("extSession") and ep.get("extPrice"):
            for ek in _ext_keys:
              if ek in ep:
                p[ek] = ep[ek]
              else:
                p.pop(ek, None)
            row_changed = True
          elif any(ek in p for ek in _ext_keys):
            for ek in _ext_keys:
              p.pop(ek, None)
            row_changed = True

          # Sync regular market-quote fields on non-broker positions, and attach same-day
          # live marketQuotePrice on broker CSV positions so reconcile_stale_position_prices
          # marks intraday Fidelity CSV holdings to live market prices cleanly.
          if p.get("dayGainSource") != "broker" and ep.get("dayGainSource") == "market_quote":
            p["prevClose"] = ep.get("prevClose")
            if ep.get("prevCloseSource"):
              p["prevCloseSource"] = ep.get("prevCloseSource")
            if ep.get("quotePrevDate"):
              p["quotePrevDate"] = ep.get("quotePrevDate")
            p["lastPriceChange"] = ep.get("lastPriceChange")
            p["dayGain"] = ep.get("dayGain")
            p["dayGainPct"] = ep.get("dayGainPct")
            p["dayGainSource"] = "market_quote"
            p["marketQuotePrice"] = ep.get("marketQuotePrice")
            if ep.get("quoteTradeDate"):
              p["quoteTradeDate"] = ep.get("quoteTradeDate")
            if ep.get("todayBuyQty"):
              p["todayBuyQty"] = ep.get("todayBuyQty")
              p["todayBuyAvgPrice"] = ep.get("todayBuyAvgPrice")
            else:
              p.pop("todayBuyQty", None)
              p.pop("todayBuyAvgPrice", None)
            row_changed = True
          elif p.get("dayGainSource") == "broker" and float(ep.get("marketQuotePrice") or 0.0) > 0.0:
            q_dt_b = str(ep.get("quoteTradeDate") or "")[:10]
            p_dt_b = str(p.get("asOf") or "")[:10]
            if q_dt_b and p_dt_b and q_dt_b == p_dt_b:
              p["marketQuotePrice"] = ep.get("marketQuotePrice")
              p["quoteTradeDate"] = q_dt_b
              if ep.get("prevClose") and not p.get("prevClose"):
                p["prevClose"] = ep.get("prevClose")
              row_changed = True
          if row_changed:
            applied += 1

      rec = reconcile_stale_position_prices(
          self._vault.get("accounts") or {},
          self._vault.get("positions") or [],
          self._vault.get("balanceHistory") or [],
          orders=self._vault.get("orders") or [],
          transactions=self._vault.get("transactions") or [],
          price_snapshots=self._vault.setdefault("priceSnapshots", {}),
      )
      changed = applied + rec["positionsAdjusted"] + rec["accountsAdjusted"]
      if changed:
        self._save_locked()
      return (max(applied, rec["positionsAdjusted"]), self._rev)


class ImportJobManager:
  """Non-blocking background CSV/PDF import queue with live progress reporting.

  Mirrors SnapTradeManager's threading & RLock discipline so large multi-MB
  Empower/Fidelity imports never freeze the UI or stall status/vault polling.
  """

  def __init__(
      self,
      vault_store: VaultStore,
      archive_dir: Path,
      *,
      quote_fetcher: object = None,
  ) -> None:
    self._store = vault_store
    self._archive_dir = archive_dir
    self._quote_fetcher = quote_fetcher
    self._lock = threading.RLock()
    self._queue: deque[tuple[str, bytes]] = deque()
    self._worker: threading.Thread | None = None
    self._importing = False
    self._file_index = 0
    self._total_files = 0
    self._current_file = ""
    self._message = ""
    self._rows_done = 0
    self._rows_total = 0
    self._percent = 0
    self._updated_at: str | None = None
    self._last_completed_at: str | None = None
    self._last_summaries: list[dict[str, object]] = []
    self._last_errors: list[str] = []

  def _public_status_locked(self) -> dict[str, object]:
    return {
        "importing": bool(self._importing),
        "fileIndex": self._file_index,
        "totalFiles": self._total_files,
        "queuedFiles": len(self._queue),
        "filename": self._current_file,
        "message": self._message,
        "rowsDone": self._rows_done,
        "rowsTotal": self._rows_total,
        "percent": self._percent,
        "updatedAt": self._updated_at,
        "lastCompletedAt": self._last_completed_at,
        "lastSummaries": list(self._last_summaries),
        "lastErrors": list(self._last_errors),
    }

  def public_status(self) -> dict[str, object]:
    with self._lock:
      return self._public_status_locked()

  def _update_progress(self, msg: str, done: int, total: int, pct: int) -> None:
    with self._lock:
      self._message = msg
      self._rows_done = done
      self._rows_total = total
      # Scale per-file pct cleanly across batch when multiple files are queued
      tf = max(1, self._total_files)
      fi = max(1, self._file_index)
      base_pct = ((fi - 1) / tf) * 100.0
      scaled = int(min(99, max(0, base_pct + (pct / tf))))
      self._percent = scaled
      self._updated_at = _now_iso()

  def enqueue(self, filename: str, raw_bytes: bytes) -> dict[str, object]:
    with self._lock:
      if not self._importing:
        self._importing = True
        self._file_index = 0
        self._total_files = 1
        self._current_file = filename
        self._message = f"Queued {filename}..."
        self._rows_done = 0
        self._rows_total = 0
        self._percent = 3
        self._updated_at = _now_iso()
        self._last_summaries = []
        self._last_errors = []
      else:
        self._total_files += 1
        self._updated_at = _now_iso()

      self._queue.append((filename, raw_bytes))
      if self._worker is None or not self._worker.is_alive():
        self._worker = threading.Thread(
            target=self._run_worker,
            name="mynetworth-import",
            daemon=True,
        )
        self._worker.start()
      return self._public_status_locked()

  def _run_worker(self) -> None:
    while True:
      with self._lock:
        if not self._queue:
          self._importing = False
          self._percent = 100 if (self._last_summaries and not self._last_errors) else (100 if self._last_summaries else 0)
          self._last_completed_at = _now_iso()
          self._updated_at = self._last_completed_at
          if self._last_summaries and not self._last_errors:
            last = self._last_summaries[-1]
            self._message = f"Imported {last.get('filename', 'file')} (+{int(last.get('added') or 0):,})"
          elif self._last_errors:
            self._message = self._last_errors[-1]
          return
        filename, raw_bytes = self._queue.popleft()
        self._file_index += 1
        self._current_file = filename
        self._rows_done = 0
        self._rows_total = 0

      self._update_progress(f"Starting import of {filename}...", 0, 0, 5)
      try:
        parsed = parse_fidelity_file(
            filename,
            raw_bytes,
            archive_dir=self._archive_dir,
            on_progress=self._update_progress,
        )
        rc = int(parsed.get("rowCount") or 0)
        self._update_progress(f"Linking accounts & saving {filename} to vault...", rc, rc, 82)
        summary, _ = self._store.ingest_parsed(parsed)
        if parsed.get("kind") == "positions_csv" and self._quote_fetcher is not None:
          qf = self._quote_fetcher
          threading.Thread(
              target=lambda: self._store.enrich_market_quotes(qf, force=True),
              name="csv-ext-quote-enricher",
              daemon=True,
          ).start()
        self._update_progress(f"Finished {filename}", rc, rc, 99)
        with self._lock:
          self._last_summaries.append(summary)
      except Exception as exc:
        with self._lock:
          self._last_errors.append(f"{filename}: {exc}")


class ExtQuoteAutoSyncManager:
  """Periodic background scheduler for extended-hours (pre-market / after-hours / overnight) quotes.

  Automatically refreshes extended-hours quotes for the Next Trading Day Net Worth Estimate at the
  user-configured cadence (persisted in `vault.settings.extQuoteAutoSyncMinutes`) during active
  extended/overnight windows, clears stale extended quotes once regular market opens, and recovers
  gracefully from transient network errors without ever shutting itself off.
  """

  def __init__(
      self,
      vault_store: VaultStore,
      *,
      quote_fetcher: object = None,
      poll_interval_sec: float = 5.0,
      clock_fn: object = None,
  ) -> None:
    self._store = vault_store
    self._custom_fetcher = quote_fetcher
    self._poll_sec = max(0.02, float(poll_interval_sec))
    self._clock = clock_fn if callable(clock_fn) else time.time
    self._lock = threading.RLock()
    self._stop_event = threading.Event()
    self._wake_event = threading.Event()
    self._thread: threading.Thread | None = None
    self._started = False
    self._syncing = False
    self._interval_minutes = self._read_interval_from_vault()
    self._last_sync_at: str | None = None
    self._last_updated = 0
    self._last_error: str | None = None
    self._consecutive_errors = 0
    self._weekend_checked = False
    self._next_sync_ts: float | None = None
    self._schedule_next_locked(failed=False)

  def _now(self) -> float:
    return float(self._clock())

  def _read_interval_from_vault(self) -> int:
    try:
      _, snap = self._store.snapshot()
      s = snap.get("settings") if isinstance(snap, dict) else None
      if isinstance(s, dict) and "extQuoteAutoSyncMinutes" in s and s["extQuoteAutoSyncMinutes"] is not None:
        return max(0, min(1440, int(s["extQuoteAutoSyncMinutes"])))
    except Exception:
      pass
    return 5

  def _effective_fetcher(self) -> object:
    if self._custom_fetcher is None:
      return None
    if self._custom_fetcher is fetch_market_quotes:
      return fetch_extended_market_quotes
    return self._custom_fetcher

  def _vault_has_stale_ext(self) -> bool:
    try:
      _, snap = self._store.snapshot()
      for p in (snap.get("positions") or []):
        if isinstance(p, dict) and p.get("extSession") and p.get("extPrice"):
          return True
    except Exception:
      pass
    return False

  def _schedule_next_locked(self, *, failed: bool = False) -> None:
    mins = self._interval_minutes
    if mins <= 0 or self._custom_fetcher is None:
      self._next_sync_ts = None
      return
    now = self._now()
    interval_sec = float(mins * 60)
    if failed:
      backoff = min(interval_sec, max(30.0, 30.0 * (2 ** min(4, max(0, self._consecutive_errors - 1)))))
      self._next_sync_ts = now + backoff
      return
    if is_us_extended_hours_window(now) or is_us_weekend_or_holiday_closed(now):
      self._weekend_checked = False
      self._next_sync_ts = (now + min(interval_sec, 5.0)) if self._last_sync_at is None else (now + interval_sec)
    elif is_us_regular_market_open(now):
      # If stale ext* quotes remain from pre-market, schedule a quick cleanup tick; else wait until 4 PM ET
      self._weekend_checked = False
      self._next_sync_ts = (now + min(interval_sec, 15.0)) if self._vault_has_stale_ext() else next_us_extended_hours_ts(now)
    else:
      # Fallback guard if neither regular nor extended/24x7 window is active
      if not self._weekend_checked and self._last_sync_at is None:
        self._next_sync_ts = now + min(interval_sec, 30.0)
      else:
        self._next_sync_ts = next_us_extended_hours_ts(now)

  def sync_from_vault_settings(self) -> None:
    mins = self._read_interval_from_vault()
    with self._lock:
      if mins != self._interval_minutes:
        self._interval_minutes = mins
        self._consecutive_errors = 0
        self._schedule_next_locked(failed=False)
        self._wake_event.set()
        if self._started and mins > 0 and self._custom_fetcher is not None and not (self._thread and self._thread.is_alive()):
          self._launch_thread_locked()

  def set_interval_minutes(self, minutes: int) -> tuple[dict[str, object], int]:
    clamped = max(0, min(1440, int(minutes)))
    rev = self._store.replace_or_update({
        "settingsOnly": True,
        "settings": {"extQuoteAutoSyncMinutes": clamped},
    })
    with self._lock:
      self._interval_minutes = clamped
      self._consecutive_errors = 0
      self._last_error = None
      self._schedule_next_locked(failed=False)
      self._wake_event.set()
      if self._started and clamped > 0 and self._custom_fetcher is not None and not (self._thread and self._thread.is_alive()):
        self._launch_thread_locked()
      return (self.public_status(), rev)

  def record_manual_refresh(self, updated: int) -> None:
    with self._lock:
      self._last_sync_at = dt.datetime.fromtimestamp(self._now(), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
      self._last_updated = int(updated or 0)
      self._last_error = None
      self._consecutive_errors = 0
      if not is_us_extended_hours_window(self._now()) and not is_us_weekend_or_holiday_closed(self._now()) and not is_us_regular_market_open(self._now()):
        self._weekend_checked = True
      self._schedule_next_locked(failed=False)
      self._wake_event.set()

  def public_status(self) -> dict[str, object]:
    with self._lock:
      now = self._now()
      mins = self._interval_minutes
      enabled = bool(mins > 0 and self._custom_fetcher is not None)
      in_ext = bool(is_us_extended_hours_window(now))
      in_wknd = bool(is_us_weekend_or_holiday_closed(now))
      next_iso = (
          dt.datetime.fromtimestamp(self._next_sync_ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
          if (enabled and self._next_sync_ts is not None)
          else None
      )
      return {
          "enabled": enabled,
          "autoSyncMinutes": mins,
          "running": bool(self._syncing),
          "inExtendedWindow": in_ext,
          "inWeekend247Window": in_wknd,
          "autoSyncActiveNow": bool(in_ext or in_wknd),
          "inRegularMarket": bool(is_us_regular_market_open(now)),
          "lastSyncAt": self._last_sync_at,
          "nextSyncAt": next_iso,
          "lastUpdatedCount": self._last_updated,
          "lastError": self._last_error,
          "consecutiveErrors": self._consecutive_errors,
      }

  def _launch_thread_locked(self) -> None:
    self._stop_event.clear()
    self._wake_event.clear()
    t = threading.Thread(target=self._loop, name="ext-quote-auto-sync", daemon=True)
    self._thread = t
    t.start()

  def start_auto_sync(self) -> None:
    with self._lock:
      self._started = True
      self._interval_minutes = self._read_interval_from_vault()
      self._schedule_next_locked(failed=False)
      if self._interval_minutes > 0 and self._custom_fetcher is not None and not (self._thread and self._thread.is_alive()):
        self._launch_thread_locked()

  def stop_auto_sync(self) -> None:
    with self._lock:
      self._started = False
      self._stop_event.set()
      self._wake_event.set()
      t = self._thread
      self._thread = None
    if t and t.is_alive():
      t.join(timeout=2.0)

  def run_once(self) -> int:
    fetcher = self._effective_fetcher()
    if fetcher is None:
      return 0
    with self._lock:
      if self._syncing:
        return 0
      self._syncing = True
    try:
      updated, _ = self._store.enrich_market_quotes(fetcher, force=True)
      with self._lock:
        self._last_sync_at = dt.datetime.fromtimestamp(self._now(), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._last_updated = int(updated or 0)
        self._last_error = None
        self._consecutive_errors = 0
        if not is_us_extended_hours_window(self._now()) and not is_us_weekend_or_holiday_closed(self._now()) and not is_us_regular_market_open(self._now()):
          self._weekend_checked = True
        self._schedule_next_locked(failed=False)
      return int(updated or 0)
    except Exception as exc:
      with self._lock:
        self._consecutive_errors += 1
        self._last_error = str(exc) or exc.__class__.__name__
        self._schedule_next_locked(failed=True)
      return 0
    finally:
      with self._lock:
        self._syncing = False

  def _loop(self) -> None:
    while not self._stop_event.is_set():
      with self._lock:
        mins = self._interval_minutes
        nxt = self._next_sync_ts
        fetcher_ok = self._custom_fetcher is not None
      if mins <= 0 or not fetcher_ok:
        self._wake_event.wait(timeout=self._poll_sec)
        self._wake_event.clear()
        continue
      now = self._now()
      if nxt is None:
        with self._lock:
          self._schedule_next_locked(failed=False)
          nxt = self._next_sync_ts
      if nxt is not None and now >= nxt:
        if is_us_extended_hours_window(now) or is_us_weekend_or_holiday_closed(now) or (is_us_regular_market_open(now) and self._vault_has_stale_ext()) or (not is_us_regular_market_open(now) and not self._weekend_checked):
          self.run_once()
        else:
          with self._lock:
            self._schedule_next_locked(failed=False)
        continue
      sleep_for = self._poll_sec if nxt is None else max(0.02, min(self._poll_sec, nxt - now))
      self._wake_event.wait(timeout=sleep_for)
      self._wake_event.clear()


class NetWorthServer(ThreadingHTTPServer):
  allow_reuse_address = True

  def __init__(
      self,
      server_address: tuple[str, int],
      *,
      html_path: Path,
      vault_store: VaultStore,
      watcher: FidelityFolderWatcher,
      archive_dir: Path,
      snaptrade_mgr: SnapTradeManager,
      plaid_mgr: PlaidManager,
      fed_mgr: FedBenchmarkManager,
      ai_mgr: AIConfigManager,
      gdrive_mgr: GDriveSyncManager,
      wifi_mgr: WifiSyncManager,
      github_mgr: GitHubSyncManager,
      app_updater: AndroidAppUpdateManager | None = None,
      quote_fetcher: object = None,
      fixed_asset_fetcher: object = None,
      fixed_asset_stream_opener: object = None,
      android_mode: bool = False,
  ) -> None:
    super().__init__(server_address, NetWorthHandler)
    self.html_path = html_path.resolve()
    self.vault_store = vault_store
    self.watcher = watcher
    self.archive_dir = archive_dir.resolve()
    self.snaptrade_mgr = snaptrade_mgr
    self.plaid_mgr = plaid_mgr
    self.fed_mgr = fed_mgr
    self.ai_mgr = ai_mgr
    self.gdrive_mgr = gdrive_mgr
    self.wifi_mgr = wifi_mgr
    self.github_mgr = github_mgr
    self.app_updater = app_updater or AndroidAppUpdateManager(
        updates_dir=vault_store.path.resolve().parent / "updates",
        android_mode=android_mode,
    )
    self.quote_fetcher = quote_fetcher
    self.fixed_asset_fetcher = fixed_asset_fetcher
    self.fixed_asset_stream_opener = fixed_asset_stream_opener
    self.android_mode = bool(android_mode)
    self.import_mgr = ImportJobManager(vault_store, self.archive_dir, quote_fetcher=quote_fetcher)
    self.ext_quote_mgr = ExtQuoteAutoSyncManager(vault_store, quote_fetcher=quote_fetcher)
    self.gdrive_mgr.set_on_vault_merged(self.ext_quote_mgr.sync_from_vault_settings)
    self.wifi_mgr.set_on_vault_merged(self.ext_quote_mgr.sync_from_vault_settings)
    self.github_mgr.set_on_vault_merged(self.ext_quote_mgr.sync_from_vault_settings)


class NetWorthHandler(BaseHTTPRequestHandler):
  server: NetWorthServer

  def log_message(self, format: str, *args: object) -> None:  # noqa: A002
    # Concise access log only for errors or API writes
    if args and str(args[1]) not in ("200", "304"):
      super().log_message(format, *args)

  def _is_local_origin_ok(self) -> bool:
    origin = self.headers.get("Origin")
    if origin and not _LOCAL_ORIGIN_RE.match(origin.strip()):
      return False
    return True

  def _send_bytes(self, status: int, content_type: str, body: bytes, extra_headers: dict[str, str] | None = None) -> None:
    use_gzip = (
        len(body) > 2048
        and content_type.startswith(("text/", "application/json"))
        and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
    )
    payload = gzip.compress(body, compresslevel=5) if use_gzip else body
    self.send_response(status)
    self.send_header("Content-Type", content_type)
    self.send_header("Content-Length", str(len(payload)))
    self.send_header("Cache-Control", "no-store")
    self.send_header("X-Content-Type-Options", "nosniff")
    if use_gzip:
      self.send_header("Content-Encoding", "gzip")
      self.send_header("Vary", "Accept-Encoding")
    if extra_headers:
      for k, v in extra_headers.items():
        self.send_header(k, v)
    try:
      self.end_headers()
      self.wfile.write(payload)
    except (BrokenPipeError, ConnectionResetError):
      pass

  def _send_json(self, status: int, obj: object) -> None:
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    self._send_bytes(status, "application/json; charset=utf-8", data)

  def _send_json_with_vault_bytes(self, status: int, meta: dict[str, object], vault_bytes: bytes) -> None:
    """Emit JSON response embedding pre-serialized vault bytes without double-encoding."""
    prefix = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # Insert ,"vault":<vault_bytes> before closing brace
    body = prefix[:-1] + b',"vault":' + vault_bytes + b"}"
    self._send_bytes(status, "application/json; charset=utf-8", body)

  def _read_body(self) -> bytes:
    raw_len = self.headers.get("Content-Length", "0")
    try:
      length = int(raw_len)
    except ValueError:
      raise ValueError("Invalid Content-Length header")
    if length < 0 or length > MAX_BODY_BYTES:
      raise ValueError(f"Request body exceeds limit ({MAX_BODY_BYTES} bytes)")
    if length == 0:
      return b""
    return self.rfile.read(length)

  def do_GET(self) -> None:  # noqa: N802
    parsed_url = urlparse(self.path)
    path = unquote(parsed_url.path)
    qs = parse_qs(parsed_url.query)

    if path in ("/", "/index.html", "/networth_dashboard.html", "/mynetworth", "/mynetworth/"):
      # When returning from an external Android OAuth browser tab to 127.0.0.1/?snaptrade=connected,
      # trigger background sync immediately and deep-link straight back into the MyNetWorth Android app!
      if self.server.android_mode and (qs.get("snaptrade") or [""])[0] == "connected":
        try:
          if self.server.snaptrade_mgr.public_status().get("registered"):
            self.server.snaptrade_mgr.start_sync_async()
        except Exception:
          pass
        trampoline = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Returning to MyNetWorth</title>"
            "<style>body{font-family:system-ui,-apple-system,sans-serif;display:flex;align-items:center;"
            "justify-content:center;min-height:100vh;margin:0;background:#f8fafc;color:#0f172a;padding:24px;text-align:center}"
            ".card{max-width:360px;background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:24px;box-shadow:0 8px 24px rgba(15,23,42,.08)}"
            "a{display:inline-block;margin-top:14px;padding:11px 20px;background:#0284c7;color:#fff;text-decoration:none;border-radius:8px;font-weight:700}</style>"
            "</head><body><div class='card'><h2>Account Connected</h2>"
            "<p>Background sync has started. Returning to the MyNetWorth app…</p>"
            "<a href='mynetworth://open?snaptrade=connected'>Open MyNetWorth</a></div>"
            "<script>window.location.replace('mynetworth://open?snaptrade=connected');</script>"
            "</body></html>"
        ).encode("utf-8")
        self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", trampoline)
        return

      if not self.server.html_path.is_file():
        build_html(self.server.html_path)
      html_bytes = self.server.html_path.read_bytes()
      rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
      meta_bytes = _safe_inline_json({
          "serverMode": True,
          "androidMode": bool(self.server.android_mode),
          "rev": rev,
          "watcher": self.server.watcher.status(),
          "snaptrade": self.server.snaptrade_mgr.public_status(),
          "plaid": self.server.plaid_mgr.public_status(),
          "ai": self.server.ai_mgr.public_status(),
          "gdrive": self.server.gdrive_mgr.public_status(),
          "wifiSync": self.server.wifi_mgr.public_status(),
          "githubSync": self.server.github_mgr.public_status(),
          "appUpdate": self.server.app_updater.public_status(),
          "importStatus": self.server.import_mgr.public_status(),
          "extQuotes": self.server.ext_quote_mgr.public_status(),
          "fedBenchmarks": self.server.fed_mgr.public_payload(),
      })
      boot_json = meta_bytes[:-1] + b',"vault":' + _escape_inline_json_bytes(vault_bytes) + b"}"
      injection = b'<script type="application/json" id="nw-server-boot">' + boot_json + b"</script>"
      if STATE_MARKER in html_bytes:
        html_bytes = html_bytes.replace(STATE_MARKER, injection, 1)
      self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes)
      return

    if path == "/api/vault":
      since_str = (qs.get("since") or [""])[0]
      cur_rev = self.server.vault_store.rev()
      if since_str.isdigit() and int(since_str) == cur_rev:
        self._send_json(HTTPStatus.OK, {
            "rev": cur_rev,
            "unchanged": True,
            "watcher": self.server.watcher.status(),
            "snaptrade": self.server.snaptrade_mgr.public_status(),
            "plaid": self.server.plaid_mgr.public_status(),
            "ai": self.server.ai_mgr.public_status(),
            "gdrive": self.server.gdrive_mgr.public_status(),
            "wifiSync": self.server.wifi_mgr.public_status(),
            "githubSync": self.server.github_mgr.public_status(),
            "appUpdate": self.server.app_updater.public_status(),
            "importStatus": self.server.import_mgr.public_status(),
            "extQuotes": self.server.ext_quote_mgr.public_status(),
            "fedMeta": self.server.fed_mgr.public_meta(),
        })
        return
      rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
      self._send_json_with_vault_bytes(
          HTTPStatus.OK,
          {
              "rev": rev,
              "unchanged": False,
              "watcher": self.server.watcher.status(),
              "snaptrade": self.server.snaptrade_mgr.public_status(),
              "plaid": self.server.plaid_mgr.public_status(),
              "ai": self.server.ai_mgr.public_status(),
              "gdrive": self.server.gdrive_mgr.public_status(),
              "wifiSync": self.server.wifi_mgr.public_status(),
              "githubSync": self.server.github_mgr.public_status(),
              "appUpdate": self.server.app_updater.public_status(),
              "importStatus": self.server.import_mgr.public_status(),
              "extQuotes": self.server.ext_quote_mgr.public_status(),
              "fedMeta": self.server.fed_mgr.public_meta(),
          },
          vault_bytes,
      )
      return

    if path == "/api/fed/benchmarks":
      self._send_json(HTTPStatus.OK, {"ok": True, "fedBenchmarks": self.server.fed_mgr.public_payload()})
      return

    if path == "/api/fixed-assets/models":
      make = (qs.get("make") or [""])[0]
      year_s = (qs.get("year") or ["0"])[0]
      year_i = int(year_s) if year_s.isdigit() else 0
      models = list_vehicle_models_nhtsa(make, year_i, fetcher=self.server.fixed_asset_fetcher)  # type: ignore[arg-type]
      self._send_json(HTTPStatus.OK, {"ok": True, "make": make, "year": year_i, "models": models})
      return

    if path == "/api/import/status":
      self._send_json(HTTPStatus.OK, self.server.import_mgr.public_status())
      return

    if path == "/api/watch/status":
      self._send_json(HTTPStatus.OK, self.server.watcher.status())
      return

    if path == "/api/snaptrade/status":
      self._send_json(HTTPStatus.OK, self.server.snaptrade_mgr.public_status())
      return

    if path == "/api/plaid/status":
      self._send_json(HTTPStatus.OK, self.server.plaid_mgr.public_status())
      return

    if path == "/api/ai/status":
      self._send_json(HTTPStatus.OK, self.server.ai_mgr.public_status())
      return

    if path == "/api/gdrive/status":
      self._send_json(HTTPStatus.OK, self.server.gdrive_mgr.public_status())
      return

    if path == "/api/wifi-sync/status":
      self._send_json(HTTPStatus.OK, self.server.wifi_mgr.public_status())
      return

    if path == "/api/github-sync/status":
      self._send_json(HTTPStatus.OK, self.server.github_mgr.public_status())
      return

    if path == "/api/gdrive/oauth/callback":
      err_param = (qs.get("error") or [""])[0].strip()
      code_param = (qs.get("code") or [""])[0].strip()
      state_param = (qs.get("state") or [""])[0].strip()
      title = "Google Drive Connected"
      subtitle = "Your Google Drive account is linked for end-to-end encrypted sync. You can close this tab and return to MyNetWorth."
      ok_flag = True
      if err_param:
        ok_flag = False
        title = "Google Sign-In Cancelled"
        subtitle = f"Google returned error: {err_param}. Return to MyNetWorth and try again."
      else:
        try:
          st = self.server.gdrive_mgr.complete_oauth_callback(
              code=code_param,
              state=state_param,
          )
          email_note = f" ({st['userEmail']})" if st.get("userEmail") else ""
          if st.get("ready"):
            try:
              self.server.gdrive_mgr.start_sync_async(force=False)
            except Exception:
              pass
            subtitle = f"Connected{email_note}. Background encrypted sync has started — you can close this tab."
          else:
            subtitle = f"Connected{email_note}. Return to MyNetWorth and set your Encryption Passphrase to start syncing."
        except Exception as exc:
          ok_flag = False
          title = "Google Drive Connection Error"
          subtitle = str(exc) or "Could not complete Google Sign-In."

      esc_title = html_lib.escape(title)
      esc_sub = html_lib.escape(subtitle)
      accent = "#0284c7" if ok_flag else "#dc2626"
      android_cta = (
          "<a href='mynetworth://open?gdrive=connected'>Open MyNetWorth</a>"
          "<script>setTimeout(function(){window.location.replace('mynetworth://open?gdrive=connected');}, 450);</script>"
          if (self.server.android_mode and ok_flag)
          else "<button onclick='window.close()' style='margin-top:14px;padding:10px 18px;border:0;border-radius:8px;background:#0284c7;color:#fff;font-weight:700;cursor:pointer'>Close Tab</button>"
      )
      page = (
          "<!DOCTYPE html><html><head><meta charset='utf-8'>"
          "<meta name='viewport' content='width=device-width,initial-scale=1'>"
          f"<title>{esc_title} — MyNetWorth</title>"
          "<style>body{font-family:system-ui,-apple-system,sans-serif;display:flex;align-items:center;"
          "justify-content:center;min-height:100vh;margin:0;background:#f8fafc;color:#0f172a;padding:24px;text-align:center}"
          ".card{max-width:420px;background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:26px;box-shadow:0 8px 24px rgba(15,23,42,.08)}"
          f"h2{{margin:0 0 10px;color:{accent}}}"
          "p{margin:0;line-height:1.5;color:#475569;font-size:14px}"
          "a{display:inline-block;margin-top:16px;padding:11px 20px;background:#0284c7;color:#fff;text-decoration:none;border-radius:8px;font-weight:700}</style>"
          f"</head><body><div class='card'><h2>{esc_title}</h2><p>{esc_sub}</p>{android_cta}</div></body></html>"
      ).encode("utf-8")
      self._send_bytes(HTTPStatus.OK if ok_flag else HTTPStatus.BAD_REQUEST, "text/html; charset=utf-8", page)
      return

    if path == "/api/quotes/status":
      self._send_json(HTTPStatus.OK, self.server.ext_quote_mgr.public_status())
      return

    if path == "/api/android/update/status":
      self._send_json(HTTPStatus.OK, {"ok": True, "appUpdate": self.server.app_updater.public_status()})
      return

    if path.startswith("/api/statements/"):
      fname = path[len("/api/statements/"):]
      if not fname.endswith(".pdf"):
        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid statement path"})
        return
      stmt_id = fname[:-4]
      if not _STMT_ID_RE.match(stmt_id):
        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid statement id"})
        return
      target = (self.server.archive_dir / f"{stmt_id}.pdf").resolve()
      if not target.is_relative_to(self.server.archive_dir) or not target.is_file():
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Statement PDF not found"})
        return
      self._send_bytes(
          HTTPStatus.OK,
          "application/pdf",
          target.read_bytes(),
          extra_headers={"Content-Disposition": f'inline; filename="statement_{stmt_id}.pdf"'},
      )
      return

    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

  def do_POST(self) -> None:  # noqa: N802
    if not self._is_local_origin_ok():
      self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin writes are forbidden"})
      return

    path = unquote(urlparse(self.path).path)
    try:
      body = self._read_body()
    except ValueError as exc:
      self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
      return

    if path == "/api/import":
      try:
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
          data = json.loads(body.decode("utf-8"))
          filename = str(data.get("filename") or "upload.csv").strip()
          if "contentBase64" in data:
            raw_bytes = base64.b64decode(data["contentBase64"])
          elif "contentText" in data:
            raw_bytes = str(data["contentText"]).encode("utf-8")
          else:
            raise ValueError("Missing contentBase64 or contentText")
        else:
          filename = unquote(self.headers.get("X-Filename") or "upload.csv").strip()
          raw_bytes = body
        safe_name = Path(filename).name or "upload.csv"
        qs = parse_qs(urlparse(self.path).query)
        run_async = (qs.get("async") or ["0"])[0] in ("1", "true", "yes")
        if run_async:
          ist = self.server.import_mgr.enqueue(safe_name, raw_bytes)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "importing": True,
              "rev": self.server.vault_store.rev(),
              "importStatus": ist,
          })
          return
        parsed = parse_fidelity_file(safe_name, raw_bytes, archive_dir=self.server.archive_dir)
        summary, rev = self.server.vault_store.ingest_parsed(parsed)
        if parsed.get("kind") == "positions_csv" and self.server.quote_fetcher is not None:
          qf = self.server.quote_fetcher
          threading.Thread(
              target=lambda: self.server.vault_store.enrich_market_quotes(qf, force=True),
              name="csv-ext-quote-enricher",
              daemon=True,
          ).start()
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {
                "ok": True,
                "importing": False,
                "summary": summary,
                "rev": rev,
                "watcher": self.server.watcher.status(),
                "importStatus": self.server.import_mgr.public_status(),
            },
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/vault":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        rev = self.server.vault_store.replace_or_update(payload)
        self.server.ext_quote_mgr.sync_from_vault_settings()
        if payload.get("settingsOnly") and not payload.get("replaceFull"):
          self._send_json(HTTPStatus.OK, {"ok": True, "rev": rev})
        else:
          _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(HTTPStatus.OK, {"ok": True, "rev": rev}, vault_bytes)
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/watch/scan":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        force = bool(payload.get("force")) if isinstance(payload, dict) else False
        res = self.server.watcher.scan_now(force=force)
        rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {
                "ok": True,
                "scan": res,
                "rev": rev,
                "watcher": self.server.watcher.status(),
            },
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/watch/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        watch_dl = payload.get("watchDownloads") if isinstance(payload, dict) else None
        extra = payload.get("watchDirs") if isinstance(payload, dict) else None
        status = self.server.watcher.configure(
            watch_downloads=watch_dl if isinstance(watch_dl, bool) else None,
            extra_dirs=extra if isinstance(extra, list) else None,
        )
        self.server.vault_store.replace_or_update({
            "settings": {
                "watchDownloads": status["watchDownloads"],
                "watchDirs": extra if isinstance(extra, list) else [],
            }
        })
        if watch_dl:
          self.server.watcher.scan_now()
        rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {
                "ok": True,
                "rev": rev,
                "watcher": self.server.watcher.status(),
            },
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/snaptrade/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.snaptrade_mgr.configure_and_register(
            auth_mode=payload.get("authMode"),
            client_id=payload.get("clientId"),
            consumer_key=payload.get("consumerKey"),
            user_id=payload.get("userId"),
            user_secret=payload.get("userSecret"),
            broker_slug=payload.get("brokerSlug"),
            only_fidelity=payload.get("onlyFidelity"),
            auto_sync_minutes=payload.get("autoSyncMinutes"),
            auto_sync_market_open_minutes=payload.get("autoSyncMarketOpenMinutes"),
            auto_sync_market_closed_minutes=payload.get("autoSyncMarketClosedMinutes"),
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "snaptrade": st})
      except (ValueError, SnapTradeApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/snaptrade/connect":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        broker = payload.get("broker") if isinstance(payload, dict) else None
        host_hdr = self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}"
        custom_redirect = f"http://{host_hdr}/?snaptrade=connected"
        redirect_uri = self.server.snaptrade_mgr.create_connect_url(
            custom_redirect=custom_redirect,
            broker=broker,
        )
        self._send_json(HTTPStatus.OK, {
            "ok": True,
            "redirectURI": redirect_uri,
            "snaptrade": self.server.snaptrade_mgr.public_status(),
        })
      except (ValueError, SnapTradeApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/snaptrade/sync":
      try:
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          summary, rev = self.server.snaptrade_mgr.sync_now()
          _, vault = self.server.vault_store.snapshot()
          self._send_json(HTTPStatus.OK, {
              "ok": True,
              "syncing": False,
              "summary": summary,
              "rev": rev,
              "vault": vault,
              "snaptrade": self.server.snaptrade_mgr.public_status(),
          })
        else:
          started, st = self.server.snaptrade_mgr.start_sync_async()
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "syncing": True,
              "rev": self.server.vault_store.rev(),
              "snaptrade": st,
          })
      except (ValueError, SnapTradeApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "snaptrade": self.server.snaptrade_mgr.public_status(),
        })
      return

    if path == "/api/quotes/refresh":
      try:
        fetcher = self.server.quote_fetcher or fetch_market_quotes
        updated, rev = self.server.vault_store.enrich_market_quotes(fetcher, force=True)
        self.server.ext_quote_mgr.record_manual_refresh(updated)
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {
                "ok": True,
                "updated": updated,
                "rev": rev,
                "extQuotes": self.server.ext_quote_mgr.public_status(),
            },
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/quotes/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        raw_mins = payload.get("autoSyncMinutes")
        if raw_mins is None:
          raise ValueError("Missing autoSyncMinutes")
        mins = max(0, min(1440, int(raw_mins)))
        status, rev = self.server.ext_quote_mgr.set_interval_minutes(mins)
        self._send_json(HTTPStatus.OK, {"ok": True, "rev": rev, "extQuotes": status})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/fed/refresh":
      try:
        qs = parse_qs(urlparse(self.path).query)
        force_scf = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
        payload = self.server.fed_mgr.refresh_now(force_scf=force_scf)
        self._send_json(HTTPStatus.OK, {"ok": True, "fedBenchmarks": payload})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "fedBenchmarks": self.server.fed_mgr.public_payload(),
        })
      return

    if path == "/api/fixed-assets/decode-vin":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        dec = decode_vin_nhtsa(
            str(payload.get("vin") or ""),
            fetcher=self.server.fixed_asset_fetcher,  # type: ignore[arg-type]
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "vehicle": dec})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/fixed-assets/estimate":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        kind = str(payload.get("kind") or "house").strip().lower()
        if kind == "house":
          est = estimate_house_value(
              address=str(payload.get("address") or ""),
              property_type=str(payload.get("propertyType") or "sfr"),
              bedrooms=int(payload.get("bedrooms") or 0),
              sqft=float(payload.get("sqft") or 0),
              purchase_price=float(payload.get("purchasePrice") or 0),
              purchase_date=str(payload.get("purchaseDate") or ""),
              rentcast_api_key=str(payload.get("rentcastApiKey") or ""),
              fetcher=self.server.fixed_asset_fetcher,  # type: ignore[arg-type]
              stream_opener=self.server.fixed_asset_stream_opener,  # type: ignore[arg-type]
          )
        elif kind == "car":
          est = estimate_car_value(
              year=int(payload.get("year") or 0),
              make=str(payload.get("make") or ""),
              model=str(payload.get("model") or ""),
              trim_tier=str(payload.get("trimTier") or "standard"),
              mileage=float(payload.get("mileage") if payload.get("mileage") not in (None, "") else -1),
              condition=str(payload.get("condition") or "good"),
              vin=str(payload.get("vin") or ""),
              purchase_price=float(payload.get("purchasePrice") or 0),
              purchase_date=str(payload.get("purchaseDate") or ""),
              fetcher=self.server.fixed_asset_fetcher,  # type: ignore[arg-type]
          )
        else:
          raise ValueError(f"Online estimation is supported for house and car assets (got {kind!r}).")
        self._send_json(HTTPStatus.OK, {"ok": True, "estimate": est})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/fixed-assets/save":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        raw_asset = payload.get("asset") if isinstance(payload.get("asset"), dict) else payload
        asset, rev = self.server.vault_store.upsert_fixed_asset(raw_asset)
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(HTTPStatus.OK, {"ok": True, "asset": asset, "rev": rev}, vault_bytes)
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/fixed-assets/delete":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict) or not payload.get("id"):
          raise ValueError("Missing fixed asset id")
        removed, rev = self.server.vault_store.delete_fixed_asset(str(payload["id"]))
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(HTTPStatus.OK, {"ok": True, "removed": removed, "rev": rev}, vault_bytes)
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/fixed-assets/refresh":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        aid = str(payload.get("id") or "").strip() if isinstance(payload, dict) else ""
        updated, errors, rev = self.server.vault_store.refresh_fixed_assets(
            asset_id=aid or None,
            fetcher=self.server.fixed_asset_fetcher,
            stream_opener=self.server.fixed_asset_stream_opener,
        )
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {"ok": True, "updated": updated, "errors": errors, "rev": rev},
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/snaptrade/disconnect":
      st = self.server.snaptrade_mgr.disconnect()
      self._send_json(HTTPStatus.OK, {"ok": True, "snaptrade": st})
      return

    if path == "/api/plaid/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.plaid_mgr.configure(
            client_id=payload.get("clientId"),
            secret=payload.get("secret"),
            env=payload.get("env"),
            auto_sync_hours=payload.get("autoSyncHours"),
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "plaid": st})
      except (ValueError, PlaidApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/plaid/link/start":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        relink_id = payload.get("relinkItemId") if isinstance(payload, dict) else None
        res = self.server.plaid_mgr.start_hosted_link(
            relink_item_id=str(relink_id).strip() if relink_id else None,
        )
        self._send_json(HTTPStatus.OK, {
            "ok": True,
            "hostedLinkUrl": res["hostedLinkUrl"],
            "plaid": res["plaid"],
        })
      except (ValueError, PlaidApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "plaid": self.server.plaid_mgr.public_status(),
        })
      return

    if path == "/api/plaid/link/poll":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        auto_sync = bool(payload.get("autoSync", True)) if isinstance(payload, dict) else True
        res = self.server.plaid_mgr.poll_pending_link(auto_sync=auto_sync)
        self._send_json(HTTPStatus.OK, {
            "ok": True,
            "completed": res["completed"],
            "linkedItems": res["linkedItems"],
            "plaid": res["plaid"],
        })
      except (ValueError, PlaidApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "plaid": self.server.plaid_mgr.public_status(),
        })
      return

    if path == "/api/plaid/sync":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        full_resync = bool(payload.get("fullResync", False)) if isinstance(payload, dict) else False
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          summary, rev = self.server.plaid_mgr.sync_now(full_resync=full_resync)
          _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "syncing": False,
                  "summary": summary,
                  "rev": rev,
                  "plaid": self.server.plaid_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.plaid_mgr.start_sync_async(full_resync=full_resync)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "syncing": True,
              "rev": self.server.vault_store.rev(),
              "plaid": st,
          })
      except (ValueError, PlaidApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "plaid": self.server.plaid_mgr.public_status(),
        })
      return

    if path == "/api/plaid/item/remove":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict) or not payload.get("itemId"):
          raise ValueError("Missing itemId")
        st = self.server.plaid_mgr.remove_item(str(payload["itemId"]))
        self._send_json(HTTPStatus.OK, {"ok": True, "plaid": st})
      except (ValueError, PlaidApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/plaid/disconnect":
      st = self.server.plaid_mgr.disconnect()
      self._send_json(HTTPStatus.OK, {"ok": True, "plaid": st})
      return

    if path == "/api/ai/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.ai_mgr.configure(
            provider=payload.get("provider"),
            model=payload.get("model"),
            base_url=payload.get("baseUrl"),
            api_key=payload.get("apiKey"),
            clear_api_key=bool(payload.get("clearApiKey", False)),
            cli_command=payload.get("cliCommand"),
            anonymize_dollars=payload.get("anonymizeDollars") if "anonymizeDollars" in payload else None,
            custom_instructions=payload.get("customInstructions"),
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "ai": st})
      except (ValueError, AIApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/ai/disconnect":
      st = self.server.ai_mgr.disconnect()
      self._send_json(HTTPStatus.OK, {"ok": True, "ai": st})
      return

    if path == "/api/gdrive/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.gdrive_mgr.configure(
            client_id=payload.get("clientId") if "clientId" in payload else None,
            client_secret=payload.get("clientSecret") if "clientSecret" in payload else None,
            passphrase=payload.get("passphrase") if "passphrase" in payload else None,
            auto_sync_minutes=payload.get("autoSyncMinutes") if "autoSyncMinutes" in payload else None,
            sync_on_edit=payload.get("syncOnEdit") if "syncOnEdit" in payload else None,
            sync_configs=payload.get("syncConfigs") if "syncConfigs" in payload else None,
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "gdrive": st})
      except (ValueError, GDriveApiError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/gdrive/oauth/start":
      try:
        port_num = int(self.server.server_address[1])
        redirect_uri = f"http://127.0.0.1:{port_num}/api/gdrive/oauth/callback"
        res = self.server.gdrive_mgr.start_oauth(redirect_uri=redirect_uri)
        self._send_json(HTTPStatus.OK, {
            "ok": True,
            "authUrl": res["authUrl"],
            "redirectUri": res["redirectUri"],
            "gdrive": res["gdrive"],
        })
      except (ValueError, GDriveApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "gdrive": self.server.gdrive_mgr.public_status(),
        })
      return

    if path == "/api/gdrive/oauth/exchange":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.gdrive_mgr.complete_oauth_callback(
            code=str(payload.get("code") or ""),
            state=str(payload.get("state") or ""),
            manual_exchange=True,
        )
        if st.get("ready"):
          try:
            self.server.gdrive_mgr.start_sync_async(force=False)
          except Exception:
            pass
        self._send_json(HTTPStatus.OK, {"ok": True, "gdrive": self.server.gdrive_mgr.public_status()})
      except (ValueError, GDriveApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "gdrive": self.server.gdrive_mgr.public_status(),
        })
      return

    if path == "/api/gdrive/sync":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        force_sync = bool(payload.get("force", False)) if isinstance(payload, dict) else False
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          summary, rev = self.server.gdrive_mgr.sync_now(force=force_sync)
          self.server.ext_quote_mgr.sync_from_vault_settings()
          _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "syncing": False,
                  "summary": summary,
                  "rev": rev,
                  "gdrive": self.server.gdrive_mgr.public_status(),
                  "snaptrade": self.server.snaptrade_mgr.public_status(),
                  "plaid": self.server.plaid_mgr.public_status(),
                  "ai": self.server.ai_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.gdrive_mgr.start_sync_async(force=force_sync)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "syncing": True,
              "rev": self.server.vault_store.rev(),
              "gdrive": st,
          })
      except (ValueError, GDriveApiError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "gdrive": self.server.gdrive_mgr.public_status(),
        })
      return

    if path == "/api/gdrive/disconnect":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        del_rem = bool(payload.get("deleteRemote", False)) if isinstance(payload, dict) else False
        st = self.server.gdrive_mgr.disconnect(delete_remote=del_rem)
        self._send_json(HTTPStatus.OK, {"ok": True, "gdrive": st})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/wifi-sync/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.wifi_mgr.configure(
            device_name=payload.get("deviceName") if "deviceName" in payload else None,
            host_enabled=payload.get("hostEnabled") if "hostEnabled" in payload else None,
            port=payload.get("port") if "port" in payload else None,
            passphrase=payload.get("passphrase") if "passphrase" in payload else None,
            peer_url=payload.get("peerUrl") if "peerUrl" in payload else None,
            auto_sync_minutes=payload.get("autoSyncMinutes") if "autoSyncMinutes" in payload else None,
            sync_on_edit=payload.get("syncOnEdit") if "syncOnEdit" in payload else None,
            sync_configs=payload.get("syncConfigs") if "syncConfigs" in payload else None,
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "wifiSync": st})
      except (ValueError, WifiSyncError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/wifi-sync/generate-key":
      self._send_json(HTTPStatus.OK, {"ok": True, "passphrase": generate_pairing_passphrase()})
      return

    if path == "/api/wifi-sync/pairing-code":
      try:
        info = self.server.wifi_mgr.build_pairing_code()
        self._send_json(HTTPStatus.OK, {"ok": True, **info})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/wifi-sync/discover":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        t_sec = float(payload.get("timeoutSec", 1.2)) if isinstance(payload, dict) else 1.2
        peers = self.server.wifi_mgr.discover_peers(timeout_sec=max(0.2, min(4.0, t_sec)))
        self._send_json(HTTPStatus.OK, {"ok": True, "peers": peers, "wifiSync": self.server.wifi_mgr.public_status()})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/wifi-sync/ping":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        peer_url = payload.get("peerUrl") if isinstance(payload, dict) else None
        res = self.server.wifi_mgr.ping_peer(peer_url)
        self._send_json(HTTPStatus.OK, {**res, "wifiSync": self.server.wifi_mgr.public_status()})
      except (ValueError, WifiSyncError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "wifiSync": self.server.wifi_mgr.public_status(),
        })
      return

    if path == "/api/wifi-sync/sync":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        peer_url = payload.get("peerUrl") if isinstance(payload, dict) else None
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          summary, rev = self.server.wifi_mgr.sync_with_peer_now(peer_url=peer_url)
          self.server.ext_quote_mgr.sync_from_vault_settings()
          _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "syncing": False,
                  "summary": summary,
                  "rev": rev,
                  "wifiSync": self.server.wifi_mgr.public_status(),
                  "snaptrade": self.server.snaptrade_mgr.public_status(),
                  "plaid": self.server.plaid_mgr.public_status(),
                  "ai": self.server.ai_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.wifi_mgr.start_sync_async(peer_url=peer_url)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "syncing": True,
              "rev": self.server.vault_store.rev(),
              "wifiSync": st,
          })
      except (ValueError, WifiSyncError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "wifiSync": self.server.wifi_mgr.public_status(),
        })
      return

    if path == "/api/wifi-sync/disconnect":
      try:
        st = self.server.wifi_mgr.disconnect()
        self._send_json(HTTPStatus.OK, {"ok": True, "wifiSync": st})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/github-sync/config":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        st = self.server.github_mgr.configure(
            repo=payload.get("repo") if "repo" in payload else None,
            branch=payload.get("branch") if "branch" in payload else None,
            file_path=payload.get("filePath") if "filePath" in payload else None,
            token=payload.get("token") if "token" in payload else None,
            passphrase=payload.get("passphrase") if "passphrase" in payload else None,
            auto_sync_minutes=payload.get("autoSyncMinutes") if "autoSyncMinutes" in payload else None,
            sync_on_edit=payload.get("syncOnEdit") if "syncOnEdit" in payload else None,
            sync_configs=payload.get("syncConfigs") if "syncConfigs" in payload else None,
            create_if_missing=bool(payload.get("createIfMissing", False)),
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "githubSync": st})
      except (ValueError, GitHubSyncError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/github-sync/sync":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        force_sync = bool(payload.get("force", False)) if isinstance(payload, dict) else False
        sync_mode = str(payload.get("mode") or "merge").strip().lower() if isinstance(payload, dict) else "merge"
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          summary, rev = self.server.github_mgr.sync_now(force=force_sync, mode=sync_mode)
          self.server.ext_quote_mgr.sync_from_vault_settings()
          _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "syncing": False,
                  "summary": summary,
                  "rev": rev,
                  "githubSync": self.server.github_mgr.public_status(),
                  "snaptrade": self.server.snaptrade_mgr.public_status(),
                  "plaid": self.server.plaid_mgr.public_status(),
                  "ai": self.server.ai_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.github_mgr.start_sync_async(force=force_sync, mode=sync_mode)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "syncing": True,
              "rev": self.server.vault_store.rev(),
              "githubSync": st,
          })
      except (ValueError, GitHubSyncError, GDriveCryptoError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "githubSync": self.server.github_mgr.public_status(),
        })
      return

    if path == "/api/github-sync/disconnect":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        del_rem = bool(payload.get("deleteRemote", False)) if isinstance(payload, dict) else False
        st = self.server.github_mgr.disconnect(delete_remote=del_rem)
        self._send_json(HTTPStatus.OK, {"ok": True, "githubSync": st})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/trading/metrics":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        _, vault_snap = self.server.vault_store.snapshot()
        preset = str(payload.get("preset") or "1M")
        start_date = payload.get("startDate")
        end_date = payload.get("endDate")
        scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else None
        lang = str(payload.get("language") or "en")
        ai_stat = self.server.ai_mgr.public_status()
        anon = (
            bool(payload["anonymizeDollars"])
            if "anonymizeDollars" in payload and payload["anonymizeDollars"] is not None
            else bool(ai_stat.get("anonymizeDollars", False))
        )
        extra = str(payload.get("customInstructions") or ai_stat.get("customInstructions") or "")
        agg_trades = bool(payload.get("aggregateTrades", False))
        metrics = compute_trading_analysis_metrics(
            vault_snap,
            preset=preset,
            start_date=str(start_date) if start_date else None,
            end_date=str(end_date) if end_date else None,
            scope=scope,
            aggregate_trades=agg_trades,
        )
        sys_p, usr_p = build_ai_trading_prompt(
            metrics,
            language=lang,
            anonymize_dollars=anon,
            custom_instructions=extra,
        )
        self._send_json(HTTPStatus.OK, {
            "ok": True,
            "metrics": metrics,
            "systemPrompt": sys_p,
            "userPrompt": usr_p,
            "fullPrompt": f"{sys_p}\n\n{usr_p}",
            "ai": ai_stat,
        })
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/trading/ai-analyze":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON object")
        _, vault_snap = self.server.vault_store.snapshot()
        preset = str(payload.get("preset") or "1M")
        start_date = payload.get("startDate")
        end_date = payload.get("endDate")
        scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else None
        lang = str(payload.get("language") or "en")
        extra = str(payload.get("customInstructions") or "")
        agg_trades = bool(payload.get("aggregateTrades", False))
        anon = (
            bool(payload["anonymizeDollars"])
            if "anonymizeDollars" in payload and payload["anonymizeDollars"] is not None
            else None
        )
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          report, rev = self.server.ai_mgr.analyze_sync(
              vault_snap,
              preset=preset,
              start_date=str(start_date) if start_date else None,
              end_date=str(end_date) if end_date else None,
              scope=scope,
              language=lang,
              custom_instructions=extra,
              anonymize_dollars=anon,
              aggregate_trades=agg_trades,
          )
          cur_rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "analyzing": False,
                  "report": report,
                  "rev": rev or cur_rev,
                  "ai": self.server.ai_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.ai_mgr.start_analyze_async(
              vault_snap,
              preset=preset,
              start_date=str(start_date) if start_date else None,
              end_date=str(end_date) if end_date else None,
              scope=scope,
              language=lang,
              custom_instructions=extra,
              anonymize_dollars=anon,
              aggregate_trades=agg_trades,
          )
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "analyzing": True,
              "rev": self.server.vault_store.rev(),
              "ai": st,
          })
      except (ValueError, AIApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "ai": self.server.ai_mgr.public_status(),
        })
      return

    if path == "/api/trading/ai-stop":
      stopped, st = self.server.ai_mgr.stop_analysis()
      self._send_json(HTTPStatus.OK, {"ok": True, "stopped": stopped, "ai": st})
      return

    if path == "/api/trading/ai-report/translate":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict) or not payload.get("id"):
          raise ValueError("Missing report id")
        rid = str(payload["id"]).strip()
        target_lang = str(payload.get("targetLanguage") or "zh").strip()
        _, vault_snap = self.server.vault_store.snapshot()
        reports = vault_snap.get("aiTradingReports") or []
        target_rep = next((r for r in reports if isinstance(r, dict) and str(r.get("id") or "") == rid), None)
        if not target_rep:
          raise ValueError(f"AI report not found: {rid}")
        qs = parse_qs(urlparse(self.path).query)
        wait_sync = (qs.get("wait") or ["0"])[0] in ("1", "true", "yes")
        if wait_sync:
          rep_out, rev = self.server.ai_mgr.translate_sync(target_rep, target_language=target_lang)
          cur_rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
          self._send_json_with_vault_bytes(
              HTTPStatus.OK,
              {
                  "ok": True,
                  "analyzing": False,
                  "report": rep_out,
                  "rev": rev or cur_rev,
                  "ai": self.server.ai_mgr.public_status(),
              },
              vault_bytes,
          )
        else:
          started, st = self.server.ai_mgr.start_translate_async(target_rep, target_language=target_lang)
          self._send_json(HTTPStatus.ACCEPTED, {
              "ok": True,
              "started": started,
              "analyzing": True,
              "rev": self.server.vault_store.rev(),
              "ai": st,
          })
      except (ValueError, AIApiError) as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "ai": self.server.ai_mgr.public_status(),
        })
      return

    if path == "/api/trading/ai-report/delete":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict) or not payload.get("id"):
          raise ValueError("Missing report id")
        removed, rev = self.server.vault_store.delete_ai_trading_report(str(payload["id"]))
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {"ok": True, "removed": removed, "rev": rev},
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/account/clear":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict) or not payload.get("accountId"):
          raise ValueError("Missing accountId")
        target_aid = str(payload["accountId"])
        _, snap_before = self.server.vault_store.snapshot()
        cleared_acct = (snap_before.get("accounts") or {}).get(target_aid)
        plaid_item_id = str(cleared_acct.get("plaidItemId") or "") if isinstance(cleared_acct, dict) else ""
        summary, rev = self.server.vault_store.clear_account_data(
            target_aid,
            remove_account=bool(payload.get("removeAccount", False)),
        )
        if plaid_item_id:
          self.server.plaid_mgr.reset_item_cursor(plaid_item_id)
        _, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {"ok": True, "cleared": summary, "rev": rev},
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/backup/export":
      try:
        _, vault_snap = self.server.vault_store.snapshot()
        bundle = {
            "bundleType": "mynetworth_full_backup_v1",
            "exportedAt": _now_iso(),
            "vault": vault_snap,
            "snaptradeConfig": self.server.snaptrade_mgr.export_raw_config(),
            "plaidConfig": self.server.plaid_mgr.export_raw_config(),
            "aiConfig": self.server.ai_mgr.export_raw_config(),
            "gdriveConfig": self.server.gdrive_mgr.export_raw_config(),
            "wifiSyncConfig": self.server.wifi_mgr.export_raw_config(),
            "githubSyncConfig": self.server.github_mgr.export_raw_config(),
        }
        self._send_json(HTTPStatus.OK, {"ok": True, "backup": bundle})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/backup/restore":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          raise ValueError("Expected JSON backup object")
        restored_vault = False
        restored_snaptrade = False
        restored_plaid = False
        restored_ai = False
        restored_gdrive = False
        restored_wifi = False
        restored_github = False
        vault_obj = payload.get("vault") if isinstance(payload.get("vault"), dict) else (
            payload if "accounts" in payload else None
        )
        if isinstance(vault_obj, dict):
          self.server.vault_store.replace_or_update({"replaceFull": True, "vault": vault_obj})
          self.server.ext_quote_mgr.sync_from_vault_settings()
          restored_vault = True
        st_cfg = payload.get("snaptradeConfig")
        if isinstance(st_cfg, dict) and st_cfg.get("clientId") and st_cfg.get("consumerKey"):
          self.server.snaptrade_mgr.import_raw_config(st_cfg)
          restored_snaptrade = True
        pl_cfg = payload.get("plaidConfig")
        if isinstance(pl_cfg, dict) and (pl_cfg.get("clientId") or pl_cfg.get("items")):
          self.server.plaid_mgr.import_raw_config(pl_cfg)
          restored_plaid = True
        ai_cfg = payload.get("aiConfig")
        if isinstance(ai_cfg, dict) and ai_cfg.get("provider"):
          self.server.ai_mgr.import_raw_config(ai_cfg)
          restored_ai = True
        gd_cfg = payload.get("gdriveConfig")
        if isinstance(gd_cfg, dict) and (gd_cfg.get("clientId") or gd_cfg.get("refreshToken")):
          self.server.gdrive_mgr.import_raw_config(gd_cfg)
          restored_gdrive = True
        wf_cfg = payload.get("wifiSyncConfig")
        if isinstance(wf_cfg, dict) and (wf_cfg.get("passphrase") or wf_cfg.get("peerUrl") or wf_cfg.get("hostEnabled")):
          self.server.wifi_mgr.import_raw_config(wf_cfg)
          restored_wifi = True
        gh_cfg = payload.get("githubSyncConfig")
        if isinstance(gh_cfg, dict) and (gh_cfg.get("owner") and gh_cfg.get("repo") and gh_cfg.get("token")):
          self.server.github_mgr.import_raw_config(gh_cfg)
          restored_github = True
        if not (restored_vault or restored_snaptrade or restored_plaid or restored_ai or restored_gdrive or restored_wifi or restored_github):
          raise ValueError("Backup JSON does not contain a valid vault, SnapTrade, Plaid, AI, Google Drive, Home Wi-Fi, or GitHub configuration.")
        rev, vault_bytes = self.server.vault_store.snapshot_json_bytes()
        self._send_json_with_vault_bytes(
            HTTPStatus.OK,
            {
                "ok": True,
                "rev": rev,
                "restoredVault": restored_vault,
                "restoredSnapTrade": restored_snaptrade,
                "restoredPlaid": restored_plaid,
                "restoredAI": restored_ai,
                "restoredGDrive": restored_gdrive,
                "restoredWifiSync": restored_wifi,
                "restoredGitHubSync": restored_github,
                "snaptrade": self.server.snaptrade_mgr.public_status(),
                "plaid": self.server.plaid_mgr.public_status(),
                "ai": self.server.ai_mgr.public_status(),
                "gdrive": self.server.gdrive_mgr.public_status(),
                "wifiSync": self.server.wifi_mgr.public_status(),
                "githubSync": self.server.github_mgr.public_status(),
            },
            vault_bytes,
        )
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
      return

    if path == "/api/android/update/check":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
          payload = {}
        v_code = int(payload.get("versionCode") or 0)
        v_name = str(payload.get("versionName") or "").strip()
        qs = parse_qs(urlparse(self.path).query)
        run_async = (qs.get("async") or ["0"])[0] in ("1", "true", "yes")
        if run_async:
          st = self.server.app_updater.start_check_async(version_code=v_code, version_name=v_name)
          self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "appUpdate": st})
        else:
          st = self.server.app_updater.check_for_update(version_code=v_code, version_name=v_name)
          self._send_json(HTTPStatus.OK, {"ok": True, "appUpdate": st})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "appUpdate": self.server.app_updater.public_status(),
        })
      return

    if path == "/api/android/update/download":
      try:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if isinstance(payload, dict):
          v_code = int(payload.get("versionCode") or 0)
          v_name = str(payload.get("versionName") or "").strip()
          if v_code or v_name:
            self.server.app_updater.set_installed_version(version_code=v_code, version_name=v_name)
        st = self.server.app_updater.start_download_async()
        self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "appUpdate": st})
      except Exception as exc:
        self._send_json(HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": str(exc),
            "appUpdate": self.server.app_updater.public_status(),
        })
      return

    if path == "/api/android/update/cancel":
      st = self.server.app_updater.cancel_download()
      self._send_json(HTTPStatus.OK, {"ok": True, "appUpdate": st})
      return

    if path == "/api/reset":
      rev = self.server.vault_store.reset()
      _, vault = self.server.vault_store.snapshot()
      self._send_json(HTTPStatus.OK, {
          "ok": True,
          "rev": rev,
          "vault": vault,
          "watcher": self.server.watcher.status(),
      })
      return

    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})


def create_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    html_path: Path = DEFAULT_HTML,
    vault_path: Path = DEFAULT_VAULT,
    imports_dir: Path = DEFAULT_IMPORTS,
    archive_dir: Path = DEFAULT_ARCHIVE,
    snaptrade_config_path: Path = DEFAULT_SNAPTRADE_CFG,
    snaptrade_base_url: str = DEFAULT_SNAPTRADE_BASE_URL,
    plaid_config_path: Path | None = None,
    plaid_base_url: str | None = None,
    ai_config_path: Path | None = None,
    ai_invoker: object = None,
    gdrive_config_path: Path | None = None,
    gdrive_client: GoogleDriveClient | None = None,
    gdrive_kdf_iterations: int | None = None,
    wifi_config_path: Path | None = None,
    wifi_bind_host: str = "0.0.0.0",
    wifi_discovery_port: int | None = None,
    wifi_enable_discovery_socket: bool = True,
    wifi_kdf_iterations: int | None = None,
    github_config_path: Path | None = None,
    github_client: GitHubContentsClient | None = None,
    github_kdf_iterations: int | None = None,
    fed_cache_path: Path | None = None,
    fed_fetcher: object = None,
    watch_downloads: bool = False,
    watch_interval: float = 5.0,
    quote_fetcher: object = None,
    fixed_asset_fetcher: object = None,
    fixed_asset_stream_opener: object = None,
    android_mode: bool = False,
    app_version_code: int = 0,
    app_version_name: str = "",
    app_update_repo: str = DEFAULT_GITHUB_REPO,
    app_update_client: GitHubReleaseUpdaterClient | None = None,
) -> NetWorthServer:
  store = VaultStore(vault_path)
  _, init_vault = store.snapshot()
  saved_watch_dl = False if android_mode else bool((init_vault.get("settings") or {}).get("watchDownloads", False))
  saved_extra = [] if android_mode else ((init_vault.get("settings") or {}).get("watchDirs") or [])
  extra_paths: list[Path] = []
  for p in saved_extra:
    if isinstance(p, str) and p.strip():
      try:
        extra_paths.append(Path(p).expanduser())
      except (RuntimeError, OSError):
        pass
  watcher = FidelityFolderWatcher(
      imports_dir=imports_dir,
      archive_dir=archive_dir,
      on_parsed=lambda parsed: store.ingest_parsed(parsed)[0],
      watch_downloads=bool((not android_mode) and (watch_downloads or saved_watch_dl)),
      extra_dirs=extra_paths,
      interval_sec=watch_interval,
  )
  def _on_snaptrade_synced(parsed: dict[str, object]) -> tuple[dict[str, object], int]:
    summary, rev = store.ingest_parsed(parsed)
    # If delayed Fidelity CSV accounts were preserved, refresh live quotes for any
    # Fidelity-only tickers not already present in the SnapTrade response.
    if summary.get("preservedCsvAccounts") and quote_fetcher is not None:
      try:
        _, rev = store.enrich_market_quotes(quote_fetcher, force=False)
      except Exception:
        pass
    return (summary, rev)

  snaptrade_mgr = SnapTradeManager(
      config_path=snaptrade_config_path,
      on_synced=_on_snaptrade_synced,
      base_url=snaptrade_base_url,
  )
  eff_plaid_cfg = plaid_config_path or (vault_path.resolve().parent / "plaid_config.json")
  plaid_mgr = PlaidManager(
      config_path=eff_plaid_cfg,
      on_synced=lambda parsed: store.ingest_parsed(parsed),
      base_url=plaid_base_url,
  )
  eff_fed_cache = fed_cache_path or (vault_path.resolve().parent / "fed_benchmarks.json")
  fed_mgr = FedBenchmarkManager(
      cache_path=eff_fed_cache,
      fetcher=fed_fetcher,  # type: ignore[arg-type]
  )
  eff_ai_cfg = ai_config_path or (vault_path.resolve().parent / "ai_config.json")
  ai_mgr = AIConfigManager(
      config_path=eff_ai_cfg,
      on_report_saved=store.save_ai_trading_report,
      on_translation_saved=store.save_ai_trading_report_translation,
      ai_invoker=ai_invoker,  # type: ignore[arg-type]
      android_mode=android_mode,
  )
  eff_gdrive_cfg = gdrive_config_path or (vault_path.resolve().parent / "gdrive_sync_config.json")
  gd_kwargs: dict[str, object] = {
      "config_path": eff_gdrive_cfg,
      "vault_store": store,
      "backup_dir": vault_path.resolve().parent / "backups",
      "client": gdrive_client,
      "config_providers": {
          "snaptrade": snaptrade_mgr,
          "plaid": plaid_mgr,
          "ai": ai_mgr,
      },
      "android_mode": android_mode,
  }
  if gdrive_kdf_iterations is not None:
    gd_kwargs["kdf_iterations"] = int(gdrive_kdf_iterations)
  gdrive_mgr = GDriveSyncManager(**gd_kwargs)  # type: ignore[arg-type]
  eff_wifi_cfg = wifi_config_path or (vault_path.resolve().parent / "wifi_sync_config.json")
  wf_kwargs: dict[str, object] = {
      "config_path": eff_wifi_cfg,
      "vault_store": store,
      "backup_dir": vault_path.resolve().parent / "backups",
      "config_providers": {
          "snaptrade": snaptrade_mgr,
          "plaid": plaid_mgr,
          "ai": ai_mgr,
      },
      "android_mode": android_mode,
      "bind_host": wifi_bind_host,
      "enable_discovery_socket": wifi_enable_discovery_socket,
  }
  if wifi_discovery_port is not None:
    wf_kwargs["discovery_port"] = int(wifi_discovery_port)
  if wifi_kdf_iterations is not None:
    wf_kwargs["kdf_iterations"] = int(wifi_kdf_iterations)
  wifi_mgr = WifiSyncManager(**wf_kwargs)  # type: ignore[arg-type]
  eff_github_cfg = github_config_path or (vault_path.resolve().parent / "github_sync_config.json")
  gh_kwargs: dict[str, object] = {
      "config_path": eff_github_cfg,
      "vault_store": store,
      "backup_dir": vault_path.resolve().parent / "backups",
      "client": github_client,
      "config_providers": {
          "snaptrade": snaptrade_mgr,
          "plaid": plaid_mgr,
          "ai": ai_mgr,
      },
      "android_mode": android_mode,
  }
  if github_kdf_iterations is not None:
    gh_kwargs["kdf_iterations"] = int(github_kdf_iterations)
  github_mgr = GitHubSyncManager(**gh_kwargs)  # type: ignore[arg-type]
  app_updater = AndroidAppUpdateManager(
      updates_dir=vault_path.resolve().parent / "updates",
      repo=app_update_repo,
      current_version_code=app_version_code,
      current_version_name=app_version_name,
      android_mode=android_mode,
      client=app_update_client,
  )
  store.add_on_change(gdrive_mgr.notify_local_change)
  store.add_on_change(wifi_mgr.notify_local_change)
  store.add_on_change(github_mgr.notify_local_change)
  return NetWorthServer(
      (host, port),
      html_path=html_path,
      vault_store=store,
      watcher=watcher,
      archive_dir=archive_dir,
      snaptrade_mgr=snaptrade_mgr,
      plaid_mgr=plaid_mgr,
      fed_mgr=fed_mgr,
      ai_mgr=ai_mgr,
      gdrive_mgr=gdrive_mgr,
      wifi_mgr=wifi_mgr,
      github_mgr=github_mgr,
      app_updater=app_updater,
      quote_fetcher=quote_fetcher,
      fixed_asset_fetcher=fixed_asset_fetcher,
      fixed_asset_stream_opener=fixed_asset_stream_opener,
      android_mode=android_mode,
  )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  p = argparse.ArgumentParser(description="Run local MyNetWorth server + SnapTrade multi-institution sync & auto-ingest watcher")
  p.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default 127.0.0.1)")
  p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default 8780)")
  p.add_argument("--vault", type=Path, default=DEFAULT_VAULT, help="Vault JSON path")
  p.add_argument("--snaptrade-config", type=Path, default=DEFAULT_SNAPTRADE_CFG, help="SnapTrade local 0600 credentials JSON path")
  p.add_argument("--plaid-config", type=Path, default=DEFAULT_PLAID_CFG, help="Plaid local 0600 credentials JSON path")
  p.add_argument("--ai-config", type=Path, default=DEFAULT_AI_CFG, help="AI provider local 0600 config JSON path")
  p.add_argument("--gdrive-config", type=Path, default=DEFAULT_GDRIVE_CFG, help="Google Drive encrypted sync local 0600 config JSON path")
  p.add_argument("--wifi-config", type=Path, default=DEFAULT_WIFI_CFG, help="Direct Home Wi-Fi encrypted sync local 0600 config JSON path")
  p.add_argument("--github-config", type=Path, default=DEFAULT_GITHUB_CFG, help="GitHub private-repo encrypted sync local 0600 config JSON path")
  p.add_argument("--imports", type=Path, default=DEFAULT_IMPORTS, help="Watched imports folder")
  p.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE, help="Archived statement PDF folder")
  p.add_argument("--watch-downloads", action="store_true", help="Also watch ~/Downloads for brokerage/bank CSV & Statement PDF exports")
  p.add_argument("--rebuild", action="store_true", help="Rebuild networth_dashboard.html before serving")
  p.add_argument("--open", action="store_true", help="Open dashboard in default browser")
  return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  args = parse_args(argv)
  if args.rebuild or not DEFAULT_HTML.is_file():
    build_html(DEFAULT_HTML)

  srv = create_server(
      host=args.host,
      port=args.port,
      html_path=DEFAULT_HTML,
      vault_path=args.vault,
      imports_dir=args.imports,
      archive_dir=args.archive,
      snaptrade_config_path=args.snaptrade_config,
      plaid_config_path=args.plaid_config,
      ai_config_path=args.ai_config,
      gdrive_config_path=args.gdrive_config,
      wifi_config_path=args.wifi_config,
      github_config_path=args.github_config,
      watch_downloads=args.watch_downloads,
      quote_fetcher=fetch_market_quotes,
  )
  srv.watcher.start()
  srv.snaptrade_mgr.start_auto_sync()
  srv.plaid_mgr.start_auto_sync()
  srv.fed_mgr.start_auto_refresh()
  srv.ext_quote_mgr.start_auto_sync()
  srv.gdrive_mgr.start_auto_sync()
  srv.wifi_mgr.start_auto_sync()
  srv.github_mgr.start_auto_sync()
  threading.Thread(
      target=lambda: srv.vault_store.enrich_market_quotes(fetch_market_quotes, force=False),
      name="startup-quote-enricher",
      daemon=True,
  ).start()
  url = f"http://{args.host}:{srv.server_address[1]}/"
  st_stat = srv.snaptrade_mgr.public_status()
  pl_stat = srv.plaid_mgr.public_status()
  gd_stat = srv.gdrive_mgr.public_status()
  wf_stat = srv.wifi_mgr.public_status()
  gh_stat = srv.github_mgr.public_status()
  fed_stat = srv.fed_mgr.public_meta()
  print(f"MyNetWorth running at {url}")
  print(f"  Vault:     {args.vault.resolve()}")
  print(f"  SnapTrade: {'Configured (user=' + st_stat['userId'] + ')' if st_stat['registered'] else 'Not configured (click Sync Accounts in UI)'}")
  print(f"  Plaid:     {'Configured (' + str(pl_stat['linkedItemsCount']) + ' linked bank(s), env=' + pl_stat['env'] + ')' if pl_stat['configured'] else 'Not configured (Plaid Trial tab in Sync Accounts)'}")
  print(f"  CloudSync: {'Connected (' + (gd_stat['userEmail'] or 'Google Drive') + ')' if gd_stat['ready'] else 'Not configured (Cloud Sync tab in Sync Accounts)'}")
  print(f"  GitHub:    {'Ready (' + gh_stat['fullRepo'] + ')' if gh_stat['ready'] else 'Not configured (GitHub Sync tab in Sync Accounts)'}")
  print(f"  WiFiSync:  {'Listening on ' + ', '.join(wf_stat['lanUrls'][:2]) if wf_stat['hostListening'] else ('Peer ' + wf_stat['peerUrl'] if wf_stat['peerReady'] else 'Off (Home Wi-Fi Sync tab in Sync Accounts)')}")
  print(f"  Fed Data:  {fed_stat['scfYear']} SCF + {fed_stat['dfaQuarter']} DFA (auto-checks federalreserve.gov weekly)")
  print(f"  Imports:   {args.imports.resolve()} (auto-watch ON)")
  if srv.watcher.status()["watchDownloads"]:
    print(f"  Downloads watch: ON ({Path.home() / 'Downloads'})")
  if args.open:
    webbrowser.open(url)
  try:
    srv.serve_forever()
  except KeyboardInterrupt:
    print("\nShutting down MyNetWorth server...")
  finally:
    srv.github_mgr.stop_auto_sync()
    srv.wifi_mgr.stop_auto_sync()
    srv.gdrive_mgr.stop_auto_sync()
    srv.ext_quote_mgr.stop_auto_sync()
    srv.fed_mgr.stop_auto_refresh()
    srv.plaid_mgr.stop_auto_sync()
    srv.snaptrade_mgr.stop_auto_sync()
    srv.watcher.stop()
    srv.server_close()
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
