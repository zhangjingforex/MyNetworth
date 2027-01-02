  // --- Centralized Reactive Application State ---
  function createEmptyVault() {
    return {
      version: 1,
      isDemo: false,
      updatedAt: null,
      accounts: {},
      positions: [],
      positionSnapshots: [],
      transactions: [],
      orders: [],
      balanceHistory: [],
      statements: [],
      fixedAssets: [],
      aiTradingReports: [],
      imports: [],
      settings: {
        privacyMode: false,
        hideAccountNames: true,
        theme: "system",
        language: "en",
        defaultTimeframe: "ALL",
        chartMode: "total",
        chartScale: "linear",
        flowMode: "sankey",
        railGroupBy: "tax",
        rankAgeGroup: "all",
        rankBasis: "dfa",
        retirementPlan: null,
        includeFixedAssetsInNetWorth: true,
        spendingAccountSelection: {},
        spendingInstitutionFilter: "",
        spendingCategoryOverrides: {},
        spendingCategoryRules: [],
        spendingAnomalyStatuses: {},
        spendingTrustedMerchants: {},
        holdingClassOverrides: {},
        extQuoteAutoSyncMinutes: 5,
        nwPeriodMode: "GLOBAL",
        nwDateStart: "",
        nwDateEnd: "",
        nwAccountIds: null,
        watchDownloads: false,
        watchDirs: [],
      },
    };
  }

  const APP = {
    vault: createEmptyVault(),
    vaultSeq: 0,
    derived: null,
    derivedVersion: 0,
    viewRenderKeys: {},
    analyticsPending: false,
    serverMode: false,
    androidMode: false,
    serverRev: 0,
    watcher: null,
    snaptrade: null,
    plaid: null,
    ai: null,
    gdrive: null,
    wifiSync: null,
    githubSync: null,
    appUpdate: null,
    importStatus: null,
    extQuotes: null,
    extQuoteAutoSyncMinutes: 5,
    fedBenchmarks: null,
    fedRev: 0,
    syncModalTab: "snaptrade",

    // Interactive view state
    activeView: "overview",
    scope: { kind: "all", value: "all", label: "All Accounts" }, // kind: "all" | "institution" | "bucket" | "account"
    timeframe: "ALL",
    nwMode: "total",       // total | institution | accounts | tax | capital
    nwScale: "linear",     // linear | log | pct
    nwPeriodMode: "GLOBAL", // GLOBAL | 1M | 3M | 6M | YTD | 1Y | 3Y | 5Y | ALL | CUSTOM
    nwDateStart: "",       // YYYY-MM-DD (when CUSTOM)
    nwDateEnd: "",         // YYYY-MM-DD (when CUSTOM)
    nwAccountIds: null,    // null = follow global APP.scope | string[] = custom combination of accounts
    nwFilterVersion: 0,
    showDrawdown: true,
    showCashflow: true,
    ovNwWin: "normal",     // normal | minimized | maximized (synced with panelWinState)
    ovAllocWin: "normal",  // normal | minimized | maximized (synced with panelWinState)
    panelWinState: {},     // { [panelId]: "normal" | "minimized" | "maximized" } across all multi-panel views
    allocDim: "assetClass", // assetClass | institution | taxBucket | account
    flowMode: "sankey",    // sankey | institution_flow | network | capital_flow
    tmMetric: "totalGainPct", // totalGainPct | dayGainPct | assetClass
    tmAggregate: true,
    holdingsSearch: "",
    holdingsClass: "",
    holdingsAggregate: false,
    holdingsSort: { key: "currentValue", dir: "desc" },
    holdingsLimit: 150,
    trChartMode: "equity", // equity | monthly | by_symbol | by_tax_bucket
    trMonthlyUnit: "dollar", // dollar | pct
    trTab: "roundtrips",   // roundtrips | aggregated | broker_orders | orders | ai_analysis
    trAggAct: "",
    trAggLimit: 150,
    trChartWin: "normal",  // normal | minimized | maximized
    trBottomWin: "normal", // normal | minimized | maximized
    trAiReportWin: "normal", // normal | minimized | maximized
    trAiPreset: "1M",      // 7D | 1M | PREV_M | 3M | PREV_Q | YTD | 1Y | PREV_Y | ALL | CUSTOM
    trAiStart: "",
    trAiEnd: "",
    trAiAggregate: false,  // false = per-account raw | true = same-day same-symbol same-activity across all accounts (ignores account types)
    trAiAggMinimized: false,
    trAiAggSearch: "",
    trAiAggActFilter: "",
    trAiMetrics: null,
    trAiMetricsKey: "",
    trAiFullPrompt: "",
    trAiActiveReportId: "",
    trSearch: "",
    trCategory: "",
    trShowSweeps: false,
    trRtLimit: 150,
    trOrdLimit: 150,
    trLimit: 150,
    cfMode: "monthly",     // monthly | income | cumulative
    spendMode: "monthly",  // monthly | category | institution
    spendInstFilter: "",
    spendAcctSelection: {},        // { [institutionName]: string[] of selected accountIds } (absent key = all accounts for that inst)
    spendAcctSelectionVersion: 0,
    spendAcctPickerOpen: false,
    spendCategoryOverrides: {},    // { [txOverrideKey]: categoryName }
    spendCategoryRules: [],        // [{ pattern, category, updatedAt }]
    spendAnomalyStatuses: {},      // { [txOverrideKey]: "confirmed_anomaly" | "safe" | "resolved" }
    spendTrustedMerchants: {},     // { [simKey]: "trusted" }
    spendRecTab: "upcoming",       // upcoming | all | paused
    spendRecWindowDays: 30,        // 14 | 30 | 60 | 90
    spendAnomTab: "review",        // review | confirmed | safe
    holdingClassOverrides: {},     // { [SYM | accountId|SYM]: assetClassName }
    spendTypeFilter: "all", // all | spending | income | transfers
    spendCategory: "",
    spendSearch: "",
    spendSort: { key: "date", dir: "desc" }, // key: date | amount, dir: desc | asc
    spendLimit: 150,
    privacyMode: false,
    hideAccountNames: true,
    theme: "system",       // system | light | dark
    lang: "en",            // en | zh
    railVisible: true,
    railGroupBy: "tax",    // tax | institution
    rankAgeGroup: "all",   // all | u35 | 35_44 | 45_54 | 55_64 | 65_74 | 75p
    rankBasis: "dfa",      // dfa (quarterly Fed DFA adjusted) | scf (triennial Fed SCF)
    retirementPlan: null,
    retirementPlanCustomized: false,
    retHistEstimate: null,
    retProjection: null,
    retProjVersion: 0,
    fixedAssetsChartMode: "total",
    includeFixedAssets: true,
    hideActivityOnlyRail: false,
    hoveredAllocKey: null,
  };

  const listeners = new Set();

  function subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function applyTheme(theme) {
    APP.theme = theme || "system";
    const root = document.documentElement;
    if (APP.theme === "light" || APP.theme === "dark") {
      root.setAttribute("data-theme", APP.theme);
    } else {
      root.removeAttribute("data-theme");
    }
    try {
      if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.setSystemBarTheme === "function") {
        window.MyNetWorthAndroid.setSystemBarTheme(APP.theme);
      }
    } catch (_) {}
    try {
      if (typeof treemapChart !== "undefined" && treemapChart && APP.activeView === "holdings") {
        treemapChart.drawOverlay();
      }
    } catch (_) {}
  }

  function applyPrivacy(on) {
    APP.privacyMode = Boolean(on);
    window.__NW_PRIVACY_ON__ = APP.privacyMode;
    const btn = document.getElementById("privacy-btn");
    if (btn) {
      btn.setAttribute("aria-pressed", String(APP.privacyMode));
      btn.classList.toggle("privacy-on", APP.privacyMode);
    }
  }

  function applyHideAccountNames(on) {
    APP.hideAccountNames = Boolean(on);
    window.__NW_HIDE_ACCT_NAMES__ = APP.hideAccountNames;
    const btn = document.getElementById("mask-acct-btn");
    if (btn) {
      btn.setAttribute("aria-pressed", String(APP.hideAccountNames));
      btn.classList.toggle("mask-on", APP.hideAccountNames);
      btn.title = nwTr(APP.hideAccountNames
        ? "Account names hidden — click to show real names (Shortcut: N)"
        : "Account names visible — click to hide as Account Type (Shortcut: N)");
    }
  }

  function applyLang(lang, { silent = false } = {}) {
    const next = lang === "zh" ? "zh" : "en";
    APP.lang = next;
    window.__NW_LANG__ = next;
    writeSavedLang(next);
    document.documentElement.lang = next === "zh" ? "zh-CN" : "en";
    const btn = document.getElementById("lang-btn");
    if (btn) {
      btn.textContent = next === "zh" ? "EN" : "中文";
      btn.setAttribute("aria-pressed", String(next === "zh"));
      btn.title = next === "zh" ? "Switch to English / 切换英文" : "切换简体中文 / Switch to Chinese";
    }
    translateDomTree(document.body);
    if (!silent) {
      APP.derivedVersion++;
      APP.viewRenderKeys = {};
      emitListeners("lang");
    }
  }

  const STATUS_ONLY_REASONS = new Set([
    "snaptrade-config",
    "snaptrade-sync-start",
    "snaptrade-disconnect",
    "plaid-config",
    "plaid-sync-start",
    "plaid-disconnect",
    "ai-config",
    "ai-analyze-start",
    "gdrive-config",
    "gdrive-sync-start",
    "gdrive-disconnect",
    "wifi-config",
    "wifi-sync-start",
    "wifi-disconnect",
    "github-config",
    "github-sync-start",
    "github-disconnect",
    "app-update",
    "ext-quote-config",
  ]);

  const DATA_MUTATION_REASONS = new Set([
    "boot",
    "import",
    "server-sync",
    "quotes-refresh",
    "fixed-assets",
    "manual-snapshot",
    "reset",
    "watcher-scan",
    "watcher-config",
    "demo",
    "test-import",
    "update",
  ]);

  function emitListeners(reason) {
    for (const fn of listeners) {
      try {
        fn(reason);
      } catch (err) {
        console.error("[MyNetWorth] listener error:", err);
      }
    }
  }

  function resetTableLimits() {
    APP.holdingsLimit = 150;
    APP.trRtLimit = 150;
    APP.trOrdLimit = 150;
    APP.trLimit = 150;
    APP.spendLimit = 150;
  }

  function commitDerived(derived, reason) {
    APP.derived = derived;
    APP.derivedVersion++;
    APP.viewRenderKeys = {};
    APP.analyticsPending = false;
    resetTableLimits();
    emitListeners(reason);
  }

  function notify(reason = "update") {
    // 1. Status-only updates (SnapTrade progress/config): zero analytics or table work
    if (STATUS_ONLY_REASONS.has(reason)) {
      emitListeners(reason);
      return;
    }

    // 2. Privacy toggle: reuse derived data cleanly; just re-format active view & shell
    if (reason === "privacy") {
      APP.viewRenderKeys = {};
      emitListeners("privacy");
      return;
    }

    // 3. Scope or timeframe change: O(1) LRU cache hit, else multi-threaded Web Worker compute
    if (reason === "scope" || reason === "timeframe") {
      const dispatch = AnalyticsEngine.computeAsync(
        APP.vault,
        APP.vaultSeq,
        APP.scope,
        APP.timeframe,
        (derived) => commitDerived(derived, reason)
      );
      if (!dispatch.immediate) {
        APP.analyticsPending = true;
        emitListeners("analytics-pending");
      }
      return;
    }

    // 4. Vault data mutated (boot, import, server-sync, reset, etc.): bump seq, rebuild index & warm cache
    if (DATA_MUTATION_REASONS.has(reason) || !APP.derived) {
      APP.vaultSeq++;
      AnalyticsEngine.clearCacheForNewVault();
      const derived = AnalyticsEngine.computeSync(APP.vault, APP.vaultSeq, APP.scope, APP.timeframe);
      commitDerived(derived, reason);
      AnalyticsEngine.scheduleBackgroundWarm(APP.vault, APP.vaultSeq, derived);
      return;
    }

    emitListeners(reason);
  }

  function setScope(kind, value, label) {
    if (APP.scope.kind === kind && APP.scope.value === value && APP.scope.label === label) return;
    APP.scope = { kind, value, label };
    notify("scope");
  }

  function setView(viewName) {
    const valid = ["overview", "flow", "holdings", "trading", "cashflow", "spending", "assets", "retirement", "statements"];
    if (!valid.includes(viewName)) return;
    if (viewName !== "overview" && typeof nwChart !== "undefined" && nwChart && typeof nwChart.closeAccountPopover === "function") {
      nwChart.closeAccountPopover();
    }
    if (APP.activeView === viewName && APP.viewRenderKeys[viewName]) return;
    APP.activeView = viewName;
    document.querySelectorAll(".view-tab").forEach((btn) => {
      const isAct = btn.dataset.view === viewName;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", String(isAct));
    });
    document.querySelectorAll(".view-pane").forEach((pane) => {
      pane.classList.toggle("active", pane.dataset.view === viewName);
    });
    // Zero analytics recompute! Lazily hydrate ONLY this view if dirty, then draw its canvas.
    emitListeners("view");
  }
