"""Institutional-grade trading analytics, style profiling & net-worth-aware risk engine.

Computes deterministic quantitative trading metrics for any period (last week, last
month, previous calendar month, last quarter, previous quarter, YTD, last year,
previous calendar year, all time, or custom start/end dates) using full-history
FIFO carry-in lot matching so trades opened before the window and closed inside
the window are measured accurately.

Crucially evaluates every trading risk metric relative to the user's Total Net Worth
(liquid net worth, cash reserve, leveraged/inverse ETF exposure, single-trade size
as % of Net Worth, drawdown % of Net Worth, 95% VaR/CVaR % of Net Worth, HHI
concentration, and tax-bucket turnover efficiency).
"""

from __future__ import annotations

from collections import defaultdict
import datetime as dt
import json
import math
import re
from typing import Any

from py.state_schema import (
    CRYPTO_SYMBOLS,
    MONEY_MARKET_SYMBOLS,
    OPTION_SYMBOL_RE,
    classify_asset_class,
    resolve_holding_asset_class,
)

# Well-known 2x / 3x leveraged & inverse ETFs (checked alongside description keywords)
LEVERAGED_INVERSE_ETF_LEVERAGE: dict[str, tuple[float, bool]] = {
    # (abs_leverage_factor, is_inverse)
    "TQQQ": (3.0, False), "SQQQ": (3.0, True), "QLD": (2.0, False), "QID": (2.0, True),
    "SOXL": (3.0, False), "SOXS": (3.0, True), "USD": (1.0, False),
    "UPRO": (3.0, False), "SPXL": (3.0, False), "SPXS": (3.0, True), "SPXU": (3.0, True),
    "SSO": (2.0, False), "SDS": (2.0, True), "SH": (1.0, True), "SPDN": (1.0, True),
    "TNA": (3.0, False), "TZA": (3.0, True), "UDOW": (3.0, False), "SDOW": (3.0, True),
    "LABU": (3.0, False), "LABD": (3.0, True), "FNGU": (3.0, False), "FNGD": (3.0, True),
    "YINN": (3.0, False), "YANG": (3.0, True), "BOIL": (2.0, False), "KOLD": (2.0, True),
    "UVXY": (1.5, False), "SVXY": (0.5, True), "SVIX": (1.0, True), "UVIX": (2.0, False),
    "BITU": (2.0, False), "BITX": (2.0, False), "SBIT": (2.0, True), "BITI": (1.0, True),
    "ETHT": (2.0, False), "ETHU": (2.0, False), "ETHD": (2.0, True), "SETH": (1.0, True),
    "TSLL": (2.0, False), "TSLT": (2.0, False), "TSLZ": (2.0, True), "TSLQ": (2.0, True), "TSDD": (2.0, True),
    "NVDL": (2.0, False), "NVDX": (2.0, False), "NVDD": (1.0, True), "NVD": (2.0, True), "NVDS": (1.5, True),
    "CONL": (2.0, False), "CONI": (2.0, True), "MSTU": (2.0, False), "MSTX": (2.0, False), "MSTZ": (2.0, True),
    "TMF": (3.0, False), "TMV": (3.0, True), "TBT": (2.0, True),
    "NUGT": (2.0, False), "DUST": (2.0, True), "JNUG": (2.0, False), "JDST": (2.0, True),
    "AGQ": (2.0, False), "ZSL": (2.0, True), "UCO": (2.0, False), "SCO": (2.0, True),
    "FAS": (3.0, False), "FAZ": (3.0, True), "TECL": (3.0, False), "TECS": (3.0, True),
    "CWEB": (2.0, False), "KOLD": (2.0, True),
}

# Pairs of bull/bear ETFs tracking the same underlying (detects rapid directional flips)
BULL_BEAR_FAMILY: dict[str, tuple[str, int]] = {
    "ETHT": ("ETH", 1), "ETHU": ("ETH", 1), "ETHA": ("ETH", 1), "FETH": ("ETH", 1), "ETHD": ("ETH", -1), "SETH": ("ETH", -1),
    "BITU": ("BTC", 1), "BITX": ("BTC", 1), "IBIT": ("BTC", 1), "FBTC": ("BTC", 1), "SBIT": ("BTC", -1), "BITI": ("BTC", -1),
    "TQQQ": ("NDX", 1), "QLD": ("NDX", 1), "QQQ": ("NDX", 1), "SQQQ": ("NDX", -1), "QID": ("NDX", -1),
    "SOXL": ("SOX", 1), "SOXX": ("SOX", 1), "SOXS": ("SOX", -1),
    "UPRO": ("SPX", 1), "SPXL": ("SPX", 1), "SSO": ("SPX", 1), "SPY": ("SPX", 1), "VOO": ("SPX", 1),
    "SPXS": ("SPX", -1), "SPXU": ("SPX", -1), "SDS": ("SPX", -1), "SH": ("SPX", -1), "SPDN": ("SPX", -1),
    "TSLL": ("TSLA", 1), "TSLT": ("TSLA", 1), "TSLA": ("TSLA", 1), "TSLZ": ("TSLA", -1), "TSLQ": ("TSLA", -1), "TSDD": ("TSLA", -1),
    "NVDL": ("NVDA", 1), "NVDX": ("NVDA", 1), "NVDA": ("NVDA", 1), "NVD": ("NVDA", -1), "NVDD": ("NVDA", -1), "NVDS": ("NVDA", -1),
    "YINN": ("CHINA", 1), "FXI": ("CHINA", 1), "YANG": ("CHINA", -1),
    "TNA": ("RUT", 1), "IWM": ("RUT", 1), "TZA": ("RUT", -1),
    "LABU": ("BIOTECH", 1), "LABD": ("BIOTECH", -1),
    "MSTU": ("MSTR", 1), "MSTX": ("MSTR", 1), "MSTR": ("MSTR", 1), "MSTZ": ("MSTR", -1),
}

_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def detect_leverage_profile(symbol: str, description: str = "") -> tuple[float, bool]:
  """Return (abs_leverage_factor, is_inverse) for a ticker or ETF description."""
  sym = str(symbol or "").strip().upper()
  if sym in LEVERAGED_INVERSE_ETF_LEVERAGE and sym != "USD":
    return LEVERAGED_INVERSE_ETF_LEVERAGE[sym]
  desc = str(description or "").upper()
  is_inv = any(k in desc for k in ("ULTRASHORT", "INVERSE", "BEAR ", "SHORT ", "-1X", "-2X", "-3X"))
  m_lev = re.search(r"\b([23])X\b", desc)
  if m_lev:
    return (float(m_lev.group(1)), is_inv)
  if "1.5X" in desc:
    return (1.5, is_inv)
  if "ULTRA " in desc or "ULTRASHORT" in desc or "LEVERAGED" in desc:
    return (2.0, is_inv)
  if is_inv:
    return (1.0, True)
  return (1.0, False)


def resolve_analysis_period(
    preset: str = "1M",
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    today: dt.date | None = None,
) -> tuple[str, str, str]:
  """Resolve `(start_iso, end_iso, label)` for standard or custom trading analysis windows."""
  ref = today or dt.date.today()
  p = str(preset or "1M").strip().upper()

  if p == "CUSTOM" and start_date and end_date:
    s = str(start_date).strip()[:10]
    e = str(end_date).strip()[:10]
    try:
      sd = dt.date.fromisoformat(s)
      ed = dt.date.fromisoformat(e)
      if sd > ed:
        sd, ed = ed, sd
      return (sd.isoformat(), ed.isoformat(), f"Custom ({sd.isoformat()} to {ed.isoformat()})")
    except ValueError:
      pass

  if p == "7D":
    sd = ref - dt.timedelta(days=7)
    return (sd.isoformat(), ref.isoformat(), "Last 7 Days")
  if p == "1M":
    sd = ref - dt.timedelta(days=30)
    return (sd.isoformat(), ref.isoformat(), "Last Month (30D)")
  if p == "PREV_M":
    first_this = ref.replace(day=1)
    last_prev = first_this - dt.timedelta(days=1)
    first_prev = last_prev.replace(day=1)
    return (first_prev.isoformat(), last_prev.isoformat(), f"Previous Month ({first_prev.strftime('%b %Y')})")
  if p == "3M":
    sd = ref - dt.timedelta(days=90)
    return (sd.isoformat(), ref.isoformat(), "Last Quarter (90D)")
  if p == "PREV_Q":
    q = (ref.month - 1) // 3  # 0..3
    if q == 0:
      pq_year, pq_num = ref.year - 1, 4
    else:
      pq_year, pq_num = ref.year, q
    sm = (pq_num - 1) * 3 + 1
    sd = dt.date(pq_year, sm, 1)
    if pq_num == 4:
      ed = dt.date(pq_year, 12, 31)
    else:
      ed = dt.date(pq_year, sm + 3, 1) - dt.timedelta(days=1)
    return (sd.isoformat(), ed.isoformat(), f"Previous Quarter (Q{pq_num} {pq_year})")
  if p == "YTD":
    sd = dt.date(ref.year, 1, 1)
    return (sd.isoformat(), ref.isoformat(), f"Year to Date ({ref.year})")
  if p == "1Y":
    sd = ref - dt.timedelta(days=365)
    return (sd.isoformat(), ref.isoformat(), "Last Year (365D)")
  if p == "PREV_Y":
    py = ref.year - 1
    return (f"{py}-01-01", f"{py}-12-31", f"Previous Year ({py})")
  if p == "ALL":
    return ("1900-01-01", ref.isoformat(), "All Time")

  sd = ref - dt.timedelta(days=30)
  return (sd.isoformat(), ref.isoformat(), "Last Month (30D)")


def _normalize_trading_tax_bucket(raw: Any) -> str:
  bk = str(raw or "").strip() or "other"
  return "taxable" if bk == "cash" else bk


def _filter_scoped_account_ids(
    accounts: dict[str, dict[str, Any]],
    scope: dict[str, Any] | None,
) -> tuple[set[str], str]:
  all_ids = set(accounts.keys())
  if not isinstance(scope, dict):
    return (all_ids, "All Accounts")
  kind = str(scope.get("kind") or "all").strip().lower()
  val = str(scope.get("value") or "all").strip()
  lbl = str(scope.get("label") or "").strip()
  if kind == "all" or not val or val == "all":
    return (all_ids, "All Accounts")
  if kind == "account":
    matched = {aid for aid in all_ids if aid == val}
    name = (accounts.get(val) or {}).get("name") or val
    return (matched or all_ids, lbl or str(name))
  if kind == "institution":
    low = val.lower()
    matched = {aid for aid, a in accounts.items() if str(a.get("institution") or "").strip().lower() == low}
    return (matched, lbl or val)
  if kind == "bucket":
    matched = {aid for aid, a in accounts.items() if str(a.get("taxBucket") or "") == val}
    return (matched, lbl or val)
  if kind == "trading_bucket":
    matched = {aid for aid, a in accounts.items() if _normalize_trading_tax_bucket(a.get("taxBucket")) == val}
    return (matched, lbl or val)
  return (all_ids, "All Accounts")


def _safe_float(v: Any, default: float = 0.0) -> float:
  if v is None or v == "":
    return default
  try:
    f = float(v)
    return f if math.isfinite(f) else default
  except (TypeError, ValueError):
    return default


def _percentile(sorted_vals: list[float], pct: float) -> float:
  if not sorted_vals:
    return 0.0
  if len(sorted_vals) == 1:
    return sorted_vals[0]
  idx = (pct / 100.0) * (len(sorted_vals) - 1)
  lo = int(math.floor(idx))
  hi = int(math.ceil(idx))
  if lo == hi:
    return sorted_vals[lo]
  frac = idx - lo
  return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _is_non_security_sym(sym: str) -> bool:
  s = sym.strip().upper()
  return (not s) or (s in MONEY_MARKET_SYMBOLS) or s in ("CASH", "USD", "CORE", "PENDING") or s.startswith("FDIC")


