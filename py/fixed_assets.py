"""Fixed assets valuation & vault synchronization engine (Houses, Cars, Property).

Uses strictly public, non-anti-bot official endpoints with stdlib Python 3 only:
  - Real Estate (House / Condo / Townhouse):
      1. US Census Geocoder (geocoding.geo.census.gov) for street address validation & ZIP extraction.
      2. Zillow Research Open ZHVI monthly ZIP datasets (files.zillowstatic.com/research/public_csvs/zhvi/)
         covering All Homes, Single Family, Condo, and 1–5+ Bedroom tiers with monthly history back to 2000.
      3. Optional user-provided RentCast API key for individual property-level AVM.
  - Vehicles (Car / SUV / Truck / EV):
      1. US DOT NHTSA vPIC API (vpic.nhtsa.dot.gov) for official Year/Make/Model verification & 17-char VIN decoding.
      2. Calibrated 2026 US MSRP, brand/powertrain resale retention curves, trim, mileage & condition valuation model.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
import re
import time
from typing import Callable
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "Mozilla/5.0"

CENSUS_GEOCODE_URL = (
    "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
    "?address={addr}&benchmark=Public_AR_Current&format=json"
)
NHTSA_MODELS_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/GetModelsForMakeYear/make/{make}/modelyear/{year}?format=json"
NHTSA_VIN_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"
RENTCAST_AVM_URL = "https://api.rentcast.io/v1/avm/value?address={addr}"

ZILLOW_ZHVI_URLS: dict[str, str] = {
    "all": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "sfr": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_sfr_tier_0.33_0.67_sm_sa_month.csv",
    "condo": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_condo_tier_0.33_0.67_sm_sa_month.csv",
    "bd1": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_bdrmcnt_1_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "bd2": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_bdrmcnt_2_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "bd3": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_bdrmcnt_3_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "bd4": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_bdrmcnt_4_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "bd5": "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_bdrmcnt_5_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
}

TYPICAL_SQFT_BY_BEDS: dict[int, float] = {
    0: 2050.0,
    1: 820.0,
    2: 1220.0,
    3: 1850.0,
    4: 2520.0,
    5: 3350.0,
}

# In-memory TTL cache for streamed Zillow ZIP rows (dataset, zip) -> (ts, parsed_dict)
_ZHVI_CACHE: dict[tuple[str, str], tuple[float, dict[str, object]]] = {}
_ZHVI_TTL_SEC = 12 * 3600.0

_ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Curated 2026 US baseline MSRP & retention segment catalog across popular makes/models
# Tuple: (base_2026_msrp, segment) where segment in:
#   "high_retention", "truck", "mainstream", "luxury", "ev", "sports"
VEHICLE_CATALOG: dict[str, dict[str, tuple[int, str]]] = {
    "toyota": {
        "corolla": (23500, "high_retention"),
        "camry": (30000, "high_retention"),
        "prius": (29500, "high_retention"),
        "rav4": (31500, "high_retention"),
        "highlander": (41500, "high_retention"),
        "grand highlander": (44500, "high_retention"),
        "4runner": (44000, "high_retention"),
        "tacoma": (35000, "truck"),
        "tundra": (43500, "truck"),
        "sienna": (40500, "high_retention"),
        "sequoia": (64000, "high_retention"),
        "land cruiser": (58500, "high_retention"),
        "crown": (42500, "high_retention"),
        "venza": (36500, "high_retention"),
        "gr86": (31000, "high_retention"),
        "supra": (57500, "sports"),
        "bz4x": (43000, "ev"),
    },
    "lexus": {
        "is": (43000, "high_retention"),
        "es": (45000, "high_retention"),
        "nx": (44000, "high_retention"),
        "rx": (52500, "high_retention"),
        "tx": (57500, "high_retention"),
        "gx": (67500, "high_retention"),
        "lx": (96000, "high_retention"),
        "ux": (39000, "high_retention"),
        "rz": (56000, "ev"),
        "lc": (101000, "sports"),
    },
    "honda": {
        "civic": (25500, "high_retention"),
        "accord": (29500, "high_retention"),
        "cr-v": (31500, "high_retention"),
        "hr-v": (26500, "mainstream"),
        "pilot": (42000, "high_retention"),
        "passport": (44000, "mainstream"),
        "odyssey": (42500, "high_retention"),
        "ridgeline": (41500, "truck"),
        "prologue": (48500, "ev"),
    },
    "acura": {
        "integra": (34000, "mainstream"),
        "tlx": (46000, "luxury"),
        "rdx": (46000, "luxury"),
        "mdx": (53000, "luxury"),
        "zdx": (64500, "ev"),
    },
    "tesla": {
        "model 3": (41500, "ev"),
        "model y": (46500, "ev"),
        "model s": (78000, "ev"),
        "model x": (83000, "ev"),
        "cybertruck": (82000, "ev"),
    },
    "rivian": {
        "r1s": (78000, "ev"),
        "r1t": (72000, "ev"),
        "r2": (46000, "ev"),
    },
    "lucid": {
        "air": (72000, "ev"),
        "gravity": (85000, "ev"),
    },
    "porsche": {
        "macan": (65000, "high_retention"),
        "cayenne": (86000, "high_retention"),
        "911": (124000, "sports"),
        "718": (74000, "sports"),
        "cayman": (74000, "sports"),
        "boxster": (76000, "sports"),
        "panamera": (104000, "luxury"),
        "taycan": (101000, "ev"),
    },
    "bmw": {
        "2 series": (41000, "luxury"),
        "3 series": (47500, "luxury"),
        "330i": (47500, "luxury"),
        "m340i": (61000, "luxury"),
        "4 series": (53000, "luxury"),
        "5 series": (60500, "luxury"),
        "7 series": (98000, "luxury"),
        "x1": (42500, "luxury"),
        "x3": (51000, "luxury"),
        "x5": (68500, "luxury"),
        "x7": (85500, "luxury"),
        "i4": (54000, "ev"),
        "i5": (68000, "ev"),
        "ix": (88000, "ev"),
        "m3": (78500, "sports"),
        "m4": (81500, "sports"),
    },
    "mercedes-benz": {
        "c-class": (49500, "luxury"),
        "c300": (49500, "luxury"),
        "e-class": (64000, "luxury"),
        "s-class": (118000, "luxury"),
        "gla": (44000, "luxury"),
        "glb": (46500, "luxury"),
        "glc": (50500, "luxury"),
        "gle": (64500, "luxury"),
        "gls": (90000, "luxury"),
        "g-class": (149000, "high_retention"),
        "eqb": (54000, "ev"),
        "eqe": (76000, "ev"),
        "eqs": (105000, "ev"),
    },
    "audi": {
        "a3": (39000, "luxury"),
        "a4": (44000, "luxury"),
        "a5": (49500, "luxury"),
        "a6": (60500, "luxury"),
        "q3": (40000, "luxury"),
        "q5": (47500, "luxury"),
        "q7": (62500, "luxury"),
        "q8": (75500, "luxury"),
        "q4 e-tron": (51000, "ev"),
        "q6 e-tron": (65000, "ev"),
        "e-tron": (74000, "ev"),
    },
    "subaru": {
        "impreza": (24500, "high_retention"),
        "crosstrek": (27500, "high_retention"),
        "forester": (31500, "high_retention"),
        "outback": (31000, "high_retention"),
        "ascent": (36500, "mainstream"),
        "wrx": (34500, "high_retention"),
        "brz": (32000, "high_retention"),
        "solterra": (45000, "ev"),
    },
    "mazda": {
        "mazda3": (25500, "mainstream"),
        "cx-30": (26500, "mainstream"),
        "cx-5": (30500, "high_retention"),
        "cx-50": (32000, "mainstream"),
        "cx-70": (41500, "mainstream"),
        "cx-90": (40500, "mainstream"),
        "mx-5": (30500, "high_retention"),
        "miata": (30500, "high_retention"),
    },
    "hyundai": {
        "elantra": (23000, "mainstream"),
        "sonata": (28500, "mainstream"),
        "tucson": (30500, "mainstream"),
        "santa fe": (36000, "mainstream"),
        "palisade": (39000, "mainstream"),
        "kona": (26000, "mainstream"),
        "ioniq 5": (44500, "ev"),
        "ioniq 6": (42000, "ev"),
    },
    "kia": {
        "forte": (21500, "mainstream"),
        "k4": (23000, "mainstream"),
        "k5": (28000, "mainstream"),
        "sportage": (29000, "mainstream"),
        "sorento": (33500, "mainstream"),
        "telluride": (38500, "high_retention"),
        "carnival": (37500, "mainstream"),
        "ev6": (44000, "ev"),
        "ev9": (56500, "ev"),
    },
    "genesis": {
        "g70": (43500, "luxury"),
        "g80": (58000, "luxury"),
        "gv70": (47500, "luxury"),
        "gv80": (60000, "luxury"),
        "gv60": (53500, "ev"),
    },
    "ford": {
        "maverick": (27500, "truck"),
        "ranger": (35000, "truck"),
        "f-150": (42000, "truck"),
        "f-150 lightning": (56000, "ev"),
        "escape": (30000, "mainstream"),
        "bronco": (42000, "high_retention"),
        "bronco sport": (31500, "mainstream"),
        "explorer": (41500, "mainstream"),
        "expedition": (62000, "mainstream"),
        "mustang": (33500, "sports"),
        "mustang mach-e": (42000, "ev"),
    },
    "chevrolet": {
        "malibu": (26500, "mainstream"),
        "trax": (22000, "mainstream"),
        "equinox": (30000, "mainstream"),
        "equinox ev": (35500, "ev"),
        "blazer": (37000, "mainstream"),
        "traverse": (40500, "mainstream"),
        "tahoe": (60000, "truck"),
        "suburban": (63000, "truck"),
        "colorado": (34000, "truck"),
        "silverado": (43000, "truck"),
        "corvette": (70000, "sports"),
        "bolt": (29000, "ev"),
    },
    "gmc": {
        "terrain": (31500, "mainstream"),
        "acadia": (44000, "mainstream"),
        "yukon": (66000, "truck"),
        "canyon": (39000, "truck"),
        "sierra": (45000, "truck"),
    },
    "jeep": {
        "compass": (28500, "mainstream"),
        "wrangler": (36000, "high_retention"),
        "gladiator": (40000, "truck"),
        "grand cherokee": (41000, "mainstream"),
        "wagoneer": (64000, "luxury"),
    },
    "ram": {
        "1500": (43000, "truck"),
        "2500": (49000, "truck"),
    },
    "volvo": {
        "xc40": (42000, "luxury"),
        "xc60": (49000, "luxury"),
        "xc90": (60500, "luxury"),
        "ex30": (37000, "ev"),
        "ex90": (81000, "ev"),
    },
    "volkswagen": {
        "jetta": (23500, "mainstream"),
        "golf": (33000, "mainstream"),
        "gti": (33500, "high_retention"),
        "tiguan": (31000, "mainstream"),
        "atlas": (39500, "mainstream"),
        "id.4": (42000, "ev"),
    },
    "nissan": {
        "sentra": (22500, "mainstream"),
        "altima": (28000, "mainstream"),
        "rogue": (30500, "mainstream"),
        "pathfinder": (38500, "mainstream"),
        "frontier": (34000, "truck"),
        "ariya": (41500, "ev"),
        "leaf": (29500, "ev"),
    },
    "land rover": {
        "defender": (60000, "high_retention"),
        "discovery": (62000, "luxury"),
        "range rover": (109000, "luxury"),
        "range rover sport": (86000, "luxury"),
        "velar": (64000, "luxury"),
        "evoque": (52000, "luxury"),
    },
    "cadillac": {
        "ct4": (36500, "luxury"),
        "ct5": (49000, "luxury"),
        "xt4": (41500, "luxury"),
        "xt5": (46000, "luxury"),
        "escalade": (88000, "luxury"),
        "lyriq": (60000, "ev"),
    },
    "polestar": {
        "2": (51000, "ev"),
        "3": (74000, "ev"),
        "4": (56000, "ev"),
    },
    "mini": {
        "cooper": (31500, "mainstream"),
        "countryman": (39500, "mainstream"),
    },
}

BRAND_DEFAULT_MSRP: dict[str, tuple[int, str]] = {
    "toyota": (34000, "high_retention"),
    "lexus": (54000, "high_retention"),
    "honda": (32000, "high_retention"),
    "acura": (46000, "luxury"),
    "tesla": (48000, "ev"),
    "rivian": (75000, "ev"),
    "lucid": (75000, "ev"),
    "porsche": (88000, "high_retention"),
    "bmw": (58000, "luxury"),
    "mercedes-benz": (64000, "luxury"),
    "audi": (54000, "luxury"),
    "subaru": (31000, "high_retention"),
    "mazda": (32000, "mainstream"),
    "hyundai": (32000, "mainstream"),
    "kia": (33000, "mainstream"),
    "genesis": (54000, "luxury"),
    "ford": (38000, "mainstream"),
    "chevrolet": (38000, "mainstream"),
    "gmc": (48000, "truck"),
    "jeep": (40000, "mainstream"),
    "ram": (46000, "truck"),
    "volvo": (52000, "luxury"),
    "volkswagen": (33000, "mainstream"),
    "nissan": (31000, "mainstream"),
    "land rover": (78000, "luxury"),
    "cadillac": (58000, "luxury"),
    "polestar": (58000, "ev"),
    "mini": (34000, "mainstream"),
}

# Retention curve (% of original MSRP retained at year age 0, 1, 2, 3, 5, 7, 10, 15, 20)
RETENTION_CURVES: dict[str, tuple[tuple[float, float], ...]] = {
    "high_retention": ((0, 0.94), (1, 0.85), (2, 0.78), (3, 0.72), (5, 0.60), (7, 0.49), (10, 0.36), (15, 0.22), (20, 0.14)),
    "truck":          ((0, 0.93), (1, 0.84), (2, 0.77), (3, 0.71), (5, 0.59), (7, 0.48), (10, 0.35), (15, 0.22), (20, 0.14)),
    "sports":         ((0, 0.94), (1, 0.86), (2, 0.79), (3, 0.73), (5, 0.62), (7, 0.52), (10, 0.41), (15, 0.30), (20, 0.24)),
    "mainstream":     ((0, 0.92), (1, 0.80), (2, 0.72), (3, 0.65), (5, 0.51), (7, 0.40), (10, 0.27), (15, 0.15), (20, 0.09)),
    "luxury":         ((0, 0.90), (1, 0.75), (2, 0.65), (3, 0.56), (5, 0.41), (7, 0.30), (10, 0.19), (15, 0.11), (20, 0.07)),
    "ev":             ((0, 0.89), (1, 0.73), (2, 0.63), (3, 0.54), (5, 0.40), (7, 0.29), (10, 0.18), (15, 0.10), (20, 0.06)),
}

TRIM_MULTIPLIERS: dict[str, float] = {
    "base": 0.94,
    "standard": 1.00,
    "mid": 1.11,
    "performance": 1.28,
}

CONDITION_MULTIPLIERS: dict[str, float] = {
    "excellent": 1.07,
    "good": 1.00,
    "fair": 0.88,
    "rough": 0.72,
}


def _now_iso() -> str:
  return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
  return date.today().isoformat()


def _http_get_bytes(url: str, headers: dict[str, str] | None = None, timeout: float = 15.0) -> bytes:
  hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}
  if headers:
    hdrs.update(headers)
  req = urllib.request.Request(url, headers=hdrs)
  with urllib.request.urlopen(req, timeout=timeout) as resp:
    return resp.read()


def _http_open_stream(url: str, timeout: float = 20.0):
  req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
  return urllib.request.urlopen(req, timeout=timeout)


def _interp_curve(knots: tuple[tuple[float, float], ...], x: float) -> float:
  if x <= knots[0][0]:
    return knots[0][1]
  if x >= knots[-1][0]:
    return knots[-1][1]
  for i in range(len(knots) - 1):
    x0, y0 = knots[i]
    x1, y1 = knots[i + 1]
    if x0 <= x <= x1:
      t = (x - x0) / max(1e-6, x1 - x0)
      return y0 + t * (y1 - y0)
  return knots[-1][1]


def _normalize_make(make: str) -> str:
  s = re.sub(r"\s+", " ", (make or "").strip().lower())
  aliases = {
      "chevy": "chevrolet",
      "merc": "mercedes-benz",
      "mercedes": "mercedes-benz",
      "mercedes benz": "mercedes-benz",
      "vw": "volkswagen",
      "landrover": "land rover",
      "range rover": "land rover",
  }
  return aliases.get(s, s)


def _lookup_vehicle_spec(make: str, model: str, body_hint: str = "", fuel_hint: str = "") -> tuple[int, str]:
  mk = _normalize_make(make)
  md = re.sub(r"\s+", " ", (model or "").strip().lower())
  models = VEHICLE_CATALOG.get(mk) or {}
  if md in models:
    return models[md]
  # Longest prefix / substring match (e.g. "RAV4 Hybrid" -> "rav4", "F-150 XLT" -> "f-150")
  best_k = ""
  for k in models:
    if k in md or md in k:
      if len(k) > len(best_k):
        best_k = k
  if best_k:
    return models[best_k]

  base_msrp, seg = BRAND_DEFAULT_MSRP.get(mk, (36000, "mainstream"))
  fh = (fuel_hint or "").lower()
  bh = (body_hint or "").lower()
  if "electric" in fh or "bev" in fh or "ev" in md.split():
    seg = "ev"
    base_msrp = max(base_msrp, 44000)
  elif "pickup" in bh or "truck" in bh:
    seg = "truck"
    base_msrp = max(base_msrp, 42000)
  elif "suv" in bh or "sport utility" in bh:
    base_msrp = int(round(base_msrp * 1.12))
  return (base_msrp, seg)


def _subtract_months(d: date, months: int) -> date:
  y = d.year
  m = d.month - months
  while m <= 0:
    m += 12
    y -= 1
  return date(y, m, min(d.day, 28))


def geocode_us_address(
    address: str,
    *,
    fetcher: Callable[[str], bytes] | None = None,
) -> dict[str, object]:
  """Standardize a US address & extract ZIP via official US Census Geocoder."""
  addr_clean = re.sub(r"\s+", " ", (address or "").strip())
  m_zip = _ZIP_RE.search(addr_clean)
  fallback_zip = m_zip.group(1) if m_zip else ""
  out: dict[str, object] = {
      "inputAddress": addr_clean,
      "standardizedAddress": addr_clean,
      "zip": fallback_zip,
      "city": "",
      "state": "",
      "lat": None,
      "lon": None,
      "geocoded": False,
  }
  if not addr_clean:
    return out

  url = CENSUS_GEOCODE_URL.format(addr=urllib.parse.quote(addr_clean))
  try:
    raw = fetcher(url) if fetcher else _http_get_bytes(url, timeout=8.0)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    matches = (data.get("result") or {}).get("addressMatches") or []
    if matches:
      m0 = matches[0]
      comps = m0.get("addressComponents") or {}
      coords = m0.get("coordinates") or {}
      z = str(comps.get("zip") or fallback_zip).strip()
      if len(z) >= 5 and z[:5].isdigit():
        z = z[:5]
      out.update({
          "standardizedAddress": str(m0.get("matchedAddress") or addr_clean),
          "zip": z or fallback_zip,
          "city": str(comps.get("city") or "").title(),
          "state": str(comps.get("state") or "").upper(),
          "lat": coords.get("y"),
          "lon": coords.get("x"),
          "geocoded": True,
      })
  except Exception:
    pass
  return out


def fetch_zillow_zhvi_for_zip(
    zip_code: str,
    *,
    dataset: str = "all",
    stream_opener: Callable[[str], object] | None = None,
) -> dict[str, object] | None:
  """Stream Zillow Research Open ZHVI CSV for a single 5-digit US ZIP code."""
  z = (zip_code or "").strip()[:5]
  if len(z) != 5 or not z.isdigit():
    return None

  ds_key = dataset if dataset in ZILLOW_ZHVI_URLS else "all"
  cache_key = (ds_key, z)
  now = time.time()
  cached = _ZHVI_CACHE.get(cache_key)
  if cached and (now - cached[0]) < _ZHVI_TTL_SEC:
    return dict(cached[1])

  url = ZILLOW_ZHVI_URLS[ds_key]
  needle = f",{z},".encode("ascii")
  needle_q = f',"{z}",'.encode("ascii")
  resp = stream_opener(url) if stream_opener else _http_open_stream(url, timeout=22.0)
  try:
    hdr_raw = resp.readline()
    if not hdr_raw:
      return None
    hdr = [c.strip().strip('"') for c in hdr_raw.decode("utf-8", errors="replace").strip().split(",")]
    # Date columns begin at index 9 (YYYY-MM-DD)
    date_cols = [(i, c) for i, c in enumerate(hdr) if _ISO_DATE_RE.match(c)]
    if not date_cols:
      return None

    matched_line = None
    for raw_line in resp:
      if needle in raw_line or needle_q in raw_line:
        parts = [c.strip().strip('"') for c in raw_line.decode("utf-8", errors="replace").strip().split(",")]
        if len(parts) > 9 and parts[2].zfill(5) == z:
          matched_line = parts
          break
  finally:
    try:
      resp.close()
    except Exception:
      pass

  if not matched_line:
    return None

  series: list[tuple[str, float]] = []
  for idx, dt_str in date_cols:
    if idx < len(matched_line) and matched_line[idx]:
      try:
        v = float(matched_line[idx])
        if math.isfinite(v) and v > 0:
          series.append((dt_str, v))
      except ValueError:
        continue
  if not series:
    return None

  latest_date, latest_val = series[-1]
  yoy_pct = None
  if len(series) >= 13 and series[-13][1] > 0:
    yoy_pct = round(((latest_val / series[-13][1]) - 1.0) * 100.0, 2)

  res = {
      "zip": z,
      "dataset": ds_key,
      "city": matched_line[6] if len(matched_line) > 6 else "",
      "state": matched_line[5] if len(matched_line) > 5 else "",
      "metro": matched_line[7] if len(matched_line) > 7 else "",
      "county": matched_line[8] if len(matched_line) > 8 else "",
      "latestDate": latest_date,
      "latestValue": round(latest_val, 2),
      "yoyPct": yoy_pct,
      "series": series,
  }
  _ZHVI_CACHE[cache_key] = (now, res)
  return dict(res)


def _find_series_value_on_or_before(series: list[tuple[str, float]], target_iso: str) -> tuple[str, float] | None:
  if not series or not target_iso:
    return None
  ym = target_iso[:7]
  best = None
  for dt_str, val in series:
    if dt_str[:7] <= ym:
      best = (dt_str, val)
    else:
      break
  return best or series[0]


def estimate_house_value(
    *,
    address: str,
    property_type: str = "sfr",
    bedrooms: int = 0,
    sqft: float = 0.0,
    purchase_price: float = 0.0,
    purchase_date: str = "",
    rentcast_api_key: str = "",
    fetcher: Callable[[str], bytes] | None = None,
    stream_opener: Callable[[str], object] | None = None,
) -> dict[str, object]:
  """Estimate US home value from street address via Census Geocoder + Zillow Research ZHVI (or optional RentCast AVM)."""
  addr = re.sub(r"\s+", " ", (address or "").strip())
  if not addr:
    raise ValueError("Please enter a street address or US ZIP code.")

  geo = geocode_us_address(addr, fetcher=fetcher)
  z = str(geo.get("zip") or "")
  std_addr = str(geo.get("standardizedAddress") or addr)
  city = str(geo.get("city") or "")
  state = str(geo.get("state") or "")

  redfin_url = f"https://www.redfin.com/stingray/do/location-autocomplete?location={urllib.parse.quote(std_addr)}"
  redfin_search_url = f"https://www.google.com/search?q={urllib.parse.quote(std_addr + ' site:redfin.com')}"
  zillow_search_url = f"https://www.zillow.com/homes/{urllib.parse.quote(std_addr.replace(' ', '-'))}_rb/"

  # 1. Optional exact street-address AVM via RentCast API key (if configured by user)
  rc_key = (rentcast_api_key or os.environ.get("RENTCAST_API_KEY") or "").strip()
  rc_price = None
  rc_range = None
  if rc_key:
    try:
      rc_url = RENTCAST_AVM_URL.format(addr=urllib.parse.quote(std_addr))
      raw = (
          fetcher(rc_url)
          if fetcher
          else _http_get_bytes(rc_url, headers={"X-Api-Key": rc_key}, timeout=12.0)
      )
      rc = json.loads(raw.decode("utf-8", errors="replace"))
      if isinstance(rc, dict) and rc.get("price"):
        rc_price = float(rc["price"])
        if rc.get("priceRangeLow") and rc.get("priceRangeHigh"):
          rc_range = [round(float(rc["priceRangeLow"])), round(float(rc["priceRangeHigh"]))]
    except Exception:
      pass

  # 2. Zillow Research Open ZHVI by ZIP (+ property type / bedroom count)
  if not z:
    raise ValueError(
        "Could not resolve a 5-digit US ZIP code for that address. "
        "Include city, state, and ZIP (e.g., '123 Main St, Bellevue, WA 98004')."
    )

  beds = max(0, min(5, int(bedrooms or 0)))
  ptype = (property_type or "sfr").strip().lower()
  candidate_datasets: list[str] = []
  if ptype == "condo":
    candidate_datasets.append("condo")
  elif beds >= 1:
    candidate_datasets.append(f"bd{beds}")
  if ptype in ("sfr", "townhouse"):
    candidate_datasets.append("sfr")
  candidate_datasets.append("all")

  zhvi = None
  for ds in dict.fromkeys(candidate_datasets):
    zhvi = fetch_zillow_zhvi_for_zip(z, dataset=ds, stream_opener=stream_opener)
    if zhvi:
      break

  if not zhvi and not rc_price:
    raise ValueError(f"No Zillow Research home-value data found for ZIP {z}.")

  if zhvi:
    city = city or str(zhvi.get("city") or "")
    state = state or str(zhvi.get("state") or "")

  today_str = _today_iso()
  series: list[tuple[str, float]] = list(zhvi["series"]) if zhvi else []  # type: ignore[arg-type]
  zhvi_latest = float(zhvi["latestValue"]) if zhvi else 0.0
  zhvi_date = str(zhvi["latestDate"]) if zhvi else today_str
  yoy_pct = zhvi.get("yoyPct") if zhvi else None
  ds_used = str(zhvi.get("dataset") or "all") if zhvi else "rentcast"

  ds_human = {
      "all": "All Homes",
      "sfr": "Single Family",
      "condo": "Condo",
      "bd1": "1-Bed",
      "bd2": "2-Bed",
      "bd3": "3-Bed",
      "bd4": "4-Bed",
      "bd5": "5+ Bed",
  }.get(ds_used, ds_used)

  # Compute calibrated market value & monthly historical series
  p_price = float(purchase_price or 0.0)
  p_date = (purchase_date or "").strip()
  est_val = 0.0
  source_label = ""
  hist_points: list[dict[str, object]] = []

  if rc_price and rc_price > 0:
    est_val = round(rc_price)
    source_label = f"RentCast Property AVM (ZIP {z})"
    if series and zhvi_latest > 0:
      scale = est_val / zhvi_latest
      cutoff_ym = p_date[:7] if len(p_date) >= 7 else _subtract_months(date.today(), 36).isoformat()[:7]
      for d_s, v in series:
        if d_s[:7] >= cutoff_ym:
          hist_points.append({"date": d_s, "value": round(v * scale)})
  elif p_price > 0 and len(p_date) >= 7 and series:
    anchor = _find_series_value_on_or_before(series, p_date)
    if anchor and anchor[1] > 0:
      ratio = zhvi_latest / anchor[1]
      est_val = round(p_price * ratio)
      chg_pct = (ratio - 1.0) * 100.0
      source_label = f"Zillow ZHVI Indexed (ZIP {z} • {ds_human} • {chg_pct:+.1f}% since {p_date[:7]})"
      for d_s, v in series:
        if d_s[:7] >= p_date[:7]:
          hist_points.append({"date": d_s, "value": round(p_price * (v / anchor[1]))})
    else:
      est_val = round(zhvi_latest)
      source_label = f"Zillow Research ZHVI (ZIP {z} • {ds_human} • {zhvi_date[:7]})"
  else:
    size_mult = 1.0
    sq = float(sqft or 0.0)
    if sq >= 300:
      typ_sq = TYPICAL_SQFT_BY_BEDS.get(beds, 2050.0)
      size_mult = max(0.65, min(1.75, math.pow(sq / typ_sq, 0.55)))
    est_val = round(zhvi_latest * size_mult)
    sq_note = f" • {int(round(sq)):,} sqft" if sq >= 300 else ""
    source_label = f"Zillow Research ZHVI (ZIP {z} • {ds_human}{sq_note} • {zhvi_date[:7]})"
    cutoff_ym = _subtract_months(date.today(), 36).isoformat()[:7]
    for d_s, v in series:
      if d_s[:7] >= cutoff_ym:
        hist_points.append({"date": d_s, "value": round(v * size_mult)})

  if not hist_points or hist_points[-1]["date"] < today_str:
    hist_points.append({"date": today_str, "value": est_val})

  # Compute practical market range (±6% around ZIP-calibrated estimate unless RentCast gave exact range)
  val_range = rc_range or [round(est_val * 0.94), round(est_val * 1.06)]
  # Friendly short name from street portion
  street_part = std_addr.split(",")[0].strip().title() if "," in std_addr else std_addr.title()

  return {
      "kind": "house",
      "suggestedName": street_part or f"Home ({z})",
      "estimatedValue": est_val,
      "valueRange": val_range,
      "asOf": today_str,
      "valuationSource": source_label,
      "history": hist_points,
      "valuationMeta": {
          "address": addr,
          "standardizedAddress": std_addr,
          "zip": z,
          "city": city,
          "state": state,
          "propertyType": ptype,
          "bedrooms": beds,
          "sqft": int(round(float(sqft or 0))),
          "zhviLatest": round(zhvi_latest) if zhvi_latest else None,
          "zhviDate": zhvi_date,
          "zhviYoYPct": yoy_pct,
          "zhviDataset": ds_used,
          "redfinUrl": redfin_search_url,
          "zillowUrl": zillow_search_url,
          "redfinQuery": redfin_url,
      },
  }


def decode_vin_nhtsa(
    vin: str,
    *,
    fetcher: Callable[[str], bytes] | None = None,
) -> dict[str, object]:
  """Decode a 17-character VIN via official US DOT NHTSA vPIC API."""
  clean = re.sub(r"[^A-Za-z0-9]", "", (vin or "").strip().upper())
  if len(clean) != 17:
    raise ValueError("VIN must be exactly 17 alphanumeric characters.")
  url = NHTSA_VIN_URL.format(vin=urllib.parse.quote(clean))
  raw = fetcher(url) if fetcher else _http_get_bytes(url, timeout=10.0)
  data = json.loads(raw.decode("utf-8", errors="replace"))
  rows = data.get("Results") or []
  if not rows:
    raise ValueError("No NHTSA vehicle record found for that VIN.")
  r0 = rows[0]
  year_str = str(r0.get("ModelYear") or "").strip()
  make = str(r0.get("Make") or "").strip().title()
  model = str(r0.get("Model") or "").strip()
  trim = str(r0.get("Trim") or r0.get("Series") or "").strip()
  body = str(r0.get("BodyClass") or "").strip()
  fuel = str(r0.get("FuelTypePrimary") or r0.get("ElectrificationLevel") or "").strip()
  if not (year_str.isdigit() and make and model):
    raise ValueError("VIN could not be decoded into Year/Make/Model by NHTSA.")
  return {
      "vin": clean,
      "year": int(year_str),
      "make": make,
      "model": model,
      "trim": trim,
      "bodyClass": body,
      "fuelType": fuel,
      "valid": True,
  }


def list_vehicle_models_nhtsa(
    make: str,
    year: int,
    *,
    fetcher: Callable[[str], bytes] | None = None,
) -> list[str]:
  """Query official US DOT NHTSA vPIC API for valid models of Make + Model Year."""
  mk = (make or "").strip()
  yr = int(year or 0)
  if not mk or yr < 1985 or yr > date.today().year + 2:
    return []
  url = NHTSA_MODELS_URL.format(make=urllib.parse.quote(mk), year=yr)
  try:
    raw = fetcher(url) if fetcher else _http_get_bytes(url, timeout=8.0)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    names = sorted({
        str(r.get("Model_Name") or "").strip()
        for r in (data.get("Results") or [])
        if str(r.get("Model_Name") or "").strip()
    })
    return names
  except Exception:
    return []


def estimate_car_value(
    *,
    year: int,
    make: str,
    model: str,
    trim_tier: str = "standard",
    mileage: float = -1.0,
    condition: str = "good",
    vin: str = "",
    purchase_price: float = 0.0,
    purchase_date: str = "",
    fetcher: Callable[[str], bytes] | None = None,
) -> dict[str, object]:
  """Estimate US vehicle market value using NHTSA vPIC verification + calibrated MSRP/retention curves."""
  cur_year = date.today().year
  yr = int(year or 0)
  mk = (make or "").strip()
  md = (model or "").strip()
  body_hint = ""
  fuel_hint = ""
  nhtsa_verified = False

  # 1. If VIN provided, decode via NHTSA first
  clean_vin = re.sub(r"[^A-Za-z0-9]", "", (vin or "").strip().upper())
  if len(clean_vin) == 17:
    try:
      dec = decode_vin_nhtsa(clean_vin, fetcher=fetcher)
      yr = yr or int(dec["year"])
      mk = mk or str(dec["make"])
      md = md or str(dec["model"])
      body_hint = str(dec.get("bodyClass") or "")
      fuel_hint = str(dec.get("fuelType") or "")
      nhtsa_verified = True
    except Exception:
      pass

  if yr < 1985 or yr > cur_year + 2:
    raise ValueError(f"Please enter a valid model year between 1985 and {cur_year + 2}.")
  if not mk or not md:
    raise ValueError("Please enter both vehicle Make and Model (or decode a 17-character VIN).")

  # 2. Verify Make/Model against official US DOT NHTSA vPIC when online
  if not nhtsa_verified:
    try:
      official_models = list_vehicle_models_nhtsa(mk, yr, fetcher=fetcher)
      md_low = md.lower()
      if any(m.lower() == md_low or md_low in m.lower() or m.lower() in md_low for m in official_models):
        nhtsa_verified = True
    except Exception:
      pass

  base_2026_msrp, seg = _lookup_vehicle_spec(mk, md, body_hint=body_hint, fuel_hint=fuel_hint)
  age_yrs = max(0.0, float(cur_year - yr))

  # Back-adjust historical MSRP (~2.5% annual auto price inflation relative to 2026)
  years_before_2026 = max(-1.0, min(25.0, float(2026 - yr)))
  orig_msrp = round(base_2026_msrp / math.pow(1.025, years_before_2026))
  trim_key = (trim_tier or "standard").strip().lower()
  trim_mult = TRIM_MULTIPLIERS.get(trim_key, 1.0)
  cond_key = (condition or "good").strip().lower()
  cond_mult = CONDITION_MULTIPLIERS.get(cond_key, 1.0)
  eff_msrp = orig_msrp * trim_mult

  # Default mileage if omitted: 11,500 miles per year of age
  expected_mi = max(1500.0, age_yrs * 11500.0) if age_yrs > 0 else 1000.0
  actual_mi = float(mileage) if (mileage is not None and float(mileage) >= 0) else expected_mi
  mi_diff = actual_mi - expected_mi
  # Smooth bounded mileage adjustment (~0.75% per 5,000 miles over/under expected, capped [0.68, 1.12])
  mi_mult = max(0.68, min(1.12, math.exp(-0.0000018 * mi_diff)))

  curve = RETENTION_CURVES.get(seg, RETENTION_CURVES["mainstream"])
  ret_now = _interp_curve(curve, age_yrs)
  model_val = max(1200.0, eff_msrp * ret_now * mi_mult * cond_mult)

  # Optional purchase price calibration (if user entered purchase price & date)
  p_price = float(purchase_price or 0.0)
  p_date = (purchase_date or "").strip()
  cal_scale = 1.0
  if p_price > 500 and len(p_date) >= 7:
    try:
      p_yr = int(p_date[:4])
      p_mo = int(p_date[5:7])
      p_age = max(0.0, (p_yr + (p_mo - 1) / 12.0) - yr)
      ret_at_buy = _interp_curve(curve, p_age)
      if ret_at_buy > 0.05:
        cal_val = p_price * (ret_now / ret_at_buy) * (mi_mult ** 0.5) * (cond_mult ** 0.5)
        # Blend 75% purchase-calibrated + 25% market curve for realistic smooth tracking
        model_val = max(1200.0, 0.75 * cal_val + 0.25 * model_val)
        cal_scale = model_val / max(1.0, eff_msrp * ret_now * mi_mult * cond_mult)
    except ValueError:
      pass

  est_val = int(round(model_val / 50.0) * 50)
  today_d = date.today()
  today_str = today_d.isoformat()

  # Generate monthly historical depreciation series (last 24 months or since purchase_date)
  months_back = 24
  if len(p_date) >= 7:
    try:
      p_yr, p_mo = int(p_date[:4]), int(p_date[5:7])
      diff_m = (today_d.year - p_yr) * 12 + (today_d.month - p_mo)
      months_back = max(1, min(60, diff_m))
    except ValueError:
      pass
  months_back = min(months_back, max(1, int(age_yrs * 12) + 6))

  hist_points: list[dict[str, object]] = []
  for m_ago in range(months_back, 0, -1):
    d_m = _subtract_months(today_d, m_ago)
    age_m = max(0.0, age_yrs - (m_ago / 12.0))
    ret_m = _interp_curve(curve, age_m)
    v_m = max(1200.0, eff_msrp * ret_m * mi_mult * cond_mult * cal_scale)
    hist_points.append({"date": d_m.isoformat(), "value": int(round(v_m / 50.0) * 50)})
  hist_points.append({"date": today_str, "value": est_val})

  mk_slug = re.sub(r"[^a-z0-9]+", "-", mk.lower()).strip("-")
  md_slug = re.sub(r"[^a-z0-9]+", "-", md.lower()).strip("-")
  kbb_url = f"https://www.kbb.com/{mk_slug}/{md_slug}/{yr}/"
  edmunds_url = f"https://www.edmunds.com/{mk_slug}/{md_slug}/{yr}/appraisal-value/"

  src_prefix = "NHTSA vPIC + Market Curve" if nhtsa_verified else "US Auto Market Curve"
  source_label = f"{src_prefix} ({yr} {mk} {md} • {int(round(actual_mi)):,} mi • {cond_key.title()})"

  return {
      "kind": "car",
      "suggestedName": f"{yr} {mk} {md}",
      "estimatedValue": est_val,
      "valueRange": [int(round(est_val * 0.92 / 50.0) * 50), int(round(est_val * 1.08 / 50.0) * 50)],
      "asOf": today_str,
      "valuationSource": source_label,
      "history": hist_points,
      "valuationMeta": {
          "year": yr,
          "make": mk,
          "model": md,
          "trimTier": trim_key,
          "mileage": int(round(actual_mi)),
          "condition": cond_key,
          "vin": clean_vin,
          "origMsrp": int(round(eff_msrp)),
          "retainedPct": round((est_val / max(1.0, eff_msrp)) * 100.0, 1),
          "segment": seg,
          "nhtsaVerified": nhtsa_verified,
          "bodyClass": body_hint,
          "fuelType": fuel_hint,
          "kbbUrl": kbb_url,
          "edmundsUrl": edmunds_url,
      },
  }


def normalize_fixed_asset(raw: dict[str, object]) -> dict[str, object]:
  """Validate & normalize a fixed asset payload before persisting into vault.fixedAssets."""
  kind = str(raw.get("kind") or "other").strip().lower()
  if kind not in ("house", "car", "other"):
    kind = "other"
  name = str(raw.get("name") or "").strip()
  if not name:
    name = "Primary Residence" if kind == "house" else ("Vehicle" if kind == "car" else "Fixed Asset")

  aid = str(raw.get("id") or "").strip()
  if not aid or not aid.startswith("FA_"):
    h = hashlib.sha256(f"{kind}|{name}|{time.time_ns()}".encode("utf-8")).hexdigest()[:10].upper()
    aid = f"FA_{kind.upper()}_{h}"

  est_val = max(0.0, round(float(raw.get("estimatedValue") or 0.0), 2))
  loan_bal = max(0.0, round(float(raw.get("loanBalance") or 0.0), 2))
  net_eq = round(est_val - loan_bal, 2)
  p_price = max(0.0, round(float(raw.get("purchasePrice") or 0.0), 2))
  p_date = str(raw.get("purchaseDate") or "").strip()[:10]
  as_of = str(raw.get("asOf") or _today_iso()).strip()[:10]
  val_mode = "manual" if str(raw.get("valuationMode") or "auto").lower() == "manual" else "auto"
  include_nw = bool(raw.get("includeInNetWorth", True))

  hist_in = raw.get("history")
  hist_clean: list[dict[str, object]] = []
  if isinstance(hist_in, list):
    seen_d: dict[str, float] = {}
    for pt in hist_in:
      if isinstance(pt, dict) and pt.get("date"):
        d_s = str(pt["date"])[:10]
        try:
          seen_d[d_s] = max(0.0, round(float(pt.get("value") or 0.0), 2))
        except (TypeError, ValueError):
          continue
    hist_clean = [{"date": d_s, "value": v} for d_s, v in sorted(seen_d.items())]
  if not hist_clean:
    hist_clean = [{"date": as_of, "value": est_val}]
  elif hist_clean[-1]["date"] == as_of:
    hist_clean[-1]["value"] = est_val
  elif hist_clean[-1]["date"] < as_of:
    hist_clean.append({"date": as_of, "value": est_val})

  meta = raw.get("valuationMeta") if isinstance(raw.get("valuationMeta"), dict) else {}
  return {
      "id": aid,
      "kind": kind,
      "name": name,
      "valuationMode": val_mode,
      "estimatedValue": est_val,
      "loanBalance": loan_bal,
      "netEquity": net_eq,
      "purchasePrice": p_price,
      "purchaseDate": p_date,
      "asOf": as_of,
      "valuationSource": str(raw.get("valuationSource") or ("Manual valuation" if val_mode == "manual" else "Online estimate")),
      "valuationMeta": meta,
      "history": hist_clean,
      "includeInNetWorth": include_nw,
      "updatedAt": _now_iso(),
  }


def sync_fixed_assets_into_vault(vault: dict[str, object]) -> None:
  """Project vault.fixedAssets into vault.accounts & vault.balanceHistory cleanly."""
  assets_raw = vault.get("fixedAssets")
  if not isinstance(assets_raw, list):
    assets_raw = []
    vault["fixedAssets"] = assets_raw

  accounts = vault.setdefault("accounts", {})
  if not isinstance(accounts, dict):
    accounts = {}
    vault["accounts"] = accounts
  bal_hist = vault.setdefault("balanceHistory", [])
  if not isinstance(bal_hist, list):
    bal_hist = []
    vault["balanceHistory"] = bal_hist

  global_include = bool((vault.get("settings") or {}).get("includeFixedAssetsInNetWorth", True)) if isinstance(vault.get("settings"), dict) else True
  active_ids: set[str] = set()
  if global_include:
    for a in assets_raw:
      if not isinstance(a, dict) or not a.get("id"):
        continue
      if a.get("includeInNetWorth", True):
        active_ids.add(str(a["id"]))

  # 1. Remove any stale fixed-asset-managed accounts no longer present or excluded
  stale_accts = [
      aid for aid, acct in accounts.items()
      if isinstance(acct, dict) and (acct.get("fixedAssetId") or str(aid).startswith("FA_")) and aid not in active_ids
  ]
  for aid in stale_accts:
    accounts.pop(aid, None)

  # 2. Strip all previous fixed_asset balanceHistory entries so edits/deletions never leave orphans
  kept_hist = [
      pt for pt in bal_hist
      if not (
          isinstance(pt, dict)
          and (pt.get("source") == "fixed_asset" or str(pt.get("accountId") or "").startswith("FA_"))
      )
  ]

  # 3. Upsert every included fixed asset into accounts & balanceHistory
  for a in assets_raw:
    if not isinstance(a, dict):
      continue
    aid = str(a.get("id") or "")
    if not aid or aid not in active_ids:
      continue
    kind = str(a.get("kind") or "other")
    est_val = float(a.get("estimatedValue") or 0.0)
    loan_bal = float(a.get("loanBalance") or 0.0)
    net_eq = round(est_val - loan_bal, 2)
    as_of = str(a.get("asOf") or _today_iso())

    if kind == "house":
      inst = "Real Estate"
      disp_type = "Real Estate"
      tax_bucket = "real_estate"
      mask_num = f"ZIP {a.get('valuationMeta', {}).get('zip') or 'Home'}" if isinstance(a.get("valuationMeta"), dict) else "Home"
    elif kind == "car":
      inst = "Vehicles"
      disp_type = "Vehicle"
      tax_bucket = "fixed_asset"
      yr_meta = a.get("valuationMeta", {}).get("year") if isinstance(a.get("valuationMeta"), dict) else ""
      mask_num = f"{yr_meta} Auto".strip()
    else:
      inst = "Fixed Assets"
      disp_type = "Fixed Asset"
      tax_bucket = "fixed_asset"
      mask_num = "Property"

    accounts[aid] = {
        "id": aid,
        "name": str(a.get("name") or disp_type),
        "number": aid,
        "maskedNumber": mask_num,
        "type": disp_type,
        "taxBucket": tax_bucket,
        "institution": inst,
        "currentValue": net_eq,
        "cashValue": 0.0,
        "investedValue": net_eq,
        "dayGain": 0.0,
        "asOf": as_of,
        "fixedAssetId": aid,
        "fixedAssetKind": kind,
        "source": "fixed_asset",
    }

    hist = a.get("history") if isinstance(a.get("history"), list) else [{"date": as_of, "value": est_val}]
    for pt in hist:
      if not isinstance(pt, dict) or not pt.get("date"):
        continue
      d_s = str(pt["date"])[:10]
      v_eq = round(float(pt.get("value") or 0.0) - loan_bal, 2)
      kept_hist.append({
          "date": d_s,
          "accountId": aid,
          "balance": v_eq,
          "cash": 0.0,
          "source": "fixed_asset",
      })

  kept_hist.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("accountId") or "")))
  vault["balanceHistory"] = kept_hist
