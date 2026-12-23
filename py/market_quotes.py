"""Lightweight stdlib-only daily market quote & previous-close enricher.

Fetches regular-market price and prior trading-day close via Yahoo Finance's
public v8 chart endpoint (same feed used by MyTradingGears) so SnapTrade-synced
holdings display accurate intraday Day Return % and Day P&L even when brokerage
APIs omit previous_close or lag position prices at prior close.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from py.state_schema import MONEY_MARKET_SYMBOLS

_US_EASTERN = ZoneInfo("America/New_York")

YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
USER_AGENT = "Mozilla/5.0"

_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")
_CUSIP_LIKE_RE = re.compile(r"^[A-Z0-9]{8,12}$")
_OPTION_RE = re.compile(r"^-?[A-Z]{1,6}\d{6}[CP]\d{5,8}$")

_CACHE_LOCK = threading.Lock()
_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_CACHE_TTL_OK_SEC = 300.0
_CACHE_TTL_MISS_SEC = 1800.0


def is_quotable_position(pos: dict[str, Any]) -> bool:
  """Return True when a holding is a public ticker eligible for daily market quotes."""
  if not isinstance(pos, dict) or pos.get("isCoreCash"):
    return False
  sym = str(pos.get("symbol") or "").strip().upper()
  if not sym or sym in MONEY_MARKET_SYMBOLS or sym in ("CASH", "USD", "CORE"):
    return False
  if sym.startswith("FDIC") or _OPTION_RE.match(sym):
    return False
  # Skip 9-char alphanumeric bond/CD CUSIPs (e.g. 46661FJ34)
  if len(sym) >= 8 and any(ch.isdigit() for ch in sym) and _CUSIP_LIKE_RE.match(sym):
    return False
  if not _TICKER_RE.match(sym):
    return False
  return True


def _parse_yahoo_chart_quote(symbol: str, payload: dict[str, Any]) -> dict[str, Any] | None:
  chart = payload.get("chart")
  if not isinstance(chart, dict):
    return None
  results = chart.get("result")
  if not isinstance(results, list) or not results or not isinstance(results[0], dict):
    return None
  res = results[0]
  meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}

  timestamps = res.get("timestamp") or []
  indicators = res.get("indicators") if isinstance(res.get("indicators"), dict) else {}
  quote_arr = indicators.get("quote") or []
  closes = (quote_arr[0].get("close") if (isinstance(quote_arr, list) and quote_arr and isinstance(quote_arr[0], dict)) else []) or []

  reg_time = meta.get("regularMarketTime")
  reg_date: str | None = None
  if reg_time is not None:
    try:
      reg_date = dt.datetime.fromtimestamp(int(reg_time), _US_EASTERN).date().isoformat()
    except (TypeError, ValueError, OSError):
      reg_date = None

  # Deduplicate valid daily bars by US Eastern trading date
  bars_by_date: dict[str, float] = {}
  for ts, cl in zip(timestamps, closes):
    if ts is None or cl is None:
      continue
    try:
      c_val = float(cl)
      if c_val <= 0.0 or c_val != c_val:
        continue
      d_iso = dt.datetime.fromtimestamp(int(ts), _US_EASTERN).date().isoformat()
      bars_by_date[d_iso] = c_val
    except (TypeError, ValueError, OSError):
      continue
  bars = sorted(bars_by_date.items())

  reg_px = meta.get("regularMarketPrice")
  price: float | None = None
  if reg_px is not None:
    try:
      f = float(reg_px)
      if f > 0.0 and f == f:
        price = f
    except (TypeError, ValueError):
      pass
  if price is None and bars:
    price = bars[-1][1]
  if price is None or price <= 0.0:
    return None

  # Prefer exchange regularMarketTime date so an after-hours None bar for today
  # never shifts trade_date back by 1 trading day (and prev_close back by 2 days!).
  trade_date = reg_date or (bars[-1][0] if bars else dt.datetime.now(_US_EASTERN).date().isoformat())
  prior_bars = [(d, c) for d, c in bars if d < trade_date]

  prev_close: float | None = None
  prev_date: str | None = None
  for meta_key in ("regularMarketPreviousClose", "previousClose"):
    meta_prev = meta.get(meta_key)
    if meta_prev is not None:
      try:
        f = float(meta_prev)
        if f > 0.0 and f == f:
          prev_close = f
          break
      except (TypeError, ValueError):
        pass

  if prior_bars:
    prev_date = prior_bars[-1][0]
    if prev_close is None:
      prev_close = prior_bars[-1][1]
  elif len(bars) >= 2:
    prev_date = bars[-2][0]
    if prev_close is None:
      prev_close = bars[-2][1]

  if prev_close is None:
    chart_prev = meta.get("chartPreviousClose")
    if chart_prev is not None:
      try:
        f = float(chart_prev)
        if f > 0.0 and f == f:
          prev_close = f
      except (TypeError, ValueError):
        pass

  if prev_close is None or prev_close <= 0.0:
    return None

  change = round(price - prev_close, 4)
  change_pct = round((change / prev_close) * 100.0, 2)
  return {
      "symbol": symbol,
      "price": round(price, 4),
      "prevClose": round(prev_close, 4),
      "change": change,
      "changePct": change_pct,
      "tradeDate": trade_date,
      "prevDate": prev_date,
  }


def _is_subpenny_price(px: float) -> bool:
  """Return True when a >= $1.00 price has sub-cent decimals (signature of ex-div adjustment)."""
  return px >= 1.0 and abs(px * 100.0 - round(px * 100.0)) > 0.015


def _parse_yahoo_unadjusted_prev_close(payload: dict[str, Any], trade_date: str) -> tuple[float, str] | None:
  """Extract the official unadjusted prior-day daily close from a 5d/1d chart payload.

  Only returns a value when the most recent trading timestamp strictly before
  `trade_date` has a valid non-null close bar (preventing stale 2-day-old closes
  on days when Yahoo's yesterday daily bar is temporarily null).
  """
  if not trade_date:
    return None
  chart = payload.get("chart")
  if not isinstance(chart, dict):
    return None
  results = chart.get("result")
  if not isinstance(results, list) or not results or not isinstance(results[0], dict):
    return None
  res = results[0]
  timestamps = res.get("timestamp") or []
  indicators = res.get("indicators") if isinstance(res.get("indicators"), dict) else {}
  quote_arr = indicators.get("quote") or []
  closes = (
      quote_arr[0].get("close")
      if (isinstance(quote_arr, list) and quote_arr and isinstance(quote_arr[0], dict))
      else []
  ) or []

  latest_ts_date = ""
  latest_valid_date = ""
  latest_valid_close = 0.0
  for ts, cl in zip(timestamps, closes):
    if ts is None:
      continue
    try:
      d_iso = dt.datetime.fromtimestamp(int(ts), _US_EASTERN).date().isoformat()
    except (TypeError, ValueError, OSError):
      continue
    if d_iso >= trade_date:
      continue
    if d_iso > latest_ts_date:
      latest_ts_date = d_iso
    if cl is None:
      continue
    try:
      c_val = float(cl)
    except (TypeError, ValueError):
      continue
    if c_val > 0.0 and c_val == c_val and d_iso >= latest_valid_date:
      latest_valid_date = d_iso
      latest_valid_close = c_val

  if latest_valid_date and latest_valid_date == latest_ts_date and latest_valid_close > 0.0:
    return (round(latest_valid_close, 4), latest_valid_date)
  return None


def _lookup_snapshot_prev_close(
    price_snapshots: dict[str, dict[str, Any]] | None,
    sym: str,
    trade_date: str,
) -> tuple[float, str] | None:
  """Return (unadjusted_close, snap_date) from the latest prior snapshot within 1..4 days."""
  if not isinstance(price_snapshots, dict) or not sym or not trade_date:
    return None
  try:
    cur_dt = dt.date.fromisoformat(trade_date[:10])
  except ValueError:
    return None
  for d_iso in sorted(price_snapshots.keys(), reverse=True):
    if not d_iso or d_iso >= trade_date[:10]:
      continue
    try:
      gap = (cur_dt - dt.date.fromisoformat(d_iso[:10])).days
    except ValueError:
      continue
    if gap < 1:
      continue
    if gap > 4:
      break
    day_map = price_snapshots.get(d_iso)
    if not isinstance(day_map, dict):
      continue
    raw = day_map.get(sym)
    if raw is None:
      continue
    try:
      val = float(raw)
    except (TypeError, ValueError):
      continue
    if val > 0.0 and val == val:
      return (round(val, 4), d_iso[:10])
  return None


def _should_use_snapshot_prev_close(
    prev_close: float,
    snap_px: float,
    prev_close_source: str,
    broker_prices: list[float],
    *,
    allow_legacy_rescue: bool = False,
) -> bool:
  """Decide whether a prior-day snapshot price should replace Yahoo's prevClose.

  Protects against both dividend-adjusted Yahoo `meta.previousClose` (e.g. ETHT
  5.5347 vs unadjusted 5.55) and legacy 2-day-old `prevClose`, while never
  overwriting valid closes with intraday snapshots or pre-split prices.
  """
  if snap_px <= 0.0:
    return False
  if prev_close <= 0.0:
    return True
  diff = snap_px - prev_close
  # 1. Sub-penny Yahoo ex-div adjusted previousClose (e.g. 5.53473 vs 5.55)
  if _is_subpenny_price(prev_close) and 0.0005 < diff <= snap_px * 0.15:
    return True
  # 2. Exact-cent ex-div corroborated by a brokerage's frozen prior-close price
  if 0.004 < diff <= snap_px * 0.10 and any(abs(bp - snap_px) <= 0.005 for bp in broker_prices):
    return True
  # 3. Legacy vault position without prevCloseSource (written before 1d/5m fix)
  if (
      allow_legacy_rescue
      and not prev_close_source
      and abs(diff) / snap_px > 0.001
      and 0.5 <= (snap_px / prev_close) <= 2.0
  ):
    return True
  return False


def _fetch_single_yahoo_quote(symbol: str, timeout: float = 5.0) -> tuple[dict[str, Any] | None, bool]:
  """Return (quote_dict_or_none, cacheable_miss). Only 404 misses are negative-cached.

  Uses range=1d&interval=5m first because Yahoo Finance reliably includes prior
  trading-day `meta.previousClose` even when the 5d/1d daily bar for yesterday
  is temporarily null. On ex-dividend days when `meta.previousClose` has
  sub-penny dividend adjustment, checks 5d/1d for a non-null unadjusted close.
  Falls back to range=5d&interval=1d if 1d/5m fails to yield a quote.
  """
  yahoo_sym = symbol.replace(".", "-")
  enc = urllib.parse.quote(yahoo_sym, safe="-^")

  def _get_json(qs: str) -> tuple[dict[str, Any] | None, bool]:
    for attempt, host in enumerate(YAHOO_HOSTS):
      url = f"https://{host}/v8/finance/chart/{enc}?{qs}"
      req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
      try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
          return (json.loads(resp.read().decode("utf-8", errors="replace")), False)
      except urllib.error.HTTPError as exc:
        if exc.code == 404:
          return (None, True)
        if exc.code == 429 and attempt == 0:
          time.sleep(0.35)
        continue
      except Exception:
        continue
    return (None, False)

  data_1d, is_404 = _get_json("range=1d&interval=5m")
  if is_404:
    return (None, True)
  if isinstance(data_1d, dict):
    parsed = _parse_yahoo_chart_quote(symbol, data_1d)
    if parsed is not None:
      parsed["prevCloseSource"] = "yahoo_1d"
      # If Yahoo returned a sub-penny dividend-adjusted previousClose, try to recover
      # the exact unadjusted prior trading-day close from the 5d/1d daily bar.
      if _is_subpenny_price(float(parsed["prevClose"])):
        data_5d, _ = _get_json("range=5d&interval=1d")
        if isinstance(data_5d, dict):
          unadj = _parse_yahoo_unadjusted_prev_close(data_5d, str(parsed.get("tradeDate") or ""))
          if unadj is not None:
            unadj_px, unadj_date = unadj
            if 0.0005 < (unadj_px - float(parsed["prevClose"])) <= unadj_px * 0.15:
              px = float(parsed["price"])
              chg = round(px - unadj_px, 4)
              parsed["prevClose"] = unadj_px
              parsed["prevDate"] = unadj_date
              parsed["prevCloseSource"] = "yahoo_unadj_bar"
              parsed["change"] = chg
              parsed["changePct"] = round((chg / unadj_px) * 100.0, 2)
      return (parsed, True)

  data_5d, is_404_5d = _get_json("range=5d&interval=1d")
  if is_404_5d:
    return (None, True)
  if isinstance(data_5d, dict):
    parsed = _parse_yahoo_chart_quote(symbol, data_5d)
    if parsed is not None:
      parsed["prevCloseSource"] = "yahoo_5d"
      return (parsed, True)
  return (None, False)


def fetch_market_quotes(
    symbols: list[str] | set[str],
    *,
    force_refresh: bool = False,
    timeout: float = 5.0,
) -> dict[str, dict[str, Any]]:
  """Fetch daily market quotes + previous close politely with TTL caching."""
  clean_syms = sorted({str(s or "").strip().upper() for s in symbols if str(s or "").strip()})
  if not clean_syms:
    return {}

  now = time.monotonic()
  out: dict[str, dict[str, Any]] = {}
  to_fetch: list[str] = []

  with _CACHE_LOCK:
    for sym in clean_syms:
      cached = _QUOTE_CACHE.get(sym)
      if not force_refresh and cached is not None:
        ts, val = cached
        ttl = _CACHE_TTL_OK_SEC if val is not None else _CACHE_TTL_MISS_SEC
        if (now - ts) < ttl:
          if val is not None:
            out[sym] = dict(val)
          continue
      to_fetch.append(sym)

  if not to_fetch:
    return out

  # Polite sequential fetching avoids Yahoo Finance burst-429 throttling (~75ms/ticker).
  fetched: dict[str, tuple[dict[str, Any] | None, bool]] = {}
  for sym in to_fetch:
    fetched[sym] = _fetch_single_yahoo_quote(sym, timeout=timeout)

  done_ts = time.monotonic()
  with _CACHE_LOCK:
    for sym, (val, cacheable) in fetched.items():
      if val is not None or cacheable:
        _QUOTE_CACHE[sym] = (done_ts, val)
      if val is not None:
        out[sym] = dict(val)
  return out


def _order_trade_date(raw_ts: Any) -> str:
  """Extract the US exchange trading date (YYYY-MM-DD) from an order timestamp."""
  s = str(raw_ts or "").strip()
  if not s:
    return ""
  # Brokers like Schwab stamp date-only orders at 00:00:00Z; keep that literal trade date
  if re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]00:00:00(?:\.0+)?(?:Z|\+00:00)?)?$", s):
    return s[:10]
  try:
    norm = s[:-1] + "+00:00" if s.endswith("Z") else s
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is not None:
      return parsed.astimezone(_US_EASTERN).date().isoformat()
    return parsed.date().isoformat()
  except ValueError:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else ""


def _collect_today_buys(
    orders: list[dict[str, Any]] | None,
    transactions: list[dict[str, Any]] | None,
    trade_date: str,
) -> dict[tuple[str, str], tuple[float, float]]:
  """Return {(accountId, symbol): (bought_qty, bought_cost)} for fills executed on trade_date."""
  if not trade_date:
    return {}
  from_orders: dict[tuple[str, str], tuple[float, float]] = {}
  for o in orders or []:
    if not isinstance(o, dict):
      continue
    st = str(o.get("status") or "").upper()
    if st not in ("EXECUTED", "FILLED", "PARTIALLY_FILLED"):
      continue
    act = str(o.get("action") or "").upper()
    if act not in ("BUY", "BUY_TO_OPEN"):
      continue
    od = _order_trade_date(o.get("timeUpdated") or o.get("timePlaced"))
    if od != trade_date:
      continue
    aid = str(o.get("accountId") or "")
    sym = str(o.get("symbol") or "").strip().upper()
    qty = abs(float(o.get("filledQuantity") or o.get("totalQuantity") or 0.0))
    px = float(o.get("executionPrice") or 0.0)
    if aid and sym and qty > 1e-8 and px > 0.0:
      pq, pc = from_orders.get((aid, sym), (0.0, 0.0))
      from_orders[(aid, sym)] = (pq + qty, pc + qty * px)

  # Fallback to transactions only for (accountId, symbol) pairs not already seen in orders
  out = dict(from_orders)
  for t in transactions or []:
    if not isinstance(t, dict) or t.get("isSweep"):
      continue
    if t.get("category") not in ("trade_buy", "reinvestment"):
      continue
    if str(t.get("date") or "")[:10] != trade_date:
      continue
    aid = str(t.get("accountId") or "")
    sym = str(t.get("symbol") or "").strip().upper()
    if not aid or not sym or (aid, sym) in from_orders:
      continue
    qty = abs(float(t.get("quantity") or 0.0))
    amt = abs(float(t.get("amount") or 0.0))
    px = float(t.get("price") or 0.0)
    cost = amt if amt > 0.0 else (qty * px)
    if qty > 1e-8 and cost > 0.0:
      pq, pc = out.get((aid, sym), (0.0, 0.0))
      out[(aid, sym)] = (pq + qty, pc + cost)

  return out


def enrich_positions_with_quotes(
    positions: list[dict[str, Any]],
    *,
    orders: list[dict[str, Any]] | None = None,
    transactions: list[dict[str, Any]] | None = None,
    price_snapshots: dict[str, dict[str, Any]] | None = None,
    fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
    force: bool = False,
) -> int:
  """Populate today's P&L (dayGain) & Day Return % vs holdings costBasis on eligible positions.

  - Shares already held overnight earn: overnight_qty * (live_price - prev_close).
  - Shares bought intraday today (from executed orders/transactions on tradeDate) earn:
    today_buy_qty * (live_price - today_buy_avg_price) instead of being charged yesterday's move.
  - Day Return % = (today's P&L / costBasis) * 100 (falls back to prior value if costBasis <= 0).
  - Reconciles dividend-adjusted Yahoo `previousClose` against prior-day unadjusted
    `price_snapshots` so ex-dividend days reflect exact unadjusted yesterday close.
  Preserves broker-reported CSV/demo dayGain (dayGainSource == 'broker') and
  keeps brokerage currentValue / lastPrice untouched so account totals remain exact.
  """
  if not positions:
    return 0

  eligible: list[dict[str, Any]] = []
  syms: set[str] = set()
  broker_prices_by_sym: dict[str, list[float]] = {}
  for p in positions:
    if not isinstance(p, dict) or p.get("isCoreCash"):
      continue
    sym_all = str(p.get("symbol") or "").strip().upper()
    bp = float(p.get("brokerPrice") or p.get("lastPrice") or 0.0)
    if sym_all and bp > 0.0:
      broker_prices_by_sym.setdefault(sym_all, []).append(bp)
    if not is_quotable_position(p):
      continue
    if p.get("dayGainSource") == "broker":
      continue
    if not force and p.get("dayGainSource") != "market_quote" and abs(float(p.get("dayGainPct") or 0.0)) > 1e-6:
      continue
    eligible.append(p)
    syms.add(sym_all)

  if not syms:
    return 0

  if fetcher is None:
    quotes = fetch_market_quotes(sorted(syms), force_refresh=force)
  else:
    quotes = fetcher(sorted(syms)) or {}

  today_buys_cache: dict[str, dict[tuple[str, str], tuple[float, float]]] = {}
  updated = 0
  for p in eligible:
    sym = str(p.get("symbol") or "").strip().upper()
    q = quotes.get(sym)
    if not isinstance(q, dict):
      continue
    prev_close = float(q.get("prevClose") or 0.0)
    mkt_px = float(q.get("price") or 0.0)
    if prev_close <= 0.0 or mkt_px <= 0.0:
      continue

    trade_date = str(q.get("tradeDate") or p.get("asOf") or dt.date.today().isoformat())
    prev_close_source = str(q.get("prevCloseSource") or "yahoo_quote")
    prev_date = q.get("prevDate")

    # Prefer unadjusted prior-day closing snapshot when Yahoo's previousClose is ex-div adjusted
    snap_info = _lookup_snapshot_prev_close(price_snapshots, sym, trade_date)
    if snap_info is not None:
      snap_px, snap_date = snap_info
      if _should_use_snapshot_prev_close(
          prev_close,
          snap_px,
          prev_close_source,
          broker_prices_by_sym.get(sym, []),
          allow_legacy_rescue=False,
      ):
        prev_close = snap_px
        prev_date = snap_date
        prev_close_source = "snapshot_unadj"

    change = round(mkt_px - prev_close, 4)

    if trade_date not in today_buys_cache:
      today_buys_cache[trade_date] = _collect_today_buys(orders, transactions, trade_date)
    aid = str(p.get("accountId") or "")
    t_qty, t_cost = today_buys_cache[trade_date].get((aid, sym), (0.0, 0.0))

    qty = float(p.get("quantity") or 0.0)
    eff_today_qty = min(qty, t_qty) if (qty > 0.0 and t_qty > 1e-8) else 0.0
    avg_today_px = (t_cost / t_qty) if t_qty > 1e-8 else 0.0
    overnight_qty = max(0.0, qty - eff_today_qty)

    today_buy_pnl = (eff_today_qty * (mkt_px - avg_today_px)) if (eff_today_qty > 1e-8 and avg_today_px > 0.0) else 0.0
    overnight_pnl = overnight_qty * (mkt_px - prev_close)
    new_day_gain = round(overnight_pnl + today_buy_pnl, 2)

    cost_basis = float(p.get("costBasis") or 0.0)
    if cost_basis > 0.0:
      new_day_pct = round((new_day_gain / cost_basis) * 100.0, 2)
    else:
      prev_val = overnight_qty * prev_close + eff_today_qty * avg_today_px
      new_day_pct = round((new_day_gain / prev_val) * 100.0, 2) if prev_val > 0.0 else 0.0

    old_dg = float(p.get("dayGain") or 0.0)
    old_pct = float(p.get("dayGainPct") or 0.0)
    old_prev = float(p.get("prevClose") or 0.0)
    old_tbq = float(p.get("todayBuyQty") or 0.0)

    if (
        abs(new_day_gain - old_dg) > 0.005
        or abs(new_day_pct - old_pct) > 0.005
        or abs(prev_close - old_prev) > 0.0001
        or abs(eff_today_qty - old_tbq) > 1e-5
        or p.get("dayGainSource") != "market_quote"
        or p.get("prevCloseSource") != prev_close_source
        or p.get("quoteTradeDate") != trade_date
        or abs(mkt_px - float(p.get("marketQuotePrice") or 0.0)) > 0.0001
    ):
      p["prevClose"] = round(prev_close, 4)
      p["prevCloseSource"] = prev_close_source
      if prev_date:
        p["quotePrevDate"] = str(prev_date)
      p["lastPriceChange"] = round(change, 4)
      p["dayGain"] = new_day_gain
      p["dayGainPct"] = new_day_pct
      p["dayGainSource"] = "market_quote"
      p["marketQuotePrice"] = round(mkt_px, 4)
      p["quoteTradeDate"] = trade_date
      if eff_today_qty > 1e-8:
        p["todayBuyQty"] = round(eff_today_qty, 6)
        p["todayBuyAvgPrice"] = round(avg_today_px, 4)
      else:
        p.pop("todayBuyQty", None)
        p.pop("todayBuyAvgPrice", None)
      updated += 1

  return updated


def reconcile_prev_close_with_snapshots(
    positions: list[dict[str, Any]],
    price_snapshots: dict[str, dict[str, Any]] | None,
    *,
    orders: list[dict[str, Any]] | None = None,
    transactions: list[dict[str, Any]] | None = None,
) -> int:
  """Zero-I/O pass correcting ex-dividend or stale legacy prevClose against priceSnapshots.

  Runs during vault load and right after SnapTrade sync merges into the vault
  (before `reconcile_stale_position_prices`), so Fidelity/brokerage positions
  frozen at yesterday's unadjusted close match `prevClose` cleanly on ex-div days.
  """
  if not positions or not isinstance(price_snapshots, dict) or not price_snapshots:
    return 0

  broker_prices_by_sym: dict[str, list[float]] = {}
  for p in positions:
    if not isinstance(p, dict) or p.get("isCoreCash"):
      continue
    sym = str(p.get("symbol") or "").strip().upper()
    bp = float(p.get("brokerPrice") or p.get("lastPrice") or 0.0)
    if sym and bp > 0.0:
      broker_prices_by_sym.setdefault(sym, []).append(bp)

  today_buys_cache: dict[str, dict[tuple[str, str], tuple[float, float]]] = {}
  fixed = 0
  for p in positions:
    if not is_quotable_position(p) or p.get("dayGainSource") != "market_quote":
      continue
    sym = str(p.get("symbol") or "").strip().upper()
    mkt_px = float(p.get("marketQuotePrice") or 0.0)
    prev_close = float(p.get("prevClose") or 0.0)
    if mkt_px <= 0.0 or prev_close <= 0.0:
      continue
    trade_date = str(p.get("quoteTradeDate") or p.get("asOf") or "")
    snap_info = _lookup_snapshot_prev_close(price_snapshots, sym, trade_date)
    if snap_info is None:
      continue
    snap_px, snap_date = snap_info
    prev_src = str(p.get("prevCloseSource") or "")
    if not _should_use_snapshot_prev_close(
        prev_close,
        snap_px,
        prev_src,
        broker_prices_by_sym.get(sym, []),
        allow_legacy_rescue=True,
    ):
      continue
    if abs(snap_px - prev_close) <= 0.0001 and prev_src == "snapshot_unadj":
      continue

    qty = float(p.get("quantity") or 0.0)
    eff_today_qty = float(p.get("todayBuyQty") or 0.0)
    avg_today_px = float(p.get("todayBuyAvgPrice") or 0.0)
    if eff_today_qty <= 1e-8 and (orders or transactions) and trade_date:
      if trade_date not in today_buys_cache:
        today_buys_cache[trade_date] = _collect_today_buys(orders, transactions, trade_date)
      t_qty, t_cost = today_buys_cache[trade_date].get((str(p.get("accountId") or ""), sym), (0.0, 0.0))
      if qty > 0.0 and t_qty > 1e-8:
        eff_today_qty = min(qty, t_qty)
        avg_today_px = t_cost / t_qty

    overnight_qty = max(0.0, qty - eff_today_qty)
    today_buy_pnl = (eff_today_qty * (mkt_px - avg_today_px)) if (eff_today_qty > 1e-8 and avg_today_px > 0.0) else 0.0
    new_day_gain = round(overnight_qty * (mkt_px - snap_px) + today_buy_pnl, 2)
    cost_basis = float(p.get("costBasis") or 0.0)
    if cost_basis > 0.0:
      new_day_pct = round((new_day_gain / cost_basis) * 100.0, 2)
    else:
      prev_val = overnight_qty * snap_px + eff_today_qty * avg_today_px
      new_day_pct = round((new_day_gain / prev_val) * 100.0, 2) if prev_val > 0.0 else 0.0

    p["prevClose"] = round(snap_px, 4)
    p["prevCloseSource"] = "snapshot_unadj"
    p["quotePrevDate"] = snap_date
    p["lastPriceChange"] = round(mkt_px - snap_px, 4)
    p["dayGain"] = new_day_gain
    p["dayGainPct"] = new_day_pct
    fixed += 1

  return fixed


def _collect_traded_accounts_by_date(
    orders: list[dict[str, Any]] | None,
    transactions: list[dict[str, Any]] | None,
) -> set[tuple[str, str]]:
  """Return {(accountId, YYYY-MM-DD)} for dates with executed trades/transfers that alter share counts."""
  out: set[tuple[str, str]] = set()
  for o in orders or []:
    if not isinstance(o, dict):
      continue
    st = str(o.get("status") or "").upper()
    if st not in ("EXECUTED", "FILLED", "PARTIALLY_FILLED"):
      continue
    act = str(o.get("action") or "").upper()
    if act not in ("BUY", "BUY_TO_OPEN", "SELL", "SELL_TO_CLOSE", "SELL_SHORT", "BUY_TO_COVER"):
      continue
    aid = str(o.get("accountId") or "")
    od = _order_trade_date(o.get("timeUpdated") or o.get("timePlaced"))
    if aid and od:
      out.add((aid, od))
  for t in transactions or []:
    if not isinstance(t, dict) or t.get("isSweep"):
      continue
    cat = str(t.get("category") or "")
    if cat not in (
        "trade_buy", "trade_sell", "trade_short", "trade_cover",
        "reinvestment", "corporate_action", "transfer_in", "transfer_out",
    ):
      continue
    aid = str(t.get("accountId") or "")
    td = str(t.get("date") or "")[:10]
    if aid and td:
      out.add((aid, td))
  return out


def reconcile_stale_position_prices(
    accounts: dict[str, dict[str, Any]],
    positions: list[dict[str, Any]],
    balance_history: list[dict[str, Any]] | None = None,
    *,
    orders: list[dict[str, Any]] | None = None,
    transactions: list[dict[str, Any]] | None = None,
    price_snapshots: dict[str, dict[str, Any]] | None = None,
) -> dict[str, int]:
  """Unify SnapTrade equity/ETF valuation, yesterday's close & Today's Change with live quotes.

  Ensures Total Net Worth, Account Today's Change, and Holdings Today's Profit all
  use the exact same pricing timestamp across every SnapTrade brokerage (Fidelity,
  Charles Schwab, Citi, etc.):
    1. Marks all eligible SnapTrade quotable equity/ETF positions whose broker-fed
       price lags the live/closing Yahoo `marketQuotePrice` (not just institutions
       frozen at prior close), updating position `currentValue`, account totals,
       and today's `balanceHistory` snapshot consistently across brokerages.
    2. Pre-market / weekend alignment: when an account was synced on a new calendar
       day before regular market open (`asOf > quoteTradeDate` and `prevDate >= quoteTradeDate`),
       rolls `prevClose` to the prior session's close (`marketQuotePrice`) so Holdings
       `Today's Profit` ($0.00) matches Account `Today's Change` instead of repeating
       yesterday's P&L.
    3. Stale intraday yesterday close calibration: when yesterday's `balanceHistory`
       point was an unfinalized intraday snapshot (`not eodSnapshot`, with explicit
       `cash` & `invested`) and the account had zero trades today, calibrates
       yesterday's `invested` & `balance` to exact `sum(qty * prevClose)` so
       `Today's Change` equals `Holdings Today's Profit + Cash/Bank Changes`.

  Safety guards:
    - Only applies to SnapTrade-connected accounts (`acct.snapTradeId` truthy).
    - Never touches broker CSV/PDF positions (`dayGainSource == 'broker'`), core cash,
      bonds/CDs, options, or unquoted mutual funds.
    - Requires quote tradeDate within [0, +4] days before position `asOf`.
    - Anti-split ratio guard: requires `0.5 <= (mkt_px / broker_px) <= 2.0`.
    - Idempotent: preserves original `brokerPrice` so repeated calls converge cleanly.
  """
  if not accounts or not positions:
    return {"positionsAdjusted": 0, "accountsAdjusted": 0}

  def _quote_date_fresh(pos_asof: str, quote_date: str) -> bool:
    if not quote_date:
      return False
    if not pos_asof:
      return True
    try:
      gap = (dt.date.fromisoformat(pos_asof[:10]) - dt.date.fromisoformat(quote_date[:10])).days
      return 0 <= gap <= 4
    except ValueError:
      return False

  # Pass 1: unify live/closing marketQuotePrice across ALL eligible SnapTrade positions
  acct_deltas: dict[str, float] = {}
  pos_adjusted = 0
  pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  quoted_aids: set[str] = set()
  for p in positions:
    aid = str(p.get("accountId") or "")
    if aid:
      pos_by_aid.setdefault(aid, []).append(p)

  for p in positions:
    if not is_quotable_position(p) or p.get("dayGainSource") != "market_quote":
      continue
    aid = str(p.get("accountId") or "")
    acct = accounts.get(aid)
    if not isinstance(acct, dict) or not acct.get("snapTradeId") or acct.get("dayGainSource") == "broker":
      continue
    quoted_aids.add(aid)
    qty = float(p.get("quantity") or 0.0)
    mkt_px = float(p.get("marketQuotePrice") or 0.0)
    prev_cl = float(p.get("prevClose") or 0.0)
    if qty <= 1e-8 or mkt_px <= 0.0 or prev_cl <= 0.0:
      continue
    if not _quote_date_fresh(str(p.get("asOf") or acct.get("asOf") or ""), str(p.get("quoteTradeDate") or "")):
      continue

    broker_px = float(p.get("brokerPrice") or p.get("lastPrice") or 0.0)
    if broker_px <= 0.0:
      continue
    ratio = mkt_px / broker_px
    if not (0.5 <= ratio <= 2.0):
      continue

    cur_last = float(p.get("lastPrice") or 0.0)
    old_val = float(p.get("currentValue") or 0.0)
    new_val = round(qty * mkt_px, 2)
    delta_val = round(new_val - old_val, 2)

    if abs(cur_last - mkt_px) <= 0.0001 and abs(delta_val) <= 0.005:
      continue

    if "brokerPrice" not in p:
      p["brokerPrice"] = round(broker_px, 4)
    p["priceSource"] = "market_quote"
    p["lastPrice"] = round(mkt_px, 4)
    p["currentValue"] = new_val
    if isinstance(price_snapshots, dict):
      pos_asof = str(p.get("asOf") or acct.get("asOf") or "")[:10]
      q_date = str(p.get("quoteTradeDate") or "")[:10]
      sym_up = str(p.get("symbol") or "").strip().upper()
      if pos_asof and q_date == pos_asof and sym_up:
        day_snaps = price_snapshots.get(pos_asof)
        if not isinstance(day_snaps, dict):
          day_snaps = {}
          price_snapshots[pos_asof] = day_snaps
        day_snaps[sym_up] = round(mkt_px, 4)
    cb = float(p.get("costBasis") or 0.0)
    if cb > 0.0:
      tot_gl = round(new_val - cb, 2)
      p["totalGain"] = tot_gl
      p["totalGainPct"] = round((tot_gl / abs(cb)) * 100.0, 2)
    acct_deltas[aid] = round(acct_deltas.get(aid, 0.0) + delta_val, 2)
    pos_adjusted += 1

  if not acct_deltas and not quoted_aids:
    return {"positionsAdjusted": pos_adjusted, "accountsAdjusted": 0}

  # Index balanceHistory by accountId for O(1) today/yesterday update & dayGain recomputation
  bh_by_aid: dict[str, list[dict[str, Any]]] = {}
  if balance_history:
    for pt in balance_history:
      aid = str(pt.get("accountId") or "")
      if aid:
        bh_by_aid.setdefault(aid, []).append(pt)

  traded_aids_by_date = _collect_traded_accounts_by_date(orders, transactions)
  candidate_aids = sorted(set(acct_deltas.keys()) | quoted_aids)

  accts_adjusted = 0
  for aid in candidate_aids:
    acct = accounts.get(aid)
    if not isinstance(acct, dict) or not acct.get("snapTradeId") or acct.get("dayGainSource") == "broker":
      continue
    acct_touched = False
    delta = float(acct_deltas.get(aid, 0.0))
    acct_pos = pos_by_aid.get(aid, [])
    as_of = str(acct.get("asOf") or "")[:10]
    acct_pts = bh_by_aid.get(aid, [])

    if abs(delta) > 0.005:
      new_total = round(float(acct.get("currentValue") or 0.0) + delta, 2)
      new_inv = round(max(0.0, float(acct.get("investedValue") or 0.0) + delta), 2)
      new_tg = round(float(acct.get("totalGain") or 0.0) + delta, 2)
      acct["currentValue"] = new_total
      acct["investedValue"] = new_inv
      acct["totalGain"] = new_tg
      acct["valuationSource"] = "market_quote"
      acct_touched = True

      for p in acct_pos:
        p["percentOfAccount"] = round((float(p.get("currentValue") or 0.0) / new_total) * 100.0, 2) if new_total else 0.0

      if as_of and acct_pts:
        for pt in acct_pts:
          if pt.get("date") == as_of and pt.get("source") == "snaptrade_api":
            pt["balance"] = new_total
            if pt.get("invested") is not None:
              pt["invested"] = new_inv
            pt["marketAdjusted"] = True

    # Locate the latest prior-date balanceHistory point within 1..7 days
    best_prev: dict[str, Any] | None = None
    best_d = ""
    gap_days = 99
    if as_of and acct_pts:
      try:
        cur_d = dt.date.fromisoformat(as_of)
      except ValueError:
        cur_d = None
      if cur_d is not None:
        for pt in acct_pts:
          d = str(pt.get("date") or "")[:10]
          if d and d < as_of and pt.get("balance") is not None and d > best_d:
            best_d = d
            best_prev = pt
        if best_prev is not None and best_d:
          try:
            gap_days = (cur_d - dt.date.fromisoformat(best_d)).days
          except ValueError:
            gap_days = 99
          if not (1 <= gap_days <= 7):
            best_prev = None
            best_d = ""

    # Pass 2a: Pre-market / weekend alignment — when synced on a new day before regular
    # market open and yesterday's balanceHistory already reflects `quoteTradeDate`, roll
    # Holdings prevClose to `mkt_px` ($0.00 dayGain) so Holdings matches Account Today's Change.
    if best_prev is not None and best_d and as_of:
      for p in acct_pos:
        if not is_quotable_position(p) or p.get("dayGainSource") != "market_quote":
          continue
        if float(p.get("todayBuyQty") or 0.0) > 1e-8:
          continue
        q_date = str(p.get("quoteTradeDate") or "")[:10]
        mkt_px = float(p.get("marketQuotePrice") or 0.0)
        if q_date and mkt_px > 0.0 and as_of > q_date and best_d >= q_date:
          if abs(float(p.get("prevClose") or 0.0) - mkt_px) > 0.0001 or abs(float(p.get("dayGain") or 0.0)) > 0.005:
            p["prevClose"] = round(mkt_px, 4)
            p["prevCloseSource"] = "prior_session_close"
            p["quotePrevDate"] = best_d
            p["lastPriceChange"] = 0.0
            p["dayGain"] = 0.0
            p["dayGainPct"] = 0.0
            pos_adjusted += 1

    # Pass 2b: Calibrate stale intraday yesterday balanceHistory point to exact official
    # prior-day close (`sum(qty * prevClose)`) when zero trades occurred today.
    if (
        best_prev is not None
        and best_d
        and 1 <= gap_days <= 4
        and best_prev.get("source") == "snaptrade_api"
        and not best_prev.get("eodSnapshot")
        and best_prev.get("cash") is not None
        and best_prev.get("invested") is not None
        and (aid, as_of) not in traded_aids_by_date
        and not any(float(p.get("todayBuyQty") or 0.0) > 1e-8 for p in acct_pos)
    ):
      non_cash = [p for p in acct_pos if not p.get("isCoreCash")]
      quoted_pos = [p for p in non_cash if is_quotable_position(p) and p.get("dayGainSource") == "market_quote"]
      has_unpriced_quotable = any(
          is_quotable_position(p) and float(p.get("prevClose") or 0.0) <= 0.0 for p in non_cash
      )
      all_today_quotes = bool(quoted_pos) and all(
          str(p.get("quoteTradeDate") or "")[:10] == as_of
          and (not p.get("quotePrevDate") or str(p.get("quotePrevDate"))[:10] == best_d)
          for p in quoted_pos
      )
      if all_today_quotes and not has_unpriced_quotable:
        expected_prev_inv = 0.0
        for p in non_cash:
          q = float(p.get("quantity") or 0.0)
          pc = float(p.get("prevClose") or 0.0)
          if q > 1e-8 and pc > 0.0:
            expected_prev_inv += q * pc
          else:
            expected_prev_inv += float(p.get("currentValue") or 0.0)
        expected_prev_inv = round(expected_prev_inv, 2)
        old_prev_inv = float(best_prev.get("invested") or 0.0)
        old_prev_cash = float(best_prev.get("cash") or 0.0)
        old_prev_bal = float(best_prev.get("balance") or 0.0)
        if old_prev_inv > 0.0 and 0.70 <= (expected_prev_inv / old_prev_inv) <= 1.40:
          inv_delta = round(expected_prev_inv - old_prev_inv, 2)
          if abs(inv_delta) > 0.05:
            cash_delta = float(acct.get("cashValue") or 0.0) - old_prev_cash
            looks_like_unrecorded_trade = (
                abs(cash_delta) > 50.0 and abs(cash_delta + inv_delta) <= 0.25 * abs(inv_delta)
            )
            large_cash_move = abs(cash_delta) > max(1000.0, 0.05 * max(1.0, abs(old_prev_bal)))
            if not looks_like_unrecorded_trade and not large_cash_move:
              best_prev["invested"] = expected_prev_inv
              best_prev["balance"] = round(old_prev_cash + expected_prev_inv, 2)
              best_prev["prevCloseCalibrated"] = True
              acct_touched = True

    # Recompute balance_history-derived dayGain against best_prev whenever values changed
    if best_prev is not None and best_d:
      cur_total = float(acct.get("currentValue") or 0.0)
      new_dg = round(cur_total - float(best_prev["balance"]), 2)
      old_dg = float(acct.get("dayGain") or 0.0)
      if acct_touched or abs(new_dg - old_dg) > 0.005:
        acct["dayGain"] = new_dg
        acct["dayPrevDate"] = best_d
        acct["dayGainSource"] = "balance_history"
        acct_touched = True

    if acct_touched:
      accts_adjusted += 1

  return {"positionsAdjusted": pos_adjusted, "accountsAdjusted": accts_adjusted}
