"""Zero-dependency stdlib Python client for SnapTrade API (2026 v2 Endpoints).

Matches SnapTrade Python SDK v13.5.5 active endpoints & wire protocol:
  - Base host: https://api.snaptrade.com
  - Active endpoints (v1 endpoints like /accounts, /holdings, /activities are
    deprecated and disabled on new Personal accounts):
      * GET  /accounts/all
      * GET  /authorizations
      * GET  /accounts/{accountId}/balances/v2
      * GET  /accounts/{accountId}/positions/all
      * GET  /accounts/{accountId}/transactions
      * GET  /accounts/{accountId}/orders/all
      * GET  /accounts/{accountId}/balanceHistory
      * POST /snapTrade/login
  - Personal API Key mode (default — free Personal tier):
      Your SnapTrade user is provisioned automatically at signup. Do NOT call
      registerUser and do NOT send userId/userSecret query params. Authenticate
      requests using clientId + timestamp + HMAC-SHA256 Signature header.
  - Commercial API Key mode (optional multi-user):
      Registers/uses per-user userId & userSecret query params alongside HMAC Signature.

Secrets are stored strictly in a local 0600 JSON file outside git.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import urlencode, urlsplit
import urllib.request
from zoneinfo import ZoneInfo

from py.io_utils import write_json_atomic
from py.market_quotes import (
    _order_trade_date,
    enrich_positions_with_quotes,
    reconcile_prev_close_with_snapshots,
    reconcile_stale_position_prices,
)
from py.state_schema import (
    MONEY_MARKET_SYMBOLS,
    OPTION_SYMBOL_RE,
    classify_account_type,
    classify_asset_class,
    compute_holdings_signature,
    is_cd_position,
)

DEFAULT_SNAPTRADE_BASE_URL = "https://api.snaptrade.com"
DEFAULT_TIMEOUT_SEC = 35
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF_SEC = 1.5
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
_US_EASTERN = ZoneInfo("America/New_York")


def _observed_holiday(year: int, month: int, day: int) -> dt.date:
  d = dt.date(year, month, day)
  if d.weekday() == 5:  # Saturday -> Friday
    return d - dt.timedelta(days=1)
  if d.weekday() == 6:  # Sunday -> Monday
    return d + dt.timedelta(days=1)
  return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
  first = dt.date(year, month, 1)
  offset = (weekday - first.weekday()) % 7
  return first + dt.timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
  nxt = dt.date(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
  last = nxt - dt.timedelta(days=1)
  offset = (last.weekday() - weekday) % 7
  return last - dt.timedelta(days=offset)


def _good_friday(year: int) -> dt.date:
  # Anonymous Gregorian Easter algorithm (Meeus/Jones/Butcher), minus 2 days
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
  """Return standard NYSE/NASDAQ full-day market holidays for a given year."""
  hols = {
      _observed_holiday(year, 1, 1),       # New Year's Day
      _nth_weekday(year, 1, 0, 3),         # MLK Jr. Day
      _nth_weekday(year, 2, 0, 3),         # Presidents' Day
      _good_friday(year),                  # Good Friday
      _last_weekday(year, 5, 0),           # Memorial Day
      _observed_holiday(year, 7, 4),       # Independence Day
      _nth_weekday(year, 9, 0, 1),         # Labor Day
      _nth_weekday(year, 11, 3, 4),        # Thanksgiving Day
      _observed_holiday(year, 12, 25),     # Christmas Day
  }
  if year >= 2022:
    hols.add(_observed_holiday(year, 6, 19))  # Juneteenth
  # Also include next year's New Year's Day if observed on Dec 31 of `year`
  ny_next = _observed_holiday(year + 1, 1, 1)
  if ny_next.year == year:
    hols.add(ny_next)
  return hols


def _is_us_trading_day(d: dt.date) -> bool:
  return d.weekday() < 5 and d not in _us_market_holidays(d.year)


def is_us_market_open(now_ts: float | None = None) -> bool:
  """Return True during regular US stock market hours (Mon-Fri 9:30 AM - 4:00 PM ET, non-holiday)."""
  ts = time.time() if now_ts is None else float(now_ts)
  et = dt.datetime.fromtimestamp(ts, tz=_US_EASTERN)
  if not _is_us_trading_day(et.date()):
    return False
  t = et.time()
  return dt.time(9, 30) <= t < dt.time(16, 0)


def next_us_market_open_ts(now_ts: float | None = None) -> float:
  """Return UTC epoch timestamp of the next US market open (9:30 AM ET) strictly after now_ts."""
  ts = time.time() if now_ts is None else float(now_ts)
  et = dt.datetime.fromtimestamp(ts, tz=_US_EASTERN)
  cur_d = et.date()
  for delta in range(14):
    cand_d = cur_d + dt.timedelta(days=delta)
    if not _is_us_trading_day(cand_d):
      continue
    open_dt = dt.datetime(cand_d.year, cand_d.month, cand_d.day, 9, 30, tzinfo=_US_EASTERN)
    open_ts = open_dt.timestamp()
    if open_ts > ts:
      return open_ts
  return ts + 86400.0


def next_us_market_close_ts(now_ts: float | None = None) -> float:
  """Return UTC epoch timestamp of today's US market close (4:00 PM ET) when market is open."""
  ts = time.time() if now_ts is None else float(now_ts)
  et = dt.datetime.fromtimestamp(ts, tz=_US_EASTERN)
  close_dt = dt.datetime(et.year, et.month, et.day, 16, 0, tzinfo=_US_EASTERN)
  close_ts = close_dt.timestamp()
  return close_ts if close_ts > ts else ts + 60.0


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
  return dt.date.today().isoformat()


def _safe_float(val: Any, default: float | None = 0.0) -> float | None:
  if val is None or val == "":
    return default
  try:
    f = float(val)
    return f if f == f else default  # NaN guard
  except (TypeError, ValueError):
    return default


def _extract_iso_date(raw: Any) -> str:
  s = str(raw or "").strip()
  m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
  return m.group(1) if m else ""


def _parse_local_iso_date(raw: Any) -> str:
  """Convert an ISO timestamp (e.g. UTC sync_status.balances) to local YYYY-MM-DD."""
  s = str(raw or "").strip()
  if not s:
    return ""
  if "T" in s or " " in s:
    try:
      norm = s[:-1] + "+00:00" if s.endswith("Z") else s
      parsed = dt.datetime.fromisoformat(norm)
      if parsed.tzinfo is not None:
        return parsed.astimezone().date().isoformat()
      return parsed.date().isoformat()
    except ValueError:
      pass
  return _extract_iso_date(s)


def _compute_account_day_gain_from_history(
    current_val: float,
    as_of: str,
    acct_bh_points: list[dict[str, Any]],
    *,
    max_lookback_days: int = 7,
) -> tuple[float, str | None]:
  """Compute daily balance change vs the latest prior-date balanceHistory point within lookback."""
  if not as_of or not acct_bh_points:
    return (0.0, None)
  try:
    cur_d = dt.date.fromisoformat(as_of)
  except ValueError:
    return (0.0, None)

  best_pt: dict[str, Any] | None = None
  best_date = ""
  for pt in acct_bh_points:
    d = str(pt.get("date") or "")
    if not d or d >= as_of:
      continue
    if pt.get("balance") is None:
      continue
    if d > best_date:
      best_date = d
      best_pt = pt

  if best_pt is None or not best_date:
    return (0.0, None)
  try:
    prev_d = dt.date.fromisoformat(best_date)
  except ValueError:
    return (0.0, None)
  gap = (cur_d - prev_d).days
  if gap < 1 or gap > max_lookback_days:
    return (0.0, None)
  return (round(float(current_val) - float(best_pt["balance"]), 2), best_date)


def _mask_acct_num(num: str) -> str:
  s = str(num or "").strip()
  if len(s) <= 4 or s.startswith("*") or s.startswith("•"):
    return s
  return f"•••{s[-4:]}"


def compute_snaptrade_signature(
    consumer_key: str,
    path: str,
    query_string: str,
    body: Any = None,
) -> str:
  """Compute Base64 HMAC-SHA256 Signature header per SnapTrade SDK specification."""
  content = None if (body is None or body == {}) else body
  sig_obj = {
      "content": content,
      "path": path,
      "query": query_string,
  }
  canonical = json.dumps(sig_obj, separators=(",", ":"), sort_keys=True)
  digest = hmac.new(
      consumer_key.encode("utf-8"),
      canonical.encode("utf-8"),
      hashlib.sha256,
  ).digest()
  return base64.b64encode(digest).decode("ascii")


class SnapTradeApiError(RuntimeError):
  def __init__(self, status: int, message: str, detail: Any = None) -> None:
    super().__init__(message)
    self.status = status
    self.detail = detail


class SnapTradeClient:
  """Stdlib-only HTTP client for SnapTrade API (Personal & Commercial API Keys)."""

  def __init__(
      self,
      client_id: str,
      consumer_key: str,
      *,
      auth_mode: str = "personal",
      base_url: str = DEFAULT_SNAPTRADE_BASE_URL,
      timeout: float = DEFAULT_TIMEOUT_SEC,
      max_retries: int = DEFAULT_MAX_RETRIES,
      retry_backoff_sec: float = DEFAULT_RETRY_BACKOFF_SEC,
  ) -> None:
    self.client_id = client_id.strip()
    self.consumer_key = consumer_key.strip()
    self.auth_mode = "commercial" if auth_mode == "commercial" else "personal"
    self.base_url = base_url.rstrip("/")
    self.timeout = float(timeout)
    self.max_retries = max(0, int(max_retries))
    self.retry_backoff_sec = max(0.0, float(retry_backoff_sec))

  def _auth_query(self, user_id: str = "", user_secret: str = "") -> dict[str, Any]:
    if self.auth_mode == "commercial" and user_id and user_secret:
      return {"userId": user_id, "userSecret": user_secret}
    return {}

  def _request(
      self,
      method: str,
      endpoint: str,
      *,
      query_params: dict[str, Any] | None = None,
      body: dict[str, Any] | None = None,
      retry_on_429: bool = True,
  ) -> Any:
    if not self.client_id or not self.consumer_key:
      raise SnapTradeApiError(400, "SnapTrade clientId and consumerKey are required.")

    base_path = urlsplit(self.base_url).path.rstrip("/")
    rel = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    sign_path = f"{base_path}{rel}"

    data_bytes: bytes | None = None
    if body is not None:
      data_bytes = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")

    attempts = (self.max_retries + 1) if retry_on_429 else 1
    max_429_attempts = max(attempts, 4) if retry_on_429 else 1
    last_err: SnapTradeApiError | None = None

    for attempt in range(max_429_attempts):
      # Re-sign on every attempt with a fresh timestamp so retries never expire HMAC signatures
      params: dict[str, str] = {
          "clientId": self.client_id,
          "timestamp": str(int(time.time())),
      }
      if query_params:
        for k, v in query_params.items():
          if v is not None and v != "":
            params[k] = str(v)

      query_string = urlencode(params)
      sig = compute_snaptrade_signature(self.consumer_key, sign_path, query_string, body)
      url = f"{self.base_url}{rel}?{query_string}"

      headers = {
          "Signature": sig,
          "Accept": "application/json",
          "User-Agent": "MyNetWorth/1.0 (local-dashboard)",
      }
      if data_bytes is not None:
        headers["Content-Type"] = "application/json"

      req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())
      try:
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
          raw = resp.read().decode("utf-8", errors="replace")
          return json.loads(raw) if raw.strip() else {}
      except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        if exc.code == 429 and attempt < max_429_attempts - 1:
          retry_after = _safe_float(exc.headers.get("Retry-After"), None)
          if retry_after is None:
            m_wait = re.search(r"available\s+in\s+(\d+(?:\.\d+)?)\s+sec", raw_err, re.IGNORECASE)
            if m_wait:
              retry_after = _safe_float(m_wait.group(1), None)
          if self.retry_backoff_sec < 0.2:
            sleep_s = self.retry_backoff_sec
          else:
            wait_s = (retry_after + 0.5) if (retry_after is not None and retry_after > 0.0) else (2.5 * (attempt + 1))
            sleep_s = min(max(wait_s, 1.5), 25.0)
          if sleep_s > 0.0:
            time.sleep(sleep_s)
          continue
        if exc.code in _RETRYABLE_HTTP_CODES and exc.code != 429 and attempt < attempts - 1:
          sleep_s = self.retry_backoff_sec * (2 ** attempt)
          if sleep_s > 0.0:
            time.sleep(sleep_s)
          continue
        detail: Any = raw_err
        msg = f"SnapTrade HTTP {exc.code}"
        try:
          parsed_err = json.loads(raw_err)
          detail = parsed_err
          if isinstance(parsed_err, dict):
            msg = str(parsed_err.get("detail") or parsed_err.get("message") or parsed_err.get("error") or msg)
        except Exception:
          if raw_err.strip():
            msg = f"{msg}: {raw_err.strip()[:220]}"
        raise SnapTradeApiError(exc.code, msg, detail=detail) from exc
      except (TimeoutError, socket.timeout) as exc:
        last_err = SnapTradeApiError(504, f"SnapTrade read timed out on {rel}: {exc}")
        if attempt < attempts - 1:
          sleep_s = self.retry_backoff_sec * (2 ** attempt)
          if sleep_s > 0.0:
            time.sleep(sleep_s)
          continue
        raise last_err from exc
      except (urllib.error.URLError, http.client.HTTPException, ConnectionError, OSError) as exc:
        reason = getattr(exc, "reason", None) or str(exc)
        is_to = isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower()
        code = 504 if is_to else 503
        last_err = SnapTradeApiError(
            code,
            f"SnapTrade {'timed out' if is_to else 'connection error'} on {rel}: {reason}",
        )
        if attempt < attempts - 1:
          sleep_s = self.retry_backoff_sec * (2 ** attempt)
          if sleep_s > 0.0:
            time.sleep(sleep_s)
          continue
        raise last_err from exc

    raise last_err or SnapTradeApiError(503, f"SnapTrade request failed on {rel}")

  def api_status(self) -> dict[str, Any]:
    return self._request("GET", "/")

  def register_user(self, user_id: str) -> dict[str, Any]:
    return self._request("POST", "/snapTrade/registerUser", body={"userId": user_id})

  def create_login_link(
      self,
      user_id: str = "",
      user_secret: str = "",
      *,
      broker: str | None = None,
      connection_type: str = "read",
      custom_redirect: str | None = None,
      immediate_redirect: bool = True,
  ) -> dict[str, Any]:
    body: dict[str, Any] = {
        "connectionType": connection_type,
        "immediateRedirect": bool(immediate_redirect),
    }
    if broker:
      body["broker"] = broker.strip().upper()
    if custom_redirect:
      body["customRedirect"] = custom_redirect
    return self._request(
        "POST",
        "/snapTrade/login",
        query_params=self._auth_query(user_id, user_secret),
        body=body,
    )

  def list_authorizations(self, user_id: str = "", user_secret: str = "") -> list[dict[str, Any]]:
    try:
      res = self._request("GET", "/authorizations", query_params=self._auth_query(user_id, user_secret))
      return res if isinstance(res, list) else []
    except SnapTradeApiError:
      return []

  def list_accounts(self, user_id: str = "", user_secret: str = "") -> list[dict[str, Any]]:
    """Active endpoint: GET /accounts/all (returns {results: [...]}); falls back to /accounts if 404."""
    qp = self._auth_query(user_id, user_secret)
    try:
      res = self._request("GET", "/accounts/all", query_params=qp)
    except SnapTradeApiError as exc:
      if exc.status == 404:
        res = self._request("GET", "/accounts", query_params=qp)
      else:
        raise
    if isinstance(res, dict) and isinstance(res.get("results"), list):
      return res["results"]
    return res if isinstance(res, list) else []

  def get_account_balances(self, account_id: str, user_id: str = "", user_secret: str = "") -> dict[str, Any]:
    """Active endpoint: GET /accounts/{accountId}/balances/v2."""
    qp = self._auth_query(user_id, user_secret)
    res = self._request("GET", f"/accounts/{account_id}/balances/v2", query_params=qp)
    return res if isinstance(res, dict) else {"cash": res if isinstance(res, list) else []}

  def get_account_positions(self, account_id: str, user_id: str = "", user_secret: str = "") -> list[dict[str, Any]]:
    """Active endpoint: GET /accounts/{accountId}/positions/all (returns {results: [...]})."""
    qp = self._auth_query(user_id, user_secret)
    res = self._request("GET", f"/accounts/{account_id}/positions/all", query_params=qp)
    if isinstance(res, dict) and isinstance(res.get("results"), list):
      return res["results"]
    if isinstance(res, dict) and isinstance(res.get("positions"), list):
      return res["positions"]
    return res if isinstance(res, list) else []

  def get_account_balance_history(self, account_id: str, user_id: str = "", user_secret: str = "") -> list[dict[str, Any]]:
    """Active experimental endpoint: GET /accounts/{accountId}/balanceHistory."""
    try:
      res = self._request(
          "GET",
          f"/accounts/{account_id}/balanceHistory",
          query_params=self._auth_query(user_id, user_secret),
      )
    except SnapTradeApiError:
      return []
    if isinstance(res, dict) and isinstance(res.get("history"), list):
      return res["history"]
    return res if isinstance(res, list) else []

  def get_account_transactions(
      self,
      account_id: str,
      user_id: str = "",
      user_secret: str = "",
      *,
      start_date: str | None = None,
      end_date: str | None = None,
      max_pages: int = 10,
  ) -> list[dict[str, Any]]:
    """Active endpoint: GET /accounts/{accountId}/transactions (paginated {data, pagination})."""
    out: list[dict[str, Any]] = []
    offset = 0
    limit = 1000
    base_qp = self._auth_query(user_id, user_secret)
    for _ in range(max_pages):
      qp: dict[str, Any] = dict(base_qp)
      qp["offset"] = offset
      qp["limit"] = limit
      if start_date:
        qp["startDate"] = start_date
      if end_date:
        qp["endDate"] = end_date
      res = self._request("GET", f"/accounts/{account_id}/transactions", query_params=qp)
      if isinstance(res, list):
        out.extend(res)
        break
      if isinstance(res, dict):
        page = res.get("data") or res.get("results") or []
        if isinstance(page, list):
          out.extend(page)
        pag = res.get("pagination") or {}
        total = int(pag.get("total") or len(out))
        if not page or len(out) >= total or len(page) < limit:
          break
        offset += len(page)
      else:
        break
    return out

  def get_account_orders(self, account_id: str, user_id: str = "", user_secret: str = "") -> list[dict[str, Any]]:
    """Active endpoint: GET /accounts/{accountId}/orders/all (returns {results: [...]})."""
    qp = self._auth_query(user_id, user_secret)
    res = self._request("GET", f"/accounts/{account_id}/orders/all", query_params=qp)
    if isinstance(res, dict) and isinstance(res.get("results"), list):
      return res["results"]
    return res if isinstance(res, list) else []


