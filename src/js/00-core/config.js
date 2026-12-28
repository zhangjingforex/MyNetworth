  // --- Schema, Palette & Classification Config ---
  const SCHEMA = (() => {
    const node = document.getElementById("nw-schema");
    try {
      return node ? JSON.parse(node.textContent || "{}") : {};
    } catch (_) {
      return {};
    }
  })();

  const MONEY_MARKET_SET = new Set(SCHEMA.moneyMarketSymbols || ["SPAXX", "FDRXX", "FCASH", "FZFXX", "FDLXX", "SPRXX", "CORE", "CASH"]);
  const BOND_SET = new Set(SCHEMA.bondSymbols || ["BND", "AGG", "FXNAX", "TLT", "SGOV", "BIL"]);
  const INTL_SET = new Set(SCHEMA.intlSymbols || ["VXUS", "FSPSX", "FTIHX", "VEA", "VWO", "IEFA"]);
  const CRYPTO_SET = new Set(SCHEMA.cryptoSymbols || ["FBTC", "IBIT", "BITB", "FETH", "ETHA", "BTC", "ETH", "MSTR", "COIN"]);
  const BROAD_ETF_SET = new Set(SCHEMA.broadEtfSymbols || ["VOO", "SPY", "IVV", "FXAIX", "VTI", "FSKAX", "QQQ", "QQQM", "SCHD", "IWM"]);
  const REAL_ASSET_SET = new Set(SCHEMA.commodityReitSymbols || ["GLD", "IAU", "SLV", "VNQ", "O"]);
  const OPTION_SYM_RE = /^(?:-[A-Z]{1,6}\d{6}[CP]\d+(?:\.\d+)?|[A-Z]{1,6}\d{6}[CP]\d{5,8})$/;

  // Curated institutional financial palette (sky/teal/emerald/amber/coral/slate — zero purple)
  const SERIES_PALETTE = [
    "#0284c7", // Sky 600
    "#089981", // Teal Emerald
    "#0e7490", // Cyan 700
    "#d97706", // Amber 600
    "#2563eb", // Royal Blue 600
    "#ea580c", // Burnt Orange 600
    "#475569", // Slate 600
    "#14b8a6", // Teal 500
    "#0369a1", // Sky 700
    "#65a30d", // Olive Green 600
  ];

  const TAX_BUCKET_META = {
    taxable:      { label: "Taxable Brokerage", short: "Taxable",      color: "#0284c7" },
    tax_deferred: { label: "Tax-Deferred (401k/IRA)", short: "Tax-Deferred", color: "#0e7490" },
    tax_free:     { label: "Tax-Free (Roth/529)", short: "Tax-Free",   color: "#089981" },
    hsa:          { label: "HSA",               short: "HSA",          color: "#d97706" },
    cash:         { label: "Cash & Banking",    short: "Cash",         color: "#475569" },
    real_estate:  { label: "Real Estate & Property", short: "Real Estate", color: "#ea580c" },
    fixed_asset:  { label: "Vehicles & Fixed Assets", short: "Fixed Assets", color: "#ca8a04" },
    liability:    { label: "Credit & Loans",    short: "Liabilities",  color: "#d92d20" },
    other:        { label: "Other Accounts",    short: "Other",        color: "#64748b" },
  };

  const INSTITUTION_META = {
    "Fidelity":            { short: "Fidelity", color: "#089981" },
    "Charles Schwab":      { short: "Schwab",   color: "#0284c7" },
    "Citi":                { short: "Citi",     color: "#2563eb" },
    "Bank of America":     { short: "BofA",     color: "#dc2626" },
    "Vanguard":            { short: "Vanguard", color: "#b91c1c" },
    "Chase":               { short: "Chase",    color: "#0369a1" },
    "Discover":            { short: "Discover", color: "#d97706" },
    "American Express":    { short: "Amex",     color: "#0e7490" },
    "Wells Fargo":         { short: "Wells",    color: "#ea580c" },
    "Capital One":         { short: "CapOne",   color: "#0284c7" },
    "Interactive Brokers": { short: "IBKR",     color: "#475569" },
    "Empower":             { short: "Empower",  color: "#64748b" },
    "Real Estate":         { short: "Real Estate", color: "#ea580c" },
    "Vehicles":            { short: "Vehicles", color: "#ca8a04" },
    "Fixed Assets":        { short: "Assets",   color: "#0f766e" },
  };

  function normalizeInstitutionName(rawName, fallback = "Other") {
    const s = String(rawName || "").trim();
    if (!s) return fallback;
    const low = s.toLowerCase();
    if (low.includes("fidelity")) return "Fidelity";
    if (low.includes("schwab")) return "Charles Schwab";
    if (low.includes("bank of america") || low === "boa" || low === "bofa") return "Bank of America";
    if (low.includes("citi")) return "Citi";
    if (low.includes("vanguard")) return "Vanguard";
    if (low.includes("chase") || low.includes("jpmorgan")) return "Chase";
    if (low.includes("american express") || low === "amex") return "American Express";
    if (low.includes("discover")) return "Discover";
    if (low.includes("wells fargo")) return "Wells Fargo";
    if (low.includes("capital one")) return "Capital One";
    if (low.includes("interactive brokers") || low === "ibkr") return "Interactive Brokers";
    if (low.includes("etrade") || low.includes("e*trade")) return "E*TRADE";
    return s;
  }

  function institutionColor(instName) {
    const norm = normalizeInstitutionName(instName, "Other");
    if (INSTITUTION_META[norm]) return INSTITUTION_META[norm].color;
    let h = 0;
    for (let i = 0; i < norm.length; i++) h = ((h * 31) + norm.charCodeAt(i)) >>> 0;
    return SERIES_PALETTE[h % SERIES_PALETTE.length];
  }

  function institutionShort(instName) {
    const norm = normalizeInstitutionName(instName, "Other");
    return (INSTITUTION_META[norm] && INSTITUTION_META[norm].short) || norm;
  }

  const SPENDING_CATEGORY_COLORS = {
    "Dining & Restaurants": "#ea580c",
    "Groceries":            "#089981",
    "Travel & Transit":     "#0284c7",
    "Shopping & Retail":    "#2563eb",
    "Housing & HOA":        "#0f766e",
    "Bills & Utilities":    "#0369a1",
    "Gas & Auto":           "#d97706",
    "Healthcare & Medical": "#dc2626",
    "Education & Family":   "#0e7490",
    "Entertainment & Media":"#ca8a04",
    "Fees & Taxes":         "#b91c1c",
    "Other Spending":       "#64748b",
  };

  const SPENDING_CATEGORIES = Object.keys(SPENDING_CATEGORY_COLORS);

  const INCOME_CATEGORIES = [
    "Salary & Payroll",
    "Rewards & Cashback",
    "Interest & Yield",
    "Dividends & Yield",
    "Deposits & Other Income",
  ];

  const TRANSFER_CATEGORY = "Transfers & Card Payments";

  function spendingCategoryColor(cat) {
    if (!cat) return "#64748b";
    if (SPENDING_CATEGORY_COLORS[cat]) return SPENDING_CATEGORY_COLORS[cat];
    if (INCOME_CATEGORIES.includes(cat)) return "#089981";
    if (cat === TRANSFER_CATEGORY) return "#64748b";
    let h = 0;
    for (let i = 0; i < cat.length; i++) h = ((h * 31) + cat.charCodeAt(i)) >>> 0;
    return SERIES_PALETTE[h % SERIES_PALETTE.length];
  }

  const ASSET_CLASS_COLORS = {
    "US Index & ETFs":      "#0284c7",
    "US Equities":          "#089981",
    "International Equity": "#0e7490",
    "Fixed Income":         "#475569",
    "Cash & Core":          "#64748b",
    "Crypto & Digital":     "#d97706",
    "Real Assets":          "#ea580c",
    "Real Estate":          "#ea580c",
    "Vehicles & Property":  "#ca8a04",
    "Options":              "#dc2626",
  };

  const HOLDING_ASSET_CLASSES = [
    "Cash & Core",
    "US Index & ETFs",
    "US Equities",
    "International Equity",
    "Fixed Income",
    "Crypto & Digital",
    "Real Assets",
    "Options",
  ];

  const CANVAS_COLORS = {
    bg: "#ffffff",
    grid: "#eef2f6",
    axis: "#cbd5e1",
    text: "#0f172a",
    muted: "#64748b",
    accent: "#0284c7",
    accentFillTop: "rgba(2, 132, 199, 0.20)",
    accentFillBot: "rgba(2, 132, 199, 0.01)",
    up: "#089981",
    upFill: "rgba(8, 153, 129, 0.22)",
    down: "#d92d20",
    downFill: "rgba(217, 45, 32, 0.20)",
    warn: "#d97706",
    crosshair: "#64748b",
    pillBg: "#0f172a",
    pillText: "#ffffff",
  };

  function classifyAccountType(accountName, accountNumber = "") {
    const rawNum = String(accountNumber || "").trim();
    const numHint = (rawNum && rawNum.length <= 16 && !/^[0-9A-Fa-f]{12,}$/.test(rawNum)) ? rawNum : "";
    const t = `${accountName || ""} ${numHint}`.toUpperCase();
    const tr = t.trim();

    // 1. Explicit liabilities (mortgages, loans, explicit credit card products — NOT bare bank names like Citi)
    if (
      /(MORTGAGE|HELOC|AUTO LOAN|CAR LOAN|STUDENT LOAN|\bLOANS?\b|CREDIT CARD|SAPPHIRE|FREEDOM|VENTURE|DOUBLE CASH|STRATA|THANKYOU|DISCOVER IT|CASH REWARDS|\bVISA\b|MASTERCARD|LIABILIT|DEBT)/.test(t)
      || tr === "CREDIT"
      || tr === "LOANS"
      || (/\bCARD\b/.test(t) && !t.includes("DEBIT CARD"))
    ) {
      if (t.includes("MORTGAGE") || t.includes("HELOC")) return { type: "Mortgage", taxBucket: "liability" };
      if (/\bLOANS?\b/.test(t)) return { type: "Loan", taxBucket: "liability" };
      return { type: "Credit Card", taxBucket: "liability" };
    }
    // 2. Real estate
    if (/(REAL ESTATE|PRIMARY HOME|HOME VALUE|PROPERTY|ZILLOW|HOUSE)/.test(t)) return { type: "Real Estate", taxBucket: "real_estate" };
    // 3. Tax-advantaged retirement, health & education
    if (t.includes("ROTH") && (t.includes("401") || t.includes("403"))) return { type: "Roth 401(k)", taxBucket: "tax_free" };
    if (t.includes("ROTH")) return { type: "Roth IRA", taxBucket: "tax_free" };
    if (/\bHSA\b/.test(t) || t.includes("HEALTH SAVINGS")) return { type: "HSA", taxBucket: "hsa" };
    if (
      /\b401\s*\(?K\)?\b|\b403\s*\(?B\)?\b|\b457\b|\bTSP\b/.test(t)
      || /(VFTC TR|SAVINGS PLAN|RETIREMENT PLAN|PENSION|PROFIT SHARING)/.test(t)
    ) return { type: "401(k)", taxBucket: "tax_deferred" };
    if (t.includes("ROLLOVER")) return { type: "Rollover IRA", taxBucket: "tax_deferred" };
    if (/\bSEP\b/.test(t) && /\bIRA\b/.test(t)) return { type: "SEP IRA", taxBucket: "tax_deferred" };
    if (t.includes("SIMPLE") && /\bIRA\b/.test(t)) return { type: "SIMPLE IRA", taxBucket: "tax_deferred" };
    if (t.includes("TRADITIONAL") || /\bIRA\b/.test(t)) return { type: "Traditional IRA", taxBucket: "tax_deferred" };
    if (/\b529\b/.test(t) || t.includes("COLLEGE")) return { type: "529 Plan", taxBucket: "tax_free" };
    // 4. Cash & banking (BEFORE issuer credit-card fallback!)
    if (t.includes("CASH MANAGEMENT") || /\bCMA\b/.test(t)) return { type: "Cash Management", taxBucket: "cash" };
    if (t.includes("CERTIFICATE OF DEPOSIT") || /\bCD\b/.test(t)) return { type: "Certificate of Deposit", taxBucket: "cash" };
    if (/(CHECKING|SAVINGS|\bSAVING\b|HYSA|MONEY MARKET|DEPOSIT|BANKING)/.test(t) || tr === "CASH") return { type: "Cash & Banking", taxBucket: "cash" };
    // 5. Taxable brokerage, trading, crypto & trusts
    if (t.includes("CRYPTO") || t.includes("COINBASE")) return { type: "Crypto", taxBucket: "taxable" };
    if (t.includes("JOINT") || t.includes("JTWROS")) return { type: "Joint Brokerage", taxBucket: "taxable" };
    if (t.includes("TRUST")) return { type: "Trust Brokerage", taxBucket: "taxable" };
    if (/(INDIVIDUAL|\bTOD\b|BROKERAGE|MARGIN|INVESTMENT|STOCK PLAN|\bSTOCK\b|TRADING|\bRSU\b|\bESPP\b|EQUITY)/.test(t)) return { type: "Individual Brokerage", taxBucket: "taxable" };
    // 6. Issuer credit-card fallback
    if (/(AMEX|AMERICAN EXPRESS|DISCOVER|CAPITAL ONE|\bCITI\b)/.test(t)) return { type: "Credit Card", taxBucket: "liability" };
    return { type: "Account", taxBucket: "other" };
  }

  function classifyAssetClass(symbol, description = "", posType = "") {
    const sym = String(symbol || "").replace(/\*+$/, "").trim().toUpperCase();
    const desc = String(description || "").toUpperCase();
    const ptype = String(posType || "").toUpperCase();
    if (!sym || MONEY_MARKET_SET.has(sym) || desc.includes("PENDING ACTIVITY")) return "Cash & Core";
    if (desc.includes("MONEY MARKET") || desc.includes("CORE POSITION") || desc.includes("FDIC")) return "Cash & Core";
    if (OPTION_SYM_RE.test(sym) || desc.includes(" CALL ") || desc.includes(" PUT ")) return "Options";
    if (CRYPTO_SET.has(sym) || desc.includes("BITCOIN") || desc.includes("ETHEREUM") || desc.includes("CRYPTO")) return "Crypto & Digital";
    if (BOND_SET.has(sym) || /(BOND|TREASURY|T-BILL|FIXED INCOME|MUNICIPAL|MUNI|TIPS|\bCD\b)/.test(desc)) return "Fixed Income";
    if (REAL_ASSET_SET.has(sym) || /(GOLD|SILVER|COMMODITY|REIT|REAL ESTATE)/.test(desc)) return "Real Assets";
    if (INTL_SET.has(sym) || /(INTERNATIONAL|EMERGING|FOREIGN|EX-US|OVERSEAS|EUROPE|PACIFIC)/.test(desc)) return "International Equity";
    if (BROAD_ETF_SET.has(sym) || /(S&P 500|500 INDEX|TOTAL MARKET|TOTAL STOCK|NASDAQ|RUSSELL|INDEX FUND|ETF|TARGET|FREEDOM)/.test(desc)) return "US Index & ETFs";
    if (ptype.includes("MUTUAL") || (sym.length === 5 && sym.endsWith("X") && /^[A-Z]+$/.test(sym))) {
      if (/(BOND|INCOME|TREAS)/.test(desc)) return "Fixed Income";
      if (/(INTL|OVERSEAS|GLOBAL)/.test(desc)) return "International Equity";
      return "US Index & ETFs";
    }
    return "US Equities";
  }

  function assetClassColor(cls) {
    if (!cls) return "#475569";
    if (ASSET_CLASS_COLORS[cls]) return ASSET_CLASS_COLORS[cls];
    let h = 0;
    for (let i = 0; i < cls.length; i++) h = ((h * 31) + cls.charCodeAt(i)) >>> 0;
    return SERIES_PALETTE[h % SERIES_PALETTE.length];
  }

  function accountColor(index) {
    return SERIES_PALETTE[index % SERIES_PALETTE.length];
  }
