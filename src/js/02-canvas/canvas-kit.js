  // --- High-DPI 2-Layer HTML5 Canvas Engine Utilities (MyTradingGears standard) ---
  class DualCanvas {
    constructor(stageId, baseId, overlayId, onResize) {
      this.stage = document.getElementById(stageId);
      this.base = document.getElementById(baseId);
      this.overlay = document.getElementById(overlayId);
      this.bctx = this.base ? this.base.getContext("2d", { alpha: false }) : null;
      this.octx = this.overlay ? this.overlay.getContext("2d") : null;
      this.w = 0;
      this.h = 0;
      this.dpr = 1;
      this.onResize = onResize;

      if (this.overlay) {
        enableCanvasTouch(this.overlay);
      }
      if (this.stage && typeof ResizeObserver !== "undefined") {
        this._resizeRaf = 0;
        this._lastStageW = 0;
        this._lastStageH = 0;
        this._ro = new ResizeObserver(() => {
          if (this._resizeRaf) return;
          this._resizeRaf = requestAnimationFrame(() => {
            this._resizeRaf = 0;
            if (this.stage && this.stage.classList.contains("by-symbol-scroll")) {
              const sw = Math.max(0, Math.floor(this.stage.clientWidth));
              const sh = Math.max(0, Math.floor(this.stage.clientHeight));
              if (sw >= 10 && sh >= 10 && (sw !== this._lastStageW || sh !== this._lastStageH)) {
                this._lastStageW = sw;
                this._lastStageH = sh;
                if (typeof this.onResize === "function") this.onResize();
              }
              return;
            }
            if (this.resize()) {
              if (typeof this.onResize === "function") this.onResize();
            }
          });
        });
        this._ro.observe(this.stage);
      }
    }

    resizeTo(nw, nh) {
      if (!this.stage || !this.base || !this.overlay) return false;
      const w = Math.max(0, Math.floor(nw));
      const h = Math.max(0, Math.floor(nh));
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
      if (w < 10 || h < 10) return false;
      if (w === this.w && h === this.h && dpr === this.dpr) return false;
      this.w = w;
      this.h = h;
      this.dpr = dpr;
      this._lastStageW = Math.max(0, Math.floor(this.stage.clientWidth));
      this._lastStageH = Math.max(0, Math.floor(this.stage.clientHeight));
      for (const c of [this.base, this.overlay]) {
        c.width = Math.round(w * dpr);
        c.height = Math.round(h * dpr);
        c.style.width = `${w}px`;
        c.style.height = `${h}px`;
      }
      this.bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.octx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return true;
    }

    resize() {
      if (!this.stage || !this.base || !this.overlay) return false;
      const rect = this.stage.getBoundingClientRect();
      return this.resizeTo(rect.width, rect.height);
    }

    clearBase() {
      if (!this.bctx || !this.w || !this.h) return;
      this.bctx.fillStyle = CANVAS_COLORS.bg;
      this.bctx.fillRect(0, 0, this.w, this.h);
    }

    clearOverlay() {
      if (!this.octx || !this.w || !this.h) return;
      this.octx.clearRect(0, 0, this.w, this.h);
    }
  }

  // Universal Android/mobile touch adapter for 2-layer HTML5 canvases:
  // tap to inspect tooltip, drag horizontally to scrub crosshair, swipe vertically to scroll page naturally.
  let _activeTouchCanvas = null;
  let _docTouchClearBound = false;

  function enableCanvasTouch(overlay) {
    if (!overlay || overlay.dataset.touchBound === "1") return;
    overlay.dataset.touchBound = "1";
    overlay.style.touchAction = "pan-y";

    let startX = 0;
    let startY = 0;
    let mode = ""; // "" | "scrub" | "scroll"

    const emitMouse = (type, touch) => {
      try {
        overlay.dispatchEvent(new MouseEvent(type, {
          bubbles: true,
          cancelable: true,
          clientX: touch ? touch.clientX : 0,
          clientY: touch ? touch.clientY : 0,
        }));
      } catch (_) {}
    };

    if (!_docTouchClearBound && typeof document !== "undefined") {
      _docTouchClearBound = true;
      document.addEventListener("touchstart", (ev) => {
        if (_activeTouchCanvas && ev.target !== _activeTouchCanvas) {
          try {
            _activeTouchCanvas.dispatchEvent(new MouseEvent("mouseleave", { bubbles: false }));
          } catch (_) {}
          _activeTouchCanvas = null;
        }
      }, { passive: true });
    }

    overlay.addEventListener("touchstart", (e) => {
      if (!e.touches || e.touches.length !== 1) return;
      const t = e.touches[0];
      startX = t.clientX;
      startY = t.clientY;
      mode = "";
      if (_activeTouchCanvas && _activeTouchCanvas !== overlay) {
        try {
          _activeTouchCanvas.dispatchEvent(new MouseEvent("mouseleave", { bubbles: false }));
        } catch (_) {}
      }
      _activeTouchCanvas = overlay;
      emitMouse("mousemove", t);
    }, { passive: true });

    overlay.addEventListener("touchmove", (e) => {
      if (!e.touches || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = Math.abs(t.clientX - startX);
      const dy = Math.abs(t.clientY - startY);
      if (!mode) {
        if (dy > 10 && dy > dx * 1.25) {
          mode = "scroll";
        } else if (dx > 6 && dx >= dy * 0.8) {
          mode = "scrub";
        }
      }
      if (mode === "scrub") {
        if (e.cancelable) e.preventDefault();
        emitMouse("mousemove", t);
      }
    }, { passive: false });

    overlay.addEventListener("touchend", () => {
      if (mode === "scroll") {
        emitMouse("mouseleave", null);
        if (_activeTouchCanvas === overlay) _activeTouchCanvas = null;
      }
      mode = "";
    }, { passive: true });

    overlay.addEventListener("touchcancel", () => {
      emitMouse("mouseleave", null);
      if (_activeTouchCanvas === overlay) _activeTouchCanvas = null;
      mode = "";
    }, { passive: true });
  }

  function niceTicks(minVal, maxVal, targetCount = 5) {
    if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) return [0, 1];
    if (Math.abs(maxVal - minVal) < 1e-9) {
      const pad = Math.max(1, Math.abs(maxVal) * 0.1);
      minVal -= pad;
      maxVal += pad;
    }
    const rawStep = (maxVal - minVal) / Math.max(2, targetCount);
    const pow10 = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const frac = rawStep / pow10;
    let niceFrac = 1;
    if (frac <= 1.2) niceFrac = 1;
    else if (frac <= 2.2) niceFrac = 2;
    else if (frac <= 2.8) niceFrac = 2.5;
    else if (frac <= 5.5) niceFrac = 5;
    else niceFrac = 10;
    const step = niceFrac * pow10;
    const start = Math.ceil(minVal / step) * step;
    const out = [];
    for (let v = start; v <= maxVal + step * 1e-6 && out.length < 20; v += step) {
      out.push(+v.toFixed(6));
    }
    return out;
  }

  function drawRoundRect(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }

  const CANVAS_SANS_FONT = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Segoe UI", sans-serif';

  // Enlarged 1.5x right-axis crosshair value pill (matching MyTradingGears)
  function drawRightAxisPill(ctx, plotRight, y, axisW, label, bgColor = "#0f172a") {
    const lbl = nwTr(String(label || ""));
    ctx.save();
    ctx.font = "700 13.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    const textW = ctx.measureText(lbl).width;
    const pw = Math.max(axisW - 2, textW + 14);
    const ph = 24;
    const px = Math.min(plotRight + 2, plotRight + axisW - pw);
    const py = y - ph / 2;
    drawRoundRect(ctx, px, py, pw, ph, 4);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(lbl, px + pw / 2, y + 0.5);
    ctx.restore();
  }

  function drawBottomAxisPill(ctx, x, y, canvasW, label) {
    const lbl = nwTr(String(label || ""));
    ctx.save();
    ctx.font = `600 11px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
    const tw = ctx.measureText(lbl).width;
    const pw = tw + 14;
    const ph = 20;
    const px = Math.max(4, Math.min(canvasW - pw - 4, x - pw / 2));
    drawRoundRect(ctx, px, y + 2, pw, ph, 4);
    ctx.fillStyle = "#0f172a";
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(lbl, px + pw / 2, y + 2 + ph / 2);
    ctx.restore();
  }

  function drawCanvasTooltip(ctx, anchorX, anchorY, canvasW, canvasH, title, rows, opts) {
    const tTitle = nwTr(String(title || ""));
    const tRows = (rows || []).map((r) => ({
      k: nwTr(String(r.k || "")),
      v: nwTr(String(r.v || "")),
      color: r.color,
      vColor: r.vColor,
    }));
    ctx.save();
    const reqScale = Math.max(1, Number((opts && opts.scale) || 1));

    // Measure natural dimensions at scale = 1 first so enlarged tooltips never clip the canvas
    const basePadX = 10;
    const basePadY = 8;
    const baseLineH = 16;
    ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
    let baseMaxW = ctx.measureText(tTitle).width;
    for (const r of tRows) {
      ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
      const kw = ctx.measureText(r.k).width + (r.color ? 12 : 0);
      ctx.font = `700 11.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      const vw = ctx.measureText(r.v).width;
      baseMaxW = Math.max(baseMaxW, kw + vw + 26);
    }
    const baseTitleGap = reqScale > 1.15 ? 21 : 19;
    const baseBoxH = basePadY * 2 + baseTitleGap + tRows.length * baseLineH;

    let sc = reqScale;
    if (sc > 1) {
      const fitW = Math.max(1, (canvasW - 16) / Math.max(1, baseMaxW + basePadX * 2));
      const fitH = Math.max(1, (canvasH - 16) / Math.max(1, baseBoxH));
      sc = Math.max(1, Math.min(reqScale, fitW, fitH));
    }

    const padX = Math.round(10 * sc);
    const padY = Math.round(8 * sc);
    const lineH = Math.round(16 * sc);
    const titleSize = +(12 * sc).toFixed(1);
    const keySize = +(11 * sc).toFixed(1);
    const valSize = +(11.5 * sc).toFixed(1);
    const titleGap = Math.round((sc > 1.15 ? 21 : 19) * sc);
    const swatchSz = Math.round(7 * sc);
    const swatchOffY = Math.round(3 * sc);
    const swatchGap = Math.round(12 * sc);
    const colGap = Math.round(26 * sc);
    const radius = Math.round(7 * sc);
    const anchorOff = Math.round(14 * sc);

    ctx.font = `700 ${titleSize}px ${CANVAS_SANS_FONT}`;
    let maxW = ctx.measureText(tTitle).width;
    for (const r of tRows) {
      ctx.font = `600 ${keySize}px ${CANVAS_SANS_FONT}`;
      const kw = ctx.measureText(r.k).width + (r.color ? swatchGap : 0);
      ctx.font = `700 ${valSize}px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      const vw = ctx.measureText(r.v).width;
      maxW = Math.max(maxW, kw + vw + colGap);
    }
    const maxBoxW = Math.min(Math.round(360 * sc), Math.max(150, canvasW - 16));
    const boxW = Math.min(maxBoxW, Math.max(Math.round(150 * sc), Math.ceil(maxW + padX * 2)));
    const boxH = padY * 2 + titleGap + tRows.length * lineH;

    let bx = anchorX + anchorOff;
    if (bx + boxW > canvasW - 8) bx = anchorX - boxW - anchorOff;
    if (bx < 8) bx = 8;
    let by = anchorY - boxH / 2;
    if (by + boxH > canvasH - 8) by = canvasH - boxH - 8;
    if (by < 8) by = 8;

    ctx.shadowColor = "rgba(15, 23, 42, 0.16)";
    ctx.shadowBlur = Math.round(14 * sc);
    ctx.shadowOffsetY = Math.round(4 * sc);
    drawRoundRect(ctx, bx, by, boxW, boxH, radius);
    ctx.fillStyle = "rgba(255, 255, 255, 0.97)";
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.lineWidth = sc > 1.2 ? 1.25 : 1;
    ctx.strokeStyle = "#cbd5e1";
    ctx.stroke();

    ctx.fillStyle = "#0f172a";
    ctx.font = `700 ${titleSize}px ${CANVAS_SANS_FONT}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(tTitle, bx + padX, by + padY);

    if (sc > 1.15) {
      ctx.beginPath();
      ctx.moveTo(bx + padX, by + padY + titleGap - Math.round(4.5 * sc));
      ctx.lineTo(bx + boxW - padX, by + padY + titleGap - Math.round(4.5 * sc));
      ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    let cy = by + padY + titleGap;
    for (const r of tRows) {
      if (r.color) {
        ctx.fillStyle = r.color;
        ctx.fillRect(bx + padX, cy + swatchOffY, swatchSz, swatchSz);
      }
      const lx = bx + padX + (r.color ? swatchGap : 0);
      ctx.fillStyle = "#475569";
      ctx.font = `600 ${keySize}px ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "left";
      ctx.fillText(r.k, lx, cy);

      ctx.fillStyle = r.vColor || "#0f172a";
      ctx.font = `700 ${valSize}px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "right";
      ctx.fillText(r.v, bx + boxW - padX, cy);
      cy += lineH;
    }
    ctx.restore();
    return { x: bx, y: by, w: boxW, h: boxH, scale: +(sc.toFixed(2)) };
  }

  // Return evenly sampled indices preserving first & last point for constant-time Canvas plotting on large histories
  function samplePlotIndices(len, maxPts) {
    const out = [];
    if (len <= 0) return out;
    if (len <= maxPts || maxPts < 4) {
      for (let i = 0; i < len; i++) out.push(i);
      return out;
    }
    const step = (len - 1) / (maxPts - 1);
    let last = -1;
    for (let k = 0; k < maxPts; k++) {
      const idx = Math.round(k * step);
      if (idx !== last) { out.push(idx); last = idx; }
    }
    if (out[out.length - 1] !== len - 1) out.push(len - 1);
    return out;
  }

  function drawMiniSparkline(canvas, values, color = "#0284c7") {
    if (!canvas || !values || values.length < 2) return;
    // Downsample very long daily histories (e.g. 2018-2026 Empower CSV) to keep sparklines crisp & fast
    let pts = values;
    if (values.length > 96) {
      pts = [];
      const step = (values.length - 1) / 95;
      for (let i = 0; i < 96; i++) pts.push(values[Math.round(i * step)]);
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = 64;
    const h = 18;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    let mn = Infinity, mx = -Infinity;
    for (const v of pts) { if (v < mn) mn = v; if (v > mx) mx = v; }
    const span = Math.max(1e-6, mx - mn);
    ctx.beginPath();
    for (let i = 0; i < pts.length; i++) {
      const x = 2 + (i / (pts.length - 1)) * (w - 4);
      const y = h - 2.5 - ((pts[i] - mn) / span) * (h - 5);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.stroke();
  }

  // --- Universal High-DPI Chart & Diagram PNG Snapshot Exporter (All 11 Canvases, Desktop + Android) ---
  const CHART_SNAPSHOT_SPECS = {
    networth: {
      slug: "net-worth",
      title: "Net Worth",
      panelId: "ov-nw-panel",
      baseId: "nw-canvas-base",
      overlayId: "nw-canvas-overlay",
      modeSel: "#nw-mode-group .seg-btn.active",
      legendBarId: "nw-legend-bar",
      showTimeframe: true,
    },
    allocation: {
      slug: "asset-allocation",
      title: "Asset Allocation",
      panelId: "ov-alloc-panel",
      baseId: "donut-canvas-base",
      overlayId: "donut-canvas-overlay",
      modeSel: "#alloc-dim-group .seg-btn.active",
      sideLegendId: "alloc-legend",
      showTimeframe: false,
    },
    "us-rank": {
      slug: "us-net-worth-rank",
      title: "US Nationwide Net Worth Rank",
      panelId: "us-rank-panel",
      baseId: "us-rank-canvas-base",
      overlayId: "us-rank-canvas-overlay",
      modeSel: "#us-rank-basis-group .seg-btn.active",
      selectId: "us-rank-age-sel",
      usRankSummary: true,
      showTimeframe: false,
    },
    flow: {
      slug: "wealth-flow",
      title: "Accounts & Wealth Flow",
      panelId: "view-flow",
      baseId: "flow-canvas-base",
      overlayId: "flow-canvas-overlay",
      modeSel: "#flow-mode-group .seg-btn.active",
      showTimeframe: false,
    },
    "holdings-map": {
      slug: "holdings-map",
      title: "Holdings Map",
      panelId: "hld-map-panel",
      baseId: "tm-canvas-base",
      overlayId: "tm-canvas-overlay",
      modeSel: "#tm-color-group .seg-btn.active",
      showTimeframe: false,
    },
    trading: {
      slug: "trading-pnl",
      title: "Realized P&L & Trading Performance",
      panelId: "tr-chart-panel",
      baseId: "tr-canvas-base",
      overlayId: "tr-canvas-overlay",
      modeSel: "#tr-chart-mode .seg-btn.active",
      statsStripId: "trading-stats-strip",
      showTimeframe: true,
    },
    cashflow: {
      slug: "cash-flow",
      title: "Cash Flow & Passive Income",
      panelId: "cf-chart-panel",
      baseId: "cf-canvas-base",
      overlayId: "cf-canvas-overlay",
      modeSel: "#cf-mode-group .seg-btn.active",
      statsStripId: "cf-summary-strip",
      showTimeframe: true,
    },
    spending: {
      slug: "spending-income",
      title: "Spending & Income",
      panelId: "sp-chart-panel",
      baseId: "spend-canvas-base",
      overlayId: "spend-canvas-overlay",
      modeSel: "#spend-mode-group .seg-btn.active",
      statsStripId: "spend-summary-strip",
      showTimeframe: true,
    },
    "spending-donut": {
      slug: "spending-by-category",
      title: "Spending by Category",
      panelId: "sp-donut-card",
      baseId: "spend-donut-base",
      overlayId: "spend-donut-overlay",
      sideLegendId: "spend-cat-legend",
      showTimeframe: true,
    },
    "fixed-assets": {
      slug: "fixed-assets",
      title: "Fixed Asset Value History",
      panelId: "fa-chart-panel",
      baseId: "assets-canvas-base",
      overlayId: "assets-canvas-overlay",
      modeSel: "#fa-chart-mode .seg-btn.active",
      showTimeframe: false,
    },
    retirement: {
      slug: "retirement-projection",
      title: "Net Worth Projection",
      panelId: "ret-chart-panel",
      baseId: "ret-canvas-base",
      overlayId: "ret-canvas-overlay",
      modeSel: "#ret-chart-mode .seg-btn.active",
      extraModeSel: "#ret-dollars-mode .seg-btn.active",
      legendBarId: "ret-legend-bar",
      showTimeframe: false,
    },
  };

  function _slugifySnapPart(raw) {
    return String(raw || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 32);
  }

  function _collectSnapLegendStrip(spec) {
    const items = [];
    if (spec.legendBarId) {
      const bar = document.getElementById(spec.legendBarId);
      if (bar) {
        bar.querySelectorAll(".legend-item").forEach((node) => {
          const dot = node.querySelector(".legend-dot, .legend-swatch");
          const color = dot ? (dot.style.background || dot.style.backgroundColor || getComputedStyle(dot).backgroundColor) : "";
          const text = String(node.textContent || "").replace(/\s+/g, " ").trim();
          if (text) items.push({ color, text });
        });
      }
    }
    if (spec.statsStripId) {
      const strip = document.getElementById(spec.statsStripId);
      if (strip) {
        strip.querySelectorAll(".mini-stat").forEach((node) => {
          const k = String((node.querySelector(".mini-stat-k") || {}).textContent || "").trim();
          const vEl = node.querySelector(".mini-stat-v");
          const v = String((vEl || {}).textContent || "").trim();
          const cls = vEl ? vEl.className : "";
          const vColor = cls.includes("pos") ? CANVAS_COLORS.up : (cls.includes("neg") ? CANVAS_COLORS.down : "");
          if (k || v) items.push({ k, v, vColor });
        });
      }
    }
    if (spec.usRankSummary) {
      const topLbl = String((document.getElementById("us-rank-top-label") || {}).textContent || "").trim();
      const pctVal = String((document.getElementById("us-rank-pct-val") || {}).textContent || "").trim();
      const rankNum = String((document.getElementById("us-rank-rank-num") || {}).textContent || "").trim();
      const medVal = String((document.getElementById("us-rank-med-val") || {}).textContent || "").trim();
      const meanVal = String((document.getElementById("us-rank-mean-val") || {}).textContent || "").trim();
      if (topLbl && topLbl !== "--") items.push({ k: nwTr("Rank"), v: `${topLbl}${pctVal && pctVal !== "--" ? ` (${pctVal})` : ""}`, vColor: CANVAS_COLORS.accent });
      if (rankNum && rankNum !== "--") items.push({ text: rankNum });
      if (medVal && medVal !== "--") items.push({ k: nwTr("Median"), v: medVal });
      if (meanVal && meanVal !== "--") items.push({ k: nwTr("Mean"), v: meanVal });
    }
    return items;
  }

  function _collectSnapSideLegend(spec) {
    if (!spec.sideLegendId) return [];
    const host = document.getElementById(spec.sideLegendId);
    if (!host) return [];
    const rows = [];
    host.querySelectorAll(".alloc-row").forEach((row) => {
      const dot = row.querySelector(".alloc-dot");
      const name = String((row.querySelector(".alloc-name") || {}).textContent || "").trim();
      const val = String((row.querySelector(".alloc-val") || {}).textContent || "").trim();
      const pct = String((row.querySelector(".alloc-pct") || {}).textContent || "").trim();
      const color = dot ? (dot.style.background || dot.style.backgroundColor || getComputedStyle(dot).backgroundColor) : CANVAS_COLORS.accent;
      if (name) rows.push({ color, name, val, pct });
    });
    return rows;
  }

  function _clipCanvasText(ctx, text, maxW) {
    const s = String(text || "");
    if (ctx.measureText(s).width <= maxW) return s;
    let out = s;
    while (out.length > 1 && ctx.measureText(`${out}…`).width > maxW) {
      out = out.slice(0, -1);
    }
    return `${out}…`;
  }

  function renderChartSnapshot(chartKey) {
    const spec = CHART_SNAPSHOT_SPECS[chartKey];
    if (!spec) throw new Error(`Unknown chart snapshot key: ${chartKey}`);
    const panelEl = document.getElementById(spec.panelId);
    if (panelEl && panelEl.classList.contains("win-minimized")) {
      throw new Error(nwTr("Expand chart to save snapshot"));
    }
    const baseCv = document.getElementById(spec.baseId);
    const overCv = spec.overlayId ? document.getElementById(spec.overlayId) : null;
    if (!baseCv || baseCv.width < 10 || baseCv.height < 10) {
      throw new Error(nwTr("No chart data to save yet"));
    }

    const baseRect = baseCv.getBoundingClientRect();
    const chartW = Math.max(240, Math.round(baseRect.width || (baseCv.width / Math.max(1, window.devicePixelRatio || 1))));
    const chartH = Math.max(160, Math.round(baseRect.height || (baseCv.height / Math.max(1, window.devicePixelRatio || 1))));
    const scale = Math.max(2, Math.min(window.devicePixelRatio || 2, 2.5));

    const sideRows = _collectSnapSideLegend(spec);
    const hasSideLegend = sideRows.length > 0;
    const sideW = hasSideLegend ? 248 : 0;
    const stripItems = _collectSnapLegendStrip(spec);
    const hasStrip = stripItems.length > 0;

    const outerPad = 16;
    const headerH = 44;
    const stripH = hasStrip ? 30 : 0;
    const footerH = 26;
    const bodyPad = 10;
    const minSideH = hasSideLegend ? Math.min(460, Math.max(chartH, sideRows.length * 22 + 16)) : chartH;
    const contentH = Math.max(chartH, minSideH);
    const cardW = Math.max(480, chartW + sideW + bodyPad * 2 + (hasSideLegend ? 12 : 0));
    const cardH = headerH + stripH + contentH + bodyPad * 2 + footerH;
    const totalW = cardW + outerPad * 2;
    const totalH = cardH + outerPad * 2;
    const effScale = Math.max(1, Math.min(scale, 12000 / Math.max(1, totalH)));

    const outCv = document.createElement("canvas");
    outCv.width = Math.round(totalW * effScale);
    outCv.height = Math.round(totalH * effScale);
    const ctx = outCv.getContext("2d");
    ctx.setTransform(effScale, 0, 0, effScale, 0, 0);

    const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
    const outerBg = isDark ? "#0b1120" : "#f1f5f9";
    const cardBg = CANVAS_COLORS.bg || "#ffffff";
    const headerBg = CANVAS_COLORS.surface || (isDark ? "#1e293b" : "#f8fafc");
    const borderCol = CANVAS_COLORS.border || (isDark ? "#334155" : "#e2e8f0");
    const textCol = CANVAS_COLORS.text || (isDark ? "#f8fafc" : "#0f172a");
    const mutedCol = CANVAS_COLORS.muted || (isDark ? "#94a3b8" : "#64748b");

    // 1. Outer backdrop + rounded framed card
    ctx.fillStyle = outerBg;
    ctx.fillRect(0, 0, totalW, totalH);

    ctx.save();
    drawRoundRect(ctx, outerPad, outerPad, cardW, cardH, 10);
    ctx.fillStyle = cardBg;
    ctx.fill();
    ctx.clip();

    // 2. Header bar (Title + Active Mode badge + Scope / Timeframe / Date)
    ctx.fillStyle = headerBg;
    ctx.fillRect(outerPad, outerPad, cardW, headerH);
    ctx.strokeStyle = borderCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(outerPad, outerPad + headerH + 0.5);
    ctx.lineTo(outerPad + cardW, outerPad + headerH + 0.5);
    ctx.stroke();

    const titleEl = panelEl ? panelEl.querySelector(".panel-title") : null;
    const titleTxt = String((titleEl && titleEl.textContent) || nwTr(spec.title)).trim();
    const modeParts = [];
    if (spec.modeSel) {
      const mEl = document.querySelector(spec.modeSel);
      if (mEl && mEl.textContent.trim()) modeParts.push(mEl.textContent.trim());
    }
    if (spec.extraModeSel) {
      const emEl = document.querySelector(spec.extraModeSel);
      if (emEl && emEl.textContent.trim()) modeParts.push(emEl.textContent.trim());
    }
    if (spec.selectId) {
      const selEl = document.getElementById(spec.selectId);
      if (selEl && selEl.selectedOptions && selEl.selectedOptions[0]) {
        modeParts.push(selEl.selectedOptions[0].textContent.trim());
      }
    }
    const modeTxt = modeParts.join(" • ");

    let scopeLabel = fmtScopeLabel(APP.scope);
    let tfLabel = (spec.showTimeframe && APP.timeframe) ? APP.timeframe : "";
    if (chartKey === "networth" && typeof nwChart !== "undefined" && nwChart && typeof nwChart.getActiveData === "function") {
      const nwd = nwChart.getActiveData();
      if (nwd) {
        if (nwd.isCustomAccounts && nwd.scopeLabel) scopeLabel = nwTr(nwd.scopeLabel);
        if (nwd.isCustomPeriod && nwd.periodLabel) tfLabel = nwTr(nwd.periodLabel);
      }
    }
    const metaParts = [scopeLabel];
    if (tfLabel) metaParts.push(tfLabel);
    const asOfDate = (APP.derived && APP.derived.kpis && APP.derived.kpis.asOf && APP.derived.kpis.asOf !== "--")
      ? APP.derived.kpis.asOf
      : todayIso();
    metaParts.push(asOfDate);
    const metaTxt = metaParts.join("  •  ");

    ctx.font = `600 11.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
    const metaW = ctx.measureText(metaTxt).width;
    ctx.fillStyle = mutedCol;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(metaTxt, outerPad + cardW - 14, outerPad + headerH / 2 + 0.5);

    const leftMaxW = Math.max(140, cardW - metaW - 36);
    ctx.font = `700 14.5px ${CANVAS_SANS_FONT}`;
    const clippedTitle = _clipCanvasText(ctx, titleTxt, leftMaxW);
    const titleW = ctx.measureText(clippedTitle).width;
    ctx.fillStyle = textCol;
    ctx.textAlign = "left";
    ctx.fillText(clippedTitle, outerPad + 14, outerPad + headerH / 2 + 0.5);

    if (modeTxt) {
      const pillX = outerPad + 14 + titleW + 10;
      const availPillW = (outerPad + cardW - 14 - metaW - 12) - pillX;
      if (availPillW >= 54) {
        ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
        const pillText = _clipCanvasText(ctx, modeTxt, availPillW - 14);
        const pillW = ctx.measureText(pillText).width + 14;
        const pillH = 21;
        const pillY = outerPad + (headerH - pillH) / 2;
        drawRoundRect(ctx, pillX, pillY, pillW, pillH, 999);
        ctx.fillStyle = isDark ? "rgba(56, 189, 248, 0.16)" : "rgba(2, 132, 199, 0.10)";
        ctx.fill();
        ctx.strokeStyle = isDark ? "rgba(56, 189, 248, 0.35)" : "rgba(2, 132, 199, 0.28)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = CANVAS_COLORS.accent || "#0284c7";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(pillText, pillX + 7, pillY + pillH / 2 + 0.5);
      }
    }

    // 3. Optional horizontal legend / summary stats strip
    let curY = outerPad + headerH;
    if (hasStrip) {
      ctx.fillStyle = cardBg;
      ctx.fillRect(outerPad, curY, cardW, stripH);
      ctx.strokeStyle = borderCol;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(outerPad, curY + stripH + 0.5);
      ctx.lineTo(outerPad + cardW, curY + stripH + 0.5);
      ctx.stroke();

      let sx = outerPad + 14;
      const sy = curY + stripH / 2 + 0.5;
      const maxX = outerPad + cardW - 14;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const it of stripItems) {
        if (sx >= maxX - 30) break;
        if (it.k !== undefined || it.v !== undefined) {
          ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
          const kw = it.k ? ctx.measureText(it.k).width : 0;
          ctx.font = `700 11px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
          const vw = it.v ? ctx.measureText(it.v).width : 0;
          const itemW = kw + (kw && vw ? 5 : 0) + vw;
          if (sx + itemW > maxX) break;
          if (it.k) {
            ctx.fillStyle = mutedCol;
            ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
            ctx.fillText(it.k, sx, sy);
            sx += kw + 5;
          }
          if (it.v) {
            ctx.fillStyle = it.vColor || textCol;
            ctx.font = `700 11px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
            ctx.fillText(it.v, sx, sy);
            sx += vw;
          }
          sx += 16;
        } else if (it.text) {
          ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
          const dotW = it.color ? 12 : 0;
          const tw = ctx.measureText(it.text).width;
          if (sx + dotW + tw > maxX) break;
          if (it.color) {
            ctx.fillStyle = it.color;
            ctx.beginPath();
            ctx.arc(sx + 4, sy, 3.8, 0, Math.PI * 2);
            ctx.fill();
            sx += 12;
          }
          ctx.fillStyle = textCol;
          ctx.fillText(it.text, sx, sy);
          sx += tw + 14;
        }
      }
      curY += stripH;
    }

    // 4. Composite base + overlay canvases cleanly
    const drawX = outerPad + bodyPad;
    const drawY = curY + bodyPad + Math.max(0, Math.floor((contentH - chartH) / 2));
    ctx.drawImage(baseCv, 0, 0, baseCv.width, baseCv.height, drawX, drawY, chartW, chartH);
    if (overCv && overCv.width > 0 && overCv.height > 0) {
      ctx.drawImage(overCv, 0, 0, overCv.width, overCv.height, drawX, drawY, chartW, chartH);
    }

    // 5. Optional Side Legend for Donut Charts (Allocation & Spending by Category)
    if (hasSideLegend) {
      const lx = drawX + chartW + 12;
      const lyTop = curY + bodyPad + 6;
      const maxRows = Math.max(1, Math.floor((contentH - 12) / 22));
      const shown = sideRows.slice(0, maxRows);
      ctx.strokeStyle = borderCol;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(lx - 6, curY + bodyPad + 4);
      ctx.lineTo(lx - 6, curY + bodyPad + contentH - 4);
      ctx.stroke();

      let ry = lyTop + 9;
      for (const row of shown) {
        ctx.fillStyle = row.color || CANVAS_COLORS.accent;
        ctx.beginPath();
        ctx.arc(lx + 6, ry, 4.2, 0, Math.PI * 2);
        ctx.fill();

        ctx.font = `700 11px ui-monospace, SFMono-Regular, Menlo, monospace`;
        ctx.fillStyle = textCol;
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        const pctX = lx + sideW - 6;
        ctx.fillText(row.pct, pctX, ry);
        const pctW = ctx.measureText(row.pct).width;

        ctx.font = `600 11px ui-monospace, SFMono-Regular, Menlo, monospace`;
        ctx.fillStyle = mutedCol;
        const valX = pctX - pctW - 8;
        ctx.fillText(row.val, valX, ry);
        const valW = ctx.measureText(row.val).width;

        const nameMaxW = Math.max(40, (valX - valW - 8) - (lx + 16));
        ctx.font = `600 11.5px ${CANVAS_SANS_FONT}`;
        ctx.fillStyle = textCol;
        ctx.textAlign = "left";
        ctx.fillText(_clipCanvasText(ctx, row.name, nameMaxW), lx + 16, ry);
        ry += 22;
      }
    }

    // 6. Subtle footer watermark
    const footY = outerPad + cardH - footerH;
    ctx.fillStyle = headerBg;
    ctx.fillRect(outerPad, footY, cardW, footerH);
    ctx.strokeStyle = borderCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(outerPad, footY + 0.5);
    ctx.lineTo(outerPad + cardW, footY + 0.5);
    ctx.stroke();

    const privTag = APP.privacyMode ? `  •  ${nwTr("Privacy Mode")}` : "";
    ctx.font = `600 10.5px ${CANVAS_SANS_FONT}`;
    ctx.fillStyle = mutedCol;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(`MyNetWorth${privTag}`, outerPad + 14, footY + footerH / 2 + 0.5);

    const nowD = new Date();
    const stamp = `${nowD.getFullYear()}-${String(nowD.getMonth() + 1).padStart(2, "0")}-${String(nowD.getDate()).padStart(2, "0")} ${String(nowD.getHours()).padStart(2, "0")}:${String(nowD.getMinutes()).padStart(2, "0")}`;
    ctx.font = `600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace`;
    ctx.textAlign = "right";
    ctx.fillText(stamp, outerPad + cardW - 14, footY + footerH / 2 + 0.5);
    ctx.restore();

    // Card outer border
    drawRoundRect(ctx, outerPad + 0.5, outerPad + 0.5, cardW - 1, cardH - 1, 10);
    ctx.strokeStyle = borderCol;
    ctx.lineWidth = 1;
    ctx.stroke();

    const modeSlug = _slugifySnapPart(modeParts[0] || (spec.showTimeframe ? APP.timeframe : ""));
    const filename = `mynetworth_${spec.slug}${modeSlug ? `_${modeSlug}` : ""}_${asOfDate}.png`;
    return {
      filename,
      width: outCv.width,
      height: outCv.height,
      canvas: outCv,
      dataUrl: outCv.toDataURL("image/png"),
    };
  }

  function saveChartSnapshot(chartKey) {
    try {
      const snap = renderChartSnapshot(chartKey);
      if (window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
        const b64 = snap.dataUrl.replace(/^data:image\/png;base64,/, "");
        window.MyNetWorthAndroid.saveFile(snap.filename, "image/png", b64, true);
        showToast(`Saved snapshot: ${snap.filename}`, "ok", 3200);
        return snap;
      }
      const triggerDownload = (href, revokeAfter) => {
        const a = document.createElement("a");
        a.href = href;
        a.download = snap.filename;
        a.style.display = "none";
        document.body.appendChild(a);
        a.click();
        a.remove();
        if (revokeAfter) setTimeout(() => URL.revokeObjectURL(href), 1500);
      };
      if (typeof snap.canvas.toBlob === "function") {
        snap.canvas.toBlob((blob) => {
          if (blob) {
            triggerDownload(URL.createObjectURL(blob), true);
          } else {
            triggerDownload(snap.dataUrl, false);
          }
        }, "image/png");
      } else {
        triggerDownload(snap.dataUrl, false);
      }
      showToast(`Saved snapshot: ${snap.filename}`, "ok", 3200);
      return snap;
    } catch (err) {
      showToast(err && err.message ? err.message : "Failed to save chart snapshot", "err", 3600);
      return null;
    }
  }

  function initChartSnapshots() {
    document.querySelectorAll("[data-snap-chart]").forEach((btn) => {
      if (btn.dataset.snapBound === "1") return;
      btn.dataset.snapBound = "1";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const key = btn.dataset.snapChart;
        if (key) saveChartSnapshot(key);
      });
    });
  }