def _compute_portfolio_nw_series(
    accounts: dict[str, dict[str, Any]],
    balance_history: list[dict[str, Any]],
    start_date: str,
    end_date: str,
    *,
    include_fixed_assets: bool = True,
) -> list[tuple[str, float]]:
  """Reconstruct carry-forward daily Total Net Worth series across [start_date, end_date]."""
  eligible_ids = {
      aid for aid, a in accounts.items()
      if include_fixed_assets or not str(aid).startswith("FA_")
  }
  by_date: dict[str, dict[str, float]] = defaultdict(dict)
  for pt in balance_history or []:
    if not isinstance(pt, dict):
      continue
    d = str(pt.get("date") or "")[:10]
    aid = str(pt.get("accountId") or "")
    if not d or d > end_date or aid not in eligible_ids:
      continue
    bal = pt.get("balance")
    if bal is not None:
      by_date[d][aid] = _safe_float(bal)
  for aid in eligible_ids:
    a = accounts[aid]
    ad = str(a.get("asOf") or "")[:10]
    if ad and ad <= end_date and a.get("currentValue") is not None:
      by_date[ad][aid] = _safe_float(a.get("currentValue"))

  if not by_date:
    return []

  running: dict[str, float] = {}
  series: list[tuple[str, float]] = []
  for d in sorted(by_date.keys()):
    running.update(by_date[d])
    if d >= start_date:
      series.append((d, round(sum(running.values()), 2)))
  return series


def _infer_trading_style(
    *,
    closed_trades: int,
    raw_fills: int,
    trades_per_week: float,
    day_trade_pct: float,
    short_swing_pct: float,
    swing_pct: float,
    long_term_pct: float,
    lev_vol_pct: float,
    crypto_vol_pct: float,
    options_trade_pct: float,
    turnover_annualized: float,
    avg_pos_pct_nw: float,
) -> tuple[str, list[str]]:
  """Infer primary trading style label and concise trait tags."""
  if raw_fills == 0 and closed_trades == 0:
    return ("Passive / Buy-and-Hold (No Trades in Period)", ["Inactive Period"])

  tags: list[str] = []
  if lev_vol_pct >= 50.0:
    tags.append("Leveraged / Inverse ETF Heavy")
  elif lev_vol_pct >= 20.0:
    tags.append("Tactical Leveraged ETFs")
  if crypto_vol_pct >= 30.0:
    tags.append("Crypto-Beta Focused")
  if options_trade_pct >= 20.0:
    tags.append("Options Active")
  if avg_pos_pct_nw >= 15.0:
    tags.append("High-Conviction Sizing")
  elif avg_pos_pct_nw >= 7.0:
    tags.append("Concentrated Sizing")
  elif avg_pos_pct_nw > 0:
    tags.append("Diversified Sizing")
  if turnover_annualized >= 12.0:
    tags.append("Very High Turnover")
  elif turnover_annualized >= 4.0:
    tags.append("High Turnover")

  if closed_trades == 0:
    return ("Accumulation / Rebalancing (No Closed Round-Trips)", tags or ["Position Building"])
  if day_trade_pct >= 45.0:
    primary = "Active Intraday / Day Trader"
  elif (day_trade_pct + short_swing_pct) >= 60.0 and lev_vol_pct >= 40.0:
    primary = "Tactical Leveraged Swing Trader"
  elif (day_trade_pct + short_swing_pct) >= 55.0:
    primary = "Short-Term Swing Trader"
  elif (short_swing_pct + swing_pct) >= 55.0:
    primary = "Multi-Week Swing Trader"
  elif long_term_pct >= 50.0 or trades_per_week < 0.5:
    primary = "Position Trader / Long-Term Investor"
  else:
    primary = "Hybrid Tactical Trader"
  return (primary, tags)


def _canonical_activity_type(cat: str, action: str = "", *, is_order: bool = False) -> str:
  """Normalize brokerage transaction/order categories into a canonical activity type for daily aggregation."""
  act_up = str(action or "").upper()
  if "REALIZEDGAINLOSS" in act_up:
    return "EXCHANGE_REALIZED"
  if is_order:
    if "COVER" in act_up:
      return "COVER"
    if "SHORT" in act_up:
      return "SHORT"
    if "BUY" in act_up:
      return "BUY"
    return "SELL"
  c = str(cat or "").strip().lower()
  if c == "trade_buy":
    return "BUY"
  if c == "trade_sell":
    return "SELL"
  if c == "trade_short":
    return "SHORT"
  if c == "trade_cover":
    return "COVER"
  if c == "reinvestment":
    return "REINVESTMENT"
  return "BUY" if "BUY" in act_up else "SELL"


def _activity_sort_rank(activity_type: str) -> int:
  if activity_type in ("BUY", "COVER", "REINVESTMENT"):
    return 1
  if activity_type in ("SELL", "SHORT"):
    return 2
  return 3


def aggregate_trading_orders(
    fills: list[dict[str, Any]],
    *,
    risk_nw_base: float = 1.0,
) -> list[dict[str, Any]]:
  """Aggregate all trading fills/orders sharing `(date, symbol, activityType)` across all accounts
  (regardless of account type / tax bucket) into a single consolidated daily trade."""
  nw_denom = max(float(risk_nw_base or 0.0), 1.0)
  grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
  for f in fills:
    td = str(f.get("date") or "")[:10]
    sym = str(f.get("symbol") or "").strip().upper()
    atype = str(f.get("activityType") or _canonical_activity_type(str(f.get("category") or ""), str(f.get("side") or ""))).upper()
    if not td or not sym:
      continue
    key = (td, sym, atype)
    qty = abs(_safe_float(f.get("quantity")))
    notional = abs(_safe_float(f.get("notional")))
    fees = abs(_safe_float(f.get("fees")))
    mult = _safe_float(f.get("mult"), 100.0 if f.get("isOption") else 1.0)
    if mult <= 0.0:
      mult = 1.0
    g = grouped.get(key)
    if g is None:
      g = {
          "date": td,
          "symbol": sym,
          "description": str(f.get("description") or sym),
          "activityType": atype,
          "side": "BUY" if atype in ("BUY", "COVER", "REINVESTMENT") else "SELL",
          "quantity": 0.0,
          "notional": 0.0,
          "fees": 0.0,
          "mult": mult,
          "rawOrderCount": 0,
          "accountIds": set(),
          "leverage": _safe_float(f.get("leverage"), 1.0),
          "isInverse": bool(f.get("isInverse")),
          "isOption": bool(f.get("isOption")),
          "isCrypto": bool(f.get("isCrypto")),
          "unsettledCount": 0,
          "pnl": 0.0,
          "cost": 0.0,
          "proceeds": 0.0,
      }
      grouped[key] = g
    g["quantity"] += qty
    g["notional"] += notional
    g["fees"] += fees
    g["rawOrderCount"] += int(f.get("rawOrderCount") or 1)
    if f.get("accountId"):
      g["accountIds"].add(str(f["accountId"]))
    if f.get("isUnsettled"):
      g["unsettledCount"] += 1
    if not g["description"] or g["description"] == sym:
      cand_desc = str(f.get("description") or "")
      if cand_desc:
        g["description"] = cand_desc
    if atype == "EXCHANGE_REALIZED":
      g["pnl"] += _safe_float(f.get("pnl"))
      g["cost"] += _safe_float(f.get("cost"))
      g["proceeds"] += _safe_float(f.get("proceeds"))

  out: list[dict[str, Any]] = []
  for g in grouped.values():
    qty = round(g["quantity"], 6)
    notional = round(g["notional"], 2)
    fees = round(g["fees"], 2)
    mult = g["mult"]
    avg_px = round(notional / (qty * mult), 4) if (qty * mult) > 1e-9 else 0.0
    rec: dict[str, Any] = {
        "date": g["date"],
        "symbol": g["symbol"],
        "description": g["description"],
        "activityType": g["activityType"],
        "side": g["side"],
        "quantity": qty,
        "avgPrice": avg_px,
        "price": avg_px,
        "notional": notional,
        "pctOfNetWorth": round((notional / nw_denom) * 100.0, 2),
        "fees": fees,
        "mult": mult,
        "rawOrderCount": g["rawOrderCount"],
        "accountCount": len(g["accountIds"]),
        "leverage": g["leverage"],
        "isInverse": g["isInverse"],
        "isOption": g["isOption"],
        "isCrypto": g["isCrypto"],
        "isUnsettled": g["unsettledCount"] > 0 and g["unsettledCount"] == g["rawOrderCount"],
    }
    if g["activityType"] == "EXCHANGE_REALIZED":
      rec["pnl"] = round(g["pnl"], 2)
      rec["cost"] = round(g["cost"], 2)
      rec["proceeds"] = round(g["proceeds"], 2)
    out.append(rec)

  out.sort(key=lambda r: (r["date"], _activity_sort_rank(r["activityType"]), r["symbol"]))
  return out


