  // --- 2-Layer Interactive HTML5 Canvas Spending & Income Charts (Monthly / Category / Institution + Category Donut) ---
  const spendingChart = {
    dc: null,
    geom: null,
    lastDrawKey: "",
    hoverIdx: -1,

    init() {
      this.dc = new DualCanvas("spend-stage", "spend-canvas-base", "spend-canvas-overlay", () => this.draw());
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
      if (!this.dc || APP.activeView !== "spending") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.spendMode}|${APP.spendInstFilter || ""}|${APP.spendAcctSelectionVersion || 0}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;
      const si = getFilteredSpendingData();
      const items = (si && si.monthly) || [];

      if (!items.length) {
        this.geom = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync Citi / Bank of America accounts or import BofA, Citi, or Empower CSVs to view Spending & Income"), W / 2, H / 2);
        return;
      }

      if (APP.spendMode === "category") {
        this._drawCategoryStacked(ctx, W, H, items, si.byCategory || []);
      } else if (APP.spendMode === "institution") {
        this._drawInstitutionStacked(ctx, W, H, items, si.byInstitution || []);
      } else {
        this._drawIncomeVsSpending(ctx, W, H, items);
      }
      this.drawOverlay();
    },

    _drawIncomeVsSpending(ctx, W, H, items) {
      const padL = 16, axisR = 82, padT = 16, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      let yMax = 100;
      for (const m of items) {
        yMax = Math.max(yMax, m.income || 0, m.spending || 0);
      }
      yMax *= 1.14;
      const yMin = 0;

      const slotW = plotW / Math.max(1, items.length);
      const pairGap = slotW > 12 ? 2 : 0.5;
      const barW = Math.max(1.5, Math.min(20, (slotW * 0.72 - pairGap) / 2));
      const idxToX = (i) => padL + slotW * (i + 0.5);
      const valToY = (v) => padT + plotH - ((Math.max(0, v) - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;
      const baseY = valToY(0);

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

      for (let i = 0; i < items.length; i++) {
        const m = items[i];
        const cx = idxToX(i);
        if (m.income > 0) {
          const y = valToY(m.income);
          ctx.fillStyle = CANVAS_COLORS.up;
          ctx.fillRect(cx - barW - pairGap / 2, y, barW, Math.max(1.5, baseY - y));
        }
        if (m.spending > 0) {
          const y = valToY(m.spending);
          ctx.fillStyle = CANVAS_COLORS.down;
          ctx.fillRect(cx + pairGap / 2, y, barW, Math.max(1.5, baseY - y));
        }
      }

      // Overlay crisp sky-blue net savings trend line (clamped to >=0 on main axis, tooltip shows exact signed net!)
      if (items.length >= 2) {
        ctx.beginPath();
        for (let i = 0; i < items.length; i++) {
          const x = idxToX(i);
          const y = valToY(Math.max(0, items[i].netSavings));
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = CANVAS_COLORS.accent;
        ctx.lineWidth = 2;
        ctx.lineJoin = "round";
        ctx.stroke();
      }

      this._drawAxes(ctx, padL, plotW, padT, plotH, ticks, valToY, items, idxToX);
      ctx.restore();
      this.geom = { kind: "monthly", padL, axisR, padT, plotW, plotH, items, idxToX, valToY };
    },

    _drawCategoryStacked(ctx, W, H, items, byCategory) {
      const padL = 16, axisR = 82, padT = 16, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      const topCats = byCategory.slice(0, 6).map((c) => c.key);
      let yMax = 100;
      for (const m of items) yMax = Math.max(yMax, m.spending || 0);
      yMax *= 1.14;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(2, Math.min(28, slotW * 0.68));
      const idxToX = (i) => padL + slotW * (i + 0.5);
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

      for (let i = 0; i < items.length; i++) {
        const m = items[i];
        const x = idxToX(i) - barW / 2;
        let cum = 0;
        let topSum = 0;
        for (const cat of topCats) {
          const val = (m.byCategory && m.byCategory[cat]) || 0;
          if (val <= 0) continue;
          topSum += val;
          const y0 = valToY(cum + val);
          const y1 = valToY(cum);
          ctx.fillStyle = spendingCategoryColor(cat);
          ctx.fillRect(x, y0, barW, Math.max(1, y1 - y0));
          cum += val;
        }
        const rem = Math.max(0, (m.spending || 0) - topSum);
        if (rem > 0.5) {
          const y0 = valToY(cum + rem);
          const y1 = valToY(cum);
          ctx.fillStyle = "#94a3b8";
          ctx.fillRect(x, y0, barW, Math.max(1, y1 - y0));
        }
      }

      this._drawAxes(ctx, padL, plotW, padT, plotH, ticks, valToY, items, idxToX);
      ctx.restore();
      this.geom = { kind: "category", padL, axisR, padT, plotW, plotH, items, topCats, idxToX, valToY };
    },

    _drawInstitutionStacked(ctx, W, H, items, byInstitution) {
      const padL = 16, axisR = 82, padT = 16, padB = 26;
      const plotW = Math.max(40, W - padL - axisR);
      const plotH = Math.max(40, H - padT - padB);
      const insts = byInstitution.map((r) => r.institution);
      let yMax = 100;
      for (const m of items) yMax = Math.max(yMax, m.spending || 0);
      yMax *= 1.14;

      const slotW = plotW / Math.max(1, items.length);
      const barW = Math.max(2, Math.min(28, slotW * 0.68));
      const idxToX = (i) => padL + slotW * (i + 0.5);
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

      for (let i = 0; i < items.length; i++) {
        const m = items[i];
        const x = idxToX(i) - barW / 2;
        let cum = 0;
        for (const inst of insts) {
          const val = (m.byInstitution && m.byInstitution[inst]) || 0;
          if (val <= 0) continue;
          const y0 = valToY(cum + val);
          const y1 = valToY(cum);
          ctx.fillStyle = institutionColor(inst);
          ctx.fillRect(x, y0, barW, Math.max(1, y1 - y0));
          cum += val;
        }
      }

      this._drawAxes(ctx, padL, plotW, padT, plotH, ticks, valToY, items, idxToX);
      ctx.restore();
      this.geom = { kind: "institution", padL, axisR, padT, plotW, plotH, items, insts, idxToX, valToY };
    },

    _drawAxes(ctx, padL, plotW, padT, plotH, ticks, valToY, items, idxToX) {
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
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const g = this.geom;
      if (!g || this.hoverIdx < 0 || !g.items[this.hoverIdx]) return;
      const m = g.items[this.hoverIdx];
      const ctx = this.dc.octx;
      const x = g.idxToX(this.hoverIdx);

      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, g.padT);
      ctx.lineTo(Math.round(x) + 0.5, g.padT + g.plotH);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();

      drawBottomAxisPill(ctx, x, g.padT + g.plotH, this.dc.w, fmtMonthLabel(m.month));

      let rows;
      if (g.kind === "category") {
        rows = [{ k: "Total Spending", v: fmtMoney(m.spending), color: CANVAS_COLORS.down }];
        for (const cat of g.topCats || []) {
          const val = (m.byCategory && m.byCategory[cat]) || 0;
          if (val > 0.5) rows.push({ k: cat, v: fmtMoney(val), color: spendingCategoryColor(cat) });
        }
      } else if (g.kind === "institution") {
        rows = [{ k: "Total Spending", v: fmtMoney(m.spending), color: CANVAS_COLORS.down }];
        for (const inst of g.insts || []) {
          const val = (m.byInstitution && m.byInstitution[inst]) || 0;
          if (val > 0.5) rows.push({ k: inst, v: fmtMoney(val), color: institutionColor(inst) });
        }
      } else {
        rows = [
          { k: "Income", v: fmtMoney(m.income), color: CANVAS_COLORS.up, vColor: CANVAS_COLORS.up },
          { k: "Spending", v: fmtMoney(m.spending), color: CANVAS_COLORS.down, vColor: CANVAS_COLORS.down },
          { k: "Net Savings", v: fmtMoney(m.netSavings, { signed: true }), color: CANVAS_COLORS.accent, vColor: m.netSavings >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        ];
        if (m.savingsRate !== null && m.savingsRate !== undefined) {
          rows.push({ k: "Savings Rate", v: `${m.savingsRate.toFixed(1)}%` });
        }
      }
      drawCanvasTooltip(ctx, x, g.padT + 26, this.dc.w, this.dc.h, fmtMonthLabel(m.month), rows);
    },
  };

  const spendDonutChart = {
    dc: null,
    slices: [],
    cx: 0,
    cy: 0,
    outerR: 0,
    innerR: 0,
    hoveredIdx: -1,
    lastDrawKey: "",

    init() {
      this.dc = new DualCanvas("spend-donut-stage", "spend-donut-base", "spend-donut-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left - this.cx;
        const my = e.clientY - rect.top - this.cy;
        const dist = Math.hypot(mx, my);
        let hit = -1;
        if (dist >= this.innerR * 0.9 && dist <= this.outerR + 8) {
          let ang = Math.atan2(my, mx);
          if (ang < -Math.PI / 2) ang += Math.PI * 2;
          for (let i = 0; i < this.slices.length; i++) {
            const s = this.slices[i];
            if (ang >= s.a0 && ang <= s.a1) { hit = i; break; }
          }
        }
        if (hit !== this.hoveredIdx) {
          this.hoveredIdx = hit;
          ov.style.cursor = hit >= 0 ? "pointer" : "default";
          this.drawOverlay();
          document.querySelectorAll("#spend-cat-legend .alloc-row").forEach((r) => {
            r.classList.toggle("hovered", hit >= 0 && r.dataset.key === this.slices[hit].key);
          });
        }
      });

      ov.addEventListener("click", () => {
        if (this.hoveredIdx >= 0 && this.slices[this.hoveredIdx]) {
          const cat = this.slices[this.hoveredIdx].key;
          APP.spendCategory = APP.spendCategory === cat ? "" : cat;
          APP.spendLimit = 150;
          const sel = document.getElementById("spend-cat-sel");
          if (sel) sel.value = APP.spendCategory;
          renderSpendingLedger();
        }
      });

      ov.addEventListener("mouseleave", () => {
        this.hoveredIdx = -1;
        this.drawOverlay();
        document.querySelectorAll("#spend-cat-legend .alloc-row").forEach((r) => r.classList.remove("hovered"));
      });
    },

    setExternalHover(key) {
      this.hoveredIdx = this.slices.findIndex((s) => s.key === key);
      this.drawOverlay();
    },

    draw() {
      if (!this.dc || APP.activeView !== "spending") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.spendInstFilter || ""}|${APP.spendAcctSelectionVersion || 0}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const si = getFilteredSpendingData();
      const items = (si && si.byCategory) || [];
      const ctx = this.dc.bctx;
      this.cx = this.dc.w / 2;
      this.cy = this.dc.h / 2;
      this.outerR = Math.max(28, Math.min(this.dc.w, this.dc.h) * 0.41);
      this.innerR = this.outerR * 0.62;
      this.slices = [];

      if (!items.length) {
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 12px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(nwTr("No spending"), this.cx, this.cy);
        return;
      }

      const tot = items.reduce((s, it) => s + it.value, 0) || 1;
      let curA = -Math.PI / 2;
      for (const it of items) {
        const span = (it.value / tot) * Math.PI * 2;
        const a0 = curA;
        const a1 = curA + span;
        this.slices.push(Object.assign({}, it, { a0, a1 }));

        ctx.beginPath();
        ctx.arc(this.cx, this.cy, this.outerR, a0, a1);
        ctx.arc(this.cx, this.cy, this.innerR, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = it.color;
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
        curA = a1;
      }
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc || !this.slices.length) return;
      this.dc.clearOverlay();
      const ctx = this.dc.octx;
      const tot = this.slices.reduce((s, x) => s + x.value, 0);

      let centerTop = "Spending";
      let centerMain = fmtMoney(tot, { compact: true });
      let centerSub = `${this.slices.length} categories`;

      if (this.hoveredIdx >= 0 && this.hoveredIdx < this.slices.length) {
        const s = this.slices[this.hoveredIdx];
        ctx.save();
        ctx.beginPath();
        ctx.arc(this.cx, this.cy, this.outerR + 5, s.a0, s.a1);
        ctx.arc(this.cx, this.cy, this.innerR - 1, s.a1, s.a0, true);
        ctx.closePath();
        ctx.fillStyle = s.color;
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
        ctx.restore();

        centerTop = s.label.length > 14 ? s.label.slice(0, 13) + "…" : s.label;
        centerMain = `${s.pct.toFixed(1)}%`;
        centerSub = fmtMoney(s.value, { compact: true });
      }

      ctx.save();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "#64748b";
      ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
      ctx.fillText(nwTr(centerTop), this.cx, this.cy - 15);
      ctx.fillStyle = "#0f172a";
      ctx.font = "700 15px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(centerMain, this.cx, this.cy + 1);
      ctx.fillStyle = "#475569";
      ctx.font = `600 10.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      ctx.fillText(nwTr(centerSub), this.cx, this.cy + 17);
      ctx.restore();
    },
  };
