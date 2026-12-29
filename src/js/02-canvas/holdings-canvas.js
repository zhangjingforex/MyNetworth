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
    flipStates: new Map(), // tileKey -> { target: 0|1, progress: 0..1, startMs, fromVal }
    _flipRaf: 0,
    _escBound: false,

    _tileKey(r) {
      if (!r) return "";
      return APP.tmAggregate ? String(r.symbol || "") : `${r.accountId || r.accountName || ""}|${r.symbol || ""}`;
    },

    _tileBgColor(r) {
      if (APP.tmMetric === "assetClass") return assetClassColor(r.assetClass);
      if (APP.tmMetric === "extChangePct") {
        return (r.hasExtQuote && Math.abs(r.extChangePct) >= 0.10) ? returnColor(r.extChangePct * 3) : "#64748b";
      }
      return returnColor(APP.tmMetric === "dayGainPct" ? r.dayGainPct : r.totalGainPct);
    },

    _buildTileDetailRows(r) {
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
        { k: "Portfolio Weight", v: `${(r.weight || 0).toFixed(2)}%` },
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
      return tipRows;
    },

    _computeBackCardBox(r, rowsCount) {
      const cw = this.dc ? this.dc.w : 600;
      const ch = this.dc ? this.dc.h : 340;
      const pad = 6;
      const minW = 248;
      const minH = 30 + rowsCount * 16 + 10;
      const rawW = Math.max(0, r.w - 3);
      const rawH = Math.max(0, r.h - 3);
      if (rawW >= minW && rawH >= minH) {
        return { x: r.x + 1.5, y: r.y + 1.5, w: rawW, h: rawH, expanded: false };
      }
      const ew = Math.min(Math.max(180, cw - pad * 2), Math.max(rawW, minW));
      const eh = Math.min(Math.max(140, ch - pad * 2), Math.max(rawH, minH));
      const ex = Math.max(pad, Math.min(cw - pad - ew, r.x + r.w / 2 - ew / 2));
      const ey = Math.max(pad, Math.min(ch - pad - eh, r.y + r.h / 2 - eh / 2));
      return { x: ex, y: ey, w: ew, h: eh, expanded: true };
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
    },

    _drawTileBack(ctx, r, box, rows) {
      const accent = this._tileBgColor(r);
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";
      const cardBg = isDark ? "#0f172a" : "#ffffff";
      const headBg = isDark ? "#1e293b" : "#f8fafc";
      const zebraBg = isDark ? "rgba(255, 255, 255, 0.035)" : "rgba(15, 23, 42, 0.028)";
      const borderCol = isDark ? "#334155" : "#cbd5e1";
      const textCol = isDark ? "#f8fafc" : "#0f172a";
      const mutedCol = isDark ? "#94a3b8" : "#475569";

      ctx.save();
      if (box.expanded) {
        ctx.shadowColor = isDark ? "rgba(0, 0, 0, 0.55)" : "rgba(15, 23, 42, 0.28)";
        ctx.shadowBlur = 18;
        ctx.shadowOffsetY = 6;
      }
      drawRoundRect(ctx, box.x, box.y, box.w, box.h, box.expanded ? 7 : 5);
      ctx.fillStyle = cardBg;
      ctx.fill();
      ctx.shadowColor = "transparent";
      ctx.clip();

      // Colored top accent bar tying flipped detail card to its tile's return/class color
      const accentH = 3;
      const headerH = 26;
      ctx.fillStyle = headBg;
      ctx.fillRect(box.x, box.y, box.w, accentH + headerH);
      ctx.fillStyle = accent;
      ctx.fillRect(box.x, box.y, box.w, accentH);

      ctx.strokeStyle = borderCol;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(box.x, box.y + accentH + headerH + 0.5);
      ctx.lineTo(box.x + box.w, box.y + accentH + headerH + 0.5);
      ctx.stroke();

      // Header: Symbol — Account Name (left) + Flip-back indicator ↺ (right)
      const padX = Math.min(12, Math.max(8, Math.round(box.w * 0.035)));
      const headMidY = box.y + accentH + headerH / 2 + 0.5;
      ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
      ctx.fillStyle = mutedCol;
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText("↺", box.x + box.w - padX, headMidY);

      const maxTitleW = Math.max(60, box.w - padX * 2 - 18);
      const rawTitle = r.accountName ? `${r.symbol} — ${r.accountName}` : String(r.symbol || "");
      ctx.font = `700 12px ${CANVAS_SANS_FONT}`;
      ctx.fillStyle = textCol;
      ctx.textAlign = "left";
      ctx.fillText(_clipCanvasText(ctx, rawTitle, maxTitleW), box.x + padX, headMidY);

      // Detail rows (exact same fields as the former popup window)
      const bodyTop = box.y + accentH + headerH + 4;
      const bodyH = Math.max(20, box.h - (accentH + headerH) - 8);
      const n = Math.max(1, rows.length);
      const lineH = Math.min(22, Math.max(13.5, bodyH / n));
      const fontSz = lineH >= 17.5 ? 11.5 : (lineH >= 15 ? 10.5 : 9.8);
      const startY = bodyTop + Math.max(0, (bodyH - lineH * n) / 2);

      for (let i = 0; i < rows.length; i++) {
        const row = rows[i];
        const ry = startY + i * lineH;
        const midY = ry + lineH / 2 + 0.5;
        if (i % 2 === 1) {
          ctx.fillStyle = zebraBg;
          ctx.fillRect(box.x + 2, ry, box.w - 4, lineH);
        }
        const kTxt = nwTr(String(row.k || ""));
        const vTxt = nwTr(String(row.v || ""));

        ctx.font = `700 ${fontSz}px ui-monospace, SFMono-Regular, Menlo, ${CANVAS_SANS_FONT}`;
        const maxValW = Math.max(64, (box.w - padX * 2) * 0.62);
        const clippedV = _clipCanvasText(ctx, vTxt, maxValW);
        const valW = ctx.measureText(clippedV).width;

        ctx.fillStyle = row.vColor || textCol;
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(clippedV, box.x + box.w - padX, midY);

        let lx = box.x + padX;
        if (row.color) {
          ctx.fillStyle = row.color;
          ctx.fillRect(lx, midY - 3.5, 7, 7);
          lx += 11;
        }
        const maxKeyW = Math.max(36, (box.x + box.w - padX - valW - 8) - lx);
        ctx.font = `600 ${fontSz}px ${CANVAS_SANS_FONT}`;
        ctx.fillStyle = mutedCol;
        ctx.textAlign = "left";
        ctx.fillText(_clipCanvasText(ctx, kTxt, maxKeyW), lx, midY);
      }

      ctx.restore();

      // Crisp outer frame
      ctx.save();
      drawRoundRect(ctx, box.x + 0.5, box.y + 0.5, Math.max(0, box.w - 1), Math.max(0, box.h - 1), box.expanded ? 7 : 5);
      ctx.strokeStyle = accent;
      ctx.lineWidth = box.expanded ? 1.8 : 1.4;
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
            box: this._computeBackCardBox(r, rows.length),
            rows: rows.map((row) => ({ k: row.k, v: row.v })),
          };
        }
      }
      return {
        rectsCount: this.rects.length,
        hoveredIdx: this.hoveredIdx,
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
        this.hoveredIdx = this.rects.findIndex((r) => this.mx >= r.x && this.mx <= r.x + r.w && this.my >= r.y && this.my <= r.y + r.h);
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
        const rect = ov.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;

        // 1. Check top-most expanded flipped cards first so clicking inside an expanded card flips it back
        const expandedEntries = [];
        for (const r of this.rects) {
          const k = this._tileKey(r);
          const st = this.flipStates.get(k);
          if (st && st.target === 1) {
            const rows = this._buildTileDetailRows(r);
            const box = this._computeBackCardBox(r, rows.length);
            if (box.expanded) expandedEntries.push({ k, r, box });
          }
        }
        for (let i = expandedEntries.length - 1; i >= 0; i--) {
          const ent = expandedEntries[i];
          if (cx >= ent.box.x && cx <= ent.box.x + ent.box.w && cy >= ent.box.y && cy <= ent.box.y + ent.box.h) {
            this._toggleTileFlip(ent.k, 0);
            return;
          }
        }

        // 2. Clicking outside an expanded small-tile card closes it cleanly
        const closedExpanded = new Set();
        for (const ent of expandedEntries) {
          this._toggleTileFlip(ent.k, 0);
          closedExpanded.add(ent.k);
        }

        // 3. Toggle flip on the clicked tile area (supports multiple in-place flipped tiles side by side)
        const hitIdx = this.rects.findIndex((r) => cx >= r.x && cx <= r.x + r.w && cy >= r.y && cy <= r.y + r.h);
        if (hitIdx >= 0) {
          const key = this._tileKey(this.rects[hitIdx]);
          if (!closedExpanded.has(key)) {
            this._toggleTileFlip(key);
          }
        }
      });

      if (!this._escBound) {
        this._escBound = true;
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && APP.activeView === "holdings" && this.flipStates.size > 0) {
            this._closeAllFlipped();
          }
        });
      }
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
        }));

      const ctx = this.dc.bctx;
      if (!items.length) {
        this.rects = [];
        this.flipStates.clear();
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to view Holdings Map"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      const pad = 6;
      this.rects = squarifyLayout(items, pad, pad, this.dc.w - pad * 2, this.dc.h - pad * 2);

      // Prune flip states for tiles no longer present in current scope/mode
      const liveKeys = new Set(this.rects.map((r) => this._tileKey(r)));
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
      const isDark = CANVAS_COLORS.bg === "#0f172a" || document.documentElement.dataset.theme === "dark";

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

      // 2. Partition flipped/animating tiles into in-place vs expanded (draw expanded on top)
      const inPlace = [];
      const expanded = [];
      for (const r of this.rects) {
        const k = this._tileKey(r);
        const st = this.flipStates.get(k);
        if (!st || st.progress <= 0.001) continue;
        const rows = this._buildTileDetailRows(r);
        const box = this._computeBackCardBox(r, rows.length);
        const item = { r, st, rows, box };
        if (box.expanded) expanded.push(item);
        else inPlace.push(item);
      }

      const drawFlippedItem = ({ r, st, rows, box }) => {
        const t = Math.max(0, Math.min(1, st.progress));
        // Mask the static front tile underneath on baseCanvas during flip & while flipped
        ctx.save();
        ctx.fillStyle = CANVAS_COLORS.bg || "#ffffff";
        ctx.fillRect(r.x + 0.5, r.y + 0.5, Math.max(0, r.w - 1), Math.max(0, r.h - 1));
        ctx.restore();

        if (t < 0.5) {
          // First half of 3D horizontal flip: front tile shrinks horizontally toward center axis
          const sx = Math.max(0.02, 1 - t * 2);
          const cx = r.x + r.w / 2;
          const cy = r.y + r.h / 2;
          ctx.save();
          ctx.translate(cx, cy);
          ctx.scale(sx, 1);
          ctx.translate(-cx, -cy);
          this._drawTileFront(ctx, r);
          ctx.restore();
        } else {
          // Second half of 3D horizontal flip: back detail face expands horizontally into place
          const u = (t - 0.5) * 2; // 0 -> 1
          const sx = Math.max(0.02, u);
          const curBox = box.expanded
            ? {
                x: (r.x + 1.5) + (box.x - (r.x + 1.5)) * u,
                y: (r.y + 1.5) + (box.y - (r.y + 1.5)) * u,
                w: Math.max(0, r.w - 3) + (box.w - Math.max(0, r.w - 3)) * u,
                h: Math.max(0, r.h - 3) + (box.h - Math.max(0, r.h - 3)) * u,
                expanded: true,
              }
            : box;
          const cx = curBox.x + curBox.w / 2;
          const cy = curBox.y + curBox.h / 2;
          ctx.save();
          ctx.translate(cx, cy);
          ctx.scale(sx, 1);
          ctx.translate(-cx, -cy);
          this._drawTileBack(ctx, r, curBox, rows);
          ctx.restore();
        }
      };

      for (const it of inPlace) drawFlippedItem(it);
      for (const it of expanded) drawFlippedItem(it);
    },
  };
