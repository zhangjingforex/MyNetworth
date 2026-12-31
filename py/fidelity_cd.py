"""Dedicated handler for Fidelity brokered CDs and FDIC core cash deposit sweeps.

Fidelity brokered Certificates of Deposit (e.g. CUSIP `69355NPP4` —
`PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027`) interact with Fidelity's
Akoya/SnapTrade feed and FDIC core cash sweep tiers (`FDIC99391`, `FDIC99433`,
`FDIC99367`, `FDIC99458`, `FDIC99417`, `FDIC99359`, `FDIC99532`) in several
subtle ways across the order-fill (Day 0) -> settlement (Day 1+) lifecycle:

1. **FDIC Core Sweep vs Brokered CD Disambiguation:**
   Fidelity IRA/HSA accounts hold core cash in 9-char `FDIC*` bank deposit sweep
   buckets (`FDIC INSURED DEPOSIT AT ... IRA NOT COVERED BY SIPC`). Because those
   symbols match 9-char alphanumeric CUSIP patterns and contain `FDIC INSURED`
   (without the word `SWEEP`), naive CUSIP heuristics misclassified them as
   brokered CDs. `is_fdic_core_sweep()` and `is_brokered_cd()` enforce strict
   mutual exclusion so `FDIC*` core cash is NEVER mistaken for a brokered CD.

2. **Day 0 -> Day 1 Settlement Double-Counting:**
   When a Fidelity brokered CD order fills and settles, Fidelity's Akoya
   `/positions` feed frequently lists BOTH the newly settled CD position AND the
   un-debited `FDIC*` / `SPAXX` / `FDRXX` core cash sweeps that funded it, while
   `/balances/v2` `net_value` already reflects the true non-duplicated balance.
   `reconcile_cd_positions_against_reported_total()` trims that exact settlement
   overage exclusively from core cash sweeps (never from real brokered CDs).

3. **Offline / Post-Merge Self-Healing:**
   If a vault already saved a double-counted CD snapshot (e.g. synced before this
   fix or synced from another device), `repair_double_counted_cd_accounts()`
   detects the exact CD-sized balance jump backed by un-debited core cash (with
   no matching external contribution/transfer), trims the duplicate core cash
   cleanly, updates `currentValue`/`cashValue`/`dayGain`/`balanceHistory`, and
   heals any 1-3 day historical CD settlement spikes.

4. **0% Profit / Par-Cost Normalization:**
   Brokered CDs often arrive with par-unit cost basis quirks (`avgCost = $1` vs
   `$100` par, or `$0.9996` mark vs `$1.00` face). `normalize_cd_position()` and
   `normalize_vault_cd_positions()` keep brokered CDs at 0.00% / $0.00 unrealized
   and day profit just like cash.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

_CD_CUSIP_RE = re.compile(r"^[A-Z0-9]{8,12}$")
_CD_DESC_TOKEN_RE = re.compile(r"(?:\b|\d{2})CD\b")
_CD_DUE_DATE_RE = re.compile(r"\bDUE\s+\d{1,2}/\d{1,2}/\d{2,4}\b")
_FDIC_SWEEP_SYM_RE = re.compile(r"^FDIC[0-9A-Z]*$")

_CORE_CASH_SYMBOLS = frozenset({
    "SPAXX", "FDRXX", "FCASH", "FZFXX", "SPRXX", "FMPXX", "FZDXX",
    "CORE", "CASH", "USD", "PENDING", "SWVXX", "SNVXX", "VMFXX", "VMMXX",
    "QPCBQ", "QZONQ",
})

_EXTERNAL_FLOW_CATEGORIES = frozenset({
    "contribution", "withdrawal", "transfer_in", "transfer_out",
    "dividend", "interest",
})


def is_fdic_core_sweep(
    symbol: str,
    description: str = "",
    holding_type: str = "",
    is_core_cash: bool = False,
) -> bool:
  """Return True when a holding is a core cash / money-market / FDIC deposit sweep.

  These are liquid sweep cash buckets (e.g. `FDIC99391`, `SPAXX`, `FDRXX`),
  NEVER fixed-term brokered Certificates of Deposit.
  """
  if is_core_cash:
    return True
  sym = re.sub(r"\*+$", "", str(symbol or "").strip().upper())
  desc = str(description or "").upper()
  htype = str(holding_type or "").strip().upper()
  if htype in ("SWEEP", "MONEY MARKET", "MONEY_MARKET"):
    return True
  if sym in _CORE_CASH_SYMBOLS or bool(_FDIC_SWEEP_SYM_RE.match(sym)):
    return True
  if any(tok in desc for tok in (
      "FDIC INSURED DEPOSIT",
      "FDIC-INSURED DEPOSIT",
      "DEPOSIT SWEEP",
      "NOT COVERED BY SIPC",
      "NOT COVERD BY SIPC",
      "CORE ACCOUNT",
      "CORE POSITION",
      "PENDING ACTIVITY",
  )):
    return True
  return False


def is_brokered_cd(
    symbol: str,
    description: str = "",
    holding_type: str = "",
    is_core_cash: bool = False,
) -> bool:
  """Return True iff a holding is a genuine Certificate of Deposit (brokered or bank CD).

  Strictly excludes Fidelity `FDIC*` bank deposit sweeps and core money-market funds.
  """
  if is_fdic_core_sweep(symbol, description, holding_type, is_core_cash):
    return False
  sym = re.sub(r"\*+$", "", str(symbol or "").strip().upper())
  desc = str(description or "").upper()
  htype = str(holding_type or "").strip().upper()
  if htype in ("CD", "CERTIFICATE OF DEPOSIT"):
    return True
  if "CERTIFICATE OF DEPOSIT" in desc or "BROKERED CD" in desc:
    return True
  if sym and len(sym) >= 8 and any(ch.isdigit() for ch in sym) and _CD_CUSIP_RE.match(sym):
    if _CD_DESC_TOKEN_RE.search(desc):
      return True
    if ("FDIC INS" in desc or "FDIC-INS" in desc or "FDIC INSURED" in desc) and (
        "%" in desc or bool(_CD_DUE_DATE_RE.search(desc))
    ):
      return True
  return False


def is_position_brokered_cd(pos: dict[str, Any]) -> bool:
  """Convenience wrapper accepting a normalized position dict."""
  if not isinstance(pos, dict):
    return False
  return is_brokered_cd(
      str(pos.get("symbol") or ""),
      str(pos.get("description") or ""),
      str(pos.get("holdingType") or ""),
      bool(pos.get("isCoreCash")),
  )


def is_trimmable_core_cash(pos: dict[str, Any]) -> bool:
  """Return True when a position is liquid core/sweep cash safe to trim for settlement netting.

  Includes `FDIC99*` sweeps, `SPAXX`, `FDRXX`, `CASH`, etc. Strictly excludes real brokered CDs
  (even if a broker like Schwab classifies a brokered CD under `Cash & Core`).
  """
  if not isinstance(pos, dict):
    return False
  if is_position_brokered_cd(pos):
    return False
  if is_fdic_core_sweep(
      str(pos.get("symbol") or ""),
      str(pos.get("description") or ""),
      str(pos.get("holdingType") or ""),
      bool(pos.get("isCoreCash")),
  ):
    return True
  return str(pos.get("assetClass") or "") == "Cash & Core"


def is_par_quoted_cd_tx(units: float, price: float, amount: float) -> bool:
  """Return True when a fixed-income/CD trade quotes price as % of par (e.g. 100.00 = $1.00/face)."""
  if abs(units) < 100.0 or price <= 20.0 or abs(amount) < 100.0:
    return False
  raw_notional = abs(units) * price
  ratio = raw_notional / abs(amount)
  return 85.0 <= ratio <= 115.0


def estimate_cd_face_value(pos: dict[str, Any]) -> float:
  """Estimate the par settlement face value (e.g. $1,100,000) of a brokered CD position.

  Handles both Fidelity dollar-face units (`qty=1,100,000 @ $0.9996 -> $1,100,000`)
  and Schwab par-100 units (`qty=5,000 @ $99.9428 -> $500,000`).
  """
  qty = abs(float(pos.get("quantity") or 0.0))
  px = float(pos.get("lastPrice") or 0.0)
  cur_v = abs(float(pos.get("currentValue") or 0.0))
  if qty >= 1000.0 and 0.80 <= px <= 1.20:
    # Fidelity / dollar-face units (e.g. 1,100,000 @ 0.9996)
    if abs(qty * px - cur_v) <= max(50.0, 0.05 * cur_v):
      return round(qty, 2)
  if qty >= 10.0 and 80.0 <= px <= 120.0:
    # Schwab / par-100 units (e.g. 5,000 @ 99.9428 -> face = 500,000)
    face_100 = qty * 100.0
    if abs(qty * px - cur_v) <= max(50.0, 0.05 * cur_v):
      return round(face_100, 2)
  if cur_v >= 1000.0:
    # Fallback: round to nearest $1,000 if within 1.5% (typical secondary-market mark)
    nearest_k = round(cur_v / 1000.0) * 1000.0
    if nearest_k >= 1000.0 and abs(cur_v - nearest_k) / nearest_k <= 0.015:
      return round(nearest_k, 2)
  return round(cur_v, 2)


def normalize_cd_position(pos: dict[str, Any]) -> bool:
  """Normalize a brokered CD position to 0% / $0.00 profit like cash. Returns True if modified."""
  if not is_position_brokered_cd(pos):
    return False
  cur_v = round(float(pos.get("currentValue") or 0.0), 2)
  last_px = float(pos.get("lastPrice") or 0.0)
  target_avg = round(last_px if last_px > 0.0 else 1.0, 4)
  changed = (
      abs(float(pos.get("totalGain") or 0.0)) >= 0.005
      or abs(float(pos.get("totalGainPct") or 0.0)) >= 0.005
      or abs(float(pos.get("dayGain") or 0.0)) >= 0.005
      or abs(float(pos.get("dayGainPct") or 0.0)) >= 0.005
      or abs(float(pos.get("costBasis") or 0.0) - cur_v) > 0.01
      or bool(pos.get("isCoreCash"))
  )
  if not changed:
    return False
  pos["costBasis"] = cur_v
  pos["avgCost"] = target_avg
  pos["totalGain"] = 0.0
  pos["totalGainPct"] = 0.0
  pos["dayGain"] = 0.0
  pos["dayGainPct"] = 0.0
  pos["isCoreCash"] = False
  return True


def normalize_vault_cd_positions(vault: dict[str, Any]) -> int:
  """Normalize all brokered CD positions in a vault and update parent account totals."""
  positions = vault.get("positions") or []
  accts = vault.get("accounts") or {}
  fixed = 0
  touched: set[str] = set()
  for p in positions:
    if normalize_cd_position(p):
      fixed += 1
      aid = str(p.get("accountId") or "")
      if aid:
        touched.add(aid)
  for aid in touched:
    a_obj = accts.get(aid)
    if not isinstance(a_obj, dict):
      continue
    a_pos = [p for p in positions if isinstance(p, dict) and str(p.get("accountId") or "") == aid]
    if a_pos:
      a_obj["costBasis"] = round(sum(float(p.get("costBasis") or 0.0) for p in a_pos), 2)
      a_obj["totalGain"] = round(sum(float(p.get("totalGain") or 0.0) for p in a_pos), 2)
  return fixed


def _trim_core_cash_positions(
    acct_positions: list[dict[str, Any]],
    trim_amount: float,
) -> tuple[list[dict[str, Any]], float]:
  """Deduct `trim_amount` exclusively from trimmable core cash sweeps (FDIC*, SPAXX, etc.).

  Drains largest core cash sweep buckets first so multi-bank FDIC sweeps (e.g. four
  $245k buckets + one partial bucket) settle cleanly to the true residual cash balance.
  Real brokered CDs and equities are NEVER modified.
  """
  remaining = round(max(0.0, float(trim_amount)), 2)
  if remaining <= 0.005:
    return (list(acct_positions), 0.0)

  # Identify trimmable indices sorted by currentValue descending (largest sweep buckets first)
  trim_indices = [
      idx for idx, p in enumerate(acct_positions)
      if is_trimmable_core_cash(p) and float(p.get("currentValue") or 0.0) > 0.005
  ]
  trim_indices.sort(key=lambda i: float(acct_positions[i].get("currentValue") or 0.0), reverse=True)

  deductions: dict[int, float] = {}
  total_trimmed = 0.0
  for idx in trim_indices:
    if remaining <= 0.005:
      break
    cur_v = float(acct_positions[idx].get("currentValue") or 0.0)
    take = min(cur_v, remaining)
    deductions[idx] = take
    remaining = round(remaining - take, 2)
    total_trimmed = round(total_trimmed + take, 2)

  next_positions: list[dict[str, Any]] = []
  for idx, p in enumerate(acct_positions):
    take = deductions.get(idx, 0.0)
    if take <= 0.0:
      next_positions.append(p)
      continue
    cur_v = float(p.get("currentValue") or 0.0)
    new_v = round(cur_v - take, 2)
    if new_v > 0.005:
      px = float(p.get("lastPrice") or 1.0) or 1.0
      p["currentValue"] = new_v
      p["quantity"] = round(new_v / px, 6)
      p["costBasis"] = new_v
      next_positions.append(p)

  return (next_positions, total_trimmed)


def reconcile_cd_positions_against_reported_total(
    acct_positions: list[dict[str, Any]],
    reported_total: float | None,
    *,
    acct_kind: str = "investment",
) -> tuple[list[dict[str, Any]], dict[str, float]]:
  """Reconcile unsettled/settled core cash sweeps (FDIC*, SPAXX, FDRXX) against `/balances/v2`.

  When Fidelity settles a brokered CD (`69355NPP4`) or intraday equity buy into `/positions`
  before debiting the funding `FDIC*` or `SPAXX` core cash sweeps, `sum(positions)` exceeds
  authoritative `reported_total` (`net_value`) by the unsettled/CD purchase amount.
  Trims that exact overage exclusively from trimmable core cash sweeps (NEVER from CDs).
  """
  pos_val = round(sum(float(p.get("currentValue") or 0.0) for p in acct_positions), 2)
  trimmable_cash = round(
      sum(float(p.get("currentValue") or 0.0) for p in acct_positions if is_trimmable_core_cash(p) and float(p.get("currentValue") or 0.0) > 0.0),
      2,
  )
  trimmed_amt = 0.0
  out_positions = list(acct_positions)

  if (
      reported_total is not None
      and reported_total >= 0.0
      and acct_kind in ("investment", "stock_plan", "")
      and pos_val > reported_total + 1.0
      and trimmable_cash > 1.0
  ):
    overage = round(pos_val - reported_total, 2)
    out_positions, trimmed_amt = _trim_core_cash_positions(out_positions, min(overage, trimmable_cash))

  new_val = round(sum(float(p.get("currentValue") or 0.0) for p in out_positions), 2)
  new_cash = round(
      sum(
          float(p.get("currentValue") or 0.0)
          for p in out_positions
          if p.get("isCoreCash") or str(p.get("assetClass") or "") == "Cash & Core"
      ),
      2,
  )
  new_cost = round(sum(float(p.get("costBasis") or 0.0) for p in out_positions), 2)
  return (
      out_positions,
      {
          "posValueSum": new_val,
          "posCashSum": new_cash,
          "posCostSum": new_cost,
          "trimmedAmount": trimmed_amt,
      },
  )


def _match_cd_double_count_amount(
    unexplained_jump: float,
    trimmable_cash: float,
    cd_positions: list[dict[str, Any]],
) -> float:
  """Return the exact double-counted CD amount to trim from stale core cash, or 0.0 if none.

  Matches either the combined brokered CD face/market total (common when all CDs in the
  account settled together) or an individual CD lot's face/market value (when adding a
  new CD to an account that already held an older CD).
  """
  if unexplained_jump < 900.0 or trimmable_cash < 900.0 or not cd_positions:
    return 0.0

  # Candidate settlement amounts: combined face/value first, then individual CD lots
  candidates: list[tuple[float, float]] = []
  total_face = round(sum(estimate_cd_face_value(p) for p in cd_positions), 2)
  total_val = round(sum(float(p.get("currentValue") or 0.0) for p in cd_positions), 2)
  if total_face >= 1000.0:
    candidates.append((total_face, total_val))
  if len(cd_positions) > 1:
    for p in cd_positions:
      f = estimate_cd_face_value(p)
      v = round(float(p.get("currentValue") or 0.0), 2)
      if f >= 1000.0:
        candidates.append((f, v))

  best_trim = 0.0
  best_err = float("inf")
  for face_amt, mkt_amt in candidates:
    tol = max(5000.0, 0.045 * face_amt)
    for ref_amt in (face_amt, mkt_amt):
      if ref_amt < 1000.0:
        continue
      if trimmable_cash + 10.0 < ref_amt:
        continue
      err = abs(unexplained_jump - ref_amt)
      if err <= tol and err < best_err:
        best_err = err
        # Prefer exact par face deduction when core cash covers it (matches Fidelity settlement)
        if trimmable_cash >= face_amt and abs(unexplained_jump - face_amt) <= tol:
          best_trim = face_amt
        else:
          best_trim = min(ref_amt, trimmable_cash)
  return round(best_trim, 2)


def repair_double_counted_cd_accounts(vault: dict[str, Any]) -> dict[str, int]:
  """Self-heal Fidelity/broker accounts where settled brokered CDs & stale core cash double-count.

  Handles two cases cleanly and idempotently:
    1. Live vault positions/accounts currently holding BOTH a brokered CD AND the
       un-debited `FDIC*` / `SPAXX` / `FDRXX` core cash sweep that paid for it.
    2. Historical 1-3 day CD settlement double-count plateaus in `balanceHistory`
       left behind from an earlier buggy sync.
  """
  accts = vault.get("accounts") or {}
  positions = vault.get("positions") or []
  bh = vault.get("balanceHistory") or []
  txs = vault.get("transactions") or []

  if not isinstance(accts, dict) or not positions:
    return {"accountsRepaired": 0, "historyPointsRepaired": 0}

  pos_by_aid: dict[str, list[dict[str, Any]]] = {}
  for p in positions:
    if isinstance(p, dict) and p.get("accountId"):
      pos_by_aid.setdefault(str(p["accountId"]), []).append(p)

  bh_by_aid: dict[str, list[dict[str, Any]]] = {}
  for pt in bh:
    if isinstance(pt, dict) and pt.get("accountId") and pt.get("date"):
      bh_by_aid.setdefault(str(pt["accountId"]), []).append(pt)

  # Sum non-trade external cash flows per (accountId, date)
  ext_flow_by_aid_date: dict[tuple[str, str], float] = {}
  for t in txs:
    if not isinstance(t, dict) or t.get("isSweep"):
      continue
    aid = str(t.get("accountId") or "")
    d = str(t.get("date") or "")[:10]
    cat = str(t.get("category") or "")
    if aid and d and cat in _EXTERNAL_FLOW_CATEGORIES:
      amt = float(t.get("amount") or 0.0)
      ext_flow_by_aid_date[(aid, d)] = ext_flow_by_aid_date.get((aid, d), 0.0) + amt

  accounts_repaired = 0
  history_repaired = 0
  rebuilt_positions_by_aid: dict[str, list[dict[str, Any]]] = {}

  for aid, acct in accts.items():
    if not isinstance(acct, dict):
      continue
    if str(acct.get("taxBucket") or "") == "liability":
      continue
    acct_pos = pos_by_aid.get(aid) or []
    cd_pos = [p for p in acct_pos if is_position_brokered_cd(p) and float(p.get("currentValue") or 0.0) >= 1000.0]
    if not cd_pos:
      continue

    as_of = str(acct.get("asOf") or "")[:10]
    cur_val = float(acct.get("currentValue") or 0.0)
    trimmable_cash = round(
        sum(float(p.get("currentValue") or 0.0) for p in acct_pos if is_trimmable_core_cash(p) and float(p.get("currentValue") or 0.0) > 0.0),
        2,
    )

    acct_bh = sorted(bh_by_aid.get(aid) or [], key=lambda x: str(x.get("date") or ""))

    # --- Pass 1: Live positions + today's balance double-count repair ---
    if as_of and trimmable_cash >= 1000.0 and acct_bh:
      try:
        as_of_d = dt.date.fromisoformat(as_of)
      except ValueError:
        as_of_d = None

      prev_pt: dict[str, Any] | None = None
      if as_of_d is not None:
        # Look back up to 7 days for the most recent clean prior balance (skipping consecutive double-counted days)
        for cand in reversed(acct_bh):
          cd_str = str(cand.get("date") or "")[:10]
          if not cd_str or cd_str >= as_of:
            continue
          try:
            gap = (as_of_d - dt.date.fromisoformat(cd_str)).days
          except ValueError:
            continue
          if gap > 7:
            break
          c_bal = float(cand.get("balance") or 0.0)
          if c_bal > 0.0:
            prev_pt = cand
            break

      if prev_pt is not None:
        prev_date = str(prev_pt.get("date") or "")[:10]
        prev_bal = float(prev_pt.get("balance") or 0.0)
        net_ext_flow = sum(
            amt
            for (t_aid, t_d), amt in ext_flow_by_aid_date.items()
            if t_aid == aid and prev_date < t_d <= as_of
        )
        # Sum live market dayGain from non-CD, non-cash equity/ETF positions
        eq_day_gain = sum(
            float(p.get("dayGain") or 0.0)
            for p in acct_pos
            if not is_position_brokered_cd(p) and not is_trimmable_core_cash(p)
        )
        unexplained_jump = round((cur_val - prev_bal) - net_ext_flow - eq_day_gain, 2)
        trim_amt = _match_cd_double_count_amount(unexplained_jump, trimmable_cash, cd_pos)
        if trim_amt >= 1000.0:
          new_acct_pos, actual_trimmed = _trim_core_cash_positions(acct_pos, trim_amt)
          if actual_trimmed >= 1000.0:
            new_val = round(sum(float(p.get("currentValue") or 0.0) for p in new_acct_pos), 2)
            new_cash = round(
                sum(
                    float(p.get("currentValue") or 0.0)
                    for p in new_acct_pos
                    if p.get("isCoreCash") or str(p.get("assetClass") or "") == "Cash & Core"
                ),
                2,
            )
            new_inv = round(max(0.0, new_val - new_cash), 2)
            new_cost = round(sum(float(p.get("costBasis") or 0.0) for p in new_acct_pos), 2)
            new_tot_gain = round(sum(float(p.get("totalGain") or 0.0) for p in new_acct_pos), 2)
            for p in new_acct_pos:
              p["percentOfAccount"] = round((float(p.get("currentValue") or 0.0) / new_val) * 100.0, 2) if new_val else 0.0

            acct["currentValue"] = new_val
            acct["cashValue"] = new_cash
            acct["investedValue"] = new_inv
            acct["costBasis"] = new_cost
            acct["totalGain"] = new_tot_gain
            acct["dayGain"] = round(new_val - prev_bal, 2)
            acct["dayPrevDate"] = prev_date
            rebuilt_positions_by_aid[aid] = new_acct_pos
            accounts_repaired += 1

            # Update matching `as_of` balanceHistory entry so Net Worth curve is fixed immediately
            for pt in acct_bh:
              if str(pt.get("date") or "")[:10] == as_of:
                pt["balance"] = new_val
                pt["cash"] = new_cash
                pt["invested"] = new_inv
                history_repaired += 1

    # --- Pass 2: Historical 1-3 day CD settlement double-count spike repair in balanceHistory ---
    # If an earlier sync saved a bogus spike on day(s) i..j where balance jumped up by ~cd_face
    # AND then dropped back down by ~cd_face once Fidelity finished debiting FDIC* sweeps,
    # subtract the duplicate CD face amount from those spike points!
    if len(acct_bh) >= 3:
      cd_faces = [estimate_cd_face_value(p) for p in cd_pos if estimate_cd_face_value(p) >= 1000.0]
      total_cd_face = round(sum(cd_faces), 2)
      cand_faces = sorted({f for f in ([total_cd_face] + cd_faces) if f >= 1000.0}, reverse=True)
      n = len(acct_bh)
      idx = 1
      while idx < n - 1:
        prev_b = float(acct_bh[idx - 1].get("balance") or 0.0)
        cur_b = float(acct_bh[idx].get("balance") or 0.0)
        if prev_b <= 0.0 or cur_b <= prev_b + 900.0:
          idx += 1
          continue
        matched_face = 0.0
        span_end = -1
        for face in cand_faces:
          tol = max(5000.0, 0.05 * face)
          # Verify no matching external inflow explains the jump at idx
          d_i = str(acct_bh[idx].get("date") or "")[:10]
          d_prev = str(acct_bh[idx - 1].get("date") or "")[:10]
          inflow_i = sum(
              amt for (t_aid, t_d), amt in ext_flow_by_aid_date.items()
              if t_aid == aid and d_prev < t_d <= d_i
          )
          if abs((cur_b - prev_b - inflow_i) - face) > tol:
            continue
          # Look ahead 1..3 points for return back to normal baseline (after FDIC sweep clears)
          for k in range(idx + 1, min(n, idx + 4)):
            next_b = float(acct_bh[k].get("balance") or 0.0)
            d_k = str(acct_bh[k].get("date") or "")[:10]
            d_k_prev = str(acct_bh[k - 1].get("date") or "")[:10]
            outflow_k = sum(
                amt for (t_aid, t_d), amt in ext_flow_by_aid_date.items()
                if t_aid == aid and d_k_prev < t_d <= d_k
            )
            if abs((float(acct_bh[k - 1].get("balance") or 0.0) - next_b + outflow_k) - face) <= tol:
              # Confirm all intermediate points in [idx, k) stayed elevated by ~face
              all_elevated = all(
                  abs((float(acct_bh[m].get("balance") or 0.0) - prev_b - inflow_i) - face) <= max(10000.0, 0.08 * face)
                  and (acct_bh[m].get("cash") is None or float(acct_bh[m].get("cash") or 0.0) + 10.0 >= face)
                  for m in range(idx, k)
              )
              if all_elevated:
                matched_face = face
                span_end = k
                break
          if matched_face > 0.0:
            break
        if matched_face > 0.0 and span_end > idx:
          for m in range(idx, span_end):
            pt_m = acct_bh[m]
            old_b = float(pt_m.get("balance") or 0.0)
            new_b = round(max(0.0, old_b - matched_face), 2)
            pt_m["balance"] = new_b
            if pt_m.get("cash") is not None:
              new_c = round(max(0.0, float(pt_m.get("cash") or 0.0) - matched_face), 2)
              pt_m["cash"] = new_c
              if pt_m.get("invested") is not None:
                pt_m["invested"] = round(max(0.0, new_b - new_c), 2)
            history_repaired += 1
          idx = span_end
        else:
          idx += 1

  if rebuilt_positions_by_aid:
    new_all_positions: list[dict[str, Any]] = []
    emitted: set[str] = set()
    for p in positions:
      aid = str(p.get("accountId") or "") if isinstance(p, dict) else ""
      if aid in rebuilt_positions_by_aid:
        if aid not in emitted:
          new_all_positions.extend(rebuilt_positions_by_aid[aid])
          emitted.add(aid)
      else:
        new_all_positions.append(p)
    vault["positions"] = new_all_positions

  return {
      "accountsRepaired": accounts_repaired,
      "historyPointsRepaired": history_repaired,
  }
