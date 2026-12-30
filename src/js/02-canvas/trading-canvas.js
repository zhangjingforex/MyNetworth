  // --- 2-Layer Interactive HTML5 Canvas Trading Realized P&L Chart ---
  const tradingChart = {
    dc: null,
    geom: null,
    lastDrawKey: "",
    hoverIdx: -1,
    hoverBackBtn: false,
    mx: 0,
    my: 0,

    init() {
      this.dc = new DualCanvas("trading-stage", "tr-canvas-base", "tr-canvas-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.geom) return;
        const rect = ov.getBoundingClientRect();
        this.mx = e.clientX - rect.left;
        this.my = e.clientY - rect.top;
        const bb = this.geom.backBtn;
        this.hoverBackBtn = Boolean(bb && this.mx >= bb.x && this.mx <= bb.x + bb.w && this.my >= bb.y && this.my <= bb.y + bb.h);
        if (this.hoverBackBtn) {
          this.hoverIdx = -1;
        } else if (this.geom.kind === "by_symbol" || this.geom.kind === "by_tax_bucket" || this.geom.kind === "by_tax_accounts") {
          const idx = this.geom.bars.findIndex((b) => this.my >= b.y && this.my <= b.y + b.h);
          this.hoverIdx = idx;
        } else if (this.geom.items.length) {
          const frac = Math.max(0, Math.min(1, (this.mx - this.geom.padL) / Math.max(1, this.geom.plotW)));
          this.hoverIdx = Math.min(this.geom.items.length - 1, Math.round(frac * (this.geom.items.length - 1)));
        }
        ov.style.cursor = (this.hoverBackBtn || ((this.geom.kind === "by_tax_bucket" || this.geom.kind === "by_tax_accounts") && this.hoverIdx >= 0)) ? "pointer" : "";
        this.drawOverlay();
      });

      ov.addEventListener("click", (e) => {
        if (!this.geom) return;
        if (typeof e.clientX === "number" && typeof e.clientY === "number" && (e.clientX || e.clientY)) {
          const rect = ov.getBoundingClientRect();
          this.mx = e.clientX - rect.left;
          this.my = e.clientY - rect.top;
          const bb = this.geom.backBtn;
          this.hoverBackBtn = Boolean(bb && this.mx >= bb.x && this.mx <= bb.x + bb.w && this.my >= bb.y && this.my <= bb.y + bb.h);
          if (!this.hoverBackBtn && (this.geom.kind === "by_tax_bucket" || this.geom.kind === "by_tax_accounts")) {
            this.hoverIdx = this.geom.bars.findIndex((b) => this.my >= b.y && this.my <= b.y + b.h);
          }
        }
        if (this.hoverBackBtn && this.geom.backBtn) {
          this.hoverIdx = -1;
          this.hoverBackBtn = false;
          setScope("all", "all", "All Accounts");
          return;
        }
        if (this.geom.kind === "by_tax_bucket" && this.hoverIdx >= 0) {
          const b = this.geom.bars[this.hoverIdx];
          if (!b || !b.item || !b.item.bucket) return;
          const bk = b.item.bucket;
          const targetKind = bk === "taxable" ? "trading_bucket" : "bucket";
          if (APP.scope && (APP.scope.kind === targetKind || APP.scope.kind === "bucket") && APP.scope.value === bk) {
            setScope("all", "all", "All Accounts");
          } else {
            setScope(targetKind, bk, b.item.short || bk);
          }
          return;
        }
        if (this.geom.kind === "by_tax_accounts" && this.hoverIdx >= 0) {
          const b = this.geom.bars[this.hoverIdx];
          if (!b || !b.item || !b.item.accountId) return;
          const aid = b.item.accountId;
          if (APP.scope && APP.scope.kind === "account" && APP.scope.value === aid) {
            const rawBk = b.item.taxBucket || "other";
            const bk = b.item.tradingTaxBucket || (rawBk === "cash" ? "taxable" : rawBk);
            const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
            setScope(bk === "taxable" ? "trading_bucket" : "bucket", bk, meta.short);
          } else {
            setScope("account", aid, b.item.accountName || aid);
          }
        }
      });

      ov.addEventListener("mouseleave", () => {
        this.hoverIdx = -1;
        this.hoverBackBtn = false;
        ov.style.cursor = "";
        this.drawOverlay();
      });

      if (this.dc.stage) {
        this.dc.stage.addEventListener("scroll", () => {
          if (this.geom && (this.geom.kind === "by_symbol" || this.geom.kind === "by_tax_bucket" || this.geom.kind === "by_tax_accounts") && this.hoverIdx >= 0) {
            this.drawOverlay();
          }
        }, { passive: true });
      }
    },

    getDebugState() {
      const g = this.geom;
      const st = this.dc && this.dc.stage;
      const symBars = (g && g.kind === "by_symbol" && Array.isArray(g.bars)) ? g.bars : [];
      const bkBars = (g && g.kind === "by_tax_bucket" && Array.isArray(g.bars)) ? g.bars : [];
      const acctBars = (g && g.kind === "by_tax_accounts" && Array.isArray(g.bars)) ? g.bars : [];
      return {
        mode: APP.trChartMode || "equity",
        monthlyUnit: APP.trMonthlyUnit || "dollar",
        kind: g ? g.kind : null,
        monthlyItems: (g && g.kind === "monthly" && Array.isArray(g.items))
          ? g.items.map((m) => ({
              month: m.month,
              pnl: m.pnl,
              pnlPct: m.pnlPct || 0,
              basis: m.basis || 0,
              basisType: m.basisType || "none",
              trades: m.trades || 0,
            }))
          : [],
        drillLevel: g && g.kind === "by_tax_accounts" ? "accounts" : (g && g.kind === "by_tax_bucket" ? "buckets" : null),
        hasBackBtn: Boolean(g && g.backBtn),
        backBtn: g && g.backBtn ? Object.assign({}, g.backBtn) : null,
        renderedTickers: symBars.length,
        symbols: symBars.map((b) => b.item.symbol),
        renderedBuckets: bkBars.length,
        buckets: bkBars.map((b) => ({
          bucket: b.item.bucket,
          short: b.item.short,
          pnl: b.item.pnl,
          tradingPnl: b.item.tradingPnl || 0,
          bankInterest: b.item.bankInterest || 0,
          interestCount: b.item.interestCount || 0,
          trades: b.item.trades,
        })),
        renderedAccounts: acctBars.length,
        accounts: acctBars.map((b) => ({
          accountId: b.item.accountId,
          displayName: fmtAccountName(b.item.accountId, b.item.accountName),
          taxBucket: b.item.taxBucket,
          tradingTaxBucket: b.item.tradingTaxBucket || (b.item.taxBucket === "cash" ? "taxable" : b.item.taxBucket),
          pnl: b.item.pnl,
          tradingPnl: b.item.tradingPnl || 0,
          bankInterest: b.item.bankInterest || 0,
          interestCount: b.item.interestCount || 0,
          trades: b.item.trades,
        })),
        canvasW: this.dc ? this.dc.w : 0,
        canvasH: this.dc ? this.dc.h : 0,
        viewportH: st ? Math.floor(st.clientHeight) : 0,
        scrollable: Boolean(st && st.classList.contains("by-symbol-scroll") && this.dc && this.dc.h > st.clientHeight + 2),
      };
    },

    draw() {
      if (!this.dc || APP.activeView !== "trading") return;
      const stage = this.dc.stage;
      const useAggPerf = Boolean(APP.trTab === "aggregated" || (APP.trTab === "ai_analysis" && APP.trAiAggregate));
      const rawTr = APP.derived && APP.derived.trading;
      const tr = (useAggPerf && rawTr && rawTr.aggregatedPerformance) ? rawTr.aggregatedPerformance : rawTr;
      const byTaxItems = (tr && Array.isArray(tr.byTaxBucket) && tr.byTaxBucket.length)
        ? tr.byTaxBucket
        : ((rawTr && Array.isArray(rawTr.byTaxBucket)) ? rawTr.byTaxBucket : []);
      const byAcctItems = (tr && Array.isArray(tr.byAccount) && tr.byAccount.length)
        ? tr.byAccount
        : ((rawTr && Array.isArray(rawTr.byAccount)) ? rawTr.byAccount : []);
      const isTaxDrill = Boolean(
        APP.trChartMode === "by_tax_bucket"
        && APP.scope
        && (APP.scope.kind === "bucket" || APP.scope.kind === "trading_bucket" || APP.scope.kind === "account")
        && byAcctItems.length > 0
      );
      const isByTax = APP.trChartMode === "by_tax_bucket" && !isTaxDrill && byTaxItems.length > 0;
      const hasTrades = Boolean((tr && tr.totalTrades) || isByTax || isTaxDrill);
      const isBySym = APP.trChartMode === "by_symbol" && hasTrades && Array.isArray(tr.bySymbol) && tr.bySymbol.length > 0;

      let vpH = 0;
      if ((isBySym || isByTax || isTaxDrill) && stage) {
        const wasScroll = stage.classList.contains("by-symbol-scroll");
        if (!wasScroll) stage.classList.add("by-symbol-scroll");
        const vpW = Math.max(0, Math.floor(stage.clientWidth));
        vpH = Math.max(0, Math.floor(stage.clientHeight));
        if (vpW < 10 || vpH < 10) return;
        const count = isTaxDrill ? byAcctItems.length : (isByTax ? byTaxItems.length : tr.bySymbol.length);
        const padT = isTaxDrill ? 32 : 26;
        const padB = 14;
        const idealRowH = (isByTax || isTaxDrill)
          ? Math.max(40, Math.min(54, Math.floor((vpH - padT - padB) / Math.max(1, count))))
          : (count <= 10
              ? Math.max(24, Math.min(34, Math.floor((vpH - padT - padB) / Math.max(1, count))))
              : 24);
        const maxCanvasH = 12000;
        const effRowH = (padT + padB + count * idealRowH > maxCanvasH)
          ? Math.max(16, Math.floor((maxCanvasH - padT - padB) / Math.max(1, count)))
          : idealRowH;
        const contentH = Math.max(vpH, Math.ceil(padT + padB + count * effRowH));
        this.dc.resizeTo(vpW, contentH);
      } else {
        if (stage && stage.classList.contains("by-symbol-scroll")) {
          stage.classList.remove("by-symbol-scroll");
          stage.scrollTop = 0;
        }
        this.dc.resize();
        vpH = this.dc.h;
      }

      if (!this.dc.w || !this.dc.h) return;
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
      const scopeKey = `${(APP.scope && APP.scope.kind) || "all"}|${(APP.scope && APP.scope.value) || ""}`;
      const drawKey = `${this.dc.w}|${this.dc.h}|${vpH}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.lang || "en"}|${isDark ? 1 : 0}|${APP.trChartMode}|${APP.trMonthlyUnit || "dollar"}|${useAggPerf ? 1 : 0}|${scopeKey}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.hoverIdx = -1;
      this.hoverBackBtn = false;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;

      if (!hasTrades) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync accounts or import Activity & Orders CSV with buy & sell fills to compute FIFO Realized P&L"), W / 2, H / 2);
        return;
      }

      if (APP.trChartMode === "by_symbol") {
        this._drawBySymbol(ctx, W, H, tr.bySymbol, vpH);
      } else if (isTaxDrill) {
        this._drawByTaxAccounts(ctx, W, H, byAcctItems, vpH);
      } else if (APP.trChartMode === "by_tax_bucket") {
        this._drawByTaxBucket(ctx, W, H, byTaxItems, vpH);
      } else if (APP.trChartMode === "monthly") {
        this._drawMonthlyBars(ctx, W, H, tr.monthlyPnl);
      } else {
        this._drawEquityCurve(ctx, W, H, tr.equityCurve);
      }
      this.drawOverlay();
    },

    _drawEquityCurve(ctx, W, H, items) {
      const padL = 16, axisR = 80, padT = 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMin = 0, yMax = 0;
      for (const it of items) { yMin = Math.min(yMin, it.cumPnl); yMax = Math.max(yMax, it.cumPnl); }
      const pad = Math.max(100, (yMax - yMin) * 0.14);
      yMin -= pad; yMax += pad;

      const idxToX = (i) => items.length <= 1 ? padL + plotW / 2 : padL + (i / (items.length - 1)) * plotW;
      const valToY = (v) => padT + plotH - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;
      const zeroY = valToY(0);

      // Grid
      const ticks = niceTicks(yMin, yMax, 5);
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const tv of ticks) {
        const y = Math.round(valToY(tv)) + 0.5;
        ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y);
      }
      ctx.stroke();

      // Zero baseline
      ctx.strokeStyle = "#94a3b8";
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(zeroY) + 0.5);
      ctx.lineTo(padL + plotW, Math.round(zeroY) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);

      // Area fill & line (pixel-decimated on large trade histories for <2ms Canvas draw)
      const plotIdxs = samplePlotIndices(items.length, Math.max(240, Math.round(plotW * 2)));
      const lastPnl = items[items.length - 1].cumPnl;
      const strokeCol = lastPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
      ctx.beginPath();
      ctx.moveTo(idxToX(plotIdxs[0]), zeroY);
      for (let k = 0; k < plotIdxs.length; k++) {
        const i = plotIdxs[k];
        ctx.lineTo(idxToX(i), valToY(items[i].cumPnl));
      }
      ctx.lineTo(idxToX(plotIdxs[plotIdxs.length - 1]), zeroY);
      ctx.closePath();
      ctx.fillStyle = lastPnl >= 0 ? CANVAS_COLORS.upFill : CANVAS_COLORS.downFill;
      ctx.fill();

      // Line
      ctx.beginPath();
      for (let k = 0; k < plotIdxs.length; k++) {
        const i = plotIdxs[k];
        const x = idxToX(i), y = valToY(items[i].cumPnl);
        if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = strokeCol;
      ctx.lineWidth = 2.3;
      ctx.lineJoin = "round";
      ctx.stroke();

      // Trade dots only when series is clean and uncluttered (hovered dot still renders on overlay!)
      if (items.length <= 140) {
        for (let i = 0; i < items.length; i++) {
          const x = idxToX(i), y = valToY(items[i].cumPnl);
          ctx.beginPath();
          ctx.arc(x, y, 3, 0, Math.PI * 2);
          ctx.fillStyle = items[i].tradePnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
          ctx.fill();
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      }

      // Axes labels
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true, signed: true }), padL + plotW + 8, valToY(tv));

      const xStep = Math.max(1, Math.ceil(items.length / Math.max(3, Math.floor(plotW / 108))));
      ctx.textBaseline = "top";
      let lastRight = -Infinity;
      for (let i = 0; i < items.length; i += xStep) {
        const x = idxToX(i);
        const lbl = fmtShortDate(items[i].date);
        const w = ctx.measureText(lbl).width;
        const align = x < padL + 36 ? "left" : (x > padL + plotW - 36 ? "right" : "center");
        const leftEdge = align === "left" ? x : (align === "right" ? x - w : x - w / 2);
        if (leftEdge < lastRight + 14) continue;
        ctx.textAlign = align;
        ctx.fillText(lbl, x, padT + plotH + 6);
        lastRight = leftEdge + w;
      }
      drawRightAxisPill(ctx, padL + plotW, valToY(lastPnl), axisR, fmtMoney(lastPnl, { compact: true, signed: true }), strokeCol);
      ctx.restore();

      this.geom = { kind: "equity", padL, axisR, padT, plotW, plotH, items, idxToX, valToY };
    },

    _drawMonthlyBars(ctx, W, H, items) {
      const isPct = APP.trMonthlyUnit === "pct";
      const padL = 16, axisR = 80, padT = isPct ? 24 : 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      const valOf = (it) => isPct ? Number(it.pnlPct || 0) : Number(it.pnl || 0);
      let yMin = 0, yMax = 0;
      for (const it of items) {
        const v = valOf(it);
        yMin = Math.min(yMin, v);
        yMax = Math.max(yMax, v);
      }
      const pad = isPct ? Math.max(0.5, (yMax - yMin) * 0.22) : Math.max(100, (yMax - yMin) * 0.16);
      yMin -= pad; yMax += pad;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(6, Math.min(34, slotW * 0.64));
      const idxToX = (i) => padL + slotW * (i + 0.5);
      const valToY = (v) => padT + plotH - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;
      const zeroY = valToY(0);

      const ticks = niceTicks(yMin, yMax, 5);
      const pctTickDec = Math.max(Math.abs(yMax), Math.abs(yMin)) < 2 ? 2 : 1;
      ctx.save();

      if (isPct) {
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(nwTr("Monthly Realized P&L (%)"), padL, 11);
      }

      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.beginPath();
      for (const tv of ticks) {
        const y = Math.round(valToY(tv)) + 0.5;
        ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y);
      }
      ctx.stroke();

      ctx.strokeStyle = "#94a3b8";
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(zeroY) + 0.5);
      ctx.lineTo(padL + plotW, Math.round(zeroY) + 0.5);
      ctx.stroke();

      const showBarLbls = isPct && slotW >= 36;
      for (let i = 0; i < items.length; i++) {
        const v = valOf(items[i]);
        const x = idxToX(i) - barW / 2;
        const y = valToY(v);
        const top = Math.min(y, zeroY);
        const bh = Math.max(2, Math.abs(y - zeroY));
        ctx.fillStyle = v >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        drawRoundRect(ctx, x, top, barW, bh, 3);
        ctx.fill();

        if (showBarLbls && Math.abs(v) > 0.005) {
          const dec = slotW >= 54 && Math.abs(v) < 10 ? 2 : 1;
          const lbl = fmtPct(v, { signed: true, decimals: dec });
          ctx.font = "700 9.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.textAlign = "center";
          ctx.fillStyle = v >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
          if (v >= 0) {
            ctx.textBaseline = "bottom";
            ctx.fillText(lbl, idxToX(i), Math.max(padT + 10, top - 3));
          } else {
            ctx.textBaseline = "top";
            ctx.fillText(lbl, idxToX(i), Math.min(padT + plotH - 10, top + bh + 3));
          }
        }
      }

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) {
        const tLbl = isPct
          ? fmtPct(tv, { signed: true, decimals: pctTickDec })
          : fmtMoney(tv, { compact: true, signed: true });
        ctx.fillText(tLbl, padL + plotW + 8, valToY(tv));
      }

      const xStep = Math.max(1, Math.ceil(items.length / Math.max(3, Math.floor(plotW / 72))));
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      let lastRightMo = -Infinity;
      for (let i = 0; i < items.length; i += xStep) {
        const x = idxToX(i);
        const lbl = fmtMonthLabel(items[i].month);
        const w = ctx.measureText(lbl).width;
        if (x - w / 2 < lastRightMo + 10) continue;
        ctx.fillText(lbl, x, padT + plotH + 6);
        lastRightMo = x + w / 2;
      }
      ctx.restore();

      this.geom = { kind: "monthly", isPct, barW, padL, axisR, padT, plotW, plotH, items, idxToX, valToY, zeroY };
    },

    _drawBySymbol(ctx, W, H, items, vpH = H) {
      const show = Array.isArray(items) ? items : [];
      if (!show.length) {
        this.geom = { kind: "by_symbol", bars: [] };
        return;
      }
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
      const textCol = CANVAS_COLORS.text || (isDark ? "#f1f5f9" : "#0f172a");
      const mutedCol = CANVAS_COLORS.muted || "#64748b";
      const zebraFill = isDark ? "rgba(148, 163, 184, 0.06)" : "rgba(15, 23, 42, 0.024)";
      const axisCol = isDark ? "#334155" : "#cbd5e1";

      ctx.save();
      ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
      let maxSymW = 48;
      for (let i = 0; i < show.length; i++) {
        const w = ctx.measureText(String(show[i].symbol || "")).width;
        if (w > maxSymW) maxSymW = w;
      }
      const symColW = Math.min(104, Math.max(62, Math.ceil(maxSymW) + 14));
      const valPad = W < 440 ? 64 : 78;
      const padL = symColW + valPad;
      const padR = valPad + 12;
      const padT = 26;
      const padB = 14;
      const plotW = Math.max(60, W - padL - padR);
      const plotH = Math.max(40, H - padT - padB);
      const maxAbs = Math.max(1, ...show.map((s) => Math.abs(s.pnl || 0)));
      const zeroX = padL + plotW / 2;
      const halfBarMax = Math.max(18, plotW * 0.48);
      const rowH = plotH / Math.max(1, show.length);
      const barH = Math.max(9, Math.min(18, rowH * 0.62));

      // Header strip showing total traded ticker count & scroll cue
      ctx.fillStyle = mutedCol;
      ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(nwTr(`All ${show.length} traded tickers`), 12, 13);

      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.fillText(isPrivacyOn() ? "$••••" : "$0", zeroX, 13);

      if (H > vpH + 2 && W >= 360) {
        ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "right";
        ctx.fillText(nwTr("Scroll to view all ↕"), W - 12, 13);
      }

      ctx.strokeStyle = isDark ? "#1e293b" : "#e2e8f0";
      ctx.beginPath();
      ctx.moveTo(0, padT - 2.5);
      ctx.lineTo(W, padT - 2.5);
      ctx.stroke();

      // Alternating zebra stripes for easy scanning across all tickers
      for (let i = 0; i < show.length; i++) {
        if (i % 2 === 1) {
          ctx.fillStyle = zebraFill;
          ctx.fillRect(0, padT + rowH * i, W, rowH);
        }
      }

      // Shared $0 center axis
      ctx.strokeStyle = axisCol;
      ctx.beginPath();
      ctx.moveTo(Math.round(zeroX) + 0.5, padT);
      ctx.lineTo(Math.round(zeroX) + 0.5, padT + plotH);
      ctx.stroke();

      const bars = [];
      for (let i = 0; i < show.length; i++) {
        const s = show[i];
        const cy = padT + rowH * (i + 0.5);
        const pnl = Number(s.pnl || 0);
        const bw = Math.abs(pnl) > 1e-6 ? Math.max(2, (Math.abs(pnl) / maxAbs) * halfBarMax) : 2;
        const bx = pnl >= 0 ? zeroX : zeroX - bw;
        const by = cy - barH / 2;
        ctx.fillStyle = pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        drawRoundRect(ctx, bx, by, bw, barH, 3);
        ctx.fill();

        ctx.fillStyle = textCol;
        ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        const rawSym = String(s.symbol || "");
        const clipSym = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, rawSym, symColW - 14) : rawSym;
        ctx.fillText(clipSym, symColW - 8, cy);

        ctx.fillStyle = pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = pnl >= 0 ? "left" : "right";
        ctx.fillText(fmtMoney(pnl, { compact: true, signed: true }), pnl >= 0 ? bx + bw + 6 : bx - 6, cy);
        bars.push({ item: s, y: padT + rowH * i, h: rowH });
      }
      ctx.restore();

      this.geom = { kind: "by_symbol", bars };
    },

    _drawByTaxBucket(ctx, W, H, items, vpH = H) {
      const show = Array.isArray(items) ? items : [];
      if (!show.length) {
        this.geom = { kind: "by_tax_bucket", bars: [] };
        return;
      }
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
      const textCol = CANVAS_COLORS.text || (isDark ? "#f1f5f9" : "#0f172a");
      const mutedCol = CANVAS_COLORS.muted || "#64748b";
      const zebraFill = isDark ? "rgba(148, 163, 184, 0.06)" : "rgba(15, 23, 42, 0.024)";
      const axisCol = isDark ? "#334155" : "#cbd5e1";

      const totalPnl = show.reduce((s, b) => s + Number(b.pnl || 0), 0);
      const totalBankInt = show.reduce((s, b) => s + Number(b.bankInterest || 0), 0);
      const compact = W < 520;
      const lblColW = compact ? 116 : 186;
      const valPad = compact ? 68 : 92;
      const padL = lblColW + valPad;
      const padR = valPad + 12;
      const padT = 26;
      const padB = 14;
      const plotW = Math.max(60, W - padL - padR);
      const plotH = Math.max(60, H - padT - padB);
      const maxAbs = Math.max(1, ...show.map((b) => Math.abs(b.pnl || 0)));
      const zeroX = padL + plotW / 2;
      const halfBarMax = Math.max(20, plotW * 0.48);
      const rowH = plotH / Math.max(1, show.length);
      const barH = Math.max(14, Math.min(24, rowH * 0.48));

      ctx.save();
      // Header strip
      ctx.fillStyle = mutedCol;
      ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const hdrTitle = nwTr(totalBankInt > 0.005 ? "Realized P&L & Bank Interest by Tax Bucket" : "Realized P&L by Tax Bucket");
      const maxHdrW = Math.max(60, zeroX - 36);
      const clipTitle = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, hdrTitle, maxHdrW) : hdrTitle;
      ctx.fillText(clipTitle, 12, 13);

      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.fillText(isPrivacyOn() ? "$••••" : "$0", zeroX, 13);

      if (W >= 360) {
        ctx.fillStyle = totalPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.font = `700 10.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "right";
        ctx.fillText(`${nwTr("Total")}: ${fmtMoney(totalPnl, { compact: true, signed: true })}`, W - 12, 13);
      }

      ctx.strokeStyle = isDark ? "#1e293b" : "#e2e8f0";
      ctx.beginPath();
      ctx.moveTo(0, padT - 2.5);
      ctx.lineTo(W, padT - 2.5);
      ctx.stroke();

      for (let i = 0; i < show.length; i++) {
        if (i % 2 === 1) {
          ctx.fillStyle = zebraFill;
          ctx.fillRect(0, padT + rowH * i, W, rowH);
        }
      }

      // Shared $0 center axis
      ctx.strokeStyle = axisCol;
      ctx.beginPath();
      ctx.moveTo(Math.round(zeroX) + 0.5, padT);
      ctx.lineTo(Math.round(zeroX) + 0.5, padT + plotH);
      ctx.stroke();

      const bars = [];
      for (let i = 0; i < show.length; i++) {
        const b = show[i];
        const rowTop = padT + rowH * i;
        const cy = rowTop + rowH * 0.5;
        const pnl = Number(b.pnl || 0);
        const bw = Math.abs(pnl) > 1e-6 ? Math.max(3, (Math.abs(pnl) / maxAbs) * halfBarMax) : 3;
        const bx = pnl >= 0 ? zeroX : zeroX - bw;
        const by = cy - barH / 2;

        // Highlight active scoped tax bucket subtly
        if (APP.scope && (APP.scope.kind === "bucket" || APP.scope.kind === "trading_bucket") && APP.scope.value === b.bucket) {
          ctx.fillStyle = isDark ? "rgba(56, 189, 248, 0.12)" : "rgba(2, 132, 199, 0.08)";
          ctx.fillRect(0, rowTop, W, rowH);
        }

        // Diverging bar (green gain / red loss) + small tax-bucket identity cap at $0 axis
        ctx.fillStyle = pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        drawRoundRect(ctx, bx, by, bw, barH, 4);
        ctx.fill();

        ctx.fillStyle = b.color || "#0284c7";
        ctx.fillRect(pnl >= 0 ? zeroX : zeroX - 3, by, 3, barH);

        // Left tax-bucket dot + localized label + trade count/win-rate sub-label
        const dotX = 16;
        const txtX = 28;
        const hasSub = rowH >= 36;
        ctx.beginPath();
        ctx.arc(dotX, hasSub ? cy - 6 : cy, 4.2, 0, Math.PI * 2);
        ctx.fillStyle = b.color || "#0284c7";
        ctx.fill();

        ctx.fillStyle = textCol;
        ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        const dispName = nwTr(compact ? (b.short || b.bucket) : (b.short || b.label || b.bucket));
        const clipName = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, dispName, lblColW - txtX - 6) : dispName;
        ctx.fillText(clipName, txtX, hasSub ? cy - 6 : cy);

        if (hasSub) {
          const wr = Math.round(Number(b.winRate || 0));
          const bInt = Number(b.bankInterest || 0);
          const bIntCnt = Number(b.interestCount || 0);
          let subTxt;
          if (b.trades > 0 && bInt > 0.005) {
            subTxt = `${nwTr(`${b.trades} trades • ${wr}% win`)} • ${fmtMoney(bInt, { compact: bInt >= 10, signed: true })} ${nwTr("Int.")}`;
          } else if (b.trades === 0 && bInt > 0.005) {
            subTxt = nwTr(`${bIntCnt} interest`);
          } else {
            subTxt = nwTr(`${b.trades} trades • ${wr}% win`);
          }
          ctx.fillStyle = mutedCol;
          ctx.font = `600 10px ${CANVAS_SANS_FONT}`;
          const clipSub = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, subTxt, lblColW - txtX - 6) : subTxt;
          ctx.fillText(clipSub, txtX, cy + 9);
        }

        // Value label next to bar end
        ctx.fillStyle = pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = pnl >= 0 ? "left" : "right";
        ctx.fillText(fmtMoney(pnl, { compact: true, signed: true }), pnl >= 0 ? bx + bw + 7 : bx - 7, cy);

        bars.push({ item: b, y: rowTop, h: rowH });
      }
      ctx.restore();

      this.geom = { kind: "by_tax_bucket", bars };
    },

    _drawByTaxAccounts(ctx, W, H, items, vpH = H) {
      const show = Array.isArray(items) ? items : [];
      if (!show.length) {
        this.geom = { kind: "by_tax_accounts", bars: [], backBtn: null };
        return;
      }
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
      const textCol = CANVAS_COLORS.text || (isDark ? "#f1f5f9" : "#0f172a");
      const mutedCol = CANVAS_COLORS.muted || "#64748b";
      const zebraFill = isDark ? "rgba(148, 163, 184, 0.06)" : "rgba(15, 23, 42, 0.024)";
      const axisCol = isDark ? "#334155" : "#cbd5e1";

      const totalPnl = show.reduce((s, a) => s + Number(a.pnl || 0), 0);
      const compact = W < 540;
      const lblColW = compact ? 136 : 214;
      const valPad = compact ? 64 : 90;
      const padL = lblColW + valPad;
      const padR = valPad + 12;
      const padT = 32;
      const padB = 14;
      const plotW = Math.max(60, W - padL - padR);
      const plotH = Math.max(60, H - padT - padB);
      const maxAbs = Math.max(1, ...show.map((a) => Math.abs(a.pnl || 0)));
      const zeroX = padL + plotW / 2;
      const halfBarMax = Math.max(20, plotW * 0.48);
      const rowH = plotH / Math.max(1, show.length);
      const barH = Math.max(14, Math.min(24, rowH * 0.48));

      ctx.save();
      // Clickable "← All Tax Buckets" back pill in header strip
      const backTxt = nwTr("← All Tax Buckets");
      ctx.font = `700 10.5px ${CANVAS_SANS_FONT}`;
      const backW = Math.ceil(ctx.measureText(backTxt).width) + 16;
      const backBtn = { x: 10, y: 5, w: backW, h: 20 };
      drawRoundRect(ctx, backBtn.x, backBtn.y, backBtn.w, backBtn.h, 999);
      ctx.fillStyle = isDark ? "rgba(56, 189, 248, 0.16)" : "rgba(2, 132, 199, 0.10)";
      ctx.fill();
      ctx.strokeStyle = isDark ? "rgba(56, 189, 248, 0.40)" : "rgba(2, 132, 199, 0.32)";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = CANVAS_COLORS.accent || "#0284c7";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(backTxt, backBtn.x + 8, backBtn.y + backBtn.h / 2 + 0.5);

      // Active bucket context label next to back button
      const scopeBk = (APP.scope && (APP.scope.kind === "bucket" || APP.scope.kind === "trading_bucket"))
        ? APP.scope.value
        : ((show[0] && show[0].tradingTaxBucket) || (show[0] && show[0].taxBucket === "cash" ? "taxable" : show[0] && show[0].taxBucket) || "other");
      const bkMeta = TAX_BUCKET_META[scopeBk] || TAX_BUCKET_META.other;
      const hdrTxt = `${nwTr(bkMeta.short)} • ${nwTr(show.length === 1 ? "1 account" : `${show.length} accounts`)}`;
      const hdrX = backBtn.x + backBtn.w + 10;
      const maxHdrW = Math.max(40, zeroX - hdrX - 24);
      if (maxHdrW > 50) {
        ctx.fillStyle = mutedCol;
        ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
        const clipHdr = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, hdrTxt, maxHdrW) : hdrTxt;
        ctx.fillText(clipHdr, hdrX, 15.5);
      }

      ctx.fillStyle = mutedCol;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.fillText(isPrivacyOn() ? "$••••" : "$0", zeroX, 15.5);

      if (W >= 360) {
        ctx.fillStyle = totalPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.font = `700 10.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "right";
        ctx.fillText(`${nwTr("Total")}: ${fmtMoney(totalPnl, { compact: true, signed: true })}`, W - 12, 15.5);
      }

      ctx.strokeStyle = isDark ? "#1e293b" : "#e2e8f0";
      ctx.beginPath();
      ctx.moveTo(0, padT - 2.5);
      ctx.lineTo(W, padT - 2.5);
      ctx.stroke();

      for (let i = 0; i < show.length; i++) {
        if (i % 2 === 1) {
          ctx.fillStyle = zebraFill;
          ctx.fillRect(0, padT + rowH * i, W, rowH);
        }
      }

      // Shared $0 center axis
      ctx.strokeStyle = axisCol;
      ctx.beginPath();
      ctx.moveTo(Math.round(zeroX) + 0.5, padT);
      ctx.lineTo(Math.round(zeroX) + 0.5, padT + plotH);
      ctx.stroke();

      const bars = [];
      for (let i = 0; i < show.length; i++) {
        const a = show[i];
        const rowTop = padT + rowH * i;
        const cy = rowTop + rowH * 0.5;
        const pnl = Number(a.pnl || 0);
        const hasPnl = Math.abs(pnl) > 0.005;
        const bw = hasPnl ? Math.max(3, (Math.abs(pnl) / maxAbs) * halfBarMax) : 3;
        const bx = pnl >= 0 ? zeroX : zeroX - bw;
        const by = cy - barH / 2;

        if (APP.scope && APP.scope.kind === "account" && APP.scope.value === a.accountId) {
          ctx.fillStyle = isDark ? "rgba(56, 189, 248, 0.12)" : "rgba(2, 132, 199, 0.08)";
          ctx.fillRect(0, rowTop, W, rowH);
        }

        // Diverging bar (green gain, red loss, neutral slate tick for $0 / 0-trade accounts)
        ctx.fillStyle = hasPnl ? (pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down) : (isDark ? "#475569" : "#94a3b8");
        drawRoundRect(ctx, bx, by, bw, barH, 4);
        ctx.fill();

        // Account swatch dot + fmtAccountName (respects Hide Account Names & Privacy Mode!)
        const dotX = 16;
        const txtX = 28;
        const hasSub = rowH >= 36;
        ctx.beginPath();
        ctx.arc(dotX, hasSub ? cy - 6 : cy, 4.2, 0, Math.PI * 2);
        ctx.fillStyle = a.color || bkMeta.color;
        ctx.fill();

        const dispName = fmtAccountName(a.accountId, a.accountName);
        ctx.fillStyle = textCol;
        ctx.font = `700 11.5px ${CANVAS_SANS_FONT}`;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        const clipName = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, dispName, lblColW - txtX - 6) : dispName;
        ctx.fillText(clipName, txtX, hasSub ? cy - 6 : cy);

        if (hasSub) {
          const instShort = a.institution ? institutionShort(a.institution) : "";
          const dispNum = fmtAccountNumber(a.maskedNumber);
          const metaParts = [];
          if (instShort) metaParts.push(instShort);
          if (dispNum) metaParts.push(dispNum);
          const aInt = Number(a.bankInterest || 0);
          const aIntCnt = Number(a.interestCount || 0);
          if (a.trades > 0 && aInt > 0.005) {
            metaParts.push(`${nwTr(`${a.trades} trades`)} • ${fmtMoney(aInt, { compact: aInt >= 10, signed: true })} ${nwTr("Int.")}`);
          } else if (a.trades > 0) {
            metaParts.push(nwTr(`${a.trades} trades • ${Math.round(Number(a.winRate || 0))}% win`));
          } else if (aInt > 0.005) {
            metaParts.push(nwTr(`${aIntCnt} interest`));
          } else {
            metaParts.push(nwTr("0 trades"));
          }
          const subTxt = metaParts.join(" • ");
          ctx.fillStyle = mutedCol;
          ctx.font = `600 10px ${CANVAS_SANS_FONT}`;
          const clipSub = typeof _clipCanvasText === "function" ? _clipCanvasText(ctx, subTxt, lblColW - txtX - 6) : subTxt;
          ctx.fillText(clipSub, txtX, cy + 9);
        }

        // Value label
        ctx.fillStyle = hasPnl ? (pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down) : mutedCol;
        ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = pnl >= 0 ? "left" : "right";
        const valTxt = hasPnl ? fmtMoney(pnl, { compact: Math.abs(pnl) >= 10, signed: true }) : fmtMoney(0, { compact: true });
        ctx.fillText(valTxt, pnl >= 0 ? bx + bw + 7 : bx - 7, cy);

        bars.push({ item: a, y: rowTop, h: rowH });
      }
      ctx.restore();

      this.geom = { kind: "by_tax_accounts", bars, backBtn };
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const g = this.geom;
      if (!g) return;
      const ctx = this.dc.octx;

      if (this.hoverBackBtn && g.backBtn) {
        const bb = g.backBtn;
        ctx.save();
        drawRoundRect(ctx, bb.x, bb.y, bb.w, bb.h, 999);
        ctx.fillStyle = "rgba(2, 132, 199, 0.16)";
        ctx.fill();
        ctx.strokeStyle = CANVAS_COLORS.accent || "#0284c7";
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.restore();
        return;
      }
      if (this.hoverIdx < 0) return;

      if (g.kind === "by_symbol" || g.kind === "by_tax_bucket" || g.kind === "by_tax_accounts") {
        const b = g.bars[this.hoverIdx];
        if (!b) return;
        ctx.save();
        ctx.fillStyle = "rgba(2, 132, 199, 0.10)";
        ctx.fillRect(0, b.y, this.dc.w, b.h);
        const stEl = this.dc.stage;
        const visTop = stEl ? stEl.scrollTop : 0;
        const visH = stEl ? Math.max(80, stEl.clientHeight) : this.dc.h;
        ctx.translate(0, visTop);
        const s = b.item;
        const tipY = Math.max(4, Math.min(visH - 4, this.my - visTop));
        if (g.kind === "by_tax_accounts") {
          const dispName = fmtAccountName(s.accountId, s.accountName);
          const dispNum = fmtAccountNumber(s.maskedNumber);
          const pfTxt = s.trades > 0 ? (Number.isFinite(s.profitFactor) ? s.profitFactor.toFixed(2) : "∞") : "--";
          const sInt = Number(s.bankInterest || 0);
          const sIntCnt = Number(s.interestCount || 0);
          const sTrPnl = Number(s.tradingPnl !== undefined ? s.tradingPnl : s.pnl);
          const rows = [];
          if (s.institution || dispNum) {
            rows.push({ k: "Institution", v: [s.institution ? institutionShort(s.institution) : "", dispNum].filter(Boolean).join(" • ") });
          }
          if (sInt > 0.005 && s.trades > 0) {
            rows.push({ k: "Total (P&L + Int.)", v: fmtMoney(s.pnl, { signed: Math.abs(s.pnl) > 0.005 }), vColor: s.pnl > 0.005 ? CANVAS_COLORS.up : (s.pnl < -0.005 ? CANVAS_COLORS.down : undefined), color: s.color });
            rows.push({ k: "Trading P&L", v: fmtMoney(sTrPnl, { signed: Math.abs(sTrPnl) > 0.005 }), vColor: sTrPnl > 0.005 ? CANVAS_COLORS.up : (sTrPnl < -0.005 ? CANVAS_COLORS.down : undefined) });
            rows.push({ k: "Bank Interest", v: `${fmtMoney(sInt, { signed: true })} (${nwTr(sIntCnt === 1 ? "1 pmt" : `${sIntCnt} pmts`)})`, vColor: CANVAS_COLORS.up });
          } else if (sInt > 0.005) {
            rows.push({ k: "Bank Interest", v: fmtMoney(sInt, { signed: true }), vColor: CANVAS_COLORS.up, color: s.color });
            rows.push({ k: "Interest Payments", v: String(sIntCnt) });
          } else {
            rows.push({ k: "Realized P&L", v: fmtMoney(s.pnl, { signed: Math.abs(s.pnl) > 0.005 }), vColor: s.pnl > 0.005 ? CANVAS_COLORS.up : (s.pnl < -0.005 ? CANVAS_COLORS.down : undefined), color: s.color });
          }
          rows.push({ k: "Closed Trades", v: s.trades > 0 ? `${s.trades} (${s.wins}W/${s.losses}L)` : "0" });
          if (s.trades > 0) {
            rows.push({ k: "Win Rate", v: `${Number(s.winRate || 0).toFixed(0)}%` });
            rows.push({ k: "Profit Factor", v: pfTxt });
            rows.push({ k: "Tickers", v: String(s.tickerCount) });
          }
          if (s.topSymbol) {
            rows.push({ k: "Top Ticker", v: `${s.topSymbol} (${fmtMoney(s.topPnl, { compact: true, signed: true })})`, vColor: CANVAS_COLORS.up });
          }
          if (s.worstSymbol && s.worstSymbol !== s.topSymbol) {
            rows.push({ k: "Worst Ticker", v: `${s.worstSymbol} (${fmtMoney(s.worstPnl, { compact: true, signed: true })})`, vColor: CANVAS_COLORS.down });
          }
          if (s.fees > 0.005) {
            rows.push({ k: "Fees", v: fmtMoney(s.fees) });
          }
          const isAcctAct = APP.scope && APP.scope.kind === "account" && APP.scope.value === s.accountId;
          rows.push({ k: "Action", v: nwTr(isAcctAct ? "Click again to return to bucket" : "Click to isolate account") });
          drawCanvasTooltip(ctx, this.mx, tipY, this.dc.w, visH, dispName, rows);
        } else if (g.kind === "by_tax_bucket") {
          const pfTxt = s.trades > 0 ? (Number.isFinite(s.profitFactor) ? s.profitFactor.toFixed(2) : "∞") : "--";
          const sInt = Number(s.bankInterest || 0);
          const sIntCnt = Number(s.interestCount || 0);
          const sTrPnl = Number(s.tradingPnl !== undefined ? s.tradingPnl : s.pnl);
          const rows = [];
          if (sInt > 0.005) {
            rows.push({ k: "Total (P&L + Int.)", v: fmtMoney(s.pnl, { signed: true }), vColor: s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down, color: s.color });
            if (s.trades > 0) {
              rows.push({ k: "Trading P&L", v: fmtMoney(sTrPnl, { signed: true }), vColor: sTrPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down });
            }
            rows.push({ k: "Bank Interest", v: `${fmtMoney(sInt, { signed: true })} (${nwTr(sIntCnt === 1 ? "1 pmt" : `${sIntCnt} pmts`)})`, vColor: CANVAS_COLORS.up });
          } else {
            rows.push({ k: "Realized P&L", v: fmtMoney(s.pnl, { signed: true }), vColor: s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down, color: s.color });
          }
          rows.push({ k: "Closed Trades", v: s.trades > 0 ? `${s.trades} (${s.wins}W/${s.losses}L)` : "0" });
          if (s.trades > 0) {
            rows.push({ k: "Win Rate", v: `${Number(s.winRate || 0).toFixed(0)}%` });
            rows.push({ k: "Profit Factor", v: pfTxt });
          }
          rows.push({ k: "Tickers / Accts", v: nwTr(`${s.tickerCount} tickers • ${s.accountCount} accts`) });
          if (s.topSymbol) {
            rows.push({ k: "Top Ticker", v: `${s.topSymbol} (${fmtMoney(s.topPnl, { compact: true, signed: true })})`, vColor: CANVAS_COLORS.up });
          }
          if (s.worstSymbol && s.worstSymbol !== s.topSymbol) {
            rows.push({ k: "Worst Ticker", v: `${s.worstSymbol} (${fmtMoney(s.worstPnl, { compact: true, signed: true })})`, vColor: CANVAS_COLORS.down });
          }
          if (s.fees > 0.005) {
            rows.push({ k: "Fees", v: fmtMoney(s.fees) });
          }
          rows.push({ k: "Action", v: nwTr("Click to view accounts in bucket") });
          drawCanvasTooltip(ctx, this.mx, tipY, this.dc.w, visH, nwTr(s.label || s.short || s.bucket), rows);
        } else {
          drawCanvasTooltip(ctx, this.mx, tipY, this.dc.w, visH, s.symbol, [
            { k: "Realized P&L", v: fmtMoney(s.pnl, { signed: true }), vColor: s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
            { k: "Closed Trades", v: String(s.trades) },
            { k: "Win Rate", v: `${((s.wins / Math.max(1, s.trades)) * 100).toFixed(0)}%` },
          ]);
        }
        ctx.restore();
        return;
      }

      const it = g.items[this.hoverIdx];
      if (!it) return;
      const cx = g.idxToX(this.hoverIdx);
      const val = g.kind === "equity" ? it.cumPnl : (g.isPct ? Number(it.pnlPct || 0) : Number(it.pnl || 0));
      const cy = g.valToY(val);

      ctx.save();
      if (g.kind === "monthly" && g.barW && g.zeroY !== undefined) {
        const top = Math.min(cy, g.zeroY);
        const bh = Math.max(2, Math.abs(cy - g.zeroY));
        ctx.strokeStyle = CANVAS_COLORS.accent || "#0284c7";
        ctx.lineWidth = 1.6;
        drawRoundRect(ctx, cx - g.barW / 2 - 1, top - 1, g.barW + 2, bh + 2, 4);
        ctx.stroke();
      }
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, g.padT);
      ctx.lineTo(Math.round(cx) + 0.5, g.padT + g.plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      const pillTxt = (g.kind === "monthly" && g.isPct)
        ? fmtPct(val, { signed: true, decimals: 2 })
        : fmtMoney(val, { compact: true, signed: true });
      drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, pillTxt, "#0f172a");
      const title = g.kind === "equity" ? `${fmtShortDate(it.date)} • ${it.symbol}` : fmtMonthLabel(it.month);
      let rows;
      if (g.kind === "equity") {
        rows = [
          { k: "Trade P&L", v: fmtMoney(it.tradePnl, { signed: true }), vColor: it.tradePnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          { k: "Cumulative", v: fmtMoney(it.cumPnl, { signed: true }), vColor: it.cumPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        ];
      } else {
        const pnlCol = it.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        const pctCol = Number(it.pnlPct || 0) >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        const rPct = { k: "Monthly Return %", v: fmtPct(Number(it.pnlPct || 0), { signed: true, decimals: 2 }), vColor: pctCol };
        const rDol = { k: "Monthly Realized", v: fmtMoney(it.pnl, { signed: true }), vColor: pnlCol };
        rows = g.isPct ? [rPct, rDol] : [rDol, rPct];
        if (it.basis > 0) {
          const basisLbl = it.basisType === "balance"
            ? "Month-Start Value"
            : (it.basisType === "cost" ? "Closed Cost Basis" : "Portfolio Value");
          rows.push({ k: basisLbl, v: fmtMoney(it.basis) });
        }
        if (it.trades > 0) {
          rows.push({ k: "Closed Trades", v: `${it.trades} (${it.wins || 0}W/${it.losses || 0}L)` });
        }
      }
      drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.padT + g.plotH, title, rows);
      ctx.restore();
    },
  };
