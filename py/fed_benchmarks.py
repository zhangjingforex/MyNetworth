"""Live Federal Reserve US Net Worth benchmark auto-updater (stdlib-only Python 3).

Combines two official Federal Reserve public datasets directly from federalreserve.gov:
  1. Triennial Survey of Consumer Finances (SCF) Summary Extract microdata:
     Discovered automatically from https://www.federalreserve.gov/econres/scfindex.htm
     (matches /econres/files/scfp<YEAR>excel.zip, e.g. scfp2025excel.zip, scfp2028excel.zip).
     Computes exact weighted percentiles, mean, median, and household counts across
     All US Households and all 6 official Fed age cohorts (AGECL 1..6).
  2. Quarterly Distributional Financial Accounts (DFA):
     Downloaded from https://www.federalreserve.gov/releases/z1/dataviz/download/zips/dfa.zip
     (dfa-networth-levels-detail.csv + dfa-age-levels-detail.csv).
     Computes exact tier-specific per-household net worth growth since the SCF base
     quarter (e.g. 2025:Q2 -> 2026:Q3, 2026:Q4, ...) so the US Net Worth Rank stays
     current every quarter between triennial SCF releases.
"""

from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import threading
from typing import Callable
import urllib.error
import urllib.request
import zipfile

from py.io_utils import write_json_atomic

FED_SCF_INDEX_URL = "https://www.federalreserve.gov/econres/scfindex.htm"
FED_DFA_ZIP_URL = "https://www.federalreserve.gov/releases/z1/dataviz/download/zips/dfa.zip"
FED_USER_AGENT = "Mozilla/5.0"

ALL_US_PCTS = (1, 5, 10, 20, 25, 30, 50, 75, 80, 90, 95, 98, 99, 99.5, 99.9)
AGE_COHORT_PCTS = (1, 10, 25, 50, 75, 90, 95, 98, 99, 99.9)

AGECL_META: dict[int, tuple[str, str, str]] = {
    1: ("u35", "Age Under 35", "Age <35"),
    2: ("35_44", "Age 35–44", "Age 35–44"),
    3: ("45_54", "Age 45–54", "Age 45–54"),
    4: ("55_64", "Age 55–64", "Age 55–64"),
    5: ("65_74", "Age 65–74", "Age 65–74"),
    6: ("75p", "Age 75+", "Age 75+"),
}

# Mapping from Fed SCF 6 age brackets to DFA 4 age categories for quarterly age blending
COHORT_TO_DFA_AGE: dict[str, tuple[tuple[str, float], ...]] = {
    "u35": (("ageunder40", 1.0),),
    "35_44": (("ageunder40", 0.5), ("age40to54", 0.5)),
    "45_54": (("age40to54", 1.0),),
    "55_64": (("age55to69", 1.0),),
    "65_74": (("age55to69", 0.5), ("age70plus", 0.5)),
    "75p": (("age70plus", 1.0),),
}

_SCF_EXCEL_LINK_RE = re.compile(
    r'href=["\']([^"\']*?/econres/files/scfp(\d{4})excel\.zip)["\']',
    re.IGNORECASE,
)
_QUARTER_RE = re.compile(r"^(\d{4}):Q([1-4])$")


def _now_iso() -> str:
  return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_hh_label(count: float) -> str:
  n = max(1.0, float(count))
  if n >= 1e6:
    return f"{n / 1e6:.1f}M"
  if n >= 1e3:
    return f"{n / 1e3:.0f}K"
  return str(int(round(n)))


def _quarter_key(q_str: str) -> tuple[int, int]:
  m = _QUARTER_RE.match((q_str or "").strip())
  if not m:
    return (0, 0)
  return (int(m.group(1)), int(m.group(2)))


def _fetch_bytes(url: str, timeout: float = 25.0) -> bytes:
  req = urllib.request.Request(url, headers={"User-Agent": FED_USER_AGENT})
  with urllib.request.urlopen(req, timeout=timeout) as resp:
    return resp.read()


