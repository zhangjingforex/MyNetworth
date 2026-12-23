  // --- 2-Layer Interactive HTML5 Canvas Cash Flow & Passive Income Chart ---
  const cashflowChart = {
    dc: null,
    geom: null,
    hoverIdx: -1,

    init() {
      this.dc = new DualCanvas("cf-stage", "cf-canvas-base", "cf-canvas-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.geom || !this.geom.items.length) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const frac = Math.max(0, Math.min(1, (mx - this.geom.padL) / Math.max(1, this.geom.plotW)));
        this.hoverIdx = Math.min(this.geom.items.length - 1, Math.round(frac * (this.geom.items.length - 1)));
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        this.hoverIdx = -1;
        this.drawOverlay();
      });
    },

    draw() {
      if (!this.dc || APP.activeView !== "cashflow") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.cfMode}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;
      const d = APP.derived;

      if (APP.cfMode === "cumulative") {
        this._drawCumulative(ctx, W, H, (d && d.series) || []);
      } else if (APP.cfMode === "income") {
        this._drawIncomeBars(ctx, W, H, (d && d.monthlyCashFlow) || []);
      } else {
        this._drawMonthlyFlows(ctx, W, H, (d && d.monthlyCashFlow) || []);
      }
      this.drawOverlay();
    },

    _drawMonthlyFlows(ctx, W, H, items) {
      if (!items.length) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync accounts or import Activity / Empower CSV to visualize Monthly Cash Flows & Income"), W / 2, H / 2);
        return;
      }
      const padL = 16, axisR = 80, padT = 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMin = 0, yMax = 0;
      for (const m of items) {
        yMax = Math.max(yMax, m.contributions + m.dividends + m.interest);
        yMin = Math.min(yMin, -(m.withdrawals + m.feesTax));
      }
      const pad = Math.max(100, (yMax - yMin) * 0.14);
      yMin = Math.min(0, yMin - pad * 0.6);
      yMax += pad;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(2, Math.min(28, slotW * 0.68));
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
        const m = items[i];
        const x = idxToX(i) - barW / 2;
        // Contributions bar (sky blue)
        if (m.contributions > 0) {
          const y1 = valToY(m.contributions);
          ctx.fillStyle = "#0284c7";
          ctx.fillRect(x, y1, barW, Math.max(1, zeroY - y1));
        }
        // Dividends + Interest stacked above contributions (amber)
        const inc = m.dividends + m.interest + m.capGains;
        if (inc > 0) {
          const y0 = valToY(m.contributions);
          const y1 = valToY(m.contributions + inc);
          ctx.fillStyle = "#d97706";
          ctx.fillRect(x, y1, barW, Math.max(2, y0 - y1));
        }
        // Withdrawals + fees below zero (crimson)
        const out = m.withdrawals + m.feesTax;
        if (out > 0) {
          const y1 = valToY(-out);
          ctx.fillStyle = "#d92d20";
          ctx.fillRect(x, zeroY, barW, Math.max(2, y1 - zeroY));
        }
      }

      // Net cash flow line overlay
      ctx.beginPath();
      for (let i = 0; i < items.length; i++) {
        const x = idxToX(i), y = valToY(items[i].netCashFlow);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = "#0f172a";
      ctx.lineWidth = 1.6;
      ctx.stroke();

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true, signed: true }), padL + plotW + 8, valToY(tv));

      const xStep = Math.max(1, Math.ceil(items.length / Math.max(3, Math.floor(plotW / 76))));
      ctx.textBaseline = "top";
      for (let i = 0; i < items.length; i += xStep) {
        const x = idxToX(i);
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        ctx.fillText(fmtMonthLabel(items[i].month), x, padT + plotH + 6);
      }
      ctx.restore();

      this.geom = { kind: "monthly", padL, axisR, padT, plotW, plotH, items, idxToX, valToY };
    },

    _drawIncomeBars(ctx, W, H, items) {
      if (!items.length) {
        this.geom = null;
        return;
      }
      const padL = 16, axisR = 80, padT = 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMax = 50;
      for (const m of items) yMax = Math.max(yMax, m.dividends + m.interest + m.capGains);
      yMax *= 1.18;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(2, Math.min(30, slotW * 0.68));
      const idxToX = (i) => padL + slotW * (i + 0.5);
      const valToY = (v) => padT + plotH - (v / Math.max(1e-6, yMax)) * plotH;
      const baseY = padT + plotH;

      const ticks = niceTicks(0, yMax, 5);
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.beginPath();
      for (const tv of ticks) {
        const y = Math.round(valToY(tv)) + 0.5;
        ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y);
      }
      ctx.stroke();

      for (let i = 0; i < items.length; i++) {
        const m = items[i];
        const x = idxToX(i) - barW / 2;
        const div = m.dividends + m.capGains;
        const intr = m.interest;
        if (div > 0) {
          const y1 = valToY(div);
          ctx.fillStyle = "#089981";
          ctx.fillRect(x, y1, barW, Math.max(1, baseY - y1));
        }
        if (intr > 0) {
          const y0 = valToY(div);
          const y1 = valToY(div + intr);
          ctx.fillStyle = "#d97706";
          ctx.fillRect(x, y1, barW, Math.max(2, y0 - y1));
        }
      }

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true }), padL + plotW + 8, valToY(tv));

      const xStep = Math.max(1, Math.ceil(items.length / Math.max(3, Math.floor(plotW / 76))));
      ctx.textBaseline = "top";
      for (let i = 0; i < items.length; i += xStep) {
        const x = idxToX(i);
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        ctx.fillText(fmtMonthLabel(items[i].month), x, padT + plotH + 6);
      }
      ctx.restore();

      this.geom = { kind: "income", padL, axisR, padT, plotW, plotH, items, idxToX, valToY };
    },

    _drawCumulative(ctx, W, H, series) {
      if (!series.length) {
        this.geom = null;
        return;
      }
      const padL = 16, axisR = 80, padT = 14, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMin = Infinity, yMax = -Infinity;
      for (const pt of series) {
        yMin = Math.min(yMin, pt.total, pt.investedCapital);
        yMax = Math.max(yMax, pt.total, pt.investedCapital);
      }
      const pad = Math.max(100, (yMax - yMin) * 0.12);
      yMin = Math.max(0, yMin - pad);
      yMax += pad;

      const idxToX = (i) => series.length <= 1 ? padL + plotW / 2 : padL + (i / (series.length - 1)) * plotW;
      const valToY = (v) => padT + plotH - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;

      const ticks = niceTicks(yMin, yMax, 5);
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.beginPath();
      for (const tv of ticks) {
        const y = Math.round(valToY(tv)) + 0.5;
        ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y);
      }
      ctx.stroke();

      // Market growth spread shading
      ctx.beginPath();
      for (let i = 0; i < series.length; i++) {
        const x = idxToX(i), y = valToY(series[i].total);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      for (let i = series.length - 1; i >= 0; i--) ctx.lineTo(idxToX(i), valToY(series[i].investedCapital));
      ctx.closePath();
      ctx.fillStyle = "rgba(8, 153, 129, 0.18)";
      ctx.fill();

      // Invested Capital line
      ctx.beginPath();
      for (let i = 0; i < series.length; i++) {
        const x = idxToX(i), y = valToY(series[i].investedCapital);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = "#475569";
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.setLineDash([]);

      // Total Value line
      ctx.beginPath();
      for (let i = 0; i < series.length; i++) {
        const x = idxToX(i), y = valToY(series[i].total);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = CANVAS_COLORS.accent;
      ctx.lineWidth = 2.4;
      ctx.stroke();

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true }), padL + plotW + 8, valToY(tv));

      const xStep = Math.max(1, Math.ceil(series.length / Math.max(3, Math.floor(plotW / 80))));
      ctx.textBaseline = "top";
      for (let i = 0; i < series.length; i += xStep) {
        const x = idxToX(i);
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        ctx.fillText(fmtMonthLabel(series[i].date.slice(0, 7)), x, padT + plotH + 6);
      }
      ctx.restore();

      this.geom = { kind: "cumulative", padL, axisR, padT, plotW, plotH, items: series, idxToX, valToY };
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const g = this.geom;
      if (!g || this.hoverIdx < 0 || this.hoverIdx >= g.items.length) return;
      const ctx = this.dc.octx;
      const it = g.items[this.hoverIdx];
      const cx = g.idxToX(this.hoverIdx);

      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, g.padT);
      ctx.lineTo(Math.round(cx) + 0.5, g.padT + g.plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      if (g.kind === "cumulative") {
        const cy = g.valToY(it.total);
        drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, fmtMoney(it.total, { compact: true }), "#0f172a");
        drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.padT + g.plotH, fmtShortDate(it.date), [
          { k: "Portfolio Value", v: fmtMoney(it.total), color: CANVAS_COLORS.accent },
          { k: "Net Invested", v: fmtMoney(it.investedCapital), color: "#475569" },
          { k: "Market Gain", v: fmtMoney(it.marketGain, { signed: true }), vColor: it.marketGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        ]);
      } else if (g.kind === "income") {
        const tot = it.dividends + it.interest + it.capGains;
        const cy = g.valToY(tot);
        drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, fmtMoney(tot, { compact: true }), "#0f172a");
        drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.padT + g.plotH, fmtMonthLabel(it.month), [
          { k: "Dividends", v: fmtMoney(it.dividends + it.capGains), color: "#089981" },
          { k: "Interest (SPAXX)", v: fmtMoney(it.interest), color: "#d97706" },
          { k: "Total Income", v: fmtMoney(tot) },
        ]);
      } else {
        const cy = g.valToY(it.netCashFlow);
        drawRightAxisPill(ctx, g.padL + g.plotW, cy, g.axisR, fmtMoney(it.netCashFlow, { compact: true, signed: true }), "#0f172a");
        drawCanvasTooltip(ctx, cx, cy, g.padL + g.plotW, g.padT + g.plotH, fmtMonthLabel(it.month), [
          { k: "Contributions", v: fmtMoney(it.contributions, { signed: true }), color: "#0284c7" },
          { k: "Withdrawals", v: fmtMoney(-it.withdrawals, { signed: true }), color: "#d92d20" },
          { k: "Dividends & Int", v: fmtMoney(it.dividends + it.interest + it.capGains, { signed: true }), color: "#d97706" },
          { k: "Net Cash Flow", v: fmtMoney(it.netCashFlow, { signed: true }), vColor: it.netCashFlow >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        ]);
      }
      ctx.restore();
    },
  };
