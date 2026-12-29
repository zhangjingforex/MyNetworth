  // --- 2-Layer Allocation Donut (Overview) & Squarified Holdings Treemap (Holdings) ---
  const donutChart = {
    dc: null,
    slices: [],
    cx: 0,
    cy: 0,
    outerR: 0,
    innerR: 0,
    hoveredIdx: -1,

    init() {
      this.dc = new DualCanvas("donut-stage", "donut-canvas-base", "donut-canvas-overlay", () => this.draw());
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
          APP.hoveredAllocKey = hit >= 0 ? this.slices[hit].key : null;
          this.drawOverlay();
          this._syncLegendHover();
        }
      });

      ov.addEventListener("mouseleave", () => {
        this.hoveredIdx = -1;
        APP.hoveredAllocKey = null;
        this.drawOverlay();
        this._syncLegendHover();
      });
    },

    _syncLegendHover() {
      document.querySelectorAll(".alloc-row").forEach((row) => {
        row.classList.toggle("hovered", row.dataset.key === APP.hoveredAllocKey);
      });
    },

    setExternalHover(key) {
      this.hoveredIdx = this.slices.findIndex((s) => s.key === key);
      this.drawOverlay();
    },

    draw() {
      if (!this.dc || APP.activeView !== "overview") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.allocDim}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const items = (APP.derived && APP.derived.allocation && APP.derived.allocation[APP.allocDim]) || [];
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
        ctx.fillText(nwTr("No holdings"), this.cx, this.cy);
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

      let centerTop = "Total";
      let centerMain = fmtMoney(tot, { compact: true });
      let centerSub = `${this.slices.length} slices`;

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

  // --- Squarified Holdings Treemap ---
  function squarifyLayout(items, x, y, w, h) {
    const rects = [];
    const total = items.reduce((s, it) => s + it.value, 0);
    if (!(total > 0) || w <= 2 || h <= 2) return rects;

    const sorted = items.slice().sort((a, b) => b.value - a.value);
    let rx = x, ry = y, rw = w, rh = h;
    let remTotal = total;
    let idx = 0;

    while (idx < sorted.length && rw > 1 && rh > 1) {
      const horiz = rw >= rh;
      const side = horiz ? rh : rw;
      const areaScale = (rw * rh) / Math.max(1e-9, remTotal);

      let row = [sorted[idx]];
      let rowSum = sorted[idx].value;
      idx++;

      const worstAspect = (arr, sum) => {
        const stripArea = sum * areaScale;
        const thick = stripArea / Math.max(1e-6, side);
        let worst = 0;
        for (const it of arr) {
          const len = (it.value * areaScale) / Math.max(1e-6, thick);
          const ar = Math.max(thick / Math.max(1e-6, len), len / Math.max(1e-6, thick));
          if (ar > worst) worst = ar;
        }
        return worst;
      };

      while (idx < sorted.length) {
        const cand = sorted[idx];
        const curW = worstAspect(row, rowSum);
        const nxtW = worstAspect([...row, cand], rowSum + cand.value);
        if (nxtW <= curW) {
          row.push(cand);
          rowSum += cand.value;
          idx++;
        } else {
          break;
        }
      }

      const stripFrac = rowSum / Math.max(1e-9, remTotal);
      if (horiz) {
        const stripW = rw * stripFrac;
        let cy = ry;
        for (const it of row) {
          const tileH = rh * (it.value / Math.max(1e-9, rowSum));
          rects.push(Object.assign({}, it, { x: rx, y: cy, w: stripW, h: tileH }));
          cy += tileH;
        }
        rx += stripW;
        rw -= stripW;
      } else {
        const stripH = rh * stripFrac;
        let cx = rx;
        for (const it of row) {
          const tileW = rw * (it.value / Math.max(1e-9, rowSum));
          rects.push(Object.assign({}, it, { x: cx, y: ry, w: tileW, h: stripH }));
          cx += tileW;
        }
        ry += stripH;
        rh -= stripH;
      }
      remTotal -= rowSum;
    }
    return rects;
  }

  function returnColor(pct) {
    if (!Number.isFinite(pct) || Math.abs(pct) < 0.05) return "#64748b";
    if (pct > 0) {
      if (pct >= 30) return "#047857";
      if (pct >= 12) return "#089981";
      if (pct >= 3) return "#10b981";
      return "#34d399";
    }
    if (pct <= -15) return "#b91c1c";
    if (pct <= -5) return "#d92d20";
    return "#ef4444";
  }

  const treemapChart = {
    dc: null,
    rects: [],
    hoveredIdx: -1,
    mx: 0,
    my: 0,

    init() {
      this.dc = new DualCanvas("treemap-stage", "tm-canvas-base", "tm-canvas-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        const rect = ov.getBoundingClientRect();
        this.mx = e.clientX - rect.left;
        this.my = e.clientY - rect.top;
        this.hoveredIdx = this.rects.findIndex((r) => this.mx >= r.x && this.mx <= r.x + r.w && this.my >= r.y && this.my <= r.y + r.h);
        ov.style.cursor = this.hoveredIdx >= 0 ? "pointer" : "default";
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        this.hoveredIdx = -1;
        this.drawOverlay();
      });
    },

    draw() {
      if (!this.dc || APP.activeView !== "holdings") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.tmMetric}|${APP.tmAggregate ? 1 : 0}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const d = APP.derived;
      const src = APP.tmAggregate ? ((d && d.aggregatedPositions) || []) : ((d && d.positions) || []);
      const items = src
        .filter((p) => (p.currentValue || 0) > 0)
        .map((p) => ({
          symbol: p.symbol,
          description: p.description,
          accountName: p.accountName,
          assetClass: p.assetClass,
          value: p.currentValue,
          totalGain: p.totalGain,
          totalGainPct: p.totalGainPct,
          dayGain: p.dayGain,
          dayGainPct: p.dayGainPct,
          dayGainClose: p.dayGainClose !== undefined ? p.dayGainClose : p.dayGain,
          dayGainClosePct: p.dayGainClosePct !== undefined ? p.dayGainClosePct : p.dayGainPct,
          dayBasisMode: p.dayBasisMode || "prev_close",
          dayBasisPrice: p.dayBasisPrice || p.prevClose || 0,
          hasExtQuote: Boolean(p.hasExtQuote),
          extSession: p.extSession || "",
          extPrice: p.extPrice || 0,
          extBasePrice: p.extBasePrice || 0,
          extChangePct: p.extChangePct || 0,
          extGain: p.extGain || 0,
          prevClose: p.prevClose || 0,
          curPrice: (p.marketQuotePrice > 0) ? p.marketQuotePrice : (p.lastPrice || 0),
          weight: p.weight,
          openTime: p.openTime || null,
          openPrice: p.openPrice || 0,
        }));

      const ctx = this.dc.bctx;
      if (!items.length) {
        this.rects = [];
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to view Holdings Map"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      const pad = 6;
      this.rects = squarifyLayout(items, pad, pad, this.dc.w - pad * 2, this.dc.h - pad * 2);

      for (const r of this.rects) {
        const bg = APP.tmMetric === "assetClass"
          ? assetClassColor(r.assetClass)
          : (APP.tmMetric === "extChangePct"
              ? (r.hasExtQuote && Math.abs(r.extChangePct) >= 0.10 ? returnColor(r.extChangePct * 3) : "#64748b")
              : returnColor(APP.tmMetric === "dayGainPct" ? r.dayGainPct : r.totalGainPct));

        ctx.save();
        drawRoundRect(ctx, r.x + 1.5, r.y + 1.5, Math.max(0, r.w - 3), Math.max(0, r.h - 3), 4);
        ctx.fillStyle = bg;
        ctx.fill();

        if (r.w >= 46 && r.h >= 28) {
          ctx.beginPath();
          ctx.rect(r.x + 4, r.y + 4, r.w - 8, r.h - 8);
          ctx.clip();

          const cx = r.x + r.w / 2;
          let cy = r.y + r.h / 2;
          const availW = r.w - 12;
          const symSize = r.w > 115 && r.h > 70 ? 15 : (r.w > 66 ? 12 : 10.5);

          // Upper-left portfolio weight badge (rendered whenever tile has non-overlapping room)
          const wtNum = Number.isFinite(r.weight) ? r.weight : 0;
          const wtTxt = `${(wtNum > 0 && wtNum < 0.1) ? wtNum.toFixed(2) : wtNum.toFixed(1)}%`;
          const wtFontSize = (r.w >= 120 && r.h >= 80) ? 10.5 : 9.5;
          ctx.font = `700 ${wtFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          const wtTxtW = ctx.measureText(wtTxt).width;
          const wtPillX = r.x + 5.5;
          const wtPillY = r.y + 5.5;
          const wtPillW = Math.ceil(wtTxtW) + 8;
          const wtPillH = wtFontSize + 5;

          const baseMetricTxt = APP.tmMetric === "dayGainPct"
            ? fmtPct(r.dayGainPct, { decimals: 1 })
            : (APP.tmMetric === "extChangePct"
                ? (r.hasExtQuote ? `${r.extSession === "pre" ? "PM" : "AH"} ${fmtPct(r.extChangePct, { decimals: 1 })}` : "--")
                : fmtPct(r.totalGainPct, { decimals: 1 }));
          const compactValTxt = fmtMoney(r.value, { compact: true });
          const fullSub = `${compactValTxt} • ${baseMetricTxt}`;

          ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          const symW = ctx.measureText(r.symbol).width;
          ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          const fullSubW = ctx.measureText(fullSub).width;
          const shortSubW = ctx.measureText(baseMetricTxt).width;

          const subMode = (r.h >= 52 && fullSubW <= availW)
            ? "full"
            : ((r.h >= 46 && shortSubW <= availW) ? "short" : "sym");
          const centerH = subMode === "sym" ? symSize : (symSize + 19);
          const centerW = subMode === "full"
            ? Math.max(symW, fullSubW)
            : (subMode === "short" ? Math.max(symW, shortSubW) : symW);

          const fitsVert = (r.h >= wtPillH + centerH + 15) && (r.w >= wtPillW + 12);
          const fitsHoriz = (r.h >= Math.max(wtPillH + 10, centerH + 8)) && (wtPillX + wtPillW + 6 <= cx - centerW / 2);
          const showWeightBadge = fitsVert || fitsHoriz;

          if (showWeightBadge) {
            drawRoundRect(ctx, wtPillX, wtPillY, wtPillW, wtPillH, 3);
            ctx.fillStyle = "rgba(15, 23, 42, 0.24)";
            ctx.fill();
            ctx.fillStyle = "rgba(255, 255, 255, 0.95)";
            ctx.font = `700 ${wtFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(wtTxt, wtPillX + 4, wtPillY + wtPillH / 2 + 0.5);
            if (!fitsHoriz) {
              const belowTop = wtPillY + wtPillH + 2;
              cy = Math.max(cy, belowTop + (r.y + r.h - 4 - belowTop) / 2);
            }
          }

          ctx.fillStyle = "#ffffff";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          const displayMetric = (!showWeightBadge && APP.tmMetric === "assetClass") ? wtTxt : baseMetricTxt;
          const displayFullSub = `${compactValTxt} • ${displayMetric}`;

          if (subMode === "full") {
            ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
            ctx.fillText(r.symbol, cx, cy - 10);
            ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
            ctx.fillText(displayFullSub, cx, cy + 9);
          } else if (subMode === "short") {
            ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
            ctx.fillText(r.symbol, cx, cy - 9);
            ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
            ctx.fillText(displayMetric, cx, cy + 8);
          } else {
            ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
            ctx.fillText(r.symbol, cx, cy);
          }
        }
        ctx.restore();
      }
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      if (this.hoveredIdx < 0 || this.hoveredIdx >= this.rects.length) return;
      const r = this.rects[this.hoveredIdx];
      const ctx = this.dc.octx;
      ctx.save();
      drawRoundRect(ctx, r.x + 1.5, r.y + 1.5, Math.max(0, r.w - 3), Math.max(0, r.h - 3), 4);
      ctx.strokeStyle = "#0f172a";
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.restore();

      const fmtOpenTime = (raw) => {
        if (!raw) return "--";
        const s = String(raw).trim();
        if (!s) return "--";
        if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return fmtShortDate(s);
        const m = /T(\d{2}):(\d{2})(?::(\d{2}))?/.exec(s);
        if (m) {
          const hh = Number(m[1]), mm = Number(m[2]), ss = Number(m[3] || 0);
          if (mm === 0 && ss === 0 && (hh === 0 || hh === 4 || hh === 5)) {
            return fmtShortDate(s.slice(0, 10));
          }
        }
        return fmtLocalDateTime(s);
      };

      const fmtExactPx = (px) => {
        if (!Number.isFinite(px) || px <= 0) return "--";
        const s = Number(px).toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
        const parts = s.split(".");
        const whole = Number(parts[0]).toLocaleString("en-US");
        const frac = (parts[1] || "").padEnd(2, "0");
        return `$${whole}.${frac}`;
      };

      const basisLabel = r.dayBasisMode === "open"
        ? "Today's Basis (Open)"
        : (r.dayBasisMode === "blended" ? "Today's Basis (Mixed)" : "Prev Close");
      const basisPx = r.dayBasisMode === "prev_close" ? r.prevClose : (r.dayBasisPrice || r.openPrice || r.prevClose);
      const tipRows = [
        { k: "Market Value", v: fmtMoney(r.value) },
        { k: "Portfolio Weight", v: `${r.weight.toFixed(2)}%` },
        { k: "Open Time", v: fmtOpenTime(r.openTime) },
        { k: "Open Price", v: r.openPrice > 0 ? fmtExactPx(r.openPrice) : "--" },
        { k: "Total P&L", v: `${fmtMoney(r.totalGain, { signed: true })} (${fmtPct(r.totalGainPct)})`, vColor: r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        { k: basisLabel, v: basisPx > 0 ? (r.curPrice > 0 ? `${fmtExactPx(basisPx)} → ${fmtExactPx(r.curPrice)}` : fmtExactPx(basisPx)) : "--" },
        { k: "Today's Profit", v: `${fmtMoney(r.dayGainClose, { signed: true })} (${fmtPct(r.dayGainClosePct)})`, vColor: r.dayGainClose >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
      ];
      if (r.hasExtQuote) {
        const extLbl = r.extSession === "pre" ? "Pre-Market" : "After-Hours";
        tipRows.push(
          { k: extLbl, v: `${fmtExactPx(r.extBasePrice || r.curPrice)} → ${fmtExactPx(r.extPrice)} (${fmtPct(r.extChangePct)})`, vColor: r.extChangePct >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          { k: "Est. Next-Day P&L", v: fmtMoney(r.extGain, { signed: true }), vColor: r.extGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down }
        );
      }
      tipRows.push({ k: "Asset Class", v: r.assetClass, color: assetClassColor(r.assetClass) });
      drawCanvasTooltip(ctx, this.mx, this.my, this.dc.w, this.dc.h, `${r.symbol} — ${r.accountName}`, tipRows);
    },
  };
