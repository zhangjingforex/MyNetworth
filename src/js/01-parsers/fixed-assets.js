  // --- Fixed Assets Client Helpers, Offline Estimators & Vault Sync ---
  const POPULAR_CAR_MAKES = [
    "Acura", "Audi", "BMW", "Cadillac", "Chevrolet", "Ford", "Genesis", "GMC",
    "Honda", "Hyundai", "Jeep", "Kia", "Land Rover", "Lexus", "Lucid", "Mazda",
    "Mercedes-Benz", "Mini", "Nissan", "Polestar", "Porsche", "Ram", "Rivian",
    "Subaru", "Tesla", "Toyota", "Volkswagen", "Volvo",
  ];

  // Compact client fallback MSRP/segment map for offline file:// mode (server mode uses py/fixed_assets.py + NHTSA vPIC)
  const CLIENT_CAR_DEFAULTS = {
    toyota: [34000, "high"], lexus: [54000, "high"], honda: [32000, "high"],
    acura: [46000, "lux"], tesla: [48000, "ev"], rivian: [75000, "ev"],
    lucid: [75000, "ev"], porsche: [88000, "high"], bmw: [58000, "lux"],
    "mercedes-benz": [64000, "lux"], audi: [54000, "lux"], subaru: [31000, "high"],
    mazda: [32000, "main"], hyundai: [32000, "main"], kia: [33000, "main"],
    genesis: [54000, "lux"], ford: [38000, "main"], chevrolet: [38000, "main"],
    gmc: [48000, "high"], jeep: [40000, "main"], ram: [46000, "high"],
    volvo: [52000, "lux"], volkswagen: [33000, "main"], nissan: [31000, "main"],
    "land rover": [78000, "lux"], cadillac: [58000, "lux"], polestar: [58000, "ev"],
    mini: [34000, "main"],
  };

  const CLIENT_CAR_MODELS = {
    "tesla|model 3": [41500, "ev"], "tesla|model y": [46500, "ev"], "tesla|model s": [78000, "ev"], "tesla|model x": [83000, "ev"],
    "toyota|corolla": [23500, "high"], "toyota|camry": [30000, "high"], "toyota|rav4": [31500, "high"],
    "toyota|highlander": [41500, "high"], "toyota|sienna": [40500, "high"], "toyota|tacoma": [35000, "high"], "toyota|4runner": [44000, "high"],
    "honda|civic": [25500, "high"], "honda|accord": [29500, "high"], "honda|cr-v": [31500, "high"], "honda|pilot": [42000, "high"], "honda|odyssey": [42500, "high"],
    "lexus|rx": [52500, "high"], "lexus|nx": [44000, "high"], "lexus|es": [45000, "high"], "lexus|gx": [67500, "high"],
    "bmw|x3": [51000, "lux"], "bmw|x5": [68500, "lux"], "bmw|3 series": [47500, "lux"], "bmw|i4": [54000, "ev"],
    "mercedes-benz|glc": [50500, "lux"], "mercedes-benz|gle": [64500, "lux"], "mercedes-benz|c-class": [49500, "lux"],
    "porsche|macan": [65000, "high"], "porsche|cayenne": [86000, "high"], "porsche|911": [124000, "high"], "porsche|taycan": [101000, "ev"],
    "audi|q5": [47500, "lux"], "audi|q7": [62500, "lux"], "subaru|outback": [31000, "high"], "subaru|forester": [31500, "high"],
    "ford|f-150": [42000, "high"], "ford|mustang mach-e": [42000, "ev"], "rivian|r1s": [78000, "ev"], "rivian|r1t": [72000, "ev"],
  };

  function _interpClientCurve(knots, x) {
    if (x <= knots[0][0]) return knots[0][1];
    if (x >= knots[knots.length - 1][0]) return knots[knots.length - 1][1];
    for (let i = 0; i < knots.length - 1; i++) {
      const [x0, y0] = knots[i];
      const [x1, y1] = knots[i + 1];
      if (x >= x0 && x <= x1) return y0 + ((x - x0) / Math.max(1e-6, x1 - x0)) * (y1 - y0);
    }
    return knots[knots.length - 1][1];
  }

  function _isoMonthsAgo(monthsAgo) {
    const d = new Date();
    d.setDate(Math.min(d.getDate(), 28));
    d.setMonth(d.getMonth() - monthsAgo);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }

  function estimateCarClient(params) {
    const curYear = new Date().getFullYear();
    const yr = Math.round(Number(params.year || 0));
    const mk = String(params.make || "").trim();
    const md = String(params.model || "").trim();
    if (yr < 1985 || yr > curYear + 2) throw new Error(`Enter a valid model year (1985–${curYear + 2}).`);
    if (!mk || !md) throw new Error("Enter both Make and Model.");

    const mkLow = mk.toLowerCase();
    const mdLow = md.toLowerCase();
    const spec = CLIENT_CAR_MODELS[`${mkLow}|${mdLow}`]
      || Object.entries(CLIENT_CAR_MODELS).find(([k]) => k.startsWith(`${mkLow}|`) && mdLow.includes(k.split("|")[1]))?.[1]
      || CLIENT_CAR_DEFAULTS[mkLow]
      || [36000, "main"];
    const [base2026, seg] = spec;
    const ageYrs = Math.max(0, curYear - yr);
    const origMsrp = Math.round(base2026 / Math.pow(1.025, Math.max(-1, Math.min(25, 2026 - yr))));
    const trimMult = { base: 0.94, standard: 1.0, mid: 1.11, performance: 1.28 }[params.trimTier || "standard"] || 1.0;
    const condMult = { excellent: 1.07, good: 1.0, fair: 0.88, rough: 0.72 }[params.condition || "good"] || 1.0;
    const effMsrp = origMsrp * trimMult;

    const expMi = ageYrs > 0 ? ageYrs * 11500 : 1000;
    const actMi = (params.mileage !== "" && params.mileage !== null && Number.isFinite(Number(params.mileage)) && Number(params.mileage) >= 0)
      ? Number(params.mileage)
      : expMi;
    const miMult = Math.max(0.68, Math.min(1.12, Math.exp(-0.0000018 * (actMi - expMi))));

    const curves = {
      high: [[0, 0.94], [1, 0.85], [2, 0.78], [3, 0.72], [5, 0.60], [7, 0.49], [10, 0.36], [15, 0.22], [20, 0.14]],
      main: [[0, 0.92], [1, 0.80], [2, 0.72], [3, 0.65], [5, 0.51], [7, 0.40], [10, 0.27], [15, 0.15], [20, 0.09]],
      lux:  [[0, 0.90], [1, 0.75], [2, 0.65], [3, 0.56], [5, 0.41], [7, 0.30], [10, 0.19], [15, 0.11], [20, 0.07]],
      ev:   [[0, 0.89], [1, 0.73], [2, 0.63], [3, 0.54], [5, 0.40], [7, 0.29], [10, 0.18], [15, 0.10], [20, 0.06]],
    };
    const curve = curves[seg] || curves.main;
    const retNow = _interpClientCurve(curve, ageYrs);
    const estVal = Math.round(Math.max(1200, effMsrp * retNow * miMult * condMult) / 50) * 50;

    const todayStr = todayIso();
    const monthsBack = Math.min(24, Math.max(1, ageYrs * 12 + 6));
    const history = [];
    for (let m = monthsBack; m > 0; m--) {
      const vM = Math.round(Math.max(1200, effMsrp * _interpClientCurve(curve, Math.max(0, ageYrs - m / 12)) * miMult * condMult) / 50) * 50;
      history.push({ date: _isoMonthsAgo(m), value: vM });
    }
    history.push({ date: todayStr, value: estVal });

    const mkSlug = mkLow.replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    const mdSlug = mdLow.replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    return {
      kind: "car",
      suggestedName: `${yr} ${mk} ${md}`,
      estimatedValue: estVal,
      valueRange: [Math.round(estVal * 0.92 / 50) * 50, Math.round(estVal * 1.08 / 50) * 50],
      asOf: todayStr,
      valuationSource: `US Auto Market Curve (${yr} ${mk} ${md} • ${Math.round(actMi).toLocaleString("en-US")} mi • ${String(params.condition || "good")})`,
      history,
      valuationMeta: {
        year: yr, make: mk, model: md, trimTier: params.trimTier || "standard",
        mileage: Math.round(actMi), condition: params.condition || "good",
        vin: String(params.vin || "").trim().toUpperCase(),
        origMsrp: Math.round(effMsrp),
        retainedPct: +((estVal / Math.max(1, effMsrp)) * 100).toFixed(1),
        kbbUrl: `https://www.kbb.com/${mkSlug}/${mdSlug}/${yr}/`,
        edmundsUrl: `https://www.edmunds.com/${mkSlug}/${mdSlug}/${yr}/appraisal-value/`,
      },
    };
  }

  function estimateHouseClientFallback(params) {
    const addr = String(params.address || "").trim();
    if (!addr) throw new Error("Enter a US street address or ZIP code.");
    const zipM = /\b(\d{5})(?:-\d{4})?\b/.exec(addr);
    const z = zipM ? zipM[1] : "";
    const pPrice = Number(params.purchasePrice || 0);
    const pDate = String(params.purchaseDate || "").trim();
    const todayStr = todayIso();
    let estVal = 0;
    const history = [];

    if (pPrice > 0 && pDate.length >= 7) {
      const yrs = Math.max(0, (isoToMs(todayStr) - isoToMs(pDate.length === 7 ? `${pDate}-01` : pDate)) / (365.25 * 86400000));
      const rate = 0.042; // US long-run ~4.2%/yr appreciation fallback in offline mode
      estVal = Math.round(pPrice * Math.pow(1 + rate, yrs));
      const months = Math.min(60, Math.max(1, Math.round(yrs * 12)));
      for (let m = months; m > 0; m--) {
        const yElap = Math.max(0, yrs - m / 12);
        history.push({ date: _isoMonthsAgo(m), value: Math.round(pPrice * Math.pow(1 + rate, yElap)) });
      }
      history.push({ date: todayStr, value: estVal });
    } else {
      const beds = Math.max(0, Math.min(5, Number(params.bedrooms || 3)));
      const sqft = Number(params.sqft || 0);
      const baseByBeds = { 0: 440000, 1: 270000, 2: 360000, 3: 455000, 4: 590000, 5: 760000 };
      estVal = sqft >= 300 ? Math.round(sqft * 245) : (baseByBeds[beds] || 455000);
      for (let m = 24; m > 0; m--) {
        history.push({ date: _isoMonthsAgo(m), value: Math.round(estVal / Math.pow(1.04, m / 12)) });
      }
      history.push({ date: todayStr, value: estVal });
    }

    const streetPart = addr.split(",")[0].trim() || (z ? `Home (${z})` : "Primary Residence");
    return {
      kind: "house",
      suggestedName: streetPart,
      estimatedValue: estVal,
      valueRange: [Math.round(estVal * 0.93), Math.round(estVal * 1.07)],
      asOf: todayStr,
      valuationSource: `Offline Estimate (run serve_networth.py for live Census + Zillow ZHVI ZIP ${z || "lookup"})`,
      history,
      valuationMeta: {
        address: addr,
        standardizedAddress: addr,
        zip: z,
        propertyType: params.propertyType || "sfr",
        bedrooms: Number(params.bedrooms || 0),
        sqft: Number(params.sqft || 0),
        redfinUrl: `https://www.google.com/search?q=${encodeURIComponent(addr + " site:redfin.com")}`,
        zillowUrl: `https://www.zillow.com/homes/${encodeURIComponent(addr.replace(/\s+/g, "-"))}_rb/`,
      },
    };
  }

  function normalizeFixedAssetClient(raw) {
    const kind = ["house", "car", "other"].includes(raw.kind) ? raw.kind : "other";
    const name = String(raw.name || "").trim() || (kind === "house" ? "Primary Residence" : (kind === "car" ? "Vehicle" : "Fixed Asset"));
    let id = String(raw.id || "").trim();
    if (!id || !id.startsWith("FA_")) {
      id = `FA_${kind.toUpperCase()}_${hashString(`${kind}|${name}|${Date.now()}|${Math.random()}`).slice(0, 10).toUpperCase()}`;
    }
    const estimatedValue = Math.max(0, +Number(raw.estimatedValue || 0).toFixed(2));
    const loanBalance = Math.max(0, +Number(raw.loanBalance || 0).toFixed(2));
    const netEquity = +(estimatedValue - loanBalance).toFixed(2);
    const asOf = String(raw.asOf || todayIso()).slice(0, 10);
    const history = Array.isArray(raw.history) && raw.history.length
      ? raw.history.map((pt) => ({ date: String(pt.date).slice(0, 10), value: Math.max(0, +Number(pt.value || 0).toFixed(2)) }))
      : [{ date: asOf, value: estimatedValue }];
    if (history[history.length - 1].date === asOf) history[history.length - 1].value = estimatedValue;
    else if (history[history.length - 1].date < asOf) history.push({ date: asOf, value: estimatedValue });

    return {
      id,
      kind,
      name,
      valuationMode: raw.valuationMode === "manual" ? "manual" : "auto",
      estimatedValue,
      loanBalance,
      netEquity,
      purchasePrice: Math.max(0, +Number(raw.purchasePrice || 0).toFixed(2)),
      purchaseDate: String(raw.purchaseDate || "").slice(0, 10),
      asOf,
      valuationSource: String(raw.valuationSource || "Manual valuation"),
      valuationMeta: (raw.valuationMeta && typeof raw.valuationMeta === "object") ? raw.valuationMeta : {},
      history,
      includeInNetWorth: raw.includeInNetWorth !== false,
      updatedAt: new Date().toISOString(),
    };
  }

  function syncFixedAssetsIntoVaultClient(vault) {
    if (!vault) return;
    if (!Array.isArray(vault.fixedAssets)) vault.fixedAssets = [];
    if (!vault.accounts || typeof vault.accounts !== "object") vault.accounts = {};
    if (!Array.isArray(vault.balanceHistory)) vault.balanceHistory = [];

    const globalInc = !(vault.settings && vault.settings.includeFixedAssetsInNetWorth === false);
    const activeIds = new Set(
      globalInc
        ? vault.fixedAssets.filter((a) => a && a.id && a.includeInNetWorth !== false).map((a) => a.id)
        : []
    );
    for (const [aid, acct] of Object.entries(vault.accounts)) {
      if ((acct && (acct.fixedAssetId || aid.startsWith("FA_"))) && !activeIds.has(aid)) {
        delete vault.accounts[aid];
      }
    }
    const kept = vault.balanceHistory.filter((pt) => !(pt && (pt.source === "fixed_asset" || String(pt.accountId || "").startsWith("FA_"))));

    for (const a of vault.fixedAssets) {
      if (!a || !activeIds.has(a.id)) continue;
      const est = Number(a.estimatedValue || 0);
      const loan = Number(a.loanBalance || 0);
      const netEq = +(est - loan).toFixed(2);
      const asOf = a.asOf || todayIso();
      const meta = a.valuationMeta || {};
      const isHouse = a.kind === "house";
      const isCar = a.kind === "car";
      vault.accounts[a.id] = {
        id: a.id,
        name: a.name,
        number: a.id,
        maskedNumber: isHouse ? `ZIP ${meta.zip || "Home"}` : (isCar ? `${meta.year || ""} Auto`.trim() : "Property"),
        type: isHouse ? "Real Estate" : (isCar ? "Vehicle" : "Fixed Asset"),
        taxBucket: isHouse ? "real_estate" : "fixed_asset",
        institution: isHouse ? "Real Estate" : (isCar ? "Vehicles" : "Fixed Assets"),
        currentValue: netEq,
        cashValue: 0,
        investedValue: netEq,
        dayGain: 0,
        asOf,
        fixedAssetId: a.id,
        fixedAssetKind: a.kind,
        source: "fixed_asset",
      };
      const hist = Array.isArray(a.history) && a.history.length ? a.history : [{ date: asOf, value: est }];
      for (const pt of hist) {
        if (!pt || !pt.date) continue;
        kept.push({
          date: String(pt.date).slice(0, 10),
          accountId: a.id,
          balance: +(Number(pt.value || 0) - loan).toFixed(2),
          cash: 0,
          source: "fixed_asset",
        });
      }
    }
    kept.sort((a, b) => String(a.date || "").localeCompare(String(b.date || "")) || String(a.accountId || "").localeCompare(String(b.accountId || "")));
    vault.balanceHistory = kept;
  }
