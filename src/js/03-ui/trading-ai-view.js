  // --- AI Trading Style & Net-Worth Risk Analysis View Controller ---
  const AI_DEFAULT_MODELS = {
    gemini: "gemini-2.5-flash",
    openai: "gpt-4o",
    anthropic: "claude-3-7-sonnet-latest",
    ollama: "llama3.1:8b",
    openai_compatible: "deepseek-chat",
    cli: "",
  };
  const AI_DEFAULT_BASE_URLS = {
    gemini: "https://generativelanguage.googleapis.com/v1beta",
    openai: "https://api.openai.com/v1",
    anthropic: "https://api.anthropic.com/v1",
    ollama: "http://127.0.0.1:11434",
    openai_compatible: "https://api.openai.com/v1",
    cli: "",
  };
  const AI_PROVIDER_LABELS = {
    gemini: "Gemini",
    openai: "OpenAI",
    anthropic: "Claude",
    ollama: "Ollama",
    openai_compatible: "Custom API",
    cli: "Local CLI",
  };

  let trAiReqSeq = 0;
  let trAiLoading = false;
  let trAiLoadError = "";
  let trAiElapsedTimer = null;
  let trAiElapsedAnchorMs = 0;
  let trAiElapsedAnchorKey = "";

  function fmtDurationSec(totalSec) {
    const s = Math.max(0, Math.floor(Number(totalSec) || 0));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    if (hrs > 0) return `${hrs}:${pad2(mins)}:${pad2(secs)}`;
    return `${mins}:${pad2(secs)}`;
  }

  function currentAiElapsedSec() {
    const ai = APP.ai || {};
    if (!ai.analyzing) return Number(ai.elapsedSec || 0);
    const key = String(ai.startedAt || "active");
    if (trAiElapsedAnchorKey !== key || !trAiElapsedAnchorMs) {
      trAiElapsedAnchorKey = key;
      const srvSec = Number(ai.elapsedSec);
      if (Number.isFinite(srvSec) && srvSec >= 0) {
        trAiElapsedAnchorMs = Date.now() - Math.round(srvSec * 1000);
      } else if (ai.startedAt) {
        const parsed = Date.parse(ai.startedAt);
        trAiElapsedAnchorMs = Number.isFinite(parsed) ? parsed : Date.now();
      } else {
        trAiElapsedAnchorMs = Date.now();
      }
    }
    return Math.max(0, (Date.now() - trAiElapsedAnchorMs) / 1000);
  }

  function updateTrAiElapsedDom() {
    const ai = APP.ai || {};
    if (!ai.analyzing) {
      stopTrAiElapsedTicker();
      return;
    }
    const dur = fmtDurationSec(currentAiElapsedSec());
    const elEl = document.getElementById("tr-ai-elapsed");
    if (elEl) elEl.textContent = isZh() ? `已用时 ${dur}` : `Time spent: ${dur}`;
    const isTranslating = /^Translating|^Starting background report translation|^Starting report translation/i.test(String(ai.progressMessage || ""));
    const runBtn = document.getElementById("btn-tr-ai-run");
    if (runBtn && runBtn.disabled) {
      runBtn.textContent = isTranslating
        ? (isZh() ? `AI 翻译中 (${dur})…` : `Translating (${dur})…`)
        : (isZh() ? `AI 分析中 (${dur})…` : `Analyzing (${dur})…`);
    }
  }

  function startTrAiElapsedTicker() {
    updateTrAiElapsedDom();
    if (trAiElapsedTimer) return;
    trAiElapsedTimer = setInterval(updateTrAiElapsedDom, 500);
  }

  function stopTrAiElapsedTicker() {
    if (trAiElapsedTimer) {
      clearInterval(trAiElapsedTimer);
      trAiElapsedTimer = null;
    }
    trAiElapsedAnchorMs = 0;
    trAiElapsedAnchorKey = "";
  }

  function copyTextUniversal(text) {
    const str = String(text || "");
    if (!str) return Promise.resolve(false);
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard.writeText(str).then(() => true).catch(() => fallbackCopyText(str));
    }
    return Promise.resolve(fallbackCopyText(str));
  }

  function fallbackCopyText(str) {
    try {
      const ta = document.createElement("textarea");
      ta.value = str;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  function getTrAiMetricsKey() {
    const sc = APP.scope || { kind: "all", value: "all" };
    return `${APP.vaultSeq}|${sc.kind}:${sc.value}|${APP.trAiPreset}|${APP.trAiStart}|${APP.trAiEnd}|${APP.trAiAggregate ? 1 : 0}|${APP.lang || "en"}|${APP.ai && APP.ai.anonymizeDollars ? 1 : 0}`;
  }

  function resolveClientPeriodWindow(preset, startDate, endDate) {
    const now = new Date();
    const today = todayIso();
    const iso = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    const p = String(preset || "1M").toUpperCase();
    if (p === "CUSTOM" && startDate && endDate) {
      const s = startDate <= endDate ? startDate : endDate;
      const e = startDate <= endDate ? endDate : startDate;
      return { preset: "CUSTOM", startDate: s, endDate: e, label: `${s} to ${e}` };
    }
    if (p === "7D") {
      const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 7);
      return { preset: "7D", startDate: iso(d), endDate: today, label: "Last 7 Days" };
    }
    if (p === "1M") {
      const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 30);
      return { preset: "1M", startDate: iso(d), endDate: today, label: "Last 30 Days" };
    }
    if (p === "PREV_M") {
      const s = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      const e = new Date(now.getFullYear(), now.getMonth(), 0);
      return { preset: "PREV_M", startDate: iso(s), endDate: iso(e), label: "Last Month" };
    }
    if (p === "3M") {
      const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 90);
      return { preset: "3M", startDate: iso(d), endDate: today, label: "Last 90 Days" };
    }
    if (p === "PREV_Q") {
      const qIdx = Math.floor(now.getMonth() / 3);
      const prevQStartMonth = (qIdx - 1) * 3;
      const s = new Date(now.getFullYear(), prevQStartMonth, 1);
      const e = new Date(now.getFullYear(), prevQStartMonth + 3, 0);
      return { preset: "PREV_Q", startDate: iso(s), endDate: iso(e), label: "Last Quarter" };
    }
    if (p === "YTD") {
      return { preset: "YTD", startDate: `${now.getFullYear()}-01-01`, endDate: today, label: `YTD ${now.getFullYear()}` };
    }
    if (p === "1Y") {
      const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 365);
      return { preset: "1Y", startDate: iso(d), endDate: today, label: "Last 12 Months" };
    }
    if (p === "PREV_Y") {
      const y = now.getFullYear() - 1;
      return { preset: "PREV_Y", startDate: `${y}-01-01`, endDate: `${y}-12-31`, label: `Full Year ${y}` };
    }
    return { preset: "ALL", startDate: "2000-01-01", endDate: today, label: "All Time" };
  }

  function computeClientFallbackTradingMetrics() {
    // Offline file:// fallback when local server is not running
    const d = APP.derived;
    const aggOn = Boolean(APP.trAiAggregate);
    const win = resolveClientPeriodWindow(APP.trAiPreset, APP.trAiStart, APP.trAiEnd);
    const totalNw = (d && d.kpis && d.kpis.totalNetWorth) || 0;
    const cash = (d && d.kpis && d.kpis.totalCash) || 0;
    const nwBase = Math.max(Math.abs(totalNw), 1);

    // Build period aggregated daily orders (same symbol + activity type on same day across ALL accounts)
    const rawTxs = (APP.vault && Array.isArray(APP.vault.transactions)) ? APP.vault.transactions : [];
    const tradeCats = new Set(["trade_buy", "trade_sell", "trade_short", "trade_cover", "reinvestment"]);
    const aggMap = new Map();
    let rawOrderCount = 0;
    for (const tx of rawTxs) {
      if (!tx || tx.isSweep || !tradeCats.has(tx.category)) continue;
      const td = String(tx.date || "").slice(0, 10);
      const sym = String(tx.symbol || "").trim().toUpperCase();
      if (!td || !sym || td < win.startDate || td > win.endDate) continue;
      const qty = Math.abs(Number(tx.quantity || 0));
      if (qty <= 1e-8) continue;
      const px = Number(tx.price || 0) || (Math.abs(Number(tx.amount || 0)) / qty);
      if (px <= 0) continue;
      const atype = tx.category === "trade_buy" ? "BUY"
        : (tx.category === "trade_sell" ? "SELL"
          : (tx.category === "trade_short" ? "SHORT"
            : (tx.category === "trade_cover" ? "COVER" : "REINVESTMENT")));
      const notional = Math.abs(qty * px);
      const fees = Math.abs(Number(tx.fees || 0)) + Math.abs(Number(tx.commission || 0));
      rawOrderCount++;
      const k = `${td}|${sym}|${atype}`;
      let rec = aggMap.get(k);
      if (!rec) {
        rec = {
          date: td, symbol: sym, description: String(tx.description || sym),
          activityType: atype, side: (atype === "BUY" || atype === "COVER" || atype === "REINVESTMENT") ? "BUY" : "SELL",
          quantity: 0, notional: 0, fees: 0, rawOrderCount: 0,
          leverage: 1, isInverse: false, isOption: false,
        };
        aggMap.set(k, rec);
      }
      rec.quantity += qty;
      rec.notional += notional;
      rec.fees += fees;
      rec.rawOrderCount++;
    }
    const aggregatedOrders = Array.from(aggMap.values()).map((r) => ({
      date: r.date,
      symbol: r.symbol,
      description: r.description,
      activityType: r.activityType,
      side: r.side,
      quantity: +r.quantity.toFixed(6),
      avgPrice: r.quantity > 1e-8 ? +(r.notional / r.quantity).toFixed(4) : 0,
      notional: +r.notional.toFixed(2),
      pctOfNetWorth: +((r.notional / nwBase) * 100).toFixed(2),
      fees: +r.fees.toFixed(2),
      rawOrderCount: r.rawOrderCount,
      leverage: r.leverage,
      isInverse: r.isInverse,
      isOption: r.isOption,
    })).sort((a, b) => a.date.localeCompare(b.date) || a.symbol.localeCompare(b.symbol));

    const allRts = aggOn && d && d.trading && d.trading.aggregatedPerformance
      ? (d.trading.aggregatedPerformance.roundTrips || [])
      : ((d && d.trading && d.trading.roundTrips) || []);
    const rts = allRts.filter((rt) => rt.closeDate >= win.startDate && rt.closeDate <= win.endDate);
    const wins = rts.filter((r) => r.pnl > 0.01);
    const losses = rts.filter((r) => r.pnl < -0.01);
    const realized = rts.reduce((s, r) => s + Number(r.pnl || 0), 0);
    const gProf = wins.reduce((s, r) => s + Number(r.pnl || 0), 0);
    const gLoss = Math.abs(losses.reduce((s, r) => s + Number(r.pnl || 0), 0));
    const avgWin = wins.length ? gProf / wins.length : 0;
    const avgLoss = losses.length ? -(gLoss / losses.length) : 0;
    const winRate = rts.length ? (wins.length / rts.length) * 100 : 0;
    const pf = gLoss > 0 ? +(gProf / gLoss).toFixed(2) : (gProf > 0 ? 999 : 0);
    const payoff = gLoss > 0 && wins.length && losses.length ? +(avgWin / Math.abs(avgLoss)).toFixed(2) : 0;
    const expD = rts.length ? realized / rts.length : 0;
    const avgHold = rts.length ? rts.reduce((s, r) => s + Number(r.holdDays || 0), 0) / rts.length : 0;
    const avgHoldW = wins.length ? wins.reduce((s, r) => s + Number(r.holdDays || 0), 0) / wins.length : 0;
    const avgHoldL = losses.length ? losses.reduce((s, r) => s + Number(r.holdDays || 0), 0) / losses.length : 0;
    const disp = avgHoldW > 0 ? +(avgHoldL / avgHoldW).toFixed(2) : 0;
    const sizes = aggOn && aggregatedOrders.length
      ? aggregatedOrders.map((a) => a.notional)
      : rts.map((r) => Math.abs(Number(r.notional || ((r.quantity || 0) * (r.entryPrice || 0)))));
    const avgSize = sizes.length ? sizes.reduce((s, v) => s + v, 0) / sizes.length : 0;
    const maxSize = sizes.length ? Math.max(...sizes) : 0;
    const maxOrd = aggOn && aggregatedOrders.length
      ? aggregatedOrders.reduce((best, cur) => (cur.notional > (best ? best.notional : -1) ? cur : best), null)
      : null;
    const totalFees = aggOn && aggregatedOrders.length
      ? +aggregatedOrders.reduce((s, a) => s + Number(a.fees || 0), 0).toFixed(2)
      : +rts.reduce((s, r) => s + Number(r.fees || 0), 0).toFixed(2);
    const symPnl = new Map();
    for (const rt of rts) {
      symPnl.set(rt.symbol, (symPnl.get(rt.symbol) || 0) + Number(rt.pnl || 0));
    }
    const symArr = Array.from(symPnl.entries()).map(([symbol, pnl]) => ({ symbol, pnl: +pnl.toFixed(2) }));
    const topWinners = symArr.filter((x) => x.pnl > 0).sort((a, b) => b.pnl - a.pnl).slice(0, 6);
    const topLosers = symArr.filter((x) => x.pnl < 0).sort((a, b) => a.pnl - b.pnl).slice(0, 6);
    const days = Math.max(1, Math.round((isoToMs(win.endDate) - isoToMs(win.startDate)) / 86400000) + 1);

    const metrics = {
      period: {
        preset: win.preset,
        label: win.label,
        startDate: win.startDate,
        endDate: win.endDate,
        calendarDays: days,
        scope: APP.scope || { kind: "all", value: "all", label: "All Accounts" },
        aggregatedTrades: aggOn,
        ignoreAccountTypes: aggOn,
      },
      aggregation: {
        enabled: aggOn,
        mode: aggOn ? "aggregated_daily_cross_account" : "per_account_raw",
        ignoreAccountTypes: aggOn,
        rule: "Same symbol + same activity type on the same day across all accounts treated as 1 trade",
        rawOrderCount,
        aggregatedTradeCount: aggregatedOrders.length,
        reductionPct: rawOrderCount > 0 ? +(((rawOrderCount - aggregatedOrders.length) / rawOrderCount) * 100).toFixed(1) : 0,
        aggregatedOrders,
      },
      netWorthContext: {
        totalNetWorth: +totalNw.toFixed(2),
        liquidNetWorth: +totalNw.toFixed(2),
        scopedNetWorth: +totalNw.toFixed(2),
        fixedAssetsTotal: 0,
        cashReserve: +cash.toFixed(2),
        cashReservePctOfNetWorth: +((cash / nwBase) * 100).toFixed(2),
        liabilitiesTotal: 0,
        periodStartNetWorth: +totalNw.toFixed(2),
        periodEndNetWorth: +totalNw.toFixed(2),
        periodNetWorthChange: 0,
        periodNetWorthChangePct: 0,
        periodNetWorthMaxDrawdown: 0,
        periodNetWorthMaxDrawdownPct: 0,
        ulcerIndex: 0,
      },
      performance: {
        closedTrades: rts.length,
        rawOrderFills: aggOn ? aggregatedOrders.length : rawOrderCount,
        rawUnaggregatedFills: rawOrderCount,
        unsettledOrdersIncluded: 0,
        longTrades: rts.filter((r) => r.side === "LONG").length,
        shortTrades: rts.filter((r) => r.side === "SHORT").length,
        optionFills: 0,
        totalRealizedPnl: +realized.toFixed(2),
        realizedPnlPctOfNetWorth: +((realized / nwBase) * 100).toFixed(2),
        grossProfit: +gProf.toFixed(2),
        grossLoss: +(-gLoss).toFixed(2),
        totalFees,
        feesPctOfGrossProfit: gProf > 0 ? +((totalFees / gProf) * 100).toFixed(2) : 0,
        wins: wins.length,
        losses: losses.length,
        breakeven: rts.length - wins.length - losses.length,
        winRatePct: +winRate.toFixed(1),
        lossRatePct: +(100 - winRate).toFixed(1),
        profitFactor: pf,
        payoffRatio: payoff,
        avgWin: +avgWin.toFixed(2),
        avgLoss: +avgLoss.toFixed(2),
        expectancyDollar: +expD.toFixed(2),
        expectancyPct: 0,
        medianTradePnl: 0,
        medianTradeReturnPct: 0,
        stdDevTradeReturnPct: 0,
        largestWin: null,
        largestLoss: null,
      },
      riskMetrics: {
        riskScore: maxSize / nwBase > 0.15 ? 55 : 25,
        riskLevel: maxSize / nwBase > 0.15 ? "MODERATE" : "CONSERVATIVE",
        realizedMaxDrawdown: 0,
        realizedMaxDrawdownPctOfNetWorth: 0,
        recoveryFactor: 0,
        sharpeRatio: 0,
        sortinoRatio: 0,
        calmarRatio: 0,
        sqn: 0,
        kellyCriterionPct: 0,
        halfKellyPct: 0,
        var95Dollar: 0,
        var95PctOfNetWorth: 0,
        cvar95Dollar: 0,
        cvar95PctOfNetWorth: 0,
        tailRatio: 0,
        returnSkewness: 0,
        maxWinStreak: 0,
        maxLossStreak: 0,
        avgPositionSizeDollar: +avgSize.toFixed(2),
        avgPositionSizePctOfNetWorth: +((avgSize / nwBase) * 100).toFixed(2),
        medianPositionSizeDollar: +avgSize.toFixed(2),
        medianPositionSizePctOfNetWorth: +((avgSize / nwBase) * 100).toFixed(2),
        maxSingleTradeDollar: +maxSize.toFixed(2),
        maxSingleTradePctOfNetWorth: +((maxSize / nwBase) * 100).toFixed(2),
        maxSingleTradeSymbol: maxOrd ? maxOrd.symbol : "",
        maxSingleTradeDate: maxOrd ? maxOrd.date : "",
        totalTradedVolume: +sizes.reduce((s, v) => s + v, 0).toFixed(2),
        turnoverRatio: +(sizes.reduce((s, v) => s + v, 0) / nwBase).toFixed(2),
        annualizedTurnoverRatio: 0,
        leveragedEtfPctOfVolume: 0,
        cryptoPctOfVolume: 0,
        currentLeveragedExposure: 0,
        currentLeveragedPctOfNetWorth: 0,
        currentInverseExposure: 0,
        currentInversePctOfNetWorth: 0,
        currentCryptoExposure: 0,
        currentCryptoPctOfNetWorth: 0,
        currentOptionsExposure: 0,
        currentOptionsPctOfNetWorth: 0,
        impliedGrossLeverage: 1.0,
        top1HoldingPctOfNetWorth: 0,
        top3HoldingsPctOfNetWorth: 0,
        top5HoldingsPctOfNetWorth: 0,
        herfindahlIndex: 0,
        effectivePositionCount: 0,
        topOpenHoldings: [],
      },
      styleAndBehavior: {
        primaryStyle: rts.length === 0 ? "Passive / Buy-and-Hold" : (avgHold <= 5 ? "Active Short-Term Swing Trader" : "Swing / Position Trader"),
        styleTags: ["Offline Mode Preview"],
        tradesPerWeek: +((rts.length / Math.max(days / 7, 1))).toFixed(2),
        avgHoldDays: +avgHold.toFixed(1),
        medianHoldDays: +avgHold.toFixed(1),
        avgHoldDaysWins: +avgHoldW.toFixed(1),
        avgHoldDaysLosses: +avgHoldL.toFixed(1),
        dispositionRatio: disp,
        horizonBreakdownPct: { dayTrades0d: 0, shortSwing1to7d: 0, swing8to30d: 0, position31to180d: 0, longTerm180dPlus: 0 },
        winAfterWinRatePct: 0,
        winAfterLossRatePct: 0,
        sizeUpAfterLossPct: 0,
        revengeTradeSignals: 0,
        revengeTradePnl: 0,
        bullBearDirectionFlips: 0,
        flipExamples: [],
        overtradingDayCount: 0,
        busiestDay: null,
      },
      breakdowns: { topWinners, topLosers, mostActiveTickers: [], byWeekday: [], byMonth: [], byTaxBucket: [] },
    };
    const aggNoteZh = aggOn ? "（采用跨账户按日聚合模式，不区分账户类型：请完全忽略不同账户类型与税务分类，仅将全部交易视为统一账簿并结合总净资产评估）" : "";
    const aggNoteEn = aggOn ? " (AGGREGATED ACCOUNT-TYPE-AGNOSTIC MODE: all same-day orders with the same symbol & activity type across all accounts are merged into 1 trade; do NOT segment or recommend by account/tax bucket types)" : "";
    const prompt = isZh()
      ? `请全程使用简体中文，结合我的总净资产全面分析我在 ${win.label}（${win.startDate} 至 ${win.endDate}）的交易绩效、交易风格、量化指标与基于总净资产的风险审计${aggNoteZh}，并给出可执行的风控规则。\n\n已验证指标 JSON：\n\`\`\`json\n${JSON.stringify(metrics, null, 2)}\n\`\`\``
      : `Analyze my trading performance, trading style, and net-worth-aware risk profile for ${win.label} (${win.startDate} to ${win.endDate})${aggNoteEn}.\n\nVerified Metrics JSON:\n\`\`\`json\n${JSON.stringify(metrics, null, 2)}\n\`\`\``;
    return { metrics, fullPrompt: prompt };
  }

  function localizeRiskLevel(lvl) {
    const up = String(lvl || "CONSERVATIVE").toUpperCase();
    if (!isZh()) return up;
    const map = { CONSERVATIVE: "保守型", MODERATE: "稳健型", HIGH: "高风险", EXTREME: "极高风险" };
    return map[up] || up;
  }

  function localizeTaxBucket(bk) {
    const key = String(bk || "other").toLowerCase();
    if (!isZh()) {
      const enMap = {
        tax_deferred: "Tax-Deferred",
        tax_free: "Tax-Free",
        taxable: "Taxable",
        hsa: "HSA",
        cash: "Cash / Bank",
        fixed_asset: "Fixed Asset",
        other: "Other",
      };
      return enMap[key] || bk;
    }
    const zhMap = {
      tax_deferred: "延税账户",
      tax_free: "免税账户",
      taxable: "应税账户",
      hsa: "HSA 账户",
      cash: "现金 / 银行",
      fixed_asset: "固定资产",
      other: "其他",
    };
    return zhMap[key] || bk;
  }

  function getReportDisplayInfo(report) {
    const uiLang = isZh() ? "zh" : "en";
    if (!report || typeof report !== "object") {
      return { markdown: "", displayLang: uiLang, origLang: "en", hasZh: false, hasEn: false, needsTranslation: false };
    }
    const origLang = String(report.language || "en").toLowerCase().startsWith("zh") ? "zh" : "en";
    const trMap = (report.translations && typeof report.translations === "object") ? report.translations : {};
    const zhText = String(trMap.zh || (origLang === "zh" ? report.markdown : "") || "").trim();
    const enText = String(trMap.en || (origLang === "en" ? report.markdown : "") || "").trim();
    const hasZh = Boolean(zhText);
    const hasEn = Boolean(enText);
    if (uiLang === "zh") {
      if (hasZh) {
        return { markdown: zhText, displayLang: "zh", origLang, hasZh, hasEn, needsTranslation: false };
      }
      const fb = enText || String(report.markdown || "");
      return { markdown: fb, displayLang: "en", origLang, hasZh, hasEn, needsTranslation: Boolean(fb) };
    }
    if (hasEn) {
      return { markdown: enText, displayLang: "en", origLang, hasZh, hasEn, needsTranslation: false };
    }
    const fb = zhText || String(report.markdown || "");
    return { markdown: fb, displayLang: "zh", origLang, hasZh, hasEn, needsTranslation: Boolean(fb) };
  }

  // --- XSS-Safe Zero-Dependency Markdown Renderer (NEVER uses innerHTML) ---
  function appendInlineMarkdown(parent, text) {
    const s = String(text || "");
    const tokRe = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|\*[^*\n]+\*)/g;
    let last = 0;
    let m;
    while ((m = tokRe.exec(s)) !== null) {
      if (m.index > last) {
        parent.appendChild(document.createTextNode(s.slice(last, m.index)));
      }
      const tok = m[0];
      if (tok.startsWith("`") && tok.endsWith("`")) {
        const code = document.createElement("code");
        code.textContent = tok.slice(1, -1);
        parent.appendChild(code);
      } else if ((tok.startsWith("**") && tok.endsWith("**")) || (tok.startsWith("__") && tok.endsWith("__"))) {
        const strong = document.createElement("strong");
        strong.textContent = tok.slice(2, -2);
        parent.appendChild(strong);
      } else if (tok.startsWith("*") && tok.endsWith("*")) {
        const em = document.createElement("em");
        em.textContent = tok.slice(1, -1);
        parent.appendChild(em);
      } else {
        parent.appendChild(document.createTextNode(tok));
      }
      last = tokRe.lastIndex;
    }
    if (last < s.length) {
      parent.appendChild(document.createTextNode(s.slice(last)));
    }
  }

  function splitMdTableRow(line) {
    const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
    return trimmed.split("|").map((c) => c.trim());
  }

  function isMdTableSep(line) {
    return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line || "");
  }

  function renderSafeMarkdown(container, mdText) {
    clearEl(container);
    const lines = String(mdText || "").replace(/\r\n/g, "\n").split("\n");
    const frag = document.createDocumentFragment();
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) {
        i++;
        continue;
      }

      // Fenced code block
      if (trimmed.startsWith("```")) {
        const codeLines = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith("```")) {
          codeLines.push(lines[i]);
          i++;
        }
        if (i < lines.length) i++;
        const pre = document.createElement("pre");
        pre.className = "tr-ai-md-pre";
        const code = document.createElement("code");
        code.textContent = codeLines.join("\n");
        pre.appendChild(code);
        frag.appendChild(pre);
        continue;
      }

      // Horizontal rule
      if (/^([-*_])\1{2,}$/.test(trimmed)) {
        const hr = document.createElement("hr");
        hr.className = "tr-ai-md-hr";
        frag.appendChild(hr);
        i++;
        continue;
      }

      // Heading (# to ####)
      const hMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed);
      if (hMatch) {
        const lvl = hMatch[1].length;
        const tag = lvl === 1 ? "h2" : (lvl === 2 ? "h3" : (lvl === 3 ? "h4" : "h5"));
        const h = document.createElement(tag);
        h.className = `tr-ai-md-h${lvl}`;
        appendInlineMarkdown(h, hMatch[2].trim());
        frag.appendChild(h);
        i++;
        continue;
      }

      // Markdown pipe table
      if (trimmed.includes("|") && i + 1 < lines.length && isMdTableSep(lines[i + 1])) {
        const headers = splitMdTableRow(trimmed);
        i += 2;
        const wrap = document.createElement("div");
        wrap.className = "tr-ai-md-table-wrap";
        const tbl = document.createElement("table");
        tbl.className = "data-table tr-ai-md-table";
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        for (const hc of headers) {
          const th = document.createElement("th");
          appendInlineMarkdown(th, hc);
          htr.appendChild(th);
        }
        thead.appendChild(htr);
        tbl.appendChild(thead);

        const tbody = document.createElement("tbody");
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          const cells = splitMdTableRow(lines[i]);
          const tr = document.createElement("tr");
          for (let ci = 0; ci < Math.max(headers.length, cells.length); ci++) {
            const td = document.createElement("td");
            appendInlineMarkdown(td, cells[ci] || "");
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
          i++;
        }
        tbl.appendChild(tbody);
        wrap.appendChild(tbl);
        frag.appendChild(wrap);
        continue;
      }

      // Blockquote
      if (trimmed.startsWith(">")) {
        const qLines = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          qLines.push(lines[i].trim().replace(/^>\s?/, ""));
          i++;
        }
        const bq = document.createElement("blockquote");
        bq.className = "tr-ai-md-quote";
        appendInlineMarkdown(bq, qLines.join(" "));
        frag.appendChild(bq);
        continue;
      }

      // Unordered list
      if (/^[-*•]\s+/.test(trimmed)) {
        const ul = document.createElement("ul");
        ul.className = "tr-ai-md-list";
        while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
          const li = document.createElement("li");
          appendInlineMarkdown(li, lines[i].replace(/^\s*[-*•]\s+/, ""));
          ul.appendChild(li);
          i++;
        }
        frag.appendChild(ul);
        continue;
      }

      // Ordered list
      if (/^\d+\.\s+/.test(trimmed)) {
        const ol = document.createElement("ol");
        ol.className = "tr-ai-md-list";
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          const li = document.createElement("li");
          appendInlineMarkdown(li, lines[i].replace(/^\s*\d+\.\s+/, ""));
          ol.appendChild(li);
          i++;
        }
        frag.appendChild(ol);
        continue;
      }

      // Paragraph (accumulate consecutive plain lines)
      const pLines = [];
      while (
        i < lines.length
        && lines[i].trim()
        && !/^(#{1,4}\s+|```|[-*_]{3,}$|>|[-*•]\s+|\d+\.\s+)/.test(lines[i].trim())
        && !(lines[i].includes("|") && i + 1 < lines.length && isMdTableSep(lines[i + 1]))
      ) {
        pLines.push(lines[i].trim());
        i++;
      }
      const p = document.createElement("p");
      p.className = "tr-ai-md-p";
      appendInlineMarkdown(p, pLines.join(" "));
      frag.appendChild(p);
    }

    container.appendChild(frag);
  }

  // --- Quant Metrics Cards Renderer ---
  function fmtRatioVal(val, suffix = "") {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) return "--";
    const n = Number(val);
    if (n >= 999) return `∞${suffix}`;
    return `${n.toFixed(2)}${suffix}`;
  }

  function makeMetricRow(label, value, { cls = "", sub = "", title = "" } = {}) {
    return el("div", { class: "tr-ai-mrow", title: title || "" }, [
      el("span", { class: "tr-ai-mk", text: label }),
      el("span", { class: "tr-ai-mv-wrap" }, [
        el("span", { class: `tr-ai-mv ${cls}`, text: value }),
        sub ? el("span", { class: "tr-ai-msub", text: sub }) : null,
      ]),
    ]);
  }

  function renderTradingAiMetricsCards() {
    const grid = document.getElementById("tr-ai-metrics-grid");
    const strip = document.getElementById("tr-ai-breakdowns-strip");
    const ctxEl = document.getElementById("tr-ai-context-meta");
    if (!grid) return;

    if (trAiLoading && !APP.trAiMetrics) {
      clearEl(grid);
      grid.appendChild(el("div", { class: "tr-ai-card tr-ai-loading-card", text: "Computing quantitative trading & net-worth risk metrics…" }));
      if (strip) strip.hidden = true;
      return;
    }

    if (trAiLoadError && !APP.trAiMetrics) {
      clearEl(grid);
      grid.appendChild(el("div", { class: "tr-ai-card tr-ai-err-card", text: trAiLoadError }));
      if (strip) strip.hidden = true;
      return;
    }

    const m = APP.trAiMetrics;
    if (!m) return;

    const per = m.period || {};
    const agg = m.aggregation || {};
    const nw = m.netWorthContext || {};
    const pf = m.performance || {};
    const rk = m.riskMetrics || {};
    const sb = m.styleAndBehavior || {};
    const bd = m.breakdowns || {};
    const isAggMode = Boolean(agg.enabled || APP.trAiAggregate);

    const aggBadge = document.getElementById("tr-ai-agg-summary-badge");
    if (aggBadge) {
      const rawCnt = Number(agg.rawOrderCount || 0);
      const aggCnt = Number(agg.aggregatedTradeCount || 0);
      if (rawCnt > 0) {
        aggBadge.hidden = false;
        const red = Number(agg.reductionPct || 0);
        aggBadge.className = `tr-ai-agg-summary-badge${isAggMode ? " active" : ""}`;
        aggBadge.textContent = isZh()
          ? `${rawCnt} 笔原始订单 → ${aggCnt} 笔按日聚合交易${red > 0 ? ` (-${red.toFixed(0)}%)` : ""}`
          : `${rawCnt} raw orders → ${aggCnt} daily trades${red > 0 ? ` (-${red.toFixed(0)}%)` : ""}`;
      } else {
        aggBadge.hidden = true;
      }
    }

    if (ctxEl) {
      clearEl(ctxEl);
      const rawScope = per.scope || APP.scope;
      const scopeLabel = (rawScope && rawScope.kind === "account")
        ? fmtScopeLabel(rawScope)
        : (per.scopeLabel || fmtScopeLabel(rawScope));
      const daysTxt = isZh() ? `${per.calendarDays || 0}天` : `${per.calendarDays || 0}d`;
      ctxEl.appendChild(el("span", { class: "tr-ai-ctx-pill", text: `${per.startDate || "--"} → ${per.endDate || "--"} (${daysTxt})` }));
      if (isAggMode) {
        ctxEl.appendChild(el("span", {
          class: "tr-ai-ctx-pill tr-ai-ctx-agg",
          text: isZh() ? "按日聚合 • 不区分账户类型" : "Aggregated • All Account Types",
        }));
      } else {
        ctxEl.appendChild(el("span", { class: "tr-ai-ctx-pill", text: isZh() ? `范围：${nwTr(scopeLabel)}` : `Scope: ${scopeLabel}` }));
      }
      ctxEl.appendChild(el("span", { class: "tr-ai-ctx-pill tr-ai-ctx-nw", text: isZh() ? `总净资产：${fmtMoney(nw.totalNetWorth || 0, { compact: true })}` : `Total Net Worth: ${fmtMoney(nw.totalNetWorth || 0, { compact: true })}` }));
      if (APP.ai && APP.ai.anonymizeDollars) {
        ctxEl.appendChild(el("span", { class: "tr-ai-ctx-pill tr-ai-ctx-priv", text: nwTr("Privacy: % of NW only") }));
      }
    }

    clearEl(grid);

    // Card 1: Performance & Expectancy
    const pnlCls = (pf.totalRealizedPnl || 0) >= 0 ? "pos" : "neg";
    const nwTag = isZh() ? "净资产" : "NW";
    const rawUnagg = Number(pf.rawUnaggregatedFills || agg.rawOrderCount || pf.rawOrderFills || 0);
    const card1PillTxt = isAggMode
      ? (isZh()
        ? `${pf.closedTrades || 0} 笔平仓 • ${pf.rawOrderFills || 0} 笔聚合 (原 ${rawUnagg})`
        : `${pf.closedTrades || 0} closed • ${pf.rawOrderFills || 0} agg (from ${rawUnagg})`)
      : (isZh()
        ? `${pf.closedTrades || 0} 笔平仓 • ${pf.rawOrderFills || 0} 次成交`
        : `${pf.closedTrades || 0} trades • ${pf.rawOrderFills || 0} fills`);
    const card1 = el("div", { class: "tr-ai-card" }, [
      el("div", { class: "tr-ai-card-head" }, [
        el("span", { class: "tr-ai-card-title", text: "Performance & Expectancy" }),
        el("span", {
          class: `tr-ai-pill ${pnlCls}`,
          text: card1PillTxt,
        }),
      ]),
      el("div", { class: "tr-ai-mlist" }, [
        makeMetricRow(
          "Realized P&L",
          fmtMoney(pf.totalRealizedPnl || 0, { signed: true }),
          { cls: pnlCls, sub: `${fmtPct(pf.realizedPnlPctOfNetWorth || 0)} ${nwTag}` }
        ),
        makeMetricRow(
          "Win Rate",
          `${Number(pf.winRatePct || 0).toFixed(1)}%`,
          { sub: `${pf.wins || 0}W / ${pf.losses || 0}L${pf.unsettledOrdersIncluded ? (isZh() ? ` (+${pf.unsettledOrdersIncluded} 今日)` : ` (+${pf.unsettledOrdersIncluded} today)`) : ""}` }
        ),
        makeMetricRow(
          "Profit Factor / Payoff",
          `${fmtRatioVal(pf.profitFactor)} / ${fmtRatioVal(pf.payoffRatio)}x`,
          { cls: (pf.profitFactor || 0) >= 1.2 ? "pos" : ((pf.profitFactor || 0) > 0 && (pf.profitFactor || 0) < 1 ? "neg" : "") }
        ),
        makeMetricRow(
          "Expectancy / Trade",
          fmtMoney(pf.expectancyDollar || 0, { signed: true }),
          { cls: (pf.expectancyDollar || 0) >= 0 ? "pos" : "neg", sub: fmtPct(pf.expectancyPct || 0) }
        ),
        makeMetricRow(
          "Avg Win / Avg Loss",
          `${fmtMoney(pf.avgWin || 0, { compact: true, signed: true })} / ${fmtMoney(pf.avgLoss || 0, { compact: true, signed: true })}`
        ),
        makeMetricRow(
          "Sharpe / Sortino / SQN",
          `${fmtRatioVal(rk.sharpeRatio)} / ${fmtRatioVal(rk.sortinoRatio)} / ${fmtRatioVal(rk.sqn)}`
        ),
        makeMetricRow(
          "Fees & Drag",
          fmtMoney(pf.totalFees || 0),
          { sub: pf.feesPctOfGrossProfit ? (isZh() ? `占毛利 ${Number(pf.feesPctOfGrossProfit).toFixed(1)}%` : `${Number(pf.feesPctOfGrossProfit).toFixed(1)}% of gross`) : "" }
        ),
      ]),
    ]);

    // Card 2: Risk & Drawdown vs Total Net Worth
    const riskLvl = String(rk.riskLevel || "CONSERVATIVE").toUpperCase();
    const riskCls = riskLvl === "EXTREME" ? "extreme" : (riskLvl === "HIGH" ? "high" : (riskLvl === "MODERATE" ? "moderate" : "conservative"));
    const periodNwRetPct = nw.periodNetWorthReturnPct !== undefined ? nw.periodNetWorthReturnPct : (nw.periodNetWorthChangePct || 0);
    const card2 = el("div", { class: "tr-ai-card" }, [
      el("div", { class: "tr-ai-card-head" }, [
        el("span", { class: "tr-ai-card-title", text: "Risk & Drawdown vs Net Worth" }),
        el("span", { class: `tr-ai-risk-badge ${riskCls}`, text: `${localizeRiskLevel(riskLvl)} (${rk.riskScore || 0}/100)` }),
      ]),
      el("div", { class: "tr-ai-mlist" }, [
        makeMetricRow(
          "Portfolio NW Max DD",
          fmtMoney(-(nw.periodNetWorthMaxDrawdown || 0), { compact: true, signed: true }),
          { cls: (nw.periodNetWorthMaxDrawdownPct || 0) >= 10 ? "neg" : "", sub: `-${Number(nw.periodNetWorthMaxDrawdownPct || 0).toFixed(2)}% ${nwTag}` }
        ),
        makeMetricRow(
          "Realized Trade Max DD",
          fmtMoney(-(rk.realizedMaxDrawdown || 0), { compact: true, signed: true }),
          { cls: (rk.realizedMaxDrawdownPctOfNetWorth || 0) >= 5 ? "neg" : "", sub: `-${Number(rk.realizedMaxDrawdownPctOfNetWorth || 0).toFixed(2)}% ${nwTag}` }
        ),
        makeMetricRow(
          "95% VaR / CVaR (Tail)",
          `${Number(rk.var95PctOfNetWorth || 0).toFixed(2)}% / ${Number(rk.cvar95PctOfNetWorth || 0).toFixed(2)}% ${nwTag}`,
          { sub: `${fmtMoney(-(rk.var95Dollar || 0), { compact: true })} / ${fmtMoney(-(rk.cvar95Dollar || 0), { compact: true })}` }
        ),
        makeMetricRow(
          "Kelly / Half-Kelly",
          `${Number(rk.kellyCriterionPct || 0).toFixed(1)}% / ${Number(rk.halfKellyPct || 0).toFixed(1)}%`,
          { title: "Theoretical optimal bankroll fraction based on period win rate & payoff ratio" }
        ),
        makeMetricRow(
          "Recovery / Calmar / Ulcer",
          `${fmtRatioVal(rk.recoveryFactor)} / ${fmtRatioVal(rk.calmarRatio)} / ${Number(nw.ulcerIndex || 0).toFixed(2)}`
        ),
        makeMetricRow(
          "Max Win / Loss Streak",
          `${rk.maxWinStreak || 0}W / ${rk.maxLossStreak || 0}L`,
          { sub: isZh() ? `尾部比 ${fmtRatioVal(rk.tailRatio)} • 偏度 ${fmtRatioVal(rk.returnSkewness)}` : `Tail ${fmtRatioVal(rk.tailRatio)} • Skew ${fmtRatioVal(rk.returnSkewness)}` }
        ),
        makeMetricRow(
          "Period NW Change",
          fmtMoney(nw.periodNetWorthChange || 0, { compact: true, signed: true }),
          { cls: (nw.periodNetWorthChange || 0) >= 0 ? "pos" : "neg", sub: fmtPct(periodNwRetPct) }
        ),
      ]),
    ]);

    // Card 3: Position Sizing, Leverage & Concentration vs Net Worth
    const levWarn = (rk.currentLeveragedPctOfNetWorth || 0) >= 15 || (rk.leveragedEtfPctOfVolume || 0) >= 40;
    const cashPctNw = nw.cashPctOfNetWorth !== undefined ? nw.cashPctOfNetWorth : (nw.cashReservePctOfNetWorth || 0);
    const card3 = el("div", { class: "tr-ai-card" }, [
      el("div", { class: "tr-ai-card-head" }, [
        el("span", { class: "tr-ai-card-title", text: "Sizing, Leverage & Concentration" }),
        el("span", {
          class: `tr-ai-pill ${levWarn ? "neg" : ""}`,
          text: isZh() ? `隐含杠杆 ${Number(rk.impliedGrossLeverage || 1).toFixed(2)}x` : `Implied Lev ${Number(rk.impliedGrossLeverage || 1).toFixed(2)}x`,
        }),
      ]),
      el("div", { class: "tr-ai-mlist" }, [
        makeMetricRow(
          "Total / Liquid Net Worth",
          `${fmtMoney(nw.totalNetWorth || 0, { compact: true })} / ${fmtMoney(nw.liquidNetWorth || 0, { compact: true })}`,
          { sub: isZh() ? `现金 ${Number(cashPctNw).toFixed(1)}%` : `Cash ${Number(cashPctNw).toFixed(1)}%` }
        ),
        makeMetricRow(
          "Avg / Median Trade Size",
          `${Number(rk.avgPositionSizePctOfNetWorth || 0).toFixed(2)}% / ${Number(rk.medianPositionSizePctOfNetWorth || 0).toFixed(2)}% ${nwTag}`,
          { sub: fmtMoney(rk.avgPositionSizeDollar || 0, { compact: true }) }
        ),
        makeMetricRow(
          "Max Single Trade",
          `${Number(rk.maxSingleTradePctOfNetWorth || 0).toFixed(2)}% ${nwTag}`,
          {
            cls: (rk.maxSingleTradePctOfNetWorth || 0) >= 10 ? "neg" : "",
            sub: rk.maxSingleTradeSymbol ? `${rk.maxSingleTradeSymbol} (${fmtMoney(rk.maxSingleTradeDollar || 0, { compact: true })})` : "",
          }
        ),
        makeMetricRow(
          "Leveraged ETF Exposure",
          `${Number(rk.currentLeveragedPctOfNetWorth || 0).toFixed(2)}% ${nwTag}`,
          { cls: levWarn ? "neg" : "", sub: isZh() ? `占成交额 ${Number(rk.leveragedEtfPctOfVolume || 0).toFixed(1)}%` : `${Number(rk.leveragedEtfPctOfVolume || 0).toFixed(1)}% of vol` }
        ),
        makeMetricRow(
          "Inverse / Crypto / Options",
          `${Number(rk.currentInversePctOfNetWorth || 0).toFixed(1)}% / ${Number(rk.currentCryptoPctOfNetWorth || 0).toFixed(1)}% / ${Number(rk.currentOptionsPctOfNetWorth || 0).toFixed(1)}% ${nwTag}`
        ),
        makeMetricRow(
          "Top 1 / Top 3 / Top 5 NW",
          `${Number(rk.top1HoldingPctOfNetWorth || 0).toFixed(1)}% / ${Number(rk.top3HoldingsPctOfNetWorth || 0).toFixed(1)}% / ${Number(rk.top5HoldingsPctOfNetWorth || 0).toFixed(1)}%`,
          { sub: isZh() ? `HHI ${Math.round(rk.herfindahlIndex || 0)} (等效 ${Number(rk.effectivePositionCount || 0).toFixed(1)} 只)` : `HHI ${Math.round(rk.herfindahlIndex || 0)} (${Number(rk.effectivePositionCount || 0).toFixed(1)} eff)` }
        ),
        makeMetricRow(
          "Traded Volume / Turnover",
          fmtMoney(rk.totalTradedVolume || 0, { compact: true }),
          { sub: isZh() ? `${Number(rk.turnoverRatio || 0).toFixed(2)}x (年化 ${Number(rk.annualizedTurnoverRatio || 0).toFixed(1)}x)` : `${Number(rk.turnoverRatio || 0).toFixed(2)}x (${Number(rk.annualizedTurnoverRatio || 0).toFixed(1)}x/yr)` }
        ),
      ]),
    ]);

    // Card 4: Trading Style & Behavioral Diagnostics
    const hb = sb.horizonBreakdownPct || {};
    const dispVal = Number(sb.dispositionRatio || 0);
    const horizonBar = el("div", {
      class: "tr-ai-horizon-bar",
      title: `0d: ${hb.dayTrades0d || 0}% | 1-7d: ${hb.shortSwing1to7d || 0}% | 8-30d: ${hb.swing8to30d || 0}% | 31-180d: ${hb.position31to180d || 0}% | 180d+: ${hb.longTerm180dPlus || 0}%`,
    }, [
      el("span", { class: "hb-seg hb-day", style: { width: `${hb.dayTrades0d || 0}%` } }),
      el("span", { class: "hb-seg hb-short", style: { width: `${hb.shortSwing1to7d || 0}%` } }),
      el("span", { class: "hb-seg hb-swing", style: { width: `${hb.swing8to30d || 0}%` } }),
      el("span", { class: "hb-seg hb-pos", style: { width: `${hb.position31to180d || 0}%` } }),
      el("span", { class: "hb-seg hb-long", style: { width: `${hb.longTerm180dPlus || 0}%` } }),
    ]);

    const card4 = el("div", { class: "tr-ai-card" }, [
      el("div", { class: "tr-ai-card-head" }, [
        el("span", { class: "tr-ai-card-title", text: "Trading Style & Behavior" }),
        el("span", { class: "tr-ai-pill tr-ai-style-pill", text: nwTr(sb.primaryStyle || "Passive") }),
      ]),
      el("div", { class: "tr-ai-mlist" }, [
        makeMetricRow(
          "Pace / Heavy Days",
          isZh() ? `${Number(sb.tradesPerWeek || 0).toFixed(1)} 次/周` : `${Number(sb.tradesPerWeek || 0).toFixed(1)} / wk`,
          { sub: isZh() ? `${sb.overtradingDayCount || 0} 个高频日` : `${sb.overtradingDayCount || 0} high-activity day(s)` }
        ),
        makeMetricRow(
          "Avg Hold (Win vs Loss)",
          isZh() ? `${Number(sb.avgHoldDays || 0).toFixed(1)}天` : `${Number(sb.avgHoldDays || 0).toFixed(1)}d`,
          { sub: isZh() ? `盈 ${Number(sb.avgHoldDaysWins || 0).toFixed(1)}天 • 亏 ${Number(sb.avgHoldDaysLosses || 0).toFixed(1)}天` : `W: ${Number(sb.avgHoldDaysWins || 0).toFixed(1)}d • L: ${Number(sb.avgHoldDaysLosses || 0).toFixed(1)}d` }
        ),
        makeMetricRow(
          "Disposition Ratio",
          dispVal > 0 ? `${dispVal.toFixed(2)}x` : "--",
          {
            cls: dispVal >= 1.5 ? "neg" : (dispVal > 0 && dispVal <= 1.0 ? "pos" : ""),
            sub: dispVal >= 1.5 ? "Holds losers longer" : (dispVal > 0 ? "Balanced" : ""),
            title: "Avg Loss Hold Days / Avg Win Hold Days (>1.5x suggests holding losers too long)",
          }
        ),
        makeMetricRow(
          "Win After Win / Loss",
          `${Number(sb.winAfterWinRatePct || 0).toFixed(0)}% / ${Number(sb.winAfterLossRatePct || 0).toFixed(0)}%`
        ),
        makeMetricRow(
          "Post-Loss Size-Up / Revenge",
          `${Number(sb.sizeUpAfterLossPct || 0).toFixed(0)}% / ${sb.revengeTradeSignals || 0}`,
          { cls: (sb.revengeTradeSignals || 0) >= 2 ? "neg" : "" }
        ),
        makeMetricRow(
          "Bull ↔ Bear Direction Flips",
          String(sb.bullBearDirectionFlips || 0),
          {
            cls: (sb.bullBearDirectionFlips || 0) >= 2 ? "neg" : "",
            sub: (sb.flipExamples && sb.flipExamples.length) ? sb.flipExamples[0] : "",
          }
        ),
        el("div", { class: "tr-ai-horizon-wrap" }, [
          el("div", { class: "tr-ai-horizon-leg" }, [
            el("span", { text: isZh() ? `当日 ${Math.round(hb.dayTrades0d || 0)}%` : `0d ${Math.round(hb.dayTrades0d || 0)}%` }),
            el("span", { text: isZh() ? `1–7天 ${Math.round(hb.shortSwing1to7d || 0)}%` : `1–7d ${Math.round(hb.shortSwing1to7d || 0)}%` }),
            el("span", { text: isZh() ? `8–30天 ${Math.round(hb.swing8to30d || 0)}%` : `8–30d ${Math.round(hb.swing8to30d || 0)}%` }),
            el("span", { text: isZh() ? `31天+ ${Math.round((hb.position31to180d || 0) + (hb.longTerm180dPlus || 0))}%` : `31d+ ${Math.round((hb.position31to180d || 0) + (hb.longTerm180dPlus || 0))}%` }),
          ]),
          horizonBar,
        ]),
      ]),
    ]);

    grid.appendChild(card1);
    grid.appendChild(card2);
    grid.appendChild(card3);
    grid.appendChild(card4);

    // Breakdowns mini-strip (Top Winners, Top Losers, Tax Buckets)
    if (strip) {
      const topW = bd.topWinners || [];
      const topL = bd.topLosers || [];
      const taxB = bd.byTaxBucket || [];
      const tags = sb.styleTags || [];
      if (topW.length || topL.length || taxB.length || tags.length) {
        strip.hidden = false;
        clearEl(strip);
        if (tags.length) {
          strip.appendChild(el("div", { class: "tr-ai-bd-group" }, [
            el("span", { class: "tr-ai-bd-lbl", text: "Style Tags:" }),
            ...tags.slice(0, 5).map((tg) => el("span", { class: "tr-ai-tag", text: nwTr(tg) })),
          ]));
        }
        if (topW.length) {
          strip.appendChild(el("div", { class: "tr-ai-bd-group" }, [
            el("span", { class: "tr-ai-bd-lbl", text: "Top Winners:" }),
            ...topW.slice(0, 4).map((w) => el("span", { class: "tr-ai-tag pos", text: `${w.symbol} ${fmtMoney(w.pnl, { compact: true, signed: true })}` })),
          ]));
        }
        if (topL.length) {
          strip.appendChild(el("div", { class: "tr-ai-bd-group" }, [
            el("span", { class: "tr-ai-bd-lbl", text: "Top Losers:" }),
            ...topL.slice(0, 4).map((l) => el("span", { class: "tr-ai-tag neg", text: `${l.symbol} ${fmtMoney(l.pnl, { compact: true, signed: true })}` })),
          ]));
        }
        if (taxB.length) {
          strip.appendChild(el("div", { class: "tr-ai-bd-group" }, [
            el("span", { class: "tr-ai-bd-lbl", text: "Tax Buckets:" }),
            ...taxB.slice(0, 4).map((tb) => el("span", {
              class: "tr-ai-tag",
              text: isZh()
                ? `${localizeTaxBucket(tb.taxBucket)}：占成交 ${Number(tb.volumePct || 0).toFixed(0)}% (${fmtMoney(tb.realizedPnl || 0, { compact: true, signed: true })})`
                : `${localizeTaxBucket(tb.taxBucket)}: ${Number(tb.volumePct || 0).toFixed(0)}% vol (${fmtMoney(tb.realizedPnl || 0, { compact: true, signed: true })})`,
            })),
          ]));
        }
      } else {
        strip.hidden = true;
      }
    }

    if (isZh()) {
      translateDomTree(grid);
      if (strip && !strip.hidden) translateDomTree(strip);
    }
    renderAggregatedOrdersCard();
  }

  function localizeActivityLabel(atype) {
    const up = String(atype || "").toUpperCase();
    if (!isZh()) return up === "EXCHANGE_REALIZED" ? "EXCHANGE" : up;
    const map = {
      BUY: "买入",
      SELL: "卖出",
      SHORT: "做空",
      COVER: "平空",
      REINVESTMENT: "红利再投",
      EXCHANGE_REALIZED: "基金转换",
    };
    return map[up] || up;
  }

  function renderAggregatedOrdersCard() {
    const card = document.getElementById("tr-ai-agg-card");
    const tbody = document.getElementById("tr-ai-agg-tbody");
    const cntPill = document.getElementById("tr-ai-agg-count-pill");
    const csvBtn = document.getElementById("btn-tr-ai-agg-csv");
    const minBtn = document.getElementById("btn-tr-ai-agg-min");
    if (!card || !tbody) return;

    const m = APP.trAiMetrics;
    const agg = (m && m.aggregation) || null;
    const showCard = Boolean(APP.trAiAggregate && agg);
    card.hidden = !showCard;
    if (!showCard) return;

    card.classList.toggle("win-minimized", Boolean(APP.trAiAggMinimized));
    if (minBtn) {
      const minOn = Boolean(APP.trAiAggMinimized);
      minBtn.classList.toggle("active", minOn);
      minBtn.setAttribute("aria-pressed", String(minOn));
      minBtn.textContent = minOn ? "＋" : "─";
      minBtn.title = nwTr(minOn ? "Restore window" : "Minimize to title bar");
    }

    const allRows = Array.isArray(agg.aggregatedOrders) ? agg.aggregatedOrders : [];
    const q = String(APP.trAiAggSearch || "").trim().toLowerCase();
    const actF = String(APP.trAiAggActFilter || "").trim().toUpperCase();
    const filtered = allRows
      .filter((r) => {
        if (actF && String(r.activityType || "").toUpperCase() !== actF) return false;
        if (q && !`${r.symbol || ""} ${r.description || ""} ${r.date || ""} ${r.activityType || ""}`.toLowerCase().includes(q)) return false;
        return true;
      })
      .slice()
      .reverse(); // Newest trading date first for scanning

    if (cntPill) {
      cntPill.textContent = filtered.length === allRows.length
        ? String(allRows.length)
        : `${filtered.length}/${allRows.length}`;
    }
    if (csvBtn) csvBtn.disabled = filtered.length === 0;

    clearEl(tbody);
    if (!filtered.length) {
      tbody.appendChild(el("tr", {}, [
        el("td", {
          colspan: "9",
          class: "muted",
          style: { textAlign: "center", padding: "16px" },
          text: isZh() ? "当前周期内暂无可聚合的交易订单。" : "No aggregated trading orders in this period.",
        }),
      ]));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const r of filtered.slice(0, 300)) {
      const atype = String(r.activityType || "BUY").toUpperCase();
      const badgeCls = (atype === "BUY" || atype === "COVER" || atype === "REINVESTMENT") ? "buy" : "sell";
      const mergedCnt = Number(r.rawOrderCount || 1);
      frag.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: r.date || "--" }),
        el("td", {}, [
          el("div", { class: "sym-cell" }, [
            el("span", { class: "sym-ticker", text: r.symbol || "--" }),
            r.description && r.description !== r.symbol ? el("span", { class: "sym-desc", text: r.description }) : null,
          ]),
        ]),
        el("td", {}, [
          el("span", { class: `cat-badge ${badgeCls}`, text: localizeActivityLabel(atype) }),
        ]),
        el("td", { class: "num" }, [
          el("span", {
            class: `tr-ai-merged-pill${mergedCnt > 1 ? " multi" : ""}`,
            text: isZh() ? `${mergedCnt} 笔` : `${mergedCnt}x`,
            title: isZh() ? `由 ${mergedCnt} 笔原始订单合并` : `Merged from ${mergedCnt} raw order(s)`,
          }),
        ]),
        el("td", { class: "num mono", text: Number(r.quantity || 0).toLocaleString("en-US", { maximumFractionDigits: 4 }) }),
        el("td", { class: "num mono", text: fmtMoney(r.avgPrice || 0) }),
        el("td", { class: "num mono", text: fmtMoney(r.notional || 0) }),
        el("td", { class: "num mono", text: `${Number(r.pctOfNetWorth || 0).toFixed(2)}%` }),
        el("td", { class: "num mono", text: fmtMoney(r.fees || 0) }),
      ]));
    }
    tbody.appendChild(frag);
    if (isZh()) translateDomTree(card);
  }

  // --- AI Status, Saved Reports & Report Body Renderer ---
  function getActiveAiReport() {
    const list = (APP.vault && Array.isArray(APP.vault.aiTradingReports)) ? APP.vault.aiTradingReports : [];
    if (!list.length) return null;
    if (APP.trAiActiveReportId) {
      const hit = list.find((r) => r && r.id === APP.trAiActiveReportId);
      if (hit) return hit;
    }
    return list[0];
  }

  function renderTradingAiReportAndStatus() {
    const ai = APP.ai || {};
    const dot = document.getElementById("tr-ai-status-dot");
    const setLbl = document.getElementById("tr-ai-settings-lbl");
    const runBtn = document.getElementById("btn-tr-ai-run");
    const stopBtn = document.getElementById("btn-tr-ai-stop");
    const progWrap = document.getElementById("tr-ai-progress");
    const progMsg = document.getElementById("tr-ai-progress-msg");
    const errEl = document.getElementById("tr-ai-error");
    const histSel = document.getElementById("tr-ai-history-sel");
    const metaEl = document.getElementById("tr-ai-report-meta");
    const langBanner = document.getElementById("tr-ai-lang-banner");
    const langBannerTxt = document.getElementById("tr-ai-lang-banner-txt");
    const transBtn = document.getElementById("btn-tr-ai-translate");
    const regenLangBtn = document.getElementById("btn-tr-ai-regen-lang");
    const bodyEl = document.getElementById("tr-ai-report-body");
    const copyBtn = document.getElementById("btn-tr-ai-copy-report");
    const expBtn = document.getElementById("btn-tr-ai-export-md");
    const delBtn = document.getElementById("btn-tr-ai-delete-report");

    const configured = Boolean(ai.configured);
    const analyzing = Boolean(ai.analyzing);

    if (dot) {
      dot.className = `tr-ai-status-dot ${analyzing ? "busy" : (configured ? "ok" : "off")}`;
    }
    if (setLbl) {
      const pName = AI_PROVIDER_LABELS[ai.provider] || ai.provider || "AI";
      setLbl.textContent = configured ? `AI: ${pName}` : nwTr("AI Settings");
    }
    if (runBtn) {
      runBtn.disabled = analyzing;
      if (!analyzing) runBtn.textContent = nwTr("✦ Generate AI Analysis");
    }
    if (stopBtn) {
      stopBtn.disabled = !analyzing;
      stopBtn.textContent = nwTr("Stop");
    }
    if (progWrap) {
      progWrap.hidden = !analyzing;
      if (progMsg && analyzing) {
        progMsg.textContent = nwTr(ai.progressMessage || "Generating AI trading analysis…");
      }
    }
    if (analyzing) {
      startTrAiElapsedTicker();
    } else {
      stopTrAiElapsedTicker();
    }
    if (errEl) {
      if (ai.lastError && !analyzing) {
        errEl.hidden = false;
        errEl.textContent = ai.lastError;
      } else {
        errEl.hidden = true;
      }
    }

    const reports = (APP.vault && Array.isArray(APP.vault.aiTradingReports)) ? APP.vault.aiTradingReports : [];
    const active = getActiveAiReport();
    if (active && APP.trAiActiveReportId !== active.id) {
      APP.trAiActiveReportId = active.id;
    }

    if (histSel) {
      clearEl(histSel);
      if (!reports.length) {
        histSel.appendChild(el("option", { value: "", text: nwTr("No saved reports yet") }));
        histSel.disabled = true;
      } else {
        histSel.disabled = false;
        for (const r of reports) {
          const perLbl = (r.period && (r.period.label || `${r.period.startDate}–${r.period.endDate}`)) || "Report";
          const provLbl = AI_PROVIDER_LABELS[r.provider] || r.provider || "AI";
          const dtLbl = r.createdAt ? fmtLocalDateTime(r.createdAt, { style: "iso" }) : "";
          const rInfo = getReportDisplayInfo(r);
          const langTag = (rInfo.hasZh && rInfo.hasEn) ? " [中/EN]" : (rInfo.hasZh ? " [中文]" : " [EN]");
          const aggTag = r.aggregatedTrades ? (isZh() ? " [聚合]" : " [Agg]") : "";
          const opt = el("option", { value: r.id, text: `${perLbl} • ${provLbl}${aggTag}${langTag} (${dtLbl})` });
          if (active && r.id === active.id) opt.selected = true;
          histSel.appendChild(opt);
        }
      }
    }

    const repInfo = getReportDisplayInfo(active);
    const hasReport = Boolean(active && repInfo.markdown);
    if (copyBtn) copyBtn.disabled = !hasReport;
    if (expBtn) expBtn.disabled = !hasReport;
    if (delBtn) delBtn.disabled = !hasReport;

    if (metaEl) {
      if (hasReport) {
        metaEl.hidden = false;
        clearEl(metaEl);
        const per = active.period || {};
        const sum = active.summary || {};
        const provLbl = AI_PROVIDER_LABELS[active.provider] || active.provider || "AI";
        metaEl.appendChild(el("span", { class: "tr-ai-meta-pill", text: `${provLbl}: ${active.model || "--"}` }));
        metaEl.appendChild(el("span", { class: "tr-ai-meta-pill", text: `${per.startDate || "--"} → ${per.endDate || "--"}` }));
        const langPillTxt = (repInfo.hasZh && repInfo.hasEn)
          ? (isZh() ? "语言：中 / EN" : "Lang: EN / 中文")
          : (repInfo.displayLang === "zh" ? (isZh() ? "语言：中文" : "Lang: 中文") : (isZh() ? "语言：EN" : "Lang: EN"));
        metaEl.appendChild(el("span", { class: "tr-ai-meta-pill tr-ai-lang-pill", text: langPillTxt }));
        if (sum.riskLevel) {
          metaEl.appendChild(el("span", {
            class: "tr-ai-meta-pill",
            text: isZh() ? `风险：${localizeRiskLevel(sum.riskLevel)} (${sum.riskScore || 0}/100)` : `Risk: ${sum.riskLevel} (${sum.riskScore || 0}/100)`,
          }));
        }
        if (active.createdAt) {
          metaEl.appendChild(el("span", { class: "tr-ai-meta-pill muted", text: fmtLocalDateTime(active.createdAt) }));
        }
        if (active.elapsedSec !== null && active.elapsedSec !== undefined) {
          const durStr = fmtDurationSec(active.elapsedSec);
          metaEl.appendChild(el("span", { class: "tr-ai-meta-pill muted", text: isZh() ? `耗时 ${durStr}` : `Took ${durStr}` }));
        }
        if (active.aggregatedTrades) {
          metaEl.appendChild(el("span", {
            class: "tr-ai-meta-pill tr-ai-ctx-agg",
            text: isZh() ? "按日聚合 • 不区分账户类型" : "Aggregated • All Account Types",
          }));
        }
        if (active.anonymized) {
          metaEl.appendChild(el("span", { class: "tr-ai-meta-pill tr-ai-ctx-priv", text: nwTr("Dollars Anonymized") }));
        }
      } else {
        metaEl.hidden = true;
      }
    }

    if (langBanner) {
      const showBanner = Boolean(hasReport && !analyzing && repInfo.needsTranslation);
      langBanner.hidden = !showBanner;
      if (showBanner) {
        if (isZh()) {
          if (langBannerTxt) langBannerTxt.textContent = "当前报告为英文版本。可一键翻译为简体中文（自动缓存，切换语言秒切）或用中文重新生成：";
          if (transBtn) {
            transBtn.textContent = "✦ 翻译为中文";
            transBtn.disabled = !APP.serverMode || analyzing;
          }
          if (regenLangBtn) {
            regenLangBtn.textContent = "用中文重新生成";
            regenLangBtn.disabled = !APP.serverMode || analyzing;
          }
        } else {
          if (langBannerTxt) langBannerTxt.textContent = "This saved report is in Chinese. Translate it to English (cached locally) or regenerate in English:";
          if (transBtn) {
            transBtn.textContent = "✦ Translate to English";
            transBtn.disabled = !APP.serverMode || analyzing;
          }
          if (regenLangBtn) {
            regenLangBtn.textContent = "Regenerate in English";
            regenLangBtn.disabled = !APP.serverMode || analyzing;
          }
        }
      }
    }

    if (bodyEl) {
      if (hasReport) {
        renderSafeMarkdown(bodyEl, repInfo.markdown);
      } else {
        clearEl(bodyEl);
        bodyEl.appendChild(el("div", { class: "tr-ai-empty" }, [
          el("p", {
            class: "tr-ai-empty-title",
            text: nwTr("Ready to generate an institutional AI trading & net-worth risk review."),
          }),
          el("p", {
            class: "tr-ai-empty-sub",
            text: configured
              ? nwTr("Select any period above (Last Month, Last Quarter, Last Year, or Custom) and click 'Generate AI Analysis', or click 'Copy AI Prompt' to paste the verified dossier into Jetski or any AI chat.")
              : nwTr("Click 'AI Settings' to connect Gemini, OpenAI, Claude, local Ollama, any OpenAI-compatible API, or a local CLI agent (Jetski, Codex, Claude Code) — or click 'Copy AI Prompt' to paste straight into Jetski chat with zero API key needed."),
          }),
        ]));
      }
    }
  }

  async function refreshTradingAiMetrics({ force = false } = {}) {
    const key = getTrAiMetricsKey();
    if (!force && APP.trAiMetrics && APP.trAiMetricsKey === key) {
      renderTradingAiMetricsCards();
      return;
    }

    if (!APP.serverMode) {
      const fb = computeClientFallbackTradingMetrics();
      APP.trAiMetrics = fb.metrics;
      APP.trAiFullPrompt = fb.fullPrompt;
      APP.trAiMetricsKey = key;
      trAiLoadError = "";
      renderTradingAiMetricsCards();
      return;
    }

    const reqId = ++trAiReqSeq;
    trAiLoading = true;
    trAiLoadError = "";
    renderTradingAiMetricsCards();
    try {
      const res = await fetchTradingMetricsApi({
        preset: APP.trAiPreset,
        startDate: APP.trAiPreset === "CUSTOM" ? APP.trAiStart : undefined,
        endDate: APP.trAiPreset === "CUSTOM" ? APP.trAiEnd : undefined,
        scope: APP.scope,
        language: APP.lang || "en",
        aggregateTrades: Boolean(APP.trAiAggregate),
      });
      if (reqId !== trAiReqSeq) return;
      // Defensive guard: if an older running server predates `aggregateTrades`, fall back to client-computed
      // aggregated metrics + prompt immediately AND surface a clear restart notice so raw metrics are NEVER shown!
      if (APP.trAiAggregate && (!res.metrics || !res.metrics.aggregation || !res.metrics.aggregation.enabled)) {
        const fb = computeClientFallbackTradingMetrics();
        APP.trAiMetrics = fb.metrics;
        APP.trAiFullPrompt = fb.fullPrompt;
        APP.trAiMetricsKey = key;
        trAiLoading = false;
        const staleMsg = isZh()
          ? "当前后台服务启动于更新前，尚未加载服务端按日聚合引擎。界面指标与复制提示词已自动切换为本地聚合计算；请关闭并重新打开 MyNetWorth 桌面窗口一次，即可启用完整服务端聚合 AI 报告生成。"
          : "The running local backend predates server-side trade aggregation. Metrics & Copy AI Prompt are using client-computed Aggregated Trades right now — close and reopen the MyNetWorth window once to enable full server-side Aggregated AI report generation.";
        const errEl = document.getElementById("tr-ai-error");
        if (errEl) {
          errEl.hidden = false;
          errEl.textContent = staleMsg;
        }
        showToast(staleMsg, "err", 7500);
        renderTradingAiMetricsCards();
        return;
      }
      APP.trAiMetrics = res.metrics;
      APP.trAiFullPrompt = res.fullPrompt || "";
      APP.trAiMetricsKey = key;
      trAiLoading = false;
      renderTradingAiMetricsCards();
      renderTradingAiReportAndStatus();
    } catch (err) {
      if (reqId !== trAiReqSeq) return;
      trAiLoading = false;
      trAiLoadError = err.message || "Failed to compute trading metrics.";
      renderTradingAiMetricsCards();
    }
  }

  function renderTradingAiView({ forceMetrics = false } = {}) {
    // Sync preset buttons, trade aggregation mode buttons & custom date inputs
    document.querySelectorAll("#tr-ai-period-seg .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.preset === APP.trAiPreset);
    });
    document.querySelectorAll("#tr-ai-agg-seg .seg-btn").forEach((b) => {
      b.classList.toggle("active", (b.dataset.agg === "1") === Boolean(APP.trAiAggregate));
    });
    const customWrap = document.getElementById("tr-ai-custom-dates");
    if (customWrap) customWrap.hidden = APP.trAiPreset !== "CUSTOM";

    renderTradingAiReportAndStatus();
    refreshTradingAiMetrics({ force: forceMetrics });
  }

  // --- AI Settings Modal Controller ---
  function syncAiModalProviderFields(provider, { applyDefaults = false } = {}) {
    const p = String(provider || "gemini");
    const isCli = p === "cli";
    const needsKey = p !== "ollama" && p !== "cli";
    const modelRow = document.getElementById("ai-model-url-row");
    const keyRow = document.getElementById("ai-apikey-row");
    const cliRow = document.getElementById("ai-cli-row");
    const modelIn = document.getElementById("ai-model-in");
    const urlIn = document.getElementById("ai-baseurl-in");

    if (modelRow) modelRow.hidden = isCli;
    if (keyRow) keyRow.hidden = !needsKey;
    if (cliRow) cliRow.hidden = !isCli;

    if (applyDefaults) {
      if (modelIn) modelIn.value = AI_DEFAULT_MODELS[p] || "";
      if (urlIn) urlIn.value = AI_DEFAULT_BASE_URLS[p] || "";
    }
  }

  function setAiConfigFeedback(msg, kind = "ok") {
    const fb = document.getElementById("ai-cfg-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = msg;
  }

  function openAiConfigModal() {
    const ai = APP.ai || {};
    const provSel = document.getElementById("ai-provider-sel");
    const modelIn = document.getElementById("ai-model-in");
    const urlIn = document.getElementById("ai-baseurl-in");
    const keyIn = document.getElementById("ai-apikey-in");
    const keyHint = document.getElementById("ai-apikey-hint");
    const clrKeyWrap = document.getElementById("ai-clear-key-wrap");
    const clrKeyChk = document.getElementById("ai-clear-apikey-chk");
    const cliIn = document.getElementById("ai-cli-in");
    const cliChips = document.getElementById("ai-cli-chips");
    const anonChk = document.getElementById("ai-anon-chk");
    const customIn = document.getElementById("ai-custom-instructions-in");

    // Hide CLI option on Android standalone mode
    if (provSel) {
      const cliOpt = provSel.querySelector('option[value="cli"]');
      if (cliOpt) cliOpt.hidden = Boolean(APP.androidMode || ai.androidMode);
      provSel.value = ai.provider || "gemini";
    }
    if (modelIn) modelIn.value = ai.model || AI_DEFAULT_MODELS[ai.provider || "gemini"] || "";
    if (urlIn) urlIn.value = ai.baseUrl || AI_DEFAULT_BASE_URLS[ai.provider || "gemini"] || "";
    if (keyIn) keyIn.value = "";
    if (keyHint) keyHint.textContent = ai.hasApiKey ? nwTr("(Saved — leave blank to keep)") : "";
    if (clrKeyWrap) clrKeyWrap.hidden = !ai.hasApiKey;
    if (clrKeyChk) clrKeyChk.checked = false;
    if (cliIn) cliIn.value = ai.cliCommand || "";
    if (anonChk) anonChk.checked = Boolean(ai.anonymizeDollars);
    if (customIn) customIn.value = ai.customInstructions || "";

    if (cliChips) {
      clearEl(cliChips);
      const installed = Array.isArray(ai.installedClis) ? ai.installedClis : [];
      if (installed.length) {
        cliChips.appendChild(el("span", { class: "muted", text: "Detected on this machine: " }));
        for (const item of installed) {
          cliChips.appendChild(el("button", {
            type: "button",
            class: "btn-secondary btn-sm ai-cli-chip",
            text: `${item.label} (${item.command})`,
            onClick: () => {
              if (cliIn) cliIn.value = item.command;
            },
          }));
        }
      } else {
        cliChips.appendChild(el("span", {
          class: "muted",
          text: "Examples: jetski • gemini • claude -p - • codex exec -",
        }));
      }
    }

    syncAiModalProviderFields(ai.provider || "gemini", { applyDefaults: false });
    setAiConfigFeedback("");
    openModal("ai-config-modal");
  }

  function initTradingAiView() {
    // Restore saved trade aggregation preference (defaults to false on clean profile)
    try {
      const savedAgg = localStorage.getItem("mynetworth_ai_agg_v1");
      if (savedAgg === "1") APP.trAiAggregate = true;
    } catch (_) {}
    // Initialize default custom dates (past 30 days)
    const startIn = document.getElementById("tr-ai-start");
    const endIn = document.getElementById("tr-ai-end");
    const now = new Date();
    const d30 = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 30);
    APP.trAiStart = `${d30.getFullYear()}-${pad2(d30.getMonth() + 1)}-${pad2(d30.getDate())}`;
    APP.trAiEnd = todayIso();
    if (startIn) startIn.value = APP.trAiStart;
    if (endIn) endIn.value = APP.trAiEnd;

    // Period preset buttons
    document.querySelectorAll("#tr-ai-period-seg .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.trAiPreset = btn.dataset.preset || "1M";
        renderTradingAiView({ forceMetrics: true });
      });
    });

    const applyCustomBtn = document.getElementById("btn-tr-ai-apply-custom");
    if (applyCustomBtn) {
      applyCustomBtn.addEventListener("click", () => {
        if (startIn && startIn.value) APP.trAiStart = startIn.value;
        if (endIn && endIn.value) APP.trAiEnd = endIn.value;
        APP.trAiPreset = "CUSTOM";
        renderTradingAiView({ forceMetrics: true });
      });
    }

    // Trade aggregation mode buttons (Per-Account Raw vs Aggregated Same-Day Cross-Account)
    document.querySelectorAll("#tr-ai-agg-seg .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextAgg = btn.dataset.agg === "1";
        if (Boolean(APP.trAiAggregate) === nextAgg) return;
        APP.trAiAggregate = nextAgg;
        try { localStorage.setItem("mynetworth_ai_agg_v1", nextAgg ? "1" : "0"); } catch (_) {}
        if (typeof renderTradingView === "function") {
          renderTradingView();
        } else {
          renderTradingAiView({ forceMetrics: true });
        }
      });
    });

    // Aggregated Orders card filters, CSV export & minimize toggle
    const aggSearchIn = document.getElementById("tr-ai-agg-search");
    if (aggSearchIn) {
      aggSearchIn.addEventListener("input", () => {
        APP.trAiAggSearch = aggSearchIn.value || "";
        renderAggregatedOrdersCard();
      });
    }
    const aggActSel = document.getElementById("tr-ai-agg-act-sel");
    if (aggActSel) {
      aggActSel.addEventListener("change", () => {
        APP.trAiAggActFilter = aggActSel.value || "";
        renderAggregatedOrdersCard();
      });
    }
    const aggMinBtn = document.getElementById("btn-tr-ai-agg-min");
    if (aggMinBtn) {
      aggMinBtn.addEventListener("click", () => {
        APP.trAiAggMinimized = !APP.trAiAggMinimized;
        renderAggregatedOrdersCard();
      });
    }
    const aggCsvBtn = document.getElementById("btn-tr-ai-agg-csv");
    if (aggCsvBtn) {
      aggCsvBtn.addEventListener("click", () => {
        const agg = (APP.trAiMetrics && APP.trAiMetrics.aggregation) || null;
        const per = (APP.trAiMetrics && APP.trAiMetrics.period) || {};
        const rows = (agg && Array.isArray(agg.aggregatedOrders)) ? agg.aggregatedOrders : [];
        if (!rows.length) return;
        const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
        const header = ["Date", "Symbol", "Description", "ActivityType", "MergedOrders", "TotalQuantity", "VWAPPrice", "TotalNotional", "PctOfNetWorth", "Fees"];
        const lines = [header.join(",")];
        for (const r of rows) {
          lines.push([
            r.date, r.symbol, r.description, r.activityType, r.rawOrderCount,
            r.quantity, r.avgPrice, r.notional, r.pctOfNetWorth, r.fees,
          ].map(esc).join(","));
        }
        const csvStr = lines.join("\n");
        const fname = `aggregated_trading_orders_${per.startDate || todayIso()}_to_${per.endDate || todayIso()}.csv`;
        if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
          window.MyNetWorthAndroid.saveFile(fname, "text/csv", csvStr, false);
          showToast(isZh() ? `已导出 ${fname}` : `Exported ${fname}`, "ok", 3200);
          return;
        }
        const blob = new Blob([csvStr], { type: "text/csv;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = el("a", { href: url, download: fname });
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast(isZh() ? `已导出 ${fname}` : `Exported ${fname}`, "ok", 3200);
      });
    }

    // Open AI Settings modal
    const settingsBtn = document.getElementById("btn-tr-ai-settings");
    if (settingsBtn) {
      settingsBtn.addEventListener("click", () => openAiConfigModal());
    }

    // Copy AI Prompt button (works with ZERO API keys — paste directly into Jetski / ChatGPT / Gemini / Claude!)
    const copyPromptBtn = document.getElementById("btn-tr-ai-copy-prompt");
    if (copyPromptBtn) {
      copyPromptBtn.addEventListener("click", async () => {
        if (!APP.trAiFullPrompt || APP.trAiMetricsKey !== getTrAiMetricsKey()) {
          await refreshTradingAiMetrics({ force: true });
        }
        const ok = await copyTextUniversal(APP.trAiFullPrompt || "");
        if (ok) {
          showToast("Copied full AI trading prompt & verified metrics — paste into Jetski or any AI chat!", "ok", 4500);
        } else {
          showToast("Could not access clipboard automatically.", "err", 3500);
        }
      });
    }

    // Generate AI Analysis button
    const runBtn = document.getElementById("btn-tr-ai-run");
    if (runBtn) {
      runBtn.addEventListener("click", async () => {
        if (!APP.serverMode) {
          showToast("Direct AI generation requires the local app/server. Click 'Copy AI Prompt' to paste into Jetski or any AI chat.", "info", 5200);
          return;
        }
        if (!APP.ai || !APP.ai.configured) {
          showToast("Configure your preferred AI provider first (Gemini, OpenAI, Claude, Ollama, Custom API, or Local CLI).", "info", 4500);
          openAiConfigModal();
          return;
        }
        try {
          const res = await runTradingAiAnalysisApi({
            preset: APP.trAiPreset,
            startDate: APP.trAiPreset === "CUSTOM" ? APP.trAiStart : undefined,
            endDate: APP.trAiPreset === "CUSTOM" ? APP.trAiEnd : undefined,
            scope: APP.scope,
            language: APP.lang || "en",
            aggregateTrades: Boolean(APP.trAiAggregate),
          });
          if (res && res.analyzing) {
            showToast("AI trading analysis started in background — UI stays responsive.", "info", 3200);
          }
          renderTradingAiReportAndStatus();
        } catch (err) {
          showToast(err.message || "AI trading analysis failed", "err", 5500);
          renderTradingAiReportAndStatus();
        }
      });
    }

    // Stop active AI Analysis button
    const stopBtn = document.getElementById("btn-tr-ai-stop");
    if (stopBtn) {
      stopBtn.addEventListener("click", async () => {
        if (!APP.serverMode) return;
        const spentStr = fmtDurationSec(currentAiElapsedSec());
        stopBtn.disabled = true;
        stopBtn.textContent = nwTr("Stopping…");
        try {
          await stopTradingAiAnalysisApi();
          stopTrAiElapsedTicker();
          showToast(isZh() ? `已停止 AI 交易分析（已用时 ${spentStr}）` : `AI trading analysis stopped (${spentStr})`, "info", 3500);
        } catch (err) {
          showToast(err.message || "Failed to stop AI analysis", "err", 4200);
        } finally {
          renderTradingAiReportAndStatus();
        }
      });
    }

    // Report history dropdown
    const histSel = document.getElementById("tr-ai-history-sel");
    if (histSel) {
      histSel.addEventListener("change", () => {
        APP.trAiActiveReportId = histSel.value;
        renderTradingAiReportAndStatus();
      });
    }

    // Translate existing report into current UI language (cached locally in vault)
    const transBtn = document.getElementById("btn-tr-ai-translate");
    if (transBtn) {
      transBtn.addEventListener("click", async () => {
        const rep = getActiveAiReport();
        if (!rep || !rep.id) return;
        if (!APP.serverMode) {
          showToast(isZh() ? "翻译报告需要运行本地服务或桌面应用。" : "Translating reports requires the local app/server.", "info", 4200);
          return;
        }
        if (!APP.ai || !APP.ai.configured) {
          showToast(isZh() ? "请先配置 AI 引擎后再翻译报告。" : "Configure your AI provider first to translate saved reports.", "info", 4200);
          openAiConfigModal();
          return;
        }
        const tgt = isZh() ? "zh" : "en";
        try {
          const res = await translateAiReportApi(rep.id, tgt);
          if (res && res.analyzing) {
            showToast(
              isZh() ? "已在后台开始将报告翻译为简体中文 — 界面可继续操作。" : "Translating report into English in background — UI stays responsive.",
              "info",
              3500
            );
          }
          renderTradingAiReportAndStatus();
        } catch (err) {
          showToast(err.message || (isZh() ? "翻译报告失败" : "Failed to translate report"), "err", 5200);
          renderTradingAiReportAndStatus();
        }
      });
    }

    // Regenerate report natively in the current UI language
    const regenLangBtn = document.getElementById("btn-tr-ai-regen-lang");
    if (regenLangBtn) {
      regenLangBtn.addEventListener("click", () => {
        if (runBtn && !runBtn.disabled) runBtn.click();
      });
    }

    // Copy report Markdown (uses currently displayed language version)
    const copyRepBtn = document.getElementById("btn-tr-ai-copy-report");
    if (copyRepBtn) {
      copyRepBtn.addEventListener("click", async () => {
        const rep = getActiveAiReport();
        const info = getReportDisplayInfo(rep);
        if (!rep || !info.markdown) return;
        const ok = await copyTextUniversal(info.markdown);
        showToast(ok ? "Copied AI trading report Markdown" : "Clipboard copy failed", ok ? "ok" : "err", 3000);
      });
    }

    // Export report .md (uses currently displayed language version)
    const expMdBtn = document.getElementById("btn-tr-ai-export-md");
    if (expMdBtn) {
      expMdBtn.addEventListener("click", () => {
        const rep = getActiveAiReport();
        const info = getReportDisplayInfo(rep);
        if (!rep || !info.markdown) return;
        const per = rep.period || {};
        const langSuffix = info.displayLang === "zh" ? "_zh" : "";
        const fname = `trading_analysis_${per.startDate || todayIso()}_to_${per.endDate || todayIso()}${langSuffix}.md`;
        if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
          window.MyNetWorthAndroid.saveFile(fname, "text/markdown", info.markdown, false);
          showToast(`Exported ${fname}`, "ok", 3200);
          return;
        }
        const blob = new Blob([info.markdown], { type: "text/markdown;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = el("a", { href: url, download: fname });
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast(`Exported ${fname}`, "ok", 3200);
      });
    }

    // Delete report
    const delRepBtn = document.getElementById("btn-tr-ai-delete-report");
    if (delRepBtn) {
      delRepBtn.addEventListener("click", async () => {
        const rep = getActiveAiReport();
        if (!rep || !rep.id) return;
        const yes = await askConfirm("Delete AI Report?", "Remove this saved AI trading analysis report from the local vault?");
        if (!yes) return;
        try {
          await deleteAiReportApi(rep.id);
          APP.trAiActiveReportId = "";
          renderTradingAiReportAndStatus();
          showToast("Deleted saved AI report", "info", 2800);
        } catch (err) {
          showToast(err.message || "Failed to delete report", "err", 4000);
        }
      });
    }

    // AI Config Modal interactions
    const provSel = document.getElementById("ai-provider-sel");
    if (provSel) {
      provSel.addEventListener("change", () => {
        syncAiModalProviderFields(provSel.value, { applyDefaults: true });
      });
    }

    const cfgForm = document.getElementById("ai-config-form");
    if (cfgForm) {
      cfgForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!APP.serverMode) {
          setAiConfigFeedback("Saving AI credentials requires the local app/server. In offline file:// mode, use 'Copy AI Prompt'.", "err");
          return;
        }
        const saveBtn = document.getElementById("btn-ai-save");
        if (saveBtn) saveBtn.disabled = true;
        try {
          const payload = {
            provider: document.getElementById("ai-provider-sel")?.value || "gemini",
            model: document.getElementById("ai-model-in")?.value || "",
            baseUrl: document.getElementById("ai-baseurl-in")?.value || "",
            apiKey: document.getElementById("ai-apikey-in")?.value || "",
            clearApiKey: Boolean(document.getElementById("ai-clear-apikey-chk")?.checked),
            cliCommand: document.getElementById("ai-cli-in")?.value || "",
            anonymizeDollars: Boolean(document.getElementById("ai-anon-chk")?.checked),
            customInstructions: document.getElementById("ai-custom-instructions-in")?.value || "",
          };
          await saveAiConfigApi(payload);
          APP.trAiMetricsKey = "";
          closeModal("ai-config-modal");
          showToast(`Saved AI provider settings (${AI_PROVIDER_LABELS[payload.provider] || payload.provider})`, "ok", 3800);
          if (APP.activeView === "trading" && APP.trTab === "ai_analysis") {
            renderTradingAiView({ forceMetrics: true });
          }
        } catch (err) {
          setAiConfigFeedback(err.message || "Failed to save AI settings", "err");
        } finally {
          if (saveBtn) saveBtn.disabled = false;
        }
      });
    }

    const discBtn = document.getElementById("btn-ai-disconnect");
    if (discBtn) {
      discBtn.addEventListener("click", async () => {
        if (!APP.serverMode) return;
        try {
          await disconnectAiApi();
          closeModal("ai-config-modal");
          showToast("Cleared local AI provider settings", "info", 3200);
          renderTradingAiReportAndStatus();
        } catch (err) {
          setAiConfigFeedback(err.message || "Failed to clear AI config", "err");
        }
      });
    }
  }
