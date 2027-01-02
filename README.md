# MyNetWorth — Local Multi-Institution Net Worth & Wealth Flow Dashboard

> **User Manuals (Desktop & Android):** [English User Manual](docs/USER_MANUAL.md) | [简体中文用户手册](docs/USER_MANUAL_ZH.md) (includes full Fidelity Akoya/CSV guide & screenshots)

A fast, zero-dependency, bilingual (**English / 简体中文**) local HTML5 Canvas personal wealth dashboard supporting **Fidelity**, **Charles Schwab**, **Citi**, **Bank of America**, and other connected brokerages & banks via SnapTrade OAuth + Plaid Trial OAuth, plus CSV/PDF statement imports and Empower Personal Dashboard history — available as a **1-Click Standalone Desktop App** (`mynetworth_app.py`) and a **100% Standalone Android App** (`android/`).

- **Zero External Dependencies:** Vanilla ES2020+, CSS, and 2-layer batched HTML5 Canvas on the frontend; Python 3 standard library only on the backend (plus system `pdftotext` on Desktop and bundled `pypdf` on Android for monthly PDF statements).
- **100% Local & Private (Optional Zero-Knowledge Multi-Device Sync):** Your brokerage and bank credentials never enter this app. Personal vault data (`vault.json`, `snaptrade_config.json`, `plaid_config.json`, `ai_config.json`, `wifi_sync_config.json`, `github_sync_config.json`, `gdrive_sync_config.json`, `backups/`, `imports/`, `statements_archive/`) stays strictly on your device (`0600` file permissions) and is `.gitignore`d. Optional **Desktop ↔ Android** sync encrypts locally (`MNWENC1`, PBKDF2-HMAC-SHA256 + Encrypt-then-MAC) with conflict-free multi-device merge via **Direct Home Wi-Fi**, **Private GitHub Repo**, or **Google Drive App Data Folder**.
- **Multi-Mode Execution:**
  - **Standalone Desktop App (Recommended):** Run `python3 mynetworth_app.py` (or install a 1-click OS / ChromeOS launcher via `python3 desktop/install_desktop_launcher.py`).
  - **Standalone Android App:** Embeds Python 3.12 + full engine on-device (`android/README.md`) with zero desktop dependency.
  - **Local Loopback Server (`127.0.0.1:8780`):** `python3 serve_networth.py --open` for persistent browser-tab usage.
  - **Offline `file://` mode:** Open `networth_dashboard.html` directly in any modern browser — drag-and-drop Fidelity or Empower CSVs offline with `localStorage` persistence.

---

## Quick Start

### 1. Build the standalone HTML bundle
```bash
python3 build_networth.py
```
This compiles `src/{html,css,js}` into a single standalone `networth_dashboard.html`.

### 2. Launch with Local Auto-Ingest Watcher & PDF Statement Parser (Recommended)
```bash
python3 serve_networth.py --open
```
Or also enable `~/Downloads` auto-watching for Fidelity exports:
```bash
python3 serve_networth.py --watch-downloads --open
```

### 3. Direct Multi-Institution Sync via SnapTrade OAuth (Recommended — Zero Manual Downloads)
1. Create a free personal account at `https://dashboard.snaptrade.com` (SnapTrade Personal / Build free tier) and copy your **Client ID** and **Consumer Key**.
2. Click **Sync Accounts** (or press `I`) → open the **Direct API Sync (SnapTrade OAuth)** tab:
   - **Step 1:** Paste your Client ID & Consumer Key and click **Save & Verify Keys** (uses **Personal API Key** mode by default — no user registration needed; saved locally to `.gitignore`d `snaptrade_config.json` with `0600` permissions, never included in vault exports). Leave **Brokerage Portal Slug** blank to connect all institutions.
   - **Step 2:** Click **Connect Institution (All Banks & Brokers) ↗** (or quick shortcuts for Fidelity / Schwab) — sign in on each institution's official OAuth portal (Fidelity, Charles Schwab, Citi, Bank of America, etc.) with your normal MFA and select which accounts to share read-only.
   - **Step 3:** Click **Sync Accounts Now** (or enable an automatic refresh interval like every 1 hour) to pull live accounts, balances, positions, activities/transactions, and recent broker orders across all connected institutions directly into your dashboard.

