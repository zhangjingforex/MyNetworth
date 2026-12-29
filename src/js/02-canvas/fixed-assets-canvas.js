  // --- 2-Layer HTML5 Canvas Fixed Assets Valuation History Chart ---
  const fixedAssetsChart = {
    dc: null,
    geom: null,
    hoverIdx: -1,
    lastDrawKey: "",

    init() {
      this.dc = new DualCanvas("assets-stage", "assets-canvas-base", "assets-canvas-overlay", () => this.draw(true));
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.geom || !this.geom.dates.length) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const g = this.geom;
        if (mx < g.padL - 8 || mx > g.padL + g.plotW + 8 || my < g.padT - 8 || my > g.padT + g.plotH + 8) {
          if (this.hoverIdx !== -1) { this.hoverIdx = -1; this.drawOverlay(); }
          return;
        }
        const n = g.dates.length;
        const frac = Math.max(0, Math.min(1, (mx - g.padL) / Math.max(1, g.plotW)));
        const idx = Math.min(n - 1, Math.round(frac * (n - 1)));
        if (idx !== this.hoverIdx) {
          this.hoverIdx = idx;
          this.drawOverlay();
        }
      });

      ov.addEventListener("mouseleave", () => {
        if (this.hoverIdx !== -1) {
          this.hoverIdx = -1;
          this.drawOverlay();
        }
      });
    },

    draw(force = false) {
      if (!this.dc || APP.activeView !== "assets") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const assets = (APP.vault && Array.isArray(APP.vault.fixedAssets)) ? APP.vault.fixedAssets : [];
      const mode = APP.fixedAssetsChartMode || "total";
      const sig = assets.map((a) => `${a.id}:${a.estimatedValue}:${a.loanBalance}:${(a.history || []).length}`).join(";");
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.privacyMode ? 1 : 0}|${mode}|${sig}`;
      if (!force && drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;

      this.dc.clearBase();
      this.dc.clearOverlay();
      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;

      if (!assets.length) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(nwTr("Add a House (address) or Car (year/make/model) on the left to estimate & track value over time"), W / 2, H / 2);
        return;
      }

      // Build aligned sorted monthly date grid across all fixed assets
      const dateSet = new Set();
      const assetHistMaps = assets.map((a, idx) => {
        const m = new Map();
        const hist = Array.isArray(a.history) && a.history.length ? a.history : [{ date: a.asOf || todayIso(), value: a.estimatedValue || 0 }];
        for (const pt of hist) {
          if (!pt || !pt.date) continue;
          const d = String(pt.date).slice(0, 10);
          dateSet.add(d);
          m.set(d, Number(pt.value || 0));
        }
        const col = a.kind === "house" ? "#ea580c" : (a.kind === "car" ? "#0284c7" : SERIES_PALETTE[(idx + 2) % SERIES_PALETTE.length]);
        return { asset: a, map: m, color: col, loan: Number(a.loanBalance || 0) };
      });
      const dates = Array.from(dateSet).sort();
      if (dates.length === 1) {
        // Add a synthetic 1-month prior point so single-snapshot manual assets draw a crisp horizontal line
        const d0 = _isoMonthsAgo(1);
        if (d0 < dates[0]) dates.unshift(d0);
      }

      // Forward-fill each asset's valuation across unified date axis
      const seriesList = assetHistMaps.map((entry) => {
        let lastGross = null;
        let firstVal = Number(entry.asset.estimatedValue || 0);
        for (const d of dates) {
          if (entry.map.has(d)) { firstVal = entry.map.get(d); break; }
        }
        const grossPts = [];
        const eqPts = [];
        for (const d of dates) {
          if (entry.map.has(d)) lastGross = entry.map.get(d);
          const g = lastGross !== null ? lastGross : firstVal;
          grossPts.push(g);
          eqPts.push(Math.max(0, g - entry.loan));
        }
        return { asset: entry.asset, color: entry.color, grossPts, eqPts };
      });

      const totalGross = dates.map((_, i) => seriesList.reduce((s, sr) => s + sr.grossPts[i], 0));
      const totalEquity = dates.map((_, i) => seriesList.reduce((s, sr) => s + sr.eqPts[i], 0));

      const padL = 16, axisR = 82, padT = 18, padB = 26;
      const plotW = Math.max(50, W - padL - axisR);
      const plotH = Math.max(50, H - padT - padB);

      let yMin = Infinity, yMax = -Infinity;
      if (mode === "by_asset") {
        yMin = 0;
        for (const sr of seriesList) {
          for (const v of sr.grossPts) if (v > yMax) yMax = v;
        }
      } else {
        for (let i = 0; i < dates.length; i++) {
          yMin = Math.min(yMin, totalEquity[i], totalGross[i]);
          yMax = Math.max(yMax, totalEquity[i], totalGross[i]);
        }
      }
      if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 100000; }
      const span = Math.max(1000, yMax - yMin);
      yMin = Math.max(0, yMin - span * 0.14);
      yMax = yMax + span * 0.14;

      const idxToX = (i) => padL + (i / Math.max(1, dates.length - 1)) * plotW;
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

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true }), padL + plotW + 8, valToY(tv));
      ctx.restore();

      if (mode === "by_asset") {
        for (const sr of seriesList) {
          ctx.save();
          ctx.beginPath();
          for (let i = 0; i < dates.length; i++) {
            const x = idxToX(i), y = valToY(sr.grossPts[i]);
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          }
          ctx.strokeStyle = sr.color;
          ctx.lineWidth = 2.2;
          ctx.lineJoin = "round";
          ctx.stroke();
          ctx.restore();
        }
      } else {
        // Total Gross Value (dashed orange if loans exist) + Total Net Equity filled area
        const hasLoans = totalGross[totalGross.length - 1] > totalEquity[totalEquity.length - 1] + 1;
        if (hasLoans) {
          ctx.save();
          ctx.beginPath();
          for (let i = 0; i < dates.length; i++) {
            const x = idxToX(i), y = valToY(totalGross[i]);
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          }
          ctx.setLineDash([4, 3]);
          ctx.strokeStyle = "#94a3b8";
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.restore();
        }

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(idxToX(0), padT + plotH);
        for (let i = 0; i < dates.length; i++) ctx.lineTo(idxToX(i), valToY(totalEquity[i]));
        ctx.lineTo(idxToX(dates.length - 1), padT + plotH);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
        grad.addColorStop(0, "rgba(234, 88, 12, 0.22)");
        grad.addColorStop(1, "rgba(234, 88, 12, 0.02)");
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.beginPath();
        for (let i = 0; i < dates.length; i++) {
          const x = idxToX(i), y = valToY(totalEquity[i]);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = "#ea580c";
        ctx.lineWidth = 2.4;
        ctx.lineJoin = "round";
        ctx.stroke();
        ctx.restore();
      }

      // Axis frame & date ticks
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.beginPath();
      ctx.moveTo(padL, padT + plotH); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.moveTo(padL + plotW, padT); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.stroke();

      const maxLbl = Math.max(3, Math.floor(plotW / 80));
      const step = Math.max(1, Math.ceil((dates.length - 1) / maxLbl));
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "top";
      let lastX = -999;
      const lastPos = idxToX(dates.length - 1);
      for (let i = 0; i < dates.length; i += step) {
        const x = idxToX(i);
        if (x - lastX < 62) continue;
        if (i < dates.length - 1 && lastPos - x < 68) continue;
        ctx.textAlign = x < padL + 26 ? "left" : (x > padL + plotW - 26 ? "right" : "center");
        ctx.fillText(fmtMonthLabel(dates[i].slice(0, 7)), x, padT + plotH + 6);
        lastX = x;
      }
      if (dates.length > 1 && lastPos - lastX >= 62) {
        ctx.textAlign = "right";
        ctx.fillText(fmtMonthLabel(dates[dates.length - 1].slice(0, 7)), lastPos, padT + plotH + 6);
      }
      ctx.restore();

      this.geom = { mode, padL, axisR, padT, plotW, plotH, dates, seriesList, totalGross, totalEquity, idxToX, valToY };
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc || !this.geom) return;
      this.dc.clearOverlay();
      if (this.hoverIdx < 0 || this.hoverIdx >= this.geom.dates.length) return;

      const g = this.geom;
      const ctx = this.dc.octx;
      const i = this.hoverIdx;
      const dStr = g.dates[i];
      const x = g.idxToX(i);
      const focusVal = g.mode === "by_asset" ? g.seriesList[0].grossPts[i] : g.totalEquity[i];
      const y = g.valToY(focusVal);

      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, g.padT); ctx.lineTo(x, g.padT + g.plotH);
      ctx.moveTo(g.padL, y); ctx.lineTo(g.padL + g.plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(x, y, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = "#ea580c";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.restore();

      drawRightAxisPill(ctx, g.padL + g.plotW, y, g.axisR, fmtMoney(focusVal, { compact: true }), "#0f172a");
      drawBottomAxisPill(ctx, x, g.padT + g.plotH, this.dc.w, fmtShortDate(dStr));

      const rows = g.mode === "by_asset"
        ? g.seriesList.slice(0, 6).map((sr) => {
            const nm = fmtAccountName(sr.asset);
            return {
              k: nm.length > 22 ? nm.slice(0, 21) + "…" : nm,
              v: fmtMoney(sr.grossPts[i], { compact: true }),
              color: sr.color,
            };
          })
        : [
            { k: "Net Fixed Equity", v: fmtMoney(g.totalEquity[i], { compact: true }), color: "#ea580c" },
            { k: "Gross Market Value", v: fmtMoney(g.totalGross[i], { compact: true }) },
          ];
      drawCanvasTooltip(ctx, x, y, this.dc.w, this.dc.h, fmtShortDate(dStr), rows);
    },
  };