def compute_trading_analysis_metrics(
    vault: dict[str, Any],
    *,
    preset: str = "1M",
    start_date: str | None = None,
    end_date: str | None = None,
    scope: dict[str, Any] | None = None,
    today: dt.date | None = None,
    aggregate_trades: bool = False,
) -> dict[str, Any]:
  """Compute comprehensive trading style, execution, behavioral & net-worth risk metrics."""
  agg_mode = bool(aggregate_trades)
  start_iso, end_iso, period_label = resolve_analysis_period(
      preset, start_date=start_date, end_date=end_date, today=today
  )
  accounts: dict[str, dict[str, Any]] = {
      str(k): v for k, v in (vault.get("accounts") or {}).items() if isinstance(v, dict)
  }
  settings = vault.get("settings") if isinstance(vault.get("settings"), dict) else {}
  inc_fa = bool(settings.get("includeFixedAssetsInNetWorth", True))

  # In aggregated account-type-agnostic mode, never restrict by tax bucket / account type
  eff_scope = scope
  if agg_mode and isinstance(scope, dict) and str(scope.get("kind") or "").strip().lower() in ("bucket", "trading_bucket"):
    eff_scope = {"kind": "all", "value": "all", "label": "All Accounts"}
  scoped_ids, scope_label = _filter_scoped_account_ids(accounts, eff_scope)

  # 1. Total Net Worth & Open Portfolio Risk Snapshot (ALWAYS considers Total Net Worth!)
  total_nw = 0.0
  liquid_nw = 0.0
  scoped_nw = 0.0
  cash_total = 0.0
  liabilities_total = 0.0
  fixed_assets_total = 0.0
  for aid, a in accounts.items():
    val = _safe_float(a.get("currentValue"))
    is_fa = str(aid).startswith("FA_")
    if is_fa:
      fixed_assets_total += val
      if inc_fa:
        total_nw += val
    else:
      total_nw += val
      liquid_nw += val
    if aid in scoped_ids:
      scoped_nw += val
    if a.get("taxBucket") == "liability" or val < 0:
      liabilities_total += abs(min(0.0, val))
    elif a.get("taxBucket") == "cash":
      cash_total += max(0.0, val)
    else:
      cash_total += max(0.0, _safe_float(a.get("cashValue")))

  total_nw = round(total_nw, 2)
  liquid_nw = round(liquid_nw, 2)
  scoped_nw = round(scoped_nw, 2)
  cash_total = round(cash_total, 2)
  liabilities_total = round(liabilities_total, 2)
  nw_denom = max(total_nw, liquid_nw, 1.0)

  # Open holdings risk analysis relative to Total Net Worth
  agg_holdings: dict[str, dict[str, Any]] = {}
  lev_open_val = 0.0
  inv_open_val = 0.0
  crypto_open_val = 0.0
  options_open_val = 0.0
  weighted_leverage_sum = 0.0
  vault_settings = vault.get("settings") if isinstance(vault.get("settings"), dict) else {}
  for p in vault.get("positions") or []:
    if not isinstance(p, dict):
      continue
    sym = str(p.get("symbol") or "").strip().upper()
    if _is_non_security_sym(sym):
      continue
    val = _safe_float(p.get("currentValue"))
    if val <= 0.0:
      continue
    desc = str(p.get("description") or sym)
    default_ac = str(p.get("assetClass") or classify_asset_class(sym, desc, str(p.get("holdingType") or "")))
    ac = resolve_holding_asset_class(sym, default_ac, vault_settings, str(p.get("accountId") or ""))
    if ac == "Cash & Core":
      continue
    lev, is_inv = detect_leverage_profile(sym, desc)
    is_opt = bool(OPTION_SYMBOL_RE.match(sym)) or ac == "Options"
    is_crypto = ac == "Crypto & Digital" or (sym in CRYPTO_SYMBOLS and ac == default_ac)
    if lev > 1.0 or is_inv:
      lev_open_val += val
    if is_inv:
      inv_open_val += val
    if is_crypto:
      crypto_open_val += val
    if is_opt:
      options_open_val += val
    weighted_leverage_sum += val * lev
    h = agg_holdings.setdefault(sym, {"symbol": sym, "value": 0.0, "leverage": lev, "isInverse": is_inv, "assetClass": ac})
    h["value"] = round(h["value"] + val, 2)

  sorted_holdings = sorted(agg_holdings.values(), key=lambda x: x["value"], reverse=True)
  weights = [h["value"] / nw_denom for h in sorted_holdings if h["value"] > 0]
  top1_pct = round((weights[0] * 100.0), 2) if weights else 0.0
  top3_pct = round((sum(weights[:3]) * 100.0), 2) if weights else 0.0
  top5_pct = round((sum(weights[:5]) * 100.0), 2) if weights else 0.0
  hhi = round(sum((w * 100.0) ** 2 for w in weights), 1)
  eff_positions = round(1.0 / sum(w * w for w in weights), 2) if sum(w * w for w in weights) > 1e-9 else 0.0
  implied_gross_leverage = round((weighted_leverage_sum + cash_total) / nw_denom, 2) if nw_denom > 1.0 else 1.0

  # Portfolio Net Worth trajectory & max drawdown over the selected period
  nw_series = _compute_portfolio_nw_series(
      accounts, vault.get("balanceHistory") or [], start_iso, end_iso, include_fixed_assets=inc_fa
  )
  period_start_nw = nw_series[0][1] if nw_series else total_nw
  period_end_nw = nw_series[-1][1] if nw_series else total_nw
  period_nw_change = round(period_end_nw - period_start_nw, 2)
  period_nw_ret_pct = round((period_nw_change / period_start_nw) * 100.0, 2) if period_start_nw > 1.0 else 0.0
  avg_period_nw = (
      round(sum(v for _, v in nw_series) / len(nw_series), 2)
      if nw_series else nw_denom
  )
  risk_nw_base = max(avg_period_nw, total_nw, 1.0)

  nw_peak = -1e18
  nw_max_dd = 0.0
  nw_max_dd_pct = 0.0
  dd_pct_sq_sum = 0.0
  for _, val in nw_series:
    if val > nw_peak:
      nw_peak = val
    dd = nw_peak - val
    dd_p = (dd / nw_peak) * 100.0 if nw_peak > 1.0 else 0.0
    dd_pct_sq_sum += dd_p * dd_p
    if dd > nw_max_dd:
      nw_max_dd = dd
    if dd_p > nw_max_dd_pct:
      nw_max_dd_pct = dd_p
  ulcer_index = round(math.sqrt(dd_pct_sq_sum / len(nw_series)), 2) if nw_series else 0.0

  # 2. Full-History Carry-In FIFO Round-Trips (up to end_iso) + Period Execution Activity
  exch_out_by_key: dict[tuple[str, str, str], list[float]] = {}
  raw_txs: list[dict[str, Any]] = []
  for t in (vault.get("transactions") or []):
    if not isinstance(t, dict) or t.get("isSweep"):
      continue
    aid = str(t.get("accountId") or "")
    td = str(t.get("date") or "")[:10]
    if aid not in scoped_ids or td > end_iso:
      continue
    act_up = str(t.get("action") or "").upper()
    sym_up = str(t.get("symbol") or "").strip().upper()
    if "EXCHANGEOUT" in act_up:
      rec = exch_out_by_key.setdefault((aid, td, sym_up), [0.0, 0.0])
      rec[0] += abs(_safe_float(t.get("quantity")))
      rec[1] += abs(_safe_float(t.get("amount")))
      continue
    if "REALIZEDGAINLOSS" in act_up:
      raw_txs.append(t)
      continue
    cat = str(t.get("category") or "")
    if (
        cat in ("trade_buy", "trade_sell", "trade_short", "trade_cover", "reinvestment", "corporate_action")
        and not _is_non_security_sym(sym_up)
        and abs(_safe_float(t.get("quantity"))) > 1e-8
    ):
      raw_txs.append(t)

  # Deterministic chronological order:
  # Same-day: corporate_action (0) -> buys/covers/reinvestments (1) -> sells/shorts (2) -> realizedGainLoss (3)
  def _fifo_sort_key(t: dict[str, Any]) -> tuple[str, int, str]:
    act_up = str(t.get("action") or "").upper()
    if "REALIZEDGAINLOSS" in act_up:
      rank = 3
    else:
      c = str(t.get("category") or "")
      rank = 0 if c == "corporate_action" else (1 if c in ("trade_buy", "trade_cover", "reinvestment") else 2)
    return (str(t.get("date") or "")[:10], rank, str(t.get("id") or ""))

  raw_txs.sort(key=_fifo_sort_key)

  # Pre-pair split corporate actions
  ca_by_ad: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
  for tx in raw_txs:
    if tx.get("category") == "corporate_action":
      ca_by_ad[(str(tx["accountId"]), str(tx["date"])[:10])].append(tx)
  split_ratio_by_id: dict[str, float] = {}
  for lst in ca_by_ad.values():
    pos_ca = [t for t in lst if _safe_float(t.get("quantity")) > 1e-6]
    neg_ca = [t for t in lst if _safe_float(t.get("quantity")) < -1e-6]
    if pos_ca and neg_ca:
      for pt in pos_ca:
        ps = str(pt.get("symbol") or "").upper()
        match_neg = next((nt for nt in neg_ca if str(nt.get("symbol") or "").upper() != ps), None)
        if match_neg is not None:
          r = abs(_safe_float(pt.get("quantity"))) / max(1e-8, abs(_safe_float(match_neg.get("quantity"))))
          if r > 0 and math.isfinite(r):
            split_ratio_by_id[str(pt.get("id") or "")] = r

  # Normalize all historical transactions (up to end_iso) and unsettled orders once,
  # then run either Per-Account Raw FIFO or Aggregated Same-Day Cross-Account FIFO!
  split_by_ds: dict[tuple[str, str], float] = {}
  norm_tx_fills: list[dict[str, Any]] = []
  _cd_desc_re = re.compile(r"\b(?:CD|FDIC\s+INS|DUE\s+\d{2}/\d{2}/\d{2,4}|TREASURY\s+(?:BILL|NOTE|BOND)|T-?BILL)\b", re.IGNORECASE)

  for tx in raw_txs:
    td = str(tx.get("date") or "")[:10]
    aid = str(tx.get("accountId") or "")
    sym = str(tx.get("symbol") or "").strip().upper()
    desc = str(tx.get("description") or sym)
    cat = str(tx.get("category") or "")
    act_up = str(tx.get("action") or "").upper()
    acct_obj = accounts.get(aid) or {}
    acct_bucket = str(acct_obj.get("taxBucket") or "other")

    if cat == "corporate_action":
      ratio = split_ratio_by_id.get(str(tx.get("id") or ""))
      if ratio and sym:
        split_by_ds.setdefault((td, sym), ratio)
      continue

    if "REALIZEDGAINLOSS" in act_up:
      pnl = _safe_float(tx.get("amount"))
      if abs(pnl) > 0.005:
        exch = exch_out_by_key.get((aid, td, sym))
        eqty = exch[0] if (exch and exch[0] > 1e-6) else 1.0
        proceeds = exch[1] if (exch and exch[1] > 1e-6) else 0.0
        cost = max(0.0, proceeds - pnl) if proceeds > 0.0 else 0.0
        exit_px = (proceeds / eqty) if proceeds > 0.0 else 0.0
        notional_ex = round(proceeds if proceeds > 0.0 else abs(pnl), 2)
        norm_tx_fills.append({
            "date": td,
            "accountId": aid,
            "taxBucket": acct_bucket,
            "symbol": sym or "401K",
            "description": desc or str(tx.get("action") or "Fund Exchange"),
            "category": "exchange_realized",
            "activityType": "EXCHANGE_REALIZED",
            "side": "SELL",
            "quantity": eqty,
            "price": exit_px,
            "notional": notional_ex,
            "fees": 0.0,
            "mult": 1.0,
            "leverage": 1.0,
            "isInverse": False,
            "isOption": False,
            "isCrypto": False,
            "pnl": round(pnl, 2),
            "cost": round(cost, 2),
            "proceeds": round(proceeds, 2),
        })
      continue

    qty = abs(_safe_float(tx.get("quantity")))
    amt_abs = abs(_safe_float(tx.get("amount")))
    is_opt = bool(tx.get("isOption")) or bool(OPTION_SYMBOL_RE.match(sym))
    mult = 100.0 if is_opt else 1.0
    fees = abs(_safe_float(tx.get("commission"))) + abs(_safe_float(tx.get("fees")))
    px = _safe_float(tx.get("price"))
    is_cd_fi = (
        bool(tx.get("parQuoted"))
        or bool(_cd_desc_re.search(f"{tx.get('action') or ''} {desc}"))
        or (len(sym) == 9 and any(c.isdigit() for c in sym) and any(c.isalpha() for c in sym) and 0.5 <= px <= 1.5)
    )
    if px <= 0.0 and qty > 0.0:
      px = amt_abs / (qty * mult)
    elif px > 0.0 and amt_abs > 1e-6:
      par_r = (qty * px * mult) / amt_abs
      if 50.0 <= par_r <= 150.0:
        px = amt_abs / (qty * mult)
      elif is_cd_fi and abs(amt_abs - qty * px * mult) > max(1.0, fees + 0.5):
        px = amt_abs / (qty * mult)
        fees = 0.0
    if px <= 0.0:
      continue

    notional = round(qty * px * mult, 2)
    atype = _canonical_activity_type(cat, act_up)
    is_buy = atype in ("BUY", "COVER", "REINVESTMENT")
    lev, is_inv = detect_leverage_profile(sym, desc)
    is_crypto = sym in CRYPTO_SYMBOLS or classify_asset_class(sym, desc) == "Crypto & Digital"
    norm_tx_fills.append({
        "date": td,
        "accountId": aid,
        "taxBucket": acct_bucket,
        "symbol": sym,
        "description": desc,
        "category": cat,
        "activityType": atype,
        "side": "BUY" if is_buy else "SELL",
        "quantity": qty,
        "price": px,
        "notional": notional,
        "fees": fees,
        "mult": mult,
        "leverage": lev,
        "isInverse": is_inv,
        "isOption": is_opt,
        "isCrypto": is_crypto,
    })

  # Unsettled recent executed orders inside [start_iso, end_iso] newer than settled txs
  max_tx_date_by_as: dict[tuple[str, str], str] = {}
  for tx in raw_txs:
    k = (str(tx["accountId"]), str(tx["symbol"]).upper())
    d = str(tx["date"])[:10]
    if d > max_tx_date_by_as.get(k, ""):
      max_tx_date_by_as[k] = d
  unsettled_fills: list[dict[str, Any]] = []
  for o in vault.get("orders") or []:
    if not isinstance(o, dict):
      continue
    if str(o.get("status") or "").upper() not in ("EXECUTED", "FILLED", "PARTIALLY_FILLED"):
      continue
    aid = str(o.get("accountId") or "")
    sym = str(o.get("symbol") or "").strip().upper()
    if aid not in scoped_ids or _is_non_security_sym(sym):
      continue
    od = str(o.get("timeUpdated") or o.get("timePlaced") or "")[:10]
    if not od or od < start_iso or od > end_iso:
      continue
    if od <= max_tx_date_by_as.get((aid, sym), ""):
      continue
    oq = abs(_safe_float(o.get("filledQuantity") or o.get("totalQuantity")))
    opx = _safe_float(o.get("executionPrice"))
    if oq <= 1e-8 or opx <= 0.0:
      continue
    desc = str(o.get("description") or sym)
    is_opt = bool(OPTION_SYMBOL_RE.match(sym))
    mult = 100.0 if is_opt else 1.0
    notional = round(oq * opx * mult, 2)
    lev, is_inv = detect_leverage_profile(sym, desc)
    is_crypto = sym in CRYPTO_SYMBOLS or classify_asset_class(sym, desc) == "Crypto & Digital"
    atype = _canonical_activity_type("", str(o.get("action") or ""), is_order=True)
    unsettled_fills.append({
        "date": od,
        "accountId": aid,
        "taxBucket": str((accounts.get(aid) or {}).get("taxBucket") or "other"),
        "symbol": sym,
        "description": desc,
        "category": "order",
        "activityType": atype,
        "side": "BUY" if atype in ("BUY", "COVER", "REINVESTMENT") else "SELL",
        "quantity": oq,
        "price": opx,
        "notional": notional,
        "fees": 0.0,
        "mult": mult,
        "leverage": lev,
        "isInverse": is_inv,
        "isOption": is_opt,
        "isCrypto": is_crypto,
        "isUnsettled": True,
    })
  unsettled_orders_count = len(unsettled_fills)

  # Period raw fills (for aggregation statistics & generating the aggregated daily orders view in both modes)
  period_raw_fills = [f for f in norm_tx_fills if f["date"] >= start_iso] + unsettled_fills
  period_aggregated_orders = aggregate_trading_orders(period_raw_fills, risk_nw_base=risk_nw_base)
  raw_period_order_count = len(period_raw_fills)
  agg_period_trade_count = len(period_aggregated_orders)
  agg_reduction_pct = (
      round(((raw_period_order_count - agg_period_trade_count) / raw_period_order_count) * 100.0, 1)
      if raw_period_order_count > 0 else 0.0
  )

  period_round_trips: list[dict[str, Any]] = []
  period_fills: list[dict[str, Any]] = []
  period_fees = 0.0
  period_volume = 0.0
  lev_volume = 0.0
  crypto_volume = 0.0
  options_fills = 0
  tax_bucket_volume: dict[str, float] = defaultdict(float)
  tax_bucket_pnl: dict[str, float] = defaultdict(float)
  tax_bucket_trades: dict[str, int] = defaultdict(int)
  fills_by_day: dict[str, dict[str, Any]] = {}

  if agg_mode:
    # AGGREGATED MODE (Same-Day + Same-Symbol + Same-ActivityType across ALL accounts, ignoring account types!)
    all_hist_agg = aggregate_trading_orders(norm_tx_fills, risk_nw_base=risk_nw_base)
    agg_queues: dict[str, dict[str, list[dict[str, Any]]]] = {}
    splits_applied: set[tuple[str, str]] = set()
    # Build combined event timeline of deduplicated splits + aggregated daily trades
    agg_events_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for af in all_hist_agg:
      agg_events_by_date[af["date"]].append(af)
    all_event_dates = sorted(set(agg_events_by_date.keys()) | {d for d, _ in split_by_ds.keys()})

    for td in all_event_dates:
      # 1. Apply any deduplicated reverse/forward splits for this date ONCE per symbol
      for (sd, sym_s), ratio in split_by_ds.items():
        if sd == td and (sd, sym_s) not in splits_applied:
          splits_applied.add((sd, sym_s))
          if sym_s in agg_queues:
            for side_lots in (agg_queues[sym_s]["long"], agg_queues[sym_s]["short"]):
              for lot in side_lots:
                lot["qty"] *= ratio
                lot["px"] /= ratio
                lot["feePerUnit"] /= ratio

      # 2. Process aggregated daily trades in deterministic order (BUY/COVER/REINVEST -> SELL/SHORT -> EXCHANGE)
      for af in agg_events_by_date.get(td, []):
        sym = af["symbol"]
        desc = af["description"]
        atype = af["activityType"]
        qty = af["quantity"]
        px = af["price"]
        notional = af["notional"]
        fees = af["fees"]
        mult = af["mult"]
        lev = af["leverage"]
        is_inv = af["isInverse"]
        is_opt = af["isOption"]

        if atype == "EXCHANGE_REALIZED":
          pnl = af.get("pnl", 0.0)
          if td >= start_iso and abs(pnl) > 0.005:
            proceeds = af.get("proceeds", 0.0)
            cost = af.get("cost", 0.0)
            entry_px = (cost / qty) if (cost > 0.0 and qty > 1e-6) else 0.0
            exit_px = (proceeds / qty) if (proceeds > 0.0 and qty > 1e-6) else 0.0
            period_round_trips.append({
                "accountId": "ALL",
                "taxBucket": "all",
                "symbol": sym,
                "description": desc,
                "side": "LONG",
                "openDate": td,
                "closeDate": td,
                "quantity": round(qty, 6),
                "entryPrice": round(entry_px, 4),
                "exitPrice": round(exit_px, 4),
                "notional": round(cost if cost > 0.0 else notional, 2),
                "pnl": round(pnl, 2),
                "pnlPct": round((pnl / cost) * 100.0, 2) if cost > 1e-6 else 0.0,
                "fees": 0.0,
                "holdDays": 0,
                "leverage": 1.0,
                "isInverse": False,
                "isOption": False,
                "rawOrderCount": af["rawOrderCount"],
            })
          continue

        if qty <= 1e-8 or px <= 0.0:
          continue
        fee_per_unit = fees / max(qty, 1e-9)
        is_buy = atype in ("BUY", "COVER", "REINVESTMENT")
        q = agg_queues.setdefault(sym, {"long": [], "short": []})
        rem = qty

        # Consolidate all FIFO lot matches consumed by this single aggregated daily trade into 1 closed trade!
        matched_qty = 0.0
        matched_cost = 0.0
        matched_pnl = 0.0
        matched_fees = 0.0
        matched_hold_w = 0.0
        earliest_open = ""
        matched_side = "SHORT" if is_buy else "LONG"

        if is_buy:
          while rem > 1e-7 and q["short"]:
            lot = q["short"][0]
            take = min(rem, lot["qty"])
            pnl = (lot["px"] - px) * take * mult - (lot["feePerUnit"] + fee_per_unit) * take
            cost = lot["px"] * take * mult
            if td >= start_iso:
              try:
                hold_d = max(0, (dt.date.fromisoformat(td) - dt.date.fromisoformat(lot["date"])).days)
              except ValueError:
                hold_d = 0
              matched_qty += take
              matched_cost += cost
              matched_pnl += pnl
              matched_fees += (lot["feePerUnit"] + fee_per_unit) * take
              matched_hold_w += hold_d * take
              if not earliest_open or lot["date"] < earliest_open:
                earliest_open = lot["date"]
            lot["qty"] -= take
            rem -= take
            if lot["qty"] <= 1e-7:
              q["short"].pop(0)
          if rem > 1e-7:
            q["long"].append({"date": td, "qty": rem, "px": px, "feePerUnit": fee_per_unit})
        else:
          while rem > 1e-7 and q["long"]:
            lot = q["long"][0]
            take = min(rem, lot["qty"])
            pnl = (px - lot["px"]) * take * mult - (lot["feePerUnit"] + fee_per_unit) * take
            cost = lot["px"] * take * mult
            if td >= start_iso:
              try:
                hold_d = max(0, (dt.date.fromisoformat(td) - dt.date.fromisoformat(lot["date"])).days)
              except ValueError:
                hold_d = 0
              matched_qty += take
              matched_cost += cost
              matched_pnl += pnl
              matched_fees += (lot["feePerUnit"] + fee_per_unit) * take
              matched_hold_w += hold_d * take
              if not earliest_open or lot["date"] < earliest_open:
                earliest_open = lot["date"]
            lot["qty"] -= take
            rem -= take
            if lot["qty"] <= 1e-7:
              q["long"].pop(0)
          if rem > 1e-7 and atype == "SHORT":
            q["short"].append({"date": td, "qty": rem, "px": px, "feePerUnit": fee_per_unit})

        if matched_qty > 1e-7 and td >= start_iso:
          w_entry = matched_cost / max(matched_qty * mult, 1e-9)
          w_hold = round(matched_hold_w / max(matched_qty, 1e-9), 1)
          period_round_trips.append({
              "accountId": "ALL",
              "taxBucket": "all",
              "symbol": sym,
              "description": desc,
              "side": matched_side,
              "openDate": earliest_open or td,
              "closeDate": td,
              "quantity": round(matched_qty, 6),
              "entryPrice": round(w_entry, 4),
              "exitPrice": round(px, 4),
              "notional": round(matched_cost, 2),
              "pnl": round(matched_pnl, 2),
              "pnlPct": round((matched_pnl / matched_cost) * 100.0, 2) if matched_cost > 1e-6 else 0.0,
              "fees": round(matched_fees, 2),
              "holdDays": w_hold,
              "leverage": lev,
              "isInverse": is_inv,
              "isOption": is_opt,
              "rawOrderCount": af["rawOrderCount"],
          })

    # Populate period_fills, volumes & daily counts strictly from aggregated daily trades (including unsettled orders)
    for af in period_aggregated_orders:
      td = af["date"]
      period_fees += af["fees"]
      period_volume += af["notional"]
      if af["leverage"] > 1.0 or af["isInverse"]:
        lev_volume += af["notional"]
      if af["isCrypto"]:
        crypto_volume += af["notional"]
      if af["isOption"]:
        options_fills += 1
      period_fills.append({
          "date": td,
          "accountId": "ALL",
          "taxBucket": "all",
          "symbol": af["symbol"],
          "description": af["description"],
          "activityType": af["activityType"],
          "side": af["side"],
          "quantity": af["quantity"],
          "price": af["price"],
          "notional": af["notional"],
          "fees": af["fees"],
          "leverage": af["leverage"],
          "isInverse": af["isInverse"],
          "isOption": af["isOption"],
          "rawOrderCount": af["rawOrderCount"],
      })
      fd = fills_by_day.setdefault(td, {"date": td, "fills": 0, "volume": 0.0, "pnl": 0.0})
      fd["fills"] += 1
      fd["volume"] = round(fd["volume"] + af["notional"], 2)
  else:
    # PER-ACCOUNT RAW MODE (exact original per-account FIFO)
    queues: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for tx in raw_txs:
      td = str(tx.get("date") or "")[:10]
      aid = str(tx.get("accountId") or "")
      sym = str(tx.get("symbol") or "").strip().upper()
      desc = str(tx.get("description") or sym)
      cat = str(tx.get("category") or "")
      act_up = str(tx.get("action") or "").upper()
      acct_obj = accounts.get(aid) or {}
      acct_bucket = str(acct_obj.get("taxBucket") or "other")

      if "REALIZEDGAINLOSS" in act_up:
        pnl = _safe_float(tx.get("amount"))
        if td >= start_iso and abs(pnl) > 0.005:
          exch = exch_out_by_key.get((aid, td, sym))
          eqty = exch[0] if (exch and exch[0] > 1e-6) else 1.0
          proceeds = exch[1] if (exch and exch[1] > 1e-6) else 0.0
          cost = max(0.0, proceeds - pnl) if proceeds > 0.0 else 0.0
          entry_px = (cost / eqty) if cost > 0.0 else 0.0
          exit_px = (proceeds / eqty) if proceeds > 0.0 else 0.0
          notional_ex = round(proceeds if proceeds > 0.0 else abs(pnl), 2)
          period_volume += notional_ex
          tax_bucket_volume[_normalize_trading_tax_bucket(acct_bucket)] += notional_ex
          period_fills.append({
              "date": td,
              "accountId": aid,
              "taxBucket": acct_bucket,
              "symbol": sym or "401K",
              "description": desc or str(tx.get("action") or "Fund Exchange"),
              "activityType": "EXCHANGE_REALIZED",
              "side": "SELL",
              "quantity": eqty,
              "price": exit_px,
              "notional": notional_ex,
              "fees": 0.0,
              "leverage": 1.0,
              "isInverse": False,
              "isOption": False,
          })
          fd = fills_by_day.setdefault(td, {"date": td, "fills": 0, "volume": 0.0, "pnl": 0.0})
          fd["fills"] += 1
          fd["volume"] = round(fd["volume"] + notional_ex, 2)
          period_round_trips.append({
              "accountId": aid,
              "taxBucket": acct_bucket,
              "symbol": sym or "401K",
              "description": desc or str(tx.get("action") or "Fund Exchange"),
              "side": "LONG",
              "openDate": td,
              "closeDate": td,
              "quantity": round(eqty, 6),
              "entryPrice": round(entry_px, 4),
              "exitPrice": round(exit_px, 4),
              "notional": round(cost if cost > 0.0 else notional_ex, 2),
              "pnl": round(pnl, 2),
              "pnlPct": round((pnl / cost) * 100.0, 2) if cost > 1e-6 else 0.0,
              "fees": 0.0,
              "holdDays": 0,
              "leverage": 1.0,
              "isInverse": False,
              "isOption": False,
          })
        continue

      if cat == "corporate_action":
        ratio = split_ratio_by_id.get(str(tx.get("id") or ""))
        if ratio and (aid, sym) in queues:
          for side_lots in (queues[(aid, sym)]["long"], queues[(aid, sym)]["short"]):
            for lot in side_lots:
              lot["qty"] *= ratio
              lot["px"] /= ratio
              lot["feePerUnit"] /= ratio
        continue

      qty = abs(_safe_float(tx.get("quantity")))
      amt_abs = abs(_safe_float(tx.get("amount")))
      is_opt = bool(tx.get("isOption")) or bool(OPTION_SYMBOL_RE.match(sym))
      mult = 100.0 if is_opt else 1.0
      fees = abs(_safe_float(tx.get("commission"))) + abs(_safe_float(tx.get("fees")))
      px = _safe_float(tx.get("price"))
      is_cd_fi = (
          bool(tx.get("parQuoted"))
          or bool(_cd_desc_re.search(f"{tx.get('action') or ''} {desc}"))
          or (len(sym) == 9 and any(c.isdigit() for c in sym) and any(c.isalpha() for c in sym) and 0.5 <= px <= 1.5)
      )
      if px <= 0.0 and qty > 0.0:
        px = amt_abs / (qty * mult)
      elif px > 0.0 and amt_abs > 1e-6:
        par_r = (qty * px * mult) / amt_abs
        if 50.0 <= par_r <= 150.0:
          px = amt_abs / (qty * mult)
        elif is_cd_fi and abs(amt_abs - qty * px * mult) > max(1.0, fees + 0.5):
          px = amt_abs / (qty * mult)
          fees = 0.0
      if px <= 0.0:
        continue

      notional = round(qty * px * mult, 2)
      fee_per_unit = fees / max(qty, 1e-9)
      atype = _canonical_activity_type(cat, act_up)
      is_buy = atype in ("BUY", "COVER", "REINVESTMENT")
      lev, is_inv = detect_leverage_profile(sym, desc)
      is_crypto = sym in CRYPTO_SYMBOLS or classify_asset_class(sym, desc) == "Crypto & Digital"

      if td >= start_iso:
        period_fees += fees
        period_volume += notional
        tax_bucket_volume[_normalize_trading_tax_bucket(acct_bucket)] += notional
        if lev > 1.0 or is_inv:
          lev_volume += notional
        if is_crypto:
          crypto_volume += notional
        if is_opt:
          options_fills += 1
        period_fills.append({
            "date": td,
            "accountId": aid,
            "taxBucket": acct_bucket,
            "symbol": sym,
            "description": desc,
            "activityType": atype,
            "side": "BUY" if is_buy else "SELL",
            "quantity": qty,
            "price": px,
            "notional": notional,
            "fees": fees,
            "leverage": lev,
            "isInverse": is_inv,
            "isOption": is_opt,
        })
        fd = fills_by_day.setdefault(td, {"date": td, "fills": 0, "volume": 0.0, "pnl": 0.0})
        fd["fills"] += 1
        fd["volume"] = round(fd["volume"] + notional, 2)

      q = queues.setdefault((aid, sym), {"long": [], "short": []})
      rem = qty
      if is_buy:
        while rem > 1e-7 and q["short"]:
          lot = q["short"][0]
          take = min(rem, lot["qty"])
          pnl = (lot["px"] - px) * take * mult - (lot["feePerUnit"] + fee_per_unit) * take
          cost = lot["px"] * take * mult
          if td >= start_iso:
            try:
              hold_d = max(0, (dt.date.fromisoformat(td) - dt.date.fromisoformat(lot["date"])).days)
            except ValueError:
              hold_d = 0
            period_round_trips.append({
                "accountId": aid,
                "taxBucket": acct_bucket,
                "symbol": sym,
                "description": desc,
                "side": "SHORT",
                "openDate": lot["date"],
                "closeDate": td,
                "quantity": round(take, 6),
                "entryPrice": round(lot["px"], 4),
                "exitPrice": round(px, 4),
                "notional": round(cost, 2),
                "pnl": round(pnl, 2),
                "pnlPct": round((pnl / cost) * 100.0, 2) if cost > 1e-6 else 0.0,
                "fees": round((lot["feePerUnit"] + fee_per_unit) * take, 2),
                "holdDays": hold_d,
                "leverage": lev,
                "isInverse": is_inv,
                "isOption": is_opt,
            })
          lot["qty"] -= take
          rem -= take
          if lot["qty"] <= 1e-7:
            q["short"].pop(0)
        if rem > 1e-7:
          q["long"].append({"date": td, "qty": rem, "px": px, "feePerUnit": fee_per_unit})
      else:
        while rem > 1e-7 and q["long"]:
          lot = q["long"][0]
          take = min(rem, lot["qty"])
          pnl = (px - lot["px"]) * take * mult - (lot["feePerUnit"] + fee_per_unit) * take
          cost = lot["px"] * take * mult
          if td >= start_iso:
            try:
              hold_d = max(0, (dt.date.fromisoformat(td) - dt.date.fromisoformat(lot["date"])).days)
            except ValueError:
              hold_d = 0
            period_round_trips.append({
                "accountId": aid,
                "taxBucket": acct_bucket,
                "symbol": sym,
                "description": desc,
                "side": "LONG",
                "openDate": lot["date"],
                "closeDate": td,
                "quantity": round(take, 6),
                "entryPrice": round(lot["px"], 4),
                "exitPrice": round(px, 4),
                "notional": round(cost, 2),
                "pnl": round(pnl, 2),
                "pnlPct": round((pnl / cost) * 100.0, 2) if cost > 1e-6 else 0.0,
                "fees": round((lot["feePerUnit"] + fee_per_unit) * take, 2),
                "holdDays": hold_d,
                "leverage": lev,
                "isInverse": is_inv,
                "isOption": is_opt,
            })
          lot["qty"] -= take
          rem -= take
          if lot["qty"] <= 1e-7:
            q["long"].pop(0)
        if rem > 1e-7 and cat == "trade_short":
          q["short"].append({"date": td, "qty": rem, "px": px, "feePerUnit": fee_per_unit})

    for uf in unsettled_fills:
      period_volume += uf["notional"]
      if uf["leverage"] > 1.0 or uf["isInverse"]:
        lev_volume += uf["notional"]
      if uf["isCrypto"]:
        crypto_volume += uf["notional"]
      if uf["isOption"]:
        options_fills += 1
      period_fills.append({
          "date": uf["date"],
          "accountId": uf["accountId"],
          "taxBucket": uf["taxBucket"],
          "symbol": uf["symbol"],
          "description": uf["description"],
          "activityType": uf["activityType"],
          "side": uf["side"],
          "quantity": uf["quantity"],
          "price": uf["price"],
          "notional": uf["notional"],
          "fees": 0.0,
          "leverage": uf["leverage"],
          "isInverse": uf["isInverse"],
          "isOption": uf["isOption"],
      })

  # Determine effective calendar span for annualization
  eff_start = start_iso
  if preset.upper() == "ALL":
    all_dates = [f["date"] for f in period_fills] + [rt["closeDate"] for rt in period_round_trips]
    if all_dates:
      eff_start = min(all_dates)
    elif nw_series:
      eff_start = nw_series[0][0]
  try:
    cal_days = max(1, (dt.date.fromisoformat(end_iso) - dt.date.fromisoformat(eff_start)).days + 1)
  except ValueError:
    cal_days = 30

  # 4. Aggregate All Trading Performance, Risk-Adjusted & Behavioral Metrics
  n_rt = len(period_round_trips)
  wins = [rt for rt in period_round_trips if rt["pnl"] > 0.0]
  losses = [rt for rt in period_round_trips if rt["pnl"] < 0.0]
  breakeven = n_rt - len(wins) - len(losses)
  gross_profit = round(sum(rt["pnl"] for rt in wins), 2)
  gross_loss = round(sum(abs(rt["pnl"]) for rt in losses), 2)
  total_realized = round(sum(rt["pnl"] for rt in period_round_trips), 2)
  win_rate = round((len(wins) / n_rt) * 100.0, 2) if n_rt else 0.0
  loss_rate = round((len(losses) / n_rt) * 100.0, 2) if n_rt else 0.0
  profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.99 if gross_profit > 0 else 0.0)
  avg_win = round(gross_profit / len(wins), 2) if wins else 0.0
  avg_loss = round(-gross_loss / len(losses), 2) if losses else 0.0
  payoff_ratio = round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else (99.99 if avg_win > 0 else 0.0)
  expectancy_dollar = round(total_realized / n_rt, 2) if n_rt else 0.0

  ret_pcts = sorted(rt["pnlPct"] for rt in period_round_trips)
  pnls_sorted = sorted(rt["pnl"] for rt in period_round_trips)
  expectancy_pct = round(sum(ret_pcts) / n_rt, 2) if n_rt else 0.0
  median_pnl = round(_percentile(pnls_sorted, 50), 2) if pnls_sorted else 0.0
  median_ret_pct = round(_percentile(ret_pcts, 50), 2) if ret_pcts else 0.0

  if n_rt >= 2:
    mean_r = sum(ret_pcts) / n_rt
    var_r = sum((x - mean_r) ** 2 for x in ret_pcts) / (n_rt - 1)
    std_ret_pct = round(math.sqrt(max(0.0, var_r)), 2)
    sqn = round(math.sqrt(min(n_rt, 100)) * (mean_r / std_ret_pct), 2) if std_ret_pct > 1e-6 else 0.0
    skew = (
        round((sum((x - mean_r) ** 3 for x in ret_pcts) / n_rt) / (std_ret_pct ** 3), 2)
        if std_ret_pct > 1e-6 else 0.0
    )
  else:
    std_ret_pct = 0.0
    sqn = 0.0
    skew = 0.0

  p95_ret = _percentile(ret_pcts, 95) if ret_pcts else 0.0
  p05_ret = _percentile(ret_pcts, 5) if ret_pcts else 0.0
  tail_ratio = round(abs(p95_ret) / abs(p05_ret), 2) if abs(p05_ret) > 1e-6 else 0.0

  # Kelly Criterion: K = W - (1 - W) / R
  w_frac = (len(wins) / n_rt) if n_rt else 0.0
  if n_rt >= 3 and avg_loss < 0 and avg_win > 0:
    kelly_raw = (w_frac - ((1.0 - w_frac) / (avg_win / abs(avg_loss)))) * 100.0
    kelly_pct = round(max(-100.0, min(100.0, kelly_raw)), 2)
    half_kelly_pct = round(max(0.0, kelly_pct * 0.5), 2)
  else:
    kelly_pct = 0.0
    half_kelly_pct = 0.0

  # Cumulative realized equity drawdown, daily P&L Sharpe/Sortino/VaR/CVaR, streaks
  cum_realized = 0.0
  peak_realized = 0.0
  realized_max_dd = 0.0
  cur_win_streak = 0
  cur_loss_streak = 0
  max_win_streak = 0
  max_loss_streak = 0
  win_after_win_n = 0
  win_after_win_w = 0
  win_after_loss_n = 0
  win_after_loss_w = 0
  prev_was_win: bool | None = None
  size_up_after_loss_n = 0
  after_loss_pairs = 0
  prev_rt_notional = 0.0

  daily_pnl_map: dict[str, float] = defaultdict(float)
  weekday_stats: dict[int, dict[str, Any]] = {i: {"day": _WEEKDAY_NAMES[i], "trades": 0, "wins": 0, "pnl": 0.0} for i in range(5)}
  monthly_stats: dict[str, dict[str, Any]] = {}
  symbol_stats: dict[str, dict[str, Any]] = {}
  last_loss_by_sym: dict[str, str] = {}
  revenge_trades = 0
  revenge_pnl = 0.0

  for rt in period_round_trips:
    pnl = rt["pnl"]
    cd = rt["closeDate"]
    od = rt["openDate"]
    sym = rt["symbol"]
    cum_realized += pnl
    if cum_realized > peak_realized:
      peak_realized = cum_realized
    dd = peak_realized - cum_realized
    if dd > realized_max_dd:
      realized_max_dd = dd

    daily_pnl_map[cd] += pnl
    if cd in fills_by_day:
      fills_by_day[cd]["pnl"] = round(fills_by_day[cd]["pnl"] + pnl, 2)

    rt_tb = _normalize_trading_tax_bucket(rt["taxBucket"])
    tax_bucket_pnl[rt_tb] += pnl
    tax_bucket_trades[rt_tb] += 1

    is_w = pnl > 0.0
    if prev_was_win is not None:
      if prev_was_win:
        win_after_win_n += 1
        if is_w:
          win_after_win_w += 1
      else:
        win_after_loss_n += 1
        if is_w:
          win_after_loss_w += 1
        after_loss_pairs += 1
        if prev_rt_notional > 0 and rt["notional"] > prev_rt_notional * 1.15:
          size_up_after_loss_n += 1

    # Revenge-trade heuristic: opening a new position on same ticker within 0..1 day after a loss
    prev_loss_d = last_loss_by_sym.get(sym)
    if prev_loss_d:
      try:
        gap = (dt.date.fromisoformat(od) - dt.date.fromisoformat(prev_loss_d)).days
        if 0 <= gap <= 1:
          revenge_trades += 1
          revenge_pnl += pnl
      except ValueError:
        pass
    if pnl < 0.0:
      last_loss_by_sym[sym] = cd

    if pnl > 0.0:
      cur_win_streak += 1
      cur_loss_streak = 0
      max_win_streak = max(max_win_streak, cur_win_streak)
    elif pnl < 0.0:
      cur_loss_streak += 1
      cur_win_streak = 0
      max_loss_streak = max(max_loss_streak, cur_loss_streak)
    prev_was_win = is_w if pnl != 0.0 else prev_was_win
    prev_rt_notional = rt["notional"]

    try:
      wd = dt.date.fromisoformat(cd).weekday()
      if wd < 5:
        weekday_stats[wd]["trades"] += 1
        weekday_stats[wd]["pnl"] = round(weekday_stats[wd]["pnl"] + pnl, 2)
        if pnl > 0.0:
          weekday_stats[wd]["wins"] += 1
    except ValueError:
      pass

    ym = cd[:7]
    ms = monthly_stats.setdefault(ym, {"month": ym, "trades": 0, "wins": 0, "pnl": 0.0, "volume": 0.0})
    ms["trades"] += 1
    ms["pnl"] = round(ms["pnl"] + pnl, 2)
    if pnl > 0.0:
      ms["wins"] += 1

    ss = symbol_stats.setdefault(sym, {
        "symbol": sym,
        "trades": 0,
        "wins": 0,
        "pnl": 0.0,
        "volume": 0.0,
        "avgHoldDays": 0.0,
        "holdSum": 0.0,
        "maxNotional": 0.0,
        "leverage": rt["leverage"],
        "isInverse": rt["isInverse"],
    })
    ss["trades"] += 1
    if pnl > 0.0:
      ss["wins"] += 1
    ss["pnl"] = round(ss["pnl"] + pnl, 2)
    ss["volume"] = round(ss["volume"] + rt["notional"], 2)
    ss["holdSum"] += rt["holdDays"]
    ss["maxNotional"] = max(ss["maxNotional"], rt["notional"])

  for f in period_fills:
    ym = f["date"][:7]
    if ym in monthly_stats:
      monthly_stats[ym]["volume"] = round(monthly_stats[ym]["volume"] + f["notional"], 2)

  # Daily P&L Sharpe, Sortino, 95% VaR, 95% CVaR (normalized by Total Net Worth)
  daily_pnls = sorted(daily_pnl_map.values())
  daily_ret_nw = [p / risk_nw_base for p in daily_pnls]
  if len(daily_ret_nw) >= 2:
    d_mean = sum(daily_ret_nw) / len(daily_ret_nw)
    d_std = math.sqrt(sum((x - d_mean) ** 2 for x in daily_ret_nw) / (len(daily_ret_nw) - 1))
    downside = [x for x in daily_ret_nw if x < 0.0]
    d_down = math.sqrt(sum(x * x for x in downside) / len(daily_ret_nw)) if downside else 0.0
    ann_scale = math.sqrt(min(252.0, max(1.0, len(daily_ret_nw) * (365.0 / cal_days))))
    sharpe = round((d_mean / d_std) * ann_scale, 2) if d_std > 1e-9 else 0.0
    sortino = round((d_mean / d_down) * ann_scale, 2) if d_down > 1e-9 else (sharpe if d_mean > 0 else 0.0)
  else:
    sharpe = 0.0
    sortino = 0.0

  var95_dollar = round(_percentile(daily_pnls, 5), 2) if daily_pnls else 0.0
  tail_5 = [p for p in daily_pnls if p <= var95_dollar] if daily_pnls else []
  cvar95_dollar = round(sum(tail_5) / len(tail_5), 2) if tail_5 else var95_dollar

  ann_nw_ret = (period_nw_ret_pct * (365.0 / cal_days)) if cal_days >= 14 else period_nw_ret_pct
  calmar = round(ann_nw_ret / nw_max_dd_pct, 2) if nw_max_dd_pct > 0.05 else 0.0
  recovery_factor = round(total_realized / realized_max_dd, 2) if realized_max_dd > 0.01 else (99.99 if total_realized > 0 else 0.0)

  # Position sizing & holding period metrics
  trade_notionals = sorted([rt["notional"] for rt in period_round_trips] or [f["notional"] for f in period_fills])
  avg_pos_dollar = round(sum(trade_notionals) / len(trade_notionals), 2) if trade_notionals else 0.0
  med_pos_dollar = round(_percentile(trade_notionals, 50), 2) if trade_notionals else 0.0
  max_trade_obj = max(
      period_fills or period_round_trips,
      key=lambda x: x["notional"],
      default=None,
  )
  max_trade_dollar = round(max_trade_obj["notional"], 2) if max_trade_obj else 0.0
  max_trade_sym = max_trade_obj["symbol"] if max_trade_obj else ""
  max_trade_date = (max_trade_obj.get("date") or max_trade_obj.get("closeDate") or "") if max_trade_obj else ""

  hold_all = sorted(rt["holdDays"] for rt in period_round_trips)
  avg_hold = round(sum(hold_all) / len(hold_all), 1) if hold_all else 0.0
  med_hold = round(_percentile([float(h) for h in hold_all], 50), 1) if hold_all else 0.0
  avg_hold_wins = round(sum(rt["holdDays"] for rt in wins) / len(wins), 1) if wins else 0.0
  avg_hold_losses = round(sum(rt["holdDays"] for rt in losses) / len(losses), 1) if losses else 0.0
  disposition_ratio = round(avg_hold_losses / avg_hold_wins, 2) if avg_hold_wins > 0.05 else (round(avg_hold_losses, 2) if avg_hold_losses > 0 else 0.0)

  day_tr_pct = round((sum(1 for h in hold_all if h == 0) / n_rt) * 100.0, 1) if n_rt else 0.0
  short_sw_pct = round((sum(1 for h in hold_all if 1 <= h <= 7) / n_rt) * 100.0, 1) if n_rt else 0.0
  swing_pct = round((sum(1 for h in hold_all if 8 <= h <= 30) / n_rt) * 100.0, 1) if n_rt else 0.0
  pos_tr_pct = round((sum(1 for h in hold_all if 31 <= h <= 180) / n_rt) * 100.0, 1) if n_rt else 0.0
  long_tr_pct = round((sum(1 for h in hold_all if h > 180) / n_rt) * 100.0, 1) if n_rt else 0.0

  # Detect rapid Bull <-> Bear flips (e.g. ETHT <-> ETHD within <= 3 days)
  last_family_dir: dict[str, tuple[int, str, str]] = {}
  direction_flips = 0
  flip_examples: list[str] = []
  for f in sorted(period_fills, key=lambda x: x["date"]):
    if f["side"] != "BUY":
      continue
    fam_info = BULL_BEAR_FAMILY.get(f["symbol"])
    if not fam_info:
      continue
    fam, direction = fam_info
    prev = last_family_dir.get(fam)
    if prev and prev[0] != direction:
      try:
        gap = (dt.date.fromisoformat(f["date"]) - dt.date.fromisoformat(prev[1])).days
      except ValueError:
        gap = 99
      if 0 <= gap <= 3:
        direction_flips += 1
        if len(flip_examples) < 5:
          flip_examples.append(f"{prev[2]}→{f['symbol']} ({f['date']})")
    last_family_dir[fam] = (direction, f["date"], f["symbol"])

  active_days = len(fills_by_day)
  trades_per_week = round((len(period_fills) / max(1.0, cal_days)) * 7.0, 2)
  turnover_ratio = round(period_volume / risk_nw_base, 2)
  turnover_annualized = round(turnover_ratio * (365.0 / max(1.0, cal_days)), 2)
  lev_vol_pct = round((lev_volume / period_volume) * 100.0, 1) if period_volume > 0 else 0.0
  crypto_vol_pct = round((crypto_volume / period_volume) * 100.0, 1) if period_volume > 0 else 0.0
  opt_trade_pct = round((options_fills / len(period_fills)) * 100.0, 1) if period_fills else 0.0

  overtrading_days = [
      d for d in fills_by_day.values()
      if d["fills"] >= 5 or (d["volume"] / risk_nw_base) >= 0.30
  ]
  busiest_day = max(fills_by_day.values(), key=lambda x: (x["volume"], x["fills"]), default=None)

  best_trade = max(period_round_trips, key=lambda x: x["pnl"], default=None)
  worst_trade = min(period_round_trips, key=lambda x: x["pnl"], default=None)

  # Finalize symbol & monthly/weekday tables
  sym_list: list[dict[str, Any]] = []
  for ss in symbol_stats.values():
    tr_n = ss["trades"]
    sym_list.append({
        "symbol": ss["symbol"],
        "trades": tr_n,
        "winRatePct": round((ss["wins"] / tr_n) * 100.0, 1) if tr_n else 0.0,
        "pnl": ss["pnl"],
        "pnlPctOfNetWorth": round((ss["pnl"] / risk_nw_base) * 100.0, 2),
        "volume": ss["volume"],
        "maxNotionalPctOfNetWorth": round((ss["maxNotional"] / risk_nw_base) * 100.0, 2),
        "avgHoldDays": round(ss["holdSum"] / tr_n, 1) if tr_n else 0.0,
        "leverage": ss["leverage"],
        "isInverse": ss["isInverse"],
    })
  top_winners = sorted([s for s in sym_list if s["pnl"] > 0], key=lambda x: x["pnl"], reverse=True)[:6]
  top_losers = sorted([s for s in sym_list if s["pnl"] < 0], key=lambda x: x["pnl"])[:6]
  most_active = sorted(sym_list, key=lambda x: (x["volume"], x["trades"]), reverse=True)[:8]

  weekday_list = []
  for i in range(5):
    ws = weekday_stats[i]
    weekday_list.append({
        "day": ws["day"],
        "trades": ws["trades"],
        "winRatePct": round((ws["wins"] / ws["trades"]) * 100.0, 1) if ws["trades"] else 0.0,
        "pnl": ws["pnl"],
    })

  monthly_list = []
  for ym in sorted(monthly_stats.keys()):
    ms = monthly_stats[ym]
    monthly_list.append({
        "month": ym,
        "trades": ms["trades"],
        "winRatePct": round((ms["wins"] / ms["trades"]) * 100.0, 1) if ms["trades"] else 0.0,
        "pnl": ms["pnl"],
        "volume": ms["volume"],
    })

  # Tax bucket breakdown (omitted when aggregated account-type-agnostic mode is enabled!)
  tax_breakdown = []
  if not agg_mode:
    for bk in sorted(set(tax_bucket_volume.keys()) | set(tax_bucket_pnl.keys())):
      tax_breakdown.append({
          "taxBucket": bk,
          "trades": tax_bucket_trades.get(bk, 0),
          "volume": round(tax_bucket_volume.get(bk, 0.0), 2),
          "volumePct": round((tax_bucket_volume.get(bk, 0.0) / period_volume) * 100.0, 1) if period_volume > 0 else 0.0,
          "realizedPnl": round(tax_bucket_pnl.get(bk, 0.0), 2),
      })

  primary_style, style_tags = _infer_trading_style(
      closed_trades=n_rt,
      raw_fills=len(period_fills),
      trades_per_week=trades_per_week,
      day_trade_pct=day_tr_pct,
      short_swing_pct=short_sw_pct,
      swing_pct=swing_pct,
      long_term_pct=long_tr_pct,
      lev_vol_pct=lev_vol_pct,
      crypto_vol_pct=crypto_vol_pct,
      options_trade_pct=opt_trade_pct,
      turnover_annualized=turnover_annualized,
      avg_pos_pct_nw=round((avg_pos_dollar / risk_nw_base) * 100.0, 2),
  )

  # Composite Risk Score (0-100) weighted around Total Net Worth impact
  risk_score = 15.0
  lev_open_pct = round((lev_open_val / nw_denom) * 100.0, 2)
  crypto_open_pct = round((crypto_open_val / nw_denom) * 100.0, 2)
  max_trade_pct_nw = round((max_trade_dollar / risk_nw_base) * 100.0, 2)
  realized_dd_pct_nw = round((realized_max_dd / risk_nw_base) * 100.0, 2)
  risk_score += min(30.0, lev_open_pct * 0.45)
  risk_score += min(20.0, max_trade_pct_nw * 0.6)
  risk_score += min(15.0, top3_pct * 0.15)
  risk_score += min(12.0, nw_max_dd_pct * 0.6)
  risk_score += min(8.0, (1.0 if disposition_ratio > 1.5 else 0.0) * 4.0 + min(4.0, direction_flips * 1.0))
  risk_score = round(max(5.0, min(99.0, risk_score)), 1)
  risk_level = "Extreme" if risk_score >= 78 else ("High" if risk_score >= 58 else ("Moderate" if risk_score >= 35 else "Conservative"))

  return {
      "period": {
          "preset": preset.upper(),
          "label": period_label,
          "startDate": start_iso,
          "effectiveStartDate": eff_start,
          "endDate": end_iso,
          "calendarDays": cal_days,
          "activeTradingDays": active_days,
          "scopeLabel": scope_label,
          "scopedAccountCount": len(scoped_ids),
          "totalAccountCount": len(accounts),
          "aggregatedTrades": agg_mode,
          "ignoreAccountTypes": agg_mode,
      },
      "aggregation": {
          "enabled": agg_mode,
          "mode": "aggregated_daily_cross_account" if agg_mode else "per_account_raw",
          "ignoreAccountTypes": agg_mode,
          "rule": "Same symbol + same activity type on the same day across all accounts treated as 1 trade",
          "rawOrderCount": raw_period_order_count,
          "aggregatedTradeCount": agg_period_trade_count,
          "reductionPct": agg_reduction_pct,
          "aggregatedOrders": [
              {
                  "date": af["date"],
                  "symbol": af["symbol"],
                  "description": af["description"],
                  "activityType": af["activityType"],
                  "side": af["side"],
                  "quantity": af["quantity"],
                  "avgPrice": af["avgPrice"],
                  "notional": af["notional"],
                  "pctOfNetWorth": af["pctOfNetWorth"],
                  "fees": af["fees"],
                  "rawOrderCount": af["rawOrderCount"],
                  "leverage": af["leverage"],
                  "isInverse": af["isInverse"],
                  "isOption": af["isOption"],
              }
              for af in period_aggregated_orders
          ],
      },
      "netWorthContext": {
          "totalNetWorth": total_nw,
          "liquidNetWorth": liquid_nw,
          "scopedNetWorth": scoped_nw,
          "fixedAssetsTotal": round(fixed_assets_total, 2),
          "cashReserve": cash_total,
          "cashPctOfNetWorth": round((cash_total / nw_denom) * 100.0, 2),
          "liabilitiesTotal": liabilities_total,
          "periodStartNetWorth": period_start_nw,
          "periodEndNetWorth": period_end_nw,
          "periodNetWorthChange": period_nw_change,
          "periodNetWorthReturnPct": period_nw_ret_pct,
          "periodNetWorthMaxDrawdown": round(nw_max_dd, 2),
          "periodNetWorthMaxDrawdownPct": round(nw_max_dd_pct, 2),
          "ulcerIndex": ulcer_index,
      },
      "performance": {
          "closedTrades": n_rt,
          "rawOrderFills": len(period_fills),
          "rawUnaggregatedFills": raw_period_order_count,
          "unsettledOrdersIncluded": unsettled_orders_count,
          "longTrades": sum(1 for rt in period_round_trips if rt["side"] == "LONG"),
          "shortTrades": sum(1 for rt in period_round_trips if rt["side"] == "SHORT"),
          "optionFills": options_fills,
          "totalRealizedPnl": total_realized,
          "realizedPnlPctOfNetWorth": round((total_realized / risk_nw_base) * 100.0, 2),
          "grossProfit": gross_profit,
          "grossLoss": round(-gross_loss, 2),
          "totalFees": round(period_fees, 2),
          "feesPctOfGrossProfit": round((period_fees / gross_profit) * 100.0, 2) if gross_profit > 0 else 0.0,
          "wins": len(wins),
          "losses": len(losses),
          "breakeven": breakeven,
          "winRatePct": win_rate,
          "lossRatePct": loss_rate,
          "profitFactor": profit_factor,
          "payoffRatio": payoff_ratio,
          "avgWin": avg_win,
          "avgLoss": avg_loss,
          "expectancyDollar": expectancy_dollar,
          "expectancyPct": expectancy_pct,
          "medianTradePnl": median_pnl,
          "medianTradeReturnPct": median_ret_pct,
          "stdDevTradeReturnPct": std_ret_pct,
          "largestWin": {
              "symbol": best_trade["symbol"], "pnl": best_trade["pnl"], "pnlPct": best_trade["pnlPct"],
              "date": best_trade["closeDate"], "pctOfNetWorth": round((best_trade["pnl"] / risk_nw_base) * 100.0, 2),
          } if best_trade else None,
          "largestLoss": {
              "symbol": worst_trade["symbol"], "pnl": worst_trade["pnl"], "pnlPct": worst_trade["pnlPct"],
              "date": worst_trade["closeDate"], "pctOfNetWorth": round((worst_trade["pnl"] / risk_nw_base) * 100.0, 2),
          } if worst_trade else None,
      },
      "riskMetrics": {
          "riskScore": risk_score,
          "riskLevel": risk_level,
          "realizedMaxDrawdown": round(realized_max_dd, 2),
          "realizedMaxDrawdownPctOfNetWorth": realized_dd_pct_nw,
          "recoveryFactor": recovery_factor,
          "sharpeRatio": sharpe,
          "sortinoRatio": sortino,
          "calmarRatio": calmar,
          "sqn": sqn,
          "kellyCriterionPct": kelly_pct,
          "halfKellyPct": half_kelly_pct,
          "var95Dollar": var95_dollar,
          "var95PctOfNetWorth": round((var95_dollar / risk_nw_base) * 100.0, 2),
          "cvar95Dollar": cvar95_dollar,
          "cvar95PctOfNetWorth": round((cvar95_dollar / risk_nw_base) * 100.0, 2),
          "tailRatio": tail_ratio,
          "returnSkewness": skew,
          "maxWinStreak": max_win_streak,
          "maxLossStreak": max_loss_streak,
          "avgPositionSizeDollar": avg_pos_dollar,
          "avgPositionSizePctOfNetWorth": round((avg_pos_dollar / risk_nw_base) * 100.0, 2),
          "medianPositionSizeDollar": med_pos_dollar,
          "medianPositionSizePctOfNetWorth": round((med_pos_dollar / risk_nw_base) * 100.0, 2),
          "maxSingleTradeDollar": max_trade_dollar,
          "maxSingleTradePctOfNetWorth": max_trade_pct_nw,
          "maxSingleTradeSymbol": max_trade_sym,
          "maxSingleTradeDate": max_trade_date,
          "totalTradedVolume": round(period_volume, 2),
          "turnoverRatio": turnover_ratio,
          "annualizedTurnoverRatio": turnover_annualized,
          "leveragedEtfPctOfVolume": lev_vol_pct,
          "cryptoPctOfVolume": crypto_vol_pct,
          "currentLeveragedExposure": round(lev_open_val, 2),
          "currentLeveragedPctOfNetWorth": lev_open_pct,
          "currentInverseExposure": round(inv_open_val, 2),
          "currentInversePctOfNetWorth": round((inv_open_val / nw_denom) * 100.0, 2),
          "currentCryptoExposure": round(crypto_open_val, 2),
          "currentCryptoPctOfNetWorth": crypto_open_pct,
          "currentOptionsExposure": round(options_open_val, 2),
          "currentOptionsPctOfNetWorth": round((options_open_val / nw_denom) * 100.0, 2),
          "impliedGrossLeverage": implied_gross_leverage,
          "top1HoldingPctOfNetWorth": top1_pct,
          "top3HoldingsPctOfNetWorth": top3_pct,
          "top5HoldingsPctOfNetWorth": top5_pct,
          "herfindahlIndex": hhi,
          "effectivePositionCount": eff_positions,
          "topOpenHoldings": [
              {
                  "symbol": h["symbol"],
                  "value": h["value"],
                  "pctOfNetWorth": round((h["value"] / nw_denom) * 100.0, 2),
                  "leverage": h["leverage"],
                  "isInverse": h["isInverse"],
              }
              for h in sorted_holdings[:8]
          ],
      },
      "styleAndBehavior": {
          "primaryStyle": primary_style,
          "styleTags": style_tags,
          "tradesPerWeek": trades_per_week,
          "avgHoldDays": avg_hold,
          "medianHoldDays": med_hold,
          "avgHoldDaysWins": avg_hold_wins,
          "avgHoldDaysLosses": avg_hold_losses,
          "dispositionRatio": disposition_ratio,
          "horizonBreakdownPct": {
              "dayTrades0d": day_tr_pct,
              "shortSwing1to7d": short_sw_pct,
              "swing8to30d": swing_pct,
              "position31to180d": pos_tr_pct,
              "longTerm180dPlus": long_tr_pct,
          },
          "winAfterWinRatePct": round((win_after_win_w / win_after_win_n) * 100.0, 1) if win_after_win_n else 0.0,
          "winAfterLossRatePct": round((win_after_loss_w / win_after_loss_n) * 100.0, 1) if win_after_loss_n else 0.0,
          "sizeUpAfterLossPct": round((size_up_after_loss_n / after_loss_pairs) * 100.0, 1) if after_loss_pairs else 0.0,
          "revengeTradeSignals": revenge_trades,
          "revengeTradePnl": round(revenge_pnl, 2),
          "bullBearDirectionFlips": direction_flips,
          "flipExamples": flip_examples,
          "overtradingDayCount": len(overtrading_days),
          "busiestDay": busiest_day,
      },
      "breakdowns": {
          "topWinners": top_winners,
          "topLosers": top_losers,
          "mostActiveTickers": most_active,
          "byWeekday": weekday_list,
          "byMonth": monthly_list,
          "byTaxBucket": tax_breakdown,
      },
  }


