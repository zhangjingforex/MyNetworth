  // --- Spending & Income View Controller (Bank of America, Citi, Cards & Bank Accounts) ---
  let spendSearchTimer = null;
  let spendScrollBound = false;
  let spendCurrentTotal = 0;
  let spendInstCacheKey = "";
  let spendInstCacheData = null;
  let spendIntelCacheKey = "";
  let spendIntelCacheData = null;
  let spendCatEditCtx = null; // { tx, acct, cls } currently open in #spend-cat-modal

  const SPEND_ACCT_LS_KEY = "mynetworth_spend_accts_v1";

  function getActiveSpendCategoryConfig() {
    return MAIN_KERNEL.makeSpendCategoryConfig({
      spendingCategoryOverrides: APP.spendCategoryOverrides || {},
      spendingCategoryRules: APP.spendCategoryRules || [],
    });
  }

  function getAllAvailableCustomSpendCategories() {
    const std = new Set([...SPENDING_CATEGORIES, ...INCOME_CATEGORIES, TRANSFER_CATEGORY]);
    const custom = new Set();
    for (const v of Object.values(APP.spendCategoryOverrides || {})) {
      const s = String(v || "").trim();
      if (s && !std.has(s)) custom.add(s);
    }
    for (const r of (APP.spendCategoryRules || [])) {
      const s = String((r && r.category) || "").trim();
      if (s && !std.has(s)) custom.add(s);
    }
    return Array.from(custom).sort((a, b) => a.localeCompare(b));
  }

  function findSimilarTransactionsForPattern(pattern) {
    const pat = MAIN_KERNEL.normalizeCategoryRulePattern(pattern);
    if (pat.length < 2) return [];
    const txs = (APP.vault && APP.vault.transactions) || [];
    const acctMap = (APP.derived && APP.derived.accountById) || {};
    const catCfg = getActiveSpendCategoryConfig();
    const compiled = MAIN_KERNEL.compileCategoryRules([{ pattern: pat, category: "_probe" }]);
    const re = compiled.length ? compiled[0].re : null;
    const matches = [];
    for (let i = 0; i < txs.length; i++) {
      const tx = txs[i];
      if (!tx) continue;
      const acct = acctMap[tx.accountId];
      const cls = MAIN_KERNEL.classifySpendRole(tx, acct, catCfg);
      if (cls.role === "ignore") continue;
      if (MAIN_KERNEL.txMatchesRulePattern(tx, pat, re)) {
        matches.push({ tx, acct, cls });
      }
    }
    matches.sort((a, b) => String(b.tx.date || "").localeCompare(String(a.tx.date || "")));
    return matches;
  }

  function commitSpendCategoryChanges() {
    APP.vault.settings = Object.assign({}, APP.vault.settings, {
      spendingCategoryOverrides: Object.assign({}, APP.spendCategoryOverrides || {}),
      spendingCategoryRules: (APP.spendCategoryRules || []).map((r) => Object.assign({}, r)),
    });
    spendInstCacheKey = "";
    spendInstCacheData = null;
    spendIntelCacheKey = "";
    spendIntelCacheData = null;
    spendingChart.lastDrawKey = "";
    spendDonutChart.lastDrawKey = "";
    if (typeof persistVault === "function") {
      persistVault({ replaceFull: false, settingsOnly: true });
    } else if (typeof scheduleSettingsSave === "function") {
      scheduleSettingsSave();
    }
    notify("update");
  }

  function getSpendAccountsByInstitution(base) {
    const map = new Map();
    const list = (base && base.bankAccounts) || [];
    for (let i = 0; i < list.length; i++) {
      const a = list[i];
      let arr = map.get(a.institution);
      if (!arr) { arr = []; map.set(a.institution, arr); }
      arr.push(a);
    }
    return map;
  }

  function hasInstCustomSelection(instName) {
    const sel = APP.spendAcctSelection || {};
    return Object.prototype.hasOwnProperty.call(sel, instName) && Array.isArray(sel[instName]);
  }

  function getSelectedSetForInst(instName, instAccts) {
    const validIds = new Set((instAccts || []).map((a) => a.id));
    if (!hasInstCustomSelection(instName)) return validIds;
    const chosen = new Set();
    const arr = APP.spendAcctSelection[instName] || [];
    for (let i = 0; i < arr.length; i++) {
      if (validIds.has(arr[i])) chosen.add(arr[i]);
    }
    return chosen;
  }

  function persistSpendSelectionNow() {
    APP.spendAcctSelectionVersion = (APP.spendAcctSelectionVersion || 0) + 1;
    spendInstCacheKey = "";
    spendInstCacheData = null;
    spendIntelCacheKey = "";
    spendIntelCacheData = null;
    APP.spendLimit = 150;
    try {
      localStorage.setItem(SPEND_ACCT_LS_KEY, JSON.stringify(APP.spendAcctSelection || {}));
    } catch (_) {}
    if (typeof persistVault === "function") {
      persistVault({ replaceFull: false, settingsOnly: true });
    } else if (typeof scheduleSettingsSave === "function") {
      scheduleSettingsSave();
    }
    spendingChart.lastDrawKey = "";
    spendDonutChart.lastDrawKey = "";
    renderSpendingView();
    requestAnimationFrame(() => {
      spendingChart.draw();
      spendDonutChart.draw();
    });
  }

  function toggleSpendAccount(instName, acctId, instAccts) {
    const next = getSelectedSetForInst(instName, instAccts);
    if (next.has(acctId)) next.delete(acctId);
    else next.add(acctId);
    if (!APP.spendAcctSelection || typeof APP.spendAcctSelection !== "object") {
      APP.spendAcctSelection = {};
    }
    if (next.size === instAccts.length) {
      delete APP.spendAcctSelection[instName];
    } else {
      APP.spendAcctSelection[instName] = Array.from(next);
    }
    persistSpendSelectionNow();
  }

  function setSpendInstAccounts(instName, mode, instAccts) {
    if (!APP.spendAcctSelection || typeof APP.spendAcctSelection !== "object") {
      APP.spendAcctSelection = {};
    }
    if (mode === "all") {
      delete APP.spendAcctSelection[instName];
    } else if (mode === "none") {
      APP.spendAcctSelection[instName] = [];
    } else if (mode === "cards") {
      const ids = instAccts.filter((a) => a.taxBucket === "liability").map((a) => a.id);
      if (ids.length === instAccts.length) delete APP.spendAcctSelection[instName];
      else APP.spendAcctSelection[instName] = ids;
    } else if (mode === "banks") {
      const ids = instAccts.filter((a) => a.taxBucket !== "liability").map((a) => a.id);
      if (ids.length === instAccts.length) delete APP.spendAcctSelection[instName];
      else APP.spendAcctSelection[instName] = ids;
    }
    persistSpendSelectionNow();
  }

  function resetAllSpendAccountSelections() {
    APP.spendAcctSelection = {};
    persistSpendSelectionNow();
  }

  // Return spendingIncome filtered to APP.spendInstFilter & per-institution APP.spendAcctSelection
  function getFilteredSpendingData() {
    const d = APP.derived;
    if (!d || !d.spendingIncome) return null;
    const base = d.spendingIncome;
    const instFilter = APP.spendInstFilter || "";
    const acctsByInst = getSpendAccountsByInstitution(base);

    let hasCustom = false;
    const allowedAcctIds = new Set();
    const target = instFilter ? normalizeInstitutionName(instFilter, instFilter) : "";
    for (const [instName, instAccts] of acctsByInst.entries()) {
      const selSet = getSelectedSetForInst(instName, instAccts);
      if (selSet.size < instAccts.length) hasCustom = true;
      if (!target || instName === target) {
        for (const aid of selSet) allowedAcctIds.add(aid);
      }
    }

    if (!instFilter && !hasCustom) return base;

    const ck = `${APP.derivedVersion}|${instFilter}|${APP.spendAcctSelectionVersion || 0}`;
    if (ck === spendInstCacheKey && spendInstCacheData) return spendInstCacheData;

    // Fast re-aggregation over only the already-filtered bank/card indices matching allowed accounts
    const txs = APP.vault.transactions || [];
    const acctMap = d.accountById || {};
    const monthlyMap = new Map();
    const catMap = new Map();
    const instAggMap = new Map();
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
    const catCfg = getActiveSpendCategoryConfig();
    for (let i = 0; i < sIdx.length; i++) {
      const ti = sIdx[i];
      const tx = txs[ti];
      if (!tx) continue;
      const acct = acctMap[tx.accountId];
      if (!acct) continue;
      if (acctsByInst.size > 0) {
        if (!allowedAcctIds.has(tx.accountId)) continue;
      } else if (target && acct.institution !== target) {
        continue;
      }
      const cls = MAIN_KERNEL.classifySpendRole(tx, acct, catCfg);
      const ym = (tx.date || "").slice(0, 7);
      if (!ym) continue;
      const mo = ensureMo(ym);
      const absAmt = Math.abs(Number(tx.amount || 0));
      const instName = acct.institution || "Other";
      spendRows.push(ti);

      let instRec = instAggMap.get(instName);
      if (!instRec) {
        instRec = {
          institution: instName,
          short: institutionShort(instName),
          color: institutionColor(instName),
          income: 0,
          spending: 0,
          refunds: 0,
          count: 0,
        };
        instAggMap.set(instName, instRec);
      }
      instRec.count++;

      if (cls.role === "income") {
        totalIncome += absAmt;
        mo.income += absAmt;
        instRec.income += absAmt;
      } else if (cls.role === "spending") {
        grossSpend += absAmt;
        mo.spending += absAmt;
        mo.byCategory[cls.category] = (mo.byCategory[cls.category] || 0) + absAmt;
        mo.byInstitution[instName] = (mo.byInstitution[instName] || 0) + absAmt;
        instRec.spending += absAmt;
        const c = catMap.get(cls.category) || { category: cls.category, amount: 0, count: 0 };
        c.amount += absAmt; c.count++;
        catMap.set(cls.category, c);
        const mk = cls.merchant.toLowerCase();
        const mr = merchMap.get(mk) || { merchant: cls.merchant, category: cls.category, catTotals: {}, amount: 0, count: 0 };
        mr.amount += absAmt; mr.count++;
        mr.catTotals[cls.category] = (mr.catTotals[cls.category] || 0) + absAmt;
        if (mr.catTotals[cls.category] >= (mr.catTotals[mr.category] || 0)) mr.category = cls.category;
        merchMap.set(mk, mr);
      } else if (cls.role === "refund") {
        totalRefunds += absAmt;
        mo.refunds += absAmt;
        instRec.refunds += absAmt;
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
      if (!acct) continue;
      if (acctsByInst.size > 0) {
        if (allowedAcctIds.has(tx.accountId)) xferRows.push(ti);
      } else if (!target || acct.institution === target) {
        xferRows.push(ti);
      }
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

    const byInstitution = Array.from(instAggMap.values())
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
      bankAccounts: base.bankAccounts || [],
      monthly,
      byCategory,
      byInstitution,
      topMerchants,
      spendRowIndices: Int32Array.from(spendRows),
      transferRowIndices: Int32Array.from(xferRows),
    };
    return spendInstCacheData;
  }

  function syncSpendSortControls() {
    const sort = APP.spendSort || { key: "date", dir: "desc" };
    const key = sort.key === "amount" ? "amount" : "date";
    const dir = sort.dir === "asc" ? "asc" : "desc";
    APP.spendSort = { key, dir };
    const sortSel = document.getElementById("spend-sort-sel");
    if (sortSel && sortSel.value !== `${key}_${dir}`) {
      sortSel.value = `${key}_${dir}`;
    }
    document.querySelectorAll("#spend-table thead th.sortable").forEach((h) => {
      const isActive = h.dataset.sort === key;
      h.classList.toggle("active-sort", isActive);
      h.classList.toggle("asc", isActive && dir === "asc");
      h.classList.toggle("desc", isActive && dir === "desc");
      h.setAttribute("aria-sort", isActive ? (dir === "asc" ? "ascending" : "descending") : "none");
    });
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

    const sortSel = document.getElementById("spend-sort-sel");
    if (sortSel) {
      sortSel.addEventListener("change", () => {
        const parts = String(sortSel.value || "date_desc").split("_");
        APP.spendSort = {
          key: parts[0] === "amount" ? "amount" : "date",
          dir: parts[1] === "asc" ? "asc" : "desc",
        };
        APP.spendLimit = 150;
        syncSpendSortControls();
        renderSpendingLedger();
        const tblEl = document.getElementById("spend-table");
        const wrap = tblEl && tblEl.closest(".table-wrap");
        if (wrap) wrap.scrollTop = 0;
      });
    }

    document.querySelectorAll("#spend-rec-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.spendRecTab = btn.dataset.rectab || "upcoming";
        document.querySelectorAll("#spend-rec-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderSpendingIntelPanels();
      });
    });

    const recWinSel = document.getElementById("spend-rec-window");
    if (recWinSel) {
      recWinSel.addEventListener("change", () => {
        APP.spendRecWindowDays = Math.max(7, Math.min(180, Number(recWinSel.value || 30)));
        spendIntelCacheKey = "";
        spendIntelCacheData = null;
        renderSpendingIntelPanels();
      });
    }

    document.querySelectorAll("#spend-anom-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.spendAnomTab = btn.dataset.anomtab || "review";
        document.querySelectorAll("#spend-anom-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderSpendingIntelPanels();
      });
    });

    const markAllSafeBtn = document.getElementById("btn-sp-anom-mark-all-safe");
    if (markAllSafeBtn) {
      markAllSafeBtn.addEventListener("click", () => {
        markAllSpendingAnomaliesSafe();
      });
    }

    document.querySelectorAll("#spend-table thead th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.dataset.sort === "amount" ? "amount" : "date";
        const cur = APP.spendSort || { key: "date", dir: "desc" };
        if (cur.key === key) {
          APP.spendSort = { key, dir: cur.dir === "desc" ? "asc" : "desc" };
        } else {
          APP.spendSort = { key, dir: "desc" };
        }
        APP.spendLimit = 150;
        syncSpendSortControls();
        renderSpendingLedger();
        const tblEl = document.getElementById("spend-table");
        const wrap = tblEl && tblEl.closest(".table-wrap");
        if (wrap) wrap.scrollTop = 0;
      });
    });

    syncSpendSortControls();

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

    initSpendCategoryModals();
  }

  function populateSpendCategorySelect(sel, currentCat) {
    if (!sel) return;
    clearEl(sel);
    const customCats = getAllAvailableCustomSpendCategories();
    const spendOpts = [...SPENDING_CATEGORIES, ...customCats];
    const grpSpend = el("optgroup", { label: nwTr("Spending Categories") });
    for (const c of spendOpts) {
      grpSpend.appendChild(el("option", { value: c, text: nwTr(c), "data-no-i18n": true }));
    }
    const grpInc = el("optgroup", { label: nwTr("Income Categories") });
    for (const c of INCOME_CATEGORIES) {
      grpInc.appendChild(el("option", { value: c, text: nwTr(c), "data-no-i18n": true }));
    }
    const grpXfer = el("optgroup", { label: nwTr("Transfers (Excluded)") });
    grpXfer.appendChild(el("option", { value: TRANSFER_CATEGORY, text: nwTr(TRANSFER_CATEGORY), "data-no-i18n": true }));
    sel.appendChild(grpSpend);
    sel.appendChild(grpInc);
    sel.appendChild(grpXfer);
    sel.appendChild(el("option", { value: "__custom__", text: nwTr("+ Custom Category…"), "data-no-i18n": true }));

    const allKnown = new Set([...spendOpts, ...INCOME_CATEGORIES, TRANSFER_CATEGORY]);
    if (currentCat && allKnown.has(currentCat)) {
      sel.value = currentCat;
    } else if (currentCat) {
      sel.value = "__custom__";
    } else {
      sel.value = "Other Spending";
    }
  }

  function syncSpendCategorySwatch() {
    const sel = document.getElementById("spend-cat-edit-sel");
    const customWrap = document.getElementById("spend-cat-custom-wrap");
    const customIn = document.getElementById("spend-cat-custom-in");
    const swatch = document.getElementById("spend-cat-swatch");
    if (!sel) return;
    const isCustom = sel.value === "__custom__";
    if (customWrap) customWrap.hidden = !isCustom;
    const catName = isCustom ? (customIn ? customIn.value.trim() : "") : sel.value;
    if (swatch) swatch.style.background = spendingCategoryColor(catName || "Other Spending");
  }

  function refreshSpendSimilarPreview() {
    const patIn = document.getElementById("spend-cat-pattern-in");
    const chk = document.getElementById("spend-cat-similar-chk");
    const details = document.getElementById("spend-cat-similar-details");
    const pill = document.getElementById("spend-cat-match-pill");
    const lbl = document.getElementById("spend-cat-similar-lbl");
    const hint = document.getElementById("spend-cat-match-hint");
    const listEl = document.getElementById("spend-cat-preview-list");
    if (!patIn) return;

    const rawPat = patIn.value || "";
    const normPat = MAIN_KERNEL.normalizeCategoryRulePattern(rawPat);
    const matches = normPat.length >= 2 ? findSimilarTransactionsForPattern(normPat) : [];
    const cnt = matches.length;

    if (pill) pill.textContent = String(cnt);
    if (lbl) {
      lbl.textContent = cnt > 1
        ? `Also update all ${cnt.toLocaleString("en-US")} similar transactions & future syncs`
        : "Save rule for future matching transactions";
    }
    if (details) details.hidden = !(chk && chk.checked);

    if (hint) {
      if (normPat.length < 2) {
        hint.textContent = "Enter at least 2 characters to match similar transactions.";
      } else {
        hint.textContent = cnt === 1
          ? `Matches 1 transaction across all dates (rule will also apply to future syncs).`
          : `Matches ${cnt.toLocaleString("en-US")} transactions across all dates & accounts (and future syncs).`;
      }
    }

    if (listEl) {
      clearEl(listEl);
      const preview = matches.slice(0, 5);
      for (const { tx, cls } of preview) {
        const amtNum = Number(tx.amount || 0);
        listEl.appendChild(el("div", { class: "spend-cat-preview-row" }, [
          el("span", { class: "mono spend-cat-prev-date", text: tx.date || "" }),
          el("span", { class: "spend-cat-prev-merch", text: cls.merchant, title: tx.description || tx.action, "data-no-i18n": true }),
          el("span", { class: "spend-cat-prev-cat", text: cls.category }),
          el("span", { class: `mono spend-cat-prev-amt ${amtNum >= 0 ? "pos" : "neg"}`, text: fmtMoney(amtNum, { signed: true }) }),
        ]));
      }
      if (matches.length > preview.length) {
        listEl.appendChild(el("div", {
          class: "spend-cat-preview-more muted",
          text: `+ ${(matches.length - preview.length).toLocaleString("en-US")} more matching transactions`,
        }));
      }
    }
    const modal = document.getElementById("spend-cat-modal");
    if (modal && !modal.hidden && isZh()) translateDomTree(modal);
  }

  function openSpendCategoryEditor(tx, acct, cls) {
    spendCatEditCtx = { tx, acct, cls };
    const summaryEl = document.getElementById("spend-cat-tx-summary");
    const sel = document.getElementById("spend-cat-edit-sel");
    const customIn = document.getElementById("spend-cat-custom-in");
    const chk = document.getElementById("spend-cat-similar-chk");
    const patIn = document.getElementById("spend-cat-pattern-in");
    const resetBtn = document.getElementById("spend-cat-reset-btn");
    const fb = document.getElementById("spend-cat-feedback");

    if (fb) { fb.hidden = true; fb.textContent = ""; }
    if (summaryEl) {
      clearEl(summaryEl);
      const instName = (acct && acct.institution) || "Bank";
      const amtNum = Number(tx.amount || 0);
      const rawDesc = String(tx.description || tx.action || cls.merchant || "").trim();
      summaryEl.appendChild(el("div", { class: "spend-cat-tx-top" }, [
        el("div", { class: "spend-cat-tx-merch", text: cls.merchant, title: rawDesc, "data-no-i18n": true }),
        el("div", { class: `mono spend-cat-tx-amt ${amtNum >= 0 ? "pos" : "neg"}`, text: fmtMoney(amtNum, { signed: true }) }),
      ]));
      summaryEl.appendChild(el("div", { class: "spend-cat-tx-meta" }, [
        el("span", { class: "mono", text: tx.date || "" }),
        el("span", { text: " • ", "data-no-i18n": true }),
        el("span", { text: `${institutionShort(instName)} • ${fmtAccountName(tx.accountId, tx.accountName || "")}`, "data-no-i18n": true }),
      ]));
      if (rawDesc && rawDesc.toLowerCase() !== cls.merchant.toLowerCase()) {
        summaryEl.appendChild(el("div", { class: "spend-cat-tx-raw muted", text: rawDesc, "data-no-i18n": true }));
      }
      const defMeta = cls.overrideSource === "rule"
        ? `Auto-detected: ${cls.defaultCategory} • Active rule: "${cls.matchedRulePattern}"`
        : (cls.overrideSource === "tx"
            ? `Auto-detected: ${cls.defaultCategory} • Custom override`
            : `Auto-detected: ${cls.defaultCategory}`);
      summaryEl.appendChild(el("div", { class: "spend-cat-tx-default muted", text: defMeta }));
    }

    populateSpendCategorySelect(sel, cls.category);
    if (customIn) {
      customIn.value = sel && sel.value === "__custom__" ? cls.category : "";
    }
    syncSpendCategorySwatch();

    const defaultPat = cls.matchedRulePattern || cls.simKey || MAIN_KERNEL.merchantSimilarityKey(tx);
    if (patIn) patIn.value = defaultPat;
    if (chk) chk.checked = cls.overrideSource === "rule";
    if (resetBtn) resetBtn.hidden = !cls.overrideSource;

    openModal("spend-cat-modal");
    refreshSpendSimilarPreview();
    if (sel) sel.focus();
  }

  function openSpendRulesModal() {
    renderSpendRulesModalBody();
    openModal("spend-rules-modal");
  }

  function renderSpendRulesModalBody() {
    const body = document.getElementById("spend-rules-body");
    const clearAllBtn = document.getElementById("spend-rules-clear-all-btn");
    if (!body) return;
    clearEl(body);

    const rules = (APP.spendCategoryRules || []).slice();
    const overrides = APP.spendCategoryOverrides || {};
    const ovKeys = Object.keys(overrides);
    if (clearAllBtn) clearAllBtn.hidden = !(rules.length || ovKeys.length);

    if (!rules.length && !ovKeys.length) {
      body.appendChild(el("div", { class: "muted", style: { padding: "8px 0" }, text: "No custom category rules or transaction overrides yet. Click any category badge in the Transactions table to edit it." }));
      return;
    }

    if (rules.length) {
      body.appendChild(el("div", { class: "spend-rules-sec-title", text: `Similar-Transaction Rules (${rules.length})` }));
      const list = el("div", { class: "spend-rules-list" });
      for (const r of rules) {
        const matchCnt = findSimilarTransactionsForPattern(r.pattern).length;
        const row = el("div", { class: "spend-rule-row" }, [
          el("div", { class: "spend-rule-info" }, [
            el("span", { class: "spend-rule-pat mono", text: r.pattern, "data-no-i18n": true }),
            el("span", { class: "muted", text: " → ", "data-no-i18n": true }),
            el("span", {
              class: "cat-badge",
              style: { borderColor: spendingCategoryColor(r.category) + "66" },
              text: r.category,
            }),
            el("span", { class: "spend-rule-cnt muted", text: `${matchCnt.toLocaleString("en-US")} tx` }),
          ]),
          el("button", {
            type: "button",
            class: "btn-secondary btn-sm",
            text: "Delete",
            onClick: () => {
              APP.spendCategoryRules = (APP.spendCategoryRules || []).filter((x) => x.pattern !== r.pattern);
              commitSpendCategoryChanges();
              renderSpendRulesModalBody();
              showToast(`Removed category rule for "${r.pattern}"`, "ok", 3200);
            },
          }),
        ]);
        list.appendChild(row);
      }
      body.appendChild(list);
    }

    if (ovKeys.length) {
      body.appendChild(el("div", { class: "spend-rules-ov-row" }, [
        el("span", { class: "muted", text: `Individual transaction overrides: ${ovKeys.length.toLocaleString("en-US")}` }),
        el("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          text: "Clear Overrides",
          onClick: () => {
            APP.spendCategoryOverrides = {};
            commitSpendCategoryChanges();
            renderSpendRulesModalBody();
            showToast("Cleared all individual category overrides", "ok", 3200);
          },
        }),
      ]));
    }

    const modal = document.getElementById("spend-rules-modal");
    if (modal && !modal.hidden && isZh()) translateDomTree(modal);
  }

  function initSpendCategoryModals() {
    const sel = document.getElementById("spend-cat-edit-sel");
    const customIn = document.getElementById("spend-cat-custom-in");
    const chk = document.getElementById("spend-cat-similar-chk");
    const patIn = document.getElementById("spend-cat-pattern-in");
    const form = document.getElementById("spend-cat-form");
    const resetBtn = document.getElementById("spend-cat-reset-btn");
    const clearAllBtn = document.getElementById("spend-rules-clear-all-btn");

    if (sel) {
      sel.addEventListener("change", () => {
        syncSpendCategorySwatch();
        if (sel.value === "__custom__" && customIn) customIn.focus();
      });
    }
    if (customIn) {
      customIn.addEventListener("input", () => syncSpendCategorySwatch());
    }
    if (chk) {
      chk.addEventListener("change", () => refreshSpendSimilarPreview());
    }
    if (patIn) {
      patIn.addEventListener("input", () => refreshSpendSimilarPreview());
    }

    if (form) {
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!spendCatEditCtx) return;
        const fb = document.getElementById("spend-cat-feedback");
        const chosen = sel && sel.value === "__custom__"
          ? (customIn ? customIn.value.trim() : "")
          : (sel ? sel.value.trim() : "");
        if (!chosen) {
          if (fb) {
            fb.textContent = nwTr("Please enter a category name.");
            fb.className = "import-feedback err";
            fb.hidden = false;
          }
          if (customIn) customIn.focus();
          return;
        }
        const applySimilar = Boolean(chk && chk.checked);
        const { tx, cls } = spendCatEditCtx;
        const txKey = cls.txKey || MAIN_KERNEL.txOverrideKey(tx);

        if (!APP.spendCategoryOverrides || typeof APP.spendCategoryOverrides !== "object") {
          APP.spendCategoryOverrides = {};
        }
        if (!Array.isArray(APP.spendCategoryRules)) {
          APP.spendCategoryRules = [];
        }

        if (applySimilar) {
          const normPat = MAIN_KERNEL.normalizeCategoryRulePattern(patIn ? patIn.value : "");
          if (normPat.length < 2) {
            if (fb) {
              fb.textContent = nwTr("Enter at least 2 characters for the similar-transaction match pattern.");
              fb.className = "import-feedback err";
              fb.hidden = false;
            }
            if (patIn) patIn.focus();
            return;
          }
          const matchedRows = findSimilarTransactionsForPattern(normPat);
          const nowIso = new Date().toISOString();
          APP.spendCategoryRules = APP.spendCategoryRules.filter((r) => MAIN_KERNEL.normalizeCategoryRulePattern(r.pattern) !== normPat);
          APP.spendCategoryRules.push({ pattern: normPat, category: chosen, updatedAt: nowIso });

          // Clear stale per-transaction overrides on matching rows so all similar transactions update uniformly
          for (const m of matchedRows) {
            const mk = m.cls.txKey || MAIN_KERNEL.txOverrideKey(m.tx);
            if (mk && Object.prototype.hasOwnProperty.call(APP.spendCategoryOverrides, mk)) {
              delete APP.spendCategoryOverrides[mk];
            }
          }
          // Ensure clicked transaction gets the chosen category even if a longer rule exists
          const checkCfg = getActiveSpendCategoryConfig();
          const postCls = MAIN_KERNEL.classifySpendRole(tx, spendCatEditCtx.acct, checkCfg);
          if (postCls.category !== chosen) {
            APP.spendCategoryOverrides[txKey] = chosen;
          }

          commitSpendCategoryChanges();
          closeModal("spend-cat-modal");
          const cnt = Math.max(1, matchedRows.length);
          showToast(
            cnt > 1
              ? `Updated ${cnt.toLocaleString("en-US")} similar transactions to ${chosen}`
              : `Saved category rule for "${normPat}" → ${chosen}`,
            "ok",
            4200
          );
        } else {
          // Single-transaction update only
          const rulesOnlyCfg = MAIN_KERNEL.makeSpendCategoryConfig({
            spendingCategoryOverrides: {},
            spendingCategoryRules: APP.spendCategoryRules,
          });
          const fallbackCls = MAIN_KERNEL.classifySpendRole(tx, spendCatEditCtx.acct, rulesOnlyCfg);
          if (chosen === fallbackCls.category) {
            delete APP.spendCategoryOverrides[txKey];
          } else {
            APP.spendCategoryOverrides[txKey] = chosen;
          }
          commitSpendCategoryChanges();
          closeModal("spend-cat-modal");
          showToast(`Updated category to ${chosen}`, "ok", 3200);
        }
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        if (!spendCatEditCtx) return;
        const { tx, acct, cls } = spendCatEditCtx;
        const txKey = cls.txKey || MAIN_KERNEL.txOverrideKey(tx);
        const hadTxOv = Boolean(APP.spendCategoryOverrides && Object.prototype.hasOwnProperty.call(APP.spendCategoryOverrides, txKey));
        if (hadTxOv) {
          delete APP.spendCategoryOverrides[txKey];
        }
        const removeRule = cls.overrideSource === "rule" && (!hadTxOv || Boolean(chk && chk.checked));
        if (removeRule && cls.matchedRulePattern) {
          APP.spendCategoryRules = (APP.spendCategoryRules || []).filter(
            (r) => MAIN_KERNEL.normalizeCategoryRulePattern(r.pattern) !== cls.matchedRulePattern
          );
        }
        const postCls = MAIN_KERNEL.classifySpendRole(tx, acct, getActiveSpendCategoryConfig());
        commitSpendCategoryChanges();
        closeModal("spend-cat-modal");
        showToast(
          postCls.overrideSource
            ? `Restored category (${postCls.category})`
            : `Restored default category (${postCls.category})`,
          "ok",
          3200
        );
      });
    }

    if (clearAllBtn) {
      clearAllBtn.addEventListener("click", () => {
        APP.spendCategoryOverrides = {};
        APP.spendCategoryRules = [];
        commitSpendCategoryChanges();
        renderSpendRulesModalBody();
        showToast("Cleared all custom category rules & overrides", "ok", 3500);
      });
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

    // 1. Institution quick-filter pills + per-institution account multi-selector
    const base = d.spendingIncome;
    const acctsByInst = getSpendAccountsByInstitution(base);
    const instBar = document.getElementById("spend-inst-bar");
    const acctPanel = document.getElementById("spend-acct-panel");
    const noticeBar = document.getElementById("spend-sync-notice");

    // Compute selected account counts & selected tx counts per institution
    let totalBankAccts = 0;
    let totalSelectedAccts = 0;
    let totalSelectedTx = 0;
    const instStats = new Map();
    for (const b of instList) {
      const ia = acctsByInst.get(b.name) || [];
      const selSet = getSelectedSetForInst(b.name, ia);
      const selTx = ia.reduce((acc, a) => acc + (selSet.has(a.id) ? (a.txCount || 0) : 0), 0);
      totalBankAccts += ia.length;
      totalSelectedAccts += selSet.size;
      totalSelectedTx += selTx;
      instStats.set(b.name, {
        accts: ia,
        selSet,
        customized: selSet.size < ia.length,
        txCount: ia.length ? selTx : b.txCount,
      });
    }
    const anyCustomized = totalSelectedAccts < totalBankAccts;

    if (instBar) {
      clearEl(instBar);
      const mkPill = (val, label, dotColor, subCount, selBadge = "") => el("button", {
        type: "button",
        class: `spend-inst-pill${(APP.spendInstFilter || "") === val ? " active" : ""}`,
        dataset: { spendInst: val },
        onClick: () => {
          APP.spendInstFilter = val;
          APP.spendAcctPanelCollapsedInst = "";
          APP.spendLimit = 150;
          spendInstCacheKey = "";
          spendInstCacheData = null;
          spendingChart.lastDrawKey = "";
          spendDonutChart.lastDrawKey = "";
          if (typeof persistVault === "function") {
            persistVault({ replaceFull: false, settingsOnly: true });
          } else if (typeof scheduleSettingsSave === "function") {
            scheduleSettingsSave();
          }
          renderSpendingView();
          requestAnimationFrame(() => {
            spendingChart.draw();
            spendDonutChart.draw();
          });
        },
      }, [
        dotColor ? el("span", { class: "rail-inst-dot", style: { background: dotColor } }) : null,
        el("span", { text: label }),
        selBadge ? el("span", { class: "spend-pill-sub", text: selBadge }) : null,
        subCount !== null ? el("span", { class: "spend-pill-cnt", text: subCount }) : null,
      ]);

      const allTxDisp = totalBankAccts > 0 ? totalSelectedTx : base.summary.txCount;
      instBar.appendChild(mkPill("", "All Banks & Cards", null, String(allTxDisp), anyCustomized ? `${totalSelectedAccts}/${totalBankAccts}` : ""));
      for (const b of instList) {
        const st = instStats.get(b.name);
        const badge = (st && st.customized) ? `${st.selSet.size}/${st.accts.length}` : "";
        instBar.appendChild(mkPill(b.name, b.name, b.color, String(st ? st.txCount : b.txCount), badge));
      }

      const customRuleTotal = (APP.spendCategoryRules || []).length + Object.keys(APP.spendCategoryOverrides || {}).length;
      const rightActions = [];
      if (customRuleTotal > 0) {
        rightActions.push(el("button", {
          type: "button",
          id: "spend-rules-btn",
          class: "spend-rules-btn",
          title: "View or remove saved spending category rules & overrides",
          text: `Category Rules (${customRuleTotal})`,
          onClick: () => openSpendRulesModal(),
        }));
      }

      if (totalBankAccts > 0) {
        const focusedInst = APP.spendInstFilter || "";
        const panelVisible = Boolean(
          (focusedInst && APP.spendAcctPanelCollapsedInst !== focusedInst)
          || (!focusedInst && APP.spendAcctPickerOpen)
        );
        rightActions.push(el("button", {
          type: "button",
          id: "spend-acct-toggle-btn",
          class: `spend-acct-toggle-btn${anyCustomized ? " customized" : ""}${panelVisible ? " open" : ""}`,
          title: "Select which accounts to include per institution (selection is saved automatically)",
          text: anyCustomized
            ? `Accounts (${totalSelectedAccts}/${totalBankAccts}) ${panelVisible ? "▴" : "▾"}`
            : `Select Accounts (${totalBankAccts}) ${panelVisible ? "▴" : "▾"}`,
          onClick: () => {
            if (focusedInst) {
              APP.spendAcctPanelCollapsedInst = panelVisible ? focusedInst : "";
            } else {
              APP.spendAcctPickerOpen = !panelVisible;
            }
            renderSpendingView();
          },
        }));
      }

      if (rightActions.length) {
        instBar.appendChild(el("div", { class: "spend-inst-bar-right" }, rightActions));
      }
    }

    // 1b. Per-institution checkable account selector panel
    if (acctPanel) {
      const focusedInst = APP.spendInstFilter || "";
      const isCollapsedForInst = focusedInst && APP.spendAcctPanelCollapsedInst === focusedInst;
      const showPanel = totalBankAccts > 0 && (
        (focusedInst && !isCollapsedForInst) || (!focusedInst && APP.spendAcctPickerOpen)
      );
      if (!showPanel) {
        acctPanel.hidden = true;
        clearEl(acctPanel);
      } else {
        acctPanel.hidden = false;
        clearEl(acctPanel);
        const targetInsts = focusedInst
          ? instList.filter((b) => b.name === focusedInst)
          : instList;

        for (const b of targetInsts) {
          const st = instStats.get(b.name);
          const ia = (st && st.accts) || [];
          if (!ia.length) continue;
          const selSet = st.selSet;
          const hasCards = ia.some((a) => a.taxBucket === "liability");
          const hasBanks = ia.some((a) => a.taxBucket !== "liability");

          const actionNodes = [
            el("button", {
              type: "button",
              class: "link-btn",
              text: "All",
              onClick: () => setSpendInstAccounts(b.name, "all", ia),
            }),
            el("button", {
              type: "button",
              class: "link-btn",
              text: "None",
              onClick: () => setSpendInstAccounts(b.name, "none", ia),
            }),
          ];
          if (hasCards && hasBanks) {
            actionNodes.push(
              el("button", {
                type: "button",
                class: "link-btn",
                text: "Cards Only",
                onClick: () => setSpendInstAccounts(b.name, "cards", ia),
              }),
              el("button", {
                type: "button",
                class: "link-btn",
                text: "Banking Only",
                onClick: () => setSpendInstAccounts(b.name, "banks", ia),
              })
            );
          }
          if (!focusedInst && anyCustomized && b === targetInsts[0]) {
            actionNodes.push(el("button", {
              type: "button",
              class: "link-btn",
              text: "Reset All",
              onClick: () => resetAllSpendAccountSelections(),
            }));
          }

          const chips = ia.map((a) => {
            const checked = selSet.has(a.id);
            const tagTxt = a.taxBucket === "liability" ? "Card" : "Bank";
            const chk = el("input", {
              type: "checkbox",
              checked,
              dataset: { spendAcctId: a.id, spendInst: b.name },
              onChange: () => toggleSpendAccount(b.name, a.id, ia),
            });
            const dispName = fmtAccountName(a);
            const dispNum = fmtAccountNumber(a.maskedNumber);
            return el("label", {
              class: `spend-acct-chip${checked ? " selected" : ""}`,
              title: `${b.name} • ${dispName} (${a.type}${dispNum ? ` • ${dispNum}` : ""}) — ${a.txCount} tx(s)`,
            }, [
              chk,
              el("span", { class: "spend-acct-chip-name", text: dispName, "data-no-i18n": true }),
              el("span", { class: "spend-acct-chip-tag", text: tagTxt }),
              el("span", { class: "spend-acct-chip-cnt", text: String(a.txCount || 0) }),
            ]);
          });

          acctPanel.appendChild(el("div", { class: "spend-acct-group", dataset: { instGroup: b.name } }, [
            el("div", { class: "spend-acct-group-hdr" }, [
              el("div", { class: "spend-acct-group-title" }, [
                el("span", { class: "rail-inst-dot", style: { background: b.color } }),
                el("span", { text: b.name, "data-no-i18n": true }),
                el("span", { class: "spend-acct-group-meta", text: `${selSet.size}/${ia.length} selected` }),
              ]),
              el("div", { class: "spend-acct-group-actions" }, actionNodes),
            ]),
            el("div", { class: "spend-acct-chips" }, chips),
          ]));
        }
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

    // 4b. Render Recurring & Upcoming Charges + Charge Anomalies panels
    renderSpendingIntelPanels();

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

  function getSpendingAllowedAccountIds() {
    const d = APP.derived;
    if (!d || !d.spendingIncome) return null;
    const base = d.spendingIncome;
    const acctsByInst = getSpendAccountsByInstitution(base);
    if (acctsByInst.size > 0) {
      const instFilter = APP.spendInstFilter || "";
      const target = instFilter ? normalizeInstitutionName(instFilter, instFilter) : "";
      const allowed = new Set();
      for (const [instName, instAccts] of acctsByInst.entries()) {
        if (target && instName !== target) continue;
        const selSet = getSelectedSetForInst(instName, instAccts);
        for (const aid of selSet) allowed.add(aid);
      }
      return allowed;
    }
    const scoped = d.scopedAccounts || [];
    return new Set(scoped.map((a) => a.id));
  }

  function getSpendingIntelligenceData() {
    const d = APP.derived;
    if (!d || !d.spendingIncome || !MAIN_KERNEL || typeof MAIN_KERNEL.analyzeSpendingIntelligence !== "function") {
      return null;
    }
    const anomSt = APP.spendAnomalyStatuses || {};
    const trusted = APP.spendTrustedMerchants || {};
    const winDays = Math.max(7, Math.min(180, Number(APP.spendRecWindowDays || 30)));
    const tf = APP.timeframe || "ALL";
    const key = [
      APP.vaultSeq,
      APP.derivedVersion,
      APP.spendInstFilter || "",
      APP.spendAcctSelectionVersion || 0,
      tf,
      winDays,
      JSON.stringify(anomSt),
      JSON.stringify(trusted),
    ].join("|");
    if (key === spendIntelCacheKey && spendIntelCacheData) return spendIntelCacheData;

    const allowedIds = getSpendingAllowedAccountIds();
    const txs = (APP.vault && APP.vault.transactions) || [];
    const acctMap = d.accountById || {};
    const catCfg = getActiveSpendCategoryConfig();
    let visibleStartDate = "";
    if (tf !== "ALL") {
      const baseMonths = (d.spendingIncome && d.spendingIncome.monthly) || [];
      if (baseMonths.length) {
        visibleStartDate = `${baseMonths[0].month}-01`;
      }
    }
    const res = MAIN_KERNEL.analyzeSpendingIntelligence(txs, acctMap, allowedIds, {
      catCfg,
      anomalyStatuses: anomSt,
      trustedMerchants: trusted,
      upcomingDays: winDays,
      visibleStartDate,
    });
    spendIntelCacheKey = key;
    spendIntelCacheData = res;
    return res;
  }

  function getSpendingIntelligenceSnapshot() {
    const intel = getSpendingIntelligenceData();
    if (!intel) return null;
    return {
      refDate: intel.refDate,
      recurring: {
        activeCount: intel.recurring.activeCount,
        upcomingCount: intel.recurring.upcomingCount,
        pausedCount: intel.recurring.pausedCount,
        estMonthlyTotal: intel.recurring.estMonthlyTotal,
        estAnnualTotal: intel.recurring.estAnnualTotal,
        upcomingTotal: intel.recurring.upcomingTotal,
        upcomingDays: intel.recurring.upcomingDays,
        upcoming: intel.recurring.upcoming.slice(0, 20),
        all: intel.recurring.all.slice(0, 20),
      },
      anomalies: {
        needsReviewCount: intel.anomalies.needsReview.length,
        confirmedCount: intel.anomalies.confirmed.length,
        safeCount: intel.anomalies.safe.length,
        needsReview: intel.anomalies.needsReview.slice(0, 20),
        confirmed: intel.anomalies.confirmed.slice(0, 20),
        safe: intel.anomalies.safe.slice(0, 20),
        trustedMerchants: intel.anomalies.trustedMerchants,
      },
    };
  }

  function commitSpendAnomalyChanges(toastMsg, toastKind = "ok") {
    APP.vault.settings = Object.assign({}, APP.vault.settings, {
      spendingAnomalyStatuses: Object.assign({}, APP.spendAnomalyStatuses || {}),
      spendingTrustedMerchants: Object.assign({}, APP.spendTrustedMerchants || {}),
    });
    spendIntelCacheKey = "";
    spendIntelCacheData = null;
    if (typeof persistVault === "function") {
      persistVault({ replaceFull: false, settingsOnly: true });
    } else if (typeof scheduleSettingsSave === "function") {
      scheduleSettingsSave();
    }
    renderSpendingIntelPanels();
    renderSpendingLedger();
    if (toastMsg && typeof showToast === "function") showToast(toastMsg, toastKind, 3400);
  }

  function setSpendingAnomalyAction(txKey, action, simKey = "") {
    if (!txKey) return;
    if (!APP.spendAnomalyStatuses || typeof APP.spendAnomalyStatuses !== "object") APP.spendAnomalyStatuses = {};
    if (!APP.spendTrustedMerchants || typeof APP.spendTrustedMerchants !== "object") APP.spendTrustedMerchants = {};
    if (action === "confirm") {
      APP.spendAnomalyStatuses[txKey] = "confirmed_anomaly";
      commitSpendAnomalyChanges("Anomaly confirmed — pinned under Confirmed for follow-up", "info");
    } else if (action === "safe") {
      APP.spendAnomalyStatuses[txKey] = "safe";
      commitSpendAnomalyChanges("Marked charge as recognized & safe", "ok");
    } else if (action === "resolved") {
      APP.spendAnomalyStatuses[txKey] = "resolved";
      commitSpendAnomalyChanges("Marked anomaly as resolved", "ok");
    } else if (action === "trust") {
      APP.spendAnomalyStatuses[txKey] = "safe";
      const sk = String(simKey || "").trim().toLowerCase().replace(/\s+/g, " ");
      if (sk.length >= 2) APP.spendTrustedMerchants[sk] = "trusted";
      commitSpendAnomalyChanges("Entity added to Trusted Entities & charge marked safe", "ok");
    } else if (action === "undo") {
      delete APP.spendAnomalyStatuses[txKey];
      commitSpendAnomalyChanges("Moved charge back to Needs Review", "info");
    }
  }

  function removeTrustedSpendMerchant(simKey) {
    const sk = String(simKey || "").trim().toLowerCase().replace(/\s+/g, " ");
    if (!sk || !APP.spendTrustedMerchants || !APP.spendTrustedMerchants[sk]) return;
    delete APP.spendTrustedMerchants[sk];
    commitSpendAnomalyChanges(`Removed "${sk}" from Trusted Entities`, "info");
  }

  async function markAllSpendingAnomaliesSafe() {
    const intel = getSpendingIntelligenceData();
    const list = (intel && intel.anomalies && intel.anomalies.needsReview) || [];
    if (!list.length) return;
    const count = list.length;
    if (typeof askConfirm === "function") {
      const yes = await askConfirm(
        nwTr(`Mark all ${count} unreviewed anomalies as safe?`),
        nwTr(`Marks all ${count} currently flagged charges in Needs Review as recognized & safe. Previously confirmed anomalies stay under Confirmed, and you can undo any item from the Safe tab.`)
      );
      if (!yes) return;
    }
    if (!APP.spendAnomalyStatuses || typeof APP.spendAnomalyStatuses !== "object") {
      APP.spendAnomalyStatuses = {};
    }
    for (let i = 0; i < list.length; i++) {
      if (list[i] && list[i].txKey) APP.spendAnomalyStatuses[list[i].txKey] = "safe";
    }
    commitSpendAnomalyChanges(`Marked ${count} charge(s) as recognized & safe`, "ok");
  }

  function fmtDueCountdown(daysUntil) {
    if (daysUntil < 0) return nwTr("Due soon");
    if (daysUntil === 0) return nwTr("Due today");
    if (daysUntil === 1) return nwTr("Tomorrow");
    return isZh() ? `${daysUntil}天后` : `In ${daysUntil}d`;
  }

  function renderSpendingIntelPanels() {
    const intel = getSpendingIntelligenceData();
    if (!intel) return;
    renderSpendingRecurringCard(intel);
    renderSpendingAnomalyCard(intel);
  }

  function renderSpendingRecurringCard(intel) {
    const rec = intel.recurring;
    const listEl = document.getElementById("spend-recurring-list");
    const subEl = document.getElementById("spend-rec-summary");
    const kpiEl = document.getElementById("spend-rec-kpi");
    const winSel = document.getElementById("spend-rec-window");
    if (!listEl) return;

    const tab = APP.spendRecTab || "upcoming";
    if (winSel) {
      winSel.value = String(rec.upcomingDays || 30);
      winSel.hidden = tab !== "upcoming";
    }
    if (kpiEl) {
      kpiEl.textContent = `${fmtMoney(rec.estMonthlyTotal, { compact: true })}/${isZh() ? "月" : "mo"}`;
      kpiEl.title = nwTr(`Estimated recurring spend: ${fmtMoney(rec.estMonthlyTotal)}/mo (${fmtMoney(rec.estAnnualTotal)}/yr)`);
    }

    document.querySelectorAll("#spend-rec-tabs .seg-btn").forEach((b) => {
      const t = b.dataset.rectab;
      b.classList.toggle("active", t === tab);
      if (t === "upcoming") b.textContent = `${nwTr("Upcoming")} (${rec.upcomingCount})`;
      else if (t === "all") b.textContent = `${nwTr("All Active")} (${rec.activeCount})`;
      else if (t === "paused") b.textContent = `${nwTr("Paused")} (${rec.pausedCount})`;
    });

    if (subEl) {
      clearEl(subEl);
      if (tab === "upcoming") {
        subEl.appendChild(el("span", {
          text: isZh()
            ? `未来 ${rec.upcomingDays} 天预计 ${rec.upcomingCount} 笔入账 • 合计约 ${fmtMoney(rec.upcomingTotal)}`
            : `Next ${rec.upcomingDays}d: ${rec.upcomingCount} incoming charge(s) • Est. ${fmtMoney(rec.upcomingTotal)}`,
          "data-no-i18n": true,
        }));
        subEl.appendChild(el("span", {
          class: "mono",
          text: isZh()
            ? `年化约 ${fmtMoney(rec.estAnnualTotal, { compact: true })}/年`
            : `Est. ${fmtMoney(rec.estAnnualTotal, { compact: true })}/yr`,
          "data-no-i18n": true,
        }));
      } else if (tab === "all") {
        subEl.appendChild(el("span", {
          text: isZh()
            ? `${rec.activeCount} 项活跃周期扣款 • 月均约 ${fmtMoney(rec.estMonthlyTotal)}`
            : `${rec.activeCount} active recurring charge(s) • Est. ${fmtMoney(rec.estMonthlyTotal)}/mo`,
          "data-no-i18n": true,
        }));
        subEl.appendChild(el("span", {
          class: "mono",
          text: isZh()
            ? `年化约 ${fmtMoney(rec.estAnnualTotal, { compact: true })}/年`
            : `${fmtMoney(rec.estAnnualTotal, { compact: true })}/yr`,
          "data-no-i18n": true,
        }));
      } else {
        subEl.appendChild(el("span", {
          text: isZh()
            ? `${rec.pausedCount} 项近期未扣款（可能已暂停或取消）`
            : `${rec.pausedCount} inactive / possibly canceled recurring charge(s)`,
          "data-no-i18n": true,
        }));
      }
    }

    const items = tab === "upcoming" ? rec.upcoming : (tab === "paused" ? rec.paused : rec.active);
    clearEl(listEl);
    if (!items.length) {
      const emptyMsg = tab === "upcoming"
        ? `No incoming recurring charges expected in the next ${rec.upcomingDays} days.`
        : (tab === "paused"
            ? "No paused or inactive recurring charges detected."
            : "No recurring charges detected yet (needs 2+ regular charges from the same merchant).");
      listEl.appendChild(el("div", { class: "muted-meta", style: { padding: "14px 8px", textAlign: "center" }, text: nwTr(emptyMsg), "data-no-i18n": true }));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const r of items) {
      const acctDisp = fmtAccountName(r.accountId, r.accountName);
      const titleChildren = [
        el("span", { class: "rail-inst-dot", style: { background: institutionColor(r.institution) } }),
        el("span", { class: "spend-rec-name", text: r.merchant, "data-no-i18n": true }),
        el("span", { class: "spend-cad-pill", text: nwTr(r.cadenceLabel), "data-no-i18n": true }),
      ];
      if (r.priceChangeAmt >= 1) {
        titleChildren.push(el("span", {
          class: "spend-hike-pill",
          text: `↑ +${fmtMoney(r.priceChangeAmt)}`,
          title: nwTr(`Latest charge rose +${r.priceChangePct}% vs prior cycle`),
          "data-no-i18n": true,
        }));
      }

      const metaTxt = tab === "upcoming"
        ? `${nwTr(r.category)} • ${institutionShort(r.institution)} • ${acctDisp} • ${nwTr("Next")} ${r.nextDate}`
        : `${nwTr(r.category)} • ${institutionShort(r.institution)} • ${acctDisp} • ${nwTr("Last")} ${r.lastDate} (${r.occurrences}×)`;

      const rightChildren = [
        el("span", {
          class: "spend-rec-amt",
          text: `${r.isVariable ? "~" : ""}${fmtMoney(r.expectedAmount)}`,
          "data-no-i18n": true,
        }),
      ];
      if (tab === "upcoming") {
        rightChildren.push(el("span", {
          class: `spend-due-pill${r.daysUntil <= 5 ? " soon" : ""}`,
          text: r.windowOccurrences > 1
            ? `${fmtDueCountdown(r.daysUntil)} (${r.windowOccurrences}×)`
            : fmtDueCountdown(r.daysUntil),
          "data-no-i18n": true,
        }));
      } else {
        rightChildren.push(el("span", {
          class: "muted-meta mono",
          text: `${fmtMoney(r.monthlyEquiv, { compact: true })}/${isZh() ? "月" : "mo"}`,
          "data-no-i18n": true,
        }));
      }

      frag.appendChild(el("div", {
        class: "spend-rec-row",
        dataset: { recSimKey: r.simKey, recStatus: r.status },
        title: nwTr(`Click to filter Transactions for ${r.merchant}`),
        onClick: () => {
          const inp = document.getElementById("spend-search");
          const qVal = r.merchant.replace(/…$/, "");
          APP.spendSearch = qVal.toLowerCase();
          APP.spendCategory = "";
          const catSel = document.getElementById("spend-cat-sel");
          if (catSel) catSel.value = "";
          if (inp) inp.value = qVal;
          APP.spendLimit = 150;
          renderSpendingLedger();
          const tblPanel = document.getElementById("sp-table-panel");
          if (tblPanel && typeof tblPanel.scrollIntoView === "function") {
            tblPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
        },
      }, [
        el("div", { class: "spend-rec-main" }, [
          el("div", { class: "spend-rec-title-row" }, titleChildren),
          el("div", { class: "spend-rec-meta", text: metaTxt, "data-no-i18n": true }),
        ]),
        el("div", { class: "spend-rec-right" }, rightChildren),
      ]));
    }
    listEl.appendChild(frag);
  }

  function renderSpendingAnomalyCard(intel) {
    const anom = intel.anomalies;
    const listEl = document.getElementById("spend-anomalies-list");
    const subEl = document.getElementById("spend-anom-summary");
    const pillEl = document.getElementById("spend-anom-alert-pill");
    if (!listEl) return;

    const revCnt = anom.needsReview.length;
    const confCnt = anom.confirmed.length;
    const safeCnt = anom.safe.length;

    if (pillEl) {
      const hasHigh = anom.needsReview.some((a) => a.severity === "high");
      pillEl.classList.remove("has-alerts", "has-warn");
      if (revCnt > 0) {
        pillEl.classList.add(hasHigh ? "has-alerts" : "has-warn");
        pillEl.textContent = isZh() ? `${revCnt} 笔待核查` : `${revCnt} to review`;
      } else if (confCnt > 0) {
        pillEl.classList.add("has-alerts");
        pillEl.textContent = isZh() ? `${confCnt} 笔已确认异常` : `${confCnt} confirmed`;
      } else {
        pillEl.textContent = nwTr("All Clear");
      }
    }

    const tab = APP.spendAnomTab || "review";
    const markAllSafeBtn = document.getElementById("btn-sp-anom-mark-all-safe");
    if (markAllSafeBtn) {
      markAllSafeBtn.hidden = !(tab === "review" && revCnt > 0);
    }
    document.querySelectorAll("#spend-anom-tabs .seg-btn").forEach((b) => {
      const t = b.dataset.anomtab;
      b.classList.toggle("active", t === tab);
      if (t === "review") b.textContent = `${nwTr("Needs Review")} (${revCnt})`;
      else if (t === "confirmed") b.textContent = `${nwTr("Confirmed")} (${confCnt})`;
      else if (t === "safe") b.textContent = `${nwTr("Safe")} (${safeCnt})`;
    });

    const items = tab === "confirmed" ? anom.confirmed : (tab === "safe" ? anom.safe : anom.needsReview);
    const itemsSum = items.reduce((s, a) => s + Number(a.absAmt || 0), 0);

    if (subEl) {
      clearEl(subEl);
      if (tab === "review") {
        subEl.appendChild(el("span", {
          text: revCnt
            ? (isZh()
                ? `检测到 ${revCnt} 笔疑似异常消费（合计 ${fmtMoney(itemsSum)}）— 请确认异常或标记正常`
                : `${revCnt} flagged charge(s) totaling ${fmtMoney(itemsSum)} — confirm genuine anomalies or mark safe`)
            : nwTr("No unreviewed charge anomalies detected in the current filter."),
          "data-no-i18n": true,
        }));
      } else if (tab === "confirmed") {
        subEl.appendChild(el("span", {
          text: confCnt
            ? (isZh()
                ? `已确认 ${confCnt} 笔异常消费（合计 ${fmtMoney(itemsSum)}），待向银行申诉或处理`
                : `${confCnt} confirmed anomaly charge(s) totaling ${fmtMoney(itemsSum)} flagged for bank follow-up`)
            : nwTr("No confirmed anomalies yet."),
          "data-no-i18n": true,
        }));
      } else {
        subEl.appendChild(el("span", {
          text: isZh()
            ? `${safeCnt} 笔已标记正常/已解决 • ${anom.trustedMerchants.length} 个已信任商户`
            : `${safeCnt} recognized/resolved charge(s) • ${anom.trustedMerchants.length} trusted entity(ies)`,
          "data-no-i18n": true,
        }));
      }
    }

    clearEl(listEl);
    const frag = document.createDocumentFragment();
    if (!items.length) {
      const emptyMsg = tab === "review"
        ? "All clear — no unreviewed unknown entities, duplicate charges, or unusual spikes."
        : (tab === "confirmed"
            ? "No confirmed anomalies. Click \"Confirm Anomaly\" on any suspicious charge to track it here."
            : "No charges marked safe or resolved yet.");
      frag.appendChild(el("div", { class: "muted-meta", style: { padding: "14px 8px", textAlign: "center" }, text: nwTr(emptyMsg), "data-no-i18n": true }));
    } else {
      for (const a of items) {
        const acctDisp = fmtAccountName(a.accountId, a.accountName);
        const rowCls = [
          "spend-anom-row",
          a.severity === "high" ? "sev-high" : "sev-med",
          a.status === "confirmed_anomaly" ? "st-confirmed" : "",
          (a.status === "safe" || a.status === "resolved") ? "st-safe" : "",
        ].filter(Boolean).join(" ");

        const pillCls = [
          "spend-anom-reason-pill",
          a.severity === "high" ? "sev-high" : "",
          (a.status === "safe" || a.status === "resolved") ? "st-safe" : "",
        ].filter(Boolean).join(" ");

        const statusBadge = a.status === "confirmed_anomaly"
          ? el("span", { class: "spend-anom-reason-pill sev-high", text: nwTr("Confirmed Anomaly"), "data-no-i18n": true })
          : (a.status === "resolved"
              ? el("span", { class: "spend-anom-reason-pill st-safe", text: nwTr("Resolved"), "data-no-i18n": true })
              : (a.status === "safe"
                  ? el("span", { class: "spend-anom-reason-pill st-safe", text: nwTr("Recognized Safe"), "data-no-i18n": true })
                  : null));

        const titleLine = [
          el("span", { class: pillCls, text: nwTr(a.primaryLabel), "data-no-i18n": true }),
        ];
        if (statusBadge) titleLine.push(statusBadge);
        titleLine.push(el("span", { class: "spend-rec-name", text: a.merchant, "data-no-i18n": true }));

        const btns = [];
        if (a.status === "unreviewed") {
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn btn-confirm-anom",
            dataset: { anomAct: "confirm", txKey: a.txKey },
            text: nwTr("⚠ Confirm Anomaly"),
            title: nwTr("Confirm this charge is an anomaly / unauthorized for follow-up"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "confirm", a.simKey),
          }));
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn btn-mark-safe",
            dataset: { anomAct: "safe", txKey: a.txKey },
            text: nwTr("✓ Mark Safe"),
            title: nwTr("Mark this charge as recognized and legitimate"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "safe", a.simKey),
          }));
          if (a.hasUnknownEntity) {
            btns.push(el("button", {
              type: "button",
              class: "spend-anom-btn",
              dataset: { anomAct: "trust", txKey: a.txKey, simKey: a.simKey },
              text: nwTr("Trust Entity"),
              title: nwTr("Mark safe and always trust future charges from this entity"),
              "data-no-i18n": true,
              onClick: () => setSpendingAnomalyAction(a.txKey, "trust", a.simKey),
            }));
          }
        } else if (a.status === "confirmed_anomaly") {
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn btn-mark-safe",
            dataset: { anomAct: "resolved", txKey: a.txKey },
            text: nwTr("✓ Mark Resolved"),
            title: nwTr("Mark this confirmed anomaly as resolved"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "resolved", a.simKey),
          }));
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn",
            dataset: { anomAct: "undo", txKey: a.txKey },
            text: nwTr("Undo"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "undo", a.simKey),
          }));
        } else {
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn btn-confirm-anom",
            dataset: { anomAct: "confirm", txKey: a.txKey },
            text: nwTr("⚠ Confirm Anomaly"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "confirm", a.simKey),
          }));
          btns.push(el("button", {
            type: "button",
            class: "spend-anom-btn",
            dataset: { anomAct: "undo", txKey: a.txKey },
            text: nwTr("Undo"),
            "data-no-i18n": true,
            onClick: () => setSpendingAnomalyAction(a.txKey, "undo", a.simKey),
          }));
        }

        frag.appendChild(el("div", {
          class: rowCls,
          dataset: { txKey: a.txKey, anomCode: a.primaryCode, anomStatus: a.status },
        }, [
          el("div", { class: "spend-anom-top" }, [
            el("div", { class: "spend-anom-head-left" }, [
              el("div", { class: "spend-anom-title-line" }, titleLine),
              el("div", {
                class: "spend-rec-meta",
                text: `${a.date} • ${institutionShort(a.institution)} • ${acctDisp} • ${nwTr(a.category)}`,
                "data-no-i18n": true,
              }),
            ]),
            el("div", { class: "spend-rec-amt neg", text: fmtMoney(a.amount, { signed: true }), "data-no-i18n": true }),
          ]),
          el("div", { class: "spend-anom-detail", text: nwTr(a.detail), "data-no-i18n": true }),
          el("div", { class: "spend-anom-actions" }, [
            el("div", { class: "spend-anom-btn-group" }, btns),
          ]),
        ]));
      }
    }

    if (tab === "safe" && anom.trustedMerchants.length > 0) {
      const stripChildren = [
        el("span", { text: `${nwTr("Trusted entities")}:`, "data-no-i18n": true }),
      ];
      for (const sk of anom.trustedMerchants) {
        stripChildren.push(el("span", { class: "spend-trusted-chip" }, [
          document.createTextNode(sk),
          el("button", {
            type: "button",
            class: "spend-trusted-rm",
            title: nwTr(`Remove ${sk} from Trusted Entities`),
            "aria-label": `Remove ${sk}`,
            text: "×",
            dataset: { untrustSim: sk },
            onClick: () => removeTrustedSpendMerchant(sk),
          }),
        ]));
      }
      frag.appendChild(el("div", { class: "spend-trusted-strip", id: "spend-trusted-strip" }, stripChildren));
    }

    listEl.appendChild(frag);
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

    const matchedRows = [];
    const catCfg = getActiveSpendCategoryConfig();

    for (let i = 0; i < srcIndices.length; i++) {
      const tx = allTxs[srcIndices[i]];
      if (!tx) continue;
      const acct = acctMap[tx.accountId];
      const cls = MAIN_KERNEL.classifySpendRole(tx, acct, catCfg);
      if (typeFilter === "spending" && cls.role !== "spending" && cls.role !== "refund") continue;
      if (typeFilter === "income" && cls.role !== "income") continue;
      if (catFilter && cls.category !== catFilter) continue;
      if (q) {
        const hay = `${cls.merchant} ${cls.category} ${tx.action || ""} ${fmtAccountName(tx.accountId, tx.accountName || "")} ${(acct && acct.institution) || ""}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      matchedRows.push({
        tx,
        acct,
        cls,
        dateStr: String(tx.date || ""),
        amtNum: Number(tx.amount || 0),
        absAmt: Math.abs(Number(tx.amount || 0)),
        orig: i,
      });
    }

    syncSpendSortControls();
    const { key: sortKey, dir: sortDir } = APP.spendSort || { key: "date", dir: "desc" };
    const mult = sortDir === "asc" ? 1 : -1;
    matchedRows.sort((a, b) => {
      if (sortKey === "amount") {
        if (a.absAmt !== b.absAmt) return (a.absAmt - b.absAmt) * mult;
        if (a.amtNum !== b.amtNum) return b.amtNum - a.amtNum;
        if (a.dateStr !== b.dateStr) return a.dateStr < b.dateStr ? 1 : -1;
        return a.orig - b.orig;
      }
      if (a.dateStr !== b.dateStr) return (a.dateStr < b.dateStr ? -1 : 1) * mult;
      if (a.absAmt !== b.absAmt) return b.absAmt - a.absAmt;
      return a.orig - b.orig;
    });

    const totalMatches = matchedRows.length;
    const pageRows = matchedRows.slice(0, limit);

    spendCurrentTotal = totalMatches;
    if (pill) pill.textContent = totalMatches.toLocaleString("en-US");
    clearEl(tbody);

    if (!totalMatches) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: 6, class: "table-empty-cell", text: "No spending or income rows match your current filter." }),
      ]));
      return;
    }

    const intel = getSpendingIntelligenceData();
    const recBySim = (intel && intel.recurring && intel.recurring.bySimKey) || {};
    const anomByTx = (intel && intel.anomalies && intel.anomalies.byTxKey) || {};

    const frag = document.createDocumentFragment();
    for (const { tx, acct, cls } of pageRows) {
      const instName = (acct && acct.institution) || "Bank";
      const roleCls = cls.role === "income" ? "income" : (cls.role === "refund" ? "buy" : (cls.role === "transfer" ? "" : "outflow"));
      const roleLbl = cls.role === "income" ? "Income" : (cls.role === "refund" ? "Refund" : (cls.role === "transfer" ? "Transfer" : "Spending"));
      const amtNum = Number(tx.amount || 0);
      const amtCls = cls.role === "income" || cls.role === "refund" ? "pos" : (cls.role === "transfer" ? "muted" : "neg");

      const catColor = cls.role === "spending" || cls.role === "refund"
        ? spendingCategoryColor(cls.category)
        : (cls.role === "income" ? "#089981" : "#64748b");
      const editTitle = cls.overrideSource === "rule"
        ? `Click to change category (Rule: "${cls.matchedRulePattern}")`
        : (cls.overrideSource === "tx"
            ? "Click to change category (Custom override)"
            : "Click to change category");

      const merchChildren = [document.createTextNode(cls.merchant)];
      const recMatch = cls.role === "spending" ? recBySim[cls.simKey] : null;
      if (recMatch) {
        merchChildren.push(el("span", {
          class: "tx-flag-badge tx-flag-rec",
          title: nwTr(`Recurring (${recMatch.cadenceLabel}) — next expected ${recMatch.nextDate}`),
          text: "↻",
          "data-no-i18n": true,
        }));
      }
      const anomMatch = anomByTx[cls.txKey];
      if (anomMatch && (anomMatch.status === "unreviewed" || anomMatch.status === "confirmed_anomaly")) {
        merchChildren.push(el("button", {
          type: "button",
          class: `tx-flag-badge tx-flag-anom${anomMatch.severity === "high" ? " sev-high" : ""}${anomMatch.status === "confirmed_anomaly" ? " st-confirmed" : ""}`,
          title: nwTr(`${anomMatch.primaryLabel}: ${anomMatch.detail} — click to review`),
          text: anomMatch.status === "confirmed_anomaly" ? "⚠!" : "⚠",
          "data-no-i18n": true,
          onClick: () => {
            APP.spendAnomTab = anomMatch.status === "confirmed_anomaly" ? "confirmed" : "review";
            renderSpendingIntelPanels();
            const anomCard = document.getElementById("sp-anomaly-card");
            if (anomCard && typeof anomCard.scrollIntoView === "function") {
              anomCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
          },
        }));
      }

      frag.appendChild(el("tr", { dataset: { txKey: cls.txKey || "" } }, [
        el("td", { class: "mono", text: tx.date }),
        el("td", { title: `${instName} — ${fmtAccountName(tx.accountId, tx.accountName)}` }, [
          el("span", { class: "rail-inst-dot", style: { background: institutionColor(instName), marginRight: "5px" } }),
          document.createTextNode(`${institutionShort(instName)} • ${fmtAccountName(tx.accountId, tx.accountName)}`),
        ]),
        el("td", { title: tx.description || tx.action }, merchChildren),
        el("td", {}, [
          el("button", {
            type: "button",
            class: `cat-badge cat-badge-editable${cls.overrideSource ? " is-custom" : ""}`,
            style: { borderColor: catColor + "66" },
            title: editTitle,
            dataset: { txKey: cls.txKey || "", spendCat: cls.category },
            onClick: () => openSpendCategoryEditor(tx, acct, cls),
          }, [
            el("span", { class: "cat-badge-dot", style: { background: catColor } }),
            el("span", { class: "cat-badge-txt", text: cls.category }),
            el("span", { class: "cat-badge-edit-ic", text: "✎", "aria-hidden": "true", "data-no-i18n": true }),
          ]),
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
    if (isZh()) translateDomTree(tbody);
  }
