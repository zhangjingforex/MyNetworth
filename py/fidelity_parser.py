"""Fidelity CSV & PDF Statement parsers + deterministic vault merger (stdlib-only).

Supports:
  1. Fidelity Portfolio Positions CSV (`Portfolio_Positions_*.csv`)
  2. Fidelity Activity & Orders History CSV (`Accounts_History*.csv`, `History_for_Account_*.csv`)
  3. Fidelity / Custom Balances History CSV (`Balances*.csv`, `Account_Balances*.csv`)
  4. Fidelity Monthly Consolidated & Single-Account Statement PDFs via `pdftotext -layout`
"""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
import datetime as dt
import hashlib
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable

EMPOWER_PARSER_VERSION = 2

from py.io_utils import write_bytes_atomic
from py.fidelity_cd import is_trimmable_core_cash
from py.state_schema import (
    MONEY_MARKET_SYMBOLS,
    OPTION_SYMBOL_RE,
    classify_account_type,
    classify_asset_class,
    compute_holdings_signature,
    empty_vault,
    is_cd_position,
)

MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DATE_MDY_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DATE_MON_D_Y_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)[-.\s]+(\d{1,2})(?:,)?[-.\s]+(\d{4})\b",
    re.IGNORECASE,
)
_DATE_MON_Y_RE = re.compile(
    r"^\s*(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)[-.\s,]+(\d{4})\s*$",
    re.IGNORECASE,
)
_DATE_YM_RE = re.compile(r"^\s*(\d{4})-(\d{1,2})\s*$")
_MONEY_TOKEN_RE = re.compile(r"(?:\(?[+-]?\$?\d[\d,]*(?:\.\d{2})?\)?)")
_ACCT_NUM_FROM_FILE_RE = re.compile(r"(?:Account[_-]?|Acct[_-]?)([A-Z0-9]{4,14})", re.IGNORECASE)


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
  return dt.date.today().isoformat()


