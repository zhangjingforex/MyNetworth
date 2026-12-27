"""Local-only Plaid API client (Hosted Link + Transactions Sync) for MyNetWorth.

Zero external dependencies (Python 3 stdlib only). Designed for Plaid's free
Trial Plan (Production, up to 10 live institutions including Bank of America
official OAuth) and Sandbox testing.

Architecture for 100% local loopback apps (no public webhook / HTTPS tunnel):
  1. POST /link/token/create with `hosted_link` -> opens Plaid's HTTPS portal
     so Bank of America's OAuth redirects back to Plaid cleanly.
  2. Background polling of POST /link/token/get extracts
     `link_sessions[].results.item_add_results[].public_token` within Plaid's
     6-hour window and exchanges it via POST /item/public_token/exchange.
  3. POST /accounts/balance/get (with /accounts/get fallback) + paginated
     POST /transactions/sync pulls up to 24 months of posted transactions and
     reconstructs daily bank/card balance history backwards from live balances.

Credentials & access_tokens are stored strictly locally in `plaid_config.json`
(mode 0600, gitignored) and are NEVER returned to the browser or vault exports.
"""

from __future__ import annotations

from collections import defaultdict
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from py.io_utils import write_json_atomic
from py.snaptrade_client import normalize_institution_name
from py.state_schema import classify_account_type


def _mask_acct_num(raw: str) -> str:
  digits = re.sub(r"\D", "", raw or "")
  if len(digits) >= 4:
    return f"•••{digits[-4:]}"
  s = (raw or "").strip()
  return f"•••{s[-4:]}" if len(s) >= 4 else (s or "Account")

PLAID_ENV_URLS: dict[str, str] = {
    "production": "https://production.plaid.com",
    "sandbox": "https://sandbox.plaid.com",
}
DEFAULT_PLAID_ENV = "production"
DEFAULT_PLAID_TIMEOUT = 35.0
DEFAULT_PLAID_RETRIES = 2
PLAID_LINK_POLL_WINDOW_SEC = 1800  # auto-poll hosted link session up to 30 min

# Map Plaid Personal Finance Category (PFCv1/PFCv2) -> friendly Empower/Spending label
_PLAID_PFC_DETAILED_MAP: dict[str, str] = {
    "FOOD_AND_DRINK_GROCERIES": "Groceries",
    "FOOD_AND_DRINK_RESTAURANT": "Restaurants",
    "FOOD_AND_DRINK_FAST_FOOD": "Fast Food",
    "FOOD_AND_DRINK_COFFEE": "Coffee",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "Dining",
    "FOOD_AND_DRINK_VENDING_MACHINES": "Dining",
    "TRANSPORTATION_GAS": "Gas & Auto",
    "TRANSPORTATION_PARKING": "Parking & Transit",
    "TRANSPORTATION_PUBLIC_TRANSIT": "Transit",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "Travel & Transit",
    "TRANSPORTATION_TOLLS": "Gas & Auto",
    "RENT_AND_UTILITIES_RENT": "Rent",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "Utilities",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "Internet & Cable",
    "RENT_AND_UTILITIES_TELEPHONE": "Phone",
    "RENT_AND_UTILITIES_WATER": "Utilities",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "Utilities",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "Credit Card Payment",
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": "Mortgage",
    "LOAN_PAYMENTS_CAR_PAYMENT": "Auto Loan",
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "Education",
    "INCOME_WAGES": "Paycheck",
    "INCOME_DIVIDENDS": "Dividend",
    "INCOME_INTEREST_EARNED": "Interest",
    "INCOME_RETIREMENT_PENSION": "Income",
    "INCOME_TAX_REFUND": "Tax Refund",
    "INCOME_UNEMPLOYMENT": "Income",
    "INCOME_OTHER_INCOME": "Income",
    "BANK_FEES_ATM_FEES": "Service Charge & Fees",
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": "Foreign Transaction Fee",
    "BANK_FEES_INSUFFICIENT_FUNDS": "Service Charge & Fees",
    "BANK_FEES_INTEREST_CHARGE": "Interest Charge & Fees",
    "BANK_FEES_OVERDRAFT_FEES": "Service Charge & Fees",
    "BANK_FEES_OTHER_BANK_FEES": "Service Charge & Fees",
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "Taxes",
    "GENERAL_SERVICES_INSURANCE": "Insurance",
    "GENERAL_SERVICES_CHILDCARE": "Childcare & Education",
    "GENERAL_SERVICES_EDUCATION": "Education",
    "GENERAL_SERVICES_AUTOMOTIVE": "Auto Service",
    "HOME_IMPROVEMENT_FURNITURE": "Home Improvement",
    "HOME_IMPROVEMENT_HARDWARE": "Home Improvement",
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": "Home Improvement",
}

_PLAID_PFC_PRIMARY_MAP: dict[str, str] = {
    "FOOD_AND_DRINK": "Restaurants",
    "TRAVEL": "Travel",
    "TRANSPORTATION": "Gas & Auto",
    "GENERAL_MERCHANDISE": "Shopping & Merchandise",
    "RENT_AND_UTILITIES": "Utilities",
    "HOME_IMPROVEMENT": "Home Improvement",
    "MEDICAL": "Healthcare & Medical",
    "ENTERTAINMENT": "Entertainment",
    "PERSONAL_CARE": "Personal Care",
    "GENERAL_SERVICES": "Online Services",
    "GOVERNMENT_AND_NON_PROFIT": "Taxes & Fees",
    "BANK_FEES": "Service Charge & Fees",
    "LOAN_PAYMENTS": "Transfer",
    "TRANSFER_IN": "Transfer",
    "TRANSFER_OUT": "Transfer",
    "INCOME": "Income",
}


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
  return dt.date.today().isoformat()


def _safe_float(val: Any, default: float | None = 0.0) -> float | None:
  if val is None or val == "":
    return default
  try:
    f = float(val)
    if f != f or f in (float("inf"), float("-inf")):
      return default
    return f
  except (TypeError, ValueError):
    return default


def _normalize_plaid_env(env: str | None) -> str:
  e = str(env or DEFAULT_PLAID_ENV).strip().lower()
  if e in ("sandbox", "sbx", "test"):
    return "sandbox"
  return "production"


class PlaidApiError(RuntimeError):
  """Structured error from the Plaid API."""

  def __init__(
      self,
      message: str,
      *,
      status: int = 0,
      error_type: str = "",
      error_code: str = "",
      body: str = "",
  ) -> None:
    super().__init__(message)
    self.status = status
    self.error_type = error_type
    self.error_code = error_code
    self.body = body


