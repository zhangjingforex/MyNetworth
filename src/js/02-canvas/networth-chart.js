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

    draw() {
      if (!this.dc || APP.activeView !== "overview") return;
      this.dc.resize();
      const emptyEl = document.getElementById("nw-empty");
      const d = APP.derived;
      const series = (d && d.series) || [];
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.nwMode}|${APP.nwScale}|${APP.showDrawdown ? 1 : 0}|${APP.showCashflow ? 1 : 0}`;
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
          const txCnt = (d && (typeof d.txCount === "number" ? d.txCount : (d.transactions && d.transactions.length))) || 0;
          if (txCnt > 0) {
            if (titleEl) titleEl.textContent = `No Balance History for ${APP.scope.label}`;
            if (descEl) descEl.textContent = `${txCnt.toLocaleString("en-US")} activity transaction(s) are loaded from Empower/Activity CSV. Open Cash Flow or Trading & Orders to inspect them, or import an Empower Net Worth / Balances CSV to chart balance history.`;
          } else {
            if (titleEl) titleEl.textContent = "Connect Your Accounts & Exports";
            if (descEl) descEl.textContent = "Sync Fidelity, Charles Schwab, Citi, and Bank of America via SnapTrade OAuth, drop CSV/PDF statements, or load the sample portfolio to explore immediately.";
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

      this.geom = {
        W, H, padL, axisR, plotW, mainTop, mainBot, mainH,
        showDd, ddTop, ddBot, ddH,
        showCf, cfTop, cfBot, cfH,
        yMin, yMax, baseVal, series, valToY,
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
      const xStep = Math.max(1, Math.ceil(series.length / Math.max(3, Math.floor(plotW / 105))));
      ctx.beginPath();
      for (let i = 0; i < series.length; i += xStep) {
        const x = Math.round(this._idxToX(i)) + 0.5;
        ctx.moveTo(x, mainTop);
        ctx.lineTo(x, showCf ? cfBot : (showDd ? ddBot : mainBot));
      }
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.stroke();

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "top";
      const xLblY = (showCf ? cfBot : (showDd ? ddBot : mainBot)) + 6;
      for (let i = 0; i < series.length; i += xStep) {
        const x = this._idxToX(i);
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        ctx.fillText(fmtMonthLabel(series[i].date.slice(0, 7)), x, xLblY);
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
          stacks = d.scopedAccounts.map((a) => ({ key: a.id, color: a.color, get: (pt) => pt.byAccount[a.id] || 0 }));
        } else if (mode === "institution") {
          const instNames = Array.from(new Set(d.scopedAccounts.map((a) => a.institution || "Other")))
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

        // Pane label & right axis
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "700 10px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(nwTr("DRAWDOWN"), padL + 4, ddTop + 2);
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
        const label = `${fmtMoney(delta, { signed: true })} (${fmtPct(pct)})  •  ${fmtShortDate(p0.date)} → ${fmtShortDate(p1.date)}`;
        ctx.font = "700 11.5px ui-monospace, SFMono-Regular, Menlo, monospace";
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
        for (const a of (APP.derived.scopedAccounts || []).slice(0, 6)) {
          rows.push({ k: a.name, v: fmtMoney(pt.byAccount[a.id] || 0), color: a.color });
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
      const d = APP.derived;
      const series = (d && d.series) || [];
      if (!series.length) {
        bar.appendChild(el("span", { class: "muted", text: "No historical balance data yet — sync connected accounts via SnapTrade or import CSV/PDF statements." }));
        return;
      }
      const pt = (idx >= 0 && idx < series.length) ? series[idx] : series[series.length - 1];
      bar.appendChild(el("span", { class: "lg-item" }, [
        el("span", { class: "lg-k", text: fmtShortDate(pt.date) }),
      ]));
      bar.appendChild(el("span", { class: "lg-item" }, [
        el("span", { class: "lg-swatch", style: { background: CANVAS_COLORS.accent } }),
        el("span", { class: "lg-k", text: "Net Worth" }),
        el("span", { class: "lg-v", text: fmtMoney(pt.total) }),
      ]));
      if (APP.nwMode === "capital") {
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-swatch", style: { background: "#475569" } }),
          el("span", { class: "lg-k", text: "Invested" }),
          el("span", { class: "lg-v", text: fmtMoney(pt.investedCapital) }),
        ]));
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-swatch", style: { background: CANVAS_COLORS.up } }),
          el("span", { class: "lg-k", text: "Market Gain" }),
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
        for (const a of (d.scopedAccounts || []).slice(0, 6)) {
          bar.appendChild(el("span", { class: "lg-item" }, [
            el("span", { class: "lg-swatch", style: { background: a.color } }),
            el("span", { class: "lg-k", text: a.name }),
            el("span", { class: "lg-v", text: fmtMoney(pt.byAccount[a.id] || 0, { compact: true }) }),
          ]));
        }
      } else if (APP.nwMode === "tax") {
        for (const [bk, meta] of Object.entries(TAX_BUCKET_META)) {
          const v = pt.byTax[bk] || 0;
          if (v > 1) {
            bar.appendChild(el("span", { class: "lg-item" }, [
              el("span", { class: "lg-swatch", style: { background: meta.color } }),
              el("span", { class: "lg-k", text: meta.short }),
              el("span", { class: "lg-v", text: fmtMoney(v, { compact: true }) }),
            ]));
          }
        }
      } else {
        if (pt.dayChange !== null && pt.dayChange !== undefined) {
          const dcCls = pt.dayChange > 0 ? "pos" : (pt.dayChange < 0 ? "neg" : "");
          bar.appendChild(el("span", { class: "lg-item" }, [
            el("span", { class: "lg-k", text: "Daily Change" }),
            el("span", { class: `lg-v ${dcCls}`, text: `${fmtMoney(pt.dayChange, { signed: true })} (${fmtPct(pt.dayChangePct)})` }),
          ]));
        }
        bar.appendChild(el("span", { class: "lg-item" }, [
          el("span", { class: "lg-k", text: "Drawdown" }),
          el("span", { class: `lg-v ${pt.winDrawdownPct < 0 ? "neg" : ""}`, text: fmtPct(pt.winDrawdownPct, { signed: true }) }),
        ]));
      }
    },
  };
