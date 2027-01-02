  // --- Bootstrap, Canvas Redraw Coordinator & Keyboard Shortcuts ---
  function redrawActiveCanvases() {
    if (APP.activeView === "overview") {
      nwChart.draw();
      donutChart.draw();
      usRankChart.draw();
    } else if (APP.activeView === "flow") {
      flowCanvas.draw();
    } else if (APP.activeView === "holdings") {
      treemapChart.draw();
    } else if (APP.activeView === "trading") {
      tradingChart.draw();
    } else if (APP.activeView === "cashflow") {
      cashflowChart.draw();
    } else if (APP.activeView === "spending") {
      spendingChart.draw();
      spendDonutChart.draw();
    } else if (APP.activeView === "assets") {
      fixedAssetsChart.draw();
    } else if (APP.activeView === "retirement") {
      retirementChart.draw();
    }
  }

  let pendingCanvasRaf = 0;

  function scheduleActiveCanvasRedraw() {
    if (pendingCanvasRaf) cancelAnimationFrame(pendingCanvasRaf);
    pendingCanvasRaf = requestAnimationFrame(() => {
      pendingCanvasRaf = 0;
      redrawActiveCanvases();
    });
  }

  function currentViewRenderKey() {
    return `${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.lang || "en"}`;
  }

  function ensureActiveViewRendered(force = false) {
    const v = APP.activeView;
    const key = currentViewRenderKey();
    if (!force && APP.viewRenderKeys[v] === key) {
      // View DOM is already up-to-date for current derived data + privacy mode — 0ms DOM work!
      scheduleActiveCanvasRedraw();
      return;
    }
    if (v === "overview") {
      renderNextDayEstimate();
      renderAllocationLegend();
      renderTopHoldings();
      renderUsNetWorthRank();
    } else if (v === "holdings") {
      renderHoldingsTable();
    } else if (v === "trading") {
      renderTradingView();
    } else if (v === "cashflow") {
      renderCashflowView();
    } else if (v === "spending") {
      renderSpendingView();
    } else if (v === "assets") {
      renderFixedAssetsView();
    } else if (v === "retirement") {
      renderRetirementView();
    } else if (v === "statements") {
      renderStatementsView();
    }
    if (typeof applyViewWindowLayout === "function" && v !== "trading") {
      applyViewWindowLayout(v);
    }
    APP.viewRenderKeys[v] = key;
    scheduleActiveCanvasRedraw();
  }

  function renderUIForReason(reason) {
    if (
      reason === "snaptrade-config" || reason === "snaptrade-sync-start" || reason === "snaptrade-disconnect"
      || reason === "plaid-config" || reason === "plaid-sync-start" || reason === "plaid-disconnect"
      || reason === "gdrive-config" || reason === "gdrive-sync-start" || reason === "gdrive-disconnect"
      || reason === "wifi-config" || reason === "wifi-sync-start" || reason === "wifi-disconnect"
      || reason === "github-config" || reason === "github-sync-start" || reason === "github-disconnect"
    ) {
      renderHeaderAndStatus();
      if (typeof renderSyncModalState === "function") renderSyncModalState();
      return;
    }
    if (reason === "app-update") {
      if (typeof renderAndroidUpdateUI === "function") renderAndroidUpdateUI();
      return;
    }
    if (reason === "ai-config" || reason === "ai-analyze-start") {
      if (typeof renderTradingAiReportAndStatus === "function") renderTradingAiReportAndStatus();
      return;
    }
    if (reason === "ext-quote-config") {
      if (typeof renderNextDayEstimate === "function") renderNextDayEstimate();
      if (typeof renderSyncModalState === "function") renderSyncModalState();
      return;
    }
    if (reason === "analytics-pending") {
      renderHeaderAndStatus();
      return;
    }
    if (reason === "view") {
      ensureActiveViewRendered(false);
      if (typeof syncMobileChrome === "function") syncMobileChrome();
      if (isZh()) {
        const pane = document.querySelector(`.view-pane[data-view="${APP.activeView}"]`);
        if (pane) translateDomTree(pane);
      }
      return;
    }
    // Data/scope/timeframe/privacy/lang update: refresh shared shell + ONLY the currently active view!
    renderHeaderAndStatus();
    renderKpis();
    renderAccountsRail();
    ensureActiveViewRendered(true);
    if (typeof syncMobileChrome === "function") syncMobileChrome();
    if ((reason === "lang" || reason === "privacy" || reason === "mask-acct") && typeof renderSyncModalState === "function") {
      renderSyncModalState();
    }
    if (reason === "privacy" || reason === "mask-acct" || reason === "lang") {
      if (reason === "lang" && typeof applyHideAccountNames === "function") {
        applyHideAccountNames(APP.hideAccountNames);
      }
      const acctPop = document.getElementById("acct-pop");
      if (acctPop && !acctPop.hidden && typeof renderAccountPicker === "function") {
        renderAccountPicker();
      }
      const nwPop = document.getElementById("nw-acct-pop");
      if (nwPop && !nwPop.hidden && typeof nwChart !== "undefined" && nwChart && typeof nwChart.renderAccountComboPopover === "function") {
        nwChart.renderAccountComboPopover();
      }
    }
    if (isZh()) {
      const pane = document.querySelector(`.view-pane[data-view="${APP.activeView}"]`);
      if (pane) translateDomTree(pane);
      const modal = document.querySelector(".modal-backdrop:not([hidden])");
      if (modal) translateDomTree(modal);
    }
  }

  function bindKeyboardShortcuts() {
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeAllModals();
        const pop = document.getElementById("acct-pop");
        if (pop) pop.hidden = true;
        return;
      }
      const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.ctrlKey || e.metaKey || e.altKey) return;

      const viewMap = { "1": "overview", "2": "flow", "3": "holdings", "4": "trading", "5": "cashflow", "6": "statements", "7": "spending", "8": "retirement", "9": "assets" };
      if (viewMap[e.key]) {
        setView(viewMap[e.key]);
      } else if (e.key === "p" || e.key === "P") {
        applyPrivacy(!APP.privacyMode);
        scheduleSettingsSave();
        notify("privacy");
      } else if (e.key === "n" || e.key === "N") {
        applyHideAccountNames(!APP.hideAccountNames);
        scheduleSettingsSave();
        notify("mask-acct");
      } else if (e.key === "i" || e.key === "I") {
        openModal("sync-modal");
      }
    });
  }

  function boot() {
    nwChart.init();
    flowCanvas.init();
    donutChart.init();
    usRankChart.init();
    treemapChart.init();
    tradingChart.init();
    cashflowChart.init();
    spendingChart.init();
    spendDonutChart.init();
    fixedAssetsChart.init();
    retirementChart.init();

    initHeaderNav();
    initHoldingsView();
    initTradingAndCashflowViews();
    initTradingAiView();
    initSpendingView();
    initFixedAssetsView();
    initRetirementView();
    initStatementsView();
    initSyncModal();
    initChartSnapshots();
    initMobileUI();
    bindKeyboardShortcuts();

    subscribe((reason) => renderUIForReason(reason));

    // Hydrate initial vault: server boot -> localStorage -> sample Fidelity portfolio on clean first open
    const srvBoot = readServerBoot();
    if (srvBoot && srvBoot.serverMode) {
      APP.serverMode = true;
      APP.androidMode = Boolean(srvBoot.androidMode);
      if (APP.androidMode) document.body.classList.add("is-android-app");
      APP.serverRev = srvBoot.rev || 1;
      APP.watcher = srvBoot.watcher || null;
      APP.snaptrade = srvBoot.snaptrade || null;
      APP.plaid = srvBoot.plaid || null;
      APP.ai = srvBoot.ai || null;
      APP.gdrive = srvBoot.gdrive || null;
      APP.wifiSync = srvBoot.wifiSync || null;
      APP.githubSync = srvBoot.githubSync || null;
      APP.appUpdate = srvBoot.appUpdate || null;
      APP.importStatus = srvBoot.importStatus || null;
      APP.extQuotes = srvBoot.extQuotes || null;
      APP.fedBenchmarks = srvBoot.fedBenchmarks || (SCHEMA && SCHEMA.fedBenchmarks) || null;
      APP.fedRev = (APP.fedBenchmarks && APP.fedBenchmarks.rev) || 0;
      APP.vault = srvBoot.vault || createEmptyVault();
      const hasData = Object.keys(APP.vault.accounts || {}).length > 0
        || (APP.vault.positions || []).length > 0
        || (APP.vault.transactions || []).length > 0
        || (APP.vault.statements || []).length > 0;
      if (!hasData && !APP.vault.updatedAt) {
        // Fresh server start with empty vault: preload realistic sample Fidelity portfolio
        APP.vault = generateDemoFidelityVault();
      }
      startServerPoller();

      // Auto-sync immediately when returning from Fidelity SnapTrade OAuth portal
      try {
        const urlParams = new URLSearchParams(window.location.search);
        if (urlParams.get("snaptrade") === "connected" && APP.snaptrade && APP.snaptrade.registered) {
          window.history.replaceState({}, document.title, window.location.pathname);
          setTimeout(() => runSnapTradeSyncUI(), 250);
        }
      } catch (_) {}
    } else {
      APP.fedBenchmarks = (SCHEMA && SCHEMA.fedBenchmarks) || null;
      const saved = loadLocalStorageVault();
      if (saved) {
        APP.vault = saved;
      } else {
        APP.vault = generateDemoFidelityVault();
      }
    }

    // Apply saved preferences
    const s = APP.vault.settings || {};
    applyTheme(s.theme || "system");
    applyPrivacy(Boolean(s.privacyMode));
    applyHideAccountNames(s.hideAccountNames !== undefined ? Boolean(s.hideAccountNames) : true);
    const initLang = (s.language === "zh" || s.language === "en") ? s.language : readSavedLang();
    applyLang(initLang, { silent: true });
    if (s.defaultTimeframe) {
      APP.timeframe = s.defaultTimeframe;
      document.querySelectorAll(".tf-btn, .m-tf-btn").forEach((b) => b.classList.toggle("active", b.dataset.tf === APP.timeframe));
    }
    if (s.chartMode) {
      APP.nwMode = s.chartMode;
      document.querySelectorAll("#nw-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === APP.nwMode));
    }
    if (s.chartScale) {
      APP.nwScale = s.chartScale;
      document.querySelectorAll("#nw-scale-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.scale === APP.nwScale));
    }
    const validNwModes = new Set(["GLOBAL", "1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y", "ALL", "CUSTOM"]);
    APP.nwPeriodMode = (typeof s.nwPeriodMode === "string" && validNwModes.has(s.nwPeriodMode.toUpperCase()))
      ? s.nwPeriodMode.toUpperCase()
      : "GLOBAL";
    APP.nwDateStart = (typeof s.nwDateStart === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s.nwDateStart)) ? s.nwDateStart : "";
    APP.nwDateEnd = (typeof s.nwDateEnd === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s.nwDateEnd)) ? s.nwDateEnd : "";
    if (Array.isArray(s.nwAccountIds)) {
      APP.nwAccountIds = Array.from(new Set(s.nwAccountIds.map((x) => String(x || "").trim()).filter(Boolean)));
    } else {
      APP.nwAccountIds = null;
    }
    APP.nwFilterVersion = 1;
    if (s.flowMode) {
      APP.flowMode = s.flowMode;
      document.querySelectorAll("#flow-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.flow === APP.flowMode));
    }
    if (s.railGroupBy) {
      APP.railGroupBy = s.railGroupBy === "institution" ? "institution" : "tax";
      document.querySelectorAll("#rail-group-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.railGrp === APP.railGroupBy));
    }
    if (s.rankAgeGroup) {
      APP.rankAgeGroup = getUsRankCohort(s.rankAgeGroup).key;
      const rSel = document.getElementById("us-rank-age-sel");
      if (rSel) rSel.value = APP.rankAgeGroup;
    }
    if (s.rankBasis) {
      APP.rankBasis = s.rankBasis === "scf" ? "scf" : "dfa";
      document.querySelectorAll("#us-rank-basis-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.basis === APP.rankBasis));
    }
    APP.retirementPlanCustomized = Boolean(s.retirementPlan && typeof s.retirementPlan === "object");
    APP.retirementPlan = sanitizeRetirementPlan(s.retirementPlan);
    syncRetirementInputsFromPlan();
    APP.includeFixedAssets = s.includeFixedAssetsInNetWorth !== false;
    const gfaChk = document.getElementById("fa-global-include-chk");
    if (gfaChk) gfaChk.checked = APP.includeFixedAssets;

    // Restore persisted Spending per-institution account selection & institution filter
    let restoredSpendSel = null;
    if (s.spendingAccountSelection && typeof s.spendingAccountSelection === "object" && !Array.isArray(s.spendingAccountSelection)) {
      restoredSpendSel = s.spendingAccountSelection;
    } else {
      try {
        const lsSel = JSON.parse(localStorage.getItem("mynetworth_spend_accts_v1") || "null");
        if (lsSel && typeof lsSel === "object" && !Array.isArray(lsSel)) restoredSpendSel = lsSel;
      } catch (_) {}
    }
    const cleanSpendSel = {};
    if (restoredSpendSel) {
      for (const [instKey, ids] of Object.entries(restoredSpendSel)) {
        if (instKey && Array.isArray(ids)) {
          cleanSpendSel[instKey] = Array.from(new Set(ids.map((x) => String(x || "")).filter(Boolean)));
        }
      }
    }
    APP.spendAcctSelection = cleanSpendSel;
    APP.spendAcctSelectionVersion = 1;
    if (typeof s.spendingInstitutionFilter === "string") {
      APP.spendInstFilter = s.spendingInstitutionFilter;
    }

    // Restore persisted Spending category overrides & similar-transaction rules
    const cleanCatOv = {};
    if (s.spendingCategoryOverrides && typeof s.spendingCategoryOverrides === "object" && !Array.isArray(s.spendingCategoryOverrides)) {
      for (const [k, v] of Object.entries(s.spendingCategoryOverrides)) {
        const ks = String(k || "").trim();
        const vs = String(v || "").trim();
        if (ks && vs) cleanCatOv[ks] = vs;
      }
    }
    APP.spendCategoryOverrides = cleanCatOv;
    const cleanCatRules = [];
    if (Array.isArray(s.spendingCategoryRules)) {
      const seenPat = new Set();
      for (const r of s.spendingCategoryRules) {
        if (!r || typeof r !== "object") continue;
        const pat = String(r.pattern || "").trim().toLowerCase().replace(/\s+/g, " ");
        const cat = String(r.category || "").trim();
        if (pat.length >= 2 && cat && !seenPat.has(pat)) {
          seenPat.add(pat);
          cleanCatRules.push({ pattern: pat, category: cat, updatedAt: String(r.updatedAt || "") });
        }
      }
    }
    APP.spendCategoryRules = cleanCatRules;

    // Restore persisted Spending anomaly confirmations & trusted entities
    const validAnomSt = new Set(["confirmed_anomaly", "safe", "resolved"]);
    const cleanAnomSt = {};
    if (s.spendingAnomalyStatuses && typeof s.spendingAnomalyStatuses === "object" && !Array.isArray(s.spendingAnomalyStatuses)) {
      for (const [k, v] of Object.entries(s.spendingAnomalyStatuses)) {
        const ks = String(k || "").trim();
        const vs = String(v || "").trim().toLowerCase();
        if (ks && validAnomSt.has(vs)) cleanAnomSt[ks] = vs;
      }
    }
    APP.spendAnomalyStatuses = cleanAnomSt;
    const cleanTrusted = {};
    if (s.spendingTrustedMerchants && typeof s.spendingTrustedMerchants === "object" && !Array.isArray(s.spendingTrustedMerchants)) {
      for (const [k, v] of Object.entries(s.spendingTrustedMerchants)) {
        const ks = String(k || "").trim().toLowerCase().replace(/\s+/g, " ");
        const vs = String(v || "").trim();
        if (ks.length >= 2 && vs) cleanTrusted[ks] = vs;
      }
    }
    APP.spendTrustedMerchants = cleanTrusted;

    // Restore persisted Holding Asset Class overrides
    const cleanHoldingOv = {};
    if (s.holdingClassOverrides && typeof s.holdingClassOverrides === "object" && !Array.isArray(s.holdingClassOverrides)) {
      for (const [k, v] of Object.entries(s.holdingClassOverrides)) {
        const rawK = String(k || "").trim();
        const vs = String(v || "").trim();
        if (!rawK || !vs) continue;
        if (rawK.includes("|")) {
          const idxBar = rawK.indexOf("|");
          const aidP = rawK.slice(0, idxBar).trim();
          const symP = rawK.slice(idxBar + 1).trim().toUpperCase();
          if (aidP && symP) cleanHoldingOv[`${aidP}|${symP}`] = vs;
        } else {
          cleanHoldingOv[rawK.toUpperCase()] = vs;
        }
      }
    }
    APP.holdingClassOverrides = cleanHoldingOv;
    if (APP.extQuotes && typeof APP.extQuotes.autoSyncMinutes === "number") {
      APP.extQuoteAutoSyncMinutes = APP.extQuotes.autoSyncMinutes;
    } else if (typeof s.extQuoteAutoSyncMinutes === "number") {
      APP.extQuoteAutoSyncMinutes = Math.max(0, Math.min(1440, Math.round(s.extQuoteAutoSyncMinutes)));
    } else {
      APP.extQuoteAutoSyncMinutes = 5;
    }

    // Expose safe read-only debug hooks for E2E verification (verify_chrome.py)
    window.__MYNETWORTH__ = {
      getState: () => ({
        serverMode: APP.serverMode,
        androidMode: APP.androidMode,
        activeView: APP.activeView,
        lang: APP.lang || "en",
        scope: APP.scope,
        timeframe: APP.timeframe,
        privacyMode: APP.privacyMode,
        hideAccountNames: APP.hideAccountNames,
        isDemo: APP.vault.isDemo,
        accountCount: Object.keys(APP.vault.accounts || {}).length,
        positionCount: (APP.vault.positions || []).length,
        txCount: (APP.vault.transactions || []).length,
        orderCount: (APP.vault.orders || []).length,
        stmtCount: (APP.vault.statements || []).length,
        fixedAssetCount: (APP.vault.fixedAssets || []).length,
        includeFixedAssets: APP.includeFixedAssets,
        spendInstFilter: APP.spendInstFilter || "",
        spendAcctSelection: APP.spendAcctSelection || {},
        spendCategoryOverrides: APP.spendCategoryOverrides || {},
        spendCategoryRules: APP.spendCategoryRules || [],
        spendAnomalyStatuses: APP.spendAnomalyStatuses || {},
        spendTrustedMerchants: APP.spendTrustedMerchants || {},
        spendSort: Object.assign({}, APP.spendSort || { key: "date", dir: "desc" }),
        spendIntel: typeof getSpendingIntelligenceSnapshot === "function" ? getSpendingIntelligenceSnapshot() : null,
        holdingClassOverrides: APP.holdingClassOverrides || {},
        extQuotes: APP.extQuotes,
        extQuoteAutoSyncMinutes: APP.extQuoteAutoSyncMinutes,
        spendingSummary: APP.derived && APP.derived.spendingIncome ? APP.derived.spendingIncome.summary : null,
        spendingByCategory: APP.derived && APP.derived.spendingIncome ? APP.derived.spendingIncome.byCategory : [],
        allocByClass: APP.derived && APP.derived.allocation ? APP.derived.allocation.assetClass : [],
        totalCash: APP.derived ? (APP.derived.kpis.totalCash || 0) : 0,
        snaptrade: APP.snaptrade,
        plaid: APP.plaid,
        ai: APP.ai,
        gdrive: APP.gdrive,
        wifiSync: APP.wifiSync,
        githubSync: APP.githubSync,
        appUpdate: APP.appUpdate,
        aiReportCount: (APP.vault.aiTradingReports || []).length,
        trTab: APP.trTab,
        ovWinState: { networth: APP.ovNwWin, alloc: APP.ovAllocWin },
        panelWinState: Object.assign({}, APP.panelWinState),
        trWinState: { chart: APP.trChartWin, bottom: APP.trBottomWin, aiReport: APP.trAiReportWin },
        trAiPreset: APP.trAiPreset,
        trAiAggregate: APP.trAiAggregate,
        trAiMetrics: APP.trAiMetrics,
        importStatus: APP.importStatus,
        analyticsStats: AnalyticsEngine.getStats(),
        analyticsPending: APP.analyticsPending,
        totalNetWorth: APP.derived ? APP.derived.kpis.totalNetWorth : 0,
        dayGain: APP.derived ? APP.derived.kpis.dayGain : 0,
        holdingsDayGain: APP.derived ? (APP.derived.kpis.holdingsDayGain || 0) : 0,
        nonHoldingsDayGain: APP.derived ? (APP.derived.kpis.nonHoldingsDayGain || 0) : 0,
        nextDayEstimate: APP.derived ? (APP.derived.nextDayEstimate || null) : null,
        realizedPnl: APP.derived ? APP.derived.kpis.realizedPnl : 0,
        usRank: APP.derived ? computeUsNetWorthRank(APP.derived.kpis.totalNetWorth, APP.rankAgeGroup, APP.rankBasis) : null,
        retirement: APP.retProjection ? APP.retProjection.summary : null,
        retirementPlan: APP.retirementPlan,
        retirementEstimate: APP.retHistEstimate || null,
        trailingYear: APP.derived ? APP.derived.trailingYear : null,
        sampleHoldings: APP.derived ? (APP.derived.aggregatedPositions || []).slice(0, 5).map((p) => ({
          symbol: p.symbol, openTime: p.openTime, openPrice: p.openPrice,
          prevClose: p.prevClose || 0,
          dayBasisMode: p.dayBasisMode || "prev_close",
          dayBasisPrice: p.dayBasisPrice || 0,
          dayGainClose: p.dayGainClose, dayGainClosePct: p.dayGainClosePct, dayGainPct: p.dayGainPct,
        })) : [],
      }),
      importCsvText: (filename, text) => {
        const parsed = parseFidelityCsvClient(filename, text);
        const summary = mergeParsedIntoVaultClient(APP.vault, parsed);
        saveLocalStorageVault(APP.vault);
        notify("test-import");
        return summary;
      },
      setView,
      setLang: (lang) => applyLang(lang),
      renderChartSnapshot: (chartKey) => {
        const res = renderChartSnapshot(chartKey);
        return { filename: res.filename, width: res.width, height: res.height, dataUrl: res.dataUrl };
      },
      saveChartSnapshot: (chartKey) => {
        const res = saveChartSnapshot(chartKey);
        return res ? { filename: res.filename, width: res.width, height: res.height } : null;
      },
      getTreemapState: () => treemapChart.getDebugState(),
      getNwTrajectoryState: () => nwChart.getDebugState(),
      getTradingChartState: () => tradingChart.getDebugState(),
      mobileBack: () => (typeof window.__mnwHandleBack === "function" ? window.__mnwHandleBack() : false),
    };

    notify("boot");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
