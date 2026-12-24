  // --- Holdings View Controller (Treemap controls + Sortable/Filterable Positions Table) ---
  let holdingsSearchTimer = null;
  let holdingsScrollBound = false;
  let holdingsCurrentTotal = 0;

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
    if (refQBtn) refQBtn.hidden = !APP.serverMode;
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
      if (q && !`${p.symbol} ${p.description} ${p.accountName} ${inst} ${p.assetClass}`.toLowerCase().includes(q)) return false;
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
      const acctCell = (!APP.holdingsAggregate && instName)
        ? el("td", { class: "acct-cell", title: `${instName} — ${p.accountName}` }, [
            el("span", { class: "rail-inst-dot", style: { background: institutionColor(instName), marginRight: "5px" } }),
            document.createTextNode(`${institutionShort(instName)} • ${p.accountName}`),
          ])
        : el("td", { class: "acct-cell", text: p.accountName, title: p.accountName });
      const tr = el("tr", {}, [
        el("td", {}, [
          el("div", { class: "sym-cell" }, [
            el("span", { class: "sym-ticker", text: p.symbol + (p.isCoreCash ? " ★" : "") }),
            el("span", { class: "sym-desc", text: p.description, title: p.description }),
          ]),
        ]),
        acctCell,
        el("td", {}, [
          el("span", { class: "cat-badge", style: { borderColor: assetClassColor(p.assetClass) + "66" }, text: p.assetClass }),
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
              title: nwTr(`${p.extSession === "pre" ? "Pre-Market" : "After-Hours"}: ${fmtPrice(p.extBasePrice)} → ${fmtPrice(p.extPrice)} (${fmtPct(p.extChangePct)})${p.extTime ? ` • ${fmtLocalDateTime(p.extTime)}` : ""}`),
            }, [
              el("div", { class: "ext-cell" }, [
                el("span", { text: fmtMoney(p.extGain, { signed: true }) }),
                el("span", { class: "ext-sub-tag", text: `${p.extSession === "pre" ? "PM" : "AH"} ${fmtPrice(p.extPrice)} (${fmtPct(p.extChangePct, { decimals: 1 })})` }),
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
  }
