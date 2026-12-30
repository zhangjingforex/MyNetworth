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
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.allocDim}`;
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

        const dispLabel = APP.allocDim === "account" ? fmtAccountName(s.key, s.label) : s.label;
        centerTop = dispLabel.length > 14 ? dispLabel.slice(0, 13) + "…" : dispLabel;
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
    flipStates: new Map(), // unique tileKey -> { target: 0|1, progress: 0..1, startMs, fromVal }
    maximizedKey: null,
    _preClickKey: "",
    _preClickTarget: 0,
    _preClickAt: 0,
    _flipRaf: 0,
    _escBound: false,
    _lastScopeKey: "",

    _isDarkTheme() {
      if (CANVAS_COLORS.bg === "#0f172a") return true;
      const dt = document.documentElement.dataset.theme;
      if (dt === "dark") return true;
      if (dt === "light") return false;
      return Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    },

    _tileKey(r) {
      if (!r) return "";
      if (r._tileKey) return r._tileKey;
      return APP.tmAggregate
        ? `agg|${String(r.symbol || "")}`
        : `pos|${String(r.accountId || r.accountName || "")}|${String(r.symbol || "")}`;
    },

    resetFlips() {
      if (this._flipRaf) {
        cancelAnimationFrame(this._flipRaf);
        this._flipRaf = 0;
      }
      const hadMax = Boolean(this.maximizedKey);
      this.maximizedKey = null;
      this._preClickKey = "";
      if (hadMax) this.lastDrawKey = "";
      if (this.flipStates.size) {
        this.flipStates.clear();
        if (!hadMax) this.drawOverlay();
      }
    },

    _hitTestRect(cx, cy) {
      if (!this.rects.length) return -1;
      for (let i = 0; i < this.rects.length; i++) {
        const r = this.rects[i];
        if (cx >= r.x && cx < r.x + r.w && cy >= r.y && cy < r.y + r.h) return i;
      }
      for (let i = 0; i < this.rects.length; i++) {
        const r = this.rects[i];
        if (cx >= r.x && cx <= r.x + r.w && cy >= r.y && cy <= r.y + r.h) return i;
      }
      return -1;
    },

    _tileBgColor(r) {
      if (APP.tmMetric === "assetClass") return assetClassColor(r.assetClass);
      if (APP.tmMetric === "extChangePct") {
        return (r.hasExtQuote && Math.abs(r.extChangePct) >= 0.10) ? returnColor(r.extChangePct * 3) : "#64748b";
      }
      return returnColor(APP.tmMetric === "dayGainPct" ? r.dayGainPct : r.totalGainPct);
    },

    _fmtTileOpenTime(raw, short = false) {
      if (!raw) return "--";
      const s = String(raw).trim();
      if (!s) return "--";
      if (short) {
        const dStr = s.slice(0, 10);
        if (/^\d{4}-\d{2}-\d{2}$/.test(dStr)) {
          const dt = new Date(`${dStr}T12:00:00Z`);
          if (!Number.isNaN(dt.getTime())) {
            const mo = dt.toLocaleString("en-US", { month: "short", timeZone: "UTC" });
            return `${mo} ${dt.getUTCDate()}`;
          }
        }
      }
      if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return fmtShortDate(s);
      const m = /T(\d{2}):(\d{2})(?::(\d{2}))?/.exec(s);
      if (m) {
        const hh = Number(m[1]), mm = Number(m[2]), ss = Number(m[3] || 0);
        if (mm === 0 && ss === 0 && (hh === 0 || hh === 4 || hh === 5)) {
          return fmtShortDate(s.slice(0, 10));
        }
      }
      return fmtLocalDateTime(s);
    },

    _fmtTilePx(px, compact = false) {
      if (!Number.isFinite(px) || px <= 0) return "--";
      const dec = compact ? 2 : 4;
      const s = Number(px).toFixed(dec).replace(/0+$/, "").replace(/\.$/, "");
      const parts = s.split(".");
      const whole = Number(parts[0]).toLocaleString("en-US");
      const frac = (parts[1] || "").padEnd(2, "0");
      return `$${whole}.${frac}`;
    },

    _buildTileDetailRows(r) {
      const basisLabel = r.dayBasisMode === "open"
        ? "Today's Basis (Open)"
        : (r.dayBasisMode === "blended" ? "Today's Basis (Mixed)" : "Prev Close");
      const basisPx = r.dayBasisMode === "prev_close" ? r.prevClose : (r.dayBasisPrice || r.openPrice || r.prevClose);
      const tipRows = [
        { k: "Market Value", v: fmtMoney(r.value) },
        { k: "Portfolio Weight", v: `${(r.weight || 0).toFixed(2)}%` },
        { k: "Open Time", v: this._fmtTileOpenTime(r.openTime, false) },
        { k: "Open Price", v: r.openPrice > 0 ? this._fmtTilePx(r.openPrice, false) : "--" },
        { k: "Total P&L", v: `${fmtMoney(r.totalGain, { signed: true })} (${fmtPct(r.totalGainPct)})`, vColor: r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        { k: basisLabel, v: basisPx > 0 ? (r.curPrice > 0 ? `${this._fmtTilePx(basisPx, false)} → ${this._fmtTilePx(r.curPrice, false)}` : this._fmtTilePx(basisPx, false)) : "--" },
        { k: "Today's Profit", v: `${fmtMoney(r.dayGainClose, { signed: true })} (${fmtPct(r.dayGainClosePct)})`, vColor: r.dayGainClose >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
      ];
      if (r.hasExtQuote) {
        const extLbl = r.extSession === "pre" ? "Pre-Market" : "After-Hours";
        tipRows.push(
          { k: extLbl, v: `${this._fmtTilePx(r.extBasePrice || r.curPrice, false)} → ${this._fmtTilePx(r.extPrice, false)} (${fmtPct(r.extChangePct)})`, vColor: r.extChangePct >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          { k: "Est. Next-Day P&L", v: fmtMoney(r.extGain, { signed: true }), vColor: r.extGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down }
        );
      }
      tipRows.push({ k: "Asset Class", v: r.assetClass, color: assetClassColor(r.assetClass) });
      return tipRows;
    },

    _buildCompactTileRows(r, ultraCompact = false) {
      const basisShort = r.dayBasisMode === "prev_close" ? "Prev" : "Basis";
      const basisPx = r.dayBasisMode === "prev_close" ? r.prevClose : (r.dayBasisPrice || r.openPrice || r.prevClose);
      const valStr = ultraCompact ? fmtMoney(r.value, { compact: true }) : fmtMoney(r.value, { compact: r.value >= 1e6 });
      const totAmt = fmtMoney(r.totalGain, { signed: true, compact: true });
      const totPct = fmtPct(r.totalGainPct, { decimals: 1 });
      const dayAmt = fmtMoney(r.dayGainClose, { signed: true, compact: true });
      const dayPct = fmtPct(r.dayGainClosePct, { decimals: 1 });
      const rows = [
        { k: ultraCompact ? "Val" : "Value", v: valStr, vAlt: fmtMoney(r.value, { compact: true }) },
        { k: ultraCompact ? "Wt" : "Weight", v: `${(r.weight || 0).toFixed(2)}%` },
        { k: "Open", v: this._fmtTileOpenTime(r.openTime, ultraCompact) },
        { k: ultraCompact ? "Open Px" : "Open Price", v: r.openPrice > 0 ? this._fmtTilePx(r.openPrice, ultraCompact) : "--" },
        {
          k: ultraCompact ? "Tot" : "Total",
          v: `${totAmt} (${totPct})`,
          vAlt: `${totAmt} ${totPct}`,
          vTiny: totAmt,
          vColor: r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down,
        },
        {
          k: basisShort,
          v: basisPx > 0
            ? (r.curPrice > 0 ? `${this._fmtTilePx(basisPx, true)}→${this._fmtTilePx(r.curPrice, true)}` : this._fmtTilePx(basisPx, true))
            : "--",
          vAlt: basisPx > 0 ? this._fmtTilePx(basisPx, true) : "--",
        },
        {
          k: ultraCompact ? "Day" : "Today",
          v: `${dayAmt} (${dayPct})`,
          vAlt: `${dayAmt} ${dayPct}`,
          vTiny: dayAmt,
          vColor: r.dayGainClose >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down,
        },
      ];
      if (r.hasExtQuote) {
        const extShort = r.extSession === "pre" ? "PM" : "AH";
        rows.push(
          {
            k: extShort,
            v: `${this._fmtTilePx(r.extPrice, true)} (${fmtPct(r.extChangePct, { decimals: 1 })})`,
            vAlt: fmtPct(r.extChangePct, { decimals: 1 }),
            vColor: r.extChangePct >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down,
          },
          {
            k: "Next-Day",
            v: fmtMoney(r.extGain, { signed: true, compact: true }),
            vColor: r.extGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down,
          }
        );
      }
      rows.push({ k: "Class", v: r.assetClass, color: assetClassColor(r.assetClass) });
      return rows;
    },

    _computeBackCardBox(r) {
      // Strictly keep every flipped detail card bounded inside its own symbol tile area
      // so flipping one symbol NEVER spills onto, covers, or visually flips neighboring symbols.
      return {
        x: r.x + 1.5,
        y: r.y + 1.5,
        w: Math.max(0, r.w - 3),
        h: Math.max(0, r.h - 3),
        expanded: false,
      };
    },

    _drawTileFront(ctx, r) {
      const bg = this._tileBgColor(r);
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
        const isMax = Boolean(r._isMaximized);
        const symSize = isMax
          ? Math.min(34, Math.max(18, Math.round(Math.min(r.w, r.h) * 0.085)))
          : (r.w > 115 && r.h > 70 ? 15 : (r.w > 66 ? 12 : 10.5));

        // Upper-left portfolio weight badge (rendered whenever tile has non-overlapping room)
        const wtNum = Number.isFinite(r.weight) ? r.weight : 0;
        const wtTxt = `${(wtNum > 0 && wtNum < 0.1) ? wtNum.toFixed(2) : wtNum.toFixed(1)}%`;
        const wtFontSize = (isMax && r.w >= 220) ? 11.5 : ((r.w >= 120 && r.h >= 80) ? 10.5 : 9.5);
        ctx.font = `700 ${wtFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
        const wtTxtW = ctx.measureText(wtTxt).width;
        const wtPillX = r.x + (isMax ? 10 : 5.5);
        const wtPillY = r.y + (isMax ? 10 : 5.5);
        const wtPillW = Math.ceil(wtTxtW) + (isMax ? 12 : 8);
        const wtPillH = wtFontSize + (isMax ? 8 : 5);

        const baseMetricTxt = APP.tmMetric === "dayGainPct"
          ? fmtPct(r.dayGainPct, { decimals: 1 })
          : (APP.tmMetric === "extChangePct"
              ? (r.hasExtQuote ? `${r.extSession === "pre" ? "PM" : "AH"} ${fmtPct(r.extChangePct, { decimals: 1 })}` : "--")
              : fmtPct(r.totalGainPct, { decimals: 1 }));
        const compactValTxt = isMax && r.w >= 260 ? fmtMoney(r.value) : fmtMoney(r.value, { compact: true });
        const fullSub = `${compactValTxt} • ${baseMetricTxt}`;
        const subFontSize = isMax && r.w >= 240 && r.h >= 120 ? 14 : 10.5;

        ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
        const symW = ctx.measureText(r.symbol).width;
        ctx.font = `600 ${subFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
        const fullSubW = ctx.measureText(fullSub).width;
        const shortSubW = ctx.measureText(baseMetricTxt).width;

        const subMode = (r.h >= 52 && fullSubW <= availW)
          ? "full"
          : ((r.h >= 46 && shortSubW <= availW) ? "short" : "sym");
        const centerH = subMode === "sym" ? symSize : (symSize + subFontSize + 9);
        const centerW = subMode === "full"
          ? Math.max(symW, fullSubW)
          : (subMode === "short" ? Math.max(symW, shortSubW) : symW);

        const fitsVert = (r.h >= wtPillH + centerH + 15) && (r.w >= wtPillW + 12);
        const fitsHoriz = (r.h >= Math.max(wtPillH + 10, centerH + 8)) && (wtPillX + wtPillW + 6 <= cx - centerW / 2);
        const showWeightBadge = fitsVert || fitsHoriz;

        if (showWeightBadge) {
          drawRoundRect(ctx, wtPillX, wtPillY, wtPillW, wtPillH, isMax ? 5 : 3);
          ctx.fillStyle = "rgba(15, 23, 42, 0.24)";
          ctx.fill();
          ctx.fillStyle = "rgba(255, 255, 255, 0.95)";
          ctx.font = `700 ${wtFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(wtTxt, wtPillX + (isMax ? 6 : 4), wtPillY + wtPillH / 2 + 0.5);
          if (!fitsHoriz) {
            const belowTop = wtPillY + wtPillH + 2;
            cy = Math.max(cy, belowTop + (r.y + r.h - 4 - belowTop) / 2);
          }
        }

        // Upper-right return hint pill when maximized
        if (isMax && r.w >= 140 && r.h >= 64) {
          const retTxt = nwTr(r.w >= 260 ? "⤡ Double-click to return" : "⤡ Restore");
          ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
          const retW = Math.ceil(ctx.measureText(retTxt).width) + 14;
          const retH = 22;
          const retX = r.x + r.w - 10 - retW;
          const retY = r.y + 10;
          if (retX > wtPillX + wtPillW + 8) {
            drawRoundRect(ctx, retX, retY, retW, retH, 5);
            ctx.fillStyle = "rgba(15, 23, 42, 0.24)";
            ctx.fill();
            ctx.fillStyle = "rgba(255, 255, 255, 0.95)";
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(retTxt, retX + 7, retY + retH / 2 + 0.5);
          }
        }

        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        const displayMetric = (!showWeightBadge && APP.tmMetric === "assetClass") ? wtTxt : baseMetricTxt;
        const displayFullSub = `${compactValTxt} • ${displayMetric}`;

        if (subMode === "full") {
          const symOff = isMax ? Math.round(subFontSize * 0.95) : 10;
          const subOff = isMax ? Math.round(symSize * 0.55) : 9;
          ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(r.symbol, cx, cy - symOff);
          ctx.font = `600 ${subFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(displayFullSub, cx, cy + subOff);
          if (isMax && r.h >= 150) {
            const dispAcct = r.accountName ? fmtAccountName(r.accountId, r.accountName) : "";
            const descLine = [r.description && r.description !== r.symbol ? r.description : "", dispAcct].filter(Boolean).join(" • ");
            if (descLine) {
              ctx.fillStyle = "rgba(255, 255, 255, 0.86)";
              ctx.font = `500 12px ${CANVAS_SANS_FONT}`;
              ctx.fillText(_clipCanvasText(ctx, descLine, availW - 24), cx, cy + subOff + 22);
            }
          }
          if (isMax && r.w >= 260 && r.h >= 180) {
            ctx.fillStyle = "rgba(255, 255, 255, 0.78)";
            ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
            ctx.fillText(nwTr("Click to flip details • Double-click to return"), cx, r.y + r.h - 18);
          }
        } else if (subMode === "short") {
          ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(r.symbol, cx, cy - 9);
          ctx.font = `600 ${subFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(displayMetric, cx, cy + 8);
        } else {
          ctx.font = `700 ${symSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(r.symbol, cx, cy);
        }
      }
      ctx.restore();
    },

    _drawTileBack(ctx, r, box, rows) {
      if (box.w < 4 || box.h < 4) return;
      const accent = this._tileBgColor(r);
      const isDark = this._isDarkTheme();
      const cardBg = isDark ? "#0f172a" : "#ffffff";
      const headBg = isDark ? "#1e293b" : "#f8fafc";
      const zebraBg = isDark ? "rgba(255, 255, 255, 0.035)" : "rgba(15, 23, 42, 0.028)";
      const borderCol = isDark ? "#334155" : "#cbd5e1";
      const textCol = isDark ? "#f8fafc" : "#0f172a";
      const mutedCol = isDark ? "#94a3b8" : "#475569";
      const radius = box.w >= 64 && box.h >= 36 ? 5 : 3;

      ctx.save();
      drawRoundRect(ctx, box.x, box.y, box.w, box.h, radius);
      ctx.fillStyle = cardBg;
      ctx.fill();
      ctx.clip();

      const accentH = box.h >= 72 ? 3 : 2;
      ctx.fillStyle = accent;
      ctx.fillRect(box.x, box.y, box.w, accentH);

      // Helper to pick best fitting value variant for narrow cells
      const pickBestVal = (row, maxW, font) => {
        ctx.font = font;
        const cands = [row.v, row.vAlt, row.vTiny].filter((x) => x !== undefined && x !== null);
        for (let ci = 0; ci < cands.length; ci++) {
          const txt = nwTr(String(cands[ci]));
          if (ctx.measureText(txt).width <= maxW) return txt;
        }
        return _clipCanvasText(ctx, nwTr(String(cands[cands.length - 1] || "")), maxW);
      };

      const drawHeader = (headerH, padX, titleFontSz, includeAcct) => {
        ctx.fillStyle = headBg;
        ctx.fillRect(box.x, box.y + accentH, box.w, headerH);
        ctx.strokeStyle = borderCol;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(box.x, box.y + accentH + headerH + 0.5);
        ctx.lineTo(box.x + box.w, box.y + accentH + headerH + 0.5);
        ctx.stroke();

        const headMidY = box.y + accentH + headerH / 2 + 0.5;
        const showIcon = box.w >= 48;
        const isMaxCard = Boolean(r._isMaximized);
        const rightHint = (isMaxCard && box.w >= 280)
          ? `${nwTr("⤡ Double-click to return")}  ↺`
          : "↺";
        let iconReserve = 0;
        if (showIcon) {
          ctx.font = `600 ${isMaxCard && box.w >= 280 ? 11 : titleFontSz}px ${CANVAS_SANS_FONT}`;
          ctx.fillStyle = mutedCol;
          ctx.textAlign = "right";
          ctx.textBaseline = "middle";
          ctx.fillText(rightHint, box.x + box.w - padX, headMidY);
          iconReserve = Math.ceil(ctx.measureText(rightHint).width) + 10;
        }

        const maxTitleW = Math.max(16, box.w - padX * 2 - iconReserve);
        const dispAcctName = r.accountName ? fmtAccountName(r.accountId, r.accountName) : "";
        const rawTitle = (includeAcct && dispAcctName) ? `${r.symbol} — ${dispAcctName}` : String(r.symbol || "");
        ctx.font = `700 ${titleFontSz}px ${CANVAS_SANS_FONT}`;
        ctx.fillStyle = textCol;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(_clipCanvasText(ctx, rawTitle, maxTitleW), box.x + padX, headMidY);
      };

      // Choose adaptive in-place layout tier strictly fitting inside (box.w, box.h)
      const isFull = box.w >= 210 && box.h >= 128;
      const isCompactList = !isFull && box.w >= 84 && box.h >= 106;
      const estListLineH = isCompactList ? ((box.h - 27) / Math.max(1, rows.length)) : 0;
      const useCompactGrid = (!isFull && !isCompactList && box.w >= 104 && box.h >= 48)
        || (isCompactList && estListLineH < 11.0 && box.w >= 128);

      if (isFull || (isCompactList && !useCompactGrid)) {
        const isMaxFull = Boolean(r._isMaximized && isFull);
        const compact = !isFull;
        const ultraCompact = compact && box.w < 122;
        const listRows = compact ? this._buildCompactTileRows(r, ultraCompact) : rows;
        const headerH = isMaxFull ? 30 : (isFull ? (box.h >= 156 ? 25 : 21) : (box.h >= 140 ? 21 : 18));
        const padX = isMaxFull
          ? Math.min(24, Math.max(14, Math.round(box.w * 0.04)))
          : (isFull
              ? Math.min(12, Math.max(8, Math.round(box.w * 0.035)))
              : (box.w >= 128 ? 7 : 5));
        const titleSz = isMaxFull ? 14 : (isFull ? 12 : (box.w >= 122 ? 11 : 10));
        drawHeader(headerH, padX, titleSz, isFull || box.w >= 148);

        const bodyPad = isMaxFull ? 8 : (isFull ? 4 : 3);
        const bodyTop = box.y + accentH + headerH + bodyPad;
        const bodyH = Math.max(12, box.h - (accentH + headerH) - bodyPad * 2);
        const n = Math.max(1, listRows.length);
        const lineH = isMaxFull
          ? Math.min(30, Math.max(14, bodyH / n))
          : Math.min(22, Math.max(10.8, bodyH / n));
        const fontSz = isMaxFull
          ? (lineH >= 22 ? 13 : (lineH >= 17.5 ? 11.5 : 10.5))
          : (isFull
              ? (lineH >= 17.5 ? 11.5 : (lineH >= 14.5 ? 10.5 : 9.6))
              : (lineH >= 15.5 ? (box.w >= 122 ? 9.8 : 9.0) : (box.w >= 122 ? 9.0 : 8.5)));
        const startY = bodyTop + Math.max(0, (bodyH - lineH * n) / 2);
        const valFont = `700 ${fontSz}px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const keyFont = `600 ${fontSz}px ${CANVAS_SANS_FONT}`;
        const innerW = Math.max(24, box.w - padX * 2);

        for (let i = 0; i < listRows.length; i++) {
          const row = listRows[i];
          const ry = startY + i * lineH;
          if (ry + lineH > box.y + box.h - 1) break;
          const midY = ry + lineH / 2 + 0.5;
          if (i % 2 === 1) {
            ctx.fillStyle = zebraBg;
            ctx.fillRect(box.x + 1.5, ry, Math.max(0, box.w - 3), lineH);
          }

          const kTxt = nwTr(String(row.k || ""));
          ctx.font = keyFont;
          const keyNeedW = Math.min(innerW * (compact ? 0.36 : 0.42), ctx.measureText(kTxt).width + (row.color ? 10 : 0));
          const gapW = compact ? 4 : 8;
          const maxValW = Math.max(28, innerW - keyNeedW - gapW);
          const clippedV = pickBestVal(row, maxValW, valFont);
          ctx.font = valFont;
          const valW = ctx.measureText(clippedV).width;

          ctx.fillStyle = row.vColor || textCol;
          ctx.textAlign = "right";
          ctx.textBaseline = "middle";
          ctx.fillText(clippedV, box.x + box.w - padX, midY);

          let lx = box.x + padX;
          if (row.color) {
            const sw = fontSz >= 10 ? 7 : 6;
            ctx.fillStyle = row.color;
            ctx.fillRect(lx, midY - sw / 2, sw, sw);
            lx += sw + 3;
          }
          const maxKeyW = Math.max(12, (box.x + box.w - padX - valW - gapW) - lx);
          ctx.font = keyFont;
          ctx.fillStyle = mutedCol;
          ctx.textAlign = "left";
          ctx.fillText(_clipCanvasText(ctx, kTxt, maxKeyW), lx, midY);
        }
      } else if (useCompactGrid) {
        const compactRows = this._buildCompactTileRows(r, true);
        const headerH = box.h >= 78 ? 19 : 16;
        const padX = 5;
        drawHeader(headerH, padX, box.h >= 78 ? 10.5 : 9.5, box.w >= 150 || (!APP.tmAggregate && box.w >= 104));

        const bodyTop = box.y + accentH + headerH + 2;
        const bodyH = Math.max(12, box.h - (accentH + headerH) - 4);
        const cols = box.w >= 230 ? 3 : 2;
        const maxRows = Math.max(2, Math.floor(bodyH / 12));
        const maxCells = cols * maxRows;

        // Reorder priority when fewer cells than total rows fit so essential metrics always show
        let gridRows = compactRows;
        if (compactRows.length > maxCells) {
          const prioKeys = ["Val", "Wt", "Tot", "Day", "Open Px", "Class", "Open", "Prev", "Basis", "PM", "AH", "Next-Day"];
          const ordered = [];
          for (const pk of prioKeys) {
            const hit = compactRows.find((cr) => cr.k === pk && !ordered.includes(cr));
            if (hit) ordered.push(hit);
          }
          for (const cr of compactRows) {
            if (!ordered.includes(cr)) ordered.push(cr);
          }
          gridRows = ordered.slice(0, maxCells);
        }

        const numRows = Math.max(1, Math.ceil(gridRows.length / cols));
        const cellW = (box.w - padX * 2) / cols;
        const cellH = Math.min(20, bodyH / numRows);
        const fontSz = cellH >= 15.5 && cellW >= 80 ? 9.0 : (cellW < 58 ? 8.0 : 8.3);
        const startY = bodyTop + Math.max(0, (bodyH - cellH * numRows) / 2);
        const valFont = `700 ${fontSz}px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const keyFont = `600 ${fontSz}px ${CANVAS_SANS_FONT}`;

        // Subtle column divider(s)
        ctx.strokeStyle = isDark ? "rgba(148, 163, 184, 0.16)" : "rgba(15, 23, 42, 0.08)";
        ctx.lineWidth = 1;
        for (let c = 1; c < cols; c++) {
          const dx = Math.round(box.x + padX + c * cellW) + 0.5;
          ctx.beginPath();
          ctx.moveTo(dx, bodyTop);
          ctx.lineTo(dx, box.y + box.h - 2);
          ctx.stroke();
        }

        for (let idx = 0; idx < gridRows.length; idx++) {
          const row = gridRows[idx];
          const ri = Math.floor(idx / cols);
          const ci = idx % cols;
          const cx0 = box.x + padX + ci * cellW + (ci > 0 ? 4 : 0);
          const cx1 = box.x + padX + (ci + 1) * cellW - (ci < cols - 1 ? 4 : 0);
          const cwCell = Math.max(20, cx1 - cx0);
          const ry = startY + ri * cellH;
          const midY = ry + cellH / 2 + 0.5;
          if (ri % 2 === 1 && ci === 0) {
            ctx.fillStyle = zebraBg;
            ctx.fillRect(box.x + 1.5, ry, Math.max(0, box.w - 3), cellH);
          }

          if (row.color) {
            // Color-swatch asset class cell: swatch + class name cleanly across cell
            const sw = 5.5;
            ctx.fillStyle = row.color;
            ctx.fillRect(cx0, midY - sw / 2, sw, sw);
            ctx.font = keyFont;
            ctx.fillStyle = textCol;
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(_clipCanvasText(ctx, nwTr(String(row.v || "")), cwCell - sw - 3), cx0 + sw + 3, midY);
          } else {
            const rawK = (cwCell < 64 && row.k === "Open Px") ? "Px" : String(row.k || "");
            const kTxt = nwTr(rawK);
            ctx.font = keyFont;
            const kw = Math.min(cwCell * 0.32, ctx.measureText(kTxt).width);
            const maxVW = Math.max(22, cwCell - kw - 2);
            const vTxt = pickBestVal(row, maxVW, valFont);
            ctx.font = valFont;
            const vw = ctx.measureText(vTxt).width;
            ctx.fillStyle = row.vColor || textCol;
            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ctx.fillText(vTxt, cx1, midY);

            ctx.font = keyFont;
            ctx.fillStyle = mutedCol;
            ctx.textAlign = "left";
            ctx.fillText(_clipCanvasText(ctx, kTxt, Math.max(8, cwCell - vw - 2)), cx0, midY);
          }
        }
      } else {
        // Tier 4: Mini strictly-in-place back card for small/sliver tiles (ZERO neighbor spillover)
        const padX = Math.min(5, Math.max(3, Math.floor(box.w * 0.08)));
        const innerW = Math.max(8, box.w - padX * 2);
        if (box.w >= 46 && box.h >= 62) {
          const headerH = 16;
          drawHeader(headerH, padX, 9.2, false);
          const bodyTop = box.y + accentH + headerH + 2;
          const bodyH = Math.max(10, box.h - (accentH + headerH) - 4);
          const miniLines = [
            { t: fmtMoney(r.value, { compact: true }), col: textCol },
            { t: `${(r.weight || 0).toFixed(2)}%`, col: mutedCol },
            { t: fmtMoney(r.totalGain, { signed: true, compact: true }), col: r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
            { t: `${nwTr("Day")} ${fmtMoney(r.dayGainClose, { signed: true, compact: true })}`, col: r.dayGainClose >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
            { t: nwTr(r.assetClass || ""), col: mutedCol },
          ];
          const maxL = Math.min(miniLines.length, Math.max(1, Math.floor(bodyH / 11.5)));
          const lh = Math.min(15, bodyH / maxL);
          const sy = bodyTop + Math.max(0, (bodyH - lh * maxL) / 2);
          ctx.font = `700 8.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          for (let i = 0; i < maxL; i++) {
            ctx.fillStyle = miniLines[i].col;
            ctx.fillText(_clipCanvasText(ctx, miniLines[i].t, innerW), box.x + box.w / 2, sy + i * lh + lh / 2);
          }
        } else if (box.w >= 58 && box.h >= 24) {
          const cy = box.y + accentH + (box.h - accentH) / 2;
          const topY = box.h >= 34 ? (cy - 6) : cy;
          ctx.font = `700 8.8px ${CANVAS_SANS_FONT}`;
          ctx.fillStyle = textCol;
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(_clipCanvasText(ctx, String(r.symbol || ""), innerW * 0.48), box.x + padX, topY);
          ctx.font = `700 8.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
          ctx.fillStyle = mutedCol;
          ctx.textAlign = "right";
          ctx.fillText(_clipCanvasText(ctx, `${fmtMoney(r.value, { compact: true })} ↺`, innerW * 0.52), box.x + box.w - padX, topY);
          if (box.h >= 34) {
            const sub = `${fmtPct(r.totalGainPct, { decimals: 1 })} • ${fmtMoney(r.dayGainClose, { signed: true, compact: true })}`;
            ctx.fillStyle = r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
            ctx.textAlign = "center";
            ctx.fillText(_clipCanvasText(ctx, sub, innerW), box.x + box.w / 2, cy + 6.5);
          }
        } else if (box.w >= 26 && box.h >= 18) {
          const cy = box.y + accentH + (box.h - accentH) / 2;
          ctx.font = `700 8.2px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
          ctx.fillStyle = textCol;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          if (box.h >= 32) {
            ctx.fillText(_clipCanvasText(ctx, String(r.symbol || ""), innerW), box.x + box.w / 2, cy - 5.5);
            ctx.fillStyle = r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
            ctx.fillText(_clipCanvasText(ctx, fmtMoney(r.value, { compact: true }), innerW), box.x + box.w / 2, cy + 5.5);
          } else {
            ctx.fillText(_clipCanvasText(ctx, String(r.symbol || ""), innerW), box.x + box.w / 2, cy);
          }
        }
      }

      ctx.restore();

      // Crisp outer frame strictly inside the tile's own rectangle
      ctx.save();
      drawRoundRect(ctx, box.x + 0.5, box.y + 0.5, Math.max(0, box.w - 1), Math.max(0, box.h - 1), radius);
      ctx.strokeStyle = accent;
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.restore();
    },

    _toggleTileFlip(key, forceTarget = null) {
      if (!key) return;
      const now = performance.now();
      const prev = this.flipStates.get(key);
      const curProg = prev ? prev.progress : 0;
      const curTarget = prev ? prev.target : 0;
      const nextTarget = forceTarget !== null ? forceTarget : (curTarget ? 0 : 1);
      if (prev && prev.target === nextTarget && Math.abs(curProg - nextTarget) < 1e-4) return;
      this.flipStates.set(key, {
        target: nextTarget,
        progress: curProg,
        fromVal: curProg,
        startMs: now,
      });
      this._startFlipLoop();
    },

    _closeAllFlipped() {
      let any = false;
      for (const [k, st] of this.flipStates.entries()) {
        if (st.target !== 0 || st.progress > 0) {
          this._toggleTileFlip(k, 0);
          any = true;
        }
      }
      return any;
    },

    _startFlipLoop() {
      if (this._flipRaf) return;
      const durMs = 240;
      const step = (now) => {
        this._flipRaf = 0;
        let animating = false;
        for (const [k, st] of Array.from(this.flipStates.entries())) {
          const rawT = Math.min(1, Math.max(0, (now - st.startMs) / durMs));
          const ease = 1 - Math.pow(1 - rawT, 3);
          st.progress = st.fromVal + (st.target - st.fromVal) * ease;
          if (rawT < 1) {
            animating = true;
          } else {
            st.progress = st.target;
            if (st.target === 0) this.flipStates.delete(k);
          }
        }
        this.drawOverlay();
        if (animating) {
          this._flipRaf = requestAnimationFrame(step);
        }
      };
      this._flipRaf = requestAnimationFrame(step);
    },

    getDebugState() {
      const flippedKeys = [];
      const flippedDetails = {};
      for (const r of this.rects) {
        const k = this._tileKey(r);
        const st = this.flipStates.get(k);
        if (st && (st.target === 1 || st.progress > 0.5)) {
          flippedKeys.push(k);
          const rows = this._buildTileDetailRows(r);
          flippedDetails[k] = {
            symbol: r.symbol,
            accountName: r.accountName,
            rect: { x: r.x, y: r.y, w: r.w, h: r.h },
            box: this._computeBackCardBox(r),
            rows: rows.map((row) => ({ k: row.k, v: row.v })),
          };
        }
      }
      return {
        rectsCount: this.rects.length,
        hoveredIdx: this.hoveredIdx,
        maximizedKey: this.maximizedKey || null,
        maximizedRect: (this.maximizedKey && this.rects.length === 1)
          ? {
              key: this._tileKey(this.rects[0]),
              symbol: this.rects[0].symbol,
              x: this.rects[0].x,
              y: this.rects[0].y,
              w: this.rects[0].w,
              h: this.rects[0].h,
            }
          : null,
        canvasW: this.dc ? this.dc.w : 0,
        canvasH: this.dc ? this.dc.h : 0,
        flippedKeys,
        flippedDetails,
      };
    },

    init() {
      this.dc = new DualCanvas("treemap-stage", "tm-canvas-base", "tm-canvas-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        const rect = ov.getBoundingClientRect();
        this.mx = e.clientX - rect.left;
        this.my = e.clientY - rect.top;
        const prevHover = this.hoveredIdx;
        this.hoveredIdx = this._hitTestRect(this.mx, this.my);
        ov.style.cursor = this.hoveredIdx >= 0 ? "pointer" : "default";
        if (this.hoveredIdx !== prevHover) {
          this.drawOverlay();
        }
      });

      ov.addEventListener("mouseleave", () => {
        if (this.hoveredIdx !== -1) {
          this.hoveredIdx = -1;
          this.drawOverlay();
        }
      });

      ov.addEventListener("click", (e) => {
        // Ignore the 2nd click of a double-click so dblclick cleanly toggles maximize/restore
        if (typeof e.detail === "number" && e.detail >= 2) return;
        const rect = ov.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;

        // Strictly toggle ONLY the single clicked tile's own area — never flip or alter any other tile!
        const hitIdx = this._hitTestRect(cx, cy);
        if (hitIdx >= 0) {
          const key = this._tileKey(this.rects[hitIdx]);
          const prev = this.flipStates.get(key);
          this._preClickKey = key;
          this._preClickTarget = prev ? prev.target : 0;
          this._preClickAt = performance.now();
          this._toggleTileFlip(key);
        }
      });

      ov.addEventListener("dblclick", (e) => {
        e.preventDefault();
        const rect = ov.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        const hitIdx = this._hitTestRect(cx, cy);
        if (hitIdx < 0) return;
        const key = this._tileKey(this.rects[hitIdx]);

        // Restore the pre-click flip state undone/started by click #1 of the double-click
        if (this._preClickKey === key && (performance.now() - this._preClickAt) < 700) {
          if (this._preClickTarget === 0) {
            this.flipStates.delete(key);
          } else {
            this.flipStates.set(key, {
              target: 1,
              progress: 1,
              fromVal: 1,
              startMs: performance.now(),
            });
          }
        }
        this._preClickKey = "";

        if (this.maximizedKey === key) {
          this.maximizedKey = null;
        } else {
          this.maximizedKey = key;
        }
        this.hoveredIdx = -1;
        this.lastDrawKey = "";
        this.draw();
      });

      if (!this._escBound) {
        this._escBound = true;
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && APP.activeView === "holdings") {
            if (this.maximizedKey) {
              this.maximizedKey = null;
              this.lastDrawKey = "";
              this.draw();
            } else if (this.flipStates.size > 0) {
              this._closeAllFlipped();
            }
          }
        });
      }
    },

    draw() {
      if (!this.dc || APP.activeView !== "holdings") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const scopeKey = `${(APP.scope && APP.scope.kind) || "all"}|${(APP.scope && APP.scope.value) || ""}|${APP.tmAggregate ? 1 : 0}`;
      const isDark = this._isDarkTheme();
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.tmMetric}|${scopeKey}|${isDark ? 1 : 0}|${this.maximizedKey || ""}|${APP.lang || "en"}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      if (this._lastScopeKey && this._lastScopeKey !== scopeKey) {
        if (this._flipRaf) {
          cancelAnimationFrame(this._flipRaf);
          this._flipRaf = 0;
        }
        this.flipStates.clear();
        this.maximizedKey = null;
      }
      this._lastScopeKey = scopeKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const d = APP.derived;
      const src = APP.tmAggregate ? ((d && d.aggregatedPositions) || []) : ((d && d.positions) || []);
      const seenKeyCount = new Map();
      const items = src
        .filter((p) => (p.currentValue || 0) > 0)
        .map((p) => {
          const baseKey = APP.tmAggregate
            ? `agg|${String(p.symbol || "")}`
            : `pos|${String(p.accountId || p.accountName || "")}|${String(p.symbol || "")}`;
          const dupN = (seenKeyCount.get(baseKey) || 0) + 1;
          seenKeyCount.set(baseKey, dupN);
          const uniqueKey = dupN === 1 ? baseKey : `${baseKey}#${dupN}`;
          return {
            _tileKey: uniqueKey,
            symbol: p.symbol,
            description: p.description,
            accountId: p.accountId || "",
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
          };
        });

      const ctx = this.dc.bctx;
      if (!items.length) {
        this.rects = [];
        this.flipStates.clear();
        this.maximizedKey = null;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to view Holdings Map"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      const pad = 6;
      const maxItem = this.maximizedKey ? items.find((it) => it._tileKey === this.maximizedKey) : null;
      if (maxItem) {
        this.rects = [Object.assign({}, maxItem, {
          x: pad,
          y: pad,
          w: Math.max(2, this.dc.w - pad * 2),
          h: Math.max(2, this.dc.h - pad * 2),
          _isMaximized: true,
        })];
      } else {
        if (this.maximizedKey) this.maximizedKey = null;
        this.rects = squarifyLayout(items, pad, pad, this.dc.w - pad * 2, this.dc.h - pad * 2);
      }

      // Prune flip states only for tiles no longer present in current scope/mode
      const liveKeys = new Set(items.map((it) => it._tileKey));
      for (const k of Array.from(this.flipStates.keys())) {
        if (!liveKeys.has(k)) this.flipStates.delete(k);
      }

      for (const r of this.rects) {
        this._drawTileFront(ctx, r);
      }
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const ctx = this.dc.octx;
      const isDark = this._isDarkTheme();

      // 1. Subtle hover outline on non-flipped tile (NO popup window on hover!)
      if (this.hoveredIdx >= 0 && this.hoveredIdx < this.rects.length) {
        const hr = this.rects[this.hoveredIdx];
        const hk = this._tileKey(hr);
        const hst = this.flipStates.get(hk);
        if (!hst || hst.progress <= 0.01) {
          ctx.save();
          drawRoundRect(ctx, hr.x + 1.5, hr.y + 1.5, Math.max(0, hr.w - 3), Math.max(0, hr.h - 3), 4);
          ctx.strokeStyle = isDark ? "rgba(248, 250, 252, 0.85)" : "#0f172a";
          ctx.lineWidth = 2.2;
          ctx.stroke();
          ctx.restore();
        }
      }

      if (!this.flipStates.size) return;

      // 2. Render each flipped/animating tile strictly clipped inside its own tile boundary
      for (const r of this.rects) {
        const k = this._tileKey(r);
        const st = this.flipStates.get(k);
        if (!st || st.progress <= 0.001) continue;
        const rows = this._buildTileDetailRows(r);
        const box = this._computeBackCardBox(r);
        const t = Math.max(0, Math.min(1, st.progress));

        ctx.save();
        ctx.beginPath();
        ctx.rect(r.x + 0.5, r.y + 0.5, Math.max(0, r.w - 1), Math.max(0, r.h - 1));
        ctx.clip();

        // Mask the static front tile underneath on baseCanvas during flip & while flipped
        ctx.fillStyle = CANVAS_COLORS.bg || "#ffffff";
        ctx.fillRect(r.x + 0.5, r.y + 0.5, Math.max(0, r.w - 1), Math.max(0, r.h - 1));

        const cx = r.x + r.w / 2;
        const cy = r.y + r.h / 2;
        if (t < 0.5) {
          // First half of 3D horizontal flip: front tile shrinks horizontally toward center axis
          const sx = Math.max(0.02, 1 - t * 2);
          ctx.translate(cx, cy);
          ctx.scale(sx, 1);
          ctx.translate(-cx, -cy);
          this._drawTileFront(ctx, r);
        } else {
          // Second half of 3D horizontal flip: back detail face expands strictly in-place
          const sx = Math.max(0.02, (t - 0.5) * 2);
          ctx.translate(cx, cy);
          ctx.scale(sx, 1);
          ctx.translate(-cx, -cy);
          this._drawTileBack(ctx, r, box, rows);
        }
        ctx.restore();
      }
    },
  };