def _extract_instrument(obj: Any) -> tuple[str, str, str]:
  """Extract (symbol, description, kind) from v2 Instrument or legacy PositionSymbol."""
  if not obj:
    return ("", "", "")
  if isinstance(obj, str):
    return (obj.strip().upper(), obj.strip(), "")
  if not isinstance(obj, dict):
    return ("", "", "")

  kind = str(obj.get("kind") or "").lower()
  if kind == "cash":
    code = str(obj.get("code") or "USD").strip().upper()
    return (code, f"{code} Cash", "cash")

  # Legacy nested symbol.symbol dict
  inner = obj.get("symbol")
  if isinstance(inner, dict):
    ticker = str(inner.get("raw_symbol") or inner.get("symbol") or "").strip().upper()
    desc = str(inner.get("description") or obj.get("description") or ticker).strip()
    return (ticker, desc, kind)

  ticker = str(obj.get("raw_symbol") or inner or obj.get("code") or "").strip().upper()
  desc = str(obj.get("description") or ticker).strip()
  return (ticker, desc, kind)


def normalize_institution_name(raw_name: str, fallback: str = "Connected Account") -> str:
  """Normalize institution labels across SnapTrade, Empower, and CSV imports."""
  s = (raw_name or "").strip()
  if not s:
    return fallback
  low = s.lower()
  if "fidelity" in low:
    return "Fidelity"
  if "schwab" in low:
    return "Charles Schwab"
  if "bank of america" in low or low in ("boa", "bofa"):
    return "Bank of America"
  if "citi" in low:
    return "Citi"
  if "vanguard" in low:
    return "Vanguard"
  if "chase" in low or "jpmorgan" in low or "jp morgan" in low:
    return "Chase"
  if "american express" in low or low == "amex":
    return "American Express"
  if "discover" in low:
    return "Discover"
  if "wells fargo" in low:
    return "Wells Fargo"
  if "capital one" in low:
    return "Capital One"
  if "interactive brokers" in low or low == "ibkr":
    return "Interactive Brokers"
  if "etrade" in low or "e*trade" in low:
    return "E*TRADE"
  return s


def _is_core_sweep_symbol_or_desc(symbol: str, description: str = "") -> bool:
  sym = (symbol or "").upper().strip()
  desc = (description or "").upper()
  if sym in MONEY_MARKET_SYMBOLS or sym.startswith("FDIC"):
    return True
  return any(k in desc for k in (
      "PURCHASE INTO CORE ACCOUNT",
      "REDEMPTION FROM CORE ACCOUNT",
      "FDIC INSURED DEPOSIT",
      "BANK DEPOSIT SWEEP",
      "FIDELITY GOVERNMENT MONEY MARKET",
      "FIDELITY GOVERNMENT CASH RESERVES",
  ))


_BANK_TRANSFER_OR_CARD_PAY_RE = re.compile(
    r"(?:"
    r"ONLINE\s+TRANSFER|TRANSFER\s+(?:TO|FROM)\s+|TRANSFERRED\s+(?:TO|FROM)\s+(?:VS\s+|TRANSFER\b)"
    r"|INTERNAL\s+TRANSFER|INTEREST\s+XFR|INTEREST\s+CREDIT\s+TRANSFER"
    r"|AUTOPAY|PAYMENT\s+THANK\s+YOU|ONLINE\s+PAYMENT|MOBILE\s+PAYMENT|CARD\s+PAYMENT"
    r"|CREDIT\s+CARD\s+PAY|DISCOVER\s+E-?P|CHASE\s+CREDIT|AMEX\s+EPAY"
    r"|CITI\s+CARD.*PAY|BANK\s+OF\s+AMERICA.*CARD|JOURNAL\s+FR"
    r"|MONEY\s+MARKET\s+TRANSFER|AUTOMATIC\s+PAYMENT|ELECTRONIC\s+PAYMENT.*CARD"
    r")",
    re.IGNORECASE,
)

_JOURNAL_FRM_ACCT_RE = re.compile(r"JOURNAL\s+FR(?:M|OM)\s+\.{0,4}(\d{3,6})\b", re.IGNORECASE)


def _is_bank_transfer_or_card_payment(description: str) -> bool:
  return bool(_BANK_TRANSFER_OR_CARD_PAY_RE.search(description or ""))


def _map_snaptrade_activity_type(raw_type: str, symbol: str, amount: float, description: str = "") -> tuple[str, bool]:
  t = (raw_type or "").upper().strip()
  sym = (symbol or "").upper().strip()
  desc = (description or "").strip()
  desc_up = desc.upper()
  is_mm = _is_core_sweep_symbol_or_desc(sym, desc)

  if t in ("BUY", "PURCHASE", "BUY_TO_OPEN"):
    return ("sweep_buy" if is_mm else "trade_buy", is_mm)
  if t in ("SELL", "SALE", "SELL_TO_CLOSE", "REDEMPTION", "MATURITY"):
    return ("sweep_sell" if is_mm else "trade_sell", is_mm)
  if t in ("SHORT", "SELL_SHORT", "SELL_TO_OPEN"):
    return ("trade_short", False)
  if t in ("COVER", "BUY_TO_COVER", "BUY_TO_CLOSE"):
    return ("trade_cover", False)
  if t in ("DIVIDEND", "DIV", "QUALIFIED_DIVIDEND", "SUBSTITUTE_DIVIDEND"):
    return ("dividend", False)
  if t == "DIVIDEND_AND_INTEREST":
    if "INTEREST" in desc_up or not sym:
      return ("interest", False)
    return ("dividend", False)
  if t in ("REI", "REINVESTMENT", "DRIP"):
    return ("sweep_buy" if is_mm else "reinvestment", is_mm)
  if t in ("INTEREST", "INT"):
    return ("interest", False)
  if t == "CREDIT_TRANSACTION":
    if _is_bank_transfer_or_card_payment(desc):
      return ("transfer_in" if amount >= 0 else "transfer_out", False)
    if amount > 0:
      return ("refund", False)
    return ("spending", False)
  if t in ("CONTRIBUTION", "DEPOSIT", "ACH_IN", "WIRE_IN", "GOV_GRANT"):
    if _is_bank_transfer_or_card_payment(desc):
      return ("transfer_in", False)
    return ("contribution", False)
  if t in ("WITHDRAWAL", "DISTRIBUTION", "ACH_OUT", "WIRE_OUT"):
    if _is_bank_transfer_or_card_payment(desc):
      return ("transfer_out", False)
    return ("withdrawal", False)
  if t in ("FEE", "COMMISSION", "ADVISORY_FEE", "MARGIN_INTEREST"):
    return ("fee", False)
  if t in ("TAX", "WITHHOLDING", "FOREIGN_TAX"):
    return ("tax", False)
  if "TRANSFER_IN" in t or (t == "TRANSFER" and amount >= 0):
    # Employer 401(k) payroll contributions reported by Fidelity NetBenefits as
    # `TRANSFER: contribution - <FUND>` (exclude Citi CD `ONLINE TRANSFER CONTRIBUTION`).
    if (
        amount > 0
        and re.search(r"\bCONTRIBUTION\b", desc_up)
        and not _is_bank_transfer_or_card_payment(desc)
    ):
      return ("contribution", False)
    return ("transfer_in", False)
  if "TRANSFER_OUT" in t or (t == "TRANSFER" and amount < 0):
    return ("transfer_out", False)
  if t in ("SPLIT", "MERGER", "SPINOFF", "STOCK_DIVIDEND", "CORPORATE_ACTION"):
    return ("corporate_action", False)
  if t in ("REBATE", "CAP_GAIN", "CAPITAL_GAIN", "CAPITAL_GAINS_LONG", "CAPITAL_GAINS_SHORT"):
    return ("cap_gain", False)
  if t in ("OTHER", "ADJUSTMENTS", "ADJUSTMENT"):
    if "INTEREST XFR" in desc_up or _is_bank_transfer_or_card_payment(desc):
      return ("transfer_out" if amount < 0 else "transfer_in", False)
    if "INTEREST PAYMENT" in desc_up or "BANK INT" in desc_up:
      return ("interest", False)
    if t.startswith("ADJUST") and amount > 0:
      return ("refund", False)
  return ("other", is_mm)


def _is_par_quoted_fixed_income(qty: float, price: float, amount: float) -> bool:
  """Return True when a fixed-income/CD trade quotes price as % of par (e.g. 100.00 = $1.00/face)."""
  aq = abs(qty)
  aa = abs(amount)
  if aq < 1e-6 or price <= 0.0 or aa < 1e-6:
    return False
  ratio = (aq * price) / aa
  return 50.0 <= ratio <= 150.0