def discover_latest_scf_url(index_html: str) -> tuple[int, str] | None:
  """Parse federalreserve.gov/econres/scfindex.htm for the newest scfp<YEAR>excel.zip."""
  best_year = 0
  best_url = ""
  for m in _SCF_EXCEL_LINK_RE.finditer(index_html or ""):
    href = m.group(1).strip()
    year = int(m.group(2))
    if year >= best_year:
      best_year = year
      if href.startswith(("http://", "https://")):
        best_url = href
      elif href.startswith("/"):
        best_url = f"https://www.federalreserve.gov{href}"
      else:
        best_url = f"https://www.federalreserve.gov/econres/{href.lstrip('./')}"
  if best_year > 0 and best_url:
    return (best_year, best_url)
  return None


def _weighted_cohort(
    key: str,
    label: str,
    short_label: str,
    pairs: list[tuple[float, float]],
    pcts: tuple[float, ...],
) -> dict[str, object]:
  """Compute exact weighted household count, mean, median, and quantiles."""
  if not pairs:
    raise ValueError(f"No SCF rows for cohort {key}")
  ordered = sorted(pairs, key=lambda x: x[0])
  tot_w = sum(w for _, w in ordered)
  if tot_w <= 0:
    raise ValueError(f"Non-positive total weight for cohort {key}")
  mean_val = sum(v * w for v, w in ordered) / tot_w

  # Compute all requested quantiles in one linear sweep
  targets = [(p, tot_w * (p / 100.0)) for p in pcts]
  points: list[list[float]] = []
  cum = 0.0
  idx = 0
  n = len(ordered)
  for p, tgt in targets:
    while idx < n - 1 and cum + ordered[idx][1] < tgt:
      cum += ordered[idx][1]
      idx += 1
    points.append([p, int(round(ordered[idx][0]))])

  # Ensure strict monotonicity across percentile knots
  for i in range(1, len(points)):
    if points[i][1] <= points[i - 1][1]:
      points[i][1] = points[i - 1][1] + 1

  median_val = next((v for p, v in points if p == 50), points[len(points) // 2][1])
  households = int(round(tot_w))
  return {
      "key": key,
      "label": label,
      "shortLabel": short_label,
      "households": households,
      "householdsLabel": _fmt_hh_label(households),
      "mean": int(round(mean_val)),
      "median": int(round(median_val)),
      "points": points,
  }


def parse_scf_excel_zip(zip_bytes: bytes, scf_year: int) -> dict[str, dict[str, object]]:
  """Parse Fed scfp<YEAR>excel.zip (SCFP<YEAR>.csv) into exact weighted cohorts."""
  with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
    csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not csv_names:
      raise ValueError("No CSV file found inside SCF summary extract ZIP")
    csv_name = csv_names[0]
    with zf.open(csv_name) as raw_f:
      reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="replace"))
      cols = set(reader.fieldnames or [])
      for req in ("WGT", "NETWORTH", "AGECL"):
        if req not in cols:
          raise ValueError(f"SCF CSV missing required column {req}")

      all_pairs: list[tuple[float, float]] = []
      by_agecl: dict[int, list[tuple[float, float]]] = {k: [] for k in AGECL_META}
      for row in reader:
        try:
          w = float(row["WGT"])
          nw = float(row["NETWORTH"])
          agecl = int(float(row["AGECL"]))
        except (TypeError, ValueError):
          continue
        if w <= 0:
          continue
        all_pairs.append((nw, w))
        if agecl in by_agecl:
          by_agecl[agecl].append((nw, w))

  if not all_pairs:
    raise ValueError(f"No valid observations parsed from SCF {scf_year} ZIP")

  # Federal Reserve SCF Summary Extract CSV already stores WGT = X42001 / 5 (sum(WGT) ≈ US households).
  # Guard against raw un-divided 5-implicate weights (~675M) just in case a future file changes convention.
  raw_sum_w = sum(w for _, w in all_pairs)
  if raw_sum_w > 300_000_000:
    all_pairs = [(nw, w / 5.0) for nw, w in all_pairs]
    for k in by_agecl:
      by_agecl[k] = [(nw, w / 5.0) for nw, w in by_agecl[k]]

  cohorts: dict[str, dict[str, object]] = {
      "all": _weighted_cohort("all", "All US Households", "All US", all_pairs, ALL_US_PCTS)
  }
  for agecl, (key, label, short_label) in AGECL_META.items():
    if by_agecl[agecl]:
      cohorts[key] = _weighted_cohort(key, label, short_label, by_agecl[agecl], AGE_COHORT_PCTS)
  return cohorts


