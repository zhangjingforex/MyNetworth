  // --- 2-Layer Interactive HTML5 Canvas Wealth Flow Sankey & Account-Asset Network Graph ---
  const flowCanvas = {
    dc: null,
    sankeyLayout: null, // { nodes: Map, links: [], colLabels: [] }
    netState: null,     // { nodes: [], edges: [], nodeMap: Map }
    customNetPos: new Map(), // user-dragged node positions
    hoveredNodeId: null,
    hoveredLinkIdx: -1,
    draggingNode: null,
    mouseX: 0,
    mouseY: 0,

    init() {
      this.dc = new DualCanvas("flow-stage", "flow-canvas-base", "flow-canvas-overlay", () => this.draw());
      const ov = this.dc.overlay;
      if (!ov) return;

      ov.addEventListener("mousemove", (e) => {
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        this.mouseX = mx;
        this.mouseY = my;

        if (this.draggingNode && APP.flowMode === "network") {
          const pad = 28;
          this.draggingNode.x = Math.max(pad, Math.min(this.dc.w - pad, mx));
          this.draggingNode.y = Math.max(pad, Math.min(this.dc.h - pad, my));
          this.customNetPos.set(this.draggingNode.id, { x: this.draggingNode.x, y: this.draggingNode.y });
          this._renderNetworkBase();
          this.drawOverlay();
          return;
        }

        this._hitTest(mx, my);
        ov.style.cursor = this.hoveredNodeId ? (APP.flowMode === "network" ? "grab" : "pointer") : "default";
        this.drawOverlay();
      });

      ov.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        const rect = ov.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        this._hitTest(mx, my);
        if (APP.flowMode === "network" && this.hoveredNodeId && this.netState) {
          const n = this.netState.nodeMap.get(this.hoveredNodeId);
          if (n) {
            this.draggingNode = n;
            ov.style.cursor = "grabbing";
          }
        }
      });

      window.addEventListener("mouseup", () => {
        if (this.draggingNode) {
          this.draggingNode = null;
          if (this.dc && this.dc.overlay) this.dc.overlay.style.cursor = "default";
        }
      });

      ov.addEventListener("click", () => {
        if (!this.hoveredNodeId) return;
        // Click an account, institution, or tax-bucket node to focus/toggle scope
        if (this.hoveredNodeId.startsWith("acct:")) {
          const aid = this.hoveredNodeId.slice(5);
          const acct = APP.derived && APP.derived.accountById[aid];
          if (acct) {
            if (APP.scope.kind === "account" && APP.scope.value === aid) {
              setScope("all", "all", "All Accounts");
            } else {
              setScope("account", aid, acct.name);
            }
          }
        } else if (this.hoveredNodeId.startsWith("inst:")) {
          const inst = this.hoveredNodeId.slice(5);
          if (APP.scope.kind === "institution" && APP.scope.value === inst) {
            setScope("all", "all", "All Accounts");
          } else {
            setScope("institution", inst, inst);
          }
        } else if (this.hoveredNodeId.startsWith("bk:")) {
          const bk = this.hoveredNodeId.slice(3);
          const meta = TAX_BUCKET_META[bk] || TAX_BUCKET_META.other;
          if (APP.scope.kind === "bucket" && APP.scope.value === bk) {
            setScope("all", "all", "All Accounts");
          } else {
            setScope("bucket", bk, meta.short);
          }
        }
      });

      ov.addEventListener("mouseleave", () => {
        this.hoveredNodeId = null;
        this.hoveredLinkIdx = -1;
        this.drawOverlay();
      });

      const resetBtn = document.getElementById("flow-reset-btn");
      if (resetBtn) {
        resetBtn.addEventListener("click", () => {
          this.customNetPos.clear();
          this.lastDrawKey = "";
          if (APP.scope.kind !== "all") setScope("all", "all", "All Accounts");
          else this.draw();
        });
      }
    },

    draw() {
      if (!this.dc || APP.activeView !== "flow") return;
      this.dc.resize();
      if (!this.dc.w || !this.dc.h) return;
      const drawKey = `${this.dc.w}|${this.dc.h}|${this.dc.dpr}|${APP.derivedVersion}|${APP.privacyMode ? 1 : 0}|${APP.hideAccountNames ? 1 : 0}|${APP.flowMode}`;
      if (drawKey === this.lastDrawKey) return;
      this.lastDrawKey = drawKey;
      this.dc.clearBase();
      this.dc.clearOverlay();

      const topo = APP.derived && APP.derived.flowTopology;
      if (!topo) return;

      if (APP.flowMode === "network") {
        this._layoutNetwork(topo.network);
        this._renderNetworkBase();
      } else {
        let spec = topo.sankey;
        if (APP.flowMode === "capital_flow") spec = topo.capitalFlow;
        else if (APP.flowMode === "institution_flow") spec = topo.institutionFlow;
        this._layoutSankey(spec);
        this._renderSankeyBase();
      }
      this.drawOverlay();
    },

    _layoutSankey(spec) {
      const W = this.dc.w;
      const H = this.dc.h;
      const cols = spec.columns || [];
      const nCols = cols.length;
      const padL = 24;
      const padR = 24;
      const padT = 38;
      const padB = 22;
      const nodeW = 16;
      const availW = Math.max(120, W - padL - padR - nodeW);
      const availH = Math.max(100, H - padT - padB);
      const nodeGap = 10;

      const nodeMap = new Map();
      const totalPortVal = Math.max(1, (cols[0] || []).reduce((s, n) => s + n.value, 0));

      cols.forEach((col, cIdx) => {
        const colX = padL + (nCols > 1 ? (cIdx / (nCols - 1)) * availW : 0);
        const colSum = Math.max(1, col.reduce((s, n) => s + n.value, 0));
        const usableH = Math.max(40, availH - Math.max(0, col.length - 1) * nodeGap);
        let cy = padT;
        // Center column vertically if smaller than max
        const rawHeights = col.map((n) => Math.max(14, (n.value / colSum) * usableH));
        const sumH = rawHeights.reduce((a, b) => a + b, 0) + Math.max(0, col.length - 1) * nodeGap;
        const scaleDown = sumH > availH ? (availH - Math.max(0, col.length - 1) * nodeGap) / rawHeights.reduce((a, b) => a + b, 0) : 1;

        col.forEach((n, idx) => {
          const nh = Math.max(8, rawHeights[idx] * scaleDown);
          nodeMap.set(n.id, Object.assign({}, n, {
            colIdx: cIdx,
            x: colX,
            y: cy,
            w: nodeW,
            h: nh,
            outCursor: cy,
            inCursor: cy,
            pct: totalPortVal > 0 ? (n.value / totalPortVal) * 100 : 0,
          }));
          cy += nh + nodeGap;
        });
      });

      // Compute ribbon endpoints sorted by target Y to minimize crossings
      const links = (spec.links || [])
        .filter((l) => nodeMap.has(l.from) && nodeMap.has(l.to) && l.value > 0)
        .map((l) => Object.assign({}, l))
        .sort((a, b) => {
          const sa = nodeMap.get(a.from), sb = nodeMap.get(b.from);
          const ta = nodeMap.get(a.to), tb = nodeMap.get(b.to);
          if (sa.y !== sb.y) return sa.y - sb.y;
          return ta.y - tb.y;
        });

      // Pre-calculate total outgoing/incoming per node so ribbons fill exact node height
      const outSum = new Map();
      const inSum = new Map();
      for (const l of links) {
        outSum.set(l.from, (outSum.get(l.from) || 0) + l.value);
        inSum.set(l.to, (inSum.get(l.to) || 0) + l.value);
      }

      const positionedLinks = [];
      for (const l of links) {
        const src = nodeMap.get(l.from);
        const dst = nodeMap.get(l.to);
        const sh = Math.max(1.5, (l.value / Math.max(1, outSum.get(l.from))) * src.h);
        const dh = Math.max(1.5, (l.value / Math.max(1, inSum.get(l.to))) * dst.h);
        const sy0 = src.outCursor;
        const sy1 = Math.min(src.y + src.h, sy0 + sh);
        src.outCursor = sy1;

        const dy0 = dst.inCursor;
        const dy1 = Math.min(dst.y + dst.h, dy0 + dh);
        dst.inCursor = dy1;

        positionedLinks.push({
          from: l.from,
          to: l.to,
          value: l.value,
          color: l.color,
          x0: src.x + src.w,
          y0Top: sy0,
          y0Bot: sy1,
          x1: dst.x,
          y1Top: dy0,
          y1Bot: dy1,
          midY: (sy0 + sy1 + dy0 + dy1) / 4,
        });
      }

      this.sankeyLayout = {
        nodeMap,
        nodes: Array.from(nodeMap.values()),
        links: positionedLinks,
        colLabels: spec.colLabels || [],
        nCols,
        padL,
        availW,
        nodeW,
      };
    },

    _drawRibbon(ctx, l, alpha = 0.28) {
      const mx = (l.x0 + l.x1) / 2;
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.beginPath();
      ctx.moveTo(l.x0, l.y0Top);
      ctx.bezierCurveTo(mx, l.y0Top, mx, l.y1Top, l.x1, l.y1Top);
      ctx.lineTo(l.x1, l.y1Bot);
      ctx.bezierCurveTo(mx, l.y1Bot, mx, l.y0Bot, l.x0, l.y0Bot);
      ctx.closePath();
      ctx.fillStyle = l.color || "#0284c7";
      ctx.fill();
      ctx.restore();
    },

    _renderSankeyBase() {
      const ctx = this.dc.bctx;
      const sk = this.sankeyLayout;
      if (!sk || !sk.nodes.length) {
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to render Wealth Flow Sankey"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      // Column headers
      ctx.save();
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "700 11px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
      ctx.textBaseline = "top";
      sk.colLabels.forEach((lbl, idx) => {
        const x = sk.padL + (sk.nCols > 1 ? (idx / (sk.nCols - 1)) * sk.availW : 0);
        ctx.textAlign = idx === sk.nCols - 1 ? "right" : (idx === 0 ? "left" : "center");
        const tx = idx === sk.nCols - 1 ? x + sk.nodeW : (idx === 0 ? x : x + sk.nodeW / 2);
        ctx.fillText(nwTr(lbl.toUpperCase()), tx, 12);
      });
      ctx.restore();

      // Ribbons
      for (const l of sk.links) this._drawRibbon(ctx, l, 0.24);

      // Nodes & crisp labels
      for (const n of sk.nodes) {
        ctx.save();
        drawRoundRect(ctx, n.x, n.y, n.w, n.h, 3);
        ctx.fillStyle = n.color;
        ctx.fill();

        const isLast = n.colIdx === sk.nCols - 1;
        const labelX = isLast ? n.x - 8 : n.x + n.w + 8;
        ctx.textAlign = isLast ? "right" : "left";
        const midY = n.y + n.h / 2;
        const dispLabel = (n.kind === "account" || String(n.id || "").startsWith("acct:"))
          ? fmtAccountName(String(n.id || "").replace(/^acct:/, ""), n.label)
          : nwTr(n.label);

        ctx.fillStyle = "#0f172a";
        ctx.font = "700 11.5px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textBaseline = n.h >= 28 ? "bottom" : "middle";
        ctx.fillText(dispLabel, labelX, n.h >= 28 ? midY : midY);

        if (n.h >= 28) {
          ctx.fillStyle = "#475569";
          ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.textBaseline = "top";
          ctx.fillText(`${fmtMoney(n.value, { compact: true })} (${n.pct.toFixed(1)}%)`, labelX, midY + 1);
        }
        ctx.restore();
      }
    },

    _layoutNetwork(net) {
      const W = this.dc.w;
      const H = this.dc.h;
      const accts = net.nodes.filter((n) => n.group === "account");
      const holds = net.nodes.filter((n) => n.group === "holding");
      const classes = net.nodes.filter((n) => n.group === "class");

      const maxVal = Math.max(1, ...net.nodes.map((n) => n.value || 1));
      const placeCol = (arr, xFrac, minR, maxR, staggerX = 0) => {
        const padT = 50;
        const padB = 34;
        const span = Math.max(40, H - padT - padB);
        return arr.map((n, i) => {
          const custom = this.customNetPos.get(n.id);
          const y = arr.length === 1 ? H / 2 : padT + (i / (arr.length - 1)) * span;
          const x = W * xFrac + (staggerX ? (i % 2 === 0 ? -staggerX : staggerX) : 0);
          const r = minR + Math.sqrt((n.value || 0) / maxVal) * (maxR - minR);
          return Object.assign({}, n, {
            x: custom ? custom.x : x,
            y: custom ? custom.y : y,
            r: Math.max(minR, Math.min(maxR, r)),
            staggerSide: staggerX ? (i % 2 === 0 ? -1 : 1) : 0,
          });
        });
      };

      const positioned = [
        ...placeCol(accts, 0.17, 13, 28, 0),
        ...placeCol(holds, 0.50, 9, 20, holds.length > 6 ? 46 : 0),
        ...placeCol(classes, 0.83, 13, 26, 0),
      ];
      const nodeMap = new Map();
      for (const n of positioned) nodeMap.set(n.id, n);

      this.netState = { nodes: positioned, edges: net.edges || [], nodeMap };
    },

    _renderNetworkBase() {
      const ctx = this.dc.bctx;
      this.dc.clearBase();
      const ns = this.netState;
      if (!ns || !ns.nodes.length) {
        ctx.fillStyle = CANVAS_COLORS.muted;
        ctx.font = "600 13px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(nwTr("Sync connected accounts or import Positions CSV to render Account-Asset Network"), this.dc.w / 2, this.dc.h / 2);
        return;
      }

      // Column guides
      const W = this.dc.w;
      ctx.save();
      ctx.fillStyle = CANVAS_COLORS.muted;
      ctx.font = "700 11px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(nwTr("CONNECTED ACCOUNTS"), W * 0.17, 16);
      ctx.fillText(nwTr("TOP HOLDINGS (BLUE RING = MULTI-ACCOUNT OVERLAP)"), W * 0.50, 16);
      ctx.fillText(nwTr("ASSET CLASSES"), W * 0.83, 16);
      ctx.restore();

      const maxEdge = Math.max(1, ...ns.edges.map((e) => e.value || 1));

      // Draw curved edges
      for (const e of ns.edges) {
        const a = ns.nodeMap.get(e.from);
        const b = ns.nodeMap.get(e.to);
        if (!a || !b) continue;
        const mx = (a.x + b.x) / 2;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.bezierCurveTo(mx, a.y, mx, b.y, b.x, b.y);
        ctx.strokeStyle = e.color || "#94a3b8";
        ctx.globalAlpha = 0.25;
        ctx.lineWidth = Math.max(1.2, Math.sqrt(e.value / maxEdge) * 8);
        ctx.stroke();
        ctx.restore();
      }

      // Draw nodes
      for (const n of ns.nodes) {
        ctx.save();
        // Shared-across-accounts sky halo
        if (n.group === "holding" && (n.sharedCount || 0) > 1) {
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + 4.5, 0, Math.PI * 2);
          ctx.strokeStyle = "#0284c7";
          ctx.lineWidth = 2;
          ctx.setLineDash([3, 2]);
          ctx.stroke();
          ctx.setLineDash([]);
        }
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
        ctx.fillStyle = n.color;
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();

        // Node label
        ctx.font = "700 11px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
        ctx.textBaseline = "middle";
        if (n.group === "holding") {
          const onRight = (n.staggerSide || 1) >= 0;
          const lx = onRight ? n.x + n.r + 8 : n.x - n.r - 8;
          const tw = ctx.measureText(n.label).width;
          const pillX = onRight ? lx - 4 : lx - tw - 4;
          drawRoundRect(ctx, pillX, n.y - 8, tw + 8, 16, 3);
          ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
          ctx.fill();
          ctx.fillStyle = "#0f172a";
          ctx.textAlign = onRight ? "left" : "right";
          ctx.fillText(nwTr(n.label), lx, n.y + 0.5);
        } else {
          ctx.fillStyle = "#0f172a";
          ctx.textAlign = n.group === "account" ? "right" : "left";
          const lx = n.group === "account" ? n.x - n.r - 8 : n.x + n.r + 8;
          const ly = n.y - 6;
          const nodeLbl = n.group === "account"
            ? fmtAccountName(String(n.id || "").replace(/^acct:/, ""), n.label)
            : nwTr(n.label);
          ctx.fillText(nodeLbl, lx, ly);
          ctx.fillStyle = "#64748b";
          ctx.font = "600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.fillText(fmtMoney(n.value, { compact: true }), lx, ly + 13);
        }
        ctx.restore();
      }
    },

    _hitTest(mx, my) {
      this.hoveredNodeId = null;
      this.hoveredLinkIdx = -1;

      if (APP.flowMode === "network") {
        const ns = this.netState;
        if (!ns) return;
        for (let i = ns.nodes.length - 1; i >= 0; i--) {
          const n = ns.nodes[i];
          const dx = mx - n.x, dy = my - n.y;
          if (dx * dx + dy * dy <= (n.r + 6) * (n.r + 6)) {
            this.hoveredNodeId = n.id;
            return;
          }
        }
        return;
      }

      const sk = this.sankeyLayout;
      if (!sk) return;
      for (const n of sk.nodes) {
        const padX = 70;
        const left = n.colIdx === sk.nCols - 1 ? n.x - padX : n.x - 4;
        const right = n.colIdx === sk.nCols - 1 ? n.x + n.w + 4 : n.x + n.w + padX;
        if (mx >= left && mx <= right && my >= n.y - 3 && my <= n.y + n.h + 3) {
          this.hoveredNodeId = n.id;
          return;
        }
      }
      // Hit test ribbons via linear y interpolation
      for (let i = 0; i < sk.links.length; i++) {
        const l = sk.links[i];
        if (mx < l.x0 || mx > l.x1) continue;
        const t = (mx - l.x0) / Math.max(1, l.x1 - l.x0);
        // Cubic smoothstep approximation matches horizontal-tangent Bézier
        const s = t * t * (3 - 2 * t);
        const yTop = l.y0Top + (l.y1Top - l.y0Top) * s;
        const yBot = l.y0Bot + (l.y1Bot - l.y0Bot) * s;
        if (my >= yTop - 2 && my <= yBot + 2) {
          this.hoveredLinkIdx = i;
          return;
        }
      }
    },

    drawOverlay() {
      if (!this.dc) return;
      this.dc.clearOverlay();
      const ctx = this.dc.octx;

      if (APP.flowMode === "network") {
        const ns = this.netState;
        if (!ns || !this.hoveredNodeId) return;
        const node = ns.nodeMap.get(this.hoveredNodeId);
        if (!node) return;
        const connectedEdges = ns.edges.filter((e) => e.from === node.id || e.to === node.id);
        const maxEdge = Math.max(1, ...ns.edges.map((e) => e.value || 1));

        for (const e of connectedEdges) {
          const a = ns.nodeMap.get(e.from);
          const b = ns.nodeMap.get(e.to);
          if (!a || !b) continue;
          const mx = (a.x + b.x) / 2;
          ctx.save();
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.bezierCurveTo(mx, a.y, mx, b.y, b.x, b.y);
          ctx.strokeStyle = e.color || "#0284c7";
          ctx.globalAlpha = 0.85;
          ctx.lineWidth = Math.max(2.2, Math.sqrt(e.value / maxEdge) * 9);
          ctx.stroke();
          ctx.restore();
        }

        // Highlight node ring
        ctx.save();
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.r + 3, 0, Math.PI * 2);
        ctx.strokeStyle = "#0f172a";
        ctx.lineWidth = 2.2;
        ctx.stroke();
        ctx.restore();

        const _dispNodeLbl = (nd) => (nd && (nd.group === "account" || nd.kind === "account" || String(nd.id || "").startsWith("acct:")))
          ? fmtAccountName(String(nd.id || "").replace(/^acct:/, ""), nd.label)
          : (nd ? nwTr(nd.label) : "");
        const rows = [
          { k: "Total Value", v: fmtMoney(node.value), color: node.color },
          { k: "Connections", v: String(connectedEdges.length) },
        ];
        for (const e of connectedEdges.slice(0, 5)) {
          const otherId = e.from === node.id ? e.to : e.from;
          const other = ns.nodeMap.get(otherId);
          if (other) rows.push({ k: _dispNodeLbl(other), v: fmtMoney(e.value, { compact: true }), color: other.color });
        }
        const nodeSub = node.group === "account" ? fmtAccountNumber(node.sub) : node.sub;
        drawCanvasTooltip(ctx, this.mouseX, this.mouseY, this.dc.w, this.dc.h, `${_dispNodeLbl(node)}${nodeSub ? " • " + nodeSub : ""}`, rows);
        return;
      }

      // Sankey hover spotlight
      const sk = this.sankeyLayout;
      if (!sk) return;
      if (this.hoveredNodeId) {
        const node = sk.nodeMap.get(this.hoveredNodeId);
        if (!node) return;
        const hitLinks = sk.links.filter((l) => l.from === node.id || l.to === node.id);
        for (const l of hitLinks) this._drawRibbon(ctx, l, 0.72);
        ctx.save();
        drawRoundRect(ctx, node.x - 1, node.y - 1, node.w + 2, node.h + 2, 4);
        ctx.strokeStyle = "#0f172a";
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.restore();

        const rows = [
          { k: "Balance", v: fmtMoney(node.value), color: node.color },
          { k: "Share of Total", v: `${node.pct.toFixed(1)}%` },
        ];
        if (node.kind === "account" || node.kind === "bucket" || node.kind === "institution") {
          rows.push({ k: "Action", v: "Click to filter" });
        }
        const _dispSkLbl = (nd, fallback) => (nd && (nd.kind === "account" || String(nd.id || "").startsWith("acct:")))
          ? fmtAccountName(String(nd.id || "").replace(/^acct:/, ""), nd.label)
          : (nd ? nwTr(nd.label) : fallback);
        drawCanvasTooltip(ctx, this.mouseX, this.mouseY, this.dc.w, this.dc.h, _dispSkLbl(node, node.id), rows);
      } else if (this.hoveredLinkIdx >= 0 && this.hoveredLinkIdx < sk.links.length) {
        const l = sk.links[this.hoveredLinkIdx];
        this._drawRibbon(ctx, l, 0.78);
        const src = sk.nodeMap.get(l.from);
        const dst = sk.nodeMap.get(l.to);
        const _dispSkLbl = (nd, fallback) => (nd && (nd.kind === "account" || String(nd.id || "").startsWith("acct:")))
          ? fmtAccountName(String(nd.id || "").replace(/^acct:/, ""), nd.label)
          : (nd ? nwTr(nd.label) : fallback);
        const tot = Math.max(1, APP.derived ? APP.derived.kpis.totalNetWorth : 1);
        drawCanvasTooltip(ctx, this.mouseX, this.mouseY, this.dc.w, this.dc.h, `${_dispSkLbl(src, l.from)} → ${_dispSkLbl(dst, l.to)}`, [
          { k: "Flow Value", v: fmtMoney(l.value), color: l.color },
          { k: "% of Net Worth", v: `${((l.value / tot) * 100).toFixed(1)}%` },
        ]);
      }
    },
  };
