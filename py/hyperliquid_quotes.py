"""Stdlib-only Hyperliquid 24/7 weekend & US-holiday quote provider.

Uses Hyperliquid's public, keyless JSON endpoint (https://api.hyperliquid.xyz/info) to provide
live 24/7 mark/mid prices when US regular and CNBC extended-hours/overnight markets are closed
(weekends and US market holidays):

  1. Direct 1:1 HIP-3 stock/ETF perpetuals (`xyz:<SYMBOL>`, e.g. xyz:TSLA, xyz:NVDA, xyz:SOXL,
     xyz:TQQQ, xyz:SMH, xyz:TLT), guarded by both a non-US-equity blocklist and a +/-8% close
     price parity check against the holding's US regular close so colliding non-equity names
     (such as xyz:CL oil vs NYSE:CL) can never cross-map.
  2. Explicit 1x spot/index/commodity proxies (VOO/SPY -> xyz:SP500, QQQ -> xyz:XYZ100,
     IBIT/FBTC -> BTC, ETHA/FETH -> ETH, GLD/IAU -> xyz:GOLD, SLV -> xyz:SILVER) and
     leveraged/inverse ETFs (ETHD -> ETH x -2, TSLZ -> xyz:TSLA x -2, BITU -> BTC x +2,
     ETHT -> ETH x +2, NVDL -> xyz:NVDA x +2, SQQQ -> xyz:XYZ100 x -3, etc.).

Move baseline: exact 1h `candleSnapshot` close at the most recent US regular market close
(4:00 PM ET, or 1:00 PM ET on NYSE early-close half-days), cached in memory per trading-day
close so periodic 5-minute weekend auto-syncs only issue 1-2 lightweight `allMids` requests.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from typing import Any, Callable
import urllib.request
from zoneinfo import ZoneInfo

_US_EASTERN = ZoneInfo("America/New_York")

HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
USER_AGENT = "MyNetWorth/1.0"

# Cache historical 4 PM ET close candles for 24h (a closed historical candle never mutates)
_CLOSE_CANDLE_TTL_SEC = 86400.0
_HL_LOCK = threading.Lock()
_CLOSE_CANDLE_CACHE: dict[tuple[str, str], tuple[float, float]] = {}

# Non-US-equity HIP-3 xyz markets (commodities, FX, indices, private-equity perps, foreign listings)
# excluded from automatic direct 1:1 US ticker matching so they never collide with US stock tickers.
_XYZ_NON_US_EQUITY_BLOCKLIST: frozenset[str] = frozenset({
    # Commodities / energy / metals / agriculture / rates / FX / volatility / indices
    "ALUMINIUM", "BRENTOIL", "CL", "COPPER", "CORN", "DRAM", "DXY", "EUR",
    "GBP", "GOLD", "H100", "HO", "IBOV", "JP225", "JPY", "KR200", "KRW",
    "NATGAS", "NIFTY", "PALLADIUM", "PLATINUM", "SILVER", "SP500", "TTF",
    "URANIUM", "US10Y", "VIX", "VOL", "WHEAT", "XYZ100",
    # Private companies / pre-IPO / non-US / thematic baskets on xyz
    "ADVANTEST", "AMEC", "ANDURIL", "ANT", "ANTHROPIC", "BIRD", "BOT",
    "CAMBRICON", "CATL", "CBRS", "COGNITION", "CRUSOE", "CXMT", "DEEPSEEK",
    "ETCHED", "GIGADEV", "HYUNDAI", "IBIDEN", "INNOLIGHT", "JIO", "KALSHI",
    "KIOXIA", "KRAKEN", "KSTR", "LYTE", "MINIMAX", "NCLD", "OPENAI", "OURA",
    "PERP", "POLY", "PURRDAT", "RAMP", "RELIANCE", "REVOLUT", "SHAZ", "SHEIN",
    "SKHX", "SKHY", "SMSN", "SOFTBANK", "SPACEX", "SPCX", "SSI", "STRIPE",
    "TENCENT", "THINK", "UNITREE", "YMTC", "ZHIPU",
})

# Explicit proxy & leveraged/inverse ETF mappings:
#   US_SYMBOL -> (hyperliquid_coin, dex, leverage)
# dex == "" means native Hyperliquid crypto perp (`allMids`), dex == "xyz" means HIP-3 xyz dex.
_HYPERLIQUID_PROXY_MAP: dict[str, tuple[str, str, float]] = {
    # --- Native Crypto Spot & Leveraged/Inverse ETFs (24/7) ---
    "BTC": ("BTC", "", 1.0),
    "IBIT": ("BTC", "", 1.0),
    "FBTC": ("BTC", "", 1.0),
    "BITB": ("BTC", "", 1.0),
    "ARKB": ("BTC", "", 1.0),
    "GBTC": ("BTC", "", 1.0),
    "HODL": ("BTC", "", 1.0),
    "BRRR": ("BTC", "", 1.0),
    "EZBC": ("BTC", "", 1.0),
    "BTCO": ("BTC", "", 1.0),
    "BITO": ("BTC", "", 1.0),
    "BTCW": ("BTC", "", 1.0),
    "BITU": ("BTC", "", 2.0),
    "BITX": ("BTC", "", 2.0),
    "BTCL": ("BTC", "", 2.0),
    "BITI": ("BTC", "", -1.0),
    "SBIT": ("BTC", "", -2.0),
    "BTCZ": ("BTC", "", -2.0),
    "ETH": ("ETH", "", 1.0),
    "ETHA": ("ETH", "", 1.0),
    "FETH": ("ETH", "", 1.0),
    "ETHW": ("ETH", "", 1.0),
    "ETHE": ("ETH", "", 1.0),
    "ETHV": ("ETH", "", 1.0),
    "EZET": ("ETH", "", 1.0),
    "QETH": ("ETH", "", 1.0),
    "CETH": ("ETH", "", 1.0),
    "EETH": ("ETH", "", 1.0),
    "ETHT": ("ETH", "", 2.0),
    "ETHU": ("ETH", "", 2.0),
    "SETH": ("ETH", "", -1.0),
    "ETHD": ("ETH", "", -2.0),
    "SOL": ("SOL", "", 1.0),
    "BSOL": ("SOL", "", 1.0),
    "GSOL": ("SOL", "", 1.0),
    "SOLT": ("SOL", "", 2.0),
    "SOLZ": ("SOL", "", -2.0),
    "XXRP": ("XRP", "", 2.0),

    # --- US Equity Index 1x & Leveraged/Inverse ETFs ---
    "SPY": ("xyz:SP500", "xyz", 1.0),
    "VOO": ("xyz:SP500", "xyz", 1.0),
    "IVV": ("xyz:SP500", "xyz", 1.0),
    "SPLG": ("xyz:SP500", "xyz", 1.0),
    "FXAIX": ("xyz:SP500", "xyz", 1.0),
    "VFIAX": ("xyz:SP500", "xyz", 1.0),
    "SWPPX": ("xyz:SP500", "xyz", 1.0),
    "VTI": ("xyz:SP500", "xyz", 1.0),
    "ITOT": ("xyz:SP500", "xyz", 1.0),
    "SCHB": ("xyz:SP500", "xyz", 1.0),
    "FSKAX": ("xyz:SP500", "xyz", 1.0),
    "SSO": ("xyz:SP500", "xyz", 2.0),
    "SPUU": ("xyz:SP500", "xyz", 2.0),
    "UPRO": ("xyz:SP500", "xyz", 3.0),
    "SPXL": ("xyz:SP500", "xyz", 3.0),
    "SH": ("xyz:SP500", "xyz", -1.0),
    "SDS": ("xyz:SP500", "xyz", -2.0),
    "SPXU": ("xyz:SP500", "xyz", -3.0),
    "SPXS": ("xyz:SP500", "xyz", -3.0),
    "QQQ": ("xyz:XYZ100", "xyz", 1.0),
    "QQQM": ("xyz:XYZ100", "xyz", 1.0),
    "ONEQ": ("xyz:XYZ100", "xyz", 1.0),
    "QLD": ("xyz:XYZ100", "xyz", 2.0),
    "TQQQ": ("xyz:XYZ100", "xyz", 3.0),
    "PSQ": ("xyz:XYZ100", "xyz", -1.0),
    "QID": ("xyz:XYZ100", "xyz", -2.0),
    "SQQQ": ("xyz:XYZ100", "xyz", -3.0),

    # --- Commodities, Rates & Sector ETFs ---
    "GLD": ("xyz:GOLD", "xyz", 1.0),
    "IAU": ("xyz:GOLD", "xyz", 1.0),
    "GLDM": ("xyz:GOLD", "xyz", 1.0),
    "SGOL": ("xyz:GOLD", "xyz", 1.0),
    "BAR": ("xyz:GOLD", "xyz", 1.0),
    "PHYS": ("xyz:GOLD", "xyz", 1.0),
    "UGL": ("xyz:GOLD", "xyz", 2.0),
    "GLL": ("xyz:GOLD", "xyz", -2.0),
    "SLV": ("xyz:SILVER", "xyz", 1.0),
    "SIVR": ("xyz:SILVER", "xyz", 1.0),
    "PSLV": ("xyz:SILVER", "xyz", 1.0),
    "AGQ": ("xyz:SILVER", "xyz", 2.0),
    "ZSL": ("xyz:SILVER", "xyz", -2.0),
    "USO": ("xyz:CL", "xyz", 1.0),
    "UCO": ("xyz:CL", "xyz", 2.0),
    "SCO": ("xyz:CL", "xyz", -2.0),
    "UNG": ("xyz:NATGAS", "xyz", 1.0),
    "BOIL": ("xyz:NATGAS", "xyz", 2.0),
    "KOLD": ("xyz:NATGAS", "xyz", -2.0),
    "CPER": ("xyz:COPPER", "xyz", 1.0),
    "SOXX": ("xyz:SMH", "xyz", 1.0),
    "SOXL": ("xyz:SMH", "xyz", 3.0),
    "SOXS": ("xyz:SMH", "xyz", -3.0),
    "TMF": ("xyz:TLT", "xyz", 3.0),
    "TMV": ("xyz:TLT", "xyz", -3.0),
    "UBT": ("xyz:TLT", "xyz", 2.0),
    "TBT": ("xyz:TLT", "xyz", -2.0),
    "MAGX": ("xyz:MAGS", "xyz", 2.0),
    "LABU": ("xyz:XBI", "xyz", 3.0),
    "LABD": ("xyz:XBI", "xyz", -3.0),
    "ERX": ("xyz:XLE", "xyz", 2.0),
    "ERY": ("xyz:XLE", "xyz", -2.0),
    "KORU": ("xyz:EWY", "xyz", 3.0),
    "UUP": ("xyz:DXY", "xyz", 1.0),

    # --- Single-Stock Leveraged / Inverse ETFs & Dual Share Classes ---
    "TSLL": ("xyz:TSLA", "xyz", 2.0),
    "TSLT": ("xyz:TSLA", "xyz", 2.0),
    "TSLU": ("xyz:TSLA", "xyz", 2.0),
    "TSLZ": ("xyz:TSLA", "xyz", -2.0),
    "TSLQ": ("xyz:TSLA", "xyz", -2.0),
    "TSDD": ("xyz:TSLA", "xyz", -2.0),
    "TSLS": ("xyz:TSLA", "xyz", -1.0),
    "TSLI": ("xyz:TSLA", "xyz", -1.0),
    "NVDL": ("xyz:NVDA", "xyz", 2.0),
    "NVDX": ("xyz:NVDA", "xyz", 2.0),
    "NVDU": ("xyz:NVDA", "xyz", 2.0),
    "NVD": ("xyz:NVDA", "xyz", -2.0),
    "NVDQ": ("xyz:NVDA", "xyz", -2.0),
    "NVDS": ("xyz:NVDA", "xyz", -1.5),
    "NVDD": ("xyz:NVDA", "xyz", -1.0),
    "MSTU": ("xyz:MSTR", "xyz", 2.0),
    "MSTX": ("xyz:MSTR", "xyz", 2.0),
    "MSTZ": ("xyz:MSTR", "xyz", -2.0),
    "SMST": ("xyz:MSTR", "xyz", -2.0),
    "CONL": ("xyz:COIN", "xyz", 2.0),
    "COIG": ("xyz:COIN", "xyz", 2.0),
    "CONI": ("xyz:COIN", "xyz", -2.0),
    "PLTU": ("xyz:PLTR", "xyz", 2.0),
    "PTIR": ("xyz:PLTR", "xyz", 2.0),
    "PLTZ": ("xyz:PLTR", "xyz", -2.0),
    "PLTD": ("xyz:PLTR", "xyz", -1.0),
    "AMDL": ("xyz:AMD", "xyz", 2.0),
    "AMUU": ("xyz:AMD", "xyz", 2.0),
    "AMDD": ("xyz:AMD", "xyz", -1.0),
    "AMDS": ("xyz:AMD", "xyz", -1.0),
    "AAPU": ("xyz:AAPL", "xyz", 2.0),
    "AAPD": ("xyz:AAPL", "xyz", -1.0),
    "AMZU": ("xyz:AMZN", "xyz", 2.0),
    "AMZZ": ("xyz:AMZN", "xyz", 2.0),
    "AMZD": ("xyz:AMZN", "xyz", -1.0),
    "GOOG": ("xyz:GOOGL", "xyz", 1.0),
    "GGLL": ("xyz:GOOGL", "xyz", 2.0),
    "GGLS": ("xyz:GOOGL", "xyz", -1.0),
    "FBL": ("xyz:META", "xyz", 2.0),
    "METU": ("xyz:META", "xyz", 2.0),
    "METD": ("xyz:META", "xyz", -1.0),
    "MSFU": ("xyz:MSFT", "xyz", 2.0),
    "MSFD": ("xyz:MSFT", "xyz", -1.0),
    "NFXL": ("xyz:NFLX", "xyz", 2.0),
    "NFXS": ("xyz:NFLX", "xyz", -1.0),
    "MUU": ("xyz:MU", "xyz", 2.0),
    "MUD": ("xyz:MU", "xyz", -1.0),
    "AVL": ("xyz:AVGO", "xyz", 2.0),
    "AVGU": ("xyz:AVGO", "xyz", 2.0),
    "AVS": ("xyz:AVGO", "xyz", -1.0),
    "ARMU": ("xyz:ARM", "xyz", 2.0),
    "SMCX": ("xyz:SMCI", "xyz", 2.0),
    "SMCZ": ("xyz:SMCI", "xyz", -2.0),
    "BABX": ("xyz:BABA", "xyz", 2.0),
    "ROBN": ("xyz:HOOD", "xyz", 2.0),
    "HODU": ("xyz:HOOD", "xyz", 2.0),
    "TSMX": ("xyz:TSM", "xyz", 2.0),
    "TSMG": ("xyz:TSM", "xyz", 2.0),
    "ORCX": ("xyz:ORCL", "xyz", 2.0),
    "CRWL": ("xyz:CRWD", "xyz", 2.0),
    "LLYX": ("xyz:LLY", "xyz", 2.0),
}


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


def _is_us_trading_day(d: dt.date) -> bool:
  return d.weekday() < 5 and d not in _us_market_holidays(d.year)


def _us_market_close_hour(d: dt.date) -> int:
  """Return NYSE regular market close hour (ET): 13 on half-days, 16 normally."""
  thanksgiving = _nth_weekday(d.year, 11, 3, 4)
  if d == thanksgiving + dt.timedelta(days=1):
    return 13
  if d.month == 12 and d.day == 24 and _is_us_trading_day(d):
    return 13
  if d.month == 7 and d.day == 3 and _is_us_trading_day(d) and dt.date(d.year, 7, 4).weekday() in (1, 2, 3, 4):
    return 13
  return 16


def _next_us_trading_day(d: dt.date) -> dt.date:
  cand = d + dt.timedelta(days=1)
  for _ in range(14):
    if _is_us_trading_day(cand):
      return cand
    cand += dt.timedelta(days=1)
  return cand


def _prev_us_trading_day(d: dt.date) -> dt.date:
  cand = d - dt.timedelta(days=1)
  for _ in range(14):
    if _is_us_trading_day(cand):
      return cand
    cand -= dt.timedelta(days=1)
  return cand


def is_us_weekend_or_holiday_closed(now_ts: float | None = None) -> bool:
  """Return True when both US regular and CNBC extended/overnight sessions are closed.

  Active Hyperliquid 24/7 windows (US Eastern):
    - Saturday (all day)
    - Sunday before 7:55 PM ET (before Sunday overnight reopen)
    - US weekday market holidays before 6:00 PM ET (or all day if tomorrow is also closed,
      e.g. Friday New Year's Day or Good Friday)
    - Trading day at/after 8:00 PM ET when tomorrow is a weekend or US market holiday
      (e.g. Friday >= 8:00 PM ET, or Thursday Dec 31 >= 8:00 PM ET before Jan 1 holiday)
  """
  now_et = dt.datetime.fromtimestamp(time.time() if now_ts is None else now_ts, _US_EASTERN)
  d = now_et.date()
  wd = now_et.weekday()
  mins = now_et.hour * 60 + now_et.minute
  tomorrow = d + dt.timedelta(days=1)
  tomorrow_closed = not _is_us_trading_day(tomorrow)

  if wd == 5:
    return True
  if wd == 6:
    return mins < (19 * 60 + 55)
  if not _is_us_trading_day(d):
    return True if tomorrow_closed else (mins < 18 * 60)
  return tomorrow_closed and mins >= (20 * 60)


def hyperliquid_ext_session_name(now_ts: float | None = None) -> str:
  """Return 'holiday' on US market holidays / holiday eves, else 'weekend'."""
  now_et = dt.datetime.fromtimestamp(time.time() if now_ts is None else now_ts, _US_EASTERN)
  d = now_et.date()
  wd = now_et.weekday()
  if wd < 5 and not _is_us_trading_day(d):
    return "holiday"
  if wd < 4:  # Mon-Thu evening before a weekday holiday (e.g. Thu Dec 31 before Fri Jan 1)
    tomorrow = d + dt.timedelta(days=1)
    if tomorrow.weekday() < 5 and not _is_us_trading_day(tomorrow):
      return "holiday"
  return "weekend"


def last_us_regular_close_dt(now_ts: float | None = None) -> dt.datetime:
  """Return the exact ET datetime of the most recent completed US regular market close."""
  now_et = dt.datetime.fromtimestamp(time.time() if now_ts is None else now_ts, _US_EASTERN)
  d = now_et.date()
  if _is_us_trading_day(d):
    close_hr = _us_market_close_hour(d)
    close_today = dt.datetime(d.year, d.month, d.day, close_hr, 0, 0, tzinfo=_US_EASTERN)
    if now_et >= close_today:
      return close_today
  prev_d = _prev_us_trading_day(d)
  return dt.datetime(prev_d.year, prev_d.month, prev_d.day, _us_market_close_hour(prev_d), 0, 0, tzinfo=_US_EASTERN)


def clear_hyperliquid_cache() -> None:
  """Clear cached Hyperliquid 4 PM ET reference close candles (primarily for tests)."""
  with _HL_LOCK:
    _CLOSE_CANDLE_CACHE.clear()


def _format_leverage_suffix(lev: float) -> str:
  if abs(lev - 1.0) < 1e-6:
    return ""
  sign = "+" if lev > 0 else ""
  if abs(lev - round(lev)) < 1e-6:
    return f" ({sign}{int(round(lev))}x)"
  return f" ({sign}{lev:.1f}x)"


def format_proxy_label(coin: str, leverage: float, *, direct_match: bool = False) -> str:
  """Build a compact human-readable label like 'ETH (-2x)', 'xyz:TSLA (-2x)', or 'xyz:TSLA'."""
  if direct_match and abs(leverage - 1.0) < 1e-6:
    return coin
  return f"{coin}{_format_leverage_suffix(leverage)}"


def _default_hl_post(payload: dict[str, Any], timeout: float = 8.0) -> Any:
  req = urllib.request.Request(
      HYPERLIQUID_INFO_URL,
      data=json.dumps(payload).encode("utf-8"),
      headers={
          "Content-Type": "application/json",
          "Accept": "application/json",
          "User-Agent": USER_AGENT,
      },
      method="POST",
  )
  with urllib.request.urlopen(req, timeout=timeout) as resp:
    return json.loads(resp.read().decode("utf-8", errors="replace"))


def _parse_float(raw: Any) -> float | None:
  if raw is None:
    return None
  try:
    v = float(raw)
    return v if (v == v and v > 0.0) else None
  except (TypeError, ValueError):
    return None


def _fetch_close_candle_px(
    coin: str,
    close_dt: dt.datetime,
    *,
    post_fn: Callable[[dict[str, Any]], Any],
) -> float | None:
  """Fetch and cache the Hyperliquid 1h candle close at the exact US regular close timestamp."""
  cache_key = (coin, close_dt.isoformat())
  now_mono = time.monotonic()
  with _HL_LOCK:
    cached = _CLOSE_CANDLE_CACHE.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < _CLOSE_CANDLE_TTL_SEC:
      return cached[1]

  close_ms = int(close_dt.timestamp() * 1000)
  target_bar_start_ms = int((close_dt - dt.timedelta(hours=1)).timestamp() * 1000)
  start_ms = int((close_dt - dt.timedelta(hours=4)).timestamp() * 1000)
  end_ms = int((close_dt + dt.timedelta(hours=2)).timestamp() * 1000)

  try:
    candles = post_fn({
        "type": "candleSnapshot",
        "req": {
            "coin": coin,
            "interval": "1h",
            "startTime": start_ms,
            "endTime": end_ms,
        },
    })
  except Exception:
    return None

  if not isinstance(candles, list) or not candles:
    return None

  exact_px: float | None = None
  best_before_t = -1
  best_before_px: float | None = None

  for c in candles:
    if not isinstance(c, dict):
      continue
    c_px = _parse_float(c.get("c"))
    if c_px is None:
      continue
    try:
      t_open = int(c.get("t", 0))
      t_close = int(c.get("T", 0))
    except (TypeError, ValueError):
      continue
    if t_open == target_bar_start_ms:
      exact_px = c_px
      break
    # Fallback: latest 1h candle closing at or before the US regular close (+60s tolerance)
    if t_close <= close_ms + 60_000 and t_close >= best_before_t:
      best_before_t = t_close
      best_before_px = c_px

  ref_px = exact_px if exact_px is not None else best_before_px
  if ref_px is not None and ref_px > 0.0:
    with _HL_LOCK:
      _CLOSE_CANDLE_CACHE[cache_key] = (time.monotonic(), ref_px)
  return ref_px


def resolve_hyperliquid_candidates(
    symbol: str,
    xyz_mids: dict[str, Any] | None = None,
    main_mids: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
  """Return ordered candidate Hyperliquid mappings for a US stock/ETF ticker.

  Direct 1:1 HIP-3 xyz listings (excluding non-US-equity commodities/private-company perps)
  are tried first (e.g. TSLA -> xyz:TSLA, SOXL -> xyz:SOXL, TQQQ -> xyz:TQQQ), followed by
  explicit proxy/leveraged mappings (e.g. ETHD -> ETH x -2, TSLZ -> xyz:TSLA x -2,
  VOO -> xyz:SP500 x 1).
  """
  sym = str(symbol or "").strip().upper()
  if not sym:
    return []

  candidates: list[dict[str, Any]] = []
  xyz_key = f"xyz:{sym}"
  if sym not in _XYZ_NON_US_EQUITY_BLOCKLIST and (xyz_mids is None or xyz_key in xyz_mids):
    candidates.append({
        "coin": xyz_key,
        "dex": "xyz",
        "leverage": 1.0,
        "direct": True,
    })

  proxy = _HYPERLIQUID_PROXY_MAP.get(sym)
  if proxy is not None:
    p_coin, p_dex, p_lev = proxy
    mids_tbl = main_mids if p_dex == "" else xyz_mids
    if mids_tbl is None or p_coin in mids_tbl:
      if not any(c["coin"] == p_coin and abs(c["leverage"] - p_lev) < 1e-6 for c in candidates):
        candidates.append({
            "coin": p_coin,
            "dex": p_dex,
            "leverage": float(p_lev),
            "direct": False,
        })

  return candidates


def fetch_hyperliquid_weekend_quotes(
    symbols: list[str] | set[str],
    regular_closes: dict[str, float],
    *,
    now_ts: float | None = None,
    timeout: float = 8.0,
    http_post: Callable[[dict[str, Any]], Any] | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
  """Fetch live 24/7 Hyperliquid quotes for eligible symbols during US weekend/holiday closures.

  Args:
    symbols: US equity/ETF ticker symbols to price.
    regular_closes: Map of uppercase symbol -> latest US regular market close price (> 0).
    now_ts: Optional epoch timestamp (defaults to time.time()).
    timeout: HTTP timeout in seconds per request.
    http_post: Optional callable(payload_dict) -> parsed JSON for testing.
    force: If True, bypass the weekend/holiday window check (useful for targeted tests).

  Returns:
    Map of uppercase symbol -> extended quote fields (`extPrice`, `extBasePrice`, `extChange`,
    `extChangePct`, `extSession`, `extTime`, `extDate`, `extNextTradeDate`, `extSource`,
    `extProxy`). Unmatched symbols are omitted so callers preserve CNBC quotes for them.
  """
  eff_now = time.time() if now_ts is None else float(now_ts)
  if not force and not is_us_weekend_or_holiday_closed(eff_now):
    return {}

  clean_syms = sorted({
      str(s or "").strip().upper()
      for s in symbols
      if str(s or "").strip() and float(regular_closes.get(str(s or "").strip().upper()) or 0.0) > 0.0
  })
  if not clean_syms:
    return {}

  post_fn: Callable[[dict[str, Any]], Any] = (
      http_post if callable(http_post) else (lambda body: _default_hl_post(body, timeout=timeout))
  )

  # Determine which Hyperliquid dex feeds we actually need
  need_main = any(
      (sym in _HYPERLIQUID_PROXY_MAP and _HYPERLIQUID_PROXY_MAP[sym][1] == "")
      for sym in clean_syms
  )
  need_xyz = any(
      (sym not in _XYZ_NON_US_EQUITY_BLOCKLIST)
      or (sym in _HYPERLIQUID_PROXY_MAP and _HYPERLIQUID_PROXY_MAP[sym][1] == "xyz")
      for sym in clean_syms
  )

  main_mids: dict[str, Any] = {}
  xyz_mids: dict[str, Any] = {}
  if need_main:
    try:
      res = post_fn({"type": "allMids"})
      if isinstance(res, dict):
        main_mids = res
    except Exception:
      main_mids = {}
  if need_xyz:
    try:
      res = post_fn({"type": "allMids", "dex": "xyz"})
      if isinstance(res, dict):
        xyz_mids = res
    except Exception:
      xyz_mids = {}

  if not main_mids and not xyz_mids:
    return {}

  now_et = dt.datetime.fromtimestamp(eff_now, _US_EASTERN)
  close_dt = last_us_regular_close_dt(eff_now)
  sess_name = hyperliquid_ext_session_name(eff_now)
  ext_time_iso = now_et.replace(microsecond=0).isoformat()
  ext_date_iso = now_et.date().isoformat()
  next_td_iso = _next_us_trading_day(now_et.date()).isoformat()

  # Resolve candidate mappings & fetch 4 PM ET reference close candle once per unique underlying coin
  sym_candidates: dict[str, list[dict[str, Any]]] = {}
  coins_needed: set[str] = set()
  for sym in clean_syms:
    cands = resolve_hyperliquid_candidates(sym, xyz_mids=xyz_mids, main_mids=main_mids)
    if cands:
      sym_candidates[sym] = cands
      for c in cands:
        coins_needed.add(c["coin"])

  if not coins_needed:
    return {}

  close_px_by_coin: dict[str, float] = {}
  for coin in sorted(coins_needed):
    c_px = _fetch_close_candle_px(coin, close_dt, post_fn=post_fn)
    if c_px is not None and c_px > 0.0:
      close_px_by_coin[coin] = c_px

  out: dict[str, dict[str, Any]] = {}
  for sym, cands in sym_candidates.items():
    reg_close = float(regular_closes.get(sym) or 0.0)
    if reg_close <= 0.0:
      continue

    chosen: dict[str, Any] | None = None
    chosen_live = 0.0
    chosen_ref = 0.0
    for cand in cands:
      coin = cand["coin"]
      mids_tbl = main_mids if cand["dex"] == "" else xyz_mids
      live_mid = _parse_float(mids_tbl.get(coin))
      ref_px = close_px_by_coin.get(coin)
      if live_mid is None or ref_px is None or ref_px <= 0.0:
        continue
      # For automatic direct 1:1 xyz:<SYM> matches, enforce +/-8% price parity at US close so
      # any unlisted private-company or foreign ticker sharing a US symbol is safely rejected.
      if cand["direct"]:
        parity = ref_px / reg_close
        if not (0.92 <= parity <= 1.08):
          continue
      chosen = cand
      chosen_live = live_mid
      chosen_ref = ref_px
      break

    if chosen is None:
      continue

    lev = float(chosen["leverage"])
    underlying_pct = (chosen_live - chosen_ref) / chosen_ref
    implied_pct = underlying_pct * lev
    # Guard against extreme bad ticks or negative implied ETF prices on large leveraged moves
    if implied_pct < -0.80:
      implied_pct = -0.80
    elif implied_pct > 2.00:
      implied_pct = 2.00

    ext_px = round(reg_close * (1.0 + implied_pct), 4)
    if ext_px <= 0.0:
      continue
    ext_chg = round(ext_px - reg_close, 4)
    ext_chg_pct = round((ext_chg / reg_close) * 100.0, 2)
    proxy_lbl = format_proxy_label(chosen["coin"], lev, direct_match=bool(chosen["direct"]))

    out[sym] = {
        "extPrice": ext_px,
        "extBasePrice": round(reg_close, 4),
        "extChange": ext_chg,
        "extChangePct": ext_chg_pct,
        "extSession": sess_name,
        "extTime": ext_time_iso,
        "extDate": ext_date_iso,
        "extNextTradeDate": next_td_iso,
        "extSource": "hyperliquid",
        "extProxy": proxy_lbl,
    }

  return out
