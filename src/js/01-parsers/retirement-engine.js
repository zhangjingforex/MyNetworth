  // --- Retirement Planning, Tax-Aware Projection & Monte Carlo Simulation Engine ---
  const DEFAULT_RETIREMENT_PLAN = {
    currentAge: 38,
    retirementAge: 60,
    lifeExpectancy: 92,
    annualContribution: 48000,
    employerMatch: 10000,
    annualRetirementSpend: 120000,
    socialSecurityAnnual: 36000,
    socialSecurityAge: 67,
    otherIncomeAnnual: 0,
    preRetireReturn: 7.0,
    postRetireReturn: 5.5,
    inflationRate: 2.5,
    volatility: 14.0,
    safeWithdrawalRate: 4.0,
    effectiveTaxRate: 18.0,
    useCustomStart: false,
    customStartNetWorth: 1000000,
    displayDollars: "real", // real (today's $) | nominal (future $)
    chartMode: "trajectory", // trajectory | buckets | cashflow
  };

  function clampNum(v, lo, hi, fallback) {
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(lo, Math.min(hi, n));
  }

  function sanitizeRetirementPlan(raw) {
    const src = Object.assign({}, DEFAULT_RETIREMENT_PLAN, (raw && typeof raw === "object") ? raw : {});
    const currentAge = Math.round(clampNum(src.currentAge, 18, 85, DEFAULT_RETIREMENT_PLAN.currentAge));
    const retirementAge = Math.round(clampNum(src.retirementAge, currentAge, 90, Math.max(currentAge + 1, DEFAULT_RETIREMENT_PLAN.retirementAge)));
    const lifeExpectancy = Math.round(clampNum(src.lifeExpectancy, Math.max(retirementAge + 1, currentAge + 2), 108, Math.max(retirementAge + 5, DEFAULT_RETIREMENT_PLAN.lifeExpectancy)));
    const ssAge = Math.round(clampNum(src.socialSecurityAge, 62, 75, DEFAULT_RETIREMENT_PLAN.socialSecurityAge));
    const displayDollars = src.displayDollars === "nominal" ? "nominal" : "real";
    const chartMode = ["trajectory", "buckets", "cashflow"].includes(src.chartMode) ? src.chartMode : "trajectory";
    return {
      currentAge,
      retirementAge,
      lifeExpectancy,
      annualContribution: Math.round(clampNum(src.annualContribution, 0, 5000000, DEFAULT_RETIREMENT_PLAN.annualContribution)),
      employerMatch: Math.round(clampNum(src.employerMatch, 0, 500000, DEFAULT_RETIREMENT_PLAN.employerMatch)),
      annualRetirementSpend: Math.round(clampNum(src.annualRetirementSpend, 10000, 5000000, DEFAULT_RETIREMENT_PLAN.annualRetirementSpend)),
      socialSecurityAnnual: Math.round(clampNum(src.socialSecurityAnnual, 0, 200000, DEFAULT_RETIREMENT_PLAN.socialSecurityAnnual)),
      socialSecurityAge: ssAge,
      otherIncomeAnnual: Math.round(clampNum(src.otherIncomeAnnual, 0, 2000000, DEFAULT_RETIREMENT_PLAN.otherIncomeAnnual)),
      preRetireReturn: +clampNum(src.preRetireReturn, 0, Infinity, DEFAULT_RETIREMENT_PLAN.preRetireReturn).toFixed(2),
      postRetireReturn: +clampNum(src.postRetireReturn, 0, Infinity, DEFAULT_RETIREMENT_PLAN.postRetireReturn).toFixed(2),
      inflationRate: +clampNum(src.inflationRate, 0, 10, DEFAULT_RETIREMENT_PLAN.inflationRate).toFixed(2),
      volatility: +clampNum(src.volatility, 0, 35, DEFAULT_RETIREMENT_PLAN.volatility).toFixed(1),
      safeWithdrawalRate: +clampNum(src.safeWithdrawalRate, 2.0, 8.0, DEFAULT_RETIREMENT_PLAN.safeWithdrawalRate).toFixed(2),
      effectiveTaxRate: +clampNum(src.effectiveTaxRate, 0, 45, DEFAULT_RETIREMENT_PLAN.effectiveTaxRate).toFixed(1),
      useCustomStart: Boolean(src.useCustomStart),
      customStartNetWorth: Math.round(clampNum(src.customStartNetWorth, 0, 250000000, DEFAULT_RETIREMENT_PLAN.customStartNetWorth)),
      displayDollars,
      chartMode,
    };
  }

  // IRS Uniform Lifetime Table divisor approximation (for Tax-Deferred RMDs starting age 73/75)
  function irsRmdDivisor(age) {
    const tbl = {
      73: 26.5, 74: 25.5, 75: 24.6, 76: 23.7, 77: 22.9, 78: 22.0, 79: 21.1,
      80: 20.2, 81: 19.4, 82: 18.5, 83: 17.7, 84: 16.8, 85: 16.0, 86: 15.2,
      87: 14.4, 88: 13.7, 89: 12.9, 90: 12.2, 91: 11.5, 92: 10.8, 93: 10.1,
      94: 9.5, 95: 8.9, 96: 8.4, 97: 7.8, 98: 7.3, 99: 6.8, 100: 6.4,
    };
    if (age < 73) return 0;
    if (tbl[age]) return tbl[age];
    return Math.max(2.0, 6.4 - (age - 100) * 0.45);
  }

  // Extract live tax-bucket starting balances + trailing 12M income/spending/return metrics from APP.derived
  function extractPortfolioBucketsForRetirement(derived) {
    const buckets = {
      total: 0,
      taxable: 0,
      taxDeferred: 0,
      taxFree: 0,
      cash: 0,
      liveAnnualSpend: null,
      liveAnnualSavings: null,
      trailingIncome: null,
      trailingBankIncome: null,
      trailingSpending: null,
      trailingPortfolioYield: 0,
      trailingInvNetContrib: 0,
      trailingInvGrossContrib: 0,
      trailingAllGrossContrib: 0,
      trailingReturnPct: null,
      trailingVolatilityPct: null,
      spendMonthsCovered: 0,
      returnSpanDays: 0,
      missingBankTxAccounts: 0,
      accountCount: 0,
    };
    if (!derived) return buckets;

    const accts = derived.scopedAccounts || derived.allAccounts || [];
    buckets.accountCount = accts.length;
    for (const a of accts) {
      const val = Number(a.currentValue || 0);
      if (!Number.isFinite(val)) continue;
      const bk = a.taxBucket || "other";
      if (bk === "tax_deferred") buckets.taxDeferred += val;
      else if (bk === "tax_free" || bk === "hsa") buckets.taxFree += val;
      else if (bk === "cash") buckets.cash += val;
      else buckets.taxable += val; // taxable, real_estate, liability, other net into taxable bucket
    }
    buckets.taxable = Math.max(0, buckets.taxable);
    buckets.taxDeferred = Math.max(0, buckets.taxDeferred);
    buckets.taxFree = Math.max(0, buckets.taxFree);
    buckets.cash = Math.max(0, buckets.cash);
    buckets.total = Math.max(0, (derived.kpis && Number.isFinite(derived.kpis.totalNetWorth))
      ? derived.kpis.totalNetWorth
      : (buckets.taxable + buckets.taxDeferred + buckets.taxFree + buckets.cash));

    // Reconcile bucket sum to exact totalNetWorth if liabilities reduced total below gross positive buckets
    const bSum = buckets.taxable + buckets.taxDeferred + buckets.taxFree + buckets.cash;
    if (bSum > 0 && Math.abs(bSum - buckets.total) > 1) {
      const scale = buckets.total / bSum;
      buckets.taxable *= scale;
      buckets.taxDeferred *= scale;
      buckets.taxFree *= scale;
      buckets.cash *= scale;
    }

    // Prefer timeframe-independent trailingYear summary computed in AnalyticsEngine
    const ty = derived.trailingYear || null;
    if (ty) {
      buckets.trailingIncome = ty.annualIncome !== undefined ? ty.annualIncome : null;
      buckets.trailingBankIncome = ty.annualBankIncome !== undefined ? ty.annualBankIncome : null;
      buckets.trailingSpending = ty.annualSpending !== undefined ? ty.annualSpending : null;
      buckets.trailingPortfolioYield = Number(ty.annualPortfolioYield || 0);
      buckets.trailingInvNetContrib = Number(ty.annualInvNetContrib || 0);
      buckets.trailingInvGrossContrib = Number(ty.annualInvGrossContrib || 0);
      buckets.trailingAllGrossContrib = Number(ty.annualAllGrossContrib || 0);
      buckets.trailingReturnPct = (ty.yearlyReturnPct !== null && ty.yearlyReturnPct !== undefined) ? Number(ty.yearlyReturnPct) : null;
      buckets.trailingVolatilityPct = (ty.volatilityPct !== null && ty.volatilityPct !== undefined) ? Number(ty.volatilityPct) : null;
      buckets.spendMonthsCovered = Number(ty.spendMonthsCovered || 0);
      buckets.returnSpanDays = Number(ty.returnSpanDays || 0);
      buckets.missingBankTxAccounts = Number(ty.missingBankTxAccounts || 0);
      if (buckets.trailingSpending && buckets.trailingSpending > 1000) {
        buckets.liveAnnualSpend = buckets.trailingSpending;
      }
      const bestSav = buckets.trailingInvNetContrib > 500
        ? buckets.trailingInvNetContrib
        : (buckets.trailingInvGrossContrib > 500 ? buckets.trailingInvGrossContrib : buckets.trailingAllGrossContrib);
      if (bestSav > 500) {
        buckets.liveAnnualSavings = Math.round(bestSav);
      }
    } else {
      // Fallback if trailingYear is unavailable
      const sp = derived.spendingIncome;
      if (sp && Array.isArray(sp.monthly) && sp.monthly.length >= 2) {
        const tail = sp.monthly.slice(-12);
        const sumSpend = tail.reduce((s, m) => s + Math.max(0, Number(m.spending || 0)), 0);
        if (sumSpend > 1000) {
          buckets.liveAnnualSpend = Math.round((sumSpend / tail.length) * 12);
          buckets.trailingSpending = buckets.liveAnnualSpend;
        }
      }
      const cf = derived.monthlyCashFlow;
      if (cf && cf.length >= 2) {
        const tail = cf.slice(-12);
        const sumContrib = tail.reduce((s, m) => s + Math.max(0, Number(m.contributions || 0)), 0);
        if (sumContrib > 500) {
          buckets.liveAnnualSavings = Math.round((sumContrib / tail.length) * 12);
          buckets.trailingAllGrossContrib = buckets.liveAnnualSavings;
        }
      }
    }

    return buckets;
  }

  // Estimate prudent, personalized retirement plan defaults from trailing 12M income, spending & yearly return
  function estimateRetirementDefaultsFromHistory(live, basePlan = DEFAULT_RETIREMENT_PLAN) {
    const base = sanitizeRetirementPlan(basePlan);
    const round1k = (v) => Math.round(Number(v || 0) / 1000) * 1000;
    const roundQuarter = (v) => Math.round(Number(v || 0) * 4) / 4;
    const roundHalf = (v) => Math.round(Number(v || 0) * 2) / 2;

    if (!live) {
      return {
        plan: base,
        estimatedFields: {},
        hasHistoricalEstimate: false,
        notes: { spendSource: "default", savingsSource: "default", returnSource: "default" },
      };
    }

    const obsIncome = (live.trailingIncome && live.trailingIncome > 0) ? live.trailingIncome : null;
    const obsSpend = (live.trailingSpending && live.trailingSpending > 0) ? live.trailingSpending : null;
    const obsRet = (live.trailingReturnPct !== null && Number.isFinite(live.trailingReturnPct)) ? live.trailingReturnPct : null;
    const obsVol = (live.trailingVolatilityPct !== null && Number.isFinite(live.trailingVolatilityPct) && live.trailingVolatilityPct >= 1.0) ? live.trailingVolatilityPct : null;
    const missingBanks = Number(live.missingBankTxAccounts || 0);

    const patch = {};
    const notes = { spendSource: "default", savingsSource: "default", returnSource: "default" };
    let hasHist = false;

    // 1. Annual Retirement Spending: prefer observed trailing 12M spending when realistic & complete;
    //    guard against partial banking coverage or outlier spikes by falling back to income/portfolio scale.
    let estSpend = base.annualRetirementSpend;
    if (obsSpend && obsSpend >= 24000) {
      if (missingBanks > 0 && obsIncome && obsSpend < obsIncome * 0.20) {
        estSpend = round1k(clampNum(Math.max(obsSpend, obsIncome * 0.30), 24000, 250000, base.annualRetirementSpend));
        notes.spendSource = "income-adjusted (partial bank txs)";
      } else if (obsIncome && obsSpend > obsIncome * 2.0) {
        estSpend = round1k(clampNum(Math.max(obsIncome * 1.15, obsSpend * 0.7), 24000, 1000000, base.annualRetirementSpend));
        notes.spendSource = "past 12M spending (outlier-capped)";
      } else {
        estSpend = round1k(clampNum(obsSpend, 24000, 1000000, base.annualRetirementSpend));
        notes.spendSource = "past 12M spending";
      }
      patch.annualRetirementSpend = estSpend;
      hasHist = true;
    } else if (obsIncome && obsIncome >= 40000) {
      estSpend = round1k(clampNum(Math.max(obsSpend || 0, obsIncome * 0.55), 48000, 200000, base.annualRetirementSpend));
      patch.annualRetirementSpend = estSpend;
      notes.spendSource = "estimated from past 12M income";
      hasHist = true;
    } else if (live.total >= 500000) {
      estSpend = round1k(clampNum(live.total * 0.04, 48000, 180000, base.annualRetirementSpend));
      patch.annualRetirementSpend = estSpend;
      notes.spendSource = "4% of current portfolio";
      hasHist = true;
    }

    // 2. Annual Savings: combine income-minus-spending surplus with trailing 12M investment contributions
    const obsInvestSav = live.trailingInvNetContrib > 1000
      ? live.trailingInvNetContrib
      : (live.trailingInvGrossContrib > 1000 ? live.trailingInvGrossContrib : live.trailingAllGrossContrib);
    const hasReliableIncome = Boolean(obsIncome && obsIncome >= 24000);
    const cashSurplus = hasReliableIncome ? Math.max(0, obsIncome - estSpend) : null;
    const cappedSurplus = cashSurplus !== null ? Math.min(cashSurplus, obsIncome * 0.70) : null;

    if (cappedSurplus !== null && obsInvestSav > 1000) {
      const blendedSav = round1k(clampNum((cappedSurplus + obsInvestSav) / 2, 0, 1000000, base.annualContribution));
      patch.annualContribution = blendedSav;
      notes.savingsSource = "past 12M surplus & contributions";
      hasHist = true;
    } else if (cappedSurplus !== null && cappedSurplus >= 2000) {
      patch.annualContribution = round1k(clampNum(cappedSurplus, 0, 1000000, base.annualContribution));
      notes.savingsSource = "past 12M income − spending";
      hasHist = true;
    } else if (obsInvestSav >= 2000) {
      patch.annualContribution = round1k(clampNum(obsInvestSav, 0, 1000000, base.annualContribution));
      notes.savingsSource = "past 12M contributions";
      hasHist = true;
    }

    // 3. Expected Annual Return & Volatility: Empirical Bayes shrinkage blending observed past-year
    //    cash-flow-adjusted return with the 7.0% long-run baseline so extreme bull/bear years stay prudent!
    if (obsRet !== null) {
      const clampedObsRet = clampNum(obsRet, -2.0, 16.0, 7.0);
      const estPre = roundQuarter(clampNum(0.55 * 7.0 + 0.45 * clampedObsRet, 4.5, 10.5, base.preRetireReturn));
      const estPost = roundQuarter(clampNum(estPre - 1.75, 3.5, 8.0, base.postRetireReturn));
      patch.preRetireReturn = estPre;
      patch.postRetireReturn = estPost;
      notes.returnSource = `blended from ${obsRet >= 0 ? "+" : ""}${obsRet.toFixed(1)}% 1Y return`;
      hasHist = true;
    }
    if (obsVol !== null) {
      const clampedObsVol = clampNum(obsVol, 4.0, 30.0, 14.0);
      patch.volatility = roundHalf(clampNum(0.45 * 14.0 + 0.55 * clampedObsVol, 6.0, 24.0, base.volatility));
      hasHist = true;
    }

    // 4. Effective Tax Rate: scale reasonably with observed annual income tier
    if (obsIncome && obsIncome >= 30000) {
      patch.effectiveTaxRate = obsIncome >= 350000 ? 25.0 : (obsIncome >= 180000 ? 22.0 : (obsIncome >= 85000 ? 18.0 : 12.0));
    }

    return {
      plan: sanitizeRetirementPlan(Object.assign({}, base, patch)),
      estimatedFields: patch,
      hasHistoricalEstimate: hasHist,
      notes,
    };
  }

  // Deterministic Mulberry32 PRNG so Monte Carlo bands never jitter on hover/re-render
  function _mulberry32(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function _sortedQuantile(sortedArr, q) {
    const n = sortedArr.length;
    if (!n) return 0;
    const pos = Math.max(0, Math.min(n - 1, q * (n - 1)));
    const lo = Math.floor(pos);
    const hi = Math.min(n - 1, Math.ceil(pos));
    return sortedArr[lo] + (pos - lo) * (sortedArr[hi] - sortedArr[lo]);
  }

  // Simulate deterministic year-by-year path for a given annual spending level (in today's $)
  function _simulateDeterministic(plan, initBuckets, annualSpendReal, baseYear) {
    const totalYears = Math.max(1, plan.lifeExpectancy - plan.currentAge);
    const rPre = plan.preRetireReturn / 100;
    const rPost = plan.postRetireReturn / 100;
    const infl = plan.inflationRate / 100;
    const rCash = Math.max(infl, 0.035);
    const effTax = Math.max(0, Math.min(0.45, plan.effectiveTaxRate / 100));
    const capGainTax = Math.min(0.20, effTax * 0.65);

    let bTaxable = initBuckets.taxable;
    let bDeferred = initBuckets.taxDeferred;
    let bTaxFree = initBuckets.taxFree;
    let bCash = initBuckets.cash;

    const rows = [];
    let depletionAge = null;
    let fiAge = null;
    const swr = Math.max(0.02, plan.safeWithdrawalRate / 100);
    const fiTargetReal = annualSpendReal / swr;
    const fiTargetWithSsReal = Math.max(0, annualSpendReal - (plan.retirementAge >= plan.socialSecurityAge ? plan.socialSecurityAnnual : 0) - plan.otherIncomeAnnual) / swr;

    for (let y = 0; y <= totalYears; y++) {
      const age = plan.currentAge + y;
      const calYear = baseYear + y;
      const inflFactor = Math.pow(1 + infl, y);
      const isRetired = age >= plan.retirementAge;
      const startTotal = bTaxable + bDeferred + bTaxFree + bCash;

      if (y === 0) {
        if (fiAge === null && startTotal >= fiTargetReal) fiAge = age;
        rows.push({
          yearIndex: 0,
          age,
          year: calYear,
          phase: isRetired ? "Retired" : "Accumulating",
          inflFactor: 1,
          startNom: startTotal,
          startReal: startTotal,
          contribNom: 0,
          contribReal: 0,
          ssIncomeNom: 0,
          ssIncomeReal: 0,
          otherIncomeNom: 0,
          otherIncomeReal: 0,
          spendNom: 0,
          spendReal: 0,
          withdrawNom: 0,
          withdrawReal: 0,
          wTaxableNom: 0,
          wDeferredNom: 0,
          wTaxFreeNom: 0,
          wCashNom: 0,
          taxNom: 0,
          taxReal: 0,
          growthNom: 0,
          growthReal: 0,
          endNom: startTotal,
          endReal: startTotal,
          taxableNom: bTaxable,
          taxDeferredNom: bDeferred,
          taxFreeNom: bTaxFree,
          cashNom: bCash,
          taxableReal: bTaxable,
          taxDeferredReal: bDeferred,
          taxFreeReal: bTaxFree,
          cashReal: bCash,
          depleted: startTotal <= 0 && isRetired,
        });
        continue;
      }

      const rate = isRetired ? rPost : rPre;
      let contribNom = 0;
      let ssIncomeNom = 0;
      let otherIncomeNom = 0;
      let spendNom = 0;
      let withdrawNom = 0;
      let wTaxableNom = 0;
      let wDeferredNom = 0;
      let wTaxFreeNom = 0;
      let wCashNom = 0;
      let taxNom = 0;

      // 1. Investment compounding across buckets (guard against float overflow on very high returns)
      const capB = (x) => Math.min(1e15, Math.max(0, Number.isFinite(x) ? x : 1e15));
      const gTaxable = Math.min(1e15 - bTaxable, bTaxable * rate);
      const gDeferred = Math.min(1e15 - bDeferred, bDeferred * rate);
      const gTaxFree = Math.min(1e15 - bTaxFree, bTaxFree * rate);
      const gCash = Math.min(1e15 - bCash, bCash * Math.min(rate, rCash));
      const growthNom = gTaxable + gDeferred + gTaxFree + gCash;
      bTaxable = capB(bTaxable + gTaxable);
      bDeferred = capB(bDeferred + gDeferred);
      bTaxFree = capB(bTaxFree + gTaxFree);
      bCash = capB(bCash + gCash);

      if (!isRetired) {
        // 2a. Accumulation: inflation-indexed contributions + employer match
        const empContrib = plan.annualContribution * inflFactor;
        const matchContrib = plan.employerMatch * inflFactor;
        contribNom = empContrib + matchContrib;

        // Realistic IRS-aware allocation of annual savings across tax buckets
        const defCap = 24000 * inflFactor;
        const rothCap = 7500 * inflFactor;
        const toDef = Math.min(empContrib * 0.55, defCap);
        const rem1 = Math.max(0, empContrib - toDef);
        const toRoth = Math.min(rem1 * 0.4, rothCap);
        const toTaxable = Math.max(0, rem1 - toRoth);

        bDeferred += toDef + matchContrib;
        bTaxFree += toRoth;
        bTaxable += toTaxable;
      } else {
        // 2b. Retirement Decumulation: spending, SS/other income, IRS RMDs & tax-ordered drawdown
        spendNom = annualSpendReal * inflFactor;
        ssIncomeNom = age >= plan.socialSecurityAge ? plan.socialSecurityAnnual * inflFactor : 0;
        otherIncomeNom = plan.otherIncomeAnnual * inflFactor;

        // First: mandatory IRS RMD on Tax-Deferred starting at age 73
        let rmdNetCash = 0;
        if (age >= 73 && bDeferred > 0) {
          const div = irsRmdDivisor(age);
          const rmdGross = div > 0 ? Math.min(bDeferred, bDeferred / div) : 0;
          if (rmdGross > 0) {
            const rmdTax = rmdGross * effTax;
            bDeferred -= rmdGross;
            wDeferredNom += rmdGross;
            taxNom += rmdTax;
            rmdNetCash = rmdGross - rmdTax;
          }
        }

        // Net after-tax cash required from portfolio after SS, Other Income, and RMD
        const ssTax = ssIncomeNom * Math.min(0.15, effTax * 0.6);
        const otherTax = otherIncomeNom * effTax;
        taxNom += ssTax + otherTax;
        const netNonPortfolio = Math.max(0, ssIncomeNom - ssTax) + Math.max(0, otherIncomeNom - otherTax) + rmdNetCash;
        let netNeed = Math.max(0, spendNom - netNonPortfolio);

        // Excess RMD above spending gets reinvested into Taxable bucket!
        if (netNonPortfolio > spendNom) {
          bTaxable += (netNonPortfolio - spendNom);
        }

        // Drawdown Order: Cash reserve (keep modest buffer or draw) -> Taxable -> Tax-Deferred -> Tax-Free Roth/HSA
        if (netNeed > 0 && bCash > 0) {
          const take = Math.min(bCash, netNeed);
          bCash -= take;
          wCashNom += take;
          netNeed -= take;
        }
        if (netNeed > 0 && bTaxable > 0) {
          // Assume ~55% of taxable withdrawal is capital gain subject to capGainTax
          const effTaxableRate = capGainTax * 0.55;
          const grossNeeded = netNeed / Math.max(0.5, 1 - effTaxableRate);
          const grossTake = Math.min(bTaxable, grossNeeded);
          const tx = grossTake * effTaxableRate;
          bTaxable -= grossTake;
          wTaxableNom += grossTake;
          taxNom += tx;
          netNeed = Math.max(0, netNeed - (grossTake - tx));
        }
        if (netNeed > 0 && bDeferred > 0) {
          const grossNeeded = netNeed / Math.max(0.45, 1 - effTax);
          const grossTake = Math.min(bDeferred, grossNeeded);
          const tx = grossTake * effTax;
          bDeferred -= grossTake;
          wDeferredNom += grossTake;
          taxNom += tx;
          netNeed = Math.max(0, netNeed - (grossTake - tx));
        }
        if (netNeed > 0 && bTaxFree > 0) {
          const take = Math.min(bTaxFree, netNeed);
          bTaxFree -= take;
          wTaxFreeNom += take;
          netNeed -= take;
        }

        withdrawNom = wCashNom + wTaxableNom + wDeferredNom + wTaxFreeNom;
        if (netNeed > 1 && depletionAge === null) {
          depletionAge = age;
        }
      }

      const endNom = Math.max(0, bTaxable + bDeferred + bTaxFree + bCash);
      const endReal = endNom / inflFactor;
      const prevInflFactor = Math.pow(1 + infl, Math.max(0, y - 1));
      if (fiAge === null && endReal >= fiTargetReal) fiAge = age;
      if (isRetired && endNom <= 1 && depletionAge === null) depletionAge = age;

      rows.push({
        yearIndex: y,
        age,
        year: calYear,
        phase: isRetired ? "Retired" : "Accumulating",
        inflFactor,
        startNom: startTotal,
        startReal: startTotal / prevInflFactor,
        contribNom,
        contribReal: contribNom / inflFactor,
        ssIncomeNom,
        ssIncomeReal: ssIncomeNom / inflFactor,
        otherIncomeNom,
        otherIncomeReal: otherIncomeNom / inflFactor,
        spendNom,
        spendReal: spendNom / inflFactor,
        withdrawNom,
        withdrawReal: withdrawNom / inflFactor,
        wTaxableNom,
        wDeferredNom,
        wTaxFreeNom,
        wCashNom,
        taxNom,
        taxReal: taxNom / inflFactor,
        growthNom,
        growthReal: growthNom / inflFactor,
        endNom,
        endReal,
        taxableNom: bTaxable,
        taxDeferredNom: bDeferred,
        taxFreeNom: bTaxFree,
        cashNom: bCash,
        taxableReal: bTaxable / inflFactor,
        taxDeferredReal: bDeferred / inflFactor,
        taxFreeReal: bTaxFree / inflFactor,
        cashReal: bCash / inflFactor,
        depleted: depletionAge !== null && age >= depletionAge,
      });
    }

    return {
      rows,
      depletionAge,
      fiAge,
      fiTargetReal,
      fiTargetWithSsReal,
      survived: depletionAge === null,
      endNom: rows[rows.length - 1].endNom,
      endReal: rows[rows.length - 1].endReal,
    };
  }

  // Fast 500-trial log-normal Monte Carlo engine (<4ms) returning P10/P25/P50/P75/P90 bands & success %
  function _runMonteCarlo(plan, startTotal, trials = 500) {
    const totalYears = Math.max(1, plan.lifeExpectancy - plan.currentAge);
    const rPre = plan.preRetireReturn / 100;
    const rPost = plan.postRetireReturn / 100;
    const infl = plan.inflationRate / 100;
    const sigma = Math.max(0.001, plan.volatility / 100);
    const effTax = Math.max(0, Math.min(0.45, plan.effectiveTaxRate / 100));
    // Blended withdrawal tax drag across mixed buckets (~65% of effective tax rate)
    const blendedTaxDrag = effTax * 0.65;

    // Seed depends cleanly on plan timeline/volatility so bands stay stable across hover
    const seed = ((plan.currentAge * 977) ^ (plan.retirementAge * 1301) ^ (plan.lifeExpectancy * 1777) ^ Math.round(plan.volatility * 100)) >>> 0;
    const rand = _mulberry32(seed || 424242);

    const perYearNom = Array.from({ length: totalYears + 1 }, () => new Float64Array(trials));
    let survivedCount = 0;

    // Log-normal drift adjustment: E[exp(mu + sigma*Z)] = 1 + r => mu = ln(1 + r) - 0.5*sigma^2
    const muPre = Math.log(1 + rPre) - 0.5 * sigma * sigma;
    const muPost = Math.log(1 + rPost) - 0.5 * sigma * sigma;

    for (let t = 0; t < trials; t++) {
      let bal = Math.max(0, startTotal);
      let failed = false;
      perYearNom[0][t] = bal;

      for (let y = 1; y <= totalYears; y++) {
        const age = plan.currentAge + y;
        const inflFactor = Math.pow(1 + infl, y);
        const isRetired = age >= plan.retirementAge;

        // Box-Muller standard normal sample
        const u1 = Math.max(1e-7, rand());
        const u2 = rand();
        const z = Math.sqrt(-2.0 * Math.log(u1)) * Math.cos(2.0 * Math.PI * u2);
        const mu = isRetired ? muPost : muPre;
        const factor = Math.exp(mu + sigma * z);

        if (bal > 0) {
          bal = Math.min(1e15, bal * factor);
        }

        if (!isRetired) {
          bal += (plan.annualContribution + plan.employerMatch) * inflFactor;
        } else {
          const spendNom = plan.annualRetirementSpend * inflFactor;
          const ssNom = age >= plan.socialSecurityAge ? plan.socialSecurityAnnual * inflFactor : 0;
          const otherNom = plan.otherIncomeAnnual * inflFactor;
          const netNonPort = ssNom * (1 - Math.min(0.15, effTax * 0.6)) + otherNom * (1 - effTax);
          const netNeed = Math.max(0, spendNom - netNonPort);
          const grossDraw = netNeed / Math.max(0.5, 1 - blendedTaxDrag);
          if (bal < grossDraw) {
            bal = 0;
            failed = true;
          } else {
            bal -= grossDraw;
          }
        }
        perYearNom[y][t] = bal;
      }
      if (!failed) survivedCount++;
    }

    const bands = [];
    for (let y = 0; y <= totalYears; y++) {
      const inflFactor = Math.pow(1 + infl, y);
      const arr = Array.from(perYearNom[y]).sort((a, b) => a - b);
      const p10 = _sortedQuantile(arr, 0.10);
      const p25 = _sortedQuantile(arr, 0.25);
      const p50 = _sortedQuantile(arr, 0.50);
      const p75 = _sortedQuantile(arr, 0.75);
      const p90 = _sortedQuantile(arr, 0.90);
      bands.push({
        age: plan.currentAge + y,
        p10Nom: p10, p25Nom: p25, p50Nom: p50, p75Nom: p75, p90Nom: p90,
        p10Real: p10 / inflFactor,
        p25Real: p25 / inflFactor,
        p50Real: p50 / inflFactor,
        p75Real: p75 / inflFactor,
        p90Real: p90 / inflFactor,
      });
    }

    return {
      trials,
      successRate: +((survivedCount / trials) * 100).toFixed(1),
      bands,
      endP10Nom: bands[bands.length - 1].p10Nom,
      endP50Nom: bands[bands.length - 1].p50Nom,
      endP90Nom: bands[bands.length - 1].p90Nom,
      endP10Real: bands[bands.length - 1].p10Real,
      endP50Real: bands[bands.length - 1].p50Real,
      endP90Real: bands[bands.length - 1].p90Real,
    };
  }

  // Binary search maximum sustainable constant real annual spending through lifeExpectancy
  function _solveMaxSafeSpend(plan, initBuckets, baseYear) {
    let lo = 0;
    let hi = Math.max(plan.annualRetirementSpend * 2, initBuckets.total * 0.2 + plan.socialSecurityAnnual + plan.otherIncomeAnnual + 200000);
    // Ensure hi actually depletes
    for (let k = 0; k < 8; k++) {
      const probe = _simulateDeterministic(plan, initBuckets, hi, baseYear);
      if (!probe.survived) break;
      hi *= 2;
      if (hi > 25000000) break;
    }
    for (let iter = 0; iter < 22; iter++) {
      const mid = (lo + hi) * 0.5;
      const res = _simulateDeterministic(plan, initBuckets, mid, baseYear);
      if (res.survived) lo = mid;
      else hi = mid;
    }
    return Math.round(lo);
  }

  function runRetirementProjection(rawPlan, liveBuckets) {
    const plan = sanitizeRetirementPlan(rawPlan);
    const live = liveBuckets || { total: 0, taxable: 0, taxDeferred: 0, taxFree: 0, cash: 0 };
    const baseYear = new Date().getFullYear();

    let initBuckets;
    if (plan.useCustomStart) {
      const t = Math.max(0, plan.customStartNetWorth);
      // Preserve live bucket proportions if live > 0, else clean 40/40/15/5 split
      if (live.total > 0) {
        const s = t / live.total;
        initBuckets = {
          total: t,
          taxable: live.taxable * s,
          taxDeferred: live.taxDeferred * s,
          taxFree: live.taxFree * s,
          cash: live.cash * s,
        };
      } else {
        initBuckets = { total: t, taxable: t * 0.40, taxDeferred: t * 0.40, taxFree: t * 0.15, cash: t * 0.05 };
      }
    } else {
      initBuckets = {
        total: Math.max(0, live.total || 0),
        taxable: Math.max(0, live.taxable || 0),
        taxDeferred: Math.max(0, live.taxDeferred || 0),
        taxFree: Math.max(0, live.taxFree || 0),
        cash: Math.max(0, live.cash || 0),
      };
    }

    const det = _simulateDeterministic(plan, initBuckets, plan.annualRetirementSpend, baseYear);
    const mc = _runMonteCarlo(plan, initBuckets.total, 500);
    const maxSafeSpendReal = _solveMaxSafeSpend(plan, initBuckets, baseYear);

    const retireIdx = Math.min(det.rows.length - 1, Math.max(0, plan.retirementAge - plan.currentAge));
    const atRetireRow = det.rows[retireIdx];
    const atRetireMc = mc.bands[retireIdx];
    const endRow = det.rows[det.rows.length - 1];

    // Projected US Nationwide Rank at Retirement (evaluated in today's purchasing-power dollars!)
    let retireUsRank = null;
    if (typeof computeUsNetWorthRank === "function") {
      retireUsRank = computeUsNetWorthRank(atRetireRow.endReal, "all", (APP && APP.rankBasis) || "dfa");
    }

    // Coast FI number: amount needed today to reach FI Target at retirementAge with $0 further savings
    const yearsToRetire = Math.max(0, plan.retirementAge - plan.currentAge);
    const realPreReturn = ((1 + plan.preRetireReturn / 100) / Math.max(1e-6, 1 + plan.inflationRate / 100)) - 1;
    const coastFiTarget = yearsToRetire > 0
      ? det.fiTargetReal / Math.pow(Math.max(0.5, 1 + realPreReturn), yearsToRetire)
      : det.fiTargetReal;

    return {
      plan,
      baseYear,
      initBuckets,
      liveBuckets: live,
      rows: det.rows,
      mc,
      summary: {
        startNetWorth: initBuckets.total,
        yearsToRetire,
        yearsInRetirement: Math.max(0, plan.lifeExpectancy - plan.retirementAge),
        retireNom: atRetireRow.endNom,
        retireReal: atRetireRow.endReal,
        retireMcP50Real: atRetireMc.p50Real,
        retireMcP50Nom: atRetireMc.p50Nom,
        endNom: endRow.endNom,
        endReal: endRow.endReal,
        depletionAge: det.depletionAge,
        survived: det.survived,
        fiTargetReal: det.fiTargetReal,
        fiTargetWithSsReal: det.fiTargetWithSsReal,
        fiAge: det.fiAge,
        alreadyFi: initBuckets.total >= det.fiTargetReal,
        coastFiTarget,
        coastFiAchieved: initBuckets.total >= coastFiTarget,
        maxSafeSpendReal,
        spendBufferReal: maxSafeSpendReal - plan.annualRetirementSpend,
        successRate: mc.successRate,
        retireUsRank,
      },
    };
  }
