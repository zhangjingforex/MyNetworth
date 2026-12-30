  // --- Trading & Orders View + Cash Flow View Controllers ---
  let trSearchTimer = null;
  let trScrollBound = false;
  let trCurrentTotal = 0;
  let trBottomPrevBeforeRepMax = "normal";

  function applyTradingWindowLayout() {
    const chartPanel = document.getElementById("tr-chart-panel");
    const bottomPanel = document.getElementById("tr-bottom-panel");
    const aiPane = document.getElementById("trading-ai-pane");
    const repCard = document.getElementById("tr-ai-report-card");
    const cWin = APP.trChartWin || "normal";
    const bWin = APP.trBottomWin || "normal";
    const rWin = APP.trAiReportWin || "normal";

    if (chartPanel) {
      chartPanel.classList.toggle("win-minimized", cWin === "minimized");
      chartPanel.classList.toggle("win-maximized", cWin === "maximized");
      chartPanel.classList.toggle("win-hidden-by-max", bWin === "maximized");
    }
    if (bottomPanel) {
      bottomPanel.classList.toggle("win-minimized", bWin === "minimized");
      bottomPanel.classList.toggle("win-maximized", bWin === "maximized");
      bottomPanel.classList.toggle("win-hidden-by-max", cWin === "maximized");
    }
    if (aiPane) {
      aiPane.classList.toggle("report-maximized", rWin === "maximized");
    }
    if (repCard) {
      repCard.classList.toggle("win-minimized", rWin === "minimized");
      repCard.classList.toggle("win-maximized", rWin === "maximized");
    }

    const syncBtn = (id, active, symActive, symIdle, tipActive, tipIdle) => {
      const btn = document.getElementById(id);
      if (!btn) return;
      btn.classList.toggle("active", Boolean(active));
      btn.setAttribute("aria-pressed", String(Boolean(active)));
      btn.textContent = active ? symActive : symIdle;
      btn.title = nwTr(active ? tipActive : tipIdle);
    };
    syncBtn("btn-tr-chart-min", cWin === "minimized", "＋", "─", "Restore Realized P&L window", "Minimize to title bar");
    syncBtn("btn-tr-chart-max", cWin === "maximized", "⤡", "⤢", "Restore split view", "Maximize to full space");
    syncBtn("btn-tr-bottom-min", bWin === "minimized", "＋", "─", "Restore window", "Minimize to title bar");
    syncBtn("btn-tr-bottom-max", bWin === "maximized", "⤡", "⤢", "Restore split view", "Maximize to full space");
    syncBtn("btn-tr-ai-rep-min", rWin === "minimized", "＋", "─", "Restore AI report", "Minimize AI report to title bar");
    syncBtn("btn-tr-ai-rep-max", rWin === "maximized", "⤡", "⤢", "Restore AI analysis layout", "Maximize AI report to full space");

    // Redraw chart canvas smoothly at its new dimensions whenever visible
    if (APP.activeView === "trading" && cWin !== "minimized" && bWin !== "maximized") {
      requestAnimationFrame(() => {
        if (typeof tradingChart !== "undefined" && tradingChart) {
          tradingChart.lastDrawKey = "";
          tradingChart.draw();
        }
      });
    }
  }

  function initTradingAndCashflowViews() {
    // Window resize controls (Minimize / Maximize / Restore) for Realized P&L, Ledger/AI Analysis & AI Report
    const bindClick = (id, fn) => {
      const btn = document.getElementById(id);
      if (btn) btn.addEventListener("click", fn);
    };
    bindClick("btn-tr-chart-min", () => {
      APP.trChartWin = APP.trChartWin === "minimized" ? "normal" : "minimized";
      applyTradingWindowLayout();
    });
    bindClick("btn-tr-chart-max", () => {
      if (APP.trChartWin === "maximized") {
        APP.trChartWin = "normal";
      } else {
        APP.trChartWin = "maximized";
        APP.trBottomWin = "normal";
        APP.trAiReportWin = "normal";
      }
      applyTradingWindowLayout();
    });
    bindClick("btn-tr-bottom-min", () => {
      if (APP.trBottomWin === "minimized") {
        APP.trBottomWin = "normal";
      } else {
        APP.trBottomWin = "minimized";
        APP.trAiReportWin = "normal";
      }
      applyTradingWindowLayout();
    });
    bindClick("btn-tr-bottom-max", () => {
      if (APP.trBottomWin === "maximized") {
        APP.trBottomWin = "normal";
        APP.trAiReportWin = "normal";
      } else {
        APP.trBottomWin = "maximized";
        APP.trChartWin = "normal";
      }
      applyTradingWindowLayout();
    });
    bindClick("btn-tr-ai-rep-min", () => {
      if (APP.trAiReportWin === "minimized") {
        APP.trAiReportWin = "normal";
      } else {
        if (APP.trAiReportWin === "maximized") {
          APP.trBottomWin = trBottomPrevBeforeRepMax || "normal";
        }
        APP.trAiReportWin = "minimized";
      }
      applyTradingWindowLayout();
    });
    bindClick("btn-tr-ai-rep-max", () => {
      if (APP.trAiReportWin === "maximized") {
        APP.trAiReportWin = "normal";
        APP.trBottomWin = trBottomPrevBeforeRepMax || "normal";
      } else {
        trBottomPrevBeforeRepMax = APP.trBottomWin === "maximized" ? "maximized" : "normal";
        APP.trAiReportWin = "maximized";
        APP.trBottomWin = "maximized";
        APP.trChartWin = "normal";
      }
      applyTradingWindowLayout();
    });

    const syncMonthlyUnitToggle = () => {
      const grp = document.getElementById("tr-monthly-unit");
      if (!grp) return;
      grp.hidden = APP.trChartMode !== "monthly";
      grp.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.unit === (APP.trMonthlyUnit || "dollar"));
      });
    };

    document.querySelectorAll("#tr-chart-mode .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.trChartMode = btn.dataset.mode;
        document.querySelectorAll("#tr-chart-mode .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        syncMonthlyUnitToggle();
        if (APP.trChartWin === "minimized") {
          APP.trChartWin = "normal";
          applyTradingWindowLayout();
        } else {
          tradingChart.draw();
        }
      });
    });

    document.querySelectorAll("#tr-monthly-unit .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.trMonthlyUnit = btn.dataset.unit === "pct" ? "pct" : "dollar";
        syncMonthlyUnitToggle();
        tradingChart.draw();
      });
    });
    syncMonthlyUnitToggle();

    document.querySelectorAll("#tr-ledger-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.trTab = btn.dataset.tab;
        document.querySelectorAll("#tr-ledger-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (APP.trBottomWin === "minimized") APP.trBottomWin = "normal";
        if (APP.trTab !== "ai_analysis" && APP.trAiReportWin === "maximized") APP.trAiReportWin = "normal";
        renderTradingView();
      });
    });

    const aiJumpBtn = document.getElementById("btn-tr-ai-jump");
    if (aiJumpBtn) {
      aiJumpBtn.addEventListener("click", () => {
        if (APP.trTab === "aggregated") {
          APP.trAiAggregate = true;
          try { localStorage.setItem("mynetworth_ai_agg_v1", "1"); } catch (_) {}
        }
        APP.trTab = "ai_analysis";
        document.querySelectorAll("#tr-ledger-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "ai_analysis"));
        if (APP.trChartWin === "maximized") APP.trChartWin = "normal";
        if (APP.trBottomWin === "minimized") APP.trBottomWin = "normal";
        renderTradingView();
        const aiPane = document.getElementById("trading-ai-pane");
        if (aiPane && typeof aiPane.scrollIntoView === "function") {
          aiPane.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    }

    const aggAiBtn = document.getElementById("btn-tr-agg-ai");
    if (aggAiBtn) {
      aggAiBtn.addEventListener("click", () => {
        APP.trAiAggregate = true;
        try { localStorage.setItem("mynetworth_ai_agg_v1", "1"); } catch (_) {}
        APP.trTab = "ai_analysis";
        document.querySelectorAll("#tr-ledger-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "ai_analysis"));
        if (APP.trChartWin === "maximized") APP.trChartWin = "normal";
        if (APP.trBottomWin === "minimized") APP.trBottomWin = "normal";
        renderTradingView();
      });
    }

    const aggActSel = document.getElementById("trading-agg-act-sel");
    if (aggActSel) {
      aggActSel.addEventListener("change", () => {
        APP.trAggAct = aggActSel.value || "";
        APP.trAggLimit = 150;
        renderTradingView();
      });
    }

    const aggCsvBtn = document.getElementById("btn-tr-agg-csv");
    if (aggCsvBtn) {
      aggCsvBtn.addEventListener("click", () => {
        const list = (APP.derived && APP.derived.trading && APP.derived.trading.aggregatedTrades) || [];
        if (!list.length) return;
        const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
        const lines = [["Date", "Symbol", "Description", "ActivityType", "MergedOrders", "TotalQuantity", "VWAPPrice", "TotalNotional", "PctOfNetWorth", "Fees"].map(esc).join(",")];
        for (const r of list) {
          lines.push([r.date, r.symbol, r.description, r.activityType, r.mergedCount, r.quantity, r.avgPrice, r.notional, r.pctOfNetWorth, r.fees].map(esc).join(","));
        }
        const csvStr = lines.join("\n");
        const fname = `aggregated_trades_${APP.timeframe || "ALL"}_${todayIso()}.csv`;
        if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
          window.MyNetWorthAndroid.saveFile(fname, "text/csv", csvStr, false);
          showToast(isZh() ? `已导出 ${fname}` : `Exported ${fname}`, "ok", 3200);
          return;
        }
        const blob = new Blob([csvStr], { type: "text/csv;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = el("a", { href: url, download: fname });
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast(isZh() ? `已导出 ${fname}` : `Exported ${fname}`, "ok", 3200);
      });
    }

    const trSearch = document.getElementById("trading-search");
    if (trSearch) {
      trSearch.addEventListener("input", () => {
        if (trSearchTimer) clearTimeout(trSearchTimer);
        trSearchTimer = setTimeout(() => {
          trSearchTimer = null;
          APP.trSearch = trSearch.value.trim().toLowerCase();
          APP.trRtLimit = 150;
          APP.trAggLimit = 150;
          APP.trOrdLimit = 150;
          APP.trLimit = 150;
          renderTradingView();
        }, 120);
      });
    }

    const trCat = document.getElementById("trading-cat-sel");
    if (trCat) {
      trCat.addEventListener("change", () => {
        APP.trCategory = trCat.value;
        APP.trLimit = 150;
        renderTradingView();
      });
    }

    const chkSweeps = document.getElementById("chk-show-sweeps");
    if (chkSweeps) {
      chkSweeps.addEventListener("change", () => {
        APP.trShowSweeps = chkSweeps.checked;
        APP.trLimit = 150;
        renderTradingView();
      });
    }

    // Progressive infinite-scroll loader for Trading ledger tables
    const tbl = document.getElementById("trading-table");
    const scroller = tbl && tbl.closest(".table-wrap");
    if (scroller && !trScrollBound) {
      trScrollBound = true;
      scroller.addEventListener("scroll", () => {
        if (APP.activeView !== "trading") return;
        const nearBot = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 180;
        if (!nearBot) return;
        if (APP.trTab === "roundtrips" && (APP.trRtLimit || 150) < trCurrentTotal) {
          APP.trRtLimit = (APP.trRtLimit || 150) + 200;
          renderTradingView();
        } else if (APP.trTab === "aggregated" && (APP.trAggLimit || 150) < trCurrentTotal) {
          APP.trAggLimit = (APP.trAggLimit || 150) + 200;
          renderTradingView();
        } else if (APP.trTab === "broker_orders" && (APP.trOrdLimit || 150) < trCurrentTotal) {
          APP.trOrdLimit = (APP.trOrdLimit || 150) + 200;
          renderTradingView();
        } else if (APP.trTab === "orders" && (APP.trLimit || 150) < trCurrentTotal) {
          APP.trLimit = (APP.trLimit || 150) + 250;
          renderTradingView();
        }
      }, { passive: true });
    }

    document.querySelectorAll("#cf-mode-group .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.cfMode = btn.dataset.mode;
        document.querySelectorAll("#cf-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        cashflowChart.draw();
      });
    });
  }

  function renderTradingView() {
    const d = APP.derived;
    if (!d) return;
    const trUnitGrp = document.getElementById("tr-monthly-unit");
    if (trUnitGrp) {
      trUnitGrp.hidden = APP.trChartMode !== "monthly";
      trUnitGrp.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.unit === (APP.trMonthlyUnit || "dollar"));
      });
    }
    const tr = d.trading;
    const useAggPerf = Boolean(APP.trTab === "aggregated" || (APP.trTab === "ai_analysis" && APP.trAiAggregate));
    const perf = (useAggPerf && tr && tr.aggregatedPerformance) ? tr.aggregatedPerformance : tr;

    // Stats strip (recalculates for Aggregated Trades when viewing Aggregated tab or Aggregated AI mode!)
    const strip = document.getElementById("trading-stats-strip");
    if (strip) {
      clearEl(strip);
      if (useAggPerf) {
        strip.appendChild(el("span", {
          class: "tr-ai-pill tr-ai-ctx-agg",
          text: isZh() ? "按日聚合" : "Aggregated",
          title: isZh() ? "以下盈亏曲线与胜率/盈利因子按同日跨账户聚合交易计算" : "Chart & metrics computed on same-day cross-account aggregated trades",
        }));
      }
      const addStat = (k, v, cls = "") => {
        strip.appendChild(el("span", { class: "mini-stat" }, [
          el("span", { class: "mini-stat-k", text: k }),
          el("span", { class: `mini-stat-v ${cls}`, text: v }),
        ]));
      };
      addStat("Realized", fmtMoney(perf.totalRealizedPnl, { signed: true }), perf.totalRealizedPnl >= 0 ? "pos" : "neg");
      addStat("Win Rate", `${perf.winRate.toFixed(1)}% (${perf.wins}W/${perf.losses}L)`);
      addStat("Profit Factor", Number.isFinite(perf.profitFactor) ? perf.profitFactor.toFixed(2) : "∞");
      addStat("Avg Win", fmtMoney(perf.avgWin, { compact: true, signed: true }), "pos");
      addStat("Avg Loss", fmtMoney(perf.avgLoss, { compact: true, signed: true }), "neg");
      addStat("Fees", fmtMoney(perf.totalFees));
    }
    if (typeof tradingChart !== "undefined" && tradingChart) {
      tradingChart.draw();
    }

    const thead = document.getElementById("trading-thead");
    const tbody = document.getElementById("trading-tbody");
    const pill = document.getElementById("trading-count-pill");
    const catSel = document.getElementById("trading-cat-sel");
    const aggActSel = document.getElementById("trading-agg-act-sel");
    const aggCsvBtn = document.getElementById("btn-tr-agg-csv");
    const aggAiBtn = document.getElementById("btn-tr-agg-ai");
    const sweepsWrap = document.getElementById("trading-sweeps-wrap");
    const tableWrap = document.getElementById("trading-table-wrap");
    const filtersEl = document.getElementById("trading-table-filters");
    const aiPane = document.getElementById("trading-ai-pane");
    const aiJumpBtn = document.getElementById("btn-tr-ai-jump");
    const isAiTab = APP.trTab === "ai_analysis";
    const isAggTab = APP.trTab === "aggregated";
    const isOrdersTab = APP.trTab === "orders";

    if (tableWrap) tableWrap.hidden = isAiTab;
    if (filtersEl) filtersEl.hidden = isAiTab;
    if (aiPane) aiPane.hidden = !isAiTab;
    if (aiJumpBtn) aiJumpBtn.classList.toggle("active", isAiTab);
    if (aggActSel) aggActSel.hidden = !isAggTab;
    if (aggCsvBtn) aggCsvBtn.hidden = !isAggTab;
    if (aggAiBtn) aggAiBtn.hidden = !isAggTab;
    if (sweepsWrap) sweepsWrap.hidden = !isOrdersTab;
    applyTradingWindowLayout();

    if (isAiTab) {
      const repCount = (APP.vault && Array.isArray(APP.vault.aiTradingReports)) ? APP.vault.aiTradingReports.length : 0;
      if (pill) pill.textContent = String(repCount);
      if (typeof renderTradingAiView === "function") renderTradingAiView();
      return;
    }

    if (!thead || !tbody) return;

    clearEl(thead);
    clearEl(tbody);

    if (APP.trTab === "roundtrips") {
      if (catSel) catSel.hidden = true;
      thead.appendChild(el("tr", {}, [
        el("th", { text: "Close Date" }),
        el("th", { text: "Open Date" }),
        el("th", { text: "Symbol" }),
        el("th", { text: "Account" }),
        el("th", { text: "Side" }),
        el("th", { class: "num", text: "Qty" }),
        el("th", { class: "num", text: "Entry" }),
        el("th", { class: "num", text: "Exit" }),
        el("th", { class: "num", text: "Hold" }),
        el("th", { class: "num", text: "Realized P&L" }),
        el("th", { class: "num", text: "Return %" }),
      ]));

      const acctMap = d.accountById || {};
      const rows = APP.trSearch
        ? tr.roundTrips.filter((rt) => {
            const inst = (acctMap[rt.accountId] && acctMap[rt.accountId].institution) || "";
            return `${rt.symbol} ${rt.description} ${fmtAccountName(rt.accountId, rt.accountName)} ${inst} ${rt.side}`.toLowerCase().includes(APP.trSearch);
          })
        : tr.roundTrips;
      trCurrentTotal = rows.length;
      if (pill) pill.textContent = rows.length.toLocaleString("en-US");

      if (!rows.length) {
        const hasActivity = (d.txCount || 0) > 0;
        tbody.appendChild(el("tr", {}, [
          el("td", { colspan: 11, class: "table-empty-cell" }, [
            el("span", { text: "No closed stock/ETF round-trips in this filter. " }),
            hasActivity
              ? el("button", {
                  type: "button",
                  class: "btn-secondary btn-sm",
                  style: { marginLeft: "6px" },
                  text: `View ${d.txCount.toLocaleString("en-US")} activity rows →`,
                  onClick: () => {
                    APP.trTab = "orders";
                    document.querySelectorAll("#tr-ledger-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "orders"));
                    renderTradingView();
                  },
                })
              : el("span", { text: "Switch to 'All Orders & Activity' to inspect raw transactions." }),
          ]),
        ]));
        return;
      }

      const limit = APP.trRtLimit || 150;
      const frag = document.createDocumentFragment();
      const end = Math.min(rows.length, limit);
      for (let i = 0; i < end; i++) {
        const rt = rows[i];
        frag.appendChild(el("tr", {}, [
          el("td", { class: "mono", text: rt.closeDate }),
          el("td", { class: "mono muted", text: rt.openDate }),
          el("td", {}, [
            el("div", { class: "sym-cell" }, [
              el("span", { class: "sym-ticker", text: rt.symbol }),
              el("span", { class: "sym-desc", text: rt.description }),
            ]),
          ]),
          el("td", { text: fmtAccountName(rt.accountId, rt.accountName) }),
          el("td", {}, [el("span", { class: `cat-badge ${rt.side === "LONG" ? "buy" : "sell"}`, text: rt.side })]),
          el("td", { class: "num", text: fmtQty(rt.quantity) }),
          el("td", { class: "num", text: fmtPrice(rt.entryPrice) }),
          el("td", { class: "num", text: fmtPrice(rt.exitPrice) }),
          el("td", { class: "num muted", text: `${rt.holdDays}d` }),
          el("td", { class: `num ${rt.pnl >= 0 ? "pos" : "neg"}`, style: { fontWeight: "700" }, text: fmtMoney(rt.pnl, { signed: true }) }),
          el("td", { class: `num ${rt.pnlPct >= 0 ? "pos" : "neg"}`, text: fmtPct(rt.pnlPct) }),
        ]));
      }
      if (rows.length > limit) {
        const rem = rows.length - limit;
        frag.appendChild(el("tr", {}, [
          el("td", { colspan: 11, style: { textAlign: "center", padding: "10px" } }, [
            el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit.toLocaleString("en-US")} of ${rows.length.toLocaleString("en-US")} round-trips (scroll down to load more)` }),
            el("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              text: `Load ${Math.min(250, rem).toLocaleString("en-US")} More`,
              onClick: () => {
                APP.trRtLimit = limit + 250;
                renderTradingView();
              },
            }),
          ]),
        ]));
      }
      tbody.appendChild(frag);
    } else if (APP.trTab === "aggregated") {
      if (catSel) catSel.hidden = true;
      thead.appendChild(el("tr", {}, [
        el("th", { text: "Date" }),
        el("th", { text: "Symbol" }),
        el("th", { text: "Activity" }),
        el("th", { class: "num", text: "Merged" }),
        el("th", { class: "num", text: "Total Qty" }),
        el("th", { class: "num", text: "VWAP Price" }),
        el("th", { class: "num", text: "Total Notional" }),
        el("th", { class: "num", text: "% of NW" }),
        el("th", { class: "num", text: "Fees" }),
      ]));

      const allAgg = tr.aggregatedTrades || [];
      const actFilter = String(APP.trAggAct || "").toUpperCase();
      const rows = allAgg.filter((r) => {
        if (actFilter && String(r.activityType || "").toUpperCase() !== actFilter) return false;
        if (APP.trSearch && !`${r.symbol} ${r.description} ${r.activityType} ${r.date}`.toLowerCase().includes(APP.trSearch)) return false;
        return true;
      });
      trCurrentTotal = rows.length;
      if (pill) {
        const rawN = Number(tr.rawTradeFillCount || 0);
        pill.textContent = (!APP.trSearch && !actFilter && rawN > rows.length)
          ? (isZh() ? `${rows.length} (原 ${rawN})` : `${rows.length} (from ${rawN})`)
          : rows.length.toLocaleString("en-US");
      }
      if (aggCsvBtn) aggCsvBtn.disabled = rows.length === 0;

      if (!rows.length) {
        tbody.appendChild(el("tr", {}, [
          el("td", { colspan: 9, class: "table-empty-cell", text: isZh() ? "当前周期内暂无聚合交易记录。" : "No aggregated trades match this timeframe/filter." }),
        ]));
        return;
      }

      const actLbl = (at) => {
        const up = String(at || "").toUpperCase();
        if (!isZh()) return up === "EXCHANGE_REALIZED" ? "EXCHANGE" : up;
        const m = { BUY: "买入", SELL: "卖出", SHORT: "做空", COVER: "平空", REINVESTMENT: "红利再投", EXCHANGE_REALIZED: "基金转换" };
        return m[up] || up;
      };

      const limit = APP.trAggLimit || 150;
      const frag = document.createDocumentFragment();
      const end = Math.min(rows.length, limit);
      for (let i = 0; i < end; i++) {
        const r = rows[i];
        const atype = String(r.activityType || "BUY").toUpperCase();
        const badgeCls = (atype === "BUY" || atype === "COVER" || atype === "REINVESTMENT") ? "buy" : "sell";
        const mc = Number(r.mergedCount || 1);
        frag.appendChild(el("tr", {}, [
          el("td", { class: "mono", text: r.date }),
          el("td", {}, [
            el("div", { class: "sym-cell" }, [
              el("span", { class: "sym-ticker", text: r.symbol }),
              r.description && r.description !== r.symbol ? el("span", { class: "sym-desc", text: r.description }) : null,
            ]),
          ]),
          el("td", {}, [el("span", { class: `cat-badge ${badgeCls}`, text: actLbl(atype) })]),
          el("td", { class: "num" }, [
            el("span", {
              class: `tr-ai-merged-pill${mc > 1 ? " multi" : ""}`,
              text: isZh() ? `${mc} 笔` : `${mc}x`,
              title: isZh() ? `由 ${mc} 笔跨账户原始订单合并` : `Merged from ${mc} raw order(s) across accounts`,
            }),
          ]),
          el("td", { class: "num", text: fmtQty(r.quantity) }),
          el("td", { class: "num", text: fmtPrice(r.avgPrice) }),
          el("td", { class: "num", style: { fontWeight: "700" }, text: fmtMoney(r.notional) }),
          el("td", { class: "num muted", text: `${Number(r.pctOfNetWorth || 0).toFixed(2)}%` }),
          el("td", { class: "num muted", text: r.fees ? fmtMoney(r.fees) : "--" }),
        ]));
      }
      if (rows.length > limit) {
        const rem = rows.length - limit;
        frag.appendChild(el("tr", {}, [
          el("td", { colspan: 9, style: { textAlign: "center", padding: "10px" } }, [
            el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit.toLocaleString("en-US")} of ${rows.length.toLocaleString("en-US")} aggregated trades (scroll down to load more)` }),
            el("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              text: `Load ${Math.min(250, rem).toLocaleString("en-US")} More`,
              onClick: () => {
                APP.trAggLimit = limit + 250;
                renderTradingView();
              },
            }),
          ]),
        ]));
      }
      tbody.appendChild(frag);
      if (isZh()) translateDomTree(tableWrap);
    } else if (APP.trTab === "broker_orders") {
      if (catSel) catSel.hidden = true;
      thead.appendChild(el("tr", {}, [
        el("th", { text: "Placed" }),
        el("th", { text: "Account" }),
        el("th", { text: "Symbol" }),
        el("th", { text: "Action" }),
        el("th", { text: "Type" }),
        el("th", { text: "Status" }),
        el("th", { class: "num", text: "Filled / Qty" }),
        el("th", { class: "num", text: "Exec / Limit Px" }),
      ]));
      const scopedIds = filterAccountIds(APP.vault, APP.scope);
      const acctMap = d.accountById || {};
      const orders = (APP.vault.orders || []).filter((o) => {
        if (!scopedIds.has(o.accountId)) return false;
        const inst = (acctMap[o.accountId] && acctMap[o.accountId].institution) || "";
        if (APP.trSearch && !`${o.symbol} ${o.description} ${fmtAccountName(o.accountId, o.accountName)} ${inst} ${o.action} ${o.status}`.toLowerCase().includes(APP.trSearch)) return false;
        return true;
      });
      trCurrentTotal = orders.length;
      if (pill) pill.textContent = orders.length.toLocaleString("en-US");
      if (!orders.length) {
        tbody.appendChild(el("tr", {}, [
          el("td", { colspan: 8, class: "table-empty-cell", text: "No live broker orders synced yet. Connect your brokerage accounts via SnapTrade Direct API Sync to pull intraday & recent orders." }),
        ]));
        return;
      }
      const limit = APP.trOrdLimit || 150;
      const frag = document.createDocumentFragment();
      const end = Math.min(orders.length, limit);
      for (let i = 0; i < end; i++) {
        const o = orders[i];
        const px = o.executionPrice || o.limitPrice;
        frag.appendChild(el("tr", {}, [
          el("td", {
            class: "mono",
            text: o.timePlaced ? fmtLocalDateTime(o.timePlaced, { style: "iso" }) : "--",
            title: o.timePlaced ? fmtLocalDateTime(o.timePlaced, { includeSeconds: true }) : "",
          }),
          el("td", { text: fmtAccountName(o.accountId, o.accountName) }),
          el("td", { class: "mono", style: { fontWeight: "700" }, text: o.symbol || "--" }),
          el("td", {}, [el("span", { class: `cat-badge ${o.action === "BUY" ? "buy" : "sell"}`, text: o.action || "--" })]),
          el("td", { text: o.orderType || "--" }),
          el("td", {}, [el("span", { class: `cat-badge ${o.status === "EXECUTED" ? "income" : ""}`, text: o.status || "--" })]),
          el("td", { class: "num", text: `${fmtQty(o.filledQuantity)} / ${fmtQty(o.totalQuantity)}` }),
          el("td", { class: "num", text: px ? fmtPrice(px) : "--" }),
        ]));
      }
      if (orders.length > limit) {
        const rem = orders.length - limit;
        frag.appendChild(el("tr", {}, [
          el("td", { colspan: 8, style: { textAlign: "center", padding: "10px" } }, [
            el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit.toLocaleString("en-US")} of ${orders.length.toLocaleString("en-US")} orders` }),
            el("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              text: `Load ${Math.min(250, rem).toLocaleString("en-US")} More`,
              onClick: () => {
                APP.trOrdLimit = limit + 250;
                renderTradingView();
              },
            }),
          ]),
        ]));
      }
      tbody.appendChild(frag);
    } else {
      if (catSel) {
        catSel.hidden = false;
        // Dynamically populate Empower Categories optgroup when Empower data is present
        const empCats = d.empowerCategories || [];
        const empSig = empCats.map((c) => `${c.name}:${c.count}`).join("|");
        if (catSel.dataset.empSig !== empSig) {
          catSel.dataset.empSig = empSig;
          const oldGrp = catSel.querySelector("optgroup[data-empower-cats]");
          if (oldGrp) oldGrp.remove();
          if (empCats.length) {
            const grp = el("optgroup", { label: "Empower Categories", dataset: { empowerCats: "1" } });
            for (const c of empCats) {
              grp.appendChild(el("option", { value: `emp:${c.name}`, text: `${c.name} (${c.count.toLocaleString("en-US")})` }));
            }
            catSel.appendChild(grp);
          }
          if (APP.trCategory && !Array.from(catSel.options).some((o) => o.value === APP.trCategory)) {
            APP.trCategory = "";
          }
          catSel.value = APP.trCategory;
        }
      }
      thead.appendChild(el("tr", {}, [
        el("th", { text: "Run Date" }),
        el("th", { text: "Account" }),
        el("th", { text: "Category" }),
        el("th", { text: "Symbol" }),
        el("th", { text: "Action" }),
        el("th", { class: "num", text: "Qty" }),
        el("th", { class: "num", text: "Price" }),
        el("th", { class: "num", text: "Fees" }),
        el("th", { class: "num", text: "Amount" }),
      ]));

      const catMatch = (tx) => {
        if (!APP.trCategory) return true;
        if (APP.trCategory.startsWith("emp:")) {
          return tx.empowerCategory === APP.trCategory.slice(4);
        }
        const cat = tx.category;
        if (APP.trCategory === "trades") return ["trade_buy", "trade_sell", "trade_short", "trade_cover", "reinvestment"].includes(cat);
        if (APP.trCategory === "income") return ["dividend", "interest", "cap_gain"].includes(cat);
        if (APP.trCategory === "cashflow") return ["contribution", "withdrawal"].includes(cat);
        if (APP.trCategory === "transfers") return ["transfer_in", "transfer_out"].includes(cat);
        if (APP.trCategory === "fees_tax") return ["fee", "tax"].includes(cat);
        return true;
      };

      const acctMap = d.accountById || {};
      const allTxs = APP.vault.transactions || [];
      const txIdx = d.txIndices;
      const limit = APP.trLimit || 150;
      const q = APP.trSearch;
      const pageRows = [];
      let totalMatches = 0;

      // Fast direct scan over txIndices (avoids copying 15k-30k objects & caches lowercase search key lazily!)
      const n = txIdx ? txIdx.length : (d.transactions || []).length;
      const fallbackTxs = txIdx ? null : (d.transactions || []);
      for (let i = 0; i < n; i++) {
        const tx = txIdx ? allTxs[txIdx[i]] : fallbackTxs[i];
        if (!tx) continue;
        if (!APP.trShowSweeps && tx.isSweep) continue;
        if (!catMatch(tx)) continue;
        if (q) {
          if (tx._sk === undefined) {
            const inst = (acctMap[tx.accountId] && acctMap[tx.accountId].institution) || "";
            tx._sk = `${tx.symbol || ""} ${tx.action || ""} ${tx.description || ""} ${fmtAccountName(tx.accountId, tx.accountName)} ${inst} ${tx.category || ""} ${tx.empowerCategory || ""} ${tx.tags || ""}`.toLowerCase();
          }
          if (!tx._sk.includes(q)) continue;
        }
        totalMatches++;
        if (pageRows.length < limit) pageRows.push(tx);
      }
      trCurrentTotal = totalMatches;
      if (pill) pill.textContent = totalMatches.toLocaleString("en-US");

      if (!totalMatches) {
        tbody.appendChild(el("tr", {}, [
          el("td", { colspan: 9, class: "table-empty-cell", text: "No activity rows match your filter." }),
        ]));
        return;
      }

      const badgeStyle = (cat) => {
        if (["trade_buy", "trade_cover", "contribution", "transfer_in"].includes(cat)) return "buy";
        if (["trade_sell", "trade_short"].includes(cat)) return "sell";
        if (["dividend", "interest", "cap_gain", "reinvestment"].includes(cat)) return "income";
        if (["withdrawal", "fee", "tax", "transfer_out"].includes(cat)) return "outflow";
        return "";
      };

      const frag = document.createDocumentFragment();
      for (const tx of pageRows) {
        const feeSum = (tx.commission || 0) + (tx.fees || 0);
        const catLabel = tx.empowerCategory
          ? (tx.empowerCategory.length > 22 ? tx.empowerCategory.slice(0, 21) + "…" : tx.empowerCategory)
          : tx.category.replace("_", " ");
        frag.appendChild(el("tr", {}, [
          el("td", { class: "mono", text: tx.date }),
          el("td", { text: fmtAccountName(tx.accountId, tx.accountName) }),
          el("td", {}, [el("span", { class: `cat-badge ${badgeStyle(tx.category)}`, text: catLabel, title: tx.empowerCategory ? `${tx.empowerCategory} (${tx.category})` : tx.category })]),
          el("td", { class: "mono", style: { fontWeight: "700" }, text: tx.symbol || "--" }),
          el("td", { text: tx.action.length > 52 ? tx.action.slice(0, 51) + "…" : tx.action, title: tx.description || tx.action }),
          el("td", { class: "num", text: tx.quantity ? fmtQty(tx.quantity) : "--" }),
          el("td", { class: "num", text: tx.price ? fmtPrice(tx.price) : "--" }),
          el("td", { class: "num muted", text: feeSum ? fmtMoney(feeSum) : "--" }),
          el("td", { class: `num ${tx.amount >= 0 ? "pos" : "neg"}`, style: { fontWeight: "600" }, text: fmtMoney(tx.amount, { signed: true }) }),
        ]));
      }
      if (totalMatches > limit) {
        const rem = totalMatches - limit;
        frag.appendChild(el("tr", {}, [
          el("td", { colspan: 9, style: { textAlign: "center", padding: "10px" } }, [
            el("span", { class: "muted", style: { marginRight: "10px" }, text: `Showing ${limit.toLocaleString("en-US")} of ${totalMatches.toLocaleString("en-US")} rows (scroll down to load more)` }),
            el("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              text: `Load ${Math.min(500, rem).toLocaleString("en-US")} More`,
              onClick: () => {
                APP.trLimit = limit + 500;
                renderTradingView();
              },
            }),
          ]),
        ]));
      }
      tbody.appendChild(frag);
    }
  }

  function renderCashflowView() {
    const d = APP.derived;
    if (!d) return;
    const k = d.kpis;

    const strip = document.getElementById("cf-summary-strip");
    if (strip) {
      clearEl(strip);
      const addStat = (label, val, cls = "") => {
        strip.appendChild(el("span", { class: "mini-stat" }, [
          el("span", { class: "mini-stat-k", text: label }),
          el("span", { class: `mini-stat-v ${cls}`, text: val }),
        ]));
      };
      addStat("Contributions", fmtMoney(k.totalContrib, { compact: true }), "pos");
      addStat("Withdrawals", fmtMoney(-k.totalWithdraw, { compact: true, signed: true }), k.totalWithdraw > 0 ? "neg" : "");
      addStat("Dividends", fmtMoney(k.totalDividends, { compact: true }), "pos");
      addStat("Interest", fmtMoney(k.totalInterest, { compact: true }), "pos");
      addStat("Total Passive Income", fmtMoney(k.totalIncome, { compact: true }), "pos");
    }

    const meta = document.getElementById("cf-months-meta");
    const tbody = document.getElementById("cf-tbody");
    const months = (d.monthlyCashFlow || []).slice().reverse();
    if (meta) meta.textContent = `${months.length} months`;
    if (!tbody) return;
    clearEl(tbody);

    if (!months.length) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: 8, class: "table-empty-cell", text: "Sync connected accounts or import Activity / Empower CSV to view monthly cash flow & passive income." }),
      ]));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const m of months) {
      frag.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: { fontWeight: "700" }, text: m.month }),
        el("td", { class: "num pos", text: fmtMoney(m.contributions) }),
        el("td", { class: `num ${m.withdrawals > 0 ? "neg" : "muted"}`, text: m.withdrawals > 0 ? fmtMoney(-m.withdrawals, { signed: true }) : "$0.00" }),
        el("td", { class: `num ${m.netContributions >= 0 ? "pos" : "neg"}`, text: fmtMoney(m.netContributions, { signed: true }) }),
        el("td", { class: "num pos", text: fmtMoney(m.dividends + m.capGains) }),
        el("td", { class: "num pos", text: fmtMoney(m.interest) }),
        el("td", { class: `num ${m.feesTax > 0 ? "neg" : "muted"}`, text: m.feesTax > 0 ? fmtMoney(-m.feesTax, { signed: true }) : "$0.00" }),
        el("td", { class: `num ${m.netCashFlow >= 0 ? "pos" : "neg"}`, style: { fontWeight: "700" }, text: fmtMoney(m.netCashFlow, { signed: true }) }),
      ]));
    }
    tbody.appendChild(frag);
  }