class PlaidClient:
  """Minimal stdlib-only Plaid REST client."""

  def __init__(
      self,
      client_id: str,
      secret: str,
      *,
      env: str = DEFAULT_PLAID_ENV,
      base_url: str | None = None,
      timeout: float = DEFAULT_PLAID_TIMEOUT,
      max_retries: int = DEFAULT_PLAID_RETRIES,
      retry_backoff_sec: float = 1.0,
  ) -> None:
    self.client_id = client_id.strip()
    self.secret = secret.strip()
    self.env = _normalize_plaid_env(env)
    self.base_url = (base_url or PLAID_ENV_URLS[self.env]).rstrip("/")
    self.timeout = float(timeout)
    self.max_retries = max(0, int(max_retries))
    self.retry_backoff_sec = max(0.05, float(retry_backoff_sec))

  def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    ep = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    url = f"{self.base_url}{ep}"
    body_obj = dict(payload)
    body_obj["client_id"] = self.client_id
    body_obj["secret"] = self.secret
    raw_body = json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    last_err: PlaidApiError | None = None
    for attempt in range(self.max_retries + 1):
      req = urllib.request.Request(
          url,
          data=raw_body,
          method="POST",
          headers={
              "Content-Type": "application/json",
              "Accept": "application/json",
              "User-Agent": "MyNetWorth/1.0 (Local Personal Dashboard)",
          },
      )
      try:
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
          text = resp.read().decode("utf-8", errors="replace")
          parsed = json.loads(text) if text.strip() else {}
          return parsed if isinstance(parsed, dict) else {}
      except urllib.error.HTTPError as exc:
        err_body = ""
        try:
          err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
          pass
        err_type = ""
        err_code = ""
        detail = f"HTTP {exc.code}"
        try:
          err_json = json.loads(err_body)
          if isinstance(err_json, dict):
            err_type = str(err_json.get("error_type") or "")
            err_code = str(err_json.get("error_code") or "")
            detail = str(
                err_json.get("display_message")
                or err_json.get("error_message")
                or err_code
                or detail
            )
        except Exception:
          if err_body.strip():
            detail = err_body.strip()[:240]

        if err_code == "INVALID_API_KEYS":
          friendly = (
              f"Invalid Plaid Client ID or Secret for '{self.env}' environment. "
              "Make sure you copied the matching Production (Trial) or Sandbox secret from dashboard.plaid.com."
          )
        elif err_code == "ITEM_LOGIN_REQUIRED":
          friendly = "Bank login expired or requires re-authentication — click 'Re-link' on that institution in Step 2."
        elif err_code == "PRODUCT_NOT_READY":
          friendly = "Plaid is still preparing initial transaction history for this bank. Retry sync in ~30 seconds."
        else:
          friendly = f"Plaid {ep} ({err_code or f'HTTP {exc.code}'}): {detail}"

        api_err = PlaidApiError(
            friendly,
            status=exc.code,
            error_type=err_type,
            error_code=err_code,
            body=err_body[:400],
        )
        retryable = exc.code in (429, 500, 502, 503, 504) or err_code == "INTERNAL_SERVER_ERROR"
        if retryable and attempt < self.max_retries:
          last_err = api_err
          time.sleep(self.retry_backoff_sec * (2 ** attempt))
          continue
        raise api_err
      except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        api_err = PlaidApiError(f"Plaid network error on {ep}: {reason}")
        if attempt < self.max_retries:
          last_err = api_err
          time.sleep(self.retry_backoff_sec * (2 ** attempt))
          continue
        raise api_err
    assert last_err is not None
    raise last_err

  def create_link_token(
      self,
      *,
      client_user_id: str = "mynetworth-local-user",
      products: list[str] | None = None,
      days_requested: int = 730,
      access_token: str | None = None,
      completion_redirect_uri: str | None = None,
      url_lifetime_seconds: int = 3600,
  ) -> dict[str, Any]:
    hosted_cfg: dict[str, Any] = {"url_lifetime_seconds": int(url_lifetime_seconds)}
    if completion_redirect_uri:
      hosted_cfg["completion_redirect_uri"] = completion_redirect_uri
    body: dict[str, Any] = {
        "client_name": "MyNetWorth",
        "country_codes": ["US"],
        "language": "en",
        "user": {"client_user_id": client_user_id},
        "hosted_link": hosted_cfg,
    }
    if access_token:
      # Update mode: re-authenticate an existing Item without duplicating it
      body["access_token"] = access_token
    else:
      body["products"] = list(products or ["transactions"])
      if "transactions" in body["products"] and days_requested > 0:
        body["transactions"] = {"days_requested": int(min(730, max(30, days_requested)))}
    return self._post("/link/token/create", body)

  def get_link_token(self, link_token: str) -> dict[str, Any]:
    return self._post("/link/token/get", {"link_token": link_token})

  def exchange_public_token(self, public_token: str) -> dict[str, Any]:
    return self._post("/item/public_token/exchange", {"public_token": public_token})

  def get_accounts(self, access_token: str) -> dict[str, Any]:
    return self._post("/accounts/get", {"access_token": access_token})

  def get_balances(self, access_token: str) -> dict[str, Any]:
    return self._post("/accounts/balance/get", {"access_token": access_token})

  def get_institution_name(self, institution_id: str) -> str:
    if not institution_id:
      return ""
    try:
      res = self._post("/institutions/get_by_id", {
          "institution_id": institution_id,
          "country_codes": ["US"],
      })
      inst = res.get("institution")
      if isinstance(inst, dict) and inst.get("name"):
        return str(inst["name"]).strip()
    except PlaidApiError:
      pass
    return ""

  def sync_transactions(
      self,
      access_token: str,
      *,
      cursor: str = "",
      count: int = 500,
      max_pages: int = 40,
  ) -> dict[str, Any]:
    """Drain all paginated /transactions/sync updates starting from `cursor`.

    Automatically restarts pagination from the starting cursor if Plaid reports
    TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION.
    """
    init_cursor = str(cursor or "")
    for restart in range(3):
      cur = init_cursor
      added: list[dict[str, Any]] = []
      modified: list[dict[str, Any]] = []
      removed: list[str] = []
      accounts_latest: list[dict[str, Any]] = []
      has_more = True
      pages = 0
      restarted = False

      while has_more and pages < max_pages:
        pages += 1
        req_body: dict[str, Any] = {
            "access_token": access_token,
            "count": int(min(500, max(1, count))),
            "options": {"include_personal_finance_category": True},
        }
        if cur:
          req_body["cursor"] = cur
        try:
          res = self._post("/transactions/sync", req_body)
        except PlaidApiError as exc:
          if exc.error_code == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" and restart < 2:
            restarted = True
            break
          raise
        if isinstance(res.get("accounts"), list) and res["accounts"]:
          accounts_latest = res["accounts"]
        if isinstance(res.get("added"), list):
          added.extend(t for t in res["added"] if isinstance(t, dict))
        if isinstance(res.get("modified"), list):
          modified.extend(t for t in res["modified"] if isinstance(t, dict))
        if isinstance(res.get("removed"), list):
          for rm in res["removed"]:
            if isinstance(rm, dict) and rm.get("transaction_id"):
              removed.append(str(rm["transaction_id"]))
            elif isinstance(rm, str) and rm:
              removed.append(rm)
        cur = str(res.get("next_cursor") or cur)
        has_more = bool(res.get("has_more"))

      if not restarted:
        return {
            "added": added,
            "modified": modified,
            "removed": removed,
            "next_cursor": cur,
            "accounts": accounts_latest,
            "pages": pages,
        }
    return {
        "added": [],
        "modified": [],
        "removed": [],
        "next_cursor": init_cursor,
        "accounts": [],
        "pages": 0,
    }

  def remove_item(self, access_token: str) -> dict[str, Any]:
    return self._post("/item/remove", {"access_token": access_token})


