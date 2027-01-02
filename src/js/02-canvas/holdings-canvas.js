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
    pinnedIdx: -1,
    mx: 0,
    my: 0,
    lastPopupBox: null,
    _escBound: false,
    _lastScopeKey: "",

    _isPanelMaximized() {
      if (APP.panelWinState && APP.panelWinState["hld-map-panel"] === "maximized") return true;
      const panelEl = document.getElementById("hld-map-panel");
      return Boolean(panelEl && panelEl.classList.contains("win-maximized"));
    },

    _tooltipScale() {
      if (!this._isPanelMaximized() || !this.dc) return 1;
      const wFactor = (this.dc.w - 32) / 360;
      const hFactor = (this.dc.h - 32) / 240;
      const target = Math.min(1.7, Math.max(1.25, Math.min(wFactor * 0.72, hFactor * 0.78)));
      return Math.round(target * 100) / 100;
    },

    _isDarkTheme() {
      if (CANVAS_COLORS.bg === "#0f172a") return true;
      const dt = document.documentElement.dataset.theme;
      if (dt === "dark") return true;
      if (dt === "light") return false;
      return Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    },

    resetFlips() {
      this.hoveredIdx = -1;
      this.pinnedIdx = -1;
      this.drawOverlay();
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

    _fmtTileOpenTime(raw) {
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
    },

    _fmtTilePx(px) {
      if (!Number.isFinite(px) || px <= 0) return "--";
      const s = Number(px).toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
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
        { k: "Open Time", v: this._fmtTileOpenTime(r.openTime) },
        { k: "Open Price", v: r.openPrice > 0 ? this._fmtTilePx(r.openPrice) : "--" },
        { k: "Total P&L", v: `${fmtMoney(r.totalGain, { signed: true })} (${fmtPct(r.totalGainPct)})`, vColor: r.totalGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
        { k: basisLabel, v: basisPx > 0 ? (r.curPrice > 0 ? `${this._fmtTilePx(basisPx)} → ${this._fmtTilePx(r.curPrice)}` : this._fmtTilePx(basisPx)) : "--" },
        { k: "Today's Profit", v: `${fmtMoney(r.dayGainClose, { signed: true })} (${fmtPct(r.dayGainClosePct)})`, vColor: r.dayGainClose >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
      ];
      if (r.hasExtQuote) {
        const extLbl = r.extSession === "pre"
          ? "Pre-Market"
          : (r.extSession === "weekend"
              ? "24/7 Weekend"
              : (r.extSession === "holiday" ? "24/7 Holiday" : "After-Hours"));
        tipRows.push(
          { k: extLbl, v: `${this._fmtTilePx(r.extBasePrice || r.curPrice)} → ${this._fmtTilePx(r.extPrice)} (${fmtPct(r.extChangePct)})`, vColor: r.extChangePct >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down },
          { k: "Est. Next-Day P&L", v: fmtMoney(r.extGain, { signed: true }), vColor: r.extGain >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down }
        );
        if (r.extProxy) {
          tipRows.push({ k: "24/7 Source", v: `Hyperliquid ${r.extProxy}` });
        }
      }
      tipRows.push({ k: "Asset Class", v: r.assetClass, color: assetClassColor(r.assetClass) });
      return tipRows;
    },

    _popupTitle(r) {
      const dispAcct = r.accountName ? fmtAccountName(r.accountId, r.accountName) : "";
      return dispAcct ? `${r.symbol} — ${dispAcct}` : String(r.symbol || "");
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
              ? (r.hasExtQuote ? `${r.extSession === "pre" ? "PM" : ((r.extSession === "weekend" || r.extSession === "holiday") ? "24/7" : "AH")} ${fmtPct(r.extChangePct, { decimals: 1 })}` : "--")
              : fmtPct(r.totalGainPct, { decimals: 1 }));
        const compactValTxt = fmtMoney(r.value, { compact: true });
        const fullSub = `${compactValTxt} • ${baseMetricTxt}`;
        const subFontSize = 10.5;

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
          ctx.font = `600 ${subFontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          ctx.fillText(displayFullSub, cx, cy + 9);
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

    _activeIdx() {
      if (this.hoveredIdx >= 0 && this.hoveredIdx < this.rects.length) return this.hoveredIdx;
      if (this.pinnedIdx >= 0 && this.pinnedIdx < this.rects.length) return this.pinnedIdx;
      return -1;
    },

    getDebugState() {
      const idx = this._activeIdx();
      const r = idx >= 0 ? this.rects[idx] : null;
      return {
        rectsCount: this.rects.length,
        hoveredIdx: this.hoveredIdx,
        pinnedIdx: this.pinnedIdx,
        canvasW: this.dc ? this.dc.w : 0,
        canvasH: this.dc ? this.dc.h : 0,
        panelMaximized: this._isPanelMaximized(),
        tooltipScale: this._tooltipScale(),
        activePopup: r
          ? {
              symbol: r.symbol,
              accountName: r.accountName,
              title: this._popupTitle(r),
              rect: { x: r.x, y: r.y, w: r.w, h: r.h },
              box: this.lastPopupBox,
              rows: this._buildTileDetailRows(r).map((row) => ({ k: row.k, v: row.v })),
            }
          : null,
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
        this.hoveredIdx = this._hitTestRect(this.mx, this.my);
        if (this.hoveredIdx >= 0 && this.pinnedIdx >= 0 && this.pinnedIdx !== this.hoveredIdx) {
          this.pinnedIdx = -1;
        }
        ov.style.cursor = this.hoveredIdx >= 0 ? "pointer" : "default";
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        if (this.hoveredIdx !== -1) {
          this.hoveredIdx = -1;
          this.drawOverlay();
        }
      });

      // Touch / click support: tap a tile (especially on Android mobile) to show/toggle its pop-up window
      ov.addEventListener("click", (e) => {
        const rect = ov.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        const hitIdx = this._hitTestRect(cx, cy);
        if (hitIdx < 0) {
          if (this.pinnedIdx !== -1 || this.hoveredIdx !== -1) {
            this.pinnedIdx = -1;
            this.hoveredIdx = -1;
            this.drawOverlay();
          }
          return;
        }
        this.mx = cx;
        this.my = cy;
        if (this.pinnedIdx === hitIdx) {
          this.pinnedIdx = -1;
          this.hoveredIdx = -1;
        } else {
          this.pinnedIdx = hitIdx;
          this.hoveredIdx = hitIdx;
        }
        this.drawOverlay();
      });

      if (!this._escBound) {
        this._escBound = true;
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && APP.activeView === "holdings") {
            if (this.pinnedIdx !== -1 || this.hoveredIdx !== -1) {
              this.pinnedIdx = -1;
              this.hoveredIdx = -1;
              this.drawOverlay();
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
      const isMax = this._isPanelMaximized();
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.tmMetric}|${scopeKey}|${isDark ? 1 : 0}|${isMax ? 1 : 0}|${APP.lang || "en"}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      if (this._lastScopeKey && this._lastScopeKey !== scopeKey) {
        this.hoveredIdx = -1;
        this.pinnedIdx = -1;
      }
      this._lastScopeKey = scopeKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const d = APP.derived;
      const src = APP.tmAggregate ? ((d && d.aggregatedPositions) || []) : ((d && d.positions) || []);
      const items = src
        .filter((p) => (p.currentValue || 0) > 0)
        .map((p) => ({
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
          extSource: p.extSource || "",
          extProxy: p.extProxy || "",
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
        this.hoveredIdx = -1;
        this.pinnedIdx = -1;
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to view Holdings Map"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      const pad = 6;
      this.rects = squarifyLayout(items, pad, pad, this.dc.w - pad * 2, this.dc.h - pad * 2);
      if (this.hoveredIdx >= this.rects.length) this.hoveredIdx = -1;
      if (this.pinnedIdx >= this.rects.length) this.pinnedIdx = -1;

      for (const r of this.rects) {
        this._drawTileFront(ctx, r);
      }
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const idx = this._activeIdx();
      if (idx < 0 || idx >= this.rects.length) {
        this.lastPopupBox = null;
        return;
      }
      const r = this.rects[idx];
      const ctx = this.dc.octx;
      const isDark = this._isDarkTheme();

      // Highlight outline on active symbol tile
      ctx.save();
      drawRoundRect(ctx, r.x + 1.5, r.y + 1.5, Math.max(0, r.w - 3), Math.max(0, r.h - 3), 4);
      ctx.strokeStyle = isDark ? "rgba(248, 250, 252, 0.9)" : "#0f172a";
      ctx.lineWidth = this._isPanelMaximized() ? 3.0 : 2.4;
      ctx.stroke();
      ctx.restore();

      const tipRows = this._buildTileDetailRows(r);
      const px = this.mx > 0 ? this.mx : (r.x + r.w / 2);
      const py = this.my > 0 ? this.my : (r.y + r.h / 2);
      this.lastPopupBox = drawCanvasTooltip(
        ctx, px, py, this.dc.w, this.dc.h, this._popupTitle(r), tipRows,
        { scale: this._tooltipScale() }
      );
    },
  };
