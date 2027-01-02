"""Canonical vault schema, account taxonomy, and asset classification.

Shared across py/fidelity_parser.py, py/server.py, py/builder.py, and injected
into the frontend bundle so Python and JavaScript schemas never drift.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from py.fidelity_cd import is_brokered_cd, is_fdic_core_sweep

VAULT_SCHEMA_VERSION = 1

ACCOUNT_TAX_BUCKETS = (
    "taxable",
    "tax_deferred",
    "tax_free",
    "hsa",
    "cash",
    "real_estate",
    "fixed_asset",
    "liability",
    "other",
)

MONEY_MARKET_SYMBOLS = frozenset({
    "SPAXX",
    "FDRXX",
    "FCASH",
    "FZFXX",
    "FTEXX",
    "FDLXX",
    "SPRXX",
    "FMPXX",
    "FZDXX",
    "FRGXX",
    "FSIXX",
    "CORE",
    "USD",
    "CASH",
})

BOND_SYMBOLS = frozenset({
    "BND",
    "AGG",
    "FXNAX",
    "FTBFX",
    "VBTLX",
    "TLT",
    "IEF",
    "SHY",
    "SGOV",
    "BIL",
    "USFR",
    "TFLO",
    "LQD",
    "HYG",
    "MUB",
    "VTEB",
    "TIP",
    "SCHP",
    "BNDX",
    "VCIT",
    "VCSH",
})

INTL_SYMBOLS = frozenset({
    "VXUS",
    "FSPSX",
    "FTIHX",
    "FZILX",
    "VEA",
    "VWO",
    "IEFA",
    "IEMG",
    "EFA",
    "EEM",
    "IXUS",
    "SCHF",
    "FXI",
    "KWEB",
    "EWJ",
    "INDA",
})

CRYPTO_SYMBOLS = frozenset({
    "FBTC",
    "IBIT",
    "BITB",
    "ARKB",
    "GBTC",
    "BITU",
    "BITX",
    "SBIT",
    "BITI",
    "FETH",
    "ETHA",
    "ETHE",
    "ETHT",
    "ETHU",
    "ETHD",
    "BTC",
    "ETH",
    "SOL",
    "MSTR",
    "COIN",
})

BROAD_ETF_SYMBOLS = frozenset({
    "VOO",
    "SPY",
    "IVV",
    "FXAIX",
    "VTI",
    "FSKAX",
    "FZROX",
    "ITOT",
    "SCHB",
    "QQQ",
    "QQQM",
    "SCHD",
    "VIG",
    "VUG",
    "VTV",
    "IWM",
    "VB",
    "VO",
    "DIA",
    "RSP",
    "ONEQ",
    "FNILX",
    "FTEC",
    "SMH",
    "SOXX",
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "TQQQ",
    "SQQQ",
    "SOXL",
    "SOXS",
    "UPRO",
    "SPXL",
    "QLD",
})

COMMODITY_REIT_SYMBOLS = frozenset({
    "GLD",
    "IAU",
    "GLDM",
    "SLV",
    "USO",
    "UNG",
    "DBC",
    "PDBC",
    "VNQ",
    "SCHH",
    "O",
    "AMT",
    "PLD",
})

OPTION_SYMBOL_RE = re.compile(
    r"^(?:-[A-Z]{1,6}\d{6}[CP]\d+(?:\.\d+)?|[A-Z]{1,6}\d{6}[CP]\d{5,8})$"
)

FIDELITY_EXPORT_URLS = {
    "positions": "https://digital.fidelity.com/ftgw/digital/portfolio/positions",
    "activity": "https://digital.fidelity.com/ftgw/digital/portfolio/activity",
    "statements": "https://digital.fidelity.com/ftgw/digital/portfolio/documents",
    "summary": "https://digital.fidelity.com/ftgw/digital/portfolio/summary",
}


def classify_account_type(account_name: str, account_number: str = "") -> tuple[str, str]:
  """Return (display_type, tax_bucket) for Fidelity, Empower, and multi-institution accounts."""
  # Never scan long opaque hex/UUID account IDs (e.g., 128-char SnapTrade hashes that
  # can randomly contain substrings like "457", "529", or "IRA").
  num_hint = account_number.strip() if (account_number and len(account_number.strip()) <= 16 and not re.fullmatch(r"[0-9A-Fa-f]{12,}", account_number.strip())) else ""
  text = f"{account_name or ''} {num_hint}".upper()
  trimmed = text.strip()

  # 1. Explicit liabilities: mortgages, loans, and explicit credit card products
  #    (Checked BEFORE cash/brokerage only for unambiguous debt terms — NOT bare bank names like "Citi"!)
  if (
      any(k in text for k in (
          "MORTGAGE", "HELOC", "AUTO LOAN", "CAR LOAN", "STUDENT LOAN",
          "CREDIT CARD", "SAPPHIRE", "FREEDOM", "VENTURE", "DOUBLE CASH",
          "STRATA", "THANKYOU", "DISCOVER IT", "CASH REWARDS", "VISA",
          "MASTERCARD", "LIABILITY", "LIABILITIES", "DEBT",
      ))
      or re.search(r"\bLOANS?\b", text)
      or trimmed in ("CREDIT", "LOANS")
      or (re.search(r"\bCARD\b", text) and "DEBIT CARD" not in text)
  ):
    if "MORTGAGE" in text or "HELOC" in text:
      return ("Mortgage", "liability")
    if re.search(r"\bLOANS?\b", text):
      return ("Loan", "liability")
    return ("Credit Card", "liability")

  # 2. Real estate & property
  if any(k in text for k in ("REAL ESTATE", "PRIMARY HOME", "HOME VALUE", "PROPERTY", "ZILLOW", "HOUSE")):
    return ("Real Estate", "real_estate")

  # 3. Tax-advantaged retirement, health & education accounts
  if "ROTH" in text and ("401" in text or "403" in text):
    return ("Roth 401(k)", "tax_free")
  if "ROTH" in text:
    return ("Roth IRA", "tax_free")
  if re.search(r"\bHSA\b", text) or "HEALTH SAVINGS" in text:
    return ("HSA", "hsa")
  if (
      re.search(r"\b401\s*\(?K\)?\b|\b403\s*\(?B\)?\b|\b457\b|\bTSP\b", text)
      or any(k in text for k in ("VFTC TR", "SAVINGS PLAN", "RETIREMENT PLAN", "PENSION", "PROFIT SHARING"))
  ):
    return ("401(k)", "tax_deferred")
  if "ROLLOVER" in text:
    return ("Rollover IRA", "tax_deferred")
  if re.search(r"\bSEP\b", text) and re.search(r"\bIRA\b", text):
    return ("SEP IRA", "tax_deferred")
  if "SIMPLE" in text and re.search(r"\bIRA\b", text):
    return ("SIMPLE IRA", "tax_deferred")
  if "TRADITIONAL" in text or re.search(r"\bIRA\b", text):
    return ("Traditional IRA", "tax_deferred")
  if re.search(r"\b529\b", text) or "COLLEGE" in text:
    return ("529 Plan", "tax_free")

  # 4. Cash, banking, checking, savings & CDs (checked BEFORE issuer credit-card fallback!)
  if "CASH MANAGEMENT" in text or re.search(r"\bCMA\b", text):
    return ("Cash Management", "cash")
  if "CERTIFICATE OF DEPOSIT" in text or re.search(r"\bCD\b", text):
    return ("Certificate of Deposit", "cash")
  if (
      any(k in text for k in ("CHECKING", "SAVINGS", "HYSA", "MONEY MARKET", "DEPOSIT", "BANKING"))
      or re.search(r"\bSAVING\b", text)
      or trimmed == "CASH"
  ):
    return ("Cash & Banking", "cash")

  # 5. Taxable brokerage, trading, crypto & trusts
  if "CRYPTO" in text or "COINBASE" in text:
    return ("Crypto", "taxable")
  if "JOINT" in text or "JTWROS" in text:
    return ("Joint Brokerage", "taxable")
  if "TRUST" in text:
    return ("Trust Brokerage", "taxable")
  if (
      any(k in text for k in ("INDIVIDUAL", "BROKERAGE", "MARGIN", "INVESTMENT", "STOCK PLAN", "TRADING", "EQUITY"))
      or re.search(r"\b(?:TOD|STOCK|RSU|ESPP)\b", text)
  ):
    return ("Individual Brokerage", "taxable")

  # 6. Issuer credit-card fallback only when no banking/investment keyword matched
  if any(k in text for k in ("AMEX", "AMERICAN EXPRESS", "DISCOVER", "CAPITAL ONE")) or re.search(r"\bCITI\b", text):
    return ("Credit Card", "liability")

  return ("Account", "other")


def is_cd_position(symbol: str, description: str = "", holding_type: str = "", is_core_cash: bool = False) -> bool:
  """Return True when a holding is a Certificate of Deposit (brokered or bank CD).

  Delegates to `py.fidelity_cd.is_brokered_cd` which strictly excludes Fidelity `FDIC*`
  core deposit sweeps (`FDIC99391`, `FDIC99433`, etc.) so they are never misclassified as CDs.
  """
  return is_brokered_cd(symbol, description, holding_type, is_core_cash)


def classify_asset_class(symbol: str, description: str = "", pos_type: str = "") -> str:
  """Classify a Fidelity position into a clean asset class."""
  sym = re.sub(r"\*+$", "", (symbol or "").strip().upper())
  desc = (description or "").upper()
  ptype = (pos_type or "").upper()

  if not sym or sym in MONEY_MARKET_SYMBOLS or "PENDING ACTIVITY" in desc:
    return "Cash & Core"
  if "MONEY MARKET" in desc or "CORE POSITION" in desc or "FDIC" in desc or "TREASURY ONLY" in desc:
    return "Cash & Core"
  if OPTION_SYMBOL_RE.match(sym) or " CALL " in desc or " PUT " in desc:
    return "Options"
  if sym in CRYPTO_SYMBOLS or "BITCOIN" in desc or "ETHEREUM" in desc or "CRYPTO" in desc:
    return "Crypto & Digital"
  if sym in BOND_SYMBOLS or any(k in desc for k in (
      "BOND", "TREASURY", "T-BILL", "FIXED INCOME", "MUNICIPAL", "MUNI",
      "CORPORATE DEBT", "TIPS", "CD ", "CERTIFICATE OF DEPOSIT", "NOTE ",
  )):
    return "Fixed Income"
  if sym in COMMODITY_REIT_SYMBOLS or any(k in desc for k in (
      "GOLD ", "SILVER ", "COMMODITY", "REIT", "REAL ESTATE",
  )):
    return "Real Assets"
  if sym in INTL_SYMBOLS or any(k in desc for k in (
      "INTERNATIONAL", "EMERGING", "FOREIGN", "EX-US", "GLOBAL EX", "EUROPE", "PACIFIC", "CHINA",
  )):
    return "International Equity"
  if sym in BROAD_ETF_SYMBOLS or any(k in desc for k in (
      "S&P 500", "500 INDEX", "TOTAL MARKET", "TOTAL STOCK", "NASDAQ", "RUSSELL",
      "INDEX FUND", "TARGET ", "FREEDOM ", "ETF", "SELECT ", "SECTOR",
  )):
    return "US Index & ETFs"
  if "MUTUAL" in ptype or (len(sym) == 5 and sym.endswith("X") and sym.isalpha()):
    if "BOND" in desc or "INCOME" in desc or "TREAS" in desc:
      return "Fixed Income"
    if "INTL" in desc or "OVERSEAS" in desc or "GLOBAL" in desc:
      return "International Equity"
    return "US Index & ETFs"
  return "US Equities"


def compute_holdings_signature(positions: list[dict[str, Any]] | None) -> str:
  """Deterministic SHA-1 fingerprint of an account's non-cash security share holdings.

  Used to detect whether a delayed brokerage feed (e.g. Fidelity Akoya) is still
  serving the exact same pre-trade share snapshot after the user imported a fresher
  intraday Fidelity Positions CSV.
  """
  if not positions:
    return ""
  qty_by_sym: dict[str, float] = {}
  for p in positions:
    if not isinstance(p, dict) or p.get("isCoreCash"):
      continue
    sym = str(p.get("symbol") or "").strip().upper()
    if not sym or sym in MONEY_MARKET_SYMBOLS or sym in ("CASH", "USD", "CORE", "PENDING") or sym.startswith("FDIC"):
      continue
    try:
      q = float(p.get("quantity") or 0.0)
    except (TypeError, ValueError):
      continue
    if abs(q) <= 1e-6:
      continue
    qty_by_sym[sym] = qty_by_sym.get(sym, 0.0) + q
  if not qty_by_sym:
    return "ALL_CASH"
  parts = [f"{sym}:{qty_by_sym[sym]:.4f}" for sym in sorted(qty_by_sym.keys()) if abs(qty_by_sym[sym]) > 1e-6]
  if not parts:
    return "ALL_CASH"
  return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def empty_vault() -> dict[str, object]:
  """Return a clean initial vault structure."""
  return {
      "version": VAULT_SCHEMA_VERSION,
      "isDemo": False,
      "updatedAt": None,
      "accounts": {},
      "positions": [],
      "positionSnapshots": [],
      "priceSnapshots": {},
      "transactions": [],
      "orders": [],
      "balanceHistory": [],
      "statements": [],
      "fixedAssets": [],
      "imports": [],
      "aiTradingReports": [],
      "settings": {
          "privacyMode": False,
          "hideAccountNames": True,
          "theme": "system",
          "language": "en",
          "defaultTimeframe": "ALL",
          "chartMode": "total",
          "chartScale": "linear",
          "flowMode": "sankey",
          "rankAgeGroup": "all",
          "rankBasis": "dfa",
          "retirementPlan": None,
          "includeFixedAssetsInNetWorth": True,
          "spendingAccountSelection": {},
          "spendingInstitutionFilter": "",
          "spendingCategoryOverrides": {},
          "spendingCategoryRules": [],
          "spendingAnomalyStatuses": {},
          "spendingTrustedMerchants": {},
          "holdingClassOverrides": {},
          "extQuoteAutoSyncMinutes": 5,
          "nwPeriodMode": "GLOBAL",
          "nwDateStart": "",
          "nwDateEnd": "",
          "nwAccountIds": None,
          "watchDownloads": False,
          "watchDirs": [],
      },
  }


def sanitize_spending_category_settings(settings: dict[str, object]) -> None:
  """Normalize spendingCategoryOverrides & spendingCategoryRules in-place inside vault settings."""
  if not isinstance(settings, dict):
    return
  if "spendingCategoryOverrides" in settings:
    raw_ov = settings.get("spendingCategoryOverrides")
    clean_ov: dict[str, str] = {}
    if isinstance(raw_ov, dict):
      for k, v in raw_ov.items():
        ks = str(k or "").strip()[:160]
        vs = str(v or "").strip()[:80]
        if ks and vs:
          clean_ov[ks] = vs
    settings["spendingCategoryOverrides"] = clean_ov

  if "spendingCategoryRules" in settings:
    raw_rules = settings.get("spendingCategoryRules")
    by_pat: dict[str, dict[str, str]] = {}
    if isinstance(raw_rules, list):
      for item in raw_rules:
        if not isinstance(item, dict):
          continue
        pat = " ".join(str(item.get("pattern") or "").strip().lower().split())[:120]
        cat = str(item.get("category") or "").strip()[:80]
        upd = str(item.get("updatedAt") or "").strip()[:40]
        if len(pat) >= 2 and cat:
          by_pat[pat] = {"pattern": pat, "category": cat, "updatedAt": upd}
    settings["spendingCategoryRules"] = list(by_pat.values())

  if "spendingAnomalyStatuses" in settings:
    raw_anom = settings.get("spendingAnomalyStatuses")
    clean_anom: dict[str, str] = {}
    valid_anom_st = {"confirmed_anomaly", "safe", "resolved"}
    if isinstance(raw_anom, dict):
      for k, v in raw_anom.items():
        ks = str(k or "").strip()[:160]
        vs = str(v or "").strip().lower()
        if ks and vs in valid_anom_st:
          clean_anom[ks] = vs
    settings["spendingAnomalyStatuses"] = clean_anom

  if "spendingTrustedMerchants" in settings:
    raw_tm = settings.get("spendingTrustedMerchants")
    clean_tm: dict[str, str] = {}
    if isinstance(raw_tm, dict):
      for k, v in raw_tm.items():
        ks = " ".join(str(k or "").strip().lower().split())[:120]
        vs = str(v or "").strip()[:40]
        if len(ks) >= 2 and vs:
          clean_tm[ks] = vs
    settings["spendingTrustedMerchants"] = clean_tm

  if "holdingClassOverrides" in settings:
    raw_hc = settings.get("holdingClassOverrides")
    clean_hc: dict[str, str] = {}
    if isinstance(raw_hc, dict):
      for k, v in raw_hc.items():
        raw_k = str(k or "").strip()[:160]
        vs = str(v or "").strip()[:80]
        if not raw_k or not vs:
          continue
        if "|" in raw_k:
          aid_part, sym_part = raw_k.split("|", 1)
          aid_clean = aid_part.strip()
          sym_clean = sym_part.strip().upper()
          if aid_clean and sym_clean:
            clean_hc[f"{aid_clean}|{sym_clean}"] = vs
        else:
          sym_clean = raw_k.upper()
          if sym_clean:
            clean_hc[sym_clean] = vs
    settings["holdingClassOverrides"] = clean_hc

  if "extQuoteAutoSyncMinutes" in settings:
    raw_ext_m = settings.get("extQuoteAutoSyncMinutes")
    try:
      ext_m = int(raw_ext_m) if raw_ext_m is not None else 5
    except (TypeError, ValueError):
      ext_m = 5
    settings["extQuoteAutoSyncMinutes"] = max(0, min(1440, ext_m))

  valid_nw_modes = {"GLOBAL", "1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y", "ALL", "CUSTOM"}
  if "nwPeriodMode" in settings:
    raw_pm = str(settings.get("nwPeriodMode") or "GLOBAL").strip().upper()
    settings["nwPeriodMode"] = raw_pm if raw_pm in valid_nw_modes else "GLOBAL"
  iso_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
  for dk in ("nwDateStart", "nwDateEnd"):
    if dk in settings:
      ds = str(settings.get(dk) or "").strip()[:10]
      settings[dk] = ds if iso_re.match(ds) else ""
  if "nwAccountIds" in settings:
    raw_ids = settings.get("nwAccountIds")
    if raw_ids is None:
      settings["nwAccountIds"] = None
    elif isinstance(raw_ids, list):
      seen_ids: set[str] = set()
      clean_ids: list[str] = []
      for item in raw_ids:
        s = str(item or "").strip()[:180]
        if s and s not in seen_ids:
          seen_ids.add(s)
          clean_ids.append(s)
      settings["nwAccountIds"] = clean_ids
    else:
      settings["nwAccountIds"] = None


def resolve_holding_asset_class(
    symbol: str,
    default_class: str,
    settings: dict[str, object] | None,
    account_id: str = "",
) -> str:
  """Return user-overridden asset class for (account_id, symbol) if set, else default_class."""
  if not isinstance(settings, dict):
    return default_class
  ov = settings.get("holdingClassOverrides")
  if not isinstance(ov, dict) or not ov:
    return default_class
  sym_up = str(symbol or "").strip().upper()
  if not sym_up:
    return default_class
  aid = str(account_id or "").strip()
  if aid:
    acct_val = ov.get(f"{aid}|{sym_up}")
    if isinstance(acct_val, str) and acct_val.strip():
      return acct_val.strip()
  sym_val = ov.get(sym_up)
  if isinstance(sym_val, str) and sym_val.strip():
    return sym_val.strip()
  return default_class


def client_schema_payload() -> dict[str, object]:
  """Subset of schema constants embedded in the standalone HTML bundle."""
  from py.fed_benchmarks import default_fed_benchmarks  # local import avoids circularity

  return {
      "version": VAULT_SCHEMA_VERSION,
      "taxBuckets": list(ACCOUNT_TAX_BUCKETS),
      "moneyMarketSymbols": sorted(MONEY_MARKET_SYMBOLS),
      "bondSymbols": sorted(BOND_SYMBOLS),
      "intlSymbols": sorted(INTL_SYMBOLS),
      "cryptoSymbols": sorted(CRYPTO_SYMBOLS),
      "broadEtfSymbols": sorted(BROAD_ETF_SYMBOLS),
      "commodityReitSymbols": sorted(COMMODITY_REIT_SYMBOLS),
      "fidelityUrls": dict(FIDELITY_EXPORT_URLS),
      "fedBenchmarks": default_fed_benchmarks(),
  }
