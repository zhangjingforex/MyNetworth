  // --- Unified Window Resize Manager (Minimize / Maximize / Restore) Across All Multi-Panel Views ---
  const VIEW_WIN_GROUPS = {
    overview: {
      viewId: "view-overview",
      layoutId: "overview-grid",
      panels: ["ov-nw-panel", "ov-alloc-panel", "ov-movers-panel", "us-rank-panel"],
      pairRows: [{ rowId: "ov-bottom-row", left: "ov-alloc-panel", right: "ov-movers-panel" }],
      redraw() {
        if (typeof nwChart !== "undefined" && nwChart) { nwChart.lastDrawKey = ""; nwChart.draw(); }
        if (typeof donutChart !== "undefined" && donutChart) { donutChart.lastDrawKey = ""; donutChart.draw(); }
        if (typeof usRankChart !== "undefined" && usRankChart) usRankChart.draw(true);
      },
    },
    holdings: {
      viewId: "view-holdings",
      layoutId: "holdings-layout",
      panels: ["hld-map-panel", "hld-table-panel"],
      redraw() {
        if (typeof treemapChart !== "undefined" && treemapChart) { treemapChart.lastDrawKey = ""; treemapChart.draw(); }
      },
    },
    cashflow: {
      viewId: "view-cashflow",
      layoutId: "cashflow-layout",
      panels: ["cf-chart-panel", "cf-table-panel"],
      redraw() {
        if (typeof cashflowChart !== "undefined" && cashflowChart) { cashflowChart.lastDrawKey = ""; cashflowChart.draw(); }
      },
    },
    spending: {
      viewId: "view-spending",
      layoutId: "spending-layout",
      panels: ["sp-chart-panel", "sp-donut-card", "sp-merch-card", "sp-recurring-card", "sp-anomaly-card", "sp-table-panel"],
      pairRows: [
        { rowId: "spend-mid-grid", left: "sp-donut-card", right: "sp-merch-card" },
        { rowId: "spend-intel-grid", left: "sp-recurring-card", right: "sp-anomaly-card" },
      ],
      redraw() {
        if (typeof spendingChart !== "undefined" && spendingChart) { spendingChart.lastDrawKey = ""; spendingChart.draw(); }
        if (typeof spendDonutChart !== "undefined" && spendDonutChart) { spendDonutChart.lastDrawKey = ""; spendDonutChart.draw(); }
      },
    },
    retirement: {
      viewId: "view-retirement",
      layoutId: "retirement-layout",
      panels: ["ret-controls-panel", "ret-chart-panel", "ret-table-panel"],
      sidebars: [{ wsId: "ret-workspace", sideId: "ret-controls-panel" }],
      redraw() {
        if (typeof retirementChart !== "undefined" && retirementChart) { retirementChart.lastDrawKey = ""; retirementChart.draw(); }
      },
    },
    assets: {
      viewId: "view-assets",
      layoutId: "assets-layout",
      panels: ["fa-form-panel", "fa-chart-panel", "fa-list-panel"],
      sidebars: [{ wsId: "assets-workspace", sideId: "fa-form-panel" }],
      redraw() {
        if (typeof fixedAssetsChart !== "undefined" && fixedAssetsChart) { fixedAssetsChart.lastDrawKey = ""; fixedAssetsChart.draw(); }
      },
    },
  };

  function getPanelWinState(panelId) {
    return (APP.panelWinState && APP.panelWinState[panelId]) || "normal";
  }

  function findViewKeyForPanel(panelId) {
    for (const [vk, cfg] of Object.entries(VIEW_WIN_GROUPS)) {
      if (cfg.panels.includes(panelId)) return vk;
    }
    return null;
  }

  function applyViewWindowLayout(viewKey) {
    const cfg = VIEW_WIN_GROUPS[viewKey];
    if (!cfg) return;
    const viewEl = document.getElementById(cfg.viewId);
    const layoutEl = document.getElementById(cfg.layoutId);
    if (!viewEl || !layoutEl) return;

    // Keep legacy Overview state aliases synchronized
    if (viewKey === "overview") {
      APP.ovNwWin = getPanelWinState("ov-nw-panel");
      APP.ovAllocWin = getPanelWinState("ov-alloc-panel");
    }

    // Clear previous maximize tree classes cleanly before re-evaluating
    layoutEl.querySelectorAll(".win-hidden-by-max, .win-ancestor-max").forEach((node) => {
      node.classList.remove("win-hidden-by-max", "win-ancestor-max");
    });

    const maxId = cfg.panels.find((pid) => getPanelWinState(pid) === "maximized") || null;
    viewEl.classList.toggle("view-has-max", Boolean(maxId));
    layoutEl.classList.toggle("layout-has-max", Boolean(maxId));

    for (const pid of cfg.panels) {
      const pEl = document.getElementById(pid);
      const st = getPanelWinState(pid);
      if (pEl) {
        pEl.classList.toggle("win-minimized", st === "minimized");
        pEl.classList.toggle("win-maximized", st === "maximized");
      }
      const minBtn = document.querySelector(`.win-ctrl-btn[data-win-act="min"][data-win-target="${pid}"]`);
      const maxBtn = document.querySelector(`.win-ctrl-btn[data-win-act="max"][data-win-target="${pid}"]`);
      if (minBtn) {
        const active = st === "minimized";
        minBtn.classList.toggle("active", active);
        minBtn.setAttribute("aria-pressed", String(active));
        minBtn.textContent = active ? "＋" : "─";
        minBtn.title = nwTr(active ? "Restore window" : "Minimize to title bar");
      }
      if (maxBtn) {
        const active = st === "maximized";
        maxBtn.classList.toggle("active", active);
        maxBtn.setAttribute("aria-pressed", String(active));
        maxBtn.textContent = active ? "⤡" : "⤢";
        maxBtn.title = nwTr(active ? "Restore layout" : "Maximize to full space");
      }
    }

    if (maxId) {
      // Walk up from maximized panel to layoutEl, hiding all non-ancestor siblings at every level
      let cur = document.getElementById(maxId);
      while (cur && cur !== layoutEl && cur.parentElement) {
        const parent = cur.parentElement;
        for (const sib of parent.children) {
          if (sib !== cur) sib.classList.add("win-hidden-by-max");
        }
        if (parent !== layoutEl) parent.classList.add("win-ancestor-max");
        cur = parent;
      }
    }

    // Update 2-column pair rows & sidebar workspaces when not maximized
    for (const pr of (cfg.pairRows || [])) {
      const rowEl = document.getElementById(pr.rowId);
      if (!rowEl) continue;
      const lMin = !maxId && getPanelWinState(pr.left) === "minimized";
      const rMin = !maxId && getPanelWinState(pr.right) === "minimized";
      rowEl.classList.toggle("pair-min-left", lMin && !rMin);
      rowEl.classList.toggle("pair-min-right", !lMin && rMin);
      rowEl.classList.toggle("pair-min-both", lMin && rMin);
    }
    for (const sb of (cfg.sidebars || [])) {
      const wsEl = document.getElementById(sb.wsId);
      if (!wsEl) continue;
      wsEl.classList.toggle("ws-side-min", !maxId && getPanelWinState(sb.sideId) === "minimized");
    }

    if (APP.activeView === viewKey && typeof cfg.redraw === "function") {
      requestAnimationFrame(() => cfg.redraw());
    }
  }

  function applyOverviewWindowLayout() {
    applyViewWindowLayout("overview");
  }

  function initUnifiedWindowControls() {
    document.querySelectorAll(".win-ctrl-btn[data-win-target][data-win-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.winTarget;
        const act = btn.dataset.winAct;
        const vk = findViewKeyForPanel(pid);
        if (!vk) return;
        const cfg = VIEW_WIN_GROUPS[vk];
        const cur = getPanelWinState(pid);
        if (act === "min") {
          APP.panelWinState[pid] = cur === "minimized" ? "normal" : "minimized";
        } else if (act === "max") {
          if (cur === "maximized") {
            APP.panelWinState[pid] = "normal";
          } else {
            for (const other of cfg.panels) {
              if (other !== pid && getPanelWinState(other) === "maximized") {
                APP.panelWinState[other] = "normal";
              }
            }
            APP.panelWinState[pid] = "maximized";
          }
        }
        applyViewWindowLayout(vk);
      });
    });
    for (const vk of Object.keys(VIEW_WIN_GROUPS)) {
      applyViewWindowLayout(vk);
    }
  }

  // --- Header Navigation, Account Scope Picker, Chart Controls & Statusbar ---
  function initHeaderNav() {
    const pickerBtn = document.getElementById("acct-picker-btn");
    const pickerPop = document.getElementById("acct-pop");
    const acctSearch = document.getElementById("acct-search");

    const closePicker = () => {
      if (pickerPop) pickerPop.hidden = true;
      if (pickerBtn) pickerBtn.setAttribute("aria-expanded", "false");
    };

    if (pickerBtn && pickerPop) {
      pickerBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const opening = pickerPop.hidden;
        pickerPop.hidden = !opening;
        pickerBtn.setAttribute("aria-expanded", String(opening));
        if (opening) {
          renderAccountPickerList();
          if (acctSearch) { acctSearch.value = ""; acctSearch.focus(); }
        }
      });
      pickerPop.addEventListener("click", (e) => e.stopPropagation());
      document.addEventListener("click", closePicker);
    }

    if (acctSearch) {
      acctSearch.addEventListener("input", () => renderAccountPickerList(acctSearch.value));
    }

    // View tabs
    document.querySelectorAll(".view-tab").forEach((btn) => {
      btn.addEventListener("click", () => setView(btn.dataset.view));
    });

    // Timeframe buttons
    document.querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.timeframe = btn.dataset.tf;
        document.querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleSettingsSave();
        notify("timeframe");
      });
    });

    // Privacy toggle
    const privBtn = document.getElementById("privacy-btn");
    if (privBtn) {
      privBtn.addEventListener("click", () => {
        applyPrivacy(!APP.privacyMode);
        scheduleSettingsSave();
        notify("privacy");
      });
    }

    // Independent Hide Account Names toggle
    const maskAcctBtn = document.getElementById("mask-acct-btn");
    if (maskAcctBtn) {
      maskAcctBtn.addEventListener("click", () => {
        applyHideAccountNames(!APP.hideAccountNames);
        scheduleSettingsSave();
        notify("mask-acct");
        showToast(APP.hideAccountNames ? "Account names hidden (Account Type ••••)" : "Showing real account names", "info", 1800);
      });
    }

    // Theme toggle (system -> light -> dark)
    const themeBtn = document.getElementById("theme-btn");
    if (themeBtn) {
      themeBtn.addEventListener("click", () => {
        const order = ["system", "light", "dark"];
        const next = order[(order.indexOf(APP.theme) + 1) % order.length];
        applyTheme(next);
        scheduleSettingsSave();
        showToast(`Theme: ${next.charAt(0).toUpperCase() + next.slice(1)}`, "info", 1800);
      });
    }

    // Language toggle (EN <-> 简体中文)
    const langBtn = document.getElementById("lang-btn");
    if (langBtn) {
      langBtn.addEventListener("click", () => {
        const next = APP.lang === "zh" ? "en" : "zh";
        applyLang(next);
        scheduleSettingsSave();
        showToast(next === "zh" ? "已切换为简体中文" : "Switched to English", "info", 1800);
      });
    }

    // Side rail toggle
    const railBtn = document.getElementById("rail-toggle-btn");
    const railEl = document.getElementById("side-rail");
    if (railBtn && railEl) {
      railBtn.addEventListener("click", () => {
        APP.railVisible = !APP.railVisible;
        railEl.classList.toggle("collapsed", !APP.railVisible);
        railBtn.setAttribute("aria-pressed", String(APP.railVisible));
        // Let canvases resize on next frame
        requestAnimationFrame(() => redrawActiveCanvases());
      });
    }

    // Overview chart mode buttons
    document.querySelectorAll("#nw-mode-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.nwMode = btn.dataset.mode;
        document.querySelectorAll("#nw-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleSettingsSave();
        nwChart.draw();
      });
    });

    // Overview scale buttons
    document.querySelectorAll("#nw-scale-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.nwScale = btn.dataset.scale;
        document.querySelectorAll("#nw-scale-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleSettingsSave();
        nwChart.draw();
      });
    });

    const chkDd = document.getElementById("chk-drawdown");
    if (chkDd) {
      chkDd.addEventListener("change", () => {
        APP.showDrawdown = chkDd.checked;
        nwChart.draw();
      });
    }
    const chkCf = document.getElementById("chk-cfbars");
    if (chkCf) {
      chkCf.addEventListener("change", () => {
        APP.showCashflow = chkCf.checked;
        nwChart.draw();
      });
    }

    // Allocation dimension buttons
    document.querySelectorAll("#alloc-dim-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.allocDim = btn.dataset.dim;
        document.querySelectorAll("#alloc-dim-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderAllocationLegend();
        donutChart.draw();
      });
    });

    // Unified window resize controls (Minimize / Maximize / Restore) across all multi-panel views
    initUnifiedWindowControls();

    // US Nationwide Net Worth Rank cohort selector, dataset basis toggle & Fed refresh
    const rankAgeSel = document.getElementById("us-rank-age-sel");
    if (rankAgeSel) {
      rankAgeSel.addEventListener("change", () => {
        APP.rankAgeGroup = getUsRankCohort(rankAgeSel.value).key;
        scheduleSettingsSave();
        renderUsNetWorthRank();
        usRankChart.draw(true);
      });
    }

    document.querySelectorAll("#us-rank-basis-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.rankBasis = btn.dataset.basis === "scf" ? "scf" : "dfa";
        document.querySelectorAll("#us-rank-basis-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleSettingsSave();
        renderUsNetWorthRank();
        usRankChart.draw(true);
      });
    });

    const rankRefBtn = document.getElementById("us-rank-refresh-btn");
    if (rankRefBtn) {
      rankRefBtn.addEventListener("click", async () => {
        if (rankRefBtn.disabled) return;
        const origTxt = rankRefBtn.textContent;
        rankRefBtn.disabled = true;
        rankRefBtn.textContent = "Checking…";
        try {
          const fed = await refreshFedBenchmarks(false);
          const qTxt = fed && fed.dfaQuarter ? ` + ${fmtFedQuarterShort(fed.dfaQuarter)} DFA` : "";
          showToast(`Federal Reserve data up to date (${(fed && fed.scfYear) || 2025} SCF${qTxt})`, "ok", 4000);
        } catch (err) {
          showToast(`Federal Reserve check failed: ${err.message || err}`, "err", 4800);
        } finally {
          rankRefBtn.disabled = false;
          rankRefBtn.textContent = origTxt;
        }
      });
    }

    // Right rail grouping toggle (By Type | By Inst)
    document.querySelectorAll("#rail-group-seg .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.railGroupBy = btn.dataset.railGrp === "institution" ? "institution" : "tax";
        document.querySelectorAll("#rail-group-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleSettingsSave();
        renderAccountsRail();
      });
    });

    // Flow mode buttons
    document.querySelectorAll("#flow-mode-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.flowMode = btn.dataset.flow;
        document.querySelectorAll("#flow-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        const hint = document.getElementById("flow-hint");
        if (hint) {
          hint.textContent = APP.flowMode === "network"
            ? "Drag nodes to rearrange • Dashed blue ring = shared ticker across multiple accounts • Click account to isolate"
            : "Hover any node or ribbon to trace wealth flows • Click an institution, account, or tax bucket node to filter";
        }
        scheduleSettingsSave();
        flowCanvas.draw();
      });
    });
  }

  function renderAccountPickerList(query = "") {
    const host = document.getElementById("acct-pop-list");
    if (!host || !APP.derived) return;
    clearEl(host);
    const q = String(query || "").trim().toLowerCase();
    const accts = APP.derived.allAccounts || [];
    const totalAll = accts.reduce((s, a) => s + (a.currentValue || 0), 0);

    const pickItem = (kind, value, label, sub, val, color, active) => {
      const btn = el("button", {
        type: "button",
        class: `acct-pop-item${active ? " active" : ""}`,
        onClick: () => {
          setScope(kind, value, label);
          const pop = document.getElementById("acct-pop");
          const pBtn = document.getElementById("acct-picker-btn");
          if (pop) pop.hidden = true;
          if (pBtn) pBtn.setAttribute("aria-expanded", "false");
        },
      }, [
        el("div", { class: "acct-pop-item-left" }, [
          el("span", { class: "acct-btn-dot", style: { background: color } }),
          el("div", {}, [
            el("div", { class: "acct-pop-name", text: label }),
            sub ? el("div", { class: "acct-pop-meta", text: sub }) : null,
          ]),
        ]),
        el("span", { class: "acct-pop-val", text: fmtMoney(val, { compact: true }) }),
      ]);
      host.appendChild(btn);
    };

    if (!q || "all accounts".includes(q)) {
      const instCnt = (APP.derived.institutions || []).length;
      const instTxt = instCnt > 1 ? ` across ${instCnt} institutions` : "";
      pickItem("all", "all", "All Accounts", `${accts.length} accounts${instTxt}`, totalAll, "#0284c7", APP.scope.kind === "all");
    }

    // Institutions (Fidelity, Charles Schwab, Citi, Bank of America, etc.)
    const instEntries = (APP.derived.institutions || [])
      .filter((inst) => !q || `${inst.name} ${inst.short}`.toLowerCase().includes(q));
    if (instEntries.length) {
      host.appendChild(el("div", { class: "acct-pop-sec", text: "Institutions" }));
      for (const inst of instEntries) {
        pickItem(
          "institution",
          inst.name,
          inst.name,
          `${inst.count} account${inst.count === 1 ? "" : "s"}`,
          inst.totalValue,
          inst.color,
          APP.scope.kind === "institution" && APP.scope.value === inst.name
        );
      }
    }

    // Tax buckets
    const bucketSums = new Map();
    for (const a of accts) {
      bucketSums.set(a.taxBucket, (bucketSums.get(a.taxBucket) || 0) + (a.currentValue || 0));
    }
    const bucketEntries = Array.from(bucketSums.entries())
      .filter(([bk]) => !q || (TAX_BUCKET_META[bk]?.label || bk).toLowerCase().includes(q))
      .sort((a, b) => b[1] - a[1]);

    if (bucketEntries.length) {
      host.appendChild(el("div", { class: "acct-pop-sec", text: "Tax Buckets" }));
      for (const [bk, val] of bucketEntries) {
        const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
        const cnt = accts.filter((a) => a.taxBucket === bk).length;
        const isBkAct = (APP.scope.kind === "bucket" && APP.scope.value === bk)
          || (APP.scope.kind === "trading_bucket" && (bk === APP.scope.value || (APP.scope.value === "taxable" && bk === "cash")));
        pickItem("bucket", bk, meta.short, `${cnt} account${cnt === 1 ? "" : "s"}`, val, meta.color, isBkAct);
      }
    }

    // Individual accounts
    const filteredAccts = accts.filter((a) => !q || `${fmtAccountName(a)} ${fmtAccountNumber(a.maskedNumber)} ${a.type} ${a.institution || ""}`.toLowerCase().includes(q));
    if (filteredAccts.length) {
      host.appendChild(el("div", { class: "acct-pop-sec", text: "Accounts" }));
      for (const a of filteredAccts) {
        const dispName = fmtAccountName(a);
        const dispNum = fmtAccountNumber(a.maskedNumber);
        pickItem("account", a.id, dispName, `${institutionShort(a.institution)} • ${a.type}${dispNum ? ` • ${dispNum}` : ""}`, a.currentValue || 0, a.color, APP.scope.kind === "account" && APP.scope.value === a.id);
      }
    }
  }

  function renderHeaderAndStatus() {
    const d = APP.derived;
    if (!d) return;

    const demoPill = document.getElementById("demo-pill");
    if (demoPill) demoPill.hidden = !APP.vault.isDemo;

    const lbl = document.getElementById("acct-btn-label");
    const cnt = document.getElementById("acct-btn-count");
    const dot = document.getElementById("acct-btn-dot");
    if (lbl) lbl.textContent = fmtScopeLabel(APP.scope);
    if (cnt) cnt.textContent = `(${d.scopedAccounts.length})`;
    if (dot) {
      let c = "#0284c7";
      if (APP.scope.kind === "institution") c = institutionColor(APP.scope.value);
      else if (APP.scope.kind === "bucket" || APP.scope.kind === "trading_bucket") c = (TAX_BUCKET_META[APP.scope.value] || TAX_BUCKET_META.other).color;
      else if (APP.scope.kind === "account" && d.accountById[APP.scope.value]) c = d.accountById[APP.scope.value].color;
      dot.style.background = c;
    }

    const syncDot = document.getElementById("header-sync-dot");
    const syncBtn = document.getElementById("open-sync-btn");
    const quickSyncBtn = document.getElementById("quick-snap-sync-btn");
    const modeDot = document.getElementById("status-mode-dot");
    const modeTxt = document.getElementById("status-mode-text");
    const watcherRunning = Boolean(APP.serverMode && APP.watcher && APP.watcher.running);
    const stRegistered = Boolean(APP.serverMode && APP.snaptrade && APP.snaptrade.registered);
    const stSyncing = Boolean(APP.serverMode && APP.snaptrade && APP.snaptrade.syncing);
    const plLinked = Boolean(APP.serverMode && APP.plaid && APP.plaid.linkedItemsCount > 0);
    const plSyncing = Boolean(APP.serverMode && APP.plaid && APP.plaid.syncing);
    const gdReady = Boolean(APP.serverMode && APP.gdrive && APP.gdrive.ready);
    const gdSyncing = Boolean(APP.serverMode && APP.gdrive && APP.gdrive.syncing);
    const wfReady = Boolean(APP.serverMode && APP.wifiSync && APP.wifiSync.ready);
    const wfSyncing = Boolean(APP.serverMode && APP.wifiSync && APP.wifiSync.syncing);
    const ghReady = Boolean(APP.serverMode && APP.githubSync && APP.githubSync.ready);
    const ghSyncing = Boolean(APP.serverMode && APP.githubSync && APP.githubSync.syncing);
    const prog = (APP.snaptrade && APP.snaptrade.syncProgress) || null;
    const plProg = (APP.plaid && APP.plaid.syncProgress) || null;
    const gdProg = (APP.gdrive && APP.gdrive.syncProgress) || null;
    const wfProg = (APP.wifiSync && APP.wifiSync.syncProgress) || null;
    const ghProg = (APP.githubSync && APP.githubSync.syncProgress) || null;
    const impSt = APP.importStatus || null;
    const isImporting = Boolean(impSt && impSt.importing);
    const isBusy = stSyncing || plSyncing || gdSyncing || wfSyncing || ghSyncing || isImporting;

    if (syncDot) {
      syncDot.classList.toggle("syncing", isBusy);
      syncDot.classList.toggle("live", !isBusy && (watcherRunning || stRegistered || plLinked || gdReady || wfReady || ghReady));
    }
    if (syncBtn) {
      const span = syncBtn.querySelector("span:last-child");
      if (span) {
        if (isImporting) {
          const pct = Number(impSt.percent || 0);
          span.textContent = nwTr(pct > 0 ? `Importing ${pct}%…` : "Importing…");
        } else if (stSyncing && prog && prog.totalAccounts > 0) {
          span.textContent = nwTr(`Syncing ${prog.completedAccounts}/${prog.totalAccounts}…`);
        } else if (plSyncing) {
          span.textContent = nwTr("Syncing Plaid…");
        } else if (wfSyncing) {
          span.textContent = nwTr("Wi-Fi Syncing…");
        } else if (ghSyncing) {
          span.textContent = nwTr("GitHub Syncing…");
        } else if (gdSyncing) {
          span.textContent = nwTr("Cloud Syncing…");
        } else if (stSyncing) {
          span.textContent = nwTr("Syncing…");
        } else {
          span.textContent = nwTr("Sync Accounts");
        }
      }
      if (isImporting && impSt.message) syncBtn.title = nwTr(impSt.message);
      else if (stSyncing && prog && prog.message) syncBtn.title = nwTr(prog.message);
      else if (plSyncing && plProg && plProg.message) syncBtn.title = nwTr(plProg.message);
      else if (wfSyncing && wfProg && wfProg.message) syncBtn.title = nwTr(wfProg.message);
      else if (ghSyncing && ghProg && ghProg.message) syncBtn.title = nwTr(ghProg.message);
      else if (gdSyncing && gdProg && gdProg.message) syncBtn.title = nwTr(gdProg.message);
      else syncBtn.title = nwTr("Sync Connected Accounts (SnapTrade, Plaid OAuth, Home Wi-Fi, GitHub, Google Drive) or Import CSV & PDFs (Shortcut: I)");
    }
    if (quickSyncBtn) {
      quickSyncBtn.hidden = !(stRegistered || plLinked || gdReady || ghReady || (APP.wifiSync && APP.wifiSync.peerReady));
      quickSyncBtn.classList.toggle("spinning", stSyncing || plSyncing || gdSyncing || wfSyncing || ghSyncing);
      quickSyncBtn.disabled = stSyncing || plSyncing || gdSyncing || wfSyncing || ghSyncing;
    }
    if (modeDot) {
      modeDot.classList.toggle("syncing", isBusy);
      modeDot.classList.toggle("live", !isBusy && (watcherRunning || stRegistered || plLinked || gdReady || wfReady || ghReady));
    }
    if (modeTxt) {
      if (APP.analyticsPending) {
        modeTxt.textContent = nwTr("Computing analytics in background worker…");
      } else if (isImporting) {
        const pctTxt = impSt.percent ? ` (${impSt.percent}%)` : "";
        modeTxt.textContent = nwTr(`Background Import${pctTxt}: ${impSt.message || impSt.filename || "Processing file..."}`);
      } else if (APP.serverMode) {
        if (stSyncing && prog && prog.message) {
          modeTxt.textContent = nwTr(`Background Sync: ${prog.message}`);
        } else if (plSyncing && plProg && plProg.message) {
          modeTxt.textContent = nwTr(`Background Plaid Sync: ${plProg.message}`);
        } else if (wfSyncing && wfProg && wfProg.message) {
          modeTxt.textContent = nwTr(`Home Wi-Fi Sync: ${wfProg.message}`);
        } else if (ghSyncing && ghProg && ghProg.message) {
          modeTxt.textContent = nwTr(`GitHub Sync: ${ghProg.message}`);
        } else if (gdSyncing && gdProg && gdProg.message) {
          modeTxt.textContent = nwTr(`Encrypted Cloud Sync: ${gdProg.message}`);
        } else {
          const parts = [APP.androidMode ? "On-Device Engine" : "Local Server"];
          if (stRegistered && plLinked) parts.push("SnapTrade + Plaid Connected");
          else if (stRegistered) parts.push("SnapTrade Connected");
          else if (plLinked) parts.push("Plaid Connected");
          if (wfReady) parts.push("Wi-Fi Sync ON");
          if (ghReady) parts.push("GitHub Sync ON");
          if (gdReady) parts.push("Cloud Sync ON");
          if (watcherRunning && !APP.androidMode) parts.push(APP.watcher.watchDownloads ? "Watcher + ~/Downloads" : "Watcher ON");
          modeTxt.textContent = nwTr(parts.join(" • "));
        }
      } else {
        modeTxt.textContent = nwTr("Standalone file:// Mode");
      }
    }

    const countsEl = document.getElementById("status-counts");
    if (countsEl) {
      countsEl.textContent = nwTr(`${d.allAccounts.length} accounts • ${(APP.vault.positions || []).length} positions • ${(APP.vault.transactions || []).length} activity rows • ${(APP.vault.statements || []).length} statements`);
    }

    const lastSyncEl = document.getElementById("status-last-sync");
    if (lastSyncEl) {
      if (APP.vault.isDemo) {
        lastSyncEl.textContent = nwTr("Sample portfolio dataset loaded");
      } else if (APP.vault.updatedAt) {
        lastSyncEl.textContent = nwTr(`Updated ${fmtLocalDateTime(APP.vault.updatedAt)}`);
        lastSyncEl.title = nwTr(`Local time (${fmtLocalDateTime(APP.vault.updatedAt, { includeSeconds: true })})`);
      } else {
        lastSyncEl.textContent = nwTr("No accounts synced or imported yet");
      }
    }
  }