def _sanitize_account_balance_history(
    bh_points: list[dict[str, Any]],
    acct_txs: list[dict[str, Any]],
    acct_positions: list[dict[str, Any]],
    *,
    final_anchor_date: str = "",
) -> int:
  """Undo SnapTrade /balanceHistory's 100x par-quoted bond/CD inflation in-place.

  SnapTrade's experimental /balanceHistory values brokered CDs & bonds using raw
  transaction prices quoted as % of par (e.g. 100.00 instead of 1.00 per $1 face),
  and linearly interpolates down to /positions/all's per-$1 price (e.g. 0.9734)
  for held CDs — inflating historical balances by ~99x the CD face value.
  Returns the count of balanceHistory points corrected.
  """
  if not bh_points or not acct_txs:
    return 0

  # Identify all symbols in this account with par-quoted (% of 100) trades
  par_syms: set[str] = set()
  for t in acct_txs:
    sym = str(t.get("symbol") or "").strip().upper()
    if not sym:
      continue
    raw_px = float(t.get("_rawPrice") or t.get("price") or 0.0)
    if bool(t.get("parQuoted")) or _is_par_quoted_fixed_income(
        float(t.get("quantity") or 0.0), raw_px, float(t.get("amount") or 0.0)
    ):
      par_syms.add(sym)
  if not par_syms:
    return 0

  bh_sorted = sorted(bh_points, key=lambda p: p.get("date") or "")
  last_bh_date = max(bh_sorted[-1].get("date") or "", final_anchor_date or "")
  pos_by_sym = {str(p.get("symbol") or "").strip().upper(): p for p in acct_positions}

  # sym -> (qty_changes, anchors, sorted_adates, has_terminal_ramp, mode, net_open_qty)
  # mode:
  #   "standard": normal par-quoted positive excess (+running_qty * (P_snap - P_true))
  #   "pos_par100": /positions reports 100-par units (e.g. qty=5,000 @ $99.94) while
  #     /transactions reports $1 face units (qty=500,000 @ raw $100 -> $1). SnapTrade's
  #     backwards walk subtracts 500,000 from 5,000 = -495,000 phantom short (-$49.5M)!
  #     Exact excess on date d = -(net_open_qty - running_qty(d)) * (P_snap(d) - P_true(d)).
  #   "unsettled_sell_short": CD sold intraday (gone from /positions) before SELL settles
  #     into /transactions, causing SnapTrade's backwards walk from 0 to carry -net_open_qty
  #     at par ($100) on all pre-buy dates.
  sym_events: dict[str, tuple[dict[str, float], dict[str, tuple[float, float]], list[str], bool, str, float]] = {}
  for sym in par_syms:
    sym_txs = sorted(
        [
            t for t in acct_txs
            if not t.get("isSweep")
            and str(t.get("symbol") or "").strip().upper() == sym
            and (
                t.get("category") in ("trade_buy", "trade_sell")
                or abs(float(t.get("quantity") or 0.0)) > 1e-6
            )
        ],
        key=lambda t: t.get("date") or "",
    )
    qty_changes: dict[str, float] = {}
    anchors: dict[str, tuple[float, float]] = {}
    for t in sym_txs:
      d = str(t.get("date") or "")
      if not d:
        continue
      raw_q = float(t.get("quantity") or 0.0)
      q = abs(raw_q)
      if q <= 1e-8:
        continue
      cat = t.get("category")
      if cat == "trade_buy":
        signed_q = q
      elif cat == "trade_sell":
        signed_q = -q
      else:
        # Handle CD maturity/redemption or transfer events carrying signed quantity
        signed_q = raw_q if raw_q != 0.0 else (-q if float(t.get("amount") or 0.0) > 0.0 else q)
      qty_changes[d] = qty_changes.get(d, 0.0) + signed_q
      raw_px = float(t.get("_rawPrice") or t.get("price") or 0.0)
      amt = abs(float(t.get("amount") or 0.0))
      if raw_px > 0.0 and q > 0.0 and amt > 0.0:
        if _is_par_quoted_fixed_income(q, raw_px, amt):
          anchors[d] = (raw_px, raw_px / 100.0)
        elif bool(t.get("parQuoted")) and raw_px < 10.0:
          # Already-normalized parQuoted tx in stored vault.json (e.g. 1.00 -> SnapTrade used 100.00)
          anchors[d] = (raw_px * 100.0, raw_px)
        else:
          anchors[d] = (raw_px, raw_px)

    net_open_qty = sum(qty_changes.values())
    has_terminal_ramp = False
    mode = "standard"
    pos_obj = pos_by_sym.get(sym)
    pos_qty = float(pos_obj.get("quantity") or 0.0) if pos_obj else 0.0
    pos_px = float(pos_obj.get("lastPrice") or 0.0) if pos_obj else 0.0
    pos_val = float(pos_obj.get("currentValue") or 0.0) if pos_obj else 0.0
    is_pos_par100 = (
        pos_obj is not None
        and pos_qty > 1e-6
        and pos_px > 10.0
        and abs(pos_val - pos_qty * pos_px) <= max(5.0, abs(pos_val) * 0.05)
    )

    if is_pos_par100:
      mode = "pos_par100"
      if last_bh_date:
        anchors[last_bh_date] = (pos_px, pos_px / 100.0)
    elif last_bh_date and (sym in pos_by_sym or net_open_qty > 1e-6):
      # Check if an intraday CD sell (sym absent from /positions, net_open_qty > 0) caused
      # SnapTrade's backwards walk from 0 to carry a massive negative phantom short prior to buy.
      first_tx_d = min(qty_changes.keys()) if qty_changes else ""
      if sym not in pos_by_sym and net_open_qty > 1e-6 and first_tx_d and anchors:
        first_snap_px = anchors[sorted(anchors.keys())[0]][0]
        expected_short = net_open_qty * first_snap_px
        pre_raw_vals = [
            float(pt.get("balance") or 0.0)
            for pt in bh_sorted
            if str(pt.get("date") or "") < first_tx_d
            and pt.get("source") == "snaptrade_api"
            and pt.get("cash") is None
            and not pt.get("eodSnapshot")
            and not pt.get("parAdjusted")
        ]
        if expected_short > 50_000.0 and pre_raw_vals and any(v < -expected_short * 0.5 for v in pre_raw_vals):
          mode = "unsettled_sell_short"
      if mode == "standard":
        # Even if a par-quoted CD was sold/matured intraday before its SELL settles into
        # /transactions (sym no longer in pos_by_sym), SnapTrade's /balanceHistory still
        # linearly ramps from par (100.00) down to per-$1 (~1.00) at last_bh_date!
        cur_px = pos_px if sym in pos_by_sym else 1.0
        if cur_px <= 0.0:
          cur_px = 1.0
        anchors[last_bh_date] = (cur_px, cur_px)
        has_terminal_ramp = True

    if anchors:
      sym_events[sym] = (qty_changes, anchors, sorted(anchors.keys()), has_terminal_ramp, mode, net_open_qty)

  if not sym_events:
    return 0

  # When running offline repair (no explicit unclamped final_anchor_date) on an open CD whose
  # SnapTrade UTC+1 date was pruned after 4 PM PST / 7 PM EST, self-calibrate the terminal ramp
  # endpoint between last_bh_date and last_bh_date + 1 day using the observed raw ramp point.
  if not final_anchor_date and last_bh_date and any(ev[3] for ev in sym_events.values()):
    try:
      next_day_iso = (dt.date.fromisoformat(last_bh_date) + dt.timedelta(days=1)).isoformat()
    except ValueError:
      next_day_iso = ""
    raw_open_pts = [
        pt for pt in bh_sorted
        if pt.get("source") == "snaptrade_api"
        and pt.get("cash") is None
        and not pt.get("eodSnapshot")
        and not pt.get("parAdjusted")
        and str(pt.get("date") or "") < last_bh_date
    ]
    ref_pts = [
        float(pt["balance"]) for pt in bh_sorted
        if str(pt.get("date") or "") >= last_bh_date and pt.get("balance") is not None
    ]
    if next_day_iso and raw_open_pts and ref_pts:
      probe_pt = raw_open_pts[-1]
      probe_d = str(probe_pt.get("date") or "")
      probe_raw = float(probe_pt.get("balance") or 0.0)
      ref_bal = ref_pts[-1]

      def _cand_excess(term_d: str) -> float:
        tot_ex = 0.0
        for sym, (qchg, anchors, _, has_term, mode, _net_q) in sym_events.items():
          if mode != "standard":
            continue
          rq = sum(v for dt_k, v in qchg.items() if dt_k <= probe_d)
          if rq <= 1e-6:
            continue
          cand_a = dict(anchors)
          if has_term and last_bh_date in cand_a and term_d != last_bh_date:
            cand_a[term_d] = cand_a.pop(last_bh_date)
          cdates = sorted(cand_a.keys())
          if probe_d <= cdates[0]:
            b, tr = cand_a[cdates[0]]
            ex_px = b - tr
          elif probe_d >= cdates[-1]:
            b, tr = cand_a[cdates[-1]]
            ex_px = b - tr
          else:
            ex_px = 0.0
            for i in range(len(cdates) - 1):
              d0, d1 = cdates[i], cdates[i + 1]
              if d0 <= probe_d <= d1:
                b0, t0 = cand_a[d0]
                b1, t1 = cand_a[d1]
                sp = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
                frac = ((dt.date.fromisoformat(probe_d) - dt.date.fromisoformat(d0)).days / sp) if sp > 0 else 1.0
                ex_px = (b0 + (b1 - b0) * frac) - (t0 + (t1 - t0) * frac)
                break
          tot_ex += rq * ex_px
        return tot_ex

      ex_same = _cand_excess(last_bh_date)
      ex_next = _cand_excess(next_day_iso)
      if ex_next > ex_same + 1000.0 and probe_raw > ex_next * 0.8:
        err_same = abs((probe_raw - ex_same) - ref_bal)
        err_next = abs((probe_raw - ex_next) - ref_bal)
        margin = max(500.0, (ex_next - ex_same) * 0.25)
        if err_next + margin < err_same and (probe_raw - ex_next) > 0.0:
          for sym, (qchg, anchors, _, has_term, mode, net_q) in list(sym_events.items()):
            if has_term and last_bh_date in anchors:
              anchors[next_day_iso] = anchors.pop(last_bh_date)
              sym_events[sym] = (qchg, anchors, sorted(anchors.keys()), True, mode, net_q)

  def _interp_snap_true_px(d_iso: str, anchors: dict[str, tuple[float, float]], adates: list[str]) -> tuple[float, float]:
    if d_iso <= adates[0]:
      return anchors[adates[0]]
    if d_iso >= adates[-1]:
      return anchors[adates[-1]]
    for i in range(len(adates) - 1):
      d0, d1 = adates[i], adates[i + 1]
      if d0 <= d_iso <= d1:
        b0, t0 = anchors[d0]
        b1, t1 = anchors[d1]
        span = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
        if span <= 0:
          return (b1, t1)
        frac = (dt.date.fromisoformat(d_iso) - dt.date.fromisoformat(d0)).days / span
        return (b0 + (b1 - b0) * frac, t0 + (t1 - t0) * frac)
    return (0.0, 0.0)

  running_qty = {sym: 0.0 for sym in sym_events}
  cdates_by_sym = {sym: sorted(ev[0].keys()) for sym, ev in sym_events.items()}
  ptrs = {sym: 0 for sym in sym_events}

  adjusted = 0
  for pt in bh_sorted:
    d = str(pt.get("date") or "")
    if not d:
      continue
    excess = 0.0
    flat_excess = 0.0
    for sym, (qchg, anchors, adates, has_term, mode, net_q) in sym_events.items():
      cdates = cdates_by_sym[sym]
      while ptrs[sym] < len(cdates) and cdates[ptrs[sym]] <= d:
        running_qty[sym] += qchg[cdates[ptrs[sym]]]
        ptrs[sym] += 1
      snap_px, true_px = _interp_snap_true_px(d, anchors, adates)
      ex_px = snap_px - true_px
      if mode == "pos_par100":
        tx_qty_after = net_q - running_qty[sym]
        if abs(tx_qty_after) > 1e-6 and abs(ex_px) > 1e-6:
          excess += -tx_qty_after * ex_px
      elif mode == "unsettled_sell_short":
        tx_qty_after = net_q - running_qty[sym]
        if tx_qty_after > 1e-6 and snap_px > 1e-6:
          excess += -tx_qty_after * snap_px
      else:
        if running_qty[sym] > 1e-6:
          if abs(ex_px) > 1e-6:
            excess += running_qty[sym] * ex_px
          if has_term and adates:
            b0, t0 = anchors[adates[0]]
            if b0 - t0 > 1e-6:
              flat_excess += running_qty[sym] * (b0 - t0)

    if pt.get("source") != "snaptrade_api" or pt.get("cash") is not None or pt.get("eodSnapshot"):
      continue
    if pt.get("splitAdjusted") and int(pt.get("splitRepairVersion") or 0) >= 4:
      continue

    cur_bal = float(pt.get("balance") or 0.0)
    # 1. Self-heal points previously over-subtracted by flat excess when an intraday CD sell
    #    removed the symbol from pos_by_sym before SELL settled into /transactions.
    if pt.get("parAdjusted") and pt.get("parExcessApplied") is None and flat_excess > excess + 100.0:
      recovered = round(cur_bal + flat_excess - excess, 2)
      if recovered > 0.0 and (cur_bal < 0.0 or cur_bal < recovered * 0.65):
        pt["balance"] = recovered
        pt["parExcessApplied"] = round(excess, 2)
        adjusted += 1
        continue

    # 2. Normal de-inflation / phantom-short removal on raw /balanceHistory points (never double-adjust!)
    if not pt.get("parAdjusted"):
      if excess > 1.0 and cur_bal > excess * 0.8:
        pt["balance"] = round(cur_bal - excess, 2)
        pt["parAdjusted"] = True
        pt["parExcessApplied"] = round(excess, 2)
        adjusted += 1
      elif excess < -1.0 and cur_bal < excess * 0.5:
        cand_bal = round(cur_bal - excess, 2)
        if cand_bal > 0.0 or abs(cand_bal) < abs(cur_bal) * 0.35:
          pt["balance"] = cand_bal
          pt["parAdjusted"] = True
          pt["parExcessApplied"] = round(excess, 2)
          adjusted += 1

  return adjusted


def _sanitize_cd_interest_xfr_balance_history(
    bh_points: list[dict[str, Any]],
    acct_txs: list[dict[str, Any]],
) -> tuple[int, int]:
  """Repair bank CD accounts where SnapTrade reports interest transfer-outs with a positive sign.

  Citi bank CDs emit same-day pairs:
    - `INTEREST PAYMENT` (+$X)
    - `INTEREST XFR TO OTHER ACCOUNT` (+$X — positive sign instead of -$X!)
  Because SnapTrade's backwards /balanceHistory walk treats both as inflows (+$2X),
  it understates historical CD balances by $2X per month (e.g. -$16,336 on a $250k CD).

  We fix the outflow transaction sign/category (`transfer_out`, `-abs(X)`, `signCorrected=True`)
  and add back `+2 * abs(X)` on positive historical `/balanceHistory` points strictly prior to
  each matched pair date. Returns `(bh_points_fixed, txs_fixed)`.
  """
  if not acct_txs:
    return (0, 0)

  txs_by_date: dict[str, list[dict[str, Any]]] = {}
  for t in acct_txs:
    d = str(t.get("date") or "")
    if d:
      txs_by_date.setdefault(d, []).append(t)

  matched_pairs: list[tuple[str, float]] = []
  txs_fixed = 0
  for d, dtxs in sorted(txs_by_date.items()):
    int_amts: list[float] = []
    xfr_txs: list[dict[str, Any]] = []
    for t in dtxs:
      txt = f"{t.get('action') or ''} {t.get('description') or ''}".upper()
      amt = float(t.get("amount") or 0.0)
      if "INTEREST XFR" in txt and ("OTHER ACCOUNT" in txt or "TO " in txt):
        if amt > 0.005 or t.get("signCorrected"):
          xfr_txs.append(t)
      elif ("INTEREST PAYMENT" in txt or t.get("category") == "interest") and amt > 0.005:
        int_amts.append(round(amt, 2))
    if not int_amts or not xfr_txs:
      continue
    remaining = list(int_amts)
    for xf in xfr_txs:
      a_abs = round(abs(float(xf.get("amount") or 0.0)), 2)
      match_idx = next((i for i, v in enumerate(remaining) if abs(v - a_abs) <= 0.02), None)
      if match_idx is None:
        continue
      remaining.pop(match_idx)
      matched_pairs.append((d, a_abs))
      if float(xf.get("amount") or 0.0) > 0.0 or xf.get("category") != "transfer_out" or not xf.get("signCorrected"):
        xf["amount"] = -a_abs
        xf["category"] = "transfer_out"
        xf["signCorrected"] = True
        txs_fixed += 1

  if not matched_pairs or not bh_points:
    return (0, txs_fixed)

  bh_fixed = 0
  for pt in bh_points:
    if (
        pt.get("source") != "snaptrade_api"
        or pt.get("cash") is not None
        or pt.get("eodSnapshot")
        or pt.get("cdIntXfrAdjusted")
    ):
      continue
    cur_bal = float(pt.get("balance") or 0.0)
    if cur_bal <= 0.0:
      continue
    d = str(pt.get("date") or "")
    if not d:
      continue
    add_back = sum(2.0 * amt for p_date, amt in matched_pairs if d < p_date)
    if add_back > 0.005:
      pt["balance"] = round(cur_bal + add_back, 2)
      pt["cdIntXfrAdjusted"] = True
      bh_fixed += 1

  return (bh_fixed, txs_fixed)


_SPLIT_STOP_WORDS = {
    "SPLIT", "REVERSE", "FORWARD", "SHARES", "TRUST", "FUND", "CORP", "INC",
    "DAILY", "ETF", "EFF", "LONG", "SHORT", "ULTRA", "PROSHARES",
}


def _build_global_price_map(
    transactions: list[dict[str, Any]],
    positions: list[dict[str, Any]],
) -> dict[str, list[tuple[str, float]]]:
  """Build sorted observed (date, price) series per symbol from all vault txs & positions."""
  obs: dict[str, dict[str, float]] = {}
  for t in transactions:
    if t.get("isSweep") or t.get("category") not in ("trade_buy", "trade_sell", "trade_short", "trade_cover"):
      continue
    sym = str(t.get("symbol") or "").strip().upper()
    if not sym:
      continue
    qty = abs(float(t.get("quantity") or 0.0))
    px = float(t.get("price") or 0.0)
    amt = abs(float(t.get("amount") or 0.0))
    if qty > 1e-8 and px > 0.0 and amt > 0.0 and _is_par_quoted_fixed_income(qty, px, amt):
      px = px / 100.0
    if px <= 0.0 and qty > 1e-8 and amt > 0.0:
      px = amt / qty
    d = str(t.get("date") or "")
    if d and px > 0.0:
      obs.setdefault(sym, {})[d] = px

  for p in positions:
    sym = str(p.get("symbol") or "").strip().upper()
    px = float(p.get("lastPrice") or 0.0)
    d = str(p.get("asOf") or "")
    if sym and d and px > 0.0:
      if (
          px > 10.0
          and is_cd_position(sym, str(p.get("description") or ""), str(p.get("holdingType") or ""))
          and obs.get(sym)
          and any(0.0 < v < 10.0 for v in obs[sym].values())
      ):
        px = px / 100.0
      obs.setdefault(sym, {})[d] = px

  return {sym: sorted(dmap.items()) for sym, dmap in obs.items()}


def _interp_split_adjusted_price(
    sym: str,
    d_iso: str,
    price_map: dict[str, list[tuple[str, float]]],
    split_ratios: dict[str, list[tuple[str, float]]],
) -> float | None:
  """Interpolate a symbol's price on d_iso, normalizing observations across stock split boundaries."""
  arr = price_map.get(sym)
  if not arr:
    return None
  splits = split_ratios.get(sym, [])

  def _adj(px: float, d_obs: str) -> float:
    val = px
    for s_date, ratio in splits:
      if ratio <= 0.0:
        continue
      if d_obs >= s_date and d_iso < s_date:
        val *= ratio
      elif d_obs < s_date and d_iso >= s_date:
        val /= ratio
    return val

  if d_iso <= arr[0][0]:
    return _adj(arr[0][1], arr[0][0])
  if d_iso >= arr[-1][0]:
    return _adj(arr[-1][1], arr[-1][0])

  lo, hi = 0, len(arr) - 1
  while lo <= hi:
    mid = (lo + hi) // 2
    if arr[mid][0] == d_iso:
      return _adj(arr[mid][1], arr[mid][0])
    if arr[mid][0] < d_iso:
      lo = mid + 1
    else:
      hi = mid - 1
  d0, p0 = arr[hi]
  d1, p1 = arr[lo]
  ap0 = _adj(p0, d0)
  ap1 = _adj(p1, d1)
  span = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
  if span <= 0:
    return ap1
  frac = (dt.date.fromisoformat(d_iso) - dt.date.fromisoformat(d0)).days / span
  return ap0 + (ap1 - ap0) * frac


def _is_non_security_cash_sym(sym: str) -> bool:
  s = (sym or "").strip().upper()
  return (
      not s
      or s in ("CASH", "SPAXX", "FDRXX", "FCASH", "FDLXX", "FZFXX", "SWVXX", "SCHFDX0")
      or s.startswith("FDIC")
  )


