  // --- KPI Ribbon, Overview Widgets & Right Accounts Rail ---
  function renderKpis() {
    const d = APP.derived;
    if (!d) return;
    const k = d.kpis;

    const setTxt = (id, text, cls = null, title = null) => {
      const n = document.getElementById(id);
      if (!n) return;
      n.textContent = nwTr(String(text));
      if (title !== null) n.title = nwTr(String(title));
      if (cls !== null) {
        n.classList.remove("pos", "neg");
        if (cls) n.classList.add(cls);
      }
    };

    const nd = d.nextDayEstimate;
    const ndSessLbl = nd && nd.session === "pre"
      ? "Pre-Market"
      : (nd && nd.session === "weekend"
          ? "24/7 Weekend"
          : (nd && nd.session === "holiday"
              ? "24/7 Holiday"
              : (nd && nd.session === "mixed" ? "Pre/After-Hours" : "After-Hours")));
    const nwTip = (nd && nd.hasData)
      ? `Est. Next Trading Day: ${fmtMoney(nd.estimatedNetWorth)} (${fmtMoney(nd.estimatedProfit, { signed: true })} in ${ndSessLbl})`
      : "";
    setTxt("kpi-networth", fmtMoney(k.totalNetWorth), null, nwTip);
    setTxt("kpi-asof", k.asOf !== "--" ? fmtMonthDay(k.asOf) : "--", null, k.asOf !== "--" ? `As of ${fmtShortDate(k.asOf)}` : "");
    const acctSub = k.activityOnlyCount > 0
      ? `${k.valuedAccountCount} valued • ${k.activityOnlyCount} activity-only`
      : `${k.accountCount} acct${k.accountCount === 1 ? "" : "s"} • ${d.positions.length} holdings`;
    setTxt("kpi-nw-sub", acctSub);

    const faToggleBtn = document.getElementById("kpi-fa-toggle-btn");
    const faToggleLbl = document.getElementById("kpi-fa-toggle-lbl");
    const faCount = (APP.vault && Array.isArray(APP.vault.fixedAssets)) ? APP.vault.fixedAssets.length : 0;
    if (faToggleBtn) {
      faToggleBtn.hidden = faCount === 0;
      const isOn = APP.includeFixedAssets !== false;
      faToggleBtn.classList.toggle("on", isOn);
      faToggleBtn.setAttribute("aria-pressed", String(isOn));
      if (faToggleLbl) faToggleLbl.textContent = nwTr(isOn ? "Fixed ON" : "Fixed OFF");
      faToggleBtn.title = nwTr(isOn
        ? "Fixed Assets are included in Total Net Worth — click to exclude (liquid net worth only)"
        : "Fixed Assets are excluded from Total Net Worth — click to include");
    }

    const dayCls = k.dayGain > 0 ? "pos" : (k.dayGain < 0 ? "neg" : "");
    const hasHoldingsDay = d.positions.length > 0 && (Math.abs(k.holdingsDayGain || 0) >= 0.01 || Math.abs(k.nonHoldingsDayGain || 0) >= 1.0);
    const dayBreakdownTip = hasHoldingsDay
      ? `Holdings Today's Profit: ${fmtMoney(k.holdingsDayGain || 0, { signed: true })} • Realized / Cash / Bank: ${fmtMoney(k.nonHoldingsDayGain || 0, { signed: true })} • Total: ${fmtMoney(k.dayGain, { signed: true })}${k.dayPrevDate ? ` (vs ${fmtShortDate(k.dayPrevDate)})` : ""}`
      : (k.dayPrevDate ? `Change vs ${fmtShortDate(k.dayPrevDate)}` : "");
    const showHldSub = d.positions.length > 0 && Math.abs(k.nonHoldingsDayGain || 0) >= 1.0 && Math.abs(k.holdingsDayGain || 0) >= 0.01;
    const daySubTxt = showHldSub
      ? `${fmtPct(k.dayPct)} • Hld ${fmtMoney(k.holdingsDayGain, { compact: true, signed: true })}`
      : fmtPct(k.dayPct);
    setTxt("kpi-day", fmtMoney(k.dayGain, { signed: true }), dayCls, dayBreakdownTip);
    setTxt("kpi-day-ref", k.dayPrevDate ? `vs ${fmtMonthDay(k.dayPrevDate)}` : "", null, k.dayPrevDate ? `Change vs ${fmtShortDate(k.dayPrevDate)}` : "");
    setTxt("kpi-day-pct", daySubTxt, dayCls, dayBreakdownTip);

    setTxt("kpi-tf-tag", APP.timeframe);
    setTxt("kpi-period", fmtMoney(k.periodDelta, { signed: true }), k.periodDelta >= 0 ? "pos" : "neg");
    const cagrTxt = k.periodCagr !== null ? ` • ${fmtPct(k.periodCagr, { decimals: 1 })} CAGR` : "";
    setTxt("kpi-period-pct", `${fmtPct(k.periodPct)}${cagrTxt}`, k.periodDelta >= 0 ? "pos" : "neg");

    setTxt("kpi-unrealized", fmtMoney(k.unrealized, { signed: true }), k.unrealized >= 0 ? "pos" : "neg");
    setTxt("kpi-unrealized-pct", `${fmtPct(k.unrealizedPct)} on ${fmtMoney(k.costBasis, { compact: true })} cost`);

    setTxt("kpi-realized", fmtMoney(k.realizedPlusIncome, { signed: true }), k.realizedPlusIncome >= 0 ? "pos" : "neg");
    const incSubFull = `Trades ${fmtMoney(k.realizedPnl, { compact: true, signed: true })} • Income ${fmtMoney(k.totalIncome, { compact: true })}`;
    setTxt("kpi-income-sub", `Trd ${fmtMoney(k.realizedPnl, { compact: true, signed: true })} • Inc ${fmtMoney(k.totalIncome, { compact: true })}`, null, incSubFull);

    setTxt("kpi-cash", fmtMoney(k.totalCash));
    setTxt("kpi-cash-pct", `${k.cashPct.toFixed(1)}% of net worth`, null, `${k.cashPct.toFixed(1)}% cash & core reserve`);
  }

  let ndRefreshBound = false;
  let ndAutoSyncBound = false;

  function fmtExtSyncFreqShort(mins) {
    const m = Number(mins || 0);
    if (!m || m <= 0) return "Off";
    if (m >= 60 && m % 60 === 0) return `${m / 60}h`;
    return `${m}m`;
  }

  function renderNextDayEstimate() {
    const card = document.getElementById("next-day-card");
    if (!card || !APP.derived) return;
    const nd = APP.derived.nextDayEstimate;
    if (!nd || !nd.hasData) {
      card.hidden = true;
      return;
    }
    card.hidden = false;
    const sess = nd.session || "post";
    const isHl247 = sess === "weekend" || sess === "holiday";
    card.classList.toggle("session-pre", sess === "pre");
    card.classList.toggle("session-weekend", isHl247);

    const badge = document.getElementById("nd-session-badge");
    if (badge) {
      badge.className = `nd-session-badge ${sess}`;
      const badgeTxt = sess === "pre"
        ? "PRE-MARKET"
        : (sess === "weekend"
            ? "24/7 WEEKEND"
            : (sess === "holiday"
                ? "24/7 HOLIDAY"
                : (sess === "mixed" ? "PRE + AH" : "AFTER-HOURS")));
      badge.textContent = nwTr(badgeTxt);
    }

    const tgtEl = document.getElementById("nd-target-date");
    if (tgtEl) {
      tgtEl.textContent = nd.nextTradeDate ? nwTr(`Est. ${fmtMonthDay(nd.nextTradeDate)}`) : "";
      tgtEl.title = nd.nextTradeDate ? nwTr(`Estimated for next trading day (${fmtShortDate(nd.nextTradeDate)})`) : "";
    }

    const scopePill = document.getElementById("nd-scope-pill");
    if (scopePill) {
      const isScoped = APP.scope && APP.scope.kind !== "all";
      scopePill.hidden = !isScoped;
      if (isScoped) scopePill.textContent = nwTr(`Scoped: ${fmtScopeLabel(APP.scope)}`);
    }

    const asofEl = document.getElementById("nd-asof-meta");
    const eq = APP.extQuotes || {};
    const eqMins = (typeof eq.autoSyncMinutes === "number")
      ? eq.autoSyncMinutes
      : (typeof APP.extQuoteAutoSyncMinutes === "number" ? APP.extQuoteAutoSyncMinutes : 5);
    if (asofEl) {
      const srcPrefix = nd.hasHyperliquid
        ? (nd.hasCnbc ? "Hyperliquid 24/7 + CNBC" : "Hyperliquid 24/7")
        : "CNBC";
      asofEl.textContent = nd.latestExtTime ? nwTr(`${srcPrefix} • ${fmtLocalDateTime(nd.latestExtTime)}`) : "";
      if (APP.serverMode) {
        if (eqMins > 0) {
          const nextTxt = eq.nextSyncAt ? ` • Next: ${fmtLocalDateTime(eq.nextSyncAt)}` : "";
          asofEl.title = nwTr(`Extended-hours auto-sync every ${fmtExtSyncFreqShort(eqMins)}${nextTxt}`);
        } else {
          asofEl.title = nwTr("Extended-hours auto-sync is off (manual refresh only)");
        }
      }
    }

    const autoWrap = document.getElementById("nd-autosync-wrap");
    const autoSel = document.getElementById("nd-autosync-sel");
    const autoDot = document.getElementById("nd-autosync-dot");
    if (autoWrap && autoSel) {
      autoWrap.hidden = !APP.serverMode;
      const strVal = String(eqMins);
      if (Array.from(autoSel.options).some((o) => o.value === strVal)) {
        autoSel.value = strVal;
      }
      const syncActiveNow = eq.autoSyncActiveNow !== undefined
        ? Boolean(eq.autoSyncActiveNow)
        : Boolean(eq.inExtendedWindow !== false);
      if (autoDot) {
        autoDot.classList.toggle("on", eqMins > 0 && syncActiveNow);
        autoDot.classList.toggle("paused", eqMins > 0 && !syncActiveNow);
      }
      autoWrap.title = eqMins > 0
        ? nwTr(eq.nextSyncAt
            ? `Extended-hours auto-sync every ${fmtExtSyncFreqShort(eqMins)} • Next: ${fmtLocalDateTime(eq.nextSyncAt)}`
            : `Extended-hours auto-sync every ${fmtExtSyncFreqShort(eqMins)}`)
        : nwTr("Extended-hours auto-sync is off (manual refresh only)");
      if (!ndAutoSyncBound) {
        ndAutoSyncBound = true;
        autoSel.addEventListener("change", async () => {
          const mins = Number(autoSel.value || 0);
          try {
            await saveExtQuoteConfig(mins);
            showToast(
              mins > 0
                ? `Extended-hours quote auto-sync set to every ${fmtExtSyncFreqShort(mins)}`
                : "Extended-hours quote auto-sync set to manual only",
              "ok",
              3400
            );
          } catch (err) {
            showToast(err.message, "err", 4500);
          }
        });
      }
    }

    const refBtn = document.getElementById("nd-refresh-btn");
    if (refBtn) {
      refBtn.hidden = !APP.serverMode;
      if (!ndRefreshBound) {
        ndRefreshBound = true;
        refBtn.addEventListener("click", async () => {
          refBtn.disabled = true;
          refBtn.textContent = nwTr("Refreshing…");
          try {
            const res = await refreshMarketQuotes();
            showToast(nwTr(res.updated ? `Updated regular & extended quotes for ${res.updated} holding(s)` : "Quotes already up to date"), "ok");
          } catch (err) {
            showToast(err.message, "err", 4500);
          } finally {
            refBtn.disabled = false;
            refBtn.textContent = nwTr("Refresh Quotes");
          }
        });
      }
    }

    const estNwEl = document.getElementById("nd-est-nw");
    const estNwSub = document.getElementById("nd-est-nw-sub");
    if (estNwEl) estNwEl.textContent = fmtMoney(nd.estimatedNetWorth);
    if (estNwSub) estNwSub.textContent = nwTr(`vs ${fmtMoney(nd.currentNetWorth)} regular close`);

    const profCls = nd.estimatedProfit > 0 ? "pos" : (nd.estimatedProfit < 0 ? "neg" : "");
    const profEl = document.getElementById("nd-est-profit");
    const profSub = document.getElementById("nd-est-profit-sub");
    if (profEl) {
      profEl.textContent = fmtMoney(nd.estimatedProfit, { signed: true });
      profEl.classList.remove("pos", "neg");
      if (profCls) profEl.classList.add(profCls);
    }
    if (profSub) {
      profSub.textContent = nwTr(`${fmtPct(nd.estimatedNetWorthPct)} of NW • ${fmtPct(nd.estimatedHoldingsPct)} on quoted`);
      profSub.classList.remove("pos", "neg");
      if (profCls) profSub.classList.add(profCls);
    }

    const covVal = document.getElementById("nd-coverage-val");
    const covSub = document.getElementById("nd-coverage-sub");
    if (covVal) covVal.textContent = nwTr(`${nd.quotedTickers} / ${Math.max(nd.quotedTickers, nd.quotableTickers)} tickers`);
    if (covSub) {
      const sessDesc = nd.hasHyperliquid
        ? (nd.hasCnbc ? "Hyperliquid 24/7 + after-hours" : "Hyperliquid 24/7 live quotes")
        : (sess === "pre" ? "Pre-market quotes applied" : (sess === "mixed" ? "Pre-market + after-hours quotes" : "After-hours quotes applied"));
      covSub.textContent = nwTr(`${fmtMoney(nd.quotedBaseValue, { compact: true })} quoted • ${sessDesc}`);
    }

    const moversHost = document.getElementById("nd-movers-row");
    if (moversHost) {
      clearEl(moversHost);
      const movers = (nd.topMovers || []).slice(0, 8);
      for (const m of movers) {
        const mCls = m.extGain > 0 ? "pos" : (m.extGain < 0 ? "neg" : "muted");
        const isMover247 = m.extSession === "weekend" || m.extSession === "holiday";
        const tag = m.extSession === "pre" ? "PM" : (isMover247 ? "24/7" : "AH");
        const srcNote = m.extSource === "hyperliquid"
          ? (m.extProxy ? ` • Hyperliquid ${m.extProxy}` : " • Hyperliquid 24/7")
          : "";
        const pill = el("button", {
          type: "button",
          class: isMover247 ? "nd-mover-pill hl-247" : "nd-mover-pill",
          dataset: { symbol: m.symbol },
          title: nwTr(`${m.symbol}: ${fmtPrice(m.extBasePrice)} → ${fmtPrice(m.extPrice)} (${fmtPct(m.extChangePct)}) • Est. ${fmtMoney(m.extGain, { signed: true })}${srcNote}`),
          onClick: () => {
            APP.holdingsSearch = String(m.symbol || "").toLowerCase();
            APP.holdingsLimit = 150;
            const searchIn = document.getElementById("holdings-search");
            if (searchIn) searchIn.value = m.symbol;
            delete APP.viewRenderKeys.holdings;
            setView("holdings");
          },
        }, [
          el("span", { class: "nd-mover-sym", text: m.symbol }),
          el("span", { class: `nd-mover-pnl ${mCls}`, text: `${fmtMoney(m.extGain, { compact: true, signed: true })} (${fmtPct(m.extChangePct, { decimals: 1 })})` }),
          el("span", { class: "nd-mover-px", text: `${tag} ${fmtPrice(m.extPrice)}` }),
        ]);
        moversHost.appendChild(pill);
      }
    }
  }

  function renderAllocationLegend() {
    const host = document.getElementById("alloc-legend");
    if (!host || !APP.derived) return;
    clearEl(host);
    const items = (APP.derived.allocation && APP.derived.allocation[APP.allocDim]) || [];
    if (!items.length) {
      host.appendChild(el("div", { class: "muted", text: "Sync connected accounts or import Positions CSV to inspect allocation." }));
      return;
    }
    for (const it of items) {
      const row = el("div", {
        class: "alloc-row",
        dataset: { key: it.key },
        onMouseenter: () => {
          APP.hoveredAllocKey = it.key;
          row.classList.add("hovered");
          donutChart.setExternalHover(it.key);
        },
        onMouseleave: () => {
          APP.hoveredAllocKey = null;
          row.classList.remove("hovered");
          donutChart.setExternalHover(null);
        },
        onClick: () => {
          if (APP.allocDim === "account") {
            const acct = APP.derived.accountById[it.key];
            if (acct) setScope("account", acct.id, acct.name);
          } else if (APP.allocDim === "institution") {
            setScope("institution", it.key, it.label);
          } else if (APP.allocDim === "taxBucket") {
            setScope("bucket", it.key, it.label);
          } else {
            APP.holdingsClass = it.key;
            delete APP.viewRenderKeys.holdings;
            const sel = document.getElementById("holdings-class-sel");
            if (sel) sel.value = it.key;
            setView("holdings");
          }
        },
      }, [
        el("span", { class: "alloc-dot", style: { background: it.color } }),
        el("span", { class: "alloc-name", text: APP.allocDim === "account" ? fmtAccountName(it.key, it.label) : it.label }),
        el("span", { class: "alloc-val", text: fmtMoney(it.value, { compact: true }) }),
        el("span", { class: "alloc-pct", text: `${it.pct.toFixed(1)}%` }),
      ]);
      host.appendChild(row);
    }
  }

  function renderTopHoldings() {
    const host = document.getElementById("top-holdings-list");
    const badge = document.getElementById("conc-badge");
    if (!host || !APP.derived) return;
    clearEl(host);
    if (badge) badge.textContent = nwTr(`Top 5: ${APP.derived.top5Pct.toFixed(1)}%`);

    const top = (APP.derived.aggregatedPositions || []).slice(0, 8);
    if (!top.length) {
      host.appendChild(el("div", { class: "muted", text: "No holdings loaded yet." }));
      return;
    }
    const maxWt = Math.max(1, top[0].weight || 1);
    for (const h of top) {
      const row = el("div", { class: "mover-row" }, [
        el("div", { class: "mover-sym", text: h.symbol }),
        el("div", { class: "mover-bar-wrap" }, [
          el("div", { class: "mover-desc", text: `${h.weight.toFixed(1)}% • ${h.description}`, title: `${h.symbol} — ${h.description} (${h.weight.toFixed(1)}%)` }),
          el("div", { class: "mover-bar-track" }, [
            el("div", { class: "mover-bar-fill", style: { width: `${Math.min(100, (h.weight / maxWt) * 100)}%`, background: assetClassColor(h.assetClass) } }),
          ]),
        ]),
        el("div", { class: "mover-val", text: fmtMoney(h.currentValue, { compact: true }) }),
        el("div", { class: `mover-pct ${h.totalGainPct >= 0 ? "pos" : "neg"}`, text: fmtPct(h.totalGainPct, { decimals: 1 }) }),
      ]);
      host.appendChild(row);
    }
  }

  function renderUsNetWorthRank() {
    if (!APP.derived) return;
    const nw = APP.derived.kpis ? APP.derived.kpis.totalNetWorth : 0;
    const cohortKey = APP.rankAgeGroup || "all";
    const basis = APP.rankBasis || "dfa";
    const r = computeUsNetWorthRank(nw, cohortKey, basis);
    const c = r.cohort;

    const setTxt = (id, text, title = null) => {
      const n = document.getElementById(id);
      if (!n) return;
      n.textContent = nwTr(String(text));
      if (title !== null) n.title = nwTr(String(title));
    };

    const scopePill = document.getElementById("us-rank-scope-pill");
    if (scopePill) {
      const isScoped = APP.scope && APP.scope.kind !== "all";
      scopePill.hidden = !isScoped;
      if (isScoped) scopePill.textContent = nwTr(`Scoped: ${fmtScopeLabel(APP.scope)}`);
    }

    const sel = document.getElementById("us-rank-age-sel");
    if (sel && sel.value !== c.key) sel.value = c.key;

    const dfaBtn = document.getElementById("us-rank-btn-dfa");
    const scfBtn = document.getElementById("us-rank-btn-scf");
    if (dfaBtn) {
      dfaBtn.textContent = r.dfaQuarter ? `${fmtFedQuarterShort(r.dfaQuarter)} DFA` : "Latest DFA";
      dfaBtn.classList.toggle("active", r.basis === "dfa");
    }
    if (scfBtn) {
      scfBtn.textContent = `${r.scfYear} SCF`;
      scfBtn.classList.toggle("active", r.basis === "scf");
    }
    const refBtn = document.getElementById("us-rank-refresh-btn");
    if (refBtn) {
      refBtn.hidden = !APP.serverMode;
    }

    const checkedNote = r.lastCheckedAt
      ? `Last checked federalreserve.gov: ${fmtLocalDateTime(r.lastCheckedAt)} (auto-checks weekly)`
      : (APP.serverMode
          ? "Auto-checks federalreserve.gov weekly for new quarterly DFA & triennial SCF data"
          : "Offline embedded baseline — run serve_networth.py for automatic Federal Reserve updates");
    setTxt(
      "us-rank-source-meta",
      c.key === "all"
        ? `${r.sourceTag} • ${c.householdsLabel} US Households`
        : `${r.sourceTag} • ${c.label} (~${c.householdsLabel})`,
      checkedNote
    );

    const headEl = document.getElementById("us-rank-headline");
    if (headEl) {
      headEl.textContent = nwTr(r.headline);
      headEl.classList.toggle("pos", r.percentile >= 90);
    }
    setTxt("us-rank-pct-pill", `${r.pctOrdinal} Percentile`);

    const rankContext = c.key === "all" ? "US households" : `${c.label} households`;
    const rankFull = `Est. rank #${r.approxRank.toLocaleString("en-US")} of ${c.households.toLocaleString("en-US")} ${rankContext}`;
    setTxt(
      "us-rank-household-line",
      `Est. ${r.rankLabel} of ${c.householdsLabel} ${rankContext}`,
      rankFull
    );

    const fmtMult = (m) => {
      if (isPrivacyOn()) return "••×";
      if (!Number.isFinite(m)) return "--";
      if (m < 0) return `${m.toFixed(1)}×`;
      if (m >= 100) return `${Math.round(m).toLocaleString("en-US")}×`;
      if (m >= 10) return `${m.toFixed(1)}×`;
      return `${m.toFixed(2)}×`;
    };

    setTxt("us-rank-med-lbl", c.key === "all" ? "vs US Median" : `vs ${c.shortLabel} Med.`);
    setTxt("us-rank-med-val", fmtMult(r.medianMultiple));
    setTxt("us-rank-med-sub", `${fmtPublicUsdCompact(c.median)} median`);

    setTxt("us-rank-mean-lbl", c.key === "all" ? "vs US Mean" : `vs ${c.shortLabel} Mean`);
    setTxt("us-rank-mean-val", fmtMult(r.meanMultiple));
    setTxt("us-rank-mean-sub", `${fmtPublicUsdCompact(c.mean)} mean`);

    const ms = r.milestone;
    const fillEl = document.getElementById("us-rank-ms-fill");
    const trackEl = document.getElementById("us-rank-ms-track");
    if (ms.achievedTop) {
      setTxt("us-rank-ms-title", `${ms.nextLabel} Achieved`);
      setTxt("us-rank-ms-target", `${fmtPublicUsdCompact(ms.targetThreshold)}+`);
      setTxt("us-rank-ms-prog", "100% — Highest US wealth bracket");
      setTxt("us-rank-ms-gap", "Top 0.1%");
      if (fillEl) fillEl.style.width = "100%";
      if (trackEl) trackEl.setAttribute("aria-valuenow", "100");
    } else {
      setTxt("us-rank-ms-title", `Next Tier: ${ms.nextLabel}`);
      setTxt("us-rank-ms-target", fmtPublicUsdCompact(ms.targetThreshold));
      setTxt("us-rank-ms-prog", `${ms.progressPct.toFixed(0)}% from ${ms.prevLabel}`);
      setTxt("us-rank-ms-gap", `${fmtMoney(ms.remaining, { compact: true })} to go`);
      if (fillEl) fillEl.style.width = `${Math.max(2, Math.min(100, ms.progressPct)).toFixed(1)}%`;
      if (trackEl) trackEl.setAttribute("aria-valuenow", String(Math.round(ms.progressPct)));
    }
  }

  let lastRailRenderSig = "";
  let railSparkJobSeq = 0;

  function renderAccountsRail() {
    const listEl = document.getElementById("rail-accounts-list");
    const countEl = document.getElementById("rail-acct-count");
    const subEl = document.getElementById("rail-total-sub");
    const impEl = document.getElementById("rail-imports-list");
    if (!listEl || !APP.derived) return;

    const accts = APP.derived.allAccounts || [];
    const totalAll = accts.reduce((s, a) => s + (a.currentValue || 0), 0);
    const totalAbs = accts.reduce((s, a) => s + Math.abs(a.currentValue || 0), 0);
    if (countEl) countEl.textContent = String(accts.length);
    if (subEl) subEl.textContent = nwTr(APP.scope.kind === "all"
      ? `Total ${fmtMoney(totalAll, { compact: true })} • click to isolate`
      : `Filtered: ${fmtScopeLabel(APP.scope)} (click again to clear)`);

    // Build signature of rail content (excluding active selection) so clicking an account
    // toggles `.active` in-place without destroying DOM nodes or resetting scroll position!
    const grpMode = APP.railGroupBy || "tax";
    const railSig = `${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.hideActivityOnlyRail ? 1 : 0}|${grpMode}|${APP.lang || "en"}|` + accts.map((a) => `${a.id}:${a.name}:${a.institution}:${a.taxBucket}:${a.activityOnly ? 1 : 0}:${a.clearedAt || ""}:${a.txCount || 0}:${a.currentValue}:${a.dayGain}:${(APP.derived.perAcctSpark[a.id] || []).length}`).join(";");
    const existingCards = listEl.querySelectorAll(".rail-acct-card");
    const visibleCount = APP.hideActivityOnlyRail ? accts.filter((a) => !a.activityOnly).length : accts.length;

    const isRailGroupActive = (kind, val) => (
      (APP.scope.kind === kind && APP.scope.value === val)
      || (kind === "bucket" && APP.scope.kind === "trading_bucket"
        && (val === APP.scope.value || (APP.scope.value === "taxable" && val === "cash")))
    );

    if (railSig === lastRailRenderSig && existingCards.length === visibleCount && accts.length > 0) {
      existingCards.forEach((btn) => {
        const aid = btn.dataset.acctId;
        btn.classList.toggle("active", APP.scope.kind === "account" && APP.scope.value === aid);
      });
      listEl.querySelectorAll(".rail-group-hdr[data-scope-kind]").forEach((hdr) => {
        hdr.classList.toggle("active", isRailGroupActive(hdr.dataset.scopeKind, hdr.dataset.scopeVal));
      });
    } else {
      const prevScrollTop = listEl.scrollTop;
      lastRailRenderSig = railSig;
      const frag = document.createDocumentFragment();
      const sparkQueue = [];

      const buildCard = (a) => {
        const isAct = APP.scope.kind === "account" && APP.scope.value === a.id;
        const isCleared = Boolean(a.clearedAt);
        const isFixedAsset = String(a.id || "").startsWith("FA_");
        const share = totalAbs > 0 ? (Math.abs(a.currentValue || 0) / totalAbs) * 100 : 0;
        const spark = el("canvas", { class: "rail-spark", width: 64, height: 18 });
        const instShort = institutionShort(a.institution);
        const balText = isCleared
          ? "Cleared"
          : (a.activityOnly
              ? `${(a.txCount || 0).toLocaleString("en-US")} txs`
              : fmtMoney(a.currentValue || 0, { compact: true }));
        const dispName = fmtAccountName(a);
        const dispNum = fmtAccountNumber(a.maskedNumber);
        const numSuffix = dispNum ? ` • ${dispNum}` : "";
        const midLeft = a.activityOnly
          ? `${a.type}${numSuffix}`
          : (grpMode === "institution"
              ? `${a.type}${numSuffix}`
              : `${instShort}${numSuffix}`);
        const midRight = isCleared
          ? "Sync to reload"
          : (a.activityOnly
              ? instShort
              : (a.dayGain ? fmtMoney(a.dayGain, { compact: true, signed: true }) : `${share.toFixed(1)}%`));
        const midRightCls = isCleared
          ? "muted"
          : (a.activityOnly
              ? "muted"
              : (a.dayGain ? `mono ${a.dayGain >= 0 ? "pos" : "neg"}` : "mono muted"));

        const toggleSelect = () => {
          if (APP.scope.kind === "account" && APP.scope.value === a.id) {
            setScope("all", "all", "All Accounts");
          } else {
            setScope("account", a.id, a.name);
          }
        };

        const clearBtn = !isFixedAsset ? el("button", {
          type: "button",
          class: "rail-acct-clear-btn",
          title: `Clear all stored data for ${dispName} (other accounts stay unchanged; next sync reloads fresh data)`,
          "aria-label": `Clear data for ${dispName}`,
          text: "✕",
          onClick: (e) => {
            e.stopPropagation();
            if (typeof confirmAndClearAccount === "function") {
              confirmAndClearAccount(a);
            }
          },
        }) : null;

        const card = el("div", {
          role: "button",
          tabindex: "0",
          class: `rail-acct-card${a.activityOnly ? " activity-only" : ""}${isCleared ? " cleared" : ""}${isAct ? " active" : ""}`,
          dataset: { acctId: a.id },
          onClick: toggleSelect,
          onKeydown: (e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggleSelect();
            }
          },
        }, [
          el("div", { class: "rail-acct-top" }, [
            el("span", { class: "rail-acct-name", text: dispName, title: `${dispName} (${a.institution || "Account"})` }),
            el("div", { class: "rail-acct-top-right" }, [
              el("span", { class: `rail-acct-bal${isCleared ? " rail-cleared-pill" : (a.activityOnly ? " rail-tx-pill" : "")}`, text: balText }),
              clearBtn,
            ]),
          ]),
          el("div", { class: "rail-acct-mid" }, [
            el("span", { text: midLeft }),
            el("span", { class: midRightCls, text: midRight }),
          ]),
          (!a.activityOnly && !isCleared) ? el("div", { class: "rail-spark-row" }, [
            el("div", { class: "rail-share-bar" }, [
              el("div", { class: "rail-share-fill", style: { width: `${Math.max(0, Math.min(100, share))}%`, background: grpMode === "institution" ? institutionColor(a.institution) : a.color } }),
            ]),
            spark,
          ]) : null,
        ]);
        if (!a.activityOnly && !isCleared) {
          const pts = (APP.derived.perAcctSpark && APP.derived.perAcctSpark[a.id]) || [];
          sparkQueue.push([spark, pts, grpMode === "institution" ? institutionColor(a.institution) : a.color]);
        }
        return card;
      };

      if (!accts.length) {
        frag.appendChild(el("div", { class: "muted", style: { padding: "12px 6px" }, text: "No accounts yet. Click Sync Accounts to connect via SnapTrade or import CSV/PDF statements." }));
      } else {
        const valuedAccts = accts.filter((a) => !a.activityOnly);
        const activityOnlyAccts = accts.filter((a) => a.activityOnly).sort((a, b) => (b.txCount || 0) - (a.txCount || 0));

        if (grpMode === "institution") {
          // Group valued accounts by Institution (Fidelity, Charles Schwab, Citi, Bank of America, etc.)
          const groups = new Map();
          for (const a of valuedAccts) {
            const inst = a.institution || "Other";
            if (!groups.has(inst)) groups.set(inst, []);
            groups.get(inst).push(a);
          }
          const orderedInsts = Array.from(groups.entries())
            .sort((a, b) => {
              const sa = a[1].reduce((s, x) => s + Math.abs(x.currentValue || 0), 0);
              const sb = b[1].reduce((s, x) => s + Math.abs(x.currentValue || 0), 0);
              return sb - sa;
            });
          for (const [inst, items] of orderedInsts) {
            const grpSum = items.reduce((s, a) => s + (a.currentValue || 0), 0);
            const isAct = APP.scope.kind === "institution" && APP.scope.value === inst;
            frag.appendChild(el("div", {
              class: `rail-group-hdr clickable${isAct ? " active" : ""}`,
              dataset: { scopeKind: "institution", scopeVal: inst },
              title: `Click to filter dashboard to ${inst}`,
              onClick: () => {
                if (APP.scope.kind === "institution" && APP.scope.value === inst) setScope("all", "all", "All Accounts");
                else setScope("institution", inst, inst);
              },
            }, [
              el("span", { style: { display: "inline-flex", alignItems: "center" } }, [
                el("span", { class: "rail-inst-dot", style: { background: institutionColor(inst) } }),
                el("span", { text: `${inst} (${items.length})` }),
              ]),
              el("span", { class: "mono", text: fmtMoney(grpSum, { compact: true }) }),
            ]));
            for (const a of items) frag.appendChild(buildCard(a));
          }
        } else {
          // Group valued accounts by Tax Bucket
          const groups = new Map();
          for (const a of valuedAccts) {
            const bk = a.taxBucket || "other";
            if (!groups.has(bk)) groups.set(bk, []);
            groups.get(bk).push(a);
          }
          const order = ["taxable", "tax_deferred", "tax_free", "hsa", "cash", "real_estate", "fixed_asset", "liability", "other"];
          for (const bk of order) {
            const items = groups.get(bk);
            if (!items || !items.length) continue;
            const grpSum = items.reduce((s, a) => s + (a.currentValue || 0), 0);
            const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
            const isAct = isRailGroupActive("bucket", bk);
            frag.appendChild(el("div", {
              class: `rail-group-hdr clickable${isAct ? " active" : ""}`,
              dataset: { scopeKind: "bucket", scopeVal: bk },
              title: `Click to filter dashboard to ${meta.label}`,
              onClick: () => {
                if (APP.scope.kind === "bucket" && APP.scope.value === bk) setScope("all", "all", "All Accounts");
                else setScope("bucket", bk, meta.short);
              },
            }, [
              el("span", { text: meta.short }),
              el("span", { class: "mono", text: fmtMoney(grpSum, { compact: true }) }),
            ]));
            for (const a of items) frag.appendChild(buildCard(a));
          }
        }

        // Activity-only / historical accounts cleanly grouped at bottom
        if (activityOnlyAccts.length) {
          frag.appendChild(el("div", { class: "rail-group-hdr" }, [
            el("span", { text: `Activity Only (${activityOnlyAccts.length})` }),
            el("button", {
              type: "button",
              class: "link-btn",
              style: { fontSize: "10px" },
              text: APP.hideActivityOnlyRail ? "Show" : "Hide",
              onClick: () => {
                APP.hideActivityOnlyRail = !APP.hideActivityOnlyRail;
                renderAccountsRail();
              },
            }),
          ]));
          if (!APP.hideActivityOnlyRail) {
            for (const a of activityOnlyAccts) frag.appendChild(buildCard(a));
          }
        }
      }

      clearEl(listEl);
      listEl.appendChild(frag);
      listEl.scrollTop = prevScrollTop;

      // Defer mini-sparkline canvas paints to next frame so DOM layout completes immediately
      const mySeq = ++railSparkJobSeq;
      if (sparkQueue.length) {
        requestAnimationFrame(() => {
          if (mySeq !== railSparkJobSeq) return;
          for (let i = 0; i < sparkQueue.length; i++) {
            const [cv, pts, col] = sparkQueue[i];
            drawMiniSparkline(cv, pts, col);
          }
        });
      }
    }

    // Recent Imports footer
    if (impEl) {
      const prevImpScroll = impEl.scrollTop;
      clearEl(impEl);
      const imps = (APP.vault.imports || []).slice(0, 5);
      if (!imps.length) {
        impEl.appendChild(el("div", { class: "muted", text: "No imports recorded yet." }));
      } else {
        for (const imp of imps) {
          const when = imp.importedAt ? ` • ${fmtLocalDateTime(imp.importedAt)}` : "";
          impEl.appendChild(el("div", { class: "rail-imp-item", title: `${imp.filename} (${imp.kind})${when}` }, [
            el("span", { class: "rail-imp-name", text: imp.filename }),
            el("span", { class: "rail-imp-tag", text: `+${imp.rowsAdded}` }),
          ]));
        }
      }
      impEl.scrollTop = prevImpScroll;
    }
  }