### 4. Optional Manual CSV / Monthly Statement PDF & Empower Personal Dashboard Backfill
Because open-banking APIs don't serve PDF files or 8+ year pre-connection history, you can also open the **CSV / PDF Import & Folder Watcher** tab anytime to drop older exports — all sources merge and deduplicate automatically:
1. **Empower Personal Dashboard CSV (2018–present):** Drop either your Empower **Transactions CSV** (`Date, Account, Description, Category, Tags, Amount`) or a multi-column / long **Net Worth & Account Balances CSV** (`Date, Cash, Investments, Credit, Loans, Mortgage, Net Worth` or per-account columns). Liabilities are auto-detected and subtracted cleanly from Net Worth.
2. **Fidelity Positions & Balances CSV** — Open Fidelity Positions (`digital.fidelity.com/ftgw/digital/portfolio/positions`) → Download (`↓`) → `Portfolio_Positions_*.csv`.
3. **Fidelity Activity & Orders CSV** — Open Fidelity Activity & Orders (`digital.fidelity.com/ftgw/digital/portfolio/activity`) → Download (`↓`) → `Accounts_History.csv`.
4. **Fidelity Monthly Statements PDF** — Open Fidelity Documents/Statements (`digital.fidelity.com/ftgw/digital/portfolio/documents`) → download monthly PDF statements to backfill multi-year net worth & archive PDFs locally.

---

## Dashboard Views & Features

