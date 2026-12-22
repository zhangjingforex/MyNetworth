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

  # Deduplicate valid daily bars by UTC trading date (US exchange 14:30 UTC maps 1:1 to trading date)
  bars_by_date: dict[str, float] = {}
  for ts, cl in zip(timestamps, closes):
    if ts is None or cl is None:
      continue
    try:
      c_val = float(cl)
      if c_val <= 0.0 or c_val != c_val:
        continue
      d_iso = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).date().isoformat()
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

  prev_close: float | None = None
  meta_prev = meta.get("previousClose")
  if meta_prev is not None:
    try:
      f = float(meta_prev)
      if f > 0.0 and f == f:
        prev_close = f
    except (TypeError, ValueError):
      pass

  if prev_close is None and len(bars) >= 2:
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
  trade_date = bars[-1][0] if bars else dt.date.today().isoformat()
  prev_date = bars[-2][0] if len(bars) >= 2 else None
  return {
      "symbol": symbol,
      "price": round(price, 4),
      "prevClose": round(prev_close, 4),
      "change": change,
      "changePct": change_pct,
      "tradeDate": trade_date,
      "prevDate": prev_date,
  }


def _fetch_single_yahoo_quote(symbol: str, timeout: float = 5.0) -> tuple[dict[str, Any] | None, bool]:
  """Return (quote_dict_or_none, cacheable_miss). Only 404 misses are negative-cached."""
  yahoo_sym = symbol.replace(".", "-")
  enc = urllib.parse.quote(yahoo_sym, safe="-^")
  for attempt, host in enumerate(YAHOO_HOSTS):
    url = f"https://{host}/v8/finance/chart/{enc}?range=5d&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
      with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
        parsed = _parse_yahoo_chart_quote(symbol, data)
        if parsed is not None:
          return (parsed, True)
        return (None, True)
    except urllib.error.HTTPError as exc:
      if exc.code == 404:
        return (None, True)
      if exc.code == 429 and attempt == 0:
        time.sleep(0.35)
      continue
    except Exception:
      continue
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
    fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
    force: bool = False,
) -> int:
  """Populate today's P&L (dayGain) & Day Return % vs holdings costBasis on eligible positions.

  - Shares already held overnight earn: overnight_qty * (live_price - prev_close).
  - Shares bought intraday today (from executed orders/transactions on tradeDate) earn:
    today_buy_qty * (live_price - today_buy_avg_price) instead of being charged yesterday's move.
  - Day Return % = (today's P&L / costBasis) * 100 (falls back to prior value if costBasis <= 0).
  Preserves broker-reported CSV/demo dayGain (dayGainSource == 'broker') and
  keeps brokerage currentValue / lastPrice untouched so account totals remain exact.
  """
  if not positions:
    return 0

  eligible: list[dict[str, Any]] = []
  syms: set[str] = set()
  for p in positions:
    if not is_quotable_position(p):
      continue
    if p.get("dayGainSource") == "broker":
      continue
    if not force and p.get("dayGainSource") != "market_quote" and abs(float(p.get("dayGainPct") or 0.0)) > 1e-6:
      continue
    eligible.append(p)
    syms.add(str(p.get("symbol") or "").strip().upper())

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
    change = float(q.get("change") or 0.0)
    mkt_px = float(q.get("price") or 0.0)
    if prev_close <= 0.0 or mkt_px <= 0.0:
      continue

    trade_date = str(q.get("tradeDate") or p.get("asOf") or dt.date.today().isoformat())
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
    ):
      p["prevClose"] = round(prev_close, 4)
      p["lastPriceChange"] = round(change, 4)
      p["dayGain"] = new_day_gain
      p["dayGainPct"] = new_day_pct
      p["dayGainSource"] = "market_quote"
      p["marketQuotePrice"] = round(mkt_px, 4)
      if eff_today_qty > 1e-8:
        p["todayBuyQty"] = round(eff_today_qty, 6)
        p["todayBuyAvgPrice"] = round(avg_today_px, 4)
      else:
        p.pop("todayBuyQty", None)
        p.pop("todayBuyAvgPrice", None)
      updated += 1

  return updated
