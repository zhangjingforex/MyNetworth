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
        this._ro = new ResizeObserver(() => {
          if (this._resizeRaf) return;
          this._resizeRaf = requestAnimationFrame(() => {
            this._resizeRaf = 0;
            if (this.resize()) {
              if (typeof this.onResize === "function") this.onResize();
            }
          });
        });
        this._ro.observe(this.stage);
      }
    }

    resize() {
      if (!this.stage || !this.base || !this.overlay) return false;
      const rect = this.stage.getBoundingClientRect();
      const nw = Math.max(0, Math.floor(rect.width));
      const nh = Math.max(0, Math.floor(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
      if (nw < 10 || nh < 10) return false;
      if (nw === this.w && nh === this.h && dpr === this.dpr) return false;
      this.w = nw;
      this.h = nh;
      this.dpr = dpr;
      for (const c of [this.base, this.overlay]) {
        c.width = Math.round(nw * dpr);
        c.height = Math.round(nh * dpr);
        c.style.width = `${nw}px`;
        c.style.height = `${nh}px`;
      }
      this.bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.octx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return true;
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

  function drawCanvasTooltip(ctx, anchorX, anchorY, canvasW, canvasH, title, rows) {
    const tTitle = nwTr(String(title || ""));
    const tRows = (rows || []).map((r) => ({
      k: nwTr(String(r.k || "")),
      v: nwTr(String(r.v || "")),
      color: r.color,
      vColor: r.vColor,
    }));
    ctx.save();
    const padX = 10;
    const padY = 8;
    const lineH = 16;
    ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
    let maxW = ctx.measureText(tTitle).width;
    for (const r of tRows) {
      ctx.font = `600 11.5px ${CANVAS_SANS_FONT}`;
      const kw = ctx.measureText(r.k).width;
      ctx.font = `700 11.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      const vw = ctx.measureText(r.v).width;
      maxW = Math.max(maxW, kw + vw + 26);
    }
    const boxW = Math.min(320, Math.max(150, maxW + padX * 2));
    const boxH = padY * 2 + 18 + tRows.length * lineH;

    let bx = anchorX + 14;
    if (bx + boxW > canvasW - 8) bx = anchorX - boxW - 14;
    if (bx < 8) bx = 8;
    let by = anchorY - boxH / 2;
    if (by < 8) by = 8;
    if (by + boxH > canvasH - 8) by = canvasH - boxH - 8;

    ctx.shadowColor = "rgba(15, 23, 42, 0.16)";
    ctx.shadowBlur = 14;
    ctx.shadowOffsetY = 4;
    drawRoundRect(ctx, bx, by, boxW, boxH, 7);
    ctx.fillStyle = "rgba(255, 255, 255, 0.97)";
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#cbd5e1";
    ctx.stroke();

    ctx.fillStyle = "#0f172a";
    ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(tTitle, bx + padX, by + padY);

    let cy = by + padY + 19;
    for (const r of tRows) {
      if (r.color) {
        ctx.fillStyle = r.color;
        ctx.fillRect(bx + padX, cy + 3, 7, 7);
      }
      const lx = bx + padX + (r.color ? 12 : 0);
      ctx.fillStyle = "#475569";
      ctx.font = `600 11px ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "left";
      ctx.fillText(r.k, lx, cy);

      ctx.fillStyle = r.vColor || "#0f172a";
      ctx.font = `700 11.5px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
      ctx.textAlign = "right";
      ctx.fillText(r.v, bx + boxW - padX, cy);
      cy += lineH;
    }
    ctx.restore();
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
