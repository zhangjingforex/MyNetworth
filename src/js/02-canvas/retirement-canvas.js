  // --- 2-Layer HTML5 Canvas Retirement & Net Worth Projection Charts ---
  const retirementChart = {
    dc: null,
    geom: null,
    proj: null,
    hoverIdx: -1,
    lastDrawKey: "",

    init() {
      this.dc = new DualCanvas("ret-stage", "ret-canvas-base", "ret-canvas-overlay", () => this.draw(true));
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.geom || !this.proj) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const g = this.geom;
        if (mx < g.padL - 8 || mx > g.padL + g.plotW + 8 || my < g.padT - 8 || my > g.padT + g.plotH + 8) {
          if (this.hoverIdx !== -1) {
            this.hoverIdx = -1;
            this.drawOverlay();
          }
          return;
        }
        const n = g.items.length;
        if (!n) return;
        let idx;
        if (g.kind === "cashflow") {
          const slotW = g.plotW / n;
          idx = Math.max(0, Math.min(n - 1, Math.floor((mx - g.padL) / Math.max(1e-6, slotW))));
        } else {
          const frac = Math.max(0, Math.min(1, (mx - g.padL) / Math.max(1, g.plotW)));
          idx = Math.min(n - 1, Math.round(frac * (n - 1)));
        }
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

    draw(force = false, projOverride = null) {
      if (!this.dc || APP.activeView !== "retirement") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;

      const proj = projOverride || APP.retProjection;
      if (!proj) return;
      this.proj = proj;

      const p = proj.plan;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.privacyMode ? 1 : 0}|${APP.retProjVersion || 0}|${p.chartMode}|${p.displayDollars}`;
      if (!force && drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;

      this.dc.clearBase();
      this.dc.clearOverlay();

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;
      const isReal = p.displayDollars !== "nominal";

      if (p.chartMode === "buckets") {
        this._drawTaxBuckets(ctx, W, H, proj, isReal);
      } else if (p.chartMode === "cashflow") {
        this._drawRetirementCashFlow(ctx, W, H, proj, isReal);
      } else {
        this._drawTrajectory(ctx, W, H, proj, isReal);
      }
      this.drawOverlay();
    },

    _drawXAxisAges(ctx, items, idxToX, padL, plotW, bottomY) {
      const n = items.length;
      if (!n) return;
      const maxLabels = Math.max(3, Math.floor(plotW / 76));
      const step = Math.max(1, Math.ceil((n - 1) / maxLabels));
      ctx.save();
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "top";
      let lastX = -999;
      const lastPos = idxToX(n - 1);
      for (let i = 0; i < n; i += step) {
        const x = idxToX(i);
        if (x - lastX < 58) continue;
        if (i < n - 1 && lastPos - x < 64) continue;
        ctx.textAlign = x < padL + 22 ? "left" : (x > padL + plotW - 22 ? "right" : "center");
        ctx.fillText(nwTr(`Age ${items[i].age}`), x, bottomY + 6);
        lastX = x;
      }
      if (n > 1 && lastPos - lastX >= 58) {
        ctx.textAlign = "right";
        ctx.fillText(nwTr(`Age ${items[n - 1].age}`), lastPos, bottomY + 6);
      }
      ctx.restore();
    },

    _drawMilestoneMarkers(ctx, plan, items, idxToX, padT, plotH, padL, plotW) {
      const markers = [
        { age: plan.retirementAge, label: `Retire @ ${plan.retirementAge}`, color: "#0284c7", bg: "#e0f2fe" },
      ];
      if (plan.socialSecurityAnnual > 0 && plan.socialSecurityAge >= plan.currentAge && plan.socialSecurityAge <= plan.lifeExpectancy) {
        markers.push({ age: plan.socialSecurityAge, label: `SS @ ${plan.socialSecurityAge}`, color: "#089981", bg: "#dcfce7" });
      }
      let lastPillRight = -999;
      ctx.save();
      for (const mk of markers) {
        const idx = items.findIndex((r) => r.age === mk.age);
        if (idx < 0) continue;
        const x = idxToX(idx);
        ctx.beginPath();
        ctx.setLineDash([4, 3]);
        ctx.moveTo(x, padT);
        ctx.lineTo(x, padT + plotH);
        ctx.strokeStyle = mk.color;
        ctx.lineWidth = 1.25;
        ctx.stroke();
        ctx.setLineDash([]);

        const mkTxt = nwTr(mk.label);
        ctx.font = `700 10px ${CANVAS_SANS_FONT}`;
        const tw = ctx.measureText(mkTxt).width;
        const pw = tw + 10;
        const ph = 16;
        let px = Math.max(padL + 2, Math.min(padL + plotW - pw - 2, x - pw / 2));
        if (px < lastPillRight + 6) px = Math.min(padL + plotW - pw - 2, lastPillRight + 6);
        if (px >= lastPillRight + 2) {
          drawRoundRect(ctx, px, padT + 3, pw, ph, 4);
          ctx.fillStyle = mk.bg;
          ctx.fill();
          ctx.fillStyle = mk.color;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(mkTxt, px + pw / 2, padT + 3 + ph / 2 + 0.5);
          lastPillRight = px + pw;
        }
      }
      ctx.restore();
    },

    _drawTrajectory(ctx, W, H, proj, isReal) {
      const rows = proj.rows || [];
      const bands = (proj.mc && proj.mc.bands) || [];
      if (rows.length < 2) return;

      const padL = 16, axisR = 82, padT = 22, padB = 26;
      const plotW = Math.max(50, W - padL - axisR);
      const plotH = Math.max(50, H - padT - padB);

      const getDet = (r) => isReal ? r.endReal : r.endNom;
      const getBand = (b, k) => isReal ? b[`${k}Real`] : b[`${k}Nom`];

      let yMax = 50000;
      for (let i = 0; i < rows.length; i++) {
        yMax = Math.max(yMax, getDet(rows[i]));
        if (bands[i]) yMax = Math.max(yMax, getBand(bands[i], "p90"));
      }
      const fiRef = isReal ? proj.summary.fiTargetReal : null;
      if (fiRef && fiRef < yMax * 1.4) yMax = Math.max(yMax, fiRef * 1.08);
      yMax *= 1.12;
      const yMin = 0;

      const idxToX = (i) => padL + (i / Math.max(1, rows.length - 1)) * plotW;
      const valToY = (v) => padT + plotH - ((Math.max(yMin, v) - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;

      // Grid & Right-Axis Ticks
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

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) {
        ctx.fillText(fmtMoney(tv, { compact: true }), padL + plotW + 8, valToY(tv));
      }
      ctx.restore();

      // Monte Carlo P10-P90 Outer Fan & P25-P75 Inner Fan
      const drawBand = (loKey, hiKey, fillStyle) => {
        if (bands.length !== rows.length) return;
        ctx.save();
        ctx.beginPath();
        for (let i = 0; i < bands.length; i++) {
          const x = idxToX(i), y = valToY(getBand(bands[i], hiKey));
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        for (let i = bands.length - 1; i >= 0; i--) {
          ctx.lineTo(idxToX(i), valToY(getBand(bands[i], loKey)));
        }
        ctx.closePath();
        ctx.fillStyle = fillStyle;
        ctx.fill();
        ctx.restore();
      };

      drawBand("p10", "p90", "rgba(2, 132, 199, 0.11)");
      drawBand("p25", "p75", "rgba(2, 132, 199, 0.16)");

      // Horizontal FI Target Reference Line (in Today's $)
      if (fiRef && fiRef > 0 && fiRef <= yMax) {
        const fy = valToY(fiRef);
        ctx.save();
        ctx.beginPath();
        ctx.setLineDash([5, 4]);
        ctx.moveTo(padL, fy);
        ctx.lineTo(padL + plotW, fy);
        ctx.strokeStyle = "#089981";
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.setLineDash([]);

        const fiLbl = nwTr(`FI Target ${fmtMoney(fiRef, { compact: true })}`);
        ctx.font = `700 10px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const lw = ctx.measureText(fiLbl).width + 10;
        drawRoundRect(ctx, padL + 4, Math.max(padT + 20, fy - 16), lw, 15, 3);
        ctx.fillStyle = "rgba(236, 253, 245, 0.95)";
        ctx.fill();
        ctx.fillStyle = "#047857";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(fiLbl, padL + 9, Math.max(padT + 20, fy - 16) + 7.5);
        ctx.restore();
      }

      // Milestone vertical lines (Retire Age & SS Age)
      this._drawMilestoneMarkers(ctx, proj.plan, rows, idxToX, padT, plotH, padL, plotW);

      // Monte Carlo P50 Median dashed curve
      if (bands.length === rows.length) {
        ctx.save();
        ctx.beginPath();
        for (let i = 0; i < bands.length; i++) {
          const x = idxToX(i), y = valToY(getBand(bands[i], "p50"));
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.setLineDash([4, 3]);
        ctx.strokeStyle = "#0e7490";
        ctx.lineWidth = 1.6;
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();
      }

      // Deterministic Projection bold sky-blue curve
      ctx.save();
      ctx.beginPath();
      for (let i = 0; i < rows.length; i++) {
        const x = idxToX(i), y = valToY(getDet(rows[i]));
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = "#0284c7";
      ctx.lineWidth = 2.4;
      ctx.lineJoin = "round";
      ctx.stroke();

      // Retirement Age highlight dot
      const rIdx = rows.findIndex((r) => r.age === proj.plan.retirementAge);
      if (rIdx >= 0) {
        const rx = idxToX(rIdx), ry = valToY(getDet(rows[rIdx]));
        ctx.beginPath();
        ctx.arc(rx, ry, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.lineWidth = 2.4;
        ctx.strokeStyle = "#0284c7";
        ctx.stroke();
      }
      ctx.restore();

      // Axis frame
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.beginPath();
      ctx.moveTo(padL, padT + plotH); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.moveTo(padL + plotW, padT); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.stroke();
      ctx.restore();

      this._drawXAxisAges(ctx, rows, idxToX, padL, plotW, padT + plotH);
      this.geom = { kind: "trajectory", isReal, padL, axisR, padT, plotW, plotH, items: rows, bands, idxToX, valToY };
    },

    _drawTaxBuckets(ctx, W, H, proj, isReal) {
      const rows = proj.rows || [];
      if (rows.length < 2) return;

      const padL = 16, axisR = 82, padT = 22, padB = 26;
      const plotW = Math.max(50, W - padL - axisR);
      const plotH = Math.max(50, H - padT - padB);

      const getB = (r, k) => isReal ? r[`${k}Real`] : r[`${k}Nom`];
      let yMax = 50000;
      for (const r of rows) {
        const tot = getB(r, "taxable") + getB(r, "taxDeferred") + getB(r, "taxFree") + getB(r, "cash");
        if (tot > yMax) yMax = tot;
      }
      yMax *= 1.12;

      const idxToX = (i) => padL + (i / Math.max(1, rows.length - 1)) * plotW;
      const valToY = (v) => padT + plotH - (Math.max(0, v) / Math.max(1e-6, yMax)) * plotH;

      const ticks = niceTicks(0, yMax, 5);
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

      const layers = [
        { key: "cash", label: "Cash", color: "#64748b", fill: "rgba(100, 116, 139, 0.35)" },
        { key: "taxable", label: "Taxable", color: "#0284c7", fill: "rgba(2, 132, 199, 0.35)" },
        { key: "taxDeferred", label: "Tax-Deferred", color: "#d97706", fill: "rgba(217, 119, 6, 0.32)" },
        { key: "taxFree", label: "Tax-Free (Roth/HSA)", color: "#089981", fill: "rgba(8, 153, 129, 0.35)" },
      ];

      const cumBase = new Float64Array(rows.length);
      for (const ly of layers) {
        const topVals = new Float64Array(rows.length);
        for (let i = 0; i < rows.length; i++) topVals[i] = cumBase[i] + getB(rows[i], ly.key);

        ctx.save();
        ctx.beginPath();
        for (let i = 0; i < rows.length; i++) {
          const x = idxToX(i), y = valToY(topVals[i]);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        for (let i = rows.length - 1; i >= 0; i--) {
          ctx.lineTo(idxToX(i), valToY(cumBase[i]));
        }
        ctx.closePath();
        ctx.fillStyle = ly.fill;
        ctx.fill();

        ctx.beginPath();
        for (let i = 0; i < rows.length; i++) {
          const x = idxToX(i), y = valToY(topVals[i]);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = ly.color;
        ctx.lineWidth = 1.6;
        ctx.stroke();
        ctx.restore();

        for (let i = 0; i < rows.length; i++) cumBase[i] = topVals[i];
      }

      this._drawMilestoneMarkers(ctx, proj.plan, rows, idxToX, padT, plotH, padL, plotW);

      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.beginPath();
      ctx.moveTo(padL, padT + plotH); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.moveTo(padL + plotW, padT); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.stroke();
      ctx.restore();

      this._drawXAxisAges(ctx, rows, idxToX, padL, plotW, padT + plotH);
      this.geom = { kind: "buckets", isReal, padL, axisR, padT, plotW, plotH, items: rows, idxToX, valToY };
    },

    _drawRetirementCashFlow(ctx, W, H, proj, isReal) {
      const retRows = (proj.rows || []).filter((r) => r.age >= proj.plan.retirementAge && r.yearIndex > 0);
      if (!retRows.length) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Set Plan To Age greater than Retirement Age to view Retirement Cash Flow"), W / 2, H / 2);
        return;
      }

      const padL = 16, axisR = 82, padT = 22, padB = 26;
      const plotW = Math.max(50, W - padL - axisR);
      const plotH = Math.max(50, H - padT - padB);

      const scale = (r, nom) => isReal ? (nom / Math.max(1e-6, r.inflFactor)) : nom;
      let yMax = 20000;
      for (const r of retRows) {
        const grossIn = scale(r, r.ssIncomeNom + r.otherIncomeNom + r.withdrawNom);
        const sp = scale(r, r.spendNom);
        yMax = Math.max(yMax, grossIn, sp);
      }
      yMax *= 1.15;

      const slotW = plotW / retRows.length;
      const barW = Math.max(3, Math.min(26, slotW * 0.72));
      const idxToX = (i) => padL + slotW * (i + 0.5);
      const valToY = (v) => padT + plotH - (Math.max(0, v) / Math.max(1e-6, yMax)) * plotH;
      const zeroY = valToY(0);

      const ticks = niceTicks(0, yMax, 5);
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.grid;
      ctx.beginPath();
      for (const tv of ticks) {
        const y = Math.round(valToY(tv)) + 0.5;
        ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y);
      }
      ctx.stroke();

      // Stacked bars: SS/Other (emerald) -> Taxable/Cash Draw (sky) -> Tax-Deferred/RMD (amber) -> Tax-Free Roth/HSA (teal)
      for (let i = 0; i < retRows.length; i++) {
        const r = retRows[i];
        const x = idxToX(i) - barW / 2;
        const parts = [
          { v: scale(r, r.ssIncomeNom + r.otherIncomeNom), color: "#089981" },
          { v: scale(r, r.wCashNom + r.wTaxableNom), color: "#0284c7" },
          { v: scale(r, r.wDeferredNom), color: "#d97706" },
          { v: scale(r, r.wTaxFreeNom), color: "#0e7490" },
        ];
        let cur = 0;
        for (const pt of parts) {
          if (pt.v <= 0) continue;
          const y0 = valToY(cur);
          const y1 = valToY(cur + pt.v);
          ctx.fillStyle = pt.color;
          ctx.fillRect(x, y1, barW, Math.max(1, y0 - y1));
          cur += pt.v;
        }
      }

      // Target Spending Line Overlay
      ctx.beginPath();
      for (let i = 0; i < retRows.length; i++) {
        const x = idxToX(i), y = valToY(scale(retRows[i], retRows[i].spendNom));
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = "#0f172a";
      ctx.lineWidth = 2.0;
      ctx.stroke();

      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const tv of ticks) ctx.fillText(fmtMoney(tv, { compact: true }), padL + plotW + 8, valToY(tv));

      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.beginPath();
      ctx.moveTo(padL, zeroY); ctx.lineTo(padL + plotW, zeroY);
      ctx.moveTo(padL + plotW, padT); ctx.lineTo(padL + plotW, padT + plotH);
      ctx.stroke();
      ctx.restore();

      this._drawXAxisAges(ctx, retRows, idxToX, padL, plotW, padT + plotH);
      this.geom = { kind: "cashflow", isReal, padL, axisR, padT, plotW, plotH, items: retRows, idxToX, valToY };
    },

    drawOverlay() {
      if (!this.dc || !this.geom || !this.proj) return;
      this.dc.clearOverlay();
      if (this.hoverIdx < 0 || this.hoverIdx >= this.geom.items.length) return;

      const g = this.geom;
      const ctx = this.dc.octx;
      const r = g.items[this.hoverIdx];
      const x = g.idxToX(this.hoverIdx);
      const isReal = g.isReal;
      const sc = (nom) => isReal ? (nom / Math.max(1e-6, r.inflFactor)) : nom;

      let focusVal = 0;
      let rows = [];
      if (g.kind === "trajectory") {
        focusVal = isReal ? r.endReal : r.endNom;
        const b = g.bands && g.bands[this.hoverIdx];
        const p50 = b ? (isReal ? b.p50Real : b.p50Nom) : focusVal;
        const p10 = b ? (isReal ? b.p10Real : b.p10Nom) : focusVal;
        const p90 = b ? (isReal ? b.p90Real : b.p90Nom) : focusVal;
        rows = [
          { k: "Deterministic Net Worth", v: fmtMoney(focusVal, { compact: true }), color: "#0284c7" },
          { k: "Monte Carlo Median (P50)", v: fmtMoney(p50, { compact: true }), color: "#0e7490" },
          { k: "10th – 90th Pct Range", v: `${fmtMoney(p10, { compact: true })} – ${fmtMoney(p90, { compact: true })}` },
          r.phase === "Retired"
            ? { k: "Annual Spend / Draw", v: `${fmtMoney(sc(r.spendNom), { compact: true })} / ${fmtMoney(sc(r.withdrawNom), { compact: true })}` }
            : { k: "Annual Savings", v: fmtMoney(sc(r.contribNom), { compact: true }), vColor: CANVAS_COLORS.up },
        ];
      } else if (g.kind === "buckets") {
        const tx = isReal ? r.taxableReal : r.taxableNom;
        const df = isReal ? r.taxDeferredReal : r.taxDeferredNom;
        const tf = isReal ? r.taxFreeReal : r.taxFreeNom;
        const ca = isReal ? r.cashReal : r.cashNom;
        focusVal = tx + df + tf + ca;
        rows = [
          { k: "Total Net Worth", v: fmtMoney(focusVal, { compact: true }) },
          { k: "Taxable", v: fmtMoney(tx, { compact: true }), color: "#0284c7" },
          { k: "Tax-Deferred (401k/IRA)", v: fmtMoney(df, { compact: true }), color: "#d97706" },
          { k: "Tax-Free (Roth/HSA)", v: fmtMoney(tf, { compact: true }), color: "#089981" },
          { k: "Cash & Banking", v: fmtMoney(ca, { compact: true }), color: "#64748b" },
        ];
      } else {
        focusVal = sc(r.spendNom);
        const totSrc = sc(r.ssIncomeNom + r.otherIncomeNom + r.withdrawNom);
        rows = [
          { k: "Target Spending", v: fmtMoney(focusVal, { compact: true }) },
          { k: "Social Security + Other", v: fmtMoney(sc(r.ssIncomeNom + r.otherIncomeNom), { compact: true }), color: "#089981" },
          { k: "Taxable / Cash Draw", v: fmtMoney(sc(r.wTaxableNom + r.wCashNom), { compact: true }), color: "#0284c7" },
          { k: "Tax-Deferred / RMD", v: fmtMoney(sc(r.wDeferredNom), { compact: true }), color: "#d97706" },
          { k: "Tax-Free (Roth/HSA)", v: fmtMoney(sc(r.wTaxFreeNom), { compact: true }), color: "#0e7490" },
          { k: "Est. Annual Taxes", v: fmtMoney(sc(r.taxNom), { compact: true }), vColor: CANVAS_COLORS.down },
          { k: "Total Cash Inflow", v: fmtMoney(totSrc, { compact: true }) },
        ];
      }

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
      ctx.fillStyle = "#0284c7";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.restore();

      drawRightAxisPill(ctx, g.padL + g.plotW, y, g.axisR, fmtMoney(focusVal, { compact: true }), "#0f172a");
      drawBottomAxisPill(ctx, x, g.padT + g.plotH, this.dc.w, `Age ${r.age} (${r.year})`);
      drawCanvasTooltip(
        ctx,
        x,
        y,
        this.dc.w,
        this.dc.h,
        `Age ${r.age} (${r.year}) • ${r.phase}${isReal ? " • Today's $" : " • Future $"}`,
        rows
      );
    },
  };
