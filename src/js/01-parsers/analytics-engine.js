  // --- Core Financial Analytics Engine (Pre-Indexed + LRU Cached + Multi-Threaded Blob Web Worker) ---
  // In Realized P&L & Trading Performance ("By Tax Bucket"), Cash accounts (e.g. Fidelity CMA / CDs)
  // are taxed identically to Taxable Brokerage accounts, so combine "cash" into "taxable".
  function normalizeTradingTaxBucket(rawBucket) {
    const bk = rawBucket || "other";
    return bk === "cash" ? "taxable" : bk;
  }

  function filterAccountIds(vault, scope) {
    const allAccts = Object.values((vault && vault.accounts) || {});
    if (!scope || scope.kind === "all") return new Set(allAccts.map((a) => a.id));
    if (scope.kind === "institution") {
      const target = normalizeInstitutionName(scope.value, "Other");
      return new Set(allAccts.filter((a) => normalizeInstitutionName(a.institution, "Other") === target).map((a) => a.id));
    }
    if (scope.kind === "bucket") {
      return new Set(allAccts.filter((a) => a.taxBucket === scope.value).map((a) => a.id));
    }
    if (scope.kind === "trading_bucket") {
      return new Set(allAccts.filter((a) => normalizeTradingTaxBucket(a.taxBucket) === scope.value).map((a) => a.id));
    }
    if (scope.kind === "account") {
      return new Set(allAccts.filter((a) => a.id === scope.value).map((a) => a.id));
    }
    return new Set(allAccts.map((a) => a.id));
  }

  // Pure, DOM-free analytics kernel shared verbatim between the main thread and the inline Blob Web Worker.
  function createAnalyticsKernel(deps) {
    const {
      TAX_BUCKET_META,
      MONEY_MARKET_SET,
      normalizeInstitutionName,
      institutionColor,
      institutionShort,
      assetClassColor,
      accountColor,
      spendingCategoryColor,
      INCOME_CATEGORIES,
      TRANSFER_CATEGORY,
      isoToMs,
      pad2,
      todayIso,
    } = deps;

    const SPEND_XFER_RE = /(?:ONLINE\s+TRANSFER|TRANSFER\s+(?:TO|FROM)\s+|TRANSFERRED\s+(?:TO|FROM)\s+(?:VS\s+|TRANSFER\b)|INTERNAL\s+TRANSFER|INTEREST\s+XFR|INTEREST\s+CREDIT\s+TRANSFER|BANK\s+OF\s+AMERICA\s+P2P|AUTOPAY|PAYMENT\s*[-–]?\s*THANK\s+YOU|ONLINE\s+PAYMENT|MOBILE\s+PAYMENT|CARD\s+PAYMENT|CREDIT\s+CARD\s+PAY|DISCOVER\s+E-?P|CHASE\s+CREDIT|AMEX\s+EPAY|CITI\s+CARD.*PAY|BANK\s+OF\s+AMERICA.*CARD|JOURNAL\s+FR|MONEY\s+MARKET\s+TRANSFER|AUTOMATIC\s+PAYMENT|ONLINE\s+BANKING\s+PAYMENT\s+TO\s+CRD|ELECTRONIC\s+FUNDS\s+TRANSFER)/i;
    const UTILITY_BILL_AUTOPAY_RE = /(?:XFINITY|COMCAST|VERIZON|T-MOBILE|AT&T|ELECTRIC|WATER\b|SEWER|INTERNET|WIRELESS|UTILITY|INSURANCE|GEICO|STATE\s*FARM|ALLSTATE|PROGRESSIVE|PG&E|PSE\b|HOA\b|RENT\b|MORTGAGE|GYM\b|FITNESS|NETFLIX|SPOTIFY|HULU|DISNEY|YOUTUBE|SUBSCRIPTION|MEMBERSHIP)/i;
    const CARD_ISSUER_XFER_RE = /(?:CREDIT\s*CARD|CARD\s+PAY|CITI\s*CARD|CHASE\s*CREDIT|AMEX|DISCOVER|CAPITAL\s*ONE|BARCLAYS|BANK\s+OF\s+AMERICA.*CARD|TRANSFER|THANK\s+YOU)/i;
    const PAYROLL_RE = /(?:PAYROLL|DIRECT\s+DEP|DIR\s+DEP|SALARY|PAYCHECK|GUSTO|ADP\s+PAY|WORKDAY|PAY\s+ROLL|\bPAY\b)/i;

    function normTradingTaxBucket(rawBucket) {
      const bk = rawBucket || "other";
      return bk === "cash" ? "taxable" : bk;
    }

    function isBankAccount(acct) {
      if (!acct) return false;
      const bk = acct.taxBucket || "";
      if (bk === "liability" || bk === "real_estate" || bk === "fixed_asset") return false;
      const sk = String(acct.snapKind || "").toLowerCase();
      if (sk === "deposit") return true;
      if (bk === "cash") return true;
      const typ = String(acct.type || "").toLowerCase();
      return (
        typ.includes("checking")
        || typ.includes("saving")
        || typ.includes("hysa")
        || typ.includes("certificate of deposit")
        || /\bcd\b/.test(typ)
        || typ.includes("cash & banking")
        || typ.includes("cash management")
        || typ.includes("bank")
      );
    }

    function isBankOrCardAcct(acct) {
      if (!acct) return false;
      const bk = acct.taxBucket || "";
      const sk = String(acct.snapKind || "").toLowerCase();
      if (bk === "cash" || bk === "liability") return true;
      if (sk === "deposit" || sk === "line_of_credit" || sk === "credit") return true;
      const typ = String(acct.type || "").toLowerCase();
      return typ.includes("checking") || typ.includes("saving") || typ.includes("credit card") || typ.includes("cash");
    }

    function cleanMerchantName(tx) {
      let s = String(tx.action || tx.description || "").trim();
      s = s.replace(/^(?:CREDIT_TRANSACTION|WITHDRAWAL|DEPOSIT|CONTRIBUTION|DIVIDEND_AND_INTEREST|OTHER|ADJUSTMENTS?|TRANSFER)\s*:\s*/i, "");
      s = s.replace(/^ACH\s+Electronic\s+(?:Debit|Credit)\s*(?:-|and)?\s*/i, "");
      s = s.replace(/^Debit\s+Card\s+Purchase\s*(?:Adjustment\s+and\s*)?/i, "");
      s = s.replace(/\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b/g, "");
      s = s.replace(/\s+#?\d{4,}\b.*$/g, "");
      s = s.replace(/\s+(?:US\s+)?\d{3}-[A-Z0-9]+.*$/i, "");
      s = s.replace(/\s+(?:WA|CA|NY|TX|OR|FL|IL|NJ|MA|VA|CO|AZ|NV|UT|NC|GA|OH|PA|MI|MN|MD|CT|DC)\s*$/i, "");
      s = s.replace(/\s{2,}/g, " ").trim();
      if (!s) return "Unknown Merchant";
      if (s.length > 36) s = s.slice(0, 35).trim() + "…";
      return s;
    }

    function inferSpendingCategory(tx) {
      const emp = String(tx.empowerCategory || "").trim().toLowerCase();
      if (emp) {
        if (emp.includes("restaurant") || emp.includes("dining") || emp.includes("coffee") || emp.includes("fast food") || emp.includes("bar")) return "Dining & Restaurants";
        if (emp.includes("grocer")) return "Groceries";
        if (emp.includes("travel") || emp.includes("air") || emp.includes("hotel") || emp.includes("transit") || emp.includes("parking")) return "Travel & Transit";
        if (emp.includes("gas") || emp.includes("fuel") || emp.includes("auto")) return "Gas & Auto";
        if (emp.includes("mortgage") || emp.includes("rent") || emp.includes("home")) return "Housing & HOA";
        if (emp.includes("utilit") || emp.includes("cable") || emp.includes("internet") || emp.includes("phone") || emp.includes("insurance")) return "Bills & Utilities";
        if (emp.includes("health") || emp.includes("medical") || emp.includes("dental") || emp.includes("pharm")) return "Healthcare & Medical";
        if (emp.includes("educat") || emp.includes("child") || emp.includes("school")) return "Education & Family";
        if (emp.includes("entertain") || emp.includes("hobb") || emp.includes("recreation") || emp.includes("fitness")) return "Entertainment & Media";
        if (emp.includes("tax") || emp.includes("fee") || emp.includes("service charge")) return "Fees & Taxes";
        if (emp.includes("merchandise") || emp.includes("cloth") || emp.includes("shop") || emp.includes("online service") || emp.includes("electronics") || emp.includes("gift") || emp.includes("personal care")) return "Shopping & Retail";
      }
      const txt = `${tx.action || ""} ${tx.description || ""}`.toUpperCase();
      if (/(GROCER|SUPERMARKET|SAFEWAY|COSTCO(?!\.COM)|TRADER JOE|WHOLE FOODS|KROGER|QFC|FRED MEYER|H MART|99 RANCH|T&T|UWAJIMAYA|SPROUTS|ALDI|INSTACART|MARKET\b)/.test(txt)) return "Groceries";
      if (/(RESTAURANT|CAFE|COFFEE|STARBUCKS|MCDONALD|CHIPOTLE|DOORDASH|UBER\s*EATS|GRUBHUB|SUSHI|NOODLE|RICE|BAKERY|PIZZA|GRILL|BOBA|TEA\b|KITCHEN|DINER|BURGER|TACO|PHO\b|RAMEN|BISTRO|DUMPLING|BBQ|CHICKEN|HOTPOT|DIN TAI)/.test(txt)) return "Dining & Restaurants";
      if (/(AIRLINE|ALASKA AIR|DELTA AIR|UNITED AIR|AMERICAN AIR|SOUTHWEST|HOTEL|MARRIOTT|HILTON|HYATT|AIRBNB|EXPEDIA|CRUISE|UBER(?!\s*EATS)|LYFT|PARKING|TOLL|TRANSIT|AVIS|HERTZ|BOOKING\.COM|AMTRAK|FLIGHT)/.test(txt)) return "Travel & Transit";
      if (/(SHELL|CHEVRON|EXXON|MOBIL|ARCO|SUPERCHARGER|GAS\b|FUEL|CAR WASH|AUTOZONE|JIFFY LUBE|DMV|TIRE|GEICO|PROGRESSIVE|AAA\b)/.test(txt)) return "Gas & Auto";
      if (/(MORTGAGE|RENT\b|HOA\b|DUES|PROPERTY TAX|HOME DEPOT|LOWES|LOWE'S|PLUMB|ROOF|LAWN|LANDSCAP|APARTMENT)/.test(txt)) return "Housing & HOA";
      if (/(ELECTRIC|WATER\b|SEWER|COMCAST|XFINITY|VERIZON|T-MOBILE|AT&T|INTERNET|WIRELESS|UTILITY|PSE\b|PG&E|INSURANCE|STATE FARM|ALLSTATE)/.test(txt)) return "Bills & Utilities";
      if (/(PHARMACY|CVS|WALGREENS|RITE AID|MEDICAL|CLINIC|HOSPITAL|DENTAL|DENTIST|OPTOMET|VISION|DOCTOR|KAISER|LABCORP|HEALTHCARE)/.test(txt)) return "Healthcare & Medical";
      if (/(SCHOOL|TUITION|COLLEGE|UNIVERSIT|DAYCARE|CHILDCARE|PRESCHOOL|ACADEMY|KUMON|SWIM|PIANO|TUTOR|SCHOLASTIC)/.test(txt)) return "Education & Family";
      if (/(NETFLIX|SPOTIFY|DISNEY|HULU|YOUTUBE|HBO|CINEMA|THEATER|AMC\b|TICKETMASTER|STEAM|PLAYSTATION|NINTENDO|GYM\b|FITNESS|MUSEUM|ZOO\b)/.test(txt)) return "Entertainment & Media";
      if (tx.category === "fee" || tx.category === "tax" || /(MEMBERSHIP FEE|ANNUAL FEE|IRS\b|TAX\b|INTEREST CHARGE|FOREIGN TRANS)/.test(txt)) return "Fees & Taxes";
      if (/(AMAZON|AMZN|TARGET|WALMART|BEST BUY|APPLE\.COM|APPLE STORE|IKEA|NORDSTROM|MACY|UNIQLO|NIKE|ETSY|EBAY|SEPHORA|COSTCO\.COM|OLD NAVY|GAP\b|ZARA|REI\b|HOMEGOODS|TJMAXX|ROSS\b)/.test(txt)) return "Shopping & Retail";
      return "Other Spending";
    }

    function txOverrideKey(tx) {
      if (!tx) return "";
      const id = String(tx.id || "").trim();
      if (id) return id;
      const desc = String(tx.action || tx.description || "").trim().toLowerCase().replace(/\s+/g, " ").slice(0, 64);
      return `${tx.accountId || ""}|${tx.date || ""}|${Number(tx.amount || 0).toFixed(2)}|${desc}`;
    }

    function normalizeCategoryRulePattern(raw) {
      return String(raw || "").trim().toLowerCase().replace(/\s+/g, " ").slice(0, 120);
    }

    function escapeRegExp(s) {
      return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }

    function merchantSimilarityKey(tx) {
      if (!tx) return "";
      let s = String(tx.action || tx.description || "").trim();
      s = s.replace(/^(?:CREDIT_TRANSACTION|WITHDRAWAL|DEPOSIT|CONTRIBUTION|DIVIDEND_AND_INTEREST|OTHER|ADJUSTMENTS?|TRANSFER)\s*:\s*/i, "");
      s = s.replace(/^ACH\s+Electronic\s+(?:Debit|Credit)\s*(?:-|and)?\s*/i, "");
      s = s.replace(/^(?:RECURRING\s+)?(?:DEBIT|CREDIT)?\s*CARD\s+PURCHASE\s*(?:ADJUSTMENT\s+AND\s*)?(?:\d{2}[/-]\d{2}(?:[/-]\d{2,4})?\s+)?/i, "");
      s = s.replace(/^(?:CHECKCARD|PURCHASE|POS\s+DEBIT|POS\s+PURCHASE|DBT\s+CRD)\s+(?:\d{2,4}[/-]?\d{0,2}\s+)?/i, "");
      s = s.replace(/\s+(?:DES|ID|INDN|CO\s+ID|TRACE|REF|SEQ|CONF#?)\s*:.*$/i, "");
      // Strip random alphanumeric order/confirmation codes after '*' that contain digits (e.g. AMZN Mktp US*AB12CD34)
      s = s.replace(/\*[A-Z0-9-]*\d[A-Z0-9-]*\b/gi, "");
      s = s.replace(/\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b/g, "");
      s = s.replace(/\b\d{2}[/-]\d{2}(?:[/-]\d{2,4})?\b/g, "");
      // Strip store/branch/reference numbers while preserving leading numbers like "99 RANCH" or "7-ELEVEN"
      s = s.replace(/\s+(?:STORE|ST\.?|BRANCH|LOC\.?|LOCATION|UNIT|NO\.?)\s*#?\d+.*$/i, "");
      s = s.replace(/\s+#\d+.*$/g, "");
      s = s.replace(/\s+\d{3,}\b.*$/g, "");
      s = s.replace(/\s+(?:US\s+)?\d{3}-[A-Z0-9]+.*$/i, "");
      s = s.replace(/\s+(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)(?:\s+\d{5}(?:-\d{4})?)?\s*$/i, "");
      s = s.replace(/[*]+/g, " ");
      s = s.replace(/[\s\-_,.;:/]+$/g, "");
      s = s.replace(/\s{2,}/g, " ").trim().toLowerCase();
      if (!s) s = cleanMerchantName(tx).replace(/…$/, "").trim().toLowerCase();
      return s.slice(0, 96);
    }

    function compileCategoryRules(rules) {
      if (!Array.isArray(rules) || !rules.length) return [];
      const out = [];
      for (let i = 0; i < rules.length; i++) {
        const r = rules[i];
        if (!r || typeof r !== "object") continue;
        const pat = normalizeCategoryRulePattern(r.pattern);
        const cat = String(r.category || "").trim();
        if (pat.length < 2 || !cat) continue;
        const re = pat.length <= 3
          ? new RegExp(`(?:^|[^a-z0-9])${escapeRegExp(pat)}(?:$|[^a-z0-9])`)
          : null;
        out.push({ pattern: pat, category: cat, updatedAt: String(r.updatedAt || ""), re });
      }
      out.sort((a, b) => b.pattern.length - a.pattern.length || b.updatedAt.localeCompare(a.updatedAt));
      return out;
    }

    function makeSpendCategoryConfig(settings) {
      if (!settings || typeof settings !== "object") return null;
      const ovRaw = (settings.spendingCategoryOverrides && typeof settings.spendingCategoryOverrides === "object" && !Array.isArray(settings.spendingCategoryOverrides))
        ? settings.spendingCategoryOverrides
        : null;
      const hasOv = Boolean(ovRaw && Object.keys(ovRaw).length > 0);
      const compiledRules = Array.isArray(settings.spendingCategoryRules) && settings.spendingCategoryRules.length
        ? compileCategoryRules(settings.spendingCategoryRules)
        : [];
      if (!hasOv && !compiledRules.length) return null;
      return { overrides: hasOv ? ovRaw : null, compiledRules };
    }

    function txMatchesRulePattern(tx, pattern, compiledRe) {
      const pat = normalizeCategoryRulePattern(pattern);
      if (pat.length < 2 || !tx) return false;
      const simKey = merchantSimilarityKey(tx);
      const rawText = `${tx.action || ""} ${tx.description || ""}`.toLowerCase().replace(/[*]+/g, " ").replace(/\s+/g, " ").trim();
      if (pat.length <= 3) {
        const re = compiledRe || new RegExp(`(?:^|[^a-z0-9])${escapeRegExp(pat)}(?:$|[^a-z0-9])`);
        return re.test(simKey) || re.test(rawText);
      }
      return simKey === pat || simKey.includes(pat) || rawText.includes(pat);
    }

    function resolveTargetRoleForCategory(tx, baseRole, targetCategory) {
      if (targetCategory === TRANSFER_CATEGORY) return "transfer";
      if (INCOME_CATEGORIES.includes(targetCategory)) return "income";
      const amt = Number((tx && tx.amount) || 0);
      if (baseRole === "refund" || (amt > 0 && baseRole !== "spending")) return "refund";
      return "spending";
    }

    function classifyBaseSpendRole(tx, acct) {
      if (!tx || tx.isSweep) return { role: "ignore", category: "", merchant: "" };
      const amt = Number(tx.amount || 0);
      if (Math.abs(amt) < 0.005) return { role: "ignore", category: "", merchant: "" };
      const cat = tx.category || "other";
      if (cat === "trade_buy" || cat === "trade_sell" || cat === "trade_short" || cat === "trade_cover" || cat === "reinvestment" || cat === "corporate_action") {
        return { role: "ignore", category: "", merchant: "" };
      }

      const empLow = String(tx.empowerCategory || "").trim().toLowerCase();
      const txt = `${tx.action || ""} ${tx.description || ""}`;
      const isUtilityAutopay = amt < 0
        && !(cat === "transfer_in" || cat === "transfer_out")
        && UTILITY_BILL_AUTOPAY_RE.test(txt)
        && !CARD_ISSUER_XFER_RE.test(txt);
      if (
        cat === "transfer_in" || cat === "transfer_out"
        || empLow.includes("transfer") || empLow.includes("credit card payment")
        || empLow.includes("securities trade") || empLow === "savings"
        || (!isUtilityAutopay && SPEND_XFER_RE.test(txt))
      ) {
        return { role: "transfer", category: "Transfers & Card Payments", merchant: cleanMerchantName(tx) };
      }

      if (cat === "refund" || empLow.includes("refund") || empLow.includes("reimbursement")) {
        return { role: "refund", category: inferSpendingCategory(tx), merchant: cleanMerchantName(tx) };
      }
      if (cat === "interest" || empLow === "interest") {
        return { role: "income", category: "Interest & Yield", merchant: cleanMerchantName(tx) };
      }
      if (cat === "dividend" || cat === "cap_gain" || empLow.includes("dividend")) {
        return { role: "income", category: "Dividends & Yield", merchant: cleanMerchantName(tx) };
      }
      if (cat === "spending" || cat === "withdrawal" || cat === "fee" || cat === "tax") {
        return { role: "spending", category: inferSpendingCategory(tx), merchant: cleanMerchantName(tx) };
      }
      if (cat === "contribution" || amt > 0) {
        // Credit card positive non-payment rows are merchant refunds/credits!
        if (acct && acct.taxBucket === "liability") {
          return { role: "refund", category: inferSpendingCategory(tx), merchant: cleanMerchantName(tx) };
        }
        if (empLow.includes("paycheck") || empLow.includes("salary") || PAYROLL_RE.test(txt)) {
          return { role: "income", category: "Salary & Payroll", merchant: cleanMerchantName(tx) };
        }
        if (empLow.includes("reward") || /(CASH\s*BACK|REWARD)/i.test(txt)) {
          return { role: "income", category: "Rewards & Cashback", merchant: cleanMerchantName(tx) };
        }
        if (/INTEREST/i.test(txt)) {
          return { role: "income", category: "Interest & Yield", merchant: cleanMerchantName(tx) };
        }
        return { role: "income", category: "Deposits & Other Income", merchant: cleanMerchantName(tx) };
      }
      // Negative "other" on a bank or credit-card account is spending
      if (amt < 0 && isBankOrCardAcct(acct)) {
        return { role: "spending", category: inferSpendingCategory(tx), merchant: cleanMerchantName(tx) };
      }
      return { role: "ignore", category: "", merchant: "" };
    }

    function classifySpendRole(tx, acct, catCfg) {
      const base = classifyBaseSpendRole(tx, acct);
      if (base.role === "ignore") return base;
      const txKey = txOverrideKey(tx);
      const simKey = merchantSimilarityKey(tx);
      let chosenCat = "";
      let overrideSource = null;
      let matchedRulePattern = "";
      if (catCfg) {
        if (catCfg.overrides && Object.prototype.hasOwnProperty.call(catCfg.overrides, txKey)) {
          const ovCat = String(catCfg.overrides[txKey] || "").trim();
          if (ovCat) {
            chosenCat = ovCat;
            overrideSource = "tx";
          }
        }
        if (!chosenCat && catCfg.compiledRules && catCfg.compiledRules.length) {
          for (let i = 0; i < catCfg.compiledRules.length; i++) {
            const r = catCfg.compiledRules[i];
            if (txMatchesRulePattern(tx, r.pattern, r.re)) {
              chosenCat = r.category;
              overrideSource = "rule";
              matchedRulePattern = r.pattern;
              break;
            }
          }
        }
      }
      if (chosenCat) {
        return {
          role: resolveTargetRoleForCategory(tx, base.role, chosenCat),
          category: chosenCat,
          merchant: base.merchant,
          defaultCategory: base.category,
          defaultRole: base.role,
          overrideSource,
          matchedRulePattern,
          txKey,
          simKey,
        };
      }
      return {
        role: base.role,
        category: base.category,
        merchant: base.merchant,
        defaultCategory: base.category,
        defaultRole: base.role,
        overrideSource: null,
        matchedRulePattern: "",
        txKey,
        simKey,
      };
    }

    function computeSpendingIncome(txs, txIndices, accountById, scopedAccounts, catCfg) {
      const bankCardIds = new Set();
      const bankCardInstitutions = new Map(); // instName -> { name, short, color, acctCount, txCount, pendingSync }
      const bankAccountMap = new Map(); // aid -> { id, name, institution, shortInst, type, taxBucket, maskedNumber, currentValue, txCount, transferCount }
      for (let i = 0; i < scopedAccounts.length; i++) {
        const a = scopedAccounts[i];
        if (isBankOrCardAcct(a)) {
          bankCardIds.add(a.id);
          const inst = a.institution || "Other";
          let rec = bankCardInstitutions.get(inst);
          if (!rec) {
            rec = { name: inst, short: institutionShort(inst), color: institutionColor(inst), acctCount: 0, txCount: 0, pendingSync: false };
            bankCardInstitutions.set(inst, rec);
          }
          rec.acctCount++;
          if (a.txSyncPending) rec.pendingSync = true;
          bankAccountMap.set(a.id, {
            id: a.id,
            name: a.name || a.id,
            institution: inst,
            shortInst: institutionShort(inst),
            color: institutionColor(inst),
            type: a.type || "Account",
            taxBucket: a.taxBucket || "cash",
            maskedNumber: a.maskedNumber || "",
            currentValue: Number(a.currentValue || 0),
            txCount: 0,
            transferCount: 0,
          });
        }
      }

      const hasBankCardScope = bankCardIds.size > 0;
      const monthlyMap = new Map();
      const catMap = new Map(); // cat -> { amount, count }
      const incCatMap = new Map();
      const instMap = new Map(); // inst -> { institution, color, income, spending, refunds, count }
      const merchMap = new Map(); // merchant -> { merchant, category, amount, count }
      const spendRowIndices = [];
      const transferRowIndices = [];
      let totalIncome = 0;
      let grossSpending = 0;
      let totalRefunds = 0;

      const ensureMo = (ym) => {
        let m = monthlyMap.get(ym);
        if (!m) {
          m = { month: ym, income: 0, spending: 0, refunds: 0, netSpending: 0, netSavings: 0, byCategory: {}, byInstitution: {} };
          monthlyMap.set(ym, m);
        }
        return m;
      };

      for (let i = 0; i < txIndices.length; i++) {
        const ti = txIndices[i];
        const tx = txs[ti];
        if (!tx) continue;
        const acct = accountById[tx.accountId];
        // Focus on banking & credit-card accounts whenever any exist in current scope
        if (hasBankCardScope && !bankCardIds.has(tx.accountId)) continue;

        const cls = classifySpendRole(tx, acct, catCfg);
        if (cls.role === "ignore") continue;
        if (cls.role === "transfer") {
          transferRowIndices.push(ti);
          const baXfer = bankAccountMap.get(tx.accountId);
          if (baXfer) baXfer.transferCount++;
          continue;
        }

        const inst = (acct && acct.institution) || "Other";
        const bci = bankCardInstitutions.get(inst);
        if (bci) bci.txCount++;
        const ba = bankAccountMap.get(tx.accountId);
        if (ba) ba.txCount++;

        const ym = (tx.date || "").slice(0, 7);
        if (!ym) continue;
        const mo = ensureMo(ym);
        const absAmt = Math.abs(Number(tx.amount || 0));

        let instRec = instMap.get(inst);
        if (!instRec) {
          instRec = { institution: inst, short: institutionShort(inst), color: institutionColor(inst), income: 0, spending: 0, refunds: 0, netSpending: 0, netSavings: 0, count: 0 };
          instMap.set(inst, instRec);
        }
        instRec.count++;
        spendRowIndices.push(ti);

        if (cls.role === "income") {
          totalIncome += absAmt;
          mo.income += absAmt;
          instRec.income += absAmt;
          const cur = incCatMap.get(cls.category) || { category: cls.category, amount: 0, count: 0 };
          cur.amount += absAmt;
          cur.count++;
          incCatMap.set(cls.category, cur);
        } else if (cls.role === "spending") {
          grossSpending += absAmt;
          mo.spending += absAmt;
          mo.byCategory[cls.category] = (mo.byCategory[cls.category] || 0) + absAmt;
          mo.byInstitution[inst] = (mo.byInstitution[inst] || 0) + absAmt;
          instRec.spending += absAmt;
          const cur = catMap.get(cls.category) || { category: cls.category, amount: 0, count: 0 };
          cur.amount += absAmt;
          cur.count++;
          catMap.set(cls.category, cur);

          const mk = cls.merchant.toLowerCase();
          let mr = merchMap.get(mk);
          if (!mr) {
            mr = { merchant: cls.merchant, category: cls.category, catTotals: {}, amount: 0, count: 0 };
            merchMap.set(mk, mr);
          }
          mr.amount += absAmt;
          mr.count++;
          mr.catTotals[cls.category] = (mr.catTotals[cls.category] || 0) + absAmt;
          if (mr.catTotals[cls.category] >= (mr.catTotals[mr.category] || 0)) {
            mr.category = cls.category;
          }
        } else if (cls.role === "refund") {
          totalRefunds += absAmt;
          mo.refunds += absAmt;
          instRec.refunds += absAmt;
          const cur = catMap.get(cls.category);
          if (cur) cur.amount = Math.max(0, cur.amount - absAmt);
          if (mo.byCategory[cls.category]) {
            mo.byCategory[cls.category] = Math.max(0, mo.byCategory[cls.category] - absAmt);
          }
        }
      }

      const netSpending = Math.max(0, grossSpending - totalRefunds);
      const netSavings = totalIncome - netSpending;
      const savingsRate = totalIncome > 0 ? (netSavings / totalIncome) * 100 : null;

      const monthly = Array.from(monthlyMap.values())
        .sort((a, b) => a.month.localeCompare(b.month))
        .map((m) => {
          const ns = Math.max(0, m.spending - m.refunds);
          const sv = m.income - ns;
          const byCat = {};
          for (const [k, v] of Object.entries(m.byCategory)) byCat[k] = +v.toFixed(2);
          const byInst = {};
          for (const [k, v] of Object.entries(m.byInstitution)) byInst[k] = +v.toFixed(2);
          return {
            month: m.month,
            income: +m.income.toFixed(2),
            spending: +ns.toFixed(2),
            grossSpending: +m.spending.toFixed(2),
            refunds: +m.refunds.toFixed(2),
            netSavings: +sv.toFixed(2),
            savingsRate: m.income > 0 ? +((sv / m.income) * 100).toFixed(1) : null,
            byCategory: byCat,
            byInstitution: byInst,
          };
        });

      const catTot = Array.from(catMap.values()).reduce((s, c) => s + Math.max(0, c.amount), 0) || 1;
      const byCategory = Array.from(catMap.values())
        .filter((c) => c.amount > 0.01)
        .sort((a, b) => b.amount - a.amount)
        .map((c) => ({
          key: c.category,
          label: c.category,
          value: +c.amount.toFixed(2),
          count: c.count,
          pct: +((c.amount / catTot) * 100).toFixed(1),
          color: spendingCategoryColor(c.category),
        }));

      const incomeByCategory = Array.from(incCatMap.values())
        .sort((a, b) => b.amount - a.amount)
        .map((c) => ({ category: c.category, amount: +c.amount.toFixed(2), count: c.count }));

      const byInstitution = Array.from(instMap.values())
        .map((r) => {
          const ns = Math.max(0, r.spending - r.refunds);
          return {
            institution: r.institution,
            short: r.short,
            color: r.color,
            income: +r.income.toFixed(2),
            spending: +ns.toFixed(2),
            netSavings: +(r.income - ns).toFixed(2),
            count: r.count,
          };
        })
        .sort((a, b) => (b.spending + b.income) - (a.spending + a.income));

      const topMerchants = Array.from(merchMap.values())
        .filter((m) => m.amount > 0.01)
        .sort((a, b) => b.amount - a.amount)
        .slice(0, 12)
        .map((m) => ({
          merchant: m.merchant,
          category: m.category,
          color: spendingCategoryColor(m.category),
          amount: +m.amount.toFixed(2),
          count: m.count,
          avgAmount: +(m.amount / Math.max(1, m.count)).toFixed(2),
        }));

      const activeMonths = Math.max(1, monthly.length);
      return {
        summary: {
          totalIncome: +totalIncome.toFixed(2),
          totalSpending: +netSpending.toFixed(2),
          grossSpending: +grossSpending.toFixed(2),
          totalRefunds: +totalRefunds.toFixed(2),
          netSavings: +netSavings.toFixed(2),
          savingsRate: savingsRate !== null ? +savingsRate.toFixed(1) : null,
          avgMonthlySpend: +(netSpending / activeMonths).toFixed(2),
          avgMonthlyIncome: +(totalIncome / activeMonths).toFixed(2),
          txCount: spendRowIndices.length,
          excludedTransfersCount: transferRowIndices.length,
          activeMonths: monthly.length,
        },
        bankInstitutions: Array.from(bankCardInstitutions.values())
          .sort((a, b) => b.txCount - a.txCount || b.acctCount - a.acctCount),
        bankAccounts: Array.from(bankAccountMap.values())
          .sort((a, b) => b.txCount - a.txCount || a.name.localeCompare(b.name)),
        monthly,
        byCategory,
        incomeByCategory,
        byInstitution,
        topMerchants,
        spendRowIndices: Int32Array.from(spendRowIndices),
        transferRowIndices: Int32Array.from(transferRowIndices),
      };
    }

    function _medianNum(nums) {
      if (!nums || !nums.length) return 0;
      const sorted = nums.slice().sort((a, b) => a - b);
      const mid = sorted.length >> 1;
      return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
    }

    function _addDaysIsoUtc(iso, days) {
      const ms = isoToMs(iso);
      if (!Number.isFinite(ms)) return iso;
      const d = new Date(ms + Math.round(days) * 86400000);
      return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
    }

    function _addMonthsIsoUtc(iso, months, anchorDay) {
      const parts = String(iso || "").slice(0, 10).split("-").map(Number);
      if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) return iso;
      const totalMo = (parts[0] * 12 + (parts[1] - 1)) + months;
      const y = Math.floor(totalMo / 12);
      const m = ((totalMo % 12) + 12) % 12;
      const lastDay = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
      const targetDay = Math.min(Math.max(1, anchorDay || parts[2]), lastDay);
      return `${y}-${pad2(m + 1)}-${pad2(targetDay)}`;
    }

    function _diffDaysIsoUtc(isoA, isoB) {
      const a = isoToMs(isoA);
      const b = isoToMs(isoB);
      if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
      return Math.round((b - a) / 86400000);
    }

    function analyzeSpendingIntelligence(txs, accountById, allowedAccountIds, opts) {
      const options = opts || {};
      const catCfg = options.catCfg || null;
      const anomalyStatuses = (options.anomalyStatuses && typeof options.anomalyStatuses === "object")
        ? options.anomalyStatuses
        : {};
      const trustedMerchants = (options.trustedMerchants && typeof options.trustedMerchants === "object")
        ? options.trustedMerchants
        : {};
      const upcomingDays = Math.max(7, Math.min(180, Number(options.upcomingDays) || 30));
      const visibleStartDate = String(options.visibleStartDate || "");
      const hasAcctFilter = allowedAccountIds instanceof Set;
      const acctMap = accountById || {};

      // Collect ALL historical spending rows for the selected accounts (ignoring short timeframe cutoffs!)
      const allSpendRows = [];
      let latestSpendDate = "";
      for (let i = 0; i < (txs || []).length; i++) {
        const tx = txs[i];
        if (!tx || !tx.date) continue;
        if (hasAcctFilter && !allowedAccountIds.has(tx.accountId)) continue;
        const acct = acctMap[tx.accountId];
        const cls = classifySpendRole(tx, acct, catCfg);
        if (cls.role !== "spending") continue;
        const absAmt = Math.abs(Number(tx.amount || 0));
        if (absAmt < 0.01) continue;
        const dateIso = String(tx.date).slice(0, 10);
        if (dateIso > latestSpendDate) latestSpendDate = dateIso;
        const simKey = cls.simKey || merchantSimilarityKey(tx) || cls.merchant.toLowerCase();
        allSpendRows.push({
          tx,
          acct,
          cls,
          txKey: cls.txKey || txOverrideKey(tx),
          simKey,
          date: dateIso,
          absAmt,
          rawDesc: `${tx.action || ""} ${tx.description || ""}`.trim(),
        });
      }

      const sysToday = todayIso();
      // Anchor reference date to today when data is live/current (within 60d), else latest tx date for historical/demo vaults
      const refDate = (!latestSpendDate)
        ? sysToday
        : (Math.abs(_diffDaysIsoUtc(latestSpendDate, sysToday)) <= 60 ? sysToday : latestSpendDate);

      // Group spending rows by normalized merchant entity (simKey)
      const byEntity = new Map();
      const allAmounts = [];
      for (let i = 0; i < allSpendRows.length; i++) {
        const r = allSpendRows[i];
        allAmounts.push(r.absAmt);
        let g = byEntity.get(r.simKey);
        if (!g) {
          g = {
            simKey: r.simKey,
            rows: [],
            dateSet: new Set(),
            amounts: [],
            merchCounts: new Map(),
            catCounts: new Map(),
          };
          byEntity.set(r.simKey, g);
        }
        g.rows.push(r);
        g.dateSet.add(r.date);
        g.amounts.push(r.absAmt);
        g.merchCounts.set(r.cls.merchant, (g.merchCounts.get(r.cls.merchant) || 0) + 1);
        g.catCounts.set(r.cls.category, (g.catCounts.get(r.cls.category) || 0) + 1);
      }

      const overallMedianAmt = _medianNum(allAmounts);

      // 1. Recurring Charge & Upcoming Incoming Charge Detection
      const CADENCES = [
        { id: "weekly",     label: "Weekly",      minGap: 5,   maxGap: 9,   period: 7,        tol: 2,  months: 0,  days: 7,  monthlyFactor: 52 / 12 },
        { id: "biweekly",   label: "Bi-weekly",   minGap: 12,  maxGap: 17,  period: 14,       tol: 3,  months: 0,  days: 14, monthlyFactor: 26 / 12 },
        { id: "monthly",    label: "Monthly",     minGap: 25,  maxGap: 36,  period: 30.4375,  tol: 5,  months: 1,  days: 0,  monthlyFactor: 1 },
        { id: "bimonthly",  label: "Bi-monthly",  minGap: 54,  maxGap: 68,  period: 60.875,   tol: 7,  months: 2,  days: 0,  monthlyFactor: 0.5 },
        { id: "quarterly",  label: "Quarterly",   minGap: 82,  maxGap: 102, period: 91.3125,  tol: 10, months: 3,  days: 0,  monthlyFactor: 1 / 3 },
        { id: "semiannual", label: "Semi-annual", minGap: 168, maxGap: 198, period: 182.625,  tol: 14, months: 6,  days: 0,  monthlyFactor: 1 / 6 },
        { id: "annual",     label: "Annual",      minGap: 345, maxGap: 385, period: 365.25,   tol: 18, months: 12, days: 0,  monthlyFactor: 1 / 12 },
      ];
      const RECURRING_HINT_RE = /(RECURRING|SUBSCRIPTION|AUTOPAY|AUTO\s*PAY|MEMBERSHIP|UTILITY|ELECTRIC|WATER\b|INTERNET|WIRELESS|INSURANCE|MORTGAGE|RENT\b|HOA\b|NETFLIX|SPOTIFY|HULU|DISNEY|YOUTUBE|APPLE\.COM\/BILL|ICLOUD|OPENAI|CHATGPT|CLAUDE|GITHUB|DROPBOX|ADOBE|PRIME|GYM\b|FITNESS|COMCAST|XFINITY|VERIZON|T-MOBILE|AT&T|GEICO|STATE FARM|PROGRESSIVE|PG&E|PSE\b|DUES)/i;
      const BILL_CAT_SET = new Set(["Bills & Utilities", "Housing & HOA", "Fees & Taxes", "Education & Family", "Entertainment & Media"]);

      const recurringAll = [];
      const recurringBySimKey = {};

      for (const g of byEntity.values()) {
        g.rows.sort((a, b) => (a.date < b.date ? -1 : (a.date > b.date ? 1 : 0)));
        g.medianAmt = _medianNum(g.amounts);
        // Pick canonical merchant display name & category
        let bestMerch = g.rows[g.rows.length - 1].cls.merchant;
        let bestMCnt = 0;
        for (const [m, c] of g.merchCounts.entries()) {
          if (c > bestMCnt) { bestMCnt = c; bestMerch = m; }
        }
        let bestCat = g.rows[g.rows.length - 1].cls.category;
        let bestCCnt = 0;
        for (const [ct, c] of g.catCounts.entries()) {
          if (c > bestCCnt) { bestCCnt = c; bestCat = ct; }
        }
        g.merchant = bestMerch;
        g.category = bestCat;

        // Collapse same-day entries so accidental duplicates don't break cadence gaps
        const byDay = [];
        for (let i = 0; i < g.rows.length; i++) {
          const r = g.rows[i];
          if (byDay.length && byDay[byDay.length - 1].date === r.date) {
            if (r.absAmt > byDay[byDay.length - 1].absAmt) byDay[byDay.length - 1] = r;
          } else {
            byDay.push(r);
          }
        }
        if (byDay.length < 2) continue;

        const recent = byDay.slice(-12);
        const gaps = [];
        for (let i = 1; i < recent.length; i++) {
          const d = _diffDaysIsoUtc(recent[i - 1].date, recent[i].date);
          if (d > 0) gaps.push(d);
        }
        if (!gaps.length) continue;

        const medGap = _medianNum(gaps);
        let cad = null;
        for (let c = 0; c < CADENCES.length; c++) {
          if (medGap >= CADENCES[c].minGap && medGap <= CADENCES[c].maxGap) {
            cad = CADENCES[c];
            break;
          }
        }
        if (!cad) continue;

        let inTol = 0;
        for (let i = 0; i < gaps.length; i++) {
          if (Math.abs(gaps[i] - cad.period) <= cad.tol) inTol++;
        }
        const gapRegularity = inTol / gaps.length;

        const recAmts = recent.map((r) => r.absAmt);
        const recMedAmt = _medianNum(recAmts);
        const absDevs = recAmts.map((x) => Math.abs(x - recMedAmt));
        const amtDispersion = recMedAmt > 0 ? (_medianNum(absDevs) / recMedAmt) : 1;
        const maxDevRatio = recMedAmt > 0 ? (Math.max(...absDevs) / recMedAmt) : 1;
        const sampleText = `${bestMerch} ${recent[recent.length - 1].rawDesc}`;
        const hasHint = RECURRING_HINT_RE.test(sampleText);

        let isRecurring = false;
        if (recent.length >= 2 && gapRegularity >= 0.6 && amtDispersion <= 0.15) {
          if (recent.length === 2 && (cad.id === "weekly" || cad.id === "biweekly")) {
            isRecurring = (maxDevRatio <= 0.03) || hasHint;
          } else if (recent.length === 2) {
            isRecurring = (maxDevRatio <= 0.15) || hasHint;
          } else {
            isRecurring = true;
          }
        }
        if (!isRecurring && recent.length >= 3 && cad.months >= 1 && gapRegularity >= 0.68) {
          // Variable utility / recurring bill check (e.g., electric/water/gas/insurance with consistent billing day)
          const doms = recent.map((r) => Number(r.date.slice(8, 10)) || 15);
          const medDom = _medianNum(doms);
          const domDisp = _medianNum(doms.map((d) => {
            const rawDiff = Math.abs(d - medDom);
            return Math.min(rawDiff, 30 - rawDiff);
          }));
          if (hasHint || BILL_CAT_SET.has(bestCat) || (amtDispersion <= 0.30 && domDisp <= 4)) {
            isRecurring = true;
          }
        }
        if (!isRecurring) continue;

        const latestRow = recent[recent.length - 1];
        const prevRow = recent.length >= 2 ? recent[recent.length - 2] : null;
        const anchorDom = Math.round(_medianNum(recent.map((r) => Number(r.date.slice(8, 10)) || 15)));
        const stepOnce = (dIso) => (cad.months > 0 ? _addMonthsIsoUtc(dIso, cad.months, anchorDom) : _addDaysIsoUtc(dIso, cad.days));

        const daysSinceLast = _diffDaysIsoUtc(latestRow.date, refDate);
        const activeCutoff = Math.min(415, Math.max(45, Math.round(cad.period * 1.65 + 10)));
        const isActive = daysSinceLast <= activeCutoff;

        let nextDate = stepOnce(latestRow.date);
        // If still active and nextDate was > 5 days before refDate (e.g. slight missed/delayed cycle), advance to next cycle
        let guard = 0;
        while (isActive && _diffDaysIsoUtc(refDate, nextDate) < -5 && guard < 6) {
          nextDate = stepOnce(nextDate);
          guard++;
        }
        const daysUntil = _diffDaysIsoUtc(refDate, nextDate);

        // Count expected occurrences within upcomingDays (for weekly/biweekly accuracy)
        let windowOccurrences = 0;
        if (isActive && daysUntil >= -5 && daysUntil <= upcomingDays) {
          windowOccurrences = 1;
          let probe = stepOnce(nextDate);
          let pGuard = 0;
          while (_diffDaysIsoUtc(refDate, probe) <= upcomingDays && pGuard < 26) {
            windowOccurrences++;
            probe = stepOnce(probe);
            pGuard++;
          }
        }

        const expectedAmount = +latestRow.absAmt.toFixed(2);
        const monthlyEquiv = +(expectedAmount * cad.monthlyFactor).toFixed(2);
        let priceChangeAmt = 0;
        let priceChangePct = 0;
        if (prevRow && prevRow.absAmt > 0) {
          const diff = latestRow.absAmt - prevRow.absAmt;
          if (Math.abs(diff) >= 1 && Math.abs(diff) / prevRow.absAmt >= 0.05) {
            priceChangeAmt = +diff.toFixed(2);
            priceChangePct = +((diff / prevRow.absAmt) * 100).toFixed(1);
          }
        }

        const latestAcct = latestRow.acct;
        const item = {
          simKey: g.simKey,
          merchant: bestMerch,
          category: bestCat,
          color: spendingCategoryColor(bestCat),
          accountId: latestRow.tx.accountId || "",
          accountName: latestRow.tx.accountName || (latestAcct && latestAcct.name) || "",
          institution: (latestAcct && latestAcct.institution) || "Bank",
          cadenceId: cad.id,
          cadenceLabel: cad.label,
          medianGapDays: Math.round(medGap),
          occurrences: byDay.length,
          expectedAmount,
          medianAmount: +recMedAmt.toFixed(2),
          monthlyEquiv,
          annualEquiv: +(monthlyEquiv * 12).toFixed(2),
          lastDate: latestRow.date,
          nextDate,
          daysSinceLast,
          daysUntil,
          status: isActive ? "active" : "paused",
          isUpcoming: windowOccurrences > 0,
          windowOccurrences,
          windowTotal: +(expectedAmount * windowOccurrences).toFixed(2),
          priceChangeAmt,
          priceChangePct,
          isVariable: amtDispersion > 0.08,
        };
        recurringAll.push(item);
        recurringBySimKey[g.simKey] = item;
      }

      recurringAll.sort((a, b) => {
        if (a.status !== b.status) return a.status === "active" ? -1 : 1;
        return b.monthlyEquiv - a.monthlyEquiv || a.merchant.localeCompare(b.merchant);
      });
      const recurringActive = recurringAll.filter((r) => r.status === "active");
      const recurringPaused = recurringAll.filter((r) => r.status !== "active");
      const recurringUpcoming = recurringActive
        .filter((r) => r.isUpcoming)
        .sort((a, b) => a.daysUntil - b.daysUntil || b.expectedAmount - a.expectedAmount);

      const estMonthlyTotal = +recurringActive.reduce((s, r) => s + r.monthlyEquiv, 0).toFixed(2);
      const upcomingTotal = +recurringUpcoming.reduce((s, r) => s + r.windowTotal, 0).toFixed(2);

      // 2. Charge Anomaly Detection (Unknown Entity, Duplicate Charge, Recurring Bill Hike, Amount Spike)
      const SUSPICIOUS_ENTITY_RE = /(UNKNOWN|UNRECOGNIZED|SUSPICIOUS|FOREIGN|INTL\b|FX\s*FEE|\bTEST\b|CARD\s*CHECK|VERIF|CRYPT|WIRE|SQ\s*\*|SP\s+[A-Z0-9]|PAYPAL\s*\*|TST\*|BT\*|CKO\*|DNH\*|FS\s*\*|WEB\*|[A-Z]{2,4}\d{5,})/i;
      const LARGE_OUTLIER_EXEMPT_CATS = new Set(["Housing & HOA", "Education & Family", "Fees & Taxes"]);

      // Pre-detect duplicate charges (same accountId + simKey + exact absAmt >= $5 within 0..2 days)
      const dupKeys = new Map(); // txKey -> { firstDate, gapDays }
      const byAcctEntity = new Map();
      for (let i = 0; i < allSpendRows.length; i++) {
        const r = allSpendRows[i];
        if (r.absAmt < 5) continue;
        const k = `${r.tx.accountId || ""}|${r.simKey}|${r.absAmt.toFixed(2)}`;
        let arr = byAcctEntity.get(k);
        if (!arr) { arr = []; byAcctEntity.set(k, arr); }
        arr.push(r);
      }
      for (const arr of byAcctEntity.values()) {
        if (arr.length < 2) continue;
        arr.sort((a, b) => (a.date < b.date ? -1 : (a.date > b.date ? 1 : 0)));
        for (let i = 1; i < arr.length; i++) {
          const gap = _diffDaysIsoUtc(arr[i - 1].date, arr[i].date);
          if (gap >= 0 && gap <= 2) {
            dupKeys.set(arr[i].txKey, { firstDate: arr[i - 1].date, gapDays: gap });
          }
        }
      }

      const anomaliesAll = [];
      const anomalyByTxKey = {};

      for (let i = 0; i < allSpendRows.length; i++) {
        const r = allSpendRows[i];
        const userStatus = String(anomalyStatuses[r.txKey] || "").trim().toLowerCase();
        if (visibleStartDate && r.date < visibleStartDate && userStatus !== "confirmed_anomaly") continue;

        const g = byEntity.get(r.simKey);
        const rec = recurringBySimKey[r.simKey] || null;
        const isTrusted = Boolean(trustedMerchants[r.simKey]);
        const reasons = [];

        // Signal 1: Duplicate charge
        const dupInfo = dupKeys.get(r.txKey);
        if (dupInfo) {
          reasons.push({
            code: "duplicate_charge",
            label: "Duplicate Charge",
            severity: "high",
            detail: dupInfo.gapDays === 0
              ? `Exact same amount charged twice on ${dupInfo.firstDate}`
              : `Exact same amount charged again within ${dupInfo.gapDays}d (prior: ${dupInfo.firstDate})`,
          });
        }

        // Signal 2: Unknown / First-Time Entity
        if (!isTrusted && g && g.dateSet.size === 1 && g.rows.length <= 2) {
          const isUnrecognized = r.cls.category === "Other Spending";
          const hasSusp = SUSPICIOUS_ENTITY_RE.test(r.rawDesc);
          const isMicroTest = isUnrecognized && r.absAmt > 0 && r.absAmt <= 2.0;
          if ((isUnrecognized && r.absAmt >= 10) || isMicroTest || (hasSusp && r.absAmt >= 5) || r.absAmt >= 50) {
            const sev = (isUnrecognized && (r.absAmt >= 150 || hasSusp || isMicroTest)) || r.absAmt >= 500
              ? "high"
              : "medium";
            const detail = isMicroTest
              ? "Possible card-test micro-charge from an unknown entity"
              : (isUnrecognized
                  ? "Unrecognized first-time entity — never seen in prior history"
                  : "First-time merchant — never charged on your accounts before");
            reasons.push({
              code: "unknown_entity",
              label: "Unknown Entity",
              severity: sev,
              detail,
            });
          }
        }

        // Signal 3: Recurring bill price jump
        if (rec && rec.occurrences >= 3 && rec.medianAmount > 0) {
          const ratio = r.absAmt / rec.medianAmount;
          const delta = r.absAmt - rec.medianAmount;
          if (ratio >= 1.25 && delta >= 10) {
            const pctJump = Math.round((ratio - 1) * 100);
            reasons.push({
              code: "recurring_hike",
              label: "Recurring Bill Hike",
              severity: (ratio >= 1.5 || delta >= 100) ? "high" : "medium",
              detail: `+${pctJump}% above typical recurring charge ($${rec.medianAmount.toFixed(2)})`,
            });
          }
        }

        // Signal 4: Unusual amount spike (merchant spike or overall outlier)
        if (!reasons.some((x) => x.code === "recurring_hike") && g && g.rows.length >= 3 && g.medianAmt > 0) {
          const ratio = r.absAmt / g.medianAmt;
          const delta = r.absAmt - g.medianAmt;
          if (ratio >= 2.5 && delta >= 75) {
            reasons.push({
              code: "amount_spike",
              label: "Amount Spike",
              severity: (ratio >= 3.5 || delta >= 300) ? "high" : "medium",
              detail: `${ratio.toFixed(1)}× higher than your typical $${g.medianAmt.toFixed(2)} here (${g.rows.length} charges)`,
            });
          }
        } else if (
          !reasons.some((x) => x.code === "recurring_hike")
          && overallMedianAmt > 0
          && r.absAmt >= Math.max(500, overallMedianAmt * 4.5)
          && !LARGE_OUTLIER_EXEMPT_CATS.has(r.cls.category)
          && (!g || g.rows.length <= 2)
        ) {
          const ratio = r.absAmt / overallMedianAmt;
          reasons.push({
            code: "amount_spike",
            label: "Unusual Large Charge",
            severity: r.absAmt >= 1500 ? "high" : "medium",
            detail: `${ratio.toFixed(1)}× your typical spending transaction ($${overallMedianAmt.toFixed(2)})`,
          });
        }

        if (!reasons.length && !userStatus) continue;

        const primary = reasons[0] || {
          code: "manual_flag",
          label: "Flagged Anomaly",
          severity: "high",
          detail: "Confirmed as an anomaly for follow-up",
        };
        const highestSev = reasons.some((x) => x.severity === "high") ? "high" : primary.severity;
        const effStatus = userStatus || "unreviewed";
        const anomItem = {
          txKey: r.txKey,
          simKey: r.simKey,
          date: r.date,
          merchant: r.cls.merchant,
          rawDesc: r.rawDesc,
          category: r.cls.category,
          color: spendingCategoryColor(r.cls.category),
          accountId: r.tx.accountId || "",
          accountName: r.tx.accountName || (r.acct && r.acct.name) || "",
          institution: (r.acct && r.acct.institution) || "Bank",
          amount: Number(r.tx.amount || 0),
          absAmt: +r.absAmt.toFixed(2),
          severity: highestSev,
          primaryCode: primary.code,
          primaryLabel: primary.label,
          detail: primary.detail,
          reasons,
          hasUnknownEntity: reasons.some((x) => x.code === "unknown_entity"),
          status: effStatus,
        };
        anomaliesAll.push(anomItem);
        anomalyByTxKey[r.txKey] = anomItem;
      }

      const sevRank = (s) => (s === "high" ? 2 : 1);
      const sortAnom = (a, b) => (
        (sevRank(b.severity) - sevRank(a.severity))
        || (a.date < b.date ? 1 : (a.date > b.date ? -1 : 0))
        || (b.absAmt - a.absAmt)
      );
      const needsReview = anomaliesAll.filter((a) => a.status === "unreviewed").sort(sortAnom);
      const confirmed = anomaliesAll.filter((a) => a.status === "confirmed_anomaly").sort(sortAnom);
      const safe = anomaliesAll.filter((a) => a.status === "safe" || a.status === "resolved").sort(sortAnom);

      return {
        refDate,
        recurring: {
          all: recurringAll,
          active: recurringActive,
          upcoming: recurringUpcoming,
          paused: recurringPaused,
          estMonthlyTotal,
          estAnnualTotal: +(estMonthlyTotal * 12).toFixed(2),
          upcomingTotal,
          upcomingDays,
          activeCount: recurringActive.length,
          upcomingCount: recurringUpcoming.length,
          pausedCount: recurringPaused.length,
          bySimKey: recurringBySimKey,
        },
        anomalies: {
          all: anomaliesAll,
          needsReview,
          confirmed,
          safe,
          byTxKey: anomalyByTxKey,
          trustedMerchants: Object.keys(trustedMerchants).sort(),
        },
      };
    }

    function cutoffDateForTimeframe(lastDateIso, tf) {
      if (!lastDateIso || tf === "ALL") return "";
      const [y, m, d] = lastDateIso.slice(0, 10).split("-").map(Number);
      if (tf === "YTD") return `${y}-01-01`;
      const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1));
      if (tf === "1M") dt.setUTCMonth(dt.getUTCMonth() - 1);
      else if (tf === "3M") dt.setUTCMonth(dt.getUTCMonth() - 3);
      else if (tf === "6M") dt.setUTCMonth(dt.getUTCMonth() - 6);
      else if (tf === "1Y") dt.setUTCFullYear(dt.getUTCFullYear() - 1);
      else if (tf === "3Y") dt.setUTCFullYear(dt.getUTCFullYear() - 3);
      else if (tf === "5Y") dt.setUTCFullYear(dt.getUTCFullYear() - 5);
      else return "";
      return `${dt.getUTCFullYear()}-${pad2(dt.getUTCMonth() + 1)}-${pad2(dt.getUTCDate())}`;
    }

    function downsampleArray(arr, maxPts) {
      if (!arr || arr.length <= maxPts) return arr || [];
      const out = new Array(maxPts);
      const step = (arr.length - 1) / (maxPts - 1);
      for (let i = 0; i < maxPts; i++) out[i] = arr[Math.round(i * step)];
      return out;
    }

    // Build reusable vault-wide index ONCE per vault revision (avoids rescanning all 15k-30k rows per scope/tf).
    function buildVaultIndex(vault) {
      const rawAccts = Object.values((vault && vault.accounts) || {});
      const balHist = (vault && vault.balanceHistory) || [];
      const statements = (vault && vault.statements) || [];
      const positions = (vault && vault.positions) || [];
      const txs = (vault && vault.transactions) || [];

      // 1. Single scan over balanceHistory for latest balances + date-grouped balance events
      const latestBalByAcct = {};
      const dateMap = new Map(); // date -> Map<aid, bal>
      const sparkDateMap = new Map(); // date -> Map<aid, bal>
      const setMap2 = (outer, d, aid, val) => {
        let m = outer.get(d);
        if (!m) { m = new Map(); outer.set(d, m); }
        m.set(aid, val);
      };

      for (let i = 0; i < balHist.length; i++) {
        const pt = balHist[i];
        const aid = pt.accountId;
        const d = pt.date;
        const bal = pt.balance;
        if (!d || !aid || !Number.isFinite(bal)) continue;
        const prev = latestBalByAcct[aid];
        if (!prev || d >= prev.date) latestBalByAcct[aid] = pt;
        setMap2(dateMap, d, aid, bal);
        setMap2(sparkDateMap, d, aid, bal);
      }

      // Statement fallback balances (only fill gaps not already covered by balanceHistory)
      for (let i = 0; i < statements.length; i++) {
        const st = statements[i];
        const d = st.periodEnd;
        if (!d) continue;
        const saList = st.accounts || [];
        for (let j = 0; j < saList.length; j++) {
          const sa = saList[j];
          const bal = sa.endingValue;
          if (!sa.accountId || !Number.isFinite(bal)) continue;
          const dm = dateMap.get(d);
          if (!dm || !dm.has(sa.accountId)) setMap2(dateMap, d, sa.accountId, bal);
        }
      }

      // 2. Single scan over positions -> group by accountId & collect held (aid|sym) keys for open-lot lookup
      const posCountByAcct = {};
      const positionsByAcct = new Map();
      const heldKeys = new Set();
      const brokerPricesBySym = new Map();
      for (let i = 0; i < positions.length; i++) {
        const p = positions[i];
        const aid = p.accountId;
        posCountByAcct[aid] = (posCountByAcct[aid] || 0) + 1;
        let arr = positionsByAcct.get(aid);
        if (!arr) { arr = []; positionsByAcct.set(aid, arr); }
        arr.push(p);
        const symUp = String(p.symbol || "").trim().toUpperCase();
        if (aid && symUp) heldKeys.add(`${aid}|${symUp}`);
        if (symUp && !p.isCoreCash) {
          const bp = Number(p.brokerPrice || p.lastPrice || 0);
          if (bp > 0) {
            let bps = brokerPricesBySym.get(symUp);
            if (!bps) { bps = []; brokerPricesBySym.set(symUp, bps); }
            bps.push(bp);
          }
        }
      }
      const priceSnapshots = (vault && vault.priceSnapshots && typeof vault.priceSnapshots === "object")
        ? vault.priceSnapshots
        : {};
      const priceSnapshotDates = Object.keys(priceSnapshots).sort().reverse();

      // Helper: identify real intraday order timestamps vs date-only midnight UTC/ET placeholders
      const _hasRealClockTime = (ts) => {
        const s = String(ts || "").trim();
        if (s.length < 16 || !s.includes("T")) return false;
        const m = /T(\d{2}):(\d{2})(?::(\d{2}))?/.exec(s);
        if (!m) return false;
        const hh = Number(m[1]), mm = Number(m[2]), ss = Number(m[3] || 0);
        if (mm === 0 && ss === 0 && (hh === 0 || hh === 4 || hh === 5)) return false;
        return true;
      };
      const _normOrderTime = (rawTs) => {
        const s = String(rawTs || "").trim();
        if (!s) return "";
        return _hasRealClockTime(s) ? s : s.slice(0, 10);
      };

      const heldTradeEvents = new Map(); // "aid|SYM" -> Array<{date, cat, qty, px, id}>
      const heldEarliestDate = new Map(); // "aid|SYM" -> earliest non-sweep date

      // 3. Single scan over transactions -> counts, trade index, interest index, per-account monthly cash flow, contrib events
      const txCountByAcct = {};
      const tradeIdxList = [];
      const interestIdxList = [];
      const monthlyCfByAcct = new Map(); // aid -> Map<ym, cfObj>
      const contribByAcct = new Map(); // aid -> Array<{date, delta}>

      for (let i = 0; i < txs.length; i++) {
        const tx = txs[i];
        const aid = tx.accountId;
        txCountByAcct[aid] = (txCountByAcct[aid] || 0) + 1;

        const cat = tx.category;
        const symUp = tx.symbol ? String(tx.symbol).trim().toUpperCase() : "";
        const hKey = (aid && symUp) ? `${aid}|${symUp}` : "";
        if (hKey && heldKeys.has(hKey) && !tx.isSweep) {
          const td = tx.date || "";
          if (td) {
            const prevEarliest = heldEarliestDate.get(hKey);
            if (!prevEarliest || td < prevEarliest) heldEarliestDate.set(hKey, td);
          }
          if ((cat === "trade_buy" || cat === "trade_sell" || cat === "reinvestment") && Math.abs(tx.quantity || 0) > 1e-8) {
            let evs = heldTradeEvents.get(hKey);
            if (!evs) { evs = []; heldTradeEvents.set(hKey, evs); }
            const q = Math.abs(Number(tx.quantity || 0));
            let px = Number(tx.price || 0);
            if (px <= 0 && q > 0) px = Math.abs(Number(tx.amount || 0)) / q;
            evs.push({ date: td, cat, qty: q, px, id: tx.id || String(i) });
          }
        }
        // Pre-filter trade rows, DRIP reinvestments, 401k fund exchanges/realized gains & stock-split corporate actions for FIFO
        const actUp = String(tx.action || "").toUpperCase();
        const is401kRglOrExch = !tx.isSweep && (
          actUp.includes("REALIZEDGAINLOSS")
          || actUp.includes("EXCHANGEOUT")
        );
        if (
          is401kRglOrExch
          || (
            !tx.isSweep
            && (
              cat === "trade_buy" || cat === "trade_sell" || cat === "trade_short" || cat === "trade_cover"
              || cat === "reinvestment" || cat === "corporate_action"
            )
            && symUp
            && Math.abs(tx.quantity) > 1e-8
            && !MONEY_MARKET_SET.has(symUp)
            && !symUp.startsWith("FDIC")
          )
        ) {
          tradeIdxList.push(i);
        }

        // Pre-filter positive interest income transactions (used by Trading By Tax Bucket for bank accounts)
        const empLowIdx = tx.empowerCategory ? String(tx.empowerCategory).trim().toLowerCase() : "";
        if (
          !tx.isSweep
          && Number(tx.amount || 0) > 0
          && (cat === "interest" || (cat !== "transfer_in" && cat !== "transfer_out" && empLowIdx === "interest"))
        ) {
          interestIdxList.push(i);
        }

        // Pre-aggregate per-account monthly cash flow
        if (
          cat === "contribution" || cat === "withdrawal" || cat === "dividend"
          || cat === "interest" || cat === "cap_gain" || cat === "fee" || cat === "tax"
        ) {
          const ym = (tx.date || "").slice(0, 7);
          if (ym) {
            let am = monthlyCfByAcct.get(aid);
            if (!am) { am = new Map(); monthlyCfByAcct.set(aid, am); }
            let m = am.get(ym);
            if (!m) {
              m = { month: ym, contributions: 0, withdrawals: 0, dividends: 0, interest: 0, capGains: 0, feesTax: 0 };
              am.set(ym, m);
            }
            if (cat === "contribution") {
              const aAmt = Math.abs(tx.amount);
              m.contributions += aAmt;
              let ca = contribByAcct.get(aid);
              if (!ca) { ca = []; contribByAcct.set(aid, ca); }
              ca.push({ date: tx.date, delta: aAmt });
            } else if (cat === "withdrawal") {
              const aAmt = Math.abs(tx.amount);
              m.withdrawals += aAmt;
              let ca = contribByAcct.get(aid);
              if (!ca) { ca = []; contribByAcct.set(aid, ca); }
              ca.push({ date: tx.date, delta: -aAmt });
            } else if (cat === "dividend") m.dividends += Math.max(0, tx.amount);
            else if (cat === "interest") m.interest += Math.max(0, tx.amount);
            else if (cat === "cap_gain") m.capGains += Math.max(0, tx.amount);
            else if (cat === "fee" || cat === "tax") m.feesTax += Math.abs(tx.amount);
          }
        }
      }

      // 4. Normalize, enrich, sort & color all accounts
      const allAccounts = rawAccts.map((a) => {
        const copy = Object.assign({}, a, {
          institution: normalizeInstitutionName(a.institution, "Other"),
        });
        if ((copy.currentValue === undefined || copy.currentValue === null) && latestBalByAcct[copy.id]) {
          copy.currentValue = latestBalByAcct[copy.id].balance;
        }
        if (!copy.asOf && latestBalByAcct[copy.id]) {
          copy.asOf = latestBalByAcct[copy.id].date;
        }
        copy.txCount = txCountByAcct[copy.id] || 0;
        const hasBal = Boolean(
          copy.asOf
          || copy.snapTradeId
          || latestBalByAcct[copy.id]
          || posCountByAcct[copy.id]
          || (Number.isFinite(copy.currentValue) && Math.abs(copy.currentValue) > 0.005)
        );
        copy.activityOnly = !hasBal;
        return copy;
      }).sort((a, b) => (b.currentValue || 0) - (a.currentValue || 0));

      const accountById = {};
      const instSummaryMap = new Map();
      for (let i = 0; i < allAccounts.length; i++) {
        const a = allAccounts[i];
        a.color = accountColor(i);
        accountById[a.id] = a;

        if (a.asOf && Number.isFinite(a.currentValue)) {
          setMap2(dateMap, a.asOf, a.id, a.currentValue);
          setMap2(sparkDateMap, a.asOf, a.id, a.currentValue);
        }

        const inst = a.institution || "Other";
        let cur = instSummaryMap.get(inst);
        if (!cur) {
          cur = { name: inst, short: institutionShort(inst), color: institutionColor(inst), count: 0, valuedCount: 0, totalValue: 0 };
          instSummaryMap.set(inst, cur);
        }
        cur.count += 1;
        if (!a.activityOnly) cur.valuedCount += 1;
        cur.totalValue = +(cur.totalValue + (a.currentValue || 0)).toFixed(2);
      }
      const institutions = Array.from(instSummaryMap.values())
        .sort((a, b) => Math.abs(b.totalValue) - Math.abs(a.totalValue) || b.count - a.count);

      // 5. Finalize sorted balance events, derive balance-history dayGain & per-account sparklines
      const sortedDates = Array.from(dateMap.keys()).sort();
      for (let i = 0; i < allAccounts.length; i++) {
        const a = allAccounts[i];
        const isPosCsv = a.positionsSource === "positions_csv";
        if (a.activityOnly || (a.dayGainSource === "broker" && !isPosCsv)) continue;
        if (!isPosCsv && Math.abs(a.dayGain || 0) > 1e-6 && a.dayGainSource !== "balance_history") continue;
        const curDate = a.asOf;
        if (!curDate || !sortedDates.length) continue;
        const curMs = Date.parse(`${curDate}T00:00:00Z`);
        if (!Number.isFinite(curMs)) continue;
        for (let j = sortedDates.length - 1; j >= 0; j--) {
          const dPrev = sortedDates[j];
          if (dPrev >= curDate) continue;
          const mPrev = dateMap.get(dPrev);
          if (!mPrev || !mPrev.has(a.id)) continue;
          const gapDays = Math.round((curMs - Date.parse(`${dPrev}T00:00:00Z`)) / 86400000);
          if (gapDays >= 1 && gapDays <= 7) {
            a.dayGain = +((a.currentValue || 0) - mPrev.get(a.id)).toFixed(2);
            a.dayPrevDate = dPrev;
            a.dayGainSource = "balance_history";
          }
          break;
        }
      }
      const allBalEvents = new Array(sortedDates.length);
      for (let i = 0; i < sortedDates.length; i++) {
        const d = sortedDates[i];
        const m = dateMap.get(d);
        const flat = new Array(m.size * 2);
        let k = 0;
        for (const [aid, val] of m.entries()) {
          flat[k++] = aid;
          flat[k++] = val;
        }
        allBalEvents[i] = { date: d, flat };
      }

      const rawSpark = {};
      for (let i = 0; i < allAccounts.length; i++) rawSpark[allAccounts[i].id] = [];
      const sparkDates = Array.from(sparkDateMap.keys()).sort();
      for (let i = 0; i < sparkDates.length; i++) {
        const m = sparkDateMap.get(sparkDates[i]);
        for (const [aid, val] of m.entries()) {
          if (rawSpark[aid]) rawSpark[aid].push(val);
        }
      }
      const perAcctSpark = {};
      for (let i = 0; i < allAccounts.length; i++) {
        const aid = allAccounts[i].id;
        perAcctSpark[aid] = downsampleArray(rawSpark[aid], 96);
      }

      // 5b. Compute FIFO open/creation time & open price for currently held positions (txs + unsettled orders)
      const orders = (vault && vault.orders) || [];
      const ordByKey = new Map();
      const realClockByKeyDate = new Map(); // "aid|SYM|YYYY-MM-DD" -> earliest real intraday timestamp
      for (let i = 0; i < orders.length; i++) {
        const o = orders[i];
        if (!o) continue;
        const stUp = String(o.status || "").toUpperCase();
        if (stUp !== "EXECUTED" && stUp !== "FILLED" && stUp !== "PARTIALLY_FILLED") continue;
        const actUp = String(o.action || "").toUpperCase();
        if (actUp !== "BUY" && actUp !== "BUY_TO_OPEN" && actUp !== "SELL" && actUp !== "SELL_TO_CLOSE") continue;
        const symUp = String(o.symbol || "").trim().toUpperCase();
        const hKey = (o.accountId && symUp) ? `${o.accountId}|${symUp}` : "";
        if (!hKey || !heldKeys.has(hKey)) continue;
        const rawTs = o.timeUpdated || o.timePlaced || "";
        const od = String(rawTs).slice(0, 10);
        if (od.length < 10) continue;
        if ((actUp === "BUY" || actUp === "BUY_TO_OPEN") && _hasRealClockTime(rawTs)) {
          const dk = `${hKey}|${od}`;
          const prevTs = realClockByKeyDate.get(dk);
          if (!prevTs || rawTs < prevTs) realClockByKeyDate.set(dk, rawTs);
        }
        let olist = ordByKey.get(hKey);
        if (!olist) { olist = []; ordByKey.set(hKey, olist); }
        olist.push({
          date: od,
          time: _normOrderTime(rawTs),
          isBuy: actUp === "BUY" || actUp === "BUY_TO_OPEN",
          qty: Math.abs(Number(o.filledQuantity || o.totalQuantity || 0)),
          px: Number(o.executionPrice || 0),
          id: o.id || String(i),
        });
      }

      const openMetaByKey = new Map();
      for (const hKey of heldKeys) {
        const evs = (heldTradeEvents.get(hKey) || []).slice().sort((a, b) => {
          if (a.date !== b.date) return a.date < b.date ? -1 : 1;
          const aBuy = a.cat === "trade_sell" ? 1 : 0;
          const bBuy = b.cat === "trade_sell" ? 1 : 0;
          if (aBuy !== bBuy) return aBuy - bBuy;
          return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
        });
        const maxTxDate = evs.length ? evs[evs.length - 1].date : "";
        const lots = [];
        for (let i = 0; i < evs.length; i++) {
          const ev = evs[i];
          if (ev.cat === "trade_buy" || ev.cat === "reinvestment") {
            const exactTs = realClockByKeyDate.get(`${hKey}|${ev.date}`) || ev.date;
            lots.push({ date: ev.date, time: exactTs, qty: ev.qty, px: ev.px });
          } else if (ev.cat === "trade_sell") {
            let rem = ev.qty;
            while (rem > 1e-6 && lots.length) {
              const take = Math.min(lots[0].qty, rem);
              lots[0].qty -= take;
              rem -= take;
              if (lots[0].qty <= 1e-6) lots.shift();
            }
          }
        }
        // Append unsettled executed orders strictly newer than latest trade transaction for this position
        const olist = (ordByKey.get(hKey) || []).filter((o) => o.date > maxTxDate && o.qty > 1e-8)
          .sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : (a.isBuy === b.isBuy ? 0 : (a.isBuy ? -1 : 1))));
        for (let i = 0; i < olist.length; i++) {
          const o = olist[i];
          if (o.isBuy) {
            lots.push({ date: o.date, time: o.time, qty: o.qty, px: o.px });
          } else {
            let rem = o.qty;
            while (rem > 1e-6 && lots.length) {
              const take = Math.min(lots[0].qty, rem);
              lots[0].qty -= take;
              rem -= take;
              if (lots[0].qty <= 1e-6) lots.shift();
            }
          }
        }
        if (lots.length) {
          let totQ = 0;
          let totNotional = 0;
          for (let i = 0; i < lots.length; i++) {
            totQ += lots[i].qty;
            totNotional += lots[i].qty * lots[i].px;
          }
          openMetaByKey.set(hKey, {
            openTime: lots[0].time,
            openPrice: totQ > 1e-8 ? +(totNotional / totQ).toFixed(4) : 0,
            openLots: lots.map((l) => ({ date: l.date, time: l.time, qty: l.qty, px: l.px })),
          });
        } else if (heldEarliestDate.has(hKey)) {
          openMetaByKey.set(hKey, {
            openTime: heldEarliestDate.get(hKey),
            openPrice: 0,
            openLots: [],
          });
        }
      }

      return {
        allAccounts,
        accountById,
        institutions,
        perAcctSpark,
        positionsByAcct,
        brokerPricesBySym,
        priceSnapshots,
        priceSnapshotDates,
        openMetaByKey,
        allBalEvents,
        tradeIndices: Int32Array.from(tradeIdxList),
        interestIndices: Int32Array.from(interestIdxList),
        monthlyCfByAcct,
        contribByAcct,
      };
    }

    function isFixedIncomeCdTx(tx, symUp, px) {
      if (tx.parQuoted) return true;
      const txt = `${tx.action || ""} ${tx.description || ""}`;
      if (/\b(?:CD|FDIC\s+INS|DUE\s+\d{2}\/\d{2}\/\d{2,4}|TREASURY\s+(?:BILL|NOTE|BOND)|T-?BILL)\b/i.test(txt)) return true;
      return /^[A-Z0-9]{9}$/.test(symUp) && /\d/.test(symUp) && /[A-Z]/.test(symUp) && px >= 0.5 && px <= 1.5;
    }

    function computeFifoTradingFromIndices(txs, tradeIndices, scopedIds, cutoff, orders = null, totalNetWorth = 0, aggScopeIds = null, accountById = null, interestIndices = null, monthBalLookup = null, aggMonthBalLookup = null) {
      const queues = new Map();
      const roundTrips = [];
      let totalFees = 0;

      // Sort full-history trade events deterministically:
      // 1) Calendar date ascending (carry-in from before `cutoff` so YTD/1M/3M/1Y exits match earlier cost lots!)
      // 2) Same-day ordering: corporate_action (0) -> buys/covers/reinvestments (1) -> sells/shorts (2) -> broker realizedGainLoss (3)
      //    (Prevents same-day hash-ID ordering from dropping sells before buys & leaving corrupt zombie lots!)
      const scopedList = [];
      const exchOutByKey = new Map(); // "aid|date|SYM" -> { qty, amount }
      const aggIds = aggScopeIds || scopedIds;
      const aggExchOutByKey = new Map();
      const aggMap = new Map(); // "date|SYM|activityType" -> aggregated daily trade (ignores account types!)
      const maxTxDateByAS = new Map();
      let rawTradeFillCount = 0;
      const nwDenom = Math.max(Math.abs(Number(totalNetWorth || 0)), 1);

      const canonActType = (cat, actUp, isOrder = false) => {
        if (actUp.includes("REALIZEDGAINLOSS")) return "EXCHANGE_REALIZED";
        if (isOrder) {
          if (actUp.includes("COVER")) return "COVER";
          if (actUp.includes("SHORT")) return "SHORT";
          if (actUp.includes("BUY")) return "BUY";
          return "SELL";
        }
        if (cat === "trade_buy") return "BUY";
        if (cat === "trade_sell") return "SELL";
        if (cat === "trade_short") return "SHORT";
        if (cat === "trade_cover") return "COVER";
        if (cat === "reinvestment") return "REINVESTMENT";
        return actUp.includes("BUY") ? "BUY" : "SELL";
      };

      const addAggFill = (td, symUp, desc, atype, qty, notional, fees, mult) => {
        rawTradeFillCount++;
        const ak = `${td}|${symUp}|${atype}`;
        let rec = aggMap.get(ak);
        if (!rec) {
          rec = {
            date: td,
            symbol: symUp,
            description: desc || symUp,
            activityType: atype,
            side: (atype === "BUY" || atype === "COVER" || atype === "REINVESTMENT") ? "BUY" : "SELL",
            quantity: 0,
            notional: 0,
            fees: 0,
            mult: mult > 0 ? mult : 1,
            mergedCount: 0,
          };
          aggMap.set(ak, rec);
        }
        rec.quantity += qty;
        rec.notional += notional;
        rec.fees += fees;
        rec.mergedCount += 1;
        if ((!rec.description || rec.description === symUp) && desc) rec.description = desc;
      };

      for (let p = 0; p < tradeIndices.length; p++) {
        const ti = tradeIndices[p];
        const tx = txs[ti];
        if (!tx) continue;
        const actUp = String(tx.action || "").toUpperCase();
        const symUp = String(tx.symbol || "").trim().toUpperCase();
        if (aggIds.has(tx.accountId)) {
          if (actUp.includes("EXCHANGEOUT")) {
            const k = `${tx.accountId}|${tx.date}|${symUp}`;
            const prev = aggExchOutByKey.get(k) || { qty: 0, amount: 0 };
            prev.qty += Math.abs(Number(tx.quantity || 0));
            prev.amount += Math.abs(Number(tx.amount || 0));
            aggExchOutByKey.set(k, prev);
          } else {
            const asKey = `${tx.accountId}|${symUp}`;
            const td = String(tx.date || "").slice(0, 10);
            if (td > (maxTxDateByAS.get(asKey) || "")) maxTxDateByAS.set(asKey, td);
          }
        }
        if (!scopedIds.has(tx.accountId)) continue;
        if (actUp.includes("EXCHANGEOUT")) {
          const k = `${tx.accountId}|${tx.date}|${symUp}`;
          const prev = exchOutByKey.get(k) || { qty: 0, amount: 0 };
          prev.qty += Math.abs(Number(tx.quantity || 0));
          prev.amount += Math.abs(Number(tx.amount || 0));
          exchOutByKey.set(k, prev);
          continue;
        }
        scopedList.push(ti);
      }

      // Build full-history same-day cross-account aggregated trades & pooled FIFO performance (ignores account types!)
      const splitByDS = new Map(); // "date|SYM" -> ratio (applied ONCE per date+symbol across all accounts)
      const aggCaByAD = new Map();
      for (let p = 0; p < tradeIndices.length; p++) {
        const tx = txs[tradeIndices[p]];
        if (!tx || !aggIds.has(tx.accountId) || tx.category !== "corporate_action") continue;
        const k = `${tx.accountId}|${tx.date}`;
        let list = aggCaByAD.get(k);
        if (!list) { list = []; aggCaByAD.set(k, list); }
        list.push(tx);
      }
      for (const list of aggCaByAD.values()) {
        const pos = list.filter((t) => (t.quantity || 0) > 1e-6);
        const neg = list.filter((t) => (t.quantity || 0) < -1e-6);
        if (pos.length && neg.length) {
          for (const pt of pos) {
            const ps = String(pt.symbol || "").toUpperCase();
            const matchNeg = neg.find((nt) => String(nt.symbol || "").toUpperCase() !== ps);
            if (matchNeg) {
              const r = Math.abs(pt.quantity) / Math.abs(matchNeg.quantity);
              if (r > 0 && Number.isFinite(r) && !splitByDS.has(`${pt.date}|${ps}`)) {
                splitByDS.set(`${pt.date}|${ps}`, r);
              }
            }
          }
        }
      }

      const histAggMap = new Map(); // Full history up to latest date for carry-in pooled FIFO
      const addHistAgg = (td, symUp, desc, atype, qty, notional, fees, mult, pnl = 0, cost = 0, proceeds = 0) => {
        const ak = `${td}|${symUp}|${atype}`;
        let rec = histAggMap.get(ak);
        if (!rec) {
          rec = {
            date: td,
            symbol: symUp,
            description: desc || symUp,
            activityType: atype,
            side: (atype === "BUY" || atype === "COVER" || atype === "REINVESTMENT") ? "BUY" : "SELL",
            quantity: 0,
            notional: 0,
            fees: 0,
            mult: mult > 0 ? mult : 1,
            mergedCount: 0,
            pnl: 0,
            cost: 0,
            proceeds: 0,
          };
          histAggMap.set(ak, rec);
        }
        rec.quantity += qty;
        rec.notional += notional;
        rec.fees += fees;
        rec.mergedCount += 1;
        rec.pnl += pnl;
        rec.cost += cost;
        rec.proceeds += proceeds;
        if ((!rec.description || rec.description === symUp) && desc) rec.description = desc;
      };

      for (let p = 0; p < tradeIndices.length; p++) {
        const tx = txs[tradeIndices[p]];
        if (!tx || !aggIds.has(tx.accountId)) continue;
        const td = String(tx.date || "").slice(0, 10);
        const inWin = !cutoff || td >= cutoff;
        const actUp = String(tx.action || "").toUpperCase();
        if (actUp.includes("EXCHANGEOUT") || tx.category === "corporate_action") continue;
        const symUp = String(tx.symbol || "").trim().toUpperCase();
        if (actUp.includes("REALIZEDGAINLOSS")) {
          const pnl = Number(tx.amount || 0);
          if (Math.abs(pnl) > 0.005) {
            const exch = aggExchOutByKey.get(`${tx.accountId}|${td}|${symUp}`);
            const eqty = exch && exch.qty > 1e-6 ? exch.qty : 1;
            const proceeds = exch && exch.amount > 1e-6 ? exch.amount : 0;
            const cost = proceeds > 0 ? Math.max(0, proceeds - pnl) : 0;
            const notional = proceeds > 0 ? proceeds : Math.abs(pnl);
            addHistAgg(td, symUp || "401K", tx.description || tx.action || "Fund Exchange", "EXCHANGE_REALIZED", eqty, notional, 0, 1, pnl, cost, proceeds);
            if (inWin) addAggFill(td, symUp || "401K", tx.description || tx.action || "Fund Exchange", "EXCHANGE_REALIZED", eqty, notional, 0, 1);
          }
          continue;
        }
        if (!symUp || MONEY_MARKET_SET.has(symUp)) continue;
        const qty = Math.abs(Number(tx.quantity || 0));
        if (qty <= 1e-8) continue;
        const amtAbs = Math.abs(Number(tx.amount || 0));
        const mult = tx.isOption ? 100 : 1;
        let fees = Math.abs(Number(tx.commission || 0)) + Math.abs(Number(tx.fees || 0));
        let px = Number(tx.price || 0) > 0 ? Number(tx.price) : (amtAbs / (qty * mult));
        if (px > 0 && amtAbs > 1e-6) {
          const ratio = (qty * px * mult) / amtAbs;
          if (ratio >= 50 && ratio <= 150) {
            px = amtAbs / (qty * mult);
          } else if (isFixedIncomeCdTx(tx, symUp, px) && Math.abs(amtAbs - qty * px * mult) > Math.max(1.0, fees + 0.5)) {
            px = amtAbs / (qty * mult);
            fees = 0;
          }
        }
        if (!(px > 0)) continue;
        const atype = canonActType(tx.category, actUp, false);
        addHistAgg(td, symUp, tx.description || symUp, atype, qty, qty * px * mult, fees, mult);
        if (inWin) addAggFill(td, symUp, tx.description || symUp, atype, qty, qty * px * mult, fees, mult);
      }

      // Run pooled cross-account FIFO on full-history aggregated daily trades (matching py/trading_analysis.py!)
      const aggActRank = (at) => (at === "BUY" || at === "COVER" || at === "REINVESTMENT" ? 1 : (at === "SELL" || at === "SHORT" ? 2 : 3));
      const histAggByDate = new Map();
      for (const r of histAggMap.values()) {
        let dl = histAggByDate.get(r.date);
        if (!dl) { dl = []; histAggByDate.set(r.date, dl); }
        dl.push(r);
      }
      for (const dl of histAggByDate.values()) {
        dl.sort((a, b) => aggActRank(a.activityType) - aggActRank(b.activityType) || a.symbol.localeCompare(b.symbol));
      }
      const aggAllDatesSet = new Set(histAggByDate.keys());
      for (const dsKey of splitByDS.keys()) aggAllDatesSet.add(dsKey.slice(0, 10));
      const aggAllDates = Array.from(aggAllDatesSet).sort();

      const aggQueues = new Map(); // sym -> { longLots, shortLots }
      const aggRoundTrips = [];
      let aggTotalFees = 0;
      for (let di = 0; di < aggAllDates.length; di++) {
        const td = aggAllDates[di];
        const inWin = !cutoff || td >= cutoff;
        for (const [dsKey, ratio] of splitByDS.entries()) {
          if (dsKey.startsWith(`${td}|`)) {
            const sSym = dsKey.slice(11);
            const q = aggQueues.get(sSym);
            if (q) {
              for (const lot of q.longLots) { lot.qty *= ratio; lot.px /= ratio; lot.feePerUnit /= ratio; }
              for (const lot of q.shortLots) { lot.qty *= ratio; lot.px /= ratio; lot.feePerUnit /= ratio; }
            }
          }
        }
        const dayEvents = histAggByDate.get(td) || [];
        for (let ei = 0; ei < dayEvents.length; ei++) {
          const af = dayEvents[ei];
          const qty = af.quantity;
          const mult = af.mult;
          if (af.activityType === "EXCHANGE_REALIZED") {
            if (inWin && Math.abs(af.pnl) > 0.005) {
              const entryPx = af.cost > 0 && qty > 1e-6 ? af.cost / qty : 0;
              const exitPx = af.proceeds > 0 && qty > 1e-6 ? af.proceeds / qty : 0;
              aggRoundTrips.push({
                id: `agg_${td}_${af.symbol}_${aggRoundTrips.length}`,
                accountId: "ALL",
                accountName: "All Accounts",
                symbol: af.symbol,
                description: af.description,
                side: "LONG",
                openDate: td,
                closeDate: td,
                quantity: +qty.toFixed(6),
                entryPrice: +entryPx.toFixed(4),
                exitPrice: +exitPx.toFixed(4),
                notional: +(af.cost > 0 ? af.cost : af.notional).toFixed(2),
                pnl: +af.pnl.toFixed(2),
                pnlPct: af.cost > 1e-6 ? +((af.pnl / af.cost) * 100).toFixed(2) : 0,
                fees: 0,
                holdDays: 0,
              });
            }
            continue;
          }
          if (qty <= 1e-8) continue;
          const px = af.notional / (qty * mult);
          if (!(px > 0)) continue;
          if (inWin) aggTotalFees += af.fees;
          const feePerUnit = af.fees / qty;
          const isBuy = af.activityType === "BUY" || af.activityType === "COVER" || af.activityType === "REINVESTMENT";
          let q = aggQueues.get(af.symbol);
          if (!q) { q = { longLots: [], shortLots: [] }; aggQueues.set(af.symbol, q); }
          let rem = qty;
          let mQty = 0, mCost = 0, mPnl = 0, mFees = 0, mHoldW = 0;
          let earliestOpen = "";
          if (isBuy) {
            while (rem > 1e-7 && q.shortLots.length) {
              const lot = q.shortLots[0];
              const take = Math.min(rem, lot.qty);
              const pnl = (lot.px - px) * take * mult - (lot.feePerUnit + feePerUnit) * take;
              const cost = lot.px * take * mult;
              if (inWin) {
                const hd = Math.max(0, Math.round((isoToMs(td) - isoToMs(lot.date)) / 86400000));
                mQty += take; mCost += cost; mPnl += pnl; mFees += (lot.feePerUnit + feePerUnit) * take; mHoldW += hd * take;
                if (!earliestOpen || lot.date < earliestOpen) earliestOpen = lot.date;
              }
              lot.qty -= take; rem -= take;
              if (lot.qty <= 1e-7) q.shortLots.shift();
            }
            if (rem > 1e-7) q.longLots.push({ date: td, qty: rem, px, feePerUnit });
          } else {
            while (rem > 1e-7 && q.longLots.length) {
              const lot = q.longLots[0];
              const take = Math.min(rem, lot.qty);
              const pnl = (px - lot.px) * take * mult - (lot.feePerUnit + feePerUnit) * take;
              const cost = lot.px * take * mult;
              if (inWin) {
                const hd = Math.max(0, Math.round((isoToMs(td) - isoToMs(lot.date)) / 86400000));
                mQty += take; mCost += cost; mPnl += pnl; mFees += (lot.feePerUnit + feePerUnit) * take; mHoldW += hd * take;
                if (!earliestOpen || lot.date < earliestOpen) earliestOpen = lot.date;
              }
              lot.qty -= take; rem -= take;
              if (lot.qty <= 1e-7) q.longLots.shift();
            }
            if (rem > 1e-7 && af.activityType === "SHORT") q.shortLots.push({ date: td, qty: rem, px, feePerUnit });
          }
          if (mQty > 1e-7 && inWin) {
            aggRoundTrips.push({
              id: `agg_${td}_${af.symbol}_${aggRoundTrips.length}`,
              accountId: "ALL",
              accountName: "All Accounts",
              symbol: af.symbol,
              description: af.description,
              side: isBuy ? "SHORT" : "LONG",
              openDate: earliestOpen || td,
              closeDate: td,
              quantity: +mQty.toFixed(6),
              entryPrice: +(mCost / Math.max(mQty * mult, 1e-9)).toFixed(4),
              exitPrice: +px.toFixed(4),
              notional: +mCost.toFixed(2),
              pnl: +mPnl.toFixed(2),
              pnlPct: mCost > 1e-6 ? +((mPnl / mCost) * 100).toFixed(2) : 0,
              fees: +mFees.toFixed(2),
              holdDays: +(mHoldW / Math.max(mQty, 1e-9)).toFixed(1),
            });
          }
        }
      }

      const finalizeMonthlyPnl = (mMap, balLookup) => Array.from(mMap.values())
        .sort((a, b) => a.month.localeCompare(b.month))
        .map((m) => {
          const pnl = +m.pnl.toFixed(2);
          const costBasis = +m.costBasis.toFixed(2);
          const startBal = balLookup ? Number(balLookup(m.month) || 0) : 0;
          let basis = 0;
          let basisType = "none";
          let pnlPct = 0;
          if (startBal > 0) {
            basis = +startBal.toFixed(2);
            basisType = "balance";
            pnlPct = +((pnl / startBal) * 100).toFixed(2);
          } else if (costBasis > 0) {
            basis = costBasis;
            basisType = "cost";
            pnlPct = +((pnl / costBasis) * 100).toFixed(2);
          } else if (totalNetWorth > 0) {
            basis = +Number(totalNetWorth).toFixed(2);
            basisType = "portfolio";
            pnlPct = +((pnl / totalNetWorth) * 100).toFixed(2);
          }
          return {
            month: m.month,
            pnl,
            pnlPct,
            basis,
            basisType,
            costBasis,
            trades: m.trades,
            wins: m.wins,
            losses: m.losses,
          };
        });

      const summarizeRoundTrips = (rts, feesTotal, balLookup = null) => {
        const sorted = rts.slice().sort((a, b) => (a.closeDate < b.closeDate ? -1 : a.closeDate > b.closeDate ? 1 : a.id.localeCompare(b.id)));
        let cum = 0, wins = 0, losses = 0, grossWin = 0, grossLoss = 0;
        const eqCurve = new Array(sorted.length);
        const mMap = new Map();
        const sMap = new Map();
        for (let i = 0; i < sorted.length; i++) {
          const rt = sorted[i];
          cum = +(cum + rt.pnl).toFixed(2);
          eqCurve[i] = { date: rt.closeDate, cumPnl: cum, tradePnl: rt.pnl, symbol: rt.symbol };
          if (rt.pnl >= 0) { wins++; grossWin += rt.pnl; }
          else { losses++; grossLoss += Math.abs(rt.pnl); }
          const ym = rt.closeDate.slice(0, 7);
          let mo = mMap.get(ym);
          if (!mo) {
            mo = { month: ym, pnl: 0, costBasis: 0, trades: 0, wins: 0, losses: 0 };
            mMap.set(ym, mo);
          }
          mo.pnl = +(mo.pnl + rt.pnl).toFixed(2);
          mo.costBasis += Math.max(0, Number(rt.costBasis || rt.notional || 0));
          mo.trades += 1;
          if (rt.pnl >= 0) mo.wins += 1; else mo.losses += 1;
          let sp = sMap.get(rt.symbol);
          if (!sp) { sp = { symbol: rt.symbol, pnl: 0, trades: 0, wins: 0 }; sMap.set(rt.symbol, sp); }
          sp.pnl = +(sp.pnl + rt.pnl).toFixed(2);
          sp.trades += 1;
          if (rt.pnl >= 0) sp.wins += 1;
        }
        const tot = sorted.length;
        return {
          roundTrips: sorted.slice().reverse(),
          equityCurve: eqCurve,
          monthlyPnl: finalizeMonthlyPnl(mMap, balLookup),
          bySymbol: Array.from(sMap.values()).sort((a, b) => b.pnl - a.pnl),
          totalRealizedPnl: +cum.toFixed(2),
          totalTrades: tot,
          wins,
          losses,
          winRate: tot ? (wins / tot) * 100 : 0,
          profitFactor: grossLoss > 0 ? grossWin / grossLoss : (grossWin > 0 ? Infinity : 0),
          avgWin: wins ? grossWin / wins : 0,
          avgLoss: losses ? -grossLoss / losses : 0,
          totalFees: +feesTotal.toFixed(2),
        };
      };
      const aggregatedPerformance = summarizeRoundTrips(aggRoundTrips, aggTotalFees, aggMonthBalLookup || monthBalLookup);

      // Include unsettled executed broker orders newer than settled txs (exact parity with Python AI backend!)
      if (Array.isArray(orders) && orders.length) {
        for (let i = 0; i < orders.length; i++) {
          const o = orders[i];
          if (!o || !aggIds.has(o.accountId)) continue;
          const st = String(o.status || "").toUpperCase();
          if (st !== "EXECUTED" && st !== "FILLED" && st !== "PARTIALLY_FILLED") continue;
          const symUp = String(o.symbol || "").trim().toUpperCase();
          if (!symUp || MONEY_MARKET_SET.has(symUp) || symUp === "CASH" || symUp === "USD") continue;
          const od = String(o.timeUpdated || o.timePlaced || "").slice(0, 10);
          if (!od || (cutoff && od < cutoff)) continue;
          if (od <= (maxTxDateByAS.get(`${o.accountId}|${symUp}`) || "")) continue;
          const oq = Math.abs(Number(o.filledQuantity || o.totalQuantity || 0));
          const opx = Number(o.executionPrice || 0);
          if (oq <= 1e-8 || opx <= 0) continue;
          const actUp = String(o.action || "").toUpperCase();
          const atype = canonActType("order", actUp, true);
          addAggFill(od, symUp, o.description || symUp, atype, oq, oq * opx, 0, 1);
        }
      }

      const aggregatedTrades = Array.from(aggMap.values())
        .map((r) => {
          const qty = +r.quantity.toFixed(6);
          const notional = +r.notional.toFixed(2);
          const avgPrice = qty * r.mult > 1e-9 ? +(notional / (qty * r.mult)).toFixed(4) : 0;
          return {
            date: r.date,
            symbol: r.symbol,
            description: r.description,
            activityType: r.activityType,
            side: r.side,
            mergedCount: r.mergedCount,
            quantity: qty,
            avgPrice,
            notional,
            pctOfNetWorth: +((notional / nwDenom) * 100).toFixed(2),
            fees: +r.fees.toFixed(2),
          };
        })
        .sort((a, b) => (a.date !== b.date ? (a.date > b.date ? -1 : 1) : (a.symbol !== b.symbol ? a.symbol.localeCompare(b.symbol) : a.activityType.localeCompare(b.activityType))));
      const catRank = (tx) => {
        const actUp = String(tx.action || "").toUpperCase();
        if (actUp.includes("REALIZEDGAINLOSS")) return 3;
        const c = tx.category;
        if (c === "corporate_action") return 0;
        if (c === "trade_buy" || c === "trade_cover" || c === "reinvestment") return 1;
        return 2;
      };
      scopedList.sort((ia, ib) => {
        const a = txs[ia];
        const b = txs[ib];
        const da = a.date || "";
        const db = b.date || "";
        if (da !== db) return da < db ? -1 : 1;
        const ra = catRank(a);
        const rb = catRank(b);
        if (ra !== rb) return ra - rb;
        return ia - ib;
      });

      // Pre-pair same-day reverse/forward split corporate actions (e.g. +10,000 XXRP / -100,000 old CUSIP)
      const splitRatioByIdx = new Map();
      const caByAcctDate = new Map();
      for (let p = 0; p < scopedList.length; p++) {
        const ti = scopedList[p];
        const tx = txs[ti];
        if (tx.category !== "corporate_action") continue;
        const k = `${tx.accountId}|${tx.date}`;
        let list = caByAcctDate.get(k);
        if (!list) { list = []; caByAcctDate.set(k, list); }
        list.push(ti);
      }
      for (const list of caByAcctDate.values()) {
        const pos = list.filter((ti) => (txs[ti].quantity || 0) > 1e-6);
        const neg = list.filter((ti) => (txs[ti].quantity || 0) < -1e-6);
        if (pos.length && neg.length) {
          for (const pi of pos) {
            const pSym = String(txs[pi].symbol || "").toUpperCase();
            const matchNeg = neg.find((ni) => String(txs[ni].symbol || "").toUpperCase() !== pSym);
            if (matchNeg !== undefined) {
              const ratio = Math.abs(txs[pi].quantity) / Math.abs(txs[matchNeg].quantity);
              if (ratio > 0 && Number.isFinite(ratio)) splitRatioByIdx.set(pi, ratio);
            }
          }
        }
      }

      for (let idxPos = 0; idxPos < scopedList.length; idxPos++) {
        const ti = scopedList[idxPos];
        const tx = txs[ti];
        const td = tx.date || "";
        const inWindow = !cutoff || td >= cutoff;
        const symUp = String(tx.symbol || "").trim().toUpperCase();
        const actUp = String(tx.action || "").toUpperCase();

        // Broker-reported 401(k) fund exchange realized gain/loss (e.g. Fidelity NetBenefits REALIZEDGAINLOSS)
        if (actUp.includes("REALIZEDGAINLOSS")) {
          const pnl = Number(tx.amount || 0);
          if (inWindow && Math.abs(pnl) > 0.005) {
            const exch = exchOutByKey.get(`${tx.accountId}|${td}|${symUp}`);
            const eqty = exch && exch.qty > 1e-6 ? exch.qty : 1;
            const proceeds = exch && exch.amount > 1e-6 ? exch.amount : 0;
            const cost = proceeds > 0 ? Math.max(0, proceeds - pnl) : 0;
            const entryPx = cost > 0 ? cost / eqty : 0;
            const exitPx = proceeds > 0 ? proceeds / eqty : 0;
            const rtAcct = accountById && accountById[tx.accountId];
            roundTrips.push({
              id: `${tx.id}_${roundTrips.length}`,
              accountId: tx.accountId,
              accountName: tx.accountName,
              taxBucket: (rtAcct && rtAcct.taxBucket) || "other",
              symbol: symUp || "401K",
              description: tx.description || tx.action || symUp || "Fund Exchange",
              side: "LONG",
              openDate: td,
              closeDate: td,
              quantity: +eqty.toFixed(6),
              entryPrice: +entryPx.toFixed(4),
              exitPrice: +exitPx.toFixed(4),
              costBasis: +cost.toFixed(2),
              pnl: +pnl.toFixed(2),
              pnlPct: cost > 1e-6 ? +((pnl / cost) * 100).toFixed(2) : 0,
              fees: 0,
              holdDays: 0,
            });
          }
          continue;
        }

        if (tx.category === "corporate_action") {
          const ratio = splitRatioByIdx.get(ti);
          if (ratio && ratio > 0) {
            const q = queues.get(`${tx.accountId}|${symUp}`);
            if (q) {
              for (const lot of q.longLots) {
                lot.qty *= ratio;
                lot.px /= ratio;
                lot.feePerUnit /= ratio;
              }
              for (const lot of q.shortLots) {
                lot.qty *= ratio;
                lot.px /= ratio;
                lot.feePerUnit /= ratio;
              }
            }
          }
          continue;
        }

        const qty = Math.abs(tx.quantity);
        const amtAbs = Math.abs(tx.amount || 0);
        const mult = tx.isOption ? 100 : 1;
        let fees = Math.abs(tx.commission || 0) + Math.abs(tx.fees || 0);
        let px = tx.price > 0 ? tx.price : (amtAbs / (qty * mult));
        // Guard against par-quoted fixed-income/CD trades (100.00 -> 1.00) AND CD dirty-price accrued interest
        if (px > 0 && amtAbs > 1e-6) {
          const ratio = (qty * px * mult) / amtAbs;
          if (ratio >= 50 && ratio <= 150) {
            px = amtAbs / (qty * mult);
          } else if (isFixedIncomeCdTx(tx, symUp, px) && Math.abs(amtAbs - qty * px * mult) > Math.max(1.0, fees + 0.5)) {
            px = amtAbs / (qty * mult);
            fees = 0;
          }
        }
        if (!(px > 0)) continue;
        if (inWindow) totalFees += fees;
        const feePerUnit = fees / qty;

        const isBuy = tx.category === "trade_buy" || tx.category === "trade_cover" || tx.category === "reinvestment";
        const key = `${tx.accountId}|${symUp}`;
        let q = queues.get(key);
        if (!q) {
          q = { longLots: [], shortLots: [] };
          queues.set(key, q);
        }

        let rem = qty;
        if (isBuy) {
          while (rem > 1e-7 && q.shortLots.length) {
            const lot = q.shortLots[0];
            const take = Math.min(rem, lot.qty);
            const pnl = (lot.px - px) * take * mult - (lot.feePerUnit + feePerUnit) * take;
            const cost = lot.px * take * mult;
            if (inWindow) {
              const rtAcct = accountById && accountById[tx.accountId];
              roundTrips.push({
                id: `${tx.id}_${roundTrips.length}`,
                accountId: tx.accountId,
                accountName: tx.accountName,
                taxBucket: (rtAcct && rtAcct.taxBucket) || "other",
                symbol: symUp,
                description: tx.description || symUp,
                side: "SHORT",
                openDate: lot.date,
                closeDate: td,
                quantity: +take.toFixed(6),
                entryPrice: +lot.px.toFixed(4),
                exitPrice: +px.toFixed(4),
                costBasis: +cost.toFixed(2),
                pnl: +pnl.toFixed(2),
                pnlPct: cost > 0 ? +((pnl / cost) * 100).toFixed(2) : 0,
                fees: +((lot.feePerUnit + feePerUnit) * take).toFixed(2),
                holdDays: Math.max(0, Math.round((isoToMs(td) - isoToMs(lot.date)) / 86400000)),
              });
            }
            lot.qty -= take;
            rem -= take;
            if (lot.qty <= 1e-7) q.shortLots.shift();
          }
          if (rem > 1e-7) {
            q.longLots.push({ date: td, qty: rem, px, feePerUnit });
          }
        } else {
          while (rem > 1e-7 && q.longLots.length) {
            const lot = q.longLots[0];
            const take = Math.min(rem, lot.qty);
            const pnl = (px - lot.px) * take * mult - (lot.feePerUnit + feePerUnit) * take;
            const cost = lot.px * take * mult;
            if (inWindow) {
              const rtAcct = accountById && accountById[tx.accountId];
              roundTrips.push({
                id: `${tx.id}_${roundTrips.length}`,
                accountId: tx.accountId,
                accountName: tx.accountName,
                taxBucket: (rtAcct && rtAcct.taxBucket) || "other",
                symbol: symUp,
                description: tx.description || symUp,
                side: "LONG",
                openDate: lot.date,
                closeDate: td,
                quantity: +take.toFixed(6),
                entryPrice: +lot.px.toFixed(4),
                exitPrice: +px.toFixed(4),
                costBasis: +cost.toFixed(2),
                pnl: +pnl.toFixed(2),
                pnlPct: cost > 0 ? +((pnl / cost) * 100).toFixed(2) : 0,
                fees: +((lot.feePerUnit + feePerUnit) * take).toFixed(2),
                holdDays: Math.max(0, Math.round((isoToMs(td) - isoToMs(lot.date)) / 86400000)),
              });
            }
            lot.qty -= take;
            rem -= take;
            if (lot.qty <= 1e-7) q.longLots.shift();
          }
          if (rem > 1e-7 && tx.category === "trade_short") {
            q.shortLots.push({ date: td, qty: rem, px, feePerUnit });
          }
        }
      }

      roundTrips.sort((a, b) => (a.closeDate < b.closeDate ? -1 : a.closeDate > b.closeDate ? 1 : a.id.localeCompare(b.id)));

      let cum = 0;
      let wins = 0;
      let losses = 0;
      let grossWin = 0;
      let grossLoss = 0;
      const equityCurve = new Array(roundTrips.length);
      const monthlyMap = new Map();
      const symbolMap = new Map();
      const taxBucketMap = new Map();
      const accountMap = new Map();

      const ensureAcctBucket = (aid, fallbackName = "") => {
        if (!aid) return null;
        let ab = accountMap.get(aid);
        if (!ab) {
          const aObj = accountById && accountById[aid];
          const bk = (aObj && aObj.taxBucket) || "other";
          const bkMeta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
          ab = {
            accountId: aid,
            accountName: (aObj && aObj.name) || fallbackName || aid,
            institution: (aObj && aObj.institution) || "",
            maskedNumber: (aObj && aObj.maskedNumber) || "",
            type: (aObj && aObj.type) || "",
            taxBucket: bk,
            color: (aObj && aObj.color) || bkMeta.color,
            currentValue: Number((aObj && aObj.currentValue) || 0),
            pnl: 0,
            tradingPnl: 0,
            bankInterest: 0,
            interestCount: 0,
            trades: 0,
            wins: 0,
            losses: 0,
            grossWin: 0,
            grossLoss: 0,
            fees: 0,
            symPnl: new Map(),
          };
          accountMap.set(aid, ab);
        }
        return ab;
      };

      const ensureTaxBucket = (bk) => {
        let tb = taxBucketMap.get(bk);
        if (!tb) {
          const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
          tb = {
            bucket: bk,
            label: meta.label,
            short: meta.short,
            color: meta.color,
            pnl: 0,
            tradingPnl: 0,
            bankInterest: 0,
            interestCount: 0,
            trades: 0,
            wins: 0,
            losses: 0,
            grossWin: 0,
            grossLoss: 0,
            fees: 0,
            symPnl: new Map(),
            acctIds: new Set(),
          };
          taxBucketMap.set(bk, tb);
        }
        return tb;
      };

      // Seed all scoped non-fixed-asset accounts so drilling into a tax bucket lists EVERY
      // account belonging to that tax bucket (even accounts with 0 closed trades in the period).
      if (accountById && scopedIds) {
        for (const aid of scopedIds) {
          const aObj = accountById[aid];
          if (!aObj || String(aid).startsWith("FA_")) continue;
          ensureAcctBucket(aid, aObj.name || aid);
        }
      }

      for (let i = 0; i < roundTrips.length; i++) {
        const rt = roundTrips[i];
        cum = +(cum + rt.pnl).toFixed(2);
        equityCurve[i] = { date: rt.closeDate, cumPnl: cum, tradePnl: rt.pnl, symbol: rt.symbol };
        if (rt.pnl >= 0) { wins++; grossWin += rt.pnl; }
        else { losses++; grossLoss += Math.abs(rt.pnl); }
        const ym = rt.closeDate.slice(0, 7);
        let mo = monthlyMap.get(ym);
        if (!mo) {
          mo = { month: ym, pnl: 0, costBasis: 0, trades: 0, wins: 0, losses: 0 };
          monthlyMap.set(ym, mo);
        }
        mo.pnl = +(mo.pnl + rt.pnl).toFixed(2);
        mo.costBasis += Math.max(0, Number(rt.costBasis || (rt.entryPrice > 0 && rt.quantity > 0 ? rt.entryPrice * rt.quantity : 0)));
        mo.trades += 1;
        if (rt.pnl >= 0) mo.wins += 1; else mo.losses += 1;
        let sp = symbolMap.get(rt.symbol);
        if (!sp) {
          sp = { symbol: rt.symbol, pnl: 0, trades: 0, wins: 0 };
          symbolMap.set(rt.symbol, sp);
        }
        sp.pnl = +(sp.pnl + rt.pnl).toFixed(2);
        sp.trades += 1;
        if (rt.pnl >= 0) sp.wins += 1;

        const rawBk = rt.taxBucket || ((accountById && accountById[rt.accountId] && accountById[rt.accountId].taxBucket) || "other");
        const bk = normTradingTaxBucket(rawBk);
        const tb = ensureTaxBucket(bk);
        tb.tradingPnl = +(tb.tradingPnl + rt.pnl).toFixed(2);
        tb.pnl = +(tb.tradingPnl + tb.bankInterest).toFixed(2);
        tb.trades += 1;
        tb.fees = +(tb.fees + (rt.fees || 0)).toFixed(2);
        if (rt.pnl >= 0) { tb.wins += 1; tb.grossWin += rt.pnl; }
        else { tb.losses += 1; tb.grossLoss += Math.abs(rt.pnl); }
        if (rt.symbol) tb.symPnl.set(rt.symbol, +((tb.symPnl.get(rt.symbol) || 0) + rt.pnl).toFixed(2));
        if (rt.accountId) tb.acctIds.add(rt.accountId);

        const ab = ensureAcctBucket(rt.accountId, rt.accountName);
        if (ab) {
          ab.tradingPnl = +(ab.tradingPnl + rt.pnl).toFixed(2);
          ab.pnl = +(ab.tradingPnl + ab.bankInterest).toFixed(2);
          ab.trades += 1;
          ab.fees = +(ab.fees + (rt.fees || 0)).toFixed(2);
          if (rt.pnl >= 0) { ab.wins += 1; ab.grossWin += rt.pnl; }
          else { ab.losses += 1; ab.grossLoss += Math.abs(rt.pnl); }
          if (rt.symbol) ab.symPnl.set(rt.symbol, +((ab.symPnl.get(rt.symbol) || 0) + rt.pnl).toFixed(2));
        }
      }

      // Add bank account interest income (BoA, Citi, Chase, CDs, checking/savings, etc.) into By Tax Bucket & per-account drill-down
      let totalBankInterest = 0;
      if (interestIndices && interestIndices.length && accountById) {
        for (let p = 0; p < interestIndices.length; p++) {
          const tx = txs[interestIndices[p]];
          if (!tx || !scopedIds.has(tx.accountId)) continue;
          const td = tx.date || "";
          if (cutoff && td < cutoff) continue;
          const aObj = accountById[tx.accountId];
          if (!isBankAccount(aObj)) continue;
          const amt = Number(tx.amount || 0);
          if (!(amt > 0)) continue;
          totalBankInterest = +(totalBankInterest + amt).toFixed(2);
          const bk = normTradingTaxBucket(aObj.taxBucket);
          const tb = ensureTaxBucket(bk);
          tb.bankInterest = +(tb.bankInterest + amt).toFixed(2);
          tb.interestCount += 1;
          tb.pnl = +(tb.tradingPnl + tb.bankInterest).toFixed(2);
          tb.acctIds.add(tx.accountId);
          const ab = ensureAcctBucket(tx.accountId, tx.accountName || aObj.name);
          if (ab) {
            ab.bankInterest = +(ab.bankInterest + amt).toFixed(2);
            ab.interestCount += 1;
            ab.pnl = +(ab.tradingPnl + ab.bankInterest).toFixed(2);
          }
        }
      }

      const monthlyPnl = finalizeMonthlyPnl(monthlyMap, monthBalLookup);
      const bySymbol = Array.from(symbolMap.values()).sort((a, b) => b.pnl - a.pnl);
      const byTaxBucket = Array.from(taxBucketMap.values())
        .map((tb) => {
          let topSymbol = "", topPnl = -Infinity;
          let worstSymbol = "", worstPnl = Infinity;
          for (const [sym, p] of tb.symPnl.entries()) {
            if (p > topPnl) { topPnl = p; topSymbol = sym; }
            if (p < worstPnl) { worstPnl = p; worstSymbol = sym; }
          }
          return {
            bucket: tb.bucket,
            label: tb.label,
            short: tb.short,
            color: tb.color,
            pnl: +(tb.tradingPnl + tb.bankInterest).toFixed(2),
            tradingPnl: +tb.tradingPnl.toFixed(2),
            bankInterest: +tb.bankInterest.toFixed(2),
            interestCount: tb.interestCount,
            trades: tb.trades,
            wins: tb.wins,
            losses: tb.losses,
            winRate: tb.trades ? (tb.wins / tb.trades) * 100 : 0,
            profitFactor: tb.grossLoss > 0 ? tb.grossWin / tb.grossLoss : (tb.grossWin > 0 ? Infinity : 0),
            fees: +tb.fees.toFixed(2),
            tickerCount: tb.symPnl.size,
            accountCount: tb.acctIds.size,
            topSymbol: topPnl > 0 ? topSymbol : "",
            topPnl: topPnl > 0 ? +topPnl.toFixed(2) : 0,
            worstSymbol: worstPnl < 0 ? worstSymbol : "",
            worstPnl: worstPnl < 0 ? +worstPnl.toFixed(2) : 0,
          };
        })
        .sort((a, b) => b.pnl - a.pnl || a.short.localeCompare(b.short));

      const byAccount = Array.from(accountMap.values())
        .map((ab) => {
          let topSymbol = "", topPnl = -Infinity;
          let worstSymbol = "", worstPnl = Infinity;
          for (const [sym, p] of ab.symPnl.entries()) {
            if (p > topPnl) { topPnl = p; topSymbol = sym; }
            if (p < worstPnl) { worstPnl = p; worstSymbol = sym; }
          }
          return {
            accountId: ab.accountId,
            accountName: ab.accountName,
            institution: ab.institution,
            maskedNumber: ab.maskedNumber,
            type: ab.type,
            taxBucket: ab.taxBucket,
            tradingTaxBucket: normTradingTaxBucket(ab.taxBucket),
            color: ab.color,
            currentValue: ab.currentValue,
            pnl: +(ab.tradingPnl + ab.bankInterest).toFixed(2),
            tradingPnl: +ab.tradingPnl.toFixed(2),
            bankInterest: +ab.bankInterest.toFixed(2),
            interestCount: ab.interestCount,
            trades: ab.trades,
            wins: ab.wins,
            losses: ab.losses,
            winRate: ab.trades ? (ab.wins / ab.trades) * 100 : 0,
            profitFactor: ab.grossLoss > 0 ? ab.grossWin / ab.grossLoss : (ab.grossWin > 0 ? Infinity : 0),
            fees: +ab.fees.toFixed(2),
            tickerCount: ab.symPnl.size,
            topSymbol: topPnl > 0 ? topSymbol : "",
            topPnl: topPnl > 0 ? +topPnl.toFixed(2) : 0,
            worstSymbol: worstPnl < 0 ? worstSymbol : "",
            worstPnl: worstPnl < 0 ? +worstPnl.toFixed(2) : 0,
          };
        })
        .sort((a, b) => {
          if (Math.abs(b.pnl - a.pnl) > 0.005) return b.pnl - a.pnl;
          const actA = (a.trades || 0) + (a.interestCount || 0);
          const actB = (b.trades || 0) + (b.interestCount || 0);
          if (actB !== actA) return actB - actA;
          if (Math.abs(b.currentValue - a.currentValue) > 0.01) return b.currentValue - a.currentValue;
          return String(a.accountName || "").localeCompare(String(b.accountName || ""));
        });

      if (aggregatedPerformance && typeof aggregatedPerformance === "object") {
        aggregatedPerformance.byTaxBucket = byTaxBucket;
        aggregatedPerformance.byAccount = byAccount;
        aggregatedPerformance.bankInterestTotal = totalBankInterest;
      }

      const totalTrades = roundTrips.length;
      const winRate = totalTrades ? (wins / totalTrades) * 100 : 0;
      const profitFactor = grossLoss > 0 ? grossWin / grossLoss : (grossWin > 0 ? Infinity : 0);
      const avgWin = wins ? grossWin / wins : 0;
      const avgLoss = losses ? -grossLoss / losses : 0;

      return {
        roundTrips: roundTrips.slice().reverse(),
        aggregatedTrades,
        aggregatedPerformance,
        rawTradeFillCount,
        equityCurve,
        monthlyPnl,
        bySymbol,
        byTaxBucket,
        byAccount,
        bankInterestTotal: totalBankInterest,
        totalRealizedPnl: +cum.toFixed(2),
        totalTrades,
        wins,
        losses,
        winRate,
        profitFactor,
        avgWin,
        avgLoss,
        totalFees: +totalFees.toFixed(2),
      };
    }

    function resolveHoldingAssetClass(p, overridesMap) {
      const defaultClass = String((p && p.assetClass) || "").trim() || (p && p.isCoreCash ? "Cash & Core" : "US Equities");
      if (!overridesMap || typeof overridesMap !== "object") {
        return { assetClass: defaultClass, defaultAssetClass: defaultClass, overrideSource: null };
      }
      const symUp = String((p && p.symbol) || "").trim().toUpperCase();
      if (!symUp) return { assetClass: defaultClass, defaultAssetClass: defaultClass, overrideSource: null };
      const aid = String((p && p.accountId) || "").trim();
      if (aid) {
        const acctKey = `${aid}|${symUp}`;
        if (Object.prototype.hasOwnProperty.call(overridesMap, acctKey)) {
          const v = String(overridesMap[acctKey] || "").trim();
          if (v) return { assetClass: v, defaultAssetClass: defaultClass, overrideSource: "acct" };
        }
      }
      if (Object.prototype.hasOwnProperty.call(overridesMap, symUp)) {
        const v = String(overridesMap[symUp] || "").trim();
        if (v) return { assetClass: v, defaultAssetClass: defaultClass, overrideSource: "symbol" };
      }
      return { assetClass: defaultClass, defaultAssetClass: defaultClass, overrideSource: null };
    }

    function buildFlowTopology(accounts, positions, aggPositions, series, totalContrib, totalWithdraw, totalIncome, cashDeltaByAcct) {
      const bucketTotals = new Map();
      for (const a of accounts) {
        if (!(a.currentValue > 0)) continue;
        bucketTotals.set(a.taxBucket, (bucketTotals.get(a.taxBucket) || 0) + a.currentValue);
      }

      const col0 = Array.from(bucketTotals.entries())
        .sort((a, b) => b[1] - a[1])
        .map(([bk, val]) => ({
          id: `bk:${bk}`,
          label: (TAX_BUCKET_META[bk] || TAX_BUCKET_META.other).short,
          value: +val.toFixed(2),
          color: (TAX_BUCKET_META[bk] || TAX_BUCKET_META.other).color,
          kind: "bucket",
          key: bk,
        }));

      const col1 = accounts
        .filter((a) => (a.currentValue || 0) > 0)
        .map((a) => ({
          id: `acct:${a.id}`,
          label: a.name,
          sub: a.maskedNumber,
          value: +(a.currentValue || 0).toFixed(2),
          color: a.color,
          kind: "account",
          key: a.id,
        }));

      const clsTotals = new Map();
      for (const p of positions) {
        if (!(p.currentValue > 0)) continue;
        clsTotals.set(p.assetClass, (clsTotals.get(p.assetClass) || 0) + p.currentValue);
      }
      const col2 = Array.from(clsTotals.entries())
        .sort((a, b) => b[1] - a[1])
        .map(([cls, val]) => ({
          id: `cls:${cls}`,
          label: cls,
          value: +val.toFixed(2),
          color: assetClassColor(cls),
          kind: "class",
          key: cls,
        }));

      const topH = aggPositions.filter((h) => h.currentValue > 0).slice(0, 8);
      const topSet = new Set(topH.map((h) => h.symbol));
      const otherVal = aggPositions.filter((h) => h.currentValue > 0 && !topSet.has(h.symbol)).reduce((s, h) => s + h.currentValue, 0);
      const col3 = topH.map((h) => ({
        id: `sym:${h.symbol}`,
        label: h.symbol,
        sub: h.accounts.length > 1 ? `${h.accounts.length} accts` : h.assetClass,
        value: +h.currentValue.toFixed(2),
        color: assetClassColor(h.assetClass),
        kind: "holding",
        key: h.symbol,
      }));
      if (otherVal > 1) {
        col3.push({
          id: "sym:OTHER",
          label: "Other Holdings",
          sub: `${aggPositions.length - topH.length} positions`,
          value: +otherVal.toFixed(2),
          color: "#94a3b8",
          kind: "holding",
          key: "OTHER",
        });
      }

      const sankeyLinks = [];
      for (const a of accounts) {
        if (!(a.currentValue > 0)) continue;
        sankeyLinks.push({ from: `bk:${a.taxBucket}`, to: `acct:${a.id}`, value: +a.currentValue.toFixed(2), color: a.color });
      }
      const acctCls = new Map();
      for (const p of positions) {
        if (!(p.currentValue > 0)) continue;
        const k = `${p.accountId}|${p.assetClass}`;
        acctCls.set(k, (acctCls.get(k) || 0) + p.currentValue);
      }
      for (const [k, v] of acctCls.entries()) {
        const [aid, cls] = k.split("|");
        sankeyLinks.push({ from: `acct:${aid}`, to: `cls:${cls}`, value: +v.toFixed(2), color: assetClassColor(cls) });
      }
      const clsHold = new Map();
      for (const p of positions) {
        if (!(p.currentValue > 0)) continue;
        const targetSym = topSet.has(p.symbol) ? p.symbol : "OTHER";
        const k = `${p.assetClass}|${targetSym}`;
        clsHold.set(k, (clsHold.get(k) || 0) + p.currentValue);
      }
      for (const [k, v] of clsHold.entries()) {
        const [cls, sym] = k.split("|");
        sankeyLinks.push({ from: `cls:${cls}`, to: `sym:${sym}`, value: +v.toFixed(2), color: assetClassColor(cls) });
      }

      // Mode 2: Capital Growth Flow
      const startNW = series.length ? series[0].total : 0;
      const endNW = series.length ? series[series.length - 1].total : accounts.reduce((s, a) => s + (a.currentValue || 0), 0);
      const netAdd = Math.max(0, totalContrib - totalWithdraw);
      const mktGain = Math.max(0, endNW - startNW - netAdd - totalIncome);
      const capCol0 = [
        { id: "src:start", label: "Starting Balance", value: +Math.max(0, startNW).toFixed(2), color: "#475569", kind: "source" },
        { id: "src:contrib", label: "Net Contributions", value: +netAdd.toFixed(2), color: "#0284c7", kind: "source" },
        { id: "src:income", label: "Dividends & Interest", value: +Math.max(0, totalIncome).toFixed(2), color: "#d97706", kind: "source" },
        { id: "src:gain", label: "Market Appreciation", value: +mktGain.toFixed(2), color: "#089981", kind: "source" },
      ].filter((n) => n.value > 0.5);

      const adjAcctCash = (a) => {
        const d = (cashDeltaByAcct && cashDeltaByAcct.get(a.id)) || 0;
        const raw = Math.max(0, Number(a.cashValue || 0) + d);
        const cap = Math.max(0, Number(a.currentValue || 0));
        return cap > 0 ? Math.min(cap, raw) : raw;
      };
      const adjAcctInv = (a) => {
        const d = (cashDeltaByAcct && cashDeltaByAcct.get(a.id)) || 0;
        return Math.max(0, Number(a.investedValue || 0) - d);
      };
      const capCol1 = col1.map((n) => Object.assign({}, n));
      const capCol2 = [
        { id: "dst:invested", label: "Invested Portfolio", value: +accounts.reduce((s, a) => s + adjAcctInv(a), 0).toFixed(2), color: "#0284c7", kind: "dest" },
        { id: "dst:cash", label: "Cash & Core Reserve", value: +accounts.reduce((s, a) => s + adjAcctCash(a), 0).toFixed(2), color: "#64748b", kind: "dest" },
      ].filter((n) => n.value > 0.5);

      const capLinks = [];
      const totalSrc = capCol0.reduce((s, n) => s + n.value, 0) || 1;
      const totalAccts = capCol1.reduce((s, n) => s + n.value, 0) || 1;
      for (const sNode of capCol0) {
        for (const aNode of capCol1) {
          const share = (sNode.value * (aNode.value / totalAccts));
          if (share > 1) capLinks.push({ from: sNode.id, to: aNode.id, value: +share.toFixed(2), color: sNode.color });
        }
      }
      for (const a of accounts) {
        const invV = adjAcctInv(a);
        const cashV = adjAcctCash(a);
        if (invV > 1) capLinks.push({ from: `acct:${a.id}`, to: "dst:invested", value: +invV.toFixed(2), color: a.color });
        if (cashV > 1) capLinks.push({ from: `acct:${a.id}`, to: "dst:cash", value: +cashV.toFixed(2), color: "#64748b" });
      }

      // Mode 3: Account-Asset Network Graph
      const netNodes = [];
      const netEdges = [];
      for (const a of accounts) {
        if (!(a.currentValue > 0)) continue;
        netNodes.push({
          id: `acct:${a.id}`,
          group: "account",
          label: a.name,
          sub: a.maskedNumber,
          value: a.currentValue,
          color: a.color,
          key: a.id,
        });
      }
      const netHoldings = aggPositions.filter((h) => h.currentValue > 0).slice(0, 14);
      const netHoldSet = new Set(netHoldings.map((h) => h.symbol));
      for (const h of netHoldings) {
        netNodes.push({
          id: `sym:${h.symbol}`,
          group: "holding",
          label: h.symbol,
          sub: h.accounts.length > 1 ? `Shared (${h.accounts.length})` : h.assetClass,
          value: h.currentValue,
          color: assetClassColor(h.assetClass),
          sharedCount: h.accounts.length,
          key: h.symbol,
        });
      }
      const netClasses = new Set();
      for (const p of positions) {
        if (!(p.currentValue > 0) || !netHoldSet.has(p.symbol)) continue;
        netEdges.push({ from: `acct:${p.accountId}`, to: `sym:${p.symbol}`, value: p.currentValue, color: assetClassColor(p.assetClass) });
        netClasses.add(p.assetClass);
      }
      for (const cls of netClasses) {
        const clsVal = netHoldings.filter((h) => h.assetClass === cls).reduce((s, h) => s + h.currentValue, 0);
        netNodes.push({
          id: `cls:${cls}`,
          group: "class",
          label: cls,
          sub: "Asset Class",
          value: +clsVal.toFixed(2),
          color: assetClassColor(cls),
          key: cls,
        });
        for (const h of netHoldings) {
          if (h.assetClass === cls) {
            netEdges.push({ from: `sym:${h.symbol}`, to: `cls:${cls}`, value: h.currentValue, color: assetClassColor(cls) });
          }
        }
      }

      // Mode 4: Institution Flow — Institutions -> Tax Buckets -> Accounts -> Asset Classes
      const instTotals = new Map();
      for (const a of accounts) {
        if (!(a.currentValue > 0)) continue;
        const inst = a.institution || "Other";
        instTotals.set(inst, (instTotals.get(inst) || 0) + a.currentValue);
      }
      const instCol0 = Array.from(instTotals.entries())
        .sort((a, b) => b[1] - a[1])
        .map(([inst, val]) => ({
          id: `inst:${inst}`,
          label: inst,
          value: +val.toFixed(2),
          color: institutionColor(inst),
          kind: "institution",
          key: inst,
        }));
      const instLinks = [];
      const instBk = new Map();
      for (const a of accounts) {
        if (!(a.currentValue > 0)) continue;
        const inst = a.institution || "Other";
        const k = `${inst}|${a.taxBucket}`;
        instBk.set(k, (instBk.get(k) || 0) + a.currentValue);
      }
      for (const [k, v] of instBk.entries()) {
        const [inst, bk] = k.split("|");
        instLinks.push({ from: `inst:${inst}`, to: `bk:${bk}`, value: +v.toFixed(2), color: institutionColor(inst) });
      }
      for (const l of sankeyLinks) {
        if (l.from.startsWith("bk:") || l.from.startsWith("acct:")) {
          instLinks.push(l);
        }
      }

      return {
        sankey: { columns: [col0, col1, col2, col3], colLabels: ["Tax Buckets", "Accounts", "Asset Classes", "Top Holdings"], links: sankeyLinks },
        institutionFlow: { columns: [instCol0, col0, col1, col2], colLabels: ["Institutions", "Tax Buckets", "Accounts", "Asset Classes"], links: instLinks },
        capitalFlow: { columns: [capCol0, capCol1, capCol2], colLabels: ["Wealth Drivers", "Accounts", "Ending Structure"], links: capLinks, totalSrc },
        network: { nodes: netNodes, edges: netEdges },
      };
    }

    function computeAnalyticsWithIndex(vault, idx, scope, timeframe) {
      const { allAccounts, accountById, institutions, perAcctSpark } = idx;
      const sc = scope || { kind: "all", value: "all" };

      // Resolve scoped accounts quickly from pre-indexed allAccounts
      let scopedAccounts;
      if (sc.kind === "all") {
        scopedAccounts = allAccounts;
      } else if (sc.kind === "institution") {
        const target = normalizeInstitutionName(sc.value, "Other");
        scopedAccounts = allAccounts.filter((a) => a.institution === target);
      } else if (sc.kind === "bucket") {
        scopedAccounts = allAccounts.filter((a) => a.taxBucket === sc.value);
      } else if (sc.kind === "trading_bucket") {
        scopedAccounts = allAccounts.filter((a) => normTradingTaxBucket(a.taxBucket) === sc.value);
      } else if (sc.kind === "account") {
        const one = accountById[sc.value];
        scopedAccounts = one ? [one] : [];
      } else {
        scopedAccounts = allAccounts;
      }

      const scopedIds = new Set();
      let valuedCount = 0;
      let totalNetWorth = 0;
      let totalDayGain = 0;
      let totalUnrealized = 0;
      let totalCostBasis = 0;
      let totalCash = 0;
      let asOf = "";
      let dayPrevDate = "";

      for (let i = 0; i < scopedAccounts.length; i++) {
        const a = scopedAccounts[i];
        if (!a.activityOnly && (a.asOf || "") > asOf) asOf = a.asOf;
      }
      for (let i = 0; i < scopedAccounts.length; i++) {
        const a = scopedAccounts[i];
        scopedIds.add(a.id);
        if (!a.activityOnly) valuedCount++;
        totalNetWorth += (a.currentValue || 0);
        if (a.dayGainSource === "broker" || !asOf || a.asOf === asOf) {
          totalDayGain += (a.dayGain || 0);
          if (a.dayPrevDate && a.dayPrevDate > dayPrevDate) dayPrevDate = a.dayPrevDate;
        }
        totalUnrealized += (a.totalGain || 0);
        totalCostBasis += (a.costBasis || 0);
        totalCash += (a.cashValue || 0);
      }
      totalNetWorth = +totalNetWorth.toFixed(2);
      totalDayGain = +totalDayGain.toFixed(2);
      totalUnrealized = +totalUnrealized.toFixed(2);
      totalCostBasis = +totalCostBasis.toFixed(2);
      totalCash = +totalCash.toFixed(2);
      if (!asOf) asOf = "--";

      // Helper: look up unadjusted prior-day closing price snapshot within 1..4 days before refDate
      const lookupSnapPrevClose = (symUp, refDate) => {
        if (!symUp || !refDate || !idx.priceSnapshotDates || !idx.priceSnapshotDates.length) return 0;
        const dRef = String(refDate).slice(0, 10);
        const refMs = Date.parse(`${dRef}T00:00:00Z`);
        if (!Number.isFinite(refMs)) return 0;
        for (let k = 0; k < idx.priceSnapshotDates.length; k++) {
          const d = idx.priceSnapshotDates[k];
          if (!d || d >= dRef) continue;
          const gap = Math.round((refMs - Date.parse(`${d.slice(0, 10)}T00:00:00Z`)) / 86400000);
          if (gap < 1) continue;
          if (gap > 4) break;
          const dm = idx.priceSnapshots[d];
          const v = dm ? Number(dm[symUp] || 0) : 0;
          if (v > 0 && Number.isFinite(v)) return +v.toFixed(4);
        }
        return 0;
      };

      // Helper: previous weekday YYYY-MM-DD strictly before dateIso (fallback when quotePrevDate is absent)
      const prevWeekdayIso = (dateIso) => {
        const s = String(dateIso || "").slice(0, 10);
        if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return "";
        const ms = Date.parse(`${s}T12:00:00Z`);
        if (!Number.isFinite(ms)) return "";
        for (let step = 1; step <= 7; step++) {
          const d = new Date(ms - step * 86400000);
          const wd = d.getUTCDay();
          if (wd >= 1 && wd <= 5) {
            return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
          }
        }
        return "";
      };

      // Helper: determine whether an open timestamp is strictly AFTER yesterday's 4:00 PM ET close
      // (so the open price is newer than yesterday's close price and must be used as Today's Profit cost)
      let etPartsFmt = null;
      try {
        etPartsFmt = new Intl.DateTimeFormat("en-US", {
          timeZone: "America/New_York",
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        });
      } catch (_) {
        etPartsFmt = null;
      }

      const isOpenedAfterPrevClose = (rawTime, refTradeDate, prevCloseDate, isPreOpen) => {
        const s = String(rawTime || "").trim();
        if (!s) return false;
        // Date-only or midnight broker placeholder (e.g. Schwab 00:00:00Z, Fidelity 05:00:00Z)
        const midM = /^(\d{4}-\d{2}-\d{2})(?:[T ](00|04|05):00:00(?:\.0+)?(?:Z|\+00:00)?)?$/.exec(s);
        if (midM) {
          const d = midM[1];
          if (prevCloseDate) return d > prevCloseDate;
          return !isPreOpen && Boolean(refTradeDate) && d >= refTradeDate;
        }
        // Full timestamp with real intraday clock time -> compare against prevCloseDate 16:00 ET
        const ms = Date.parse(s);
        if (Number.isFinite(ms) && etPartsFmt) {
          const parts = etPartsFmt.formatToParts(new Date(ms));
          let y = "", mo = "", da = "", hh = 0, mm = 0;
          for (let k = 0; k < parts.length; k++) {
            const pt = parts[k];
            if (pt.type === "year") y = pt.value;
            else if (pt.type === "month") mo = pt.value;
            else if (pt.type === "day") da = pt.value;
            else if (pt.type === "hour") hh = Number(pt.value) % 24;
            else if (pt.type === "minute") mm = Number(pt.value);
          }
          const etDate = (y && mo && da) ? `${y}-${mo}-${da}` : s.slice(0, 10);
          if (prevCloseDate) {
            if (etDate > prevCloseDate) return true;
            if (etDate === prevCloseDate && (hh * 60 + mm) >= 16 * 60) return true;
            return false;
          }
          return !isPreOpen && Boolean(refTradeDate) && etDate >= refTradeDate;
        }
        const dFallback = s.slice(0, 10);
        if (prevCloseDate) return dFallback > prevCloseDate;
        return !isPreOpen && Boolean(refTradeDate) && dFallback >= refTradeDate;
      };

      // 1. Scoped positions (only touch scoped accounts)
      const positions = [];
      const holdingClassOverrides = (
        vault && vault.settings && vault.settings.holdingClassOverrides
        && typeof vault.settings.holdingClassOverrides === "object"
        && !Array.isArray(vault.settings.holdingClassOverrides)
      ) ? vault.settings.holdingClassOverrides : null;
      let cashOverrideDelta = 0;
      const cashDeltaByAcct = new Map();
      let totalHoldingsDayGain = 0;
      let totalHoldingsAcctDayGain = 0;
      let extTotalGain = 0;
      let extQuotedBaseValue = 0;
      let extQuotedCount = 0;
      let extQuotableCount = 0;
      let extPreCount = 0;
      let extPostCount = 0;
      let extWeekendCount = 0;
      let extHolidayCount = 0;
      let extHyperliquidCount = 0;
      let extCnbcCount = 0;
      let extLatestTime = "";
      let extNextTradeDate = "";
      const extQuotedTickers = new Set();
      const extQuotableTickers = new Set();
      const isQuotableSymClient = (sym, isCore) => {
        if (isCore || !sym || MONEY_MARKET_SET.has(sym) || sym === "CASH" || sym === "USD" || sym === "CORE") return false;
        if (sym.startsWith("FDIC")) return false;
        if (/^-?[A-Z]{1,6}\d{6}[CP]\d{5,8}$/.test(sym)) return false;
        if (sym.length >= 8 && /\d/.test(sym) && /^[A-Z0-9]{8,12}$/.test(sym)) return false;
        return /^[A-Z][A-Z0-9.\-]{0,11}$/.test(sym);
      };
      const isFdicCoreSweepClient = (sym, desc, holdingType, isCore) => {
        if (isCore) return true;
        const s = String(sym || "").replace(/\*+$/, "").trim().toUpperCase();
        const d = String(desc || "").toUpperCase();
        const ht = String(holdingType || "").trim().toUpperCase();
        if (ht === "SWEEP" || ht === "MONEY MARKET" || ht === "MONEY_MARKET") return true;
        if (MONEY_MARKET_SET.has(s) || s === "CASH" || s === "USD" || s === "CORE" || s === "PENDING" || /^FDIC[0-9A-Z]*$/.test(s)) return true;
        if (
          d.includes("FDIC INSURED DEPOSIT")
          || d.includes("FDIC-INSURED DEPOSIT")
          || d.includes("DEPOSIT SWEEP")
          || d.includes("NOT COVERED BY SIPC")
          || d.includes("NOT COVERD BY SIPC")
          || d.includes("CORE ACCOUNT")
          || d.includes("CORE POSITION")
        ) return true;
        return false;
      };
      const isCdPositionClient = (sym, desc, holdingType, isCore) => {
        if (isFdicCoreSweepClient(sym, desc, holdingType, isCore)) return false;
        const s = String(sym || "").replace(/\*+$/, "").trim().toUpperCase();
        const d = String(desc || "").toUpperCase();
        const ht = String(holdingType || "").trim().toUpperCase();
        if (ht === "CD" || ht === "CERTIFICATE OF DEPOSIT") return true;
        if (d.includes("CERTIFICATE OF DEPOSIT") || d.includes("BROKERED CD")) return true;
        if (s.length >= 8 && /\d/.test(s) && /^[A-Z0-9]{8,12}$/.test(s)) {
          if (/(?:\b|\d{2})CD\b/.test(d)) return true;
          if ((d.includes("FDIC INS") || d.includes("FDIC-INS") || d.includes("FDIC INSURED")) && (d.includes("%") || /\bDUE\s+\d{1,2}\/\d{1,2}\/\d{2,4}\b/.test(d))) return true;
        }
        return false;
      };
      for (let i = 0; i < scopedAccounts.length; i++) {
        const acctObj = scopedAccounts[i];
        const list = idx.positionsByAcct.get(acctObj.id);
        if (!list) continue;
        const acctIncludedInDay = Boolean(acctObj.dayGainSource === "broker" || !asOf || acctObj.asOf === asOf);
        for (let j = 0; j < list.length; j++) {
          const p = Object.assign({}, list[j]);
          const symUp = String(p.symbol || "").trim().toUpperCase();
          const isCdPos = isCdPositionClient(symUp, p.description, p.holdingType, Boolean(p.isCoreCash));
          const isCashLike = Boolean(p.isCoreCash || isCdPos);
          if (isCdPos) {
            const oldTg = Number(p.totalGain || 0);
            const oldCb = Number(p.costBasis || 0);
            const curValNum = +(Number(p.currentValue || 0)).toFixed(2);
            if (Math.abs(oldTg) >= 0.005) totalUnrealized = +(totalUnrealized - oldTg).toFixed(2);
            if (Math.abs(oldCb - curValNum) > 0.01) totalCostBasis = +(totalCostBasis + (curValNum - oldCb)).toFixed(2);
            p.isCd = true;
            p.costBasis = curValNum;
            p.avgCost = p.lastPrice > 0 ? +Number(p.lastPrice).toFixed(4) : 1.0;
            p.totalGain = 0;
            p.totalGainPct = 0;
            p.dayGain = 0;
            p.dayGainPct = 0;
          }
          const hcRes = resolveHoldingAssetClass(p, holdingClassOverrides);
          p.defaultAssetClass = hcRes.defaultAssetClass;
          p.assetClassOverrideSource = hcRes.overrideSource;
          p.assetClass = hcRes.assetClass;
          const wasCashCls = Boolean(p.isCoreCash || hcRes.defaultAssetClass === "Cash & Core");
          const isCashClsNow = hcRes.assetClass === "Cash & Core";
          if (!wasCashCls && isCashClsNow) {
            const dv = Math.max(0, Number(p.currentValue || 0));
            cashOverrideDelta += dv;
            cashDeltaByAcct.set(acctObj.id, (cashDeltaByAcct.get(acctObj.id) || 0) + dv);
          } else if (wasCashCls && !isCashClsNow) {
            const dv = Math.max(0, Number(p.currentValue || 0));
            cashOverrideDelta -= dv;
            cashDeltaByAcct.set(acctObj.id, (cashDeltaByAcct.get(acctObj.id) || 0) - dv);
          }
          p.weight = totalNetWorth > 0 ? +((p.currentValue / totalNetWorth) * 100).toFixed(2) : 0;

          const om = idx.openMetaByKey ? idx.openMetaByKey.get(`${p.accountId}|${symUp}`) : null;
          p.openTime = (om && om.openTime) || p.openTime || null;
          const fallbackPx = isCashLike ? (p.lastPrice || 1.0) : (p.avgCost > 0 ? p.avgCost : (p.lastPrice || 0));
          p.openPrice = isCashLike ? fallbackPx : ((om && om.openPrice > 0) ? om.openPrice : (p.openPrice > 0 ? p.openPrice : fallbackPx));

          // Resolve accurate unadjusted yesterday close price (guards against Yahoo ex-div
          // sub-penny adjustments & stale 2-day-old prevClose before server restart)
          const curPxClose = (p.marketQuotePrice > 0) ? Number(p.marketQuotePrice) : Number(p.lastPrice || 0);
          let effPrevClose = (p.prevClose > 0) ? Number(p.prevClose) : 0;
          const isPreOpenNewDay = Boolean(
            !isCashLike
            && p.dayGainSource === "market_quote"
            && p.quoteTradeDate
            && acctObj.asOf
            && acctObj.asOf > p.quoteTradeDate
            && acctObj.dayPrevDate
            && acctObj.dayPrevDate >= p.quoteTradeDate
            && curPxClose > 0
          );
          if (isPreOpenNewDay) {
            effPrevClose = curPxClose;
          } else if (!isCashLike && p.dayGainSource !== "broker" && symUp) {
            const refDate = p.quoteTradeDate || p.asOf || "";
            const snapPx = refDate ? lookupSnapPrevClose(symUp, refDate) : 0;
            if (snapPx > 0) {
              const diff = snapPx - effPrevClose;
              const isSubpenny = effPrevClose >= 1.0 && Math.abs(effPrevClose * 100 - Math.round(effPrevClose * 100)) > 0.015;
              const bps = idx.brokerPricesBySym ? idx.brokerPricesBySym.get(symUp) : null;
              const brokerMatchesSnap = Boolean(bps && bps.some((bp) => Math.abs(bp - snapPx) <= 0.005));
              const useSnap = !(effPrevClose > 0)
                || (isSubpenny && diff > 0.0005 && diff <= snapPx * 0.15)
                || (brokerMatchesSnap && diff > 0.004 && diff <= snapPx * 0.10)
                || (!p.prevCloseSource && Math.abs(diff) / snapPx > 0.001 && (snapPx / effPrevClose) >= 0.5 && (snapPx / effPrevClose) <= 2.0);
              if (useSnap) {
                effPrevClose = snapPx;
              }
            }
          }
          if (effPrevClose > 0 && Math.abs(effPrevClose - Number(p.prevClose || 0)) > 0.0001) {
            p.prevClose = +effPrevClose.toFixed(4);
          }

          // Principle for Today's Profit: choose whichever reference price is NEWER between
          // yesterday's regular close (effPrevCloseDate 16:00 ET) and each lot's open price!
          const refTradeDate = String(p.quoteTradeDate || p.asOf || acctObj.asOf || todayIso()).slice(0, 10);
          const effPrevCloseDate = isPreOpenNewDay
            ? String(acctObj.dayPrevDate || p.quoteTradeDate || "").slice(0, 10)
            : String(
                (p.quotePrevDate && String(p.quotePrevDate).slice(0, 10) < refTradeDate ? p.quotePrevDate : "")
                || (acctObj.dayPrevDate && String(acctObj.dayPrevDate).slice(0, 10) < refTradeDate ? acctObj.dayPrevDate : "")
                || prevWeekdayIso(refTradeDate)
              ).slice(0, 10);

          let todayOpenQty = 0;
          let todayOpenAvgPx = 0;
          if (!isCashLike && p.quantity > 1e-8) {
            const openLots = (om && Array.isArray(om.openLots)) ? om.openLots : [];
            if (openLots.length) {
              let afterQty = 0;
              let afterCost = 0;
              let beforeQty = 0;
              for (let lk = 0; lk < openLots.length; lk++) {
                const lot = openLots[lk];
                if (!lot || !(lot.qty > 1e-8)) continue;
                const lpx = lot.px > 0 ? lot.px : p.openPrice;
                if (isOpenedAfterPrevClose(lot.time || lot.date, refTradeDate, effPrevCloseDate, isPreOpenNewDay)) {
                  afterQty += lot.qty;
                  afterCost += lot.qty * (lpx > 0 ? lpx : 0);
                } else {
                  beforeQty += lot.qty;
                }
              }
              if (afterQty > 1e-8) {
                const avgAfterPx = afterCost > 0 ? (afterCost / afterQty) : p.openPrice;
                if (avgAfterPx > 0) {
                  // When ALL remaining FIFO lots were opened after yesterday's close, apply to full held qty
                  todayOpenQty = beforeQty <= 1e-6 ? p.quantity : Math.min(p.quantity, afterQty);
                  todayOpenAvgPx = avgAfterPx;
                }
              }
            }
            if (todayOpenQty <= 1e-8 && !isPreOpenNewDay && p.todayBuyQty > 1e-8 && p.todayBuyAvgPrice > 0) {
              todayOpenQty = Math.min(p.quantity, Number(p.todayBuyQty));
              todayOpenAvgPx = Number(p.todayBuyAvgPrice);
            }
            if (todayOpenQty <= 1e-8 && p.openTime && isOpenedAfterPrevClose(p.openTime, refTradeDate, effPrevCloseDate, isPreOpenNewDay)) {
              const effOpenPx = p.openPrice > 0 ? p.openPrice : (p.avgCost > 0 ? p.avgCost : 0);
              if (effOpenPx > 0) {
                todayOpenQty = p.quantity;
                todayOpenAvgPx = effOpenPx;
              }
            }
          }

          const overnightQty = Math.max(0, (p.quantity || 0) - todayOpenQty);
          const hasTodayOpen = todayOpenQty > 1e-8 && todayOpenAvgPx > 0;
          const hasOvernightPrev = overnightQty > 1e-6 && effPrevClose > 0;

          if (!isCashLike && p.dayGainSource !== "broker" && p.quantity > 1e-8 && curPxClose > 0 && (hasTodayOpen || hasOvernightPrev)) {
            const ovBase = overnightQty > 1e-6 ? (overnightQty * (effPrevClose > 0 ? effPrevClose : curPxClose)) : 0;
            const ovPnl = hasOvernightPrev ? (overnightQty * (curPxClose - effPrevClose)) : 0;
            const tdBase = hasTodayOpen ? (todayOpenQty * todayOpenAvgPx) : 0;
            const tdPnl = hasTodayOpen ? (todayOpenQty * (curPxClose - todayOpenAvgPx)) : 0;
            const dayBasisVal = +(ovBase + tdBase).toFixed(2);
            const dayGainExact = +(ovPnl + tdPnl).toFixed(2);

            p.prevCloseValue = dayBasisVal;
            p.dayBasisValue = dayBasisVal;
            p.dayBasisPrice = +(dayBasisVal / p.quantity).toFixed(4);
            p.dayBasisMode = hasTodayOpen ? (overnightQty > 1e-6 ? "blended" : "open") : "prev_close";
            p.dayGainClose = dayGainExact;
            p.dayGainClosePct = dayBasisVal > 0 ? +((dayGainExact / dayBasisVal) * 100).toFixed(2) : 0;
            p.dayGain = dayGainExact;
            if (hasTodayOpen) {
              p.todayBuyQty = +todayOpenQty.toFixed(6);
              p.todayBuyAvgPrice = +todayOpenAvgPx.toFixed(4);
            } else if (isPreOpenNewDay) {
              delete p.todayBuyQty;
              delete p.todayBuyAvgPrice;
            }
          } else {
            const fallbackBaseVal = (p.dayGainSource === "broker")
              ? Math.max(0, (p.currentValue || 0) - (p.dayGain || 0))
              : ((effPrevClose > 0 && p.quantity > 0)
                  ? (p.quantity * effPrevClose)
                  : Math.max(0, (p.currentValue || 0) - (p.dayGain || 0)));
            p.prevCloseValue = +fallbackBaseVal.toFixed(2);
            p.dayBasisValue = p.prevCloseValue;
            p.dayBasisPrice = (p.dayGainSource === "broker")
              ? (p.quantity > 1e-8 ? +(p.prevCloseValue / p.quantity).toFixed(4) : 0)
              : (effPrevClose > 0 ? +effPrevClose.toFixed(4) : (p.quantity > 1e-8 ? +(p.prevCloseValue / p.quantity).toFixed(4) : 0));
            p.dayBasisMode = "prev_close";
            p.dayGainClose = +(p.dayGain || 0).toFixed(2);
            p.dayGainClosePct = fallbackBaseVal > 0 ? +((p.dayGainClose / fallbackBaseVal) * 100).toFixed(2) : 0;
          }

          if (p.costBasis > 0) {
            p.dayGainPct = +(((p.dayGain || 0) / p.costBasis) * 100).toFixed(2);
          } else if (p.dayBasisValue > 0) {
            p.dayGainPct = +(((p.dayGain || 0) / p.dayBasisValue) * 100).toFixed(2);
          }

          if (acctIncludedInDay && !isCashLike) {
            totalHoldingsDayGain += (p.dayGainClose || 0);
            totalHoldingsAcctDayGain += (p.dayGain || 0);
          }

          // Pre-Market / After-Hours extended quote & estimated next-trading-day profit
          const quotablePos = isQuotableSymClient(symUp, Boolean(p.isCoreCash));
          if (quotablePos && p.quantity > 1e-8) {
            extQuotableCount++;
            extQuotableTickers.add(symUp);
          }
          const rawExtSess = String(p.extSession || "").trim().toLowerCase();
          const rawExtPx = Number(p.extPrice || 0);
          const rawExtBase = Number(p.extBasePrice || 0) > 0 ? Number(p.extBasePrice) : curPxClose;
          const extDateStr = String(p.extDate || "").slice(0, 10);
          const qDateStr = String(p.quoteTradeDate || "").slice(0, 10);
          const extFresh = !qDateStr || !extDateStr || extDateStr >= qDateStr;
          const isHl247Sess = rawExtSess === "weekend" || rawExtSess === "holiday";
          const minExtRatio = isHl247Sess ? 0.2 : 0.5;
          const maxExtRatio = isHl247Sess ? 3.0 : 2.0;
          const extValid = Boolean(
            quotablePos
            && (rawExtSess === "pre" || rawExtSess === "post" || isHl247Sess)
            && rawExtPx > 0
            && rawExtBase > 0
            && p.quantity > 1e-8
            && extFresh
            && (rawExtPx / rawExtBase) >= minExtRatio
            && (rawExtPx / rawExtBase) <= maxExtRatio
          );
          if (extValid) {
            const extChg = +(rawExtPx - rawExtBase).toFixed(4);
            const extChgPct = +(((rawExtPx - rawExtBase) / rawExtBase) * 100).toFixed(2);
            const extGain = +(p.quantity * (rawExtPx - rawExtBase)).toFixed(2);
            const extBaseVal = +(p.quantity * rawExtBase).toFixed(2);
            const rawExtSrc = String(p.extSource || (isHl247Sess ? "hyperliquid" : "cnbc")).trim().toLowerCase();
            const rawExtProxy = String(p.extProxy || "").trim();
            p.hasExtQuote = true;
            p.extSession = rawExtSess;
            p.extSource = rawExtSrc;
            p.extProxy = rawExtProxy;
            p.extPrice = +rawExtPx.toFixed(4);
            p.extBasePrice = +rawExtBase.toFixed(4);
            p.extChange = extChg;
            p.extChangePct = extChgPct;
            p.extGain = extGain;
            p.extBaseValue = extBaseVal;
            p.extValue = +(p.quantity * rawExtPx).toFixed(2);
            extTotalGain += extGain;
            extQuotedBaseValue += extBaseVal;
            extQuotedCount++;
            extQuotedTickers.add(symUp);
            if (rawExtSess === "pre") extPreCount++;
            else if (rawExtSess === "weekend") extWeekendCount++;
            else if (rawExtSess === "holiday") extHolidayCount++;
            else extPostCount++;
            if (rawExtSrc === "hyperliquid") extHyperliquidCount++;
            else extCnbcCount++;
            const et = String(p.extTime || "");
            if (et && (!extLatestTime || et > extLatestTime)) extLatestTime = et;
            const ntd = String(p.extNextTradeDate || "").slice(0, 10);
            if (ntd && (!extNextTradeDate || ntd > extNextTradeDate)) extNextTradeDate = ntd;
          } else {
            p.hasExtQuote = false;
            p.extSession = "";
            p.extSource = "";
            p.extProxy = "";
            p.extPrice = 0;
            p.extBasePrice = 0;
            p.extChange = 0;
            p.extChangePct = 0;
            p.extGain = 0;
            p.extBaseValue = 0;
            p.extValue = 0;
          }
          positions.push(p);
        }
      }
      totalHoldingsDayGain = +totalHoldingsDayGain.toFixed(2);
      totalHoldingsAcctDayGain = +totalHoldingsAcctDayGain.toFixed(2);
      if (Math.abs(cashOverrideDelta) > 0.005) {
        totalCash = Math.max(0, +(totalCash + cashOverrideDelta).toFixed(2));
      }
      extTotalGain = +extTotalGain.toFixed(2);
      extQuotedBaseValue = +extQuotedBaseValue.toFixed(2);
      const nonHoldingsDayGain = +(totalDayGain - totalHoldingsAcctDayGain).toFixed(2);

      // Cross-account aggregated positions by ticker
      const aggMap = new Map();
      for (let i = 0; i < positions.length; i++) {
        const p = positions[i];
        let cur = aggMap.get(p.symbol);
        if (!cur) {
          cur = {
            symbol: p.symbol,
            description: p.description,
            assetClass: p.assetClass,
            defaultAssetClass: p.defaultAssetClass || p.assetClass,
            assetClassOverrideSource: p.assetClassOverrideSource || null,
            classTotals: {},
            isCoreCash: p.isCoreCash,
            accounts: [],
            accountIds: [],
            quantity: 0,
            lastPrice: p.lastPrice,
            marketQuotePrice: p.marketQuotePrice || 0,
            prevClose: p.prevClose || 0,
            currentValue: 0,
            costBasis: 0,
            dayGain: 0,
            dayGainClose: 0,
            prevCloseValue: 0,
            prevDayValue: 0,
            dayBasisOpenCount: 0,
            dayBasisPrevCount: 0,
            dayBasisBlendedCount: 0,
            totalGain: 0,
            hasExtQuote: false,
            extSession: "",
            extSource: "",
            extProxy: "",
            extPrice: 0,
            extBasePrice: 0,
            extChange: 0,
            extChangePct: 0,
            extGain: 0,
            extBaseValue: 0,
            extTime: "",
            extDate: "",
            extNextTradeDate: "",
            openTime: null,
            openNotional: 0,
            openQty: 0,
          };
          aggMap.set(p.symbol, cur);
        }
        cur.quantity = +(cur.quantity + (p.quantity || 0)).toFixed(6);
        cur.currentValue = +(cur.currentValue + (p.currentValue || 0)).toFixed(2);
        cur.costBasis = +(cur.costBasis + (p.costBasis || 0)).toFixed(2);
        cur.dayGain = +(cur.dayGain + (p.dayGain || 0)).toFixed(2);
        cur.dayGainClose = +(cur.dayGainClose + (p.dayGainClose || 0)).toFixed(2);
        cur.prevCloseValue = +(cur.prevCloseValue + (p.prevCloseValue || 0)).toFixed(2);
        if (p.dayBasisMode === "open") cur.dayBasisOpenCount += 1;
        else if (p.dayBasisMode === "blended") cur.dayBasisBlendedCount += 1;
        else cur.dayBasisPrevCount += 1;
        const pPrevVal = (p.dayBasisValue > 0)
          ? p.dayBasisValue
          : ((p.prevClose > 0 && p.quantity > 0)
              ? (p.quantity * p.prevClose)
              : Math.max(0, (p.currentValue || 0) - (p.dayGain || 0)));
        cur.prevDayValue = +(cur.prevDayValue + pPrevVal).toFixed(2);
        cur.totalGain = +(cur.totalGain + (p.totalGain || 0)).toFixed(2);
        if (p.hasExtQuote) {
          cur.hasExtQuote = true;
          cur.extGain = +(cur.extGain + (p.extGain || 0)).toFixed(2);
          cur.extBaseValue = +(cur.extBaseValue + (p.extBaseValue || 0)).toFixed(2);
          if (!cur.extTime || (p.extTime && p.extTime >= cur.extTime)) {
            cur.extSession = p.extSession;
            cur.extSource = p.extSource || cur.extSource;
            cur.extProxy = p.extProxy || "";
            cur.extPrice = p.extPrice;
            cur.extBasePrice = p.extBasePrice;
            cur.extChange = p.extChange;
            cur.extChangePct = p.extChangePct;
            cur.extTime = p.extTime || cur.extTime;
            cur.extDate = p.extDate || cur.extDate;
            cur.extNextTradeDate = p.extNextTradeDate || cur.extNextTradeDate;
          }
        }
        cur.lastPrice = p.lastPrice || cur.lastPrice;
        if (p.marketQuotePrice > 0) cur.marketQuotePrice = p.marketQuotePrice;
        if (p.prevClose > 0) cur.prevClose = p.prevClose;
        if (p.openTime && (!cur.openTime || p.openTime < cur.openTime)) {
          cur.openTime = p.openTime;
        }
        if (p.openPrice > 0 && p.quantity > 0) {
          cur.openNotional += p.quantity * p.openPrice;
          cur.openQty += p.quantity;
        }
        const pClsVal = Math.max(0, Number(p.currentValue || 0));
        cur.classTotals[p.assetClass] = (cur.classTotals[p.assetClass] || 0) + pClsVal;
        if (cur.classTotals[p.assetClass] >= (cur.classTotals[cur.assetClass] || 0)) {
          cur.assetClass = p.assetClass;
        }
        if (p.assetClassOverrideSource === "symbol") {
          cur.assetClassOverrideSource = "symbol";
        } else if (p.assetClassOverrideSource === "acct" && !cur.assetClassOverrideSource) {
          cur.assetClassOverrideSource = "acct";
        }
        if (!cur.accounts.includes(p.accountName)) cur.accounts.push(p.accountName);
        if (p.accountId && !cur.accountIds.includes(p.accountId)) cur.accountIds.push(p.accountId);
      }
      const aggregatedPositions = Array.from(aggMap.values())
        .map((g) => {
          const avgCost = g.quantity ? +(g.costBasis / g.quantity).toFixed(4) : 0;
          const openPrice = g.openQty > 1e-8
            ? +(g.openNotional / g.openQty).toFixed(4)
            : (g.isCoreCash ? (g.lastPrice || 1.0) : (avgCost > 0 ? avgCost : (g.lastPrice || 0)));
          const aggExtPct = g.hasExtQuote
            ? (g.extBaseValue > 0 ? +((g.extGain / g.extBaseValue) * 100).toFixed(2) : g.extChangePct)
            : 0;
          const aggBasisMode = (g.dayBasisBlendedCount > 0 || (g.dayBasisOpenCount > 0 && g.dayBasisPrevCount > 0))
            ? "blended"
            : (g.dayBasisOpenCount > 0 ? "open" : "prev_close");
          const aggBasisPrice = g.quantity > 1e-8 && g.prevCloseValue > 0
            ? +(g.prevCloseValue / g.quantity).toFixed(4)
            : (aggBasisMode === "open" ? openPrice : (g.prevClose || 0));
          return Object.assign(g, {
            accountName: g.accounts.length > 1 ? `${g.accounts.length} Accounts` : (g.accounts[0] || ""),
            avgCost,
            openPrice,
            dayBasisMode: aggBasisMode,
            dayBasisPrice: aggBasisPrice,
            dayBasisValue: g.prevCloseValue,
            extChangePct: aggExtPct,
            dayGainPct: g.costBasis > 0
              ? +((g.dayGain / g.costBasis) * 100).toFixed(2)
              : (g.prevDayValue > 0 ? +((g.dayGain / g.prevDayValue) * 100).toFixed(2) : 0),
            dayGainClosePct: g.prevCloseValue > 0 ? +((g.dayGainClose / g.prevCloseValue) * 100).toFixed(2) : 0,
            totalGainPct: g.costBasis > 0 ? +((g.totalGain / g.costBasis) * 100).toFixed(2) : 0,
            weight: totalNetWorth > 0 ? +((g.currentValue / totalNetWorth) * 100).toFixed(2) : 0,
          });
        })
        .sort((a, b) => b.currentValue - a.currentValue);
      const top5Pct = aggregatedPositions.slice(0, 5).reduce((s, g) => s + g.weight, 0);

      const hasHl247 = (extWeekendCount + extHolidayCount) > 0;
      const ndSession = hasHl247
        ? (extHolidayCount > 0 && extWeekendCount === 0 ? "holiday" : "weekend")
        : ((extPreCount > 0 && extPostCount > 0) ? "mixed" : (extPreCount > 0 ? "pre" : (extPostCount > 0 ? "post" : null)));
      const nextDayEstimate = {
        hasData: extQuotedCount > 0,
        session: ndSession,
        hasHyperliquid: extHyperliquidCount > 0,
        hasCnbc: extCnbcCount > 0,
        preCount: extPreCount,
        postCount: extPostCount,
        weekendCount: extWeekendCount,
        holidayCount: extHolidayCount,
        hyperliquidCount: extHyperliquidCount,
        cnbcCount: extCnbcCount,
        quotedCount: extQuotedCount,
        quotableCount: extQuotableCount,
        quotedTickers: extQuotedTickers.size,
        quotableTickers: extQuotableTickers.size,
        nextTradeDate: extNextTradeDate || null,
        latestExtTime: extLatestTime || null,
        currentNetWorth: totalNetWorth,
        estimatedProfit: extTotalGain,
        estimatedNetWorth: +(totalNetWorth + extTotalGain).toFixed(2),
        estimatedNetWorthPct: totalNetWorth > 0 ? +((extTotalGain / totalNetWorth) * 100).toFixed(2) : 0,
        quotedBaseValue: extQuotedBaseValue,
        estimatedHoldingsPct: extQuotedBaseValue > 0 ? +((extTotalGain / extQuotedBaseValue) * 100).toFixed(2) : 0,
        topMovers: aggregatedPositions
          .filter((g) => g.hasExtQuote)
          .slice()
          .sort((a, b) => Math.abs(b.extGain) - Math.abs(a.extGain) || Math.abs(b.extChangePct) - Math.abs(a.extChangePct))
          .slice(0, 8)
          .map((g) => ({
            symbol: g.symbol,
            extSession: g.extSession,
            extSource: g.extSource || "",
            extProxy: g.extProxy || "",
            extPrice: g.extPrice,
            extBasePrice: g.extBasePrice,
            extChange: g.extChange,
            extChangePct: g.extChangePct,
            extGain: g.extGain,
            quantity: g.quantity,
            currentValue: g.currentValue,
          })),
      };

      // 2. Scoped Monthly Cash Flow (merge pre-aggregated per-account monthly maps — O(accounts * months)!)
      const cfByMonth = new Map();
      for (let i = 0; i < scopedAccounts.length; i++) {
        const am = idx.monthlyCfByAcct.get(scopedAccounts[i].id);
        if (!am) continue;
        for (const [ym, m] of am.entries()) {
          let dst = cfByMonth.get(ym);
          if (!dst) {
            dst = { month: ym, contributions: 0, withdrawals: 0, dividends: 0, interest: 0, capGains: 0, feesTax: 0 };
            cfByMonth.set(ym, dst);
          }
          dst.contributions += m.contributions;
          dst.withdrawals += m.withdrawals;
          dst.dividends += m.dividends;
          dst.interest += m.interest;
          dst.capGains += m.capGains;
          dst.feesTax += m.feesTax;
        }
      }
      const monthlyCashFlowAll = Array.from(cfByMonth.values())
        .sort((a, b) => a.month.localeCompare(b.month))
        .map((m) => ({
          month: m.month,
          contributions: +m.contributions.toFixed(2),
          withdrawals: +m.withdrawals.toFixed(2),
          netContributions: +(m.contributions - m.withdrawals).toFixed(2),
          dividends: +m.dividends.toFixed(2),
          interest: +m.interest.toFixed(2),
          capGains: +m.capGains.toFixed(2),
          feesTax: +m.feesTax.toFixed(2),
          netCashFlow: +(m.contributions - m.withdrawals + m.dividends + m.interest + m.capGains - m.feesTax).toFixed(2),
        }));

      // 3. Build Unified Net Worth Time Series from pre-sorted idx.allBalEvents (zero sorting!)
      const balAcctIds = new Set();
      const filteredEvents = [];
      for (let i = 0; i < idx.allBalEvents.length; i++) {
        const ev = idx.allBalEvents[i];
        const flat = ev.flat;
        let matched = null;
        for (let k = 0; k < flat.length; k += 2) {
          const aid = flat[k];
          if (scopedIds.has(aid)) {
            if (!matched) matched = [];
            matched.push(aid, flat[k + 1]);
            balAcctIds.add(aid);
          }
        }
        if (matched) filteredEvents.push({ date: ev.date, flat: matched });
      }

      // Merge contribution events only from accounts that have balance points
      const netContribByDate = new Map();
      for (let i = 0; i < scopedAccounts.length; i++) {
        const aid = scopedAccounts[i].id;
        if (balAcctIds.size && !balAcctIds.has(aid)) continue;
        const ca = idx.contribByAcct.get(aid);
        if (!ca) continue;
        for (let j = 0; j < ca.length; j++) {
          const c = ca[j];
          netContribByDate.set(c.date, (netContribByDate.get(c.date) || 0) + c.delta);
        }
      }
      const sortedContribs = Array.from(netContribByDate.entries()).sort((a, b) => a[0].localeCompare(b[0]));

      const curBal = {};
      const fullSeries = new Array(filteredEvents.length);
      let runningPeak = 0;
      let cumInvested = null;
      let contribPtr = 0;

      for (let i = 0; i < filteredEvents.length; i++) {
        const ev = filteredEvents[i];
        const d = ev.date;
        const flat = ev.flat;
        for (let k = 0; k < flat.length; k += 2) curBal[flat[k]] = flat[k + 1];

        const byAccount = {};
        const byTax = { taxable: 0, tax_deferred: 0, tax_free: 0, hsa: 0, cash: 0, real_estate: 0, liability: 0, other: 0 };
        const byInstitution = {};
        let total = 0;
        for (let j = 0; j < scopedAccounts.length; j++) {
          const a = scopedAccounts[j];
          const v = curBal[a.id] || 0;
          if (v !== 0) {
            byAccount[a.id] = +v.toFixed(2);
            byTax[a.taxBucket] = +((byTax[a.taxBucket] || 0) + v).toFixed(2);
            const inst = a.institution || "Other";
            byInstitution[inst] = +((byInstitution[inst] || 0) + v).toFixed(2);
            total += v;
          } else {
            byAccount[a.id] = 0;
          }
        }
        total = +total.toFixed(2);
        if (total > runningPeak) runningPeak = total;
        const drawdownPct = runningPeak > 0 ? +(((total - runningPeak) / runningPeak) * 100).toFixed(2) : 0;

        if (cumInvested === null) {
          cumInvested = total;
          while (contribPtr < sortedContribs.length && sortedContribs[contribPtr][0] <= d) contribPtr++;
        } else {
          let deltaContrib = 0;
          while (contribPtr < sortedContribs.length && sortedContribs[contribPtr][0] <= d) {
            deltaContrib += sortedContribs[contribPtr][1];
            contribPtr++;
          }
          cumInvested = +(cumInvested + deltaContrib).toFixed(2);
        }

        const ym = d.slice(0, 7);
        const cf = cfByMonth.get(ym);
        const netFlow = cf ? +(cf.contributions - cf.withdrawals).toFixed(2) : 0;
        const prevPt = i > 0 ? fullSeries[i - 1] : null;
        const dayChange = prevPt ? +(total - prevPt.total).toFixed(2) : null;
        const dayChangePct = (prevPt && Math.abs(prevPt.total) > 0.005)
          ? +((dayChange / Math.abs(prevPt.total)) * 100).toFixed(2)
          : (prevPt ? 0 : null);

        fullSeries[i] = {
          date: d,
          total,
          dayChange,
          dayChangePct,
          prevDate: prevPt ? prevPt.date : null,
          investedCapital: cumInvested,
          marketGain: +(total - cumInvested).toFixed(2),
          drawdownPct,
          netFlow,
          byAccount,
          byTax,
          byInstitution,
        };
      }

      // Apply timeframe filter
      const lastDate = fullSeries.length ? fullSeries[fullSeries.length - 1].date : todayIso();
      const cutoff = cutoffDateForTimeframe(lastDate, timeframe);
      let series = cutoff ? fullSeries.filter((p) => p.date >= cutoff) : fullSeries;
      if (series.length < 2 && fullSeries.length >= 2) {
        series = fullSeries.slice(-2);
      }

      let winPeak = 0;
      series = series.map((pt) => {
        if (pt.total > winPeak) winPeak = pt.total;
        return Object.assign({}, pt, {
          winDrawdownPct: winPeak > 0 ? +(((pt.total - winPeak) / winPeak) * 100).toFixed(2) : 0,
        });
      });

      const periodStartVal = series.length ? series[0].total : totalNetWorth;
      const periodEndVal = series.length ? series[series.length - 1].total : totalNetWorth;
      const periodDelta = +(periodEndVal - periodStartVal).toFixed(2);
      const periodPct = periodStartVal > 0 ? +((periodDelta / periodStartVal) * 100).toFixed(2) : 0;
      const periodDays = series.length >= 2 ? Math.max(1, (isoToMs(series[series.length - 1].date) - isoToMs(series[0].date)) / 86400000) : 0;
      const periodCagr = (periodStartVal > 0 && periodEndVal > 0 && periodDays >= 180)
        ? +((Math.pow(periodEndVal / periodStartVal, 365.25 / periodDays) - 1) * 100).toFixed(2)
        : null;

      // Single reverse scan for scoped timeframe txIndices + empowerCategory counts (zero object copies!)
      const txs = (vault && vault.transactions) || [];
      const isAllScope = sc.kind === "all";
      const txIdxList = [];
      const empowerCatCounts = new Map();
      for (let i = txs.length - 1; i >= 0; i--) {
        const tx = txs[i];
        if (!isAllScope && !scopedIds.has(tx.accountId)) continue;
        if (cutoff && tx.date < cutoff) continue;
        txIdxList.push(i);
        if (tx.empowerCategory) {
          empowerCatCounts.set(tx.empowerCategory, (empowerCatCounts.get(tx.empowerCategory) || 0) + 1);
        }
      }
      const txIndices = Int32Array.from(txIdxList);
      const empowerCategories = Array.from(empowerCatCounts.entries())
        .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
        .map(([name, count]) => ({ name, count }));

      const tfMonthlyCf = cutoff ? monthlyCashFlowAll.filter((m) => `${m.month}-31` >= cutoff) : monthlyCashFlowAll;
      const aggScopeIds = (sc.kind === "bucket" || sc.kind === "trading_bucket") ? new Set(allAccounts.map((a) => a.id)) : scopedIds;

      // Month-start portfolio balance lookup for Monthly P&L (%) — uses prior month-end close
      // (or earliest point in the first covered month), falling back to closed trade cost basis for pre-history months.
      const buildMonthBalLookup = (pts) => {
        if (!Array.isArray(pts) || !pts.length) return null;
        const firstYm = pts[0].date.slice(0, 7);
        const firstInYm = new Map();
        const lastInYm = new Map();
        for (let i = 0; i < pts.length; i++) {
          const p = pts[i];
          const ym = p.date.slice(0, 7);
          if (!firstInYm.has(ym)) firstInYm.set(ym, p.total);
          lastInYm.set(ym, p.total);
        }
        const yms = Array.from(lastInYm.keys()).sort();
        return (ym) => {
          if (!ym || ym < firstYm) return 0;
          let prevBal = 0;
          for (let i = yms.length - 1; i >= 0; i--) {
            if (yms[i] < ym) {
              prevBal = lastInYm.get(yms[i]) || 0;
              break;
            }
          }
          if (prevBal > 0) return +prevBal.toFixed(2);
          const firstBal = firstInYm.get(ym) || 0;
          return firstBal > 0 ? +firstBal.toFixed(2) : 0;
        };
      };
      const scopedMonthBalLookup = buildMonthBalLookup(fullSeries);
      let aggMonthBalLookup = scopedMonthBalLookup;
      if (aggScopeIds !== scopedIds && idx.allBalEvents && idx.allBalEvents.length) {
        const allCur = {};
        const allPts = new Array(idx.allBalEvents.length);
        for (let i = 0; i < idx.allBalEvents.length; i++) {
          const ev = idx.allBalEvents[i];
          const flat = ev.flat;
          for (let k = 0; k < flat.length; k += 2) allCur[flat[k]] = flat[k + 1];
          let tot = 0;
          for (let j = 0; j < allAccounts.length; j++) tot += (allCur[allAccounts[j].id] || 0);
          allPts[i] = { date: ev.date, total: +tot.toFixed(2) };
        }
        aggMonthBalLookup = buildMonthBalLookup(allPts);
      }

      const trading = computeFifoTradingFromIndices(
        txs, idx.tradeIndices, scopedIds, cutoff, (vault && vault.orders) || [], totalNetWorth, aggScopeIds, accountById, idx.interestIndices, scopedMonthBalLookup, aggMonthBalLookup
      );
      const spendCatCfg = makeSpendCategoryConfig(vault && vault.settings);
      const spendingIncome = computeSpendingIncome(txs, txIndices, accountById, scopedAccounts, spendCatCfg);

      // 3b. Timeframe-independent Trailing 12-Month (Past Year) summary for Retirement Plan estimation
      const cutoff1Y = cutoffDateForTimeframe(lastDate, "1Y");
      const txIdx1YList = [];
      let hasPre1YBankTx = false;
      let earliestBankTx1Y = "";
      for (let i = txs.length - 1; i >= 0; i--) {
        const tx = txs[i];
        if (!isAllScope && !scopedIds.has(tx.accountId)) continue;
        const d = tx.date || "";
        if (!d || d > lastDate) continue;
        const acct = accountById[tx.accountId];
        if (d < cutoff1Y) {
          if (acct && isBankOrCardAcct(acct) && !tx.isSweep) hasPre1YBankTx = true;
          continue;
        }
        txIdx1YList.push(i);
        if (acct && isBankOrCardAcct(acct) && !tx.isSweep) {
          if (!earliestBankTx1Y || d < earliestBankTx1Y) earliestBankTx1Y = d;
        }
      }
      const sp1Y = computeSpendingIncome(txs, Int32Array.from(txIdx1YList), accountById, scopedAccounts, spendCatCfg);
      let spendMonthsCovered = 0;
      if (sp1Y.summary.txCount > 0) {
        if (hasPre1YBankTx || sp1Y.monthly.length >= 11) {
          spendMonthsCovered = 12;
        } else if (earliestBankTx1Y) {
          const spanD = Math.max(30, (isoToMs(lastDate) - isoToMs(earliestBankTx1Y)) / 86400000 + 1);
          spendMonthsCovered = Math.min(12, Math.max(1, spanD / 30.4375));
        } else {
          spendMonthsCovered = Math.min(12, Math.max(1, sp1Y.monthly.length));
        }
      }
      const spScale = spendMonthsCovered > 0 ? (12 / spendMonthsCovered) : 1;
      const annualSpending = sp1Y.summary.totalSpending > 0 ? Math.round(sp1Y.summary.totalSpending * spScale) : null;
      const annualBankIncome = sp1Y.summary.totalIncome > 0 ? Math.round(sp1Y.summary.totalIncome * spScale) : null;
      const missingBankTxAccounts = (sp1Y.bankCardInstitutions || []).filter((inst) => inst.txCount === 0).length;

      // Trailing 12M investment/retirement contributions & portfolio yield (from pre-aggregated monthly maps)
      const cut1YYm = cutoff1Y.slice(0, 7);
      const endYm = lastDate.slice(0, 7);
      const cfMonthsSeen = new Set();
      let invGrossContrib1Y = 0;
      let invNetContrib1Y = 0;
      let allGrossContrib1Y = 0;
      let nonBankYield1Y = 0;
      let allYield1Y = 0;
      for (let i = 0; i < scopedAccounts.length; i++) {
        const a = scopedAccounts[i];
        const isBk = isBankOrCardAcct(a);
        const am = idx.monthlyCfByAcct.get(a.id);
        if (!am) continue;
        for (const [ym, m] of am.entries()) {
          if (ym <= cut1YYm || ym > endYm) continue;
          cfMonthsSeen.add(ym);
          const yld = (m.dividends || 0) + (m.interest || 0) + (m.capGains || 0);
          allGrossContrib1Y += (m.contributions || 0);
          allYield1Y += yld;
          if (!isBk) {
            invGrossContrib1Y += (m.contributions || 0);
            invNetContrib1Y += ((m.contributions || 0) - (m.withdrawals || 0));
            nonBankYield1Y += yld;
          }
        }
      }
      const cfSpanMonths = cfMonthsSeen.size > 0
        ? (monthlyCashFlowAll.some((m) => m.month <= cut1YYm) || cfMonthsSeen.size >= 11 ? 12 : Math.min(12, Math.max(1, cfMonthsSeen.size)))
        : 0;
      const cfScale = cfSpanMonths > 0 ? (12 / cfSpanMonths) : 1;
      const annualInvGrossContrib = invGrossContrib1Y > 0 ? Math.round(invGrossContrib1Y * cfScale) : 0;
      const annualInvNetContrib = invNetContrib1Y > 0 ? Math.round(invNetContrib1Y * cfScale) : 0;
      const annualAllGrossContrib = allGrossContrib1Y > 0 ? Math.round(allGrossContrib1Y * cfScale) : 0;
      const annualNonBankYield = nonBankYield1Y > 0 ? Math.round(nonBankYield1Y * cfScale) : 0;
      const annualPortfolioYield = allYield1Y > 0 ? Math.round(allYield1Y * cfScale) : 0;
      const annualIncome = (annualBankIncome && annualBankIncome > 0)
        ? Math.round(annualBankIncome + annualNonBankYield)
        : (annualPortfolioYield > 0 ? annualPortfolioYield : null);

      // Trailing 12M cash-flow-adjusted portfolio return (Modified Dietz) & realized volatility
      let s1Y = fullSeries.filter((p) => p.date >= cutoff1Y);
      if (s1Y.length < 2 && fullSeries.length >= 2) s1Y = fullSeries;
      let yearlyReturnPct = null;
      let volatilityPct = null;
      let returnSpanDays = 0;
      if (s1Y.length >= 2) {
        const p0 = s1Y[0];
        const pN = s1Y[s1Y.length - 1];
        returnSpanDays = Math.max(1, Math.round((isoToMs(pN.date) - isoToMs(p0.date)) / 86400000));
        if (returnSpanDays >= 60 && p0.total > 0 && pN.total > 0) {
          const deltaGain = pN.marketGain - p0.marketGain;
          const netNewCap = pN.investedCapital - p0.investedCapital;
          const avgCap = p0.total + 0.5 * netNewCap;
          const rawRet = (avgCap > Math.max(1000, p0.total * 0.25))
            ? (deltaGain / avgCap)
            : ((pN.total - p0.total) / p0.total);
          if (returnSpanDays >= 350) {
            yearlyReturnPct = +(rawRet * 100).toFixed(2);
          } else if (rawRet > -0.95) {
            yearlyReturnPct = +((Math.pow(1 + rawRet, 365.25 / returnSpanDays) - 1) * 100).toFixed(2);
          }

          // Sample at ~weekly steps (or native monthly steps) to compute annualized volatility
          const sampled = [s1Y[0]];
          let prevMs = isoToMs(s1Y[0].date);
          const minGapMs = (s1Y.length > 40) ? (6 * 86400000) : 0;
          for (let i = 1; i < s1Y.length; i++) {
            const ms = isoToMs(s1Y[i].date);
            if (ms - prevMs >= minGapMs || i === s1Y.length - 1) {
              sampled.push(s1Y[i]);
              prevMs = ms;
            }
          }
          const stepRets = [];
          for (let i = 1; i < sampled.length; i++) {
            const a = sampled[i - 1];
            const b = sampled[i];
            if (a.total <= 1000) continue;
            const flow = b.investedCapital - a.investedCapital;
            const r = ((b.total - a.total) - flow) / a.total;
            if (Number.isFinite(r) && Math.abs(r) <= 0.35) stepRets.push(r);
          }
          if (stepRets.length >= 4) {
            const mean = stepRets.reduce((acc, v) => acc + v, 0) / stepRets.length;
            const varSum = stepRets.reduce((acc, v) => acc + (v - mean) * (v - mean), 0);
            const sd = Math.sqrt(varSum / Math.max(1, stepRets.length - 1));
            const avgStepDays = Math.max(1, returnSpanDays / Math.max(1, sampled.length - 1));
            volatilityPct = +(sd * Math.sqrt(365.25 / avgStepDays) * 100).toFixed(1);
          }
        }
      }

      const trailingYear = {
        asOf: lastDate,
        cutoffDate: cutoff1Y,
        spendMonthsCovered: +spendMonthsCovered.toFixed(1),
        cfMonthsCovered: cfSpanMonths,
        returnSpanDays,
        annualIncome,
        annualBankIncome,
        annualSpending,
        annualPortfolioYield,
        annualInvNetContrib,
        annualInvGrossContrib,
        annualAllGrossContrib,
        missingBankTxAccounts,
        yearlyReturnPct,
        volatilityPct,
      };

      const totalDividends = +tfMonthlyCf.reduce((s, m) => s + m.dividends + m.capGains, 0).toFixed(2);
      const totalInterest = +tfMonthlyCf.reduce((s, m) => s + m.interest, 0).toFixed(2);
      const totalIncome = +(totalDividends + totalInterest).toFixed(2);
      const totalContrib = +tfMonthlyCf.reduce((s, m) => s + m.contributions, 0).toFixed(2);
      const totalWithdraw = +tfMonthlyCf.reduce((s, m) => s + m.withdrawals, 0).toFixed(2);
      const totalFeesTax = +tfMonthlyCf.reduce((s, m) => s + m.feesTax, 0).toFixed(2);

      // 4. Allocations
      const buildAlloc = (entries) => {
        const tot = entries.reduce((s, e) => s + Math.max(0, e.value), 0);
        return entries
          .filter((e) => e.value > 0.01)
          .sort((a, b) => b.value - a.value)
          .map((e) => Object.assign(e, { pct: tot > 0 ? +((e.value / tot) * 100).toFixed(2) : 0 }));
      };

      const byClassMap = new Map();
      const posAcctIds = new Set();
      for (const p of positions) {
        posAcctIds.add(p.accountId);
        byClassMap.set(p.assetClass, (byClassMap.get(p.assetClass) || 0) + Math.max(0, p.currentValue));
      }
      for (const a of scopedAccounts) {
        if (posAcctIds.has(a.id) || !(a.currentValue > 0)) continue;
        if (a.taxBucket === "real_estate") {
          byClassMap.set("Real Estate", (byClassMap.get("Real Estate") || 0) + a.currentValue);
        } else if (a.taxBucket === "fixed_asset") {
          byClassMap.set("Vehicles & Property", (byClassMap.get("Vehicles & Property") || 0) + a.currentValue);
        }
      }
      const allocByClass = buildAlloc(Array.from(byClassMap.entries()).map(([k, v]) => ({
        key: k, label: k, value: +v.toFixed(2), color: assetClassColor(k),
      })));

      const byBucketMap = new Map();
      for (const a of scopedAccounts) {
        byBucketMap.set(a.taxBucket, (byBucketMap.get(a.taxBucket) || 0) + Math.max(0, a.currentValue || 0));
      }
      const allocByBucket = buildAlloc(Array.from(byBucketMap.entries()).map(([k, v]) => ({
        key: k,
        label: (TAX_BUCKET_META[k] || TAX_BUCKET_META.other).short,
        value: +v.toFixed(2),
        color: (TAX_BUCKET_META[k] || TAX_BUCKET_META.other).color,
      })));

      const byInstMap = new Map();
      for (const a of scopedAccounts) {
        const inst = a.institution || "Other";
        byInstMap.set(inst, (byInstMap.get(inst) || 0) + Math.max(0, a.currentValue || 0));
      }
      const allocByInstitution = buildAlloc(Array.from(byInstMap.entries()).map(([k, v]) => ({
        key: k,
        label: k,
        value: +v.toFixed(2),
        color: institutionColor(k),
      })));

      const allocByAccount = buildAlloc(scopedAccounts.map((a) => ({
        key: a.id, label: a.name, value: +(a.currentValue || 0).toFixed(2), color: a.color,
      })));

      // 5. Flow & Network Topology
      const flowTopology = buildFlowTopology(scopedAccounts, positions, aggregatedPositions, series, totalContrib, totalWithdraw, totalIncome, cashDeltaByAcct);

      // 6. Scoped Statements
      const statements = ((vault && vault.statements) || []).map((st) => {
        if (isAllScope) return st;
        const filtAccts = (st.accounts || []).filter((a) => scopedIds.has(a.accountId));
        if (!filtAccts.length) return null;
        return Object.assign({}, st, {
          accounts: filtAccts,
          beginningValue: +filtAccts.reduce((s, a) => s + (a.beginningValue || 0), 0).toFixed(2),
          additions: +filtAccts.reduce((s, a) => s + (a.additions || 0), 0).toFixed(2),
          withdrawals: +filtAccts.reduce((s, a) => s + (a.withdrawals || 0), 0).toFixed(2),
          changeInValue: +filtAccts.reduce((s, a) => s + (a.changeInValue || 0), 0).toFixed(2),
          endingValue: +filtAccts.reduce((s, a) => s + (a.endingValue || 0), 0).toFixed(2),
        });
      }).filter(Boolean);

      const prevTotal = totalNetWorth - totalDayGain;
      const dayPct = prevTotal > 0 ? +((totalDayGain / prevTotal) * 100).toFixed(2) : 0;
      const unrealizedPct = totalCostBasis > 0 ? +((totalUnrealized / totalCostBasis) * 100).toFixed(2) : 0;
      const cashPct = totalNetWorth > 0 ? +((totalCash / totalNetWorth) * 100).toFixed(1) : 0;

      return {
        allAccounts,
        scopedAccounts,
        accountById,
        institutions,
        perAcctSpark,
        positions,
        aggregatedPositions,
        nextDayEstimate,
        top5Pct: +top5Pct.toFixed(1),
        series,
        fullSeries,
        kpis: {
          totalNetWorth,
          asOf,
          accountCount: scopedAccounts.length,
          valuedAccountCount: valuedCount,
          activityOnlyCount: scopedAccounts.length - valuedCount,
          dayGain: totalDayGain,
          dayPct,
          dayPrevDate: dayPrevDate || null,
          holdingsDayGain: totalHoldingsDayGain,
          nonHoldingsDayGain,
          periodDelta,
          periodPct,
          periodCagr,
          unrealized: totalUnrealized,
          unrealizedPct,
          costBasis: totalCostBasis,
          realizedPlusIncome: +(trading.totalRealizedPnl + totalIncome).toFixed(2),
          realizedPnl: trading.totalRealizedPnl,
          totalIncome,
          totalDividends,
          totalInterest,
          totalCash,
          cashPct,
          totalContrib,
          totalWithdraw,
          netContrib: +(totalContrib - totalWithdraw).toFixed(2),
          totalFeesTax,
        },
        allocation: {
          assetClass: allocByClass,
          taxBucket: allocByBucket,
          institution: allocByInstitution,
          account: allocByAccount,
        },
        trading,
        spendingIncome,
        trailingYear,
        txIndices,
        txCount: txIndices.length,
        empowerCategories,
        monthlyCashFlow: tfMonthlyCf,
        statements,
        flowTopology,
      };
    }

    function computeCustomNetWorthSeries(idx, opts) {
      const { allAccounts, accountById } = idx;
      const o = opts || {};
      const isCustomAccounts = Array.isArray(o.accountIds);
      let selectedAccounts;
      if (isCustomAccounts) {
        const want = new Set(o.accountIds);
        selectedAccounts = allAccounts.filter((a) => want.has(a.id));
      } else {
        const sc = o.fallbackScope || { kind: "all", value: "all" };
        if (sc.kind === "institution") {
          const target = normalizeInstitutionName(sc.value, "Other");
          selectedAccounts = allAccounts.filter((a) => a.institution === target);
        } else if (sc.kind === "bucket") {
          selectedAccounts = allAccounts.filter((a) => a.taxBucket === sc.value);
        } else if (sc.kind === "trading_bucket") {
          selectedAccounts = allAccounts.filter((a) => normTradingTaxBucket(a.taxBucket) === sc.value);
        } else if (sc.kind === "account") {
          const one = accountById[sc.value];
          selectedAccounts = one ? [one] : [];
        } else {
          selectedAccounts = allAccounts;
        }
      }

      const mode = String(o.periodMode || "GLOBAL").toUpperCase();
      const isCustomPeriod = mode !== "GLOBAL";
      const allDates = idx.allBalEvents || [];
      const globalMinDate = allDates.length ? allDates[0].date : "";
      const globalMaxDate = allDates.length ? allDates[allDates.length - 1].date : "";

      if (!selectedAccounts.length) {
        return {
          series: [],
          accounts: [],
          allAccounts,
          minDate: globalMinDate,
          maxDate: globalMaxDate,
          activeStart: o.startDate || globalMinDate,
          activeEnd: o.endDate || globalMaxDate,
          periodDelta: 0,
          periodPct: 0,
          periodDays: 0,
          periodCagr: null,
          currentTotal: 0,
          isCustomAccounts,
          isCustomPeriod,
          periodMode: mode,
        };
      }

      const selectedIds = new Set(selectedAccounts.map((a) => a.id));
      const currentTotal = +selectedAccounts.reduce((s, a) => s + (a.currentValue || 0), 0).toFixed(2);

      // Merge monthly cash flow for selected accounts
      const cfByMonth = new Map();
      for (let i = 0; i < selectedAccounts.length; i++) {
        const am = idx.monthlyCfByAcct.get(selectedAccounts[i].id);
        if (!am) continue;
        for (const [ym, m] of am.entries()) {
          let dst = cfByMonth.get(ym);
          if (!dst) {
            dst = { contributions: 0, withdrawals: 0 };
            cfByMonth.set(ym, dst);
          }
          dst.contributions += m.contributions;
          dst.withdrawals += m.withdrawals;
        }
      }

      // Build unified balance events for selected accounts
      const balAcctIds = new Set();
      const filteredEvents = [];
      for (let i = 0; i < allDates.length; i++) {
        const ev = allDates[i];
        const flat = ev.flat;
        let matched = null;
        for (let k = 0; k < flat.length; k += 2) {
          const aid = flat[k];
          if (selectedIds.has(aid)) {
            if (!matched) matched = [];
            matched.push(aid, flat[k + 1]);
            balAcctIds.add(aid);
          }
        }
        if (matched) filteredEvents.push({ date: ev.date, flat: matched });
      }

      const netContribByDate = new Map();
      for (let i = 0; i < selectedAccounts.length; i++) {
        const aid = selectedAccounts[i].id;
        if (balAcctIds.size && !balAcctIds.has(aid)) continue;
        const ca = idx.contribByAcct.get(aid);
        if (!ca) continue;
        for (let j = 0; j < ca.length; j++) {
          const c = ca[j];
          netContribByDate.set(c.date, (netContribByDate.get(c.date) || 0) + c.delta);
        }
      }
      const sortedContribs = Array.from(netContribByDate.entries()).sort((a, b) => a[0].localeCompare(b[0]));

      const curBal = {};
      const fullSeries = new Array(filteredEvents.length);
      let runningPeak = 0;
      let cumInvested = null;
      let contribPtr = 0;

      for (let i = 0; i < filteredEvents.length; i++) {
        const ev = filteredEvents[i];
        const d = ev.date;
        const flat = ev.flat;
        for (let k = 0; k < flat.length; k += 2) curBal[flat[k]] = flat[k + 1];

        const byAccount = {};
        const byTax = { taxable: 0, tax_deferred: 0, tax_free: 0, hsa: 0, cash: 0, real_estate: 0, fixed_asset: 0, liability: 0, other: 0 };
        const byInstitution = {};
        let total = 0;
        for (let j = 0; j < selectedAccounts.length; j++) {
          const a = selectedAccounts[j];
          const v = curBal[a.id] || 0;
          if (v !== 0) {
            byAccount[a.id] = +v.toFixed(2);
            byTax[a.taxBucket] = +((byTax[a.taxBucket] || 0) + v).toFixed(2);
            const inst = a.institution || "Other";
            byInstitution[inst] = +((byInstitution[inst] || 0) + v).toFixed(2);
            total += v;
          } else {
            byAccount[a.id] = 0;
          }
        }
        total = +total.toFixed(2);
        if (total > runningPeak) runningPeak = total;
        const drawdownPct = runningPeak > 0 ? +(((total - runningPeak) / runningPeak) * 100).toFixed(2) : 0;

        if (cumInvested === null) {
          cumInvested = total;
          while (contribPtr < sortedContribs.length && sortedContribs[contribPtr][0] <= d) contribPtr++;
        } else {
          let deltaContrib = 0;
          while (contribPtr < sortedContribs.length && sortedContribs[contribPtr][0] <= d) {
            deltaContrib += sortedContribs[contribPtr][1];
            contribPtr++;
          }
          cumInvested = +(cumInvested + deltaContrib).toFixed(2);
        }

        const ym = d.slice(0, 7);
        const cf = cfByMonth.get(ym);
        const netFlow = cf ? +(cf.contributions - cf.withdrawals).toFixed(2) : 0;
        const prevPt = i > 0 ? fullSeries[i - 1] : null;
        const dayChange = prevPt ? +(total - prevPt.total).toFixed(2) : null;
        const dayChangePct = (prevPt && Math.abs(prevPt.total) > 0.005)
          ? +((dayChange / Math.abs(prevPt.total)) * 100).toFixed(2)
          : (prevPt ? 0 : null);

        fullSeries[i] = {
          date: d,
          total,
          dayChange,
          dayChangePct,
          prevDate: prevPt ? prevPt.date : null,
          investedCapital: cumInvested,
          marketGain: +(total - cumInvested).toFixed(2),
          drawdownPct,
          netFlow,
          byAccount,
          byTax,
          byInstitution,
        };
      }

      const minDate = fullSeries.length ? fullSeries[0].date : globalMinDate;
      const maxDate = fullSeries.length ? fullSeries[fullSeries.length - 1].date : globalMaxDate;
      let series;
      let effStart = "";
      let effEnd = "";
      if (mode === "CUSTOM") {
        effStart = (o.startDate && /^\d{4}-\d{2}-\d{2}$/.test(o.startDate)) ? o.startDate : minDate;
        effEnd = (o.endDate && /^\d{4}-\d{2}-\d{2}$/.test(o.endDate)) ? o.endDate : maxDate;
        if (effStart && effEnd && effStart > effEnd) {
          const tmp = effStart;
          effStart = effEnd;
          effEnd = tmp;
        }
        series = fullSeries.filter((p) => (!effStart || p.date >= effStart) && (!effEnd || p.date <= effEnd));
      } else {
        const effTf = mode === "GLOBAL" ? (o.fallbackTimeframe || "ALL") : mode;
        const cutoff = cutoffDateForTimeframe(maxDate || todayIso(), effTf);
        series = cutoff ? fullSeries.filter((p) => p.date >= cutoff) : fullSeries;
        if (series.length < 2 && fullSeries.length >= 2) {
          series = fullSeries.slice(-2);
        }
        effStart = series.length ? series[0].date : minDate;
        effEnd = series.length ? series[series.length - 1].date : maxDate;
      }

      let winPeak = 0;
      series = series.map((pt) => {
        if (pt.total > winPeak) winPeak = pt.total;
        return Object.assign({}, pt, {
          winDrawdownPct: winPeak > 0 ? +(((pt.total - winPeak) / winPeak) * 100).toFixed(2) : 0,
        });
      });

      const periodStartVal = series.length ? series[0].total : currentTotal;
      const periodEndVal = series.length ? series[series.length - 1].total : currentTotal;
      const periodDelta = +(periodEndVal - periodStartVal).toFixed(2);
      const periodPct = Math.abs(periodStartVal) > 0.005 ? +((periodDelta / Math.abs(periodStartVal)) * 100).toFixed(2) : 0;
      const periodDays = series.length >= 2
        ? Math.max(1, (isoToMs(series[series.length - 1].date) - isoToMs(series[0].date)) / 86400000)
        : 0;
      const periodCagr = (periodStartVal > 0 && periodEndVal > 0 && periodDays >= 180)
        ? +((Math.pow(periodEndVal / periodStartVal, 365.25 / periodDays) - 1) * 100).toFixed(2)
        : null;

      return {
        series,
        accounts: selectedAccounts,
        allAccounts,
        minDate,
        maxDate,
        activeStart: series.length ? series[0].date : effStart,
        activeEnd: series.length ? series[series.length - 1].date : effEnd,
        periodDelta,
        periodPct,
        periodDays,
        periodCagr,
        currentTotal,
        isCustomAccounts,
        isCustomPeriod,
        periodMode: mode,
      };
    }

    return {
      buildVaultIndex,
      computeAnalyticsWithIndex,
      computeCustomNetWorthSeries,
      classifySpendRole,
      txOverrideKey,
      merchantSimilarityKey,
      normalizeCategoryRulePattern,
      compileCategoryRules,
      makeSpendCategoryConfig,
      txMatchesRulePattern,
      analyzeSpendingIntelligence,
      resolveHoldingAssetClass,
    };
  }

  // Instantiate main-thread kernel
  const MAIN_KERNEL = createAnalyticsKernel({
    TAX_BUCKET_META,
    MONEY_MARKET_SET,
    normalizeInstitutionName,
    institutionColor,
    institutionShort,
    assetClassColor,
    accountColor,
    spendingCategoryColor,
    INCOME_CATEGORIES,
    TRANSFER_CATEGORY,
    isoToMs,
    pad2,
    todayIso,
  });

  // Attach lazy cached `derived.transactions` getter backed by compact zero-copy `txIndices`
  function attachLazyTransactions(derived, vault) {
    if (!derived || Object.prototype.hasOwnProperty.call(derived, "transactions")) return derived;
    let materialized = null;
    Object.defineProperty(derived, "transactions", {
      enumerable: true,
      configurable: true,
      get() {
        if (materialized) return materialized;
        const txs = (vault && vault.transactions) || [];
        const indices = derived.txIndices || [];
        const n = indices.length;
        const out = new Array(n);
        for (let i = 0; i < n; i++) out[i] = txs[indices[i]];
        materialized = out;
        return out;
      },
    });
    return derived;
  }

  // --- Multi-Threaded Inline Blob Web Worker + LRU Analytics Cache ---
  const AnalyticsEngine = (() => {
    const MAX_CACHE = 24;
    const cache = new Map(); // cacheKey -> derived
    const nwCache = new Map(); // custom NW trajectory cacheKey -> result
    let mainIndexSeq = -1;
    let mainIndex = null;

    let worker = null;
    let workerFailed = false;
    let workerVaultSeq = -1;
    let nextReqId = 1;
    let latestActiveReqId = 0;
    const pendingCallbacks = new Map(); // reqId -> { onDone, vault, vaultSeq, cacheKey, warm }
    let warmTimer = null;

    const stats = {
      workerReady: false,
      cacheHits: 0,
      cacheMisses: 0,
      workerComputes: 0,
      syncComputes: 0,
      lastComputeMs: 0,
    };

    function makeKey(vaultSeq, scope, timeframe) {
      const sc = scope || { kind: "all", value: "all" };
      return `${vaultSeq}|${sc.kind}:${sc.value}|${timeframe || "ALL"}`;
    }

    function cacheGet(key) {
      if (!cache.has(key)) return null;
      const val = cache.get(key);
      // LRU refresh
      cache.delete(key);
      cache.set(key, val);
      return val;
    }

    function cacheSet(key, val) {
      if (cache.has(key)) cache.delete(key);
      cache.set(key, val);
      while (cache.size > MAX_CACHE) {
        const oldest = cache.keys().next().value;
        cache.delete(oldest);
      }
    }

    function clearCacheForNewVault() {
      cache.clear();
      nwCache.clear();
      mainIndex = null;
      mainIndexSeq = -1;
      if (warmTimer) {
        clearTimeout(warmTimer);
        warmTimer = null;
      }
    }

    function ensureWorker() {
      if (worker || workerFailed) return worker;
      if (typeof Worker === "undefined" || typeof Blob === "undefined" || typeof URL === "undefined") {
        workerFailed = true;
        return null;
      }
      try {
        const workerSrc = `
          "use strict";
          const TAX_BUCKET_META = ${JSON.stringify(TAX_BUCKET_META)};
          const INSTITUTION_META = ${JSON.stringify(INSTITUTION_META)};
          const ASSET_CLASS_COLORS = ${JSON.stringify(ASSET_CLASS_COLORS)};
          const SPENDING_CATEGORY_COLORS = ${JSON.stringify(SPENDING_CATEGORY_COLORS)};
          const INCOME_CATEGORIES = ${JSON.stringify(INCOME_CATEGORIES)};
          const TRANSFER_CATEGORY = ${JSON.stringify(TRANSFER_CATEGORY)};
          const SERIES_PALETTE = ${JSON.stringify(SERIES_PALETTE)};
          const MONEY_MARKET_SET = new Set(${JSON.stringify(Array.from(MONEY_MARKET_SET))});
          ${normalizeInstitutionName.toString()}
          ${institutionColor.toString()}
          ${institutionShort.toString()}
          ${assetClassColor.toString()}
          ${accountColor.toString()}
          ${spendingCategoryColor.toString()}
          ${pad2.toString()}
          ${todayIso.toString()}
          ${isoToMs.toString()}
          ${createAnalyticsKernel.toString()}
          const KERNEL = createAnalyticsKernel({
            TAX_BUCKET_META, MONEY_MARKET_SET, normalizeInstitutionName,
            institutionColor, institutionShort, assetClassColor, accountColor,
            spendingCategoryColor, INCOME_CATEGORIES, TRANSFER_CATEGORY,
            isoToMs, pad2, todayIso,
          });
          let curVaultSeq = -1;
          let curVault = null;
          let curIndex = null;
          self.onmessage = function(ev) {
            const msg = ev.data;
            if (!msg) return;
            try {
              if (msg.type === "setVault") {
                curVaultSeq = msg.vaultSeq;
                curVault = msg.vault;
                curIndex = KERNEL.buildVaultIndex(curVault);
                return;
              }
              if (msg.type === "compute") {
                if (msg.vaultSeq !== curVaultSeq || !curVault || !curIndex) {
                  self.postMessage({ type: "stale", reqId: msg.reqId });
                  return;
                }
                const t0 = performance.now();
                const derived = KERNEL.computeAnalyticsWithIndex(curVault, curIndex, msg.scope, msg.timeframe);
                const computeMs = +(performance.now() - t0).toFixed(2);
                const txIndices = derived.txIndices;
                const transfer = [];
                if (txIndices && txIndices.buffer) transfer.push(txIndices.buffer);
                if (derived.spendingIncome && derived.spendingIncome.spendRowIndices && derived.spendingIncome.spendRowIndices.buffer) {
                  transfer.push(derived.spendingIncome.spendRowIndices.buffer);
                }
                if (derived.spendingIncome && derived.spendingIncome.transferRowIndices && derived.spendingIncome.transferRowIndices.buffer) {
                  transfer.push(derived.spendingIncome.transferRowIndices.buffer);
                }
                self.postMessage({
                  type: "result",
                  reqId: msg.reqId,
                  vaultSeq: msg.vaultSeq,
                  cacheKey: msg.cacheKey,
                  derived,
                  warm: Boolean(msg.warm),
                  computeMs,
                }, transfer);
              }
            } catch (err) {
              self.postMessage({ type: "error", reqId: msg.reqId, message: String(err && err.message || err) });
            }
          };
        `;
        const blob = new Blob([workerSrc], { type: "application/javascript" });
        const blobUrl = URL.createObjectURL(blob);
        const w = new Worker(blobUrl);
        URL.revokeObjectURL(blobUrl);

        w.onmessage = (ev) => {
          const msg = ev.data;
          if (!msg) return;
          const entry = pendingCallbacks.get(msg.reqId);
          pendingCallbacks.delete(msg.reqId);
          if (!entry) return;

          if (msg.type === "result" && msg.derived) {
            stats.workerComputes++;
            stats.lastComputeMs = msg.computeMs || 0;
            const hydrated = attachLazyTransactions(msg.derived, entry.vault);
            if (entry.vaultSeq === APP.vaultSeq) {
              cacheSet(entry.cacheKey, hydrated);
            }
            if (!entry.warm && msg.reqId === latestActiveReqId && typeof entry.onDone === "function") {
              entry.onDone(hydrated, { fromCache: false, fromWorker: true, computeMs: msg.computeMs });
            }
          } else if (msg.type === "error" || msg.type === "stale") {
            if (!entry.warm && msg.reqId === latestActiveReqId && typeof entry.onDone === "function") {
              const fallback = computeSync(entry.vault, entry.vaultSeq, entry.scope, entry.timeframe);
              entry.onDone(fallback, { fromCache: false, fromWorker: false });
            }
          }
        };

        w.onerror = () => {
          workerFailed = true;
          stats.workerReady = false;
          try { w.terminate(); } catch (_) {}
          worker = null;
          // Flush any active pending request on main thread seamlessly
          for (const [rid, entry] of pendingCallbacks.entries()) {
            pendingCallbacks.delete(rid);
            if (!entry.warm && rid === latestActiveReqId && typeof entry.onDone === "function") {
              const fallback = computeSync(entry.vault, entry.vaultSeq, entry.scope, entry.timeframe);
              entry.onDone(fallback, { fromCache: false, fromWorker: false });
            }
          }
        };

        worker = w;
        stats.workerReady = true;
        return worker;
      } catch (_) {
        workerFailed = true;
        stats.workerReady = false;
        return null;
      }
    }

    function syncVaultToWorker(vault, vaultSeq) {
      const w = ensureWorker();
      if (!w || workerVaultSeq === vaultSeq) return Boolean(w);
      try {
        workerVaultSeq = vaultSeq;
        w.postMessage({ type: "setVault", vaultSeq, vault });
        return true;
      } catch (_) {
        return false;
      }
    }

    function getMainIndex(vault, vaultSeq) {
      if (mainIndex && mainIndexSeq === vaultSeq) return mainIndex;
      mainIndex = MAIN_KERNEL.buildVaultIndex(vault);
      mainIndexSeq = vaultSeq;
      return mainIndex;
    }

    function computeSync(vault, vaultSeq, scope, timeframe) {
      const key = makeKey(vaultSeq, scope, timeframe);
      const hit = cacheGet(key);
      if (hit) {
        stats.cacheHits++;
        return hit;
      }
      stats.cacheMisses++;
      const t0 = performance.now();
      const idx = getMainIndex(vault, vaultSeq);
      const derived = attachLazyTransactions(
        MAIN_KERNEL.computeAnalyticsWithIndex(vault, idx, scope, timeframe),
        vault
      );
      stats.syncComputes++;
      stats.lastComputeMs = +(performance.now() - t0).toFixed(2);
      cacheSet(key, derived);
      return derived;
    }

    function isLargeVault(vault) {
      return ((vault && vault.transactions && vault.transactions.length) || 0) >= 1200
        || ((vault && vault.balanceHistory && vault.balanceHistory.length) || 0) >= 1200;
    }

    function computeAsync(vault, vaultSeq, scope, timeframe, onDone) {
      const key = makeKey(vaultSeq, scope, timeframe);
      const hit = cacheGet(key);
      if (hit) {
        stats.cacheHits++;
        latestActiveReqId = nextReqId++;
        onDone(hit, { fromCache: true, fromWorker: false });
        return { immediate: true, fromCache: true };
      }

      if (isLargeVault(vault) && syncVaultToWorker(vault, vaultSeq)) {
        stats.cacheMisses++;
        const reqId = nextReqId++;
        latestActiveReqId = reqId;
        pendingCallbacks.set(reqId, { onDone, vault, vaultSeq, scope, timeframe, cacheKey: key, warm: false });
        worker.postMessage({ type: "compute", reqId, vaultSeq, scope, timeframe, cacheKey: key, warm: false });
        return { immediate: false, fromCache: false };
      }

      const derived = computeSync(vault, vaultSeq, scope, timeframe);
      latestActiveReqId = nextReqId++;
      onDone(derived, { fromCache: false, fromWorker: false });
      return { immediate: true, fromCache: false };
    }

    // Quietly pre-warm popular timeframes & top institutions in the background Worker thread during idle time
    function scheduleBackgroundWarm(vault, vaultSeq, currentDerived) {
      if (warmTimer) { clearTimeout(warmTimer); warmTimer = null; }
      if (!isLargeVault(vault)) return;
      warmTimer = setTimeout(() => {
        warmTimer = null;
        if (vaultSeq !== APP.vaultSeq) return;
        if (!syncVaultToWorker(vault, vaultSeq)) return;

        const targets = [
          { scope: { kind: "all", value: "all" }, timeframe: "ALL" },
          { scope: { kind: "all", value: "all" }, timeframe: "1Y" },
          { scope: { kind: "all", value: "all" }, timeframe: "YTD" },
          { scope: { kind: "all", value: "all" }, timeframe: "3M" },
        ];
        const insts = (currentDerived && currentDerived.institutions) || [];
        for (let i = 0; i < Math.min(4, insts.length); i++) {
          targets.push({ scope: { kind: "institution", value: insts[i].name }, timeframe: APP.timeframe || "ALL" });
        }

        for (const t of targets) {
          const k = makeKey(vaultSeq, t.scope, t.timeframe);
          if (cache.has(k)) continue;
          const reqId = nextReqId++;
          pendingCallbacks.set(reqId, { onDone: null, vault, vaultSeq, scope: t.scope, timeframe: t.timeframe, cacheKey: k, warm: true });
          worker.postMessage({ type: "compute", reqId, vaultSeq, scope: t.scope, timeframe: t.timeframe, cacheKey: k, warm: true });
        }
      }, 220);
    }

    function computeNetWorthSeries(vault, vaultSeq, opts) {
      const o = opts || {};
      const acctKey = Array.isArray(o.accountIds) ? o.accountIds.slice().sort().join(",") : "*";
      const sc = o.fallbackScope || { kind: "all", value: "all" };
      const k = `${vaultSeq}|${acctKey}|${o.periodMode || "GLOBAL"}|${o.startDate || ""}|${o.endDate || ""}|${sc.kind}:${sc.value}|${o.fallbackTimeframe || "ALL"}`;
      if (nwCache.has(k)) {
        const hit = nwCache.get(k);
        nwCache.delete(k);
        nwCache.set(k, hit);
        return hit;
      }
      const idx = getMainIndex(vault, vaultSeq);
      const res = MAIN_KERNEL.computeCustomNetWorthSeries(idx, o);
      if (nwCache.size >= 24) {
        const oldest = nwCache.keys().next().value;
        if (oldest !== undefined) nwCache.delete(oldest);
      }
      nwCache.set(k, res);
      return res;
    }

    return {
      makeKey,
      getCached: (vaultSeq, scope, timeframe) => cacheGet(makeKey(vaultSeq, scope, timeframe)),
      clearCacheForNewVault,
      syncVaultToWorker,
      computeSync,
      computeAsync,
      computeNetWorthSeries,
      scheduleBackgroundWarm,
      getStats: () => Object.assign({}, stats, { cacheSize: cache.size }),
    };
  })();

  // Backwards-compatible standalone entry point
  function computeAnalytics(vault, scope, timeframe) {
    const idx = MAIN_KERNEL.buildVaultIndex(vault);
    return attachLazyTransactions(MAIN_KERNEL.computeAnalyticsWithIndex(vault, idx, scope, timeframe), vault);
  }
