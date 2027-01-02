#!/usr/bin/env python3
"""Headless Chrome CDP E2E & visual verification suite for MyNetWorth.

Covers:
  1. Clean file:// standalone boot with zero JS/console errors
  2. Sample Fidelity portfolio KPIs, 6 accounts, and non-blank HTML5 Canvas rendering
  3. Interactive hover crosshair + drag-to-measure on Net Worth Canvas
  4. All 6 views: Overview, Accounts & Flow (Sankey, Network, Capital Flow),
     Holdings (Squarified Treemap + Table), Trading & Orders (FIFO Curve + Ledger),
     Cash Flow (Monthly + Income + Cumulative), Statements (Reconciliation + Detail Modal)
  5. Privacy Mode dollar masking across DOM and Canvas
  6. Client-side CSV import + deduplication + XSS injection immunity test
  7. Local HTTP server (`serve_networth.py`) end-to-end boot & live watcher auto-ingest
  8. Optional screenshot capture (`--screenshots-dir <dir>`) for visual inspection
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from py.builder import build_html  # noqa: E402
from py.server import create_server  # noqa: E402


def _free_port() -> int:
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


class CDP:
  """Minimal stdlib-only Chrome DevTools Protocol WebSocket client."""

  def __init__(self, ws_url: str) -> None:
    assert ws_url.startswith("ws://")
    rest = ws_url[5:]
    host_port, path = rest.split("/", 1)
    host, port = host_port.split(":")
    self.sock = socket.create_connection((host, int(port)), timeout=30)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET /{path} HTTP/1.1\r\n"
        f"Host: {host_port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    )
    self.sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
      buf += self.sock.recv(4096)
    assert b"101" in buf.splitlines()[0], f"WS upgrade failed: {buf[:200]}"
    self._buf = buf.split(b"\r\n\r\n", 1)[1]
    self._id = 0
    self.console_errors: list[str] = []
    self.exceptions: list[str] = []

  def _send(self, text: str) -> None:
    data = text.encode("utf-8")
    mask = os.urandom(4)
    n = len(data)
    hdr = bytearray([0x81])
    if n < 126:
      hdr.append(0x80 | n)
    elif n < 65536:
      hdr.append(0x80 | 126)
      hdr.extend(struct.pack("!H", n))
    else:
      hdr.append(0x80 | 127)
      hdr.extend(struct.pack("!Q", n))
    hdr.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    self.sock.sendall(bytes(hdr) + masked)

  def _recv_exact(self, n: int) -> bytes:
    while len(self._buf) < n:
      chunk = self.sock.recv(65536)
      if not chunk:
        raise EOFError("CDP socket closed")
      self._buf += chunk
    out = self._buf[:n]
    self._buf = self._buf[n:]
    return out

  def _recv_msg(self) -> str:
    chunks = []
    while True:
      b1, b2 = self._recv_exact(2)
      fin = (b1 & 0x80) != 0
      opcode = b1 & 0x0F
      masked = (b2 & 0x80) != 0
      ln = b2 & 0x7F
      if ln == 126:
        ln = struct.unpack("!H", self._recv_exact(2))[0]
      elif ln == 127:
        ln = struct.unpack("!Q", self._recv_exact(8))[0]
      mask = self._recv_exact(4) if masked else None
      payload = self._recv_exact(ln)
      if mask:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
      if opcode == 0x8:
        raise EOFError("WS close")
      if opcode == 0x9:
        continue
      chunks.append(payload)
      if fin:
        return b"".join(chunks).decode("utf-8", errors="replace")

  def call(self, method: str, params: dict | None = None) -> dict:
    self._id += 1
    mid = self._id
    self._send(json.dumps({"id": mid, "method": method, "params": params or {}}))
    while True:
      msg = json.loads(self._recv_msg())
      if msg.get("id") == mid:
        if "error" in msg:
          raise RuntimeError(f"CDP {method} error: {msg['error']}")
        return msg.get("result", {})
      ev = msg.get("method")
      p = msg.get("params") or {}
      if ev == "Runtime.exceptionThrown":
        self.exceptions.append(json.dumps(p.get("exceptionDetails", {})))
      elif ev == "Runtime.consoleAPICalled" and p.get("type") == "error":
        args = " ".join(str(a.get("value") or a.get("description") or "") for a in p.get("args", []))
        self.console_errors.append(args)

  def eval(self, expr: str, await_promise: bool = False):
    res = self.call(
        "Runtime.evaluate",
        {"expression": expr, "returnByValue": True, "awaitPromise": await_promise},
    )
    if "exceptionDetails" in res:
      raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")

  def screenshot(self, path: Path) -> None:
    res = self.call("Page.captureScreenshot", {"format": "png"})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(res["data"]))

  def close(self) -> None:
    try:
      self.sock.close()
    except OSError:
      pass


def launch_chrome(width: int = 1480, height: int = 920):
  chrome = shutil.which("google-chrome") or shutil.which("chromium") or "/usr/bin/google-chrome"
  port = _free_port()
  prof = tempfile.mkdtemp(prefix="nw_verify_")
  proc = subprocess.Popen(
      [
          chrome,
          "--headless=new",
          "--disable-gpu",
          "--no-sandbox",
          "--no-first-run",
          "--disable-extensions",
          "--no-proxy-server",
          "--disable-dev-shm-usage",
          f"--window-size={width},{height}",
          f"--remote-debugging-port={port}",
          f"--user-data-dir={prof}",
          "about:blank",
      ],
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
  )
  ws_url = ""
  deadline = time.time() + 15
  while time.time() < deadline:
    try:
      with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as r:
        targets = json.loads(r.read().decode("utf-8"))
        page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
        if page:
          ws_url = page["webSocketDebuggerUrl"]
          break
    except Exception:
      time.sleep(0.15)
  if not ws_url:
    proc.terminate()
    raise RuntimeError("Failed to connect to headless Chrome CDP")
  return proc, prof, CDP(ws_url)


def count_non_white_pixels(cdp: CDP, canvas_id: str) -> int:
  js = f"""(() => {{
    const c = document.getElementById({json.dumps(canvas_id)});
    if (!c || c.width < 10 || c.height < 10) return -1;
    const ctx = c.getContext('2d');
    const data = ctx.getImageData(0, 0, c.width, c.height).data;
    let cnt = 0;
    for (let i = 0; i < data.length; i += 16) {{
      if (data[i] < 248 || data[i+1] < 248 || data[i+2] < 248) cnt++;
    }}
    return cnt;
  }})()"""
  return int(cdp.eval(js))


def wait_ms(ms: int) -> None:
  time.sleep(ms / 1000.0)


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--screenshots-dir", type=Path, default=None)
  args = ap.parse_args()

  html_path = ROOT / "networth_dashboard.html"
  build_html(html_path)

  proc, prof, cdp = launch_chrome()
  try:
    cdp.call("Page.enable")
    cdp.call("Runtime.enable")
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1480, "height": 920, "deviceScaleFactor": 1, "mobile": False})

    # === 1. Standalone file:// boot ===
    cdp.call("Page.navigate", {"url": html_path.resolve().as_uri()})
    wait_ms(800)

    state = cdp.eval("window.__MYNETWORTH__.getState()")
    assert state["serverMode"] is False, state
    assert state["isDemo"] is True, state
    assert state["accountCount"] == 6, state
    assert state["totalNetWorth"] > 500000, state
    assert state["stmtCount"] == 24, state

    nw_px = count_non_white_pixels(cdp, "nw-canvas-base")
    donut_px = count_non_white_pixels(cdp, "donut-canvas-base")
    us_rank_px = count_non_white_pixels(cdp, "us-rank-canvas-base")
    assert nw_px > 250, f"Net Worth canvas looks blank ({nw_px})"
    assert donut_px > 120, f"Donut canvas looks blank ({donut_px})"
    assert us_rank_px > 150, f"US Net Worth Rank canvas looks blank ({us_rank_px})"
    print(f"[PASS] 1. file:// boot OK — Net Worth={state['totalNetWorth']:.2f}, nw_px={nw_px}, donut_px={donut_px}, us_rank_px={us_rank_px}")

    # === 1b. US Nationwide Net Worth Rank Panel, Age Cohorts, Basis Toggle & Hover Crosshair ===
    rank_all = cdp.eval("""(() => ({
      headline: document.getElementById('us-rank-headline')?.textContent || '',
      pctPill: document.getElementById('us-rank-pct-pill')?.textContent || '',
      hhLine: document.getElementById('us-rank-household-line')?.textContent || '',
      medVal: document.getElementById('us-rank-med-val')?.textContent || '',
      msTitle: document.getElementById('us-rank-ms-title')?.textContent || '',
      msGap: document.getElementById('us-rank-ms-gap')?.textContent || '',
      dfaLbl: document.getElementById('us-rank-btn-dfa')?.textContent || '',
      scfLbl: document.getElementById('us-rank-btn-scf')?.textContent || '',
      pct: window.__MYNETWORTH__.getState().usRank?.percentile || 0,
      basis: window.__MYNETWORTH__.getState().usRank?.basis || '',
    }))()""")
    assert rank_all["headline"].startswith("Top "), rank_all
    assert "Percentile" in rank_all["pctPill"], rank_all
    assert "134.5M" in rank_all["hhLine"], rank_all
    assert "×" in rank_all["medVal"], rank_all
    assert rank_all["basis"] == "dfa" and "2026 Q3 DFA" in rank_all["dfaLbl"] and "2025 SCF" in rank_all["scfLbl"], rank_all
    assert 60.0 < rank_all["pct"] < 99.0, rank_all

    # Toggle from 2026 Q3 DFA -> 2025 SCF -> back to DFA (2025 SCF yields slightly higher percentile than 2026 Q3 DFA)
    cdp.eval("document.getElementById('us-rank-btn-scf').click()")
    wait_ms(120)
    rank_scf = cdp.eval("window.__MYNETWORTH__.getState().usRank")
    assert rank_scf["basis"] == "scf" and rank_scf["percentile"] > rank_all["pct"], (rank_scf, rank_all)
    cdp.eval("document.getElementById('us-rank-btn-dfa').click()")
    wait_ms(120)

    # Hover US Net Worth Rank canvas to verify interactive crosshair + tooltip overlay
    rbox = cdp.eval("(() => { const r = document.getElementById('us-rank-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.62, y: r.top + r.height*0.48}; })()")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": rbox["x"], "y": rbox["y"]})
    wait_ms(120)
    rank_ov_px = count_non_white_pixels(cdp, "us-rank-canvas-overlay")
    assert rank_ov_px > 20, f"US Rank hover overlay did not draw ({rank_ov_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "01a_us_rank_hover.png")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})

    # Switch age cohorts: Age Under 35 vs Age 55-64 should shift percentile cleanly
    cdp.eval("(() => { const s = document.getElementById('us-rank-age-sel'); s.value = 'u35'; s.dispatchEvent(new Event('change')); })()")
    wait_ms(120)
    pct_u35 = cdp.eval("window.__MYNETWORTH__.getState().usRank.percentile")
    cdp.eval("(() => { const s = document.getElementById('us-rank-age-sel'); s.value = '55_64'; s.dispatchEvent(new Event('change')); })()")
    wait_ms(120)
    pct_55 = cdp.eval("window.__MYNETWORTH__.getState().usRank.percentile")
    assert pct_u35 > rank_all["pct"] > pct_55, f"Expected Age <35 ({pct_u35}) > All US ({rank_all['pct']}) > Age 55-64 ({pct_55})"
    cdp.eval("(() => { const s = document.getElementById('us-rank-age-sel'); s.value = 'all'; s.dispatchEvent(new Event('change')); })()")
    wait_ms(120)
    print(f"[PASS] 1b. US Nationwide Net Worth Rank OK (DFA={rank_all['pct']:.1f}th, 2025 SCF={rank_scf['percentile']:.1f}th, <35={pct_u35:.1f}th, 55-64={pct_55:.1f}th, ov_px={rank_ov_px})")

    # === 1c. Overview Window Resizing (Minimize & Maximize for Net Worth and Asset Allocation) ===
    cdp.eval("document.getElementById('btn-ov-nw-min').click()")
    wait_ms(160)
    ov_nw_min = cdp.eval("""(() => ({
      st: window.__MYNETWORTH__.getState().ovWinState,
      nwH: Math.round(document.getElementById('ov-nw-panel').getBoundingClientRect().height),
      stageH: Math.round(document.getElementById('nw-stage').getBoundingClientRect().height),
      legH: Math.round(document.getElementById('nw-legend-bar').getBoundingClientRect().height),
      botH: Math.round(document.getElementById('ov-bottom-row').getBoundingClientRect().height),
    }))()""")
    assert ov_nw_min["st"]["networth"] == "minimized" and ov_nw_min["stageH"] == 0 and ov_nw_min["legH"] == 0 and ov_nw_min["nwH"] <= 60 and ov_nw_min["botH"] > 180, ov_nw_min

    # Maximize Net Worth -> fills full overview-grid parent space & redraws canvas crisply
    cdp.eval("document.getElementById('btn-ov-nw-max').click()")
    wait_ms(200)
    ov_nw_max = cdp.eval("""(() => ({
      st: window.__MYNETWORTH__.getState().ovWinState,
      gridH: Math.round(document.getElementById('overview-grid').getBoundingClientRect().height),
      nwH: Math.round(document.getElementById('ov-nw-panel').getBoundingClientRect().height),
      botH: Math.round(document.getElementById('ov-bottom-row').getBoundingClientRect().height),
      rankH: Math.round(document.getElementById('us-rank-panel').getBoundingClientRect().height),
    }))()""")
    nw_max_px = count_non_white_pixels(cdp, "nw-canvas-base")
    assert ov_nw_max["st"]["networth"] == "maximized" and ov_nw_max["botH"] == 0 and ov_nw_max["rankH"] == 0, ov_nw_max
    assert abs(ov_nw_max["nwH"] - ov_nw_max["gridH"]) <= 4 and ov_nw_max["nwH"] > 500 and nw_max_px > 500, (ov_nw_max, nw_max_px)

    # Restore Net Worth, then Minimize Asset Allocation -> title bar only while Top Holdings stays visible
    cdp.eval("document.getElementById('btn-ov-nw-max').click()")
    wait_ms(140)
    cdp.eval("document.getElementById('btn-ov-alloc-min').click()")
    wait_ms(160)
    ov_al_min = cdp.eval("""(() => ({
      st: window.__MYNETWORTH__.getState().ovWinState,
      alH: Math.round(document.getElementById('ov-alloc-panel').getBoundingClientRect().height),
      donutH: Math.round(document.getElementById('donut-stage').getBoundingClientRect().height),
      movH: Math.round(document.getElementById('ov-movers-panel').getBoundingClientRect().height),
    }))()""")
    assert ov_al_min["st"]["alloc"] == "minimized" and ov_al_min["donutH"] == 0 and ov_al_min["alH"] <= 60 and ov_al_min["movH"] > 120, ov_al_min

    # Maximize Asset Allocation -> fills full overview-grid parent space & expands donut stage
    cdp.eval("document.getElementById('btn-ov-alloc-max').click()")
    wait_ms(200)
    ov_al_max = cdp.eval("""(() => ({
      st: window.__MYNETWORTH__.getState().ovWinState,
      gridH: Math.round(document.getElementById('overview-grid').getBoundingClientRect().height),
      alH: Math.round(document.getElementById('ov-alloc-panel').getBoundingClientRect().height),
      nwH: Math.round(document.getElementById('ov-nw-panel').getBoundingClientRect().height),
      movH: Math.round(document.getElementById('ov-movers-panel').getBoundingClientRect().height),
      rankH: Math.round(document.getElementById('us-rank-panel').getBoundingClientRect().height),
      donutW: Math.round(document.getElementById('donut-stage').getBoundingClientRect().width),
    }))()""")
    donut_max_px = count_non_white_pixels(cdp, "donut-canvas-base")
    assert ov_al_max["st"]["alloc"] == "maximized" and ov_al_max["nwH"] == 0 and ov_al_max["movH"] == 0 and ov_al_max["rankH"] == 0, ov_al_max
    assert abs(ov_al_max["alH"] - ov_al_max["gridH"]) <= 4 and ov_al_max["alH"] > 500 and ov_al_max["donutW"] > 300 and donut_max_px > 500, (ov_al_max, donut_max_px)

    # Restore Asset Allocation back to normal Overview layout
    cdp.eval("document.getElementById('btn-ov-alloc-max').click()")
    wait_ms(180)
    assert cdp.eval("window.__MYNETWORTH__.getState().ovWinState") == {"networth": "normal", "alloc": "normal"}
    print(f"[PASS] 1c. Overview Window Resizing OK (NW min={ov_nw_min['nwH']}px max={ov_nw_max['nwH']}px, Alloc min={ov_al_min['alH']}px max={ov_al_max['alH']}px donutW={ov_al_max['donutW']}px)")

    # Hover crosshair on Net Worth canvas
    box = cdp.eval("(() => { const r = document.getElementById('nw-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.62, y: r.top + r.height*0.35}; })()")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": box["x"], "y": box["y"]})
    wait_ms(120)
    ov_px = count_non_white_pixels(cdp, "nw-canvas-overlay")
    assert ov_px > 20, f"Crosshair overlay did not draw ({ov_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "01_overview.png")
    print(f"[PASS] 2. Crosshair overlay OK (ov_px={ov_px})")

    # === 2b. Multi-Institution Overview, Allocation Donut, Scope Picker & Right Rail ===
    cdp.eval("document.querySelector('#nw-mode-group [data-mode=\"institution\"]').click()")
    cdp.eval("document.querySelector('#alloc-dim-group [data-dim=\"institution\"]').click()")
    cdp.eval("document.querySelector('#rail-group-seg [data-rail-grp=\"institution\"]').click()")
    wait_ms(250)
    nw_inst_px = count_non_white_pixels(cdp, "nw-canvas-base")
    donut_inst_px = count_non_white_pixels(cdp, "donut-canvas-base")
    multi_check = cdp.eval("""(() => {
      const allocRows = Array.from(document.querySelectorAll('#alloc-legend .alloc-name')).map(n => n.textContent);
      const railHdrs = Array.from(document.querySelectorAll('#rail-accounts-list .rail-group-hdr')).map(h => h.dataset.scopeVal || '');
      return { allocRows, railHdrs };
    })()""")
    assert nw_inst_px > 250, f"By Institution Net Worth chart blank ({nw_inst_px})"
    assert donut_inst_px > 120, f"By Institution donut blank ({donut_inst_px})"
    assert set(multi_check["allocRows"]) >= {"Fidelity", "Charles Schwab", "Citi", "Bank of America"}, multi_check
    assert set(multi_check["railHdrs"]) >= {"Fidelity", "Charles Schwab", "Citi", "Bank of America"}, multi_check
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "01b_overview_multi_inst.png")

    # Click Charles Schwab header in Right Rail to isolate institution scope, then click again to reset
    total_nw_before = state["totalNetWorth"]
    cdp.eval("document.querySelector('#rail-accounts-list .rail-group-hdr[data-scope-val=\"Charles Schwab\"]').click()")
    wait_ms(180)
    scoped_st = cdp.eval("window.__MYNETWORTH__.getState()")
    assert scoped_st["scope"]["kind"] == "institution" and scoped_st["scope"]["value"] == "Charles Schwab", scoped_st
    assert 0 < scoped_st["totalNetWorth"] < total_nw_before, scoped_st
    cdp.eval("document.querySelector('#rail-accounts-list .rail-group-hdr[data-scope-val=\"Charles Schwab\"]').click()")
    wait_ms(150)
    assert cdp.eval("window.__MYNETWORTH__.getState().scope.kind") == "all"

    # Verify Scope Picker popover includes Institutions section
    cdp.eval("document.getElementById('acct-picker-btn').click()")
    wait_ms(100)
    pop_insts = cdp.eval("Array.from(document.querySelectorAll('#acct-pop-list .acct-pop-item')).map(b => b.textContent)")
    assert any("Charles Schwab" in t for t in pop_insts) and any("Bank of America" in t for t in pop_insts), pop_insts
    cdp.eval("document.getElementById('acct-picker-btn').click()")
    # Restore Total Net Worth & Tax Rail for subsequent baseline checks
    cdp.eval("document.querySelector('#nw-mode-group [data-mode=\"total\"]').click()")
    cdp.eval("document.querySelector('#alloc-dim-group [data-dim=\"assetClass\"]').click()")
    cdp.eval("document.querySelector('#rail-group-seg [data-rail-grp=\"tax\"]').click()")
    wait_ms(150)
    print(f"[PASS] 2b. Multi-Institution Charts, Scope & Rail OK (insts={len(multi_check['allocRows'])}, scopedSchwab={scoped_st['totalNetWorth']:.2f})")

    # === 3. Accounts & Flow View (Sankey + Institution Flow + Network + Capital Flow) ===
    cdp.eval("window.__MYNETWORTH__.setView('flow')")
    wait_ms(300)
    sankey_px = count_non_white_pixels(cdp, "flow-canvas-base")
    assert sankey_px > 400, f"Sankey canvas blank ({sankey_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "02_flow_sankey.png")

    cdp.eval("document.querySelector('#flow-mode-group [data-flow=\"institution_flow\"]').click()")
    wait_ms(250)
    inst_flow_px = count_non_white_pixels(cdp, "flow-canvas-base")
    assert inst_flow_px > 400, f"Institution Flow Sankey blank ({inst_flow_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "02b_flow_institution.png")

    cdp.eval("document.querySelector('#flow-mode-group [data-flow=\"network\"]').click()")
    wait_ms(250)
    net_px = count_non_white_pixels(cdp, "flow-canvas-base")
    assert net_px > 250, f"Network graph canvas blank ({net_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "03_flow_network.png")

    cdp.eval("document.querySelector('#flow-mode-group [data-flow=\"capital_flow\"]').click()")
    wait_ms(250)
    cap_px = count_non_white_pixels(cdp, "flow-canvas-base")
    assert cap_px > 300, f"Capital flow Sankey blank ({cap_px})"
    print(f"[PASS] 3. Accounts & Flow canvases OK (sankey={sankey_px}, inst_flow={inst_flow_px}, network={net_px}, capital={cap_px})")

    # === 4. Holdings View (Squarified Treemap + Table + Hover Open Time/Price across all 3 modes) ===
    cdp.eval("window.__MYNETWORTH__.setView('holdings')")
    wait_ms(300)
    tm_px = count_non_white_pixels(cdp, "tm-canvas-base")
    rows_cnt = cdp.eval("document.querySelectorAll('#holdings-tbody tr').length")
    assert tm_px > 500, f"Treemap canvas blank ({tm_px})"
    assert rows_cnt >= 20, f"Expected >=20 position rows, got {rows_cnt}"
    # Verify upper-left corner of largest Holdings Map tile renders the portfolio weight badge (contrasting pill + white digits)
    ul_badge = cdp.eval("""(() => {
      const c = document.getElementById('tm-canvas-base');
      const ctx = c.getContext('2d');
      const dpr = window.devicePixelRatio || 1;
      const sx = Math.round(11 * dpr), sy = Math.round(11 * dpr);
      const sw = Math.round(46 * dpr), sh = Math.round(18 * dpr);
      const img = ctx.getImageData(sx, sy, sw, sh).data;
      let bright = 0, total = 0;
      for (let i = 0; i < img.length; i += 4) {
        total++;
        if (img[i] > 215 && img[i + 1] > 215 && img[i + 2] > 215) bright++;
      }
      return { bright, total };
    })()""")
    assert ul_badge["bright"] >= 18, f"Expected upper-left portfolio weight text in Holdings Map tile: {ul_badge}"
    sample_h = cdp.eval("window.__MYNETWORTH__.getState().sampleHoldings")
    assert sample_h and all(h.get("openTime") and h.get("openPrice", 0) > 0 for h in sample_h), f"Missing openTime/openPrice on holdings: {sample_h}"
    # Verify Today's Profit vs yesterday's close differs from vs-cost % on holdings with non-zero unrealized gain!
    assert any(abs(h["dayGainClosePct"] - h["dayGainPct"]) > 0.05 for h in sample_h), f"Expected dayGainClosePct (vs prev close) to differ from dayGainPct (vs cost): {sample_h}"
    tmbox = cdp.eval("(() => { const r = document.getElementById('tm-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.10, y: r.top + r.height*0.40, smallX: r.left + r.width*0.92, smallY: r.top + r.height*0.90}; })()")
    def count_overlay_opaque_px():
      return cdp.eval("""(() => {
        const c = document.getElementById('tm-canvas-overlay');
        const ctx = c.getContext('2d');
        const d = ctx.getImageData(0, 0, c.width, c.height).data;
        let n = 0;
        for (let i = 3; i < d.length; i += 4) if (d[i] > 20) n++;
        return n;
      })()""")
    # 4a. Hovering a tile renders the floating pop-up detail window across all 3 color modes!
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": tmbox["x"], "y": tmbox["y"]})
    wait_ms(120)
    tm_ov_modes = {}
    for m_key in ("totalGainPct", "dayGainPct", "assetClass"):
      cdp.eval(f"document.querySelector('#tm-color-group [data-metric=\"{m_key}\"]').click()")
      wait_ms(100)
      tm_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
      assert tm_st["hoveredIdx"] >= 0 and tm_st["activePopup"], f"Expected hover pop-up in mode {m_key}: {tm_st}"
      row_keys = [row["k"] for row in tm_st["activePopup"]["rows"]]
      for req_k in ("Market Value", "Portfolio Weight", "Open Time", "Open Price", "Total P&L", "Today's Profit", "Asset Class"):
        assert req_k in row_keys, f"Pop-up window missing '{req_k}': {row_keys}"
      tm_ov_modes[m_key] = count_overlay_opaque_px()
      assert tm_ov_modes[m_key] > 12000, f"Pop-up window opaque area too small in mode {m_key}: {tm_ov_modes[m_key]}"
    cdp.eval("document.querySelector('#tm-color-group [data-metric=\"totalGainPct\"]').click()")
    wait_ms(100)
    norm_popup_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    norm_popup_box = norm_popup_st["activePopup"]["box"]
    norm_popup_px = count_overlay_opaque_px()
    assert norm_popup_box and norm_popup_box["scale"] == 1 and norm_popup_box["w"] >= 150, norm_popup_st
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "04_holdings_popup.png")
    # 4b. Maximizing Holdings Map enlarges the pop-up window proportionally without clipping, and restoring shrinks it back
    cdp.eval("document.getElementById('btn-hld-map-max').click()")
    wait_ms(220)
    tmbox_max = cdp.eval("(() => { const r = document.getElementById('tm-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.15, y: r.top + r.height*0.40}; })()")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": tmbox_max["x"], "y": tmbox_max["y"]})
    wait_ms(120)
    max_popup_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    max_popup_box = max_popup_st["activePopup"]["box"]
    max_popup_px = count_overlay_opaque_px()
    assert max_popup_st["panelMaximized"] is True and max_popup_box, max_popup_st
    assert max_popup_box["scale"] >= 1.35, f"Expected maximized pop-up scale >= 1.35, got {max_popup_box}"
    assert max_popup_box["w"] >= norm_popup_box["w"] * 1.30 and max_popup_box["h"] >= norm_popup_box["h"] * 1.30, (norm_popup_box, max_popup_box)
    assert max_popup_px > norm_popup_px * 1.65, f"Expected maximized pop-up pixel area to grow substantially: norm={norm_popup_px}, max={max_popup_px}"
    assert max_popup_box["x"] >= 0 and max_popup_box["y"] >= 0 and max_popup_box["x"] + max_popup_box["w"] <= max_popup_st["canvasW"] and max_popup_box["y"] + max_popup_box["h"] <= max_popup_st["canvasH"], (max_popup_box, max_popup_st)
    # Restore Holdings Map back to normal layout and confirm pop-up returns to normal 1x size
    cdp.eval("document.getElementById('btn-hld-map-max').click()")
    wait_ms(220)
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": tmbox["x"], "y": tmbox["y"]})
    wait_ms(100)
    restored_popup_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    assert restored_popup_st["panelMaximized"] is False and restored_popup_st["activePopup"]["box"]["scale"] == 1, restored_popup_st
    # 4c. Hovering a small tile also shows full legible pop-up window cleanly
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": tmbox["smallX"], "y": tmbox["smallY"]})
    wait_ms(100)
    small_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    assert small_st["activePopup"] and small_st["activePopup"]["symbol"], small_st
    assert count_overlay_opaque_px() > 12000
    # 4d. Clicking/tapping a tile pins its pop-up window (for touch/mobile) and Escape dismisses it cleanly
    cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": tmbox["smallX"], "y": tmbox["smallY"], "button": "left", "clickCount": 1})
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": tmbox["smallX"], "y": tmbox["smallY"], "button": "left", "clickCount": 1})
    wait_ms(100)
    pin_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    assert pin_st["pinnedIdx"] >= 0 and pin_st["activePopup"], pin_st
    cdp.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
    wait_ms(100)
    esc_st = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
    assert esc_st["pinnedIdx"] == -1 and esc_st["activePopup"] is None, esc_st
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "04_holdings.png")
    print(f"[PASS] 4. Holdings Treemap Hover/Tap Pop-Up Window & Ledger OK (tm_px={tm_px}, rows={rows_cnt}, popup_ov={tm_ov_modes}, maxPopup={max_popup_box['w']}x{max_popup_box['h']}@{max_popup_box['scale']}x vs norm={norm_popup_box['w']}x{norm_popup_box['h']}, smallSym={small_st['activePopup']['symbol']})")

    # === 5. Trading & Orders View (incl. Monthly P&L $ and % Toggle) ===
    cdp.eval("window.__MYNETWORTH__.setView('trading')")
    wait_ms(300)
    tr_px = count_non_white_pixels(cdp, "tr-canvas-base")
    rt_cnt = cdp.eval("document.querySelectorAll('#trading-tbody tr').length")
    assert tr_px > 200, f"Trading P&L canvas blank ({tr_px})"
    assert rt_cnt >= 10, f"Expected >=10 FIFO round-trips, got {rt_cnt}"
    # Monthly P&L unit toggle hidden in Cumulative P&L mode, visible in Monthly P&L mode
    assert cdp.eval("document.getElementById('tr-monthly-unit').hidden") is True
    cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"monthly\"]').click()")
    wait_ms(160)
    assert cdp.eval("document.getElementById('tr-monthly-unit').hidden") is False
    mo_dol_st = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
    assert mo_dol_st["kind"] == "monthly" and mo_dol_st["monthlyUnit"] == "dollar" and len(mo_dol_st["monthlyItems"]) >= 2, mo_dol_st
    for mi in mo_dol_st["monthlyItems"]:
      assert mi["basis"] > 0 and mi["basisType"] in ("balance", "cost", "portfolio"), mi
      assert abs(mi["pnlPct"] - round((mi["pnl"] / mi["basis"]) * 100.0, 2)) <= 0.02, mi
    # Switch Monthly P&L to percentage (%) mode -> redraws bars & hover tooltip cleanly!
    cdp.eval("document.querySelector('#tr-monthly-unit .seg-btn[data-unit=\"pct\"]').click()")
    wait_ms(180)
    mo_pct_st = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
    assert mo_pct_st["kind"] == "monthly" and mo_pct_st["monthlyUnit"] == "pct", mo_pct_st
    mo_pct_px = count_non_white_pixels(cdp, "tr-canvas-base")
    assert mo_pct_px > 200, f"Monthly P&L (%) canvas blank ({mo_pct_px})"
    mo_hov_px = cdp.eval("""(() => {
      const ov = document.getElementById('tr-canvas-overlay');
      const r = ov.getBoundingClientRect();
      ov.dispatchEvent(new MouseEvent('mousemove', { clientX: r.left + r.width * 0.45, clientY: r.top + r.height * 0.5, bubbles: true }));
      const ctx = ov.getContext('2d');
      const d = ctx.getImageData(0, 0, ov.width, ov.height).data;
      let n = 0;
      for (let i = 3; i < d.length; i += 16) if (d[i] > 20) n++;
      return n;
    })()""")
    assert mo_hov_px > 180, f"Monthly P&L (%) hover tooltip blank ({mo_hov_px})"
    # Verify Aggregated Trades tab parity & PNG snapshot in Monthly P&L (%) mode
    cdp.eval("document.querySelector('#tr-ledger-tabs .seg-btn[data-tab=\"aggregated\"]').click()")
    wait_ms(160)
    mo_agg_st = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
    assert mo_agg_st["kind"] == "monthly" and mo_agg_st["monthlyUnit"] == "pct" and len(mo_agg_st["monthlyItems"]) >= 2, mo_agg_st
    mo_snap = cdp.eval("window.__MYNETWORTH__.renderChartSnapshot('trading')")
    assert mo_snap["width"] > 400 and mo_snap["dataUrl"].startswith("data:image/png;base64,"), mo_snap
    # Restore default Trading chart/tab state before screenshot & subsequent tests
    cdp.eval("document.querySelector('#tr-ledger-tabs .seg-btn[data-tab=\"roundtrips\"]').click()")
    cdp.eval("document.querySelector('#tr-monthly-unit .seg-btn[data-unit=\"dollar\"]').click()")
    cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"equity\"]').click()")
    wait_ms(150)
    assert cdp.eval("document.getElementById('tr-monthly-unit').hidden") is True
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "05_trading.png")
    print(f"[PASS] 5. Trading FIFO P&L Curve, Monthly P&L ($ & %) & Ledger OK (tr_px={tr_px}, mo_pct_px={mo_pct_px}, months={len(mo_pct_st['monthlyItems'])}, roundtrips={rt_cnt})")

    # === 6. Cash Flow & Statements Views ===
    cdp.eval("window.__MYNETWORTH__.setView('cashflow')")
    wait_ms(250)
    cf_px = count_non_white_pixels(cdp, "cf-canvas-base")
    assert cf_px > 200, f"Cash Flow canvas blank ({cf_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "06_cashflow.png")

    # === 6b. Spending & Income View (Monthly / Category / Institution + Donut + Ledger) ===
    cdp.eval("window.__MYNETWORTH__.setView('spending')")
    wait_ms(250)
    sp_px = count_non_white_pixels(cdp, "spend-canvas-base")
    sp_donut_px = count_non_white_pixels(cdp, "spend-donut-base")
    sp_rows = cdp.eval("document.querySelectorAll('#spend-tbody tr').length")
    assert sp_px > 180, f"Spending monthly canvas blank ({sp_px})"
    assert sp_donut_px > 100, f"Spending donut canvas blank ({sp_donut_px})"
    assert sp_rows >= 10, f"Expected >=10 spending/income rows in sample data, got {sp_rows}"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "06b_spending.png")
    cdp.eval("document.querySelector('#spend-mode-group [data-mode=\"category\"]').click()")
    wait_ms(120)
    assert count_non_white_pixels(cdp, "spend-canvas-base") > 150
    cdp.eval("document.querySelector('#spend-mode-group [data-mode=\"institution\"]').click()")
    wait_ms(120)
    assert count_non_white_pixels(cdp, "spend-canvas-base") > 150
    cdp.eval("document.querySelector('#spend-mode-group [data-mode=\"monthly\"]').click()")

    # Verify Transactions sorting: default Date desc (newest on top) -> Date asc -> Amount desc (largest) -> Amount asc (smallest) -> dropdown restore
    def _read_spend_rows():
      return cdp.eval("""(() => {
        const rows = Array.from(document.querySelectorAll('#spend-tbody tr')).filter(tr => tr.children.length === 6);
        return {
          sort: window.__MYNETWORTH__.getState().spendSort,
          selVal: (document.getElementById('spend-sort-sel') || {}).value || '',
          dateCls: (document.querySelector('#spend-table thead th[data-sort="date"]') || {}).className || '',
          amtCls: (document.querySelector('#spend-table thead th[data-sort="amount"]') || {}).className || '',
          dates: rows.map(tr => tr.children[0].textContent.trim()),
          amts: rows.map(tr => {
            const raw = tr.children[5].textContent.replace(/[^0-9.-]/g, '');
            return Number(raw || 0);
          }),
        };
      })()""")

    s_def = _read_spend_rows()
    assert s_def["sort"] == {"key": "date", "dir": "desc"} and s_def["selVal"] == "date_desc", s_def
    assert "active-sort" in s_def["dateCls"] and "desc" in s_def["dateCls"], s_def
    assert all(s_def["dates"][i] >= s_def["dates"][i + 1] for i in range(len(s_def["dates"]) - 1)), f"Default date desc order violated: {s_def['dates'][:8]}"

    cdp.eval("document.querySelector('#spend-table thead th[data-sort=\"date\"]').click()")
    wait_ms(100)
    s_dasc = _read_spend_rows()
    assert s_dasc["sort"] == {"key": "date", "dir": "asc"} and s_dasc["selVal"] == "date_asc", s_dasc
    assert "active-sort" in s_dasc["dateCls"] and "asc" in s_dasc["dateCls"], s_dasc
    assert all(s_dasc["dates"][i] <= s_dasc["dates"][i + 1] for i in range(len(s_dasc["dates"]) - 1)), f"Date asc order violated: {s_dasc['dates'][:8]}"
    assert s_dasc["dates"][0] < s_def["dates"][0], (s_dasc["dates"][0], s_def["dates"][0])

    cdp.eval("document.querySelector('#spend-table thead th[data-sort=\"amount\"]').click()")
    wait_ms(100)
    s_adesc = _read_spend_rows()
    assert s_adesc["sort"] == {"key": "amount", "dir": "desc"} and s_adesc["selVal"] == "amount_desc", s_adesc
    assert "active-sort" in s_adesc["amtCls"] and "desc" in s_adesc["amtCls"], s_adesc
    abs_desc = [abs(x) for x in s_adesc["amts"]]
    assert all(abs_desc[i] >= abs_desc[i + 1] for i in range(len(abs_desc) - 1)), f"Amount desc order violated: {s_adesc['amts'][:8]}"
    assert abs_desc[0] > abs_desc[-1], (abs_desc[0], abs_desc[-1])

    # Check Spending-only tab while sorted Amount desc puts the largest expense outflow on top
    cdp.eval("document.querySelector('#spend-type-tabs [data-stype=\"spending\"]').click()")
    wait_ms(100)
    s_sp_adesc = _read_spend_rows()
    sp_abs = [abs(x) for x in s_sp_adesc["amts"]]
    assert len(sp_abs) >= 5 and all(sp_abs[i] >= sp_abs[i + 1] for i in range(len(sp_abs) - 1)), s_sp_adesc["amts"][:8]
    cdp.eval("document.querySelector('#spend-type-tabs [data-stype=\"all\"]').click()")
    wait_ms(100)

    cdp.eval("document.querySelector('#spend-table thead th[data-sort=\"amount\"]').click()")
    wait_ms(100)
    s_aasc = _read_spend_rows()
    assert s_aasc["sort"] == {"key": "amount", "dir": "asc"} and s_aasc["selVal"] == "amount_asc", s_aasc
    abs_asc = [abs(x) for x in s_aasc["amts"]]
    assert all(abs_asc[i] <= abs_asc[i + 1] for i in range(len(abs_asc) - 1)), f"Amount asc order violated: {s_aasc['amts'][:8]}"
    assert abs_asc[0] <= abs_desc[0], (abs_asc[0], abs_desc[0])

    # Restore via #spend-sort-sel dropdown back to date_desc and verify Chinese labels + 0px mobile overflow
    cdp.eval("""(() => {
      const sel = document.getElementById('spend-sort-sel');
      sel.value = 'date_desc';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    wait_ms(100)
    s_rest = _read_spend_rows()
    assert s_rest["sort"] == {"key": "date", "dir": "desc"} and s_rest["dates"][0] == s_def["dates"][0], s_rest
    cdp.eval("window.__MYNETWORTH__.setLang('zh')")
    wait_ms(120)
    zh_sort_opts = cdp.eval("Array.from(document.querySelectorAll('#spend-sort-sel option')).map(o => o.textContent)")
    assert any("日期（最新优先）" in x for x in zh_sort_opts) and any("金额（由大到小）" in x for x in zh_sort_opts), zh_sort_opts
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
    wait_ms(120)
    ovf_sp_sort = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
    assert ovf_sp_sort <= 1, f"Mobile horizontal overflow on Spending sort controls: {ovf_sp_sort}px"
    cdp.call("Emulation.clearDeviceMetricsOverride")
    cdp.eval("window.__MYNETWORTH__.setLang('en')")
    wait_ms(100)
    print(f"[PASS] 6b. Spending & Income Canvases, Ledger & Date/Amount Sorting OK (sp_px={sp_px}, donut={sp_donut_px}, rows={sp_rows}, maxAmt=${abs_desc[0]:,.2f}, zh + mobile 0px)")

    # === 6c. Retirement Plan, Calculator & Net Worth Projection View ===
    cdp.eval("document.querySelector('#view-tabs [data-view=\"retirement\"]').click()")
    wait_ms(280)
    ret_px = count_non_white_pixels(cdp, "ret-canvas-base")
    ret_info = cdp.eval("""(() => ({
      rows: document.querySelectorAll('#ret-tbody tr').length,
      success: document.getElementById('ret-kpi-success')?.textContent || '',
      retire: document.getElementById('ret-kpi-retire')?.textContent || '',
      fi: document.getElementById('ret-kpi-fi')?.textContent || '',
      safeSpend: document.getElementById('ret-kpi-safespend')?.textContent || '',
      legacy: document.getElementById('ret-kpi-legacy')?.textContent || '',
      summary: window.__MYNETWORTH__.getState().retirement,
    }))()""")
    assert ret_px > 250, f"Retirement projection canvas blank ({ret_px})"
    assert ret_info["rows"] >= 45, f"Expected >=45 yearly projection rows, got {ret_info['rows']}"
    assert ret_info["success"].endswith("%") and ret_info["summary"]["retireReal"] > 1000000, ret_info

    # Hover Retirement trajectory canvas to verify crosshair + tooltip
    rtbox = cdp.eval("(() => { const r = document.getElementById('ret-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.52, y: r.top + r.height*0.42}; })()")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": rtbox["x"], "y": rtbox["y"]})
    wait_ms(120)
    ret_ov_px = count_non_white_pixels(cdp, "ret-canvas-overlay")
    assert ret_ov_px > 20, f"Retirement hover overlay blank ({ret_ov_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "06c_retirement_trajectory.png")
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})

    # Verify By Tax Bucket & Retirement Cash Flow modes + Today's $ / Future $ toggle + live slider reactivity
    cdp.eval("document.querySelector('#ret-chart-mode [data-mode=\"buckets\"]').click()")
    wait_ms(150)
    ret_bkt_px = count_non_white_pixels(cdp, "ret-canvas-base")
    assert ret_bkt_px > 250, f"Retirement buckets canvas blank ({ret_bkt_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "06d_retirement_buckets.png")

    cdp.eval("document.querySelector('#ret-chart-mode [data-mode=\"cashflow\"]').click()")
    wait_ms(150)
    ret_cf_px = count_non_white_pixels(cdp, "ret-canvas-base")
    assert ret_cf_px > 180, f"Retirement cashflow canvas blank ({ret_cf_px})"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "06e_retirement_cashflow.png")

    cdp.eval("document.querySelector('#ret-chart-mode [data-mode=\"trajectory\"]').click()")
    cdp.eval("document.querySelector('#ret-dollars-mode [data-dollars=\"nominal\"]').click()")
    wait_ms(120)
    ret_nom_txt = cdp.eval("document.getElementById('ret-kpi-retire').textContent")
    assert ret_nom_txt != ret_info["retire"], f"Expected nominal display to differ from real ({ret_nom_txt} vs {ret_info['retire']})"
    cdp.eval("document.querySelector('#ret-dollars-mode [data-dollars=\"real\"]').click()")

    # Verify Past-Year Baseline (12M) card & automatic historical default estimation
    hist_chk = cdp.eval("""(() => {
      const st = window.__MYNETWORTH__.getState();
      return {
        boxHidden: Boolean(document.getElementById('ret-hist-box')?.hidden),
        inc: document.getElementById('ret-hist-inc')?.textContent || '',
        ret: document.getElementById('ret-hist-ret')?.textContent || '',
        note: document.getElementById('ret-hist-note')?.textContent || '',
        plan: st.retirementPlan,
        est: st.retirementEstimate,
        ty: st.trailingYear,
      };
    })()""")
    assert not hist_chk["boxHidden"], f"Expected Past-Year Baseline card to be visible: {hist_chk}"
    assert hist_chk["est"] and hist_chk["est"]["hasHistoricalEstimate"], hist_chk
    assert hist_chk["plan"]["annualContribution"] != 48000, f"Expected past-year estimated savings (not hardcoded $48k): {hist_chk['plan']}"
    assert hist_chk["plan"]["preRetireReturn"] != 7.0, f"Expected past-year blended return (not hardcoded 7.0%): {hist_chk['plan']}"

    # Test live spending shock lowers Monte Carlo success rate, Apply Estimates & Reset restore smart defaults
    base_sr = ret_info["summary"]["successRate"]
    cdp.eval("(() => { const inp = document.getElementById('ret-in-spend'); inp.value = '520000'; inp.dispatchEvent(new Event('input')); })()")
    wait_ms(120)
    shock_sr = cdp.eval("window.__MYNETWORTH__.getState().retirement.successRate")
    assert shock_sr < base_sr, f"Expected higher spend to reduce success rate ({shock_sr} vs {base_sr})"
    cdp.eval("document.getElementById('ret-apply-hist-btn').click()")
    wait_ms(120)
    applied_spend = cdp.eval("window.__MYNETWORTH__.getState().retirementPlan.annualRetirementSpend")
    assert applied_spend == hist_chk["est"]["plan"]["annualRetirementSpend"], (applied_spend, hist_chk["est"]["plan"])
    # Verify pre/post retire returns support up to 200% (slider & input), clamp >200% cleanly at 200%, and stay finite on canvas
    cdp.eval("""(() => {
      const pre = document.getElementById('ret-in-pre-ret');
      const post = document.getElementById('ret-in-post-ret');
      pre.value = '250'; pre.dispatchEvent(new Event('input'));
      post.value = '240'; post.dispatchEvent(new Event('input'));
    })()""")
    wait_ms(120)
    cap_ret = cdp.eval("""({
      plan: window.__MYNETWORTH__.getState().retirementPlan,
      retReal: window.__MYNETWORTH__.getState().retirement.retireReal,
      preMax: document.getElementById('ret-in-pre-ret').max,
      postMax: document.getElementById('ret-in-post-ret').max,
      preRngMax: document.getElementById('ret-rng-pre-ret').max,
      postRngMax: document.getElementById('ret-rng-post-ret').max,
    })""")
    assert cap_ret["plan"]["preRetireReturn"] == 200 and cap_ret["plan"]["postRetireReturn"] == 200 and cap_ret["retReal"] > 0, cap_ret
    assert cap_ret["preMax"] == "200" and cap_ret["postMax"] == "200" and cap_ret["preRngMax"] == "200" and cap_ret["postRngMax"] == "200", cap_ret
    assert count_non_white_pixels(cdp, "ret-canvas-base") > 200, "Retirement canvas blank at 200% return"
    cdp.eval("""(() => {
      const pre = document.getElementById('ret-in-pre-ret');
      const post = document.getElementById('ret-in-post-ret');
      pre.value = '28.5'; pre.dispatchEvent(new Event('input'));
      post.value = '22'; post.dispatchEvent(new Event('input'));
    })()""")
    wait_ms(120)
    hi_ret = cdp.eval("({ plan: window.__MYNETWORTH__.getState().retirementPlan, retReal: window.__MYNETWORTH__.getState().retirement.retireReal })")
    assert hi_ret["plan"]["preRetireReturn"] == 28.5 and hi_ret["plan"]["postRetireReturn"] == 22 and hi_ret["retReal"] > 0, hi_ret
    cdp.eval("document.getElementById('ret-reset-btn').click()")
    wait_ms(120)
    print(f"[PASS] 6c. Retirement Plan, Past-Year Estimator & Monte Carlo OK (traj={ret_px}, bkt={ret_bkt_px}, cf={ret_cf_px}, sr={base_sr}%->{shock_sr}%, estSave=${hist_chk['plan']['annualContribution']:,}, estRet={hist_chk['plan']['preRetireReturn']}%, rows={ret_info['rows']})")

    # === 6d. Unified Window Resizing Across All Applicable Multi-Panel Views ===
    multi_win_specs = [
        ("overview", "overview-grid", "us-rank-panel", "us-rank-stage", "us-rank-canvas-base", "ov-nw-panel"),
        ("overview", "overview-grid", "ov-movers-panel", "top-holdings-list", None, "ov-alloc-panel"),
        ("holdings", "holdings-layout", "hld-map-panel", "treemap-stage", "tm-canvas-base", "hld-table-panel"),
        ("holdings", "holdings-layout", "hld-table-panel", "holdings-table", None, "hld-map-panel"),
        ("cashflow", "cashflow-layout", "cf-chart-panel", "cf-stage", "cf-canvas-base", "cf-table-panel"),
        ("spending", "spending-layout", "sp-donut-card", "spend-donut-stage", "spend-donut-base", "sp-table-panel"),
        ("spending", "spending-layout", "sp-table-panel", "spend-table", None, "sp-chart-panel"),
        ("retirement", "retirement-layout", "ret-chart-panel", "ret-stage", "ret-canvas-base", "ret-controls-panel"),
        ("retirement", "retirement-layout", "ret-controls-panel", "ret-presets-group", None, "ret-table-panel"),
        ("assets", "assets-layout", "fa-chart-panel", "assets-stage", None, "fa-form-panel"),
        ("assets", "assets-layout", "fa-form-panel", "fa-form", None, "fa-list-panel"),
    ]
    for vk, layout_id, pid, body_id, cv_id, sib_id in multi_win_specs:
      cdp.eval(f"window.__MYNETWORTH__.setView({json.dumps(vk)})")
      wait_ms(150)
      # Minimize -> title bar only (<= 60px) and body collapses to 0px
      cdp.eval(f"document.querySelector('.win-ctrl-btn[data-win-act=\"min\"][data-win-target=\"{pid}\"]').click()")
      wait_ms(120)
      m_chk = cdp.eval(f"""(() => ({{
        st: window.__MYNETWORTH__.getState().panelWinState[{json.dumps(pid)}],
        pH: Math.round(document.getElementById({json.dumps(pid)}).getBoundingClientRect().height),
        bH: Math.round(document.getElementById({json.dumps(body_id)}).getBoundingClientRect().height),
      }}))()""")
      assert m_chk["st"] == "minimized" and m_chk["bH"] == 0 and m_chk["pH"] <= 60, (vk, pid, m_chk)

      # Maximize -> fills full parent layout space, hides sibling, and redraws canvas cleanly
      cdp.eval(f"document.querySelector('.win-ctrl-btn[data-win-act=\"max\"][data-win-target=\"{pid}\"]').click()")
      wait_ms(160)
      x_chk = cdp.eval(f"""(() => ({{
        st: window.__MYNETWORTH__.getState().panelWinState[{json.dumps(pid)}],
        lH: Math.round(document.getElementById({json.dumps(layout_id)}).getBoundingClientRect().height),
        pH: Math.round(document.getElementById({json.dumps(pid)}).getBoundingClientRect().height),
        sH: Math.round(document.getElementById({json.dumps(sib_id)}).getBoundingClientRect().height),
      }}))()""")
      assert x_chk["st"] == "maximized" and x_chk["sH"] == 0 and abs(x_chk["pH"] - x_chk["lH"]) <= 4 and x_chk["pH"] > 500, (vk, pid, x_chk)
      if cv_id:
        c_px = count_non_white_pixels(cdp, cv_id)
        assert c_px > 200, (vk, pid, cv_id, c_px)

      # Restore back to normal
      cdp.eval(f"document.querySelector('.win-ctrl-btn[data-win-act=\"max\"][data-win-target=\"{pid}\"]').click()")
      wait_ms(120)
      assert cdp.eval(f"window.__MYNETWORTH__.getState().panelWinState[{json.dumps(pid)}]") == "normal", (vk, pid)
    print(f"[PASS] 6d. Unified Multi-View Window Resizing OK ({len(multi_win_specs)} panels tested across Overview, Holdings, Cash Flow, Spending, Retirement & Fixed Assets)")

    cdp.eval("window.__MYNETWORTH__.setView('statements')")
    wait_ms(200)
    st_cnt = cdp.eval("document.querySelectorAll('#stmt-tbody tr').length")
    assert st_cnt == 24, f"Expected 24 statements, got {st_cnt}"
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "07_statements.png")
    print(f"[PASS] 6. Cash Flow & Statements OK (cf_px={cf_px}, stmts={st_cnt})")

    # === 7. Always-Masked Account Names + Privacy Mode (Dollars, Quantities & Last-4 Digits) & Sync Modal ===
    cdp.eval("window.__MYNETWORTH__.setView('overview')")
    wait_ms(150)
    # Even with Privacy Mode OFF, real account names MUST already be replaced by Account Type + •••• (like masked account numbers)!
    cdp.eval("document.querySelector('.rail-acct-card').click()")
    wait_ms(120)
    normal_check = cdp.eval("""(() => ({
      hdrLbl: document.getElementById('acct-btn-label')?.textContent || '',
      railTxt: document.getElementById('rail-accounts-list')?.textContent || '',
      railNames: Array.from(document.querySelectorAll('#rail-accounts-list .rail-acct-name')).map((el) => el.textContent || ''),
    }))()""")
    for leak_name in ["Individual - TOD", "Employer 401(k)", "Health Savings Account"]:
      assert leak_name not in normal_check["hdrLbl"], f"Raw account name leaked in header with privacy OFF: {normal_check['hdrLbl']!r}"
      assert leak_name not in normal_check["railTxt"], f"Raw account name leaked in rail with privacy OFF: {normal_check['railTxt'][:220]!r}"
    assert "••••" in normal_check["hdrLbl"], f"Expected masked account type label in header even with privacy OFF: {normal_check['hdrLbl']!r}"
    assert all("••••" in nm for nm in normal_check["railNames"]), f"Expected Account Type + •••• in rail even with privacy OFF: {normal_check['railNames']}"
    assert "9104" in normal_check["railTxt"], f"Expected masked last-4 account number visible when privacy OFF: {normal_check['railTxt'][:200]!r}"

    # Toggle Privacy Mode ON -> ALSO masks dollar amounts, quantities, and last-4 digits!
    cdp.eval("document.getElementById('privacy-btn').click()")
    wait_ms(180)
    nw_masked = cdp.eval("document.getElementById('kpi-networth').textContent")
    assert nw_masked == "$••••", f"Privacy mode failed to mask Net Worth: {nw_masked!r}"
    rank_priv = cdp.eval("({ med: document.getElementById('us-rank-med-val')?.textContent, gap: document.getElementById('us-rank-ms-gap')?.textContent })")
    assert rank_priv["med"] == "••×" and "$••••" in (rank_priv["gap"] or ""), f"Privacy mode failed to mask US Rank details: {rank_priv}"

    # Verify Accounts Rail, Header Scope, Allocation By Account, Holdings & Trading hide real account names & last-4 digits!
    priv_acct_check = cdp.eval("""(() => {
      const hdrLbl = document.getElementById('acct-btn-label')?.textContent || '';
      const railTxt = document.getElementById('rail-accounts-list')?.textContent || '';
      const railTitles = Array.from(document.querySelectorAll('#rail-accounts-list .rail-acct-name')).map((el) => el.getAttribute('title') || '').join(' | ');
      const railNames = Array.from(document.querySelectorAll('#rail-accounts-list .rail-acct-name')).map((el) => el.textContent || '');
      // Clear single-account scope back to All Accounts while staying in Privacy Mode
      document.querySelector('.rail-acct-card.active')?.click();
      // Switch Allocation Donut to By Account
      document.querySelector('#alloc-dim-group .seg-btn[data-dim="account"]')?.click();
      const allocTxt = document.getElementById('alloc-legend')?.textContent || '';
      // Switch Net Worth Trajectory to By Account
      document.querySelector('#nw-mode-group .seg-btn[data-mode="accounts"]')?.click();
      const nwLegTxt = document.getElementById('nw-legend-bar')?.textContent || '';
      // Check Holdings table
      window.__MYNETWORTH__.setView('holdings');
      const hldTxt = document.getElementById('holdings-tbody')?.textContent || '';
      // Check Trading table
      window.__MYNETWORTH__.setView('trading');
      const trTxt = document.getElementById('tr-tbody')?.textContent || '';
      // Restore Overview + default modes
      window.__MYNETWORTH__.setView('overview');
      document.querySelector('#alloc-dim-group .seg-btn[data-dim="assetClass"]')?.click();
      document.querySelector('#nw-mode-group .seg-btn[data-mode="total"]')?.click();
      return { hdrLbl, railTxt, railTitles, railNames, allocTxt, nwLegTxt, hldTxt, trTxt };
    })()""")
    wait_ms(120)
    raw_secrets = ["Individual - TOD", "Employer 401(k)", "Health Savings Account", "9104", "2931", "8209", "8201", "8312", "1442"]
    for field_name, txt in [
        ("header", priv_acct_check["hdrLbl"]),
        ("rail", priv_acct_check["railTxt"]),
        ("railTitles", priv_acct_check["railTitles"]),
        ("allocByAcct", priv_acct_check["allocTxt"]),
        ("nwLegendByAcct", priv_acct_check["nwLegTxt"]),
        ("holdings", priv_acct_check["hldTxt"]),
        ("trading", priv_acct_check["trTxt"]),
    ]:
      for leak in raw_secrets:
        assert leak not in txt, f"Privacy Mode leaked {leak!r} in {field_name}: {txt[:220]!r}"
    assert "••••" in priv_acct_check["hdrLbl"], f"Expected masked scoped header label: {priv_acct_check['hdrLbl']!r}"
    assert all("••••" in nm for nm in priv_acct_check["railNames"]), f"Expected Account Type + •••• in rail: {priv_acct_check['railNames']}"
    assert "••••" in priv_acct_check["railTxt"], priv_acct_check["railTxt"]

    # Toggle Privacy Mode OFF -> account names STAY masked (hideAccountNames defaults ON) while last-4 digits & dollar values return!
    cdp.eval("document.getElementById('privacy-btn').click()")
    wait_ms(150)
    rail_restored = cdp.eval("document.getElementById('rail-accounts-list')?.textContent || ''")
    assert "Individual - TOD" not in rail_restored and "••••" in rail_restored and "9104" in rail_restored, f"Unexpected rail after privacy OFF: {rail_restored[:220]!r}"

    # Test independent Hide Account Names toggle (#mask-acct-btn): turning OFF reveals real account names while Privacy Mode stays OFF!
    cdp.eval("document.getElementById('mask-acct-btn').click()")
    wait_ms(150)
    unmasked_check = cdp.eval("""(() => ({
      hideAccountNames: window.__MYNETWORTH__.getState().hideAccountNames,
      railTxt: document.getElementById('rail-accounts-list')?.textContent || '',
      btnPressed: document.getElementById('mask-acct-btn')?.getAttribute('aria-pressed'),
    }))()""")
    assert unmasked_check["hideAccountNames"] is False and unmasked_check["btnPressed"] == "false", unmasked_check
    assert "Individual - TOD" in unmasked_check["railTxt"] and "Employer 401(k)" in unmasked_check["railTxt"], unmasked_check

    # Turning Privacy Mode ON while hideAccountNames is OFF STILL masks account names (master shield),
    # and turning Privacy Mode back OFF preserves hideAccountNames=false (real names return)!
    cdp.eval("document.getElementById('privacy-btn').click()")
    wait_ms(150)
    assert "Individual - TOD" not in cdp.eval("document.getElementById('rail-accounts-list')?.textContent || ''")
    cdp.eval("document.getElementById('privacy-btn').click()")
    wait_ms(150)
    assert "Individual - TOD" in cdp.eval("document.getElementById('rail-accounts-list')?.textContent || ''")

    # Toggle #mask-acct-btn back ON (default hidden state)
    cdp.eval("document.getElementById('mask-acct-btn').click()")
    wait_ms(150)
    remasked_check = cdp.eval("""(() => ({
      hideAccountNames: window.__MYNETWORTH__.getState().hideAccountNames,
      railTxt: document.getElementById('rail-accounts-list')?.textContent || '',
    }))()""")
    assert remasked_check["hideAccountNames"] is True and "Individual - TOD" not in remasked_check["railTxt"], remasked_check

    cdp.eval("document.getElementById('open-sync-btn').click()")
    wait_ms(150)
    if args.screenshots_dir:
      cdp.screenshot(args.screenshots_dir / "08_sync_modal.png")
    cdp.eval("document.querySelector('[data-close=\"sync-modal\"]').click()")
    wait_ms(100)

    # Verify clicking an account in the right rail preserves exact scrollTop!
    rail_scroll_ok = cdp.eval("""(() => {
      const list = document.getElementById('rail-accounts-list');
      list.style.maxHeight = '160px';
      list.scrollTop = 180;
      const before = list.scrollTop;
      const cards = list.querySelectorAll('.rail-acct-card');
      const lastCard = cards[cards.length - 1];
      lastCard.click();
      const afterSelect = list.scrollTop;
      const isActive = lastCard.classList.contains('active');
      lastCard.click();
      const afterClear = list.scrollTop;
      list.style.maxHeight = '';
      return { before, afterSelect, afterClear, isActive };
    })()""")
    assert rail_scroll_ok["before"] > 50, rail_scroll_ok
    assert rail_scroll_ok["afterSelect"] == rail_scroll_ok["before"], rail_scroll_ok
    assert rail_scroll_ok["afterClear"] == rail_scroll_ok["before"], rail_scroll_ok
    assert rail_scroll_ok["isActive"] is True, rail_scroll_ok
    print(f"[PASS] 7. Privacy Mode, Sync Modal & Accounts Rail Scroll Preservation OK (scrollTop={rail_scroll_ok['before']})")

    # === 8. XSS Hardening + Client CSV Import & Deduplication ===
    xss_csv = (
        'Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total,Type\n'
        'Z999,<img src=x onerror="window.__XSS_FIRED__=1">Evil Acct,VOO,"<script>window.__XSS_FIRED__=2</script>Vanguard",10,$500,$5000,$4000,Cash\n'
    )
    summary = cdp.eval(f"window.__MYNETWORTH__.importCsvText('Portfolio_Positions_Dec-21-2026.csv', {json.dumps(xss_csv)})")
    wait_ms(200)
    xss_fired = cdp.eval("Boolean(window.__XSS_FIRED__)")
    assert not xss_fired, "XSS payload executed!"
    assert summary["clearedDemo"] is True
    assert summary["added"] == 1
    assert cdp.eval("window.__MYNETWORTH__.getState().totalNetWorth") == 5000

    # Also verify client-side Empower CSV imports (Transactions + Wide 2018-2026 Net Worth with liabilities)
    emp_wide = (
        "Date,Cash,Investments,Credit,Mortgage,Net Worth\n"
        "2018-01-31,$20000,$150000,$2000,$250000,-$82000\n"
        "2026-12-21,$60000,$750000,$5000,$180000,$625000\n"
    )
    emp_tx = (
        "Date,Account,Description,Category,Tags,Amount\n"
        "2018-03-15,Cash,Paycheck,Paychecks/Salary,,4200.00\n"
        "2026-11-20,Investments,VOO Dividend (VOO),Dividends,,250.00\n"
    )
    s_wide = cdp.eval(f"window.__MYNETWORTH__.importCsvText('Empower_NetWorth_2018_2026.csv', {json.dumps(emp_wide)})")
    s_tx = cdp.eval(f"window.__MYNETWORTH__.importCsvText('Empower_Transactions_2018_2026.csv', {json.dumps(emp_tx)})")
    wait_ms(180)
    assert s_wide["kind"] == "empower_balances_wide_csv", s_wide
    assert s_tx["kind"] == "empower_transactions_csv", s_tx
    assert s_tx["added"] == 2, s_tx
    st_after_emp = cdp.eval("window.__MYNETWORTH__.getState()")
    # 5000 (from earlier VOO) + 625000 (Empower Cash+Inv-Credit-Mortgage) = 630000
    assert abs(st_after_emp["totalNetWorth"] - 630000) < 0.01, st_after_emp

    # Also verify client-side native Bank of America Credit Card CSV & Citi CSV imports!
    bofa_cc = (
        "Posted Date,Reference Number,Payee,Address,Amount\n"
        "01/10/2026,111,STARBUCKS COFFEE,SEATTLE WA,-7.50\n"
        "01/20/2026,222,PAYMENT - THANK YOU,,200.00\n"
    )
    citi_cc = (
        "Status,Date,Description,Debit,Credit,Member Name\n"
        "Cleared,01/15/2026,TRADER JOES #42,84.25,,TEST USER\n"
    )
    s_bofa = cdp.eval(f"window.__MYNETWORTH__.importCsvText('BofA_6618.csv', {json.dumps(bofa_cc)})")
    s_citi = cdp.eval(f"window.__MYNETWORTH__.importCsvText('Citi_0830.csv', {json.dumps(citi_cc)})")
    assert s_bofa["kind"] == "bofa_card_csv" and s_bofa["added"] == 2, s_bofa
    assert s_citi["kind"] == "citi_csv" and s_citi["added"] == 1, s_citi
    print("[PASS] 8. XSS Hardening, Fidelity, Empower, BofA & Citi CSV Import OK")

    # === 9. Local HTTP Server + Auto-Ingest Watcher + SnapTrade Direct Sync + Live Fed Refresh UI E2E ===
    import io as _io
    import zipfile as _zipfile
    from py.fed_benchmarks import FED_DFA_ZIP_URL as _FED_DFA_URL, FED_SCF_INDEX_URL as _FED_SCF_IDX

    _mock_dfa_buf = _io.BytesIO()
    with _zipfile.ZipFile(_mock_dfa_buf, "w") as _zf:
      _zf.writestr("dfa-networth-levels-detail.csv", "\n".join([
          "Date,Category,Net worth,Household count",
          "2025:Q2,Bottom50,4168869,67315172",
          "2025:Q2,Next40,52207932,53826960",
          "2025:Q2,Next9,62934443,12107806",
          "2025:Q2,RemainingTop1,26057505,1209439",
          "2025:Q2,TopPt1,20524330,135741",
          "2027:Q1,Bottom50,4900000,67500000",
          "2027:Q1,Next40,58000000,54000000",
          "2027:Q1,Next9,76000000,12200000",
          "2027:Q1,RemainingTop1,32000000,1215000",
          "2027:Q1,TopPt1,25500000,137000",
      ]) + "\n")
    _mock_dfa_bytes = _mock_dfa_buf.getvalue()

    def _mock_fed_fetcher(url: str) -> bytes:
      if url == _FED_SCF_IDX:
        return b'<a href="/econres/files/scfp2025excel.zip">2025</a>'
      if url == _FED_DFA_URL:
        return _mock_dfa_bytes
      raise ValueError(f"Unexpected Fed URL {url}")

    _mock_fa_census = json.dumps({
        "result": {
            "addressMatches": [{
                "matchedAddress": "1600 AMPHITHEATRE PKWY, MOUNTAIN VIEW, CA, 94043",
                "addressComponents": {"city": "MOUNTAIN VIEW", "state": "CA", "zip": "94043"},
                "coordinates": {"x": -122.084, "y": 37.422},
            }]
        }
    }).encode("utf-8")
    _mock_fa_models = json.dumps({"Count": 2, "Results": [{"Model_Name": "Model Y"}, {"Model_Name": "Model 3"}]}).encode("utf-8")
    _mock_fa_zhvi = (
        "RegionID,SizeRank,RegionName,RegionType,StateName,State,City,Metro,CountyName,"
        "2024-11-30,2025-05-31,2025-11-30,2026-05-31,2026-11-30\n"
        "97564,120,94043,zip,CA,CA,Mountain View,San Jose,Santa Clara,1820000,1880000,1920000,1960000,2000000\n"
    ).encode("utf-8")

    def _mock_fa_fetcher(url: str) -> bytes:
      if "geocoding.geo.census.gov" in url:
        return _mock_fa_census
      return _mock_fa_models

    def _mock_fa_stream(url: str):
      return _io.BytesIO(_mock_fa_zhvi)

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      imp_dir = tmp / "imports"
      imp_dir.mkdir()
      (imp_dir / "Portfolio_Positions_Dec-21-2026.csv").write_text(
          "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total,Type\n"
          "Z777001,Individual - TOD,VTI,VANGUARD TOTAL STOCK,50,$300.00,$15000.00,$12000.00,Cash\n"
          "Z777001,Individual - TOD,SPAXX**,FIDELITY MONEY MARKET,,$1.00,$5000.00,$5000.00,Cash\n",
          encoding="utf-8",
      )
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp / "vault.json",
          imports_dir=imp_dir,
          archive_dir=tmp / "archive",
          snaptrade_config_path=tmp / "snaptrade_config.json",
          fed_cache_path=tmp / "fed_benchmarks.json",
          fed_fetcher=_mock_fed_fetcher,
          fixed_asset_fetcher=_mock_fa_fetcher,
          fixed_asset_stream_opener=_mock_fa_stream,
          watch_interval=1.0,
      )
      srv.watcher.scan_now()
      srv.watcher.start()
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      try:
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        wait_ms(600)
        s_state = cdp.eval("window.__MYNETWORTH__.getState()")
        assert s_state["serverMode"] is True, s_state
        assert s_state["isDemo"] is False, s_state
        assert s_state["totalNetWorth"] == 20000, s_state
        last_sync_txt = cdp.eval("document.getElementById('status-last-sync')?.textContent || ''")
        assert last_sync_txt.startswith("Updated ") and "UTC" not in last_sync_txt, f"Expected local time without UTC suffix, got {last_sync_txt!r}"

        # Verify Refresh Fed button is visible in server mode and dynamically upgrades to 2027 Q1 DFA!
        fed_btn_vis = cdp.eval("!document.getElementById('us-rank-refresh-btn').hidden")
        assert fed_btn_vis, "Expected Refresh Fed button visible in local server mode"
        cdp.eval("document.getElementById('us-rank-refresh-btn').click()")
        wait_ms(350)
        fed_after = cdp.eval("({ dfaLbl: document.getElementById('us-rank-btn-dfa')?.textContent, meta: document.getElementById('us-rank-source-meta')?.textContent, q: window.__MYNETWORTH__.getState().usRank?.dfaQuarter })")
        assert fed_after["q"] == "2027:Q1" and "2027 Q1 DFA" in (fed_after["dfaLbl"] or ""), f"Expected live Fed refresh to 2027:Q1, got {fed_after}"

        # Open Sync Fidelity modal in server mode -> defaults to Direct API Sync (SnapTrade OAuth) tab!
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(200)
        st_visible = cdp.eval("!document.getElementById('sync-tab-snaptrade').hidden && !document.getElementById('st-server-grid').hidden")
        assert st_visible, "SnapTrade Direct API tab should be visible in local server mode"
        # Verify Sync modal metadata grid (including long LAST SYNC local timestamp) never clips outside modal-card
        modal_fit = cdp.eval("""(() => {
          const el = document.getElementById('st-meta-last');
          const inst = document.getElementById('st-meta-insts');
          if (el) el.textContent = 'Dec 22, 2026, 10:08:23 AM PST';
          if (inst) inst.textContent = 'Bank of America, Charles Schwab, Citi, Fidelity';
          const card = document.querySelector('#sync-modal .modal-card');
          const grid = document.getElementById('st-server-grid');
          const mr = card.getBoundingClientRect();
          const lr = el.getBoundingClientRect();
          return { rightOver: +(lr.right - mr.right).toFixed(1), gridOverflow: grid.scrollWidth - grid.clientWidth };
        })()""")
        assert modal_fit["rightOver"] <= 1.0 and modal_fit["gridOverflow"] <= 1, f"Sync modal clipped: {modal_fit}"
        if args.screenshots_dir:
          cdp.screenshot(args.screenshots_dir / "09_snaptrade_modal.png")
        cdp.eval("document.querySelector('[data-close=\"sync-modal\"]').click()")
        wait_ms(120)

        # === 9b. Fixed Assets (House Address -> Zillow ZHVI + Car -> NHTSA vPIC) Server E2E ===
        cdp.eval("document.querySelector('#view-tabs [data-view=\"assets\"]').click()")
        wait_ms(200)
        cdp.eval("""(() => {
          document.getElementById('fa-address').value = '1600 Amphitheatre Pkwy, Mountain View, CA 94043';
          document.getElementById('fa-beds').value = '4';
          document.getElementById('fa-loan').value = '400000';
          document.getElementById('fa-purchase-price').value = '1550000';
          document.getElementById('fa-estimate-btn').click();
        })()""")
        wait_ms(350)
        est_house_v = int(float(cdp.eval("document.getElementById('fa-value').value || '0'")))
        assert est_house_v == 2000000, f"Expected online house estimate 2000000, got {est_house_v}"
        cdp.eval("document.getElementById('fa-save-btn').click()")
        wait_ms(300)

        # Add a 2023 Tesla Model Y via Car online estimation
        cdp.eval("""(() => {
          document.querySelector('#fa-kind-seg [data-kind="car"]').click();
          document.getElementById('fa-car-year').value = '2023';
          document.getElementById('fa-car-make').value = 'Tesla';
          document.getElementById('fa-car-model').value = 'Model Y';
          document.getElementById('fa-car-trim').value = 'mid';
          document.getElementById('fa-car-mileage').value = '28000';
          document.getElementById('fa-estimate-btn').click();
        })()""")
        wait_ms(300)
        est_car_v = int(float(cdp.eval("document.getElementById('fa-value').value || '0'")))
        assert 18000 <= est_car_v <= 42000, f"Unexpected car estimate: {est_car_v}"
        cdp.eval("document.getElementById('fa-save-btn').click()")
        wait_ms(300)

        fa_st = cdp.eval("""(() => ({
          count: window.__MYNETWORTH__.getState().fixedAssetCount,
          nw: window.__MYNETWORTH__.getState().totalNetWorth,
          cards: document.querySelectorAll('#fa-cards-list .fa-item-card').length,
          px: 0,
        }))()""")
        fa_px = count_non_white_pixels(cdp, "assets-canvas-base")
        assert fa_st["count"] == 2 and fa_st["cards"] == 2, fa_st
        # $20,000 initial portfolio + $1,600,000 home equity + est_car_v
        assert abs(fa_st["nw"] - (20000 + 1600000 + est_car_v)) < 5, (fa_st, est_car_v)
        assert fa_px > 180, f"Fixed Assets chart blank ({fa_px})"
        if args.screenshots_dir:
          cdp.screenshot(args.screenshots_dir / "09b_fixed_assets.png")

        # Toggle global switch OFF via Assets sliding switch -> Net Worth drops back to liquid $20,000
        cdp.eval("document.getElementById('fa-global-include-chk').click()")
        wait_ms(220)
        fa_off = cdp.eval("""(() => ({
          inc: window.__MYNETWORTH__.getState().includeFixedAssets,
          nw: window.__MYNETWORTH__.getState().totalNetWorth,
          count: window.__MYNETWORTH__.getState().fixedAssetCount,
          pill: document.getElementById('kpi-fa-toggle-lbl')?.textContent || '',
          status: document.getElementById('fa-master-status')?.textContent || '',
        }))()""")
        assert fa_off["inc"] is False and fa_off["nw"] == 20000 and fa_off["count"] == 2, fa_off
        assert fa_off["pill"] == "Fixed OFF" and "Excluded" in fa_off["status"], fa_off
        if args.screenshots_dir:
          cdp.screenshot(args.screenshots_dir / "09c_fixed_assets_off.png")

        # Toggle back ON via the global KPI card pill switch -> Net Worth restores immediately
        cdp.eval("document.getElementById('kpi-fa-toggle-btn').click()")
        wait_ms(220)
        fa_back = cdp.eval("({ inc: window.__MYNETWORTH__.getState().includeFixedAssets, nw: window.__MYNETWORTH__.getState().totalNetWorth, pill: document.getElementById('kpi-fa-toggle-lbl')?.textContent || '' })")
        assert fa_back["inc"] is True and abs(fa_back["nw"] - (20000 + 1600000 + est_car_v)) < 5 and fa_back["pill"] == "Fixed ON", fa_back
        print(f"[PASS] 9. Local Server, Watcher, Live Fed Refresh & Fixed Assets Toggle OK (house=${est_house_v:,}, car=${est_car_v:,}, ON=${fa_back['nw']:,.0f}, OFF=${fa_off['nw']:,.0f}, fa_px={fa_px})")
      finally:
        srv.watcher.stop()
        srv.shutdown()
        srv.server_close()

    # === 10. Non-blocking Background Sync Thread E2E (UI stays responsive while syncing!) ===
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from py.snaptrade_client import compute_snaptrade_signature

    test_key = "e2e_secret_key"

    class SlowMockSnapTrade(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/accounts/acct-1/positions/all"):
          time.sleep(0.75)  # Simulate slow SnapTrade API call!
        if self.path.startswith("/accounts/all"):
          payload = {"results": [{"kind": "investment", "id": "acct-1", "display_name": "Individual - TOD", "institution_account_id": "Z88888888", "masked_account_number": "•••8888", "raw_type": "INDIVIDUAL", "status": "open", "net_value": {"amount": "42000.00", "currency": "USD"}}]}
        elif self.path.startswith("/accounts/acct-1/balances/v2"):
          payload = {"account_id": "acct-1", "cash_or_margin": "cash", "net_value": {"amount": "42000.00", "currency": "USD"}, "cash": [{"currency": "USD", "amount": "2000.00"}]}
        elif self.path.startswith("/accounts/acct-1/positions/all"):
          payload = {"results": [{"instrument": {"kind": "etf", "symbol": "VOO", "description": "VANGUARD S&P 500"}, "units": "80", "price": "500.00", "cost_basis": "400.00", "cash_equivalent": False}]}
        elif self.path.startswith("/accounts/acct-1/transactions"):
          payload = {"data": [], "pagination": {"offset": 0, "limit": 1000, "total": 0}}
        elif self.path.startswith("/accounts/acct-1/orders/all"):
          payload = {"results": []}
        elif self.path.startswith("/accounts/acct-1/balanceHistory"):
          import datetime as _dt
          yday = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
          payload = {"history": [{"date": yday, "total_value": "40000.00"}], "currency": "USD"}
        elif self.path.startswith("/authorizations"):
          payload = [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
        else:
          payload = {}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    mock_st = ThreadingHTTPServer(("127.0.0.1", 0), SlowMockSnapTrade)
    mock_port = mock_st.server_address[1]
    threading.Thread(target=mock_st.serve_forever, daemon=True).start()

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      srv2 = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp / "vault.json",
          imports_dir=tmp / "imports",
          archive_dir=tmp / "archive",
          snaptrade_config_path=tmp / "snaptrade_config.json",
          snaptrade_base_url=f"http://127.0.0.1:{mock_port}",
          quote_fetcher=lambda syms: {
              "VOO": {"symbol": "VOO", "price": 510.0, "prevClose": 500.0, "change": 10.0, "changePct": 2.0}
          },
      )
      srv2.snaptrade_mgr.configure_and_register(client_id="E2E_CID", consumer_key=test_key)
      port2 = srv2.server_address[1]
      threading.Thread(target=srv2.serve_forever, daemon=True).start()
      try:
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port2}/"})
        wait_ms(500)
        # Click Sync modal -> verify 5-minute Market Open auto-sync option persists -> click Sync Now
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(120)
        open_opts = cdp.eval("Array.from(document.querySelectorAll('#st-auto-open-interval option')).map(o => o.value)")
        assert "5" in open_opts, f"Expected 5-minute option in Market Open auto-sync dropdown: {open_opts}"
        cdp.eval("""(() => {
          const sel = document.getElementById('st-auto-open-interval');
          sel.value = '5';
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        })()""")
        wait_ms(180)
        st_open5 = cdp.eval("window.__MYNETWORTH__.getState().snaptrade")
        assert st_open5 and st_open5.get("autoSyncMarketOpenMinutes") == 5, f"Expected autoSyncMarketOpenMinutes=5, got {st_open5}"
        # Reset back to manual before kicking off test sync so background timer doesn't interfere
        cdp.eval("""(() => {
          const sel = document.getElementById('st-auto-open-interval');
          sel.value = '0';
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        })()""")
        wait_ms(120)
        cdp.eval("document.getElementById('st-sync-now-btn').click()")
        wait_ms(120)
        is_syncing_mid = cdp.eval("Boolean(window.__MYNETWORTH__.getState().snaptrade && window.__MYNETWORTH__.getState().snaptrade.syncing)")
        assert is_syncing_mid, "Expected background sync to be actively running"
        # UI MUST remain completely responsive while background sync runs: close modal & switch to Holdings!
        cdp.eval("document.querySelector('[data-close=\"sync-modal\"]').click()")
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        assert cdp.eval("window.__MYNETWORTH__.getState().activeView") == "holdings"
        # Wait for background poll to deliver completed sync (42000 net worth)
        deadline = time.time() + 6.0
        final_nw = 0
        while time.time() < deadline:
          st = cdp.eval("window.__MYNETWORTH__.getState()")
          final_nw = st["totalNetWorth"]
          if not (st["snaptrade"] and st["snaptrade"]["syncing"]) and final_nw == 42000:
            break
          wait_ms(200)
        assert final_nw == 42000, f"Background sync did not update UI Net Worth (got {final_nw})"
        day_kpi = cdp.eval("({ val: document.getElementById('kpi-day')?.textContent, pct: document.getElementById('kpi-day-pct')?.textContent, ref: document.getElementById('kpi-day-ref')?.textContent })")
        assert day_kpi["val"] == "+$2,000.00" and "+5.00%" in (day_kpi["pct"] or "") and (day_kpi["ref"] or "").startswith("vs "), f"Expected Today's Change +$2,000.00 (+5.00%), got {day_kpi}"
        # Click Refresh Day % in Holdings view -> populates live Day P&L (+$800.00) & Day Return % (+2.00%)
        cdp.eval("document.querySelector('#tm-color-group [data-metric=\"dayGainPct\"]').click()")
        cdp.eval("document.getElementById('btn-refresh-quotes').click()")
        wait_ms(400)
        voo_day = cdp.eval("(() => { const p = (window.__MYNETWORTH__.getState() && Array.from(document.querySelectorAll('#holdings-tbody tr')).map(r => r.textContent).find(t => t.includes('VOO'))) || ''; return p; })()")
        assert "+$800.00" in voo_day, f"Expected VOO Day P&L +$800.00 after Refresh Day %, got {voo_day!r}"
        print(f"[PASS] 10. Non-blocking Background Sync & Live Holdings Day % E2E OK (NetWorth=$42,000, day={day_kpi['val']}, VOO=+$800.00)")

        # === 11. Non-blocking Background File Import Progress E2E ===
        cdp.eval("window.__MYNETWORTH__.setView('overview')")
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(120)
        cdp.eval("document.querySelector('[data-sync-tab=\"files\"]').click()")
        wait_ms(120)
        # Drop a synthetic 3,000-row Empower CSV via browser File + DataTransfer into #file-dropzone!
        cdp.eval("""(() => {
          const lines = ['Date,Account,Description,Category,Tags,Amount'];
          for (let i = 0; i < 3000; i++) {
            const dy = String((i % 28) + 1).padStart(2, '0');
            lines.push(`2025-06-${dy},Discover Card - Ending in 9984,Merchant ${i},Groceries,,-${(10 + (i % 50)).toFixed(2)}`);
          }
          const file = new File([lines.join('\\n') + '\\n'], 'Empower_Progress_Test.csv', { type: 'text/csv' });
          const dt = new DataTransfer();
          dt.items.add(file);
          const inp = document.getElementById('file-input');
          inp.files = dt.files;
          inp.dispatchEvent(new Event('change'));
        })()""")
        # Wait for background import to complete & auto-sync into UI
        deadline_imp = time.time() + 10.0
        final_tx = 0
        final_badge = ""
        while time.time() < deadline_imp:
          info = cdp.eval("""(() => ({
            txCount: window.__MYNETWORTH__.getState().txCount,
            imp: window.__MYNETWORTH__.getState().importStatus,
            badge: document.getElementById('imp-status-badge')?.textContent || '',
            fb: document.getElementById('import-feedback')?.textContent || '',
          }))()""")
          final_tx = info["txCount"]
          final_badge = info["badge"]
          if info["imp"] and not info["imp"]["importing"] and final_tx >= 3000:
            break
          wait_ms(150)
        assert final_tx >= 3000, f"Background import did not update UI txCount (got {final_tx})"
        assert final_badge == "Import Complete", f"Expected Import Complete badge, got {final_badge!r}"
        print(f"[PASS] 11. Non-blocking Background CSV Import Progress E2E OK (txCount={final_tx}, badge={final_badge!r})")

        # === 12. Performance, Zero-Recompute Tab Switching, Pagination & Web Worker E2E ===
        cdp.eval("document.querySelector('[data-close=\"sync-modal\"]').click()")
        wait_ms(350)  # allow idle Web Worker warm-up
        perf_check = cdp.eval(r"""(async () => {
          const before = window.__MYNETWORTH__.getState().analyticsStats;
          const t0 = performance.now();
          window.__MYNETWORTH__.setView("holdings");
          window.__MYNETWORTH__.setView("trading");
          window.__MYNETWORTH__.setView("overview");
          window.__MYNETWORTH__.setView("trading");
          const switch4Ms = +(performance.now() - t0).toFixed(2);
          const afterSwitch = window.__MYNETWORTH__.getState().analyticsStats;

          // Switch to All Activity tab and confirm progressive pagination caps initial DOM rows at <= 151 (not 3000!)
          document.querySelector("#tr-ledger-tabs [data-tab='orders']").click();
          const activityDomRows = document.querySelectorAll("#trading-tbody tr").length;

          // Trigger timeframe switch (1Y -> ALL) to verify Web Worker + LRU cache hits
          document.querySelector("#tf-group [data-tf='1Y']").click();
          await new Promise(r => setTimeout(r, 200));
          document.querySelector("#tf-group [data-tf='ALL']").click();
          await new Promise(r => setTimeout(r, 80));
          const afterTf = window.__MYNETWORTH__.getState().analyticsStats;

          window.__MYNETWORTH__.setView("overview");
          await new Promise(r => setTimeout(r, 80));
          return { before, afterSwitch, afterTf, switch4Ms, activityDomRows };
        })()""", await_promise=True)
        assert perf_check["afterSwitch"]["syncComputes"] == perf_check["before"]["syncComputes"], perf_check
        assert perf_check["activityDomRows"] <= 155, f"Expected paginated rows <= 155, got {perf_check['activityDomRows']}"
        assert perf_check["afterTf"]["workerReady"] is True, perf_check
        assert perf_check["afterTf"]["cacheHits"] >= 1, perf_check
        assert perf_check["switch4Ms"] < 250, perf_check
        print(f"[PASS] 12. Zero-Recompute Tab Switch, Pagination & Web Worker E2E OK (4 switches={perf_check['switch4Ms']}ms, domRows={perf_check['activityDomRows']}, workerComputes={perf_check['afterTf']['workerComputes']}, cacheHits={perf_check['afterTf']['cacheHits']})")

        # === 13. Clear Single Account Data (Rail Clear Button) & Fresh Re-Sync Isolation E2E ===
        cdp.eval("document.querySelector('.rail-acct-card[data-acct-id=\"Z88888888\"] .rail-acct-clear-btn').click()")
        wait_ms(120)
        confirm_title = cdp.eval("document.getElementById('confirm-title')?.textContent || ''")
        assert "Brokerage ••••" in confirm_title and "Individual - TOD" not in confirm_title, f"Expected masked single-account confirm modal, got {confirm_title!r}"
        cdp.eval("document.getElementById('confirm-ok').click()")
        wait_ms(350)
        after_clr = cdp.eval("""(() => ({
          nw: window.__MYNETWORTH__.getState().totalNetWorth,
          txCount: window.__MYNETWORTH__.getState().txCount,
          hasClearedPill: Boolean(document.querySelector('.rail-acct-card[data-acct-id="Z88888888"] .rail-cleared-pill')),
        }))()""")
        assert after_clr["nw"] == 0 and after_clr["txCount"] >= 3000 and after_clr["hasClearedPill"], after_clr
        # Re-sync -> Z88888888 repopulates cleanly ($42,000) & Cleared pill disappears while Discover 3,000 txs stay intact!
        cdp.eval("document.getElementById('quick-snap-sync-btn').click()")
        deadline_resync = time.time() + 6.0
        resynced_nw = 0
        while time.time() < deadline_resync:
          st = cdp.eval("window.__MYNETWORTH__.getState()")
          resynced_nw = st["totalNetWorth"]
          if not (st["snaptrade"] and st["snaptrade"]["syncing"]) and resynced_nw == 42000:
            break
          wait_ms(200)
        after_resync = cdp.eval("""(() => ({
          nw: window.__MYNETWORTH__.getState().totalNetWorth,
          txCount: window.__MYNETWORTH__.getState().txCount,
          hasClearedPill: Boolean(document.querySelector('.rail-acct-card[data-acct-id="Z88888888"] .rail-cleared-pill')),
        }))()""")
        assert after_resync["nw"] == 42000 and after_resync["txCount"] >= 3000 and not after_resync["hasClearedPill"], after_resync
        print(f"[PASS] 13. Clear Single Account & Fresh Re-Sync Isolation E2E OK (cleared=$0/txs={after_clr['txCount']} -> resynced=${after_resync['nw']:,.0f}/txs={after_resync['txCount']})")
      finally:
        srv2.shutdown()
        srv2.server_close()
        mock_st.shutdown()
        mock_st.server_close()

      # === 14. Plaid Trial OAuth Tab (Bank of America Hosted Link + Background Sync) E2E ===
      from http.server import BaseHTTPRequestHandler as _PlBaseH, ThreadingHTTPServer as _PlSrv
      import datetime as _pdt

      _pl_today = _pdt.date.today().isoformat()
      _pl_yest = (_pdt.date.today() - _pdt.timedelta(days=1)).isoformat()

      class _MockPlaid(_PlBaseH):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
          pass

        def do_POST(self) -> None:  # noqa: N802
          ln = int(self.headers.get("Content-Length") or "0")
          req = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
          if self.path == "/institutions/get_by_id":
            payload = {"institution": {"institution_id": "ins_1", "name": "Bank of America"}}
          elif self.path == "/link/token/create":
            payload = {"link_token": "link-prod-e2e", "hosted_link_url": "https://link.plaid.com/hosted?token=link-prod-e2e"}
          elif self.path == "/link/token/get":
            payload = {
                "link_token": req.get("link_token"),
                "link_sessions": [{
                    "link_session_id": "e2e-s1",
                    "finished_at": "2026-12-22T21:00:00Z",
                    "results": {
                        "item_add_results": [{
                            "public_token": "public-prod-e2e",
                            "institution": {"institution_id": "ins_1", "name": "Bank of America"},
                            "accounts": [{"id": "pa_boa_1", "name": "Adv Plus Banking", "mask": "5753", "type": "depository", "subtype": "checking"}],
                        }]
                    },
                }],
            }
          elif self.path == "/item/public_token/exchange":
            payload = {"access_token": "access-prod-e2e", "item_id": "item_e2e_boa"}
          elif self.path == "/accounts/balance/get":
            payload = {
                "item": {"item_id": "item_e2e_boa", "institution_id": "ins_1"},
                "accounts": [
                    {"account_id": "pa_boa_1", "name": "Adv Plus Banking", "mask": "5753", "type": "depository", "subtype": "checking", "balances": {"current": 15000.0}},
                    {"account_id": "pa_boa_cc", "name": "Customized Cash Rewards", "mask": "6618", "type": "credit", "subtype": "credit card", "balances": {"current": 2000.0}},
                ],
            }
          elif self.path == "/transactions/sync":
            payload = {
                "added": [
                    {"transaction_id": "e2e_tx1", "account_id": "pa_boa_cc", "date": _pl_yest, "amount": 85.0, "pending": False, "merchant_name": "Trader Joe's", "name": "TRADER JOES #12", "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_GROCERIES"}},
                    {"transaction_id": "e2e_tx2", "account_id": "pa_boa_1", "date": _pl_yest, "amount": -3500.0, "pending": False, "merchant_name": "Employer Payroll", "name": "DIRECT DEPOSIT PAYROLL", "personal_finance_category": {"primary": "INCOME", "detailed": "INCOME_WAGES"}},
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "e2e_cur_1",
                "has_more": False,
            }
          else:
            payload = {}
          raw = json.dumps(payload).encode("utf-8")
          self.send_response(200)
          self.send_header("Content-Type", "application/json")
          self.send_header("Content-Length", str(len(raw)))
          self.end_headers()
          self.wfile.write(raw)

      mock_pl = _PlSrv(("127.0.0.1", 0), _MockPlaid)
      pl_port = mock_pl.server_address[1]
      threading.Thread(target=mock_pl.serve_forever, daemon=True).start()
      srv3 = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp / "vault3.json",
          imports_dir=tmp / "imp3",
          archive_dir=tmp / "arch3",
          snaptrade_config_path=tmp / "st3.json",
          plaid_config_path=tmp / "pl3.json",
          plaid_base_url=f"http://127.0.0.1:{pl_port}",
      )
      port3 = srv3.server_address[1]
      threading.Thread(target=srv3.serve_forever, daemon=True).start()
      try:
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port3}/"})
        wait_ms(450)
        # Open Sync modal -> switch to Plaid OAuth tab -> save Trial keys -> Connect -> verify auto-poll + BoA sync!
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(100)
        cdp.eval("document.querySelector('[data-sync-tab=\"plaid\"]').click()")
        wait_ms(100)
        cdp.eval("""(() => {
          document.getElementById('pl-client-id').value = 'e2e-plaid-cid';
          document.getElementById('pl-secret').value = 'e2e-plaid-sec';
          document.getElementById('pl-config-form').dispatchEvent(new Event('submit', { cancelable: true }));
        })()""")
        wait_ms(300)
        # Stub window.open so Chrome test stays in tab, then click Connect Bank -> poll completes & triggers sync!
        cdp.eval("window.__OPENED_PLAID_URL__ = null; window.open = (u) => { window.__OPENED_PLAID_URL__ = u; return null; };")
        cdp.eval("document.getElementById('pl-connect-btn').click()")
        wait_ms(250)
        opened_url = cdp.eval("window.__OPENED_PLAID_URL__")
        assert opened_url and "link.plaid.com/hosted" in opened_url, f"Expected Plaid Hosted Link URL, got {opened_url!r}"
        cdp.eval("document.getElementById('pl-poll-btn').click()")
        deadline_pl = time.time() + 6.0
        pl_nw = 0
        pl_txs = 0
        while time.time() < deadline_pl:
          st_pl = cdp.eval("window.__MYNETWORTH__.getState()")
          pl_nw = st_pl["totalNetWorth"]
          pl_txs = st_pl["txCount"]
          if st_pl.get("plaid") and not st_pl["plaid"]["syncing"] and st_pl["plaid"]["linkedItemsCount"] == 1 and pl_nw == 13000:
            break
          wait_ms(200)
        assert pl_nw == 13000 and pl_txs == 2, f"Expected Plaid BoA net worth $13,000 ($15k chk - $2k cc) & 2 txs, got nw={pl_nw}, txs={pl_txs}"
        pl_pill = cdp.eval("document.getElementById('pl-tab-pill')?.textContent || ''")
        assert pl_pill == "Connected", f"Expected Connected pill on Plaid tab, got {pl_pill!r}"
        print(f"[PASS] 14. Plaid Trial Hosted Link & Bank of America Sync E2E OK (NetWorth=${pl_nw:,.0f}, txs={pl_txs}, pill={pl_pill!r})")

        # === 15. Chinese (简体中文) UI & Lossless Bilingual Toggle E2E ===
        cdp.eval("document.querySelector('[data-close=\"sync-modal\"]')?.click()")
        wait_ms(80)
        cdp.eval("document.getElementById('lang-btn').click()")
        wait_ms(220)
        zh_check = cdp.eval("""(() => ({
          lang: window.__MYNETWORTH__.getState().lang,
          docLang: document.documentElement.lang,
          btnTxt: document.getElementById('lang-btn')?.textContent,
          ovTab: document.querySelector('[data-view="overview"]')?.textContent,
          holdTab: document.querySelector('[data-view="holdings"]')?.textContent,
          retTab: document.querySelector('[data-view="retirement"]')?.textContent,
          kpiNwLbl: document.querySelector('#kpi-networth')?.closest('.kpi-card')?.querySelector('.kpi-label')?.textContent,
          kpiDayLbl: document.querySelector('#kpi-day')?.closest('.kpi-card')?.querySelector('.kpi-label')?.textContent,
          syncBtn: document.querySelector('#open-sync-btn span:last-child')?.textContent,
        }))()""")
        assert zh_check["lang"] == "zh" and zh_check["docLang"] == "zh-CN", f"Expected zh/zh-CN, got {zh_check}"
        assert zh_check["btnTxt"] == "EN", f"Expected EN toggle button in zh mode, got {zh_check}"
        assert zh_check["ovTab"] == "总览" and zh_check["holdTab"] == "持仓" and zh_check["retTab"] == "退休规划", f"Expected Chinese nav tabs, got {zh_check}"
        assert zh_check["kpiNwLbl"] == "总净资产" and zh_check["kpiDayLbl"] == "今日变动", f"Expected Chinese KPI labels, got {zh_check}"
        assert zh_check["syncBtn"] == "同步账户", f"Expected Chinese Sync Accounts CTA, got {zh_check}"
        # Toggle back to English and verify lossless restoration
        cdp.eval("document.getElementById('lang-btn').click()")
        wait_ms(200)
        en_check = cdp.eval("""(() => ({
          lang: window.__MYNETWORTH__.getState().lang,
          btnTxt: document.getElementById('lang-btn')?.textContent,
          ovTab: document.querySelector('[data-view="overview"]')?.textContent,
          kpiNwLbl: document.querySelector('#kpi-networth')?.closest('.kpi-card')?.querySelector('.kpi-label')?.textContent,
          syncBtn: document.querySelector('#open-sync-btn span:last-child')?.textContent,
        }))()""")
        assert en_check["lang"] == "en" and en_check["btnTxt"] == "中文" and en_check["ovTab"] == "Overview" and en_check["kpiNwLbl"] == "Total Net Worth" and en_check["syncBtn"] == "Sync Accounts", f"English round-trip failed: {en_check}"
        print(f"[PASS] 15. Chinese (简体中文) Bilingual Toggle & Lossless Round-Trip E2E OK (zh={zh_check['ovTab']}/{zh_check['kpiNwLbl']}, en={en_check['ovTab']}/{en_check['kpiNwLbl']})")

        # === 16. Spending Per-Institution Account Selection & Server Persistence E2E ===
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(220)
        # Click Bank of America pill -> reveals per-institution account selector with 2 accounts (Checking + CC)
        cdp.eval("document.querySelector('#spend-inst-bar [data-spend-inst=\"Bank of America\"]')?.click()")
        wait_ms(180)
        before_sel = cdp.eval("""(() => ({
          chks: Array.from(document.querySelectorAll('#spend-acct-panel input[type="checkbox"]')).map(c => ({ id: c.dataset.spendAcctId, checked: c.checked })),
          count: document.getElementById('spend-count-pill')?.textContent,
        }))()""")
        assert len(before_sel["chks"]) == 2 and all(c["checked"] for c in before_sel["chks"]), f"Expected 2 checked BofA accounts, got {before_sel}"
        assert before_sel["count"] == "2", f"Expected 2 BofA spending/income rows before filtering, got {before_sel}"
        # Uncheck the first account -> persists immediately to server vault.json & filters Spending to 1 account!
        uncheck_id = before_sel["chks"][0]["id"]
        keep_id = before_sel["chks"][1]["id"]
        cdp.eval(f"document.querySelector('#spend-acct-panel input[data-spend-acct-id=\"{uncheck_id}\"]').click()")
        wait_ms(350)
        after_sel = cdp.eval("""(() => ({
          sel: window.__MYNETWORTH__.getState().spendAcctSelection,
          count: document.getElementById('spend-count-pill')?.textContent,
          meta: document.querySelector('#spend-acct-panel .spend-acct-group-meta')?.textContent,
        }))()""")
        assert after_sel["sel"].get("Bank of America") == [keep_id], f"Expected only {keep_id} selected, got {after_sel}"
        assert after_sel["count"] == "1" and "1/2" in (after_sel["meta"] or ""), f"Expected 1 filtered row & 1/2 selected, got {after_sel}"
        # Full page reload -> verify selection persisted cleanly from server vault.json!
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port3}/"})
        wait_ms(500)
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(220)
        reloaded_sel = cdp.eval("""(() => ({
          inst: window.__MYNETWORTH__.getState().spendInstFilter,
          sel: window.__MYNETWORTH__.getState().spendAcctSelection,
          count: document.getElementById('spend-count-pill')?.textContent,
          chks: Array.from(document.querySelectorAll('#spend-acct-panel input[type="checkbox"]')).map(c => ({ id: c.dataset.spendAcctId, checked: c.checked })),
        }))()""")
        assert reloaded_sel["inst"] == "Bank of America", f"Expected persisted inst filter, got {reloaded_sel}"
        assert reloaded_sel["sel"].get("Bank of America") == [keep_id], f"Expected persisted account selection after reload, got {reloaded_sel}"
        assert reloaded_sel["count"] == "1", f"Expected 1 row after reload, got {reloaded_sel}"
        chk_map = {c["id"]: c["checked"] for c in reloaded_sel["chks"]}
        assert chk_map.get(keep_id) is True and chk_map.get(uncheck_id) is False, f"Expected checkbox states persisted, got {reloaded_sel}"
        print(f"[PASS] 16. Spending Per-Institution Account Selection & Reload Persistence E2E OK (kept={keep_id}, count=2->1, persisted across reload)")
      finally:
        srv3.shutdown()
        srv3.server_close()
        mock_pl.shutdown()
        mock_pl.server_close()

    # === 17. Android Mobile UI (412x915 Portrait & 844x390 Landscape), Touch Scrubbing & Back Stack E2E ===
    cdp.call("Emulation.setDeviceMetricsOverride", {
        "width": 412, "height": 915, "deviceScaleFactor": 2.625, "mobile": True,
    })
    cdp.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
    cdp.call("Page.navigate", {"url": html_path.as_uri()})
    wait_ms(600)
    # Ensure clean demo portfolio on mobile test
    cdp.eval("localStorage.clear();")
    cdp.call("Page.reload", {"ignoreCache": True})
    wait_ms(600)

    mob_ov = cdp.eval("""(() => {
      const nav = document.getElementById('mobile-bottom-nav');
      const tabs = document.getElementById('view-tabs');
      const tfStrip = document.getElementById('mobile-tf-strip');
      const nwCard = document.querySelector('.kpi-card.kpi-primary');
      const nwRect = nwCard ? nwCard.getBoundingClientRect() : { width: 0 };
      const navRect = nav ? nav.getBoundingClientRect() : { height: 0 };
      return {
        navVisible: nav ? getComputedStyle(nav).display !== 'none' : false,
        navHeight: Math.round(navRect.height),
        desktopTabsHidden: tabs ? getComputedStyle(tabs).display === 'none' : false,
        tfStripVisible: tfStrip ? getComputedStyle(tfStrip).display !== 'none' : false,
        heroWidth: Math.round(nwRect.width),
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
        nwCanvasH: Math.round(document.getElementById('nw-canvas-base')?.getBoundingClientRect().height || 0),
      };
    })()""")
    assert mob_ov["navVisible"] and mob_ov["navHeight"] >= 50, f"Mobile bottom nav missing: {mob_ov}"
    assert mob_ov["desktopTabsHidden"], f"Desktop tabs should hide on mobile: {mob_ov}"
    assert mob_ov["tfStripVisible"], f"Mobile timeframe strip missing: {mob_ov}"
    assert mob_ov["heroWidth"] >= 360, f"Hero Net Worth card should span full width: {mob_ov}"
    assert mob_ov["overflowX"] <= 1, f"Horizontal overflow on mobile Overview: {mob_ov}"
    assert mob_ov["nwCanvasH"] >= 240, f"Net Worth mobile canvas too small: {mob_ov}"

    # Verify touch scrubbing on Net Worth canvas draws overlay tooltip without errors
    touch_ok = cdp.eval("""(() => {
      const ov = document.getElementById('nw-canvas-overlay');
      const r = ov.getBoundingClientRect();
      const mkTouch = (x, y) => new Touch({ identifier: 1, target: ov, clientX: x, clientY: y, pageX: x, pageY: y });
      const x1 = r.left + r.width * 0.45, y1 = r.top + r.height * 0.45;
      const x2 = r.left + r.width * 0.65, y2 = y1;
      ov.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, cancelable: true, touches: [mkTouch(x1, y1)], changedTouches: [mkTouch(x1, y1)] }));
      ov.dispatchEvent(new TouchEvent('touchmove', { bubbles: true, cancelable: true, touches: [mkTouch(x2, y2)], changedTouches: [mkTouch(x2, y2)] }));
      ov.dispatchEvent(new TouchEvent('touchend', { bubbles: true, cancelable: true, touches: [], changedTouches: [mkTouch(x2, y2)] }));
      const ctx = ov.getContext('2d');
      const img = ctx.getImageData(0, 0, ov.width, ov.height).data;
      let nonZero = 0;
      for (let i = 3; i < img.length; i += 16) if (img[i] > 0) nonZero++;
      return { nonZero, w: ov.width, h: ov.height };
    })()""")
    assert touch_ok["nonZero"] > 40, f"Touch scrub did not render crosshair/tooltip on Net Worth overlay: {touch_ok}"

    # Switch to Holdings via mobile bottom nav -> KPI strip hides, zero overflow, treemap renders
    cdp.eval("document.querySelector('[data-mnav=\"holdings\"]').click()")
    wait_ms(260)
    mob_hold = cdp.eval("""(() => ({
      view: window.__MYNETWORTH__.getState().activeView,
      kpiHidden: getComputedStyle(document.getElementById('kpi-strip')).display === 'none',
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      tmH: Math.round(document.getElementById('tm-canvas-base')?.getBoundingClientRect().height || 0),
    }))()""")
    assert mob_hold["view"] == "holdings" and mob_hold["kpiHidden"] and mob_hold["overflowX"] <= 1 and mob_hold["tmH"] >= 220, mob_hold

    # Open Accounts slide-over drawer -> verify open -> tap first account -> auto-closes & filters scope!
    cdp.eval("document.querySelector('[data-mnav=\"accounts\"]').click()")
    wait_ms(200)
    drawer_open = cdp.eval("document.getElementById('side-rail').classList.contains('mobile-open') && !document.getElementById('mobile-drawer-backdrop').hidden")
    assert drawer_open, "Accounts mobile drawer did not open"
    cdp.eval("document.querySelector('#rail-accounts-list .rail-acct-card')?.click()")
    wait_ms(260)
    after_acct_tap = cdp.eval("""(() => ({
      drawerClosed: !document.getElementById('side-rail').classList.contains('mobile-open'),
      scopeKind: window.__MYNETWORTH__.getState().scope.kind,
    }))()""")
    assert after_acct_tap["drawerClosed"] and after_acct_tap["scopeKind"] == "account", f"Expected drawer auto-close + account filter, got {after_acct_tap}"
    # Reset scope to All Accounts
    cdp.eval("document.querySelector('[data-mnav=\"accounts\"]').click()")
    wait_ms(140)
    cdp.eval("document.getElementById('rail-mobile-all-btn')?.click()")
    wait_ms(200)

    # Open More bottom sheet -> navigate to Retirement -> test Android Back handler unwinding!
    cdp.eval("document.querySelector('[data-mnav=\"more\"]').click()")
    wait_ms(180)
    more_open = cdp.eval("!document.getElementById('mobile-more-sheet').hidden")
    assert more_open, "More bottom sheet did not open"
    # Back #1 closes More sheet
    assert cdp.eval("window.__MYNETWORTH__.mobileBack()") is True
    assert cdp.eval("document.getElementById('mobile-more-sheet').hidden") is True
    # Reopen More -> switch to Retirement -> check zero overflow
    cdp.eval("document.querySelector('[data-mnav=\"more\"]').click()")
    wait_ms(120)
    cdp.eval("document.querySelector('[data-mview=\"retirement\"]').click()")
    wait_ms(280)
    mob_ret = cdp.eval("""(() => ({
      view: window.__MYNETWORTH__.getState().activeView,
      moreDotVisible: !document.getElementById('m-nav-more-dot').hidden,
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      retH: Math.round(document.getElementById('ret-canvas-base')?.getBoundingClientRect().height || 0),
    }))()""")
    assert mob_ret["view"] == "retirement" and mob_ret["moreDotVisible"] and mob_ret["overflowX"] <= 1 and mob_ret["retH"] >= 220, mob_ret
    # Back #2 returns from Retirement to Overview; Back #3 on Overview returns False (exit app)
    assert cdp.eval("window.__MYNETWORTH__.mobileBack()") is True
    wait_ms(160)
    assert cdp.eval("window.__MYNETWORTH__.getState().activeView") == "overview"
    assert cdp.eval("window.__MYNETWORTH__.mobileBack()") is False

    # Test Chinese bilingual labels on mobile bottom nav + More sheet
    cdp.eval("window.__MYNETWORTH__.setLang('zh')")
    wait_ms(180)
    mob_zh = cdp.eval("""(() => ({
      ov: document.querySelector('[data-mnav="overview"] .m-nav-lbl')?.textContent,
      hold: document.querySelector('[data-mnav="holdings"] .m-nav-lbl')?.textContent,
      spend: document.querySelector('[data-mnav="spending"] .m-nav-lbl')?.textContent,
      accts: document.querySelector('[data-mnav="accounts"] .m-nav-lbl')?.textContent,
      more: document.querySelector('[data-mnav="more"] .m-nav-lbl')?.textContent,
    }))()""")
    assert mob_zh == {"ov": "总览", "hold": "持仓", "spend": "收支", "accts": "账户", "more": "更多"}, f"Mobile ZH nav mismatch: {mob_zh}"
    cdp.eval("window.__MYNETWORTH__.setLang('en')")
    wait_ms(120)

    # Test Landscape phone viewport (844x390)
    cdp.call("Emulation.setDeviceMetricsOverride", {
        "width": 844, "height": 390, "deviceScaleFactor": 2.625, "mobile": True,
    })
    wait_ms(260)
    mob_land = cdp.eval("""(() => ({
      navVisible: getComputedStyle(document.getElementById('mobile-bottom-nav')).display !== 'none',
      navH: Math.round(document.getElementById('mobile-bottom-nav').getBoundingClientRect().height),
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      nwH: Math.round(document.getElementById('nw-canvas-base')?.getBoundingClientRect().height || 0),
    }))()""")
    assert mob_land["navVisible"] and mob_land["navH"] <= 50 and mob_land["overflowX"] <= 1 and mob_land["nwH"] >= 200, mob_land

    # Verify Standalone Android On-Device Engine Mode (android_mode=True) — SnapTrade/Plaid enabled natively,
    # zero desktop LAN sync UI, and desktop Folder Watcher hidden!
    with tempfile.TemporaryDirectory() as td_and:
      tmp_and = Path(td_and)
      srv_and = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp_and / "vault.json",
          imports_dir=tmp_and / "imports",
          archive_dir=tmp_and / "archive",
          snaptrade_config_path=tmp_and / "snaptrade_config.json",
          plaid_config_path=tmp_and / "plaid_config.json",
          fed_cache_path=tmp_and / "fed_benchmarks.json",
          android_mode=True,
      )
      port_and = srv_and.server_address[1]
      t_and = threading.Thread(target=srv_and.serve_forever, daemon=True)
      t_and.start()
      try:
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 412, "height": 915, "deviceScaleFactor": 2.625, "mobile": True,
        })
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port_and}/"})
        wait_ms(550)
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(200)
        and_check = cdp.eval("""(() => ({
          serverMode: window.__MYNETWORTH__.getState().serverMode,
          androidMode: window.__MYNETWORTH__.getState().androidMode,
          hasAndroidCls: document.body.classList.contains('is-android-app'),
          snapTradeLive: !document.getElementById('st-server-grid').hidden && document.getElementById('st-standalone-note').hidden,
          watcherHidden: getComputedStyle(document.getElementById('watcher-section')).display === 'none',
          noLanCard: !document.getElementById('mobile-lan-card') && !document.getElementById('android-lan-sync-section'),
          modeTxt: document.getElementById('status-mode-text')?.textContent || '',
        }))()""")
        assert and_check["serverMode"] and and_check["androidMode"] and and_check["hasAndroidCls"], and_check
        assert and_check["snapTradeLive"] and and_check["watcherHidden"] and and_check["noLanCard"], and_check
        assert "On-Device Engine" in and_check["modeTxt"], and_check
      finally:
        srv_and.shutdown()
        srv_and.server_close()

    # Restore desktop viewport
    cdp.call("Emulation.setTouchEmulationEnabled", {"enabled": False})
    cdp.call("Emulation.setDeviceMetricsOverride", {
        "width": 1480, "height": 920, "deviceScaleFactor": 1, "mobile": False,
    })
    print(f"[PASS] 17. Standalone Android App (412x915 & 844x390), On-Device Engine, Touch Scrubbing, Drawer, More Sheet & Back Stack E2E OK")

    # === 18. After-Hours & Pre-Market Next Trading Day Profit & Net Worth Estimate E2E ===
    with tempfile.TemporaryDirectory() as td_ext:
      tmp_ext = Path(td_ext)
      ext_imp = tmp_ext / "imports"
      ext_imp.mkdir()
      (ext_imp / "Portfolio_Positions_Dec-23-2026.csv").write_text(
          "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total,Type\n"
          "Z888001,Individual - TOD,NVDA,NVIDIA CORP,100,$140.00,$14000.00,$10000.00,Cash\n"
          "Z888001,Individual - TOD,VOO,VANGUARD S&P 500 ETF,50,$500.00,$25000.00,$20000.00,Cash\n"
          "Z888001,Individual - TOD,SPAXX**,FIDELITY MONEY MARKET,,$1.00,$10000.00,$10000.00,Cash\n",
          encoding="utf-8",
      )
      ext_mode = {"regular_only": False}

      def _ext_quote_fetcher(syms):
        if ext_mode["regular_only"]:
          return {
              "NVDA": {"symbol": "NVDA", "price": 144.0, "prevClose": 140.0, "change": 4.0, "changePct": 2.86, "tradeDate": "2026-12-24"},
              "VOO": {"symbol": "VOO", "price": 501.0, "prevClose": 500.0, "change": 1.0, "changePct": 0.2, "tradeDate": "2026-12-24"},
          }
        return {
            "NVDA": {
                "symbol": "NVDA", "price": 140.0, "prevClose": 135.0, "change": 5.0, "changePct": 3.7, "tradeDate": "2026-12-23",
                "extPrice": 143.5, "extBasePrice": 140.0, "extChange": 3.5, "extChangePct": 2.5,
                "extSession": "post", "extTime": "2026-12-23T19:55:00-05:00", "extDate": "2026-12-23", "extNextTradeDate": "2026-12-24",
            },
            "VOO": {
                "symbol": "VOO", "price": 500.0, "prevClose": 495.0, "change": 5.0, "changePct": 1.01, "tradeDate": "2026-12-23",
                "extPrice": 498.0, "extBasePrice": 500.0, "extChange": -2.0, "extChangePct": -0.4,
                "extSession": "pre", "extTime": "2026-12-24T07:30:00-05:00", "extDate": "2026-12-24", "extNextTradeDate": "2026-12-24",
            },
        }

      srv_ext = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp_ext / "vault.json",
          imports_dir=ext_imp,
          archive_dir=tmp_ext / "archive",
          snaptrade_config_path=tmp_ext / "snaptrade_config.json",
          plaid_config_path=tmp_ext / "plaid_config.json",
          fed_cache_path=tmp_ext / "fed_benchmarks.json",
          quote_fetcher=_ext_quote_fetcher,
      )
      srv_ext.watcher.scan_now()
      srv_ext.vault_store.enrich_market_quotes(_ext_quote_fetcher, force=True)
      port_ext = srv_ext.server_address[1]
      t_ext = threading.Thread(target=srv_ext.serve_forever, daemon=True)
      t_ext.start()
      try:
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port_ext}/"})
        wait_ms(600)
        nd_check = cdp.eval("""(() => ({
          cardVisible: !document.getElementById('next-day-card').hidden,
          badge: document.getElementById('nd-session-badge')?.textContent,
          estNw: document.getElementById('nd-est-nw')?.textContent,
          estProfit: document.getElementById('nd-est-profit')?.textContent,
          cov: document.getElementById('nd-coverage-val')?.textContent,
          movers: Array.from(document.querySelectorAll('#nd-movers-row .nd-mover-pill')).map(b => b.dataset.symbol),
          stateNd: window.__MYNETWORTH__.getState().nextDayEstimate,
          totalNw: window.__MYNETWORTH__.getState().totalNetWorth,
        }))()""")
        assert nd_check["cardVisible"], f"Next-day estimate card should be visible: {nd_check}"
        assert nd_check["totalNw"] == 49000, f"Official regular-close NW must stay $49,000: {nd_check}"
        assert nd_check["stateNd"]["estimatedProfit"] == 250.0, nd_check
        assert nd_check["stateNd"]["estimatedNetWorth"] == 49250.0, nd_check
        assert nd_check["badge"] == "PRE + AH", nd_check
        assert nd_check["estNw"] == "$49,250.00" and nd_check["estProfit"] == "+$250.00", nd_check
        assert nd_check["movers"] == ["NVDA", "VOO"], nd_check

        # Verify Chinese translation of Next-Day Estimate card
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        nd_zh = cdp.eval("""(() => ({
          title: document.querySelector('#next-day-card .panel-title')?.textContent,
          badge: document.getElementById('nd-session-badge')?.textContent,
        }))()""")
        assert nd_zh["title"] == "下个交易日预估" and nd_zh["badge"] == "盘前 + 盘后", nd_zh
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(140)

        # Clicking top mover pill jumps to Holdings filtered to NVDA, showing Ext. P&L & Ext. Return % treemap
        cdp.eval("document.querySelector('#nd-movers-row .nd-mover-pill[data-symbol=\"NVDA\"]').click()")
        wait_ms(260)
        hold_ext = cdp.eval("""(() => ({
          view: window.__MYNETWORTH__.getState().activeView,
          search: document.getElementById('holdings-search')?.value,
          rows: document.querySelectorAll('#holdings-tbody tr').length,
          tbodyTxt: document.getElementById('holdings-tbody')?.textContent || '',
        }))()""")
        assert hold_ext["view"] == "holdings" and hold_ext["search"] == "NVDA" and hold_ext["rows"] == 1, hold_ext
        assert "+$350.00" in hold_ext["tbodyTxt"] and "AH $143.50" in hold_ext["tbodyTxt"], hold_ext
        cdp.eval("document.querySelector('#tm-color-group [data-metric=\"extChangePct\"]').click()")
        wait_ms(150)
        assert count_non_white_pixels(cdp, "tm-canvas-base") > 400

        # Mobile 412x915 zero horizontal overflow check on Overview with Next-Day card visible
        cdp.eval("window.__MYNETWORTH__.setView('overview')")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 412, "height": 915, "deviceScaleFactor": 2.625, "mobile": True,
        })
        wait_ms(260)
        nd_mob_ovf = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert nd_mob_ovf <= 1, f"Mobile horizontal overflow with Next-Day card: {nd_mob_ovf}"
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1480, "height": 920, "deviceScaleFactor": 1, "mobile": False,
        })
        wait_ms(180)

        # Regular market open clears extended quotes and auto-hides #next-day-card on Refresh Quotes
        ext_mode["regular_only"] = True
        cdp.eval("document.getElementById('nd-refresh-btn').click()")
        wait_ms(400)
        assert cdp.eval("document.getElementById('next-day-card').hidden") is True, "Next-Day card should hide once regular market opens"
        print("[PASS] 18. Pre-Market & After-Hours Next-Day Profit & Net Worth Estimate E2E OK (EstNW=$49,250, EstProfit=+$250, ZH+Mobile+AutoHide)")

        # === 19. Fidelity Delayed (Akoya) Holdings Freshness Banner & Intraday Positions CSV Active State ===
        cdp.eval("""(async () => {
          const r = await fetch('/api/vault');
          const d = await r.json();
          const v = d.vault;
          const aid = Object.keys(v.accounts)[0];
          v.accounts[aid].snapTradeId = 'st-mock-fid';
          v.accounts[aid].institution = 'Fidelity';
          v.accounts[aid].institutionFreshness = 'delayed';
          v.accounts[aid].positionsSource = 'snaptrade_api';
          await fetch('/api/vault', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({replaceFull: true, vault: v}),
          });
          return true;
        })()""", await_promise=True)
        cdp.call("Page.reload")
        wait_ms(600)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(220)
        hfb1 = cdp.eval("""(() => {
          const b = document.getElementById('holdings-freshness-banner');
          return {
            hidden: b.hidden,
            csvActive: b.classList.contains('csv-active'),
            text: document.getElementById('hfb-text')?.textContent || '',
            btn: document.getElementById('btn-holdings-import-csv')?.textContent || '',
          };
        })()""")
        assert not hfb1["hidden"] and not hfb1["csvActive"], hfb1
        assert "End-of-Day (Akoya)" in hfb1["text"] and hfb1["btn"] == "Import Positions CSV", hfb1

        # Chinese translation of delayed banner
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(160)
        hfb_zh = cdp.eval("({text: document.getElementById('hfb-text')?.textContent || '', btn: document.getElementById('btn-holdings-import-csv')?.textContent || ''})")
        assert "收盘后批量数据" in hfb_zh["text"] and hfb_zh["btn"] == "导入持仓 CSV", hfb_zh
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(140)

        # Simulate active intraday Positions CSV override -> banner flips to green protected state
        cdp.eval("""(async () => {
          const r = await fetch('/api/vault');
          const d = await r.json();
          const v = d.vault;
          const aid = Object.keys(v.accounts)[0];
          v.accounts[aid].positionsSource = 'positions_csv';
          v.accounts[aid].csvOverrideDate = '2026-12-24';
          await fetch('/api/vault', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({replaceFull: true, vault: v}),
          });
          return true;
        })()""", await_promise=True)
        cdp.call("Page.reload")
        wait_ms(600)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(220)
        hfb2 = cdp.eval("""(() => {
          const b = document.getElementById('holdings-freshness-banner');
          return {
            hidden: b.hidden,
            csvActive: b.classList.contains('csv-active'),
            text: document.getElementById('hfb-text')?.textContent || '',
            btn: document.getElementById('btn-holdings-import-csv')?.textContent || '',
          };
        })()""")
        assert not hfb2["hidden"] and hfb2["csvActive"], hfb2
        assert "Intraday Fidelity Positions CSV active" in hfb2["text"] and hfb2["btn"] == "Update Positions CSV", hfb2
        print("[PASS] 19. Fidelity Akoya End-of-Day Banner & Intraday Positions CSV Override UI E2E OK (EN + ZH)")

        # === 20. Holdings Popup Today's Profit Uses Newer Price Between Yesterday's Close & Open Price ===
        cdp.eval("""(async () => {
          const v = {
            version: 1,
            isDemo: false,
            accounts: {
              SCHWAB1: {
                id: 'SCHWAB1', name: '401K', institution: 'Charles Schwab',
                type: '401(k)', taxBucket: 'tax_deferred', snapTradeId: 'st-schwab-401k',
                currentValue: 129155.0, cashValue: 0, investedValue: 129155.0,
                costBasis: 126150.0, dayGain: 2005.0, dayGainSource: 'balance_history',
                dayPrevDate: '2026-12-23', totalGain: 3005.0, asOf: '2026-12-24',
              },
            },
            positions: [
              { accountId: 'SCHWAB1', accountName: '401K', symbol: 'ETHD', description: 'ProShares UltraShort Ether', quantity: 1000, lastPrice: 48.89, marketQuotePrice: 48.89, prevClose: 52.38, quoteTradeDate: '2026-12-24', currentValue: 48890, costBasis: 48240, avgCost: 48.24, totalGain: 650, totalGainPct: 1.35, dayGain: 650, dayGainPct: 1.35, dayGainSource: 'market_quote', assetClass: 'Crypto & Digital', isCoreCash: false, asOf: '2026-12-24' },
              { accountId: 'SCHWAB1', accountName: '401K', symbol: 'TSLZ', description: 'T-REX 2X Inverse TSLA', quantity: 1000, lastPrice: 7.965, marketQuotePrice: 7.965, prevClose: 7.94, quoteTradeDate: '2026-12-24', currentValue: 7965, costBasis: 7910, avgCost: 7.91, totalGain: 55, totalGainPct: 0.70, dayGain: 55, dayGainPct: 0.70, dayGainSource: 'market_quote', assetClass: 'US Index & ETFs', isCoreCash: false, asOf: '2026-12-24' },
              { accountId: 'SCHWAB1', accountName: '401K', symbol: 'VOO', description: 'Vanguard S&P 500', quantity: 100, lastPrice: 510, marketQuotePrice: 510, prevClose: 505, quoteTradeDate: '2026-12-24', currentValue: 51000, costBasis: 50000, avgCost: 500, totalGain: 1000, totalGainPct: 2.0, dayGain: 500, dayGainPct: 1.0, dayGainSource: 'market_quote', assetClass: 'US Index & ETFs', isCoreCash: false, asOf: '2026-12-24' },
              { accountId: 'SCHWAB1', accountName: '401K', symbol: 'NVDA', description: 'NVIDIA Corp', quantity: 150, lastPrice: 142, marketQuotePrice: 142, prevClose: 135, quoteTradeDate: '2026-12-24', currentValue: 21300, costBasis: 20000, avgCost: 133.3333, totalGain: 1300, totalGainPct: 6.5, dayGain: 800, dayGainPct: 4.0, dayGainSource: 'market_quote', assetClass: 'US Equities', isCoreCash: false, asOf: '2026-12-24' },
            ],
            orders: [
              { id: 'ord-ethd', accountId: 'SCHWAB1', accountName: '401K', symbol: 'ETHD', action: 'BUY', status: 'EXECUTED', filledQuantity: 1000, executionPrice: 48.24, timePlaced: '2026-12-24T00:00:00Z', timeUpdated: '2026-12-24T00:00:00Z' },
              { id: 'ord-tslz', accountId: 'SCHWAB1', accountName: '401K', symbol: 'TSLZ', action: 'BUY', status: 'EXECUTED', filledQuantity: 1000, executionPrice: 7.91, timePlaced: '2026-12-23T21:30:00Z', timeUpdated: '2026-12-23T21:30:00Z' },
              { id: 'ord-voo', accountId: 'SCHWAB1', accountName: '401K', symbol: 'VOO', action: 'BUY', status: 'EXECUTED', filledQuantity: 100, executionPrice: 500, timePlaced: '2026-12-23T15:30:00Z', timeUpdated: '2026-12-23T15:30:00Z' },
              { id: 'ord-nvda-1', accountId: 'SCHWAB1', accountName: '401K', symbol: 'NVDA', action: 'BUY', status: 'EXECUTED', filledQuantity: 100, executionPrice: 130, timePlaced: '2026-12-21T15:00:00Z', timeUpdated: '2026-12-21T15:00:00Z' },
              { id: 'ord-nvda-2', accountId: 'SCHWAB1', accountName: '401K', symbol: 'NVDA', action: 'BUY', status: 'EXECUTED', filledQuantity: 50, executionPrice: 140, timePlaced: '2026-12-24T15:00:00Z', timeUpdated: '2026-12-24T15:00:00Z' },
            ],
            transactions: [],
            balanceHistory: [
              { date: '2026-12-23', accountId: 'SCHWAB1', balance: 127150, source: 'snaptrade_api' },
              { date: '2026-12-24', accountId: 'SCHWAB1', balance: 129155, source: 'snaptrade_api' },
            ],
            statements: [],
            fixedAssets: [],
            imports: [],
            settings: { privacyMode: false, theme: 'light', language: 'en' },
          };
          await fetch('/api/vault', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({replaceFull: true, vault: v}),
          });
          return true;
        })()""", await_promise=True)
        cdp.call("Page.reload")
        wait_ms(600)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(250)
        h_newer = cdp.eval("window.__MYNETWORTH__.getState().sampleHoldings")
        by_s = {h["symbol"]: h for h in h_newer}
        # ETHD opened today -> open price $48.24 is newer than prevClose $52.38 -> +$650 (+1.35%)
        assert by_s["ETHD"]["dayBasisMode"] == "open" and abs(by_s["ETHD"]["dayBasisPrice"] - 48.24) < 0.001, by_s["ETHD"]
        assert abs(by_s["ETHD"]["dayGainClose"] - 650.0) < 0.01 and abs(by_s["ETHD"]["dayGainClosePct"] - 1.35) < 0.02, by_s["ETHD"]
        # TSLZ opened yesterday after-hours (4:30 PM ET) -> open price $7.91 is newer than prevClose $7.94 -> +$55 (+0.70%)
        assert by_s["TSLZ"]["dayBasisMode"] == "open" and abs(by_s["TSLZ"]["dayBasisPrice"] - 7.91) < 0.001, by_s["TSLZ"]
        assert abs(by_s["TSLZ"]["dayGainClose"] - 55.0) < 0.01 and abs(by_s["TSLZ"]["dayGainClosePct"] - 0.70) < 0.02, by_s["TSLZ"]
        # VOO opened yesterday 10:30 AM ET -> yesterday's close $505 is newer -> +$500 (+0.99%)
        assert by_s["VOO"]["dayBasisMode"] == "prev_close" and abs(by_s["VOO"]["dayBasisPrice"] - 505.0) < 0.001, by_s["VOO"]
        assert abs(by_s["VOO"]["dayGainClose"] - 500.0) < 0.01 and abs(by_s["VOO"]["dayGainClosePct"] - 0.99) < 0.02, by_s["VOO"]
        # NVDA mixed (100 overnight vs $135 + 50 today vs $140) -> +$800 (+3.90% vs $20,500)
        assert by_s["NVDA"]["dayBasisMode"] == "blended" and abs(by_s["NVDA"]["dayGainClose"] - 800.0) < 0.01, by_s["NVDA"]
        assert abs(by_s["NVDA"]["dayGainClosePct"] - 3.90) < 0.02, by_s["NVDA"]
        # Hover Holdings treemap tile and verify pop-up window draws cleanly for today-opened position
        tm_box = cdp.eval("(() => { const r = document.getElementById('tm-canvas-overlay').getBoundingClientRect(); return {x: r.left + r.width*0.25, y: r.top + r.height*0.35}; })()")
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": tm_box["x"], "y": tm_box["y"]})
        wait_ms(120)
        tm_pop20 = cdp.eval("window.__MYNETWORTH__.getTreemapState()")
        assert tm_pop20["activePopup"] and count_non_white_pixels(cdp, "tm-canvas-overlay") > 400, tm_pop20
        print("[PASS] 20. Holdings Pop-Up Today's Profit Uses Newer of Prev Close vs Open Price E2E OK (ETHD=+$650 open, TSLZ=+$55 AH-open, VOO=+$500 prevClose, NVDA=+$800 mixed)")
      finally:
        srv_ext.shutdown()
        srv_ext.server_close()

    # === 21. AI Trading Style & Net-Worth Risk Analysis (Quant Cards, Pluggable AI, Safe Markdown XSS Immunity, EN/中文 & Mobile) ===
    with tempfile.TemporaryDirectory() as td_ai:
      tmp_ai = Path(td_ai)
      import datetime as _adt
      _ai_today = _adt.date.today()
      _ytd_start = _adt.date(_ai_today.year, 1, 1)
      _bh_start = (_ai_today - _adt.timedelta(days=15)).isoformat()
      _d1 = max(_ytd_start, _ai_today - _adt.timedelta(days=15)).isoformat()
      _d2 = max(_ytd_start, _ai_today - _adt.timedelta(days=10)).isoformat()
      _d3 = max(_ytd_start, _ai_today - _adt.timedelta(days=5)).isoformat()
      _d4 = max(_ytd_start, _ai_today - _adt.timedelta(days=2)).isoformat()
      _ai_vault = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "FID_IRA": {
                  "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
                  "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 800000.0,
                  "cashValue": 100000.0, "investedValue": 700000.0, "asOf": _ai_today.isoformat(),
              },
              "FID_ROTH": {
                  "id": "FID_ROTH", "name": "JING ROTH", "institution": "Fidelity",
                  "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 200000.0,
                  "cashValue": 0.0, "investedValue": 200000.0, "asOf": _ai_today.isoformat(),
              },
              "BOA_CHK": {
                  "id": "BOA_CHK", "name": "BoA Checking", "institution": "Bank of America",
                  "type": "Cash & Banking", "taxBucket": "cash", "currentValue": 250000.0,
                  "cashValue": 250000.0, "investedValue": 0.0, "asOf": _ai_today.isoformat(),
              },
          },
          "positions": [
              {"accountId": "FID_IRA", "symbol": "VOO", "description": "Vanguard S&P 500", "quantity": 1200, "lastPrice": 500.0, "currentValue": 600000.0, "costBasis": 540000.0, "isCoreCash": False},
              {"accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether -2x", "quantity": 2000, "lastPrice": 50.0, "currentValue": 100000.0, "costBasis": 90000.0, "isCoreCash": False},
              {"accountId": "FID_ROTH", "symbol": "ETHD", "description": "ProShares UltraShort Ether -2x", "quantity": 4000, "lastPrice": 50.0, "currentValue": 200000.0, "costBasis": 190000.0, "isCoreCash": False},
          ],
          "transactions": [
              {"id": "at0", "date": f"{_ai_today.year - 1}-12-30", "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_buy", "quantity": 10000, "price": 10.0, "amount": -100000.0, "fees": 0, "commission": 0},
              {"id": "at1", "date": _d2, "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_sell", "quantity": -10000, "price": 9.0, "amount": 90000.0, "fees": 1, "commission": 0},
              # Same-day SELL sorted before BUY by id ('at2_sell' < 'at3_buy') + second Roth account on same day!
              {"id": "at2_sell", "date": _d4, "accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_sell", "quantity": -4000, "price": 52.0, "amount": 208000.0, "fees": 2, "commission": 0},
              {"id": "at3_buy", "date": _d4, "accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_buy", "quantity": 4000, "price": 45.0, "amount": -180000.0, "fees": 0, "commission": 0},
              {"id": "at3b_buy", "date": _d4, "accountId": "FID_ROTH", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_buy", "quantity": 1000, "price": 45.0, "amount": -45000.0, "fees": 0, "commission": 0},
              {"id": "at3b_sell", "date": _d4, "accountId": "FID_ROTH", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_sell", "quantity": -1000, "price": 52.0, "amount": 52000.0, "fees": 0, "commission": 0},
              {"id": "at4_exch", "date": _d4, "accountId": "FID_IRA", "symbol": "PKD5", "action": "EXCHANGEOUT: exchangeOut - SS RSL", "description": "SS RSL", "category": "other", "quantity": -1000, "price": 0.0, "amount": -50000.0},
              {"id": "at5_rgl", "date": _d4, "accountId": "FID_IRA", "symbol": "PKD5", "action": "REALIZEDGAINLOSS: realizedGainLoss - SS RSL", "description": "SS RSL", "category": "other", "quantity": 0.0, "price": 0.0, "amount": 5000.0},
          ],
          "orders": [],
          "balanceHistory": [
              {"date": _bh_start, "accountId": "FID_IRA", "balance": 780000.0},
              {"date": _bh_start, "accountId": "FID_ROTH", "balance": 200000.0},
              {"date": _bh_start, "accountId": "BOA_CHK", "balance": 250000.0},
              {"date": _ai_today.isoformat(), "accountId": "FID_IRA", "balance": 800000.0},
              {"date": _ai_today.isoformat(), "accountId": "FID_ROTH", "balance": 200000.0},
              {"date": _ai_today.isoformat(), "accountId": "BOA_CHK", "balance": 250000.0},
          ],
          "statements": [],
          "fixedAssets": [],
          "aiTradingReports": [],
          "imports": [],
          "settings": {"privacyMode": False, "theme": "light", "language": "en"},
      }
      (tmp_ai / "vault.json").write_text(json.dumps(_ai_vault), encoding="utf-8")

      ai_calls = {"n": 0}

      def _mock_e2e_ai(cfg, sys_p, usr_p, cancel_event=None):
        ai_calls["n"] += 1
        if ai_calls["n"] == 1 and cancel_event is not None:
          # First run stays active until user clicks Stop in UI (no timeout!)
          cancel_event.wait(timeout=15.0)
          return {"text": "SHOULD NOT BE SAVED", "provider": cfg["provider"], "model": "cancelled"}
        time.sleep(0.15)
        if "翻译" in sys_p:
          md = (
              "## 1. 核心结论\n"
              "- 在 **2 笔已平仓交易**中实现强势收益恢复（+$18k），但杠杆 ETF 集中度偏高。\n\n"
              "## 2. 量化指标汇总\n"
              "| 指标 | 数值 | 评估 |\n"
              "| --- | --- | --- |\n"
              "| 杠杆 ETF 占总净资产 | 24.0% | 偏高 |\n"
              "| 胜率 | 50.0% | 盈亏比正向 |\n"
          )
        elif "简体中文" in sys_p:
          md = (
              "## 1. 核心结论与综合评分\n"
              "- 本周期直接生成简体中文 AI 交易分析报告，杠杆敞口占总净资产 **24.0%**。\n\n"
              "## 2. 基于总净资产的风险审计\n"
              "- 单笔杠杆仓位建议控制在总净资产的 `5%` 以内。\n"
          )
        elif "AGGREGATED ACCOUNT-TYPE-AGNOSTIC MODE" in sys_p:
          md = (
              "## 1. Consolidated Cross-Account Verdict\n"
              "- Aggregated same-day trades across all account types cleanly.\n"
          )
        else:
          md = (
              "## 1. Executive Verdict\n"
              "- Strong realized recovery (+$18k) across **2 closed trades**, with elevated leveraged ETF concentration.\n\n"
              "## 2. Quantitative Summary\n"
              "| Metric | Value | Assessment |\n"
              "| --- | --- | --- |\n"
              "| Leveraged ETF % of NW | 24.0% | High |\n"
              "| Win Rate | 50.0% | Positive payoff |\n\n"
              "## 3. Security Sanitization Probe\n"
              "<img src=x onerror=\"window.__XSS_PWNED__=1\"><script>window.__XSS_PWNED__=2</script>\n"
              "1. Cap single leveraged trade at `5%` of Total Net Worth.\n"
          )
        return {"text": md, "provider": cfg["provider"], "model": cfg.get("model") or "mock-ai"}

      srv_ai = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tmp_ai / "vault.json", imports_dir=tmp_ai / "imp",
          archive_dir=tmp_ai / "arch", snaptrade_config_path=tmp_ai / "st.json",
          plaid_config_path=tmp_ai / "pl.json", ai_config_path=tmp_ai / "ai.json",
          ai_invoker=_mock_e2e_ai,
      )
      port_ai = srv_ai.server_address[1]
      threading.Thread(target=srv_ai.serve_forever, daemon=True).start()
      try:
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port_ai}/"})
        wait_ms(500)
        cdp.eval("window.__MYNETWORTH__.setView('trading')")
        wait_ms(200)
        # Click the ✦ AI Analysis shortcut CTA
        cdp.eval("document.getElementById('btn-tr-ai-jump').click()")
        wait_ms(400)
        ai_cards = cdp.eval("""(() => ({
          trTab: window.__MYNETWORTH__.getState().trTab,
          paneHidden: document.getElementById('trading-ai-pane').hidden,
          tableHidden: document.getElementById('trading-table-wrap').hidden,
          cards: document.querySelectorAll('#tr-ai-metrics-grid .tr-ai-card').length,
          ctxText: document.getElementById('tr-ai-context-meta')?.textContent || '',
          riskBadge: document.querySelector('.tr-ai-risk-badge')?.textContent || '',
          promptLen: (window.__MYNETWORTH__.getState().trAiMetrics && window.__MYNETWORTH__.getState().trAiMetrics.netWorthContext.totalNetWorth) || 0,
        }))()""")
        assert ai_cards["trTab"] == "ai_analysis" and not ai_cards["paneHidden"] and ai_cards["tableHidden"], ai_cards
        assert ai_cards["cards"] == 4 and "$1.25M" in ai_cards["ctxText"] and ai_cards["riskBadge"], ai_cards

        # Switch periods: 1Y and CUSTOM
        cdp.eval("document.querySelector('#tr-ai-period-seg [data-preset=\"1Y\"]').click()")
        wait_ms(250)
        assert cdp.eval("window.__MYNETWORTH__.getState().trAiPreset") == "1Y"
        cdp.eval("document.querySelector('#tr-ai-period-seg [data-preset=\"CUSTOM\"]').click()")
        wait_ms(120)
        assert not cdp.eval("document.getElementById('tr-ai-custom-dates').hidden")
        cdp.eval(f"""(() => {{
          document.getElementById('tr-ai-start').value = '{_d1}';
          document.getElementById('tr-ai-end').value = '{_ai_today.isoformat()}';
          document.getElementById('btn-tr-ai-apply-custom').click();
        }})()""")
        wait_ms(250)
        assert cdp.eval("window.__MYNETWORTH__.getState().trAiMetrics.performance.closedTrades") == 4
        # Verify JS Trading YTD Realized P&L matches Python AI YTD Realized P&L to the penny (+$29,997.00)!
        cdp.eval("document.querySelector('#tf-group [data-tf=\"YTD\"]').click()")
        wait_ms(250)
        js_ytd_pnl = cdp.eval("window.__MYNETWORTH__.getState().realizedPnl")
        py_ytd_pnl = cdp.eval("window.__MYNETWORTH__.getState().trAiMetrics.performance.totalRealizedPnl")
        assert abs(js_ytd_pnl - 29997.0) < 0.05 and abs(py_ytd_pnl - 29997.0) < 0.05, (js_ytd_pnl, py_ytd_pnl)

        # Open AI Settings modal, configure Gemini + privacy mode, save
        cdp.eval("document.getElementById('btn-tr-ai-settings').click()")
        wait_ms(140)
        assert not cdp.eval("document.getElementById('ai-config-modal').hidden")
        cdp.eval("""(() => {
          document.getElementById('ai-provider-sel').value = 'gemini';
          document.getElementById('ai-provider-sel').dispatchEvent(new Event('change'));
          document.getElementById('ai-apikey-in').value = 'e2e-mock-gemini-key';
          document.getElementById('ai-anon-chk').checked = true;
          document.getElementById('ai-config-form').dispatchEvent(new Event('submit', { cancelable: true }));
        })()""")
        wait_ms(300)
        assert cdp.eval("document.getElementById('ai-config-modal').hidden")
        assert cdp.eval("document.getElementById('tr-ai-settings-lbl').textContent") == "AI: Gemini"

        # First run: verify live elapsed timer ("Time spent: 0:0...") + Stop button cancels cleanly!
        cdp.eval("document.getElementById('btn-tr-ai-run').click()")
        wait_ms(300)
        prog_info = cdp.eval("""(() => ({
          progHidden: document.getElementById('tr-ai-progress').hidden,
          elapsedTxt: document.getElementById('tr-ai-elapsed')?.textContent || '',
          stopDisabled: document.getElementById('btn-tr-ai-stop').disabled,
        }))()""")
        assert not prog_info["progHidden"] and "Time spent:" in prog_info["elapsedTxt"] and not prog_info["stopDisabled"], prog_info
        cdp.eval("document.getElementById('btn-tr-ai-stop').click()")
        wait_ms(250)
        after_stop = cdp.eval("""(() => ({
          progHidden: document.getElementById('tr-ai-progress').hidden,
          analyzing: Boolean(window.__MYNETWORTH__.getState().ai && window.__MYNETWORTH__.getState().ai.analyzing),
          stopped: Boolean(window.__MYNETWORTH__.getState().ai && window.__MYNETWORTH__.getState().ai.stoppedByUser),
          repCnt: window.__MYNETWORTH__.getState().aiReportCount,
        }))()""")
        assert after_stop["progHidden"] and not after_stop["analyzing"] and after_stop["stopped"] and after_stop["repCnt"] == 0, after_stop

        # Second run: trigger async AI Trading Analysis generation & wait for report rendering
        cdp.eval("document.getElementById('btn-tr-ai-run').click()")
        deadline_ai = time.time() + 6.0
        rep_cnt = 0
        while time.time() < deadline_ai:
          st_ai = cdp.eval("window.__MYNETWORTH__.getState()")
          rep_cnt = st_ai["aiReportCount"]
          if rep_cnt >= 1 and st_ai["ai"] and not st_ai["ai"]["analyzing"]:
            break
          wait_ms(200)
        assert rep_cnt == 1, f"Expected 1 saved AI report, got {rep_cnt}"

        rep_dom = cdp.eval("""(() => ({
          hCount: document.querySelectorAll('#tr-ai-report-body h3').length,
          tblCount: document.querySelectorAll('#tr-ai-report-body table').length,
          liCount: document.querySelectorAll('#tr-ai-report-body li').length,
          xssFlag: window.__XSS_PWNED__ || null,
          badTags: document.querySelectorAll('#tr-ai-report-body script, #tr-ai-report-body img').length,
          metaTxt: document.getElementById('tr-ai-report-meta')?.textContent || '',
          copyDisabled: document.getElementById('btn-tr-ai-copy-report').disabled,
          expDisabled: document.getElementById('btn-tr-ai-export-md').disabled,
        }))()""")
        assert rep_dom["hCount"] >= 3 and rep_dom["tblCount"] == 1 and rep_dom["liCount"] >= 2, rep_dom
        assert rep_dom["xssFlag"] is None and rep_dom["badTags"] == 0, f"XSS immunity failed: {rep_dom}"
        assert "Dollars Anonymized" in rep_dom["metaTxt"] and not rep_dom["copyDisabled"] and not rep_dom["expDisabled"], rep_dom

        # Window resizing checks: Minimize & Maximize for Realized P&L, AI Analysis window, and AI Report card
        cdp.eval("document.getElementById('btn-tr-chart-min').click()")
        wait_ms(140)
        w_cmin = cdp.eval("""(() => ({
          st: window.__MYNETWORTH__.getState().trWinState,
          chartH: Math.round(document.getElementById('tr-chart-panel').getBoundingClientRect().height),
          stageH: Math.round(document.getElementById('trading-stage').getBoundingClientRect().height),
          bottomH: Math.round(document.getElementById('tr-bottom-panel').getBoundingClientRect().height),
        }))()""")
        assert w_cmin["st"]["chart"] == "minimized" and w_cmin["stageH"] == 0 and w_cmin["chartH"] <= 60 and w_cmin["bottomH"] > 450, w_cmin

        # Maximize Realized P&L -> fills full trading-layout & redraws chart canvas cleanly
        cdp.eval("document.getElementById('btn-tr-chart-max').click()")
        wait_ms(180)
        w_cmax = cdp.eval("""(() => ({
          st: window.__MYNETWORTH__.getState().trWinState,
          layoutH: Math.round(document.getElementById('trading-layout').getBoundingClientRect().height),
          chartH: Math.round(document.getElementById('tr-chart-panel').getBoundingClientRect().height),
          bottomH: Math.round(document.getElementById('tr-bottom-panel').getBoundingClientRect().height),
        }))()""")
        tr_max_px = count_non_white_pixels(cdp, "tr-canvas-base")
        assert w_cmax["st"]["chart"] == "maximized" and w_cmax["bottomH"] == 0 and abs(w_cmax["chartH"] - w_cmax["layoutH"]) <= 4 and tr_max_px > 500, (w_cmax, tr_max_px)

        # Restore chart, then Maximize AI Analysis bottom window -> fills full trading-layout
        cdp.eval("document.getElementById('btn-tr-chart-max').click()")
        wait_ms(120)
        cdp.eval("document.getElementById('btn-tr-bottom-max').click()")
        wait_ms(140)
        w_bmax = cdp.eval("""(() => ({
          st: window.__MYNETWORTH__.getState().trWinState,
          layoutH: Math.round(document.getElementById('trading-layout').getBoundingClientRect().height),
          chartH: Math.round(document.getElementById('tr-chart-panel').getBoundingClientRect().height),
          bottomH: Math.round(document.getElementById('tr-bottom-panel').getBoundingClientRect().height),
        }))()""")
        assert w_bmax["st"]["bottom"] == "maximized" and w_bmax["chartH"] == 0 and abs(w_bmax["bottomH"] - w_bmax["layoutH"]) <= 4, w_bmax

        # Maximize AI Report card -> hides toolbar & quant cards; Minimize AI Report -> title bar only; then Restore all
        cdp.eval("document.getElementById('btn-tr-ai-rep-max').click()")
        wait_ms(120)
        w_rmax = cdp.eval("""(() => ({
          st: window.__MYNETWORTH__.getState().trWinState,
          gridH: Math.round(document.getElementById('tr-ai-metrics-grid').getBoundingClientRect().height),
          repH: Math.round(document.getElementById('tr-ai-report-card').getBoundingClientRect().height),
        }))()""")
        assert w_rmax["st"]["aiReport"] == "maximized" and w_rmax["gridH"] == 0 and w_rmax["repH"] > 450, w_rmax
        cdp.eval("document.getElementById('btn-tr-ai-rep-min').click()")
        wait_ms(120)
        w_rmin = cdp.eval("({ st: window.__MYNETWORTH__.getState().trWinState, bodyH: Math.round(document.getElementById('tr-ai-report-body').getBoundingClientRect().height) })")
        assert w_rmin["st"]["aiReport"] == "minimized" and w_rmin["bodyH"] == 0, w_rmin
        # Restore back to normal split view before bilingual & mobile checks
        cdp.eval("document.getElementById('btn-tr-ai-rep-min').click(); document.getElementById('btn-tr-bottom-max').click();")
        wait_ms(140)
        assert cdp.eval("window.__MYNETWORTH__.getState().trWinState") == {"chart": "normal", "bottom": "normal", "aiReport": "normal"}

        # Bilingual 简体中文 check: cards + translation banner + 1-click translate/cache + native Chinese generation!
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(300)
        zh_ai = cdp.eval("""(() => ({
          titles: Array.from(document.querySelectorAll('#tr-ai-metrics-grid .tr-ai-card-title')).map(e => e.textContent),
          ctxTxt: document.getElementById('tr-ai-context-meta')?.textContent || '',
          bannerHidden: document.getElementById('tr-ai-lang-banner').hidden,
          transBtnTxt: document.getElementById('btn-tr-ai-translate')?.textContent || '',
        }))()""")
        assert "交易绩效与期望值" in zh_ai["titles"] and "基于总净资产的风险与回撤" in zh_ai["titles"], zh_ai
        assert "总净资产：" in zh_ai["ctxTxt"] and not zh_ai["bannerHidden"] and zh_ai["transBtnTxt"] == "✦ 翻译为中文", zh_ai

        # Click '✦ 翻译为中文' -> translates saved EN report, caches translations.zh, hides banner
        cdp.eval("document.getElementById('btn-tr-ai-translate').click()")
        deadline_tr = time.time() + 6.0
        zh_translated = {}
        while time.time() < deadline_tr:
          zh_translated = cdp.eval("""(() => ({
            analyzing: Boolean(window.__MYNETWORTH__.getState().ai && window.__MYNETWORTH__.getState().ai.analyzing),
            bannerHidden: document.getElementById('tr-ai-lang-banner').hidden,
            bodyTxt: document.getElementById('tr-ai-report-body')?.textContent || '',
            metaTxt: document.getElementById('tr-ai-report-meta')?.textContent || '',
          }))()""")
          if not zh_translated["analyzing"] and "核心结论" in zh_translated["bodyTxt"]:
            break
          wait_ms(200)
        assert zh_translated["bannerHidden"] and "核心结论" in zh_translated["bodyTxt"] and "中 / EN" in zh_translated["metaTxt"], zh_translated

        # Instant cached flip EN <-> 中文 with zero re-translation!
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(200)
        en_cached = cdp.eval("({ bannerHidden: document.getElementById('tr-ai-lang-banner').hidden, bodyTxt: document.getElementById('tr-ai-report-body')?.textContent || '' })")
        assert en_cached["bannerHidden"] and "Executive Verdict" in en_cached["bodyTxt"], en_cached
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(200)
        zh_cached = cdp.eval("({ bannerHidden: document.getElementById('tr-ai-lang-banner').hidden, bodyTxt: document.getElementById('tr-ai-report-body')?.textContent || '' })")
        assert zh_cached["bannerHidden"] and "核心结论" in zh_cached["bodyTxt"], zh_cached

        # Generate a brand-new report directly while in Chinese mode -> native Simplified Chinese!
        cdp.eval("document.getElementById('btn-tr-ai-run').click()")
        deadline_zh = time.time() + 6.0
        zh_new = {}
        while time.time() < deadline_zh:
          zh_new = cdp.eval("""(() => ({
            cnt: window.__MYNETWORTH__.getState().aiReportCount,
            analyzing: Boolean(window.__MYNETWORTH__.getState().ai && window.__MYNETWORTH__.getState().ai.analyzing),
            bannerHidden: document.getElementById('tr-ai-lang-banner').hidden,
            bodyTxt: document.getElementById('tr-ai-report-body')?.textContent || '',
            metaTxt: document.getElementById('tr-ai-report-meta')?.textContent || '',
          }))()""")
          if zh_new["cnt"] >= 2 and not zh_new["analyzing"] and "直接生成简体中文" in zh_new["bodyTxt"]:
            break
          wait_ms(200)
        assert zh_new["cnt"] == 2 and zh_new["bannerHidden"] and "直接生成简体中文" in zh_new["bodyTxt"] and "语言：中文" in zh_new["metaTxt"], zh_new

        # Switching to EN on a Chinese-only report symmetrically offers '✦ Translate to English'
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(200)
        en_sym = cdp.eval("({ bannerHidden: document.getElementById('tr-ai-lang-banner').hidden, btn: document.getElementById('btn-tr-ai-translate')?.textContent || '' })")
        assert not en_sym["bannerHidden"] and en_sym["btn"] == "✦ Translate to English", en_sym

        # Inspect the dedicated 'Aggregated Trades' ledger tab right beside FIFO Round-Trips & All Orders & Activity!
        raw_strip_txt = cdp.eval("document.getElementById('trading-stats-strip')?.textContent || ''")
        assert "3W/1L" in raw_strip_txt and "Aggregated" not in raw_strip_txt, raw_strip_txt
        cdp.eval("document.querySelector('#tr-ledger-tabs [data-tab=\"aggregated\"]').click()")
        wait_ms(220)
        agg_tab_info = cdp.eval("""(() => ({
          trTab: window.__MYNETWORTH__.getState().trTab,
          rows: document.querySelectorAll('#trading-tbody tr').length,
          mergedMulti: document.querySelectorAll('#trading-tbody .tr-ai-merged-pill.multi').length,
          aiBtnHidden: document.getElementById('btn-tr-agg-ai').hidden,
          csvBtnHidden: document.getElementById('btn-tr-agg-csv').hidden,
          actSelHidden: document.getElementById('trading-agg-act-sel').hidden,
          pillTxt: document.getElementById('trading-count-pill')?.textContent || '',
          stripTxt: document.getElementById('trading-stats-strip')?.textContent || '',
        }))()""")
        assert agg_tab_info["trTab"] == "aggregated" and agg_tab_info["rows"] == 4 and agg_tab_info["mergedMulti"] == 2, agg_tab_info
        assert not agg_tab_info["aiBtnHidden"] and not agg_tab_info["csvBtnHidden"] and not agg_tab_info["actSelHidden"], agg_tab_info
        assert "Aggregated" in agg_tab_info["stripTxt"] and "2W/1L" in agg_tab_info["stripTxt"], agg_tab_info
        # Filter by BUY activity -> 1 aggregated BUY row (ETHD 2x across IRA+Roth)
        cdp.eval("(() => { const s = document.getElementById('trading-agg-act-sel'); s.value = 'BUY'; s.dispatchEvent(new Event('change')); })()")
        wait_ms(120)
        assert cdp.eval("document.querySelectorAll('#trading-tbody tr').length") == 1
        cdp.eval("(() => { const s = document.getElementById('trading-agg-act-sel'); s.value = ''; s.dispatchEvent(new Event('change')); })()")
        wait_ms(100)

        # Click '✦ Analyze Aggregated' -> jumps directly into AI Analysis with Aggregated (Same-Day, All Accounts) active!
        cdp.eval("document.getElementById('btn-tr-agg-ai').click()")
        wait_ms(320)
        agg_ui = cdp.eval("""(() => ({
          trTab: window.__MYNETWORTH__.getState().trTab,
          aggOn: window.__MYNETWORTH__.getState().trAiAggregate,
          closed: window.__MYNETWORTH__.getState().trAiMetrics?.performance?.closedTrades,
          pnl: window.__MYNETWORTH__.getState().trAiMetrics?.performance?.totalRealizedPnl,
          taxLen: (window.__MYNETWORTH__.getState().trAiMetrics?.breakdowns?.byTaxBucket || []).length,
          cardHidden: document.getElementById('tr-ai-agg-card').hidden,
          rows: document.querySelectorAll('#tr-ai-agg-tbody tr').length,
          mergedMulti: document.querySelectorAll('#tr-ai-agg-tbody .tr-ai-merged-pill.multi').length,
          ctxTxt: document.getElementById('tr-ai-context-meta')?.textContent || '',
          stripTxt: document.getElementById('tr-ai-breakdowns-strip')?.textContent || '',
          topStripTxt: document.getElementById('trading-stats-strip')?.textContent || '',
        }))()""")
        assert agg_ui["trTab"] == "ai_analysis" and agg_ui["aggOn"] is True and agg_ui["closed"] == 3 and abs(agg_ui["pnl"] - 29997.0) < 0.05, agg_ui
        assert "Aggregated" in agg_ui["topStripTxt"] and "2W/1L" in agg_ui["topStripTxt"], agg_ui
        assert agg_ui["taxLen"] == 0 and not agg_ui["cardHidden"] and agg_ui["rows"] == 4 and agg_ui["mergedMulti"] == 2, agg_ui
        assert "Aggregated • All Account Types" in agg_ui["ctxTxt"] and "Tax Buckets:" not in agg_ui["stripTxt"], agg_ui

        # Minimize & restore Aggregated Orders table card + filter by symbol
        cdp.eval("document.getElementById('btn-tr-ai-agg-min').click()")
        wait_ms(120)
        assert cdp.eval("Math.round(document.getElementById('tr-ai-agg-table-wrap').getBoundingClientRect().height)") == 0
        cdp.eval("document.getElementById('btn-tr-ai-agg-min').click()")
        wait_ms(120)
        cdp.eval("(() => { const i = document.getElementById('tr-ai-agg-search'); i.value = 'ETHD'; i.dispatchEvent(new Event('input')); })()")
        wait_ms(100)
        assert cdp.eval("document.querySelectorAll('#tr-ai-agg-tbody tr').length") == 2
        cdp.eval("(() => { const i = document.getElementById('tr-ai-agg-search'); i.value = ''; i.dispatchEvent(new Event('input')); })()")

        # Run AI analysis in Aggregated mode -> verifies prompt & saved report badge!
        cdp.eval("document.getElementById('btn-tr-ai-run').click()")
        deadline_agg = time.time() + 6.0
        agg_rep = {}
        while time.time() < deadline_agg:
          agg_rep = cdp.eval("""(() => ({
            cnt: window.__MYNETWORTH__.getState().aiReportCount,
            analyzing: Boolean(window.__MYNETWORTH__.getState().ai && window.__MYNETWORTH__.getState().ai.analyzing),
            bodyTxt: document.getElementById('tr-ai-report-body')?.textContent || '',
            metaTxt: document.getElementById('tr-ai-report-meta')?.textContent || '',
          }))()""")
          if agg_rep["cnt"] >= 3 and not agg_rep["analyzing"] and "Consolidated Cross-Account Verdict" in agg_rep["bodyTxt"]:
            break
          wait_ms(200)
        assert agg_rep["cnt"] == 3 and "Consolidated Cross-Account Verdict" in agg_rep["bodyTxt"] and "Aggregated • All Account Types" in agg_rep["metaTxt"], agg_rep

        # Mobile 412x915 zero horizontal overflow check on AI Analysis pane
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(200)
        mob_ov = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert mob_ov <= 1, f"Mobile AI Analysis horizontal overflow: {mob_ov}px"
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        print(f"[PASS] 21. AI Trading Style & Net-Worth Risk Analysis E2E OK (4 cards, risk={ai_cards['riskBadge']}, report tables={rep_dom['tblCount']}, XSS=0, mobileOverflow={mob_ov}px)")
      finally:
        srv_ai.shutdown()
        srv_ai.server_close()

    # === 22. Spending Category Editing, Similar-Transaction Bulk Update, Custom Category, Rules Manager & Persistence ===
    with tempfile.TemporaryDirectory(prefix="nw_spend_cat_e2e_") as td_sc:
      tdp_sc = Path(td_sc)
      v_sc = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "BOA_CARD": {
                  "id": "BOA_CARD", "name": "BoA Customized Cash", "institution": "Bank of America",
                  "type": "Credit Card", "taxBucket": "liability", "currentValue": -1250.0,
                  "cashValue": 0.0, "investedValue": 0.0, "asOf": "2026-12-27",
              },
              "BOA_CHK": {
                  "id": "BOA_CHK", "name": "BoA Checking", "institution": "Bank of America",
                  "type": "Checking", "taxBucket": "cash", "currentValue": 25000.0,
                  "cashValue": 25000.0, "investedValue": 0.0, "asOf": "2026-12-27",
              },
          },
          "positions": [],
          "balanceHistory": [
              {"date": "2026-12-01", "accountId": "BOA_CHK", "balance": 26000.0},
              {"date": "2026-12-27", "accountId": "BOA_CHK", "balance": 25000.0},
          ],
          "transactions": [
              {"id": "tx-ac-1", "date": "2026-12-26", "accountId": "BOA_CARD", "accountName": "BoA Customized Cash", "action": "ACME WAREHOUSE #0423 SUNNYVALE CA", "description": "ACME WAREHOUSE #0423 SUNNYVALE CA", "category": "spending", "amount": -200.0},
              {"id": "tx-ac-2", "date": "2026-12-20", "accountId": "BOA_CARD", "accountName": "BoA Customized Cash", "action": "ACME WAREHOUSE #1042 SAN JOSE CA", "description": "ACME WAREHOUSE #1042 SAN JOSE CA", "category": "spending", "amount": -150.0},
              {"id": "tx-ac-3", "date": "2026-12-12", "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "CHECKCARD 1212 ACME WAREHOUSE #0999 CA", "description": "CHECKCARD 1212 ACME WAREHOUSE #0999 CA", "category": "spending", "amount": -100.0},
              {"id": "tx-gas-1", "date": "2026-12-18", "accountId": "BOA_CARD", "accountName": "BoA Customized Cash", "action": "ACME FUEL #0423 SUNNYVALE CA", "description": "ACME FUEL #0423 SUNNYVALE CA", "category": "spending", "amount": -60.0},
              {"id": "tx-sub-1", "date": "2026-12-15", "accountId": "BOA_CARD", "accountName": "BoA Customized Cash", "action": "MYCLOUD PRO*AB12CD34", "description": "MYCLOUD PRO*AB12CD34", "category": "spending", "amount": -25.0},
              {"id": "tx-sub-2", "date": "2026-11-15", "accountId": "BOA_CARD", "accountName": "BoA Customized Cash", "action": "MYCLOUD PRO*XY98ZW76", "description": "MYCLOUD PRO*XY98ZW76", "category": "spending", "amount": -25.0},
              {"id": "tx-xfer-mis", "date": "2026-12-22", "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "ZELLE TO SELF SAVINGS", "description": "ZELLE TO SELF SAVINGS", "category": "spending", "amount": -500.0},
          ],
          "orders": [],
          "statements": [],
          "fixedAssets": [],
          "settings": {"spendingCategoryOverrides": {}, "spendingCategoryRules": []},
      }
      (tdp_sc / "vault.json").write_text(json.dumps(v_sc), encoding="utf-8")
      srv_sc = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_sc / "vault.json", imports_dir=tdp_sc / "imp", archive_dir=tdp_sc / "arch",
          snaptrade_config_path=tdp_sc / "st.json", plaid_config_path=tdp_sc / "pl.json",
          ai_config_path=tdp_sc / "ai.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_sc.serve_forever, daemon=True).start()
      sc_url = f"http://127.0.0.1:{srv_sc.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": sc_url})
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(260)

        # Initial baseline: ACME WAREHOUSE rows default to Other Spending; total spending = 200+150+100+60+25+25+500 = $1,060
        init_sc = cdp.eval("""(() => {
          const rows = Array.from(document.querySelectorAll('#spend-tbody tr'));
          const map = {};
          for (const r of rows) {
            const btn = r.querySelector('.cat-badge-editable');
            if (btn) map[btn.dataset.txKey] = btn.dataset.spendCat;
          }
          return {
            map,
            totalSpend: window.__MYNETWORTH__.getState().spendingSummary.totalSpending,
            rulesBtn: Boolean(document.getElementById('spend-rules-btn')),
          };
        })()""")
        assert init_sc["map"]["tx-ac-1"] == "Other Spending" and init_sc["map"]["tx-ac-2"] == "Other Spending" and init_sc["map"]["tx-ac-3"] == "Other Spending", init_sc
        assert abs(init_sc["totalSpend"] - 1060.0) < 0.05 and not init_sc["rulesBtn"], init_sc

        # 22a. Edit SINGLE transaction only (tx-ac-1 -> Shopping & Retail, checkbox unchecked)
        cdp.eval("document.querySelector('#spend-tbody .cat-badge-editable[data-tx-key=\"tx-ac-1\"]').click()")
        wait_ms(180)
        modal_1 = cdp.eval("""(() => ({
          open: !document.getElementById('spend-cat-modal').hidden,
          pat: document.getElementById('spend-cat-pattern-in').value,
          matchCnt: document.getElementById('spend-cat-match-pill').textContent,
          chk: document.getElementById('spend-cat-similar-chk').checked,
        }))()""")
        assert modal_1["open"] and modal_1["pat"] == "acme warehouse" and modal_1["matchCnt"] == "3" and not modal_1["chk"], modal_1
        cdp.eval("""(() => {
          const sel = document.getElementById('spend-cat-edit-sel');
          sel.value = 'Shopping & Retail';
          sel.dispatchEvent(new Event('change'));
          document.getElementById('spend-cat-save-btn').click();
        })()""")
        wait_ms(260)
        after_single = cdp.eval("""(() => {
          const map = {};
          document.querySelectorAll('#spend-tbody .cat-badge-editable').forEach(b => map[b.dataset.txKey] = b.dataset.spendCat);
          return map;
        })()""")
        assert after_single["tx-ac-1"] == "Shopping & Retail" and after_single["tx-ac-2"] == "Other Spending" and after_single["tx-ac-3"] == "Other Spending", after_single

        # 22b. Edit tx-ac-2 -> Groceries WITH 'Also update all similar transactions' checked -> updates ALL 3 ACME WAREHOUSE rows (including tx-ac-1!) while keeping ACME FUEL as Gas & Auto
        cdp.eval("document.querySelector('#spend-tbody .cat-badge-editable[data-tx-key=\"tx-ac-2\"]').click()")
        wait_ms(180)
        cdp.eval("""(() => {
          const sel = document.getElementById('spend-cat-edit-sel');
          sel.value = 'Groceries';
          sel.dispatchEvent(new Event('change'));
          const chk = document.getElementById('spend-cat-similar-chk');
          chk.checked = true;
          chk.dispatchEvent(new Event('change'));
        })()""")
        wait_ms(140)
        prev_rows = cdp.eval("document.querySelectorAll('#spend-cat-preview-list .spend-cat-preview-row').length")
        assert prev_rows == 3, f"Expected 3 similar preview rows for acme warehouse, got {prev_rows}"
        cdp.eval("document.getElementById('spend-cat-save-btn').click()")
        wait_ms(280)
        after_bulk = cdp.eval("""(() => {
          const map = {};
          document.querySelectorAll('#spend-tbody .cat-badge-editable').forEach(b => map[b.dataset.txKey] = b.dataset.spendCat);
          const byCat = {};
          for (const c of (window.__MYNETWORTH__.getState().spendingByCategory || [])) byCat[c.key] = c.value;
          return { map, byCat, rules: window.__MYNETWORTH__.getState().spendCategoryRules, overrides: window.__MYNETWORTH__.getState().spendCategoryOverrides };
        })()""")
        assert after_bulk["map"]["tx-ac-1"] == "Groceries" and after_bulk["map"]["tx-ac-2"] == "Groceries" and after_bulk["map"]["tx-ac-3"] == "Groceries", after_bulk
        assert after_bulk["map"]["tx-gas-1"] == "Gas & Auto", after_bulk
        assert abs(after_bulk["byCat"].get("Groceries", 0) - 450.0) < 0.05, after_bulk
        assert len(after_bulk["rules"]) == 1 and len(after_bulk["overrides"]) == 0, after_bulk

        # 22c. Custom category on MYCLOUD PRO*<randomCode> -> matches both tx-sub-1 & tx-sub-2 via similarity normalization!
        cdp.eval("document.querySelector('#spend-tbody .cat-badge-editable[data-tx-key=\"tx-sub-1\"]').click()")
        wait_ms(160)
        sub_pat = cdp.eval("({pat: document.getElementById('spend-cat-pattern-in').value, cnt: document.getElementById('spend-cat-match-pill').textContent})")
        assert sub_pat["pat"] == "mycloud pro" and sub_pat["cnt"] == "2", sub_pat
        cdp.eval("""(() => {
          const sel = document.getElementById('spend-cat-edit-sel');
          sel.value = '__custom__';
          sel.dispatchEvent(new Event('change'));
          const ci = document.getElementById('spend-cat-custom-in');
          ci.value = 'Subscriptions';
          ci.dispatchEvent(new Event('input'));
          const chk = document.getElementById('spend-cat-similar-chk');
          chk.checked = true;
          chk.dispatchEvent(new Event('change'));
          document.getElementById('spend-cat-save-btn').click();
        })()""")
        wait_ms(260)

        # 22d. Re-tag misclassified spending row (tx-xfer-mis, -$500) to Transfers & Card Payments -> removed from spending total ($1,060 -> $560)!
        cdp.eval("document.querySelector('#spend-tbody .cat-badge-editable[data-tx-key=\"tx-xfer-mis\"]').click()")
        wait_ms(160)
        cdp.eval("""(() => {
          const sel = document.getElementById('spend-cat-edit-sel');
          sel.value = 'Transfers & Card Payments';
          sel.dispatchEvent(new Event('change'));
          document.getElementById('spend-cat-save-btn').click();
        })()""")
        wait_ms(320)

        # 22e. Full reload verifies server persistence across reload + Rules Manager + Chinese translation + Mobile zero overflow!
        cdp.call("Page.reload")
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(260)
        after_reload = cdp.eval("""(() => {
          const map = {};
          document.querySelectorAll('#spend-tbody .cat-badge-editable').forEach(b => map[b.dataset.txKey] = b.dataset.spendCat);
          const st = window.__MYNETWORTH__.getState();
          const byCat = {};
          for (const c of (st.spendingByCategory || [])) byCat[c.key] = c.value;
          return {
            map,
            byCat,
            totalSpend: st.spendingSummary.totalSpending,
            excludedXfers: st.spendingSummary.excludedTransfersCount,
            rulesBtnTxt: document.getElementById('spend-rules-btn')?.textContent || '',
          };
        })()""")
        assert after_reload["map"]["tx-ac-1"] == "Groceries" and after_reload["map"]["tx-ac-3"] == "Groceries", after_reload
        assert after_reload["map"]["tx-sub-1"] == "Subscriptions" and after_reload["map"]["tx-sub-2"] == "Subscriptions", after_reload
        assert "tx-xfer-mis" not in after_reload["map"] and after_reload["excludedXfers"] == 1, after_reload
        assert abs(after_reload["totalSpend"] - 560.0) < 0.05 and abs(after_reload["byCat"].get("Subscriptions", 0) - 50.0) < 0.05, after_reload
        assert "Category Rules (3)" in after_reload["rulesBtnTxt"], after_reload

        # Open Rules Manager modal & verify Chinese translation + mobile modal overflow <= 1px
        cdp.eval("document.getElementById('spend-rules-btn').click()")
        wait_ms(160)
        assert cdp.eval("document.querySelectorAll('#spend-rules-body .spend-rule-row').length") == 2
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(160)
        zh_rules = cdp.eval("document.getElementById('spend-rules-modal-title').textContent")
        assert zh_rules == "消费分类规则", zh_rules
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(160)
        sc_mob_ov = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert sc_mob_ov <= 1, f"Mobile Spending Rules modal overflow: {sc_mob_ov}px"
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(140)
        # Delete the Subscriptions rule inside Rules Manager -> both tx-sub rows revert to Other Spending
        cdp.eval("document.querySelectorAll('#spend-rules-body .spend-rule-row button')[1].click()")
        wait_ms(260)
        cdp.eval("document.querySelector('#spend-rules-modal [data-close=\"spend-rules-modal\"]').click()")
        wait_ms(140)
        after_del = cdp.eval("""(() => {
          const map = {};
          document.querySelectorAll('#spend-tbody .cat-badge-editable').forEach(b => map[b.dataset.txKey] = b.dataset.spendCat);
          return map;
        })()""")
        assert after_del["tx-sub-1"] == "Other Spending" and after_del["tx-sub-2"] == "Other Spending", after_del
        print(f"[PASS] 22. Spending Category Edit, Bulk Similar Rules, Custom Category, Transfer Re-tag & Reload Persistence E2E OK (Groceries=$450, Spend=$1,060->$560, mobileOverflow={sc_mob_ov}px)")
      finally:
        srv_sc.shutdown()
        srv_sc.server_close()

    # === 23. Manual Holding Asset Class Overrides, Multi-Account Scope, Custom Class, Cash KPI & Persistence ===
    with tempfile.TemporaryDirectory(prefix="nw_hold_cls_e2e_") as td_hc:
      tdp_hc = Path(td_hc)
      v_hc = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "FID_TAX": {
                  "id": "FID_TAX", "name": "Individual Brokerage", "institution": "Fidelity",
                  "type": "Brokerage", "taxBucket": "taxable", "currentValue": 55000.0,
                  "cashValue": 10000.0, "investedValue": 45000.0, "costBasis": 50000.0,
                  "dayGain": 0.0, "totalGain": 5000.0, "asOf": "2026-12-28",
              },
              "FID_IRA": {
                  "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
                  "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 45000.0,
                  "cashValue": 0.0, "investedValue": 45000.0, "costBasis": 40000.0,
                  "dayGain": 0.0, "totalGain": 5000.0, "asOf": "2026-12-28",
              },
          },
          "positions": [
              {"accountId": "FID_TAX", "accountName": "Individual Brokerage", "symbol": "SPAXX", "description": "Fidelity Gov Money Market", "quantity": 10000, "lastPrice": 1.0, "currentValue": 10000.0, "costBasis": 10000.0, "avgCost": 1.0, "totalGain": 0.0, "totalGainPct": 0.0, "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "Cash & Core", "isCoreCash": True, "asOf": "2026-12-28"},
              {"accountId": "FID_TAX", "accountName": "Individual Brokerage", "symbol": "SGOV", "description": "iShares 0-3 Month Treasury", "quantity": 300, "lastPrice": 100.0, "currentValue": 30000.0, "costBasis": 29900.0, "avgCost": 99.67, "totalGain": 100.0, "totalGainPct": 0.33, "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-28"},
              {"accountId": "FID_TAX", "accountName": "Individual Brokerage", "symbol": "MYETF", "description": "2x Tactical Growth ETF", "quantity": 150, "lastPrice": 100.0, "currentValue": 15000.0, "costBasis": 10100.0, "avgCost": 67.33, "totalGain": 4900.0, "totalGainPct": 48.51, "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-28"},
              {"accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "SGOV", "description": "iShares 0-3 Month Treasury", "quantity": 200, "lastPrice": 100.0, "currentValue": 20000.0, "costBasis": 19950.0, "avgCost": 99.75, "totalGain": 50.0, "totalGainPct": 0.25, "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-28"},
              {"accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "VOO", "description": "Vanguard S&P 500 ETF", "quantity": 50, "lastPrice": 500.0, "currentValue": 25000.0, "costBasis": 20050.0, "avgCost": 401.0, "totalGain": 4950.0, "totalGainPct": 24.69, "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "US Index & ETFs", "isCoreCash": False, "asOf": "2026-12-28"},
          ],
          "balanceHistory": [
              {"date": "2026-12-01", "accountId": "FID_TAX", "balance": 54000.0},
              {"date": "2026-12-01", "accountId": "FID_IRA", "balance": 44000.0},
              {"date": "2026-12-28", "accountId": "FID_TAX", "balance": 55000.0},
              {"date": "2026-12-28", "accountId": "FID_IRA", "balance": 45000.0},
          ],
          "transactions": [],
          "orders": [],
          "statements": [],
          "fixedAssets": [],
          "settings": {"holdingClassOverrides": {}},
      }
      (tdp_hc / "vault.json").write_text(json.dumps(v_hc), encoding="utf-8")
      srv_hc = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_hc / "vault.json", imports_dir=tdp_hc / "imp", archive_dir=tdp_hc / "arch",
          snaptrade_config_path=tdp_hc / "st.json", plaid_config_path=tdp_hc / "pl.json",
          ai_config_path=tdp_hc / "ai.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_hc.serve_forever, daemon=True).start()
      hc_url = f"http://127.0.0.1:{srv_hc.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": hc_url})
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(260)

        init_hc = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          const alloc = {};
          for (const a of (st.allocByClass || [])) alloc[a.key] = a.value;
          return {
            alloc,
            totalCash: st.totalCash,
            totalNetWorth: st.totalNetWorth,
            ovBtnHidden: document.getElementById('holdings-overrides-btn').hidden,
          };
        })()""")
        assert abs(init_hc["totalNetWorth"] - 100000.0) < 0.05 and abs(init_hc["totalCash"] - 10000.0) < 0.05, init_hc
        assert abs(init_hc["alloc"].get("Cash & Core", 0) - 10000.0) < 0.05 and init_hc["ovBtnHidden"], init_hc

        # 23a. Click SGOV badge (in FID_TAX) -> all 2 accounts pre-checked -> change to Cash & Core -> both accounts & Cash KPI jump $10k -> $60k!
        cdp.eval("document.querySelector('#holdings-tbody .cat-badge-editable[data-sym=\"SGOV\"][data-acct-id=\"FID_TAX\"]').click()")
        wait_ms(180)
        hc_m1 = cdp.eval("""(() => ({
          open: !document.getElementById('holding-class-modal').hidden,
          chk: document.getElementById('hc-all-accts-chk').checked,
          pill: document.getElementById('hc-acct-count-pill').textContent,
          prevRows: document.querySelectorAll('#hc-accts-preview .hc-acct-preview-row').length,
        }))()""")
        assert hc_m1["open"] and hc_m1["chk"] and hc_m1["pill"] == "2" and hc_m1["prevRows"] == 2, hc_m1
        cdp.eval("""(() => {
          const sel = document.getElementById('hc-class-sel');
          sel.value = 'Cash & Core';
          sel.dispatchEvent(new Event('change'));
          document.getElementById('hc-save-btn').click();
        })()""")
        wait_ms(280)
        after_sym = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          const alloc = {};
          for (const a of (st.allocByClass || [])) alloc[a.key] = a.value;
          const rows = {};
          document.querySelectorAll('#holdings-tbody .cat-badge-editable').forEach(b => rows[b.dataset.acctId + '|' + b.dataset.sym] = b.dataset.assetClass);
          return { rows, alloc, totalCash: st.totalCash, totalNetWorth: st.totalNetWorth };
        })()""")
        assert after_sym["rows"]["FID_TAX|SGOV"] == "Cash & Core" and after_sym["rows"]["FID_IRA|SGOV"] == "Cash & Core", after_sym
        assert abs(after_sym["alloc"].get("Cash & Core", 0) - 60000.0) < 0.05 and abs(after_sym["totalCash"] - 60000.0) < 0.05, after_sym
        assert abs(after_sym["totalNetWorth"] - 100000.0) < 0.05, after_sym

        # 23b. Override FID_IRA|SGOV ONLY -> uncheck apply-all, set to Fixed Income -> FID_TAX stays Cash & Core ($40k), FID_IRA becomes Fixed Income ($20k)
        cdp.eval("document.querySelector('#holdings-tbody .cat-badge-editable[data-sym=\"SGOV\"][data-acct-id=\"FID_IRA\"]').click()")
        wait_ms(180)
        cdp.eval("""(() => {
          const chk = document.getElementById('hc-all-accts-chk');
          chk.checked = false;
          chk.dispatchEvent(new Event('change'));
          const sel = document.getElementById('hc-class-sel');
          sel.value = 'Fixed Income';
          sel.dispatchEvent(new Event('change'));
          document.getElementById('hc-save-btn').click();
        })()""")
        wait_ms(280)
        after_acct = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          const alloc = {};
          for (const a of (st.allocByClass || [])) alloc[a.key] = a.value;
          const rows = {};
          document.querySelectorAll('#holdings-tbody .cat-badge-editable').forEach(b => rows[b.dataset.acctId + '|' + b.dataset.sym] = b.dataset.assetClass);
          return { rows, alloc, totalCash: st.totalCash };
        })()""")
        assert after_acct["rows"]["FID_TAX|SGOV"] == "Cash & Core" and after_acct["rows"]["FID_IRA|SGOV"] == "Fixed Income", after_acct
        assert abs(after_acct["alloc"].get("Cash & Core", 0) - 40000.0) < 0.05 and abs(after_acct["alloc"].get("Fixed Income", 0) - 20000.0) < 0.05, after_acct
        assert abs(after_acct["totalCash"] - 40000.0) < 0.05, after_acct

        # 23c. Switch to Aggregate Tickers & create a Custom Asset Class ('Leveraged ETFs') for MYETF
        cdp.eval("(() => { const c = document.getElementById('chk-holdings-group'); c.checked = true; c.dispatchEvent(new Event('change')); })()")
        wait_ms(160)
        cdp.eval("document.querySelector('#holdings-tbody .cat-badge-editable[data-sym=\"MYETF\"]').click()")
        wait_ms(180)
        cdp.eval("""(() => {
          const sel = document.getElementById('hc-class-sel');
          sel.value = '__custom__';
          sel.dispatchEvent(new Event('change'));
          const ci = document.getElementById('hc-custom-in');
          ci.value = 'Leveraged ETFs';
          ci.dispatchEvent(new Event('input'));
          document.getElementById('hc-save-btn').click();
        })()""")
        wait_ms(300)

        # 23d. Full page reload verifies durable server persistence across reload + Overview allocation + Asset Class treemap mode
        cdp.call("Page.reload")
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(260)
        cdp.eval("document.querySelector('#tm-color-group .seg-btn[data-metric=\"assetClass\"]').click()")
        wait_ms(160)
        after_hc_reload = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          const alloc = {};
          for (const a of (st.allocByClass || [])) alloc[a.key] = a.value;
          const rows = {};
          document.querySelectorAll('#holdings-tbody .cat-badge-editable').forEach(b => rows[b.dataset.acctId + '|' + b.dataset.sym] = b.dataset.assetClass);
          return {
            rows,
            alloc,
            totalCash: st.totalCash,
            ovBtnTxt: document.getElementById('holdings-overrides-btn')?.textContent || '',
            ovBtnHidden: document.getElementById('holdings-overrides-btn').hidden,
          };
        })()""")
        assert after_hc_reload["rows"]["FID_TAX|SGOV"] == "Cash & Core" and after_hc_reload["rows"]["FID_IRA|SGOV"] == "Fixed Income", after_hc_reload
        assert after_hc_reload["rows"]["FID_TAX|MYETF"] == "Leveraged ETFs", after_hc_reload
        assert abs(after_hc_reload["alloc"].get("Leveraged ETFs", 0) - 15000.0) < 0.05, after_hc_reload
        assert not after_hc_reload["ovBtnHidden"] and "Class Overrides (3)" in after_hc_reload["ovBtnTxt"], after_hc_reload

        # 23e. Open Overrides Manager, verify Chinese UI + mobile zero overflow, then delete MYETF override -> restores US Equities
        cdp.eval("document.getElementById('holdings-overrides-btn').click()")
        wait_ms(160)
        assert cdp.eval("document.querySelectorAll('#ho-body .spend-rule-row').length") == 3
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(160)
        assert cdp.eval("document.getElementById('ho-modal-title').textContent") == "持仓资产类别覆盖"
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(160)
        hc_mob_ov = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert hc_mob_ov <= 1, f"Mobile Holding Class Overrides modal overflow: {hc_mob_ov}px"
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(140)
        # Rows are sorted alphabetically: FID_IRA|SGOV (0), MYETF (1), SGOV (2) -> delete MYETF (index 1)
        cdp.eval("document.querySelectorAll('#ho-body .spend-rule-row button')[1].click()")
        wait_ms(260)
        cdp.eval("document.querySelector('#holding-overrides-modal [data-close=\"holding-overrides-modal\"]').click()")
        wait_ms(140)
        assert cdp.eval("document.querySelector('#holdings-tbody .cat-badge-editable[data-sym=\"MYETF\"]').dataset.assetClass") == "US Equities"
        print(f"[PASS] 23. Holding Asset Class Overrides, Multi-Account Scope, Custom Class, Cash KPI & Persistence E2E OK (Cash=$10k->$60k->$40k, mobileOverflow={hc_mob_ov}px)")
      finally:
        srv_hc.shutdown()
        srv_hc.server_close()

    # === 24. Fidelity Positions CSV Intraday Trade Today's Change == Net Worth Delta Consistency ===
    with tempfile.TemporaryDirectory(prefix="nw_csv_day_e2e_") as td_cd:
      tdp_cd = Path(td_cd)
      # Simulate already-saved vault where Fidelity Positions CSV had stale broker open-lot dayGain ($37,100)
      # while actual balanceHistory increased by +$66,500 (+$29,400 realized intraday profit from closed trades!)
      v_cd = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "FID_IRA": {
                  "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
                  "type": "Traditional IRA", "taxBucket": "tax_deferred",
                  "positionsSource": "positions_csv", "dayGainSource": "broker",
                  "currentValue": 1221510.0, "cashValue": 0.0, "investedValue": 1221510.0,
                  "costBasis": 1170500.0, "dayGain": 30900.0, "totalGain": 51010.0, "asOf": "2026-12-28",
              },
              "FID_HSA": {
                  "id": "FID_HSA", "name": "JING HSA", "institution": "Fidelity",
                  "type": "HSA", "taxBucket": "tax_free",
                  "positionsSource": "positions_csv", "dayGainSource": "broker",
                  "currentValue": 420001.4, "cashValue": 0.0, "investedValue": 420001.4,
                  "costBasis": 413800.0, "dayGain": 6200.0, "totalGain": 6201.4, "asOf": "2026-12-28",
              },
          },
          "positions": [
              {"accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "SOXX", "description": "iShares Semiconductor", "quantity": 7900, "lastPrice": 141.5, "currentValue": 1117850.0, "costBasis": 1067850.0, "avgCost": 135.17, "dayGain": 29900.0, "dayGainPct": 2.8, "dayGainSource": "broker", "totalGain": 50000.0, "totalGainPct": 4.68, "assetClass": "US Index & ETFs", "isCoreCash": False, "asOf": "2026-12-28"},
              {"accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "ETHT", "description": "2x Ether ETF", "quantity": 18250, "lastPrice": 5.68, "currentValue": 103660.0, "costBasis": 102650.0, "avgCost": 5.62, "dayGain": 1000.0, "dayGainPct": 0.97, "dayGainSource": "broker", "totalGain": 1010.0, "totalGainPct": 0.98, "assetClass": "Crypto & Digital", "isCoreCash": False, "asOf": "2026-12-28"},
              {"accountId": "FID_HSA", "accountName": "JING HSA", "symbol": "YINN", "description": "3x China Bull", "quantity": 21385, "lastPrice": 19.64, "currentValue": 420001.4, "costBasis": 413800.0, "avgCost": 19.35, "dayGain": 6200.0, "dayGainPct": 1.5, "dayGainSource": "broker", "totalGain": 6201.4, "totalGainPct": 1.5, "assetClass": "International Equity", "isCoreCash": False, "asOf": "2026-12-28"},
          ],
          "balanceHistory": [
              {"date": "2026-12-27", "accountId": "FID_IRA", "balance": 1180010.0, "source": "snaptrade_api"},
              {"date": "2026-12-27", "accountId": "FID_HSA", "balance": 395001.4, "source": "snaptrade_api"},
              {"date": "2026-12-28", "accountId": "FID_IRA", "balance": 1221510.0, "source": "positions_csv"},
              {"date": "2026-12-28", "accountId": "FID_HSA", "balance": 420001.4, "source": "positions_csv"},
          ],
          "transactions": [],
          "orders": [],
          "statements": [],
          "fixedAssets": [],
          "settings": {},
      }
      (tdp_cd / "vault.json").write_text(json.dumps(v_cd), encoding="utf-8")
      cd_live_q = {
          "SOXX": {"symbol": "SOXX", "price": 143.50, "prevClose": 141.76, "tradeDate": "2026-12-28"},
          "ETHT": {"symbol": "ETHT", "price": 5.72, "prevClose": 5.89, "tradeDate": "2026-12-28"},
          "YINN": {"symbol": "YINN", "price": 19.68, "prevClose": 20.44, "tradeDate": "2026-12-28"},
      }
      srv_cd = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_cd / "vault.json", imports_dir=tdp_cd / "imp", archive_dir=tdp_cd / "arch",
          snaptrade_config_path=tdp_cd / "st.json", plaid_config_path=tdp_cd / "pl.json",
          ai_config_path=tdp_cd / "ai.json", quote_fetcher=lambda _s: cd_live_q,
      )
      threading.Thread(target=srv_cd.serve_forever, daemon=True).start()
      cd_url = f"http://127.0.0.1:{srv_cd.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": cd_url})
        wait_ms(800)
        cd_res = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            nw: st.totalNetWorth,
            dayGain: st.dayGain,
            holdingsDayGain: st.holdingsDayGain,
            nonHoldingsDayGain: st.nonHoldingsDayGain,
            kpiDayTxt: document.getElementById('kpi-day')?.textContent || '',
            kpiDayTip: document.getElementById('kpi-day')?.title || '',
          };
        })()""")
        assert abs(cd_res["nw"] - 1641511.4) < 0.05, cd_res
        assert abs(cd_res["dayGain"] - 66500.0) < 0.05, cd_res
        assert abs(cd_res["holdingsDayGain"] - 37100.0) < 0.05, cd_res
        assert abs(cd_res["nonHoldingsDayGain"] - 29400.0) < 0.05, cd_res
        assert "$66,500.00" in cd_res["kpiDayTxt"] and "Realized / Cash / Bank:" in cd_res["kpiDayTip"], cd_res

        # Now refresh live market quotes -> Fidelity CSV holdings mark to live prices (+$15,800 SOXX + $730 ETHT + $855.40 YINN = +$17,385.40)
        # and Total Net Worth, Today's Change, and Holdings Today's Profit all move in exact 1:1 lockstep!
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(200)
        cdp.eval("document.getElementById('btn-refresh-quotes').click()")
        wait_ms(450)
        cd_live = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            nw: st.totalNetWorth,
            dayGain: st.dayGain,
            holdingsDayGain: st.holdingsDayGain,
            nonHoldingsDayGain: st.nonHoldingsDayGain,
          };
        })()""")
        exp_delta = round(7900 * (143.50 - 141.50) + 18250 * (5.72 - 5.68) + 21385 * (19.68 - 19.64), 2)
        assert abs(cd_live["nw"] - (1641511.4 + exp_delta)) < 0.1, (cd_live, exp_delta)
        assert abs(cd_live["dayGain"] - (66500.0 + exp_delta)) < 0.1, (cd_live, exp_delta)
        assert abs(cd_live["holdingsDayGain"] - (37100.0 + exp_delta)) < 0.1, (cd_live, exp_delta)
        assert abs(cd_live["nonHoldingsDayGain"] - 29400.0) < 0.1, cd_live
        print(f"[PASS] 24. Fidelity Positions CSV Live Quote Marking & Today's Change == Net Worth Consistency E2E OK (NW+$17,385.40, Day=+$83,885.40, OpenHld=+$54,485.40, Realized=+$29,400)")
      finally:
        srv_cd.shutdown()
        srv_cd.server_close()

    # === 25. Periodic Extended-Hours Quote Auto-Sync Frequency Selector, Sync Modal Sync, Auto-Update & ZH/Mobile ===
    with tempfile.TemporaryDirectory(prefix="nw_ext_auto_e2e_") as td_eq:
      tdp_eq = Path(td_eq)
      v_eq = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "FID_EQ": {
                  "id": "FID_EQ", "name": "Individual Brokerage", "institution": "Fidelity",
                  "type": "Brokerage", "taxBucket": "taxable", "currentValue": 14000.0,
                  "cashValue": 0.0, "investedValue": 14000.0, "costBasis": 10000.0,
                  "dayGain": 500.0, "totalGain": 4000.0, "asOf": "2026-12-28",
              },
          },
          "positions": [{
              "accountId": "FID_EQ", "accountName": "Individual Brokerage", "symbol": "NVDA",
              "description": "NVIDIA Corp", "quantity": 100, "lastPrice": 140.0,
              "currentValue": 14000.0, "costBasis": 10000.0, "avgCost": 100.0,
              "dayGain": 500.0, "dayGainPct": 5.0, "dayGainSource": "broker",
              "totalGain": 4000.0, "totalGainPct": 40.0, "assetClass": "US Equities",
              "isCoreCash": False, "asOf": "2026-12-28",
              "extPrice": 142.0, "extBasePrice": 140.0, "extChange": 2.0, "extChangePct": 1.43,
              "extGain": 200.0, "extSession": "post", "extTime": "2026-12-28T21:15:00Z",
              "extDate": "2026-12-28", "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
          }],
          "balanceHistory": [
              {"date": "2026-12-27", "accountId": "FID_EQ", "balance": 13500.0},
              {"date": "2026-12-28", "accountId": "FID_EQ", "balance": 14000.0},
          ],
          "imports": [
              {"filename": "Portfolio_Positions_Old.csv", "importedAt": "2026-12-27T18:00:00Z", "rowsAdded": 12},
          ],
          "transactions": [],
          "orders": [],
          "statements": [],
          "fixedAssets": [],
          "settings": {},
      }
      (tdp_eq / "vault.json").write_text(json.dumps(v_eq), encoding="utf-8")
      eq_quote_box = {
          "NVDA": {
              "symbol": "NVDA", "price": 140.0, "prevClose": 135.0, "tradeDate": "2026-12-28",
              "extPrice": 142.0, "extBasePrice": 140.0, "extSession": "post",
              "extTime": "2026-12-28T21:15:00Z", "extDate": "2026-12-28",
              "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
          }
      }
      srv_eq = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_eq / "vault.json", imports_dir=tdp_eq / "imp", archive_dir=tdp_eq / "arch",
          snaptrade_config_path=tdp_eq / "st.json", plaid_config_path=tdp_eq / "pl.json",
          ai_config_path=tdp_eq / "ai.json", quote_fetcher=lambda _s: dict(eq_quote_box),
      )
      threading.Thread(target=srv_eq.serve_forever, daemon=True).start()
      eq_url = f"http://127.0.0.1:{srv_eq.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": eq_url})
        wait_ms(800)

        init_eq = cdp.eval("""(() => ({
          cardHidden: document.getElementById('next-day-card').hidden,
          wrapHidden: document.getElementById('nd-autosync-wrap').hidden,
          selVal: document.getElementById('nd-autosync-sel').value,
          estNw: document.getElementById('nd-est-nw').textContent,
          estProf: document.getElementById('nd-est-profit').textContent,
          stateMins: window.__MYNETWORTH__.getState().extQuoteAutoSyncMinutes,
        }))()""")
        assert not init_eq["cardHidden"] and not init_eq["wrapHidden"], init_eq
        assert init_eq["selVal"] == "5" and init_eq["stateMins"] == 5, init_eq
        assert "$14,200.00" in init_eq["estNw"] and "+$200.00" in init_eq["estProf"], init_eq

        # 25a. Change frequency on #next-day-card to 2m -> persists to server & syncs Sync Modal selector
        cdp.eval("""(() => {
          const s = document.getElementById('nd-autosync-sel');
          s.value = '2';
          s.dispatchEvent(new Event('change'));
        })()""")
        wait_ms(320)
        assert srv_eq.ext_quote_mgr.public_status()["autoSyncMinutes"] == 2
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(180)
        assert cdp.eval("document.getElementById('st-ext-autosync-interval').value") == "2"

        # 25b. Change frequency inside Sync Modal to 0 (Off) -> syncs #next-day-card selector & dot
        cdp.eval("""(() => {
          const s = document.getElementById('st-ext-autosync-interval');
          s.value = '0';
          s.dispatchEvent(new Event('change'));
        })()""")
        wait_ms(320)
        cdp.eval("document.querySelector('#sync-modal [data-close=\"sync-modal\"]').click()")
        wait_ms(140)
        off_eq = cdp.eval("""(() => ({
          selVal: document.getElementById('nd-autosync-sel').value,
          dotOn: document.getElementById('nd-autosync-dot').classList.contains('on'),
          dotPaused: document.getElementById('nd-autosync-dot').classList.contains('paused'),
        }))()""")
        assert off_eq["selVal"] == "0" and not off_eq["dotOn"] and not off_eq["dotPaused"], off_eq

        # 25c. Set to 1m, reload full page -> verify durable server persistence across reload
        cdp.eval("""(() => {
          const s = document.getElementById('nd-autosync-sel');
          s.value = '1';
          s.dispatchEvent(new Event('change'));
        })()""")
        wait_ms(320)
        cdp.call("Page.reload")
        wait_ms(800)
        assert cdp.eval("document.getElementById('nd-autosync-sel').value") == "1"

        # 25d. Trigger server background extended-hours quote refresh ($142 -> $146 = +$600) ->
        #      client poller automatically updates #next-day-card without user clicking Refresh and with zero fake import toasts!
        cdp.eval("document.getElementById('toast-stack').innerHTML = ''")
        eq_quote_box["NVDA"] = dict(eq_quote_box["NVDA"], extPrice=146.0, extTime="2026-12-28T21:20:00Z")
        srv_eq.ext_quote_mgr.run_once()
        # Wait up to 6.5s for the 4.5s server poller to pull the bumped rev automatically
        deadline_eq = time.time() + 6.5
        auto_res = None
        while time.time() < deadline_eq:
          auto_res = cdp.eval("""(() => ({
            estNw: document.getElementById('nd-est-nw').textContent,
            estProf: document.getElementById('nd-est-profit').textContent,
            toasts: Array.from(document.querySelectorAll('#toast-stack .toast')).map(n => n.textContent),
          }))()""")
          if "+$600.00" in auto_res["estProf"]:
            break
          wait_ms(250)
        assert auto_res and "$14,600.00" in auto_res["estNw"] and "+$600.00" in auto_res["estProf"], auto_res
        assert not any("Portfolio_Positions_Old.csv" in t for t in auto_res["toasts"]), auto_res

        # 25e. Verify CD position (69355NPP4) displays 0.00% / $0.00 profit in Holdings table & Unrealized KPI
        cdp.eval("""(async () => {
          const r = await fetch('/api/vault');
          const d = await r.json();
          const v = d.vault;
          v.positions.push({
            accountId: 'FID_EQ', accountName: 'Individual Brokerage', symbol: '69355NPP4',
            description: 'PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US',
            quantity: 5000, lastPrice: 99.9428, currentValue: 499714.0,
            costBasis: 5000.0, avgCost: 1.0, totalGain: 494714.0, totalGainPct: 9894.28,
            dayGain: 0.0, dayGainPct: 0.0, assetClass: 'Cash & Core', isCoreCash: false, asOf: '2026-12-28',
          });
          v.accounts.FID_EQ.currentValue = 513714.0;
          v.accounts.FID_EQ.costBasis = 15000.0;
          v.accounts.FID_EQ.totalGain = 498714.0;
          await fetch('/api/vault', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ replaceFull: true, vault: v }),
          });
        })()""")
        wait_ms(350)
        cdp.call("Page.reload")
        wait_ms(700)
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(260)
        cd_ui = cdp.eval("""(() => {
          const rows = Array.from(document.querySelectorAll('#holdings-tbody tr'));
          const cdRow = rows.find(r => r.textContent.includes('69355NPP4'));
          const cells = cdRow ? Array.from(cdRow.querySelectorAll('td')).map(td => td.textContent.trim()) : [];
          return {
            found: Boolean(cdRow),
            cells,
            unrealizedTxt: document.getElementById('kpi-unrealized')?.textContent || '',
          };
        })()""")
        assert cd_ui["found"] and "$0.00" in cd_ui["cells"] and "0.00%" in cd_ui["cells"], cd_ui
        assert "9,894" not in " ".join(cd_ui["cells"]) and "+$4,000.00" in cd_ui["unrealizedTxt"], cd_ui

        cdp.eval("window.__MYNETWORTH__.setView('overview')")
        wait_ms(200)
        # 25f. Verify Simplified Chinese translation & mobile 412x915 zero horizontal overflow
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        zh_eq = cdp.eval("""(() => ({
          lbl: document.querySelector('#nd-autosync-wrap .nd-autosync-lbl').textContent,
          opt0: document.querySelector('#nd-autosync-sel option[value="0"]').textContent,
          opt5: document.querySelector('#nd-autosync-sel option[value="5"]').textContent,
        }))()""")
        assert zh_eq["lbl"] == "自动" and zh_eq["opt0"] == "关闭" and zh_eq["opt5"] == "5分", zh_eq
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(180)
        eq_mob_ov = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert eq_mob_ov <= 1, f"Mobile Next-Day Auto-Sync card horizontal overflow: {eq_mob_ov}px"
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(120)
        print(f"[PASS] 25. Extended-Hours Quote Auto-Sync Frequency, Modal Sync, Background Poll Update & ZH/Mobile E2E OK (+$200->+$600 auto, mobileOverflow={eq_mob_ov}px)")
      finally:
        srv_eq.shutdown()
        srv_eq.server_close()

    # === 26. Chart & Diagram PNG Snapshot Export Across All 11 Charts (Desktop + Android Bridge + ZH + Minimized Guard) ===
    cdp.call("Page.navigate", {"url": html_path.resolve().as_uri()})
    wait_ms(800)
    # Seed a sample fixed asset so all 11 charts (including Fixed Assets History) have live plotted data
    cdp.eval("""(() => {
      window.__MYNETWORTH__.setView('assets');
    })()""")
    wait_ms(200)
    cdp.eval("""(() => {
      const nameIn = document.getElementById('fa-name');
      const valIn = document.getElementById('fa-value');
      if (nameIn && valIn) {
        nameIn.value = 'Primary Home';
        valIn.value = '1200000';
        document.getElementById('fa-save-btn')?.click();
      }
    })()""")
    wait_ms(260)

    snap_cases = [
        ("overview", "networth"),
        ("overview", "allocation"),
        ("overview", "us-rank"),
        ("flow", "flow"),
        ("holdings", "holdings-map"),
        ("trading", "trading"),
        ("cashflow", "cashflow"),
        ("spending", "spending"),
        ("spending", "spending-donut"),
        ("assets", "fixed-assets"),
        ("retirement", "retirement"),
    ]
    btn_count = cdp.eval("document.querySelectorAll('[data-snap-chart]').length")
    assert btn_count == 11, f"Expected 11 chart snapshot buttons, found {btn_count}"
    snaps_ok = {}
    for view_key, chart_key in snap_cases:
      cdp.eval(f"window.__MYNETWORTH__.setView({json.dumps(view_key)})")
      wait_ms(260)
      res = cdp.eval(f"window.__MYNETWORTH__.renderChartSnapshot({json.dumps(chart_key)})")
      assert res and res["filename"].endswith(".png"), (chart_key, res)
      assert res["dataUrl"].startswith("data:image/png;base64,"), (chart_key, res["filename"])
      raw_png = base64.b64decode(res["dataUrl"].split(",", 1)[1])
      assert raw_png[:8] == b"\x89PNG\r\n\x1a\n" and len(raw_png) > 4000, (chart_key, len(raw_png))
      assert res["width"] >= 900 and res["height"] >= 400, (chart_key, res["width"], res["height"])
      snaps_ok[chart_key] = (res["width"], res["height"], len(raw_png))
      if args.screenshots_dir and chart_key in ("networth", "allocation", "holdings-map", "flow"):
        (args.screenshots_dir / f"snap_{chart_key}.png").write_bytes(raw_png)

    # Verify clicking real button on Holdings Map triggers Android native bridge when present + Chinese toast
    cdp.eval("window.__MYNETWORTH__.setView('holdings')")
    wait_ms(220)
    cdp.eval("window.__MYNETWORTH__.setLang('zh')")
    wait_ms(160)
    and_snap = cdp.eval("""(() => {
      let saved = null;
      window.MyNetWorthAndroid = {
        saveFile: (fn, mime, b64, isB64) => { saved = { fn, mime, b64Len: b64.length, isB64 }; },
      };
      document.getElementById('toast-stack').innerHTML = '';
      document.querySelector('[data-snap-chart="holdings-map"]').click();
      const toasts = Array.from(document.querySelectorAll('#toast-stack .toast')).map(t => t.textContent);
      delete window.MyNetWorthAndroid;
      return { saved, toasts };
    })()""")
    assert and_snap["saved"] and and_snap["saved"]["mime"] == "image/png" and and_snap["saved"]["isB64"] is True and and_snap["saved"]["b64Len"] > 5000, and_snap
    assert any("已保存图表快照：" in t for t in and_snap["toasts"]), and_snap
    cdp.eval("window.__MYNETWORTH__.setLang('en')")
    wait_ms(120)

    # Verify clicking snapshot on a minimized panel gracefully shows error toast instead of crashing
    cdp.eval("document.getElementById('btn-hld-map-min').click()")
    wait_ms(140)
    min_snap = cdp.eval("""(() => {
      document.getElementById('toast-stack').innerHTML = '';
      document.querySelector('[data-snap-chart="holdings-map"]').click();
      return Array.from(document.querySelectorAll('#toast-stack .toast')).map(t => t.textContent);
    })()""")
    assert any("Expand chart to save snapshot" in t for t in min_snap), min_snap
    cdp.eval("document.getElementById('btn-hld-map-min').click()")
    wait_ms(120)
    print(f"[PASS] 26. All 11 Chart & Diagram PNG Snapshots E2E OK (Desktop+Android+ZH+MinGuard, sample={snaps_ok['holdings-map']})")

    # === 27. Net Worth Trajectory Custom Time Period, Max Drawdown & Arbitrary Account Combination E2E ===
    cdp.eval("window.__MYNETWORTH__.setView('overview')")
    wait_ms(260)
    base_nw = cdp.eval("window.__MYNETWORTH__.getNwTrajectoryState()")
    assert base_nw["pointsCount"] >= 24 and not base_nw["isCustomPeriod"] and not base_nw["isCustomAccounts"], base_nw
    # 27.0 Verify Max Drawdown in specified period (baseline ALL period + pill + Privacy Mode + Drawdown sub-pane toggle)
    base_dd = base_nw["maxDrawdown"]
    assert base_dd is not None and isinstance(base_dd["pct"], (int, float)) and base_dd["pct"] <= 0, base_nw
    base_dd_txt = cdp.eval("document.getElementById('nw-filter-maxdd')?.textContent || ''")
    assert not cdp.eval("document.getElementById('nw-filter-maxdd').hidden") and "Max DD:" in base_dd_txt, base_dd_txt
    if base_dd["hasDrawdown"]:
      assert base_dd["peakDate"] < base_dd["troughDate"] and base_dd["amount"] < 0 and base_dd["peakVal"] > base_dd["troughVal"], base_dd
      exp_pct = round(((base_dd["troughVal"] - base_dd["peakVal"]) / base_dd["peakVal"]) * 100.0, 2)
      assert abs(base_dd["pct"] - exp_pct) <= 0.02, (base_dd, exp_pct)
      assert f"{base_dd['pct']:.1f}%" in base_dd_txt, (base_dd_txt, base_dd)
    # Verify Drawdown sub-pane OFF still renders cleanly with main-pane Max DD badge
    cdp.eval("document.getElementById('chk-drawdown').click()")
    wait_ms(140)
    assert count_non_white_pixels(cdp, "nw-canvas-base") > 400, "NW chart blank when Drawdown sub-pane unchecked"
    cdp.eval("document.getElementById('chk-drawdown').click()")
    wait_ms(140)
    all_ids = base_nw["activeAccountIds"]
    assert len(all_ids) >= 4, f"Expected >=4 accounts in demo vault, got {all_ids}"

    # 27a. Open multi-account combination popover, Clear, select an arbitrary 2-account subset across institutions
    cdp.eval("document.getElementById('nw-acct-picker-btn').click()")
    wait_ms(120)
    assert cdp.eval("!document.getElementById('nw-acct-pop').hidden"), "Account combination popover did not open"
    pick_two = [all_ids[0], all_ids[2]]
    cdp.eval("document.getElementById('nw-acct-none-btn').click()")
    wait_ms(120)
    empty_nw = cdp.eval("window.__MYNETWORTH__.getNwTrajectoryState()")
    assert empty_nw["pointsCount"] == 0 and empty_nw["activeAccountIds"] == [], empty_nw
    assert cdp.eval("document.getElementById('nw-filter-maxdd').hidden"), "Max DD pill should hide when 0 accounts selected"
    assert cdp.eval("!document.getElementById('nw-empty').hidden && !document.getElementById('nw-empty-reset-btn').hidden")
    for aid in pick_two:
      cdp.eval(f"document.querySelector('#nw-acct-list input[data-acct-id={json.dumps(aid)}]').click()")
      wait_ms(80)
    cdp.eval("document.getElementById('nw-acct-done-btn').click()")
    wait_ms(140)
    assert cdp.eval("document.getElementById('nw-acct-pop').hidden"), "Done button should close popover"

    # 27b. Choose an arbitrary custom date range inside history & verify period-scoped Max Drawdown recalculates strictly inside [cust_start, cust_end]
    cust_start = "2024-06-01"
    cust_end = "2025-06-30"
    cdp.eval(f"""(() => {{
      const sIn = document.getElementById('nw-date-start');
      const eIn = document.getElementById('nw-date-end');
      sIn.value = {json.dumps(cust_start)};
      sIn.dispatchEvent(new Event('change', {{ bubbles: true }}));
      eIn.value = {json.dumps(cust_end)};
      eIn.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()""")
    wait_ms(220)
    cust_nw = cdp.eval("window.__MYNETWORTH__.getNwTrajectoryState()")
    assert cust_nw["periodMode"] == "CUSTOM" and cust_nw["isCustomPeriod"] and cust_nw["isCustomAccounts"], cust_nw
    assert set(cust_nw["activeAccountIds"]) == set(pick_two), (cust_nw, pick_two)
    assert cust_nw["pointsCount"] >= 5 and cust_nw["firstPoint"]["date"] >= cust_start and cust_nw["lastPoint"]["date"] <= cust_end, cust_nw
    cust_dd = cust_nw["maxDrawdown"]
    assert cust_dd is not None and cust_dd["pct"] <= 0, cust_nw
    if cust_dd["hasDrawdown"]:
      assert cust_start <= cust_dd["peakDate"] < cust_dd["troughDate"] <= cust_end, cust_dd
    cust_dd_txt = cdp.eval("document.getElementById('nw-filter-maxdd')?.textContent || ''")
    assert not cdp.eval("document.getElementById('nw-filter-maxdd').hidden") and "Max DD:" in cust_dd_txt, cust_dd_txt
    assert 0 < cust_nw["lastPoint"]["total"] < base_nw["lastPoint"]["total"], (cust_nw, base_nw)
    assert count_non_white_pixels(cdp, "nw-canvas-base") > 400, "Custom trajectory chart blank"

    # 27c. Verify all 5 chart modes (Total, By Institution, By Account, By Tax Bucket, Net Worth vs Invested) draw cleanly with custom filter
    for m_key in ("institution", "accounts", "tax", "capital", "total"):
      cdp.eval(f"document.querySelector('#nw-mode-group [data-mode=\"{m_key}\"]').click()")
      wait_ms(100)
      assert count_non_white_pixels(cdp, "nw-canvas-base") > 300, f"Custom trajectory blank in mode {m_key}"

    # 27d. Verify PNG snapshot renders cleanly with custom period & account combination
    cust_snap = cdp.eval("window.__MYNETWORTH__.renderChartSnapshot('networth')")
    assert cust_snap and cust_snap["dataUrl"].startswith("data:image/png;base64,") and cust_snap["width"] >= 900, cust_snap

    # 27e. Verify persistence across page reload (localStorage standalone mode)
    wait_ms(550)  # let debounced scheduleSettingsSave flush
    cdp.call("Page.reload", {})
    wait_ms(900)
    reloaded_nw = cdp.eval("window.__MYNETWORTH__.getNwTrajectoryState()")
    assert reloaded_nw["periodMode"] == "CUSTOM" and reloaded_nw["startDate"] == cust_start and reloaded_nw["endDate"] == cust_end, reloaded_nw
    assert set(reloaded_nw["activeAccountIds"]) == set(pick_two), reloaded_nw

    # 27f. Verify Chinese (ZH) labels (incl. 最大回撤) & Mobile 412x915 zero horizontal overflow
    cdp.eval("window.__MYNETWORTH__.setLang('zh')")
    wait_ms(160)
    zh_lbl = cdp.eval("document.getElementById('nw-acct-btn-lbl')?.textContent || ''")
    zh_dd = cdp.eval("document.getElementById('nw-filter-maxdd')?.textContent || ''")
    assert "账户：" in zh_lbl, f"Expected Chinese account combination label, got {zh_lbl!r}"
    assert "最大回撤:" in zh_dd, f"Expected Chinese Max DD pill, got {zh_dd!r}"
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
    wait_ms(220)
    mob_ovf = cdp.eval("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")
    assert mob_ovf == 0, f"Mobile horizontal overflow on custom NW filter bar: {mob_ovf}px"
    cdp.call("Emulation.clearDeviceMetricsOverride", {})
    cdp.eval("window.__MYNETWORTH__.setLang('en')")
    wait_ms(140)

    # 27g. Reset restores global timeframe & all accounts cleanly
    cdp.eval("document.getElementById('nw-filter-reset-btn').click()")
    wait_ms(200)
    rst_nw = cdp.eval("window.__MYNETWORTH__.getNwTrajectoryState()")
    assert not rst_nw["isCustomPeriod"] and not rst_nw["isCustomAccounts"] and len(rst_nw["activeAccountIds"]) == len(all_ids), rst_nw
    print(f"[PASS] 27. Net Worth Trajectory Custom Period, Max Drawdown & Account Combination E2E OK (pts={cust_nw['pointsCount']}, {cust_nw['activeStart']}->{cust_nw['activeEnd']}, baseDD={base_dd['pct']}%, custDD={cust_dd['pct']}%, accts={len(pick_two)}, reloaded=OK, mobileOverflow=0px)")

    # === 28. Trading "By Ticker" Chart Renders ALL Traded Tickers (No 12-Ticker Truncation) ===
    with tempfile.TemporaryDirectory(prefix="nw_byticker_") as td_bt:
      tdp_bt = Path(td_bt)
      txs_30 = []
      for idx_t in range(30):
        sym = f"TK{idx_t:02d}"
        buy_px = 100.0
        # 18 winners (+$1,800 .. +$100) and 12 losers (-$100 .. -$1,200)
        sell_px = 100.0 + (18 - idx_t) if idx_t < 18 else 100.0 - (idx_t - 17)
        txs_30.append({
            "id": f"bt_b_{idx_t}", "date": "2026-06-01", "accountId": "A_TR", "accountName": "Trading",
            "category": "trade_buy", "action": "YOU BOUGHT", "symbol": sym, "description": f"Ticker {sym}",
            "quantity": 100.0, "price": buy_px, "amount": -10000.0, "commission": 0.0, "fees": 0.0,
        })
        txs_30.append({
            "id": f"bt_s_{idx_t}", "date": "2026-06-10", "accountId": "A_TR", "accountName": "Trading",
            "category": "trade_sell", "action": "YOU SOLD", "symbol": sym, "description": f"Ticker {sym}",
            "quantity": 100.0, "price": sell_px, "amount": round(100.0 * sell_px, 2), "commission": 0.0, "fees": 0.0,
        })
      v_bt = {
          "version": 1, "isDemo": False,
          "accounts": {
              "A_TR": {
                  "id": "A_TR", "name": "Trading", "institution": "Fidelity", "type": "Individual Brokerage",
                  "taxBucket": "taxable", "currentValue": 50000.0, "cashValue": 50000.0, "investedValue": 0.0,
                  "asOf": "2026-06-10",
              },
          },
          "positions": [{"accountId": "A_TR", "accountName": "Trading", "symbol": "SPAXX", "description": "Cash", "quantity": 50000.0, "lastPrice": 1.0, "currentValue": 50000.0, "isCoreCash": True, "asOf": "2026-06-10"}],
          "transactions": txs_30,
          "orders": [], "balanceHistory": [{"date": "2026-06-10", "accountId": "A_TR", "balance": 50000.0, "source": "positions_csv"}],
          "statements": [], "fixedAssets": [], "settings": {},
      }
      (tdp_bt / "vault.json").write_text(json.dumps(v_bt), encoding="utf-8")
      srv_bt = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_bt / "vault.json", imports_dir=tdp_bt / "imp", archive_dir=tdp_bt / "arch",
          snaptrade_config_path=tdp_bt / "st.json", plaid_config_path=tdp_bt / "pl.json",
          ai_config_path=tdp_bt / "ai.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_bt.serve_forever, daemon=True).start()
      bt_url = f"http://127.0.0.1:{srv_bt.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": bt_url})
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('trading')")
        wait_ms(220)
        cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"by_symbol\"]').click()")
        wait_ms(260)
        bt_fifo = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
        assert bt_fifo["mode"] == "by_symbol" and bt_fifo["renderedTickers"] == 30, f"Expected all 30 tickers rendered, got {bt_fifo}"
        assert bt_fifo["symbols"][0] == "TK00" and bt_fifo["symbols"][-1] == "TK29", f"Expected top winner TK00 and biggest loser TK29, got {bt_fifo['symbols'][:3]} .. {bt_fifo['symbols'][-3:]}"
        assert bt_fifo["scrollable"] and bt_fifo["canvasH"] > bt_fifo["viewportH"], bt_fifo
        # Scroll to bottom and hover the 30th ticker (TK29) -> overlay renders cleanly inside visible viewport!
        ov_px_bot = cdp.eval("""(() => {
          const st = document.getElementById('trading-stage');
          const ov = document.getElementById('tr-canvas-overlay');
          st.scrollTop = st.scrollHeight;
          const r = ov.getBoundingClientRect();
          const stR = st.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('mousemove', { clientX: stR.left + stR.width * 0.5, clientY: stR.bottom - 18, bubbles: true }));
          const ctx = ov.getContext('2d');
          const d = ctx.getImageData(0, 0, ov.width, ov.height).data;
          let opaque = 0;
          for (let i = 3; i < d.length; i += 16) if (d[i] > 20) opaque++;
          return opaque;
        })()""")
        assert ov_px_bot > 150, f"Expected tooltip overlay on scrolled bottom ticker TK29, got {ov_px_bot}"
        # Aggregated Trades tab also renders all 30 tickers!
        cdp.eval("document.querySelector('#tr-ledger-tabs .seg-btn[data-tab=\"aggregated\"]').click()")
        wait_ms(240)
        bt_agg = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
        assert bt_agg["renderedTickers"] == 30 and bt_agg["symbols"][-1] == "TK29", bt_agg
        # PNG snapshot captures all 30 tickers in a full-height image
        bt_snap = cdp.eval("window.__MYNETWORTH__.renderChartSnapshot('trading')")
        assert bt_snap["height"] >= 700 and bt_snap["dataUrl"].startswith("data:image/png;base64,"), bt_snap
        # Switching back to Cumulative P&L removes scroll mode and restores normal canvas height
        cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"equity\"]').click()")
        wait_ms(200)
        bt_eq = cdp.eval("""(() => ({
          st: window.__MYNETWORTH__.getTradingChartState(),
          hasScrollCls: document.getElementById('trading-stage').classList.contains('by-symbol-scroll'),
          scrollTop: document.getElementById('trading-stage').scrollTop,
        }))()""")
        assert not bt_eq["hasScrollCls"] and bt_eq["scrollTop"] == 0 and bt_eq["st"]["kind"] == "equity", bt_eq
        print(f"[PASS] 28. Trading By-Ticker All-Symbols Scrollable Chart & Full Snapshot OK (tickers={bt_fifo['renderedTickers']}/30, canvasH={bt_fifo['canvasH']}px, agg={bt_agg['renderedTickers']}/30, snapH={bt_snap['height']}px)")
      finally:
        srv_bt.shutdown()
        srv_bt.server_close()

    # === 29. Trading "By Tax Bucket" (Cash->Taxable + Bank Interest Income) + Drill-Down ===
    with tempfile.TemporaryDirectory(prefix="nw_bytax_") as td_tb:
      tdp_tb = Path(td_tb)
      v_tb = {
          "version": 1, "isDemo": False,
          "accounts": {
              "A_TAX1": {"id": "A_TAX1", "name": "Individual A", "institution": "Fidelity", "type": "Individual Brokerage", "taxBucket": "taxable", "maskedNumber": "•••1001", "currentValue": 50000.0, "cashValue": 50000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_TAX2": {"id": "A_TAX2", "name": "Individual B", "institution": "Charles Schwab", "type": "Individual Brokerage", "taxBucket": "taxable", "maskedNumber": "•••1002", "currentValue": 25000.0, "cashValue": 25000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_CMA": {"id": "A_CMA", "name": "Cash Management", "institution": "Fidelity", "type": "Cash Management", "taxBucket": "cash", "maskedNumber": "•••1003", "currentValue": 40000.0, "cashValue": 40000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_CITI_CD": {"id": "A_CITI_CD", "name": "Citi CD", "institution": "Citi", "type": "Cash & Banking", "snapKind": "deposit", "taxBucket": "cash", "maskedNumber": "•••1005", "currentValue": 100000.0, "cashValue": 100000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_CHK": {"id": "A_CHK", "name": "Checking", "institution": "Bank of America", "type": "Cash & Banking", "snapKind": "deposit", "taxBucket": "cash", "maskedNumber": "•••1004", "currentValue": 12000.0, "cashValue": 12000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_IRA1": {"id": "A_IRA1", "name": "Trad IRA A", "institution": "Fidelity", "type": "Traditional IRA", "snapKind": "investment", "taxBucket": "tax_deferred", "maskedNumber": "•••2001", "currentValue": 140000.0, "cashValue": 140000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_IRA2": {"id": "A_IRA2", "name": "Trad IRA B", "institution": "Fidelity", "type": "Traditional IRA", "snapKind": "investment", "taxBucket": "tax_deferred", "maskedNumber": "•••2002", "currentValue": 60000.0, "cashValue": 60000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_ROTH": {"id": "A_ROTH", "name": "Roth IRA", "institution": "Fidelity", "type": "Roth IRA", "snapKind": "investment", "taxBucket": "tax_free", "maskedNumber": "•••3001", "currentValue": 80000.0, "cashValue": 80000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
              "A_HSA": {"id": "A_HSA", "name": "HSA", "institution": "Fidelity", "type": "HSA", "snapKind": "investment", "taxBucket": "hsa", "maskedNumber": "•••4001", "currentValue": 30000.0, "cashValue": 30000.0, "investedValue": 0.0, "asOf": "2026-06-15"},
          },
          "positions": [
              {"accountId": "A_TAX1", "accountName": "Individual A", "symbol": "SPAXX", "description": "Cash", "quantity": 50000.0, "lastPrice": 1.0, "currentValue": 50000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_TAX2", "accountName": "Individual B", "symbol": "CASH", "description": "Cash", "quantity": 25000.0, "lastPrice": 1.0, "currentValue": 25000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_CMA", "accountName": "Cash Management", "symbol": "SPAXX", "description": "Cash", "quantity": 40000.0, "lastPrice": 1.0, "currentValue": 40000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_CITI_CD", "accountName": "Citi CD", "symbol": "CASH", "description": "Cash", "quantity": 100000.0, "lastPrice": 1.0, "currentValue": 100000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_CHK", "accountName": "Checking", "symbol": "CASH", "description": "Cash", "quantity": 12000.0, "lastPrice": 1.0, "currentValue": 12000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_IRA1", "accountName": "Trad IRA A", "symbol": "SPAXX", "description": "Cash", "quantity": 140000.0, "lastPrice": 1.0, "currentValue": 140000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_IRA2", "accountName": "Trad IRA B", "symbol": "SPAXX", "description": "Cash", "quantity": 60000.0, "lastPrice": 1.0, "currentValue": 60000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_ROTH", "accountName": "Roth IRA", "symbol": "SPAXX", "description": "Cash", "quantity": 80000.0, "lastPrice": 1.0, "currentValue": 80000.0, "isCoreCash": True, "asOf": "2026-06-15"},
              {"accountId": "A_HSA", "accountName": "HSA", "symbol": "SPAXX", "description": "Cash", "quantity": 30000.0, "lastPrice": 1.0, "currentValue": 30000.0, "isCoreCash": True, "asOf": "2026-06-15"},
          ],
          "transactions": [
              # Tax-Deferred total +$12,000 across 2 accounts: A_IRA1 (+$9,000) & A_IRA2 (+$3,000)
              # Also add a non-bank brokerage IRA interest row ($50) to verify ONLY bank account interest is included!
              {"id": "tb1a", "date": "2026-06-01", "accountId": "A_IRA1", "accountName": "Trad IRA A", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "SOXX", "description": "SOXX", "quantity": 750.0, "price": 100.0, "amount": -75000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb2a", "date": "2026-06-10", "accountId": "A_IRA1", "accountName": "Trad IRA A", "category": "trade_sell", "action": "YOU SOLD", "symbol": "SOXX", "description": "SOXX", "quantity": 750.0, "price": 112.0, "amount": 84000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb_ira_int", "date": "2026-06-11", "accountId": "A_IRA1", "accountName": "Trad IRA A", "category": "interest", "action": "INTEREST", "symbol": "", "description": "FDIC Sweep Interest", "quantity": 0.0, "price": 0.0, "amount": 50.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb1b", "date": "2026-06-01", "accountId": "A_IRA2", "accountName": "Trad IRA B", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "SOXX", "description": "SOXX", "quantity": 250.0, "price": 100.0, "amount": -25000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb2b", "date": "2026-06-10", "accountId": "A_IRA2", "accountName": "Trad IRA B", "category": "trade_sell", "action": "YOU SOLD", "symbol": "SOXX", "description": "SOXX", "quantity": 250.0, "price": 112.0, "amount": 28000.0, "commission": 0.0, "fees": 0.0},
              # Tax-Free (Roth): +$4,500
              {"id": "tb3", "date": "2026-06-01", "accountId": "A_ROTH", "accountName": "Roth IRA", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "NVDA", "description": "NVDA", "quantity": 500.0, "price": 120.0, "amount": -60000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb4", "date": "2026-06-11", "accountId": "A_ROTH", "accountName": "Roth IRA", "category": "trade_sell", "action": "YOU SOLD", "symbol": "NVDA", "description": "NVDA", "quantity": 500.0, "price": 129.0, "amount": 64500.0, "commission": 0.0, "fees": 0.0},
              # HSA: +$1,500
              {"id": "tb5", "date": "2026-06-02", "accountId": "A_HSA", "accountName": "HSA", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "VOO", "description": "VOO", "quantity": 50.0, "price": 500.0, "amount": -25000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb6", "date": "2026-06-12", "accountId": "A_HSA", "accountName": "HSA", "category": "trade_sell", "action": "YOU SOLD", "symbol": "VOO", "description": "VOO", "quantity": 50.0, "price": 530.0, "amount": 26500.0, "commission": 0.0, "fees": 0.0},
              # Taxable + Cash combined:
              #   A_TAX1 (-$2,000 trade), A_CMA (+$1,500 trade),
              #   A_CITI_CD (+$1,000 bank interest across 2 pmts — total Taxable = -$500 + $1,120 = +$620),
              #   A_CHK (BoA +$120 bank interest across 2 pmts),
              #   plus 0-trade/0-interest A_TAX2 ($0)
              {"id": "tb7", "date": "2026-06-03", "accountId": "A_TAX1", "accountName": "Individual A", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "COIN", "description": "COIN", "quantity": 200.0, "price": 200.0, "amount": -40000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb8", "date": "2026-06-13", "accountId": "A_TAX1", "accountName": "Individual A", "category": "trade_sell", "action": "YOU SOLD", "symbol": "COIN", "description": "COIN", "quantity": 200.0, "price": 190.0, "amount": 38000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb9", "date": "2026-06-04", "accountId": "A_CMA", "accountName": "Cash Management", "category": "trade_buy", "action": "YOU BOUGHT", "symbol": "QQQ", "description": "QQQ", "quantity": 100.0, "price": 450.0, "amount": -45000.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb10", "date": "2026-06-14", "accountId": "A_CMA", "accountName": "Cash Management", "category": "trade_sell", "action": "YOU SOLD", "symbol": "QQQ", "description": "QQQ", "quantity": 100.0, "price": 465.0, "amount": 46500.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb_citi1", "date": "2026-06-05", "accountId": "A_CITI_CD", "accountName": "Citi CD", "category": "interest", "action": "DIVIDEND_AND_INTEREST: INTEREST PAYMENT", "symbol": "", "description": "INTEREST PAYMENT", "quantity": 0.0, "price": 0.0, "amount": 600.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb_citi2", "date": "2026-06-15", "accountId": "A_CITI_CD", "accountName": "Citi CD", "category": "interest", "action": "DIVIDEND_AND_INTEREST: INTEREST PAYMENT", "symbol": "", "description": "INTEREST PAYMENT", "quantity": 0.0, "price": 0.0, "amount": 400.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb_boa1", "date": "2026-06-06", "accountId": "A_CHK", "accountName": "Checking", "category": "interest", "action": "INTEREST EARNED", "symbol": "", "description": "INTEREST EARNED", "quantity": 0.0, "price": 0.0, "amount": 70.0, "commission": 0.0, "fees": 0.0},
              {"id": "tb_boa2", "date": "2026-06-14", "accountId": "A_CHK", "accountName": "Checking", "category": "interest", "action": "INTEREST EARNED", "symbol": "", "description": "INTEREST EARNED", "quantity": 0.0, "price": 0.0, "amount": 50.0, "commission": 0.0, "fees": 0.0},
              # Internal interest transfer on Citi must NOT be double-counted as interest!
              {"id": "tb_citi_xfr", "date": "2026-06-15", "accountId": "A_CITI_CD", "accountName": "Citi CD", "category": "transfer_in", "action": "DEPOSIT: INTEREST CREDIT TRANSFER", "symbol": "", "description": "INTEREST CREDIT TRANSFER", "quantity": 0.0, "price": 0.0, "amount": 400.0, "commission": 0.0, "fees": 0.0},
          ],
          "orders": [],
          "balanceHistory": [{"date": "2026-06-15", "accountId": "A_IRA1", "balance": 140000.0, "source": "positions_csv"}],
          "statements": [], "fixedAssets": [], "settings": {},
      }
      (tdp_tb / "vault.json").write_text(json.dumps(v_tb), encoding="utf-8")
      srv_tb = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_tb / "vault.json", imports_dir=tdp_tb / "imp", archive_dir=tdp_tb / "arch",
          snaptrade_config_path=tdp_tb / "st.json", plaid_config_path=tdp_tb / "pl.json",
          ai_config_path=tdp_tb / "ai.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_tb.serve_forever, daemon=True).start()
      tb_url = f"http://127.0.0.1:{srv_tb.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": tb_url})
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('trading')")
        wait_ms(220)
        cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"by_tax_bucket\"]').click()")
        wait_ms(240)
        tb_st = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
        # Cash trades (A_CMA +$1,500) + Bank interest (Citi +$1,000, BoA +$120) merge into Taxable (-$2,000 + $1,500 + $1,120 = +$620); NO "cash" bar!
        assert tb_st["mode"] == "by_tax_bucket" and tb_st["drillLevel"] == "buckets" and tb_st["renderedBuckets"] == 4, tb_st
        by_bk = {b["bucket"]: b["pnl"] for b in tb_st["buckets"]}
        assert "cash" not in by_bk, by_bk
        assert by_bk == {"tax_deferred": 12000.0, "tax_free": 4500.0, "hsa": 1500.0, "taxable": 620.0}, by_bk
        tax_bk_row = next(b for b in tb_st["buckets"] if b["bucket"] == "taxable")
        assert tax_bk_row["tradingPnl"] == -500.0 and tax_bk_row["bankInterest"] == 1120.0 and tax_bk_row["interestCount"] == 4, tax_bk_row
        ira_bk_row = next(b for b in tb_st["buckets"] if b["bucket"] == "tax_deferred")
        assert ira_bk_row["bankInterest"] == 0.0, ira_bk_row  # non-bank IRA sweep interest excluded!
        assert [b["bucket"] for b in tb_st["buckets"]] == ["tax_deferred", "tax_free", "hsa", "taxable"], tb_st["buckets"]
        tot_real = cdp.eval("window.__MYNETWORTH__.getState().realizedPnl")
        assert abs(sum(b["tradingPnl"] for b in tb_st["buckets"]) - tot_real) < 0.01, (tb_st["buckets"], tot_real)
        # Hover first row (tax_deferred) -> tooltip renders; click -> DRILLS DOWN into BOTH Tax-Deferred accounts!
        hov_px = cdp.eval("""(() => {
          const ov = document.getElementById('tr-canvas-overlay');
          const r = ov.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('mousemove', { clientX: r.left + r.width * 0.5, clientY: r.top + 48, bubbles: true }));
          const ctx = ov.getContext('2d');
          const d = ctx.getImageData(0, 0, ov.width, ov.height).data;
          let opaque = 0;
          for (let i = 3; i < d.length; i += 16) if (d[i] > 20) opaque++;
          return opaque;
        })()""")
        assert hov_px > 200, f"Expected By Tax Bucket tooltip overlay pixels, got {hov_px}"
        cdp.eval("document.getElementById('tr-canvas-overlay').dispatchEvent(new MouseEvent('click', { bubbles: true }))")
        wait_ms(240)
        drill_ira = cdp.eval("({ realized: window.__MYNETWORTH__.getState().realizedPnl, chart: window.__MYNETWORTH__.getTradingChartState() })")
        assert drill_ira["realized"] == 12000.0, drill_ira
        assert drill_ira["chart"]["drillLevel"] == "accounts" and drill_ira["chart"]["hasBackBtn"] and drill_ira["chart"]["renderedAccounts"] == 2, drill_ira
        ira_map = {a["accountId"]: a["pnl"] for a in drill_ira["chart"]["accounts"]}
        assert ira_map == {"A_IRA1": 9000.0, "A_IRA2": 3000.0}, ira_map
        # Verify Hide Account Names masking works in drilled-down account list!
        assert all("••••" in a["displayName"] for a in drill_ira["chart"]["accounts"]), drill_ira["chart"]["accounts"]
        # Click the "← All Tax Buckets" back button -> returns to all 4 tax buckets!
        cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getTradingChartState();
          const bb = st.backBtn;
          const ov = document.getElementById('tr-canvas-overlay');
          const r = ov.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('click', { clientX: r.left + bb.x + bb.w * 0.5, clientY: r.top + bb.y + bb.h * 0.5, bubbles: true }));
        })()""")
        wait_ms(240)
        back_st = cdp.eval("window.__MYNETWORTH__.getTradingChartState()")
        assert back_st["drillLevel"] == "buckets" and back_st["renderedBuckets"] == 4, back_st
        # Click the 4th bucket (Taxable) -> shows ALL 5 Taxable + Cash/Bank accounts with exact bank interest!
        cdp.eval("""(() => {
          const ov = document.getElementById('tr-canvas-overlay');
          const r = ov.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('mousemove', { clientX: r.left + r.width * 0.5, clientY: r.bottom - 24, bubbles: true }));
          ov.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        })()""")
        wait_ms(240)
        drill_tax_full = cdp.eval("({ realized: window.__MYNETWORTH__.getState().realizedPnl, chart: window.__MYNETWORTH__.getTradingChartState() })")
        assert drill_tax_full["realized"] == -500.0, drill_tax_full
        drill_tax = drill_tax_full["chart"]
        assert drill_tax["drillLevel"] == "accounts" and drill_tax["renderedAccounts"] == 5, drill_tax
        tax_map = {a["accountId"]: (a["pnl"], a["bankInterest"], a["trades"]) for a in drill_tax["accounts"]}
        assert tax_map == {
            "A_CMA": (1500.0, 0.0, 1),
            "A_CITI_CD": (1000.0, 1000.0, 0),
            "A_CHK": (120.0, 120.0, 0),
            "A_TAX2": (0.0, 0.0, 0),
            "A_TAX1": (-2000.0, 0.0, 1),
        }, tax_map
        assert abs(sum(a["pnl"] for a in drill_tax["accounts"]) - 620.0) < 0.01, drill_tax["accounts"]
        # Clicking A_CMA (first row, raw taxBucket=cash) isolates it; clicking it again returns to combined Taxable (all 5 accounts)!
        cdp.eval("""(() => {
          const ov = document.getElementById('tr-canvas-overlay');
          const r = ov.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('click', { clientX: r.left + r.width * 0.5, clientY: r.top + 52, bubbles: true }));
        })()""")
        wait_ms(220)
        iso_cma = cdp.eval("({ realized: window.__MYNETWORTH__.getState().realizedPnl, chart: window.__MYNETWORTH__.getTradingChartState() })")
        assert iso_cma["realized"] == 1500.0 and iso_cma["chart"]["renderedAccounts"] == 1 and iso_cma["chart"]["accounts"][0]["accountId"] == "A_CMA", iso_cma
        cdp.eval("""(() => {
          const ov = document.getElementById('tr-canvas-overlay');
          const r = ov.getBoundingClientRect();
          ov.dispatchEvent(new MouseEvent('click', { clientX: r.left + r.width * 0.5, clientY: r.top + 80, bubbles: true }));
        })()""")
        wait_ms(220)
        ret_tax = cdp.eval("({ realized: window.__MYNETWORTH__.getState().realizedPnl, chart: window.__MYNETWORTH__.getTradingChartState() })")
        assert ret_tax["realized"] == -500.0 and ret_tax["chart"]["renderedAccounts"] == 5, ret_tax
        # Aggregated Trades tab + Chinese + PNG Snapshot + Mobile 0px overflow while drilled into Taxable+Cash+Bank accounts
        cdp.eval("document.querySelector('#tr-ledger-tabs .seg-btn[data-tab=\"aggregated\"]').click()")
        wait_ms(200)
        assert cdp.eval("window.__MYNETWORTH__.getTradingChartState().renderedAccounts") == 5
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(160)
        assert "按税务分类" in cdp.eval("document.querySelector('#tr-chart-mode .seg-btn[data-mode=\"by_tax_bucket\"]').textContent")
        tb_snap = cdp.eval("window.__MYNETWORTH__.renderChartSnapshot('trading')")
        assert tb_snap["width"] > 400 and tb_snap["dataUrl"].startswith("data:image/png;base64,"), tb_snap
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 412, "height": 915, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(200)
        tb_ovf = cdp.eval("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")
        assert tb_ovf == 0, f"Mobile horizontal overflow on Trading By Tax Bucket: {tb_ovf}px"
        cdp.call("Emulation.clearDeviceMetricsOverride", {})
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 29. Trading By-Tax-Bucket (Cash->Taxable + Bank Interest) Drill-Down, Back Pill, ZH, Snapshot & Mobile OK (ira={ira_map}, taxable={tax_map}, mobileOverflow=0px)")
      finally:
        srv_tb.shutdown()
        srv_tb.server_close()

    # === 30. Net Worth Curve Integrity Regression (pos_par100 CD + Closed Par CD + Reverse Split Self-Heal) ===
    with tempfile.TemporaryDirectory(prefix="nw_curve_reg_") as td_reg:
      tdp_reg = Path(td_reg)
      d_today_r = dt.date.today()
      d_t0 = d_today_r.isoformat()
      d_b_cd2 = (d_today_r - dt.timedelta(days=1)).isoformat()
      d_pre2 = (d_today_r - dt.timedelta(days=5)).isoformat()
      d_s_cd1 = (d_today_r - dt.timedelta(days=9)).isoformat()
      d_b_cd1 = (d_today_r - dt.timedelta(days=90)).isoformat()
      d_pre1 = (d_today_r - dt.timedelta(days=91)).isoformat()
      d_sp = (d_today_r - dt.timedelta(days=140)).isoformat()
      d_jan = (d_today_r - dt.timedelta(days=200)).isoformat()
      cd2_neg = -49_500_000.0
      cd1_pos = 450_000.0 * 99.0
      v_reg = {
          "version": 1, "isDemo": False,
          "accounts": {
              "A_401K": {"id": "A_401K", "name": "401K", "institution": "Charles Schwab", "type": "401(k)", "taxBucket": "tax_deferred", "currentValue": 615650.22, "cashValue": 500653.92, "investedValue": 114996.30, "asOf": d_t0},
              "A_IRA": {"id": "A_IRA", "name": "IRA", "institution": "Fidelity", "type": "Traditional IRA", "taxBucket": "tax_deferred", "currentValue": 1500000.0, "cashValue": 1500000.0, "investedValue": 0.0, "asOf": d_t0},
          },
          "positions": [
              {"accountId": "A_401K", "accountName": "401K", "symbol": "69355NPP4", "description": "PNC BANK 4.8%27CD FDIC INS DUE 12/31/27US", "quantity": 5000.0, "lastPrice": 99.9428, "currentValue": 499714.0, "costBasis": 499714.0, "isCoreCash": False, "asOf": d_t0},
              {"accountId": "A_401K", "accountName": "401K", "symbol": "TSLZ", "description": "TSLZ", "quantity": 10000.0, "lastPrice": 11.49963, "currentValue": 114996.30, "costBasis": 115000.0, "isCoreCash": False, "asOf": d_t0},
              {"accountId": "A_401K", "accountName": "401K", "symbol": "CASH", "description": "Cash", "quantity": 939.92, "lastPrice": 1.0, "currentValue": 939.92, "costBasis": 939.92, "isCoreCash": True, "asOf": d_t0},
              {"accountId": "A_IRA", "accountName": "IRA", "symbol": "SPAXX", "description": "Cash", "quantity": 1500000.0, "lastPrice": 1.0, "currentValue": 1500000.0, "costBasis": 1500000.0, "isCoreCash": True, "asOf": d_t0},
          ],
          "transactions": [
              {"id": "r0", "date": d_jan, "accountId": "A_401K", "action": "BUY: TEST 2X ETF", "category": "trade_buy", "isSweep": False, "symbol": "XYZ", "quantity": 100000.0, "price": 2.50, "amount": -250000.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r1", "date": d_sp, "accountId": "A_401K", "action": "SPLIT: TEST 2X ETF", "category": "corporate_action", "isSweep": False, "symbol": "XYZ", "quantity": 10000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r2", "date": d_sp, "accountId": "A_401K", "action": "SPLIT: TEST 2X ETF REVERSE SPLIT", "category": "corporate_action", "isSweep": False, "symbol": "53656TEST", "quantity": -100000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r3", "date": d_pre1, "accountId": "A_401K", "action": "SELL: TEST 2X ETF", "category": "trade_sell", "isSweep": False, "symbol": "XYZ", "quantity": -10000.0, "price": 28.0, "amount": 280000.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r4", "date": d_b_cd1, "accountId": "A_401K", "action": "BUY: JPMORGAN CD", "category": "trade_buy", "isSweep": False, "symbol": "46661FJ34", "quantity": 450000.0, "price": 1.0, "parQuoted": True, "amount": -450000.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r5", "date": d_s_cd1, "accountId": "A_401K", "action": "SELL: JPMORGAN CD", "category": "trade_sell", "isSweep": False, "symbol": "46661FJ34", "quantity": -450000.0, "price": 0.9647, "parQuoted": True, "amount": 441227.02, "accountTypeFlag": "SnapTrade"},
              {"id": "r6", "date": d_b_cd2, "accountId": "A_401K", "action": "BUY: PNC CD", "category": "trade_buy", "isSweep": False, "symbol": "69355NPP4", "quantity": 500000.0, "price": 1.0, "parQuoted": True, "amount": -500000.0, "accountTypeFlag": "SnapTrade"},
              {"id": "r7", "date": d_b_cd2, "accountId": "A_401K", "action": "BUY: TSLZ", "category": "trade_buy", "isSweep": False, "symbol": "TSLZ", "quantity": 10000.0, "price": 11.50, "amount": -115000.0, "accountTypeFlag": "SnapTrade"},
          ],
          "orders": [],
          "balanceHistory": [
              {"date": d_jan, "accountId": "A_401K", "balance": -49000000.0, "source": "snaptrade_api", "splitAdjusted": True, "splitRepairVersion": 3},
              {"date": d_sp, "accountId": "A_401K", "balance": 500000.0 + cd2_neg, "source": "snaptrade_api"},
              {"date": d_pre1, "accountId": "A_401K", "balance": 528785.48 + cd2_neg, "source": "snaptrade_api"},
              {"date": d_b_cd1, "accountId": "A_401K", "balance": 538653.56 + cd2_neg + cd1_pos, "source": "snaptrade_api"},
              {"date": d_s_cd1, "accountId": "A_401K", "balance": 538695.03, "source": "snaptrade_api", "eodSnapshot": True},
              {"date": d_pre2, "accountId": "A_401K", "balance": 596372.07 + cd2_neg, "source": "snaptrade_api"},
              {"date": d_b_cd2, "accountId": "A_401K", "balance": 617625.16, "cash": 499714.0, "invested": 117911.16, "source": "snaptrade_api"},
              {"date": d_t0, "accountId": "A_401K", "balance": 615650.22, "cash": 500653.92, "invested": 114996.30, "source": "snaptrade_api"},
              {"date": d_jan, "accountId": "A_IRA", "balance": 1500000.0, "source": "snaptrade_api"},
              {"date": d_t0, "accountId": "A_IRA", "balance": 1500000.0, "cash": 1500000.0, "invested": 0.0, "source": "snaptrade_api"},
          ],
          "statements": [], "fixedAssets": [], "settings": {},
      }
      (tdp_reg / "vault.json").write_text(json.dumps(v_reg), encoding="utf-8")
      srv_reg = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_reg / "vault.json", imports_dir=tdp_reg / "imp", archive_dir=tdp_reg / "arch",
          snaptrade_config_path=tdp_reg / "st.json", plaid_config_path=tdp_reg / "pl.json",
          ai_config_path=tdp_reg / "ai.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_reg.serve_forever, daemon=True).start()
      reg_url = f"http://127.0.0.1:{srv_reg.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": reg_url})
        wait_ms(800)
        cdp.eval("window.__MYNETWORTH__.setView('overview')")
        wait_ms(220)
        curve_chk = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          const nw = window.__MYNETWORTH__.getNwTrajectoryState();
          return {
            netWorth: st.totalNetWorth,
            ptsCount: nw.pointsCount,
            minTotal: nw.minTotal,
            maxTotal: nw.maxTotal,
            firstPoint: nw.firstPoint,
            lastPoint: nw.lastPoint,
          };
        })()""")
        # Server startup VaultStore repair MUST have healed vault.json cleanly before browser render!
        repaired_v = json.loads((tdp_reg / "vault.json").read_text(encoding="utf-8"))
        reg_401k = {p["date"]: p["balance"] for p in repaired_v["balanceHistory"] if p["accountId"] == "A_401K"}
        assert all(v > 0.0 for v in reg_401k.values()), reg_401k
        assert abs(reg_401k[d_pre2] - 596372.07) < 0.05, reg_401k
        assert abs(reg_401k[d_b_cd1] - 538653.56) < 0.05, reg_401k
        assert reg_401k[d_jan] > 450000.0, reg_401k
        assert curve_chk["ptsCount"] >= 8 and curve_chk["minTotal"] > 1900000.0, curve_chk
        assert abs(curve_chk["netWorth"] - 2115650.22) < 1.0, curve_chk
        nw_px = cdp.eval("""(() => {
          const c = document.getElementById('nw-canvas-base');
          const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
          let n = 0;
          for (let i = 3; i < d.length; i += 16) if (d[i] > 20) n++;
          return n;
        })()""")
        assert nw_px > 2000, f"Expected Net Worth curve canvas pixels, got {nw_px}"
        print(f"[PASS] 30. Net Worth Curve Integrity Regression (pos_par100 CD + Split Self-Heal) OK (minNW=${curve_chk['minTotal']:,.2f}, NW=${curve_chk['netWorth']:,.2f}, nw_px={nw_px})")
      finally:
        srv_reg.shutdown()
        srv_reg.server_close()

    # 31. Encrypted Google Drive Cloud Sync UI + End-to-End Pull-Merge-Push + Chinese + Mobile 0px Overflow
    with tempfile.TemporaryDirectory(prefix="nw_gdrive_e2e_") as td_gd:
      import hashlib
      from urllib.parse import parse_qs, urlparse
      from py.gdrive_sync import GoogleDriveClient, encrypt_sync_payload
      from py.state_schema import empty_vault

      tdp_gd = Path(td_gd)
      # Pre-populate mock Google Drive with an encrypted remote vault from another device (e.g. Android)
      remote_v = empty_vault()
      remote_v["updatedAt"] = "2026-12-30T18:00:00Z"
      remote_v["accounts"]["GD_REM_1"] = {
          "id": "GD_REM_1", "name": "Cloud Synced Roth", "institution": "Fidelity",
          "type": "Roth IRA", "taxBucket": "tax_free", "maskedNumber": "****8888",
          "currentValue": 333000.0, "cashValue": 33000.0, "investedValue": 300000.0,
          "asOf": "2026-12-30",
      }
      remote_v["positions"] = [
          {"accountId": "GD_REM_1", "symbol": "VOO", "description": "Vanguard S&P 500 ETF",
           "quantity": 600.0, "lastPrice": 500.0, "currentValue": 300000.0, "costBasis": 240000.0,
           "totalGain": 60000.0, "totalGainPct": 25.0, "assetClass": "US Index & ETFs",
           "isCoreCash": False, "asOf": "2026-12-30"},
      ]
      remote_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "GD_REM_1", "balance": 333000.0, "cash": 33000.0, "invested": 300000.0, "source": "positions_csv"},
      ]
      remote_v["settings"]["holdingClassOverrides"] = {"VOO": "US Index & ETFs"}
      enc_remote = encrypt_sync_payload(
          {"format": "mynetworth_cloud_sync_v1", "vault": remote_v},
          "e2e-cloud-passphrase",
          kdf_iterations=10_000,
      )
      gd_files: dict[str, dict[str, object]] = {
          "gd_e2e_1": {
              "id": "gd_e2e_1", "name": "mynetworth_vault.enc", "modifiedTime": "2026-12-30T18:00:00Z",
              "size": str(len(enc_remote)), "version": "1", "headRevisionId": "rev_1",
              "md5Checksum": hashlib.md5(enc_remote).hexdigest(), "bytes": enc_remote,
          }
      }

      def _e2e_gd_http(method: str, url: str, *, headers=None, body=None, timeout=30.0):
        pu = urlparse(url)
        p_s = pu.path
        q_s = parse_qs(pu.query)
        if p_s.endswith("/token"):
          return (200, {}, json.dumps({"access_token": "tok_e2e", "refresh_token": "rtok_e2e", "expires_in": 3600}).encode("utf-8"))
        if p_s.endswith("/about"):
          return (200, {}, json.dumps({"user": {"emailAddress": "cloud.e2e@gmail.com"}}).encode("utf-8"))
        if method == "GET" and p_s.endswith("/files"):
          return (200, {}, json.dumps({"files": [{k: v for k, v in f.items() if k != "bytes"} for f in gd_files.values()]}).encode("utf-8"))
        if "/files/" in p_s:
          fid = p_s.rsplit("/files/", 1)[1]
          fobj = gd_files.get(fid)
          if not fobj:
            return (404, {}, b"{}")
          if method == "GET" and (q_s.get("alt") or [""])[0] == "media":
            return (200, {}, fobj["bytes"])
          if method == "GET":
            return (200, {}, json.dumps({k: v for k, v in fobj.items() if k != "bytes"}).encode("utf-8"))
          if method == "PATCH":
            content = body or b""
            fobj["bytes"] = content
            fobj["size"] = str(len(content))
            fobj["version"] = "2"
            fobj["headRevisionId"] = "rev_2"
            fobj["md5Checksum"] = hashlib.md5(content).hexdigest()
            return (200, {}, json.dumps({k: v for k, v in fobj.items() if k != "bytes"}).encode("utf-8"))
        return (404, {}, b"{}")

      local_v = empty_vault()
      local_v["updatedAt"] = "2026-12-30T17:30:00Z"
      local_v["accounts"]["GD_LOC_1"] = {
          "id": "GD_LOC_1", "name": "Local Checking", "institution": "Bank of America",
          "type": "Checking", "taxBucket": "cash", "maskedNumber": "****4321",
          "currentValue": 17000.0, "cashValue": 17000.0, "asOf": "2026-12-30",
      }
      local_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "GD_LOC_1", "balance": 17000.0, "cash": 17000.0, "source": "plaid_api"},
      ]
      (tdp_gd / "vault.json").write_text(json.dumps(local_v), encoding="utf-8")

      srv_gd = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_gd / "vault.json", imports_dir=tdp_gd / "imp", archive_dir=tdp_gd / "arch",
          snaptrade_config_path=tdp_gd / "st.json", plaid_config_path=tdp_gd / "pl.json",
          ai_config_path=tdp_gd / "ai.json", gdrive_config_path=tdp_gd / "gd.json",
          gdrive_client=GoogleDriveClient(http_requester=_e2e_gd_http),
          gdrive_kdf_iterations=10_000,
          quote_fetcher=None,
      )
      threading.Thread(target=srv_gd.serve_forever, daemon=True).start()
      gd_url = f"http://127.0.0.1:{srv_gd.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": gd_url})
        wait_ms(700)
        # Open Sync Accounts modal -> Cloud Sync (Google Drive) tab
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(150)
        cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"cloud\"]').click()")
        wait_ms(150)
        # Fill Step 1 form & submit
        cdp.eval("""(() => {
          document.getElementById('gd-client-id').value = 'e2e-client.apps.googleusercontent.com';
          document.getElementById('gd-client-secret').value = 'e2e-client-secret';
          document.getElementById('gd-passphrase').value = 'e2e-cloud-passphrase';
          document.getElementById('gd-config-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        })()""")
        wait_ms(400)
        # Click real 'Sign in with Google' button (capture opened OAuth URL cleanly)
        cdp.eval("""(() => {
          window.__gdOpenedUrl = '';
          window.__origOpen = window.open;
          window.open = function(u) { window.__gdOpenedUrl = String(u || ''); return null; };
          document.getElementById('gd-signin-btn').click();
        })()""")
        auth_url = ""
        for _ in range(20):
          wait_ms(120)
          auth_url = cdp.eval("window.__gdOpenedUrl || ''")
          if auth_url:
            break
        cdp.eval("if (window.__origOpen) window.open = window.__origOpen;")
        assert auth_url and "drive.appdata" in auth_url and "code_challenge_method=S256" in auth_url, auth_url
        st_tok = parse_qs(urlparse(auth_url).query)["state"][0]
        with urllib.request.urlopen(f"{gd_url}api/gdrive/oauth/callback?code=e2e_code&state={st_tok}", timeout=10) as cbr:
          assert "Google Drive Connected" in cbr.read().decode("utf-8")

        # Wait for auto-triggered sync & UI poll to merge both Desktop ($17k) + Cloud ($333k) = $350k!
        for _ in range(25):
          wait_ms(220)
          cur_gd = cdp.eval("window.__MYNETWORTH__.getState()")
          if cur_gd.get("accountCount") == 2 and cur_gd.get("gdrive") and cur_gd["gdrive"].get("lastSyncAt"):
            break
        gd_ui = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            accountCount: st.accountCount,
            totalNetWorth: st.totalNetWorth,
            gdrive: st.gdrive,
            badge: (document.getElementById('gd-conn-badge') || {}).textContent || '',
            email: (document.getElementById('gd-meta-email') || {}).textContent || '',
            file: (document.getElementById('gd-meta-file') || {}).textContent || '',
          };
        })()""")
        assert gd_ui["accountCount"] == 2, gd_ui
        assert abs(gd_ui["totalNetWorth"] - 350000.0) < 1.0, gd_ui
        assert gd_ui["gdrive"]["ready"] is True and gd_ui["email"] == "cloud.e2e@gmail.com", gd_ui
        assert "mynetworth_vault.enc" in gd_ui["file"], gd_ui

        # Switch to Chinese & verify Cloud Sync tab translates cleanly + 0px mobile overflow!
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        zh_tab = cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"cloud\"]').textContent")
        assert "云同步" in zh_tab, zh_tab
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
        })
        wait_ms(160)
        ovf = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert ovf <= 1, f"Mobile horizontal overflow on Cloud Sync tab: {ovf}px"
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 31. Encrypted Google Drive Cloud Sync E2E OK (merged NW=${gd_ui['totalNetWorth']:,.2f}, accts={gd_ui['accountCount']}, email={gd_ui['email']}, zh + mobile 0px overflow)")
      finally:
        srv_gd.shutdown()
        srv_gd.server_close()

    # 32. Direct Home Wi-Fi Encrypted LAN Sync E2E (Two-Way Merge Desktop <-> Android + ZH + Mobile 0px Overflow)
    with tempfile.TemporaryDirectory(prefix="nw_wifi_e2e_") as td_wf:
      from py.state_schema import empty_vault

      tdp_wf = Path(td_wf)
      host_v = empty_vault()
      host_v["updatedAt"] = "2026-12-30T18:00:00Z"
      host_v["accounts"]["WF_HOST_1"] = {
          "id": "WF_HOST_1", "name": "Home Desktop Roth", "institution": "Fidelity",
          "type": "Roth IRA", "taxBucket": "tax_free", "maskedNumber": "****7777",
          "currentValue": 310000.0, "cashValue": 310000.0, "investedValue": 0.0,
          "asOf": "2026-12-30",
      }
      host_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "WF_HOST_1", "balance": 310000.0, "cash": 310000.0, "source": "snaptrade_api"},
      ]
      host_v["settings"]["spendingCategoryOverrides"] = {"tx_host": "Dining"}
      (tdp_wf / "host_vault.json").write_text(json.dumps(host_v), encoding="utf-8")

      cli_v = empty_vault()
      cli_v["updatedAt"] = "2026-12-30T18:05:00Z"
      cli_v["accounts"]["WF_MOB_1"] = {
          "id": "WF_MOB_1", "name": "Android Checking", "institution": "Bank of America",
          "type": "Checking", "taxBucket": "cash", "maskedNumber": "****1234",
          "currentValue": 40000.0, "cashValue": 40000.0, "investedValue": 0.0,
          "asOf": "2026-12-30",
      }
      cli_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "WF_MOB_1", "balance": 40000.0, "cash": 40000.0, "source": "plaid_api"},
      ]
      cli_v["settings"]["holdingClassOverrides"] = {"VOO": "US Index & ETFs"}
      (tdp_wf / "cli_vault.json").write_text(json.dumps(cli_v), encoding="utf-8")

      srv_wf_host = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_wf / "host_vault.json", imports_dir=tdp_wf / "h_imp", archive_dir=tdp_wf / "h_arch",
          snaptrade_config_path=tdp_wf / "h_st.json", plaid_config_path=tdp_wf / "h_pl.json",
          ai_config_path=tdp_wf / "h_ai.json", gdrive_config_path=tdp_wf / "h_gd.json",
          wifi_config_path=tdp_wf / "h_wf.json", wifi_bind_host="127.0.0.1",
          wifi_enable_discovery_socket=False, wifi_kdf_iterations=10_000,
          quote_fetcher=None,
      )
      srv_wf_cli = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_wf / "cli_vault.json", imports_dir=tdp_wf / "c_imp", archive_dir=tdp_wf / "c_arch",
          snaptrade_config_path=tdp_wf / "c_st.json", plaid_config_path=tdp_wf / "c_pl.json",
          ai_config_path=tdp_wf / "c_ai.json", gdrive_config_path=tdp_wf / "c_gd.json",
          wifi_config_path=tdp_wf / "c_wf.json", wifi_bind_host="127.0.0.1",
          wifi_enable_discovery_socket=False, wifi_kdf_iterations=10_000,
          quote_fetcher=None, android_mode=True,
      )
      threading.Thread(target=srv_wf_host.serve_forever, daemon=True).start()
      threading.Thread(target=srv_wf_cli.serve_forever, daemon=True).start()
      try:
        wf_host_st = srv_wf_host.wifi_mgr.configure(
            device_name="Home Desktop", host_enabled=True, port=0, passphrase="WIFI-E2E-PAIR-KEY",
        )
        lan_port = int(wf_host_st["port"])
        assert wf_host_st["hostListening"] and lan_port > 0, wf_host_st

        cli_url = f"http://127.0.0.1:{srv_wf_cli.server_address[1]}/"
        cdp.call("Page.navigate", {"url": cli_url})
        wait_ms(700)
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(150)
        cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"wifi\"]').click()")
        wait_ms(150)
        # Paste 1-line mnw-wifi:// Pairing Code into Peer input & click Set Peer
        pair_code = f"mnw-wifi://127.0.0.1:{lan_port}#WIFI-E2E-PAIR-KEY"
        cdp.eval(f"""(() => {{
          document.getElementById('wf-peer-url').value = {json.dumps(pair_code)};
          document.getElementById('wf-save-peer-btn').click();
        }})()""")
        wait_ms(350)
        # Click Test Connection & Sync over Home Wi-Fi Now
        cdp.eval("document.getElementById('wf-ping-btn').click()")
        wait_ms(300)
        cdp.eval("document.getElementById('wf-sync-now-btn').click()")

        for _ in range(25):
          wait_ms(220)
          st_wf = cdp.eval("window.__MYNETWORTH__.getState()")
          if st_wf.get("accountCount") == 2 and st_wf.get("wifiSync") and st_wf["wifiSync"].get("lastSyncAt"):
            break
        wf_ui = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            accountCount: st.accountCount,
            totalNetWorth: st.totalNetWorth,
            wifiSync: st.wifiSync,
            spendOv: st.spendCategoryOverrides,
            holdOv: st.holdingClassOverrides,
            badge: (document.getElementById('wf-conn-badge') || {}).textContent || '',
          };
        })()""")
        assert wf_ui["accountCount"] == 2, wf_ui
        assert abs(wf_ui["totalNetWorth"] - 350000.0) < 1.0, wf_ui
        assert wf_ui["spendOv"].get("tx_host") == "Dining", wf_ui
        assert wf_ui["holdOv"].get("VOO") == "US Index & ETFs", wf_ui
        # Host Desktop ALSO received Android's $40k account & holdingClassOverrides!
        _, host_after = srv_wf_host.vault_store.snapshot()
        assert len(host_after["accounts"]) == 2 and "WF_MOB_1" in host_after["accounts"], host_after["accounts"].keys()
        assert host_after["settings"]["holdingClassOverrides"].get("VOO") == "US Index & ETFs"

        # Verify Chinese UI & Mobile 0px horizontal overflow on Home Wi-Fi Sync tab
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        zh_wf_tab = cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"wifi\"]').textContent")
        assert "家庭 Wi-Fi" in zh_wf_tab, zh_wf_tab
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
        })
        wait_ms(160)
        ovf_wf = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert ovf_wf <= 1, f"Mobile horizontal overflow on Home Wi-Fi Sync tab: {ovf_wf}px"
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 32. Direct Home Wi-Fi Encrypted Sync E2E OK (both devices merged NW=${wf_ui['totalNetWorth']:,.2f}, accts=2, zh + mobile 0px overflow)")
      finally:
        srv_wf_host.wifi_mgr.stop_auto_sync()
        srv_wf_cli.wifi_mgr.stop_auto_sync()
        srv_wf_host.shutdown()
        srv_wf_host.server_close()
        srv_wf_cli.shutdown()
        srv_wf_cli.server_close()

    # 33. Encrypted GitHub Private-Repo Sync E2E (Verify + Pull-Merge-Push + ZH + Mobile 0px Overflow)
    with tempfile.TemporaryDirectory(prefix="nw_github_e2e_") as td_gh:
      import base64 as _b64
      import hashlib as _hl
      from urllib.parse import urlparse as _up
      from py.gdrive_sync import encrypt_sync_payload
      from py.github_sync import GitHubContentsClient
      from py.state_schema import empty_vault

      tdp_gh = Path(td_gh)
      rem_gh_v = empty_vault()
      rem_gh_v["updatedAt"] = "2026-12-30T19:00:00Z"
      rem_gh_v["accounts"]["GH_REM_1"] = {
          "id": "GH_REM_1", "name": "GitHub Synced Roth", "institution": "Fidelity",
          "type": "Roth IRA", "taxBucket": "tax_free", "maskedNumber": "****9090",
          "currentValue": 320000.0, "cashValue": 320000.0, "investedValue": 0.0,
          "asOf": "2026-12-30",
      }
      rem_gh_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "GH_REM_1", "balance": 320000.0, "cash": 320000.0, "source": "snaptrade_api"},
      ]
      rem_gh_v["settings"]["holdingClassOverrides"] = {"ETHD": "Crypto"}
      rem_gh_v["settings"]["theme"] = "dark"
      rem_gh_v["settings"]["retirementPlan"] = {"preRetireReturn": 14.5, "postRetireReturn": 8.0}
      enc_gh_rem = encrypt_sync_payload(
          {"format": "mynetworth_github_sync_v1", "vault": rem_gh_v},
          "gh-e2e-passphrase",
          kdf_iterations=10_000,
      )
      gh_e2e_puts: list[str] = []
      gh_bg_hold_put = [False]
      gh_bg_release_ev = threading.Event()
      gh_e2e_files: dict[str, dict[str, object]] = {
          "mynetworth_vault.enc": {"sha": _hl.sha1(enc_gh_rem).hexdigest(), "bytes": enc_gh_rem}
      }

      def _e2e_gh_http(method: str, url: str, *, headers=None, body=None, timeout=30.0):
        ps = _up(url).path
        if ps == "/user":
          return (200, {}, b'{"login":"e2euser"}')
        if ps == "/repos/e2euser/my-private-vault" and method == "GET":
          return (200, {}, b'{"full_name":"e2euser/my-private-vault","private":true,"default_branch":"main"}')
        if ps.startswith("/repos/e2euser/my-private-vault/contents/"):
          fp = ps.split("/contents/", 1)[1]
          if method == "GET":
            f = gh_e2e_files.get(fp)
            if not f:
              return (404, {}, b'{"message":"Not Found"}')
            return (200, {}, json.dumps({"type": "file", "sha": f["sha"], "size": len(f["bytes"]), "encoding": "base64", "content": _b64.b64encode(f["bytes"]).decode("ascii")}).encode("utf-8"))
          if method == "PUT":
            if gh_bg_hold_put[0]:
              gh_bg_release_ev.wait(timeout=6.0)
            gh_e2e_puts.append(fp)
            ro = json.loads((body or b"{}").decode("utf-8"))
            rb = _b64.b64decode(ro["content"])
            sha = _hl.sha1(rb).hexdigest()
            gh_e2e_files[fp] = {"sha": sha, "bytes": rb}
            return (200, {}, json.dumps({"content": {"sha": sha, "size": len(rb)}, "commit": {"sha": "gh_c2"}}).encode("utf-8"))
        return (404, {}, b"{}")

      loc_gh_v = empty_vault()
      loc_gh_v["updatedAt"] = "2026-12-30T18:30:00Z"
      loc_gh_v["accounts"]["GH_LOC_1"] = {
          "id": "GH_LOC_1", "name": "Local Checking", "institution": "Bank of America",
          "type": "Checking", "taxBucket": "cash", "maskedNumber": "****5678",
          "currentValue": 30000.0, "cashValue": 30000.0, "asOf": "2026-12-30",
      }
      loc_gh_v["balanceHistory"] = [
          {"date": "2026-12-30", "accountId": "GH_LOC_1", "balance": 30000.0, "cash": 30000.0, "source": "plaid_api"},
      ]
      loc_gh_v["settings"]["spendingCategoryOverrides"] = {"tx_gh_loc": "Travel"}
      (tdp_gh / "vault.json").write_text(json.dumps(loc_gh_v), encoding="utf-8")

      srv_gh = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_gh / "vault.json", imports_dir=tdp_gh / "imp", archive_dir=tdp_gh / "arch",
          snaptrade_config_path=tdp_gh / "st.json", plaid_config_path=tdp_gh / "pl.json",
          ai_config_path=tdp_gh / "ai.json", gdrive_config_path=tdp_gh / "gd.json",
          wifi_config_path=tdp_gh / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=tdp_gh / "gh.json",
          github_client=GitHubContentsClient(http_requester=_e2e_gh_http),
          github_kdf_iterations=10_000,
          quote_fetcher=None,
      )
      threading.Thread(target=srv_gh.serve_forever, daemon=True).start()
      gh_url = f"http://127.0.0.1:{srv_gh.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": gh_url})
        wait_ms(700)
        cdp.eval("document.getElementById('open-sync-btn').click()")
        wait_ms(150)
        cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"github\"]').click()")
        wait_ms(150)
        cdp.eval("""(() => {
          document.getElementById('gh-repo').value = 'e2euser/my-private-vault';
          document.getElementById('gh-token').value = 'ghp_e2e_token_123';
          document.getElementById('gh-passphrase').value = 'gh-e2e-passphrase';
          document.getElementById('gh-config-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        })()""")
        wait_ms(400)
        cdp.eval("document.getElementById('gh-sync-now-btn').click()")
        for _ in range(25):
          wait_ms(220)
          st_gh = cdp.eval("window.__MYNETWORTH__.getState()")
          if st_gh.get("accountCount") == 2 and st_gh.get("githubSync") and st_gh["githubSync"].get("lastSyncAt"):
            break
        gh_ui = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            accountCount: st.accountCount,
            totalNetWorth: st.totalNetWorth,
            githubSync: st.githubSync,
            spendOv: st.spendCategoryOverrides,
            holdOv: st.holdingClassOverrides,
            badge: (document.getElementById('gh-conn-badge') || {}).textContent || '',
            user: (document.getElementById('gh-meta-user') || {}).textContent || '',
          };
        })()""")
        assert gh_ui["accountCount"] == 2, gh_ui
        assert abs(gh_ui["totalNetWorth"] - 350000.0) < 1.0, gh_ui
        assert gh_ui["spendOv"].get("tx_gh_loc") == "Travel", gh_ui
        assert gh_ui["holdOv"].get("ETHD") == "Crypto", gh_ui
        assert gh_ui["githubSync"]["ready"] is True and gh_ui["user"] == "@e2euser", gh_ui

        # Now verify explicit "Use GitHub Data (Override Local)" button replaces local data & settings with ZERO GitHub PUTs
        gh_e2e_files["mynetworth_vault.enc"] = {"sha": _hl.sha1(enc_gh_rem).hexdigest(), "bytes": enc_gh_rem}
        puts_before_ov = len(gh_e2e_puts)
        cdp.eval("document.getElementById('gh-pull-override-btn').click()")
        wait_ms(180)
        confirm_open = cdp.eval("document.getElementById('confirm-modal') && !document.getElementById('confirm-modal').hidden")
        assert confirm_open is True, "Expected confirm modal before GitHub pull override"
        cdp.eval("document.getElementById('confirm-ok').click()")
        for _ in range(25):
          wait_ms(220)
          st_ov = cdp.eval("window.__MYNETWORTH__.getState()")
          if (
              st_ov.get("accountCount") == 1
              and st_ov.get("githubSync")
              and (st_ov["githubSync"].get("lastSummary") or {}).get("action") == "pulled_override"
          ):
            break
        gh_ov = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            accountCount: st.accountCount,
            totalNetWorth: st.totalNetWorth,
            spendOv: st.spendCategoryOverrides,
            holdOv: st.holdingClassOverrides,
            themeAttr: document.documentElement.getAttribute('data-theme') || '',
            retPre: st.retirementPlan ? st.retirementPlan.preRetireReturn : null,
            action: (st.githubSync && st.githubSync.lastSummary) ? st.githubSync.lastSummary.action : '',
          };
        })()""")
        assert gh_ov["action"] == "pulled_override", gh_ov
        assert gh_ov["accountCount"] == 1, gh_ov
        assert abs(gh_ov["totalNetWorth"] - 320000.0) < 1.0, gh_ov
        assert gh_ov["spendOv"] == {}, gh_ov
        assert gh_ov["holdOv"].get("ETHD") == "Crypto", gh_ov
        assert gh_ov["themeAttr"] == "dark", gh_ov
        assert abs(float(gh_ov["retPre"] or 0) - 14.5) < 1e-6, gh_ov
        assert len(gh_e2e_puts) == puts_before_ov, f"pull_override must NOT PUT to GitHub: {gh_e2e_puts[puts_before_ov:]}"

        # Verify background GitHub sync triggered by a local change runs silently (ZERO pop-up toasts!)
        srv_gh.github_mgr._debounce_sec = 0.08
        gh_bg_release_ev.clear()
        gh_bg_hold_put[0] = True
        puts_before_bg = len(gh_e2e_puts)
        cdp.eval("""(() => {
          const stack = document.getElementById('toast-stack');
          if (stack) stack.innerHTML = '';
          window.__GH_BG_TOASTS__ = [];
          if (window.__GH_BG_OBS__) window.__GH_BG_OBS__.disconnect();
          window.__GH_BG_OBS__ = new MutationObserver((muts) => {
            for (const m of muts) {
              for (const n of m.addedNodes) {
                if (n && n.nodeType === 1) window.__GH_BG_TOASTS__.push((n.textContent || '').trim());
              }
            }
          });
          if (stack) window.__GH_BG_OBS__.observe(stack, { childList: true });
          fetch('/api/vault', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ settings: { defaultTimeframe: '1Y' } }),
          });
        })()""")
        saw_bg_syncing = False
        for _ in range(40):
          wait_ms(160)
          st_bg = cdp.eval("window.__MYNETWORTH__.getState().githubSync") or {}
          if st_bg.get("syncing") and st_bg.get("lastTrigger") == "local_change":
            saw_bg_syncing = True
            break
        gh_bg_hold_put[0] = False
        gh_bg_release_ev.set()
        assert saw_bg_syncing is True, "Poller did not observe background local_change GitHub sync in progress"
        for _ in range(30):
          wait_ms(200)
          st_bg_done = cdp.eval("window.__MYNETWORTH__.getState().githubSync") or {}
          if (not st_bg_done.get("syncing")) and st_bg_done.get("lastTrigger") == "local_change" and len(gh_e2e_puts) > puts_before_bg:
            break
        wait_ms(300)
        bg_toasts = cdp.eval("(() => { if (window.__GH_BG_OBS__) window.__GH_BG_OBS__.disconnect(); return window.__GH_BG_TOASTS__ || []; })()")
        assert len(gh_e2e_puts) == puts_before_bg + 1, f"Expected 1 background GitHub PUT after local change, got {len(gh_e2e_puts) - puts_before_bg}"
        assert bg_toasts == [], f"Background local-change GitHub sync must NOT show pop-up toast, got: {bg_toasts}"

        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        zh_gh_tab = cdp.eval("document.querySelector('.sync-mode-tab[data-sync-tab=\"github\"]').textContent")
        assert "GitHub" in zh_gh_tab and "加密" in zh_gh_tab, zh_gh_tab
        zh_ov_btn = cdp.eval("(document.getElementById('gh-pull-override-btn') || {}).textContent || ''")
        assert "GitHub" in zh_ov_btn and "覆盖" in zh_ov_btn, zh_ov_btn
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
        })
        wait_ms(160)
        ovf_gh = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert ovf_gh <= 1, f"Mobile horizontal overflow on GitHub Sync tab: {ovf_gh}px"
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 33. Encrypted GitHub Private-Repo Sync + Pull Override + Silent Background Sync E2E OK (merged NW=${gh_ui['totalNetWorth']:,.2f} -> override=${gh_ov['totalNetWorth']:,.2f}, 0 PUTs on override, 0 toasts on local_change bg sync, theme=dark, retPre=14.5%, zh + mobile 0px)")
      finally:
        srv_gh.shutdown()
        srv_gh.server_close()

    # 34. Standalone Android In-App GitHub APK Auto-Update E2E (Check -> Banner -> Download -> SHA-256 -> Install -> ZH -> Mobile 0px)
    with tempfile.TemporaryDirectory() as td_apk:
      import hashlib as _hl2
      from http.server import BaseHTTPRequestHandler as _BHRH, ThreadingHTTPServer as _THS
      from py.app_updater import GitHubReleaseUpdaterClient

      tdp_apk = Path(td_apk)
      fake_apk_bytes = b"PK\x03\x04" + (b"E2E_ANDROID_APK_VERIFIED_CONTENT_" * 400)
      fake_apk_sha = _hl2.sha256(fake_apk_bytes).hexdigest()

      class _E2EApkGhHandler(_BHRH):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
          pass

        def do_GET(self) -> None:  # noqa: N802
          bu = f"http://127.0.0.1:{self.server.server_address[1]}"
          if "/releases" in self.path:
            payload = json.dumps([{
                "tag_name": "android-latest",
                "name": "MyNetWorth Standalone Android v1.0.99",
                "draft": False,
                "published_at": "2026-12-30T23:59:00Z",
                "html_url": "https://github.com/zhangjingforex/MyNetworth/releases/tag/android-latest",
                "assets": [
                    {"name": "android-update.json", "browser_download_url": f"{bu}/android-update.json"},
                    {"name": "MyNetWorth.apk", "size": len(fake_apk_bytes), "browser_download_url": f"{bu}/MyNetWorth.apk"},
                ],
            }]).encode("utf-8")
            ctype = "application/json"
          elif self.path == "/android-update.json":
            payload = json.dumps({
                "versionCode": 99,
                "versionName": "1.0.99",
                "commit": "f00ba77",
                "commitMessage": "Add in-app GitHub APK updater",
                "publishedAt": "2026-12-30T23:59:00Z",
                "signedRelease": True,
                "apkName": "MyNetWorth.apk",
                "apkSize": len(fake_apk_bytes),
                "sha256": fake_apk_sha,
                "downloadUrl": f"{bu}/MyNetWorth.apk",
                "releaseUrl": "https://github.com/zhangjingforex/MyNetworth/releases/tag/android-latest",
            }).encode("utf-8")
            ctype = "application/json"
          else:
            payload = fake_apk_bytes
            ctype = "application/octet-stream"
          self.send_response(200)
          self.send_header("Content-Type", ctype)
          self.send_header("Content-Length", str(len(payload)))
          self.end_headers()
          self.wfile.write(payload)

      mock_gh_apk = _THS(("127.0.0.1", 0), _E2EApkGhHandler)
      threading.Thread(target=mock_gh_apk.serve_forever, daemon=True).start()
      mock_gh_base = f"http://127.0.0.1:{mock_gh_apk.server_address[1]}"

      srv_apk = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_apk / "vault.json", imports_dir=tdp_apk / "imp", archive_dir=tdp_apk / "arch",
          snaptrade_config_path=tdp_apk / "st.json", plaid_config_path=tdp_apk / "pl.json",
          ai_config_path=tdp_apk / "ai.json", gdrive_config_path=tdp_apk / "gd.json",
          wifi_config_path=tdp_apk / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=tdp_apk / "gh.json",
          android_mode=True,
          app_version_code=52,
          app_version_name="1.0.52",
          app_update_client=GitHubReleaseUpdaterClient(api_base=mock_gh_base),
          quote_fetcher=None,
      )
      threading.Thread(target=srv_apk.serve_forever, daemon=True).start()
      apk_url = f"http://127.0.0.1:{srv_apk.server_address[1]}/"
      try:
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
        })
        cdp.call("Page.navigate", {"url": apk_url})
        wait_ms(700)
        # Attach mock native Android bridge and clear auto-check throttle
        cdp.eval("""(() => {
          localStorage.removeItem('mynetworth.lastApkCheckMs.v1');
          localStorage.removeItem('mynetworth.dismissedApkVerCode.v1');
          window.__installedApkPaths = [];
          window.MyNetWorthAndroid = {
            getAppVersion: () => '1.0.52',
            getAppVersionCode: () => 52,
            canInstallPackages: () => true,
            vibrateTick: () => {},
            setSystemBarTheme: () => {},
            installApk: (p) => {
              window.__installedApkPaths.push(String(p || ''));
              return JSON.stringify({ ok: true, status: 'installing' });
            },
          };
        })()""")
        # Open More sheet and trigger Check for Updates
        cdp.eval("document.getElementById('m-nav-more-btn').click()")
        wait_ms(180)
        cdp.eval("document.getElementById('m-upd-check-btn').click()")
        for _ in range(25):
          wait_ms(180)
          st_u = cdp.eval("window.__MYNETWORTH__.getState().appUpdate")
          if st_u and not st_u.get("checking") and st_u.get("updateAvailable"):
            break
        chk_ui = cdp.eval("""(() => {
          const b = document.getElementById('android-update-banner');
          const c = document.getElementById('m-app-update-card');
          return {
            bannerVisible: Boolean(b && !b.hidden),
            bannerTitle: (document.getElementById('aub-title') || {}).textContent || '',
            cardVisible: Boolean(c && !c.hidden),
            curVer: (document.getElementById('m-upd-cur-ver') || {}).textContent || '',
            dlBtnVisible: Boolean(document.getElementById('m-upd-download-btn') && !document.getElementById('m-upd-download-btn').hidden),
            notes: (document.getElementById('m-upd-notes') || {}).textContent || '',
          };
        })()""")
        assert chk_ui["bannerVisible"] and "1.0.99" in chk_ui["bannerTitle"], chk_ui
        assert chk_ui["cardVisible"] and "1.0.52" in chk_ui["curVer"] and chk_ui["dlBtnVisible"], chk_ui
        assert "f00ba77" in chk_ui["notes"], chk_ui

        # Tap Download & Install -> downloads, verifies SHA-256, and auto-calls MyNetWorthAndroid.installApk()
        cdp.eval("document.getElementById('m-upd-download-btn').click()")
        for _ in range(30):
          wait_ms(180)
          installed_list = cdp.eval("window.__installedApkPaths || []")
          if installed_list:
            break
        dl_ui = cdp.eval("""(() => ({
          installed: window.__installedApkPaths || [],
          appUpdate: window.__MYNETWORTH__.getState().appUpdate,
          instBtnVisible: Boolean(document.getElementById('m-upd-install-btn') && !document.getElementById('m-upd-install-btn').hidden),
        }))()""")
        assert len(dl_ui["installed"]) >= 1, dl_ui
        assert Path(dl_ui["installed"][0]).is_file(), dl_ui
        assert Path(dl_ui["installed"][0]).read_bytes() == fake_apk_bytes
        assert dl_ui["instBtnVisible"], dl_ui

        # Verify Chinese translation & 0px mobile horizontal overflow
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(180)
        zh_apk = cdp.eval("""(() => ({
          title: (document.querySelector('#m-app-update-card .m-upd-title') || {}).textContent || '',
          status: (document.getElementById('m-upd-status') || {}).textContent || '',
          overflow: document.documentElement.scrollWidth - window.innerWidth,
        }))()""")
        assert "更新" in zh_apk["title"] and "SHA-256" in zh_apk["status"], zh_apk
        assert zh_apk["overflow"] <= 1, f"Mobile overflow on Android update UI: {zh_apk['overflow']}px"

        cdp.eval("window.__MYNETWORTH__.setLang('en'); delete window.MyNetWorthAndroid;")
        cdp.call("Emulation.clearDeviceMetricsOverride")
        print(f"[PASS] 34. Standalone Android In-App GitHub APK Auto-Update E2E OK (v1.0.52->v1.0.99, SHA-256 verified, installApk invoked, zh + mobile 0px overflow)")
      finally:
        srv_apk.shutdown()
        srv_apk.server_close()
        mock_gh_apk.shutdown()
        mock_gh_apk.server_close()

    # 35. Desktop Single-Line Header Zero-Clipping Regression (All 9 View Tabs incl. Statements on 1 single row across 1440/1366/1280/1024px in EN & ZH)
    cdp.call("Emulation.clearDeviceMetricsOverride")
    cdp.call("Page.navigate", {"url": f"file://{html_path}"})
    wait_ms(600)
    # Also reveal quick-snap-sync-btn to verify worst-case right-side width!
    cdp.eval("(() => { const q = document.getElementById('quick-snap-sync-btn'); if (q) q.hidden = false; })()")
    for lang_code in ("en", "zh"):
      cdp.eval(f"window.__MYNETWORTH__.setLang({json.dumps(lang_code)})")
      wait_ms(140)
      for vw, vh in ((1440, 900), (1366, 768), (1280, 800), (1024, 768)):
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": vw, "height": vh, "deviceScaleFactor": 1, "mobile": False,
        })
        wait_ms(120)
        hdr_check = cdp.eval("""(() => {
          const topbar = document.getElementById('topbar');
          const nav = document.getElementById('view-tabs');
          const tf = document.getElementById('tf-group');
          const syncBtn = document.getElementById('open-sync-btn');
          const tabs = Array.from(nav.querySelectorAll('.view-tab'));
          const stmt = nav.querySelector('.view-tab[data-view="statements"]');
          const navR = nav.getBoundingClientRect();
          const topR = topbar.getBoundingClientRect();
          const stmtR = stmt.getBoundingClientRect();
          const syncR = syncBtn.getBoundingClientRect();
          const tfR = tf && getComputedStyle(tf).display !== 'none' ? tf.getBoundingClientRect() : null;
          return {
            topbarHeight: Math.round(topR.height),
            tabCount: tabs.length,
            navScrollW: nav.scrollWidth,
            navClientW: nav.clientWidth,
            stmtTop: Math.round(stmtR.top),
            stmtRight: Math.round(stmtR.right),
            navRight: Math.round(navR.right),
            topRight: Math.round(topR.right),
            syncTop: Math.round(syncR.top),
            syncRight: Math.round(syncR.right),
            tfLeft: tfR ? Math.round(tfR.left) : null,
            tfRight: tfR ? Math.round(tfR.right) : null,
            pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
            stmtText: stmt.textContent.trim(),
          };
        })()""")
        assert hdr_check["topbarHeight"] <= 50, f"Topbar wrapped onto 2 lines at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert abs(hdr_check["stmtTop"] - hdr_check["syncTop"]) <= 8, f"Header controls not on 1 line at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert hdr_check["tabCount"] == 9, hdr_check
        assert hdr_check["navScrollW"] <= hdr_check["navClientW"] + 1, f"View tabs clipped at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert hdr_check["stmtRight"] <= hdr_check["navRight"] + 1, f"Statements clipped by nav at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert hdr_check["stmtRight"] <= hdr_check["topRight"] + 1, f"Statements clipped by topbar at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert hdr_check["syncRight"] <= hdr_check["topRight"] + 1, f"Sync CTA clipped at {vw}x{vh} ({lang_code}): {hdr_check}"
        if hdr_check["tfLeft"] is not None:
          assert hdr_check["stmtRight"] <= hdr_check["tfLeft"] + 1, f"Statements overlaps timeframe at {vw}x{vh} ({lang_code}): {hdr_check}"
          assert hdr_check["tfRight"] <= hdr_check["topRight"] + 1, f"Timeframe clipped at {vw}x{vh} ({lang_code}): {hdr_check}"
        assert hdr_check["pageOverflow"] <= 1, f"Desktop horizontal overflow at {vw}x{vh} ({lang_code}): {hdr_check}"
    cdp.eval("window.__MYNETWORTH__.setLang('en')")
    cdp.call("Emulation.clearDeviceMetricsOverride")
    print("[PASS] 35. Desktop Single-Line Header Zero-Clipping Regression OK (1 row <=50px, all 9 tabs incl. Statements unclipped at 1440/1366/1280/1024px in EN & ZH)")

    # 36. Spending Recurring Charges, Incoming Upcoming Bills & Charge Anomaly Detection + User Confirmation E2E
    with tempfile.TemporaryDirectory(prefix="nw_spend_intel_e2e_") as td_si:
      import datetime as _sdt
      tdp_si = Path(td_si)
      today_si = _sdt.date.today()

      def _dago(days: int) -> str:
        return (today_si - _sdt.timedelta(days=days)).isoformat()

      v_si = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "CITI_CARD": {
                  "id": "CITI_CARD", "name": "Citi Double Cash", "institution": "Citi",
                  "type": "Credit Card", "taxBucket": "liability", "currentValue": -2400.0,
                  "cashValue": 0.0, "investedValue": 0.0, "asOf": today_si.isoformat(),
              },
              "BOA_CHK": {
                  "id": "BOA_CHK", "name": "BoA Checking", "institution": "Bank of America",
                  "type": "Checking", "taxBucket": "cash", "currentValue": 40000.0,
                  "cashValue": 40000.0, "investedValue": 0.0, "asOf": today_si.isoformat(),
              },
          },
          "positions": [],
          "balanceHistory": [
              {"date": _dago(180), "accountId": "BOA_CHK", "balance": 38000.0},
              {"date": today_si.isoformat(), "accountId": "BOA_CHK", "balance": 40000.0},
          ],
          "transactions": [
              # 1. Active Monthly Recurring (Netflix $22.99) — last charged 20d ago -> upcoming in ~10d!
              {"id": "rec-nf-1", "date": _dago(110), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "NETFLIX.COM SUBSCRIPTION", "description": "NETFLIX.COM SUBSCRIPTION", "category": "spending", "amount": -22.99},
              {"id": "rec-nf-2", "date": _dago(80), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "NETFLIX.COM SUBSCRIPTION", "description": "NETFLIX.COM SUBSCRIPTION", "category": "spending", "amount": -22.99},
              {"id": "rec-nf-3", "date": _dago(50), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "NETFLIX.COM SUBSCRIPTION", "description": "NETFLIX.COM SUBSCRIPTION", "category": "spending", "amount": -22.99},
              {"id": "rec-nf-4", "date": _dago(20), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "NETFLIX.COM SUBSCRIPTION", "description": "NETFLIX.COM SUBSCRIPTION", "category": "spending", "amount": -22.99},
              # 2. Active Monthly Recurring Utility with Price Hike (Xfinity $85 -> $85 -> $85 -> $130 -> recurring_hike anomaly!)
              {"id": "rec-xf-1", "date": _dago(100), "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "XFINITY INTERNET AUTOPAY", "description": "XFINITY INTERNET AUTOPAY", "category": "spending", "amount": -85.00},
              {"id": "rec-xf-2", "date": _dago(70), "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "XFINITY INTERNET AUTOPAY", "description": "XFINITY INTERNET AUTOPAY", "category": "spending", "amount": -85.00},
              {"id": "rec-xf-3", "date": _dago(40), "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "XFINITY INTERNET AUTOPAY", "description": "XFINITY INTERNET AUTOPAY", "category": "spending", "amount": -85.00},
              {"id": "rec-xf-4", "date": _dago(10), "accountId": "BOA_CHK", "accountName": "BoA Checking", "action": "XFINITY INTERNET AUTOPAY", "description": "XFINITY INTERNET AUTOPAY", "category": "spending", "amount": -130.00},
              # 3. Paused Monthly Recurring (Old Gym Membership last charged 110d ago!)
              {"id": "rec-gym-1", "date": _dago(200), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "IRONWORKS GYM MEMBERSHIP", "description": "IRONWORKS GYM MEMBERSHIP", "category": "spending", "amount": -59.00},
              {"id": "rec-gym-2", "date": _dago(170), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "IRONWORKS GYM MEMBERSHIP", "description": "IRONWORKS GYM MEMBERSHIP", "category": "spending", "amount": -59.00},
              {"id": "rec-gym-3", "date": _dago(140), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "IRONWORKS GYM MEMBERSHIP", "description": "IRONWORKS GYM MEMBERSHIP", "category": "spending", "amount": -59.00},
              {"id": "rec-gym-4", "date": _dago(110), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "IRONWORKS GYM MEMBERSHIP", "description": "IRONWORKS GYM MEMBERSHIP", "category": "spending", "amount": -59.00},
              # 4. Anomaly: Unknown First-Time Entity ($289.00)
              {"id": "anom-unk-1", "date": _dago(2), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "ZQX99812 MYSTERY BILLING INTL", "description": "ZQX99812 MYSTERY BILLING INTL", "category": "spending", "amount": -289.00},
              # 5. Anomaly: Second Unknown First-Time Entity to test "Trust Entity"
              {"id": "anom-unk-2", "date": _dago(3), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "NORTHWOOD ARTISAN ROASTERY", "description": "NORTHWOOD ARTISAN ROASTERY", "category": "spending", "amount": -68.50},
              # 6. Anomaly: Duplicate Charge (same merchant + exact amount within 1 day)
              {"id": "anom-dup-1", "date": _dago(5), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "BLUE BOTTLE CAFE", "description": "BLUE BOTTLE CAFE", "category": "spending", "amount": -18.75},
              {"id": "anom-dup-2", "date": _dago(4), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "BLUE BOTTLE CAFE", "description": "BLUE BOTTLE CAFE", "category": "spending", "amount": -18.75},
              # 7. Normal frequent merchant (irregular grocery trips) with a sudden Amount Spike
              {"id": "sp-norm-1", "date": _dago(88), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "TRADER JOES #102", "description": "TRADER JOES #102", "category": "spending", "amount": -60.00},
              {"id": "sp-norm-2", "date": _dago(71), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "TRADER JOES #102", "description": "TRADER JOES #102", "category": "spending", "amount": -62.00},
              {"id": "sp-norm-3", "date": _dago(29), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "TRADER JOES #102", "description": "TRADER JOES #102", "category": "spending", "amount": -58.00},
              {"id": "anom-spike-1", "date": _dago(1), "accountId": "CITI_CARD", "accountName": "Citi Double Cash", "action": "TRADER JOES #102", "description": "TRADER JOES #102", "category": "spending", "amount": -420.00},
          ],
          "orders": [],
          "statements": [],
          "fixedAssets": [],
          "aiTradingReports": [],
          "imports": [],
          "settings": {"privacyMode": False, "theme": "light", "language": "en"},
      }
      (tdp_si / "vault.json").write_text(json.dumps(v_si), encoding="utf-8")
      srv_si = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_si / "vault.json", imports_dir=tdp_si / "imp", archive_dir=tdp_si / "arch",
          snaptrade_config_path=tdp_si / "st.json", plaid_config_path=tdp_si / "pl.json",
          ai_config_path=tdp_si / "ai.json", gdrive_config_path=tdp_si / "gd.json",
          wifi_config_path=tdp_si / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=tdp_si / "gh.json", quote_fetcher=None,
      )
      threading.Thread(target=srv_si.serve_forever, daemon=True).start()
      si_url = f"http://127.0.0.1:{srv_si.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": si_url})
        wait_ms(600)
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(300)

        si_init = cdp.eval("""(() => {
          const st = window.__MYNETWORTH__.getState();
          return {
            intel: st.spendIntel,
            recRows: document.querySelectorAll('#spend-recurring-list .spend-rec-row').length,
            anomRows: document.querySelectorAll('#spend-anomalies-list .spend-anom-row').length,
            alertPill: (document.getElementById('spend-anom-alert-pill') || {}).textContent || '',
            kpiTxt: (document.getElementById('spend-rec-kpi') || {}).textContent || '',
            inlineRecBadges: document.querySelectorAll('#spend-tbody .tx-flag-rec').length,
            inlineAnomBadges: document.querySelectorAll('#spend-tbody .tx-flag-anom').length,
          };
        })()""")
        rec_s = si_init["intel"]["recurring"]
        anom_s = si_init["intel"]["anomalies"]
        assert rec_s["activeCount"] == 2 and rec_s["upcomingCount"] == 2 and rec_s["pausedCount"] == 1, rec_s
        assert abs(rec_s["estMonthlyTotal"] - 152.99) < 0.05, rec_s
        assert si_init["recRows"] == 2 and si_init["inlineRecBadges"] >= 8, si_init
        rev_codes = {a["txKey"]: a["primaryCode"] for a in anom_s["needsReview"]}
        assert rev_codes.get("anom-unk-1") == "unknown_entity", rev_codes
        assert rev_codes.get("anom-unk-2") == "unknown_entity", rev_codes
        assert rev_codes.get("anom-dup-2") == "duplicate_charge", rev_codes
        assert rev_codes.get("rec-xf-4") == "recurring_hike", rev_codes
        assert rev_codes.get("anom-spike-1") == "amount_spike", rev_codes
        assert si_init["anomRows"] >= 5 and "to review" in si_init["alertPill"], si_init

        # Switch Recurring tabs: All Active -> Paused -> Upcoming
        cdp.eval("document.querySelector('#spend-rec-tabs [data-rectab=\"paused\"]').click()")
        wait_ms(100)
        assert cdp.eval("document.querySelectorAll('#spend-recurring-list .spend-rec-row').length") == 1
        cdp.eval("document.querySelector('#spend-rec-tabs [data-rectab=\"upcoming\"]').click()")
        wait_ms(100)

        # Confirm Anomaly on 'anom-unk-1', Trust Entity on 'anom-unk-2', Mark Safe on 'anom-dup-2'
        cdp.eval("document.querySelector('#spend-anomalies-list button[data-anom-act=\"confirm\"][data-tx-key=\"anom-unk-1\"]').click()")
        wait_ms(160)
        cdp.eval("document.querySelector('#spend-anomalies-list button[data-anom-act=\"trust\"][data-tx-key=\"anom-unk-2\"]').click()")
        wait_ms(160)
        cdp.eval("document.querySelector('#spend-anomalies-list button[data-anom-act=\"safe\"][data-tx-key=\"anom-dup-2\"]').click()")
        wait_ms(220)

        si_after = cdp.eval("window.__MYNETWORTH__.getState()")
        assert si_after["spendAnomalyStatuses"].get("anom-unk-1") == "confirmed_anomaly", si_after["spendAnomalyStatuses"]
        assert si_after["spendAnomalyStatuses"].get("anom-unk-2") == "safe", si_after["spendAnomalyStatuses"]
        assert si_after["spendAnomalyStatuses"].get("anom-dup-2") == "safe", si_after["spendAnomalyStatuses"]
        assert len(si_after["spendTrustedMerchants"]) == 1, si_after["spendTrustedMerchants"]
        assert si_after["spendIntel"]["anomalies"]["confirmedCount"] == 1, si_after["spendIntel"]["anomalies"]
        assert si_after["spendIntel"]["anomalies"]["safeCount"] == 2, si_after["spendIntel"]["anomalies"]

        # Switch to Confirmed tab & verify Mark Resolved / Reload Persistence!
        cdp.eval("document.querySelector('#spend-anom-tabs [data-anomtab=\"confirmed\"]').click()")
        wait_ms(100)
        assert cdp.eval("document.querySelectorAll('#spend-anomalies-list .spend-anom-row[data-tx-key=\"anom-unk-1\"]').length") == 1

        # Reload page from server and verify confirmed anomaly & trusted entity persisted cleanly!
        cdp.call("Page.navigate", {"url": si_url})
        wait_ms(600)
        cdp.eval("window.__MYNETWORTH__.setView('spending')")
        wait_ms(250)
        si_rel = cdp.eval("window.__MYNETWORTH__.getState()")
        assert si_rel["spendAnomalyStatuses"].get("anom-unk-1") == "confirmed_anomaly", si_rel["spendAnomalyStatuses"]
        assert si_rel["spendAnomalyStatuses"].get("anom-dup-2") == "safe", si_rel["spendAnomalyStatuses"]
        assert len(si_rel["spendTrustedMerchants"]) == 1, si_rel["spendTrustedMerchants"]
        assert si_rel["spendIntel"]["anomalies"]["confirmedCount"] == 1, si_rel["spendIntel"]["anomalies"]

        # Click Mark Resolved on confirmed anomaly -> moves to Safe tab
        cdp.eval("document.querySelector('#spend-anom-tabs [data-anomtab=\"confirmed\"]').click()")
        wait_ms(100)
        cdp.eval("document.querySelector('#spend-anomalies-list button[data-anom-act=\"resolved\"][data-tx-key=\"anom-unk-1\"]').click()")
        wait_ms(180)
        assert cdp.eval("window.__MYNETWORTH__.getState().spendAnomalyStatuses['anom-unk-1']") == "resolved"

        # Verify "Mark All Safe" clears all remaining unreviewed anomalies (with confirmation dialog) & persists!
        cdp.eval("document.querySelector('#spend-anom-tabs [data-anomtab=\"review\"]').click()")
        wait_ms(100)
        mas_before = cdp.eval("""({
          btnHidden: Boolean(document.getElementById('btn-sp-anom-mark-all-safe')?.hidden),
          revCount: window.__MYNETWORTH__.getState().spendIntel.anomalies.needsReviewCount,
        })""")
        assert not mas_before["btnHidden"] and mas_before["revCount"] >= 2, mas_before
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(100)
        assert "全部标记正常" in cdp.eval("document.getElementById('btn-sp-anom-mark-all-safe').textContent")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        wait_ms(100)
        cdp.eval("document.getElementById('btn-sp-anom-mark-all-safe').click()")
        wait_ms(140)
        assert cdp.eval("document.getElementById('confirm-modal') && !document.getElementById('confirm-modal').hidden") is True
        cdp.eval("document.getElementById('confirm-ok').click()")
        wait_ms(220)
        mas_after = cdp.eval("""({
          btnHidden: Boolean(document.getElementById('btn-sp-anom-mark-all-safe')?.hidden),
          revCount: window.__MYNETWORTH__.getState().spendIntel.anomalies.needsReviewCount,
          alertPill: (document.getElementById('spend-anom-alert-pill') || {}).textContent || '',
          statuses: window.__MYNETWORTH__.getState().spendAnomalyStatuses,
        })""")
        assert mas_after["btnHidden"] is True and mas_after["revCount"] == 0 and mas_after["alertPill"] == "All Clear", mas_after
        assert mas_after["statuses"].get("rec-xf-4") == "safe" and mas_after["statuses"].get("anom-spike-1") == "safe", mas_after["statuses"]
        assert mas_after["statuses"].get("anom-unk-1") == "resolved", mas_after["statuses"]

        # Verify click-to-filter on recurring row + window minimize/maximize + ZH + mobile 0px overflow
        cdp.eval("document.querySelector('#spend-recurring-list .spend-rec-row').click()")
        wait_ms(120)
        assert len(cdp.eval("document.getElementById('spend-search').value")) >= 4
        cdp.eval("document.getElementById('btn-sp-rec-min').click()")
        wait_ms(100)
        assert cdp.eval("Math.round(document.getElementById('spend-recurring-list').getBoundingClientRect().height)") == 0
        cdp.eval("document.getElementById('btn-sp-rec-min').click()")
        wait_ms(100)
        cdp.eval("document.querySelector('#spend-anom-tabs [data-anomtab=\"safe\"]').click()")
        wait_ms(100)
        assert cdp.eval("document.querySelectorAll('#spend-trusted-strip .spend-trusted-chip').length") == 1
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(140)
        zh_si = cdp.eval("""({
          recTitle: (document.querySelector('#sp-recurring-card .panel-title') || {}).textContent || '',
          anomTitle: (document.querySelector('#sp-anomaly-card .panel-title') || {}).textContent || '',
        })""")
        assert "周期扣款" in zh_si["recTitle"] and "异常消费" in zh_si["anomTitle"], zh_si
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(140)
        ovf_si = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert ovf_si <= 1, f"Mobile horizontal overflow on Spending Recurring/Anomalies: {ovf_si}px"
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 36. Spending Recurring Charges, Upcoming Bills & Anomaly Detection + Confirmation E2E OK (active={rec_s['activeCount']}, upcoming={rec_s['upcomingCount']}, paused={rec_s['pausedCount']}, anomalies={len(rev_codes)}, confirm/trust/resolve persisted, zh + mobile 0px)")
      finally:
        srv_si.shutdown()
        srv_si.server_close()

    # === 37. Hyperliquid 24/7 Weekend/Holiday Quotes + Implied Leveraged ETFs UI E2E ===
    with tempfile.TemporaryDirectory(prefix="nw_hl247_e2e_") as td_hl:
      tdp_hl = Path(td_hl)
      v_hl = {
          "version": 1,
          "isDemo": False,
          "accounts": {
              "FID_IRA": {
                  "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
                  "type": "Traditional IRA", "taxBucket": "tax_deferred",
                  "currentValue": 576290.0, "cashValue": 0.0, "investedValue": 576290.0,
                  "costBasis": 550000.0, "dayGain": 1200.0, "totalGain": 26290.0, "asOf": "2026-12-31",
              }
          },
          "positions": [
              {
                  "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "ETHD",
                  "description": "PROSHARES ULTRASHORT ETHER ETF", "quantity": 10000.0,
                  "lastPrice": 48.06, "currentValue": 480600.0, "costBasis": 460000.0,
                  "avgCost": 46.0, "dayGain": 1000.0, "dayGainPct": 0.22,
                  "totalGain": 20600.0, "totalGainPct": 4.48, "assetClass": "Crypto & Digital",
                  "isCoreCash": False, "asOf": "2026-12-31",
                  "extPrice": 52.89, "extBasePrice": 48.06, "extChange": 4.83,
                  "extChangePct": 10.05, "extGain": 48300.0, "extSession": "weekend",
                  "extTime": "2027-01-02T12:55:00-05:00", "extDate": "2027-01-02",
                  "extNextTradeDate": "2027-01-04", "extSource": "hyperliquid", "extProxy": "ETH (-2x)",
              },
              {
                  "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "TSLZ",
                  "description": "T-REX 2X INVERSE TESLA ETF", "quantity": 10000.0,
                  "lastPrice": 8.11, "currentValue": 81100.0, "costBasis": 76000.0,
                  "avgCost": 7.6, "dayGain": 100.0, "dayGainPct": 0.13,
                  "totalGain": 5100.0, "totalGainPct": 6.71, "assetClass": "US Equities",
                  "isCoreCash": False, "asOf": "2026-12-31",
                  "extPrice": 8.18, "extBasePrice": 8.11, "extChange": 0.07,
                  "extChangePct": 0.86, "extGain": 700.0, "extSession": "weekend",
                  "extTime": "2027-01-02T12:55:00-05:00", "extDate": "2027-01-02",
                  "extNextTradeDate": "2027-01-04", "extSource": "hyperliquid", "extProxy": "xyz:TSLA (-2x)",
              },
              {
                  "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "EOG",
                  "description": "EOG RESOURCES INC", "quantity": 97.79,
                  "lastPrice": 149.2, "currentValue": 14590.0, "costBasis": 14000.0,
                  "avgCost": 143.16, "dayGain": 100.0, "dayGainPct": 0.71,
                  "totalGain": 590.0, "totalGainPct": 4.21, "assetClass": "US Equities",
                  "isCoreCash": False, "asOf": "2026-12-31",
                  "extPrice": 151.68, "extBasePrice": 149.2, "extChange": 2.48,
                  "extChangePct": 1.66, "extGain": 242.52, "extSession": "post",
                  "extTime": "2026-12-31T20:00:00-05:00", "extDate": "2026-12-31",
                  "extNextTradeDate": "2027-01-04", "extSource": "cnbc",
              },
          ],
          "transactions": [],
          "orders": [],
          "balanceHistory": [
              {"date": "2026-12-30", "accountId": "FID_IRA", "balance": 575090.0, "source": "snaptrade_api"},
              {"date": "2026-12-31", "accountId": "FID_IRA", "balance": 576290.0, "source": "snaptrade_api"},
          ],
          "statements": [],
          "imports": [],
          "settings": {"hideAccountNames": False, "privacy": False},
      }
      (tdp_hl / "vault.json").write_text(json.dumps(v_hl), encoding="utf-8")
      srv_hl = create_server(
          host="127.0.0.1", port=0, html_path=html_path,
          vault_path=tdp_hl / "vault.json", imports_dir=tdp_hl / "imp",
          archive_dir=tdp_hl / "arch", snaptrade_config_path=tdp_hl / "st.json",
          plaid_config_path=tdp_hl / "pl.json", ai_config_path=tdp_hl / "ai.json",
          gdrive_config_path=tdp_hl / "gd.json", wifi_config_path=tdp_hl / "wf.json",
          wifi_enable_discovery_socket=False, github_config_path=tdp_hl / "gh.json",
          quote_fetcher=None,
      )
      threading.Thread(target=srv_hl.serve_forever, daemon=True).start()
      hl_url = f"http://127.0.0.1:{srv_hl.server_address[1]}/"
      try:
        cdp.call("Page.navigate", {"url": hl_url})
        wait_ms(650)
        hl_ov = cdp.eval("""(() => {
          const card = document.getElementById('next-day-card');
          const badge = document.getElementById('nd-session-badge');
          const asof = document.getElementById('nd-asof-meta');
          const cov = document.getElementById('nd-coverage-sub');
          const prof = document.getElementById('nd-est-profit');
          const pills = Array.from(document.querySelectorAll('#nd-movers-row .nd-mover-pill')).map(p => ({
            sym: p.dataset.symbol,
            hl: p.classList.contains('hl-247'),
            px: (p.querySelector('.nd-mover-px') || {}).textContent || '',
            title: p.title || '',
          }));
          return {
            hidden: card.hidden,
            hasWkndClass: card.classList.contains('session-weekend'),
            badgeText: badge.textContent,
            badgeClass: badge.className,
            asofText: asof.textContent,
            covText: cov.textContent,
            profText: prof.textContent,
            pills,
          };
        })()""")
        assert not hl_ov["hidden"] and hl_ov["hasWkndClass"], hl_ov
        assert hl_ov["badgeText"] == "24/7 WEEKEND" and "weekend" in hl_ov["badgeClass"], hl_ov
        assert hl_ov["asofText"].startswith("Hyperliquid 24/7 + CNBC"), hl_ov
        assert "Hyperliquid 24/7 + after-hours" in hl_ov["covText"], hl_ov
        assert "+$49,242.52" in hl_ov["profText"], hl_ov
        by_sym_p = {p["sym"]: p for p in hl_ov["pills"]}
        assert by_sym_p["ETHD"]["hl"] and by_sym_p["ETHD"]["px"].startswith("24/7 $52.89") and "Hyperliquid ETH (-2x)" in by_sym_p["ETHD"]["title"], by_sym_p["ETHD"]
        assert by_sym_p["TSLZ"]["hl"] and by_sym_p["TSLZ"]["px"].startswith("24/7 $8.18") and "Hyperliquid xyz:TSLA (-2x)" in by_sym_p["TSLZ"]["title"], by_sym_p["TSLZ"]
        assert (not by_sym_p["EOG"]["hl"]) and by_sym_p["EOG"]["px"].startswith("AH $151.68"), by_sym_p["EOG"]

        # Verify Holdings table Ext. P&L shows 24/7 tag + Hyperliquid proxy tooltip
        cdp.eval("window.__MYNETWORTH__.setView('holdings')")
        wait_ms(220)
        hl_tbl = cdp.eval("""(() => {
          const rows = Array.from(document.querySelectorAll('#holdings-tbody tr'));
          const out = {};
          for (const tr of rows) {
            const symEl = tr.querySelector('.sym-ticker');
            const extSub = tr.querySelector('.ext-sub-tag');
            if (symEl && extSub) {
              out[symEl.textContent.trim()] = {
                tag: extSub.textContent.trim(),
                title: (extSub.closest('td') || {}).title || '',
              };
            }
          }
          return out;
        })()""")
        assert hl_tbl["ETHD"]["tag"].startswith("24/7 $52.89") and "Hyperliquid ETH (-2x)" in hl_tbl["ETHD"]["title"], hl_tbl
        assert hl_tbl["EOG"]["tag"].startswith("AH $151.68"), hl_tbl

        # Verify Simplified Chinese translations & mobile 0px overflow
        cdp.eval("window.__MYNETWORTH__.setView('overview')")
        wait_ms(160)
        cdp.eval("window.__MYNETWORTH__.setLang('zh')")
        wait_ms(160)
        hl_zh = cdp.eval("""({
          badge: document.getElementById('nd-session-badge').textContent,
          asof: document.getElementById('nd-asof-meta').textContent,
          cov: document.getElementById('nd-coverage-sub').textContent,
        })""")
        assert hl_zh["badge"] == "周末 24/7 实时", hl_zh
        assert "Hyperliquid 24/7 + CNBC" in hl_zh["asof"], hl_zh
        assert "Hyperliquid 24/7 + 盘后行情" in hl_zh["cov"], hl_zh
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        wait_ms(140)
        ovf_hl = cdp.eval("document.documentElement.scrollWidth - window.innerWidth")
        assert ovf_hl <= 1, f"Mobile horizontal overflow on Hyperliquid 24/7 card: {ovf_hl}px"
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.eval("window.__MYNETWORTH__.setLang('en')")
        print(f"[PASS] 37. Hyperliquid 24/7 Weekend/Holiday Quotes & Implied Leveraged ETFs E2E OK (badge=24/7 WEEKEND, ETHD/TSLZ 24/7 + EOG AH, zh + mobile {ovf_hl}px)")
      finally:
        srv_hl.shutdown()
        srv_hl.server_close()

    assert not cdp.console_errors, f"Console errors detected: {cdp.console_errors}"
    assert not cdp.exceptions, f"Uncaught JS exceptions detected: {cdp.exceptions}"
    print("[PASS] Zero JS/console errors across entire E2E suite!")
    return 0
  finally:
    cdp.close()
    proc.terminate()
    try:
      proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
      proc.kill()
    shutil.rmtree(prof, ignore_errors=True)


if __name__ == "__main__":
  raise SystemExit(main())