def _repair_split_corrupted_balance_history(
    acct_obj: dict[str, Any] | None,
    acct_bh_points: list[dict[str, Any]],
    acct_txs: list[dict[str, Any]],
    acct_positions: list[dict[str, Any]],
    global_price_map: dict[str, list[tuple[str, float]]],
    acct_orders: list[dict[str, Any]] | None = None,
) -> int:
  """Repair SnapTrade /balanceHistory corrupted by reverse/forward split CUSIP changes.

  When a brokerage records a reverse split as two corporate actions on different
  identifiers (e.g. +10,000 XYZ and -100,000 old CUSIP 53656TEST), SnapTrade's
  backwards /balanceHistory walk misses the old-CUSIP removal and carries a huge
  phantom short position (-100,000 XYZ) on every date prior to the split,
  turning positive accounts deeply negative (e.g. -$1M+).

  We detect paired CUSIP split events, verify that an unlinked phantom short
  actually occurs, undo any unsettled intraday executed orders not yet in
  /transactions, and reconstruct daily balances strictly prior to the split
  date via a split-aware backwards walk from settled cash & positions.
  """
  if not acct_obj or not acct_bh_points or not acct_txs:
    return 0

  tx_by_date: dict[str, list[dict[str, Any]]] = {}
  max_trade_tx_date = ""
  max_tx_by_sym: dict[str, str] = {}
  for t in acct_txs:
    d = str(t.get("date") or "")
    if d:
      tx_by_date.setdefault(d, []).append(t)
      if not t.get("isSweep") and t.get("category") in (
          "trade_buy", "trade_sell", "trade_short", "trade_cover", "reinvestment"
      ):
        if d > max_trade_tx_date:
          max_trade_tx_date = d
        tsym = str(t.get("symbol") or "").strip().upper()
        if tsym and d > max_tx_by_sym.get(tsym, ""):
          max_tx_by_sym[tsym] = d

  def _desc_tokens(t: dict[str, Any]) -> set[str]:
    txt = f"{t.get('action') or ''} {t.get('description') or ''}".upper()
    return {w for w in re.findall(r"[A-Z0-9]{4,}", txt) if w not in _SPLIT_STOP_WORDS}

  split_cusip_to_sym: dict[tuple[str, str], str] = {}
  split_ratios: dict[str, list[tuple[str, float]]] = {}
  affected_syms: set[str] = set()
  max_split_date = ""

  for d, dtxs in tx_by_date.items():
    pos_ca = [
        t for t in dtxs
        if t.get("category") == "corporate_action" and float(t.get("quantity") or 0.0) > 1e-6
    ]
    neg_ca = [
        t for t in dtxs
        if t.get("category") == "corporate_action" and float(t.get("quantity") or 0.0) < -1e-6
    ]
    if not pos_ca or not neg_ca:
      continue
    for pt in pos_ca:
      psym = str(pt.get("symbol") or "").strip().upper()
      if _is_non_security_cash_sym(psym):
        continue
      ptoks = _desc_tokens(pt)
      best_nt = None
      for nt in neg_ca:
        nsym = str(nt.get("symbol") or "").strip().upper()
        if not nsym or nsym == psym:
          continue
        if len(pos_ca) == 1 and len(neg_ca) == 1:
          best_nt = nt
          break
        if ptoks & _desc_tokens(nt):
          best_nt = nt
          break
      if best_nt is not None:
        nsym = str(best_nt.get("symbol") or "").strip().upper()
        ratio = abs(float(pt.get("quantity") or 0.0)) / abs(float(best_nt.get("quantity") or 1.0))
        split_cusip_to_sym[(d, nsym)] = psym
        split_ratios.setdefault(psym, []).append((d, ratio))
        affected_syms.add(psym)
        if d > max_split_date:
          max_split_date = d

  if not split_cusip_to_sym or not max_split_date:
    return 0

  # Partition live positions strictly into cash vs non-cash securities so
  # cur_cash_init + sum(cur_shares_init * price) == currentValue ALWAYS.
  # Never double-count brokered CDs (e.g. 69355NPP4) that sit in acct_obj["cashValue"]
  # via assetClass=="Cash & Core" while having isCoreCash=False!
  # Also scale 100x par-unit CD positions (qty=5,000 @ $99.94 vs tx qty=500,000 @ $1.00)
  # to match /transactions' $1-face share units so Candidate 1 never creates phantom shorts!
  par_tx_syms: set[str] = set()
  for t in acct_txs:
    tsym = str(t.get("symbol") or "").strip().upper()
    if not tsym:
      continue
    if bool(t.get("parQuoted")) or _is_par_quoted_fixed_income(
        float(t.get("quantity") or 0.0), float(t.get("_rawPrice") or t.get("price") or 0.0), float(t.get("amount") or 0.0)
    ):
      par_tx_syms.add(tsym)

  non_cash_pos_val = 0.0
  cur_shares_init: dict[str, float] = {}
  for p in acct_positions:
    sym = str(p.get("symbol") or "").strip().upper()
    if _is_non_security_cash_sym(sym) or p.get("isCoreCash"):
      continue
    p_val = float(p.get("currentValue") or 0.0)
    p_qty = float(p.get("quantity") or 0.0)
    p_px = float(p.get("lastPrice") or 0.0)
    non_cash_pos_val += p_val
    if (
        sym in par_tx_syms
        and p_qty > 1e-6
        and p_px > 10.0
        and abs(p_val - p_qty * p_px) <= max(5.0, abs(p_val) * 0.05)
    ):
      p_qty = p_qty * 100.0
    cur_shares_init[sym] = cur_shares_init.get(sym, 0.0) + p_qty
  if acct_positions and acct_obj.get("currentValue") is not None:
    cur_cash_init = round(float(acct_obj.get("currentValue") or 0.0) - non_cash_pos_val, 2)
  else:
    cur_cash_init = float(acct_obj.get("cashValue") or 0.0)

  for o in acct_orders or []:
    if not isinstance(o, dict):
      continue
    if str(o.get("status") or "").upper() not in ("EXECUTED", "FILLED", "PARTIALLY_FILLED"):
      continue
    od = _order_trade_date(o.get("timeUpdated") or o.get("timePlaced"))
    osym = str(o.get("symbol") or "").strip().upper()
    if not od or not osym or _is_non_security_cash_sym(osym):
      continue
    if max_trade_tx_date and od < max_trade_tx_date:
      continue
    if od <= max_tx_by_sym.get(osym, ""):
      continue
    oq = abs(float(o.get("filledQuantity") or o.get("totalQuantity") or 0.0))
    opx = float(o.get("executionPrice") or 0.0)
    oact = str(o.get("action") or "").upper()
    if oq <= 1e-8 or opx <= 0.0:
      continue
    if oact in ("BUY", "BUY_TO_OPEN", "BUY_TO_COVER"):
      cur_shares_init[osym] = cur_shares_init.get(osym, 0.0) - oq
      cur_cash_init += oq * opx
    elif oact in ("SELL", "SELL_TO_CLOSE", "SELL_SHORT"):
      cur_shares_init[osym] = cur_shares_init.get(osym, 0.0) + oq
      cur_cash_init -= oq * opx

  # Build linked EOD forward share ledger (end-of-day net deltas per date so same-day
  # buy/sell ordering never creates false negatives). Completely immune to today's
  # unsettled intraday trades and /positions vs /transactions CD par-unit differences!
  fwd_shares: dict[str, float] = {}
  min_eod_shares: dict[str, float] = {}
  shorted_syms: set[str] = set()
  for d in sorted(tx_by_date.keys()):
    for t in tx_by_date[d]:
      if t.get("isSweep"):
        continue
      sym = str(t.get("symbol") or "").strip().upper()
      if _is_non_security_cash_sym(sym):
        continue
      cat = t.get("category")
      q = float(t.get("quantity") or 0.0)
      if cat in ("trade_buy", "reinvestment", "trade_cover"):
        fwd_shares[sym] = fwd_shares.get(sym, 0.0) + abs(q)
      elif cat in ("trade_sell", "trade_short"):
        if cat == "trade_short":
          shorted_syms.add(sym)
        fwd_shares[sym] = fwd_shares.get(sym, 0.0) - abs(q)
      elif cat == "corporate_action":
        mapped = split_cusip_to_sym.get((d, sym), sym)
        fwd_shares[mapped] = fwd_shares.get(mapped, 0.0) + q
    for sym, val in fwd_shares.items():
      if val < min_eod_shares.get(sym, 0.0):
        min_eod_shares[sym] = val

  carry_in = {sym: -val for sym, val in min_eod_shares.items() if val < -1e-4 and sym not in shorted_syms}
  eod_end_shares = {
      sym: fwd_shares.get(sym, 0.0) + carry_in.get(sym, 0.0)
      for sym in (set(fwd_shares.keys()) | set(carry_in.keys()))
  }

  # Verify that without the CUSIP link, at least one affected symbol actually goes phantom-short (< -1 share)
  def _check_unlinked_phantom_short(start_shares: dict[str, float]) -> bool:
    unlinked = dict(start_shares)
    for d in sorted(tx_by_date.keys(), reverse=True):
      for t in tx_by_date[d]:
        if t.get("isSweep"):
          continue
        sym = str(t.get("symbol") or "").strip().upper()
        if sym not in affected_syms:
          continue
        cat = t.get("category")
        q = float(t.get("quantity") or 0.0)
        if cat in ("trade_buy", "reinvestment", "trade_cover"):
          unlinked[sym] = unlinked.get(sym, 0.0) - abs(q)
        elif cat in ("trade_sell", "trade_short"):
          unlinked[sym] = unlinked.get(sym, 0.0) + abs(q)
        elif cat == "corporate_action":
          unlinked[sym] = unlinked.get(sym, 0.0) - q
      for sym in affected_syms:
        if unlinked.get(sym, 0.0) < -1.0:
          return True
    return False

  if not (_check_unlinked_phantom_short(cur_shares_init) or _check_unlinked_phantom_short(eod_end_shares)):
    return 0

  # Check if any pre-split SnapTrade point still needs v4 repair (or any post-split raw point is deeply negative)
  is_non_liab = str(acct_obj.get("taxBucket") or "") != "liability"
  cur_acct_val = float(acct_obj.get("currentValue") or 0.0)
  corrupt_neg_thresh = -max(50_000.0, abs(cur_acct_val) * 0.5)
  bh_by_date: dict[str, dict[str, Any]] = {}
  needs_work = False
  for pt in acct_bh_points:
    d = str(pt.get("date") or "")
    if not d:
      continue
    bh_by_date[d] = pt
    is_raw_st = (
        pt.get("source") == "snaptrade_api"
        and pt.get("cash") is None
        and not pt.get("eodSnapshot")
    )
    if is_raw_st and d < max_split_date and int(pt.get("splitRepairVersion") or 0) < 4:
      needs_work = True
    elif is_raw_st and d >= max_split_date and is_non_liab and cur_acct_val > 1000.0 and float(pt.get("balance") or 0.0) < corrupt_neg_thresh:
      needs_work = True
  if not needs_work:
    return 0

  all_dates_asc = sorted(set(bh_by_date.keys()) | set(tx_by_date.keys()))
  max_tx_date = max(tx_by_date.keys()) if tx_by_date else ""

  # Candidate 1: Fixed live-position backwards walk (exact when positions are settled & carry-in holds exist)
  cur_cash = cur_cash_init
  cur_shares = dict(cur_shares_init)
  cand1_bal: dict[str, float] = {}
  cand1_has_phantom_short = False
  for d in reversed(all_dates_asc):
    pos_val = 0.0
    for sym, q in cur_shares.items():
      if abs(q) < 1e-6:
        continue
      if q < -1.0 and sym not in shorted_syms and (not max_tx_date or d <= max_tx_date):
        cand1_has_phantom_short = True
      px = _interp_split_adjusted_price(sym, d, global_price_map, split_ratios)
      if px is not None:
        pos_val += q * px
    cand1_bal[d] = round(cur_cash + pos_val, 2)

    for t in tx_by_date.get(d, []):
      if t.get("isSweep"):
        continue
      cat = t.get("category")
      cur_cash -= float(t.get("amount") or 0.0)
      sym = str(t.get("symbol") or "").strip().upper()
      if _is_non_security_cash_sym(sym):
        continue
      q = float(t.get("quantity") or 0.0)
      if cat in ("trade_buy", "reinvestment", "trade_cover"):
        cur_shares[sym] = cur_shares.get(sym, 0.0) - abs(q)
      elif cat in ("trade_sell", "trade_short"):
        cur_shares[sym] = cur_shares.get(sym, 0.0) + abs(q)
      elif cat == "corporate_action":
        mapped = split_cusip_to_sym.get((d, sym), sym)
        cur_shares[mapped] = cur_shares.get(mapped, 0.0) - q

  # Candidate 2: Transaction-only EOD forward share ledger anchored to clean post-split /balanceHistory
  # (immune to unsettled intraday trades not yet in /transactions or /orders, and CD par-unit differences!)
  shares_fwd = dict(carry_in)
  cash_cum = 0.0
  fwd_raw_sum: dict[str, float] = {}
  fwd_held_cnt: dict[str, int] = {}
  for d in all_dates_asc:
    for t in tx_by_date.get(d, []):
      if t.get("isSweep"):
        continue
      cash_cum += float(t.get("amount") or 0.0)
      sym = str(t.get("symbol") or "").strip().upper()
      if _is_non_security_cash_sym(sym):
        continue
      cat = t.get("category")
      q = float(t.get("quantity") or 0.0)
      if cat in ("trade_buy", "reinvestment", "trade_cover"):
        shares_fwd[sym] = shares_fwd.get(sym, 0.0) + abs(q)
      elif cat in ("trade_sell", "trade_short"):
        shares_fwd[sym] = shares_fwd.get(sym, 0.0) - abs(q)
      elif cat == "corporate_action":
        mapped = split_cusip_to_sym.get((d, sym), sym)
        shares_fwd[mapped] = shares_fwd.get(mapped, 0.0) + q
    pv = 0.0
    held = 0
    for sym, q in shares_fwd.items():
      if abs(q) > 1e-4:
        held += 1
        px = _interp_split_adjusted_price(sym, d, global_price_map, split_ratios)
        if px is not None:
          pv += q * px
    fwd_raw_sum[d] = cash_cum + pv
    fwd_held_cnt[d] = held

  # Anchor Candidate 2 ONLY to sane post-split points — including verified live/EOD snapshots!
  # Never anchor to deeply negative or >6x corrupted raw SnapTrade points on non-liability accounts.
  max_sane_post = max(5_000_000.0, abs(cur_acct_val) * 6.0)

  def _is_sane_anchor_bal(val: float) -> bool:
    if is_non_liab and val < -100.0:
      return False
    if abs(val) > max_sane_post:
      return False
    return True

  clean_post_dates = [
      d for d, pt in sorted(bh_by_date.items())
      if d >= max_split_date
      and (not max_tx_date or d <= max_tx_date)
      and pt.get("source") == "snaptrade_api"
      and pt.get("balance") is not None
      and _is_sane_anchor_bal(float(pt["balance"]))
  ]
  if not clean_post_dates:
    clean_post_dates = [
        d for d, pt in sorted(bh_by_date.items())
        if d >= max_split_date
        and pt.get("balance") is not None
        and _is_sane_anchor_bal(float(pt["balance"]))
    ]

  cand2_bal: dict[str, float] | None = None
  zero_hold_offsets = [
      float(bh_by_date[d]["balance"]) - fwd_raw_sum[d]
      for d in clean_post_dates
      if fwd_held_cnt.get(d, 0) == 0
  ]
  all_post_offsets = [
      float(bh_by_date[d]["balance"]) - fwd_raw_sum[d]
      for d in clean_post_dates
  ]
  if zero_hold_offsets or all_post_offsets:
    ref_offsets = sorted(zero_hold_offsets if zero_hold_offsets else all_post_offsets)
    cash_offset = ref_offsets[len(ref_offsets) // 2]
    cand2_bal = {d: round(fwd_raw_sum[d] + cash_offset, 2) for d in all_dates_asc}

  def _post_split_mae(series: dict[str, float]) -> float:
    if not clean_post_dates:
      return 0.0
    errs = sorted(abs(series[d] - float(bh_by_date[d]["balance"])) for d in clean_post_dates)
    return errs[len(errs) // 2]

  def _has_corrupt_neg(series: dict[str, float] | None) -> bool:
    if not series or not is_non_liab or cur_acct_val <= 1000.0:
      return False
    return any(
        series[d] < corrupt_neg_thresh
        for d in all_dates_asc
        if d < max_split_date and d in bh_by_date
    )

  cand1_bad = _has_corrupt_neg(cand1_bal)
  cand2_bad = _has_corrupt_neg(cand2_bal)

  use_cand2 = False
  if cand2_bal is not None and not cand2_bad:
    zero_hold_exact = bool(zero_hold_offsets) and (max(zero_hold_offsets) - min(zero_hold_offsets) <= 10.0)
    if cand1_bad or cand1_has_phantom_short or zero_hold_exact or (_post_split_mae(cand2_bal) + 1.0 < _post_split_mae(cand1_bal)):
      use_cand2 = True
  chosen_bal = cand2_bal if (use_cand2 and cand2_bal is not None) else cand1_bal

  adjusted = 0
  for d in all_dates_asc:
    pt = bh_by_date.get(d)
    if pt is None:
      continue
    is_raw_st = (
        pt.get("source") == "snaptrade_api"
        and pt.get("cash") is None
        and not pt.get("eodSnapshot")
    )
    if not is_raw_st:
      continue
    new_v = chosen_bal[d]
    if is_non_liab and cur_acct_val > 1000.0 and new_v < corrupt_neg_thresh:
      continue
    if d < max_split_date and int(pt.get("splitRepairVersion") or 0) < 4:
      pt["balance"] = new_v
      pt["splitAdjusted"] = True
      pt["splitRepairVersion"] = 4
      pt.pop("parAdjusted", None)
      pt.pop("parExcessApplied", None)
      adjusted += 1
    elif d >= max_split_date and is_non_liab and cur_acct_val > 1000.0 and float(pt.get("balance") or 0.0) < corrupt_neg_thresh and new_v >= 0.0:
      pt["balance"] = new_v
      pt["splitAdjusted"] = True
      pt["splitRepairVersion"] = 4
      pt.pop("parAdjusted", None)
      pt.pop("parExcessApplied", None)
      adjusted += 1

  return adjusted


def repair_snaptrade_vault_anomalies(vault: dict[str, Any]) -> dict[str, int]:
  """Idempotently repair SnapTrade vaults affected by par-quoted CDs, split CUSIPs, FDIC sweeps & cross-provider dupes."""
  if not isinstance(vault, dict):
    return {"balancePointsFixed": 0, "parTxPricesFixed": 0, "fdicSweepsFixed": 0, "institutionsFixed": 0, "bankingFixed": 0, "dayGainsFixed": 0}

  from py.fidelity_parser import deduplicate_cross_provider_accounts  # local import avoids cycle
  dup_accts_merged = deduplicate_cross_provider_accounts(vault)

  txs = vault.get("transactions") or []
  bh = vault.get("balanceHistory") or []
  positions = vault.get("positions") or []
  orders = vault.get("orders") or []
  accts = vault.get("accounts") or {}

  # 0. Prune any bogus future UTC date points (> today local) emitted by SnapTrade after 00:00 UTC
  today_str = _today_iso()
  orig_bh_len = len(bh)
  if bh:
    pruned_bh = [
        pt for pt in bh
        if not (pt.get("source") == "snaptrade_api" and str(pt.get("date") or "") > today_str)
    ]
    if len(pruned_bh) < orig_bh_len:
      vault["balanceHistory"] = pruned_bh
      bh = pruned_bh
      future_pruned = orig_bh_len - len(pruned_bh)
    else:
      future_pruned = 0
  else:
    future_pruned = 0

  txs_by_aid: dict[str, list[dict[str, Any]]] = {}
  for t in txs:
    aid = t.get("accountId")
    if aid:
      txs_by_aid.setdefault(aid, []).append(t)

  bh_by_aid: dict[str, list[dict[str, Any]]] = {}
  for pt in bh:
    aid = pt.get("accountId")
    if aid:
      bh_by_aid.setdefault(aid, []).append(pt)

  pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  for p in positions:
    aid = p.get("accountId")
    if aid:
      pos_by_aid.setdefault(aid, []).append(p)

  ord_by_aid: dict[str, list[dict[str, Any]]] = {}
  for o in orders:
    aid = o.get("accountId")
    if aid:
      ord_by_aid.setdefault(aid, []).append(o)

  # 1. De-inflate 100x par-quoted CD/bond spikes & bank CD positive-signed interest transfers
  bh_fixed = future_pruned
  cd_xfr_tx_fixed = 0
  for aid, pts in bh_by_aid.items():
    bh_fixed += _sanitize_account_balance_history(pts, txs_by_aid.get(aid, []), pos_by_aid.get(aid, []))
    xfr_bh_n, xfr_tx_n = _sanitize_cd_interest_xfr_balance_history(pts, txs_by_aid.get(aid, []))
    bh_fixed += xfr_bh_n
    cd_xfr_tx_fixed += xfr_tx_n

  # 2. Normalize par-quoted CD/bond tx prices (100.00 -> 1.00) & tag FDIC* sweeps as isSweep=True
  par_tx_fixed = 0
  fdic_sweeps_fixed = 0
  for t in txs:
    qty = float(t.get("quantity") or 0.0)
    px = float(t.get("price") or 0.0)
    amt = float(t.get("amount") or 0.0)
    if _is_par_quoted_fixed_income(qty, px, amt):
      t["price"] = round(px / 100.0, 6)
      t["parQuoted"] = True
      par_tx_fixed += 1

    if t.get("accountTypeFlag") == "SnapTrade" and not t.get("isSweep"):
      if t.get("category") in ("trade_buy", "trade_sell") and _is_core_sweep_symbol_or_desc(
          str(t.get("symbol") or ""), str(t.get("action") or "") + " " + str(t.get("description") or "")
      ):
        t["category"] = "sweep_buy" if t["category"] == "trade_buy" else "sweep_sell"
        t["isSweep"] = True
        fdic_sweeps_fixed += 1

  # 2b. Repair /balanceHistory corrupted by reverse/forward split CUSIP mismatches (phantom shorts)
  global_px_map = _build_global_price_map(txs, positions)
  for aid, pts in bh_by_aid.items():
    bh_fixed += _repair_split_corrupted_balance_history(
        accts.get(aid),
        pts,
        txs_by_aid.get(aid, []),
        pos_by_aid.get(aid, []),
        global_px_map,
        ord_by_aid.get(aid, []),
    )

  # 3. Normalize institution aliases across existing accounts (e.g. "Schwab" -> "Charles Schwab")
  inst_fixed = 0
  for a in (vault.get("accounts") or {}).values():
    raw_inst = str(a.get("institution") or "").strip()
    if raw_inst:
      norm_inst = normalize_institution_name(raw_inst, raw_inst)
      if norm_inst != raw_inst:
        a["institution"] = norm_inst
        inst_fixed += 1

  # 4. Upgrade banking/credit-card/retirement SnapTrade transactions & masked credit-card accounts idempotently
  banking_fixed = cd_xfr_tx_fixed
  cc_aids: set[str] = set()
  vault_acct_suffixes: set[str] = set()
  for aid_k, a_obj in accts.items():
    for raw_s in (str(aid_k or ""), str((a_obj or {}).get("number") or ""), str((a_obj or {}).get("maskedNumber") or "")):
      digits = re.sub(r"\D", "", raw_s)
      if len(digits) >= 3:
        vault_acct_suffixes.add(digits[-3:])
      if len(digits) >= 4:
        vault_acct_suffixes.add(digits[-4:])
    name_s = str((a_obj or {}).get("name") or "")
    for m_dig in re.findall(r"\d{4,}", name_s):
      vault_acct_suffixes.add(m_dig[-3:])
      vault_acct_suffixes.add(m_dig[-4:])

  for t in txs:
    if t.get("accountTypeFlag") != "SnapTrade":
      continue
    act = str(t.get("action") or "")
    if ":" in act:
      raw_prefix, raw_desc = act.split(":", 1)
    else:
      raw_prefix, raw_desc = act, str(t.get("description") or "")
    rp = raw_prefix.strip().upper()
    aid_t = str(t.get("accountId") or "")
    if rp == "CREDIT_TRANSACTION":
      cc_aids.add(aid_t)
    if rp in (
        "CREDIT_TRANSACTION", "DIVIDEND_AND_INTEREST", "OTHER", "ADJUSTMENTS",
        "ADJUSTMENT", "CONTRIBUTION", "DEPOSIT", "WITHDRAWAL", "TRANSFER",
    ):
      amt_t = float(t.get("amount") or 0.0)
      new_cat, new_sweep = _map_snaptrade_activity_type(
          rp, str(t.get("symbol") or ""), amt_t, raw_desc.strip()
      )
      # Retirement plan payroll journals from an external employer core trust (e.g. Schwab PCRA
      # `TRANSFER: JOURNAL FRM ...745` into 401K/Roth where no account ending in 745 is in the vault)
      # represent genuine external payroll/retirement contributions rather than internal transfers.
      if rp == "TRANSFER" and new_cat == "transfer_in" and amt_t > 0.0:
        acct_t = accts.get(aid_t) if isinstance(accts, dict) else None
        if isinstance(acct_t, dict) and acct_t.get("taxBucket") in ("tax_deferred", "tax_free", "hsa"):
          jm = _JOURNAL_FRM_ACCT_RE.search(raw_desc)
          if jm:
            src_digits = jm.group(1)
            if src_digits[-3:] not in vault_acct_suffixes and src_digits[-4:] not in vault_acct_suffixes:
              new_cat = "contribution"
      if new_cat != t.get("category") and new_cat != "other":
        t["category"] = new_cat
        if new_sweep:
          t["isSweep"] = True
        banking_fixed += 1

  for aid in cc_aids:
    a = accts.get(aid)
    if isinstance(a, dict) and a.get("taxBucket") == "other":
      a["type"] = "Credit Card"
      a["taxBucket"] = "liability"
      banking_fixed += 1

  # 4a. Normalize brokered CD positions (e.g. 69355NPP4) to 0% / $0.00 unrealized & day profit
  #     just like cash, fixing SnapTrade par-unit cost-basis quirks (avgCost=$1 vs $100 par).
  cd_pos_fixed = 0
  cd_aids_touched: set[str] = set()
  for p in positions:
    if not isinstance(p, dict):
      continue
    if not is_cd_position(str(p.get("symbol") or ""), str(p.get("description") or ""), str(p.get("holdingType") or "")):
      continue
    cur_v = round(float(p.get("currentValue") or 0.0), 2)
    last_px = float(p.get("lastPrice") or 0.0)
    target_avg = round(last_px if last_px > 0.0 else 1.0, 4)
    if (
        abs(float(p.get("totalGain") or 0.0)) >= 0.005
        or abs(float(p.get("totalGainPct") or 0.0)) >= 0.005
        or abs(float(p.get("dayGain") or 0.0)) >= 0.005
        or abs(float(p.get("dayGainPct") or 0.0)) >= 0.005
        or abs(float(p.get("costBasis") or 0.0) - cur_v) > 0.01
    ):
      p["costBasis"] = cur_v
      p["avgCost"] = target_avg
      p["totalGain"] = 0.0
      p["totalGainPct"] = 0.0
      p["dayGain"] = 0.0
      p["dayGainPct"] = 0.0
      cd_pos_fixed += 1
      if p.get("accountId"):
        cd_aids_touched.add(str(p["accountId"]))
  if cd_aids_touched:
    for aid in cd_aids_touched:
      a_obj = accts.get(aid)
      if not isinstance(a_obj, dict):
        continue
      a_pos = [p for p in positions if isinstance(p, dict) and str(p.get("accountId") or "") == aid]
      if a_pos:
        a_obj["costBasis"] = round(sum(float(p.get("costBasis") or 0.0) for p in a_pos), 2)
        a_obj["totalGain"] = round(sum(float(p.get("totalGain") or 0.0) for p in a_pos), 2)
    banking_fixed += cd_pos_fixed

  # 4b. Reconcile ex-div/legacy prevClose against prior-day snapshots before stale-price check
  prev_fixed = reconcile_prev_close_with_snapshots(
      positions,
      vault.get("priceSnapshots") or {},
      orders=vault.get("orders") or [],
      transactions=vault.get("transactions") or [],
  )
  stale_rep = reconcile_stale_position_prices(
      accts,
      positions,
      bh,
      orders=vault.get("orders") or [],
      transactions=vault.get("transactions") or [],
      price_snapshots=vault.setdefault("priceSnapshots", {}),
  )
  bh_fixed += stale_rep["accountsAdjusted"]

  # 5. Backfill daily change (dayGain) from sanitized balanceHistory for accounts without broker dayGain,
  #    plus positions_csv accounts that have a recent prior-day balanceHistory snapshot (since Fidelity's
  #    CSV Today's Gain/Loss column omits realized intraday P&L from closed/rotated trades).
  day_gains_fixed = prev_fixed + stale_rep["positionsAdjusted"]
  for aid, a in accts.items():
    if not isinstance(a, dict):
      continue
    is_pos_csv = a.get("positionsSource") == "positions_csv"
    if a.get("dayGainSource") == "broker" and not is_pos_csv:
      continue
    old_dg = float(a.get("dayGain") or 0.0)
    if not is_pos_csv and abs(old_dg) > 1e-6 and a.get("dayGainSource") != "balance_history":
      continue
    as_of = str(a.get("asOf") or "")
    cur_val = float(a.get("currentValue") or 0.0)
    new_dg, prev_dt = _compute_account_day_gain_from_history(cur_val, as_of, bh_by_aid.get(aid, []))
    if prev_dt and (abs(new_dg - old_dg) > 0.005 or a.get("dayPrevDate") != prev_dt or a.get("dayGainSource") != "balance_history"):
      a["dayGain"] = new_dg
      a["dayPrevDate"] = prev_dt
      a["dayGainSource"] = "balance_history"
      day_gains_fixed += 1

  return {
      "balancePointsFixed": bh_fixed,
      "parTxPricesFixed": par_tx_fixed,
      "fdicSweepsFixed": fdic_sweeps_fixed,
      "institutionsFixed": inst_fixed,
      "bankingFixed": banking_fixed + dup_accts_merged,
      "dayGainsFixed": day_gains_fixed,
  }


def fetch_and_normalize_snaptrade(
    client: SnapTradeClient,
    user_id: str = "",
    user_secret: str = "",
    *,
    only_fidelity: bool = False,
    on_progress: Callable[[str, int, int], None] | None = None,
    enrich_quotes: bool | None = None,
    quote_fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
  """Pull all SnapTrade accounts, balances/v2, positions/all, transactions, orders/all & balanceHistory."""
  snap_date = _today_iso()

  def _prog(msg: str, done: int, total: int) -> None:
    if on_progress:
      try:
        on_progress(msg, done, total)
      except Exception:
        pass

  _prog("Loading connected authorizations & accounts...", 0, 0)

  # Map connection_id -> institution name & data_freshness_mode via GET /authorizations (best-effort)
  conn_inst_map: dict[str, str] = {}
  conn_freshness_map: dict[str, dict[str, str]] = {}
  inst_freshness_map: dict[str, str] = {}
  for auth in client.list_authorizations(user_id, user_secret):
    cid = str(auth.get("id") or "")
    brk = auth.get("brokerage") or {}
    bname = str(brk.get("display_name") or brk.get("name") or auth.get("name") or "").strip()
    norm_bname = normalize_institution_name(bname, bname) if bname else ""
    if cid and norm_bname:
      conn_inst_map[cid] = norm_bname
    dfm = auth.get("data_freshness_mode")
    if isinstance(dfm, dict):
      inst_f = str(dfm.get("institution") or "").strip().lower()
      st_f = str(dfm.get("snaptrade") or "").strip().lower()
      if cid:
        conn_freshness_map[cid] = {"institution": inst_f, "snaptrade": st_f}
      if norm_bname and inst_f:
        # Mark institution delayed if any connection under it reports institution=delayed
        if inst_f == "delayed" or norm_bname not in inst_freshness_map:
          inst_freshness_map[norm_bname] = inst_f

  raw_accounts = client.list_accounts(user_id, user_secret)
  open_accounts = [
      a for a in raw_accounts
      if str(a.get("id") or "").strip() and str(a.get("status") or "").lower() != "closed"
  ]
  total_accts = len(open_accounts)
  _prog(f"Found {total_accts} account(s). Pulling balances, positions & history...", 0, total_accts)

  accounts: dict[str, dict[str, Any]] = {}
  positions: list[dict[str, Any]] = []
  transactions: list[dict[str, Any]] = []
  balance_history: list[dict[str, Any]] = []
  orders: list[dict[str, Any]] = []
  warnings: list[str] = []

  for acct_idx, raw_acct in enumerate(open_accounts, start=1):
    st_acct_id = str(raw_acct.get("id") or "").strip()

    conn_id = str(raw_acct.get("connection_id") or "")
    inst_name = normalize_institution_name(
        str(raw_acct.get("institution_name") or conn_inst_map.get(conn_id) or ""),
        "Connected Account",
    )
    if only_fidelity and "fidelity" not in inst_name.lower():
      continue

    acct_kind = str(raw_acct.get("kind") or "investment").lower()
    raw_num = str(
        raw_acct.get("institution_account_id")
        or raw_acct.get("number")
        or raw_acct.get("masked_account_number")
        or st_acct_id
    ).strip()
    masked_num = str(raw_acct.get("masked_account_number") or _mask_acct_num(raw_num)).strip()
    clean_num = re.sub(r"[^A-Za-z0-9_-]", "", raw_num.upper())
    acct_id = clean_num if (clean_num and not raw_num.startswith("*") and len(clean_num) >= 5) else f"ST_{st_acct_id[:12]}"
    acct_name = str(raw_acct.get("display_name") or raw_acct.get("name") or f"{inst_name} {masked_num}").strip()
    _prog(f"Syncing {acct_idx}/{total_accts}: {acct_name} (balances & positions)...", acct_idx - 1, total_accts)
    raw_type = str(raw_acct.get("raw_type") or (raw_acct.get("meta") or {}).get("type") or acct_kind).strip()
    acct_type, tax_bucket = classify_account_type(f"{acct_name} {raw_type}")
    if acct_kind in ("credit", "line_of_credit") and tax_bucket != "liability":
      acct_type, tax_bucket = ("Credit Card", "liability")
    elif acct_kind == "mortgage" and tax_bucket != "liability":
      acct_type, tax_bucket = ("Mortgage", "liability")
    elif acct_kind == "loan" and tax_bucket != "liability":
      acct_type, tax_bucket = ("Loan", "liability")
    elif acct_kind == "deposit" and tax_bucket in ("taxable", "other"):
      acct_type, tax_bucket = ("Cash & Banking", "cash")

    sync_st = raw_acct.get("sync_status") if isinstance(raw_acct.get("sync_status"), dict) else {}
    tx_sync_st = sync_st.get("transactions") if isinstance(sync_st.get("transactions"), dict) else {}
    tx_sync_pending = bool(tx_sync_st) and (tx_sync_st.get("initial_sync_completed") is False)
    conn_dfm = conn_freshness_map.get(conn_id) or {}
    inst_freshness = str(conn_dfm.get("institution") or inst_freshness_map.get(inst_name) or "").strip().lower()
    st_freshness = str(conn_dfm.get("snaptrade") or "").strip().lower()
    broker_synced_at = str(sync_st.get("positions") or sync_st.get("balances") or "").strip()

    # Account-level net_value from /accounts/all (usually SnapTrade's prior nightly EOD sync)
    reported_total: float | None = None
    nv_obj = raw_acct.get("net_value")
    if isinstance(nv_obj, dict) and nv_obj.get("amount") is not None:
      reported_total = _safe_float(nv_obj.get("amount"), None)
    elif isinstance(raw_acct.get("balance"), dict) and isinstance(raw_acct["balance"].get("total"), dict):
      reported_total = _safe_float(raw_acct["balance"]["total"].get("amount"), None)
    acct_cached_total = reported_total
    acct_cached_date = _parse_local_iso_date(sync_st.get("balances"))

    # 1. Balances v2
    cash_total = 0.0
    bal_ok = False
    try:
      bal_v2 = client.get_account_balances(st_acct_id, user_id, user_secret)
      bal_ok = True
      bv_nv = bal_v2.get("net_value")
      if isinstance(bv_nv, dict) and bv_nv.get("amount") is not None:
        reported_total = _safe_float(bv_nv.get("amount"), reported_total)
      cash_entries = bal_v2.get("cash")
      if isinstance(cash_entries, list):
        for ce in cash_entries:
          if isinstance(ce, dict):
            cash_total += _safe_float(ce.get("amount") if "amount" in ce else ce.get("cash"), 0.0) or 0.0
      elif cash_entries is not None:
        cash_total += _safe_float(cash_entries, 0.0) or 0.0
    except SnapTradeApiError as exc:
      warnings.append(f"Balances ({acct_name}): {exc}")

    # 2. Positions/all (for investment / stock_plan accounts)
    raw_positions: list[dict[str, Any]] = []
    pos_failed = False
    if acct_kind in ("investment", "stock_plan", "annuity", ""):
      try:
        raw_positions = client.get_account_positions(st_acct_id, user_id, user_secret)
      except SnapTradeApiError as exc:
        if exc.status not in (400, 404):
          pos_failed = True
          warnings.append(f"Positions ({acct_name}): {exc}")

    # Safety guard: if BOTH live balances and positions timed out / failed for an investment
    # account, skip overwriting this account so we preserve its prior valid vault snapshot.
    if not bal_ok and pos_failed:
      _prog(f"Skipped {acct_idx}/{total_accts}: {acct_name} (upstream timeout, kept previous data)", acct_idx, total_accts)
      continue

    acct_positions: list[dict[str, Any]] = []
    pos_value_sum = 0.0
    pos_cash_sum = 0.0
    pos_cash_equiv_sum = 0.0
    pos_cost_sum = 0.0
    pos_gain_sum = 0.0

    for rp in raw_positions:
      sym, desc, inst_kind = _extract_instrument(rp.get("instrument") or rp.get("symbol"))
      if not sym:
        continue
      units = (_safe_float(rp.get("units"), 0.0) or 0.0) + (_safe_float(rp.get("fractional_units"), 0.0) or 0.0)
      price = _safe_float(rp.get("price"), 0.0) or 0.0
      # Per SnapTrade v2 JSDoc: cost_basis is the per-share average purchase price!
      avg_cost = _safe_float(rp.get("cost_basis"), None)
      if avg_cost is None:
        avg_cost = _safe_float(rp.get("average_purchase_price"), None)
      open_pnl = _safe_float(rp.get("open_pnl"), None)

      is_option = inst_kind == "option" or bool(OPTION_SYMBOL_RE.match(sym))
      mult = 100.0 if is_option else 1.0
      cur_val = round(units * price * mult, 2)
      is_cash_equiv = bool(rp.get("cash_equivalent"))
      is_core = is_cash_equiv or inst_kind == "cash" or (sym in MONEY_MARKET_SYMBOLS)
      is_cd = is_cd_position(sym, desc, inst_kind)

      if is_core or is_cd:
        cost_basis = cur_val
        tot_gl = 0.0
        tot_pct = 0.0
        avg_cost = 1.0 if price == 0 else price
      else:
        if avg_cost is not None and abs(units) > 1e-8:
          cost_basis = round(avg_cost * units * mult, 2)
        elif open_pnl is not None:
          cost_basis = round(cur_val - open_pnl, 2)
          avg_cost = round(cost_basis / (units * mult), 4) if abs(units) > 1e-8 else 0.0
        else:
          cost_basis = cur_val
          avg_cost = price
        tot_gl = round(open_pnl if open_pnl is not None else (cur_val - cost_basis), 2)
        tot_pct = round((tot_gl / abs(cost_basis)) * 100.0, 2) if abs(cost_basis) > 1e-6 else 0.0

      if is_core:
        asset_class = "Cash & Core"
      elif is_option:
        asset_class = "Options"
      elif inst_kind == "crypto":
        asset_class = "Crypto & Digital"
      elif inst_kind == "bond":
        asset_class = "Fixed Income"
      else:
        asset_class = classify_asset_class(sym, desc, inst_kind)

      pos_value_sum += cur_val
      if is_core or asset_class == "Cash & Core":
        pos_cash_sum += cur_val
      if is_cash_equiv or sym in MONEY_MARKET_SYMBOLS:
        pos_cash_equiv_sum += cur_val
      pos_cost_sum += cost_basis
      pos_gain_sum += tot_gl

      acct_positions.append({
          "accountId": acct_id,
          "accountName": acct_name,
          "symbol": sym,
          "description": desc or sym,
          "quantity": round(units, 6),
          "lastPrice": round(price, 4),
          "lastPriceChange": 0.0,
          "currentValue": cur_val,
          "dayGain": 0.0,
          "dayGainPct": 0.0,
          "totalGain": tot_gl,
          "totalGainPct": tot_pct,
          "percentOfAccount": None,
          "costBasis": cost_basis,
          "avgCost": round(avg_cost or 0.0, 4),
          "holdingType": inst_kind or "Cash",
          "assetClass": asset_class,
          "isCoreCash": is_core,
          "asOf": snap_date,
      })

    # Per SnapTrade v2 JSDoc: cash_equivalent=true positions (e.g. SPAXX) are ALREADY counted in balances.cash!
    extra_cash = round(cash_total - pos_cash_equiv_sum, 2)
    if extra_cash > 0.50:
      acct_positions.append({
          "accountId": acct_id,
          "accountName": acct_name,
          "symbol": "CASH",
          "description": f"{inst_name} Cash Balance",
          "quantity": extra_cash,
          "lastPrice": 1.0,
          "lastPriceChange": 0.0,
          "currentValue": extra_cash,
          "dayGain": 0.0,
          "dayGainPct": 0.0,
          "totalGain": 0.0,
          "totalGainPct": 0.0,
          "percentOfAccount": None,
          "costBasis": extra_cash,
          "avgCost": 1.0,
          "holdingType": "cash",
          "assetClass": "Cash & Core",
          "isCoreCash": True,
          "asOf": snap_date,
      })
      pos_value_sum += extra_cash
      pos_cash_sum += extra_cash
      pos_cost_sum += extra_cash
    elif acct_kind == "deposit" and not acct_positions and reported_total and reported_total > 0:
      # Deposit account with only net_value reported
      acct_positions.append({
          "accountId": acct_id,
          "accountName": acct_name,
          "symbol": "CASH",
          "description": f"{inst_name} Deposit Balance",
          "quantity": round(reported_total, 2),
          "lastPrice": 1.0,
          "lastPriceChange": 0.0,
          "currentValue": round(reported_total, 2),
          "dayGain": 0.0,
          "dayGainPct": 0.0,
          "totalGain": 0.0,
          "totalGainPct": 0.0,
          "percentOfAccount": 100.0,
          "costBasis": round(reported_total, 2),
          "avgCost": 1.0,
          "holdingType": "cash",
          "assetClass": "Cash & Core",
          "isCoreCash": True,
          "asOf": snap_date,
      })
      pos_value_sum = round(reported_total, 2)
      pos_cash_sum = pos_value_sum
      pos_cost_sum = pos_value_sum

    # Reconcile unsettled T+1 core money-market cash (e.g. Fidelity SPAXX not yet debited for
    # intraday purchases) against authoritative /balances/v2 net_value so Net Worth never double-counts!
    if (
        reported_total is not None
        and reported_total >= 0.0
        and acct_kind in ("investment", "stock_plan", "")
        and pos_value_sum > reported_total + 1.0
        and pos_cash_sum > 1.0
    ):
      overage = round(pos_value_sum - reported_total, 2)
      remaining_trim = min(overage, pos_cash_sum)
      trimmed_positions: list[dict[str, Any]] = []
      for p in acct_positions:
        cur_v = float(p.get("currentValue") or 0.0)
        is_cd_p = is_cd_position(str(p.get("symbol") or ""), str(p.get("description") or ""), str(p.get("holdingType") or ""))
        if remaining_trim > 0.005 and not is_cd_p and (p.get("isCoreCash") or p.get("assetClass") == "Cash & Core") and cur_v > 0.0:
          take = min(cur_v, remaining_trim)
          new_v = round(cur_v - take, 2)
          remaining_trim = round(remaining_trim - take, 2)
          pos_value_sum = round(pos_value_sum - take, 2)
          pos_cash_sum = round(pos_cash_sum - take, 2)
          pos_cost_sum = round(pos_cost_sum - take, 2)
          if new_v > 0.005:
            px = float(p.get("lastPrice") or 1.0) or 1.0
            p["currentValue"] = new_v
            p["quantity"] = round(new_v / px, 6)
            p["costBasis"] = new_v
            trimmed_positions.append(p)
        else:
          trimmed_positions.append(p)
      acct_positions = trimmed_positions

    final_val = round(reported_total if (reported_total is not None and abs(reported_total) > 0.01 and pos_value_sum == 0) else pos_value_sum, 2)
    for p in acct_positions:
      p["percentOfAccount"] = round((p["currentValue"] / final_val) * 100.0, 2) if final_val else 0.0
    positions.extend(acct_positions)

    accounts[acct_id] = {
        "id": acct_id,
        "snapTradeId": st_acct_id,
        "snapKind": acct_kind,
        "txSyncPending": tx_sync_pending,
        "institutionFreshness": inst_freshness,
        "snaptradeFreshness": st_freshness,
        "brokerSyncedAt": broker_synced_at,
        "positionsSource": "snaptrade_api",
        "positionsSig": compute_holdings_signature(acct_positions),
        "number": raw_num,
        "maskedNumber": masked_num,
        "name": acct_name,
        "type": acct_type,
        "taxBucket": tax_bucket,
        "institution": inst_name,
        "currentValue": final_val,
        "cashValue": round(pos_cash_sum, 2),
        "investedValue": round(max(0.0, final_val - pos_cash_sum), 2),
        "costBasis": round(pos_cost_sum, 2),
        "dayGain": 0.0,
        "dayGainSource": "balance_history",
        "totalGain": round(pos_gain_sum, 2),
        "asOf": snap_date,
    }
    balance_history.append({
        "date": snap_date,
        "accountId": acct_id,
        "balance": final_val,
        "cash": round(pos_cash_sum, 2),
        "invested": round(max(0.0, final_val - pos_cash_sum), 2),
        "source": "snaptrade_api",
    })

    # 3. Historical account value curve (best-effort; sanitized below once transactions are fetched)
    acct_bh_points: list[dict[str, Any]] = []
    raw_bh_max_date = snap_date
    bh_snap_date_val: float | None = None
    try:
      yesterday_date = (dt.date.fromisoformat(snap_date) - dt.timedelta(days=1)).isoformat()
    except ValueError:
      yesterday_date = ""
    try:
      raw_bh_items = client.get_account_balance_history(st_acct_id, user_id, user_secret)
    except SnapTradeApiError as exc:
      raw_bh_items = []
      warnings.append(f"BalanceHistory ({acct_name}): {exc}")
    for item in raw_bh_items:
      h_dt = _extract_iso_date(item.get("date"))
      h_val = _safe_float(item.get("total_value"), None)
      if not h_dt or h_val is None:
        continue
      # Track SnapTrade's true unclamped max date (including UTC+1 after 4 PM PST / 7 PM EST)
      # so open par-quoted CD ramps match SnapTrade's exact interpolation denominator!
      if h_dt > raw_bh_max_date:
        raw_bh_max_date = h_dt
      if h_dt < snap_date:
        acct_bh_points.append({
            "date": h_dt,
            "accountId": acct_id,
            "balance": round(h_val, 2),
            "source": "snaptrade_api",
        })
      elif h_dt == snap_date:
        # SnapTrade stamps its overnight UTC EOD run (prior US trading day's close) onto snap_date,
        # which skips yesterday_date in /balanceHistory; keep this value as a fallback for yesterday!
        bh_snap_date_val = round(h_val, 2)
      # Note: h_dt > snap_date (future UTC date after 4 PM PST / 7 PM EST) is intentionally ignored
      # because our live balances/v2 snapshot already records local snap_date.

    # Preserve SnapTrade's prior nightly EOD net_value under its local calendar date when
    # /balanceHistory stamped the overnight UTC run onto snap_date (leaving yesterday missing).
    if acct_cached_total is not None and acct_cached_date and acct_cached_date < snap_date:
      eod_pt = {
          "date": acct_cached_date,
          "accountId": acct_id,
          "balance": round(acct_cached_total, 2),
          "source": "snaptrade_api",
          "eodSnapshot": True,
      }
      replaced_eod = False
      for idx_pt, existing_pt in enumerate(acct_bh_points):
        if existing_pt.get("date") == acct_cached_date:
          acct_bh_points[idx_pt] = eod_pt
          replaced_eod = True
          break
      if not replaced_eod:
        acct_bh_points.append(eod_pt)

    # Fallback: if yesterday is STILL missing (e.g. sync_status.balances already refreshed past
    # local midnight or user is in EST/UTC) and /balanceHistory has a snap_date EOD entry right
    # after a recent prior date (e.g. Dec 20 -> Dec 22 skipping Dec 21), map it cleanly onto yesterday!
    if yesterday_date and bh_snap_date_val is not None:
      existing_dates = {str(p.get("date") or "") for p in acct_bh_points}
      if yesterday_date not in existing_dates:
        prev_dates = [d for d in existing_dates if d < yesterday_date]
        if prev_dates:
          try:
            gap_before = (dt.date.fromisoformat(yesterday_date) - dt.date.fromisoformat(max(prev_dates))).days
          except ValueError:
            gap_before = 99
          if 1 <= gap_before <= 5:
            acct_bh_points.append({
                "date": yesterday_date,
                "accountId": acct_id,
                "balance": bh_snap_date_val,
                "source": "snaptrade_api",
                "eodSnapshot": True,
                "eodFallback": True,
            })

    # 4. Orders/all (best-effort)
    if acct_kind in ("investment", "stock_plan", ""):
      try:
        for ro in client.get_account_orders(st_acct_id, user_id, user_secret):
          legs = ro.get("legs") or []
          first_leg = legs[0] if (isinstance(legs, list) and legs and isinstance(legs[0], dict)) else {}
          sym, sym_desc, _ = _extract_instrument(
              first_leg.get("instrument") or ro.get("universal_symbol") or ro.get("symbol")
          )
          ot = ro.get("order_type")
          order_type_str = str(ot.get("kind") or ot.get("type") or "") if isinstance(ot, dict) else str(ot or "")
          orders.append({
              "id": str(ro.get("brokerage_order_id") or ro.get("id") or ""),
              "accountId": acct_id,
              "accountName": acct_name,
              "symbol": sym,
              "description": sym_desc,
              "action": str(first_leg.get("action") or ro.get("action") or "").upper(),
              "status": str(ro.get("status") or "").upper(),
              "orderType": order_type_str,
              "totalQuantity": _safe_float(ro.get("total_quantity") or first_leg.get("total_quantity"), 0.0) or 0.0,
              "filledQuantity": _safe_float(ro.get("filled_quantity") or first_leg.get("filled_quantity"), 0.0) or 0.0,
              "executionPrice": _safe_float(ro.get("execution_price") or first_leg.get("execution_price"), 0.0) or 0.0,
              "limitPrice": _safe_float(ot.get("limit_price") if isinstance(ot, dict) else ro.get("limit_price"), None),
              "timePlaced": str(ro.get("time_placed") or ""),
              "timeUpdated": str(ro.get("time_updated") or ro.get("time_executed") or ""),
          })
      except SnapTradeApiError:
        pass

    # 5. Transactions (paginated active v2 endpoint)
    _prog(f"Syncing {acct_idx}/{total_accts}: {acct_name} (transactions & history)...", acct_idx - 1, total_accts)
    txs_fetch_failed = False
    try:
      raw_txs = client.get_account_transactions(st_acct_id, user_id, user_secret)
    except SnapTradeApiError as exc:
      raw_txs = []
      if exc.status not in (400, 404):
        txs_fetch_failed = True
        warnings.append(f"Transactions ({acct_name}): {exc}")

    acct_transactions: list[dict[str, Any]] = []
    for act in raw_txs:
      trade_dt = _extract_iso_date(act.get("date") or act.get("trade_date") or act.get("settlement_date"))
      if not trade_dt:
        continue
      settle_dt = _extract_iso_date(act.get("settlement_date")) or trade_dt
      sym, sym_desc, inst_kind = _extract_instrument(act.get("instrument") or act.get("symbol"))
      raw_t = str(act.get("type") or "OTHER").upper()
      units = _safe_float(act.get("units"), 0.0) or 0.0
      raw_price = _safe_float(act.get("price"), 0.0) or 0.0
      amount = _safe_float(act.get("amount"), 0.0) or 0.0
      fee = abs(_safe_float(act.get("fee"), 0.0) or 0.0)
      desc = str(act.get("description") or sym_desc or raw_t).strip()
      category, is_sweep = _map_snaptrade_activity_type(raw_t, sym, amount, desc)
      is_option = inst_kind == "option" or bool(sym and OPTION_SYMBOL_RE.match(sym))
      par_quoted = _is_par_quoted_fixed_income(units, raw_price, amount)
      norm_price = round(raw_price / 100.0, 6) if par_quoted else round(raw_price, 4)

      raw_aid = str(act.get("transaction_id") or act.get("id") or "").strip()
      if raw_aid:
        tx_id = "st_" + hashlib.sha1(raw_aid.encode("utf-8")).hexdigest()[:14]
      else:
        sig = f"{trade_dt}|{acct_id}|{raw_t}|{sym}|{units:.6f}|{raw_price:.4f}|{amount:.2f}"
        tx_id = "st_" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:14]

      tx_obj: dict[str, Any] = {
          "id": tx_id,
          "date": trade_dt,
          "settlementDate": settle_dt,
          "accountId": acct_id,
          "accountName": acct_name,
          "action": f"{raw_t}: {desc}" if desc and desc.upper() != raw_t else raw_t,
          "category": category,
          "isSweep": is_sweep,
          "isOption": is_option,
          "symbol": sym,
          "description": desc,
          "quantity": round(units, 6),
          "price": norm_price,
          "commission": 0.0,
          "fees": round(fee, 2),
          "accruedInterest": 0.0,
          "amount": round(amount, 2),
          "cashBalance": None,
          "accountTypeFlag": "SnapTrade",
      }
      if par_quoted:
        tx_obj["parQuoted"] = True
        tx_obj["_rawPrice"] = raw_price
      acct_transactions.append(tx_obj)

    # Sanitize SnapTrade /balanceHistory against 100x par-quoted CD/bond price artifacts
    # and bank CD positive-signed interest transfer-out pairs!
    # If /transactions failed (e.g. HTTP 429 throttle), never emit raw unsanitized historical
    # /balanceHistory points — keep only live EOD snapshots so existing clean history is preserved!
    if txs_fetch_failed:
      acct_bh_points = [pt for pt in acct_bh_points if pt.get("eodSnapshot")]
    else:
      _sanitize_account_balance_history(
          acct_bh_points,
          acct_transactions,
          acct_positions,
          final_anchor_date=raw_bh_max_date,
      )
      _sanitize_cd_interest_xfr_balance_history(acct_bh_points, acct_transactions)
    for tx_obj in acct_transactions:
      tx_obj.pop("_rawPrice", None)
    balance_history.extend(acct_bh_points)
    transactions.extend(acct_transactions)

    _prog(f"Finished {acct_idx}/{total_accts}: {acct_name}", acct_idx, total_accts)

  transactions.sort(key=lambda t: (t["date"], t["id"]))

  # Repair any account whose /balanceHistory was corrupted by a reverse/forward split CUSIP change
  global_px_map = _build_global_price_map(transactions, positions)
  bh_by_aid: dict[str, list[dict[str, Any]]] = {}
  for pt in balance_history:
    bh_by_aid.setdefault(pt["accountId"], []).append(pt)
  txs_by_aid: dict[str, list[dict[str, Any]]] = {}
  for tx in transactions:
    txs_by_aid.setdefault(tx["accountId"], []).append(tx)
  pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  for pos in positions:
    pos_by_aid.setdefault(pos["accountId"], []).append(pos)
  ord_by_aid: dict[str, list[dict[str, Any]]] = {}
  for o in orders:
    ord_by_aid.setdefault(o["accountId"], []).append(o)
  for aid, acct_obj in accounts.items():
    acct_pts = bh_by_aid.get(aid, [])
    _repair_split_corrupted_balance_history(
        acct_obj,
        acct_pts,
        txs_by_aid.get(aid, []),
        pos_by_aid.get(aid, []),
        global_px_map,
        ord_by_aid.get(aid, []),
    )
    dg, prev_dt = _compute_account_day_gain_from_history(
        float(acct_obj.get("currentValue") or 0.0),
        str(acct_obj.get("asOf") or snap_date),
        acct_pts,
    )
    acct_obj["dayGain"] = dg
    if prev_dt:
      acct_obj["dayPrevDate"] = prev_dt

  # Enrich public equity/ETF holdings with daily market Day Return % & Day P&L
  # (auto-skipped for localhost/mock clients in tests unless enrich_quotes=True).
  if enrich_quotes is None:
    base_u = str(getattr(client, "base_url", "") or "").lower()
    do_quotes = isinstance(client, SnapTradeClient) and "127.0.0.1" not in base_u and "localhost" not in base_u
  else:
    do_quotes = bool(enrich_quotes)
  if do_quotes and positions:
    _prog("Fetching daily market returns for holdings...", total_accts, total_accts)
    try:
      enrich_positions_with_quotes(
          positions,
          orders=orders,
          transactions=transactions,
          fetcher=quote_fetcher,
          force=True,
      )
      reconcile_stale_position_prices(
          accounts,
          positions,
          balance_history,
          orders=orders,
          transactions=transactions,
      )
    except Exception:
      pass

  delayed_insts = sorted({
      str(a.get("institution") or "").strip()
      for a in accounts.values()
      if a.get("institutionFreshness") == "delayed" and str(a.get("institution") or "").strip()
  })
  final_inst_freshness: dict[str, str] = {}
  for a in accounts.values():
    iname = str(a.get("institution") or "").strip()
    ifresh = str(a.get("institutionFreshness") or "").strip().lower()
    if iname and ifresh:
      if ifresh == "delayed" or iname not in final_inst_freshness:
        final_inst_freshness[iname] = ifresh

  return {
      "kind": "snaptrade_api",
      "filename": f"SnapTrade Sync ({snap_date})",
      "sha256": hashlib.sha256(f"snaptrade|{snap_date}|{len(accounts)}|{len(positions)}|{len(transactions)}".encode()).hexdigest(),
      "sizeBytes": 0,
      "asOf": snap_date,
      "accounts": accounts,
      "positions": positions,
      "transactions": transactions,
      "balanceHistory": balance_history,
      "orders": orders,
      "warnings": warnings,
      "delayedInstitutions": delayed_insts,
      "institutionFreshness": final_inst_freshness,
  }


class SnapTradeManager:
  """Manages local 0600 SnapTrade credentials (Personal or Commercial), OAuth links & background sync.

  Lock discipline: self._lock is an RLock and is NEVER held during network I/O,
  guaranteeing status/vault endpoints always stay instant while syncs run in
  a background daemon thread.
  """

  def __init__(
      self,
      config_path: Path,
      on_synced: Callable[[dict[str, Any]], tuple[dict[str, Any], int]],
      *,
      base_url: str = DEFAULT_SNAPTRADE_BASE_URL,
      auto_sync_poll_sec: float = 15.0,
      retry_schedule_sec: tuple[int, ...] = (60, 180, 300, 900),
      clock: Callable[[], float] | None = None,
  ) -> None:
    self.config_path = config_path.resolve()
    self._on_synced = on_synced
    self._base_url = base_url
    self._poll_interval_sec = max(0.05, float(auto_sync_poll_sec))
    self._retry_schedule_sec = tuple(max(1, int(s)) for s in retry_schedule_sec) or (60, 180, 300, 900)
    self._clock: Callable[[], float] = clock or time.time
    self._lock = threading.RLock()
    self._cfg: dict[str, Any] = self._default_cfg()
    self._syncing = False
    self._sync_started_at: float | None = None
    self._sync_progress: dict[str, Any] | None = None
    self._sync_thread: threading.Thread | None = None
    self._consecutive_failures = 0
    self._next_auto_sync_at: float | None = None
    self._auto_sync_started = False
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._load_locked()

  @staticmethod
  def _default_cfg() -> dict[str, Any]:
    return {
        "authMode": "personal",  # "personal" (default) | "commercial"
        "clientId": os.environ.get("SNAPTRADE_CLIENT_ID", "").strip(),
        "consumerKey": os.environ.get("SNAPTRADE_CONSUMER_KEY", "").strip(),
        "userId": "",
        "userSecret": "",
        "verified": False,
        "brokerSlug": "",
        "onlyFidelity": False,
        "autoSyncMinutes": 0,
        "autoSyncMarketOpenMinutes": 0,
        "autoSyncMarketClosedMinutes": 0,
        "lastSyncAt": None,
        "lastSyncSummary": None,
        "lastSyncError": None,
        "connectedAccountsCount": 0,
        "connectedInstitutions": [],
        "delayedInstitutions": [],
        "institutionFreshness": {},
    }

  def _load_locked(self) -> None:
    base = self._default_cfg()
    raw: dict[str, Any] = {}
    if self.config_path.is_file():
      try:
        loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
          raw = loaded
          base.update(loaded)
      except Exception:
        pass
    # Backward compatibility: migrate legacy single autoSyncMinutes into both open & closed intervals
    legacy_min = max(0, min(1440, int(base.get("autoSyncMinutes") or 0)))
    if "autoSyncMarketOpenMinutes" not in raw:
      base["autoSyncMarketOpenMinutes"] = legacy_min
    if "autoSyncMarketClosedMinutes" not in raw:
      base["autoSyncMarketClosedMinutes"] = legacy_min
    self._cfg = base
    self._init_next_auto_sync_locked()

  def _effective_auto_sync_locked(self, now_ts: float | None = None) -> tuple[int, bool, int, int]:
    """Return (active_minutes, us_market_open, open_minutes, closed_minutes)."""
    ts = self._clock() if now_ts is None else float(now_ts)
    mkt_open = is_us_market_open(ts)
    open_m = max(0, min(1440, int(self._cfg.get("autoSyncMarketOpenMinutes") or 0)))
    closed_m = max(0, min(1440, int(self._cfg.get("autoSyncMarketClosedMinutes") or 0)))
    active_m = open_m if mkt_open else closed_m
    return (active_m, mkt_open, open_m, closed_m)

  def _init_next_auto_sync_locked(self) -> None:
    now = self._clock()
    active_m, mkt_open, open_m, closed_m = self._effective_auto_sync_locked(now)
    if not self._is_ready_locked() or (open_m <= 0 and closed_m <= 0):
      self._next_auto_sync_at = None
      return
    if active_m <= 0:
      # Currently manual in this session, but the other session has an active interval
      self._next_auto_sync_at = next_us_market_open_ts(now) if (not mkt_open and open_m > 0) else (
          next_us_market_close_ts(now) if (mkt_open and closed_m > 0) else None
      )
      return
    interval_sec = active_m * 60
    last_iso = str(self._cfg.get("lastSyncAt") or "").strip()
    target = now + interval_sec
    if last_iso:
      try:
        norm = last_iso[:-1] + "+00:00" if last_iso.endswith("Z") else last_iso
        last_ts = dt.datetime.fromisoformat(norm).timestamp()
        due = last_ts + interval_sec
        target = due if due > now + 5.0 else now + min(60.0, float(interval_sec))
      except ValueError:
        pass
    if not mkt_open and open_m > 0:
      next_open = next_us_market_open_ts(now)
      if next_open < target:
        target = next_open
    self._next_auto_sync_at = target

  def _schedule_next_auto_sync_locked(self, *, failed: bool = False) -> None:
    now = self._clock()
    active_m, mkt_open, open_m, closed_m = self._effective_auto_sync_locked(now)
    if not self._is_ready_locked() or (open_m <= 0 and closed_m <= 0):
      self._next_auto_sync_at = None
      return
    if active_m <= 0:
      self._next_auto_sync_at = next_us_market_open_ts(now) if (not mkt_open and open_m > 0) else (
          next_us_market_close_ts(now) if (mkt_open and closed_m > 0) else None
      )
      return
    interval_sec = active_m * 60
    if failed:
      idx = min(max(0, self._consecutive_failures - 1), len(self._retry_schedule_sec) - 1)
      delay = min(self._retry_schedule_sec[idx], interval_sec)
      target = now + delay
    else:
      target = now + interval_sec
    # If market is closed right now and open-hours sync is enabled, wake at opening bell if sooner
    if not mkt_open and open_m > 0:
      next_open = next_us_market_open_ts(now)
      if next_open < target:
        target = next_open
    self._next_auto_sync_at = target

  def _save_locked(self) -> None:
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def _build_client(self, cid: str, ckey: str, auth_mode: str) -> SnapTradeClient:
    is_local = "127.0.0.1" in self._base_url or "localhost" in self._base_url
    return SnapTradeClient(
        cid,
        ckey,
        auth_mode=auth_mode,
        base_url=self._base_url,
        timeout=DEFAULT_TIMEOUT_SEC,
        max_retries=DEFAULT_MAX_RETRIES,
        retry_backoff_sec=0.05 if is_local else DEFAULT_RETRY_BACKOFF_SEC,
    )

  def _is_ready_locked(self) -> bool:
    has_keys = bool(self._cfg.get("clientId") and self._cfg.get("consumerKey"))
    if not has_keys:
      return False
    if self._cfg.get("authMode") == "commercial":
      return bool(self._cfg.get("userId") and self._cfg.get("userSecret"))
    return bool(self._cfg.get("verified"))

  def _public_status_locked(self) -> dict[str, Any]:
    has_keys = bool(self._cfg.get("clientId") and self._cfg.get("consumerKey"))
    ready = self._is_ready_locked()
    mode = self._cfg.get("authMode", "personal")
    active_m, mkt_open, open_m, closed_m = self._effective_auto_sync_locked()
    next_iso: str | None = None
    if self._next_auto_sync_at is not None and (open_m > 0 or closed_m > 0) and ready:
      next_iso = dt.datetime.fromtimestamp(self._next_auto_sync_at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "authMode": mode,
        "configured": has_keys,
        "registered": ready,
        "syncing": bool(self._syncing),
        "syncProgress": dict(self._sync_progress) if self._sync_progress else None,
        "clientId": self._cfg.get("clientId", ""),
        "userId": "Personal Key (auto)" if mode == "personal" and ready else self._cfg.get("userId", ""),
        "brokerSlug": self._cfg.get("brokerSlug", ""),
        "onlyFidelity": bool(self._cfg.get("onlyFidelity", False)),
        "autoSyncMinutes": active_m,
        "autoSyncMarketOpenMinutes": open_m,
        "autoSyncMarketClosedMinutes": closed_m,
        "usMarketOpen": mkt_open,
        "nextAutoSyncAt": next_iso,
        "consecutiveFailures": int(self._consecutive_failures),
        "connectedAccountsCount": int(self._cfg.get("connectedAccountsCount") or 0),
        "connectedInstitutions": list(self._cfg.get("connectedInstitutions") or []),
        "delayedInstitutions": list(self._cfg.get("delayedInstitutions") or []),
        "institutionFreshness": dict(self._cfg.get("institutionFreshness") or {}),
        "lastSyncAt": self._cfg.get("lastSyncAt"),
        "lastSyncSummary": self._cfg.get("lastSyncSummary"),
        "lastSyncError": self._cfg.get("lastSyncError"),
    }

  def public_status(self) -> dict[str, Any]:
    """Return sanitized status for UI (NEVER exposes consumerKey or userSecret)."""
    with self._lock:
      return self._public_status_locked()

  def configure_and_register(
      self,
      *,
      auth_mode: str | None = None,
      client_id: str | None = None,
      consumer_key: str | None = None,
      user_id: str | None = None,
      user_secret: str | None = None,
      broker_slug: str | None = None,
      only_fidelity: bool | None = None,
      auto_sync_minutes: int | None = None,
      auto_sync_market_open_minutes: int | None = None,
      auto_sync_market_closed_minutes: int | None = None,
  ) -> dict[str, Any]:
    # 1. Stage config changes under lock, then release lock BEFORE any network calls!
    with self._lock:
      cand_mode = auth_mode if auth_mode in ("personal", "commercial") else self._cfg.get("authMode", "personal")
      cand_cid = client_id.strip() if (client_id is not None and client_id.strip()) else self._cfg.get("clientId", "")
      cand_ckey = consumer_key.strip() if (consumer_key is not None and consumer_key.strip()) else self._cfg.get("consumerKey", "")
      cand_uid = user_id.strip() if (user_id is not None and user_id.strip()) else self._cfg.get("userId", "")
      cand_usec = user_secret.strip() if (user_secret is not None and user_secret.strip()) else self._cfg.get("userSecret", "")
      if user_secret is not None and user_secret.strip() and auth_mode is None:
        cand_mode = "commercial"

      if broker_slug is not None:
        self._cfg["brokerSlug"] = broker_slug.strip().upper()
      if only_fidelity is not None:
        self._cfg["onlyFidelity"] = bool(only_fidelity)

      interval_updated = False
      if auto_sync_market_open_minutes is not None:
        self._cfg["autoSyncMarketOpenMinutes"] = max(0, min(1440, int(auto_sync_market_open_minutes)))
        interval_updated = True
      if auto_sync_market_closed_minutes is not None:
        self._cfg["autoSyncMarketClosedMinutes"] = max(0, min(1440, int(auto_sync_market_closed_minutes)))
        interval_updated = True
      if auto_sync_minutes is not None and auto_sync_market_open_minutes is None and auto_sync_market_closed_minutes is None:
        val = max(0, min(1440, int(auto_sync_minutes)))
        self._cfg["autoSyncMarketOpenMinutes"] = val
        self._cfg["autoSyncMarketClosedMinutes"] = val
        interval_updated = True

      if interval_updated:
        active_m, _, open_m, closed_m = self._effective_auto_sync_locked()
        self._cfg["autoSyncMinutes"] = active_m
        self._consecutive_failures = 0
        self._schedule_next_auto_sync_locked(failed=False)
        if self._auto_sync_started and (open_m > 0 or closed_m > 0) and not (self._thread and self._thread.is_alive()):
          self.start_auto_sync()

      if not cand_cid or not cand_ckey:
        raise ValueError("Both SnapTrade Client ID and Consumer Key are required.")

      keys_changed = bool(
          (client_id and client_id.strip() and client_id.strip() != self._cfg.get("clientId"))
          or (consumer_key and consumer_key.strip())
          or (auth_mode in ("personal", "commercial") and auth_mode != self._cfg.get("authMode"))
          or not self._is_ready_locked()
      )
      if not keys_changed:
        self._save_locked()
        return self._public_status_locked()

    # 2. Verify/register outside the lock so UI & status endpoints never stall!
    final_mode = cand_mode
    final_uid = cand_uid
    final_usec = cand_usec
    acct_count = 0

    if cand_mode == "personal":
      client = self._build_client(cand_cid, cand_ckey, "personal")
      try:
        accts = client.list_accounts()
        acct_count = len(accts)
        final_mode = "personal"
      except SnapTradeApiError as exc:
        msg_low = str(exc).lower()
        if exc.status in (400, 401, 403) and ("userid" in msg_low or "usersecret" in msg_low or "commercial" in msg_low):
          final_mode = "commercial"
          c_client = self._build_client(cand_cid, cand_ckey, "commercial")
          if not final_usec:
            uid = final_uid or f"mynetworth_{secrets.token_hex(4)}"
            reg = c_client.register_user(uid)
            final_uid = str(reg.get("userId") or uid)
            final_usec = str(reg.get("userSecret") or "")
        else:
          raise
    else:
      c_client = self._build_client(cand_cid, cand_ckey, "commercial")
      if not final_usec:
        uid = final_uid or f"mynetworth_{secrets.token_hex(4)}"
        try:
          reg = c_client.register_user(uid)
          final_uid = str(reg.get("userId") or uid)
          final_usec = str(reg.get("userSecret") or "")
        except SnapTradeApiError as exc:
          if "personal" in str(exc).lower() and "registeruser" in str(exc).lower():
            p_client = self._build_client(cand_cid, cand_ckey, "personal")
            accts = p_client.list_accounts()
            acct_count = len(accts)
            final_mode = "personal"
          else:
            raise

    # 3. Commit verified credentials atomically under lock
    with self._lock:
      self._cfg["authMode"] = final_mode
      self._cfg["clientId"] = cand_cid
      self._cfg["consumerKey"] = cand_ckey
      self._cfg["userId"] = final_uid
      self._cfg["userSecret"] = final_usec
      self._cfg["verified"] = True
      if final_mode == "personal":
        self._cfg["connectedAccountsCount"] = acct_count
      self._cfg["lastSyncError"] = None
      self._consecutive_failures = 0
      self._schedule_next_auto_sync_locked(failed=False)
      self._save_locked()
      return self._public_status_locked()

  def create_connect_url(self, *, custom_redirect: str | None = None, broker: str | None = None) -> str:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("Configure and verify your SnapTrade Client ID and Consumer Key first.")
      cid = self._cfg["clientId"]
      ckey = self._cfg["consumerKey"]
      mode = self._cfg.get("authMode", "personal")
      uid = self._cfg.get("userId", "") if mode == "commercial" else ""
      usec = self._cfg.get("userSecret", "") if mode == "commercial" else ""
      brk = broker if broker is not None else self._cfg.get("brokerSlug", "")
    client = self._build_client(cid, ckey, mode)
    res = client.create_login_link(
        uid,
        usec,
        broker=brk or None,
        connection_type="read",
        custom_redirect=custom_redirect,
        immediate_redirect=bool(custom_redirect),
    )
    uri = str(res.get("redirectURI") or res.get("loginRedirectURI") or "").strip()
    if not uri:
      raise SnapTradeApiError(502, "SnapTrade login did not return redirectURI.")
    return uri

  def _set_progress(self, msg: str, done: int, total: int) -> None:
    with self._lock:
      self._sync_progress = {
          "message": msg,
          "completedAccounts": done,
          "totalAccounts": total,
          "updatedAt": _now_iso(),
      }

  def _run_sync_body(self) -> tuple[dict[str, Any], int]:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("SnapTrade is not configured yet. Enter your Client ID and Consumer Key first.")
      cid = self._cfg["clientId"]
      ckey = self._cfg["consumerKey"]
      mode = self._cfg.get("authMode", "personal")
      uid = self._cfg.get("userId", "") if mode == "commercial" else ""
      usec = self._cfg.get("userSecret", "") if mode == "commercial" else ""
      only_fid = bool(self._cfg.get("onlyFidelity", False))
      self._syncing = True
      self._sync_started_at = time.time()
      self._sync_progress = {
          "message": "Connecting to SnapTrade...",
          "completedAccounts": 0,
          "totalAccounts": 0,
          "updatedAt": _now_iso(),
      }
      self._cfg["lastSyncError"] = None

    client = self._build_client(cid, ckey, mode)
    try:
      parsed = fetch_and_normalize_snaptrade(
          client,
          uid,
          usec,
          only_fidelity=only_fid,
          on_progress=self._set_progress,
      )
      self._set_progress("Saving synced accounts to local vault...", len(parsed.get("accounts") or {}), len(parsed.get("accounts") or {}))
      summary, rev = self._on_synced(parsed)
      synced_insts = sorted({
          str(a.get("institution") or "").strip()
          for a in (parsed.get("accounts") or {}).values()
          if str(a.get("institution") or "").strip()
      })
      summary["accountCount"] = len(parsed.get("accounts") or {})
      summary["institutions"] = synced_insts
      summary["positionCount"] = len(parsed.get("positions") or [])
      summary["transactionCount"] = len(parsed.get("transactions") or [])
      summary["orderCount"] = len(parsed.get("orders") or [])
      summary["balancePoints"] = len(parsed.get("balanceHistory") or [])
      summary["warnings"] = parsed.get("warnings") or []
      summary["delayedInstitutions"] = list(parsed.get("delayedInstitutions") or [])
      with self._lock:
        self._cfg["lastSyncAt"] = _now_iso()
        self._cfg["lastSyncSummary"] = summary
        self._cfg["lastSyncError"] = None
        self._cfg["connectedAccountsCount"] = summary["accountCount"]
        self._cfg["connectedInstitutions"] = synced_insts
        self._cfg["delayedInstitutions"] = list(parsed.get("delayedInstitutions") or [])
        self._cfg["institutionFreshness"] = dict(parsed.get("institutionFreshness") or {})
        self._consecutive_failures = 0
        self._schedule_next_auto_sync_locked(failed=False)
        self._save_locked()
      return (summary, rev)
    except Exception as exc:
      with self._lock:
        self._consecutive_failures += 1
        self._cfg["lastSyncError"] = str(exc)
        self._schedule_next_auto_sync_locked(failed=True)
        self._save_locked()
      raise
    finally:
      with self._lock:
        self._syncing = False
        self._sync_started_at = None
        self._sync_progress = None

  def sync_now(self) -> tuple[dict[str, Any], int]:
    """Run sync synchronously (used by tests or explicit ?wait=1 callers)."""
    return self._run_sync_body()

  def start_sync_async(self) -> tuple[bool, dict[str, Any]]:
    """Launch account sync in a background daemon thread; returns immediately.

    Returns (started_new, public_status). If a sync is already running, returns
    (False, current_status) without starting a duplicate thread.
    """
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("SnapTrade is not configured yet. Enter your Client ID and Consumer Key first.")
      if self._syncing:
        return (False, self._public_status_locked())
      self._syncing = True
      self._sync_started_at = time.time()
      self._sync_progress = {
          "message": "Starting background account sync...",
          "completedAccounts": 0,
          "totalAccounts": 0,
          "updatedAt": _now_iso(),
      }
      self._cfg["lastSyncError"] = None
      status = self._public_status_locked()

    def _worker() -> None:
      try:
        self._run_sync_body()
      except Exception:
        # Error & recovery retry schedule already persisted by _run_sync_body
        pass

    t = threading.Thread(target=_worker, name="snaptrade-sync-worker", daemon=True)
    with self._lock:
      self._sync_thread = t
    t.start()
    return (True, status)

  def disconnect(self) -> dict[str, Any]:
    with self._lock:
      self._cfg = self._default_cfg()
      self._cfg["clientId"] = ""
      self._cfg["consumerKey"] = ""
      self._consecutive_failures = 0
      self._next_auto_sync_at = None
      if self.config_path.exists():
        try:
          self.config_path.unlink()
        except OSError:
          pass
      return self._public_status_locked()

  def export_raw_config(self) -> dict[str, Any] | None:
    """Return full local SnapTrade config (including keys) for encrypted/local device backup only."""
    with self._lock:
      if not (self._cfg.get("clientId") and self._cfg.get("consumerKey")):
        return None
      return json.loads(json.dumps(self._cfg))

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    """Restore local SnapTrade config (0600) from a full device backup bundle."""
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid snaptradeConfig object.")
    cid = str(raw_cfg.get("clientId") or "").strip()
    ckey = str(raw_cfg.get("consumerKey") or "").strip()
    if not cid or not ckey:
      raise ValueError("SnapTrade backup config is missing clientId or consumerKey.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      base["clientId"] = cid
      base["consumerKey"] = ckey
      base["authMode"] = "commercial" if base.get("authMode") == "commercial" else "personal"
      base["verified"] = True
      self._cfg = base
      self._consecutive_failures = 0
      self._init_next_auto_sync_locked()
      self._save_locked()
      status = self._public_status_locked()
    if self._auto_sync_started:
      self.start_auto_sync()
    return status

  def start_auto_sync(self) -> None:
    self._auto_sync_started = True
    if self._thread and self._thread.is_alive():
      return
    self._stop.clear()
    with self._lock:
      if self._next_auto_sync_at is None:
        self._init_next_auto_sync_locked()

    def _loop() -> None:
      prev_mkt_open: bool | None = None
      while not self._stop.wait(self._poll_interval_sec):
        try:
          should_start = False
          with self._lock:
            now = self._clock()
            # Watchdog: recover automatically if a sync worker ever died or stalled > 15 min
            if self._syncing:
              dead_worker = self._sync_thread is not None and not self._sync_thread.is_alive()
              stalled = self._sync_started_at is not None and (now - self._sync_started_at) > 900.0
              if dead_worker or stalled:
                self._syncing = False
                self._sync_started_at = None
                self._sync_progress = None
                self._consecutive_failures += 1
                self._cfg["lastSyncError"] = "Previous sync worker stalled — scheduled automatic retry."
                self._schedule_next_auto_sync_locked(failed=True)
                try:
                  self._save_locked()
                except Exception:
                  pass

            active_m, mkt_open, open_m, closed_m = self._effective_auto_sync_locked(now)
            self._cfg["autoSyncMinutes"] = active_m
            ready = self._is_ready_locked() and not self._syncing
            # Detect market open/close transition so we switch cadence promptly
            session_switched = prev_mkt_open is not None and mkt_open != prev_mkt_open
            prev_mkt_open = mkt_open

            if not self._is_ready_locked() or (open_m <= 0 and closed_m <= 0):
              self._next_auto_sync_at = None
            elif ready:
              if session_switched and self._consecutive_failures == 0:
                if active_m > 0:
                  # Switch immediately if overdue for the new session, else clamp to new interval
                  if self._next_auto_sync_at is None or self._next_auto_sync_at > now + active_m * 60:
                    self._next_auto_sync_at = now + active_m * 60
                else:
                  self._schedule_next_auto_sync_locked(failed=False)

              if self._next_auto_sync_at is None:
                self._schedule_next_auto_sync_locked(failed=False)
              elif now >= self._next_auto_sync_at:
                if active_m > 0:
                  # Advance temporarily; _run_sync_body sets the exact post-success or retry schedule
                  self._next_auto_sync_at = now + active_m * 60
                  should_start = True
                else:
                  # Reached session boundary where active_m is 0 (manual); roll to next active session
                  self._schedule_next_auto_sync_locked(failed=False)

          if should_start:
            self.start_sync_async()
        except Exception:
          # Never allow an unexpected error to terminate the auto-sync scheduler loop
          pass

    self._thread = threading.Thread(target=_loop, name="snaptrade-autosync", daemon=True)
    self._thread.start()

  def stop_auto_sync(self) -> None:
    self._stop.set()
    if self._thread and self._thread.is_alive():
      self._thread.join(timeout=2.0)
