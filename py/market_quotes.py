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

from py.hyperliquid_quotes import (
    fetch_hyperliquid_weekend_quotes,
    is_us_weekend_or_holiday_closed,
)
from py.state_schema import MONEY_MARKET_SYMBOLS

_US_EASTERN = ZoneInfo("America/New_York")

YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
CNBC_QUOTE_API = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
CNBC_BATCH_SIZE = 50
USER_AGENT = "Mozilla/5.0"


def _observed_us_holiday(year: int, month: int, day: int) -> dt.date:
  d = dt.date(year, month, day)
  if d.weekday() == 5:
    return d - dt.timedelta(days=1)
  if d.weekday() == 6:
    return d + dt.timedelta(days=1)
  return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
  first = dt.date(year, month, 1)
  return first + dt.timedelta(days=((weekday - first.weekday()) % 7) + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
  nxt = dt.date(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
  last = nxt - dt.timedelta(days=1)
  return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def _good_friday(year: int) -> dt.date:
  a = year % 19
  b = year // 100
  c = year % 100
  d = b // 4
  e = b % 4
  f = (b + 8) // 25
  g = (b - f + 1) // 3
  h = (19 * a + b - d - g + 15) % 30
  i = c // 4
  k = c % 4
  l = (32 + 2 * e + 2 * i - h - k) % 7
  m = (a + 11 * h + 22 * l) // 451
  month = (h + l - 7 * m + 114) // 31
  day = ((h + l - 7 * m + 114) % 31) + 1
  return dt.date(year, month, day) - dt.timedelta(days=2)


def _us_market_holidays(year: int) -> set[dt.date]:
  hols = {
      _observed_us_holiday(year, 1, 1),
      _nth_weekday(year, 1, 0, 3),
      _nth_weekday(year, 2, 0, 3),
      _good_friday(year),
      _last_weekday(year, 5, 0),
      _observed_us_holiday(year, 7, 4),
      _nth_weekday(year, 9, 0, 1),
      _nth_weekday(year, 11, 3, 4),
      _observed_us_holiday(year, 12, 25),
  }
  if year >= 2022:
    hols.add(_observed_us_holiday(year, 6, 19))
  return hols


def is_us_regular_market_open(now_ts: float | None = None) -> bool:
  """Return True during NYSE/NASDAQ regular trading hours (Mon-Fri 9:30 AM - 4:00 PM ET, non-holiday)."""
  now_et = dt.datetime.fromtimestamp(time.time() if now_ts is None else now_ts, _US_EASTERN)
  if now_et.weekday() >= 5:
    return False
  if now_et.date() in _us_market_holidays(now_et.year):
    return False
  mins = now_et.hour * 60 + now_et.minute
  return (9 * 60 + 30) <= mins < (16 * 60)


def is_us_extended_hours_window(now_ts: float | None = None) -> bool:
  """Return True when US extended-hours / overnight quote feeds (pre-market, after-hours, 24h) are active.

  Active:
    - Mon-Fri non-holiday outside 9:30 AM - 4:00 PM ET (00:00-09:30 & 16:00-24:00 ET)
    - Sunday >= 7:55 PM ET (overnight session open)
    - Weekday holiday >= 6:00 PM ET (overnight reopen ahead of next trading day)
  Inactive:
    - Regular market hours (Mon-Fri 9:30 AM - 4:00 PM ET, non-holiday)
    - Weekend dead zone (Sat 00:05 ET - Sun 7:55 PM ET)
  """
  now_et = dt.datetime.fromtimestamp(time.time() if now_ts is None else now_ts, _US_EASTERN)
  wd = now_et.weekday()
  mins = now_et.hour * 60 + now_et.minute
  if wd == 5:  # Saturday
    return mins < 5  # brief post-Friday midnight buffer only
  if wd == 6:  # Sunday
    return mins >= (19 * 60 + 55)
  if now_et.date() in _us_market_holidays(now_et.year):
    return mins >= (18 * 60)
  return not ((9 * 60 + 30) <= mins < (16 * 60))


def next_us_extended_hours_ts(now_ts: float | None = None) -> float:
  """Return epoch timestamp of the next active extended-hours window (or now_ts if already active)."""
  base_ts = time.time() if now_ts is None else now_ts
  if is_us_extended_hours_window(base_ts):
    return base_ts
  now_et = dt.datetime.fromtimestamp(base_ts, _US_EASTERN)
  wd = now_et.weekday()
  d = now_et.date()
  if wd < 5 and d not in _us_market_holidays(d.year):
    target = dt.datetime(d.year, d.month, d.day, 16, 0, 0, tzinfo=_US_EASTERN)
    return target.timestamp()
  if wd < 5 and d in _us_market_holidays(d.year):
    target = dt.datetime(d.year, d.month, d.day, 18, 0, 0, tzinfo=_US_EASTERN)
    return target.timestamp()
  days_to_sun = (6 - wd) % 7
  sun_d = d + dt.timedelta(days=days_to_sun)
  target = dt.datetime(sun_d.year, sun_d.month, sun_d.day, 19, 55, 0, tzinfo=_US_EASTERN)
  return target.timestamp()


def next_us_trading_day(date_iso: str) -> str:
  """Return the next NYSE/NASDAQ regular trading day strictly after date_iso (YYYY-MM-DD)."""
  try:
    cur = dt.date.fromisoformat(str(date_iso or "")[:10])
  except ValueError:
    cur = dt.datetime.now(_US_EASTERN).date()
  cand = cur + dt.timedelta(days=1)
  hols_cache: dict[int, set[dt.date]] = {}
  for _ in range(14):
    if cand.weekday() < 5:
      if cand.year not in hols_cache:
        hols_cache[cand.year] = _us_market_holidays(cand.year)
      if cand not in hols_cache[cand.year]:
        return cand.isoformat()
    cand += dt.timedelta(days=1)
  return cand.isoformat()


def prev_us_trading_day(date_iso: str) -> str:
  """Return the previous NYSE/NASDAQ regular trading day strictly before date_iso (YYYY-MM-DD)."""
  try:
    cur = dt.date.fromisoformat(str(date_iso or "")[:10])
  except ValueError:
    cur = dt.datetime.now(_US_EASTERN).date()
  cand = cur - dt.timedelta(days=1)
  hols_cache: dict[int, set[dt.date]] = {}
  for _ in range(14):
    if cand.weekday() < 5:
      if cand.year not in hols_cache:
        hols_cache[cand.year] = _us_market_holidays(cand.year)
      if cand not in hols_cache[cand.year]:
        return cand.isoformat()
    cand -= dt.timedelta(days=1)
  return cand.isoformat()


def _is_us_trading_day(d: dt.date) -> bool:
  return d.weekday() < 5 and d not in _us_market_holidays(d.year)


def _target_trade_date_for_ext(sess: str, ext_dt: dt.datetime | None, ext_date_iso: str) -> str:
  """Resolve target upcoming trading day for Pre-Market, Overnight, or After-Hours quotes."""
  try:
    d_obj = dt.date.fromisoformat(ext_date_iso[:10])
  except ValueError:
    d_obj = dt.datetime.now(_US_EASTERN).date()
    ext_date_iso = d_obj.isoformat()
  if sess == "post":
    return next_us_trading_day(ext_date_iso)
  # Pre-market / overnight: if printed on a trading day before 4:00 PM ET (e.g. 01:13 AM or 07:30 AM ET),
  # it estimates TODAY's upcoming open. If printed on a weekend/holiday (e.g. Sunday 8:30 PM ET Blue Ocean)
  # or after 4:00 PM ET on a trading day (Monday 8:30 PM ET overnight), advance to next US trading day!
  if _is_us_trading_day(d_obj) and (ext_dt is None or ext_dt.hour < 16):
    return ext_date_iso
  return next_us_trading_day(ext_date_iso)


def _parse_cnbc_num(raw: Any) -> float | None:
  if raw is None:
    return None
  s = str(raw).strip()
  if not s or s.upper() in ("UNCH", "N/A", "--", "-"):
    return 0.0 if s.upper() == "UNCH" else None
  s = s.replace(",", "").replace("%", "").replace("$", "").strip()
  if not s:
    return None
  try:
    v = float(s)
    return v if v == v else None
  except ValueError:
    return None


def _parse_cnbc_timestamp(raw: Any) -> dt.datetime | None:
  s = str(raw or "").strip()
  if not s:
    return None
  # Normalize ISO timestamps like "2026-12-24T01:13:42.512-0500" or trailing "Z"
  norm = s[:-1] + "+00:00" if s.endswith("Z") else s
  m_tz = re.search(r"([+-]\d{2})(\d{2})$", norm)
  if m_tz:
    norm = norm[:m_tz.start()] + f"{m_tz.group(1)}:{m_tz.group(2)}"
  try:
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is not None:
      return parsed.astimezone(_US_EASTERN)
    return parsed.replace(tzinfo=_US_EASTERN)
  except ValueError:
    return None


def _parse_cnbc_extended_quote(
    fq: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
  """Parse a CNBC FormattedQuote entry into regular + extended-hours (PRE_MKT / POST_MKT) fields.

  Returns a dict containing regular close info and (when outside active regular market hours
  and CNBC reports a valid fresher ExtendedMktQuote) extended-hours fields with extSource='cnbc'.
  Note: After the 8:00 PM ET after-hours session closes (and on weekends), CNBC resets
  `curmktstatus` back to `REG_MKT` with a date-only `last_time` and moves the final after-hours
  print into `ExtendedMktQuote` (`type: POST_MKT_PREV`). We therefore check both `last_time`
  intraday timestamps and the US Eastern regular-hours clock before rejecting `REG_MKT`.
  """
  if not isinstance(fq, dict):
    return None
  try:
    if int(str(fq.get("code", "1")).strip()) != 0:
      return None
  except (TypeError, ValueError):
    return None

  reg_px = _parse_cnbc_num(fq.get("last"))
  if reg_px is None or reg_px <= 0.0:
    return None

  prev_close = _parse_cnbc_num(fq.get("previous_day_closing"))
  reg_chg = _parse_cnbc_num(fq.get("change"))
  # Overnight after 8 PM ET, CNBC rolls previous_day_closing forward to match today's close
  # while keeping `change` as today's regular move — recover the true prior close if needed.
  if (
      prev_close is not None
      and abs(prev_close - reg_px) <= 1e-6
      and reg_chg is not None
      and abs(reg_chg) > 1e-6
      and (reg_px - reg_chg) > 0.0
  ):
    prev_close = reg_px - reg_chg

  status = str(fq.get("curmktstatus") or "").strip().upper()
  raw_reg_time = str(fq.get("last_time") or "").strip()
  reg_date = raw_reg_time[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", raw_reg_time) else ""
  reg_dt = _parse_cnbc_timestamp(raw_reg_time) if "T" in raw_reg_time else None

  out: dict[str, Any] = {
      "regPrice": round(reg_px, 4),
      "prevClose": round(prev_close, 4) if (prev_close is not None and prev_close > 0.0) else None,
      "regDate": reg_date,
      "marketStatus": status,
  }

  # During active regular trading hours, do NOT treat pre/post history as next-day estimate.
  # After 8 PM ET / weekends, CNBC also sets curmktstatus='REG_MKT' with a date-only last_time
  # while keeping today's 7:59 PM ET after-hours close in ExtendedMktQuote (POST_MKT_PREV).
  if status in ("REG_MKT", "REGULAR", "OPEN", "INTRADAY"):
    is_intraday_reg = (
        reg_dt is not None
        and (9 * 60 + 30) <= (reg_dt.hour * 60 + reg_dt.minute) < (16 * 60)
    )
    if is_intraday_reg or is_us_regular_market_open(now_ts):
      out["extClear"] = True
      return out

  eq = fq.get("ExtendedMktQuote")
  if not isinstance(eq, dict):
    return out

  ext_px = _parse_cnbc_num(eq.get("last"))
  if ext_px is None or ext_px <= 0.0:
    return out

  # Anti-bad-tick sanity guard
  ratio = ext_px / reg_px
  if not (0.5 <= ratio <= 2.0):
    return out

  e_type = str(eq.get("type") or status).strip().upper()
  ext_dt = _parse_cnbc_timestamp(eq.get("last_time"))
  ext_date = ext_dt.date().isoformat() if ext_dt is not None else ""
  if not ext_date:
    raw_et = str(eq.get("last_time") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw_et):
      ext_date = raw_et[:10]

  # Reject stale extended-hours prints older than the latest regular close date
  if reg_date and ext_date and ext_date < reg_date:
    return out

  # Classify Pre-Market vs After-Hours
  if "POST" in e_type or "AFTER" in e_type:
    sess = "post"
  elif "PRE" in e_type:
    sess = "pre"
  elif ext_dt is not None and (ext_dt.hour * 60 + ext_dt.minute) < (9 * 60 + 30):
    sess = "pre"
  else:
    sess = "post"

  # A PRE_MKT_PREV print on the same date as reg_date happened BEFORE reg_date's 4 PM close -> stale!
  if "PREV" in e_type and sess == "pre" and reg_date and (not ext_date or ext_date <= reg_date):
    return out
  if sess == "pre" and reg_date and ext_date == reg_date and ext_dt is not None and ext_dt.hour < 16:
    # Pre-market from earlier the same morning before today's regular close is already stale
    return out

  if not ext_date:
    ext_date = dt.datetime.now(_US_EASTERN).date().isoformat()

  ext_change = round(ext_px - reg_px, 4)
  ext_change_pct = round((ext_change / reg_px) * 100.0, 2)
  ext_time_iso = ext_dt.isoformat() if ext_dt is not None else ""
  next_td = _target_trade_date_for_ext(sess, ext_dt, ext_date)

  out.update({
      "extPrice": round(ext_px, 4),
      "extBasePrice": round(reg_px, 4),
      "extChange": ext_change,
      "extChangePct": ext_change_pct,
      "extSession": sess,
      "extTime": ext_time_iso,
      "extDate": ext_date,
      "extNextTradeDate": next_td,
      "extSource": "cnbc",
  })
  return out


def fetch_cnbc_extended_quotes(
    symbols: list[str] | set[str],
    *,
    timeout: float = 8.0,
) -> dict[str, dict[str, Any]]:
  """Batch-fetch real-time extended-hours (pre/post/overnight) quotes from quote.cnbc.com."""
  clean_syms = sorted({str(s or "").strip().upper() for s in symbols if str(s or "").strip()})
  if not clean_syms:
    return {}

  # CNBC expects dot class-share notation (BRK.B instead of BRK-B)
  cnbc_to_orig: dict[str, str] = {}
  cnbc_syms: list[str] = []
  for sym in clean_syms:
    csym = sym.replace("-", ".")
    cnbc_to_orig[csym] = sym
    cnbc_syms.append(csym)

  results: dict[str, dict[str, Any]] = {}
  for idx in range(0, len(cnbc_syms), CNBC_BATCH_SIZE):
    batch = cnbc_syms[idx : idx + CNBC_BATCH_SIZE]
    qs = urllib.parse.urlencode({
        "symbols": "|".join(batch),
        "requestMethod": "itv",
        "noform": "1",
        "partnerId": "2",
        "fund": "1",
        "exthrs": "1",
        "output": "json",
        "events": "1",
    }, safe="|.")
    url = f"{CNBC_QUOTE_API}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
      with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
      continue
    fq_raw = (payload.get("FormattedQuoteResult") or {}).get("FormattedQuote")
    if isinstance(fq_raw, dict):
      fq_list = [fq_raw]
    elif isinstance(fq_raw, list):
      fq_list = fq_raw
    else:
      continue
    for fq in fq_list:
      if not isinstance(fq, dict):
        continue
      csym = str(fq.get("symbol") or "").strip().upper()
      orig_sym = cnbc_to_orig.get(csym) or cnbc_to_orig.get(csym.replace("-", ".")) or csym
      parsed = _parse_cnbc_extended_quote(fq)
      if parsed is not None and orig_sym:
        results[orig_sym] = parsed

  return results

_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")
_CUSIP_LIKE_RE = re.compile(r"^[A-Z0-9]{8,12}$")
_OPTION_RE = re.compile(r"^-?[A-Z]{1,6}\d{6}[CP]\d{5,8}$")

_CACHE_LOCK = threading.Lock()
_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_CACHE_TTL_OK_SEC = 120.0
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

  # Polite sequential fetching for regular Yahoo quotes + single batched CNBC REST API call
  # for accurate live Pre-Market / Overnight / After-Hours extended quotes.
  fetched: dict[str, tuple[dict[str, Any] | None, bool]] = {}
  for sym in to_fetch:
    fetched[sym] = _fetch_single_yahoo_quote(sym, timeout=timeout)

  cnbc_quotes = fetch_cnbc_extended_quotes(to_fetch, timeout=max(timeout, 8.0))
  _cnbc_ext_fields = (
      "extPrice", "extBasePrice", "extChange", "extChangePct",
      "extSession", "extTime", "extDate", "extNextTradeDate", "extSource", "extProxy",
  )
  for sym in to_fetch:
    val, cacheable = fetched[sym]
    cq = cnbc_quotes.get(sym)
    if cq is None:
      continue
    if val is None and cq.get("regPrice") and cq.get("prevClose"):
      # Fallback regular quote from CNBC if Yahoo missed or rate-limited this ticker
      rp = float(cq["regPrice"])
      pc = float(cq["prevClose"])
      chg = round(rp - pc, 4)
      val = {
          "symbol": sym,
          "price": rp,
          "prevClose": pc,
          "change": chg,
          "changePct": round((chg / pc) * 100.0, 2) if pc > 0 else 0.0,
          "tradeDate": cq.get("regDate") or dt.datetime.now(_US_EASTERN).date().isoformat(),
          "prevDate": None,
          "prevCloseSource": "cnbc",
      }
      cacheable = True
    if val is not None and cq.get("extSession") and cq.get("extPrice"):
      for k in _cnbc_ext_fields:
        if k in cq:
          val[k] = cq[k]
        else:
          val.pop(k, None)
    elif val is not None and cq.get("extClear"):
      val["extClear"] = True
    fetched[sym] = (val, cacheable)

  # During US weekends and market holidays (when regular & CNBC extended sessions are closed),
  # overlay live 24/7 Hyperliquid quotes (direct HIP-3 xyz equities + implied crypto/index/leveraged
  # ETFs) while preserving CNBC's last after-hours quote for uncovered tickers.
  if is_us_weekend_or_holiday_closed():
    hl_reg_closes = {
        sym: float(val["price"])
        for sym, (val, _) in fetched.items()
        if isinstance(val, dict) and float(val.get("price") or 0.0) > 0.0
    }
    if hl_reg_closes:
      hl_quotes = fetch_hyperliquid_weekend_quotes(
          list(hl_reg_closes.keys()),
          hl_reg_closes,
          timeout=max(timeout, 8.0),
      )
      for sym, hq in hl_quotes.items():
        val, cacheable = fetched.get(sym, (None, False))
        if isinstance(val, dict) and hq.get("extSession") and hq.get("extPrice"):
          val.pop("extClear", None)
          for k in _cnbc_ext_fields:
            if k in hq:
              val[k] = hq[k]
            else:
              val.pop(k, None)
          fetched[sym] = (val, cacheable)

  done_ts = time.monotonic()
  with _CACHE_LOCK:
    for sym, (val, cacheable) in fetched.items():
      if val is not None or cacheable:
        _QUOTE_CACHE[sym] = (done_ts, val)
      if val is not None:
        out[sym] = dict(val)
  return out


_EXT_REG_CACHE_TTL_SEC = 900.0  # Reuse cached regular-hours close for 15m during extended-hours polls


def fetch_extended_market_quotes(
    symbols: list[str] | set[str],
    *,
    timeout: float = 8.0,
) -> dict[str, dict[str, Any]]:
  """Fast, rate-limit-friendly extended-hours quote fetch using a single batched CNBC request.

  Avoids hammering per-ticker Yahoo endpoints during 1m/2m/5m extended-hours auto-sync by
  reusing recently cached regular-hours quotes (<= 15m old) or CNBC's own `regPrice`/`prevClose`,
  falling back to Yahoo only for tickers CNBC omits.
  """
  clean_syms = sorted({str(s or "").strip().upper() for s in symbols if str(s or "").strip()})
  if not clean_syms:
    return {}

  cnbc_quotes = fetch_cnbc_extended_quotes(clean_syms, timeout=timeout)
  _cnbc_ext_fields = (
      "extPrice", "extBasePrice", "extChange", "extChangePct",
      "extSession", "extTime", "extDate", "extNextTradeDate", "extSource", "extProxy",
  )

  now = time.monotonic()
  out: dict[str, dict[str, Any]] = {}
  yahoo_fallback: list[str] = []

  with _CACHE_LOCK:
    cached_snapshot = {sym: _QUOTE_CACHE.get(sym) for sym in clean_syms}

  for sym in clean_syms:
    cq = cnbc_quotes.get(sym)
    cached = cached_snapshot.get(sym)
    base_val: dict[str, Any] | None = None
    if cached is not None and cached[1] is not None and (now - cached[0]) < _EXT_REG_CACHE_TTL_SEC:
      base_val = dict(cached[1])
      for k in _cnbc_ext_fields:
        base_val.pop(k, None)
      base_val.pop("extClear", None)
    elif cq and cq.get("regPrice"):
      rp = float(cq["regPrice"])
      pc = float(cq.get("prevClose") or rp)
      chg = round(rp - pc, 4)
      base_val = {
          "symbol": sym,
          "price": rp,
          "prevClose": pc,
          "change": chg,
          "changePct": round((chg / pc) * 100.0, 2) if pc > 0 else 0.0,
          "tradeDate": cq.get("regDate") or dt.datetime.now(_US_EASTERN).date().isoformat(),
          "prevDate": None,
          "prevCloseSource": "cnbc",
      }
    else:
      yahoo_fallback.append(sym)
      continue

    base_val["extOnly"] = True
    if cq and cq.get("extSession") and cq.get("extPrice"):
      for k in _cnbc_ext_fields:
        if k in cq:
          base_val[k] = cq[k]
    elif cq and cq.get("extClear"):
      base_val["extClear"] = True
    out[sym] = base_val

  if yahoo_fallback:
    fb = fetch_market_quotes(yahoo_fallback, force_refresh=True, timeout=min(timeout, 5.0))
    for sym, val in fb.items():
      if isinstance(val, dict):
        v_copy = dict(val)
        v_copy["extOnly"] = True
        out[sym] = v_copy

  # During US weekends and market holidays, overlay live 24/7 Hyperliquid quotes
  if is_us_weekend_or_holiday_closed():
    hl_reg_closes = {
        sym: float(val["price"])
        for sym, val in out.items()
        if isinstance(val, dict) and float(val.get("price") or 0.0) > 0.0
    }
    if hl_reg_closes:
      hl_quotes = fetch_hyperliquid_weekend_quotes(
          list(hl_reg_closes.keys()),
          hl_reg_closes,
          timeout=timeout,
      )
      for sym, hq in hl_quotes.items():
        val = out.get(sym)
        if isinstance(val, dict) and hq.get("extSession") and hq.get("extPrice"):
          val.pop("extClear", None)
          for k in _cnbc_ext_fields:
            if k in hq:
              val[k] = hq[k]
            else:
              val.pop(k, None)

  done_ts = time.monotonic()
  with _CACHE_LOCK:
    for sym, val in out.items():
      _QUOTE_CACHE[sym] = (done_ts, dict(val))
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


def _is_order_after_prev_close(raw_ts: Any, trade_date: str, prev_date: str | None = None) -> bool:
  """Return True when an order fill happened after yesterday's 4:00 PM ET regular close.

  Principle: compare order open time against yesterday's regular close (prev_date 16:00 ET).
  - Date-only fills (e.g. Schwab 2026-12-24T00:00:00Z) on trade_date (> prev_date) are True.
  - Timestamped fills strictly on/after trade_date, OR on prev_date at/after 16:00 ET
    (yesterday's after-hours session), are True.
  - Fills strictly before prev_date 16:00 ET are False (yesterday's close is newer).
  """
  if not trade_date:
    return False
  s = str(raw_ts or "").strip()
  if not s:
    return False
  eff_prev = str(prev_date or prev_us_trading_day(trade_date))[:10]
  # Date-only or midnight placeholder (00:00:00Z / 04:00:00Z / 05:00:00Z)
  m_mid = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[T ](00|04|05):00:00(?:\.0+)?(?:Z|\+00:00)?)?$", s)
  if m_mid:
    od = m_mid.group(1)
    return od > eff_prev if eff_prev else (od >= trade_date)
  try:
    norm = s[:-1] + "+00:00" if s.endswith("Z") else s
    parsed = dt.datetime.fromisoformat(norm)
    et = parsed.astimezone(_US_EASTERN) if parsed.tzinfo is not None else parsed.replace(tzinfo=_US_EASTERN)
    et_date = et.date().isoformat()
    if et_date > eff_prev:
      return True
    if et_date == eff_prev and (et.hour * 60 + et.minute) >= 16 * 60:
      return True
    return False
  except ValueError:
    od = _order_trade_date(s)
    return od > eff_prev if eff_prev else (od >= trade_date)


def _collect_today_buys(
    orders: list[dict[str, Any]] | None,
    transactions: list[dict[str, Any]] | None,
    trade_date: str,
    prev_date: str | None = None,
) -> dict[tuple[str, str], tuple[float, float]]:
  """Return {(accountId, symbol): (bought_qty, bought_cost)} for fills opened after yesterday's close."""
  if not trade_date:
    return {}
  eff_prev = str(prev_date or prev_us_trading_day(trade_date))[:10]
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
    raw_ts = o.get("timeUpdated") or o.get("timePlaced")
    if not _is_order_after_prev_close(raw_ts, trade_date, eff_prev):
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
    td = str(t.get("date") or "")[:10]
    if not td or (eff_prev and td <= eff_prev) or (not eff_prev and td != trade_date):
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
    eligible.append(p)
    syms.add(sym_all)

  if not syms:
    return 0

  if fetcher is None:
    quotes = fetch_market_quotes(sorted(syms), force_refresh=force)
  else:
    quotes = fetcher(sorted(syms)) or {}

  _EXT_KEYS = (
      "extPrice", "extBasePrice", "extChange", "extChangePct",
      "extGain", "extSession", "extTime", "extDate", "extNextTradeDate", "extSource", "extProxy",
  )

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

    qty = float(p.get("quantity") or 0.0)
    pos_touched = False

    # 1. Update Pre-Market / After-Hours / Weekend 24/7 extended quote fields for ALL quotable holdings
    #    (never modifies regular-hours currentValue, lastPrice, or broker dayGain).
    ext_sess = str(q.get("extSession") or "").strip().lower()
    ext_px = float(q.get("extPrice") or 0.0)
    ext_base = float(q.get("extBasePrice") or mkt_px)
    is_hl_247 = ext_sess in ("weekend", "holiday")
    min_ratio, max_ratio = (0.2, 3.0) if is_hl_247 else (0.5, 2.0)
    if ext_sess in ("pre", "post", "weekend", "holiday") and ext_px > 0.0 and ext_base > 0.0 and min_ratio <= (ext_px / ext_base) <= max_ratio:
      ext_chg = round(ext_px - ext_base, 4)
      ext_chg_pct = round((ext_chg / ext_base) * 100.0, 2)
      ext_gain = round(qty * (ext_px - ext_base), 2)
      ext_date = str(q.get("extDate") or q.get("tradeDate") or dt.datetime.now(_US_EASTERN).date().isoformat())
      ext_next = str(q.get("extNextTradeDate") or (ext_date if ext_sess == "pre" else next_us_trading_day(ext_date)))
      ext_time = str(q.get("extTime") or "")
      ext_src = str(q.get("extSource") or ("hyperliquid" if is_hl_247 else "cnbc"))
      ext_proxy = str(q.get("extProxy") or "")
      if (
          p.get("extSession") != ext_sess
          or abs(float(p.get("extPrice") or 0.0) - ext_px) > 0.0001
          or abs(float(p.get("extBasePrice") or 0.0) - ext_base) > 0.0001
          or abs(float(p.get("extGain") or 0.0) - ext_gain) > 0.005
          or p.get("extTime") != ext_time
          or p.get("extNextTradeDate") != ext_next
          or p.get("extSource") != ext_src
          or str(p.get("extProxy") or "") != ext_proxy
      ):
        p["extPrice"] = round(ext_px, 4)
        p["extBasePrice"] = round(ext_base, 4)
        p["extChange"] = ext_chg
        p["extChangePct"] = ext_chg_pct
        p["extGain"] = ext_gain
        p["extSession"] = ext_sess
        p["extTime"] = ext_time
        p["extDate"] = ext_date
        p["extNextTradeDate"] = ext_next
        p["extSource"] = ext_src
        if ext_proxy:
          p["extProxy"] = ext_proxy
        else:
          p.pop("extProxy", None)
        pos_touched = True
    elif any(k in p for k in _EXT_KEYS):
      # Only clear existing extended quotes when regular market is genuinely active or regular
      # trades for the target next trading day have started — never wipe on a transient CNBC timeout.
      q_td = str(q.get("tradeDate") or "")[:10]
      p_ext_d = str(p.get("extDate") or "")[:10]
      p_ext_next = str(p.get("extNextTradeDate") or "")[:10]
      should_clear = (
          bool(q.get("extClear"))
          or is_us_regular_market_open()
          or (bool(q_td) and bool(p_ext_next) and q_td >= p_ext_next)
          or (bool(q_td) and bool(p_ext_d) and q_td > p_ext_d)
      )
      if should_clear:
        for k in _EXT_KEYS:
          p.pop(k, None)
        pos_touched = True

    # Periodic extended-hours auto-sync only updates ext* fields and never mutates regular-hours
    # prevClose/dayGain/lastPrice (protecting against overnight previous_day_closing rollovers).
    if q.get("extOnly"):
      if pos_touched:
        updated += 1
      continue

    # 2. Preserve broker-reported CSV/demo regular dayGain untouched inside enrich_positions_with_quotes,
    #    while attaching same-day live marketQuotePrice so reconcile_stale_position_prices can mark
    #    intraday Fidelity Positions CSV holdings to live market prices using their CSV anchor.
    if p.get("dayGainSource") == "broker":
      trade_date_b = str(q.get("tradeDate") or "").strip()[:10]
      pos_asof_b = str(p.get("asOf") or "").strip()[:10]
      if pos_asof_b and trade_date_b and trade_date_b == pos_asof_b:
        if abs(mkt_px - float(p.get("marketQuotePrice") or 0.0)) > 0.0001 or p.get("quoteTradeDate") != trade_date_b:
          p["marketQuotePrice"] = round(mkt_px, 4)
          p["quoteTradeDate"] = trade_date_b
          if prev_close > 0.0 and not p.get("prevClose"):
            p["prevClose"] = round(prev_close, 4)
          pos_touched = True
      if pos_touched:
        updated += 1
      continue
    if not force and p.get("dayGainSource") != "market_quote" and abs(float(p.get("dayGainPct") or 0.0)) > 1e-6:
      if pos_touched:
        updated += 1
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

    eff_prev_date = str(prev_date or prev_us_trading_day(trade_date))[:10]
    tb_key = f"{trade_date}|{eff_prev_date}"
    if tb_key not in today_buys_cache:
      today_buys_cache[tb_key] = _collect_today_buys(orders, transactions, trade_date, eff_prev_date)
    aid = str(p.get("accountId") or "")
    t_qty, t_cost = today_buys_cache[tb_key].get((aid, sym), (0.0, 0.0))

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
      pos_touched = True

    if pos_touched:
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
    if not is_quotable_position(p):
      continue
    is_csv_pos = p.get("dayGainSource") == "broker"
    if not is_csv_pos and p.get("dayGainSource") != "market_quote":
      continue
    aid = str(p.get("accountId") or "")
    acct = accounts.get(aid)
    if not isinstance(acct, dict):
      continue
    is_pos_csv = acct.get("positionsSource") == "positions_csv"
    if is_csv_pos:
      if not is_pos_csv:
        continue
    else:
      if not acct.get("snapTradeId") or acct.get("dayGainSource") == "broker" or is_pos_csv:
        continue
    qty = float(p.get("quantity") or 0.0)
    mkt_px = float(p.get("marketQuotePrice") or 0.0)
    prev_cl = float(p.get("prevClose") or 0.0)
    if qty <= 1e-8 or mkt_px <= 0.0 or (not is_csv_pos and prev_cl <= 0.0):
      continue
    pos_asof = str(p.get("asOf") or acct.get("asOf") or "")[:10]
    q_date = str(p.get("quoteTradeDate") or "")[:10]
    if is_csv_pos:
      # Only mark intraday Positions CSV holdings using quotes from the EXACT same trading day
      if not pos_asof or not q_date or q_date != pos_asof:
        continue
    elif not _quote_date_fresh(pos_asof, q_date):
      continue
    quoted_aids.add(aid)

    broker_px = float(p.get("csvBrokerPrice") or p.get("brokerPrice") or p.get("lastPrice") or 0.0)
    if broker_px <= 0.0:
      continue
    ratio = mkt_px / broker_px
    if not (0.5 <= ratio <= 2.0):
      continue

    cur_last = float(p.get("lastPrice") or 0.0)
    old_val = float(p.get("currentValue") or 0.0)
    new_val = round(qty * mkt_px, 2)
    delta_val = round(new_val - old_val, 2)

    if is_csv_pos:
      # Preserve immutable CSV anchor so repeated live quote refreshes compute exact
      # live open-lot P&L (csvDayGain + qty * (livePx - csvPrice)) for overnight,
      # intraday-bought, and blended Fidelity CSV lots with zero cumulative drift!
      if "csvBrokerPrice" not in p or float(p.get("csvBrokerPrice") or 0.0) <= 0.0:
        p["csvBrokerPrice"] = round(broker_px, 4)
      if "csvBrokerDayGain" not in p:
        p["csvBrokerDayGain"] = round(float(p.get("dayGain") or 0.0), 2)
      csv_px = float(p["csvBrokerPrice"])
      csv_dg = float(p["csvBrokerDayGain"])
      new_dg = round(csv_dg + qty * (mkt_px - csv_px), 2)
      old_dg = float(p.get("dayGain") or 0.0)
      if abs(cur_last - mkt_px) <= 0.0001 and abs(delta_val) <= 0.005 and abs(new_dg - old_dg) <= 0.005:
        continue
      if "brokerPrice" not in p:
        p["brokerPrice"] = round(csv_px, 4)
      p["priceSource"] = "market_quote"
      p["lastPrice"] = round(mkt_px, 4)
      p["currentValue"] = new_val
      p["dayGain"] = new_dg
      cb = float(p.get("costBasis") or 0.0)
      if cb > 0.0:
        p["dayGainPct"] = round((new_dg / abs(cb)) * 100.0, 2)
        tot_gl = round(new_val - cb, 2)
        p["totalGain"] = tot_gl
        p["totalGainPct"] = round((tot_gl / abs(cb)) * 100.0, 2)
      else:
        day_base = new_val - new_dg
        p["dayGainPct"] = round((new_dg / day_base) * 100.0, 2) if day_base > 0.01 else 0.0
      if isinstance(price_snapshots, dict):
        sym_up = str(p.get("symbol") or "").strip().upper()
        if pos_asof and q_date == pos_asof and sym_up:
          day_snaps = price_snapshots.get(pos_asof)
          if not isinstance(day_snaps, dict):
            day_snaps = {}
            price_snapshots[pos_asof] = day_snaps
          day_snaps[sym_up] = round(mkt_px, 4)
      acct_deltas[aid] = round(acct_deltas.get(aid, 0.0) + delta_val, 2)
      pos_adjusted += 1
      continue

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

  if not acct_deltas and not quoted_aids and not balance_history:
    return {"positionsAdjusted": pos_adjusted, "accountsAdjusted": 0}

  # Index balanceHistory by accountId for O(1) today/yesterday update & dayGain recomputation
  bh_by_aid: dict[str, list[dict[str, Any]]] = {}
  if balance_history:
    for pt in balance_history:
      aid = str(pt.get("accountId") or "")
      if aid:
        bh_by_aid.setdefault(aid, []).append(pt)

  traded_aids_by_date = _collect_traded_accounts_by_date(orders, transactions)
  # Track explicit non-trade, non-sweep cash flows (deposits/withdrawals/dividends/interest) per (accountId, date)
  cash_flow_by_aid_date: dict[tuple[str, str], float] = {}
  for t in transactions or []:
    if not isinstance(t, dict) or t.get("isSweep"):
      continue
    cat = str(t.get("category") or "")
    if cat not in ("deposit", "withdrawal", "transfer_in", "transfer_out", "dividend", "interest", "fee"):
      continue
    t_aid = str(t.get("accountId") or "")
    t_d = str(t.get("date") or "")[:10]
    if t_aid and t_d:
      cash_flow_by_aid_date[(t_aid, t_d)] = round(
          cash_flow_by_aid_date.get((t_aid, t_d), 0.0) + float(t.get("amount") or 0.0), 2
      )

  # Also include SnapTrade accounts that rotated 100% into cash yesterday so their stale
  # pre-trade yesterday balanceHistory point can be calibrated even with zero equity holdings today.
  all_cash_after_trade_aids: set[str] = set()
  for aid, acct in accounts.items():
    if isinstance(acct, dict) and acct.get("snapTradeId") and acct.get("positionsSource") != "positions_csv":
      if bh_by_aid.get(aid) and not any(
          not p.get("isCoreCash") and p.get("assetClass") != "Cash & Core"
          for p in pos_by_aid.get(aid, [])
      ):
        all_cash_after_trade_aids.add(aid)

  candidate_aids = sorted(set(acct_deltas.keys()) | quoted_aids | all_cash_after_trade_aids)
  if not candidate_aids:
    return {"positionsAdjusted": pos_adjusted, "accountsAdjusted": 0}

  accts_adjusted = 0
  for aid in candidate_aids:
    acct = accounts.get(aid)
    if not isinstance(acct, dict):
      continue
    is_pos_csv = acct.get("positionsSource") == "positions_csv"
    if not is_pos_csv and (not acct.get("snapTradeId") or acct.get("dayGainSource") == "broker"):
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
          if pt.get("date") == as_of and pt.get("source") in ("snaptrade_api", "positions_csv"):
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

    # Pass 2a: Pre-market / weekend alignment — skip positions_csv accounts (anchored to CSV date)
    if not is_pos_csv and best_prev is not None and best_d and as_of:
      for p in acct_pos:
        if not is_quotable_position(p) or p.get("dayGainSource") != "market_quote":
          continue
        q_date = str(p.get("quoteTradeDate") or "")[:10]
        mkt_px = float(p.get("marketQuotePrice") or 0.0)
        if q_date and mkt_px > 0.0 and as_of > q_date and best_d >= q_date:
          had_stale_buy = float(p.get("todayBuyQty") or 0.0) > 1e-8
          if had_stale_buy or abs(float(p.get("prevClose") or 0.0) - mkt_px) > 0.0001 or abs(float(p.get("dayGain") or 0.0)) > 0.005:
            p["prevClose"] = round(mkt_px, 4)
            p["prevCloseSource"] = "prior_session_close"
            p["quotePrevDate"] = best_d
            p["lastPriceChange"] = 0.0
            p["dayGain"] = 0.0
            p["dayGainPct"] = 0.0
            p.pop("todayBuyQty", None)
            p.pop("todayBuyAvgPrice", None)
            pos_adjusted += 1

    # Pass 2b: Calibrate stale intraday or pre-settlement yesterday `snaptrade_api`
    # balanceHistory point to exact official prior-day close when zero trades occurred today.
    if (
        not is_pos_csv
        and best_prev is not None
        and best_d
        and 1 <= gap_days <= 4
        and best_prev.get("source") == "snaptrade_api"
        and (aid, as_of) not in traded_aids_by_date
        and not any(float(p.get("todayBuyQty") or 0.0) > 1e-8 for p in acct_pos)
    ):
      # Exclude Cash & Core holdings (e.g., brokered CDs like 69355NPP4) already included in acct["cashValue"]
      non_cash = [p for p in acct_pos if not p.get("isCoreCash") and p.get("assetClass") != "Cash & Core"]
      quoted_pos = [p for p in non_cash if is_quotable_position(p) and p.get("dayGainSource") == "market_quote"]
      has_unpriced_quotable = any(
          is_quotable_position(p) and float(p.get("prevClose") or 0.0) <= 0.0 for p in non_cash
      )
      all_today_quotes = bool(quoted_pos) and all(
          str(p.get("quoteTradeDate") or "")[:10] == as_of
          and (not p.get("quotePrevDate") or str(p.get("quotePrevDate"))[:10] == best_d)
          for p in quoted_pos
      )
      expected_prev_inv = 0.0
      for p in non_cash:
        q = float(p.get("quantity") or 0.0)
        pc = float(p.get("prevClose") or 0.0)
        if is_quotable_position(p) and p.get("dayGainSource") == "market_quote" and q > 1e-8 and pc > 0.0:
          expected_prev_inv += q * pc
        else:
          expected_prev_inv += float(p.get("currentValue") or 0.0)
      expected_prev_inv = round(expected_prev_inv, 2)

      has_cash_inv_split = best_prev.get("cash") is not None and best_prev.get("invested") is not None
      old_prev_inv = float(best_prev.get("invested") or 0.0)
      old_prev_cash = float(best_prev.get("cash") or 0.0)
      old_prev_bal = float(best_prev.get("balance") or 0.0)
      today_cash = float(acct.get("cashValue") or 0.0)
      today_cash_flow = float(cash_flow_by_aid_date.get((aid, as_of), 0.0))
      expected_prev_cash = round(today_cash - today_cash_flow, 2)

      yesterday_traded = (aid, best_d) in traded_aids_by_date
      is_delayed_inst = (
          str(acct.get("institutionFreshness") or "").strip().lower() == "delayed"
          or str(acct.get("institution") or "").strip().lower() == "fidelity"
      )
      cash_delta = round(today_cash - old_prev_cash, 2)
      inv_delta = round(expected_prev_inv - old_prev_inv, 2)
      # Delayed Akoya (Fidelity) never reports today's intraday trades; an equal-and-opposite
      # cash <-> invested swing from yesterday's pre-settlement snapshot is guaranteed to be
      # yesterday's overnight-settled trade even if /transactions lagged behind /positions.
      delayed_pretrade_swap = (
          is_delayed_inst
          and has_cash_inv_split
          and not best_prev.get("eodSnapshot")
          and abs(cash_delta) > 50.0
          and abs(inv_delta) > 50.0
          and abs(cash_delta + inv_delta) <= 0.20 * max(abs(cash_delta), abs(inv_delta))
      )
      sold_all_to_cash_yest = (
          len(non_cash) == 0
          and (yesterday_traded or delayed_pretrade_swap)
          and (
              (has_cash_inv_split and old_prev_inv > 100.0)
              or (not has_cash_inv_split and abs(expected_prev_cash - old_prev_bal) > 0.05)
          )
      )
      # Allow calibration on:
      #  - any non-eodSnapshot intraday/raw point, OR
      #  - any eodFallback estimate, OR
      #  - a delayed-institution (Fidelity Akoya) pre-settlement eodSnapshot when yesterday had trades.
      can_calibrate_post_trade_pt = (
          not best_prev.get("eodSnapshot")
          or bool(best_prev.get("eodFallback"))
          or (is_delayed_inst and yesterday_traded)
      )

      if can_calibrate_post_trade_pt and (yesterday_traded or delayed_pretrade_swap) and (
          (all_today_quotes and not has_unpriced_quotable) or sold_all_to_cash_yest
      ):
        expected_prev_total = round(expected_prev_cash + expected_prev_inv, 2)
        should_calibrate_post_trade = False
        if has_cash_inv_split:
          # Only update if yesterday's snapshot was captured pre-trade (invested differs from
          # post-trade holdings at yesterday's close, or cash/invested swapped on delayed Akoya).
          # Leaves already-post-trade snapshots (e.g. Schwab 401k with overnight cash interest) intact!
          inv_mismatch = abs(inv_delta) > max(1.0, 0.002 * max(old_prev_inv, expected_prev_inv, 1.0))
          if (inv_mismatch or delayed_pretrade_swap) and abs(expected_prev_total - old_prev_bal) > 0.05:
            should_calibrate_post_trade = True
        else:
          # Covers eodFallback, raw /balanceHistory, and pre-settlement delayed Akoya eodSnapshot
          if old_prev_bal > 0.0 and 0.50 <= (expected_prev_total / old_prev_bal) <= 2.0 and abs(expected_prev_total - old_prev_bal) > 0.05:
            should_calibrate_post_trade = True
        if should_calibrate_post_trade:
          best_prev["cash"] = expected_prev_cash
          best_prev["invested"] = expected_prev_inv
          best_prev["balance"] = expected_prev_total
          best_prev["prevCloseCalibrated"] = True
          acct_touched = True
      elif (
          not best_prev.get("eodSnapshot")
          and has_cash_inv_split
          and all_today_quotes
          and not has_unpriced_quotable
      ):
        if old_prev_inv > 0.0 and 0.70 <= (expected_prev_inv / old_prev_inv) <= 1.40:
          if abs(inv_delta) > 0.05:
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
    elif is_pos_csv and abs(delta) > 0.005:
      acct["dayGain"] = round(sum(float(p.get("dayGain") or 0.0) for p in acct_pos), 2)
      acct_touched = True

    if acct_touched:
      accts_adjusted += 1

  return {"positionsAdjusted": pos_adjusted, "accountsAdjusted": accts_adjusted}
