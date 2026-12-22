  // --- 2-Layer HTML5 Canvas US Nationwide Net Worth Percentile Distribution Curve ---
  const usRankChart = {
    dc: null,
    plot: null,
    rank: null,
    symlogScale: 25000,
    yMinT: 0,
    yMaxT: 1,
    hoverPct: null,
    hoverX: 0,
    hoverY: 0,
    lastDrawKey: "",

    // Piecewise quantile ladder X-axis giving balanced visual room to median AND upper deciles (90/95/98/99%)
    X_STOPS: [
      [0, 0.00],
      [25, 0.14],
      [50, 0.30],
      [75, 0.46],
      [90, 0.62],
      [95, 0.74],
      [98, 0.85],
      [99, 0.93],
      [99.9, 1.00],
    ],

    pctToNormX(pct) {
      const p = Math.max(0, Math.min(99.9, Number(pct) || 0));
      const st = this.X_STOPS;
      for (let i = 0; i < st.length - 1; i++) {
        const [p0, x0] = st[i];
        const [p1, x1] = st[i + 1];
        if (p >= p0 && p <= p1) {
          return x0 + ((p - p0) / (p1 - p0)) * (x1 - x0);
        }
      }
      return 1;
    },

    normXToPct(nx) {
      const x = Math.max(0, Math.min(1, Number(nx) || 0));
      const st = this.X_STOPS;
      for (let i = 0; i < st.length - 1; i++) {
        const [p0, x0] = st[i];
        const [p1, x1] = st[i + 1];
        if (x >= x0 && x <= x1) {
          return p0 + ((x - x0) / (x1 - x0)) * (p1 - p0);
        }
      }
      return 99.9;
    },

    _valToSym(v) {
      const s = this.symlogScale;
      return Math.sign(v) * Math.log10(1 + Math.abs(v) / s);
    },

    valToY(v) {
      const p = this.plot;
      if (!p) return 0;
      const tv = this._valToSym(v);
      const frac = (tv - this.yMinT) / Math.max(1e-6, this.yMaxT - this.yMinT);
      return p.top + (1 - Math.max(0, Math.min(1, frac))) * p.h;
    },

    pctToX(pct) {
      const p = this.plot;
      if (!p) return 0;
      return p.left + this.pctToNormX(pct) * p.w;
    },

    init() {
      this.dc = new DualCanvas("us-rank-stage", "us-rank-canvas-base", "us-rank-canvas-overlay", () => this.draw(true));
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        if (!this.plot || !this.rank) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const p = this.plot;
        if (mx < p.left - 8 || mx > p.right + 8 || my < p.top - 10 || my > p.bottom + 10) {
          if (this.hoverPct !== null) {
            this.hoverPct = null;
            this.drawOverlay();
          }
          return;
        }
        const nx = Math.max(0, Math.min(1, (mx - p.left) / Math.max(1, p.w)));
        this.hoverPct = Math.max(1, Math.min(99.9, this.normXToPct(nx)));
        this.hoverX = mx;
        this.hoverY = my;
        this.drawOverlay();
      });

      ov.addEventListener("mouseleave", () => {
        if (this.hoverPct !== null) {
          this.hoverPct = null;
          this.drawOverlay();
        }
      });
    },

    draw(force = false) {
      if (!this.dc || APP.activeView !== "overview") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const d = APP.derived;
      const nw = d && d.kpis ? d.kpis.totalNetWorth : 0;
      const cohortKey = APP.rankAgeGroup || "all";
      const basis = APP.rankBasis || "dfa";
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${cohortKey}|${basis}|${APP.fedRev || 0}`;
      if (!force && drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;

      this.dc.clearBase();
      this.dc.clearOverlay();

      const ctx = this.dc.bctx;
      const W = this.dc.w;
      const H = this.dc.h;
      const rank = computeUsNetWorthRank(nw, cohortKey, basis);
      this.rank = rank;

      const padL = 14;
      const padR = 66;
      const padT = 22;
      const padB = 26;
      const plot = {
        left: padL,
        right: W - padR,
        top: padT,
        bottom: H - padB,
        w: Math.max(40, W - padL - padR),
        h: Math.max(40, H - padT - padB),
      };
      this.plot = plot;

      // Determine Y-range in symlog space spanning cohort curve & user's net worth
      const cohort = rank.cohort;
      const minDataV = Math.min(0, cohort.points[0][1], nw);
      const maxDataV = Math.max(cohort.points[cohort.points.length - 1][1], nw * 1.15);
      const rawMinT = this._valToSym(minDataV);
      const rawMaxT = this._valToSym(maxDataV);
      const spanT = Math.max(0.5, rawMaxT - rawMinT);
      this.yMinT = rawMinT - spanT * 0.04;
      this.yMaxT = rawMaxT + spanT * 0.08;

      // 1. Horizontal gridlines & right-axis dollar labels (public SCF scale)
      const yCandidates = [-50000, 0, 50000, 100000, 250000, 500000, 1000000, 2500000, 5000000, 15000000, 50000000, 100000000];
      const drawnY = [];
      ctx.save();
      ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const yv of yCandidates) {
        const tv = this._valToSym(yv);
        if (tv < this.yMinT + spanT * 0.02 || tv > this.yMaxT - spanT * 0.02) continue;
        const y = this.valToY(yv);
        if (drawnY.some((py) => Math.abs(py - y) < 20)) continue;
        drawnY.push(y);
        ctx.beginPath();
        ctx.moveTo(plot.left, y);
        ctx.lineTo(plot.right, y);
        ctx.strokeStyle = yv === 0 ? "#cbd5e1" : CANVAS_COLORS.grid;
        ctx.lineWidth = yv === 0 ? 1 : 0.8;
        ctx.stroke();

        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.fillText(yv === 0 ? "$0" : fmtPublicUsdCompact(yv), plot.right + 6, y);
      }
      ctx.restore();

      // 2. Vertical milestone guides & bottom percentile ticks
      const xTicks = [
        { pct: 25, lbl: "25%" },
        { pct: 50, lbl: "50%", top: "Median" },
        { pct: 75, lbl: "75%" },
        { pct: 90, lbl: "90%", top: "Top 10%" },
        { pct: 95, lbl: "95%", top: "Top 5%" },
        { pct: 98, lbl: "98%" },
        { pct: 99, lbl: "99%", top: "Top 1%" },
        { pct: 99.9, lbl: "99.9%" },
      ];
      ctx.save();
      let lastBottomX = -999;
      let lastTopX = -999;
      for (const tk of xTicks) {
        const x = this.pctToX(tk.pct);
        if (tk.top) {
          ctx.beginPath();
          ctx.setLineDash([2, 3]);
          ctx.moveTo(x, plot.top);
          ctx.lineTo(x, plot.bottom);
          ctx.strokeStyle = "#e2e8f0";
          ctx.lineWidth = 1;
          ctx.stroke();
          ctx.setLineDash([]);

          if (x - lastTopX >= 48) {
            ctx.fillStyle = "#64748b";
            ctx.font = "600 9.5px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
            ctx.textAlign = "center";
            ctx.textBaseline = "bottom";
            ctx.fillText(tk.top, x, plot.top - 5);
            lastTopX = x;
          }
        }
        if (x - lastBottomX >= 32) {
          ctx.fillStyle = CANVAS_COLORS.muted;
          ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.textAlign = "center";
          ctx.textBaseline = "top";
          ctx.fillText(tk.lbl, x, plot.bottom + 6);
          lastBottomX = x;
        }
      }
      ctx.restore();

      // 3. Cohort Mean reference line
      if (cohort.mean > 0) {
        const meanY = this.valToY(cohort.mean);
        if (meanY > plot.top + 8 && meanY < plot.bottom - 8) {
          ctx.save();
          ctx.beginPath();
          ctx.setLineDash([4, 3]);
          ctx.moveTo(plot.left, meanY);
          ctx.lineTo(plot.right, meanY);
          ctx.strokeStyle = "rgba(217, 119, 6, 0.55)";
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.setLineDash([]);

          const meanLbl = `Mean ${fmtPublicUsdCompact(cohort.mean)}`;
          ctx.font = "600 9.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          const lw = ctx.measureText(meanLbl).width + 8;
          drawRoundRect(ctx, plot.left + 4, meanY - 14, lw, 13, 3);
          ctx.fillStyle = "rgba(255, 251, 235, 0.94)";
          ctx.fill();
          ctx.fillStyle = "#b45309";
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(meanLbl, plot.left + 8, meanY - 7.5);
          ctx.restore();
        }
      }

      // 4. Sample smooth curve points across [1% .. 99.9%]
      const sampleCount = Math.min(200, Math.max(90, Math.round(plot.w / 3)));
      const curvePts = [];
      for (let i = 0; i <= sampleCount; i++) {
        const nx = i / sampleCount;
        const p = Math.max(1, Math.min(99.9, this.normXToPct(nx)));
        const v = usRankThresholdAt(cohort, p);
        curvePts.push({ p, v, x: this.pctToX(p), y: this.valToY(v) });
      }

      const userPctClamped = Math.max(1, Math.min(99.9, rank.percentile));
      const userX = this.pctToX(userPctClamped);
      const userY = this.valToY(nw);
      const zeroY = Math.min(plot.bottom, Math.max(plot.top, this.valToY(0)));

      // 5. Shaded region left of user (achieved) vs right of user (ahead)
      const drawClippedFill = (clipX0, clipX1, topCol, botCol, strokeCol, lineW) => {
        if (clipX1 <= clipX0 + 0.5) return;
        ctx.save();
        ctx.beginPath();
        ctx.rect(clipX0, plot.top - 2, clipX1 - clipX0, plot.h + 4);
        ctx.clip();

        ctx.beginPath();
        ctx.moveTo(curvePts[0].x, plot.bottom);
        for (let i = 0; i < curvePts.length; i++) ctx.lineTo(curvePts[i].x, curvePts[i].y);
        ctx.lineTo(curvePts[curvePts.length - 1].x, plot.bottom);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, plot.top, 0, plot.bottom);
        grad.addColorStop(0, topCol);
        grad.addColorStop(1, botCol);
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.beginPath();
        for (let i = 0; i < curvePts.length; i++) {
          if (i === 0) ctx.moveTo(curvePts[i].x, curvePts[i].y);
          else ctx.lineTo(curvePts[i].x, curvePts[i].y);
        }
        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = lineW;
        ctx.lineJoin = "round";
        ctx.stroke();
        ctx.restore();
      };

      drawClippedFill(plot.left, userX, "rgba(2, 132, 199, 0.25)", "rgba(2, 132, 199, 0.02)", "#0284c7", 2.3);
      drawClippedFill(userX, plot.right + 1, "rgba(148, 163, 184, 0.14)", "rgba(148, 163, 184, 0.01)", "#94a3b8", 1.7);

      // 6. Plot axes frame lines
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.axis;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(plot.left, plot.bottom);
      ctx.lineTo(plot.right, plot.bottom);
      ctx.moveTo(plot.right, plot.top);
      ctx.lineTo(plot.right, plot.bottom);
      ctx.stroke();
      ctx.restore();

      // 7. Key milestone anchor dots along curve
      for (const mp of [50, 90, 95, 99]) {
        const mv = usRankThresholdAt(cohort, mp);
        const mx = this.pctToX(mp);
        const my = this.valToY(mv);
        const achieved = rank.percentile >= mp;
        ctx.save();
        ctx.beginPath();
        ctx.arc(mx, my, 3.2, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.lineWidth = 1.8;
        ctx.strokeStyle = achieved ? "#0284c7" : "#94a3b8";
        ctx.stroke();
        ctx.restore();
      }

      // 8. User's Live Marker ("You") + vertical drop-line + smart callout badge
      ctx.save();
      ctx.beginPath();
      ctx.setLineDash([3, 3]);
      ctx.moveTo(userX, userY);
      ctx.lineTo(userX, plot.bottom);
      ctx.strokeStyle = "#0284c7";
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.setLineDash([]);

      // Glow ring + crisp marker dot
      ctx.beginPath();
      ctx.arc(userX, userY, 9.5, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(2, 132, 199, 0.18)";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(userX, userY, 5.2, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.lineWidth = 2.4;
      ctx.strokeStyle = "#0284c7";
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(userX, userY, 2.3, 0, Math.PI * 2);
      ctx.fillStyle = "#0284c7";
      ctx.fill();

      // Callout pill: "You • Top X.X%"
      const pillTxt = `You • ${rank.headline}`;
      ctx.font = "700 10.5px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
      const tw = ctx.measureText(pillTxt).width;
      const pw = tw + 14;
      const ph = 20;
      let px = userX - pw - 10;
      if (px < plot.left + 4) px = userX + 10;
      if (px + pw > plot.right - 4) px = plot.right - pw - 4;
      let py = userY - ph / 2;
      if (py < plot.top + 3) py = plot.top + 3;
      if (py + ph > plot.bottom - 3) py = plot.bottom - ph - 3;

      drawRoundRect(ctx, px, py, pw, ph, 5);
      ctx.fillStyle = "#0284c7";
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(pillTxt, px + pw / 2, py + ph / 2 + 0.5);
      ctx.restore();

      // Silence unused variable lint
      void zeroY;
      this.drawOverlay();
    },

    drawOverlay() {
      if (!this.dc || !this.plot || !this.rank) return;
      this.dc.clearOverlay();
      if (this.hoverPct === null) return;

      const ctx = this.dc.octx;
      const p = this.plot;
      const cohort = this.rank.cohort;
      const hPct = this.hoverPct;
      const hVal = usRankThresholdAt(cohort, hPct);
      const x = this.pctToX(hPct);
      const y = this.valToY(hVal);

      // Crosshair lines
      ctx.save();
      ctx.strokeStyle = CANVAS_COLORS.crosshair;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, p.top);
      ctx.lineTo(x, p.bottom);
      ctx.moveTo(p.left, y);
      ctx.lineTo(p.right, y);
      ctx.stroke();
      ctx.setLineDash([]);

      // Active dot on curve
      ctx.beginPath();
      ctx.arc(x, y, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = "#0f172a";
      ctx.fill();
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.restore();

      // Right-axis & bottom-axis crosshair pills
      drawRightAxisPill(ctx, p.right, y, this.dc.w - p.right, fmtPublicUsdCompact(hVal), "#0f172a");
      drawBottomAxisPill(ctx, x, p.bottom, this.dc.w, `${hPct >= 99 ? hPct.toFixed(2) : hPct.toFixed(1)}%`);

      const topPct = Math.max(0.01, 100 - hPct);
      const hRankNum = Math.max(1, Math.round(cohort.households * (topPct / 100)));
      const diff = this.rank.netWorth - hVal;
      const diffColor = diff >= 0 ? CANVAS_COLORS.up : CANVAS_COLORS.down;
      const rows = [
        { k: "Cutoff Net Worth", v: fmtPublicUsdCompact(hVal) },
        { k: "Est. Rank", v: `${fmtHouseholdRank(hRankNum)} of ${cohort.householdsLabel}` },
        { k: "vs Your Portfolio", v: fmtMoney(diff, { signed: true, compact: true }), vColor: diffColor },
      ];
      drawCanvasTooltip(
        ctx,
        x,
        y,
        this.dc.w,
        this.dc.h,
        `${fmtTopPctLabel(topPct)} (${fmtPercentileOrdinal(hPct)} Pct)`,
        rows
      );
    },
  };