def parse_dfa_zip(zip_bytes: bytes, base_quarter: str) -> dict[str, object]:
  """Parse Fed dfa.zip into latest quarterly wealth & age growth ratios vs base_quarter."""
  with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
    nw_name = next((n for n in zf.namelist() if n.lower().endswith("dfa-networth-levels-detail.csv")), None)
    age_name = next((n for n in zf.namelist() if n.lower().endswith("dfa-age-levels-detail.csv")), None)
    if not nw_name:
      raise ValueError("dfa-networth-levels-detail.csv missing from Fed DFA ZIP")

    def _load_detail(member: str) -> dict[str, dict[str, tuple[float, float]]]:
      by_q: dict[str, dict[str, tuple[float, float]]] = {}
      with zf.open(member) as raw_f:
        reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8", errors="replace"))
        for row in reader:
          q = (row.get("Date") or "").strip()
          cat = (row.get("Category") or "").strip()
          if not _QUARTER_RE.match(q) or not cat:
            continue
          try:
            nw_m = float(row["Net worth"])  # Millions of USD
            hh = float(row["Household count"])
          except (KeyError, TypeError, ValueError):
            continue
          if hh <= 0:
            continue
          by_q.setdefault(q, {})[cat] = (nw_m * 1e6, hh)
      return by_q

    nw_by_q = _load_detail(nw_name)
    age_by_q = _load_detail(age_name) if age_name else {}

  if not nw_by_q:
    raise ValueError("No quarterly rows found in DFA networth levels detail CSV")

  sorted_qs = sorted(nw_by_q.keys(), key=_quarter_key)
  latest_q = sorted_qs[-1]

  # Pick exact base_quarter if present, else closest quarter <= base_quarter (or earliest)
  if base_quarter in nw_by_q:
    eff_base_q = base_quarter
  else:
    bk = _quarter_key(base_quarter)
    le_qs = [q for q in sorted_qs if _quarter_key(q) <= bk]
    eff_base_q = le_qs[-1] if le_qs else sorted_qs[0]

  base_rows = nw_by_q[eff_base_q]
  lat_rows = nw_by_q[latest_q]

  def _avg_ratio(b_map: dict[str, tuple[float, float]], l_map: dict[str, tuple[float, float]], cat: str) -> float:
    if cat not in b_map or cat not in l_map:
      return 1.0
    b_nw, b_hh = b_map[cat]
    l_nw, l_hh = l_map[cat]
    b_avg = b_nw / max(1.0, b_hh)
    l_avg = l_nw / max(1.0, l_hh)
    if b_avg <= 0 or l_avg <= 0:
      return 1.0
    return max(0.5, min(2.5, l_avg / b_avg))

  base_tot_nw = sum(v[0] for v in base_rows.values())
  base_tot_hh = sum(v[1] for v in base_rows.values())
  lat_tot_nw = sum(v[0] for v in lat_rows.values())
  lat_tot_hh = sum(v[1] for v in lat_rows.values())
  overall_ratio = (
      max(0.5, min(2.5, (lat_tot_nw / max(1.0, lat_tot_hh)) / (base_tot_nw / max(1.0, base_tot_hh))))
      if base_tot_nw > 0 and lat_tot_nw > 0
      else 1.0
  )

  tier_ratios = {
      cat: round(_avg_ratio(base_rows, lat_rows, cat), 6)
      for cat in ("Bottom50", "Next40", "Next9", "RemainingTop1", "TopPt1")
  }
  age_ratios: dict[str, float] = {}
  if eff_base_q in age_by_q and latest_q in age_by_q:
    for cat in ("ageunder40", "age40to54", "age55to69", "age70plus"):
      age_ratios[cat] = round(_avg_ratio(age_by_q[eff_base_q], age_by_q[latest_q], cat), 6)

  return {
      "latestQuarter": latest_q,
      "baseQuarter": eff_base_q,
      "totalHouseholds": int(round(lat_tot_hh)),
      "overallMean": int(round(lat_tot_nw / max(1.0, lat_tot_hh))),
      "overallRatio": round(overall_ratio, 6),
      "householdGrowth": round(lat_tot_hh / max(1.0, base_tot_hh), 6),
      "tierRatios": tier_ratios,
      "ageRatios": age_ratios,
  }