def _strip_dollars_for_privacy(metrics: dict[str, Any]) -> dict[str, Any]:
  """Return a deep copy with exact dollar amounts replaced by '[redacted; see % of Net Worth]'."""
  data = json.loads(json.dumps(metrics))
  dollar_keys = {
      "totalNetWorth", "liquidNetWorth", "scopedNetWorth", "fixedAssetsTotal",
      "cashReserve", "liabilitiesTotal", "periodStartNetWorth", "periodEndNetWorth",
      "periodNetWorthChange", "periodNetWorthMaxDrawdown", "totalRealizedPnl",
      "grossProfit", "grossLoss", "totalFees", "avgWin", "avgLoss",
      "expectancyDollar", "medianTradePnl", "realizedMaxDrawdown", "var95Dollar",
      "cvar95Dollar", "avgPositionSizeDollar", "medianPositionSizeDollar",
      "maxSingleTradeDollar", "totalTradedVolume", "currentLeveragedExposure",
      "currentInverseExposure", "currentCryptoExposure", "currentOptionsExposure",
      "revengeTradePnl", "pnl", "volume", "value", "realizedPnl",
      "notional", "avgPrice", "fees", "quantity", "cost", "proceeds",
  }

  def _walk(obj: Any) -> Any:
    if isinstance(obj, dict):
      out = {}
      for k, v in obj.items():
        if k in dollar_keys and isinstance(v, (int, float)):
          out[k] = "[REDACTED]"
        else:
          out[k] = _walk(v)
      return out
    if isinstance(obj, list):
      return [_walk(x) for x in obj]
    return obj

  return _walk(data)