- **Overview (`1`):** 2-layer HTML5 Canvas Net Worth Trajectory (Total Area/Line, **Stacked by Institution**, Stacked by Account, Stacked by Tax Bucket, Net Worth vs Invested Capital; custom time period & multi-account combination picker; period **Max Drawdown** badge, Peak→Trough curve markers & Drawdown sub-pane readout; Linear/Log/`%` scale; Underwater Drawdown & Monthly Cash Flow sub-panes; 60 FPS crosshair with daily change & drag-to-measure Δ / Max DD) + **CNBC Extended-Hours & Hyperliquid 24/7 Weekend/Holiday** Next Trading Day Estimate (direct HIP-3 `xyz:` stocks/ETFs + implied crypto/index/leveraged ETFs) + Interactive Allocation Donut + US Nationwide Federal Reserve Net Worth Rank + Right Accounts Rail (**By Type | By Inst** toggle).
- **Accounts & Flow (`2`):** Interactive HTML5 Canvas **Wealth Sankey Flow**, **Institution Flow**, **Capital Growth Flow**, and draggable **Account-Asset Network Graph** highlighting multi-account shared holdings.
- **Holdings (`3`):** Squarified HTML5 Canvas Holdings Map (interactive hover/tap detail pop-up window that auto-scales up to 1.7× when maximized, upper-left portfolio weight badge, newer of `prevClose` vs `openPrice` Today's Profit, Fidelity intraday CSV override protection) + sortable/filterable Positions Ledger with manual **Asset Class Overrides**.
- **Fidelity Special Handling (`py/fidelity_cd.py`, `py/fidelity_parser.py`, `py/snaptrade_client.py`):** Automatic protection for Fidelity Akoya EOD Positions CSV overrides (with live quote marking), NetBenefits 401(k) plan-ID & CUSIP deduplication, `Pending Activity` cash netting, dedicated brokered CD + `FDIC99*` core sweep double-count elimination & 0% return normalization, and automatic sanitization + structural merge overwrite guard against SnapTrade `/balanceHistory` CD/`SWEEP_OUT` backward-walk shifts.
- **Trading & Orders (`4`):** FIFO Long & Short Realized P&L + **Aggregated Same-Day Cross-Account Trades**, Cumulative P&L curve, **Monthly P&L (`$` / `%`)**, scrollable **By Ticker** (all traded tickers + full-height PNG snapshot), **By Tax Bucket** (Taxable incl. Cash & Bank Interest, Tax-Deferred, Tax-Free, HSA — click to drill down to all accounts), and pluggable bilingual **AI Trading Style & Net-Worth Risk Analysis**.
- **Cash Flow (`5`), Statements (`6`), Spending (`7`), Retirement (`8`), Fixed Assets (`9`):** Monthly Cash Flow & Passive Income, Monthly PDF Statement reconciliation, Per-Institution Spending filter & editable Category Rules, 500-run Monte Carlo Retirement Planner, and online Real Estate & Vehicle valuation.
- **Privacy Mode (`P`), Hide Account Names (`N`) & PNG Snapshots (`📷`):** Independent toggle for generic `Account Type ••••` vs real account names (`N`), full Privacy Mode (`P`), window minimize/maximize across panels, and high-res PNG snapshots on all 11 charts.
- **Encrypted Multi-Device Sync (Desktop ↔ Android):** Zero-dependency `MNWENC1` end-to-end encrypted conflict-free sync via **Direct Home Wi-Fi** (Tab 4), **Private GitHub Repo** (Tab 5), or **Google Drive App Data Folder** (Tab 6).

---

## Project Structure

```
MyNetWorth/
├── mynetworth_app.py       # 1-Click Standalone Desktop App launcher
├── build_networth.py       # Single-file HTML bundler CLI
├── serve_networth.py       # Local loopback server + auto-ingest watcher CLI
├── networth_dashboard.html # Built standalone app (runnable via file://)
├── android/                # 100% Standalone Android App (Chaquopy Python 3.12 + WebView)
├── docs/                   # Bilingual English & 简体中文 User Manuals + screenshots
├── py/
│   ├── ai_analysis.py      # Pluggable AI trading style & net-worth risk analysis
│   ├── android_server.py   # On-device Android embedded loopback server
│   ├── app_updater.py      # Standalone Android in-app GitHub Releases APK updater (SHA-256 verified)
│   ├── builder.py          # Modular HTML/CSS/JS assembler
│   ├── desktop_app.py      # Standalone desktop app lifecycle & single-instance guard
│   ├── fidelity_cd.py      # Dedicated Fidelity brokered CD & FDIC core sweep reconciliation/history repair
│   ├── fidelity_parser.py  # Fidelity, Empower, BofA, Citi CSV & PDF Statement parsers + dedup merger
│   ├── gdrive_sync.py      # MNWENC1 E2EE engine, conflict-free merge & Google Drive AppData sync
│   ├── github_sync.py      # E2EE Private GitHub Repository sync (private guard, Blobs >1 MiB, CAS)
│   ├── io_utils.py         # Crash-safe atomic file I/O
│   ├── plaid_client.py     # Zero-dependency Plaid Trial Hosted Link OAuth client
│   ├── server.py           # 127.0.0.1 HTTP server, VaultStore & API routes
│   ├── snaptrade_client.py # Zero-dependency SnapTrade v1 HMAC-SHA256 OAuth client & normalizer
│   ├── state_schema.py     # Shared vault schema, classifiers & Net Worth integrity repair
│   ├── watcher.py          # Background folder auto-ingest watcher
│   └── wifi_sync.py        # Direct Home Wi-Fi LAN E2EE sync & UDP discovery
├── src/
│   ├── html/               # Modular HTML partials
│   ├── css/                # Ordered light/dark/mobile stylesheets
│   └── js/                 # Layered vanilla JS modules (manifest.json)
└── tests/
    ├── test_python_suite.py # Python stdlib unit & HTTP API test suite (68 tests)
    └── verify_chrome.py     # Headless Chrome CDP E2E + Canvas verification suite (36 tests)
```

---

## Verification

```bash
python3 build_networth.py
python3 tests/test_python_suite.py
python3 tests/verify_chrome.py
```