def _classify_plaid_account(raw_acct: dict[str, Any]) -> tuple[str, str, bool]:
  """Return (account_type_label, tax_bucket, is_liability_sign_inverted)."""
  ptype = str(raw_acct.get("type") or "").strip().lower()
  sub = str(raw_acct.get("subtype") or "").strip().lower()
  name = str(raw_acct.get("name") or raw_acct.get("official_name") or "").strip()

  if ptype == "credit":
    return ("Credit Card", "liability", True)
  if ptype == "loan":
    if "mortgage" in sub or "home equity" in sub:
      return ("Mortgage", "liability", True)
    return ("Loan", "liability", True)
  if ptype == "depository":
    if sub == "hsa":
      return ("HSA", "tax_free", False)
    if sub == "cd":
      return ("Certificate of Deposit", "cash", False)
    if sub == "savings":
      return ("Savings", "cash", False)
    if sub == "checking":
      return ("Checking", "cash", False)
    return ("Cash & Banking", "cash", False)
  if ptype == "investment":
    t_lbl, bk = classify_account_type(f"{name} {sub}")
    return (t_lbl, bk, False)
  t_lbl, bk = classify_account_type(f"{name} {ptype} {sub}")
  return (t_lbl, bk, bk == "liability")


def _classify_plaid_tx(raw_tx: dict[str, Any], signed_amount: float, is_liability: bool) -> tuple[str, str]:
  """Return (vault_category, friendly_spending_category) from Plaid personal_finance_category & description."""
  pfc = raw_tx.get("personal_finance_category") if isinstance(raw_tx.get("personal_finance_category"), dict) else {}
  prim = str(pfc.get("primary") or "").strip().upper()
  det = str(pfc.get("detailed") or "").strip().upper()
  desc = str(raw_tx.get("name") or raw_tx.get("merchant_name") or "").strip()
  up = desc.upper()

  friendly = _PLAID_PFC_DETAILED_MAP.get(det) or _PLAID_PFC_PRIMARY_MAP.get(prim) or ""

  # 1. Credit card payments & account transfers
  if det == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT" or prim in ("TRANSFER_IN", "TRANSFER_OUT"):
    if prim == "TRANSFER_IN" or signed_amount > 0:
      return ("transfer_in", friendly or "Transfer")
    return ("transfer_out", friendly or "Transfer")

  if re.search(
      r"(?:ONLINE\s+BANKING\s+(?:PAYMENT|TRANSFER)|PAYMENT\s+-\s+THANK\s+YOU|AUTOPAY\s+PAYMENT|"
      r"CREDIT\s+CARD\s+PAYMENT|KEEP\s+THE\s+CHANGE|TRANSFER\s+(?:TO|FROM)\s+(?:SAV|CHK|CHECKING|SAVINGS))",
      up,
  ):
    return ("transfer_in" if signed_amount > 0 else "transfer_out", "Transfer")

  # 2. Income (paychecks, dividends, interest, tax refunds)
  if prim == "INCOME":
    if det == "INCOME_INTEREST_EARNED":
      return ("interest", "Interest")
    if det == "INCOME_DIVIDENDS":
      return ("dividend", "Dividend")
    return ("contribution", friendly or "Income")

  # 3. Fees & taxes
  if prim == "BANK_FEES":
    return ("fee", friendly or "Service Charge & Fees")
  if det == "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT":
    return ("tax", "Taxes")

  # 4. Positive inflows
  if signed_amount > 0:
    if is_liability:
      return ("refund", friendly or "Refund")
    if "INTEREST" in up:
      return ("interest", "Interest")
    return ("contribution", friendly or "Income")

  # 5. Outflows (spending)
  if prim == "LOAN_PAYMENTS" and det == "LOAN_PAYMENTS_MORTGAGE_PAYMENT":
    return ("spending", "Mortgage")
  return ("spending", friendly)


def _plaid_tx_id(raw_tx_id: str, fallback_sig: str) -> str:
  key = raw_tx_id.strip() if raw_tx_id else fallback_sig
  return "plaid_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:14]