def _sha256_bytes(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()


def parse_number(raw: Any) -> float | None:
  """Parse currency, signed, parenthesized-negative, or percent numbers."""
  if raw is None:
    return None
  s = str(raw).strip()
  if not s or s in ("--", "-", "N/A", "n/a", "null", "None"):
    return None
  neg = False
  if s.startswith("(") and s.endswith(")"):
    neg = True
    s = s[1:-1].strip()
  s = s.replace("$", "").replace(",", "").replace("%", "").replace(" ", "")
  if not s:
    return None
  try:
    val = float(s)
  except ValueError:
    return None
  if neg:
    val = -abs(val)
  return val


def parse_date_iso(raw: Any) -> str:
  """Parse MM/DD/YYYY, YYYY-MM-DD, or Mon-DD-YYYY into YYYY-MM-DD."""
  s = str(raw or "").strip()
  if not s or len(s) > 48:
    return ""
  m = _DATE_ISO_RE.search(s)
  if m:
    yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1970 <= yr <= 2100 and 1 <= mo <= 12 and 1 <= dy <= 31:
      return f"{yr:04d}-{mo:02d}-{dy:02d}"
  m = _DATE_MDY_RE.search(s)
  if m:
    mo, dy, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if yr < 100:
      yr += 1900 if yr >= 70 else 2000
    if 1970 <= yr <= 2100 and 1 <= mo <= 12 and 1 <= dy <= 31:
      return f"{yr:04d}-{mo:02d}-{dy:02d}"
  m = _DATE_MON_D_Y_RE.search(s)
  if m:
    mo = MONTH_MAP.get(m.group(1).lower(), 0)
    dy, yr = int(m.group(2)), int(m.group(3))
    if mo and 1970 <= yr <= 2100 and 1 <= dy <= 31:
      return f"{yr:04d}-{mo:02d}-{dy:02d}"
  m = _DATE_MON_Y_RE.match(s)
  if m:
    mo = MONTH_MAP.get(m.group(1).lower(), 0)
    yr = int(m.group(2))
    if mo and 1970 <= yr <= 2100:
      return f"{yr:04d}-{mo:02d}-01"
  m = _DATE_YM_RE.match(s)
  if m:
    yr, mo = int(m.group(1)), int(m.group(2))
    if 1970 <= yr <= 2100 and 1 <= mo <= 12:
      return f"{yr:04d}-{mo:02d}-01"
  return ""


_MASKED_NAME_RE = re.compile(r"^[X*\u2022]{3,}[A-Za-z0-9._-]{0,6}$", re.IGNORECASE)
_EMP_LAST4_RE = re.compile(r"(?:ending\s+in|[-–—#])\s*(\d{4})\b", re.IGNORECASE)
_FULL_ACCT_NUM_RE = re.compile(r"\b([A-Z]\d{6,10}|\d{7,10})\b")


def _extract_account_hint(account_name: str, explicit_num: str = "") -> tuple[str, str]:
  """Return (full_account_number, last4_digits) from explicit number or Empower/Fidelity account name."""
  num = (explicit_num or "").strip()
  if num:
    m4 = re.search(r"(\d{4})$", num)
    return (num, m4.group(1) if m4 else "")
  name = (account_name or "").strip()
  m_full = _FULL_ACCT_NUM_RE.search(name)
  if m_full:
    found = m_full.group(1)
    return (found, found[-4:] if found[-4:].isdigit() else "")
  m4 = _EMP_LAST4_RE.search(name)
  if m4:
    return ("", m4.group(1))
  return ("", "")


def _extract_last4_from_acct(acct: dict[str, Any]) -> str:
  """Extract unambiguous 4 trailing digits from an account dict if available."""
  l4 = str(acct.get("last4") or "").strip()
  if re.fullmatch(r"\d{4}", l4):
    return l4
  for field in ("maskedNumber", "number", "name"):
    s = str(acct.get(field) or "").strip()
    if not s:
      continue
    # Avoid matching 3-digit masks like "****.596"
    m = re.search(r"(?<![.\d])(\d{4})(?!\d)", s[-12:])
    if m:
      return m.group(1)
  return ""


def _clean_empower_account_name(raw_name: str) -> str:
  """Clean Empower export punctuation artifacts like '( )' or stray '('."""
  s = re.sub(r"\(\s*\)", "", (raw_name or "").strip())
  s = re.sub(r"\s+\(\s*(?=[-–—])", " ", s)
  s = re.sub(r"\s{2,}", " ", s)
  s = re.sub(r"\s*-\s*$", "", s).strip()
  return s or (raw_name or "Empower Account").strip()


def _is_masked_acct_name(name: str) -> bool:
  s = (name or "").strip()
  return bool(s and _MASKED_NAME_RE.match(s))


def normalize_account_id(account_number: str, account_name: str = "", *, last4: str = "") -> str:
  """Create a stable, collision-safe account identifier."""
  num = re.sub(r"[^A-Za-z0-9_-]", "", (account_number or "").strip().upper())
  if num:
    return num
  raw_name = (account_name or "FIDELITY").strip()
  name_slug = re.sub(r"[^A-Za-z0-9]+", "_", raw_name.upper()).strip("_")
  if not name_slug:
    return "FIDELITY_MAIN"
  if len(name_slug) <= 28:
    return name_slug
  h = hashlib.sha1(raw_name.lower().encode("utf-8")).hexdigest()[:6].upper()
  if last4 and re.fullmatch(r"\d{4}", last4):
    return f"{name_slug[:17].rstrip('_')}_{last4}_{h[:4]}"
  return f"{name_slug[:21].rstrip('_')}_{h}"


def mask_account_number(account_number: str) -> str:
  s = (account_number or "").strip()
  if len(s) <= 4:
    return s
  return f"•••{s[-4:]}"


def _read_csv_table(text: str) -> list[list[str]]:
  clean = text.lstrip("\ufeff")
  reader = csv.reader(io.StringIO(clean))
  return [row for row in reader]


def _find_header_row(table: list[list[str]], required_groups: list[tuple[str, ...]]) -> int:
  for idx in range(min(len(table), 40)):
    cols = [c.strip().lower() for c in table[idx]]
    if not any(cols):
      continue
    ok = True
    for group in required_groups:
      if not any(any(col == name or col.startswith(name + " ") for name in group) for col in cols):
        ok = False
        break
    if ok:
      return idx
  return -1


def _col_index(headers: list[str], *candidates: str) -> int:
  for name in candidates:
    for idx, col in enumerate(headers):
      if col == name:
        return idx
  for name in candidates:
    for idx, col in enumerate(headers):
      if col.startswith(name + " ") or col.startswith(name + "("):
        return idx
  for name in candidates:
    for idx, col in enumerate(headers):
      if name in col:
        return idx
  return -1


def _cell(row: list[str], idx: int) -> str:
  if idx < 0 or idx >= len(row):
    return ""
  return (row[idx] or "").strip()


def _is_wide_balances_table(table: list[list[str]]) -> int:
  """Return header row index if CSV is a wide pivot table (Date, Acct1, Acct2, ..., Net Worth)."""
  for idx in range(min(len(table), 25)):
    cols = [c.strip().lower() for c in table[idx]]
    if len(cols) < 3:
      continue
    if cols[0] not in ("date", "as of date", "month", "period", "day"):
      continue
    non_empty = [c for c in cols[1:] if c]
    if len(non_empty) < 2:
      continue
    # Exclude transaction / position tables
    if any(k in cols for k in ("action", "amount", "amount ($)", "category", "symbol", "ticker", "description")):
      continue
    # Verify at least one of the next 10 rows starts with a date and has numeric columns
    for row in table[idx + 1:idx + 12]:
      if not row or len(row) < 3:
        continue
      if parse_date_iso(row[0]):
        num_cnt = sum(1 for cell in row[1:] if parse_number(cell) is not None)
        if num_cnt >= 2:
          return idx
  return -1


def detect_file_kind(filename: str, raw_bytes: bytes) -> str:
  """Identify Fidelity or Empower CSV/PDF export kind."""
  fname_low = (filename or "").lower()
  if raw_bytes.lstrip().startswith(b"%PDF") or fname_low.endswith(".pdf"):
    return "statement_pdf"
  try:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
  except Exception:
    return "unknown"
  table = _read_csv_table(text[:65536])
  if _find_header_row(table, [("symbol", "ticker"), ("current value", "market value", "value")]) >= 0:
    return "positions_csv"
  if _find_header_row(table, [("run date", "trade date", "date"), ("action", "transaction", "activity")]) >= 0:
    return "activity_csv"
  # Empower Personal Dashboard Transactions CSV: Date, Account, Description, Category, Tags, Amount
  if _find_header_row(table, [("date",), ("account", "account name"), ("amount",), ("category", "description", "tags")]) >= 0:
    return "empower_transactions_csv"
  # Native Bank of America Credit Card CSV: Posted Date, Reference Number, Payee, Address, Amount
  if _find_header_row(table, [("posted date",), ("payee",), ("amount",)]) >= 0:
    return "bofa_card_csv"
  # Native Bank of America Checking/Savings CSV: Date, Description, Amount, Running Bal.
  if _find_header_row(table, [("date",), ("description",), ("amount",), ("running bal.", "running bal", "running balance")]) >= 0:
    return "bofa_bank_csv"
  # Native Citi Bank / Credit Card CSV: Status, Date, Description, Debit, Credit
  if _find_header_row(table, [("date",), ("description",), ("debit",), ("credit",)]) >= 0:
    return "citi_csv"
  # Wide multi-column Net Worth / Account Balances history CSV (e.g., Empower Net Worth export)
  if _is_wide_balances_table(table) >= 0:
    return "empower_balances_wide_csv"
  if _find_header_row(table, [("date", "as of date", "month"), ("balance", "ending value", "ending balance", "account value", "net worth", "total value", "value")]) >= 0:
    return "balances_csv"
  if "position" in fname_low:
    return "positions_csv"
  if "history" in fname_low or "activity" in fname_low:
    return "activity_csv"
  if "balance" in fname_low or "net worth" in fname_low or "net_worth" in fname_low or "networth" in fname_low:
    return "balances_csv"
  return "unknown"


def _extract_positions_snapshot_date(table: list[list[str]], filename: str) -> str:
  # Check Fidelity footer ("Date downloaded Dec-21-2026 4:15 p.m ET")
  for row in reversed(table[-25:]):
    joined = " ".join(c for c in row if c)
    if "date downloaded" in joined.lower() or "as of" in joined.lower():
      iso = parse_date_iso(joined)
      if iso:
        return iso
  # Check filename ("Portfolio_Positions_Dec-21-2026.csv")
  iso = parse_date_iso(filename)
  if iso:
    return iso
  return _today_iso()


def parse_positions_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse a Fidelity Portfolio Positions CSV export."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(
      table,
      [("symbol", "ticker"), ("current value", "market value", "value")],
  )
  if hdr_idx < 0:
    raise ValueError("Not a valid Fidelity Positions CSV (missing Symbol and Current Value headers).")

  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_acct_num = _col_index(hdr, "account number", "account #")
  i_acct_name = _col_index(hdr, "account name", "account")
  i_sym = _col_index(hdr, "symbol", "ticker")
  i_desc = _col_index(hdr, "description", "security description", "name")
  i_qty = _col_index(hdr, "quantity", "shares", "qty")
  i_last = _col_index(hdr, "last price", "price")
  i_last_chg = _col_index(hdr, "last price change")
  i_val = _col_index(hdr, "current value", "market value", "value")
  i_day_gl = _col_index(hdr, "today's gain/loss dollar", "day gain/loss dollar", "today's gain/loss $")
  i_day_pct = _col_index(hdr, "today's gain/loss percent", "day gain/loss percent", "today's gain/loss %")
  i_tot_gl = _col_index(hdr, "total gain/loss dollar", "unrealized gain/loss", "total gain/loss $")
  i_tot_pct = _col_index(hdr, "total gain/loss percent", "total gain/loss %")
  i_pct_acct = _col_index(hdr, "percent of account", "% of account")
  i_cost = _col_index(hdr, "cost basis total", "cost basis")
  i_avg_cost = _col_index(hdr, "average cost basis", "avg cost")
  i_type = _col_index(hdr, "type")

  snap_date = _extract_positions_snapshot_date(table, filename)
  file_acct_hint = ""
  m_file = _ACCT_NUM_FROM_FILE_RE.search(filename or "")
  if m_file:
    file_acct_hint = m_file.group(1)

  accounts: dict[str, dict[str, Any]] = {}
  positions: list[dict[str, Any]] = []

  def _cell(row: list[str], idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""

  for row in table[hdr_idx + 1:]:
    if not row or len(row) < 3:
      continue
    first = (row[0] or "").strip()
    if first.startswith('"') or first.lower().startswith("the data and information") or first.lower().startswith("date downloaded"):
      break

    acct_num = _cell(row, i_acct_num) or file_acct_hint
    acct_name = _cell(row, i_acct_name) or (f"Fidelity {acct_num}" if acct_num else "Fidelity Account")
    raw_sym = _cell(row, i_sym)
    desc = _cell(row, i_desc)
    cur_val = parse_number(_cell(row, i_val))
    qty = parse_number(_cell(row, i_qty))

    if not raw_sym and not desc:
      continue
    if raw_sym.lower().startswith("account total") or desc.lower().startswith("account total"):
      continue
    if cur_val is None and qty is None:
      continue

    is_pending = "pending activity" in raw_sym.lower() or "pending activity" in desc.lower()
    is_core_cash = raw_sym.endswith("**") or is_pending
    clean_sym = "PENDING" if is_pending else re.sub(r"\*+$", "", raw_sym).strip().upper()
    if not clean_sym:
      clean_sym = "CASH"
      is_core_cash = True
    if clean_sym in MONEY_MARKET_SYMBOLS or clean_sym.startswith("FDIC"):
      is_core_cash = True

    last_px = parse_number(_cell(row, i_last))
    last_chg = parse_number(_cell(row, i_last_chg))
    day_gl = parse_number(_cell(row, i_day_gl)) or 0.0
    day_pct = parse_number(_cell(row, i_day_pct))
    tot_gl = parse_number(_cell(row, i_tot_gl))
    tot_pct = parse_number(_cell(row, i_tot_pct))
    pct_acct = parse_number(_cell(row, i_pct_acct))
    cost_basis = parse_number(_cell(row, i_cost))
    avg_cost = parse_number(_cell(row, i_avg_cost))
    pos_type = _cell(row, i_type) or "Cash"

    is_cd = is_cd_position(clean_sym, desc, pos_type)
    if cur_val is None:
      cur_val = (qty or 0.0) * (last_px or 1.0)
    if is_core_cash:
      if qty is None:
        qty = cur_val
      if last_px is None:
        last_px = 1.0
      if cost_basis is None:
        cost_basis = cur_val
      if tot_gl is None:
        tot_gl = 0.0
    elif is_cd:
      cost_basis = cur_val
      avg_cost = last_px if (last_px is not None and last_px > 0.0) else 1.0
      tot_gl = 0.0
      tot_pct = 0.0
      day_gl = 0.0
      day_pct = 0.0
    else:
      if cost_basis is None and tot_gl is not None:
        cost_basis = cur_val - tot_gl
      if tot_gl is None and cost_basis is not None:
        tot_gl = cur_val - cost_basis
      if avg_cost is None and cost_basis is not None and qty and abs(qty) > 1e-8:
        avg_cost = cost_basis / qty
      if tot_pct is None and cost_basis and abs(cost_basis) > 1e-6 and tot_gl is not None:
        tot_pct = (tot_gl / abs(cost_basis)) * 100.0

    acct_id = normalize_account_id(acct_num, acct_name)
    acct_type, tax_bucket = classify_account_type(acct_name, acct_num)
    asset_class = "Cash & Core" if is_core_cash else classify_asset_class(clean_sym, desc, pos_type)

    if acct_id not in accounts:
      accounts[acct_id] = {
          "id": acct_id,
          "number": acct_num or acct_id,
          "maskedNumber": mask_account_number(acct_num or acct_id),
          "name": acct_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": "Fidelity",
          "currentValue": 0.0,
          "cashValue": 0.0,
          "investedValue": 0.0,
          "costBasis": 0.0,
          "dayGain": 0.0,
          "dayGainSource": "broker",
          "totalGain": 0.0,
          "asOf": snap_date,
      }

    acct = accounts[acct_id]
    acct["currentValue"] = round(acct["currentValue"] + cur_val, 2)
    if is_core_cash or asset_class == "Cash & Core":
      acct["cashValue"] = round(acct["cashValue"] + cur_val, 2)
    else:
      acct["investedValue"] = round(acct["investedValue"] + cur_val, 2)
    acct["costBasis"] = round(acct["costBasis"] + (cost_basis if cost_basis is not None else cur_val), 2)
    acct["dayGain"] = round(acct["dayGain"] + day_gl, 2)
    acct["totalGain"] = round(acct["totalGain"] + (tot_gl or 0.0), 2)

    positions.append({
        "accountId": acct_id,
        "accountName": acct_name,
        "symbol": clean_sym,
        "description": desc or clean_sym,
        "quantity": round(qty, 6) if qty is not None else 0.0,
        "lastPrice": round(last_px, 4) if last_px is not None else 0.0,
        "lastPriceChange": round(last_chg, 4) if last_chg is not None else 0.0,
        "currentValue": round(cur_val, 2),
        "csvBrokerPrice": round(last_px, 4) if last_px is not None else 0.0,
        "csvBrokerDayGain": round(day_gl, 2),
        "dayGain": round(day_gl, 2),
        "dayGainPct": round(day_pct, 2) if day_pct is not None else 0.0,
        "dayGainSource": "broker",
        "totalGain": round(tot_gl, 2) if tot_gl is not None else 0.0,
        "totalGainPct": round(tot_pct, 2) if tot_pct is not None else 0.0,
        "percentOfAccount": round(pct_acct, 2) if pct_acct is not None else None,
        "costBasis": round(cost_basis, 2) if cost_basis is not None else round(cur_val, 2),
        "avgCost": round(avg_cost, 4) if avg_cost is not None else 0.0,
        "holdingType": pos_type,
        "assetClass": asset_class,
        "isCoreCash": bool(is_core_cash),
        "asOf": snap_date,
    })

  if not positions:
    raise ValueError("No position rows found in CSV.")

  # Net negative "Pending Activity" (unsettled intraday T+1 buys) against positive core
  # cash positions (SPAXX/FDRXX/FDIC*/CASH) per account so Holdings never shows phantom
  # positive cash alongside a hidden negative PENDING line in treemaps/tables!
  pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for pos in positions:
    pos_by_aid[pos["accountId"]].append(pos)

  cleaned_positions: list[dict[str, Any]] = []
  updated_at_iso = _now_iso()
  for aid, acct_pos in pos_by_aid.items():
    neg_pending_total = round(
        sum(-float(p["currentValue"]) for p in acct_pos if p["symbol"] == "PENDING" and float(p["currentValue"]) < -0.005),
        2,
    )
    if neg_pending_total > 0.005:
      remaining_debit = neg_pending_total
      next_pos: list[dict[str, Any]] = []
      for p in acct_pos:
        if p["symbol"] == "PENDING" and float(p["currentValue"]) < -0.005:
          continue
        cv = float(p["currentValue"])
        if remaining_debit > 0.005 and is_trimmable_core_cash(p) and cv > 0.0:
          take = min(cv, remaining_debit)
          new_cv = round(cv - take, 2)
          remaining_debit = round(remaining_debit - take, 2)
          if new_cv > 0.005:
            px = float(p.get("lastPrice") or 1.0) or 1.0
            p["currentValue"] = new_cv
            p["quantity"] = round(new_cv / px, 6)
            p["costBasis"] = new_cv
            next_pos.append(p)
        else:
          next_pos.append(p)
      if remaining_debit > 0.005:
        # Preserve any unabsorbed debit remainder (e.g. margin debit) so account totals match 100%
        rem_val = round(-remaining_debit, 2)
        next_pos.append({
            "accountId": aid,
            "accountName": accounts[aid]["name"],
            "symbol": "PENDING",
            "description": "Pending Activity (Unsettled Debit)",
            "quantity": rem_val,
            "lastPrice": 1.0,
            "lastPriceChange": 0.0,
            "currentValue": rem_val,
            "dayGain": 0.0,
            "dayGainPct": 0.0,
            "dayGainSource": "broker",
            "totalGain": 0.0,
            "totalGainPct": 0.0,
            "percentOfAccount": None,
            "costBasis": rem_val,
            "avgCost": 1.0,
            "holdingType": "Cash",
            "assetClass": "Cash & Core",
            "isCoreCash": True,
            "asOf": snap_date,
        })
      acct_pos = next_pos

    tot = accounts[aid]["currentValue"]
    for p in acct_pos:
      if p["percentOfAccount"] is None or neg_pending_total > 0.005:
        p["percentOfAccount"] = round((p["currentValue"] / tot) * 100.0, 2) if tot else 0.0
    accounts[aid]["positionsSource"] = "positions_csv"
    accounts[aid]["positionsUpdatedAt"] = updated_at_iso
    accounts[aid]["positionsSig"] = compute_holdings_signature(acct_pos)
    cleaned_positions.extend(acct_pos)
  positions = cleaned_positions

  balance_points = [
      {
          "date": snap_date,
          "accountId": aid,
          "balance": acct["currentValue"],
          "cash": acct["cashValue"],
          "invested": acct["investedValue"],
          "source": "positions_csv",
      }
      for aid, acct in accounts.items()
  ]

  return {
      "kind": "positions_csv",
      "asOf": snap_date,
      "accounts": accounts,
      "positions": positions,
      "balanceHistory": balance_points,
      "rowCount": len(positions),
  }


def _classify_fidelity_action(action_raw: str, symbol: str, amount: float) -> tuple[str, bool]:
  """Return (category, is_sweep) for a Fidelity Activity & Orders row."""
  act = (action_raw or "").upper().strip()
  sym = re.sub(r"\*+$", "", (symbol or "").strip().upper())
  is_mm = (
      sym in MONEY_MARKET_SYMBOLS
      or sym.startswith("FDIC")
      or any(f"({m})" in act for m in ("SPAXX", "FDRXX", "FCASH", "FZFXX", "FDLXX", "SPRXX"))
      or "FIDELITY GOVERNMENT MONEY MARKET" in act
      or "FDIC INSURED DEPOSIT" in act
      or "CORE ACCOUNT" in act
  )

  if "DIVIDEND RECEIVED" in act or act.startswith("DIVIDEND") or "CASH DIVIDEND" in act:
    return ("dividend", False)
  if "SHORT-TERM CAP GAIN" in act or "LONG-TERM CAP GAIN" in act or "CAP GAIN" in act:
    return ("cap_gain", False)
  if "INTEREST EARNED" in act or act.startswith("INTEREST") or "CREDIT INTEREST" in act:
    return ("interest", False)
  if "REINVESTMENT" in act:
    return ("sweep_buy" if is_mm else "reinvestment", is_mm)
  if "YOU BOUGHT" in act or act.startswith("BUY ") or act == "BUY" or "BOUGHT TO COVER" in act:
    if is_mm:
      return ("sweep_buy", True)
    if "TO COVER" in act or "COVER SHORT" in act:
      return ("trade_cover", False)
    return ("trade_buy", False)
  if "YOU SOLD" in act or act.startswith("SELL ") or act == "SELL" or "SOLD SHORT" in act:
    if is_mm:
      return ("sweep_sell", True)
    if "SHORT" in act:
      return ("trade_short", False)
    return ("trade_sell", False)
  if any(k in act for k in ("FOREIGN TAX", "TAX WITHHELD", "WITHHOLDING", "IRS")):
    return ("tax", False)
  if any(k in act for k in ("FEE CHARGED", "ADVISORY FEE", "MARGIN INTEREST", "COMMISSION", "SERVICE FEE", "WIRE FEE")):
    return ("fee", False)
  if any(k in act for k in ("TRANSFERRED FROM", "JOURNALED FROM", "TOA RECEIVED", "ROLLOVER RECEIVED", "INTERNAL TRANSFER IN")):
    return ("transfer_in", False)
  if any(k in act for k in ("TRANSFERRED TO", "JOURNALED TO", "TOA DELIVERED", "INTERNAL TRANSFER OUT")):
    return ("transfer_out", False)
  if any(k in act for k in (
      "ELECTRONIC FUNDS TRANSFER RECEIVED", "EFT RECEIVED", "DIRECT DEPOSIT",
      "CONTRIBUTION", "EMPLOYER", "MONEY LINE RECEIVED", "WIRE RECEIVED",
      "CHECK RECEIVED", "DEPOSIT", "MOBILE CHECK",
  )):
    return ("contribution", False)
  if any(k in act for k in (
      "ELECTRONIC FUNDS TRANSFER PAID", "EFT PAID", "WITHDRAWAL", "CHECK PAID",
      "BILL PAY", "DEBIT CARD", "ATM", "WIRE SENT", "DISTRIBUTION", "DIRECT DEBIT",
  )):
    return ("withdrawal", False)
  if any(k in act for k in ("SPLIT", "MERGER", "EXCHANGE", "SPINOFF", "NAME CHANGE", "CUSIP")):
    return ("corporate_action", False)
  if amount > 0 and "RECEIVED" in act:
    return ("contribution", False)
  if amount < 0 and ("PAID" in act or "WITHDRAW" in act):
    return ("withdrawal", False)
  return ("other", is_mm)


def parse_activity_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse a Fidelity Activity & Orders History CSV export."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(
      table,
      [("run date", "trade date", "date"), ("action", "transaction", "activity")],
  )
  if hdr_idx < 0:
    raise ValueError("Not a valid Fidelity Activity/History CSV (missing Run Date and Action headers).")

  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "run date", "trade date", "date")
  i_acct_name = _col_index(hdr, "account", "account name")
  i_acct_num = _col_index(hdr, "account number", "account #")
  i_act = _col_index(hdr, "action", "transaction", "activity")
  i_sym = _col_index(hdr, "symbol", "ticker")
  i_desc = _col_index(hdr, "description", "security description")
  i_type = _col_index(hdr, "type")
  i_qty = _col_index(hdr, "quantity", "shares", "qty")
  i_px = _col_index(hdr, "price ($)", "price")
  i_comm = _col_index(hdr, "commission ($)", "commission")
  i_fee = _col_index(hdr, "fees ($)", "fees", "fee")
  i_accr = _col_index(hdr, "accrued interest ($)", "accrued interest")
  i_amt = _col_index(hdr, "amount ($)", "amount", "net amount")
  i_cash_bal = _col_index(hdr, "cash balance ($)", "cash balance")
  i_settle = _col_index(hdr, "settlement date")

  file_acct_hint = ""
  m_file = _ACCT_NUM_FROM_FILE_RE.search(filename or "")
  if m_file:
    file_acct_hint = m_file.group(1)

  accounts: dict[str, dict[str, Any]] = {}
  transactions: list[dict[str, Any]] = []
  sig_occurrence: dict[str, int] = {}

  def _cell(row: list[str], idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""

  for row in table[hdr_idx + 1:]:
    if not row or len(row) < 3:
      continue
    iso_date = parse_date_iso(_cell(row, i_date))
    if not iso_date:
      continue

    acct_raw = _cell(row, i_acct_name)
    acct_num = _cell(row, i_acct_num)
    # Fidelity often packs "Individual - TOD" in Account and "Z12345678" in Account Number,
    # or "Individual Z12345678" in Account alone.
    if not acct_num and acct_raw:
      m_in = re.search(r"\b([A-Z]\d{6,10}|\d{7,10})\b", acct_raw)
      if m_in:
        acct_num = m_in.group(1)
    if not acct_num:
      acct_num = file_acct_hint
    acct_name = acct_raw or (f"Fidelity {acct_num}" if acct_num else "Fidelity Account")
    acct_id = normalize_account_id(acct_num, acct_name)
    acct_type, tax_bucket = classify_account_type(acct_name, acct_num)

    if acct_id not in accounts:
      accounts[acct_id] = {
          "id": acct_id,
          "number": acct_num or acct_id,
          "maskedNumber": mask_account_number(acct_num or acct_id),
          "name": acct_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": "Fidelity",
      }

    act_raw = _cell(row, i_act)
    sym_raw = re.sub(r"\*+$", "", _cell(row, i_sym).upper().lstrip("$"))
    desc_raw = _cell(row, i_desc)
    qty = parse_number(_cell(row, i_qty)) or 0.0
    price = parse_number(_cell(row, i_px)) or 0.0
    comm = parse_number(_cell(row, i_comm)) or 0.0
    fee = parse_number(_cell(row, i_fee)) or 0.0
    accr = parse_number(_cell(row, i_accr)) or 0.0
    amount = parse_number(_cell(row, i_amt))
    if amount is None:
      amount = 0.0
    cash_bal = parse_number(_cell(row, i_cash_bal))
    settle_iso = parse_date_iso(_cell(row, i_settle))
    tx_type = _cell(row, i_type) or "Cash"

    category, is_sweep = _classify_fidelity_action(act_raw, sym_raw, amount)
    is_option = bool(sym_raw and OPTION_SYMBOL_RE.match(sym_raw))

    base_sig = "|".join([
        iso_date,
        acct_id,
        act_raw.upper()[:80],
        sym_raw,
        f"{qty:.6f}",
        f"{price:.4f}",
        f"{amount:.2f}",
    ])
    occ = sig_occurrence.get(base_sig, 0)
    sig_occurrence[base_sig] = occ + 1
    tx_id = hashlib.sha1(f"{base_sig}|{occ}".encode("utf-8")).hexdigest()[:16]

    transactions.append({
        "id": tx_id,
        "date": iso_date,
        "settlementDate": settle_iso or iso_date,
        "accountId": acct_id,
        "accountName": acct_name,
        "action": act_raw,
        "category": category,
        "isSweep": is_sweep,
        "isOption": is_option,
        "symbol": sym_raw,
        "description": desc_raw,
        "quantity": round(qty, 6),
        "price": round(price, 4),
        "commission": round(abs(comm), 2),
        "fees": round(abs(fee), 2),
        "accruedInterest": round(accr, 2),
        "amount": round(amount, 2),
        "cashBalance": round(cash_bal, 2) if cash_bal is not None else None,
        "accountTypeFlag": tx_type,
    })

  if not transactions:
    raise ValueError("No dated activity rows found in CSV.")

  transactions.sort(key=lambda t: (t["date"], t["id"]))
  return {
      "kind": "activity_csv",
      "accounts": accounts,
      "transactions": transactions,
      "rowCount": len(transactions),
  }


def parse_balances_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse a Fidelity, Empower, or custom long-format historical Balance CSV."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(
      table,
      [("date", "as of date", "month"), ("balance", "ending value", "ending balance", "account value", "net worth", "total value", "value")],
  )
  if hdr_idx < 0:
    raise ValueError("Not a valid Balances CSV (missing Date and Balance headers).")

  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "date", "as of date", "month")
  i_acct_num = _col_index(hdr, "account number", "account #")
  i_acct_name = _col_index(hdr, "account name", "account")
  i_inst = _col_index(hdr, "institution", "firm", "broker", "bank")
  i_type = _col_index(hdr, "account type", "type", "category")
  i_bal = _col_index(hdr, "ending value", "ending balance", "account value", "balance", "total value", "net worth", "value")
  i_cash = _col_index(hdr, "cash", "core", "cash balance")

  accounts: dict[str, dict[str, Any]] = {}
  points: list[dict[str, Any]] = []

  def _cell(row: list[str], idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""

  for row in table[hdr_idx + 1:]:
    if not row or len(row) < 2:
      continue
    iso_date = parse_date_iso(_cell(row, i_date))
    bal = parse_number(_cell(row, i_bal))
    if not iso_date or bal is None:
      continue
    acct_num = _cell(row, i_acct_num)
    acct_name = _cell(row, i_acct_name) or (f"Account {acct_num}" if acct_num else "Portfolio Net Worth")
    inst_name = _cell(row, i_inst) or ("Fidelity" if "fidelity" in acct_name.lower() else "Empower")
    raw_type = _cell(row, i_type)
    acct_id = normalize_account_id(acct_num, acct_name)
    acct_type, tax_bucket = classify_account_type(f"{acct_name} {raw_type}", acct_num)
    if acct_id not in accounts:
      accounts[acct_id] = {
          "id": acct_id,
          "number": acct_num or acct_id,
          "maskedNumber": mask_account_number(acct_num or acct_id),
          "name": acct_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": inst_name,
      }
    cash_v = parse_number(_cell(row, i_cash))
    points.append({
        "date": iso_date,
        "accountId": acct_id,
        "balance": round(bal, 2),
        "cash": round(cash_v, 2) if cash_v is not None else None,
        "source": "balances_csv",
    })

  if not points:
    raise ValueError("No balance rows found in CSV.")
  return {
      "kind": "balances_csv",
      "accounts": accounts,
      "balanceHistory": points,
      "rowCount": len(points),
  }


def _infer_institution(account_name: str, default_inst: str = "Empower") -> str:
  low = (account_name or "").lower()
  if re.search(r"\bboa\b", low) or "bank of america" in low or "customized cash rewards" in low or "adv plus banking" in low or "advantage savings" in low:
    return "Bank of America"
  if "vftc" in low or "vanguard" in low:
    return "Vanguard"
  if "citibank" in low or re.search(r"\bciti\b", low):
    return "Citi"
  if "healthequity" in low:
    return "HealthEquity"
  if re.search(r"\bpnc\b", low):
    return "PNC"
  for name in (
      "Fidelity", "Charles Schwab", "Schwab", "Chase",
      "Wells Fargo", "Amex", "American Express", "Capital One", "Discover",
      "Robinhood", "Coinbase", "E*TRADE", "Morgan Stanley", "Interactive Brokers",
      "Marcus", "Ally", "SoFi", "Wealthfront", "Betterment", "Empower", "PayPal",
  ):
    if name.lower() in low:
      return "Charles Schwab" if name == "Schwab" else ("American Express" if name == "Amex" else name)
  return default_inst


_EMP_CORE_SWEEP_RE = re.compile(
    r"REDEMPTION\s+FROM\s+CORE|PURCHASE\s+INTO\s+CORE|BANK\s+DEPOSIT\s+SWEEP|"
    r"FIDELITY\s+GOVERNMENT\s+MONEY\s+MARKET|FIDELITY\s+GOVERNMENT\s+CASH\s+RESERVES|"
    r"FDIC\s+INSURED\s+DEPOSIT|CORE\s+ACCOUNT",
    re.IGNORECASE,
)
_EMP_EXCHANGE_RE = re.compile(r"\bEXCHANGE\s*(?:IN|OUT)\b|EXCHANGEIN|EXCHANGEOUT|REALIZEDGAINLOSS", re.IGNORECASE)
_EMP_INT_XFER_RE = re.compile(
    r"^(?:AUTOMATIC\s+TRANSFER|ONLINE\s+BANKING\s+TRANSFER|ONLINE\s+SCHEDULED\s+PAYMENT|"
    r"TRANSFER\s+(?:TO|FROM)\b|JOURNALED\b)",
    re.IGNORECASE,
)


def _classify_empower_tx(category_raw: str, desc_raw: str, amount: float) -> tuple[str, str, bool]:
  """Map Empower Personal Dashboard category + description -> (category, ticker_hint, is_sweep)."""
  cat = (category_raw or "").upper().strip()
  desc = (desc_raw or "").upper().strip()

  # Extract optional ticker symbol from parenthesized hints like "(VOO)" or "(NVDA)"
  sym_hint = ""
  m_sym = re.search(r"\(([A-Z]{1,5}(?:\.[A-Z])?)\)", desc)
  if m_sym and m_sym.group(1) not in ("CASH", "MARG", "ACH", "EFT", "IRA", "HSA", "USD", "CD", "INC", "ETF"):
    sym_hint = m_sym.group(1)

  # 1. Income: Dividends, Interest & Capital Gains (checked BEFORE core-sweep rule so
  #    "Interest Earned Fdic Insured Deposit" & "Fidelity Gov Money Market Dividend" stay income!)
  is_income_desc = any(k in desc for k in ("DIVIDEND", "INTEREST EARNED", "INTEREST PAID", "INTEREST PAYMENT", "TAXABLE INTEREST", "INTEREST CREDIT"))
  if "CAP GAIN" in cat or "CAPITAL GAIN" in cat:
    return ("cap_gain", sym_hint, False)
  if "DIVIDEND" in cat or ("INVESTMENT INCOME" in cat and "DIV" in desc):
    return ("dividend" if amount >= 0 else "fee", sym_hint, False)
  if "INTEREST" in cat or ("INVESTMENT INCOME" in cat and ("INTEREST" in desc or "FDIC" in desc)):
    return ("interest" if amount >= 0 else "fee", sym_hint, False)
  if "INVESTMENT INCOME" in cat:
    return ("dividend" if amount >= 0 else "fee", sym_hint, False)

  # 2. Core money-market / FDIC cash sweeps (Empower spreads these across Securities Trades,
  #    Transfers, and negative Deposits — tagging isSweep=True keeps Cash Flow & Trading clean!)
  if _EMP_CORE_SWEEP_RE.search(desc) and not is_income_desc:
    return ("sweep_sell" if amount > 0 else "sweep_buy", sym_hint, True)

  # 3. 401(k) internal fund rebalancing (ExchangeIn / ExchangeOut / RealizedGainLoss)
  if _EMP_EXCHANGE_RE.search(desc):
    return ("transfer_in" if amount >= 0 else "transfer_out", sym_hint, False)

  # 4. Explicit stock/ETF executions (including rows Empower miscategorized as Transfers)
  if "YOU BOUGHT" in desc or "SECURITIES TRADES" in cat or cat in ("BUY", "SELL"):
    if amount < 0 or "YOU BOUGHT" in desc or "BOUGHT " in desc or desc.startswith("BUY "):
      return ("trade_buy", sym_hint, False)
    if amount > 0 or "YOU SOLD" in desc or "SOLD " in desc or desc.startswith("SELL "):
      return ("trade_sell", sym_hint, False)
    return ("other", sym_hint, False)
  if "YOU SOLD" in desc:
    return ("trade_sell", sym_hint, False)

  # 5. Transfers, Credit Card Payments & Savings auto-transfers
  if (
      any(k in cat for k in ("TRANSFER", "CREDIT CARD PAYMENT", "INTERNAL"))
      or cat == "SAVINGS"
      or _EMP_INT_XFER_RE.search(desc)
  ):
    return ("transfer_in" if amount >= 0 else "transfer_out", "", False)

  # 6. Taxes & Fees
  if any(k in cat for k in ("TAX", "IRS")):
    return ("tax", "", False)
  if any(k in cat for k in ("FEE", "SERVICE CHARGE", "ADVISORY", "BANK FEE")):
    return ("fee" if amount <= 0 else "contribution", "", False)

  # 7. Income / Contributions / Deposits / Rewards / Refunds
  if any(k in cat for k in (
      "PAYCHECK", "SALARY", "INCOME", "DEPOSIT", "RETIREMENT CONTRIB",
      "CONTRIBUTION", "BONUS", "CONSULTING", "REFUND", "REIMBURSE", "REWARD",
  )):
    return ("contribution" if amount >= 0 else "withdrawal", "", False)

  # 8. General sign-based fallback
  if amount > 0:
    if any(k in desc for k in ("DIVIDEND", "DIV ")):
      return ("dividend", sym_hint, False)
    if "INTEREST" in desc:
      return ("interest", sym_hint, False)
    if "TRANSFER" in desc:
      return ("transfer_in", "", False)
    return ("contribution", sym_hint, False)
  if amount < 0:
    if "TRANSFER" in desc:
      return ("transfer_out", "", False)
    return ("withdrawal", sym_hint, False)
  return ("other", sym_hint, False)


def _format_empower_action(cat_raw: str, desc_raw: str, tags_raw: str) -> str:
  """Create a clean, readable action string without noisy brokerage boilerplate."""
  d = re.sub(r"\s+Ex-div\s+Date\b.*$", "", desc_raw or "", flags=re.IGNORECASE).strip()
  d = re.sub(r"\s+Not\s+Cover(?:e)?d\s+By\s+Sipc\b", "", d, flags=re.IGNORECASE).strip()
  d = re.sub(r"\s{2,}", " ", d)
  label = d or cat_raw or "Empower Transaction"
  if tags_raw:
    label = f"{label} [{tags_raw}]"
  return label


def parse_empower_transactions_csv(
    text: str,
    filename: str = "",
    *,
    on_progress: Callable[[str, int, int, int], None] | None = None,
) -> dict[str, Any]:
  """Parse an Empower Personal Dashboard (Personal Capital) Transactions CSV export.

  Expected columns: Date, Account, Description, Category, Tags, Amount
  (also handles Original Description, Notes, Account Number).
  """
  if on_progress:
    on_progress(f"Reading CSV rows from {filename or 'Empower CSV'}...", 0, 0, 12)
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(
      table,
      [("date",), ("account", "account name"), ("amount",)],
  )
  if hdr_idx < 0:
    raise ValueError("Not a valid Empower Transactions CSV (missing Date, Account, and Amount headers).")

  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "date")
  i_acct = _col_index(hdr, "account", "account name")
  i_acct_num = _col_index(hdr, "account number", "account #")
  i_desc = _col_index(hdr, "description", "original description", "merchant")
  i_orig_desc = _col_index(hdr, "original description")
  i_cat = _col_index(hdr, "category")
  i_tags = _col_index(hdr, "tags", "tag")
  i_notes = _col_index(hdr, "notes", "note", "memo")
  i_amt = _col_index(hdr, "amount", "amount ($)")

  def _cell(row: list[str], idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""

  accounts: dict[str, dict[str, Any]] = {}
  transactions: list[dict[str, Any]] = []
  sig_occurrence: dict[str, int] = {}
  data_rows = table[hdr_idx + 1:]
  total_rows = len(data_rows)
  if on_progress:
    on_progress(f"Parsing {total_rows:,} Empower rows...", 0, total_rows, 18)

  for row_idx, row in enumerate(data_rows, start=1):
    if on_progress and (row_idx % 1500 == 0 or row_idx == total_rows):
      pct = 18 + int((row_idx / max(1, total_rows)) * 47)  # 18% -> 65%
      on_progress(f"Parsing Empower CSV ({row_idx:,}/{total_rows:,} rows)...", row_idx, total_rows, pct)
    if not row or len(row) < 3:
      continue
    iso_date = parse_date_iso(_cell(row, i_date))
    amt = parse_number(_cell(row, i_amt))
    if not iso_date or amt is None:
      continue

    raw_acct_name = _cell(row, i_acct) or "Empower Account"
    acct_name = _clean_empower_account_name(raw_acct_name)
    acct_num, last4 = _extract_account_hint(raw_acct_name, _cell(row, i_acct_num))
    acct_id = normalize_account_id(acct_num, raw_acct_name, last4=last4)
    acct_type, tax_bucket = classify_account_type(acct_name, acct_num)
    inst_name = _infer_institution(acct_name, "Empower")
    masked = mask_account_number(acct_num) if acct_num else (f"•••{last4}" if last4 else inst_name)

    if acct_id not in accounts:
      accounts[acct_id] = {
          "id": acct_id,
          "number": acct_num or last4 or acct_id,
          "last4": last4,
          "maskedNumber": masked,
          "name": acct_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": inst_name,
      }

    desc_raw = _cell(row, i_desc) or _cell(row, i_orig_desc)
    cat_raw = _cell(row, i_cat)
    tags_raw = _cell(row, i_tags)
    notes_raw = _cell(row, i_notes)
    category, sym_hint, is_sweep = _classify_empower_tx(cat_raw, desc_raw, amt)
    action_label = _format_empower_action(cat_raw, desc_raw, tags_raw)

    base_sig = "|".join([
        "EMP2",
        iso_date,
        acct_id,
        cat_raw.upper()[:40],
        desc_raw.upper()[:80],
        f"{amt:.2f}",
    ])
    occ = sig_occurrence.get(base_sig, 0)
    sig_occurrence[base_sig] = occ + 1
    tx_id = "emp_" + hashlib.sha1(f"{base_sig}|{occ}".encode("utf-8")).hexdigest()[:14]

    transactions.append({
        "id": tx_id,
        "date": iso_date,
        "settlementDate": iso_date,
        "accountId": acct_id,
        "accountName": acct_name,
        "action": action_label,
        "category": category,
        "empowerCategory": cat_raw,
        "tags": tags_raw,
        "notes": notes_raw,
        "isSweep": is_sweep,
        "isOption": False,
        "symbol": sym_hint,
        "description": desc_raw,
        "quantity": 0.0,
        "price": 0.0,
        "commission": 0.0,
        "fees": round(abs(amt), 2) if category == "fee" else 0.0,
        "accruedInterest": 0.0,
        "amount": round(amt, 2),
        "cashBalance": None,
        "accountTypeFlag": "Empower",
    })

  if not transactions:
    raise ValueError("No dated transactions found in Empower CSV.")

  transactions.sort(key=lambda t: (t["date"], t["id"]))
  return {
      "kind": "empower_transactions_csv",
      "parserVersion": EMPOWER_PARSER_VERSION,
      "accounts": accounts,
      "transactions": transactions,
      "rowCount": len(transactions),
  }


_SUMMARY_COL_NAMES = frozenset({
    "net worth", "networth", "total", "total net worth", "assets",
    "total assets", "liabilities", "total liabilities", "change", "delta",
})


def parse_empower_wide_balances_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse a multi-column wide Net Worth / Account Balances CSV (e.g., Empower 2018-present history).

  Supports:
    - Date, Cash, Investments, Credit, Loans, Mortgage, Net Worth
    - Date, Fidelity Individual, Fidelity 401(k), Chase Checking, Mortgage, Total
  Automatically skips aggregate summary columns when component columns exist and
  auto-negates positive liability columns when Net Worth confirms they subtract.
  """
  table = _read_csv_table(text)
  hdr_idx = _is_wide_balances_table(table)
  if hdr_idx < 0:
    raise ValueError("Not a valid multi-column Net Worth / Balances CSV.")

  raw_hdrs = [c.strip() for c in table[hdr_idx]]
  low_hdrs = [c.lower() for c in raw_hdrs]

  # Separate component columns from aggregate summary columns
  nw_col_idx = next((i for i, h in enumerate(low_hdrs[1:], start=1) if h in ("net worth", "networth", "total net worth")), -1)
  component_cols = [i for i, h in enumerate(low_hdrs[1:], start=1) if h and h not in _SUMMARY_COL_NAMES]
  if not component_cols:
    # Fallback: only summary columns exist (e.g. Date, Assets, Liabilities, Net Worth -> use Net Worth or Assets+Liabilities)
    if nw_col_idx >= 1:
      component_cols = [nw_col_idx]
    else:
      component_cols = [i for i, h in enumerate(low_hdrs[1:], start=1) if h]

  # Parse all dated rows first so we can auto-detect liability column sign polarity against Net Worth
  dated_rows: list[tuple[str, dict[int, float], float | None]] = []
  for row in table[hdr_idx + 1:]:
    if not row or len(row) < 2:
      continue
    iso_date = parse_date_iso(row[0])
    if not iso_date:
      continue
    vals: dict[int, float] = {}
    for ci in component_cols:
      if ci < len(row):
        v = parse_number(row[ci])
        if v is not None:
          vals[ci] = v
    if not vals:
      continue
    nw_val = parse_number(row[nw_col_idx]) if (nw_col_idx >= 1 and nw_col_idx < len(row)) else None
    dated_rows.append((iso_date, vals, nw_val))

  if not dated_rows:
    raise ValueError("No dated balance rows found in wide Net Worth CSV.")

  # Detect whether liability columns (Credit/Loans/Mortgage/Debt) are stored as positive magnitudes
  col_meta: dict[int, tuple[str, str, str, str]] = {}  # ci -> (acct_id, name, type, tax_bucket)
  liab_cols: set[int] = set()
  for ci in component_cols:
    col_name = raw_hdrs[ci]
    acct_type, tax_bucket = classify_account_type(col_name)
    acct_id = normalize_account_id("", col_name)
    col_meta[ci] = (acct_id, col_name, acct_type, tax_bucket)
    if tax_bucket == "liability":
      liab_cols.add(ci)

  negate_liabilities = False
  if liab_cols:
    # Check if liability values are predominantly positive
    pos_liab_samples = [vals[ci] for _, vals, _ in dated_rows for ci in liab_cols if ci in vals and abs(vals[ci]) > 0.01]
    if pos_liab_samples and sum(1 for v in pos_liab_samples if v > 0) > len(pos_liab_samples) * 0.7:
      if nw_col_idx >= 1:
        # Verify whether subtracting liabilities matches Net Worth better than adding them!
        err_add = 0.0
        err_sub = 0.0
        n_chk = 0
        for _, vals, nw_v in dated_rows:
          if nw_v is None:
            continue
          sum_add = sum(vals.values())
          sum_sub = sum(-abs(v) if ci in liab_cols else v for ci, v in vals.items())
          err_add += abs(sum_add - nw_v)
          err_sub += abs(sum_sub - nw_v)
          n_chk += 1
        negate_liabilities = (n_chk == 0) or (err_sub < err_add)
      else:
        negate_liabilities = True

  accounts: dict[str, dict[str, Any]] = {}
  latest_by_acct: dict[str, tuple[str, float]] = {}
  points: list[dict[str, Any]] = []

  for iso_date, vals, _ in dated_rows:
    for ci, v in vals.items():
      acct_id, col_name, acct_type, tax_bucket = col_meta[ci]
      signed_v = round(-abs(v) if (negate_liabilities and ci in liab_cols) else v, 2)
      if acct_id not in accounts:
        accounts[acct_id] = {
            "id": acct_id,
            "number": acct_id,
            "maskedNumber": "Empower",
            "name": col_name,
            "type": acct_type,
            "taxBucket": tax_bucket,
            "institution": _infer_institution(col_name, "Empower"),
        }
      prev = latest_by_acct.get(acct_id)
      if prev is None or iso_date >= prev[0]:
        latest_by_acct[acct_id] = (iso_date, signed_v)
      points.append({
          "date": iso_date,
          "accountId": acct_id,
          "balance": signed_v,
          "source": "empower_csv",
      })

  for acct_id, (last_dt, last_bal) in latest_by_acct.items():
    accounts[acct_id]["currentValue"] = last_bal
    accounts[acct_id]["asOf"] = last_dt
    if accounts[acct_id]["taxBucket"] == "cash":
      accounts[acct_id]["cashValue"] = last_bal
      accounts[acct_id]["investedValue"] = 0.0
    elif accounts[acct_id]["taxBucket"] != "liability":
      accounts[acct_id]["investedValue"] = last_bal
      accounts[acct_id]["cashValue"] = 0.0

  return {
      "kind": "empower_balances_wide_csv",
      "accounts": accounts,
      "balanceHistory": points,
      "rowCount": len(points),
  }


def _extract_pdf_with_pypdf(pdf_bytes: bytes) -> tuple[str, int] | None:
  """Pure-Python PDF text extraction fallback (used on Android where pdftotext is absent)."""
  try:
    from pypdf import PdfReader  # type: ignore[import-not-found]
  except ImportError:
    return None
  try:
    reader = PdfReader(io.BytesIO(pdf_bytes))
  except Exception as exc:
    raise ValueError(f"Failed to read PDF text: {exc}") from exc
  pages = len(reader.pages)
  chunks: list[str] = []
  for page in reader.pages:
    try:
      txt = page.extract_text(extraction_mode="layout") or ""
    except TypeError:
      txt = page.extract_text() or ""
    chunks.append(txt)
  return ("\n\f\n".join(chunks), pages)


def _extract_pdf_text_and_pages(pdf_bytes: bytes) -> tuple[str, int]:
  """Extract layout-preserving text and page count using pdftotext/pdfinfo (or pypdf fallback)."""
  pdftotext = shutil.which("pdftotext")
  pdfinfo = shutil.which("pdfinfo")
  if not pdftotext:
    pypdf_res = _extract_pdf_with_pypdf(pdf_bytes)
    if pypdf_res is not None:
      return pypdf_res
    raise RuntimeError("Neither pdftotext nor pypdf is installed on this system.")

  with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
    tf.write(pdf_bytes)
    tmp_path = Path(tf.name)
  try:
    pages = 0
    if pdfinfo:
      res_info = subprocess.run(
          [pdfinfo, str(tmp_path)],
          capture_output=True,
          text=True,
          timeout=15,
          check=False,
      )
      m_pages = re.search(r"Pages:\s*(\d+)", res_info.stdout)
      if m_pages:
        pages = int(m_pages.group(1))

    res_txt = subprocess.run(
        [pdftotext, "-layout", str(tmp_path), "-"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res_txt.returncode != 0 and not res_txt.stdout.strip():
      raise ValueError(f"Failed to read PDF text: {res_txt.stderr.strip() or 'encrypted or malformed PDF'}")
    return (res_txt.stdout, pages)
  finally:
    try:
      tmp_path.unlink(missing_ok=True)
    except OSError:
      pass


_NATIVE_BANK_TRANSFER_RE = re.compile(
    r"(?:"
    r"ONLINE\s+TRANSFER|TRANSFER\s+(?:TO|FROM)\s+|INTERNAL\s+TRANSFER|INTEREST\s+XFR"
    r"|AUTOPAY|PAYMENT\s*[-–]?\s*THANK\s+YOU|ONLINE\s+PAYMENT|MOBILE\s+PAYMENT|CARD\s+PAYMENT"
    r"|CREDIT\s+CARD\s+PAY|DISCOVER\s+E-?P|CHASE\s+CREDIT|AMEX\s+EPAY"
    r"|CITI\s+CARD.*PAY|BANK\s+OF\s+AMERICA.*CARD|JOURNAL\s+FR"
    r"|AUTOMATIC\s+PAYMENT|ONLINE\s+BANKING\s+PAYMENT\s+TO\s+CRD"
    r")",
    re.IGNORECASE,
)


def _extract_filename_last4(filename: str) -> str:
  """Extract a non-year 4-digit account hint from a bank CSV filename (e.g. stmt_5753.csv -> 5753)."""
  stem = Path(filename or "").stem
  matches = re.findall(r"(?<!\d)(\d{4})(?!\d)", stem)
  for m in reversed(matches):
    yr = int(m)
    if not (1990 <= yr <= 2039):
      return m
  return ""


def _classify_native_bank_tx(desc: str, amount: float, *, is_card: bool) -> str:
  d_up = (desc or "").upper()
  if _NATIVE_BANK_TRANSFER_RE.search(d_up):
    return "transfer_in" if amount >= 0 else "transfer_out"
  if "INTEREST" in d_up and amount > 0:
    return "interest"
  if "DIVIDEND" in d_up and amount > 0:
    return "dividend"
  if any(k in d_up for k in ("ANNUAL FEE", "MONTHLY MAINTENANCE FEE", "OVERDRAFT FEE", "WIRE FEE", "FOREIGN TRANSACTION FEE")):
    return "fee"
  if is_card:
    return "refund" if amount > 0 else "spending"
  return "contribution" if amount >= 0 else "withdrawal"


def parse_bofa_bank_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse Bank of America Checking/Savings CSV export (Date, Description, Amount, Running Bal.)."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(table, [("date",), ("description",), ("amount",), ("running bal.", "running bal", "running balance")])
  if hdr_idx < 0:
    raise ValueError("Not a valid Bank of America Checking/Savings CSV.")
  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "date")
  i_desc = _col_index(hdr, "description")
  i_amt = _col_index(hdr, "amount")
  i_bal = _col_index(hdr, "running bal.", "running bal", "running balance")

  last4 = _extract_filename_last4(filename)
  is_sav = "saving" in (filename or "").lower()
  acct_name = f"Bank of America {'Savings' if is_sav else 'Checking'}" + (f" - {last4}" if last4 else "")
  acct_id = normalize_account_id(last4, acct_name)
  acct_obj: dict[str, Any] = {
      "id": acct_id,
      "number": last4 or acct_id,
      "last4": last4,
      "maskedNumber": f"•••{last4}" if last4 else mask_account_number(acct_id),
      "name": acct_name,
      "type": "Cash & Banking",
      "taxBucket": "cash",
      "institution": "Bank of America",
      "currentValue": 0.0,
      "cashValue": 0.0,
      "investedValue": 0.0,
      "costBasis": 0.0,
      "dayGain": 0.0,
      "totalGain": 0.0,
      "asOf": None,
  }

  transactions: list[dict[str, Any]] = []
  bal_by_date: dict[str, float] = {}
  occ: dict[str, int] = defaultdict(int)
  latest_dt = ""
  latest_bal: float | None = None

  for row in table[hdr_idx + 1:]:
    d = parse_date_iso(_cell(row, i_date))
    if not d:
      continue
    desc = _cell(row, i_desc)
    if desc.lower().startswith("beginning balance"):
      rb0 = parse_number(_cell(row, i_bal))
      if rb0 is not None:
        bal_by_date[d] = round(rb0, 2)
      continue
    amt = parse_number(_cell(row, i_amt))
    if amt is None:
      continue
    rb = parse_number(_cell(row, i_bal))
    if rb is not None:
      bal_by_date[d] = round(rb, 2)
      if d >= latest_dt:
        latest_dt = d
        latest_bal = round(rb, 2)

    cat = _classify_native_bank_tx(desc, amt, is_card=False)
    base_sig = f"bofa_b|{acct_id}|{d}|{amt:.2f}|{desc[:48]}"
    occ[base_sig] += 1
    tid = "bofa_" + hashlib.sha1(f"{base_sig}|{occ[base_sig]}".encode("utf-8")).hexdigest()[:14]
    transactions.append({
        "id": tid,
        "date": d,
        "settlementDate": d,
        "accountId": acct_id,
        "accountName": acct_name,
        "action": desc or ("DEPOSIT" if amt >= 0 else "WITHDRAWAL"),
        "category": cat,
        "isSweep": False,
        "isOption": False,
        "symbol": "",
        "description": desc,
        "quantity": 0.0,
        "price": 0.0,
        "commission": 0.0,
        "fees": 0.0,
        "accruedInterest": 0.0,
        "amount": round(amt, 2),
        "cashBalance": round(rb, 2) if rb is not None else None,
        "accountTypeFlag": "BofA",
    })

  if latest_bal is not None:
    acct_obj["currentValue"] = latest_bal
    acct_obj["cashValue"] = latest_bal
    acct_obj["asOf"] = latest_dt
  bal_hist = [
      {"date": d, "accountId": acct_id, "balance": b, "source": "balances_csv"}
      for d, b in sorted(bal_by_date.items())
  ]
  transactions.sort(key=lambda t: (t["date"], t["id"]))
  return {
      "kind": "bofa_bank_csv",
      "accounts": {acct_id: acct_obj},
      "transactions": transactions,
      "balanceHistory": bal_hist,
      "rowCount": len(transactions),
  }


def parse_bofa_card_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse Bank of America Credit Card CSV export (Posted Date, Reference Number, Payee, Address, Amount)."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(table, [("posted date",), ("payee",), ("amount",)])
  if hdr_idx < 0:
    raise ValueError("Not a valid Bank of America Credit Card CSV.")
  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "posted date")
  i_ref = _col_index(hdr, "reference number")
  i_payee = _col_index(hdr, "payee")
  i_addr = _col_index(hdr, "address")
  i_amt = _col_index(hdr, "amount")

  last4 = _extract_filename_last4(filename)
  acct_name = "Bank of America Credit Card" + (f" - {last4}" if last4 else "")
  acct_id = normalize_account_id(last4, acct_name)
  acct_obj: dict[str, Any] = {
      "id": acct_id,
      "number": last4 or acct_id,
      "last4": last4,
      "maskedNumber": f"•••{last4}" if last4 else mask_account_number(acct_id),
      "name": acct_name,
      "type": "Credit Card",
      "taxBucket": "liability",
      "institution": "Bank of America",
      "currentValue": 0.0,
      "cashValue": 0.0,
      "investedValue": 0.0,
      "costBasis": 0.0,
      "dayGain": 0.0,
      "totalGain": 0.0,
      "asOf": None,
  }

  transactions: list[dict[str, Any]] = []
  occ: dict[str, int] = defaultdict(int)
  for row in table[hdr_idx + 1:]:
    d = parse_date_iso(_cell(row, i_date))
    if not d:
      continue
    payee = _cell(row, i_payee)
    addr = _cell(row, i_addr)
    ref = _cell(row, i_ref)
    amt = parse_number(_cell(row, i_amt))
    if amt is None:
      continue
    desc = f"{payee} {addr}".strip() if addr and addr not in payee else payee
    cat = _classify_native_bank_tx(desc, amt, is_card=True)
    base_sig = f"bofa_c|{acct_id}|{d}|{amt:.2f}|{ref or payee[:48]}"
    occ[base_sig] += 1
    tid = "bofa_" + hashlib.sha1(f"{base_sig}|{occ[base_sig]}".encode("utf-8")).hexdigest()[:14]
    transactions.append({
        "id": tid,
        "date": d,
        "settlementDate": d,
        "accountId": acct_id,
        "accountName": acct_name,
        "action": payee or desc,
        "category": cat,
        "isSweep": False,
        "isOption": False,
        "symbol": "",
        "description": desc,
        "quantity": 0.0,
        "price": 0.0,
        "commission": 0.0,
        "fees": 0.0,
        "accruedInterest": 0.0,
        "amount": round(amt, 2),
        "cashBalance": None,
        "accountTypeFlag": "BofA",
    })

  transactions.sort(key=lambda t: (t["date"], t["id"]))
  return {
      "kind": "bofa_card_csv",
      "accounts": {acct_id: acct_obj},
      "transactions": transactions,
      "balanceHistory": [],
      "rowCount": len(transactions),
  }


def parse_citi_csv(text: str, filename: str = "") -> dict[str, Any]:
  """Parse Citi Credit Card or Bank CSV export (Status, Date, Description, Debit, Credit)."""
  table = _read_csv_table(text)
  hdr_idx = _find_header_row(table, [("date",), ("description",), ("debit",), ("credit",)])
  if hdr_idx < 0:
    raise ValueError("Not a valid Citi CSV export.")
  hdr = [c.strip().lower() for c in table[hdr_idx]]
  i_date = _col_index(hdr, "date")
  i_desc = _col_index(hdr, "description")
  i_debit = _col_index(hdr, "debit")
  i_credit = _col_index(hdr, "credit")
  i_member = _col_index(hdr, "member name")

  fname_low = (filename or "").lower()
  is_bank = any(k in fname_low for k in ("checking", "saving", "deposit", "bank")) and i_member < 0
  is_card = not is_bank
  last4 = _extract_filename_last4(filename)
  acct_name = ("Citi Bank Account" if is_bank else "Citi Credit Card") + (f" - {last4}" if last4 else "")
  acct_id = normalize_account_id(last4, acct_name)
  acct_obj: dict[str, Any] = {
      "id": acct_id,
      "number": last4 or acct_id,
      "last4": last4,
      "maskedNumber": f"•••{last4}" if last4 else mask_account_number(acct_id),
      "name": acct_name,
      "type": "Cash & Banking" if is_bank else "Credit Card",
      "taxBucket": "cash" if is_bank else "liability",
      "institution": "Citi",
      "currentValue": 0.0,
      "cashValue": 0.0,
      "investedValue": 0.0,
      "costBasis": 0.0,
      "dayGain": 0.0,
      "totalGain": 0.0,
      "asOf": None,
  }

  transactions: list[dict[str, Any]] = []
  occ: dict[str, int] = defaultdict(int)
  for row in table[hdr_idx + 1:]:
    d = parse_date_iso(_cell(row, i_date))
    if not d:
      continue
    desc = _cell(row, i_desc)
    deb = parse_number(_cell(row, i_debit))
    cred = parse_number(_cell(row, i_credit))
    if deb is None and cred is None:
      continue
    # Normalize Citi sign conventions: debits are outflows (-), credits are inflows (+)
    amt = (abs(cred) if cred is not None else 0.0) - (abs(deb) if deb is not None else 0.0)
    if abs(amt) < 1e-6:
      continue
    cat = _classify_native_bank_tx(desc, amt, is_card=is_card)
    base_sig = f"citi|{acct_id}|{d}|{amt:.2f}|{desc[:48]}"
    occ[base_sig] += 1
    tid = "citi_" + hashlib.sha1(f"{base_sig}|{occ[base_sig]}".encode("utf-8")).hexdigest()[:14]
    transactions.append({
        "id": tid,
        "date": d,
        "settlementDate": d,
        "accountId": acct_id,
        "accountName": acct_name,
        "action": desc,
        "category": cat,
        "isSweep": False,
        "isOption": False,
        "symbol": "",
        "description": desc,
        "quantity": 0.0,
        "price": 0.0,
        "commission": 0.0,
        "fees": 0.0,
        "accruedInterest": 0.0,
        "amount": round(amt, 2),
        "cashBalance": None,
        "accountTypeFlag": "Citi",
    })

  transactions.sort(key=lambda t: (t["date"], t["id"]))
  return {
      "kind": "citi_csv",
      "accounts": {acct_id: acct_obj},
      "transactions": transactions,
      "balanceHistory": [],
      "rowCount": len(transactions),
  }


def parse_statement_text(text: str, filename: str = "", page_count: int = 0) -> dict[str, Any]:
  """Parse Fidelity Monthly Statement extracted text into structured statement + balances.

  Separated from PDF binary extraction so unit tests can directly exercise real
  Fidelity layout text without needing external PDF generators.
  """
  lines = [ln.rstrip() for ln in text.splitlines()]
  joined_head = "\n".join(lines[:80])

  # 1. Extract statement period (start & end dates)
  period_start = ""
  period_end = ""
  m_range = re.search(
      r"([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{2,4})\s*(?:-|to|through)\s*"
      r"([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{2,4})",
      joined_head,
      re.IGNORECASE,
  )
  if m_range:
    period_start = parse_date_iso(m_range.group(1))
    period_end = parse_date_iso(m_range.group(2))
  if not period_end:
    # Try filename patterns like Statement12312026.pdf or Statement_2026-11.pdf
    m_fn_ymd = re.search(r"(20\d{2})[-_]?(\d{2})(?:[-_]?(\d{2}))?", filename or "")
    m_fn_mdy = re.search(r"(\d{2})(\d{2})(20\d{2})", filename or "")
    if m_fn_mdy:
      mo, dy, yr = int(m_fn_mdy.group(1)), int(m_fn_mdy.group(2)), int(m_fn_mdy.group(3))
      if 1 <= mo <= 12 and 1 <= dy <= 31:
        period_end = f"{yr:04d}-{mo:02d}-{dy:02d}"
    elif m_fn_ymd:
      yr, mo = int(m_fn_ymd.group(1)), int(m_fn_ymd.group(2))
      dy = int(m_fn_ymd.group(3)) if m_fn_ymd.group(3) else 28
      if 1 <= mo <= 12:
        period_end = f"{yr:04d}-{mo:02d}-{min(dy, 31):02d}"
  if not period_end:
    period_end = _today_iso()
  if not period_start:
    period_start = period_end[:8] + "01"

  # 2. Extract Account Summary table rows (consolidated Fidelity statements)
  accounts: dict[str, dict[str, Any]] = {}
  account_summaries: list[dict[str, Any]] = []
  balance_points: list[dict[str, Any]] = []

  in_summary = False
  for ln in lines:
    low = ln.lower()
    if any(k in low for k in ("account summary", "portfolio summary", "your accounts")):
      in_summary = True
      continue
    if in_summary and any(k in low for k in ("income summary", "holdings", "activity", "core account")):
      if account_summaries:
        in_summary = False
    if not in_summary:
      continue
    if "total" in low and "beginning" not in low:
      # End of account summary table
      if account_summaries:
        in_summary = False
      continue

    # Match lines containing an account number like Z12-345678, X12345678, 234-567890, or masked XXX-XX1659
    m_acct = re.search(r"\b([A-Z]\d{2}-\d{6}|[A-Z]\d{7,9}|\d{3}-\d{6}|\d{8,10}|[A-Z*X]{2,3}-[A-Z*X]{1,3}\d{4})\b", ln)
    if not m_acct:
      continue
    acct_num = m_acct.group(1).replace("-", "")
    left_label = ln[:m_acct.start()].strip(" -|:\t")
    right_part = ln[m_acct.end():]
    raw_nums = [parse_number(tok) for tok in _MONEY_TOKEN_RE.findall(right_part)]
    nums = [n for n in raw_nums if n is not None]
    if not nums:
      continue

    acct_name = left_label or f"Fidelity {acct_num}"
    acct_id = normalize_account_id(acct_num, acct_name)
    acct_type, tax_bucket = classify_account_type(acct_name, acct_num)

    beg_val = nums[0] if len(nums) >= 2 else 0.0
    end_val = nums[-1]
    additions = 0.0
    withdrawals = 0.0
    change_val = round(end_val - beg_val, 2)
    if len(nums) >= 5:
      # Beginning, Additions, Subtractions, Change in Investment Value, Ending
      beg_val, additions, withdrawals, change_val, end_val = nums[0], nums[1], nums[2], nums[3], nums[4]
    elif len(nums) == 4:
      # Beginning, Net Additions, Change in Value, Ending
      beg_val, additions, change_val, end_val = nums[0], nums[1], nums[2], nums[3]
    elif len(nums) == 3:
      # Beginning, Change, Ending
      beg_val, change_val, end_val = nums[0], nums[1], nums[2]

    accounts[acct_id] = {
        "id": acct_id,
        "number": acct_num,
        "maskedNumber": mask_account_number(acct_num),
        "name": acct_name,
        "type": acct_type,
        "taxBucket": tax_bucket,
        "institution": "Fidelity",
    }
    account_summaries.append({
        "accountId": acct_id,
        "accountName": acct_name,
        "accountNumber": mask_account_number(acct_num),
        "beginningValue": round(beg_val, 2),
        "additions": round(additions, 2),
        "withdrawals": round(withdrawals, 2),
        "changeInValue": round(change_val, 2),
        "endingValue": round(end_val, 2),
    })
    balance_points.append({
        "date": period_end,
        "accountId": acct_id,
        "balance": round(end_val, 2),
        "source": "statement_pdf",
    })

  # 3. Single-account statement fallback (Beginning Account Value / Ending Account Value)
  def _find_labeled_amount(patterns: list[str]) -> float | None:
    for ln in lines:
      low = ln.lower()
      for pat in patterns:
        if pat in low:
          toks = [parse_number(t) for t in _MONEY_TOKEN_RE.findall(ln)]
          toks = [t for t in toks if t is not None]
          if toks:
            return toks[-1]
    return None

  if not account_summaries:
    beg_v = _find_labeled_amount(["beginning account value", "beginning portfolio value", "beginning value", "beginning balance"])
    end_v = _find_labeled_amount(["ending account value", "ending portfolio value", "ending value", "ending balance"])
    adds_v = _find_labeled_amount(["additions", "deposits", "contributions"]) or 0.0
    sub_v = _find_labeled_amount(["subtractions", "withdrawals"]) or 0.0
    chg_v = _find_labeled_amount(["change in investment value", "market change"])
    if end_v is not None:
      m_acct = re.search(r"Account\s*(?:#|Number)?[:\s]+([A-Z]?\d{2,3}-?\d{6,8})", joined_head, re.IGNORECASE)
      acct_num = m_acct.group(1).replace("-", "") if m_acct else ""
      m_name = re.search(r"(Individual[^\n]*|Roth IRA[^\n]*|Traditional IRA[^\n]*|Rollover IRA[^\n]*|401\(k\)[^\n]*|Health Savings[^\n]*|Cash Management[^\n]*)", joined_head, re.IGNORECASE)
      acct_name = m_name.group(1).strip() if m_name else (f"Fidelity {acct_num}" if acct_num else "Fidelity Statement Account")
      acct_id = normalize_account_id(acct_num, acct_name)
      acct_type, tax_bucket = classify_account_type(acct_name, acct_num)
      if beg_v is None:
        beg_v = end_v - (chg_v or 0.0) - adds_v + abs(sub_v)
      if chg_v is None:
        chg_v = round(end_v - beg_v - adds_v + abs(sub_v), 2)
      accounts[acct_id] = {
          "id": acct_id,
          "number": acct_num or acct_id,
          "maskedNumber": mask_account_number(acct_num or acct_id),
          "name": acct_name,
          "type": acct_type,
          "taxBucket": tax_bucket,
          "institution": "Fidelity",
      }
      account_summaries.append({
          "accountId": acct_id,
          "accountName": acct_name,
          "accountNumber": mask_account_number(acct_num or acct_id),
          "beginningValue": round(beg_v, 2),
          "additions": round(adds_v, 2),
          "withdrawals": round(-abs(sub_v), 2) if sub_v else 0.0,
          "changeInValue": round(chg_v, 2),
          "endingValue": round(end_v, 2),
      })
      balance_points.append({
          "date": period_end,
          "accountId": acct_id,
          "balance": round(end_v, 2),
          "source": "statement_pdf",
      })

  # 4. Extract Income Summary totals if present
  dividends = _find_labeled_amount(["taxable dividends", "total dividends", "dividends"]) or 0.0
  interest = _find_labeled_amount(["taxable interest", "total interest", "interest earned"]) or 0.0
  realized_gl = _find_labeled_amount(["net realized gain", "realized gain/loss", "total realized"]) or 0.0

  tot_beg = round(sum(a["beginningValue"] for a in account_summaries), 2)
  tot_add = round(sum(a["additions"] for a in account_summaries), 2)
  tot_wdr = round(sum(a["withdrawals"] for a in account_summaries), 2)
  tot_chg = round(sum(a["changeInValue"] for a in account_summaries), 2)
  tot_end = round(sum(a["endingValue"] for a in account_summaries), 2)

  stmt_id = hashlib.sha1(f"{period_start}|{period_end}|{filename}|{tot_end:.2f}".encode("utf-8")).hexdigest()[:14]
  preview = "\n".join(ln for ln in lines[:40] if ln.strip())[:2400]

  statement = {
      "id": stmt_id,
      "filename": filename or f"Statement_{period_end}.pdf",
      "periodStart": period_start,
      "periodEnd": period_end,
      "month": period_end[:7],
      "pageCount": page_count,
      "beginningValue": tot_beg,
      "additions": tot_add,
      "withdrawals": tot_wdr,
      "changeInValue": tot_chg,
      "endingValue": tot_end,
      "dividends": round(dividends, 2),
      "interest": round(interest, 2),
      "realizedGainLoss": round(realized_gl, 2),
      "accounts": account_summaries,
      "hasPdf": False,
      "parsedOk": bool(account_summaries),
      "textPreview": preview,
      "importedAt": _now_iso(),
  }

  return {
      "kind": "statement_pdf",
      "accounts": accounts,
      "statement": statement,
      "balanceHistory": balance_points,
      "rowCount": len(account_summaries),
  }


def parse_fidelity_file(
    filename: str,
    raw_bytes: bytes,
    *,
    archive_dir: Path | None = None,
    on_progress: Callable[[str, int, int, int], None] | None = None,
) -> dict[str, Any]:
  """Detect and parse any supported Fidelity or Empower CSV or PDF statement."""
  if on_progress:
    on_progress(f"Detecting file format for {filename}...", 0, 0, 6)
  kind = detect_file_kind(filename, raw_bytes)
  sha = _sha256_bytes(raw_bytes)
  if kind == "statement_pdf":
    if on_progress:
      on_progress(f"Extracting PDF text from {filename}...", 0, 0, 25)
    text, pages = _extract_pdf_text_and_pages(raw_bytes)
    if on_progress:
      on_progress(f"Parsing {pages or 'statement'} PDF pages...", 0, pages, 55)
    parsed = parse_statement_text(text, filename=filename, page_count=pages)
    if archive_dir is not None:
      stmt_id = parsed["statement"]["id"]
      pdf_path = archive_dir / f"{stmt_id}.pdf"
      write_bytes_atomic(pdf_path, raw_bytes, mode=0o600)
      parsed["statement"]["hasPdf"] = True
  elif kind == "positions_csv":
    if on_progress:
      on_progress(f"Parsing Fidelity Positions CSV ({filename})...", 0, 0, 35)
    parsed = parse_positions_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "activity_csv":
    if on_progress:
      on_progress(f"Parsing Fidelity Activity CSV ({filename})...", 0, 0, 35)
    parsed = parse_activity_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "empower_transactions_csv":
    parsed = parse_empower_transactions_csv(
        raw_bytes.decode("utf-8-sig", errors="replace"),
        filename=filename,
        on_progress=on_progress,
    )
  elif kind == "empower_balances_wide_csv":
    if on_progress:
      on_progress(f"Parsing Empower Net Worth / Balances CSV ({filename})...", 0, 0, 35)
    parsed = parse_empower_wide_balances_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "bofa_bank_csv":
    if on_progress:
      on_progress(f"Parsing Bank of America Checking/Savings CSV ({filename})...", 0, 0, 35)
    parsed = parse_bofa_bank_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "bofa_card_csv":
    if on_progress:
      on_progress(f"Parsing Bank of America Credit Card CSV ({filename})...", 0, 0, 35)
    parsed = parse_bofa_card_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "citi_csv":
    if on_progress:
      on_progress(f"Parsing Citi Bank/Card CSV ({filename})...", 0, 0, 35)
    parsed = parse_citi_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  elif kind == "balances_csv":
    if on_progress:
      on_progress(f"Parsing Balances CSV ({filename})...", 0, 0, 35)
    parsed = parse_balances_csv(raw_bytes.decode("utf-8-sig", errors="replace"), filename=filename)
  else:
    raise ValueError(
        f"Unrecognized CSV/PDF format for '{filename}'. "
        "Supported: Fidelity Positions/Activity/Balances CSVs, Statement PDFs, Bank of America CSVs, Citi CSVs, and Empower CSVs."
    )

  parsed["filename"] = filename
  parsed["sha256"] = sha
  parsed["sizeBytes"] = len(raw_bytes)
  if on_progress:
    rc = int(parsed.get("rowCount") or 0)
    on_progress(f"Parsed {rc:,} row(s) — linking accounts & deduplicating...", rc, rc, 68)
  return parsed


def _norm_acct_name(name: str) -> str:
  return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _is_empower_tx(tx: dict[str, Any]) -> bool:
  return tx.get("accountTypeFlag") == "Empower" or str(tx.get("id") or "").startswith("emp_")


def _cleanup_legacy_v1_empower(vault: dict[str, Any]) -> int:
  """Upgrade vaults containing pre-v2 Empower imports (which had ID collisions & unlinked dup accounts)."""
  imports = list(vault.get("imports") or [])
  has_legacy_emp = any(
      imp.get("kind") == "empower_transactions_csv" and int(imp.get("parserVersion") or 1) < EMPOWER_PARSER_VERSION
      for imp in imports
  )
  if not has_legacy_emp:
    return 0

  # Remove legacy Empower transactions so they re-ingest cleanly with v2 linking & dedup
  old_txs = list(vault.get("transactions") or [])
  kept_txs = [t for t in old_txs if not _is_empower_tx(t)]
  removed_txs = len(old_txs) - len(kept_txs)
  vault["transactions"] = kept_txs

  # Prune orphan $0 accounts that have no SnapTrade ID, positions, balances, orders, statements, or remaining txs
  used_aids: set[str] = set()
  for p in vault.get("positions") or []:
    if p.get("accountId"):
      used_aids.add(p["accountId"])
  for pt in vault.get("balanceHistory") or []:
    if pt.get("accountId"):
      used_aids.add(pt["accountId"])
  for o in vault.get("orders") or []:
    if o.get("accountId"):
      used_aids.add(o["accountId"])
  for t in kept_txs:
    if t.get("accountId"):
      used_aids.add(t["accountId"])
  for st in vault.get("statements") or []:
    for sa in st.get("accounts") or []:
      if sa.get("accountId"):
        used_aids.add(sa["accountId"])

  accts = vault.get("accounts") or {}
  for aid in list(accts.keys()):
    a = accts[aid]
    if not a.get("snapTradeId") and aid not in used_aids and not a.get("currentValue"):
      del accts[aid]
    elif a.get("snapTradeId"):
      # Repair legacy SnapTrade accounts misclassified by old hex-hash "457" bug or pre-v2 Visa rule
      nm = str(a.get("name") or "")
      if _is_masked_acct_name(nm) and a.get("type") == "401(k)":
        a["type"], a["taxBucket"] = ("Account", "other")
      elif not _is_masked_acct_name(nm):
        new_t, new_b = classify_account_type(nm)
        if new_b == "liability" and a.get("taxBucket") != "liability":
          a["type"], a["taxBucket"] = (new_t, new_b)

  vault["imports"] = [
      imp for imp in imports
      if not (imp.get("kind") == "empower_transactions_csv" and int(imp.get("parserVersion") or 1) < EMPOWER_PARSER_VERSION)
  ]
  return removed_txs


def _match_empower_accounts(
    vault: dict[str, Any],
    emp_accounts: dict[str, dict[str, Any]],
    emp_txs: list[dict[str, Any]],
) -> dict[str, str]:
  """3-tier deterministic linking from Empower account IDs -> existing live vault account IDs.

  Tier 1: Unambiguous last-4 account digits match (100% exact across banks/CDs/cards/brokerages).
  Tier 2: Exact normalized account name match (with non-conflicting last-4).
  Tier 3: High-confidence transaction fingerprint match (>=5 exact (date, amount) overlaps AND
          >=75% overlap containment against existing non-Empower transactions).
  """
  existing_accts: dict[str, dict[str, Any]] = vault.get("accounts") or {}
  # Candidate pool: existing accounts that are live (SnapTrade, valued, or have non-Empower data)
  candidates: dict[str, dict[str, Any]] = {}
  non_emp_txs_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for tx in vault.get("transactions") or []:
    if not _is_empower_tx(tx) and tx.get("accountId"):
      non_emp_txs_by_aid[tx["accountId"]].append(tx)

  for aid, a in existing_accts.items():
    if a.get("snapTradeId") or a.get("plaidAccountId") or a.get("currentValue") or aid in non_emp_txs_by_aid:
      candidates[aid] = a
  if not candidates:
    return {}

  cand_last4: dict[str, str] = {aid: _extract_last4_from_acct(a) for aid, a in candidates.items()}
  by_last4: dict[str, list[str]] = defaultdict(list)
  by_norm_name: dict[str, list[str]] = defaultdict(list)
  for aid, a in candidates.items():
    l4 = cand_last4[aid]
    if l4:
      by_last4[l4].append(aid)
    nn = _norm_acct_name(a.get("name", ""))
    if nn:
      by_norm_name[nn].append(aid)

  mapping: dict[str, str] = {}
  claimed: set[str] = set()

  # Tier 1: Last-4 match
  for e_aid, ea in emp_accounts.items():
    l4 = _extract_last4_from_acct(ea)
    if not l4:
      continue
    hits = [cid for cid in by_last4.get(l4, []) if cid not in claimed]
    if len(hits) == 1:
      mapping[e_aid] = hits[0]
      claimed.add(hits[0])
    elif len(hits) > 1:
      # Disambiguate by institution or taxBucket
      e_inst = (ea.get("institution") or "").lower()
      same_inst = [cid for cid in hits if (candidates[cid].get("institution") or "").lower() == e_inst]
      if len(same_inst) == 1:
        mapping[e_aid] = same_inst[0]
        claimed.add(same_inst[0])
      else:
        same_bk = [cid for cid in hits if candidates[cid].get("taxBucket") == ea.get("taxBucket")]
        if len(same_bk) == 1:
          mapping[e_aid] = same_bk[0]
          claimed.add(same_bk[0])

  # Tier 2: Exact normalized name match
  for e_aid, ea in emp_accounts.items():
    if e_aid in mapping:
      continue
    nn = _norm_acct_name(ea.get("name", ""))
    if not nn:
      continue
    e_l4 = _extract_last4_from_acct(ea)
    hits = [
        cid for cid in by_norm_name.get(nn, [])
        if cid not in claimed and (not e_l4 or not cand_last4[cid] or cand_last4[cid] == e_l4)
    ]
    if len(hits) == 1:
      mapping[e_aid] = hits[0]
      claimed.add(hits[0])

  # Tier 3: High-confidence (date, amount) transaction fingerprint match
  unmatched = [e_aid for e_aid in emp_accounts if e_aid not in mapping]
  if unmatched:
    st_fp: dict[str, Counter[tuple[str, float]]] = {}
    st_min_date: dict[str, str] = {}
    for cid, txs in non_emp_txs_by_aid.items():
      if cid in claimed or len(txs) < 5:
        continue
      st_fp[cid] = Counter((t["date"], round(float(t.get("amount") or 0.0), 2)) for t in txs)
      st_min_date[cid] = min(t["date"] for t in txs)

    if st_fp:
      emp_txs_by_aid: dict[str, list[tuple[str, float]]] = defaultdict(list)
      for t in emp_txs:
        if t["accountId"] in unmatched:
          emp_txs_by_aid[t["accountId"]].append((t["date"], round(float(t.get("amount") or 0.0), 2)))

      scored_pairs: list[tuple[tuple[float, int, int], str, str]] = []
      for e_aid in unmatched:
        etxs = emp_txs_by_aid.get(e_aid)
        if not etxs or len(etxs) < 5:
          continue
        ea = emp_accounts[e_aid]
        e_l4 = _extract_last4_from_acct(ea)
        for cid, s_cnt in st_fp.items():
          if e_l4 and cand_last4[cid] and e_l4 != cand_last4[cid]:
            continue
          smin = st_min_date[cid]
          e_in = [pair for pair in etxs if pair[0] >= smin]
          if len(e_in) < 5:
            continue
          e_cnt = Counter(e_in)
          inter = sum((e_cnt & s_cnt).values())
          denom = min(len(e_in), len(non_emp_txs_by_aid[cid]))
          ratio = inter / denom if denom else 0.0
          if inter >= 5 and ratio >= 0.75:
            bk_bonus = 1 if candidates[cid].get("taxBucket") == ea.get("taxBucket") else 0
            scored_pairs.append(((ratio, bk_bonus, inter), e_aid, cid))

      # Greedily assign highest-confidence 1-to-1 matches first
      scored_pairs.sort(key=lambda item: item[0], reverse=True)
      for _, e_aid, cid in scored_pairs:
        if e_aid not in mapping and cid not in claimed:
          mapping[e_aid] = cid
          claimed.add(cid)

  return mapping


def _propagate_account_name(vault: dict[str, Any], account_id: str, new_name: str) -> None:
  """Keep denormalized accountName fields in sync after enriching a masked account name."""
  for col in ("positions", "transactions", "orders"):
    for item in vault.get(col) or []:
      if item.get("accountId") == account_id:
        item["accountName"] = new_name


_GENERIC_INST_KEYS = frozenset({"", "other", "connected account", "plaid bank", "unknown"})


def _norm_inst_key(raw: Any) -> str:
  """Normalize institution string to canonical lowercase key (empty string if generic)."""
  s = str(raw or "").strip().lower()
  if not s or s in _GENERIC_INST_KEYS:
    return ""
  if "bank of america" in s or s in ("boa", "bofa"):
    return "bank of america"
  if "fidelity" in s:
    return "fidelity"
  if "schwab" in s:
    return "charles schwab"
  if "citi" in s:
    return "citi"
  if "chase" in s or "jpmorgan" in s or "jp morgan" in s:
    return "chase"
  if "vanguard" in s:
    return "vanguard"
  if "american express" in s or s == "amex":
    return "american express"
  if "discover" in s:
    return "discover"
  if "wells fargo" in s:
    return "wells fargo"
  if "capital one" in s:
    return "capital one"
  return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _insts_compatible(a_inst: Any, b_inst: Any, *, require_known: bool = False) -> bool:
  ka = _norm_inst_key(a_inst)
  kb = _norm_inst_key(b_inst)
  if require_known and (not ka or not kb):
    return False
  if not ka or not kb:
    return True
  return ka == kb


def _buckets_compatible(a_bk: Any, b_bk: Any) -> bool:
  ba = str(a_bk or "").strip().lower()
  bb = str(b_bk or "").strip().lower()
  if not ba or ba == "other" or not bb or bb == "other":
    return True
  return ba == bb


def _strip_trailing_mask_from_name(name: Any) -> str:
  """Normalize account name ignoring trailing masked digits (e.g. 'Adv Plus Banking - 5753' -> 'adv plus banking')."""
  s = re.sub(r"[\s\-–—•*xX]+\d{4}\s*$", "", str(name or "").strip())
  return _norm_acct_name(s)


def _bal_point_priority(p: dict[str, Any]) -> float:
  src = p.get("source", "")
  if src == "manual":
    return 5.0
  if src == "statement_pdf":
    return 4.0
  if src == "positions_csv":
    return 3.0
  if src == "plaid_api":
    if p.get("cash") is not None:
      return 3.0  # Live Plaid balance snapshot
    return 2.2  # Transaction-reconstructed daily bank/card history
  if src == "snaptrade_api":
    if p.get("cash") is not None:
      return 3.0  # Live balances/v2 snapshot
    if p.get("eodSnapshot"):
      return 2.4 if p.get("eodFallback") else 2.8
    return 2.0  # Reconstructed /balanceHistory estimate
  if src in ("balances_csv", "empower_csv"):
    return 2.0
  return 1.0


def _match_cross_provider_accounts(
    existing_accts: dict[str, dict[str, Any]],
    incoming_accts: dict[str, dict[str, Any]],
    incoming_kind: str,
) -> dict[str, str]:
  """Deterministic 1-to-1 matcher linking SnapTrade <-> Plaid accounts for the same physical account.

  Prevents double-counting when an institution (such as Bank of America) is connected
  through both SnapTrade and Plaid regardless of which provider finishes syncing first.
  Never links two accounts that belong to different institutions, conflicting tax buckets,
  different non-empty last-4 digits, or already carry a different ID from the same provider.
  """
  if not existing_accts or not incoming_accts:
    return {}

  same_provider_key = "snapTradeId" if incoming_kind == "snaptrade_api" else (
      "plaidAccountId" if incoming_kind == "plaid_api" else ""
  )

  # Candidate pool: existing accounts that do not already hold a different ID for incoming_kind
  candidates: dict[str, dict[str, Any]] = {}
  for eid, ea in existing_accts.items():
    if not isinstance(ea, dict):
      continue
    if str(eid).startswith("FA_"):
      continue
    candidates[eid] = ea

  if not candidates:
    return {}

  cand_l4 = {eid: _extract_last4_from_acct(ea) for eid, ea in candidates.items()}
  cand_inst = {eid: _norm_inst_key(ea.get("institution")) for eid, ea in candidates.items()}
  cand_norm = {eid: _norm_acct_name(ea.get("name", "")) for eid, ea in candidates.items()}
  cand_base = {eid: _strip_trailing_mask_from_name(ea.get("name", "")) for eid, ea in candidates.items()}

  mapping: dict[str, str] = {}
  claimed: set[str] = set()

  def _pair_allowed(inc_acct: dict[str, Any], eid: str) -> bool:
    if eid in claimed:
      return False
    ea = candidates[eid]
    if same_provider_key:
      inc_pid = str(inc_acct.get(same_provider_key) or "").strip()
      ex_pid = str(ea.get(same_provider_key) or "").strip()
      if ex_pid and inc_pid and ex_pid != inc_pid:
        return False
      if ex_pid and not inc_pid:
        return False
    if not _insts_compatible(inc_acct.get("institution"), ea.get("institution")):
      return False
    if not _buckets_compatible(inc_acct.get("taxBucket"), ea.get("taxBucket")):
      return False
    inc_l4 = _extract_last4_from_acct(inc_acct)
    ex_l4 = cand_l4[eid]
    if inc_l4 and ex_l4 and inc_l4 != ex_l4:
      return False
    return True

  def _pick_best(inc_acct: dict[str, Any], hits: list[str]) -> str | None:
    if not hits:
      return None
    if len(hits) == 1:
      return hits[0]
    inc_norm = _norm_acct_name(inc_acct.get("name", ""))
    exact_nm = [eid for eid in hits if inc_norm and cand_norm[eid] == inc_norm]
    if len(exact_nm) == 1:
      return exact_nm[0]
    inc_base = _strip_trailing_mask_from_name(inc_acct.get("name", ""))
    base_nm = [eid for eid in hits if inc_base and cand_base[eid] == inc_base]
    if len(base_nm) == 1:
      return base_nm[0]
    # Disambiguate by closest currentValue when balances are clearly separated
    inc_val = float(inc_acct.get("currentValue") or 0.0)
    scored = sorted(
        ((abs(float(candidates[eid].get("currentValue") or 0.0) - inc_val), eid) for eid in hits),
        key=lambda x: x[0],
    )
    if len(scored) >= 2 and scored[0][0] <= max(25.0, abs(inc_val) * 0.02) and scored[1][0] > scored[0][0] + 50.0:
      return scored[0][1]
    return None

  # Pass 1: Exact last-4 digits + compatible institution & taxBucket (100% deterministic for BofA/Citi/Chase)
  for orig_aid, inc_acct in incoming_accts.items():
    inc_l4 = _extract_last4_from_acct(inc_acct)
    if not inc_l4:
      continue
    hits = [eid for eid in candidates if cand_l4[eid] == inc_l4 and _pair_allowed(inc_acct, eid)]
    # Prefer candidates whose normalized institution strictly matches when known
    inc_ik = _norm_inst_key(inc_acct.get("institution"))
    if inc_ik:
      exact_inst = [eid for eid in hits if cand_inst[eid] == inc_ik]
      if exact_inst:
        hits = exact_inst
    chosen = _pick_best(inc_acct, hits)
    if chosen:
      mapping[orig_aid] = chosen
      claimed.add(chosen)

  # Pass 2: Exact normalized account name + compatible institution & taxBucket (non-conflicting last-4)
  for orig_aid, inc_acct in incoming_accts.items():
    if orig_aid in mapping:
      continue
    inc_norm = _norm_acct_name(inc_acct.get("name", ""))
    if not inc_norm:
      continue
    hits = [eid for eid in candidates if cand_norm[eid] == inc_norm and _pair_allowed(inc_acct, eid)]
    chosen = _pick_best(inc_acct, hits)
    if chosen:
      mapping[orig_aid] = chosen
      claimed.add(chosen)

  # Pass 3: Fallback when one side omitted mask/last-4 — same known institution + same taxBucket +
  #         same base name (ignoring trailing digits), requiring unique or close-balance match.
  for orig_aid, inc_acct in incoming_accts.items():
    if orig_aid in mapping:
      continue
    inc_ik = _norm_inst_key(inc_acct.get("institution"))
    inc_base = _strip_trailing_mask_from_name(inc_acct.get("name", ""))
    if not inc_ik or not inc_base:
      continue
    hits = [
        eid for eid in candidates
        if cand_inst[eid] == inc_ik
        and cand_base[eid] == inc_base
        and _pair_allowed(inc_acct, eid)
        and (not _extract_last4_from_acct(inc_acct) or not cand_l4[eid])
    ]
    if len(hits) == 1:
      mapping[orig_aid] = hits[0]
      claimed.add(hits[0])
    elif len(hits) > 1:
      chosen = _pick_best(inc_acct, hits)
      if chosen:
        mapping[orig_aid] = chosen
        claimed.add(chosen)

  return mapping


_CUSIP_SYM_RE = re.compile(r"^[A-Z0-9]{8,12}$")


def _looks_like_cusip(sym: Any) -> bool:
  s = str(sym or "").strip().upper()
  return len(s) >= 8 and any(ch.isdigit() for ch in s) and bool(_CUSIP_SYM_RE.match(s))


def _norm_sec_desc(desc: Any) -> str:
  s = re.sub(r"[^A-Z0-9]+", " ", str(desc or "").upper()).strip()
  return re.sub(r"\s+", " ", s)


def _sec_descs_match(d1: str, d2: str) -> bool:
  if not d1 or not d2 or len(d1) < 6 or len(d2) < 6:
    return False
  if d1 == d2:
    return True
  short_d, long_d = (d1, d2) if len(d1) <= len(d2) else (d2, d1)
  if len(short_d) >= 12 and long_d.startswith(short_d):
    return True
  t1 = {w for w in d1.split() if len(w) >= 2}
  t2 = {w for w in d2.split() if len(w) >= 2}
  if len(t1) >= 2 and len(t2) >= 2:
    inter = len(t1 & t2)
    if inter >= 2 and (inter / max(1, min(len(t1), len(t2)))) >= 0.75:
      return True
  return False


def _match_holdings_overlap(
    pos_a: list[dict[str, Any]],
    pos_b: list[dict[str, Any]],
) -> tuple[float, float, dict[str, str]]:
  """Compare non-cash holdings between two accounts (A = file/CSV, B = canonical SnapTrade).

  Bridges CUSIP-vs-ticker discrepancies (e.g. Fidelity NetBenefits 401(k) CSV reporting CUSIP
  `72200B102` vs SnapTrade Akoya reporting ticker `PAFP` for identical fund `PIMCO STABLE INC II`
  with identical share count and value).

  Returns `(coverage_a, coverage_b, cusip_to_ticker_aliases)`.
  """
  nc_a = [
      p for p in pos_a
      if isinstance(p, dict) and not p.get("isCoreCash") and abs(float(p.get("currentValue") or 0.0)) > 1.0
  ]
  nc_b = [
      p for p in pos_b
      if isinstance(p, dict) and not p.get("isCoreCash") and abs(float(p.get("currentValue") or 0.0)) > 1.0
  ]
  if not nc_a or not nc_b:
    return (0.0, 0.0, {})

  tot_a = sum(abs(float(p.get("currentValue") or 0.0)) for p in nc_a)
  tot_b = sum(abs(float(p.get("currentValue") or 0.0)) for p in nc_b)
  if tot_a <= 1.0 or tot_b <= 1.0:
    return (0.0, 0.0, {})

  used_b: set[int] = set()
  matched_a = 0.0
  matched_b = 0.0
  aliases: dict[str, str] = {}

  for pa in nc_a:
    sa = str(pa.get("symbol") or "").strip().upper()
    da = _norm_sec_desc(pa.get("description"))
    qa = float(pa.get("quantity") or 0.0)
    va = float(pa.get("currentValue") or 0.0)
    pxa = float(pa.get("lastPrice") or 0.0)
    best_idx = -1
    best_err = float("inf")
    for idx_b, pb in enumerate(nc_b):
      if idx_b in used_b:
        continue
      sb = str(pb.get("symbol") or "").strip().upper()
      db = _norm_sec_desc(pb.get("description"))
      qb = float(pb.get("quantity") or 0.0)
      vb = float(pb.get("currentValue") or 0.0)
      pxb = float(pb.get("lastPrice") or 0.0)

      sym_same = bool(sa and sb and sa == sb)
      desc_same = _sec_descs_match(da, db)
      if not sym_same and not desc_same:
        continue

      # Require strict share quantity match (<= 0.5% or 0.01 sh) and value/price agreement
      if qa > 1e-6 and qb > 1e-6:
        qty_tol = max(0.01, 0.005 * max(abs(qa), abs(qb)))
        if abs(qa - qb) > qty_tol:
          continue
      else:
        continue
      val_tol = max(25.0, 0.025 * max(abs(va), abs(vb)))
      if abs(va - vb) > val_tol:
        continue
      if pxa > 0.0 and pxb > 0.0:
        if abs(pxa - pxb) > max(0.05, 0.025 * max(pxa, pxb)):
          continue

      err = abs(qa - qb) + abs(va - vb) * 0.001 + (0.0 if sym_same else 0.0001)
      if err < best_err:
        best_err = err
        best_idx = idx_b

    if best_idx >= 0:
      used_b.add(best_idx)
      pb = nc_b[best_idx]
      matched_a += abs(va)
      matched_b += abs(float(pb.get("currentValue") or 0.0))
      sb = str(pb.get("symbol") or "").strip().upper()
      if sa and sb and sa != sb:
        if _looks_like_cusip(sa) and not _looks_like_cusip(sb):
          aliases[sa] = sb
        elif _looks_like_cusip(sb) and not _looks_like_cusip(sa):
          aliases[sb] = sa

  return (matched_a / tot_a, matched_b / tot_b, aliases)


def _match_accounts_by_holdings(
    target_accts: dict[str, dict[str, Any]],
    target_positions: list[dict[str, Any]],
    source_accts: dict[str, dict[str, Any]],
    source_positions: list[dict[str, Any]],
    *,
    already_claimed: set[str] | None = None,
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
  """Match file/CSV-only accounts onto canonical SnapTrade accounts via holdings overlap or altAccountIds.

  Never matches two accounts that both carry distinct `snapTradeId`s.
  Returns `(src_aid -> target_aid, target_aid -> {cusip: ticker})`.
  """
  if not target_accts or not source_accts:
    return ({}, {})

  tgt_pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for p in target_positions:
    if isinstance(p, dict) and p.get("accountId"):
      tgt_pos_by_aid[str(p["accountId"])].append(p)

  src_pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for p in source_positions:
    if isinstance(p, dict) and p.get("accountId"):
      src_pos_by_aid[str(p["accountId"])].append(p)

  claimed: set[str] = set(already_claimed or ())
  mapping: dict[str, str] = {}
  aliases_by_target: dict[str, dict[str, str]] = {}

  # Pass 1: Direct saved `altAccountIds` alias lookup (e.g. Fidelity NetBenefits plan ID '75596' -> '2106422374')
  alt_to_target: dict[str, str] = {}
  for tid, ta in target_accts.items():
    if not isinstance(ta, dict) or str(tid).startswith("FA_"):
      continue
    for alt in ta.get("altAccountIds") or []:
      alt_s = str(alt or "").strip()
      if alt_s and alt_s not in alt_to_target:
        alt_to_target[alt_s] = tid

  for sid, sa in source_accts.items():
    if not isinstance(sa, dict) or str(sid).startswith("FA_"):
      continue
    hit = alt_to_target.get(str(sid).strip())
    if hit and hit not in claimed and hit in target_accts:
      mapping[sid] = hit
      claimed.add(hit)
      _, _, als = _match_holdings_overlap(src_pos_by_aid.get(sid, []), tgt_pos_by_aid.get(hit, []))
      if als:
        aliases_by_target.setdefault(hit, {}).update(als)

  # Pass 2: Strict holdings-fingerprint match (same known institution, compatible taxBucket, >= 80% matched holdings)
  for sid, sa in source_accts.items():
    if sid in mapping or not isinstance(sa, dict) or str(sid).startswith("FA_"):
      continue
    s_pos = src_pos_by_aid.get(sid, [])
    if not s_pos:
      continue
    s_snap = str(sa.get("snapTradeId") or "").strip()
    s_val = float(sa.get("currentValue") or 0.0)
    s_type = str(sa.get("type") or "").lower()
    hits: list[tuple[float, str, dict[str, str]]] = []
    for tid, ta in target_accts.items():
      if tid in claimed or tid == sid or not isinstance(ta, dict) or str(tid).startswith("FA_"):
        continue
      t_snap = str(ta.get("snapTradeId") or "").strip()
      # Never merge two distinct SnapTrade accounts or two non-SnapTrade accounts without SnapTrade anchor
      if s_snap and t_snap:
        continue
      if not s_snap and not t_snap:
        continue
      if not _insts_compatible(sa.get("institution"), ta.get("institution"), require_known=True):
        continue
      if not _buckets_compatible(sa.get("taxBucket"), ta.get("taxBucket")):
        continue
      t_type = str(ta.get("type") or "").lower()
      # Never link a 401(k)/403(b) plan onto a non-retirement brokerage/cash account
      if ("401" in s_type or "403" in s_type) and ta.get("taxBucket") not in ("tax_deferred", "tax_free", "other", None, ""):
        continue
      if ("401" in t_type or "403" in t_type) and sa.get("taxBucket") not in ("tax_deferred", "tax_free", "other", None, ""):
        continue
      t_val = float(ta.get("currentValue") or 0.0)
      if abs(s_val) > 1.0 and abs(t_val) > 1.0:
        if abs(s_val - t_val) > max(50.0, 0.03 * max(abs(s_val), abs(t_val))):
          continue
      cov_s, cov_t, als = _match_holdings_overlap(s_pos, tgt_pos_by_aid.get(tid, []))
      if cov_s >= 0.80 and cov_t >= 0.80:
        hits.append((min(cov_s, cov_t), tid, als))

    if len(hits) == 1:
      _, chosen, als = hits[0]
      mapping[sid] = chosen
      claimed.add(chosen)
      if als:
        aliases_by_target.setdefault(chosen, {}).update(als)

  return (mapping, aliases_by_target)


def _record_alt_account_id(acct: dict[str, Any], alt_id: str) -> None:
  alt_s = str(alt_id or "").strip()
  cur_id = str(acct.get("id") or "").strip()
  if not alt_s or alt_s == cur_id:
    return
  alts = [str(x).strip() for x in (acct.get("altAccountIds") or []) if str(x or "").strip()]
  if alt_s not in alts:
    alts.append(alt_s)
    acct["altAccountIds"] = sorted(alts)


def deduplicate_cross_provider_accounts(vault: dict[str, Any]) -> int:
  """Idempotently merge already-duplicated accounts in a vault (SnapTrade+Plaid AND SnapTrade+CSV/file).

  Self-heals vaults where:
  1. Plaid synced Bank of America before SnapTrade (`(snapTradeId-only, plaidAccountId-only)` pairs).
  2. Fidelity NetBenefits / brokerage Positions CSV imported an account under an alternate plan ID
     & CUSIP (e.g. `75596` / `YINJUN 401K` / `72200B102`) that already exists via SnapTrade Akoya
     under a different account ID & ticker (e.g. `2106422374` / `LENOVO SAVINGS PLAN` / `PAFP`).

  Unifies each duplicate pair into the canonical SnapTrade account while preserving all transactions,
  balance history, orders, positions, cost basis, statements, and user overrides with zero double-counting.
  Returns the number of duplicate accounts merged.
  """
  if not isinstance(vault, dict):
    return 0
  accts = vault.get("accounts")
  if not isinstance(accts, dict) or len(accts) < 2:
    return 0

  snap_all = {
      aid: a for aid, a in accts.items()
      if isinstance(a, dict) and a.get("snapTradeId")
  }
  snap_only = {
      aid: a for aid, a in snap_all.items()
      if not a.get("plaidAccountId")
  }
  plaid_only = {
      aid: a for aid, a in accts.items()
      if isinstance(a, dict) and a.get("plaidAccountId") and not a.get("snapTradeId")
  }
  file_only = {
      aid: a for aid, a in accts.items()
      if isinstance(a, dict)
      and not a.get("snapTradeId")
      and not a.get("plaidAccountId")
      and not str(aid).startswith("FA_")
  }

  merges: dict[str, str] = {}  # drop_aid -> keep_snap_aid
  aliases_by_keep: dict[str, dict[str, str]] = {}

  # A. Match Plaid-only accounts onto their SnapTrade-only counterparts
  if snap_only and plaid_only:
    pair_map = _match_cross_provider_accounts(snap_only, plaid_only, "plaid_api")
    for pl_aid, st_aid in pair_map.items():
      if pl_aid == st_aid or pl_aid not in accts or st_aid not in accts:
        continue
      if not _insts_compatible(accts[pl_aid].get("institution"), accts[st_aid].get("institution"), require_known=True):
        continue
      merges[pl_aid] = st_aid

  # B. Match CSV/file-only accounts (e.g. 401(k) plan ID '75596') onto SnapTrade accounts via holdings overlap
  if snap_all and file_only:
    vault_pos = vault.get("positions") or []
    h_map, h_aliases = _match_accounts_by_holdings(
        snap_all, vault_pos, file_only, vault_pos, already_claimed=set(merges.values())
    )
    for csv_aid, st_aid in h_map.items():
      if csv_aid == st_aid or csv_aid not in accts or st_aid not in accts:
        continue
      if not _insts_compatible(accts[csv_aid].get("institution"), accts[st_aid].get("institution"), require_known=True):
        continue
      merges[csv_aid] = st_aid
      if st_aid in h_aliases:
        aliases_by_keep.setdefault(st_aid, {}).update(h_aliases[st_aid])

  if not merges:
    return 0

  # 1. Merge account metadata onto surviving SnapTrade canonical account
  for drop_aid, keep_aid in merges.items():
    keep = accts[keep_aid]
    drop = accts[drop_aid]
    _record_alt_account_id(keep, drop_aid)
    for alt in drop.get("altAccountIds") or []:
      _record_alt_account_id(keep, str(alt))
    if keep_aid in aliases_by_keep:
      sym_als = dict(keep.get("symbolAliases") or {})
      sym_als.update(aliases_by_keep[keep_aid])
      keep["symbolAliases"] = sym_als
    for pk in ("plaidAccountId", "plaidItemId"):
      if drop.get(pk):
        keep[pk] = drop[pk]
        keep["txSyncPending"] = False
    for k in ("last4", "maskedNumber", "number", "institution"):
      if drop.get(k) and not keep.get(k):
        keep[k] = drop[k]
    keep_name = str(keep.get("name") or "").strip()
    drop_name = str(drop.get("name") or "").strip()
    if drop_name and not _is_masked_acct_name(drop_name) and (not keep_name or _is_masked_acct_name(keep_name)):
      keep["name"] = drop_name
    if drop.get("taxBucket") and drop.get("taxBucket") != "other" and keep.get("taxBucket") in (None, "", "other"):
      keep["taxBucket"] = drop["taxBucket"]
      if drop.get("type"):
        keep["type"] = drop["type"]

    # Enrich account costBasis/totalGain when SnapTrade reported dummy costBasis == currentValue (totalGain == 0)
    k_val = float(keep.get("currentValue") or 0.0)
    k_cb = float(keep.get("costBasis") or 0.0)
    k_tg = float(keep.get("totalGain") or 0.0)
    d_cb = float(drop.get("costBasis") or 0.0)
    d_tg = float(drop.get("totalGain") or 0.0)
    if abs(k_tg) < 0.01 and abs(k_cb - k_val) <= 0.05 and d_cb > 0.0 and abs(d_tg) >= 0.01:
      keep["costBasis"] = round(d_cb, 2)
      keep["totalGain"] = round(d_tg, 2)

    keep_asof = str(keep.get("asOf") or "")
    drop_asof = str(drop.get("asOf") or "")
    # Prefer strictly newer balance; on same date, prefer live Plaid balance for cash/liability accounts
    prefer_drop_bal = (drop_asof > keep_asof) or (
        drop_asof == keep_asof and bool(drop.get("plaidAccountId")) and keep.get("taxBucket") in ("cash", "liability")
    )
    if prefer_drop_bal and drop.get("currentValue") is not None:
      keep["currentValue"] = drop["currentValue"]
      if keep.get("taxBucket") in ("cash", "liability"):
        keep["cashValue"] = drop.get("cashValue", drop["currentValue"])
        keep["investedValue"] = drop.get("investedValue", 0.0)
      if drop_asof:
        keep["asOf"] = drop_asof
    keep.pop("clearedAt", None)

  # 2. Remap & deduplicate positions (keep surviving account's positions; enrich costBasis/cusip from CSV twin)
  old_pos = vault.get("positions") or []
  keep_has_pos = {p.get("accountId") for p in old_pos if isinstance(p, dict) and p.get("accountId") in merges.values()}
  drop_pos_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for p in old_pos:
    if isinstance(p, dict) and p.get("accountId") in merges:
      drop_pos_by_target[merges[p["accountId"]]].append(p)
  new_pos: list[dict[str, Any]] = []
  for p in old_pos:
    if not isinstance(p, dict):
      continue
    aid = p.get("accountId")
    if aid in merges:
      target = merges[aid]
      if target in keep_has_pos:
        continue
      p_copy = dict(p)
      p_copy["accountId"] = target
      p_copy["accountName"] = accts[target].get("name") or p_copy.get("accountName")
      new_pos.append(p_copy)
    else:
      if aid in drop_pos_by_target:
        # Enrich canonical SnapTrade position with real costBasis/totalGain & CUSIP from merged CSV twin
        sym_k = str(p.get("symbol") or "").strip().upper()
        desc_k = _norm_sec_desc(p.get("description"))
        als_k = aliases_by_keep.get(aid) or {}
        for dp in drop_pos_by_target[aid]:
          sym_d = str(dp.get("symbol") or "").strip().upper()
          desc_d = _norm_sec_desc(dp.get("description"))
          if sym_d == sym_k or als_k.get(sym_d) == sym_k or _sec_descs_match(desc_d, desc_k):
            if _looks_like_cusip(sym_d) and not p.get("cusip"):
              p["cusip"] = sym_d
            pv = float(p.get("currentValue") or 0.0)
            pcb = float(p.get("costBasis") or 0.0)
            ptg = float(p.get("totalGain") or 0.0)
            dcb = float(dp.get("costBasis") or 0.0)
            dtg = float(dp.get("totalGain") or 0.0)
            if abs(ptg) < 0.01 and abs(pcb - pv) <= 0.05 and dcb > 0.0 and abs(dtg) >= 0.01:
              p["costBasis"] = round(dcb, 2)
              if dp.get("avgCost"):
                p["avgCost"] = dp["avgCost"]
              p["totalGain"] = round(dtg, 2)
              if dp.get("totalGainPct") is not None:
                p["totalGainPct"] = dp["totalGainPct"]
            break
      new_pos.append(p)
  # Sync single synthetic CASH row on merged deposit accounts to unified currentValue
  pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for p in new_pos:
    pos_by_aid[str(p.get("accountId") or "")].append(p)
  for keep_aid in set(merges.values()):
    k_pos = pos_by_aid.get(keep_aid, [])
    k_val = float(accts[keep_aid].get("currentValue") or 0.0)
    if len(k_pos) == 1 and k_pos[0].get("isCoreCash") and k_pos[0].get("symbol") == "CASH" and k_val > 0.0:
      k_pos[0]["currentValue"] = round(k_val, 2)
      k_pos[0]["quantity"] = round(k_val, 2)
      k_pos[0]["costBasis"] = round(k_val, 2)
  vault["positions"] = new_pos

  # 3. Remap & deduplicate transactions (by ID and cross-source (accountId, date, amount))
  old_txs = vault.get("transactions") or []
  # Prioritize Plaid / SnapTrade non-Empower rows first so Empower/legacy CSV overlaps drop cleanly
  remapped_txs: list[dict[str, Any]] = []
  seen_tx_ids: set[str] = set()
  for t in old_txs:
    if not isinstance(t, dict):
      continue
    tid = t.get("id")
    if tid and tid in seen_tx_ids:
      continue
    if tid:
      seen_tx_ids.add(tid)
    t_copy = dict(t)
    aid = t_copy.get("accountId")
    if aid in merges:
      target = merges[aid]
      t_copy["accountId"] = target
      t_copy["accountName"] = accts[target].get("name") or t_copy.get("accountName")
    remapped_txs.append(t_copy)
  # Drop duplicate Empower / BofA CSV / SnapTrade rows overlapping a Plaid tx on the merged accounts
  merged_targets = set(merges.values())
  plaid_sig_counts: Counter[tuple[str, str, float]] = Counter()
  for t in remapped_txs:
    if t.get("accountId") in merged_targets and t.get("accountTypeFlag") == "Plaid":
      plaid_sig_counts[(str(t.get("accountId")), str(t.get("date") or ""), round(float(t.get("amount") or 0.0), 2))] += 1
  if plaid_sig_counts:
    deduped_txs: list[dict[str, Any]] = []
    consumed: Counter[tuple[str, str, float]] = Counter()
    for t in remapped_txs:
      aid = str(t.get("accountId") or "")
      if aid in merged_targets and t.get("accountTypeFlag") != "Plaid":
        sig = (aid, str(t.get("date") or ""), round(float(t.get("amount") or 0.0), 2))
        if consumed[sig] < plaid_sig_counts[sig]:
          consumed[sig] += 1
          continue
      deduped_txs.append(t)
    remapped_txs = deduped_txs
  remapped_txs.sort(key=lambda t: (t.get("date") or "", t.get("id") or ""))
  vault["transactions"] = remapped_txs

  # 4. Remap orders
  if isinstance(vault.get("orders"), list):
    by_oid: dict[str, dict[str, Any]] = {}
    for o in vault["orders"]:
      if not isinstance(o, dict):
        continue
      o_copy = dict(o)
      aid = o_copy.get("accountId")
      if aid in merges:
        target = merges[aid]
        o_copy["accountId"] = target
        o_copy["accountName"] = accts[target].get("name") or o_copy.get("accountName")
      oid = o_copy.get("id")
      if oid:
        by_oid[oid] = o_copy
    vault["orders"] = sorted(
        by_oid.values(),
        key=lambda o: o.get("timePlaced") or o.get("timeUpdated") or "",
        reverse=True,
    )[:500]

  # 5. Remap & deduplicate balanceHistory (keeping higher priority point per (date, accountId))
  by_bh_key: dict[tuple[str, str], dict[str, Any]] = {}
  for pt in vault.get("balanceHistory") or []:
    if not isinstance(pt, dict) or not pt.get("date") or not pt.get("accountId"):
      continue
    pt_copy = dict(pt)
    if pt_copy["accountId"] in merges:
      pt_copy["accountId"] = merges[pt_copy["accountId"]]
    key = (pt_copy["date"], pt_copy["accountId"])
    prev = by_bh_key.get(key)
    if prev is None or _bal_point_priority(pt_copy) >= _bal_point_priority(prev):
      by_bh_key[key] = pt_copy
  vault["balanceHistory"] = sorted(by_bh_key.values(), key=lambda p: (p["date"], p["accountId"]))

  # 6. Remap & deduplicate positionSnapshots so historical snapshot totals don't double-count
  if isinstance(vault.get("positionSnapshots"), list):
    new_snaps: list[dict[str, Any]] = []
    for snap in vault["positionSnapshots"]:
      if not isinstance(snap, dict):
        continue
      sa = snap.get("accounts")
      if not isinstance(sa, dict) or not any(k in merges for k in sa):
        new_snaps.append(snap)
        continue
      merged_sa: dict[str, float] = {}
      for k, v in sa.items():
        tk = merges.get(k, k)
        if tk not in merged_sa or k == tk:
          merged_sa[tk] = v
      s_copy = dict(snap)
      s_copy["accounts"] = merged_sa
      s_copy["totalValue"] = round(sum(float(v or 0.0) for v in merged_sa.values()), 2)
      s_copy["key"] = f"{s_copy.get('date', '')}|" + ",".join(sorted(merged_sa.keys()))
      new_snaps.append(s_copy)
    vault["positionSnapshots"] = new_snaps

  # 7. Remap statements
  if isinstance(vault.get("statements"), list):
    for st in vault["statements"]:
      if not isinstance(st, dict) or not isinstance(st.get("accounts"), list):
        continue
      seen_sa: set[str] = set()
      remapped_sa: list[dict[str, Any]] = []
      for sa in st["accounts"]:
        if not isinstance(sa, dict):
          continue
        sa_copy = dict(sa)
        if sa_copy.get("accountId") in merges:
          target = merges[sa_copy["accountId"]]
          sa_copy["accountId"] = target
          sa_copy["accountName"] = accts[target].get("name") or sa_copy.get("accountName")
        aid = str(sa_copy.get("accountId") or "")
        if aid and aid in seen_sa:
          continue
        if aid:
          seen_sa.add(aid)
        remapped_sa.append(sa_copy)
      st["accounts"] = remapped_sa

  # 8. Remap Spending per-institution saved account selection & holding class account overrides cleanly
  settings = vault.get("settings")
  if isinstance(settings, dict) and isinstance(settings.get("spendingAccountSelection"), dict):
    sel_map = settings["spendingAccountSelection"]
    for inst_k, id_list in list(sel_map.items()):
      if isinstance(id_list, list):
        dedup_ids: list[str] = []
        for raw_id in id_list:
          mapped = merges.get(str(raw_id), str(raw_id))
          if mapped not in dedup_ids:
            dedup_ids.append(mapped)
        sel_map[inst_k] = dedup_ids
  if isinstance(settings, dict) and isinstance(settings.get("nwAccountIds"), list):
    dedup_nw_ids: list[str] = []
    for raw_id in settings["nwAccountIds"]:
      mapped = merges.get(str(raw_id), str(raw_id))
      if mapped and mapped not in dedup_nw_ids:
        dedup_nw_ids.append(mapped)
    settings["nwAccountIds"] = dedup_nw_ids
  if isinstance(settings, dict) and isinstance(settings.get("holdingClassOverrides"), dict):
    hc_map = settings["holdingClassOverrides"]
    all_sym_aliases: dict[str, str] = {}
    for _als in aliases_by_keep.values():
      all_sym_aliases.update(_als)
    remapped_hc: dict[str, Any] = {}
    for k, v in hc_map.items():
      ks = str(k or "")
      if "|" in ks:
        aid_p, sym_p = ks.split("|", 1)
        new_aid = merges.get(aid_p, aid_p)
        new_sym = (aliases_by_keep.get(new_aid) or {}).get(sym_p.upper(), sym_p)
        remapped_hc[f"{new_aid}|{new_sym}"] = v
      else:
        mapped_sym = all_sym_aliases.get(ks.upper(), ks)
        if mapped_sym != ks and mapped_sym in hc_map:
          continue
        remapped_hc[mapped_sym] = v
    settings["holdingClassOverrides"] = remapped_hc

  # 9. Remove duplicate account shells & refresh dayGain on surviving accounts
  for drop_aid in merges:
    accts.pop(drop_aid, None)

  bh_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for pt in vault["balanceHistory"]:
    bh_by_aid[pt["accountId"]].append(pt)
  for keep_aid in merged_targets:
    acct_obj = accts.get(keep_aid)
    if not isinstance(acct_obj, dict):
      continue
    is_pos_csv = acct_obj.get("positionsSource") == "positions_csv"
    if acct_obj.get("dayGainSource") == "broker" and not is_pos_csv:
      continue
    as_of = str(acct_obj.get("asOf") or "")
    pts = bh_by_aid.get(keep_aid, [])
    if not as_of or not pts:
      continue
    try:
      cur_d = dt.date.fromisoformat(as_of)
    except ValueError:
      continue
    prev_pt = None
    for pt in reversed(pts):
      if pt["date"] < as_of and pt.get("balance") is not None:
        prev_pt = pt
        break
    if prev_pt is not None:
      try:
        gap = (cur_d - dt.date.fromisoformat(prev_pt["date"])).days
      except ValueError:
        gap = 99
      if 1 <= gap <= 7:
        acct_obj["dayGain"] = round(float(acct_obj.get("currentValue") or 0.0) - float(prev_pt["balance"]), 2)
        acct_obj["dayPrevDate"] = prev_pt["date"]
        acct_obj["dayGainSource"] = "balance_history"

  return len(merges)


def _parse_iso_utc(raw: Any) -> dt.datetime | None:
  s = str(raw or "").strip()
  if not s:
    return None
  try:
    norm = s[:-1] + "+00:00" if s.endswith("Z") else s
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is None:
      return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)
  except ValueError:
    return None


def _should_preserve_csv_override(
    cur: dict[str, Any],
    incoming_acct: dict[str, Any],
    snap_date: str,
) -> bool:
  """Return True when a delayed brokerage SnapTrade sync would clobber a fresher Positions CSV.

  Fidelity's Akoya API is institution='delayed' (End-of-Day batch only). When the user
  imports today's live Portfolio_Positions_*.csv after trading intraday, subsequent
  auto-syncs must keep the fresh CSV holdings/valuation until Fidelity's overnight batch
  genuinely updates (either a new calendar day for unchanged shares, or updated holdings
  once the intraday trades settle — protecting across weekends/holidays up to 4 days).
  """
  if cur.get("positionsSource") != "positions_csv":
    return False
  inst_fresh = str(incoming_acct.get("institutionFreshness") or cur.get("institutionFreshness") or "").strip().lower()
  if inst_fresh != "delayed":
    return False

  csv_date = str(cur.get("csvOverrideDate") or cur.get("asOf") or "")[:10]
  if not csv_date or not snap_date:
    return False
  try:
    gap_days = (dt.date.fromisoformat(snap_date[:10]) - dt.date.fromisoformat(csv_date)).days
  except ValueError:
    return False
  if gap_days < 0:
    return True
  if gap_days > 4:
    return False

  cur_csv_sig = str(cur.get("positionsSig") or "")
  old_snap_sig = str(cur.get("csvOverrideSnapSig") or "")
  new_snap_sig = str(incoming_acct.get("positionsSig") or "")
  changed_holdings = bool(cur.get("csvOverrideChangedHoldings"))
  stale_sigs = {
      str(s)
      for s in ([old_snap_sig] + list(cur.get("csvOverrideStaleSigs") or []))
      if s
  }

  # Determine whether delayed SnapTrade is still returning a stale pre-CSV snapshot:
  # 1. When the CSV changed actual security share holdings (`cur_csv_sig not in stale_sigs`,
  #    e.g. selling YINN/ETHT/SOXX and buying TSLZ/ETHD), intraday/post-close market price
  #    fluctuations on those stale shares (and minor cash sweep ticks) MUST NOT break
  #    protection: as long as SnapTrade still reports the exact pre-trade share signature,
  #    Fidelity's overnight batch has definitely not settled today's trades yet.
  # 2. When share quantities did NOT change (`cur_csv_sig in stale_sigs`), compare cashValue
  #    (and currentValue ONLY for ALL_CASH accounts whose value doesn't move with stock quotes).
  old_snap_val = cur.get("csvOverrideSnapValue")
  old_snap_cash = cur.get("csvOverrideSnapCash")
  inc_val = float(incoming_acct.get("currentValue") or 0.0)
  inc_cash = float(incoming_acct.get("cashValue") or 0.0)
  still_stale_sig = bool(stale_sigs) and (new_snap_sig in stale_sigs)
  still_stale_cash = (old_snap_cash is None) or (abs(inc_cash - float(old_snap_cash)) <= 1.0)
  still_stale_val = (old_snap_val is None) or (abs(inc_val - float(old_snap_val)) <= 1.0)

  sig_changed = bool(cur_csv_sig and stale_sigs and cur_csv_sig not in stale_sigs)
  if sig_changed:
    snap_unchanged = still_stale_sig
  elif old_snap_sig == "ALL_CASH":
    snap_unchanged = still_stale_sig and still_stale_cash and still_stale_val
  elif stale_sigs:
    # Equity/ETF account with identical share counts (e.g. cash-only deposit/withdrawal):
    # ignore equity market price moves (`inc_val`), gate on share signature + cash balance.
    snap_unchanged = still_stale_sig and still_stale_cash
  else:
    snap_unchanged = (new_snap_sig == old_snap_sig) and still_stale_cash and still_stale_val

  # Rule A: Same calendar day — keep fresher CSV whenever delayed brokerage is still returning
  # the exact pre-CSV stale snapshot (holdings OR cash/pending transfer), or hasn't synced newer.
  if gap_days == 0:
    if changed_holdings and snap_unchanged:
      return True
    csv_dt = _parse_iso_utc(cur.get("csvOverrideAt") or cur.get("positionsUpdatedAt"))
    broker_dt = _parse_iso_utc(incoming_acct.get("brokerSyncedAt"))
    if broker_dt is None or csv_dt is None or broker_dt <= csv_dt:
      return True
    return False

  # Rule B: Subsequent day(s) within 4-day settlement/holiday window — preserve ONLY when
  # the CSV had genuinely different holdings or cash/transfer balance and SnapTrade is STILL
  # returning the exact same pre-trade/pre-transfer snapshot!
  return changed_holdings and snap_unchanged


def merge_parsed_into_vault(vault: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
  """Deterministically merge parsed Fidelity/Empower/SnapTrade data into vault with deduplication.

  Returns a summary dict: {kind, filename, added, skippedDup, accountsTouched, clearedDemo, accountsLinked, crossSourceDedup}.
  """
  if not isinstance(vault, dict) or "accounts" not in vault:
    vault.clear()
    vault.update(empty_vault())

  cleared_demo = False
  if vault.get("isDemo"):
    saved_settings = dict(vault.get("settings") or {})
    vault.clear()
    vault.update(empty_vault())
    vault["settings"].update(saved_settings)
    cleared_demo = True

  kind = parsed["kind"]
  added = 0
  skipped_dup = 0
  cross_source_dedup = 0
  accounts_linked = 0
  accounts_touched: list[str] = []

  if kind == "empower_transactions_csv":
    _cleanup_legacy_v1_empower(vault)

  # 1. Smart account linking -> existing live vault accounts (prevents duplicate accounts when
  #    merging Empower CSVs or Fidelity Statement PDFs/CSVs onto existing SnapTrade accounts!)
  acct_map: dict[str, str] = {}
  if kind == "empower_transactions_csv":
    acct_map = _match_empower_accounts(
        vault,
        parsed.get("accounts") or {},
        parsed.get("transactions") or [],
    )
    accounts_linked = len(acct_map)
  elif kind == "snaptrade_api":
    existing_accts_all = vault.get("accounts") or {}
    by_snap_aid = {
        str(ea.get("snapTradeId")): ea_id
        for ea_id, ea in existing_accts_all.items()
        if isinstance(ea, dict) and ea.get("snapTradeId")
    }
    unseen_accts: dict[str, dict[str, Any]] = {}
    for orig_aid, pa in (parsed.get("accounts") or {}).items():
      s_aid = str(pa.get("snapTradeId") or "")
      if s_aid and s_aid in by_snap_aid:
        acct_map[orig_aid] = by_snap_aid[s_aid]
      elif orig_aid not in existing_accts_all:
        unseen_accts[orig_aid] = pa
    if unseen_accts:
      matched = _match_cross_provider_accounts(existing_accts_all, unseen_accts, "snaptrade_api")
      acct_map.update(matched)
      still_unseen = {k: v for k, v in unseen_accts.items() if k not in acct_map}
      if still_unseen and (parsed.get("positions") or []):
        h_matched, _ = _match_accounts_by_holdings(
            existing_accts_all, vault.get("positions") or [],
            still_unseen, parsed.get("positions") or [],
            already_claimed=set(acct_map.values()),
        )
        acct_map.update(h_matched)
    accounts_linked = len(acct_map)
  elif kind == "plaid_api":
    existing_accts_all = vault.get("accounts") or {}
    by_plaid_aid = {
        str(ea.get("plaidAccountId")): ea_id
        for ea_id, ea in existing_accts_all.items()
        if isinstance(ea, dict) and ea.get("plaidAccountId")
    }
    unseen_accts: dict[str, dict[str, Any]] = {}
    for orig_aid, pa in (parsed.get("accounts") or {}).items():
      p_aid = str(pa.get("plaidAccountId") or "")
      if p_aid and p_aid in by_plaid_aid:
        acct_map[orig_aid] = by_plaid_aid[p_aid]
      elif orig_aid not in existing_accts_all:
        unseen_accts[orig_aid] = pa
    if unseen_accts:
      matched = _match_cross_provider_accounts(existing_accts_all, unseen_accts, "plaid_api")
      acct_map.update(matched)
      still_unseen = {k: v for k, v in unseen_accts.items() if k not in acct_map}
      if still_unseen:
        emp_matched = _match_empower_accounts(vault, still_unseen, parsed.get("transactions") or [])
        for orig_aid, target_aid in emp_matched.items():
          if target_aid not in acct_map.values() and _insts_compatible(
              still_unseen[orig_aid].get("institution"),
              (existing_accts_all.get(target_aid) or {}).get("institution"),
          ):
            acct_map[orig_aid] = target_aid
    accounts_linked = len(acct_map)
  elif kind in ("statement_pdf", "positions_csv", "activity_csv", "balances_csv", "bofa_bank_csv", "bofa_card_csv", "citi_csv"):
    existing_accts_all = vault.get("accounts") or {}
    existing_ids = set(existing_accts_all.keys())
    unseen_accts = {aid: a for aid, a in (parsed.get("accounts") or {}).items() if aid not in existing_ids}
    if unseen_accts:
      # 1a. Match saved altAccountIds first (e.g. Fidelity NetBenefits 401(k) plan ID '75596' -> '2106422374')
      for orig_aid in list(unseen_accts.keys()):
        for ea_id, ea in existing_accts_all.items():
          if isinstance(ea, dict) and str(orig_aid) in (ea.get("altAccountIds") or []):
            if ea_id not in acct_map.values():
              acct_map[orig_aid] = ea_id
              break
      rem_unseen = {k: v for k, v in unseen_accts.items() if k not in acct_map}
      if rem_unseen:
        emp_m = _match_empower_accounts(vault, rem_unseen, parsed.get("transactions") or [])
        for k, v in emp_m.items():
          if v not in acct_map.values():
            acct_map[k] = v
      # 1b. Holdings-fingerprint match for positions_csv (bridges 401(k) plan ID + CUSIP vs SnapTrade ID + ticker)
      rem_unseen = {k: v for k, v in unseen_accts.items() if k not in acct_map}
      if kind == "positions_csv" and rem_unseen and (parsed.get("positions") or []):
        h_matched, _ = _match_accounts_by_holdings(
            existing_accts_all, vault.get("positions") or [],
            rem_unseen, parsed.get("positions") or [],
            already_claimed=set(acct_map.values()),
        )
        acct_map.update(h_matched)
      # For native single-account BofA / Citi CSVs without last-4 in filename, link cleanly if a unique
      # existing account matches the same institution & taxBucket (e.g., user's sole BofA Credit Card).
      if kind in ("bofa_bank_csv", "bofa_card_csv", "citi_csv"):
        for orig_aid, acct in unseen_accts.items():
          if orig_aid in acct_map:
            continue
          want_inst = str(acct.get("institution") or "").lower()
          want_bk = acct.get("taxBucket")
          cands = [
              ea_id for ea_id, ea in existing_accts_all.items()
              if str(ea.get("institution") or "").lower() == want_inst and ea.get("taxBucket") == want_bk
          ]
          if len(cands) == 1:
            acct_map[orig_aid] = cands[0]
      accounts_linked = len(acct_map)
  emp_acct_map = acct_map

  # 1c. Canonicalize incoming CSV CUSIP symbols onto existing account ticker aliases BEFORE computing
  #     positionsSig / csvOverrideChangedHoldings (e.g. Fidelity 401(k) CSV '72200B102' -> 'PAFP')!
  csv_pos_canonical: list[dict[str, Any]] | None = None
  csv_sig_overrides: dict[str, str] = {}
  csv_sym_aliases_discovered: dict[str, dict[str, str]] = {}
  if kind == "positions_csv" and (parsed.get("positions") or []):
    ex_accts_pre = vault.get("accounts") or {}
    ex_pos_pre: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in vault.get("positions") or []:
      if isinstance(ep, dict) and ep.get("accountId"):
        ex_pos_pre[str(ep["accountId"])].append(ep)
    inc_pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    csv_pos_canonical = []
    for p in parsed.get("positions") or []:
      p_c = dict(p)
      aid_m = acct_map.get(p_c.get("accountId", ""), p_c.get("accountId", ""))
      sym_raw = str(p_c.get("symbol") or "").strip().upper()
      ex_acct_m = ex_accts_pre.get(aid_m) if isinstance(ex_accts_pre, dict) else None
      saved_aliases = dict(ex_acct_m.get("symbolAliases") or {}) if isinstance(ex_acct_m, dict) else {}
      target_sym = saved_aliases.get(sym_raw)
      matched_ep: dict[str, Any] | None = None
      if target_sym:
        for ep in ex_pos_pre.get(aid_m, []):
          if str(ep.get("symbol") or "").strip().upper() == target_sym:
            matched_ep = ep
            break
      elif _looks_like_cusip(sym_raw):
        d_in = _norm_sec_desc(p_c.get("description"))
        for ep in ex_pos_pre.get(aid_m, []):
          sym_e = str(ep.get("symbol") or "").strip().upper()
          if sym_e and not _looks_like_cusip(sym_e) and _sec_descs_match(d_in, _norm_sec_desc(ep.get("description"))):
            target_sym = sym_e
            matched_ep = ep
            break
      if target_sym and target_sym != sym_raw:
        p_c["cusip"] = sym_raw
        p_c["symbol"] = target_sym
        csv_sym_aliases_discovered.setdefault(aid_m, {})[sym_raw] = target_sym
      # Preserve real same-day SnapTrade dayGain on stable-value 401(k) funds whose CSV shows '--' ($0.00)
      if matched_ep is not None and abs(float(p_c.get("dayGain") or 0.0)) < 0.005:
        ex_dg = float(matched_ep.get("dayGain") or 0.0)
        lpc = float(p_c.get("lastPriceChange") or 0.0)
        qty_c = float(p_c.get("quantity") or 0.0)
        if abs(ex_dg) >= 0.01 and str(matched_ep.get("asOf") or "") == str(p_c.get("asOf") or ""):
          p_c["dayGain"] = round(ex_dg, 2)
          p_c["csvBrokerDayGain"] = round(ex_dg, 2)
          if matched_ep.get("dayGainPct") is not None:
            p_c["dayGainPct"] = matched_ep["dayGainPct"]
          if matched_ep.get("prevClose"):
            p_c["prevClose"] = matched_ep["prevClose"]
        elif abs(lpc) > 1e-6 and qty_c > 1e-6:
          calc_dg = round(qty_c * lpc, 2)
          p_c["dayGain"] = calc_dg
          p_c["csvBrokerDayGain"] = calc_dg
          cb_c = float(p_c.get("costBasis") or 0.0)
          p_c["dayGainPct"] = round((calc_dg / cb_c) * 100.0, 2) if cb_c > 0.0 else 0.0
      csv_pos_canonical.append(p_c)
      inc_pos_by_aid[aid_m].append(p_c)
    for aid_m, plist in inc_pos_by_aid.items():
      if aid_m in csv_sym_aliases_discovered:
        csv_sig_overrides[aid_m] = compute_holdings_signature(plist)

  # 2. Merge account metadata
  existing_accts: dict[str, Any] = vault.setdefault("accounts", {})
  snap_date_top = str(parsed.get("asOf") or _today_iso())
  existing_pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
  for ep in vault.get("positions") or []:
    eaid = ep.get("accountId")
    if eaid:
      existing_pos_by_aid[eaid].append(ep)
  preserved_csv_aids: set[str] = set()
  preserved_csv_dates: dict[str, str] = {}

  for orig_aid, acct in (parsed.get("accounts") or {}).items():
    aid = acct_map.get(orig_aid, orig_aid)
    accounts_touched.append(aid)
    cur = existing_accts.get(aid)
    if not cur:
      new_acct = dict(acct)
      if kind == "positions_csv":
        new_acct.setdefault("positionsSource", "positions_csv")
        new_acct.setdefault("positionsUpdatedAt", _now_iso())
      existing_accts[aid] = new_acct
    else:
      if orig_aid != aid:
        _record_alt_account_id(cur, orig_aid)
      if aid in csv_sym_aliases_discovered:
        sym_als = dict(cur.get("symbolAliases") or {})
        sym_als.update(csv_sym_aliases_discovered[aid])
        cur["symbolAliases"] = sym_als
      new_name = str(acct.get("name") or "").strip()
      cur_name = str(cur.get("name") or "").strip()
      # Enrich ugly masked names (e.g., XXXXXXX8522 -> Certificate Of Deposit - Ending in 8522)
      # while never overwriting a clean human-readable name with a masked placeholder!
      if new_name and not _is_masked_acct_name(new_name):
        if not cur_name or _is_masked_acct_name(cur_name) or cur_name.startswith("Fidelity "):
          cur["name"] = new_name
          _propagate_account_name(vault, aid, new_name)
      for k in ("number", "last4", "maskedNumber", "type", "taxBucket", "institution"):
        if acct.get(k) and not cur.get(k):
          cur[k] = acct[k]
      # When Empower links onto a SnapTrade account whose masked/generic type was vague or misclassified,
      # upgrade type & taxBucket cleanly (e.g., Citi Savings or BofA/Citi Credit Card).
      if kind == "empower_transactions_csv" and aid in acct_map.values():
        e_type = acct.get("type")
        e_bk = acct.get("taxBucket")
        if e_bk and e_bk != "other":
          if cur.get("taxBucket") == "other" or (
              e_bk == "liability" and cur.get("taxBucket") != "liability"
          ) or (
              e_bk == "cash" and cur.get("taxBucket") in ("tax_deferred", "other") and _is_masked_acct_name(cur_name)
          ) or (
              e_bk == "taxable" and cur.get("taxBucket") == "tax_deferred" and _is_masked_acct_name(cur_name)
          ):
            cur["type"] = e_type
            cur["taxBucket"] = e_bk
      if kind in ("positions_csv", "snaptrade_api", "plaid_api"):
        cur_asof = cur.get("asOf") or ""
        new_asof = acct.get("asOf") or ""
        if kind == "plaid_api":
          for pk in ("plaidAccountId", "plaidItemId"):
            if acct.get(pk):
              cur[pk] = acct[pk]
          cur["txSyncPending"] = False
          if acct.get("taxBucket") and acct.get("taxBucket") != "other" and cur.get("taxBucket") in (None, "", "other"):
            cur["taxBucket"] = acct["taxBucket"]
            if acct.get("type"):
              cur["type"] = acct["type"]
        if kind == "snaptrade_api":
          for mk in ("institutionFreshness", "snaptradeFreshness", "brokerSyncedAt", "snapTradeId", "snapKind", "txSyncPending"):
            if mk in acct and acct[mk] not in (None, ""):
              if mk == "txSyncPending" and cur.get("plaidAccountId"):
                cur["txSyncPending"] = False
              else:
                cur[mk] = acct[mk]
          if _should_preserve_csv_override(cur, acct, new_asof or snap_date_top):
            preserved_csv_aids.add(aid)
            preserved_csv_dates[aid] = str(cur.get("csvOverrideDate") or cur.get("asOf") or "")[:10]
            continue
        if new_asof >= cur_asof:
          if kind == "positions_csv":
            new_csv_sig = str(csv_sig_overrides.get(aid) or acct.get("positionsSig") or "")
            new_csv_date = str(new_asof or snap_date_top)[:10]
            if cur.get("positionsSource") != "positions_csv":
              prev_sig = str(cur.get("positionsSig") or compute_holdings_signature(existing_pos_by_aid.get(aid, [])))
              cur["csvOverrideSnapSig"] = prev_sig
              cur["csvOverrideStaleSigs"] = [prev_sig] if prev_sig else []
              cur["csvOverrideSnapCash"] = round(float(cur.get("cashValue") or 0.0), 2)
              cur["csvOverrideSnapValue"] = round(float(cur.get("currentValue") or 0.0), 2)
            else:
              prev_sig = str(cur.get("csvOverrideSnapSig") or "")
              prev_csv_date = str(cur.get("csvOverrideDate") or cur.get("asOf") or "")[:10]
              prev_cur_sig = str(cur.get("positionsSig") or "")
              stale_list = [
                  str(s) for s in ([prev_sig] + list(cur.get("csvOverrideStaleSigs") or []))
                  if s and str(s) != new_csv_sig
              ]
              if prev_csv_date and new_csv_date > prev_csv_date and prev_cur_sig and prev_cur_sig != new_csv_sig:
                if prev_cur_sig not in stale_list:
                  stale_list.append(prev_cur_sig)
              cur["csvOverrideStaleSigs"] = list(dict.fromkeys(stale_list))
            prev_snap_cash = float(cur.get("csvOverrideSnapCash") if cur.get("csvOverrideSnapCash") is not None else (cur.get("cashValue") or 0.0))
            prev_snap_val = float(cur.get("csvOverrideSnapValue") if cur.get("csvOverrideSnapValue") is not None else (cur.get("currentValue") or 0.0))
            cash_changed = abs(float(acct.get("cashValue") or 0.0) - prev_snap_cash) > 1.0
            val_changed = new_csv_sig == "ALL_CASH" and abs(float(acct.get("currentValue") or 0.0) - prev_snap_val) > 1.0
            csv_at = str(acct.get("positionsUpdatedAt") or _now_iso())
            cur["csvOverrideAt"] = csv_at
            cur["csvOverrideDate"] = new_csv_date
            cur["csvOverrideChangedHoldings"] = bool(new_csv_sig != prev_sig or cash_changed or val_changed)
            cur["positionsSource"] = "positions_csv"
            cur["positionsUpdatedAt"] = csv_at
            if new_csv_sig:
              cur["positionsSig"] = new_csv_sig
          elif kind == "snaptrade_api":
            cur["positionsSource"] = "snaptrade_api"
            if "positionsSig" in acct:
              cur["positionsSig"] = acct["positionsSig"]
            for ck in ("csvOverrideSnapSig", "csvOverrideStaleSigs", "csvOverrideSnapCash", "csvOverrideSnapValue", "csvOverrideAt", "csvOverrideDate", "csvOverrideChangedHoldings"):
              cur.pop(ck, None)
          for k in ("currentValue", "cashValue", "investedValue", "costBasis", "dayGain", "dayGainSource", "dayPrevDate", "totalGain", "asOf", "snapTradeId", "valuationSource"):
            if k in acct:
              cur[k] = acct[k]
          if kind != "plaid_api" and "valuationSource" not in acct:
            cur.pop("valuationSource", None)
          cur.pop("clearedAt", None)
      elif cur.get("clearedAt") and (
          any(acct_map.get(t.get("accountId", ""), t.get("accountId", "")) == aid for t in (parsed.get("transactions") or []))
          or any(acct_map.get(pt.get("accountId", ""), pt.get("accountId", "")) == aid for pt in (parsed.get("balanceHistory") or []))
      ):
        cur.pop("clearedAt", None)

  # 3. Positions merge (replace positions for accounts present in this newer/equal snapshot)
  if kind in ("positions_csv", "snaptrade_api"):
    snap_date = parsed.get("asOf") or _today_iso()
    new_positions = csv_pos_canonical if (kind == "positions_csv" and csv_pos_canonical is not None) else (parsed.get("positions") or [])

    # Persist per-symbol daily closing price snapshots (last 10 distinct dates) so
    # SnapTrade positions (which lack previous_close) get exact Day P&L across sync days.
    price_snaps = dict(vault.get("priceSnapshots") or {})
    for old_p in vault.get("positions") or []:
      old_d = str(old_p.get("asOf") or "")
      old_sym = str(old_p.get("symbol") or "").strip().upper()
      old_px = float(old_p.get("lastPrice") or 0.0)
      if old_d and old_sym and old_px > 0.0 and not old_p.get("isCoreCash"):
        day_map = dict(price_snaps.get(old_d) or {})
        day_map[old_sym] = round(old_px, 4)
        price_snaps[old_d] = day_map

    prev_snap_dates = sorted([d for d in price_snaps.keys() if d < snap_date], reverse=True)
    snap_cur_dt: dt.date | None = None
    try:
      snap_cur_dt = dt.date.fromisoformat(snap_date)
    except ValueError:
      snap_cur_dt = None

    def _lookup_prev_price(sym_up: str) -> float | None:
      if not sym_up or snap_cur_dt is None:
        return None
      for pd in prev_snap_dates:
        try:
          gap = (snap_cur_dt - dt.date.fromisoformat(pd)).days
        except ValueError:
          continue
        if gap < 1 or gap > 7:
          continue
        px_val = (price_snaps.get(pd) or {}).get(sym_up)
        if px_val is not None and float(px_val) > 0.0:
          return float(px_val)
      return None

    touched_set = {
        acct_map.get(aid, aid)
        for aid in parsed.get("accounts", {}).keys()
        if acct_map.get(aid, aid) not in preserved_csv_aids
    }
    existing_pos = [
        p for p in (vault.get("positions") or [])
        if p.get("accountId") not in touched_set or (p.get("asOf") or "") > snap_date
    ]
    # Check if we are inserting newer/equal positions for each touched account
    latest_existing_by_acct: dict[str, str] = {}
    for p in vault.get("positions") or []:
      aid = p.get("accountId")
      if aid:
        latest_existing_by_acct[aid] = max(latest_existing_by_acct.get(aid, ""), p.get("asOf") or "")

    cur_day_px = dict(price_snaps.get(snap_date) or {})
    for p in new_positions:
      aid = acct_map.get(p["accountId"], p["accountId"])
      if aid in preserved_csv_aids:
        skipped_dup += 1
        continue
      if snap_date >= latest_existing_by_acct.get(aid, ""):
        p_copy = dict(p)
        p_copy["accountId"] = aid
        if aid in existing_accts and existing_accts[aid].get("name"):
          p_copy["accountName"] = existing_accts[aid]["name"]
        sym_up = str(p_copy.get("symbol") or "").strip().upper()
        last_px = float(p_copy.get("lastPrice") or 0.0)
        if sym_up and last_px > 0.0 and not p_copy.get("isCoreCash"):
          cur_day_px[sym_up] = round(last_px, 4)
          if kind == "snaptrade_api" and abs(float(p_copy.get("dayGain") or 0.0)) < 1e-6:
            prev_px = _lookup_prev_price(sym_up)
            if prev_px is not None and prev_px > 0.0:
              qty = float(p_copy.get("quantity") or 0.0)
              delta_px = last_px - prev_px
              day_gl = round(qty * delta_px, 2)
              cb = float(p_copy.get("costBasis") or 0.0)
              p_copy["prevClose"] = round(prev_px, 4)
              p_copy["lastPriceChange"] = round(delta_px, 4)
              p_copy["dayGain"] = day_gl
              p_copy["dayGainPct"] = round((day_gl / cb) * 100.0, 2) if cb > 0.0 else round((delta_px / prev_px) * 100.0, 2)
        existing_pos.append(p_copy)
        added += 1
      else:
        skipped_dup += 1
    vault["positions"] = existing_pos
    if cur_day_px:
      price_snaps[snap_date] = cur_day_px
    keep_dates = sorted(price_snaps.keys())[-10:]
    vault["priceSnapshots"] = {d: price_snaps[d] for d in keep_dates}

    # Record/update snapshot summary for historical tracking (same-day re-syncs replace earlier total)
    snaps = list(vault.get("positionSnapshots") or [])
    snap_key = f"{snap_date}|" + ",".join(sorted(touched_set))
    new_snap = {
        "key": snap_key,
        "date": snap_date,
        "accounts": {
            acct_map.get(orig_aid, orig_aid): (
                existing_accts[acct_map.get(orig_aid, orig_aid)]["currentValue"]
                if acct_map.get(orig_aid, orig_aid) in preserved_csv_aids and acct_map.get(orig_aid, orig_aid) in existing_accts
                else acct["currentValue"]
            )
            for orig_aid, acct in (parsed.get("accounts") or {}).items()
        },
        "totalValue": round(sum(
            existing_accts[acct_map.get(orig_aid, orig_aid)]["currentValue"]
            if acct_map.get(orig_aid, orig_aid) in preserved_csv_aids and acct_map.get(orig_aid, orig_aid) in existing_accts
            else acct["currentValue"]
            for orig_aid, acct in (parsed.get("accounts") or {}).items()
        ), 2),
    }
    replaced_snap = False
    for idx_s, s in enumerate(snaps):
      if s.get("key") == snap_key:
        snaps[idx_s] = new_snap
        replaced_snap = True
        break
    if not replaced_snap:
      snaps.append(new_snap)
      snaps.sort(key=lambda s: s["date"])
    vault["positionSnapshots"] = snaps

  # 3b. Keep single synthetic CASH position on Plaid-linked bank accounts in sync with live Plaid balance
  if kind == "plaid_api" and (vault.get("positions") or []):
    plaid_pos_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in vault.get("positions") or []:
      if isinstance(p, dict) and p.get("accountId"):
        plaid_pos_by_aid[str(p["accountId"])].append(p)
    for orig_aid, pa in (parsed.get("accounts") or {}).items():
      aid = acct_map.get(orig_aid, orig_aid)
      acct_pos = plaid_pos_by_aid.get(aid, [])
      cur_val = float((existing_accts.get(aid) or {}).get("currentValue") or 0.0)
      if len(acct_pos) == 1 and acct_pos[0].get("isCoreCash") and acct_pos[0].get("symbol") == "CASH" and cur_val > 0.0:
        acct_pos[0]["currentValue"] = round(cur_val, 2)
        acct_pos[0]["quantity"] = round(cur_val, 2)
        acct_pos[0]["costBasis"] = round(cur_val, 2)
        if pa.get("asOf"):
          acct_pos[0]["asOf"] = pa["asOf"]

  # 4. Transactions merge with deterministic ID + cross-source deduplication
  if kind in ("activity_csv", "snaptrade_api", "plaid_api", "empower_transactions_csv", "bofa_bank_csv", "bofa_card_csv", "citi_csv"):
    txs = list(vault.get("transactions") or [])
    if kind == "plaid_api":
      rm_ids = {str(rid) for rid in (parsed.get("removedTxIds") or []) if rid}
      if rm_ids:
        txs = [t for t in txs if t.get("id") not in rm_ids]
    seen_ids = {t.get("id") for t in txs if t.get("id")}
    idx_by_id = {t.get("id"): idx for idx, t in enumerate(txs) if t.get("id")}

    if kind == "empower_transactions_csv":
      # Build multiset queue of existing non-Empower transactions keyed by (accountId, date, amount)
      # so overlapping Empower rows deduplicate cleanly & enrich SnapTrade txs with empowerCategory!
      non_emp_queues: dict[tuple[str, str, float], list[dict[str, Any]]] = defaultdict(list)
      for et in txs:
        if not _is_empower_tx(et):
          k = (et.get("accountId", ""), et.get("date", ""), round(float(et.get("amount") or 0.0), 2))
          non_emp_queues[k].append(et)

      for raw_t in parsed.get("transactions") or []:
        target_aid = emp_acct_map.get(raw_t["accountId"], raw_t["accountId"])
        tid = raw_t["id"]
        if tid in seen_ids:
          skipped_dup += 1
          continue
        k = (target_aid, raw_t["date"], round(float(raw_t.get("amount") or 0.0), 2))
        q = non_emp_queues.get(k)
        if q:
          matched_tx = q.pop()
          if raw_t.get("empowerCategory") and not matched_tx.get("empowerCategory"):
            matched_tx["empowerCategory"] = raw_t["empowerCategory"]
          if raw_t.get("tags") and not matched_tx.get("tags"):
            matched_tx["tags"] = raw_t["tags"]
          skipped_dup += 1
          cross_source_dedup += 1
          continue
        t_copy = dict(raw_t)
        t_copy["accountId"] = target_aid
        if target_aid in existing_accts and existing_accts[target_aid].get("name"):
          t_copy["accountName"] = existing_accts[target_aid]["name"]
        seen_ids.add(tid)
        txs.append(t_copy)
        added += 1
    else:
      # SnapTrade / Plaid / Fidelity Activity CSV: also supersede any overlapping Empower (or legacy Bank CSV for Plaid) row on same account
      emp_idx_queues: dict[tuple[str, str, float], list[int]] = defaultdict(list)
      plaid_existing_counts: Counter[tuple[str, str, float]] = Counter()
      for idx, et in enumerate(txs):
        supersede_ok = _is_empower_tx(et) or (
            kind == "plaid_api" and et.get("accountTypeFlag") in ("BofA", "Citi", "SnapTrade")
        )
        if supersede_ok:
          k = (et.get("accountId", ""), et.get("date", ""), round(float(et.get("amount") or 0.0), 2))
          emp_idx_queues[k].append(idx)
        if kind == "snaptrade_api" and et.get("accountTypeFlag") == "Plaid":
          pk = (et.get("accountId", ""), et.get("date", ""), round(float(et.get("amount") or 0.0), 2))
          plaid_existing_counts[pk] += 1
      remove_emp_indices: set[int] = set()
      snap_skipped_plaid: Counter[tuple[str, str, float]] = Counter()

      for raw_t in parsed.get("transactions") or []:
        tid = raw_t["id"]
        t_copy = dict(raw_t)
        aid = acct_map.get(t_copy["accountId"], t_copy["accountId"])
        t_copy["accountId"] = aid
        if aid in existing_accts and existing_accts[aid].get("name"):
          t_copy["accountName"] = existing_accts[aid]["name"]
        if tid in seen_ids:
          if kind == "plaid_api" and tid in idx_by_id:
            # Update modified Plaid transaction in place (merchant/category/amount updates)
            old_tx = txs[idx_by_id[tid]]
            if old_tx.get("empowerCategory") and not t_copy.get("empowerCategory"):
              t_copy["empowerCategory"] = old_tx["empowerCategory"]
            if old_tx.get("tags") and not t_copy.get("tags"):
              t_copy["tags"] = old_tx["tags"]
            txs[idx_by_id[tid]] = t_copy
          skipped_dup += 1
          continue
        k = (aid, t_copy["date"], round(float(t_copy.get("amount") or 0.0), 2))
        if kind == "snaptrade_api" and snap_skipped_plaid[k] < plaid_existing_counts[k]:
          snap_skipped_plaid[k] += 1
          skipped_dup += 1
          cross_source_dedup += 1
          continue
        eq = emp_idx_queues.get(k)
        if eq:
          old_i = eq.pop()
          old_emp = txs[old_i]
          if old_emp.get("empowerCategory") and not t_copy.get("empowerCategory"):
            t_copy["empowerCategory"] = old_emp["empowerCategory"]
          if old_emp.get("tags") and not t_copy.get("tags"):
            t_copy["tags"] = old_emp["tags"]
          remove_emp_indices.add(old_i)
          cross_source_dedup += 1
        seen_ids.add(tid)
        idx_by_id[tid] = len(txs)
        txs.append(t_copy)
        added += 1

      if remove_emp_indices:
        txs = [t for idx, t in enumerate(txs) if idx not in remove_emp_indices]

    txs.sort(key=lambda t: (t["date"], t["id"]))
    vault["transactions"] = txs

  # 4b. Recent Orders merge (SnapTrade intraday/recent order status ledger)
  if kind == "snaptrade_api" and isinstance(parsed.get("orders"), list):
    by_oid: dict[str, dict[str, Any]] = {}
    for o in vault.get("orders") or []:
      oid = o.get("id")
      if oid:
        by_oid[oid] = o
    for o in parsed.get("orders") or []:
      oid = o.get("id")
      if oid:
        o_copy = dict(o)
        aid = acct_map.get(o_copy.get("accountId", ""), o_copy.get("accountId"))
        o_copy["accountId"] = aid
        if aid in existing_accts and existing_accts[aid].get("name"):
          o_copy["accountName"] = existing_accts[aid]["name"]
        by_oid[oid] = o_copy
    vault["orders"] = sorted(
        by_oid.values(),
        key=lambda o: o.get("timePlaced") or o.get("timeUpdated") or "",
        reverse=True,
    )[:500]

  # 5. Balance history merge (deduplicated by date + accountId; positions/statement override weaker points)
  new_bal = parsed.get("balanceHistory") or []
  if new_bal:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for pt in vault.get("balanceHistory") or []:
      by_key[(pt["date"], pt["accountId"])] = pt
    _bal_priority = _bal_point_priority

    is_bal_import = kind in ("balances_csv", "empower_balances_wide_csv")
    snap_as_of_d = str(parsed.get("asOf") or "")[:10] if kind == "snaptrade_api" else ""
    if kind == "snaptrade_api" and not snap_as_of_d and new_bal:
      snap_as_of_d = max((str(pt.get("date") or "")[:10] for pt in new_bal), default="")
    traded_aid_dates: set[tuple[str, str]] = set()
    if kind == "snaptrade_api":
      for src_o in (vault.get("orders") or [], parsed.get("orders") or []):
        for o in src_o:
          if not isinstance(o, dict):
            continue
          if str(o.get("status") or "").upper() not in ("EXECUTED", "FILLED", "PARTIALLY_FILLED"):
            continue
          if str(o.get("action") or "").upper() not in ("BUY", "BUY_TO_OPEN", "SELL", "SELL_TO_CLOSE", "SELL_SHORT", "BUY_TO_COVER"):
            continue
          o_aid = acct_map.get(str(o.get("accountId") or ""), str(o.get("accountId") or ""))
          o_d = str(o.get("timeUpdated") or o.get("timePlaced") or "")[:10]
          if o_aid and o_d:
            traded_aid_dates.add((o_aid, o_d))
      for src_t in (vault.get("transactions") or [], parsed.get("transactions") or []):
        for t in src_t:
          if not isinstance(t, dict) or t.get("isSweep"):
            continue
          if str(t.get("category") or "") not in (
              "trade_buy", "trade_sell", "trade_short", "trade_cover",
              "reinvestment", "corporate_action", "transfer_in", "transfer_out",
          ):
            continue
          t_aid = acct_map.get(str(t.get("accountId") or ""), str(t.get("accountId") or ""))
          t_d = str(t.get("date") or "")[:10]
          if t_aid and t_d:
            traded_aid_dates.add((t_aid, t_d))

    # Structural guard against a corrupted SnapTrade /balanceHistory backwards-walk offset
    # overwriting months of already-clean historical vault points (e.g. unsettled CD buy or
    # unmatched FDIC SWEEP_OUT shifting an entire 365-day series by +$300k..+$2.2M).
    blocked_raw_bh_aids: set[str] = set()
    if kind == "snaptrade_api" and snap_as_of_d:
      try:
        guard_cutoff = (dt.date.fromisoformat(snap_as_of_d) - dt.timedelta(days=3)).isoformat()
      except ValueError:
        guard_cutoff = ""
      if guard_cutoff:
        overlaps_by_aid: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
        for pt in new_bal:
          if (
              pt.get("source") != "snaptrade_api"
              or pt.get("cash") is not None
              or pt.get("eodSnapshot")
          ):
            continue
          mapped_aid = acct_map.get(pt["accountId"], pt["accountId"])
          d_pt = str(pt.get("date") or "")
          if not d_pt or d_pt > guard_cutoff:
            continue
          prev = by_key.get((d_pt, mapped_aid))
          if prev is None or prev.get("balance") is None:
            continue
          overlaps_by_aid[mapped_aid].append((
              d_pt,
              float(prev.get("balance") or 0.0),
              float(pt.get("balance") or 0.0),
          ))
        for aid_g, rows_g in overlaps_by_aid.items():
          if len(rows_g) < 10:
            continue
          acct_meta_g = existing_accts.get(aid_g) or {}
          if str(acct_meta_g.get("taxBucket") or "") == "liability":
            continue
          rows_g.sort(key=lambda r: r[0])
          diffs_g = sorted(r[2] - r[1] for r in rows_g)
          prev_abs = sorted(abs(r[1]) for r in rows_g)
          med_diff = diffs_g[len(diffs_g) // 2]
          med_prev = prev_abs[len(prev_abs) // 2]
          if abs(med_diff) < max(25_000.0, 0.15 * med_prev):
            continue
          band = max(15_000.0, 0.15 * abs(med_diff))
          uniform_ratio = sum(1 for df in diffs_g if abs(df - med_diff) <= band) / len(diffs_g)
          if uniform_ratio < 0.75:
            continue
          # Confirm existing history is continuous with live/trusted anchors while incoming is shifted
          anchor_pts = [
              (bk_d, float(bk_pt.get("balance") or 0.0))
              for (bk_d, bk_aid), bk_pt in sorted(by_key.items())
              if bk_aid == aid_g and (
                  bk_pt.get("source") != "snaptrade_api"
                  or bk_pt.get("cash") is not None
                  or bk_pt.get("eodSnapshot")
              )
          ]
          # Check all overlapping raw points adjacent (<= 7d) to any trusted anchor, plus last_ov_d
          prev_anchor_errs: list[float] = []
          new_anchor_errs: list[float] = []
          for d_ov, prev_b_ov, new_b_ov in rows_g:
            try:
              dt_ov = dt.date.fromisoformat(d_ov)
            except ValueError:
              continue
            for ad, ab in anchor_pts:
              try:
                gap_d = abs((dt.date.fromisoformat(ad) - dt_ov).days)
              except ValueError:
                continue
              if 1 <= gap_d <= 7:
                prev_anchor_errs.append(abs(prev_b_ov - ab))
                new_anchor_errs.append(abs(new_b_ov - ab))
                break
          if prev_anchor_errs and new_anchor_errs:
            avg_prev_err = sum(prev_anchor_errs) / len(prev_anchor_errs)
            avg_new_err = sum(new_anchor_errs) / len(new_anchor_errs)
            if avg_new_err > avg_prev_err + max(20_000.0, 0.5 * abs(med_diff)):
              blocked_raw_bh_aids.add(aid_g)
          else:
            last_ov_d, last_prev_b, last_new_b = rows_g[-1]
            anchor_bal = float(acct_meta_g.get("currentValue") or 0.0)
            for ad, ab in anchor_pts:
              if ad > last_ov_d:
                anchor_bal = ab
                break
            if abs(last_new_b - anchor_bal) > abs(last_prev_b - anchor_bal) + max(20_000.0, 0.5 * abs(med_diff)):
              blocked_raw_bh_aids.add(aid_g)

    for pt in new_bal:
      pt_copy = dict(pt)
      pt_copy["accountId"] = acct_map.get(pt["accountId"], pt["accountId"])
      if (
          pt_copy["accountId"] in blocked_raw_bh_aids
          and pt_copy.get("source") == "snaptrade_api"
          and pt_copy.get("cash") is None
          and not pt_copy.get("eodSnapshot")
      ):
        continue
      if pt_copy["accountId"] in preserved_csv_aids:
        csv_d = preserved_csv_dates.get(pt_copy["accountId"], "")
        if csv_d and str(pt_copy.get("date") or "") >= csv_d:
          continue
      key = (pt_copy["date"], pt_copy["accountId"])
      prev = by_key.get(key)
      if prev is None:
        by_key[key] = pt_copy
        if is_bal_import:
          added += 1
      else:
        # Guard against an unsanitized raw /balanceHistory par-inflation spike OR phantom-short
        # negative cliff overwriting an existing clean/sanitized historical point on the same date.
        if (
            pt_copy.get("source") == "snaptrade_api"
            and pt_copy.get("cash") is None
            and not pt_copy.get("eodSnapshot")
        ):
          prev_bal = float(prev.get("balance") or 0.0)
          new_bal_val = float(pt_copy.get("balance") or 0.0)
          acct_meta = existing_accts.get(pt_copy["accountId"]) or {}
          is_non_liab_acct = str(acct_meta.get("taxBucket") or "") != "liability"
          if (
              prev.get("parAdjusted")
              and not pt_copy.get("parAdjusted")
              and new_bal_val > max(abs(prev_bal) * 5.0, 1_000_000.0)
          ):
            continue
          if (
              is_non_liab_acct
              and prev_bal >= -100.0
              and new_bal_val < -max(abs(prev_bal) * 2.0, 250_000.0)
          ):
            continue
          if (
              is_non_liab_acct
              and (prev.get("splitAdjusted") or prev.get("parAdjusted"))
              and new_bal_val > max(abs(prev_bal) * 5.0, 1_000_000.0)
          ):
            continue
        # On delayed-feed accounts (Fidelity Akoya) or any account that traded on a past date,
        # yesterday's intraday `snaptrade_api` snapshot was captured BEFORE overnight settlement
        # or market close; allow today's authoritative settled non-fallback `eodSnapshot` to
        # supersede that stale `snaptrade_api` point (never touches positions_csv/statement/manual).
        acct_meta_eod = existing_accts.get(pt_copy["accountId"]) or {}
        eod_supersedes_stale_intraday = (
            kind == "snaptrade_api"
            and snap_as_of_d
            and str(pt_copy.get("date") or "") < snap_as_of_d
            and pt_copy.get("source") == "snaptrade_api"
            and bool(pt_copy.get("eodSnapshot"))
            and not bool(pt_copy.get("eodFallback"))
            and prev.get("source") == "snaptrade_api"
            and (
                str(acct_meta_eod.get("institutionFreshness") or "").lower() == "delayed"
                or (pt_copy["accountId"], str(pt_copy.get("date") or "")) in traded_aid_dates
            )
        )
        p_new = _bal_priority(pt_copy)
        p_old = _bal_priority(prev)
        if p_new >= p_old or eod_supersedes_stale_intraday:
          by_key[key] = pt_copy
        elif is_bal_import:
          skipped_dup += 1
    vault["balanceHistory"] = sorted(by_key.values(), key=lambda p: (p["date"], p["accountId"]))

    # Recompute balance_history-derived dayGain against the full merged history (covers
    # same-day re-syncs where yesterday's point already lives in vault.json).
    merged_bh_by_aid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pt in vault["balanceHistory"]:
      aid = pt.get("accountId")
      if aid:
        merged_bh_by_aid[aid].append(pt)
    for orig_aid in (parsed.get("accounts") or {}).keys():
      mapped_aid = acct_map.get(orig_aid, orig_aid)
      acct_obj = existing_accts.get(mapped_aid)
      if not acct_obj:
        continue
      # Fidelity Positions CSV `Today's Gain/Loss Dollar` sums only currently open lots and
      # misses realized intraday P&L from closed/rotated trades. Prefer balance_history diff
      # whenever a recent prior-day balance point exists (falling back to broker CSV sum on
      # brand-new vaults/accounts with no prior history).
      is_pos_csv = kind == "positions_csv" or acct_obj.get("positionsSource") == "positions_csv"
      if acct_obj.get("dayGainSource") == "broker" and not is_pos_csv:
        continue
      if not is_pos_csv and kind != "snaptrade_api" and acct_obj.get("dayGainSource") != "balance_history" and abs(float(acct_obj.get("dayGain") or 0.0)) > 1e-6:
        continue
      as_of = str(acct_obj.get("asOf") or "")
      pts = merged_bh_by_aid.get(mapped_aid, [])
      if not as_of or not pts:
        continue
      try:
        cur_d = dt.date.fromisoformat(as_of)
      except ValueError:
        continue
      prev_pt = None
      for pt in reversed(pts):
        if pt["date"] < as_of and pt.get("balance") is not None:
          prev_pt = pt
          break
      if prev_pt is not None:
        try:
          gap = (cur_d - dt.date.fromisoformat(prev_pt["date"])).days
        except ValueError:
          gap = 99
        if 1 <= gap <= 7:
          acct_obj["dayGain"] = round(float(acct_obj.get("currentValue") or 0.0) - float(prev_pt["balance"]), 2)
          acct_obj["dayPrevDate"] = prev_pt["date"]
          acct_obj["dayGainSource"] = "balance_history"

  # 6. Statements merge (deduplicated by statement id)
  if kind == "statement_pdf" and parsed.get("statement"):
    stmt = dict(parsed["statement"])
    if isinstance(stmt.get("accounts"), list):
      remapped_sa = []
      for sa in stmt["accounts"]:
        sa_copy = dict(sa)
        mapped_aid = acct_map.get(sa_copy.get("accountId", ""), sa_copy.get("accountId", ""))
        sa_copy["accountId"] = mapped_aid
        if mapped_aid in existing_accts and existing_accts[mapped_aid].get("name"):
          sa_copy["accountName"] = existing_accts[mapped_aid]["name"]
        remapped_sa.append(sa_copy)
      stmt["accounts"] = remapped_sa
    stmts = list(vault.get("statements") or [])
    existing_idx = next((i for i, s in enumerate(stmts) if s.get("id") == stmt["id"]), -1)
    if existing_idx >= 0:
      if stmts[existing_idx].get("hasPdf"):
        stmt["hasPdf"] = True
      stmts[existing_idx] = stmt
      skipped_dup += 1
    else:
      stmts.append(stmt)
      added += 1
    stmts.sort(key=lambda s: s.get("periodEnd") or "", reverse=True)
    vault["statements"] = stmts

  # 7. Audit import record (deduplicate by sha256)
  imports = list(vault.get("imports") or [])
  sha = parsed.get("sha256", "")
  rec = {
      "id": sha[:12] if sha else hashlib.sha1(f"{parsed.get('filename')}|{_now_iso()}".encode()).hexdigest()[:12],
      "sha256": sha,
      "filename": parsed.get("filename", "upload"),
      "kind": kind,
      "parserVersion": parsed.get("parserVersion", 1),
      "sizeBytes": parsed.get("sizeBytes", 0),
      "rowsAdded": added,
      "rowsSkippedDup": skipped_dup,
      "accountsLinked": accounts_linked,
      "crossSourceDedup": cross_source_dedup,
      "accounts": sorted(set(accounts_touched)),
      "importedAt": _now_iso(),
  }
  imports = [r for r in imports if r.get("sha256") != sha or not sha]
  imports.insert(0, rec)
  vault["imports"] = imports[:100]
  vault["isDemo"] = False
  vault["updatedAt"] = _now_iso()

  return {
      "kind": kind,
      "filename": parsed.get("filename", ""),
      "added": added,
      "skippedDup": skipped_dup,
      "accountsLinked": accounts_linked,
      "crossSourceDedup": cross_source_dedup,
      "accountsTouched": sorted(set(accounts_touched)),
      "preservedCsvAccounts": sorted(preserved_csv_aids),
      "clearedDemo": cleared_demo,
  }
