  // --- 2-Layer Interactive HTML5 Canvas Trading Realized P&L Chart ---
  const tradingChart = {
    dc: null,
    geom: null,
    lastDrawKey: "",
    hoverIdx: -1,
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
        if (this.geom.kind === "by_symbol") {
          const idx = this.geom.bars.findIndex((b) => this.my >= b.y && this.my <= b.y + b.h);
          this.hoverIdx = idx;
        } else if (this.geom.items.length) {
          const frac = Math.max(0, Math.min(1, (this.mx - this.geom.padL) / Math.max(1, this.geom.plotW)));
          this.hoverIdx = Math.min(this.geom.items.length - 1, Math.round(frac * (this.geom.items.length - 1)));
        }
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        this.hoverIdx = -1;
        this.drawOverlay();
      });
    },

    draw() {
      if (!this.dc || APP.activeView !== "trading") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const useAggPerf = Boolean(APP.trTab === "aggregated" || (APP.trTab === "ai_analysis" && APP.trAiAggregate));
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.trChartMode}|${useAggPerf ? 1 : 0}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const rawTr = APP.derived && APP.derived.trading;
      const tr = (useAggPerf && rawTr && rawTr.aggregatedPerformance) ? rawTr.aggregatedPerformance : rawTr;
      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;

      if (!tr || !tr.totalTrades) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync accounts or import Activity & Orders CSV with buy & sell fills to compute FIFO Realized P&L"), W / 2, H / 2);
        return;
      }

      if (APP.trChartMode === "by_symbol") {
        this._drawBySymbol(ctx, W, H, tr.bySymbol);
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
      const padL = 16, axisR = 80, padT = 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMin = 0, yMax = 0;
      for (const it of items) { yMin = Math.min(yMin, it.pnl); yMax = Math.max(yMax, it.pnl); }
      const pad = Math.max(100, (yMax - yMin) * 0.16);
      yMin -= pad; yMax += pad;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(6, Math.min(34, slotW * 0.64));
      const idxToX = (i) => padL + slotW * (i + 0.5);
      const valToY = (v) => padT + plotH - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;
      const zeroY = valToY(0);

      const ticks = niceTicks(yMin, yMax, 5);
      ctx.save();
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

      for (let i = 0; i < items.length; i++) {
        const x = idxToX(i) - barW / 2;
        const y = valToY(items[i].pnl);
        const top = Math.min(y, zeroY);
        const bh = Math.max(2, Math.abs(y - zeroY));
        ctx.fillStyle = items[i].pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        drawRoundRect(ctx, x, top, barW, bh, 3);
        ctx.fill();
      }

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true, signed: true }), padL + plotW + 8, valToY(tv));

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

      this.geom = { kind: "monthly", padL, axisR, padT, plotW, plotH, items, idxToX, valToY };
    },

    _drawBySymbol(ctx, W, H, items) {
      const show = items.slice(0, 12);
      const padL = 74, padR = 88, padT = 12, padB = 14;
      const plotW = Math.max(80, W - padL - padR);
      const plotH = Math.max(60, H - padT - padB);
      const maxAbs = Math.max(100, ...show.map((s) => Math.abs(s.pnl)));
      const zeroX = padL + plotW / 2;
      const rowH = plotH / Math.max(1, show.length);
      const barH = Math.max(8, Math.min(20, rowH * 0.62));

      ctx.save();
      ctx.strokeStyle = "#cbd5e1";
      ctx.beginPath();
      ctx.moveTo(Math.round(zeroX) + 0.5, padT);
      ctx.lineTo(Math.round(zeroX) + 0.5, padT + plotH);
      ctx.stroke();

      const bars = [];
      show.forEach((s, i) => {
        const cy = padT + rowH * (i + 0.5);
        const bw = Math.max(2, (Math.abs(s.pnl) / maxAbs) * (plotW * 0.46));
        const bx = s.pnl >= 0 ? zeroX : zeroX - bw;
        const by = cy - barH / 2;
        ctx.fillStyle = s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        drawRoundRect(ctx, bx, by, bw, barH, 3);
        ctx.fill();

        ctx.fillStyle = "#0f172a";
        ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(s.symbol, padL - 10, cy);

        ctx.fillStyle = s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
        ctx.textAlign = s.pnl >= 0 ? "left" : "right";
        ctx.fillText(fmtMoney(s.pnl, { compact: true, signed: true }), s.pnl >= 0 ? bx + bw + 6 : bx - 6, cy);
        bars.push({ item: s, y: padT + rowH * i, h: rowH });
      });
      ctx.restore();

      this.geom = { kind: "by_symbol", bars };
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const g = this.geom;
      if (!g || this.hoverIdx < 0) return;
      const ctx = this.dc.octx;

      if (g.kind === "by_symbol") {
        const b = g.bars[this.hoverIdx];
        if (!b) return;
        ctx.save();
        ctx.fillStyle = "rgba(2, 132, 199, 0.08)";
        ctx.fillRect(0, b.y, this.dc.w, b.h);
        ctx.restore();
        const s = b.item;
        drawCanvasTooltip(ctx, this.mx, this.my, this.dc.w, this.dc.h, s.symbol, [
          { k: "Realized P&L", v: fmtMoney(s.pnl, { signed: true }), vColor: s.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          { k: "Closed Trades", v: String(s.trades) },
          { k: "Win Rate", v: `${((s.wins / Math.max(1, s.trades)) * 100).toFixed(0)}%` },
        ]);
        return;
      }

      const it = g.items[this.hoverIdx];
      if (!it) return;
      const cx = g.idxToX(this.hoverIdx);
      const val = g.kind === "equity" ? it.cumPnl : it.pnl;
      const cy = g.valToY(val);

      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, g.padT);
      ctx.lineTo(Math.round(cx) + 0.5, g.padT + g.plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, fmtMoney(val, { compact: true, signed: true }), "#0f172a");
      const title = g.kind === "equity" ? `${fmtShortDate(it.date)} • ${it.symbol}` : fmtMonthLabel(it.month);
      const rows = g.kind === "equity"
        ? [
            { k: "Trade P&L", v: fmtMoney(it.tradePnl, { signed: true }), vColor: it.tradePnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
            { k: "Cumulative", v: fmtMoney(it.cumPnl, { signed: true }), vColor: it.cumPnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          ]
        : [{ k: "Monthly Realized", v: fmtMoney(it.pnl, { signed: true }), vColor: it.pnl >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down }];
      drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.padT + g.plotH, title, rows);
      ctx.restore();
    },
  };
