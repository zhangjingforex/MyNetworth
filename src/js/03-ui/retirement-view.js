  // --- Retirement Planning, Calculator & Net Worth Projection View Controller ---
  let retScheduleFilter = "all"; // all | accumulating | retired
  let retControlsBound = false;

  const RET_INPUT_FIELDS = [
    { key: "currentAge",            numId: "ret-in-cur-age",    rngId: "ret-rng-cur-age" },
    { key: "retirementAge",         numId: "ret-in-ret-age",    rngId: "ret-rng-ret-age" },
    { key: "lifeExpectancy",        numId: "ret-in-life-age",   rngId: "ret-rng-life-age" },
    { key: "annualContribution",    numId: "ret-in-contrib",    rngId: "ret-rng-contrib" },
    { key: "employerMatch",         numId: "ret-in-match",      rngId: "ret-rng-match" },
    { key: "annualRetirementSpend", numId: "ret-in-spend",      rngId: "ret-rng-spend" },
    { key: "socialSecurityAnnual",  numId: "ret-in-ss",         rngId: "ret-rng-ss" },
    { key: "socialSecurityAge",     numId: "ret-in-ss-age",     rngId: "ret-rng-ss-age" },
    { key: "otherIncomeAnnual",     numId: "ret-in-other-inc",  rngId: null },
    { key: "preRetireReturn",       numId: "ret-in-pre-ret",    rngId: "ret-rng-pre-ret" },
    { key: "postRetireReturn",      numId: "ret-in-post-ret",   rngId: "ret-rng-post-ret" },
    { key: "inflationRate",         numId: "ret-in-infl",       rngId: "ret-rng-infl" },
    { key: "volatility",            numId: "ret-in-vol",        rngId: "ret-rng-vol" },
    { key: "safeWithdrawalRate",    numId: "ret-in-swr",        rngId: "ret-rng-swr" },
    { key: "effectiveTaxRate",      numId: "ret-in-tax",        rngId: "ret-rng-tax" },
    { key: "customStartNetWorth",   numId: "ret-in-custom-nw",  rngId: null },
  ];

  function syncRetirementInputsFromPlan() {
    const plan = sanitizeRetirementPlan(APP.retirementPlan);
    APP.retirementPlan = plan;
    for (const f of RET_INPUT_FIELDS) {
      const val = plan[f.key];
      const numEl = document.getElementById(f.numId);
      if (numEl && document.activeElement !== numEl) numEl.value = String(val);
      if (f.rngId) {
        const rngEl = document.getElementById(f.rngId);
        if (rngEl && document.activeElement !== rngEl) {
          const baseMax = Number(rngEl.dataset.baseMax || 0);
          if (baseMax > 0) {
            rngEl.max = String(val > baseMax ? Math.ceil(val / 5) * 5 : baseMax);
          }
          rngEl.value = String(val);
        }
      }
    }
    const chk = document.getElementById("ret-chk-custom-start");
    if (chk) chk.checked = Boolean(plan.useCustomStart);
    const custWrap = document.getElementById("ret-custom-nw-wrap");
    if (custWrap) custWrap.hidden = !plan.useCustomStart;

    document.querySelectorAll("#ret-chart-mode .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.mode === plan.chartMode);
    });
    document.querySelectorAll("#ret-dollars-mode .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.dollars === plan.displayDollars);
    });
  }

  function applyRetirementPlanPatch(patch, { syncDom = true, save = true, markCustomized = true } = {}) {
    if (markCustomized) APP.retirementPlanCustomized = true;
    APP.retirementPlan = sanitizeRetirementPlan(Object.assign({}, APP.retirementPlan, patch));
    APP.retProjVersion = (APP.retProjVersion || 0) + 1;
    if (syncDom) syncRetirementInputsFromPlan();
    if (save) scheduleSettingsSave();
    renderRetirementView(true);
    retirementChart.draw(true);
  }

  function initRetirementView() {
    if (retControlsBound) return;
    retControlsBound = true;

    // Bind paired numeric inputs + range sliders for smooth real-time recompute
    for (const f of RET_INPUT_FIELDS) {
      const numEl = document.getElementById(f.numId);
      const rngEl = f.rngId ? document.getElementById(f.rngId) : null;
      if (numEl) {
        numEl.addEventListener("input", () => {
          const v = Number(numEl.value);
          if (!Number.isFinite(v)) return;
          if (rngEl) {
            const baseMax = Number(rngEl.dataset.baseMax || 0);
            if (baseMax > 0) {
              rngEl.max = String(v > baseMax ? Math.ceil(v / 5) * 5 : baseMax);
            }
            rngEl.value = String(v);
          }
          applyRetirementPlanPatch({ [f.key]: v }, { syncDom: false, save: true });
        });
        numEl.addEventListener("change", () => syncRetirementInputsFromPlan());
      }
      if (rngEl) {
        rngEl.addEventListener("input", () => {
          const v = Number(rngEl.value);
          if (!Number.isFinite(v)) return;
          if (numEl) numEl.value = String(v);
          applyRetirementPlanPatch({ [f.key]: v }, { syncDom: false, save: true });
        });
        rngEl.addEventListener("change", () => syncRetirementInputsFromPlan());
      }
    }

    const chkCustom = document.getElementById("ret-chk-custom-start");
    if (chkCustom) {
      chkCustom.addEventListener("change", () => {
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const patch = { useCustomStart: chkCustom.checked };
        if (chkCustom.checked && (!APP.retirementPlan.customStartNetWorth || APP.retirementPlan.customStartNetWorth === DEFAULT_RETIREMENT_PLAN.customStartNetWorth) && live.total > 0) {
          patch.customStartNetWorth = Math.round(live.total);
        }
        applyRetirementPlanPatch(patch);
      });
    }

    // Quick Scenario Presets
    document.querySelectorAll("#ret-presets-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = btn.dataset.preset;
        document.querySelectorAll("#ret-presets-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        const cur = sanitizeRetirementPlan(APP.retirementPlan);
        if (preset === "conservative") {
          applyRetirementPlanPatch({ preRetireReturn: 5.5, postRetireReturn: 4.2, inflationRate: 3.0, volatility: 12.0, safeWithdrawalRate: 3.5 });
        } else if (preset === "optimistic") {
          applyRetirementPlanPatch({ preRetireReturn: 8.5, postRetireReturn: 6.5, inflationRate: 2.2, volatility: 15.0, safeWithdrawalRate: 4.25 });
        } else if (preset === "early") {
          const earlyAge = Math.max(cur.currentAge + 2, Math.min(55, cur.retirementAge - 5));
          applyRetirementPlanPatch({ retirementAge: earlyAge, safeWithdrawalRate: 3.75 });
        } else {
          const live = extractPortfolioBucketsForRetirement(APP.derived);
          const est = estimateRetirementDefaultsFromHistory(live, DEFAULT_RETIREMENT_PLAN);
          const ef = est.estimatedFields || {};
          applyRetirementPlanPatch({
            preRetireReturn: ef.preRetireReturn !== undefined ? ef.preRetireReturn : 7.0,
            postRetireReturn: ef.postRetireReturn !== undefined ? ef.postRetireReturn : 5.5,
            inflationRate: 2.5,
            volatility: ef.volatility !== undefined ? ef.volatility : 14.0,
            safeWithdrawalRate: 4.0,
          });
        }
      });
    });

    // Reset to past-year-estimated defaults (or static fallback if no 1Y history)
    const resetBtn = document.getElementById("ret-reset-btn");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        document.querySelectorAll("#ret-presets-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.preset === "base"));
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const est = estimateRetirementDefaultsFromHistory(live, DEFAULT_RETIREMENT_PLAN);
        APP.retirementPlanCustomized = false;
        applyRetirementPlanPatch(Object.assign({}, est.plan), { markCustomized: false, save: true });
        showToast(
          est.hasHistoricalEstimate ? "Retirement plan reset to past-year estimates" : "Retirement plan reset to defaults",
          "info",
          2600
        );
      });
    }

    // One-click "Apply Estimates" button in Past-Year Baseline card (updates financial inputs, preserves ages/SS)
    const applyHistBtn = document.getElementById("ret-apply-hist-btn");
    if (applyHistBtn) {
      applyHistBtn.addEventListener("click", () => {
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const est = estimateRetirementDefaultsFromHistory(live, APP.retirementPlan || DEFAULT_RETIREMENT_PLAN);
        if (!est.hasHistoricalEstimate || !Object.keys(est.estimatedFields).length) {
          showToast("Not enough past-year data to estimate defaults yet", "info", 3000);
          return;
        }
        applyRetirementPlanPatch(est.estimatedFields);
        const ef = est.estimatedFields;
        const parts = [];
        if (ef.annualContribution !== undefined) parts.push(`Save ${fmtMoney(ef.annualContribution, { compact: true })}/yr`);
        if (ef.annualRetirementSpend !== undefined) parts.push(`Spend ${fmtMoney(ef.annualRetirementSpend, { compact: true })}/yr`);
        if (ef.preRetireReturn !== undefined) parts.push(`Return ${ef.preRetireReturn}%/${ef.postRetireReturn}%`);
        showToast(`Applied past-year estimates: ${parts.join(" • ")}`, "ok", 4200);
      });
    }

    // One-click live spending, savings & return auto-fill pills
    const liveSpendBtn = document.getElementById("ret-use-live-spend");
    if (liveSpendBtn) {
      liveSpendBtn.addEventListener("click", () => {
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const est = estimateRetirementDefaultsFromHistory(live, APP.retirementPlan || DEFAULT_RETIREMENT_PLAN);
        const val = est.estimatedFields.annualRetirementSpend || (live.liveAnnualSpend >= 10000 ? Math.round(live.liveAnnualSpend / 1000) * 1000 : null);
        if (val) {
          applyRetirementPlanPatch({ annualRetirementSpend: val });
          showToast(`Set retirement spend to ${fmtMoney(val, { compact: true })}/yr (${est.notes.spendSource})`, "ok", 3200);
        }
      });
    }
    const liveSavBtn = document.getElementById("ret-use-live-sav");
    if (liveSavBtn) {
      liveSavBtn.addEventListener("click", () => {
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const est = estimateRetirementDefaultsFromHistory(live, APP.retirementPlan || DEFAULT_RETIREMENT_PLAN);
        const val = est.estimatedFields.annualContribution !== undefined
          ? est.estimatedFields.annualContribution
          : (live.liveAnnualSavings >= 1000 ? Math.round(live.liveAnnualSavings / 1000) * 1000 : null);
        if (val !== null) {
          applyRetirementPlanPatch({ annualContribution: val });
          showToast(`Set annual savings to ${fmtMoney(val, { compact: true })}/yr (${est.notes.savingsSource})`, "ok", 3200);
        }
      });
    }
    const liveRetBtn = document.getElementById("ret-use-live-ret");
    if (liveRetBtn) {
      liveRetBtn.addEventListener("click", () => {
        const live = extractPortfolioBucketsForRetirement(APP.derived);
        const est = estimateRetirementDefaultsFromHistory(live, APP.retirementPlan || DEFAULT_RETIREMENT_PLAN);
        const ef = est.estimatedFields;
        if (ef.preRetireReturn !== undefined) {
          const patch = { preRetireReturn: ef.preRetireReturn, postRetireReturn: ef.postRetireReturn };
          if (ef.volatility !== undefined) patch.volatility = ef.volatility;
          applyRetirementPlanPatch(patch);
          showToast(`Set returns to ${ef.preRetireReturn}% / ${ef.postRetireReturn}% (${est.notes.returnSource})`, "ok", 3400);
        }
      });
    }

    // Chart mode toggle (Projection & Monte Carlo | By Tax Bucket | Retirement Cash Flow)
    document.querySelectorAll("#ret-chart-mode .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        applyRetirementPlanPatch({ chartMode: btn.dataset.mode });
      });
    });

    // Dollar display basis toggle (Today's Real $ | Future Nominal $)
    document.querySelectorAll("#ret-dollars-mode .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        applyRetirementPlanPatch({ displayDollars: btn.dataset.dollars });
      });
    });

    // Schedule table phase filter
    document.querySelectorAll("#ret-sched-filter .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        retScheduleFilter = btn.dataset.phase || "all";
        document.querySelectorAll("#ret-sched-filter .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (APP.retProjection) renderRetirementSchedule(APP.retProjection);
      });
    });
  }

  function renderRetirementLegend(proj) {
    const host = document.getElementById("ret-legend-bar");
    if (!host || !proj) return;
    clearEl(host);
    const mode = proj.plan.chartMode;
    const items = mode === "buckets"
      ? [
          { color: "#0284c7", k: "Taxable" },
          { color: "#d97706", k: "Tax-Deferred (401k/IRA)" },
          { color: "#089981", k: "Tax-Free (Roth/HSA)" },
          { color: "#64748b", k: "Cash & Banking" },
        ]
      : (mode === "cashflow"
          ? [
              { color: "#089981", k: "SS + Other" },
              { color: "#0284c7", k: "Taxable/Cash" },
              { color: "#d97706", k: "Tax-Deferred/RMD" },
              { color: "#0e7490", k: "Roth/HSA" },
              { color: "#0f172a", k: "Target Spend" },
            ]
          : [
              { color: "#0284c7", k: "Projected" },
              { color: "#0e7490", k: "MC Median (P50)" },
              { color: "rgba(2, 132, 199, 0.35)", k: "P10–P90 Band" },
              { color: "#089981", k: "FI Target" },
            ]);
    for (const it of items) {
      host.appendChild(el("span", { class: "lg-item" }, [
        el("span", { class: "lg-swatch", style: { background: it.color } }),
        el("span", { class: "lg-k", text: it.k }),
      ]));
    }
    const basisNote = proj.plan.displayDollars === "nominal"
      ? `Future $ (${proj.plan.inflationRate}% infl.)`
      : `Today's $ (${proj.baseYear})`;
    host.appendChild(el("span", { class: "lg-item", style: { marginLeft: "auto" } }, [
      el("span", { class: "lg-k", text: basisNote }),
    ]));
  }

  function renderRetirementSchedule(proj) {
    const tbody = document.getElementById("ret-tbody");
    const pill = document.getElementById("ret-sched-count");
    if (!tbody || !proj) return;
    clearEl(tbody);

    const isReal = proj.plan.displayDollars !== "nominal";
    const sc = (r, nom) => isReal ? (nom / Math.max(1e-6, r.inflFactor)) : nom;
    const rows = (proj.rows || []).filter((r) => {
      if (retScheduleFilter === "accumulating") return r.phase === "Accumulating";
      if (retScheduleFilter === "retired") return r.phase === "Retired";
      return true;
    });
    if (pill) pill.textContent = `${rows.length} yrs`;

    const frag = document.createDocumentFragment();
    for (const r of rows) {
      const isRetireYr = r.age === proj.plan.retirementAge;
      const isSsYr = proj.plan.socialSecurityAnnual > 0 && r.age === proj.plan.socialSecurityAge;
      const cls = r.depleted
        ? "ret-row-depleted"
        : (isRetireYr ? "ret-row-milestone" : (isSsYr ? "ret-row-ss" : ""));

      const phaseBadgeCls = r.phase === "Retired" ? "cat-badge sell" : "cat-badge buy";
      const phaseTxt = isRetireYr ? "Retire" : (isSsYr ? "SS Starts" : r.phase);
      const inflowVal = r.phase === "Retired"
        ? sc(r, r.ssIncomeNom + r.otherIncomeNom)
        : sc(r, r.contribNom);
      const withdrawVal = sc(r, r.withdrawNom);
      const growthVal = sc(r, r.growthNom);
      const taxVal = sc(r, r.taxNom);
      const startVal = isReal ? r.startReal : r.startNom;
      const endVal = isReal ? r.endReal : r.endNom;

      frag.appendChild(el("tr", { class: cls }, [
        el("td", { class: "num", text: String(r.age) }),
        el("td", { class: "num muted", text: String(r.year) }),
        el("td", {}, [el("span", { class: phaseBadgeCls, text: phaseTxt })]),
        el("td", { class: "num", text: fmtMoney(startVal, { compact: true }) }),
        el("td", { class: `num ${inflowVal > 0 ? "pos" : "muted"}`, text: inflowVal > 0 ? fmtMoney(inflowVal, { compact: true, signed: true }) : "--" }),
        el("td", { class: `num ${withdrawVal > 0 ? "neg" : "muted"}`, text: withdrawVal > 0 ? fmtMoney(-withdrawVal, { compact: true, signed: true }) : "--" }),
        el("td", { class: `num ${growthVal >= 0 ? "pos" : "neg"}`, text: r.yearIndex === 0 ? "--" : fmtMoney(growthVal, { compact: true, signed: true }) }),
        el("td", { class: `num ${taxVal > 0 ? "neg" : "muted"}`, text: taxVal > 0 ? fmtMoney(taxVal, { compact: true }) : "--" }),
        el("td", { class: `num ${r.depleted ? "neg" : ""}`, style: { fontWeight: "700" }, text: fmtMoney(endVal, { compact: true }) }),
      ]));
    }
    tbody.appendChild(frag);
  }

  function renderRetirementView(skipInputSync = false) {
    if (!APP.derived) return;
    const live = extractPortfolioBucketsForRetirement(APP.derived);
    const histEst = estimateRetirementDefaultsFromHistory(live, APP.retirementPlan || DEFAULT_RETIREMENT_PLAN);
    APP.retHistEstimate = histEst;

    // Auto-apply past-year-derived defaults on fresh/un-customized vaults while preserving saved user plans
    if (!APP.retirementPlanCustomized && histEst.hasHistoricalEstimate) {
      const prevMode = (APP.retirementPlan && APP.retirementPlan.chartMode) || DEFAULT_RETIREMENT_PLAN.chartMode;
      const prevDol = (APP.retirementPlan && APP.retirementPlan.displayDollars) || DEFAULT_RETIREMENT_PLAN.displayDollars;
      APP.retirementPlan = sanitizeRetirementPlan(Object.assign({}, histEst.plan, { chartMode: prevMode, displayDollars: prevDol }));
    }
    if (!skipInputSync) syncRetirementInputsFromPlan();

    const proj = runRetirementProjection(APP.retirementPlan, live);
    APP.retProjection = proj;
    const s = proj.summary;
    const p = proj.plan;
    const isReal = p.displayDollars !== "nominal";

    const setTxt = (id, text, cls = null, title = null) => {
      const n = document.getElementById(id);
      if (!n) return;
      n.textContent = nwTr(String(text));
      if (title !== null) n.title = nwTr(String(title));
      if (cls !== null) {
        n.classList.remove("pos", "neg", "warn");
        if (cls) n.classList.add(cls);
      }
    };

    // 1. Live Starting Portfolio Card inside Left Controls
    const startTotal = proj.initBuckets.total;
    setTxt("ret-start-val", fmtMoney(startTotal, { compact: true }), null, p.useCustomStart ? "Using custom starting net worth" : `Live portfolio across ${live.accountCount} account(s)`);
    const scopeTag = p.useCustomStart
      ? "Custom override"
      : (APP.scope && APP.scope.kind !== "all" ? `Scoped: ${fmtScopeLabel(APP.scope)}` : `Live (${live.accountCount} accts)`);
    setTxt("ret-start-tag", scopeTag);

    const bucketBar = document.getElementById("ret-bucket-bar");
    const bucketLegend = document.getElementById("ret-bucket-mini-leg");
    if (bucketBar && bucketLegend) {
      clearEl(bucketBar);
      clearEl(bucketLegend);
      const totB = Math.max(1, proj.initBuckets.taxable + proj.initBuckets.taxDeferred + proj.initBuckets.taxFree + proj.initBuckets.cash);
      const bkItems = [
        { k: "Taxable", v: proj.initBuckets.taxable, c: "#0284c7" },
        { k: "Deferred", v: proj.initBuckets.taxDeferred, c: "#d97706" },
        { k: "Roth/HSA", v: proj.initBuckets.taxFree, c: "#089981" },
        { k: "Cash", v: proj.initBuckets.cash, c: "#64748b" },
      ];
      for (const b of bkItems) {
        const pct = (b.v / totB) * 100;
        if (pct > 0.5) {
          bucketBar.appendChild(el("span", { style: { width: `${pct.toFixed(1)}%`, background: b.c }, title: `${b.k}: ${fmtMoney(b.v, { compact: true })} (${pct.toFixed(1)}%)` }));
        }
        bucketLegend.appendChild(el("span", { class: "ret-bkt-chip" }, [
          el("span", { class: "ret-bkt-dot", style: { background: b.c } }),
          el("span", { text: `${b.k} ${pct.toFixed(0)}%` }),
        ]));
      }
    }

    // Past-Year (Trailing 12M) Baseline Card
    const histBox = document.getElementById("ret-hist-box");
    if (histBox) {
      const hasAnyHist = Boolean(histEst.hasHistoricalEstimate);
      histBox.hidden = !hasAnyHist;
      if (hasAnyHist) {
        const ef = histEst.estimatedFields || {};
        const incTxt = live.trailingIncome ? fmtMoney(live.trailingIncome, { compact: true }) : "--";
        const spTxt = live.trailingSpending ? fmtMoney(live.trailingSpending, { compact: true }) : "--";
        const retTxt = live.trailingReturnPct !== null ? `${live.trailingReturnPct >= 0 ? "+" : ""}${live.trailingReturnPct.toFixed(1)}%` : "--";
        const retCls = live.trailingReturnPct !== null ? (live.trailingReturnPct >= 0 ? "pos" : "neg") : "";
        setTxt("ret-hist-inc", incTxt, null, live.trailingIncome ? `Trailing 12M income: ${fmtMoney(live.trailingIncome)}` : "No income rows in past 12M");
        setTxt("ret-hist-spend", spTxt, null, live.trailingSpending ? `Trailing 12M spending (${live.spendMonthsCovered}m): ${fmtMoney(live.trailingSpending)}` : "No bank/card spending rows in past 12M");
        setTxt("ret-hist-ret", retTxt, retCls, live.trailingReturnPct !== null ? `Cash-flow-adjusted 1Y return (${live.returnSpanDays}d)${live.trailingVolatilityPct !== null ? ` • Realized vol ${live.trailingVolatilityPct.toFixed(1)}%` : ""}` : "Need >=60d history");
        const noteParts = [];
        if (ef.annualContribution !== undefined) noteParts.push(`Save ${fmtMoney(ef.annualContribution, { compact: true })}`);
        if (ef.annualRetirementSpend !== undefined) noteParts.push(`Spend ${fmtMoney(ef.annualRetirementSpend, { compact: true })}`);
        if (ef.preRetireReturn !== undefined) noteParts.push(`Ret ${ef.preRetireReturn}%/${ef.postRetireReturn}%`);
        if (ef.volatility !== undefined) noteParts.push(`Vol ${ef.volatility}%`);
        const partialWarn = live.missingBankTxAccounts > 0 ? " • partial bank txs" : "";
        setTxt("ret-hist-note", `Est. defaults: ${noteParts.join(" • ")}${partialWarn}`);
      }
    }

    // Show/hide one-click per-field estimate pills (Savings, Spend, Pre-Retire Return)
    const ef = histEst.estimatedFields || {};
    const liveSpendBtn = document.getElementById("ret-use-live-spend");
    if (liveSpendBtn) {
      const estSp = ef.annualRetirementSpend || (live.liveAnnualSpend >= 10000 ? Math.round(live.liveAnnualSpend / 1000) * 1000 : null);
      liveSpendBtn.hidden = !estSp;
      if (!liveSpendBtn.hidden) {
        liveSpendBtn.textContent = `Est. (${fmtMoney(estSp, { compact: true })})`;
        liveSpendBtn.title = `Source: ${histEst.notes.spendSource}`;
      }
    }
    const liveSavBtn = document.getElementById("ret-use-live-sav");
    if (liveSavBtn) {
      const estSv = ef.annualContribution !== undefined ? ef.annualContribution : (live.liveAnnualSavings >= 1000 ? Math.round(live.liveAnnualSavings / 1000) * 1000 : null);
      liveSavBtn.hidden = !(estSv !== null && estSv >= 1000);
      if (!liveSavBtn.hidden) {
        liveSavBtn.textContent = `Est. (${fmtMoney(estSv, { compact: true })})`;
        liveSavBtn.title = `Source: ${histEst.notes.savingsSource}`;
      }
    }
    const liveRetBtn = document.getElementById("ret-use-live-ret");
    if (liveRetBtn) {
      liveRetBtn.hidden = ef.preRetireReturn === undefined;
      if (!liveRetBtn.hidden) {
        liveRetBtn.textContent = `Est. (${ef.preRetireReturn}%)`;
        liveRetBtn.title = `Prudent long-term blend (${histEst.notes.returnSource})`;
      }
    }

    // 2. Top 5 Retirement Summary KPI Cards
    const srCls = s.successRate >= 85 ? "pos" : (s.successRate >= 70 ? "warn" : "neg");
    setTxt("ret-kpi-success", `${s.successRate.toFixed(0)}%`, srCls);
    setTxt("ret-kpi-success-sub", `${proj.mc.trials} Monte Carlo runs to age ${p.lifeExpectancy}`);

    const retireVal = isReal ? s.retireReal : s.retireNom;
    const rankSub = s.retireUsRank ? ` • US ${s.retireUsRank.headline}` : "";
    setTxt("ret-kpi-retire-lbl", `At Age ${p.retirementAge} (${proj.baseYear + s.yearsToRetire})`);
    setTxt("ret-kpi-retire", fmtMoney(retireVal, { compact: true }));
    setTxt("ret-kpi-retire-sub", `${isReal ? "Today's $" : "Future $"}${rankSub}`);

    const fiHeadline = s.alreadyFi
      ? "Achieved ✓"
      : (s.fiAge !== null ? `Age ${s.fiAge}` : `>${p.lifeExpectancy}`);
    const fiCls = (s.alreadyFi || (s.fiAge !== null && s.fiAge <= p.retirementAge)) ? "pos" : "warn";
    setTxt("ret-kpi-fi", fiHeadline, fiCls);
    const coastTxt = s.coastFiAchieved ? " • Coast FI ✓" : "";
    setTxt("ret-kpi-fi-sub", `Target ${fmtMoney(s.fiTargetReal, { compact: true })} @ ${p.safeWithdrawalRate}%${coastTxt}`);

    const bufCls = s.spendBufferReal >= 0 ? "pos" : "neg";
    setTxt("ret-kpi-safespend", `${fmtMoney(s.maxSafeSpendReal, { compact: true })}/yr`, bufCls);
    setTxt("ret-kpi-safespend-sub", `${fmtMoney(s.spendBufferReal, { compact: true, signed: true })} vs ${fmtMoney(p.annualRetirementSpend, { compact: true })} plan`);

    const endVal = isReal ? s.endReal : s.endNom;
    const p10End = isReal ? proj.mc.endP10Real : proj.mc.endP10Nom;
    const p90End = isReal ? proj.mc.endP90Real : proj.mc.endP90Nom;
    setTxt("ret-kpi-legacy-lbl", s.survived ? `Legacy @ Age ${p.lifeExpectancy}` : "Depletion Risk");
    setTxt(
      "ret-kpi-legacy",
      s.survived ? fmtMoney(endVal, { compact: true }) : `Depletes @ ${s.depletionAge}`,
      s.survived ? "pos" : "neg"
    );
    setTxt("ret-kpi-legacy-sub", `P10 ${fmtMoney(p10End, { compact: true })} • P90 ${fmtMoney(p90End, { compact: true })}`);

    // 3. Legend & Year-by-Year Schedule Table
    renderRetirementLegend(proj);
    renderRetirementSchedule(proj);
  }