def _reconstruct_bank_balance_history(
    acct_id: str,
    live_balance: float,
    snap_date: str,
    acct_txs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
  """Reconstruct daily balance history backwards from today's live balance using posted Plaid txs.

  Works identically for Checking/Savings (positive balance) and Credit Cards (negative balance)
  because spending is negative and inflows/payments are positive:
      balance(end of day d - 1) = balance(end of day d) - sum(tx.amount on day d).
  """
  points: list[dict[str, Any]] = [{
      "date": snap_date,
      "accountId": acct_id,
      "balance": round(live_balance, 2),
      "cash": round(live_balance, 2),
      "invested": 0.0,
      "source": "plaid_api",
  }]
  if not acct_txs:
    return points

  by_date: dict[str, float] = defaultdict(float)
  min_tx_date = snap_date
  for t in acct_txs:
    d = str(t.get("date") or "")
    if not d or d > snap_date:
      continue
    by_date[d] += float(t.get("amount") or 0.0)
    if d < min_tx_date:
      min_tx_date = d

  if min_tx_date >= snap_date:
    return points

  try:
    cur_dt = dt.date.fromisoformat(snap_date)
    start_dt = dt.date.fromisoformat(min_tx_date)
  except ValueError:
    return points

  # Cap reconstruction window at 740 days
  earliest_allowed = cur_dt - dt.timedelta(days=740)
  if start_dt < earliest_allowed:
    start_dt = earliest_allowed

  running_bal = float(live_balance)
  # Undo today's posted transactions to arrive at end-of-day yesterday
  running_bal -= by_date.get(snap_date, 0.0)
  d_iter = cur_dt - dt.timedelta(days=1)
  hist_pts: list[dict[str, Any]] = []
  while d_iter >= start_dt:
    iso = d_iter.isoformat()
    hist_pts.append({
        "date": iso,
        "accountId": acct_id,
        "balance": round(running_bal, 2),
        "source": "plaid_api",
    })
    running_bal -= by_date.get(iso, 0.0)
    d_iter -= dt.timedelta(days=1)

  hist_pts.reverse()
  hist_pts.extend(points)
  return hist_pts


def fetch_and_normalize_plaid(
    client: PlaidClient,
    items: list[dict[str, Any]],
    *,
    full_resync: bool = False,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
  """Fetch live balances & incremental/full transactions across all linked Plaid Items.

  Returns `(parsed_payload, item_updates)` where `item_updates` maps `item_id` ->
  updated cursor/metadata to persist back into `plaid_config.json`.
  """
  snap_date = _today_iso()
  accounts: dict[str, dict[str, Any]] = {}
  transactions: list[dict[str, Any]] = []
  removed_tx_ids: list[str] = []
  balance_history: list[dict[str, Any]] = []
  warnings: list[str] = []
  item_updates: dict[str, dict[str, Any]] = {}

  total_items = max(1, len(items))
  inst_names_synced: set[str] = set()

  def _prog(msg: str, done: int, total: int) -> None:
    if on_progress:
      try:
        on_progress(msg, done, total)
      except Exception:
        pass

  for idx, item in enumerate(items, start=1):
    item_id = str(item.get("itemId") or "").strip()
    access_token = str(item.get("accessToken") or "").strip()
    inst_id = str(item.get("institutionId") or "").strip()
    inst_raw = str(item.get("institutionName") or "").strip()
    if not access_token:
      continue

    if not inst_raw and inst_id:
      inst_raw = client.get_institution_name(inst_id)
    inst_name = normalize_institution_name(inst_raw or "Plaid Bank", "Plaid Bank")
    _prog(f"Syncing Plaid ({idx}/{total_items}): {inst_name} balances...", idx - 1, total_items)

    # 1. Fetch live account balances (fallback to /accounts/get if live balance fails)
    raw_accounts: list[dict[str, Any]] = []
    try:
      bal_res = client.get_balances(access_token)
      raw_accounts = [a for a in (bal_res.get("accounts") or []) if isinstance(a, dict)]
      if not inst_raw and isinstance(bal_res.get("item"), dict):
        iid = str(bal_res["item"].get("institution_id") or "")
        if iid:
          inst_id = iid
          fetched_name = client.get_institution_name(iid)
          if fetched_name:
            inst_name = normalize_institution_name(fetched_name, inst_name)
    except PlaidApiError as exc:
      if exc.error_code == "ITEM_LOGIN_REQUIRED":
        warnings.append(f"{inst_name}: {exc}")
        item_updates[item_id] = {"lastError": str(exc), "needsRelink": True}
        continue
      # Fallback to cached /accounts/get
      try:
        acc_res = client.get_accounts(access_token)
        raw_accounts = [a for a in (acc_res.get("accounts") or []) if isinstance(a, dict)]
        warnings.append(f"{inst_name} live balance fallback: {exc}")
      except PlaidApiError as exc2:
        warnings.append(f"{inst_name}: {exc2}")
        item_updates[item_id] = {"lastError": str(exc2), "needsRelink": exc2.error_code == "ITEM_LOGIN_REQUIRED"}
        continue

    # 2. Fetch transactions via /transactions/sync
    _prog(f"Syncing Plaid ({idx}/{total_items}): {inst_name} transactions...", idx - 1, total_items)
    prev_cursor = "" if full_resync else str(item.get("cursor") or "")
    is_initial_or_full = not prev_cursor
    tx_res: dict[str, Any] = {
        "added": [],
        "modified": [],
        "removed": [],
        "next_cursor": prev_cursor,
        "accounts": [],
    }
    tx_ok = False
    try:
      tx_res = client.sync_transactions(access_token, cursor=prev_cursor)
      tx_ok = True
      if not raw_accounts and tx_res.get("accounts"):
        raw_accounts = [a for a in tx_res["accounts"] if isinstance(a, dict)]
    except PlaidApiError as exc:
      warnings.append(f"{inst_name} transactions: {exc}")
      if exc.error_code == "ITEM_LOGIN_REQUIRED":
        item_updates[item_id] = {"lastError": str(exc), "needsRelink": True}
        continue

    # 3. Normalize accounts
    plaid_id_to_acct: dict[str, dict[str, Any]] = {}
    plaid_id_is_liab: dict[str, bool] = {}
    acct_summary_meta: list[dict[str, str]] = []

    for ra in raw_accounts:
      p_aid = str(ra.get("account_id") or "").strip()
      if not p_aid:
        continue
      mask = re.sub(r"\D", "", str(ra.get("mask") or ""))[-4:]
      raw_name = str(ra.get("name") or ra.get("official_name") or f"{inst_name} Account").strip()
      # Avoid duplicate last-4 suffix if name already ends with it
      display_name = raw_name
      if mask and not raw_name.endswith(mask):
        display_name = f"{raw_name} - {mask}"

      acct_type, tax_bucket, is_liab = _classify_plaid_account(ra)
      bals = ra.get("balances") if isinstance(ra.get("balances"), dict) else {}
      cur_raw = _safe_float(bals.get("current"), None)
      if cur_raw is None:
        cur_raw = _safe_float(bals.get("available"), 0.0) or 0.0
      cur_val = round(-cur_raw if is_liab else cur_raw, 2)

      aid = f"PLAID_{hashlib.sha1(p_aid.encode('utf-8')).hexdigest()[:14].upper()}"
      acct_obj: dict[str, Any] = {
          "id": aid,
          "plaidAccountId": p_aid,
          "plaidItemId": item_id,
          "number": mask or aid,
          "last4": mask,
          "maskedNumber": f"•••{mask}" if mask else _mask_acct_num(aid),
          "name": display_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": inst_name,
          "currentValue": cur_val,
          "cashValue": cur_val if tax_bucket in ("cash", "liability") else 0.0,
          "investedValue": 0.0 if tax_bucket in ("cash", "liability") else cur_val,
          "costBasis": 0.0,
          "dayGain": 0.0,
          "totalGain": 0.0,
          "asOf": snap_date,
          "txSyncPending": False,
      }
      accounts[aid] = acct_obj
      plaid_id_to_acct[p_aid] = acct_obj
      plaid_id_is_liab[p_aid] = is_liab
      acct_summary_meta.append({
          "id": aid,
          "plaidAccountId": p_aid,
          "name": display_name,
          "mask": mask,
          "type": acct_type,
      })

    inst_names_synced.add(inst_name)

    # 4. Normalize added & modified transactions (skip pending authorizations)
    txs_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_p_tx: set[str] = set()
    for raw_tx in list(tx_res.get("added") or []) + list(tx_res.get("modified") or []):
      if raw_tx.get("pending"):
        continue
      p_aid = str(raw_tx.get("account_id") or "").strip()
      acct_obj = plaid_id_to_acct.get(p_aid)
      if not acct_obj:
        continue
      iso_date = str(raw_tx.get("date") or raw_tx.get("authorized_date") or "")[:10]
      if not iso_date or len(iso_date) < 10:
        continue
      plaid_amt = _safe_float(raw_tx.get("amount"), None)
      if plaid_amt is None or abs(plaid_amt) < 1e-6:
        continue
      # Invert Plaid sign convention: Plaid +outflow / -inflow -> MyNetWorth -outflow / +inflow
      signed_amt = round(-plaid_amt, 2)
      is_liab = plaid_id_is_liab.get(p_aid, False)
      cat, friendly_cat = _classify_plaid_tx(raw_tx, signed_amt, is_liab)

      p_tx_id = str(raw_tx.get("transaction_id") or "").strip()
      merchant = str(raw_tx.get("merchant_name") or "").strip()
      full_desc = str(raw_tx.get("name") or raw_tx.get("original_description") or merchant or "").strip()
      action_lbl = merchant or full_desc or ("Deposit" if signed_amt > 0 else "Purchase")

      fallback_sig = f"plaid|{p_aid}|{iso_date}|{signed_amt:.2f}|{full_desc[:48]}"
      tid = _plaid_tx_id(p_tx_id, fallback_sig)
      if tid in seen_p_tx:
        continue
      seen_p_tx.add(tid)

      pfc = raw_tx.get("personal_finance_category") if isinstance(raw_tx.get("personal_finance_category"), dict) else {}
      tx_obj: dict[str, Any] = {
          "id": tid,
          "plaidTxId": p_tx_id,
          "date": iso_date,
          "settlementDate": iso_date,
          "accountId": acct_obj["id"],
          "accountName": acct_obj["name"],
          "action": action_lbl,
          "category": cat,
          "isSweep": False,
          "isOption": False,
          "symbol": "",
          "description": full_desc,
          "quantity": 0.0,
          "price": 0.0,
          "commission": 0.0,
          "fees": round(abs(signed_amt), 2) if cat == "fee" else 0.0,
          "accruedInterest": 0.0,
          "amount": signed_amt,
          "cashBalance": None,
          "accountTypeFlag": "Plaid",
      }
      if friendly_cat:
        tx_obj["empowerCategory"] = friendly_cat
      if pfc.get("detailed") or pfc.get("primary"):
        tx_obj["plaidCategory"] = str(pfc.get("detailed") or pfc.get("primary"))
      transactions.append(tx_obj)
      txs_by_aid[acct_obj["id"]].append(tx_obj)

    for rm_pid in tx_res.get("removed") or []:
      removed_tx_ids.append(_plaid_tx_id(str(rm_pid), ""))

    # 5. Balance history: live today point always + backwards daily history on full/initial sync!
    for p_aid, acct_obj in plaid_id_to_acct.items():
      aid = acct_obj["id"]
      if is_initial_or_full and txs_by_aid.get(aid):
        pts = _reconstruct_bank_balance_history(aid, acct_obj["currentValue"], snap_date, txs_by_aid[aid])
        balance_history.extend(pts)
      else:
        balance_history.append({
            "date": snap_date,
            "accountId": aid,
            "balance": acct_obj["currentValue"],
            "cash": acct_obj["currentValue"],
            "invested": 0.0,
            "source": "plaid_api",
        })

    upd: dict[str, Any] = {
        "institutionId": inst_id,
        "institutionName": inst_name,
        "accounts": acct_summary_meta,
        "lastSyncAt": _now_iso(),
        "lastError": None,
        "needsRelink": False,
    }
    if tx_ok and tx_res.get("next_cursor"):
      upd["cursor"] = tx_res["next_cursor"]
    item_updates[item_id] = upd
    _prog(f"Synced {inst_name} ({len(plaid_id_to_acct)} account(s))", idx, total_items)

  transactions.sort(key=lambda t: (t["date"], t["id"]))
  balance_history.sort(key=lambda b: (b["date"], b["accountId"]))
  inst_sorted = sorted(inst_names_synced)
  inst_label = ", ".join(inst_sorted) if inst_sorted else "Plaid"

  parsed: dict[str, Any] = {
      "kind": "plaid_api",
      "filename": f"Plaid Sync ({inst_label} • {snap_date})",
      "sha256": hashlib.sha256(f"plaid|{snap_date}|{len(accounts)}|{len(transactions)}".encode("utf-8")).hexdigest(),
      "sizeBytes": 0,
      "asOf": snap_date,
      "accounts": accounts,
      "positions": [],
      "transactions": transactions,
      "removedTxIds": removed_tx_ids,
      "balanceHistory": balance_history,
      "rowCount": len(transactions),
      "warnings": warnings,
      "institutions": inst_sorted,
  }
  return (parsed, item_updates)


def _extract_public_tokens_from_link_get(res: dict[str, Any]) -> list[dict[str, Any]]:
  """Parse /link/token/get response and extract all newly linked public_token entries."""
  found: list[dict[str, Any]] = []
  sessions = res.get("link_sessions")
  if not isinstance(sessions, list):
    return found
  for sess in sessions:
    if not isinstance(sess, dict):
      continue
    results = sess.get("results")
    if not isinstance(results, dict):
      continue
    adds = results.get("item_add_results")
    if not isinstance(adds, list):
      continue
    for item_res in adds:
      if not isinstance(item_res, dict):
        continue
      pt = str(item_res.get("public_token") or "").strip()
      if not pt:
        continue
      inst = item_res.get("institution") if isinstance(item_res.get("institution"), dict) else {}
      found.append({
          "public_token": pt,
          "institution_id": str(inst.get("institution_id") or "").strip(),
          "institution_name": str(inst.get("name") or "").strip(),
          "accounts": item_res.get("accounts") if isinstance(item_res.get("accounts"), list) else [],
      })
  return found


class PlaidManager:
  """Persists local 0600 Plaid config & linked items, polls Hosted Link & runs background syncs."""

  def __init__(
      self,
      config_path: Path,
      on_synced: Callable[[dict[str, Any]], tuple[dict[str, Any], int]],
      *,
      base_url: str | None = None,
      client_factory: Callable[[str, str, str], PlaidClient] | None = None,
  ) -> None:
    self.config_path = config_path.resolve()
    self._on_synced = on_synced
    self._base_url_override = base_url
    self._client_factory = client_factory
    self._lock = threading.RLock()
    self._cfg: dict[str, Any] = self._load()

    self._syncing = False
    self._sync_thread: threading.Thread | None = None
    self._sync_progress: dict[str, Any] = {"message": "", "completedItems": 0, "totalItems": 0}
    self._last_sync_summary: dict[str, Any] | None = None
    self._last_sync_error: str | None = None

    self._pending_link: dict[str, Any] | None = None
    self._link_poll_stop = threading.Event()
    self._link_poll_thread: threading.Thread | None = None

    self._auto_stop = threading.Event()
    self._auto_thread: threading.Thread | None = None
    self._next_auto_sync_at: str | None = None

  def _default_cfg(self) -> dict[str, Any]:
    return {
        "env": DEFAULT_PLAID_ENV,
        "clientId": "",
        "secret": "",
        "autoSyncHours": 6,
        "items": [],
        "lastSyncAt": None,
        "lastAccountCount": 0,
    }

  def _load(self) -> dict[str, Any]:
    base = self._default_cfg()
    if self.config_path.is_file():
      try:
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
          base.update(raw)
          if not isinstance(base.get("items"), list):
            base["items"] = []
      except Exception:
        pass
    base["env"] = _normalize_plaid_env(base.get("env"))
    return base

  def _save_locked(self) -> None:
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def _make_client_locked(self) -> PlaidClient:
    cid = str(self._cfg.get("clientId") or "").strip()
    sec = str(self._cfg.get("secret") or "").strip()
    env = _normalize_plaid_env(self._cfg.get("env"))
    if not cid or not sec:
      raise ValueError("Plaid Client ID and Secret must be configured first.")
    if self._client_factory:
      return self._client_factory(cid, sec, env)
    return PlaidClient(cid, sec, env=env, base_url=self._base_url_override)

  def public_status(self) -> dict[str, Any]:
    """Safe status for browser UI — NEVER includes secret or access_tokens!"""
    with self._lock:
      cid = str(self._cfg.get("clientId") or "")
      sec = str(self._cfg.get("secret") or "")
      configured = bool(cid and sec)
      items_pub: list[dict[str, Any]] = []
      insts: list[str] = []
      total_accts = 0
      for it in self._cfg.get("items") or []:
        if not isinstance(it, dict):
          continue
        inm = str(it.get("institutionName") or "Bank").strip()
        accts = it.get("accounts") if isinstance(it.get("accounts"), list) else []
        total_accts += len(accts)
        if inm and inm not in insts:
          insts.append(inm)
        items_pub.append({
            "itemId": str(it.get("itemId") or ""),
            "institutionId": str(it.get("institutionId") or ""),
            "institutionName": inm,
            "accountCount": len(accts),
            "accounts": accts,
            "linkedAt": it.get("linkedAt"),
            "lastSyncAt": it.get("lastSyncAt"),
            "lastError": it.get("lastError"),
            "needsRelink": bool(it.get("needsRelink")),
        })
      pend = self._pending_link
      pending_pub = None
      if pend:
        pending_pub = {
            "active": True,
            "hostedLinkUrl": pend.get("hostedLinkUrl"),
            "startedAt": pend.get("startedAt"),
            "mode": pend.get("mode", "new"),
            "institutionName": pend.get("institutionName", ""),
        }
      return {
          "configured": configured,
          "env": _normalize_plaid_env(self._cfg.get("env")),
          "clientId": cid,
          "hasSecret": bool(sec),
          "autoSyncHours": int(self._cfg.get("autoSyncHours") or 0),
          "items": items_pub,
          "linkedItemsCount": len(items_pub),
          "connectedInstitutions": sorted(insts),
          "connectedAccountsCount": max(total_accts, int(self._cfg.get("lastAccountCount") or 0)) if items_pub else 0,
          "lastSyncAt": self._cfg.get("lastSyncAt"),
          "nextAutoSyncAt": self._next_auto_sync_at,
          "syncing": bool(self._syncing),
          "syncProgress": dict(self._sync_progress),
          "lastSyncSummary": self._last_sync_summary,
          "lastSyncError": self._last_sync_error,
          "pendingLink": pending_pub,
      }

  def configure(
      self,
      *,
      client_id: str | None = None,
      secret: str | None = None,
      env: str | None = None,
      auto_sync_hours: int | None = None,
  ) -> dict[str, Any]:
    with self._lock:
      new_env = _normalize_plaid_env(env) if env is not None else _normalize_plaid_env(self._cfg.get("env"))
      new_cid = str(client_id).strip() if client_id is not None else str(self._cfg.get("clientId") or "")
      new_sec = str(secret).strip() if (secret is not None and str(secret).strip()) else str(self._cfg.get("secret") or "")
      creds_changed = (
          new_env != _normalize_plaid_env(self._cfg.get("env"))
          or new_cid != str(self._cfg.get("clientId") or "")
          or (secret is not None and bool(str(secret).strip()))
      )
      if not new_cid or not new_sec:
        raise ValueError("Both Plaid Client ID and Secret are required.")
      if self._client_factory:
        probe_client = self._client_factory(new_cid, new_sec, new_env)
      else:
        probe_client = PlaidClient(new_cid, new_sec, env=new_env, base_url=self._base_url_override)

    # Verify credentials against Plaid BEFORE saving to disk whenever keys/env changed
    if creds_changed:
      try:
        probe_client._post("/institutions/get_by_id", {"institution_id": "ins_1", "country_codes": ["US"]})
      except PlaidApiError as exc:
        if exc.error_code in ("INVALID_API_KEYS", "INVALID_FIELD", "UNAUTHORIZED_ENVIRONMENT") or exc.status in (401, 403):
          raise

    with self._lock:
      self._cfg["env"] = new_env
      self._cfg["clientId"] = new_cid
      self._cfg["secret"] = new_sec
      if auto_sync_hours is not None:
        self._cfg["autoSyncHours"] = max(0, min(168, int(auto_sync_hours)))
      self._save_locked()
    self._schedule_next_auto_sync()
    return self.public_status()

  def start_hosted_link(
      self,
      *,
      relink_item_id: str | None = None,
      completion_redirect_uri: str | None = None,
  ) -> dict[str, Any]:
    """Create a Plaid Hosted Link URL and start background polling of /link/token/get."""
    with self._lock:
      client = self._make_client_locked()
      access_token: str | None = None
      inst_name = ""
      mode = "new"
      if relink_item_id:
        for it in self._cfg.get("items") or []:
          if isinstance(it, dict) and it.get("itemId") == relink_item_id:
            access_token = str(it.get("accessToken") or "")
            inst_name = str(it.get("institutionName") or "")
            mode = "update"
            break
        if not access_token:
          raise ValueError(f"Plaid item not found: {relink_item_id}")

    res = client.create_link_token(
        access_token=access_token,
        completion_redirect_uri=completion_redirect_uri,
    )
    link_token = str(res.get("link_token") or "").strip()
    hosted_url = str(res.get("hosted_link_url") or "").strip()
    if not link_token or not hosted_url:
      raise PlaidApiError("Plaid did not return a hosted_link_url. Ensure Hosted Link is enabled for your Plaid app.")

    with self._lock:
      self._pending_link = {
          "linkToken": link_token,
          "hostedLinkUrl": hosted_url,
          "startedAt": _now_iso(),
          "startedMonotonic": time.monotonic(),
          "mode": mode,
          "relinkItemId": relink_item_id or "",
          "institutionName": inst_name,
      }
      self._last_sync_error = None
    self._ensure_link_poller()
    return {
        "hostedLinkUrl": hosted_url,
        "linkToken": link_token,
        "plaid": self.public_status(),
    }

  def _ensure_link_poller(self) -> None:
    with self._lock:
      if self._link_poll_thread and self._link_poll_thread.is_alive():
        return
      self._link_poll_stop.clear()
      self._link_poll_thread = threading.Thread(
          target=self._link_poll_loop,
          name="mynetworth-plaid-link-poll",
          daemon=True,
      )
      self._link_poll_thread.start()

  def _link_poll_loop(self) -> None:
    while not self._link_poll_stop.wait(3.0):
      with self._lock:
        pend = dict(self._pending_link) if self._pending_link else None
      if not pend:
        return
      if time.monotonic() - float(pend.get("startedMonotonic") or 0.0) > PLAID_LINK_POLL_WINDOW_SEC:
        with self._lock:
          self._pending_link = None
        return
      try:
        completed = self.poll_pending_link(auto_sync=True)
        if completed.get("completed"):
          return
      except Exception:
        # Keep polling silently on transient network glitches until window expires
        pass

  def poll_pending_link(self, *, auto_sync: bool = True) -> dict[str, Any]:
    """Query /link/token/get for the active Hosted Link session and exchange any public_token."""
    with self._lock:
      pend = dict(self._pending_link) if self._pending_link else None
      if not pend:
        return {"completed": False, "linkedItems": [], "plaid": self.public_status()}
      client = self._make_client_locked()

    res = client.get_link_token(str(pend["linkToken"]))
    mode = str(pend.get("mode") or "new")
    relink_id = str(pend.get("relinkItemId") or "")

    # In update mode, check if any link_session finished cleanly
    if mode == "update" and relink_id:
      sessions = res.get("link_sessions") or []
      finished = any(isinstance(s, dict) and s.get("finished_at") for s in sessions)
      if finished:
        with self._lock:
          for it in self._cfg.get("items") or []:
            if isinstance(it, dict) and it.get("itemId") == relink_id:
              it["needsRelink"] = False
              it["lastError"] = None
          self._pending_link = None
          self._save_locked()
        if auto_sync:
          self.start_sync_async()
        return {"completed": True, "linkedItems": [relink_id], "plaid": self.public_status()}
      return {"completed": False, "linkedItems": [], "plaid": self.public_status()}

    tokens = _extract_public_tokens_from_link_get(res)
    if not tokens:
      return {"completed": False, "linkedItems": [], "plaid": self.public_status()}

    linked_ids: list[str] = []
    for tok in tokens:
      exch = client.exchange_public_token(tok["public_token"])
      access_token = str(exch.get("access_token") or "").strip()
      item_id = str(exch.get("item_id") or "").strip()
      if not access_token or not item_id:
        continue
      inst_id = tok.get("institution_id") or ""
      inst_name = tok.get("institution_name") or (client.get_institution_name(inst_id) if inst_id else "") or "Bank"
      inst_name = normalize_institution_name(inst_name, inst_name)

      with self._lock:
        items = list(self._cfg.get("items") or [])
        # Deduplicate if user re-linked same itemId or same institutionId
        replaced = False
        new_item = {
            "itemId": item_id,
            "institutionId": inst_id,
            "institutionName": inst_name,
            "accessToken": access_token,
            "cursor": "",
            "accounts": tok.get("accounts") or [],
            "linkedAt": _now_iso(),
            "lastSyncAt": None,
            "lastError": None,
            "needsRelink": False,
        }
        for i, existing in enumerate(items):
          if isinstance(existing, dict) and (
              existing.get("itemId") == item_id
              or (inst_id and existing.get("institutionId") == inst_id)
          ):
            items[i] = new_item
            replaced = True
            break
        if not replaced:
          items.append(new_item)
        self._cfg["items"] = items
        self._save_locked()
      linked_ids.append(item_id)

    if linked_ids:
      with self._lock:
        self._pending_link = None
      if auto_sync:
        self.start_sync_async(full_resync=True)
      return {"completed": True, "linkedItems": linked_ids, "plaid": self.public_status()}
    return {"completed": False, "linkedItems": [], "plaid": self.public_status()}

  def sync_now(self, *, full_resync: bool = False) -> tuple[dict[str, Any], int]:
    """Synchronously fetch all linked Plaid Items and merge into the vault."""
    with self._lock:
      if self._syncing:
        raise ValueError("A Plaid sync is already running in the background.")
      items = [dict(it) for it in (self._cfg.get("items") or []) if isinstance(it, dict)]
      if not items:
        raise ValueError("No Plaid bank accounts linked yet. Complete Step 2 first.")
      client = self._make_client_locked()
      self._syncing = True
      self._last_sync_error = None
      self._sync_progress = {
          "message": f"Starting Plaid sync ({len(items)} institution(s))...",
          "completedItems": 0,
          "totalItems": len(items),
      }

    def _on_prog(msg: str, done: int, total: int) -> None:
      with self._lock:
        self._sync_progress = {
            "message": msg,
            "completedItems": done,
            "totalItems": total,
        }

    try:
      parsed, item_updates = fetch_and_normalize_plaid(
          client,
          items,
          full_resync=full_resync,
          on_progress=_on_prog,
      )
      _on_prog("Merging Plaid transactions & balances into vault...", len(items), len(items))
      merge_summary, rev = self._on_synced(parsed)
      summary = {
          "accountCount": len(parsed.get("accounts") or {}),
          "transactionCount": len(parsed.get("transactions") or []),
          "removedCount": len(parsed.get("removedTxIds") or []),
          "added": merge_summary.get("added", 0),
          "accountsLinked": merge_summary.get("accountsLinked", 0),
          "crossSourceDedup": merge_summary.get("crossSourceDedup", 0),
          "institutions": parsed.get("institutions") or [],
          "warnings": parsed.get("warnings") or [],
          "syncedAt": _now_iso(),
      }
      with self._lock:
        for it in self._cfg.get("items") or []:
          if isinstance(it, dict) and it.get("itemId") in item_updates:
            it.update(item_updates[it["itemId"]])
        self._cfg["lastSyncAt"] = summary["syncedAt"]
        self._cfg["lastAccountCount"] = summary["accountCount"]
        self._last_sync_summary = summary
        self._last_sync_error = None
        self._save_locked()
      return (summary, rev)
    except Exception as exc:
      with self._lock:
        self._last_sync_error = str(exc)
      raise
    finally:
      with self._lock:
        self._syncing = False
        self._sync_progress = {"message": "", "completedItems": 0, "totalItems": 0}
      self._schedule_next_auto_sync()

  def start_sync_async(self, *, full_resync: bool = False) -> tuple[bool, dict[str, Any]]:
    """Launch a non-blocking background Plaid sync (returns immediately)."""
    with self._lock:
      if self._syncing:
        return (False, self.public_status())
      items = [it for it in (self._cfg.get("items") or []) if isinstance(it, dict)]
      if not items:
        raise ValueError("No Plaid bank accounts linked yet. Complete Step 2 first.")
      # Validate credentials early before spawning thread
      self._make_client_locked()

    def _runner() -> None:
      try:
        self.sync_now(full_resync=full_resync)
      except Exception:
        pass

    t = threading.Thread(target=_runner, name="mynetworth-plaid-sync", daemon=True)
    with self._lock:
      self._sync_thread = t
    t.start()
    # Brief yield so _syncing=True is visible on return
    time.sleep(0.02)
    return (True, self.public_status())

  def reset_item_cursor(self, item_id: str) -> None:
    """Clear stored /transactions/sync cursor for an item (e.g. after single-account clear)."""
    if not item_id:
      return
    with self._lock:
      changed = False
      for it in self._cfg.get("items") or []:
        if isinstance(it, dict) and it.get("itemId") == item_id and it.get("cursor"):
          it["cursor"] = ""
          changed = True
      if changed:
        self._save_locked()

  def remove_item(self, item_id: str) -> dict[str, Any]:
    target_token = ""
    with self._lock:
      items = list(self._cfg.get("items") or [])
      rem: list[dict[str, Any]] = []
      for it in items:
        if isinstance(it, dict) and it.get("itemId") == item_id:
          target_token = str(it.get("accessToken") or "")
        else:
          rem.append(it)
      if not target_token and len(rem) == len(items):
        raise ValueError(f"Plaid item not found: {item_id}")
      self._cfg["items"] = rem
      self._save_locked()
      client = self._make_client_locked() if (self._cfg.get("clientId") and self._cfg.get("secret")) else None

    if target_token and client:
      try:
        client.remove_item(target_token)
      except PlaidApiError:
        pass
    return self.public_status()

  def disconnect(self) -> dict[str, Any]:
    with self._lock:
      self._pending_link = None
      self._last_sync_error = None
      self._last_sync_summary = None
      self._cfg = self._default_cfg()
      if self.config_path.is_file():
        try:
          self.config_path.unlink()
        except OSError:
          pass
      self._next_auto_sync_at = None
    return self.public_status()

  def export_raw_config(self) -> dict[str, Any] | None:
    """Return full local Plaid config (including secret & linked item tokens) for local device backup."""
    with self._lock:
      if not (self._cfg.get("clientId") and self._cfg.get("secret")) and not (self._cfg.get("items") or []):
        return None
      return json.loads(json.dumps(self._cfg))

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    """Restore local Plaid config (0600) & linked items from a full device backup bundle."""
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid plaidConfig object.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      base["env"] = _normalize_plaid_env(base.get("env"))
      if not isinstance(base.get("items"), list):
        base["items"] = []
      self._cfg = base
      self._pending_link = None
      self._last_sync_error = None
      self._save_locked()
    self._schedule_next_auto_sync()
    return self.public_status()

  def _schedule_next_auto_sync(self) -> None:
    with self._lock:
      hrs = int(self._cfg.get("autoSyncHours") or 0)
      has_items = bool(self._cfg.get("items"))
      if hrs > 0 and has_items and self._cfg.get("clientId") and self._cfg.get("secret"):
        nxt = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hrs)
        self._next_auto_sync_at = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
      else:
        self._next_auto_sync_at = None

  def start_auto_sync(self) -> None:
    with self._lock:
      if self._auto_thread and self._auto_thread.is_alive():
        return
      self._auto_stop.clear()
      self._schedule_next_auto_sync()
      self._auto_thread = threading.Thread(
          target=self._auto_sync_loop,
          name="mynetworth-plaid-autosync",
          daemon=True,
      )
      self._auto_thread.start()

  def stop_auto_sync(self) -> None:
    self._auto_stop.set()
    self._link_poll_stop.set()

  def _auto_sync_loop(self) -> None:
    while not self._auto_stop.wait(60.0):
      with self._lock:
        hrs = int(self._cfg.get("autoSyncHours") or 0)
        has_items = bool(self._cfg.get("items"))
        nxt = self._next_auto_sync_at
        busy = self._syncing
      if hrs <= 0 or not has_items or busy or not nxt:
        continue
      try:
        nxt_dt = dt.datetime.fromisoformat(nxt.replace("Z", "+00:00"))
        if dt.datetime.now(dt.timezone.utc) >= nxt_dt:
          self.sync_now(full_resync=False)
      except Exception:
        self._schedule_next_auto_sync()