def _tier_multiplier_at_pct(pct: float, tier_ratios: dict[str, float], fallback: float = 1.0) -> float:
  """Smooth piecewise-linear wealth multiplier across Fed DFA percentile tiers."""
  r_bot = float(tier_ratios.get("Bottom50", fallback))
  r_n40 = float(tier_ratios.get("Next40", fallback))
  r_n9 = float(tier_ratios.get("Next9", fallback))
  r_t1 = float(tier_ratios.get("RemainingTop1", fallback))
  r_t01 = float(tier_ratios.get("TopPt1", fallback))
  knots = (
      (25.0, r_bot),
      (50.0, 0.5 * (r_bot + r_n40)),
      (75.0, r_n40),
      (90.0, 0.5 * (r_n40 + r_n9)),
      (95.0, r_n9),
      (99.0, 0.5 * (r_n9 + r_t1)),
      (99.5, r_t1),
      (99.9, r_t01),
  )
  p = float(pct)
  if p <= knots[0][0]:
    return knots[0][1]
  if p >= knots[-1][0]:
    return knots[-1][1]
  for i in range(len(knots) - 1):
    p0, r0 = knots[i]
    p1, r1 = knots[i + 1]
    if p0 <= p <= p1:
      t = (p - p0) / (p1 - p0)
      return r0 + t * (r1 - r0)
  return fallback


def apply_dfa_projection(
    scf_cohorts: dict[str, dict[str, object]],
    dfa_info: dict[str, object],
) -> dict[str, dict[str, object]]:
  """Project SCF cohorts forward using Fed quarterly DFA tier + age growth factors."""
  tier_ratios = dict(dfa_info.get("tierRatios") or {})  # type: ignore[arg-type]
  age_ratios = dict(dfa_info.get("ageRatios") or {})  # type: ignore[arg-type]
  overall_ratio = float(dfa_info.get("overallRatio") or 1.0)
  hh_growth = float(dfa_info.get("householdGrowth") or 1.0)
  out: dict[str, dict[str, object]] = {}

  for key, c in scf_cohorts.items():
    age_adj = 1.0
    if key in COHORT_TO_DFA_AGE and age_ratios and overall_ratio > 0:
      blend_num = 0.0
      blend_den = 0.0
      for dfa_cat, wt in COHORT_TO_DFA_AGE[key]:
        if dfa_cat in age_ratios:
          blend_num += float(age_ratios[dfa_cat]) * wt
          blend_den += wt
      if blend_den > 0:
        # Relative age-cohort growth vs national average (damped softly so tail ratios stay clean)
        rel = (blend_num / blend_den) / overall_ratio
        age_adj = max(0.85, min(1.15, rel))

    raw_pts = c.get("points") or []
    proj_pts: list[list[float]] = []
    for p, v in raw_pts:  # type: ignore[union-attr]
      val = float(v)
      if val > 0:
        mult = _tier_multiplier_at_pct(float(p), tier_ratios, overall_ratio) * age_adj
        proj_val = int(round(val * mult))
      else:
        proj_val = int(round(val))
      proj_pts.append([p, proj_val])

    for i in range(1, len(proj_pts)):
      if proj_pts[i][1] <= proj_pts[i - 1][1]:
        proj_pts[i][1] = proj_pts[i - 1][1] + 1

    proj_hh = (
        int(dfa_info["totalHouseholds"])
        if key == "all" and dfa_info.get("totalHouseholds")
        else int(round(float(c["households"]) * hh_growth))  # type: ignore[arg-type]
    )
    proj_mean = (
        int(dfa_info["overallMean"])
        if key == "all" and dfa_info.get("overallMean")
        else int(round(float(c["mean"]) * overall_ratio * age_adj))  # type: ignore[arg-type]
    )
    proj_med = next((v for p, v in proj_pts if p == 50), int(round(float(c["median"]) * overall_ratio * age_adj)))  # type: ignore[arg-type]
    out[key] = {
        "key": key,
        "label": c["label"],
        "shortLabel": c["shortLabel"],
        "households": proj_hh,
        "householdsLabel": _fmt_hh_label(proj_hh),
        "mean": proj_mean,
        "median": int(round(proj_med)),
        "points": proj_pts,
    }
  return out