def build_ai_trading_prompt(
    metrics: dict[str, Any],
    *,
    language: str = "en",
    anonymize_dollars: bool = False,
    custom_instructions: str = "",
) -> tuple[str, str]:
  """Return `(system_prompt, user_prompt)` for any LLM to produce an institutional trading review."""
  is_zh = str(language or "en").strip().lower().startswith("zh")
  payload = _strip_dollars_for_privacy(metrics) if anonymize_dollars else json.loads(json.dumps(metrics))
  agg_info = payload.get("aggregation") if isinstance(payload.get("aggregation"), dict) else {}
  agg_enabled = bool(agg_info.get("enabled"))
  # Keep prompt payload focused & bounded:
  # - In Aggregated Mode: include up to 250 most recent consolidated daily trades in compact columnar form; strip byTaxBucket
  # - In Raw Mode: drop aggregatedOrders list from prompt JSON (keep summary counts) so prompt stays concise
  if isinstance(payload.get("aggregation"), dict):
    all_agg = payload["aggregation"].pop("aggregatedOrders", None) or []
    if agg_enabled:
      slice_agg = all_agg[-250:]
      if anonymize_dollars:
        payload["aggregation"]["aggregatedOrdersColumns"] = [
            "date", "symbol", "activityType", "mergedOrders", "pctOfNetWorth"
        ]
        payload["aggregation"]["aggregatedOrders"] = [
            [r.get("date"), r.get("symbol"), r.get("activityType"), r.get("rawOrderCount"), r.get("pctOfNetWorth")]
            for r in slice_agg
        ]
      else:
        payload["aggregation"]["aggregatedOrdersColumns"] = [
            "date", "symbol", "activityType", "mergedOrders", "quantity", "vwapPrice", "notional", "pctOfNetWorth", "fees"
        ]
        payload["aggregation"]["aggregatedOrders"] = [
            [
                r.get("date"), r.get("symbol"), r.get("activityType"), r.get("rawOrderCount"),
                r.get("quantity"), r.get("avgPrice"), r.get("notional"), r.get("pctOfNetWorth"), r.get("fees"),
            ]
            for r in slice_agg
        ]
      if len(all_agg) > 250:
        payload["aggregation"]["aggregatedOrdersTruncatedNote"] = f"Showing most recent 250 of {len(all_agg)} aggregated daily trades"
  if agg_enabled and isinstance(payload.get("breakdowns"), dict):
    payload["breakdowns"].pop("byTaxBucket", None)

  if is_zh:
    agg_sys_note = (
        "\n【聚合分析模式（不区分账户类型）】用户选择了“按日聚合交易订单/活动”模式：同一交易日内、相同标的且相同交易类型（如买入/卖出）的所有跨账户订单均已合并为单笔交易。"
        "请完全忽略不同账户类型与税务分类（不要按 IRA、401k、Roth、HSA、应税账户进行拆分、对比或给出税优账户配置建议），将全部交易视为一个统一的交易账簿并结合总净资产进行评估。"
    ) if agg_enabled else ""
    system_prompt = (
        "你是一位顶级机构级量化交易风控总监、资产配置策略师与交易行为教练。"
        "请以客观、犀利、专业且可落地的标准，结合用户的总净资产（Total Net Worth）全面分析其已验证的交易指标。"
        "严禁编造或猜测任何数字——所有数据必须严格引用下方提供的 JSON 指标档案。"
        "所有仓位大小、回撤、杠杆、集中度与尾部风险，必须始终以“占总净资产百分比（% of Total Net Worth）”的视角进行评估。\n"
        "【强制语言要求】请务必全程使用流畅、专业的简体中文撰写整份报告（包括所有章节标题、Markdown 表格表头、风险评级、交易风格诊断和改进规则；股票/ETF 代码如 TQQQ、ETHD、VOO 可保留原样）。绝对不要输出英文段落。"
        f"{agg_sys_note}"
    )
    style_bullet = (
        "- 结合按日聚合后的持仓周期分布、换手率、标的偏好（杠杆/反向 ETF、加密相关性、多空切换）与聚合订单明细（`aggregation.aggregatedOrders`），精准定性整体交易风格（不区分账户类型）。\n"
        if agg_enabled else
        "- 结合持仓周期分布、换手率、标的偏好（杠杆/反向 ETF、加密相关性、多空切换）和税优账户（IRA/401k/Roth/HSA）vs 应税账户占比，精准定性交易风格。\n"
    )
    rules_bullet = (
        "- 给出 4–6 条带明确数字上限的硬性执行规则（例如单日聚合单笔占总净资产上限、杠杆 ETF 占总净资产上限、单日最大亏损熔断线、连续亏损冷却期规则；无需涉及账户税务类型拆分）。"
        if agg_enabled else
        "- 给出 4–6 条带明确数字上限的硬性执行规则（例如单笔占总净资产上限、杠杆 ETF 占总净资产上限、单日最大亏损熔断线、连续亏损冷却期规则、税优账户配置优化建议）。"
    )
    sections = (
        "请严格使用简体中文并按以下 Markdown 结构输出专业交易复盘与风控报告（所有数字必须引用下方 JSON，不得编造）：\n"
        "## 1. 核心结论与综合评分\n"
        "- 一句话总结该周期的交易表现、相对总净资产的收益/风险贡献，以及最核心的优势与隐患。\n"
        "## 2. 交易风格画像\n"
        f"{style_bullet}"
        "## 3. 基于总净资产的风险审计\n"
        "- 重点评估：平均与最大单笔仓位占总净资产比例、杠杆/反向 ETF 敞口及隐含总杠杆、前 1/3/5 大持仓集中度与 HHI、总净资产回撤 vs 已实现回撤占比、95% VaR/CVaR 尾部风险，以及实际仓位对比凯利公式（Kelly / Half-Kelly）是否过度下注。\n"
        "- 明确给出风险等级评判，并量化压力测试情景（例如标的回撤 -20% / 2x 杠杆回撤 -40%）对总净资产的冲击估算。\n"
        "## 4. 全维度量化指标诊断\n"
        "- 用简体中文 Markdown 表格汇总关键指标（胜率、盈亏比、盈利因子 Profit Factor、单笔期望值、夏普比率 Sharpe、索提诺比率 Sortino、SQN、卡玛比率 Calmar、恢复因子、溃疡指数 Ulcer Index、手续费损耗等），并逐项解读优劣。\n"
        "## 5. 行为偏差与执行诊断\n"
        "- 深入分析处置效应（亏损持仓天数 vs 盈利持仓天数）、连亏后加仓/报复性交易信号、多空频繁反转（如正反向 ETF 切换）、星期/月份表现规律以及主要盈利/亏损标的分布。\n"
        "## 6. 具体可执行的风控与改进规则\n"
        f"{rules_bullet}"
    )
    extra = f"\n\n用户额外重点关注要求：\n{custom_instructions.strip()}" if custom_instructions.strip() else ""
    privacy_note = "\n（隐私模式提示：具体美元金额已脱敏为 [REDACTED]，请完全基于“占总净资产百分比”及各项量化比率进行分析。）" if anonymize_dollars else ""
    user_prompt = (
        f"{sections}{extra}{privacy_note}\n\n"
        f"以下为已验证的交易与总净资产量化指标 JSON（请用简体中文完成全部分析）：\n```json\n"
        f"{json.dumps(payload, indent=2, ensure_ascii=False)}\n```"
    )
    return (system_prompt, user_prompt)

  agg_sys_note_en = (
      " AGGREGATED ACCOUNT-TYPE-AGNOSTIC MODE: The user elected to aggregate all orders with the same symbol and activity type on the same day across all accounts into single consolidated trades, WITHOUT considering different account types. "
      "Do NOT segment, compare, or make recommendations based on account types or tax buckets (IRA/401k/Roth/HSA/Taxable) — evaluate strictly as one unified trading book relative to Total Net Worth."
  ) if agg_enabled else ""
  system_prompt = (
      "You are an institutional quantitative trading risk manager, portfolio strategist, and behavioral trading coach. "
      "Analyze the user's verified trading metrics and Total Net Worth context with brutal honesty, precision, and actionable rigor. "
      "Never fabricate numbers — cite ONLY metrics present in the provided JSON dossier. "
      "Always evaluate trade sizing, drawdown, leverage, concentration, and tail risk as a percentage of Total Net Worth. "
      f"Write the entire report in crisp, structured English using clean Markdown.{agg_sys_note_en}"
  )

  style_bullet_en = (
      "- Characterize the trader's style using consolidated same-day trade horizons, annualized turnover, ticker/instrument mix (leveraged/inverse ETFs, crypto beta, options), and the aggregated daily order log (`aggregation.aggregatedOrders`), ignoring account types.\n"
      if agg_enabled else
      "- Characterize the trader's style using holding horizons, annualized turnover, ticker/instrument mix (leveraged/inverse ETFs, crypto beta, options), and tax-advantaged vs taxable account execution.\n"
  )
  rules_bullet_en = (
      "- Provide 4–6 specific, numeric risk & execution rules tailored to this user's Total Net Worth (max consolidated daily single-position % of NW, max leveraged ETF % of NW, daily loss circuit-breaker, cooldown rule after losses; ignore account/tax-bucket splits)."
      if agg_enabled else
      "- Provide 4–6 specific, numeric risk & execution rules tailored to this user's Total Net Worth (max single-position % of NW, max leveraged ETF % of NW, daily loss circuit-breaker, cooldown rule after losses, tax-location tweaks)."
  )
  sections = (
      "Produce a structured Markdown report using these exact sections (cite ONLY verified numbers from the JSON below — never invent data):\n"
      "## 1. Executive Verdict\n"
      "- Concise assessment of trading performance, net-worth impact, and the #1 edge vs #1 risk.\n"
      "## 2. Trading Style Diagnosis\n"
      f"{style_bullet_en}"
      "## 3. Net-Worth-Aware Risk Audit\n"
      "- Evaluate average & max position size as % of Total Net Worth, leveraged/inverse ETF exposure and implied gross leverage, concentration (Top 1/3/5 & HHI), Total Net Worth drawdown vs realized drawdown, 95% VaR/CVaR vs Total Net Worth, and actual sizing vs Kelly / Half-Kelly.\n"
      "- Quantify stress-test impact on Total Net Worth under an adverse shock (e.g., -20% underlying / -40% on 2x leveraged exposure).\n"
      "## 4. Quantitative Metrics Deep-Dive\n"
      "- Include a concise Markdown table of core metrics (Win Rate, Payoff Ratio, Profit Factor, Expectancy, Sharpe, Sortino, SQN, Calmar, Recovery Factor, Ulcer Index, Fee Drag) with diagnostic commentary.\n"
      "## 5. Behavioral & Execution Patterns\n"
      "- Assess disposition effect (loss hold days vs win hold days), revenge-trade/re-entry signals, post-loss size-ups, rapid bull/bear direction flips, weekday/monthly edge, and top winning vs losing tickers.\n"
      "## 6. Concrete Actionable Rules\n"
      f"{rules_bullet_en}"
  )

  extra = f"\n\nAdditional user focus instructions:\n{custom_instructions.strip()}" if custom_instructions.strip() else ""
  privacy_note = "\n(Note: Exact dollar values are intentionally redacted; analyze strictly using % of Total Net Worth and ratios.)" if anonymize_dollars else ""
  user_prompt = (
      f"{sections}{extra}{privacy_note}\n\n"
      f"Verified Trading & Total Net Worth Metrics JSON:\n```json\n"
      f"{json.dumps(payload, indent=2, ensure_ascii=False)}\n```"
  )
  return (system_prompt, user_prompt)


