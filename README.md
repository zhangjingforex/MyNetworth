# MyNetWorth — Local Multi-Institution Net Worth & Wealth Flow Dashboard

> **User Manuals (Desktop & Android):** [English User Manual](docs/USER_MANUAL.md) | [简体中文用户手册](docs/USER_MANUAL_ZH.md) (includes full Fidelity Akoya/CSV guide & screenshots)

A fast, zero-dependency, bilingual (**English / 简体中文**) local HTML5 Canvas personal wealth dashboard supporting **Fidelity**, **Charles Schwab**, **Citi**, **Bank of America**, and other connected brokerages & banks via SnapTrade OAuth + Plaid Trial OAuth, plus CSV/PDF statement imports and Empower Personal Dashboard history — available as a **1-Click Standalone Desktop App** (`mynetworth_app.py`) and a **100% Standalone Android App** (`android/`).

- **Zero External Dependencies:** Vanilla ES2020+, CSS, and 2-layer batched HTML5 Canvas on the frontend; Python 3 standard library only on the backend (plus system `pdftotext` on Desktop and bundled `pypdf` on Android for monthly PDF statements).
- **100% Local & Private:** Your brokerage and bank credentials never enter this app. Personal vault data (`vault.json`, `snaptrade_config.json`, `plaid_config.json`, `ai_config.json`, `imports/`, `statements_archive/`) stays strictly on your device (`0600` file permissions) and is `.gitignore`d.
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

- **Overview (`1`):** 2-layer HTML5 Canvas Net Worth Trajectory (Total Area/Line, **Stacked by Institution**, Stacked by Account, Stacked by Tax Bucket, Net Worth vs Invested Capital; Linear/Log/`%` scale; Underwater Drawdown & Monthly Cash Flow sub-panes; 60 FPS crosshair with 1.5× right-axis pill; click-and-drag range Δ measure tool) + Interactive Allocation Donut (Asset Class / **Institution** / Account / Tax Bucket) + Top Holdings Concentration + Right Accounts Rail (**By Type | By Inst** toggle).
- **Accounts & Flow (`2`):** Interactive HTML5 Canvas **Wealth Sankey Flow** (`Tax Buckets → Accounts → Asset Classes → Top Holdings`), **Institution Flow** (`Institutions → Tax Buckets → Accounts → Asset Classes`), **Capital Growth Flow** (`Starting Balance + Contributions + Dividends/Interest + Market Appreciation → Accounts → Invested vs Cash`), and draggable **Account-Asset Network Graph** highlighting multi-account shared holdings.
- **Holdings (`3`):** Squarified HTML5 Canvas Holdings Treemap (colored by Total Return %, Day Return %, or Asset Class) + sortable/filterable multi-institution Positions Ledger with cross-account ticker aggregation.
- **Trading & Orders (`4`):** FIFO Long & Short Realized P&L engine (filtering out core money-market / `FDIC*` cash sweeps from equity P&L while preserving them in raw ledger), Cumulative P&L equity curve, Monthly P&L histogram, Per-Ticker P&L breakdown, Win Rate / Profit Factor stats, and full searchable multi-institution Activity & Orders Ledger.
- **Cash Flow (`5`):** Monthly Contributions vs Withdrawals vs Dividends/Interest stacked Canvas chart, Dedicated Passive Income chart, Invested Capital vs Portfolio Value decomposition, and Monthly Cash Flow table.
- **Statements (`6`):** Monthly Statement reconciliation table (`Beginning + Additions - Withdrawals + Market Change = Ending`), per-account statement inspector, original archived PDF viewer, and Manual Balance/Statement entry (with institution field).
- **Privacy Mode (`P`):** Instantly masks all dollar amounts across both DOM and HTML5 Canvas axes/tooltips while preserving percentages and chart geometry.

---

## Project Structure

```
MyNetWorth/
├── build_networth.py       # Single-file HTML bundler CLI
├── serve_networth.py       # Local loopback server + auto-ingest watcher CLI
├── networth_dashboard.html # Built standalone app (runnable via file://)
├── py/
│   ├── builder.py          # Modular HTML/CSS/JS assembler
│   ├── fidelity_parser.py  # Positions CSV, Activity CSV, Balances CSV, PDF Statement parsers + dedup merger
│   ├── io_utils.py         # Crash-safe atomic file I/O
│   ├── server.py           # 127.0.0.1 HTTP server, VaultStore & SnapTrade API proxy
│   ├── snaptrade_client.py # Zero-dependency SnapTrade v1 HMAC-SHA256 OAuth client & normalizer
│   ├── state_schema.py     # Shared vault schema, account & asset class classifiers
│   └── watcher.py          # Background folder auto-ingest watcher
├── src/
│   ├── html/               # Modular HTML partials
│   ├── css/                # Ordered light/dark stylesheets
│   └── js/                 # Layered vanilla JS modules (manifest.json)
└── tests/
    ├── test_python_suite.py # Python stdlib unit & HTTP API test suite
    └── verify_chrome.py     # Headless Chrome CDP E2E + Canvas verification suite
```

---

## Verification

```bash
python3 build_networth.py
python3 tests/test_python_suite.py
python3 tests/verify_chrome.py
```