# Built-in verified baseline directly from Federal Reserve SCFP2025.csv (released Oct 2026)
# + Federal Reserve 2026:Q3 Distributional Financial Accounts (dfa.zip).
_BUNDLED_SCF_2025_COHORTS: dict[str, dict[str, object]] = {
    "all": {
        "key": "all",
        "label": "All US Households",
        "shortLabel": "All US",
        "households": 134950000,
        "householdsLabel": "135.0M",
        "mean": 1231997,
        "median": 216100,
        "points": [
            [1, -71250],
            [5, -8700],
            [10, 210],
            [20, 13100],
            [25, 27900],
            [30, 55200],
            [50, 216100],
            [75, 813000],
            [80, 1084300],
            [90, 2538520],
            [95, 4937390],
            [98, 10064700],
            [99, 16269700],
            [99.5, 22878100],
            [99.9, 63983000],
        ],
    },
    "u35": {
        "key": "u35",
        "label": "Age Under 35",
        "shortLabel": "Age <35",
        "households": 26450000,
        "householdsLabel": "26.5M",
        "mean": 135718,
        "median": 32820,
        "points": [
            [1, -112480],
            [10, -11700],
            [25, 3100],
            [50, 32820],
            [75, 145090],
            [90, 351200],
            [95, 476501],
            [98, 910200],
            [99, 1591230],
            [99.9, 5350490],
        ],
    },
    "35_44": {
        "key": "35_44",
        "label": "Age 35–44",
        "shortLabel": "Age 35–44",
        "households": 23400000,
        "householdsLabel": "23.4M",
        "mean": 669312,
        "median": 156000,
        "points": [
            [1, -85810],
            [10, -840],
            [25, 18000],
            [50, 156000],
            [75, 467520],
            [90, 1233620],
            [95, 2382520],
            [98, 5516800],
            [99, 8346100],
            [99.9, 39544000],
        ],
    },
    "45_54": {
        "key": "45_54",
        "label": "Age 45–54",
        "shortLabel": "Age 45–54",
        "households": 21800000,
        "householdsLabel": "21.8M",
        "mean": 1243609,
        "median": 254670,
        "points": [
            [1, -52300],
            [10, 2081],
            [25, 54730],
            [50, 254670],
            [75, 941970],
            [90, 2557390],
            [95, 5219000],
            [98, 9931600],
            [99, 14050600],
            [99.9, 63013700],
        ],
    },
    "55_64": {
        "key": "55_64",
        "label": "Age 55–64",
        "shortLabel": "Age 55–64",
        "households": 23200000,
        "householdsLabel": "23.2M",
        "mean": 1871019,
        "median": 411340,
        "points": [
            [1, -93320],
            [10, 1700],
            [25, 71790],
            [50, 411340],
            [75, 1416200],
            [90, 3457640],
            [95, 7545000],
            [98, 14818320],
            [99, 20072200],
            [99.9, 102852000],
        ],
    },
    "65_74": {
        "key": "65_74",
        "label": "Age 65–74",
        "shortLabel": "Age 65–74",
        "households": 22000000,
        "householdsLabel": "22.0M",
        "mean": 1870917,
        "median": 431900,
        "points": [
            [1, -32530],
            [10, 6530],
            [25, 118105],
            [50, 431900],
            [75, 1312100],
            [90, 3656000],
            [95, 7301050],
            [98, 13992600],
            [99, 20499000],
            [99.9, 100807260],
        ],
    },
    "75p": {
        "key": "75p",
        "label": "Age 75+",
        "shortLabel": "Age 75+",
        "households": 18100000,
        "householdsLabel": "18.1M",
        "mean": 1949715,
        "median": 504600,
        "points": [
            [1, -13480],
            [10, 9380],
            [25, 144060],
            [50, 504600],
            [75, 1417000],
            [90, 4188260],
            [95, 6849500],
            [98, 15828000],
            [99, 20337060],
            [99.9, 77882100],
        ],
    },
}

_BUNDLED_DFA_2026Q3: dict[str, object] = {
    "latestQuarter": "2026:Q3",
    "baseQuarter": "2025:Q2",
    "totalHouseholds": 134486431,
    "overallMean": 1382975,
    "overallRatio": 1.122089,
    "householdGrowth": 0.999192,
    "tierRatios": {
        "Bottom50": 1.120296,
        "Next40": 1.066006,
        "Next9": 1.141459,
        "RemainingTop1": 1.151448,
        "TopPt1": 1.164875,
    },
    "ageRatios": {
        "ageunder40": 1.081478,
        "age40to54": 1.119589,
        "age55to69": 1.113784,
        "age70plus": 1.111056,
    },
}