def build_ai_report_translation_prompt(
    markdown_text: str,
    *,
    target_language: str = "zh",
) -> tuple[str, str]:
  """Return `(system_prompt, user_prompt)` to translate a saved AI trading report losslessly."""
  is_zh = str(target_language or "zh").strip().lower().startswith("zh")
  if is_zh:
    sys_p = (
        "你是一位精通金融与量化交易术语的专业翻译专家。"
        "请将用户提供的交易分析 Markdown 报告完整、自然地翻译为专业简体中文。"
        "必须严格保留所有数字、百分比、日期、股票/ETF 代码（如 VOO、ETHD、TQQQ）以及原有的 Markdown 标题、表格、加粗和列表结构。"
        "只输出翻译后的 Markdown 正文，不要添加额外开场白或解释。"
    )
    usr_p = f"请将以下交易分析报告翻译为简体中文（严格保留所有数据与 Markdown 格式）：\n\n{markdown_text}"
  else:
    sys_p = (
        "You are a professional quantitative finance translator. "
        "Translate the provided trading analysis Markdown report into crisp, natural institutional English. "
        "Strictly preserve every number, percentage, date, ticker symbol, and all Markdown headings, tables, bold text, and list formatting. "
        "Output ONLY the translated Markdown report with no preamble."
    )
    usr_p = f"Translate the following trading analysis report into English (strictly preserving all numbers and Markdown formatting):\n\n{markdown_text}"
  return (sys_p, usr_p)
