  // --- 2-Layer Interactive HTML5 Canvas Net Worth Trajectory Chart ---
  const nwChart = {
    dc: null,
    geom: null,
    hoverIdx: -1,
    hoverY: null,
    dragStartIdx: -1,
    dragEndIdx: -1,
    dragging: false,

    init() {
      this.dc = new DualCanvas("nw-stage", "nw-canvas-base", "nw-canvas-overlay", () => this.draw());
      this.initFilterControls();
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.geom || !this.geom.series.length) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const idx = this._xToIdx(mx);
        this.hoverIdx = idx;
        this.hoverY = my;
        if (this.dragging) {
          this.dragEndIdx = idx;
        }
        this.drawOverlay();
        this.updateLegend(idx);
      });

      ov.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || !this.geom || !this.geom.series.length) return;
        const rect = ov.getBoundingClientRect();
        const idx = this._xToIdx(e.clientX - rect.left);
        this.dragging = true;
        this.dragStartIdx = idx;
        this.dragEndIdx = idx;
        this.drawOverlay();
      });

      window.addEventListener("mouseup", () => {
        if (!this.dragging) return;
        this.dragging = false;
        if (this.dragStartIdx === this.dragEndIdx) {
          this.dragStartIdx = -1;
          this.dragEndIdx = -1;
        }
        this.drawOverlay();
      });

      ov.addEventListener("dblclick", () => {
        this.dragStartIdx = -1;
        this.dragEndIdx = -1;
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        this.hoverIdx = -1;
        this.hoverY = null;
        if (!this.dragging) {
          this.drawOverlay();
          this.updateLegend(-1);
        }
      });

      window.addEventListener("keydown", (e) => {
        if (APP.activeView !== "overview" || !this.geom || !this.geom.series.length || this.hoverIdx < 0) return;
        const tag = (e.target && e.target.tagName) || "";
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
          e.preventDefault();
          const step = e.key === "ArrowLeft" ? -1 : 1;
          this.hoverIdx = Math.max(0, Math.min(this.geom.series.length - 1, this.hoverIdx + step));
          this.drawOverlay();
          this.updateLegend(this.hoverIdx);
        }
      });
    },

    _xToIdx(mx) {
      const g = this.geom;
      if (!g || g.series.length <= 1) return 0;
      const frac = Math.max(0, Math.min(1, (mx - g.padL) / Math.max(1, g.plotW)));
      return Math.round(frac * (g.series.length - 1));
    },

    _idxToX(idx) {
      const g = this.geom;
      if (!g || g.series.length <= 1) return g ? g.padL + g.plotW / 2 : 0;
      return g.padL + (idx / (g.series.length - 1)) * g.plotW;
    },

    _scaleTransform(val, baseVal) {
      if (APP.nwScale === "pct") {
        return baseVal > 0 ? ((val - baseVal) / baseVal) * 100 : 0;
      }
      if (APP.nwScale === "log") {
        return Math.log10(Math.max(1, val));
      }
      return val;
    },

    _formatAxisVal(val) {
      if (APP.nwScale === "pct") return fmtPct(val, { signed: true, decimals: 1 });
      return fmtMoney(val, { compact: true });
    },

    _computePeriodMaxDrawdown(series) {
      if (!series || series.length < 2) return null;
      let runPeakVal = 0;
      let runPeakIdx = -1;
      let bestPct = 0;
      let bestAmt = 0;
      let bestPeakIdx = -1;
      let bestTroughIdx = -1;
      let bestPeakVal = 0;
      let bestTroughVal = 0;
      for (let i = 0; i < series.length; i++) {
        const val = Number(series[i].total || 0);
        if (val > runPeakVal) {
          runPeakVal = val;
          runPeakIdx = i;
        }
        if (runPeakVal > 0 && runPeakIdx >= 0) {
          const amt = +(val - runPeakVal).toFixed(2);
          const pct = +((amt / runPeakVal) * 100).toFixed(2);
          if (pct < bestPct || (pct === bestPct && amt < bestAmt)) {
            bestPct = pct;
            bestAmt = amt;
            bestPeakIdx = runPeakIdx;
            bestTroughIdx = i;
            bestPeakVal = runPeakVal;
            bestTroughVal = val;
          }
        }
      }
      const hasDrawdown = bestPct < -0.005 && bestPeakIdx >= 0 && bestTroughIdx > bestPeakIdx;
      if (!hasDrawdown) {
        return {
          hasDrawdown: false,
          pct: 0,
          amount: 0,
          peakIdx: -1,
          troughIdx: -1,
          peakDate: "",
          troughDate: "",
          peakVal: 0,
          troughVal: 0,
          recoveryDate: null,
          durationDays: 0,
        };
      }
      let recoveryDate = null;
      for (let j = bestTroughIdx + 1; j < series.length; j++) {
        if (Number(series[j].total || 0) >= bestPeakVal - 0.005) {
          recoveryDate = series[j].date;
          break;
        }
      }
      const peakDate = series[bestPeakIdx].date;
      const troughDate = series[bestTroughIdx].date;
      const durationDays = Math.max(1, Math.round((isoToMs(troughDate) - isoToMs(peakDate)) / 86400000));
      return {
        hasDrawdown: true,
        pct: bestPct,
        amount: bestAmt,
        peakIdx: bestPeakIdx,
        troughIdx: bestTroughIdx,
        peakDate,
        troughDate,
        peakVal: bestPeakVal,
        troughVal: bestTroughVal,
        recoveryDate,
        durationDays,
      };
    },

    getActiveData() {
      const d = APP.derived;
      if (!d) {
        return {
          series: [],
          accounts: [],
          allAccounts: [],
          minDate: "",
          maxDate: "",
          activeStart: "",
          activeEnd: "",
          periodDelta: 0,
          periodPct: 0,
          periodDays: 0,
          periodCagr: null,
          maxDrawdown: null,
          currentTotal: 0,
          isCustomAccounts: false,
          isCustomPeriod: false,
          periodMode: APP.nwPeriodMode || "GLOBAL",
          scopeLabel: "All Accounts",
          periodLabel: APP.timeframe || "ALL",
        };
      }
      const periodMode = String(APP.nwPeriodMode || "GLOBAL").toUpperCase();
      const isCustomPeriod = periodMode !== "GLOBAL";
      const isCustomAccounts = Array.isArray(APP.nwAccountIds);

      let res;
      if (!isCustomPeriod && !isCustomAccounts) {
        const full = d.fullSeries || d.series || [];
        const series = d.series || [];
        const accounts = d.scopedAccounts || [];
        const minDate = full.length ? full[0].date : "";
        const maxDate = full.length ? full[full.length - 1].date : "";
        const periodDays = series.length >= 2
          ? Math.max(1, (isoToMs(series[series.length - 1].date) - isoToMs(series[0].date)) / 86400000)
          : 0;
        res = {
          series,
          accounts,
          allAccounts: d.allAccounts || [],
          minDate,
          maxDate,
          activeStart: series.length ? series[0].date : minDate,
          activeEnd: series.length ? series[series.length - 1].date : maxDate,
          periodDelta: (d.kpis && d.kpis.periodDelta) || 0,
          periodPct: (d.kpis && d.kpis.periodPct) || 0,
          periodDays,
          periodCagr: (d.kpis && d.kpis.periodCagr) || null,
          currentTotal: (d.kpis && d.kpis.totalNetWorth) || 0,
          isCustomAccounts: false,
          isCustomPeriod: false,
          periodMode: "GLOBAL",
        };
      } else {
        res = AnalyticsEngine.computeNetWorthSeries(APP.vault, APP.vaultSeq, {
          accountIds: APP.nwAccountIds,
          periodMode,
          startDate: APP.nwDateStart || "",
          endDate: APP.nwDateEnd || "",
          fallbackScope: APP.scope,
          fallbackTimeframe: APP.timeframe || "ALL",
        });
      }

      let scopeLabel;
      if (!res.isCustomAccounts) {
        scopeLabel = fmtScopeLabel(APP.scope);
      } else if (!res.accounts.length) {
        scopeLabel = "0 Selected Accounts";
      } else if (res.accounts.length === 1) {
        scopeLabel = fmtAccountName(res.accounts[0]);
      } else if (res.accounts.length === res.allAccounts.length) {
        scopeLabel = "All Accounts";
      } else {
        scopeLabel = `${res.accounts.length} Selected Accounts`;
      }

      const periodLabel = res.periodMode === "CUSTOM"
        ? `${res.activeStart || APP.nwDateStart || "--"} → ${res.activeEnd || APP.nwDateEnd || "--"}`
        : (res.periodMode === "GLOBAL" ? (APP.timeframe || "ALL") : res.periodMode);

      const maxDrawdown = this._computePeriodMaxDrawdown(res.series || []);
      return Object.assign({}, res, { scopeLabel, periodLabel, maxDrawdown });
    },

    getDebugState() {
      const nwd = this.getActiveData();
      const s = nwd.series || [];
      return {
        periodMode: nwd.periodMode,
        isCustomPeriod: nwd.isCustomPeriod,
        isCustomAccounts: nwd.isCustomAccounts,
        startDate: APP.nwDateStart || "",
        endDate: APP.nwDateEnd || "",
        activeStart: nwd.activeStart,
        activeEnd: nwd.activeEnd,
        selectedAccountIds: Array.isArray(APP.nwAccountIds) ? APP.nwAccountIds.slice() : null,
        activeAccountIds: (nwd.accounts || []).map((a) => a.id),
        activeAccountNames: (nwd.accounts || []).map((a) => fmtAccountName(a)),
        pointsCount: s.length,
        firstPoint: s.length ? { date: s[0].date, total: s[0].total } : null,
        lastPoint: s.length ? { date: s[s.length - 1].date, total: s[s.length - 1].total } : null,
        minTotal: s.length ? Math.min(...s.map((p) => Number(p.total || 0))) : null,
        maxTotal: s.length ? Math.max(...s.map((p) => Number(p.total || 0))) : null,
        periodDelta: nwd.periodDelta,
        periodPct: nwd.periodPct,
        maxDrawdown: nwd.maxDrawdown,
        scopeLabel: nwd.scopeLabel,
        periodLabel: nwd.periodLabel,
      };
    },

    _commitFilterChange({ closePopover = false } = {}) {
      this.dragStartIdx = -1;
      this.dragEndIdx = -1;
      this.hoverIdx = -1;
      this.lastDrawKey = "";
      APP.nwFilterVersion = (APP.nwFilterVersion || 0) + 1;
      if (closePopover) this.closeAccountPopover();
      scheduleSettingsSave();
      this.draw();
    },

    resetFilters() {
      APP.nwPeriodMode = "GLOBAL";
      APP.nwDateStart = "";
      APP.nwDateEnd = "";
      APP.nwAccountIds = null;
      this._commitFilterChange({ closePopover: true });
    },

    closeAccountPopover() {
      const pop = document.getElementById("nw-acct-pop");
      const btn = document.getElementById("nw-acct-picker-btn");
      if (pop && !pop.hidden) pop.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
    },

    positionAccountPopover() {
      const pop = document.getElementById("nw-acct-pop");
      const btn = document.getElementById("nw-acct-picker-btn");
      if (!pop || !btn || pop.hidden) return;
      const br = btn.getBoundingClientRect();
      const vw = window.innerWidth || 1280;
      const vh = window.innerHeight || 800;
      const popW = Math.min(390, vw - 20);
      pop.style.width = `${popW}px`;
      let left = br.left;
      if (left + popW > vw - 10) left = Math.max(10, vw - popW - 10);
      if (left < 10) left = 10;
      pop.style.left = `${Math.round(left)}px`;

      const spaceBelow = vh - br.bottom - 14;
      const spaceAbove = br.top - 14;
      if (spaceBelow < 240 && spaceAbove > spaceBelow) {
        const maxH = Math.min(520, Math.max(180, spaceAbove));
        pop.style.maxHeight = `${Math.round(maxH)}px`;
        pop.style.top = "auto";
        pop.style.bottom = `${Math.round(vh - br.top + 6)}px`;
      } else {
        const maxH = Math.min(520, Math.max(180, spaceBelow));
        pop.style.maxHeight = `${Math.round(maxH)}px`;
        pop.style.bottom = "auto";
        pop.style.top = `${Math.round(br.bottom + 6)}px`;
      }
    },

    _getCurrentSelectedIdSet(nwd) {
      const all = (nwd && nwd.allAccounts) || (APP.derived && APP.derived.allAccounts) || [];
      const validIds = new Set(all.map((a) => a.id));
      if (Array.isArray(APP.nwAccountIds)) {
        const out = new Set();
        for (const id of APP.nwAccountIds) {
          if (validIds.has(id)) out.add(id);
        }
        return out;
      }
      return new Set(((nwd && nwd.accounts) || []).map((a) => a.id));
    },

    _applyAccountSelectionSet(nextSet, allAccounts) {
      const all = allAccounts || (APP.derived && APP.derived.allAccounts) || [];
      const allSelected = all.length > 0 && nextSet.size === all.length;
      if (allSelected && (!APP.scope || APP.scope.kind === "all")) {
        APP.nwAccountIds = null;
      } else {
        // Preserve canonical allAccounts order for clean tooltips & stacked areas
        APP.nwAccountIds = all.filter((a) => nextSet.has(a.id)).map((a) => a.id);
      }
      this._commitFilterChange();
    },

    renderAccountComboPopover() {
      const pop = document.getElementById("nw-acct-pop");
      const listEl = document.getElementById("nw-acct-list");
      const chipsEl = document.getElementById("nw-acct-bucket-chips");
      const footEl = document.getElementById("nw-acct-foot-sum");
      const searchIn = document.getElementById("nw-acct-search");
      if (!pop || !listEl || !APP.derived) return;

      const nwd = this.getActiveData();
      const allAccounts = nwd.allAccounts || [];
      const selSet = this._getCurrentSelectedIdSet(nwd);
      const q = String((searchIn && searchIn.value) || "").trim().toLowerCase();

      // 1. Tax Bucket quick toggle chips
      if (chipsEl) {
        clearEl(chipsEl);
        const byBucket = new Map();
        for (const a of allAccounts) {
          const bk = a.taxBucket || "other";
          if (!byBucket.has(bk)) byBucket.set(bk, []);
          byBucket.get(bk).push(a);
        }
        const bucketOrder = Object.keys(TAX_BUCKET_META).filter((bk) => byBucket.has(bk));
        for (const bk of bucketOrder) {
          const accts = byBucket.get(bk);
          const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
          const cntSel = accts.filter((a) => selSet.has(a.id)).length;
          const isAll = cntSel === accts.length;
          const isPart = cntSel > 0 && cntSel < accts.length;
          chipsEl.appendChild(el("button", {
            type: "button",
            class: `nw-bucket-chip${isAll ? " active" : (isPart ? " partial" : "")}`,
            dataset: { bucket: bk },
            text: nwTr(meta.short),
            onClick: () => {
              const next = new Set(selSet);
              if (isAll) {
                for (const a of accts) next.delete(a.id);
              } else {
                for (const a of accts) next.add(a.id);
              }
              this._applyAccountSelectionSet(next, allAccounts);
            },
          }));
        }
      }

      // 2. Institution-grouped multi-select checklist (preserve scroll position across toggles)
      const prevScrollTop = listEl.scrollTop;
      clearEl(listEl);
      const byInst = new Map();
      for (const a of allAccounts) {
        const inst = a.institution || "Other";
        if (!byInst.has(inst)) byInst.set(inst, []);
        byInst.get(inst).push(a);
      }
      const instOrder = Array.from(byInst.entries()).sort((a, b) => {
        const sa = a[1].reduce((s, x) => s + Math.abs(x.currentValue || 0), 0);
        const sb = b[1].reduce((s, x) => s + Math.abs(x.currentValue || 0), 0);
        return sb - sa;
      });

      let shownCount = 0;
      for (const [instName, instAccts] of instOrder) {
        const filtered = q
          ? instAccts.filter((a) => `${fmtAccountName(a)} ${fmtAccountNumber(a.maskedNumber)} ${a.type || ""} ${instName}`.toLowerCase().includes(q))
          : instAccts;
        if (!filtered.length) continue;
        shownCount += filtered.length;

        const grp = el("div", { class: "nw-acct-inst-grp" });
        const instSelCnt = instAccts.filter((a) => selSet.has(a.id)).length;
        const instVal = instAccts.reduce((s, a) => s + (selSet.has(a.id) ? (a.currentValue || 0) : 0), 0);
        const instChk = el("input", {
          type: "checkbox",
          checked: instSelCnt === instAccts.length && instAccts.length > 0,
        });
        instChk.indeterminate = instSelCnt > 0 && instSelCnt < instAccts.length;
        instChk.addEventListener("change", () => {
          const next = new Set(selSet);
          if (instChk.checked) {
            for (const a of instAccts) next.add(a.id);
          } else {
            for (const a of instAccts) next.delete(a.id);
          }
          this._applyAccountSelectionSet(next, allAccounts);
        });

        const hdr = el("label", { class: "nw-acct-inst-hdr" }, [
          el("span", { class: "nw-acct-inst-hdr-l" }, [
            instChk,
            el("span", { class: "acct-btn-dot", style: { background: institutionColor(instName) } }),
            el("span", { text: instName, "data-no-i18n": true }),
          ]),
          el("span", { class: "nw-acct-inst-meta", text: `${instSelCnt}/${instAccts.length} • ${fmtMoney(instVal, { compact: true })}` }),
        ]);
        grp.appendChild(hdr);

        for (const a of filtered) {
          const rowChk = el("input", {
            type: "checkbox",
            checked: selSet.has(a.id),
            dataset: { acctId: a.id },
          });
          rowChk.addEventListener("change", () => {
            const next = new Set(selSet);
            if (rowChk.checked) next.add(a.id);
            else next.delete(a.id);
            this._applyAccountSelectionSet(next, allAccounts);
          });
          const subParts = [nwTr(a.type || "Account")];
          const dispNum = fmtAccountNumber(a.maskedNumber);
          if (dispNum) subParts.push(dispNum);
          if (a.activityOnly) subParts.push(nwTr("Activity only"));
          const dispName = fmtAccountName(a);
          grp.appendChild(el("label", { class: "nw-acct-row" }, [
            el("span", { class: "nw-acct-row-l" }, [
              rowChk,
              el("span", { class: "lg-swatch", style: { background: a.color } }),
              el("span", { class: "nw-acct-row-info" }, [
                el("span", { class: "nw-acct-row-name", text: dispName, title: dispName, "data-no-i18n": true }),
                el("span", { class: "nw-acct-row-sub", text: subParts.join(" • "), "data-no-i18n": true }),
              ]),
            ]),
            el("span", { class: "nw-acct-row-val", text: fmtMoney(a.currentValue || 0, { compact: true }) }),
          ]));
        }
        listEl.appendChild(grp);
      }

      if (!shownCount) {
        listEl.appendChild(el("div", {
          class: "muted",
          style: { padding: "14px 8px", textAlign: "center", fontSize: "12px" },
          text: nwTr("No matching accounts"),
        }));
      }
      listEl.scrollTop = prevScrollTop;

      // 3. Footer live selection summary
      if (footEl) {
        const selTotal = allAccounts.reduce((s, a) => s + (selSet.has(a.id) ? (a.currentValue || 0) : 0), 0);
        footEl.textContent = nwTr(`${selSet.size} selected • ${fmtMoney(selTotal, { compact: true })}`);
      }
      const rstBtn = document.getElementById("nw-acct-reset-btn");
      if (rstBtn) rstBtn.disabled = !Array.isArray(APP.nwAccountIds);
    },

    syncFilterControls(nwdOpt) {
      const nwd = nwdOpt || this.getActiveData();
      const sel = document.getElementById("nw-period-sel");
      const sIn = document.getElementById("nw-date-start");
      const eIn = document.getElementById("nw-date-end");
      const acctBtn = document.getElementById("nw-acct-picker-btn");
      const acctLbl = document.getElementById("nw-acct-btn-lbl");
      const acctDot = document.getElementById("nw-acct-btn-dot");
      const sumEl = document.getElementById("nw-filter-summary");
      const maxDdEl = document.getElementById("nw-filter-maxdd");
      const rstBtn = document.getElementById("nw-filter-reset-btn");

      if (sel) {
        const globOpt = sel.querySelector('option[value="GLOBAL"]');
        if (globOpt) globOpt.textContent = nwTr(`Header (${APP.timeframe || "ALL"})`);
        const custOpt = sel.querySelector('option[value="CUSTOM"]');
        if (custOpt) custOpt.textContent = nwTr("Custom Range");
        sel.value = nwd.periodMode || "GLOBAL";
        sel.classList.toggle("is-custom", nwd.isCustomPeriod);
      }

      const activeEl = document.activeElement;
      if (sIn) {
        if (nwd.minDate) sIn.min = nwd.minDate;
        if (nwd.maxDate) sIn.max = nwd.maxDate;
        const targetStart = nwd.periodMode === "CUSTOM" ? (APP.nwDateStart || nwd.activeStart || "") : (nwd.activeStart || "");
        if (activeEl !== sIn && sIn.value !== targetStart) sIn.value = targetStart;
        sIn.classList.toggle("is-custom", nwd.periodMode === "CUSTOM");
      }
      if (eIn) {
        if (nwd.minDate) eIn.min = nwd.minDate;
        if (nwd.maxDate) eIn.max = nwd.maxDate;
        const targetEnd = nwd.periodMode === "CUSTOM" ? (APP.nwDateEnd || nwd.activeEnd || "") : (nwd.activeEnd || "");
        if (activeEl !== eIn && eIn.value !== targetEnd) eIn.value = targetEnd;
        eIn.classList.toggle("is-custom", nwd.periodMode === "CUSTOM");
      }

      if (acctLbl && acctBtn) {
        const allCnt = (nwd.allAccounts || []).length;
        const actAccts = nwd.accounts || [];
        let btnTxt;
        if (!nwd.isCustomAccounts) {
          btnTxt = (!APP.scope || APP.scope.kind === "all")
            ? nwTr(`Accounts: All (${allCnt})`)
            : nwTr(`Accounts: ${fmtScopeLabel(APP.scope)}`);
        } else if (actAccts.length === 1) {
          btnTxt = nwTr(`Accounts: ${fmtAccountName(actAccts[0])}`);
        } else if (actAccts.length === 2) {
          btnTxt = nwTr(`Accounts: ${fmtAccountName(actAccts[0])} +1`);
        } else {
          btnTxt = nwTr(`Accounts: ${actAccts.length} / ${allCnt}`);
        }
        acctLbl.textContent = btnTxt;
        acctBtn.classList.toggle("is-custom", nwd.isCustomAccounts);
        if (acctDot) {
          acctDot.style.background = nwd.isCustomAccounts
            ? (actAccts.length === 1 ? actAccts[0].color : "#089981")
            : "#0284c7";
        }
      }

      if (sumEl) {
        if (nwd.series && nwd.series.length >= 2) {
          const delta = nwd.periodDelta || 0;
          sumEl.hidden = false;
          sumEl.className = `nw-filter-summary mono ${delta > 0.005 ? "pos" : (delta < -0.005 ? "neg" : "")}`;
          sumEl.textContent = `${fmtMoney(delta, { signed: true, compact: true })} (${fmtPct(nwd.periodPct || 0, { decimals: 1 })})`;
          sumEl.title = `${fmtShortDate(nwd.activeStart)} → ${fmtShortDate(nwd.activeEnd)}: ${fmtMoney(delta, { signed: true })}`;
        } else {
          sumEl.hidden = true;
        }
      }

      if (maxDdEl) {
        const md = nwd.maxDrawdown;
        if (md && nwd.series && nwd.series.length >= 2) {
          maxDdEl.hidden = false;
          maxDdEl.className = `nw-filter-maxdd mono${md.hasDrawdown ? " has-dd" : ""}`;
          if (md.hasDrawdown) {
            maxDdEl.textContent = `${nwTr("Max DD")}: ${fmtPct(md.pct, { decimals: 1 })} (${fmtMoney(md.amount, { signed: true, compact: true })})`;
            const recTxt = md.recoveryDate
              ? `${nwTr("Recovered")} ${fmtShortDate(md.recoveryDate)}`
              : nwTr("Not yet recovered");
            maxDdEl.title = `${nwTr("Max Drawdown")}: ${fmtPct(md.pct, { decimals: 2 })} (${fmtMoney(md.amount, { signed: true })}) • ${nwTr("Peak")} ${fmtShortDate(md.peakDate)} (${fmtMoney(md.peakVal)}) → ${nwTr("Trough")} ${fmtShortDate(md.troughDate)} (${fmtMoney(md.troughVal)}) • ${recTxt}`;
          } else {
            maxDdEl.textContent = `${nwTr("Max DD")}: 0.0%`;
            maxDdEl.title = `${nwTr("Max Drawdown")}: 0.0% (${fmtShortDate(nwd.activeStart)} → ${fmtShortDate(nwd.activeEnd)})`;
          }
        } else {
          maxDdEl.hidden = true;
        }
      }

      if (rstBtn) {
        rstBtn.hidden = !(nwd.isCustomPeriod || nwd.isCustomAccounts);
        rstBtn.textContent = nwTr("Reset");
      }

      const pop = document.getElementById("nw-acct-pop");
      if (pop && !pop.hidden) {
        this.renderAccountComboPopover();
      }
    },

    initFilterControls() {
      if (this._filtersBound) return;
      this._filtersBound = true;

      const sel = document.getElementById("nw-period-sel");
      const sIn = document.getElementById("nw-date-start");
      const eIn = document.getElementById("nw-date-end");
      const acctBtn = document.getElementById("nw-acct-picker-btn");
      const pop = document.getElementById("nw-acct-pop");
      const searchIn = document.getElementById("nw-acct-search");
      const allBtn = document.getElementById("nw-acct-all-btn");
      const noneBtn = document.getElementById("nw-acct-none-btn");
      const popResetBtn = document.getElementById("nw-acct-reset-btn");
      const doneBtn = document.getElementById("nw-acct-done-btn");
      const rstBtn = document.getElementById("nw-filter-reset-btn");
      const emptyRstBtn = document.getElementById("nw-empty-reset-btn");

      if (sel) {
        sel.addEventListener("change", () => {
          const val = String(sel.value || "GLOBAL").toUpperCase();
          if (val === "CUSTOM") {
            const cur = this.getActiveData();
            APP.nwPeriodMode = "CUSTOM";
            if (!APP.nwDateStart) APP.nwDateStart = cur.activeStart || cur.minDate || "";
            if (!APP.nwDateEnd) APP.nwDateEnd = cur.activeEnd || cur.maxDate || "";
          } else {
            APP.nwPeriodMode = val;
            if (val === "GLOBAL") {
              APP.nwDateStart = "";
              APP.nwDateEnd = "";
            }
          }
          this._commitFilterChange();
        });
      }

      const onDateInput = () => {
        const sv = sIn ? String(sIn.value || "").trim() : "";
        const ev = eIn ? String(eIn.value || "").trim() : "";
        if (!sv && !ev) return;
        const cur = this.getActiveData();
        let nextS = sv || cur.minDate || "";
        let nextE = ev || cur.maxDate || "";
        if (nextS && nextE && nextS > nextE) {
          const tmp = nextS;
          nextS = nextE;
          nextE = tmp;
          if (sIn) sIn.value = nextS;
          if (eIn) eIn.value = nextE;
        }
        APP.nwPeriodMode = "CUSTOM";
        APP.nwDateStart = nextS;
        APP.nwDateEnd = nextE;
        this._commitFilterChange();
      };
      if (sIn) sIn.addEventListener("change", onDateInput);
      if (eIn) eIn.addEventListener("change", onDateInput);

      if (acctBtn && pop) {
        acctBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const opening = pop.hidden;
          pop.hidden = !opening;
          acctBtn.setAttribute("aria-expanded", String(opening));
          if (opening) {
            this.renderAccountComboPopover();
            this.positionAccountPopover();
            if (searchIn) {
              searchIn.value = "";
              if (!APP.androidMode && (window.innerWidth || 1280) > 768) searchIn.focus();
            }
          }
        });
        pop.addEventListener("click", (e) => e.stopPropagation());
        document.addEventListener("click", () => this.closeAccountPopover());
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && !pop.hidden) this.closeAccountPopover();
        });
        window.addEventListener("resize", () => {
          if (!pop.hidden) this.positionAccountPopover();
        });
      }

      if (searchIn) {
        searchIn.addEventListener("input", () => this.renderAccountComboPopover());
      }
      if (allBtn) {
        allBtn.addEventListener("click", () => {
          const all = (APP.derived && APP.derived.allAccounts) || [];
          this._applyAccountSelectionSet(new Set(all.map((a) => a.id)), all);
        });
      }
      if (noneBtn) {
        noneBtn.addEventListener("click", () => {
          const all = (APP.derived && APP.derived.allAccounts) || [];
          this._applyAccountSelectionSet(new Set(), all);
        });
      }
      if (popResetBtn) {
        popResetBtn.addEventListener("click", () => {
          APP.nwAccountIds = null;
          this._commitFilterChange();
        });
      }
      if (doneBtn) {
        doneBtn.addEventListener("click", () => this.closeAccountPopover());
      }
      if (rstBtn) {
        rstBtn.addEventListener("click", () => this.resetFilters());
      }
      if (emptyRstBtn) {
        emptyRstBtn.addEventListener("click", () => this.resetFilters());
      }
    },

    draw() {
      if (!this.dc || APP.activeView !== "overview") return;
      this.dc.resize();
      const emptyEl = document.getElementById("nw-empty");
      const d = APP.derived;
      const nwd = this.getActiveData();
      this.syncFilterControls(nwd);
      const series = (nwd && nwd.series) || [];
      const activeAccounts = (nwd && nwd.accounts) || [];
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.nwFilterVersion || 0}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.lang || "en"}|${APP.nwMode}|${APP.nwScale}|${APP.showDrawdown ? 1 : 0}|${APP.showCashflow ? 1 : 0}|${APP.nwPeriodMode}|${APP.nwDateStart}|${APP.nwDateEnd}`;
      if (drawKey === this.lastDrawKey && series.length) return;
      if (!series.length) {
        this.lastDrawKey = "";
        this.dc.clearBase();
        this.dc.clearOverlay();
        this.geom = null;
        if (emptyEl) {
          emptyEl.hidden = false;
          const titleEl = emptyEl.querySelector(".empty-title");
          const descEl = emptyEl.querySelector(".empty-desc");
          const rstBtn = document.getElementById("nw-empty-reset-btn");
          const syncBtn = document.getElementById("empty-sync-btn");
          const demoBtn = document.getElementById("empty-demo-btn");
          const isCustomEmpty = Boolean(nwd.isCustomAccounts || nwd.isCustomPeriod);
          if (rstBtn) { rstBtn.hidden = !isCustomEmpty; rstBtn.textContent = nwTr("Reset Chart Filters"); }
          if (syncBtn) syncBtn.hidden = isCustomEmpty;
          if (demoBtn) demoBtn.hidden = isCustomEmpty;
          const txCnt = (d && (typeof d.txCount === "number" ? d.txCount : (d.transactions && d.transactions.length))) || 0;
          if (nwd.isCustomAccounts && activeAccounts.length === 0) {
            if (titleEl) titleEl.textContent = nwTr("No accounts selected for Net Worth Trajectory");
            if (descEl) descEl.textContent = nwTr("Select one or more accounts from the Accounts menu above to chart their combined balance trajectory.");
          } else if (nwd.isCustomPeriod) {
            if (titleEl) titleEl.textContent = nwTr("No Balance History in Selected Period");
            if (descEl) descEl.textContent = nwTr(`No balance snapshots exist between ${APP.nwDateStart || nwd.minDate || "--"} and ${APP.nwDateEnd || nwd.maxDate || "--"} for the selected accounts.`);
          } else if (txCnt > 0) {
            if (titleEl) titleEl.textContent = `No Balance History for ${nwd.scopeLabel}`;
            if (descEl) descEl.textContent = `${txCnt.toLocaleString("en-US")} activity transaction(s) are loaded from Empower/Activity CSV. Open Cash Flow or Trading & Orders to inspect them, or import an Empower Net Worth / Balances CSV to chart balance history.`;
          } else {
            if (titleEl) titleEl.textContent = nwTr("Connect Your Accounts & Exports");
            if (descEl) descEl.textContent = nwTr("Sync Fidelity, Charles Schwab, Citi, and Bank of America via SnapTrade OAuth, drop CSV/PDF statements, or load the sample portfolio to explore immediately.");
          }
        }
        this.updateLegend(-1);
        return;
      }
      if (emptyEl) emptyEl.hidden = true;
      if (!this.dc.w || !this.dc.h) return;
      this.lastDrawKey = drawKey;

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;
      this.dc.clearBase();

      const padL = 14;
      const axisR = 82;
      const padT = 14;
      const padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const availH = Math.max(100, H - padT - padB);

      const showDd = APP.showDrawdown && availH >= 200;
      const showCf = APP.showCashflow && availH >= 230;
      const gap = 8;
      let ddH = showDd ? Math.round(availH * 0.17) : 0;
      let cfH = showCf ? Math.round(availH * 0.17) : 0;
      const mainH = availH - ddH - cfH - (showDd ? gap : 0) - (showCf ? gap : 0);

      const mainTop = padT;
      const mainBot = mainTop + mainH;
      const ddTop = showDd ? mainBot + gap : 0;
      const ddBot = showDd ? ddTop + ddH : 0;
      const cfTop = showCf ? (showDd ? ddBot + gap : mainBot + gap) : 0;
      const cfBot = showCf ? cfTop + cfH : 0;

      const baseVal = Math.max(1, series[0].total || 1);
      const mode = APP.nwMode;
      const scale = APP.nwScale;

      // Determine Y bounds
      let yMin = Infinity;
      let yMax = -Infinity;
      const consider = (raw) => {
        const t = this._scaleTransform(raw, baseVal);
        if (Number.isFinite(t)) {
          if (t < yMin) yMin = t;
          if (t > yMax) yMax = t;
        }
      };

      for (const pt of series) {
        consider(pt.total);
        if (mode === "capital") consider(pt.investedCapital);
        if ((mode === "accounts" || mode === "tax" || mode === "institution") && scale === "linear") {
          consider(0);
        }
      }
      if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 100; }
      const yPad = Math.max(1e-4, (yMax - yMin) * 0.1);
      if (mode === "accounts" || mode === "tax" || mode === "institution") {
        if (scale === "linear") yMin = Math.min(0, yMin);
      } else {
        yMin -= yPad;
      }
      yMax += yPad;

      const valToY = (raw) => {
        const t = this._scaleTransform(raw, baseVal);
        const frac = (t - yMin) / Math.max(1e-9, yMax - yMin);
        return mainBot - frac * mainH;
      };

      const maxDd = nwd.maxDrawdown || null;
      this.geom = {
        W, H, padL, axisR, plotW, mainTop, mainBot, mainH,
        showDd, ddTop, ddBot, ddH,
        showCf, cfTop, cfBot, cfH,
        yMin, yMax, baseVal, series, accounts: activeAccounts, maxDrawdown: maxDd, valToY,
      };

      // 1. Grid lines (batched)
      const ticks = scale === "log"
        ? niceTicks(Math.pow(10, yMin), Math.pow(10, yMax), 5)
        : niceTicks(yMin, yMax, 5);

      ctx.save();
      ctx.beginPath();
      for (const tv of ticks) {
        const py = scale === "log" ? valToY(tv) : (mainBot - ((tv - yMin) / Math.max(1e-9, yMax - yMin)) * mainH);
        if (py < mainTop + 4 || py > mainBot - 4) continue;
        ctx.moveTo(padL, Math.round(py) + 0.5);
        ctx.lineTo(padL + plotW, Math.round(py) + 0.5);
      }
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.lineWidth = 1;
      ctx.stroke();

      // Right-axis labels for main pane
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 11px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) {
        const py = scale === "log" ? valToY(tv) : (mainBot - ((tv - yMin) / Math.max(1e-9, yMax - yMin)) * mainH);
        if (py < mainTop + 6 || py > mainBot - 6) continue;
        ctx.fillText(this._formatAxisVal(tv), padL + plotW + 8, py);
      }

      // Vertical date grid & X-axis labels
      const initStep = Math.max(1, Math.ceil(series.length / Math.max(3, Math.floor(plotW / 105))));
      const initTicks = [];
      for (let i = 0; i < series.length; i += initStep) initTicks.push(i);
      const initMonths = new Set(initTicks.map((ti) => series[ti].date.slice(0, 7)));
      const useShortDayLbl = (nwd.periodDays > 0 && nwd.periodDays <= 65)
        || series.length <= 20
        || (initTicks.length > 1 && initMonths.size < initTicks.length);
      const xStep = useShortDayLbl
        ? Math.max(1, Math.ceil(series.length / Math.max(3, Math.floor(plotW / 122))))
        : initStep;
      const tickIdxs = [];
      for (let i = 0; i < series.length; i += xStep) tickIdxs.push(i);
      ctx.beginPath();
      for (let k = 0; k < tickIdxs.length; k++) {
        const x = Math.round(this._idxToX(tickIdxs[k])) + 0.5;
        ctx.moveTo(x, mainTop);
        ctx.lineTo(x, showCf ? cfBot : (showDd ? ddBot : mainBot));
      }
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.stroke();

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "top";
      const xLblY = (showCf ? cfBot : (showDd ? ddBot : mainBot)) + 6;
      for (let k = 0; k < tickIdxs.length; k++) {
        const i = tickIdxs[k];
        const x = this._idxToX(i);
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        const xTxt = useShortDayLbl ? fmtShortDate(series[i].date) : fmtMonthLabel(series[i].date.slice(0, 7));
        ctx.fillText(xTxt, x, xLblY);
      }
      ctx.restore();

      // 2. Main Series Drawing (pixel-decimated vertices for constant-time Canvas draw on long histories)
      const plotIdxs = samplePlotIndices(series.length, Math.max(280, Math.round(plotW * 2)));
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, mainTop, plotW, mainH);
      ctx.clip();

      if ((mode === "accounts" || mode === "tax" || mode === "institution") && scale === "linear") {
        // Stacked Area Chart
        let stacks;
        if (mode === "accounts") {
          stacks = activeAccounts.map((a) => ({ key: a.id, color: a.color, get: (pt) => pt.byAccount[a.id] || 0 }));
        } else if (mode === "institution") {
          const instNames = Array.from(new Set(activeAccounts.map((a) => a.institution || "Other")))
            .filter((nm) => series.some((pt) => ((pt.byInstitution && pt.byInstitution[nm]) || 0) > 0.5))
            .sort((a, b) => ((series[series.length - 1].byInstitution?.[b] || 0) - (series[series.length - 1].byInstitution?.[a] || 0)));
          stacks = instNames.map((nm) => ({ key: nm, color: institutionColor(nm), get: (pt) => (pt.byInstitution && pt.byInstitution[nm]) || 0 }));
        } else {
          stacks = Object.keys(TAX_BUCKET_META)
            .filter((bk) => series.some((pt) => (pt.byTax[bk] || 0) > 0.5))
            .map((bk) => ({ key: bk, color: TAX_BUCKET_META[bk].color, get: (pt) => pt.byTax[bk] || 0 }));
        }

        const prevCum = new Array(plotIdxs.length).fill(0);
        for (const st of stacks) {
          const nextCum = new Array(plotIdxs.length);
          for (let k = 0; k < plotIdxs.length; k++) {
            nextCum[k] = prevCum[k] + Math.max(0, st.get(series[plotIdxs[k]]));
          }
          ctx.beginPath();
          for (let k = 0; k < plotIdxs.length; k++) {
            const x = this._idxToX(plotIdxs[k]);
            const y = valToY(nextCum[k]);
            if (k === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          for (let k = plotIdxs.length - 1; k >= 0; k--) {
            ctx.lineTo(this._idxToX(plotIdxs[k]), valToY(prevCum[k]));
          }
          ctx.closePath();
          ctx.fillStyle = st.color + "cc";
          ctx.fill();
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 1;
          ctx.stroke();
          for (let k = 0; k < plotIdxs.length; k++) prevCum[k] = nextCum[k];
        }
      } else if (mode === "capital") {
        // Net Worth vs Cumulative Invested Capital with shaded market appreciation spread
        ctx.beginPath();
        for (let k = 0; k < plotIdxs.length; k++) {
          const i = plotIdxs[k];
          const x = this._idxToX(i);
          const y = valToY(series[i].total);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        for (let k = plotIdxs.length - 1; k >= 0; k--) {
          const i = plotIdxs[k];
          ctx.lineTo(this._idxToX(i), valToY(series[i].investedCapital));
        }
        ctx.closePath();
        ctx.fillStyle = "rgba(8, 153, 129, 0.16)";
        ctx.fill();

        // Invested capital dashed slate line
        ctx.beginPath();
        for (let k = 0; k < plotIdxs.length; k++) {
          const i = plotIdxs[k];
          const x = this._idxToX(i);
          const y = valToY(series[i].investedCapital);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = "#475569";
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.setLineDash([]);

        // Net Worth line
        ctx.beginPath();
        for (let k = 0; k < plotIdxs.length; k++) {
          const i = plotIdxs[k];
          const x = this._idxToX(i);
          const y = valToY(series[i].total);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = CANVAS_COLORS.accent;
        ctx.lineWidth = 2.4;
        ctx.lineJoin = "round";
        ctx.stroke();
      } else {
        // Default: Crisp Area + Line Total Net Worth
        const grad = ctx.createLinearGradient(0, mainTop, 0, mainBot);
        grad.addColorStop(0, CANVAS_COLORS.accentFillTop);
        grad.addColorStop(1, CANVAS_COLORS.accentFillBot);

        ctx.beginPath();
        for (let k = 0; k < plotIdxs.length; k++) {
          const i = plotIdxs[k];
          const x = this._idxToX(i);
          const y = valToY(series[i].total);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineTo(this._idxToX(plotIdxs[plotIdxs.length - 1]), mainBot);
        ctx.lineTo(this._idxToX(plotIdxs[0]), mainBot);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.beginPath();
        for (let k = 0; k < plotIdxs.length; k++) {
          const i = plotIdxs[k];
          const x = this._idxToX(i);
          const y = valToY(series[i].total);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = CANVAS_COLORS.accent;
        ctx.lineWidth = 2.4;
        ctx.lineJoin = "round";
        ctx.stroke();

        // Point dots when series is moderate length
        if (series.length <= 40) {
          ctx.fillStyle = "#ffffff";
          ctx.strokeStyle = CANVAS_COLORS.accent;
          ctx.lineWidth = 1.6;
          for (let i = 0; i < series.length; i++) {
            const x = this._idxToX(i);
            const y = valToY(series[i].total);
            ctx.beginPath();
            ctx.arc(x, y, 2.7, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
          }
        }
      }
      ctx.restore();

      // Subtle Peak → Trough Max Drawdown markers on the main trajectory curve (Total / Capital modes)
      if (maxDd && maxDd.hasDrawdown && (mode === "total" || mode === "capital")) {
        const px = this._idxToX(maxDd.peakIdx);
        const py = valToY(maxDd.peakVal);
        const tx = this._idxToX(maxDd.troughIdx);
        const ty = valToY(maxDd.troughVal);
        ctx.save();
        ctx.beginPath();
        ctx.rect(padL, mainTop, plotW, mainH);
        ctx.clip();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "rgba(217, 45, 32, 0.55)";
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        ctx.moveTo(px, py);
        ctx.lineTo(tx, py);
        ctx.lineTo(tx, ty);
        ctx.stroke();
        ctx.setLineDash([]);

        // Peak marker
        ctx.beginPath();
        ctx.arc(px, py, 3.6, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.strokeStyle = "#475569";
        ctx.lineWidth = 1.8;
        ctx.stroke();

        // Trough marker (Max Drawdown point)
        ctx.beginPath();
        ctx.arc(tx, ty, 4.2, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.strokeStyle = CANVAS_COLORS.down;
        ctx.lineWidth = 2.2;
        ctx.stroke();
        ctx.restore();
      }

      // If Drawdown sub-pane is hidden/collapsed, render a compact Max DD pill inside top-left of main pane
      // so exported PNG snapshots and chart-only views always display the period's Max Drawdown.
      if (!showDd && maxDd && series.length >= 2) {
        const isDark = CANVAS_COLORS.bg === "#0f172a";
        const badgeTxt = maxDd.hasDrawdown
          ? `${nwTr("Max DD")}: ${fmtPct(maxDd.pct, { decimals: 1 })} (${fmtMoney(maxDd.amount, { signed: true, compact: true })})`
          : `${nwTr("Max DD")}: 0.0%`;
        ctx.save();
        ctx.font = `700 10.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const bw = ctx.measureText(badgeTxt).width + 14;
        const bh = 20;
        const bx = padL + 8;
        const by = mainTop + 8;
        drawRoundRect(ctx, bx, by, bw, bh, 999);
        ctx.fillStyle = maxDd.hasDrawdown
          ? (isDark ? "rgba(127, 29, 29, 0.50)" : "rgba(254, 242, 242, 0.92)")
          : (isDark ? "rgba(30, 41, 59, 0.85)" : "rgba(248, 250, 252, 0.90)");
        ctx.fill();
        ctx.strokeStyle = maxDd.hasDrawdown ? "rgba(217, 45, 32, 0.40)" : "rgba(148, 163, 184, 0.45)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = maxDd.hasDrawdown ? (isDark ? "#fca5a5" : CANVAS_COLORS.down) : CANVAS_COLORS.muted;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(badgeTxt, bx + 7, by + bh / 2 + 0.5);
        ctx.restore();
      }

      // Main pane border lines
      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, mainBot + 0.5);
      ctx.lineTo(padL + plotW, mainBot + 0.5);
      ctx.moveTo(padL + plotW + 0.5, mainTop);
      ctx.lineTo(padL + plotW + 0.5, showCf ? cfBot : (showDd ? ddBot : mainBot));
      ctx.stroke();

      // 3. Drawdown Sub-Pane
      if (showDd) {
        let minDd = -5;
        for (const pt of series) {
          if (pt.winDrawdownPct < minDd) minDd = pt.winDrawdownPct;
        }
        minDd = Math.floor(minDd * 1.15);
        const ddToY = (pct) => ddTop + 4 + ((0 - pct) / Math.max(1, 0 - minDd)) * (ddH - 8);

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(this._idxToX(0), ddToY(0));
        for (let i = 0; i < series.length; i++) {
          ctx.lineTo(this._idxToX(i), ddToY(series[i].winDrawdownPct));
        }
        ctx.lineTo(this._idxToX(series.length - 1), ddToY(0));
        ctx.closePath();
        ctx.fillStyle = CANVAS_COLORS.downFill;
        ctx.fill();

        ctx.beginPath();
        for (let i = 0; i < series.length; i++) {
          const x = this._idxToX(i);
          const y = ddToY(series[i].winDrawdownPct);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = CANVAS_COLORS.down;
        ctx.lineWidth = 1.4;
        ctx.stroke();

        // Highlight period Max Drawdown level & trough marker in Drawdown sub-pane
        if (maxDd && maxDd.hasDrawdown) {
          const mY = Math.round(ddToY(maxDd.pct)) + 0.5;
          const mX = this._idxToX(maxDd.troughIdx);
          ctx.setLineDash([3, 3]);
          ctx.strokeStyle = "rgba(217, 45, 32, 0.45)";
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(padL, mY);
          ctx.lineTo(padL + plotW, mY);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.beginPath();
          ctx.arc(mX, ddToY(maxDd.pct), 3.6, 0, Math.PI * 2);
          ctx.fillStyle = "#ffffff";
          ctx.fill();
          ctx.strokeStyle = CANVAS_COLORS.down;
          ctx.lineWidth = 2;
          ctx.stroke();
        }

        // Pane label, period Max Drawdown readout & right axis
        const ddTitle = nwTr("DRAWDOWN");
        ctx.font = `700 10px ${CANVAS_SANS_FONT}`;
        const ddTitleW = ctx.measureText(ddTitle).width;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(ddTitle, padL + 4, ddTop + 2);

        if (maxDd) {
          const isDark = CANVAS_COLORS.bg === "#0f172a";
          const ddStatTxt = maxDd.hasDrawdown
            ? (plotW >= 420
                ? `${nwTr("Max")}: ${fmtPct(maxDd.pct, { decimals: 1 })} (${fmtMoney(maxDd.amount, { signed: true, compact: true })}) • ${fmtShortDate(maxDd.peakDate)} → ${fmtShortDate(maxDd.troughDate)}`
                : `${nwTr("Max")}: ${fmtPct(maxDd.pct, { decimals: 1 })} (${fmtMoney(maxDd.amount, { signed: true, compact: true })})`)
            : `${nwTr("Max")}: 0.0%`;
          ctx.font = `700 10px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
          const statW = ctx.measureText(ddStatTxt).width;
          const statX = padL + 4 + ddTitleW + 8;
          if (statX + statW + 8 <= padL + plotW) {
            drawRoundRect(ctx, statX - 4, ddTop + 1, statW + 8, 13, 3);
            ctx.fillStyle = maxDd.hasDrawdown
              ? (isDark ? "rgba(127, 29, 29, 0.48)" : "rgba(254, 242, 242, 0.90)")
              : (isDark ? "rgba(30, 41, 59, 0.85)" : "rgba(248, 250, 252, 0.85)");
            ctx.fill();
            ctx.fillStyle = maxDd.hasDrawdown ? (isDark ? "#fca5a5" : CANVAS_COLORS.down) : CANVAS_COLORS.muted;
            ctx.fillText(ddStatTxt, statX, ddTop + 2);
          }
        }

        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.fillText("0%", padL + plotW + 8, ddTop + 3);
        ctx.fillText(`${minDd}%`, padL + plotW + 8, ddBot - 12);

        ctx.strokeStyle = CANVAS_COLORS.axis;
        ctx.beginPath();
        ctx.moveTo(padL, ddBot + 0.5);
        ctx.lineTo(padL + plotW, ddBot + 0.5);
        ctx.stroke();
        ctx.restore();
      }

      // 4. Monthly Net Cash Flow Sub-Pane
      if (showCf) {
        let maxAbs = 100;
        for (const pt of series) maxAbs = Math.max(maxAbs, Math.abs(pt.netFlow || 0));
        const zeroY = cfTop + cfH * 0.55;
        const barW = Math.max(3, Math.min(18, (plotW / Math.max(1, series.length)) * 0.56));

        ctx.save();
        ctx.strokeStyle = CANVAS_COLORS.grid;
        ctx.beginPath();
        ctx.moveTo(padL, Math.round(zeroY) + 0.5);
        ctx.lineTo(padL + plotW, Math.round(zeroY) + 0.5);
        ctx.stroke();

        for (let i = 0; i < series.length; i++) {
          const nf = series[i].netFlow || 0;
          if (Math.abs(nf) < 0.01) continue;
          const x = this._idxToX(i) - barW / 2;
          const bh = Math.max(2, (Math.abs(nf) / maxAbs) * (cfH * 0.44));
          ctx.fillStyle = nf >= 0 ? "rgba(8, 153, 129, 0.72)" : "rgba(217, 45, 32, 0.72)";
          if (nf >= 0) ctx.fillRect(x, zeroY - bh, barW, bh);
          else ctx.fillRect(x, zeroY, barW, bh);
        }

        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "700 10px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(nwTr("NET CASH FLOW"), padL + 4, cfTop + 2);
        ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.fillText(fmtMoney(maxAbs, { compact: true, signed: true }), padL + plotW + 8, cfTop + 2);
        ctx.textBaseline = "bottom";
        ctx.fillText("$0", padL + plotW + 8, cfBot - 2);

        ctx.strokeStyle = CANVAS_COLORS.axis;
        ctx.beginPath();
        ctx.moveTo(padL, cfBot + 0.5);
        ctx.lineTo(padL + plotW, cfBot + 0.5);
        ctx.stroke();
        ctx.restore();
      }

      // 5. Latest value right-axis badge on base canvas
      const lastPt = series[series.length - 1];
      const lastY = Math.max(mainTop + 12, Math.min(mainBot - 12, valToY(lastPt.total)));
      const lastLbl = scale === "pct"
        ? fmtPct(((lastPt.total - baseVal) / baseVal) * 100, { signed: true, decimals: 1 })
        : fmtMoney(lastPt.total, { compact: true });
      drawRightAxisPill(ctx, padL + plotW, lastY, axisR, lastLbl, CANVAS_COLORS.accent);

      this.drawOverlay();
      this.updateLegend(this.hoverIdx);
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const g = this.geom;
      if (!g || !g.series.length) return;
      const ctx = this.dc.octx;

      // 1. Drag-to-measure range band
      if (this.dragStartIdx >= 0 && this.dragEndIdx >= 0 && this.dragStartIdx !== this.dragEndIdx) {
        const i0 = Math.min(this.dragStartIdx, this.dragEndIdx);
        const i1 = Math.max(this.dragStartIdx, this.dragEndIdx);
        const x0 = this._idxToX(i0);
        const x1 = this._idxToX(i1);
        const p0 = g.series[i0];
        const p1 = g.series[i1];
        const delta = p1.total - p0.total;
        const pct = p0.total > 0 ? (delta / p0.total) * 100 : 0;
        const isUp = delta >= 0;

        ctx.save();
        ctx.fillStyle = isUp ? "rgba(8, 153, 129, 0.11)" : "rgba(217, 45, 32, 0.11)";
        ctx.fillRect(x0, g.mainTop, x1 - x0, g.mainH);
        ctx.strokeStyle = isUp ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([4, 3]);
        ctx.strokeRect(x0, g.mainTop, x1 - x0, g.mainH);
        ctx.setLineDash([]);

        const midX = (x0 + x1) / 2;
        const dragDd = this._computePeriodMaxDrawdown(g.series.slice(i0, i1 + 1));
        const ddPart = (dragDd && dragDd.hasDrawdown) ? `  •  ${nwTr("Max DD")} ${fmtPct(dragDd.pct, { decimals: 1 })}` : "";
        const label = `${fmtMoney(delta, { signed: true })} (${fmtPct(pct)})  •  ${fmtShortDate(p0.date)} → ${fmtShortDate(p1.date)}${ddPart}`;
        ctx.font = `700 11.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const tw = ctx.measureText(label).width;
        const pw = tw + 18;
        const px = Math.max(g.padL + 6, Math.min(g.padL + g.plotW - pw - 6, midX - pw / 2));
        const py = g.mainTop + 10;
        drawRoundRect(ctx, px, py, pw, 24, 5);
        ctx.fillStyle = isUp ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, px + pw / 2, py + 12.5);
        ctx.restore();
      }

      if (this.hoverIdx < 0 || this.hoverIdx >= g.series.length) return;
      const pt = g.series[this.hoverIdx];
      const cx = this._idxToX(this.hoverIdx);
      const cy = Math.max(g.mainTop, Math.min(g.mainBot, g.valToY(pt.total)));
      const botY = g.showCf ? g.cfBot : (g.showDd ? g.ddBot : g.mainBot);

      ctx.save();
      // Dashed vertical & horizontal crosshair
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, g.mainTop);
      ctx.lineTo(Math.round(cx) + 0.5, botY);
      ctx.moveTo(g.padL, Math.round(cy) + 0.5);
      ctx.lineTo(g.padL + g.plotW, Math.round(cy) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);

      // Snapped point ring
      ctx.beginPath();
      ctx.arc(cx, cy, 5, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.lineWidth = 2.5;
      ctx.strokeStyle = CANVAS_COLORS.accent;
      ctx.stroke();

      // 1.5x Right-axis value pill & bottom date pill
      const pillVal = APP.nwScale === "pct"
        ? fmtPct(((pt.total - g.baseVal) / g.baseVal) * 100, { signed: true, decimals: 1 })
        : fmtMoney(pt.total, { compact: true });
      drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, pillVal, "#0f172a");
      drawBottomAxisPill(ctx, cx, botY, g.W, fmtShortDate(pt.date));

      // Floating breakdown card
      const rows = [
        { k: "Net Worth", v: fmtMoney(pt.total), color: CANVAS_COLORS.accent },
      ];
      if (pt.dayChange !== null && pt.dayChange !== undefined) {
        const dcColor = pt.dayChange > 0 ? CANVAS_COLORS.up : (pt.dayChange < 0 ? CANVAS_COLORS.down : CANVAS_COLORS.muted);
        rows.push({
          k: "Daily Change",
          v: `${fmtMoney(pt.dayChange, { signed: true })} (${fmtPct(pt.dayChangePct)})`,
          vColor: dcColor,
        });
      }
      if (APP.nwMode === "capital") {
        rows.push({ k: "Invested Capital", v: fmtMoney(pt.investedCapital), color: "#475569" });
        rows.push({ k: "Market Gain", v: fmtMoney(pt.marketGain, { signed: true }), vColor: pt.marketGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down });
      } else if (APP.nwMode === "institution") {
        for (const [nm, v] of Object.entries(pt.byInstitution || {}).sort((a, b) => b[1] - a[1]).slice(0, 7)) {
          if (Math.abs(v) > 1) rows.push({ k: nm, v: fmtMoney(v), color: institutionColor(nm) });
        }
      } else if (APP.nwMode === "accounts") {
        for (const a of (g.accounts || []).slice(0, 6)) {
          rows.push({ k: fmtAccountName(a), v: fmtMoney(pt.byAccount[a.id] || 0), color: a.color });
        }
      } else if (APP.nwMode === "tax") {
        for (const [bk, meta] of Object.entries(TAX_BUCKET_META)) {
          const v = pt.byTax[bk] || 0;
          if (v > 1) rows.push({ k: meta.short, v: fmtMoney(v), color: meta.color });
        }
      } else {
        rows.push({ k: "Drawdown", v: fmtPct(pt.winDrawdownPct, { signed: true }), vColor: pt.winDrawdownPct < 0 ? CANVAS_COLORS.down : CANVAS_COLORS.up });
        if (Math.abs(pt.netFlow) > 0.01) {
          rows.push({ k: "Month Net Flow", v: fmtMoney(pt.netFlow, { signed: true }), vColor: pt.netFlow >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down });
        }
      }
      drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.mainBot, fmtShortDate(pt.date), rows);
      ctx.restore();
    },

    updateLegend(idx) {
      const bar = document.getElementById("nw-legend-bar");
      if (!bar) return;
      clearEl(bar);
      const nwd = this.getActiveData();
      const series = (nwd && nwd.series) || [];
      const activeAccounts = (nwd && nwd.accounts) || [];
      if (!series.length) {
        const msg = nwd.isCustomAccounts && !activeAccounts.length
          ? nwTr("No accounts selected for Net Worth Trajectory")
          : (nwd.isCustomPeriod
              ? nwTr("No Balance History in Selected Period")
              : nwTr("No historical balance data yet — sync connected accounts via SnapTrade or import CSV/PDF statements."));
        bar.appendChild(el("span", { class: "muted", text: msg }));
        return;
      }
      const pt = (idx >= 0 && idx < series.length) ? series[idx] : series[series.length - 1];
      bar.appendChild(el("span", { class: "lg-item" }, [
        el("span", { class: "lg-k", text: fmtShortDate(pt.date) }),
      ]));
      bar.appendChild(el("span", { class: "lg-item" }, [
        el("span", { class: "lg-swatch", style: { background: CANVAS_COLORS.accent } }),
        el("span", { class: "lg-k", text: nwTr("Net Worth") }),
        el("span", { class: "lg-v", text: fmtMoney(pt.total) }),
      ]));
      if (APP.nwMode === "capital") {
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-swatch", style: { background: "#475569" } }),
          el("span", { class: "lg-k", text: nwTr("Invested") }),
          el("span", { class: "lg-v", text: fmtMoney(pt.investedCapital) }),
        ]));
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-swatch", style: { background: CANVAS_COLORS.up } }),
          el("span", { class: "lg-k", text: nwTr("Market Gain") }),
          el("span", { class: `lg-v ${pt.marketGain >= 0 ? "pos" : "neg"}`, text: fmtMoney(pt.marketGain, { signed: true }) }),
        ]));
      } else if (APP.nwMode === "institution") {
        for (const [nm, v] of Object.entries(pt.byInstitution || {}).sort((a, b) => b[1] - a[1]).slice(0, 7)) {
          if (Math.abs(v) > 1) {
            bar.appendChild(el("span", { class: "lg-item" }, [
              el("span", { class: "lg-swatch", style: { background: institutionColor(nm) } }),
              el("span", { class: "lg-k", text: institutionShort(nm) }),
              el("span", { class: "lg-v", text: fmtMoney(v, { compact: true }) }),
            ]));
          }
        }
      } else if (APP.nwMode === "accounts") {
        for (const a of activeAccounts.slice(0, 6)) {
          bar.appendChild(el("span", { class: "lg-item" }, [
            el("span", { class: "lg-swatch", style: { background: a.color } }),
            el("span", { class: "lg-k", text: fmtAccountName(a) }),
            el("span", { class: "lg-v", text: fmtMoney(pt.byAccount[a.id] || 0, { compact: true }) }),
          ]));
        }
      } else if (APP.nwMode === "tax") {
        for (const [bk, meta] of Object.entries(TAX_BUCKET_META)) {
          const v = pt.byTax[bk] || 0;
          if (v > 1) {
            bar.appendChild(el("span", { class: "lg-item" }, [
              el("span", { class: "lg-swatch", style: { background: meta.color } }),
              el("span", { class: "lg-k", text: nwTr(meta.short) }),
              el("span", { class: "lg-v", text: fmtMoney(v, { compact: true }) }),
            ]));
          }
        }
      } else {
        if (pt.dayChange !== null && pt.dayChange !== undefined) {
          const dcCls = pt.dayChange > 0 ? "pos" : (pt.dayChange < 0 ? "neg" : "");
          bar.appendChild(el("span", { class: "lg-item" }, [
            el("span", { class: "lg-k", text: nwTr("Daily Change") }),
            el("span", { class: `lg-v ${dcCls}`, text: `${fmtMoney(pt.dayChange, { signed: true })} (${fmtPct(pt.dayChangePct)})` }),
          ]));
        }
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-k", text: nwTr("Drawdown") }),
          el("span", { class: `lg-v ${pt.winDrawdownPct < 0 ? "neg" : ""}`, text: fmtPct(pt.winDrawdownPct, { signed: true }) }),
        ]));
        if (nwd.maxDrawdown) {
          const md = nwd.maxDrawdown;
          bar.appendChild(el("span", { class: "lg-item" }, [
            el("span", { class: "lg-k", text: nwTr("Max DD") }),
            el("span", {
              class: `lg-v ${md.hasDrawdown ? "neg" : ""}`,
              text: md.hasDrawdown
                ? `${fmtPct(md.pct, { decimals: 1 })} (${fmtMoney(md.amount, { signed: true, compact: true })})`
                : "0.0%",
            }),
          ]));
        }
      }
    },
  };