def default_fed_benchmarks() -> dict[str, object]:
  """Return a deep copy of the verified offline Federal Reserve 2025 SCF + 2026:Q3 DFA bundle."""
  scf_c = copy.deepcopy(_BUNDLED_SCF_2025_COHORTS)
  dfa_c = apply_dfa_projection(scf_c, _BUNDLED_DFA_2026Q3)
  return {
      "version": 1,
      "source": "bundled",
      "scfYear": 2025,
      "dfaQuarter": str(_BUNDLED_DFA_2026Q3["latestQuarter"]),
      "dfaBaseQuarter": str(_BUNDLED_DFA_2026Q3["baseQuarter"]),
      "lastCheckedAt": None,
      "lastUpdatedAt": "2026-12-22T00:00:00Z",
      "lastError": None,
      "scfCohorts": scf_c,
      "dfaCohorts": dfa_c,
  }


class FedBenchmarkManager:
  """Thread-safe cache and automatic weekly Federal Reserve benchmark updater."""

  def __init__(
      self,
      cache_path: Path,
      *,
      fetcher: Callable[[str], bytes] | None = None,
      stale_days: float = 7.0,
  ) -> None:
    self.cache_path = cache_path.resolve()
    self._fetcher = fetcher or _fetch_bytes
    self._stale_sec = max(60.0, float(stale_days) * 86400.0)
    self._lock = threading.RLock()
    self._rev = 1
    self._syncing = False
    self._data = default_fed_benchmarks()
    self._stop_event = threading.Event()
    self._bg_thread: threading.Thread | None = None
    self._load_cache()

  def _load_cache(self) -> None:
    if not self.cache_path.is_file():
      return
    try:
      raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
      if not isinstance(raw, dict):
        return
      if not isinstance(raw.get("scfCohorts"), dict) or "all" not in raw["scfCohorts"]:
        return
      # Keep bundled default if cached file is from an older SCF year AND older DFA quarter
      cached_scf = int(raw.get("scfYear") or 0)
      default_scf = int(self._data["scfYear"])  # type: ignore[arg-type]
      cached_q = _quarter_key(str(raw.get("dfaQuarter") or ""))
      default_q = _quarter_key(str(self._data["dfaQuarter"] or ""))
      if cached_scf < default_scf or (cached_scf == default_scf and cached_q < default_q):
        return
      merged = default_fed_benchmarks()
      merged.update(raw)
      if not isinstance(merged.get("dfaCohorts"), dict) or "all" not in merged["dfaCohorts"]:
        merged["dfaCohorts"] = copy.deepcopy(merged["scfCohorts"])
      self._data = merged
    except Exception:
      pass

  def _save_cache_locked(self) -> None:
    try:
      write_json_atomic(self.cache_path, self._data, mode=0o644)
    except Exception:
      pass

  def public_meta(self) -> dict[str, object]:
    with self._lock:
      return {
          "rev": self._rev,
          "syncing": bool(self._syncing),
          "source": self._data.get("source") or "bundled",
          "scfYear": int(self._data.get("scfYear") or 2025),
          "dfaQuarter": self._data.get("dfaQuarter") or "",
          "dfaBaseQuarter": self._data.get("dfaBaseQuarter") or "",
          "lastCheckedAt": self._data.get("lastCheckedAt"),
          "lastUpdatedAt": self._data.get("lastUpdatedAt"),
          "lastError": self._data.get("lastError"),
      }

  def public_payload(self) -> dict[str, object]:
    with self._lock:
      out = copy.deepcopy(self._data)
      out["rev"] = self._rev
      out["syncing"] = bool(self._syncing)
      return out

  def is_stale(self) -> bool:
    with self._lock:
      checked = self._data.get("lastCheckedAt")
      if not checked or not isinstance(checked, str):
        return True
      try:
        dt = datetime.fromisoformat(checked.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - dt).total_seconds()
        return age >= self._stale_sec
      except Exception:
        return True

  def refresh_now(self, *, force_scf: bool = False) -> dict[str, object]:
    """Fetch latest Federal Reserve SCF index + quarterly DFA ZIP and update cache."""
    with self._lock:
      if self._syncing:
        return self.public_payload()
      self._syncing = True
      cur_scf_year = int(self._data.get("scfYear") or 0)
      cur_scf_cohorts = copy.deepcopy(self._data.get("scfCohorts") or {})
      cur_dfa_q = str(self._data.get("dfaQuarter") or "")

    try:
      new_scf_year = cur_scf_year
      new_scf_cohorts = cur_scf_cohorts
      scf_updated = False

      # 1. Discover latest triennial SCF release on federalreserve.gov/econres/scfindex.htm
      try:
        idx_html = self._fetcher(FED_SCF_INDEX_URL).decode("utf-8", errors="replace")
        found = discover_latest_scf_url(idx_html)
        if found:
          found_year, scf_url = found
          if found_year > cur_scf_year or force_scf or not new_scf_cohorts:
            scf_zip = self._fetcher(scf_url)
            parsed_scf = parse_scf_excel_zip(scf_zip, found_year)
            new_scf_year = found_year
            new_scf_cohorts = parsed_scf
            scf_updated = True
      except Exception as scf_exc:
        # Non-fatal if SCF index check fails transiently while DFA succeeds; record if both fail
        if not new_scf_cohorts:
          raise scf_exc

      # 2. Fetch latest quarterly Federal Reserve DFA ZIP
      base_q = f"{new_scf_year}:Q2"
      dfa_zip = self._fetcher(FED_DFA_ZIP_URL)
      dfa_info = parse_dfa_zip(dfa_zip, base_q)
      latest_q = str(dfa_info["latestQuarter"])
      eff_base_q = str(dfa_info["baseQuarter"])
      if _quarter_key(latest_q) > _quarter_key(eff_base_q):
        new_dfa_cohorts = apply_dfa_projection(new_scf_cohorts, dfa_info)  # type: ignore[arg-type]
      else:
        new_dfa_cohorts = copy.deepcopy(new_scf_cohorts)  # type: ignore[arg-type]

      now_iso = _now_iso()
      changed = scf_updated or (_quarter_key(latest_q) != _quarter_key(cur_dfa_q))
      with self._lock:
        self._data = {
            "version": 1,
            "source": "live_fed",
            "scfYear": new_scf_year,
            "dfaQuarter": latest_q,
            "dfaBaseQuarter": eff_base_q,
            "lastCheckedAt": now_iso,
            "lastUpdatedAt": now_iso if changed or self._data.get("source") != "live_fed" else self._data.get("lastUpdatedAt"),
            "lastError": None,
            "scfCohorts": new_scf_cohorts,
            "dfaCohorts": new_dfa_cohorts,
        }
        self._rev += 1
        self._save_cache_locked()
        self._syncing = False
        return self.public_payload()
    except Exception as exc:
      with self._lock:
        self._data["lastCheckedAt"] = _now_iso()
        self._data["lastError"] = str(exc)
        self._rev += 1
        self._syncing = False
        self._save_cache_locked()
        raise

  def start_refresh_async(self, *, force_scf: bool = False) -> tuple[bool, dict[str, object]]:
    with self._lock:
      if self._syncing:
        return (False, self.public_meta())

    def _run() -> None:
      try:
        self.refresh_now(force_scf=force_scf)
      except Exception:
        pass

    threading.Thread(target=_run, name="mynetworth-fed-refresh", daemon=True).start()
    return (True, self.public_meta())

  def start_auto_refresh(self) -> None:
    if self._bg_thread is not None and self._bg_thread.is_alive():
      return
    self._stop_event.clear()

    def _loop() -> None:
      # Brief 3s settle delay so server boot stays instantaneous
      if self._stop_event.wait(3.0):
        return
      while not self._stop_event.is_set():
        if self.is_stale():
          try:
            self.refresh_now(force_scf=False)
          except Exception:
            pass
        # Check every 6 hours whether the 7-day refresh window has elapsed
        if self._stop_event.wait(6.0 * 3600.0):
          return

    self._bg_thread = threading.Thread(target=_loop, name="mynetworth-fed-auto", daemon=True)
    self._bg_thread.start()

  def stop_auto_refresh(self) -> None:
    self._stop_event.set()
    t = self._bg_thread
    if t is not None and t.is_alive():
      t.join(timeout=2.0)
