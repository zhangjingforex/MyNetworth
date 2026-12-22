  // --- Spending & Income View Controller (Bank of America, Citi, Cards & Bank Accounts) ---
  let spendSearchTimer = null;
  let spendScrollBound = false;
  let spendCurrentTotal = 0;
  let spendInstCacheKey = "";
  let spendInstCacheData = null;

  // Return spendingIncome filtered to APP.spendInstFilter (if active) using cached kernel data
  function getFilteredSpendingData() {
    const d = APP.derived;
    if (!d || !d.spendingIncome) return null;
    const base = d.spendingIncome;
    const instFilter = APP.spendInstFilter || "";
    if (!instFilter) return base;

    const ck = `${APP.derivedVersion}|${instFilter}`;
    if (ck === spendInstCacheKey && spendInstCacheData) return spendInstCacheData;

    // Fast re-aggregation over only the already-filtered bank/card indices for this institution
    const txs = APP.vault.transactions || [];
    const acctMap = d.accountById || {};
    const target = normalizeInstitutionName(instFilter, instFilter);
    const monthlyMap = new Map();
    const catMap = new Map();
    const merchMap = new Map();
    const spendRows = [];
    const xferRows = [];
    let totalIncome = 0, grossSpend = 0, totalRefunds = 0;

    const ensureMo = (ym) => {
      let m = monthlyMap.get(ym);
      if (!m) {
        m = { month: ym, income: 0, spending: 0, refunds: 0, byCategory: {}, byInstitution: {} };
        monthlyMap.set(ym, m);
      }
      return m;
    };

    const sIdx = base.spendRowIndices || [];
    for (let i = 0; i < sIdx.length; i++) {
      const ti = sIdx[i];
      const tx = txs[ti];
      if (!tx) continue;
      const acct = acctMap[tx.accountId];
      if (!acct || acct.institution !== target) continue;
      const cls = MAIN_KERNEL.classifySpendRole(tx, acct);
      const ym = (tx.date || "").slice(0, 7);
      if (!ym) continue;
      const mo = ensureMo(ym);
      const absAmt = Math.abs(Number(tx.amount || 0));
      spendRows.push(ti);

      if (cls.role === "income") {
        totalIncome += absAmt;
        mo.income += absAmt;
      } else if (cls.role === "spending") {
        grossSpend += absAmt;
        mo.spending += absAmt;
        mo.byCategory[cls.category] = (mo.byCategory[cls.category] || 0) + absAmt;
        mo.byInstitution[target] = (mo.byInstitution[target] || 0) + absAmt;
        const c = catMap.get(cls.category) || { category: cls.category, amount: 0, count: 0 };
        c.amount += absAmt; c.count++;
        catMap.set(cls.category, c);
        const mk = cls.merchant.toLowerCase();
        const mr = merchMap.get(mk) || { merchant: cls.merchant, category: cls.category, amount: 0, count: 0 };
        mr.amount += absAmt; mr.count++;
        merchMap.set(mk, mr);
      } else if (cls.role === "refund") {
        totalRefunds += absAmt;
        mo.refunds += absAmt;
        const c = catMap.get(cls.category);
        if (c) c.amount = Math.max(0, c.amount - absAmt);
        if (mo.byCategory[cls.category]) mo.byCategory[cls.category] = Math.max(0, mo.byCategory[cls.category] - absAmt);
      }
    }

    const tIdx = base.transferRowIndices || [];
    for (let i = 0; i < tIdx.length; i++) {
      const ti = tIdx[i];
      const tx = txs[ti];
      const acct = tx && acctMap[tx.accountId];
      if (acct && acct.institution === target) xferRows.push(ti);
    }

    const netSpend = Math.max(0, grossSpend - totalRefunds);
    const netSav = totalIncome - netSpend;
    const monthly = Array.from(monthlyMap.values())
      .sort((a, b) => a.month.localeCompare(b.month))
      .map((m) => {
        const ns = Math.max(0, m.spending - m.refunds);
        const sv = m.income - ns;
        return {
          month: m.month,
          income: +m.income.toFixed(2),
          spending: +ns.toFixed(2),
          refunds: +m.refunds.toFixed(2),
          netSavings: +sv.toFixed(2),
          savingsRate: m.income > 0 ? +((sv / m.income) * 100).toFixed(1) : null,
          byCategory: m.byCategory,
          byInstitution: m.byInstitution,
        };
      });

    const catTot = Array.from(catMap.values()).reduce((s, c) => s + Math.max(0, c.amount), 0) || 1;
    const byCategory = Array.from(catMap.values())
      .filter((c) => c.amount > 0.01)
      .sort((a, b) => b.amount - a.amount)
      .map((c) => ({
        key: c.category, label: c.category, value: +c.amount.toFixed(2), count: c.count,
        pct: +((c.amount / catTot) * 100).toFixed(1), color: spendingCategoryColor(c.category),
      }));

    const topMerchants = Array.from(merchMap.values())
      .filter((m) => m.amount > 0.01)
      .sort((a, b) => b.amount - a.amount)
      .slice(0, 12)
      .map((m) => ({
        merchant: m.merchant, category: m.category, color: spendingCategoryColor(m.category),
        amount: +m.amount.toFixed(2), count: m.count, avgAmount: +(m.amount / Math.max(1, m.count)).toFixed(2),
      }));

    const activeMonths = Math.max(1, monthly.length);
    spendInstCacheKey = ck;
    spendInstCacheData = {
      summary: {
        totalIncome: +totalIncome.toFixed(2),
        totalSpending: +netSpend.toFixed(2),
        grossSpending: +grossSpend.toFixed(2),
        totalRefunds: +totalRefunds.toFixed(2),
        netSavings: +netSav.toFixed(2),
        savingsRate: totalIncome > 0 ? +((netSav / totalIncome) * 100).toFixed(1) : null,
        avgMonthlySpend: +(netSpend / activeMonths).toFixed(2),
        avgMonthlyIncome: +(totalIncome / activeMonths).toFixed(2),
        txCount: spendRows.length,
        excludedTransfersCount: xferRows.length,
        activeMonths: monthly.length,
      },
      bankInstitutions: base.bankInstitutions,
      monthly,
      byCategory,
      byInstitution: base.byInstitution.filter((r) => r.institution === target),
      topMerchants,
      spendRowIndices: Int32Array.from(spendRows),
      transferRowIndices: Int32Array.from(xferRows),
    };
    return spendInstCacheData;
  }

  function initSpendingView() {
    document.querySelectorAll("#spend-mode-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.spendMode = btn.dataset.mode;
        document.querySelectorAll("#spend-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        spendingChart.draw();
      });
    });

    document.querySelectorAll("#spend-type-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.spendTypeFilter = btn.dataset.stype;
        APP.spendLimit = 150;
        document.querySelectorAll("#spend-type-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderSpendingLedger();
      });
    });

    const catSel = document.getElementById("spend-cat-sel");
    if (catSel) {
      catSel.addEventListener("change", () => {
        APP.spendCategory = catSel.value;
        APP.spendLimit = 150;
        renderSpendingLedger();
      });
    }

    const searchIn = document.getElementById("spend-search");
    if (searchIn) {
      searchIn.addEventListener("input", () => {
        if (spendSearchTimer) clearTimeout(spendSearchTimer);
        spendSearchTimer = setTimeout(() => {
          spendSearchTimer = null;
          APP.spendSearch = searchIn.value.trim().toLowerCase();
          APP.spendLimit = 150;
          renderSpendingLedger();
        }, 120);
      });
    }

    const tbl = document.getElementById("spend-table");
    const scroller = tbl && tbl.closest(".table-wrap");
    if (scroller && !spendScrollBound) {
      spendScrollBound = true;
      scroller.addEventListener("scroll", () => {
        if (APP.activeView !== "spending") return;
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 180) {
          if ((APP.spendLimit || 150) < spendCurrentTotal) {
            APP.spendLimit = (APP.spendLimit || 150) + 200;
            renderSpendingLedger();
          }
        }
      }, { passive: true });
    }
  }

  function renderSpendingView() {
    const d = APP.derived;
    if (!d || !d.spendingIncome) return;

    // Reset stale institution sub-filter if no longer in scope
    const instList = d.spendingIncome.bankInstitutions || [];
    if (APP.spendInstFilter && !instList.some((b) => b.name === APP.spendInstFilter)) {
      APP.spendInstFilter = "";
    }

    // 1. Institution quick-filter pills + pending-sync notice for institutions like Bank of America
    const instBar = document.getElementById("spend-inst-bar");
    const noticeBar = document.getElementById("spend-sync-notice");
    if (instBar) {
      clearEl(instBar);
      const mkPill = (val, label, dotColor, subCount) => el("button", {
        type: "button",
        class: `spend-inst-pill${(APP.spendInstFilter || "") === val ? " active" : ""}`,
        onClick: () => {
          APP.spendInstFilter = val;
          APP.spendLimit = 150;
          spendingChart.lastDrawKey = "";
          spendDonutChart.lastDrawKey = "";
          renderSpendingView();
          requestAnimationFrame(() => {
            spendingChart.draw();
            spendDonutChart.draw();
          });
        },
      }, [
        dotColor ? el("span", { class: "rail-inst-dot", style: { background: dotColor } }) : null,
        el("span", { text: label }),
        subCount !== null ? el("span", { class: "spend-pill-cnt", text: subCount }) : null,
      ]);

      instBar.appendChild(mkPill("", "All Banks & Cards", null, String(d.spendingIncome.summary.txCount)));
      for (const b of instList) {
        instBar.appendChild(mkPill(b.name, b.name, b.color, String(b.txCount)));
      }
    }

    if (noticeBar) {
      const zeroTxInsts = instList.filter((b) => b.txCount === 0);
      if (zeroTxInsts.length) {
        clearEl(noticeBar);
        const names = zeroTxInsts.map((b) => b.name).join(", ");
        noticeBar.hidden = false;
        noticeBar.appendChild(el("span", {
          text: `${names}: balances synced, 0 transactions returned by SnapTrade yet. Drop a native Bank of America / Citi CSV or Empower CSV to populate spending & income.`,
        }));
        noticeBar.appendChild(el("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          text: "Import Bank / Empower CSV",
          onClick: () => {
            APP.syncModalTab = "files";
            openModal("sync-modal");
          },
        }));
      } else {
        noticeBar.hidden = true;
      }
    }

    const si = getFilteredSpendingData();
    if (!si) return;
    const s = si.summary;

    // 2. Summary stats strip
    const strip = document.getElementById("spend-summary-strip");
    if (strip) {
      clearEl(strip);
      const addStat = (k, v, cls = "") => {
        strip.appendChild(el("span", { class: "mini-stat" }, [
          el("span", { class: "mini-stat-k", text: k }),
          el("span", { class: `mini-stat-v ${cls}`, text: v }),
        ]));
      };
      addStat("Income", fmtMoney(s.totalIncome, { compact: true }), "pos");
      addStat("Spending", fmtMoney(s.totalSpending, { compact: true }), "neg");
      addStat("Net Savings", fmtMoney(s.netSavings, { compact: true, signed: true }), s.netSavings >= 0 ? "pos" : "neg");
      addStat("Savings Rate", s.savingsRate !== null ? `${s.savingsRate.toFixed(1)}%` : "--", s.savingsRate !== null && s.savingsRate >= 0 ? "pos" : "neg");
      addStat("Avg/Mo Spend", fmtMoney(s.avgMonthlySpend, { compact: true }));
    }

    // 3. Spending by Category interactive legend
    const catLegend = document.getElementById("spend-cat-legend");
    if (catLegend) {
      clearEl(catLegend);
      const cats = si.byCategory || [];
      if (!cats.length) {
        catLegend.appendChild(el("div", { class: "muted", text: "No categorized spending transactions in this filter." }));
      } else {
        for (const it of cats) {
          const isAct = APP.spendCategory === it.key;
          const row = el("div", {
            class: `alloc-row${isAct ? " hovered" : ""}`,
            dataset: { key: it.key },
            onMouseenter: () => { row.classList.add("hovered"); spendDonutChart.setExternalHover(it.key); },
            onMouseleave: () => { if (APP.spendCategory !== it.key) row.classList.remove("hovered"); spendDonutChart.setExternalHover(null); },
            onClick: () => {
              APP.spendCategory = APP.spendCategory === it.key ? "" : it.key;
              APP.spendLimit = 150;
              const sel = document.getElementById("spend-cat-sel");
              if (sel) sel.value = APP.spendCategory;
              renderSpendingView();
            },
          }, [
            el("span", { class: "alloc-dot", style: { background: it.color } }),
            el("span", { class: "alloc-name", text: it.label }),
            el("span", { class: "alloc-val", text: fmtMoney(it.value, { compact: true }) }),
            el("span", { class: "alloc-pct", text: `${it.pct.toFixed(1)}%` }),
          ]);
          catLegend.appendChild(row);
        }
      }
    }

    // 4. Top Merchants & Payees breakdown
    const merchHost = document.getElementById("spend-merchants-list");
    const merchMeta = document.getElementById("spend-merch-meta");
    if (merchHost) {
      clearEl(merchHost);
      const list = si.topMerchants || [];
      if (merchMeta) merchMeta.textContent = s.excludedTransfersCount > 0
        ? `${s.excludedTransfersCount.toLocaleString("en-US")} transfers/card payments excluded`
        : `${list.length} payees`;
      if (!list.length) {
        merchHost.appendChild(el("div", { class: "muted", text: "No merchant spending rows yet." }));
      } else {
        const maxAmt = Math.max(1, list[0].amount || 1);
        for (const m of list.slice(0, 8)) {
          const row = el("div", {
            class: "spend-merch-row clickable-row",
            title: `Click to filter transactions for ${m.merchant}`,
            onClick: () => {
              const inp = document.getElementById("spend-search");
              APP.spendSearch = m.merchant.toLowerCase().replace(/…$/, "");
              if (inp) inp.value = m.merchant.replace(/…$/, "");
              APP.spendLimit = 150;
              renderSpendingLedger();
            },
          }, [
            el("div", { class: "mover-bar-wrap" }, [
              el("div", { class: "mover-desc", text: `${m.merchant} • ${m.category} (${m.count}×)` }),
              el("div", { class: "mover-bar-track" }, [
                el("div", { class: "mover-bar-fill", style: { width: `${Math.min(100, (m.amount / maxAmt) * 100)}%`, background: m.color } }),
              ]),
            ]),
            el("div", { class: "mover-val neg", text: fmtMoney(m.amount, { compact: true }) }),
          ]);
          merchHost.appendChild(row);
        }
      }
    }

    // 5. Populate category filter dropdown & render paginated ledger
    const catSel = document.getElementById("spend-cat-sel");
    if (catSel) {
      const cats = (si.byCategory || []).map((c) => c.key);
      const prev = APP.spendCategory;
      clearEl(catSel);
      catSel.appendChild(el("option", { value: "", text: "All Categories" }));
      for (const c of cats) catSel.appendChild(el("option", { value: c, text: c }));
      catSel.value = cats.includes(prev) ? prev : "";
      APP.spendCategory = catSel.value;
    }

    renderSpendingLedger();
  }

  function renderSpendingLedger() {
    const tbody = document.getElementById("spend-tbody");
    const pill = document.getElementById("spend-count-pill");
    const si = getFilteredSpendingData();
    if (!tbody || !si || !APP.derived) return;

    const allTxs = APP.vault.transactions || [];
    const acctMap = APP.derived.accountById || {};
    const typeFilter = APP.spendTypeFilter || "all";
    const srcIndices = typeFilter === "transfers" ? (si.transferRowIndices || []) : (si.spendRowIndices || []);
    const q = APP.spendSearch || "";
    const catFilter = APP.spendCategory || "";
    const limit = APP.spendLimit || 150;

    const pageRows = [];
    let totalMatches = 0;

    for (let i = 0; i < srcIndices.length; i++) {
      const tx = allTxs[srcIndices[i]];
      if (!tx) continue;
      const acct = acctMap[tx.accountId];
      const cls = MAIN_KERNEL.classifySpendRole(tx, acct);
      if (typeFilter === "spending" && cls.role !== "spending" && cls.role !== "refund") continue;
      if (typeFilter === "income" && cls.role !== "income") continue;
      if (catFilter && cls.category !== catFilter) continue;
      if (q) {
        const hay = `${cls.merchant} ${cls.category} ${tx.action || ""} ${tx.accountName || ""} ${(acct && acct.institution) || ""}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      totalMatches++;
      if (pageRows.length < limit) pageRows.push({ tx, acct, cls });
    }

    spendCurrentTotal = totalMatches;
    if (pill) pill.textContent = totalMatches.toLocaleString("en-US");
    clearEl(tbody);

    if (!totalMatches) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: 6, class: "table-empty-cell", text: "No spending or income rows match your current filter." }),
      ]));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const { tx, acct, cls } of pageRows) {
      const instName = (acct && acct.institution) || "Bank";
      const roleCls = cls.role === "income" ? "income" : (cls.role === "refund" ? "buy" : (cls.role === "transfer" ? "" : "outflow"));
      const roleLbl = cls.role === "income" ? "Income" : (cls.role === "refund" ? "Refund" : (cls.role === "transfer" ? "Transfer" : "Spending"));
      const amtNum = Number(tx.amount || 0);
      const amtCls = cls.role === "income" || cls.role === "refund" ? "pos" : (cls.role === "transfer" ? "muted" : "neg");

      frag.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: tx.date }),
        el("td", { title: `${instName} — ${tx.accountName}` }, [
          el("span", { class: "rail-inst-dot", style: { background: institutionColor(instName), marginRight: "5px" } }),
          document.createTextNode(`${institutionShort(instName)} • ${tx.accountName}`),
        ]),
        el("td", { text: cls.merchant, title: tx.description || tx.action }),
        el("td", {}, [
          el("span", {
            class: "cat-badge",
            style: { borderColor: (cls.role === "spending" ? spendingCategoryColor(cls.category) : "#089981") + "66" },
            text: cls.category,
          }),
        ]),
        el("td", {}, [el("span", { class: `cat-badge ${roleCls}`, text: roleLbl })]),
        el("td", { class: `num ${amtCls}`, style: { fontWeight: "700" }, text: fmtMoney(amtNum, { signed: true }) }),
      ]));
    }

    if (totalMatches > limit) {
      const rem = totalMatches - limit;
      frag.appendChild(el("tr", {}, [
        el("td", { colspan: 6, style: { textAlign: "center", padding: "10px" } }, [
          el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit.toLocaleString("en-US")} of ${totalMatches.toLocaleString("en-US")} rows (scroll down to load more)` }),
          el("button", {
            type: "button",
            class: "btn-secondary btn-sm",
            text: `Load ${Math.min(250, rem).toLocaleString("en-US")} More`,
            onClick: () => {
              APP.spendLimit = limit + 250;
              renderSpendingLedger();
            },
          }),
        ]),
      ]));
    }
    tbody.appendChild(frag);
  }
