  // --- Holdings View Controller (Treemap controls + Sortable/Filterable Positions Table) ---
  let holdingsSearchTimer = null;
  let holdingsScrollBound = false;
  let holdingsCurrentTotal = 0;
  let holdingClassEditCtx = null; // { pos, symUp, isAggregated, matchingPositions }

  function getAllAvailableCustomHoldingClasses() {
    const std = new Set(HOLDING_ASSET_CLASSES);
    const custom = new Set();
    for (const v of Object.values(APP.holdingClassOverrides || {})) {
      const s = String(v || "").trim();
      if (s && !std.has(s)) custom.add(s);
    }
    return Array.from(custom).sort((a, b) => a.localeCompare(b));
  }

  function findPositionsForSymbol(symUp) {
    const target = String(symUp || "").trim().toUpperCase();
    if (!target) return [];
    const list = (APP.vault && APP.vault.positions) || [];
    const acctMap = (APP.derived && APP.derived.accountById) || {};
    const ovMap = APP.holdingClassOverrides || {};
    const out = [];
    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      if (!p) continue;
      if (String(p.symbol || "").trim().toUpperCase() !== target) continue;
      const acct = acctMap[p.accountId];
      const res = MAIN_KERNEL.resolveHoldingAssetClass(p, ovMap);
      out.push({
        raw: p,
        acct,
        accountId: p.accountId || "",
        accountName: (acct && acct.name) || p.accountName || p.accountId || "",
        institution: (acct && acct.institution) || "",
        currentValue: Number(p.currentValue || 0),
        assetClass: res.assetClass,
        defaultAssetClass: res.defaultAssetClass,
        overrideSource: res.overrideSource,
      });
    }
    out.sort((a, b) => b.currentValue - a.currentValue);
    return out;
  }

  function commitHoldingClassChanges() {
    APP.vault.settings = Object.assign({}, APP.vault.settings, {
      holdingClassOverrides: Object.assign({}, APP.holdingClassOverrides || {}),
    });
    if (typeof treemapChart !== "undefined" && treemapChart) treemapChart.lastDrawKey = "";
    if (typeof donutChart !== "undefined" && donutChart) donutChart.lastDrawKey = "";
    if (typeof flowCanvas !== "undefined" && flowCanvas) flowCanvas.lastDrawKey = "";
    if (typeof persistVault === "function") {
      persistVault({ replaceFull: false, settingsOnly: true });
    } else if (typeof scheduleSettingsSave === "function") {
      scheduleSettingsSave();
    }
    notify("update");
  }

  function populateHoldingClassSelect(sel, currentClass) {
    if (!sel) return;
    clearEl(sel);
    const customClasses = getAllAvailableCustomHoldingClasses();
    const opts = [...HOLDING_ASSET_CLASSES, ...customClasses];
    const grp = el("optgroup", { label: nwTr("Asset Classes") });
    for (const c of opts) {
      grp.appendChild(el("option", { value: c, text: nwTr(c), "data-no-i18n": true }));
    }
    sel.appendChild(grp);
    sel.appendChild(el("option", { value: "__custom__", text: nwTr("+ Custom Asset Class…"), "data-no-i18n": true }));

    if (currentClass && opts.includes(currentClass)) {
      sel.value = currentClass;
    } else if (currentClass) {
      sel.value = "__custom__";
    } else {
      sel.value = "US Equities";
    }
  }

  function syncHoldingClassSwatch() {
    const sel = document.getElementById("hc-class-sel");
    const customWrap = document.getElementById("hc-custom-wrap");
    const customIn = document.getElementById("hc-custom-in");
    const swatch = document.getElementById("hc-swatch");
    if (!sel) return;
    const isCustom = sel.value === "__custom__";
    if (customWrap) customWrap.hidden = !isCustom;
    const clsName = isCustom ? (customIn ? customIn.value.trim() : "") : sel.value;
    if (swatch) swatch.style.background = assetClassColor(clsName || "US Equities");
  }

  function openHoldingClassEditor(pos, isAggregated) {
    const symUp = String((pos && pos.symbol) || "").trim().toUpperCase();
    if (!symUp) return;
    const matchingPositions = findPositionsForSymbol(symUp);
    holdingClassEditCtx = { pos, symUp, isAggregated: Boolean(isAggregated), matchingPositions };

    const summaryEl = document.getElementById("hc-summary");
    const sel = document.getElementById("hc-class-sel");
    const customIn = document.getElementById("hc-custom-in");
    const chk = document.getElementById("hc-all-accts-chk");
    const lbl = document.getElementById("hc-all-accts-lbl");
    const pill = document.getElementById("hc-acct-count-pill");
    const prevEl = document.getElementById("hc-accts-preview");
    const resetBtn = document.getElementById("hc-reset-btn");
    const fb = document.getElementById("hc-feedback");

    if (fb) { fb.hidden = true; fb.textContent = ""; }
    const defCls = pos.defaultAssetClass || pos.assetClass || "US Equities";
    const ovSrc = pos.assetClassOverrideSource || null;

    if (summaryEl) {
      clearEl(summaryEl);
      summaryEl.appendChild(el("div", { class: "spend-cat-tx-top" }, [
        el("div", { class: "spend-cat-tx-merch", text: symUp + (pos.isCoreCash ? " ★" : ""), "data-no-i18n": true }),
        el("div", { class: "mono spend-cat-tx-amt", text: fmtMoney(pos.currentValue || 0) }),
      ]));
      if (pos.description && pos.description.toUpperCase() !== symUp) {
        summaryEl.appendChild(el("div", { class: "spend-cat-tx-meta", text: pos.description, "data-no-i18n": true }));
      }
      if (!isAggregated && pos.accountName) {
        summaryEl.appendChild(el("div", { class: "spend-cat-tx-raw muted", text: fmtAccountName(pos.accountId, pos.accountName), "data-no-i18n": true }));
      }
      const defMeta = ovSrc === "acct"
        ? `Auto-detected: ${defCls} • Account override`
        : (ovSrc === "symbol"
            ? `Auto-detected: ${defCls} • Custom override`
            : `Auto-detected: ${defCls}`);
      summaryEl.appendChild(el("div", { class: "spend-cat-tx-default muted", text: defMeta }));
    }

    populateHoldingClassSelect(sel, pos.assetClass);
    if (customIn) {
      customIn.value = sel && sel.value === "__custom__" ? (pos.assetClass || "") : "";
    }
    syncHoldingClassSwatch();

    const acctCnt = Math.max(1, matchingPositions.length);
    if (pill) pill.textContent = String(acctCnt);
    if (chk) {
      chk.disabled = Boolean(isAggregated && !pos.accountId);
      chk.checked = Boolean(isAggregated || ovSrc !== "acct");
    }
    if (lbl) {
      lbl.textContent = acctCnt > 1
        ? `Apply to all ${acctCnt} accounts holding ${symUp} & future syncs`
        : `Apply to ${symUp} across all accounts & future syncs`;
    }
    if (prevEl) {
      clearEl(prevEl);
      if (matchingPositions.length > 1) {
        prevEl.hidden = false;
        for (const m of matchingPositions.slice(0, 6)) {
          const mDispName = fmtAccountName(m.accountId, m.accountName);
          prevEl.appendChild(el("div", { class: "hc-acct-preview-row" }, [
            el("span", { class: "spend-cat-prev-merch", text: m.institution ? `${institutionShort(m.institution)} • ${mDispName}` : mDispName, "data-no-i18n": true }),
            el("span", { class: "spend-cat-prev-cat", text: m.assetClass }),
            el("span", { class: "mono spend-cat-prev-amt", text: fmtMoney(m.currentValue) }),
          ]));
        }
        if (matchingPositions.length > 6) {
          prevEl.appendChild(el("div", {
            class: "spend-cat-preview-more muted",
            text: `+ ${matchingPositions.length - 6} more accounts`,
          }));
        }
      } else {
        prevEl.hidden = true;
      }
    }

    const hasAnyOvForSym = Boolean(
      ovSrc
      || (APP.holdingClassOverrides && Object.prototype.hasOwnProperty.call(APP.holdingClassOverrides, symUp))
      || (pos.accountId && APP.holdingClassOverrides && Object.prototype.hasOwnProperty.call(APP.holdingClassOverrides, `${pos.accountId}|${symUp}`))
    );
    if (resetBtn) resetBtn.hidden = !hasAnyOvForSym;

    openModal("holding-class-modal");
    if (sel) sel.focus();
  }

  function openHoldingOverridesModal() {
    renderHoldingOverridesModalBody();
    openModal("holding-overrides-modal");
  }

  function renderHoldingOverridesModalBody() {
    const body = document.getElementById("ho-body");
    const clearAllBtn = document.getElementById("ho-clear-all-btn");
    if (!body) return;
    clearEl(body);

    const ovMap = APP.holdingClassOverrides || {};
    const entries = Object.entries(ovMap).sort((a, b) => a[0].localeCompare(b[0]));
    if (clearAllBtn) clearAllBtn.hidden = entries.length === 0;

    if (!entries.length) {
      body.appendChild(el("div", { class: "muted", style: { padding: "8px 0" }, text: "No custom holding asset class overrides yet. Click any Class badge in the Positions Ledger to change it." }));
      return;
    }

    const acctMap = (APP.derived && APP.derived.accountById) || {};
    const list = el("div", { class: "spend-rules-list" });
    for (const [key, clsName] of entries) {
      let symLbl = key;
      let scopeLbl = "All accounts";
      if (key.includes("|")) {
        const idxBar = key.indexOf("|");
        const aid = key.slice(0, idxBar);
        symLbl = key.slice(idxBar + 1);
        const aObj = acctMap[aid];
        scopeLbl = aObj ? fmtAccountName(aObj) : fmtAccountName(aid, aid);
      }
      const clsColor = assetClassColor(clsName);
      list.appendChild(el("div", { class: "spend-rule-row" }, [
        el("div", { class: "spend-rule-info" }, [
          el("span", { class: "spend-rule-pat mono", text: symLbl, "data-no-i18n": true }),
          el("span", { class: "muted", text: " → ", "data-no-i18n": true }),
          el("span", {
            class: "cat-badge",
            style: { borderColor: clsColor + "66" },
            text: clsName,
          }),
          el("span", { class: "spend-rule-cnt muted", text: scopeLbl, ...(key.includes("|") ? { "data-no-i18n": true } : {}) }),
        ]),
        el("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          text: "Delete",
          onClick: () => {
            delete APP.holdingClassOverrides[key];
            commitHoldingClassChanges();
            renderHoldingOverridesModalBody();
            showToast(`Removed asset class override for ${symLbl}`, "ok", 3200);
          },
        }),
      ]));
    }
    body.appendChild(list);

    const modal = document.getElementById("holding-overrides-modal");
    if (modal && !modal.hidden && isZh()) translateDomTree(modal);
  }

  function initHoldingClassModals() {
    const sel = document.getElementById("hc-class-sel");
    const customIn = document.getElementById("hc-custom-in");
    const chk = document.getElementById("hc-all-accts-chk");
    const form = document.getElementById("hc-form");
    const resetBtn = document.getElementById("hc-reset-btn");
    const ovBtn = document.getElementById("holdings-overrides-btn");
    const clearAllBtn = document.getElementById("ho-clear-all-btn");

    if (sel) {
      sel.addEventListener("change", () => {
        syncHoldingClassSwatch();
        if (sel.value === "__custom__" && customIn) customIn.focus();
      });
    }
    if (customIn) {
      customIn.addEventListener("input", () => syncHoldingClassSwatch());
    }
    if (ovBtn) {
      ovBtn.addEventListener("click", () => openHoldingOverridesModal());
    }

    if (form) {
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!holdingClassEditCtx) return;
        const fb = document.getElementById("hc-feedback");
        const chosen = sel && sel.value === "__custom__"
          ? (customIn ? customIn.value.trim() : "")
          : (sel ? sel.value.trim() : "");
        if (!chosen) {
          if (fb) {
            fb.textContent = nwTr("Please enter an asset class name.");
            fb.className = "import-feedback err";
            fb.hidden = false;
          }
          if (customIn) customIn.focus();
          return;
        }

        const { pos, symUp, isAggregated, matchingPositions } = holdingClassEditCtx;
        const applyAll = Boolean(isAggregated || !pos.accountId || (chk && chk.checked));
        if (!APP.holdingClassOverrides || typeof APP.holdingClassOverrides !== "object") {
          APP.holdingClassOverrides = {};
        }

        if (applyAll) {
          // Clear any per-account overrides for this ticker so all accounts unify cleanly
          for (const k of Object.keys(APP.holdingClassOverrides)) {
            if (k.endsWith(`|${symUp}`)) delete APP.holdingClassOverrides[k];
          }
          const allMatchDefault = matchingPositions.length > 0 && matchingPositions.every((m) => m.defaultAssetClass === chosen);
          if (allMatchDefault) {
            delete APP.holdingClassOverrides[symUp];
          } else {
            APP.holdingClassOverrides[symUp] = chosen;
          }
          commitHoldingClassChanges();
          closeModal("holding-class-modal");
          showToast(
            matchingPositions.length > 1
              ? `Updated ${symUp} (${matchingPositions.length} accounts) to ${chosen}`
              : `Updated ${symUp} class to ${chosen}`,
            "ok",
            3600
          );
        } else {
          const acctKey = `${pos.accountId}|${symUp}`;
          const fallbackCls = APP.holdingClassOverrides[symUp] || pos.defaultAssetClass || "US Equities";
          if (chosen === fallbackCls) {
            delete APP.holdingClassOverrides[acctKey];
          } else {
            APP.holdingClassOverrides[acctKey] = chosen;
          }
          commitHoldingClassChanges();
          closeModal("holding-class-modal");
          showToast(`Updated ${symUp} (${fmtAccountName(pos.accountId, pos.accountName)}) to ${chosen}`, "ok", 3600);
        }
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        if (!holdingClassEditCtx) return;
        const { pos, symUp, isAggregated } = holdingClassEditCtx;
        const applyAll = Boolean(isAggregated || !pos.accountId || (chk && chk.checked));
        if (!APP.holdingClassOverrides) APP.holdingClassOverrides = {};
        if (pos.accountId) {
          delete APP.holdingClassOverrides[`${pos.accountId}|${symUp}`];
        }
        if (applyAll || pos.assetClassOverrideSource === "symbol") {
          delete APP.holdingClassOverrides[symUp];
          for (const k of Object.keys(APP.holdingClassOverrides)) {
            if (k.endsWith(`|${symUp}`)) delete APP.holdingClassOverrides[k];
          }
        }
        commitHoldingClassChanges();
        closeModal("holding-class-modal");
        showToast(`Restored default class for ${symUp}`, "ok", 3200);
      });
    }

    if (clearAllBtn) {
      clearAllBtn.addEventListener("click", () => {
        APP.holdingClassOverrides = {};
        commitHoldingClassChanges();
        renderHoldingOverridesModalBody();
        showToast("Cleared all holding asset class overrides", "ok", 3200);
      });
    }
  }

  function initHoldingsView() {
    document.querySelectorAll("#tm-color-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.tmMetric = btn.dataset.metric;
        document.querySelectorAll("#tm-color-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        treemapChart.draw();
      });
    });

    const chkTmAgg = document.getElementById("chk-tm-aggregate");
    if (chkTmAgg) {
      chkTmAgg.addEventListener("change", () => {
        APP.tmAggregate = chkTmAgg.checked;
        treemapChart.resetFlips();
        treemapChart.draw();
      });
    }

    const refQBtn = document.getElementById("btn-refresh-quotes");
    if (refQBtn) {
      refQBtn.addEventListener("click", async () => {
        refQBtn.disabled = true;
        refQBtn.textContent = nwTr("Refreshing…");
        try {
          const res = await refreshMarketQuotes();
          showToast(nwTr(res.updated ? `Updated regular & extended quotes for ${res.updated} holding(s)` : "Quotes already up to date"), "ok");
        } catch (err) {
          showToast(err.message, "err", 4500);
        } finally {
          refQBtn.disabled = false;
          refQBtn.textContent = nwTr("Refresh Quotes");
        }
      });
    }

    const impCsvBtn = document.getElementById("btn-holdings-import-csv");
    if (impCsvBtn) {
      impCsvBtn.addEventListener("click", () => {
        const fileIn = document.getElementById("file-input");
        if (fileIn) {
          fileIn.click();
        } else {
          switchSyncModalTab("files");
          openModal("sync-modal");
        }
      });
    }

    const searchIn = document.getElementById("holdings-search");
    if (searchIn) {
      searchIn.addEventListener("input", () => {
        if (holdingsSearchTimer) clearTimeout(holdingsSearchTimer);
        holdingsSearchTimer = setTimeout(() => {
          holdingsSearchTimer = null;
          APP.holdingsSearch = searchIn.value.trim().toLowerCase();
          APP.holdingsLimit = 150;
          renderHoldingsTable();
        }, 100);
      });
    }

    const clsSel = document.getElementById("holdings-class-sel");
    if (clsSel) {
      clsSel.addEventListener("change", () => {
        APP.holdingsClass = clsSel.value;
        APP.holdingsLimit = 150;
        renderHoldingsTable();
      });
    }

    const chkGrp = document.getElementById("chk-holdings-group");
    if (chkGrp) {
      chkGrp.addEventListener("change", () => {
        APP.holdingsAggregate = chkGrp.checked;
        APP.holdingsLimit = 150;
        renderHoldingsTable();
      });
    }

    const tbl = document.getElementById("holdings-table");
    const scroller = tbl && tbl.closest(".table-wrap");
    if (scroller && !holdingsScrollBound) {
      holdingsScrollBound = true;
      scroller.addEventListener("scroll", () => {
        if (APP.activeView !== "holdings") return;
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 160) {
          if ((APP.holdingsLimit || 150) < holdingsCurrentTotal) {
            APP.holdingsLimit = (APP.holdingsLimit || 150) + 200;
            renderHoldingsTable();
          }
        }
      }, { passive: true });
    }

    document.querySelectorAll("#holdings-table thead th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.dataset.sort;
        if (APP.holdingsSort.key === key) {
          APP.holdingsSort.dir = APP.holdingsSort.dir === "desc" ? "asc" : "desc";
        } else {
          APP.holdingsSort.key = key;
          APP.holdingsSort.dir = ["symbol", "accountName", "assetClass"].includes(key) ? "asc" : "desc";
        }
        document.querySelectorAll("#holdings-table thead th.sortable").forEach((h) => {
          h.classList.remove("active-sort", "asc", "desc");
        });
        th.classList.add("active-sort", APP.holdingsSort.dir);
        renderHoldingsTable();
      });
    });

    initHoldingClassModals();
  }

  function renderHoldingsFreshnessBanner() {
    const banner = document.getElementById("holdings-freshness-banner");
    const txtEl = document.getElementById("hfb-text");
    const impBtn = document.getElementById("btn-holdings-import-csv");
    if (!banner || !txtEl || !APP.derived) return;

    const scoped = APP.derived.scopedAccounts || [];
    const delayedInsts = new Set();
    const csvActiveAccts = [];
    let latestCsvDate = "";

    for (const a of scoped) {
      if (!a) continue;
      const inst = normalizeInstitutionName(a.institution, "");
      const isDelayed = a.institutionFreshness === "delayed"
        || (Boolean(a.snapTradeId) && inst === "Fidelity" && a.institutionFreshness !== "realtime");
      if (isDelayed && inst) delayedInsts.add(inst);
      if (a.positionsSource === "positions_csv" && isDelayed) {
        csvActiveAccts.push(a);
        const d = String(a.csvOverrideDate || a.asOf || "");
        if (d > latestCsvDate) latestCsvDate = d;
      }
    }

    if (!delayedInsts.size) {
      banner.hidden = true;
      return;
    }

    const instLabel = Array.from(delayedInsts).sort().join(", ");
    banner.hidden = false;
    if (csvActiveAccts.length > 0) {
      banner.classList.add("csv-active");
      txtEl.textContent = `Intraday ${instLabel} Positions CSV active for ${csvActiveAccts.length} account(s)${latestCsvDate ? ` (${latestCsvDate})` : ""} — protected from delayed auto-sync until overnight settlement.`;
      if (impBtn) impBtn.textContent = "Update Positions CSV";
    } else {
      banner.classList.remove("csv-active");
      txtEl.textContent = `${instLabel} API is End-of-Day (Akoya) — today's trades sync overnight. Import a Fidelity Positions CSV for instant intraday holdings (protected from auto-sync overwrites).`;
      if (impBtn) impBtn.textContent = "Import Positions CSV";
    }
    translateDomTree(banner);
  }

  function renderHoldingsTable() {
    renderHoldingsFreshnessBanner();
    const tbody = document.getElementById("holdings-tbody");
    const pill = document.getElementById("holdings-count-pill");
    const clsSel = document.getElementById("holdings-class-sel");
    const refQBtn = document.getElementById("btn-refresh-quotes");
    const ovBtn = document.getElementById("holdings-overrides-btn");
    if (refQBtn) refQBtn.hidden = !APP.serverMode;
    if (ovBtn) {
      const ovCnt = Object.keys(APP.holdingClassOverrides || {}).length;
      ovBtn.hidden = ovCnt === 0;
      if (ovCnt > 0) {
        ovBtn.textContent = `Class Overrides (${ovCnt})`;
        if (isZh()) translateDomTree(ovBtn);
      }
    }
    if (!tbody || !APP.derived) return;

    const rawList = APP.holdingsAggregate ? (APP.derived.aggregatedPositions || []) : (APP.derived.positions || []);

    // Populate asset class dropdown dynamically preserving current selection
    if (clsSel) {
      const classes = Array.from(new Set(rawList.map((p) => p.assetClass))).sort();
      const prev = APP.holdingsClass;
      clearEl(clsSel);
      clsSel.appendChild(el("option", { value: "", text: "All Asset Classes" }));
      for (const c of classes) clsSel.appendChild(el("option", { value: c, text: c }));
      clsSel.value = classes.includes(prev) ? prev : "";
      APP.holdingsClass = clsSel.value;
    }

    const q = APP.holdingsSearch;
    const acctMap = APP.derived.accountById || {};
    const filtered = rawList.filter((p) => {
      if (APP.holdingsClass && p.assetClass !== APP.holdingsClass) return false;
      const inst = (acctMap[p.accountId] && acctMap[p.accountId].institution) || "";
      if (q && !`${p.symbol} ${p.description} ${fmtAccountName(p.accountId, p.accountName)} ${inst} ${p.assetClass}`.toLowerCase().includes(q)) return false;
      return true;
    });

    const { key, dir } = APP.holdingsSort;
    const mult = dir === "asc" ? 1 : -1;
    filtered.sort((a, b) => {
      const av = a[key], bv = b[key];
      if (typeof av === "string" || typeof bv === "string") {
        return String(av || "").localeCompare(String(bv || "")) * mult;
      }
      return ((Number(av) || 0) - (Number(bv) || 0)) * mult;
    });

    holdingsCurrentTotal = filtered.length;
    if (pill) pill.textContent = String(filtered.length);
    clearEl(tbody);

    if (!filtered.length) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: 12, class: "table-empty-cell", text: "No positions match your current filter. Sync connected accounts or import Positions CSV to populate holdings." }),
      ]));
      return;
    }

    const limit = APP.holdingsLimit || 150;
    const end = Math.min(filtered.length, limit);
    const frag = document.createDocumentFragment();
    for (let i = 0; i < end; i++) {
      const p = filtered[i];
      const acctObj = acctMap[p.accountId];
      const instName = acctObj ? acctObj.institution : "";
      const dispAcct = fmtAccountName(p.accountId, p.accountName);
      const acctCell = (!APP.holdingsAggregate && instName)
        ? el("td", { class: "acct-cell", title: `${instName} — ${dispAcct}` }, [
            el("span", { class: "rail-inst-dot", style: { background: institutionColor(instName), marginRight: "5px" } }),
            document.createTextNode(`${institutionShort(instName)} • ${dispAcct}`),
          ])
        : el("td", { class: "acct-cell", text: dispAcct, title: dispAcct });
      const symUp = String(p.symbol || "").trim().toUpperCase();
      const clsColor = assetClassColor(p.assetClass);
      const clsEditTitle = p.assetClassOverrideSource === "acct"
        ? "Click to change asset class (Account override)"
        : (p.assetClassOverrideSource === "symbol"
            ? "Click to change asset class (Custom override)"
            : "Click to change asset class");
      const tr = el("tr", {}, [
        el("td", {}, [
          el("div", { class: "sym-cell" }, [
            el("span", { class: "sym-ticker", text: p.symbol + (p.isCoreCash ? " ★" : "") }),
            el("span", { class: "sym-desc", text: p.description, title: p.description }),
          ]),
        ]),
        acctCell,
        el("td", {}, [
          el("button", {
            type: "button",
            class: `cat-badge cat-badge-editable${p.assetClassOverrideSource ? " is-custom" : ""}`,
            style: { borderColor: clsColor + "66" },
            title: clsEditTitle,
            dataset: { sym: symUp, acctId: p.accountId || "", assetClass: p.assetClass },
            onClick: () => openHoldingClassEditor(p, Boolean(APP.holdingsAggregate)),
          }, [
            el("span", { class: "cat-badge-dot", style: { background: clsColor } }),
            el("span", { class: "cat-badge-txt", text: p.assetClass }),
            el("span", { class: "cat-badge-edit-ic", text: "✎", "aria-hidden": "true", "data-no-i18n": true }),
          ]),
        ]),
        el("td", { class: "num", text: fmtQty(p.quantity) }),
        el("td", {
          class: "num",
          text: fmtPrice(p.lastPrice),
          title: (p.priceSource === "market_quote" && p.brokerPrice)
            ? `Live market quote (broker feed lagged at ${fmtPrice(p.brokerPrice)})`
            : "",
        }),
        el("td", { class: "num", text: p.isCoreCash ? "$1.00" : fmtPrice(p.avgCost) }),
        el("td", { class: "num", style: { fontWeight: "700" }, text: fmtMoney(p.currentValue) }),
        el("td", {
          class: `num ${p.dayGain > 0 ? "pos" : (p.dayGain < 0 ? "neg" : "muted")}`,
          text: fmtMoney(p.dayGain, { signed: true }),
          title: p.todayBuyQty
            ? `${fmtPct(p.dayGainPct)} of cost basis • Bought ${fmtQty(p.todayBuyQty)} today @ ${fmtPrice(p.todayBuyAvgPrice)}${p.marketQuotePrice ? ` → ${fmtPrice(p.marketQuotePrice)}` : ""}`
            : (p.prevClose
                ? `${fmtPct(p.dayGainPct)} of cost basis • Prev close ${fmtPrice(p.prevClose)}${p.marketQuotePrice ? ` → ${fmtPrice(p.marketQuotePrice)}` : ""}`
                : `${fmtPct(p.dayGainPct)} of cost basis`),
        }),
        p.hasExtQuote
          ? el("td", {
              class: `num ${p.extGain > 0 ? "pos" : (p.extGain < 0 ? "neg" : "muted")}`,
              title: nwTr(`${p.extSession === "pre" ? "Pre-Market" : (p.extSession === "weekend" ? "24/7 Weekend" : (p.extSession === "holiday" ? "24/7 Holiday" : "After-Hours"))}: ${fmtPrice(p.extBasePrice)} → ${fmtPrice(p.extPrice)} (${fmtPct(p.extChangePct)})${p.extProxy ? ` • Hyperliquid ${p.extProxy}` : ""}${p.extTime ? ` • ${fmtLocalDateTime(p.extTime)}` : ""}`),
            }, [
              el("div", { class: "ext-cell" }, [
                el("span", { text: fmtMoney(p.extGain, { signed: true }) }),
                el("span", { class: "ext-sub-tag", text: `${p.extSession === "pre" ? "PM" : ((p.extSession === "weekend" || p.extSession === "holiday") ? "24/7" : "AH")} ${fmtPrice(p.extPrice)} (${fmtPct(p.extChangePct, { decimals: 1 })})` }),
              ]),
            ])
          : el("td", { class: "num muted", text: "--" }),
        el("td", { class: `num ${p.totalGain > 0 ? "pos" : (p.totalGain < 0 ? "neg" : "muted")}`, text: fmtMoney(p.totalGain, { signed: true }) }),
        el("td", { class: `num ${p.totalGainPct > 0 ? "pos" : (p.totalGainPct < 0 ? "neg" : "muted")}`, text: fmtPct(p.totalGainPct) }),
        el("td", { class: "num", text: `${(p.weight || 0).toFixed(2)}%` }),
      ]);
      frag.appendChild(tr);
    }
    if (filtered.length > limit) {
      const rem = filtered.length - limit;
      frag.appendChild(el("tr", {}, [
        el("td", { colspan: 12, style: { textAlign: "center", padding: "10px" } }, [
          el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit} of ${filtered.length} holdings` }),
          el("button", {
            type: "button",
            class: "btn-secondary btn-sm",
            text: `Load ${Math.min(250, rem)} More`,
            onClick: () => {
              APP.holdingsLimit = limit + 250;
              renderHoldingsTable();
            },
          }),
        ]),
      ]));
    }
    tbody.appendChild(frag);
    if (isZh()) translateDomTree(tbody);
  }
