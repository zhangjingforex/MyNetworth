# MyNetWorth User Manual (Desktop & Android)

**Language / 语言:** **English** | [简体中文 (Simplified Chinese)](USER_MANUAL_ZH.md)

MyNetWorth is a **100% local, zero-dependency, bilingual (English / 简体中文)** personal wealth, multi-institution portfolio, trading analytics, spending, and retirement dashboard available as both a **Standalone Desktop App** (Linux, ChromeOS, macOS, Windows) and a **100% Standalone Android App** (`com.mynetworth.app`).

---

## Table of Contents

1. [Core Architecture & Privacy Guarantees](#1-core-architecture--privacy-guarantees)
2. [Installation & Launching (Desktop & Android)](#2-installation--launching-desktop--android)
   - [2.1 Desktop Standalone 1-Click App](#21-desktop-standalone-1-click-app-recommended)
   - [2.2 ChromeOS 1-Click Launcher](#22-chromeos-1-click-launcher)
   - [2.3 Local Server & Offline `file://` Modes](#23-local-server--offline-file-modes)
   - [2.4 Standalone Android App (Install & Data-Preserving Upgrades)](#24-standalone-android-app-install--data-preserving-upgrades)
3. [Connecting Accounts & Multi-Device Sync](#3-connecting-accounts--multi-device-sync)
   - [3.1 Direct Brokerage Sync via SnapTrade OAuth (Tab 1)](#31-direct-brokerage-sync-via-snaptrade-oauth-tab-1)
   - [3.2 Bank of America & Retail Banks via Plaid Trial OAuth (Tab 2)](#32-bank-of-america--retail-banks-via-plaid-trial-oauth-tab-2)
   - [3.3 Manual CSV/PDF Imports, Empower Backfill & Folder Watcher (Tab 3)](#33-manual-csvpdf-imports-empower-backfill--folder-watcher-tab-3)
   - [3.4 Multi-Device Sync (Desktop ↔ Android): Choosing a Method & Conflict-Free Merge](#34-multi-device-sync-desktop--android-choosing-a-method--conflict-free-merge)
   - [3.5 Direct Home Wi-Fi Sync — Zero Cloud, Zero Internet (Tab 4)](#35-direct-home-wi-fi-sync--zero-cloud-zero-internet-tab-4)
   - [3.6 End-to-End Encrypted GitHub Sync — Private Repo, 30-Second Setup (Tab 5)](#36-end-to-end-encrypted-github-sync--private-repo-30-second-setup-tab-5)
   - [3.7 End-to-End Encrypted Google Drive Cloud Sync — Hidden App Data Folder (Tab 6)](#37-end-to-end-encrypted-google-drive-cloud-sync--hidden-app-data-folder-tab-6)
4. [Special Handling for Fidelity Accounts (Essential Guide)](#4-special-handling-for-fidelity-accounts-essential-guide)
   - [4.1 Why Fidelity Requires Special Handling (Akoya EOD vs Realtime APIs)](#41-why-fidelity-requires-special-handling-akoya-eod-vs-realtime-apis)
   - [4.2 Intraday Fidelity Positions CSV Workflow](#42-intraday-fidelity-positions-csv-workflow)
   - [4.3 Automatic Protection Against Delayed Auto-Sync Overwrites](#43-automatic-protection-against-delayed-auto-sync-overwrites)
   - [4.4 Live Market Quotes & Extended-Hours Marking on CSV Holdings](#44-live-market-quotes--extended-hours-marking-on-csv-holdings)
   - [4.5 Pending Activity Netting & Today's Change Consistency](#45-pending-activity-netting--todays-change-consistency)
   - [4.6 Fidelity NetBenefits 401(k) Plan-ID & CUSIP Deduplication](#46-fidelity-netbenefits-401k-plan-id--cusip-deduplication)
   - [4.7 Brokered CDs, FDIC Sweeps, Par-Quoted History & Reverse Splits](#47-brokered-cds-fdic-sweeps-par-quoted-history--reverse-splits)
   - [4.8 Multi-Year Fidelity Backfill (Activity CSV & Monthly Statement PDFs)](#48-multi-year-fidelity-backfill-activity-csv--monthly-statement-pdfs)
5. [Complete Guide to All 9 Dashboard Views](#5-complete-guide-to-all-9-dashboard-views)
   - [5.1 Overview (Net Worth, Custom Period/Accounts & Next-Day Estimate)](#51-overview-net-worth-custom-periodaccounts--next-day-estimate)
   - [5.2 Accounts & Wealth Flow Diagrams](#52-accounts--wealth-flow-diagrams)
   - [5.3 Holdings (Pop-Up Details, Portfolio Weight, Today's Profit & Class Overrides)](#53-holdings-pop-up-details-portfolio-weight-todays-profit--class-overrides)
   - [5.4 Trading & AI Risk Analysis (Monthly %, All Tickers & Tax-Bucket Drill-Down)](#54-trading--ai-risk-analysis-monthly--all-tickers--tax-bucket-drill-down)
   - [5.5 Cash Flow & Passive Income](#55-cash-flow--passive-income)
   - [5.6 Spending & Income (Per-Institution Filter & Category Rules)](#56-spending--income-per-institution-filter--category-rules)
   - [5.7 Fixed Assets (Houses & Vehicles Online Valuation)](#57-fixed-assets-houses--vehicles-online-valuation)
   - [5.8 Retirement Planning & Monte Carlo Projection](#58-retirement-planning--monte-carlo-projection)
   - [5.9 Statements & Manual Balance Snapshots](#59-statements--manual-balance-snapshots)
6. [Standalone Android App Guide](#6-standalone-android-app-guide)
7. [Global Controls, Backups, Single-Account Reset & Shortcuts](#7-global-controls-backups-single-account-reset--shortcuts)
8. [Troubleshooting & FAQ](#8-troubleshooting--faq)

---

## 1. Core Architecture & Privacy Guarantees

- **100% Local by Default (Zero MyNetWorth Servers):** Both Desktop and Android run the exact same Python 3 engine locally on loopback (`127.0.0.1`) serving a single-file, zero-dependency HTML5 Canvas UI (`networth_dashboard.html`). Optional Desktop ↔ Android sync uses zero-knowledge client-side authenticated encryption (`MNWENC1`) over your own **Home Wi-Fi**, **Private GitHub Repository**, or **Google Drive App Data Folder** — MyNetWorth operates no central servers.
- **Official OAuth Only:** Your Fidelity, Charles Schwab, Bank of America, or Citi usernames and passwords never enter MyNetWorth. Logins occur exclusively on each institution's official OAuth portal via SnapTrade or Plaid Hosted Link.
- **Strict Secret Isolation (`0600` Permissions):**
  - `vault.json` stores your portfolio, positions, transactions, balance history, statements, AI reports, and settings.
  - `snaptrade_config.json`, `plaid_config.json`, `ai_config.json`, `wifi_sync_config.json`, `github_sync_config.json`, and `gdrive_sync_config.json` store API keys, tokens, and sync passphrases strictly locally with owner-only (`0600`) file permissions, are `.gitignore`d, and are **excluded** from standard `Export Vault JSON`.
  - Rolling pre-merge safety backups (`backups/pre_*_sync_*.json`) are also written with `0600` permissions before applying any remote multi-device sync.
- **Unified Desktop & Android Engine:** Because the Android APK embeds Python 3.12 (via Chaquopy) and the exact same `py/*.py` backend modules, all parsing, deduplication, Fidelity CSV override protection, CD sanitization, live quotes, and Federal Reserve benchmarks behave identically on phone and desktop.

![MyNetWorth Desktop Overview (English)](screenshots/01-desktop-overview-en.png)

---

## 2. Installation & Launching (Desktop & Android)

### 2.1 Desktop Standalone 1-Click App (Recommended)

You do **not** need to leave a terminal open or manually run `serve_networth.py`. MyNetWorth ships with a standalone desktop app launcher (`mynetworth_app.py`) that:
1. Guards against duplicate instances (re-focusing an existing healthy window if already open).
2. Starts the embedded `127.0.0.1` engine, folder watcher, SnapTrade/Plaid auto-sync, live quotes, and Federal Reserve benchmarks automatically.
3. Opens a clean, chromeless desktop app window with a dedicated icon and Window Manager class (`chrome-127.0.0.1__mynetworth-Default`) so the running app matches its pinned taskbar/dash icon.
4. Shuts down the embedded engine cleanly the moment you close the app window.

**Install the 1-click launcher shortcut (Linux / macOS):**
```bash
python3 desktop/install_desktop_launcher.py
```
- **Linux (GNOME / Wayland / X11 / Cinnamon):** Installs the SVG icon (`~/.local/share/icons/hicolor/scalable/apps/mynetworth.svg`), application menu entry (`~/.local/share/applications/mynetworth.desktop`), and desktop shortcut (`~/Desktop/MyNetWorth.desktop`). Search **MyNetWorth** in your app launcher and pin it to the dock/dash.
- **macOS:** Creates `~/Applications/MyNetWorth.app`.
- **Direct command launch (any OS):**
  ```bash
  python3 mynetworth_app.py
  ```

### 2.2 ChromeOS 1-Click Launcher

On ChromeOS with Linux (Crostini) enabled:
1. Open the Linux terminal inside ChromeOS and run:
   ```bash
   cd ~/Dev/MyNetWorth
   python3 desktop/install_desktop_launcher.py
   ```
2. Open the ChromeOS **App Launcher → Linux apps → MyNetWorth**.
3. Right-click **MyNetWorth** → **Pin to shelf** for permanent 1-click access directly from your ChromeOS shelf.

### 2.3 Local Server & Offline `file://` Modes

| Mode | Command / Entry | Capabilities |
|---|---|---|
| **Standalone Desktop App** *(Recommended)* | `python3 mynetworth_app.py` (or pinned icon) | Full local engine + auto-sync + folder watcher + PDF parser + AI analysis + auto-shutdown on window close. |
| **Local Browser Server** | `python3 serve_networth.py --open` (add `--watch-downloads` to auto-ingest `~/Downloads`) | Runs persistently in a browser tab at `http://127.0.0.1:8780` with all API sync and background jobs. |
| **Offline `file://` Mode** | Double-click `networth_dashboard.html` | 100% offline CSV drag-and-drop with browser `localStorage` persistence (no API sync or PDF `pdftotext`). |

> **Tip:** Whenever you pull updates from GitHub, close and relaunch **MyNetWorth** so the embedded Python backend reloads the latest code.

### 2.4 Standalone Android App (Install & Data-Preserving Upgrades)

The Android app (`com.mynetworth.app`, Android 8.0+ / API 26+, `arm64-v8a` & `x86_64`) requires **no desktop computer or external server** — everything runs on-device in private app storage (`filesDir/mynetworth_data/`).

**Option A — In-App 1-Tap GitHub Updater (Easiest for Upgrades) or Pre-Built APK from GitHub Releases:**
1. **First install:** Open your repository on GitHub → **Releases** (`android-latest`, automatically updated on every `main` build) → download **`MyNetWorth.apk`** (or download the artifact from **Actions → Build Android APK**).
2. Tap `MyNetWorth.apk` on your Android phone (allow **Install unknown apps** if prompted).
3. **Future updates directly inside the Android App:** MyNetWorth automatically checks GitHub Releases for newer APK versions (every 6 hours on launch/resume) and displays an unobtrusive **Update** banner when a newer build is ready. You can also open **More → Android App Update → Check for Updates** anytime, tap **Download & Install**, and MyNetWorth streams the APK, verifies its **SHA-256 checksum** against `android-update.json`, and hands it straight to Android's package installer for an in-place upgrade that preserves all your data and keys.

**Option B — Build Locally:**
```bash
python3 -m py.builder
python3 -m py.sync_android_assets
cd android && CHAQUOPY_BUILD_PYTHON="$(which python3.12)" gradle assembleRelease
```

**Seamless In-Place Upgrades Without Losing Data or Setup:**
Android only allows upgrading an existing APK in-place (preserving `vault.json`, SnapTrade keys, and Plaid bank links) when the new APK is signed with the **same release signing keystore** and has a monotonically increasing `versionCode`.
- Configure the four GitHub Actions secrets once (`ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`) — every CI build automatically signs release APKs with your persistent key, increments `versionCode`, and publishes atomically to `android-latest` (with serialized workflow concurrency, 5× API retries, and APKs uploaded before `android-update.json` so the in-app SHA-256 updater never sees a partial release).
- **Syncing Desktop ↔ Android (Automatic or Manual):**
  - **Automatic Two-Way Encrypted Sync (Recommended):** Enable **Home Wi-Fi Sync** (Tab 4), **GitHub Sync** (Tab 5), or **Google Drive Cloud Sync** (Tab 6) — see [Section 3.4](#34-multi-device-sync-desktop--android-choosing-a-method--conflict-free-merge) to keep Desktop and Android continuously merged (including optional encrypted SnapTrade/Plaid/AI keys and Fidelity intraday CSV overrides).
  - **One-Time Manual Migration:** On Desktop, click **Sync Accounts → CSV / PDF & Watcher → Export Full Backup (Data + Keys)** to save a single private JSON containing `vault.json` + all local provider/sync configs, copy it to your phone, and tap **Restore Backup JSON**.

---

## 3. Connecting Accounts & Multi-Device Sync

Click **Sync Accounts** in the top-right header (or press `I`) to open the **6-tab Sync & Import modal** covering brokerages (**SnapTrade**), banks/cards (**Plaid**), manual imports (**CSV / PDF & Watcher**), and three end-to-end encrypted Desktop ↔ Android sync options (**Home Wi-Fi**, **GitHub Private Repo**, and **Google Drive**).

![Sync & Import Modal — 6-Tab Layout & SnapTrade Tab](screenshots/05-sync-snaptrade-en.png)

### 3.1 Direct Brokerage Sync via SnapTrade OAuth (Tab 1)

Best for **Fidelity**, **Charles Schwab**, **Citi**, and other brokerages/retirement plans:
1. Create a free **Personal / Build** account at `https://dashboard.snaptrade.com` and copy your **Client ID** and **Consumer Key**.
2. In **Tab 1: SnapTrade (Brokerages)**:
   - **Step 1:** Paste Client ID & Consumer Key → click **Save & Verify Keys** (uses **Personal API Key** mode by default).
   - **Step 2:** Click **Connect Institution (All Banks & Brokers) ↗** (or quick links for **Fidelity ↗** / **Schwab ↗**). Complete MFA login on the institution's official OAuth page and grant read-only access.
   - **Step 3:** Click **Sync Accounts Now**.
3. **Configurable Auto-Sync Schedules:**
   - **Auto-Sync (Market Open, 9:30 AM–4:00 PM ET Mon–Fri):** Manual, **Every 5 minutes**, 15 min, 30 min, 1 hr, 2 hr, or 6 hr.
   - **Auto-Sync (Market Closed):** Manual, 15 min, 30 min, 1 hr, 2 hr, or 6 hr.
   - **Extended-Hours Quote Auto-Sync (Next-Day Estimate):** Manual, 1 min, 2 min, **5 min (default)**, 10 min, 15 min, 30 min, or 1 hr.
4. Syncs run asynchronously in a background thread so the UI stays responsive, showing live progress (`Syncing 12/29…`) in the header and status bar.

### 3.2 Bank of America & Retail Banks via Plaid Trial OAuth (Tab 2)

SnapTrade does not receive Bank of America transaction histories. Use **Tab 2: Plaid OAuth (Banks & Cards)** for full Bank of America checking, savings, and credit card balances + up to 24 months of categorized transactions:
1. Sign up for Plaid's free **Trial Plan** at `https://dashboard.plaid.com/signup` (up to 10 live bank connections, no business verification required).
2. Copy your **Client ID** and **Production Secret** from **Developers → Keys**, select **Production / Trial**, and click **Save & Verify Keys**.
3. Click **Connect Bank of America / Bank ↗** to launch **Plaid Hosted Link** (HTTPS OAuth). Once you complete login, MyNetWorth detects completion automatically and pulls transactions.
4. **Zero Double-Counting Between SnapTrade and Plaid:** If Bank of America is linked in both SnapTrade and Plaid, MyNetWorth automatically merges matching accounts by institution + last-4 digits (and normalizes masked names like `XXXXXXX8522`) so balances and Net Worth are **never** double-counted on either Desktop or Android.

### 3.3 Manual CSV/PDF Imports, Empower Backfill & Folder Watcher (Tab 3)

Open **Tab 3: CSV / PDF & Watcher** to drag-and-drop or auto-watch files:

![Sync & Import Modal — CSV / PDF & Folder Watcher Tab](screenshots/06-sync-files-en.png)

Supported file formats (auto-detected & deduplicated across repeated imports):
- **Fidelity Positions CSV** (`Portfolio_Positions_*.csv`) — intraday live holdings override (see [Section 4](#4-special-handling-for-fidelity-accounts-essential-guide)).
- **Fidelity Activity & Orders CSV** (`Accounts_History.csv`) — trades, dividends, contributions, and transfers.
- **Fidelity Balances CSV** & **Consolidated Monthly Statement PDFs** (`pdftotext` on Desktop, bundled `pypdf` on Android).
- **Empower Personal Dashboard CSVs (2018–present)** — both Transactions CSV and wide/long Net Worth & Account Balances CSVs (auto-links onto live SnapTrade/Plaid accounts via 3-tier matching so multi-year history merges seamlessly with zero duplicates).
- **Native Bank of America & Citi CSVs** — checking, savings, and credit card activity exports.
- **Auto-Ingest Folder Watcher (Desktop):** Drop files into `./imports/` (or enable **Also auto-watch `~/Downloads`**) for hands-free automatic parsing and archiving.

### 3.4 Multi-Device Sync (Desktop ↔ Android): Choosing a Method & Conflict-Free Merge

MyNetWorth supports **three zero-knowledge, end-to-end encrypted (`MNWENC1`) ways** to keep your **Desktop App** and **Standalone Android App** automatically in sync — all three run identically on Desktop Python 3 and Android Chaquopy Python 3.12 with **zero external dependencies**:

| Method (Sync Modal Tab) | Best For | Setup Time | Works Outside Home Wi-Fi? | Cloud / OAuth Required? |
|---|---|---|---|---|
| **Home Wi-Fi Sync** *(Tab 4)* | Strictly local LAN / zero cloud / zero third-party accounts | ~15 sec (1-tap LAN scan or paste pairing code) | Only on same Wi-Fi (or Tailscale / WireGuard VPN) | **None** |
| **GitHub Sync** *(Tab 5)* | Easiest anywhere sync (Wi-Fi + cellular) with encrypted Git history | ~30 sec (Private Repo + PAT + passphrase) | **Yes — anywhere** | Private GitHub repo only (no OAuth app) |
| **Cloud Sync (Google Drive)** *(Tab 6)* | Hidden Google Drive App Data folder (`drive.appdata`) | ~1–2 min (free Google Cloud Desktop OAuth) | **Yes — anywhere** | Google Cloud OAuth + Drive |

**Security & Conflict-Free Merge Guarantees (Shared Across All 3 Sync Methods):**
- **Client-Side Authenticated Encryption (`MNWENC1`):** Before leaving your device, your vault is compressed and encrypted locally with **PBKDF2-HMAC-SHA256 (310,000 iterations) + SHA-256-CTR + Encrypt-then-MAC (`HMAC-SHA256`)** using your passphrase. Neither your Wi-Fi router, GitHub, nor Google Drive ever sees plaintext financial data.
- **Conflict-Free Field-Level Multi-Device Merge:** Simultaneous edits made on Desktop and Android never overwrite each other:
  - Transactions, orders, statements, and AI reports (including bilingual translations) merge deterministically by ID.
  - Balance history selects the highest-priority source per `(date, accountId)`.
  - Spending category overrides/rules, holding asset class overrides, fixed assets, and settings merge per key with delete tombstones (desktop-specific folder-watcher paths stay device-local).
  - Fidelity intraday CSV overrides stay protected over delayed Akoya snapshots (syncing your Desktop CSV upload straight to Android!), and cross-provider account deduplication + anomaly repair run automatically after every merge.
- **Optional Encrypted Credential Sync:** Check **Also sync SnapTrade / Plaid / AI API keys** (must be enabled on both devices for Home Wi-Fi) to share brokerage/bank/AI keys inside the encrypted payload without re-typing them.
- **Rolling Safety Backups & Atomic Conflict Retries:** Before applying any remote merge, MyNetWorth saves a `0600` rolling snapshot in `backups/` (keeping the latest 5 per sync provider). Remote pushes use atomic Compare-And-Swap (`sha` on GitHub, `headRevisionId` on Google Drive) with automatic re-merge retries if both devices sync simultaneously.
- **Automatic Triggers:** Syncs automatically on app startup, on **Android app resume (`onResume`)**, after local edits (debounced push), and on your chosen periodic interval (5 min / 15 min / 30 min / 1 hr / 6 hr).

### 3.5 Direct Home Wi-Fi Sync — Zero Cloud, Zero Internet (Tab 4)

![Sync & Import Modal — Home Wi-Fi Sync Tab](screenshots/12-sync-wifi-en.png)

Sync directly between Desktop and Android over your home Wi-Fi (or Tailscale/WireGuard VPN) with zero cloud accounts and zero internet dependency:
1. **Enable Host Mode on Desktop:** Open **Sync Accounts → Home Wi-Fi Sync**, click **Generate Key** (or enter a shared Pairing Passphrase of 6+ chars), check **Allow incoming encrypted Wi-Fi sync on Home LAN**, and click **Save Wi-Fi Sync Settings**.
2. **Pair Your Phone (1 Tap or 1 Paste):** On Android (connected to the same Wi-Fi), open **Sync Accounts → Home Wi-Fi Sync** and either:
   - Tap **Scan Home Wi-Fi** (automatic UDP discovery on port `48785`), select your Desktop, and enter the same Pairing Passphrase; **or**
   - Click **Copy Pairing Code** on Desktop and paste the 1-line `mnw-wifi://IP:8785#KEY` code into **Peer LAN Address or Pairing Code** on Android.
3. **Sync & Hardening:** Your main dashboard remains strictly bound to `127.0.0.1`. Only authenticated `MNWENC1` ciphertext ever travels on LAN port `8785` (protected by per-IP brute-force rate limiting). A single round-trip merges both devices identically, and background auto-sync quietly skips whenever your phone leaves home Wi-Fi.

### 3.6 End-to-End Encrypted GitHub Sync — Private Repo, 30-Second Setup (Tab 5)

![Sync & Import Modal — GitHub Sync Tab](screenshots/13-sync-github-en.png)

Sync Desktop & Android from anywhere (home Wi-Fi, office, cellular) in 30 seconds without creating a Google Cloud OAuth app:
1. **Create or Select a Private Repo:** Enter a private repo slug such as `yourname/mynetworth-vault` and a GitHub Personal Access Token (Fine-Grained PAT scoped to that single repo with *Contents: Read and write*, or Classic PAT with `repo` scope if using 1-click **Create Private Repo**).
2. **Strict Private-Repo Guard:** Before saving or pushing, MyNetWorth verifies `private: true` via the GitHub REST API and **strictly refuses to sync to any public repository**.
3. **Enter Same Settings on Both Devices:** Enter the same repo, PAT, and **Encryption Passphrase** on Desktop and Android, click **Save & Verify Repo**, then choose:
   - **Use GitHub Data (Override Local)** *(Recommended on a freshly installed Android/Desktop app or when resetting a device):* Read-only pull from GitHub that completely replaces all local data, settings (theme, language, retirement plan, category/class overrides, chart filters), and synced API keys (if checked) directly from GitHub without modifying GitHub (saves a local backup in `backups/` first if local had real data).
   - **Sync with GitHub Now:** Conflict-free two-way merge. Even if you click this on a fresh install showing sample/demo data, sample data and local defaults **never** overwrite GitHub — MyNetWorth detects the empty/demo local vault, adopts GitHub's data & settings verbatim, and writes **zero** commits back to GitHub (and refuses to upload sample demo data to an empty repo).
   - Automatic background pushes stay paused until you explicitly complete your first sync choice so toggling preferences during setup can never race with your initial pull.
4. **Large-Vault & Version History Support:** Automatically falls back to the GitHub Git Blobs API for encrypted vaults > 1 MiB (supporting up to 100 MiB), handles concurrent pushes via atomic blob `sha` Compare-And-Swap (re-merging automatically on HTTP 409/422), and preserves full encrypted commit history in your private repo.

### 3.7 End-to-End Encrypted Google Drive Cloud Sync — Hidden App Data Folder (Tab 6)

![Sync & Import Modal — Google Drive Cloud Sync Tab](screenshots/14-sync-cloud-en.png)

Store your encrypted `mynetworth_vault.enc` inside your private, hidden Google Drive **App Data Folder** (`drive.appdata` scope — MyNetWorth cannot list or access any other files in your Drive):
1. **1-Minute Free Google Cloud OAuth Setup:**
   - Open [Google Cloud Console → Credentials](https://console.cloud.google.com/apis/credentials), create or select any free project, and enable **Google Drive API**.
   - Configure the **OAuth consent screen** as **External** and add your own Gmail address under **Test users**.
   - Create an **OAuth client ID** with Application type **Desktop app** (RFC 8252 loopback works identically on Desktop and Android's on-device `127.0.0.1` server).
2. **Sign In & Sync:** Enter the same **Client ID**, **Client Secret**, and **Encryption Passphrase** on both Desktop and Android, click **Save Cloud Sync Settings**, and click **Sign in with Google ↗** (a manual code/callback URL fallback box is also provided if browser redirects are blocked).
3. **Sync:** Click **Sync with Google Drive Now** — subsequent syncs run automatically via startup, Android `onResume`, debounced edit pushes, and your configured interval.

---

## 4. Special Handling for Fidelity Accounts (Essential Guide)

> **Why this section matters:** Fidelity is the most feature-rich brokerage in MyNetWorth—and also the one with the most unique data quirks (Akoya End-of-Day batching, unsettled `Pending Activity`, NetBenefits 401(k) plan IDs/CUSIPs, brokered CDs, and FDIC deposit sweeps). MyNetWorth includes dedicated engineering specifically for Fidelity accounts so your Net Worth, Holdings, and Today's Change remain accurate throughout the trading day.

### 4.1 Why Fidelity Requires Special Handling (Akoya EOD vs Realtime APIs)

| Institution | SnapTrade Freshness Mode | When Intraday Trades Appear via API | Recommended Intraday Workflow |
|---|---|---|---|
| **Charles Schwab** | `realtime` | Within minutes during market hours | Automatic SnapTrade sync is sufficient |
| **Fidelity** | **`delayed` (Akoya EOD)** | **Overnight batch only** (next trading day, or after weekends/holidays) | **SnapTrade for daily automation + Fidelity Positions CSV whenever you trade intraday** |

When you sell a position (e.g., `YINN`, `ETHT`, `SOXX`) and buy new positions (e.g., `TSLZ`, `ETHD`) on Fidelity during the day, Fidelity's Akoya API continues reporting **yesterday's pre-trade share counts** until Fidelity's overnight settlement batch completes—even if SnapTrade refreshes its sync timestamp (`brokerSyncedAt`) midday or after the 4:00 PM ET close.

### 4.2 Intraday Fidelity Positions CSV Workflow

Whenever you place intraday trades or initiate pending cash transfers in Fidelity and want your dashboard to reflect them immediately:

1. Open **Fidelity Positions** (`https://digital.fidelity.com/ftgw/digital/portfolio/positions`) — or click the **Fidelity Positions ↗** shortcut directly on the Holdings freshness banner or Sync Modal Tab 3.
2. Click the **Download (`↓`)** icon to save `Portfolio_Positions_Mon-DD-YYYY.csv`.
   - **Multi-login households (e.g., Primary + Spouse Fidelity logins):** Download both CSVs (e.g., `Portfolio_Positions_Dec-29-2026.csv` and `Portfolio_Positions_Dec-29-2026_spouse.csv`) and drop/select **both** files—each account matches its own SnapTrade account independently without affecting the other login's accounts.
3. Import into MyNetWorth via any of these methods:
   - Click **Update Positions CSV** / **Import Positions CSV** right on the **Holdings** freshness banner;
   - Drag & drop onto **Sync Accounts → CSV / PDF & Watcher**;
   - On **Desktop with Downloads Watcher enabled**, simply saving the file into `~/Downloads` ingests it automatically within seconds;
   - On **Android**, tap **Sync Accounts → CSV / PDF → Choose Files** and pick the downloaded CSV in Android's file picker.

![Fidelity Intraday CSV Active Banner & Holdings Map (English)](screenshots/03-fidelity-holdings-en.png)

Look at the **Holdings Freshness Banner** directly above the Holdings Map:
- **Amber notice (Default when Fidelity is connected via SnapTrade):**
  `Fidelity API is End-of-Day (Akoya) — today's trades sync overnight. Import a Fidelity Positions CSV for instant intraday holdings (protected from auto-sync overwrites).`
- **Green active badge (After importing today's CSV):**
  `Intraday Fidelity Positions CSV active for N account(s) (YYYY-MM-DD) — protected from delayed auto-sync until overnight settlement.`

### 4.3 Automatic Protection Against Delayed Auto-Sync Overwrites

Once you import a Fidelity Positions CSV, subsequent SnapTrade auto-syncs (whether every 5 minutes during market hours, after the 4:00 PM ET close, or across a weekend/holiday up to **4 calendar days**) will **never** revert your fresh CSV holdings back to stale Akoya positions:

```mermaid
flowchart LR
  A["Morning SnapTrade Sync<br/>(Stale Akoya Shares: sig_old)"] --> B["User Trades Intraday &<br/>Imports Fidelity Positions CSV<br/>(Fresh Shares: sig_csv)"]
  B --> C{"Next Auto-Sync<br/>(Midday / Post-Close / Holiday)"}
  C -->|"Akoya still returns sig_old<br/>(even if prices move or brokerSyncedAt updates)"| D["CSV Override PROTECTED<br/>Keep CSV holdings + apply live quotes"]
  C -->|"Overnight Akoya settles<br/>(returns new sig != sig_old)"| E["Automatic Handoff<br/>Resume snaptrade_api seamlessly"]
```

**Exact Protection Rules (per account):**
1. **Traded Equity/ETF Accounts (`positionsSig` changed):** MyNetWorth fingerprints non-cash `(symbol, quantity)` holdings (`csvOverrideSnapSig`). As long as delayed Fidelity SnapTrade still returns the pre-trade share signature, **your CSV override stays locked in**—completely immune to intraday/post-close market price swings on the stale shares, minor cash sweep ticks, or midday `brokerSyncedAt` timestamp refreshes.
2. **Cash-Only Deposits / Withdrawals on Equity Accounts:** If share counts did not change but `cashValue` changed by > `$1`, protection ignores equity price swings and tracks `cashValue` until Akoya settles the cash movement.
3. **All-Cash Accounts Receiving Transfers (`ALL_CASH`, e.g., Savings/CMA with Pending Activity):** Tracks both `cashValue` and `currentValue` so an incoming pending transfer stays visible until Akoya settles the transfer.
4. **Consecutive-Day CSV Uploads:** If you trade two days in a row and upload a second CSV before an intervening SnapTrade sync, MyNetWorth records prior stale signatures (`csvOverrideStaleSigs`) so yesterday's delayed settlement cannot overwrite today's newer trades.
5. **Unchanged Accounts:** Fidelity accounts whose holdings and cash did not change in the CSV (e.g., untouched 401(k) or Savings accounts) continue syncing normally with SnapTrade.
6. **Automatic Overnight Handoff:** The instant Fidelity's overnight Akoya batch settles and returns updated share counts or settled cash, MyNetWorth automatically clears the CSV override flags and resumes live `snaptrade_api` sync—zero manual cleanup required.

### 4.4 Live Market Quotes & Extended-Hours Marking on CSV Holdings

Importing a Positions CSV at 11:30 AM does **not** freeze your portfolio at 11:30 AM prices:
- MyNetWorth anchors each CSV lot's immutable broker baseline (`csvBrokerPrice` and `csvBrokerDayGain`).
- During every subsequent quote refresh or SnapTrade auto-sync on the same trading day, MyNetWorth marks your preserved CSV holdings (`TSLZ`, `ETHD`, etc.) to **live regular-session / 4:00 PM closing prices** (`newDayGain = csvBrokerDayGain + qty × (livePrice − csvBrokerPrice)`), updating Holdings, Total Net Worth, Today's Change, and today's `balanceHistory` in 1:1 lockstep with zero cumulative drift.
- After market close and in pre-market, CNBC extended-hours quotes also apply automatically to preserved Fidelity CSV holdings for the **Next Trading Day Estimate**.

### 4.5 Pending Activity Netting & Today's Change Consistency

Fidelity's Positions CSV includes a `Pending Activity` line for unsettled T+1 trades and incoming/outgoing transfers:
- **Negative `Pending Activity` (unsettled buys):** Automatically netted against core money-market / FDIC sweep cash (`SPAXX`, `FDRXX`, `CORE`, `FDIC*`) in the same account so the Holdings Map never shows phantom positive cash alongside a hidden negative line. Any genuine debit exceeding core cash (e.g., margin debit) is preserved explicitly so account totals remain exact.
- **Positive `Pending Activity` (unsettled sale proceeds or incoming transfers):** Kept as a `Cash & Core` (`PENDING`) holding so proceeds from selling stocks/ETFs stay in Total Net Worth and Cash & Core instead of disappearing until T+1 settlement.
- **Today's Change == Total Net Worth Daily Change:** Fidelity's CSV `Today's Gain/Loss` column only sums currently open lots and **omits realized intraday P&L** from positions you closed or rotated earlier that day. MyNetWorth automatically computes account-level `Today's Change` against your prior trading day's `balanceHistory` point so **Today's Change** always reconciles 1:1 with the real change in **Total Net Worth**.
- **Desktop ↔ Android Parity After Yesterday's Trades:** If you traded on Fidelity yesterday and uploaded a Positions CSV on Desktop (while Android only synced via SnapTrade before overnight settlement), MyNetWorth automatically calibrates pre-settlement Akoya positions and reconciles stale broker quotes on load and after every sync/merge — while keeping Cash & Core CDs at `0%` return and prioritizing clean EOD snapshots over delayed intraday points — so Desktop and Android always agree on **Today's Change**. Enabling **Home Wi-Fi**, **GitHub**, or **Google Drive Sync** also propagates Desktop CSV overrides straight to Android automatically.

### 4.6 Fidelity NetBenefits 401(k) Plan-ID & CUSIP Deduplication

Fidelity's **NetBenefits 401(k)** CSV exports identify 401(k) plans differently from Fidelity's Akoya/SnapTrade API:
- **SnapTrade API:** Uses a long Fidelity account ID, official plan name (e.g., `EMPLOYER SAVINGS PLAN`), and fund ticker (e.g., `PAFP`).
- **Fidelity Positions CSV:** Uses a 5-digit plan number (e.g., `12345`), your custom nickname (e.g., `My 401K`), and a 9-character CUSIP (e.g., `72200B102` for `PIMCO STABLE INC II`).

MyNetWorth bridges both automatically:
1. Matches accounts by holdings fingerprint (normalized security description + matching share quantity/value) and persists `altAccountIds` and `symbolAliases` (mapping `72200B102 → PAFP`).
2. Canonicalizes CUSIP symbols onto the SnapTrade ticker **before** computing `positionsSig`, preventing duplicate 401(k) accounts, duplicate holdings rows, and false `csvOverrideChangedHoldings` triggers.
3. Self-heals any historical duplicates automatically on startup.

### 4.7 Brokered CDs, FDIC Sweeps, Par-Quoted History & Reverse Splits

Fidelity brokered Certificates of Deposit (9-character CUSIPs such as `69355NPP4` — `PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027`) interact with Fidelity IRA/HSA `FDIC99*` core cash deposit sweeps (`FDIC99391`, `FDIC99433`, `FDIC99367`, `FDIC99458`, `FDIC99417`, etc.) and SnapTrade's experimental `/balanceHistory` engine across every phase of the trade lifecycle. MyNetWorth includes a dedicated **`py/fidelity_cd.py`** module plus merge-time structural guards to keep both live balances and multi-year history accurate:

| CD Lifecycle Stage | What Fidelity / SnapTrade Sends | How MyNetWorth Handles It Automatically |
|---|---|---|
| **Day 0 (Order Filled)** | Positions CSV shows the new CD + un-debited `FDIC99*` / `FDRXX` cash + negative `Pending Activity`. | `is_fdic_core_sweep()` vs `is_brokered_cd()` strictly separates `FDIC99*` core sweeps from real brokered CDs, netting negative `Pending Activity` against core cash cleanly. |
| **Day 1 (Settled)** | Akoya `/positions` often lists **both** the newly settled CD and the un-debited `FDIC99*` / `SPAXX` / `FDRXX` core sweeps, while `/balances/v2` `net_value` reflects the true balance. | `reconcile_cd_positions_against_reported_total()` trims the exact settlement overage exclusively from liquid core cash sweeps (never from real CDs). `repair_double_counted_cd_accounts()` also self-heals any already-saved double-counted snapshots or 1–3 day spikes offline and across syncs. |
| **Day 1–2 (Overnight Tx Batch → `/balanceHistory`)** | SnapTrade receives `BUY <CD_CUSIP>` (`-$X`) and/or unmatched Fidelity `SWEEP_OUT: PURCHASE INTO CORE ACCOUNT FDIC99*` (`-$Y`, before T+1 `SWEEP_IN` lands). SnapTrade's backwards `/balanceHistory` walk reverses those cash outflows without unwinding the CD/FDIC position value — shifting the entire preceding 365-day history upward by `+$X` (HSA) or `+$X + $Y` (IRA). | `sanitize_cd_and_fdic_sweep_balance_history()` verifies the exact cliff against trusted anchors and de-shifts every inflated raw point (stopping cleanly at the pre-365-day boundary so older clean history is untouched). Runs during live syncs, on startup, and after multi-device merges (`cdSweepShiftApplied` tie-breaker). Additionally, `merge_parsed_into_vault()` enforces a **structural overwrite guard** blocking any uniformly shifted incoming SnapTrade `/balanceHistory` batch from overwriting clean historical balances. |
| **Ongoing Valuation & History** | Brokered CDs report secondary-market mark quirks (`$0.9996` vs `$1.00`) or 100× par-quoted prices (`pos_par100`). | `normalize_vault_cd_positions()` keeps brokered CDs at **0.00% / $0.00** unrealized and day return (just like Cash & Core), and `_sanitize_account_balance_history()` removes 100× par-quoted spikes automatically. |

- **Core Money Market & FDIC Deposit Sweeps (`SPAXX`, `FDRXX`, `FDIC99*`):** Automatically classified as `Cash & Core`, with SnapTrade `SWEEP_OUT` / `SWEEP_IN` actions normalized to `sweep_buy` / `sweep_sell` (`isSweep = true`) and excluded from equity **FIFO Realized P&L** (while still preserved in raw Activity & Orders for full auditability).
- **Reverse-Split / CUSIP Renames:** Automatically detects split-corrupted `/balanceHistory` segments and repairs historical Net Worth using transaction-only EOD share ledgers calibrated to clean post-split history.

### 4.8 Multi-Year Fidelity Backfill (Activity CSV & Monthly Statement PDFs)

SnapTrade typically exposes ~12–24 months of Fidelity transactions. For complete multi-year history:
1. Export **Activity & Orders CSV** (`Accounts_History.csv`) in 90-day or annual chunks from `digital.fidelity.com/ftgw/digital/portfolio/activity` — overlapping date ranges deduplicate deterministically.
2. Export **Consolidated Monthly Statement PDFs** from `digital.fidelity.com/ftgw/digital/portfolio/documents` — MyNetWorth parses account reconciliation tables (`Beginning + Additions − Withdrawals + Market Change = Ending`), backfills monthly Net Worth points, and archives the original PDFs locally for 1-click viewing in the **Statements** tab.

---

## 5. Complete Guide to All 9 Dashboard Views

### 5.1 Overview (Net Worth, Custom Period/Accounts & Next-Day Estimate)

- **Top KPI Strip:** Total Net Worth, Today's Change, Period Change (with CAGR), Unrealized P&L, Realized + Income, and Cash & Core (% of Net Worth).
- **Next Trading Day Estimate Card (Pre-Market, After-Hours & 24/7 Weekend/Holiday):** Uses **CNBC Quote REST API** (`quote.cnbc.com`) during weekday pre-market, after-hours, and overnight sessions, and seamlessly switches to **Hyperliquid 24/7 perpetual quotes** (`api.hyperliquid.xyz/info`, zero API key required) during **weekends and US market holidays** (Fri 8:00 PM ET–Sun 7:55 PM ET and US holidays). Covers direct 1:1 HIP-3 `xyz:` stock/ETF perpetuals (`TSLA`, `NVDA`, `AAPL`, `MSFT`, `META`, `AMZN`, `GOOGL`, `AMD`, `COIN`, `MSTR`, `PLTR`, `SOXL`, `TQQQ`, `SMH`, `TLT`, etc. with a ±8% close-price parity guard against non-equity ticker collisions), 1× spot/index/commodity proxies (`VOO`/`SPY` → `xyz:SP500`, `QQQ` → `xyz:XYZ100`, `IBIT`/`FBTC` → `BTC`, `ETHA`/`FETH` → `ETH`, `GLD` → `xyz:GOLD`, `SLV` → `xyz:SILVER`), and **implied leveraged/inverse ETFs** (`ETHD` → `ETH × -2`, `ETHT` → `ETH × +2`, `BITU` → `BTC × +2`, `SBIT` → `BTC × -2`, `TSLZ`/`TSLQ` → `xyz:TSLA × -2`, `TSLL` → `xyz:TSLA × +2`, `NVDL` → `xyz:NVDA × +2`, `SQQQ` → `xyz:XYZ100 × -3`, etc.) benchmarked against the exact 1h candle at the last US regular market close (4:00 PM ET, or 1:00 PM ET on half-days), while preserving CNBC's last after-hours quote for uncovered stocks. Supports configurable **Auto-Sync** (`1m`–`1h` or manual, active 24/7 on weekends/holidays too) and hides cleanly during regular market hours.
- **Net Worth Trajectory Chart:**
  - **Modes:** Total, By Institution, By Account, By Tax Bucket, Net Worth vs Invested.
  - **Scale & Sub-Panes:** Linear / Log / `%` return; toggleable **Underwater Drawdown** and **Monthly Net Cash Flow** sub-panes.
  - **Custom Time Period, Max Drawdown & Account Combination:** Independently pick any period (`Header (TF)`, `1M`–`ALL`, or **Custom Range** with exact Start/End dates) and any custom combination of accounts via the searchable multi-select popover (with All/Clear, Tax Bucket chips, and Institution tri-state checkboxes). Shows live period `$` / `%` delta and **Max Drawdown (`Max DD: -X.X% (-$Y)`)** computed strictly within the selected period (hover for Peak → Trough dates/values and Recovery status; highlighted with Peak→Trough markers on the main curve, a dashed level + trough marker + stat readout in the Drawdown sub-pane, and an automatic main-pane badge when Drawdown is hidden so PNG snapshots always include it). Persists across reloads.
  - **Interactive Crosshair & Drag Measure:** Hover any day to inspect Net Worth, **Daily Change**, Drawdown, and Monthly Net Flow; click-and-drag across two dates to measure exact range `Δ$`, `Δ%`, and dragged-range **Max DD**.
- **Asset Allocation Donut & Top Holdings Concentration:** Slice by Asset Class, Institution, Tax Bucket, or Account.
- **US Nationwide Net Worth Rank:** Benchmarks your Net Worth against official **Federal Reserve DFA (quarterly)** and **SCF (triennial)** household distributions by age group (click **Refresh Fed** to fetch latest releases).
- **Right Accounts Rail:** Toggle **By Type | By Inst**; click any account to isolate the entire dashboard to that account.

![MyNetWorth Desktop Overview (Simplified Chinese)](screenshots/02-desktop-overview-zh.png)

### 5.2 Accounts & Wealth Flow Diagrams

Press `2` (or tap **More → Wealth Flow** on Android) to inspect four interactive HTML5 Canvas visualizations:
1. **Wealth Sankey Flow:** `Tax Buckets → Accounts → Asset Classes → Top Holdings`
2. **Institution Flow:** `Institutions → Tax Buckets → Accounts → Asset Classes`
3. **Capital Growth Flow:** `Starting Balance + Contributions + Dividends/Interest + Market Gain → Accounts → Invested vs Cash`
4. **Account-Asset Network Graph:** Draggable node-link graph highlighting shared tickers across accounts.

### 5.3 Holdings (Pop-Up Details, Portfolio Weight, Today's Profit & Class Overrides)

Press `3` to open **Holdings**:
- **Squarified Holdings Map:** Color by **Total Return %**, **Day Return %**, **Ext. Return %**, or **Asset Class**; toggle **Combine same ticker across accounts**.
  - **Upper-Left Portfolio Weight Badge:** Each tile shows its exact `%` weight of the scoped portfolio in the upper-left corner.
  - **Interactive Symbol Pop-Up Window (Auto-Enlarges When Maximized):** Hover over any symbol tile on Desktop (or tap any tile on Android/touch, tap again or press `Esc` to dismiss) to open a crisp floating pop-up window showing Market Value, Portfolio Weight, **Open Time & Open Price**, Total P&L, Prev Close / Today's Basis, **Today's Profit**, After-Hours price/Est. Next-Day P&L, and Asset Class. When you **maximize (`⤢`) the Holdings Map panel**, the pop-up window automatically scales up proportionally (up to **1.7×** typography, padding, and dimensions, auto-clamped to fit the canvas) and returns cleanly to 1× when restored.
- **Accurate "Today's Profit" Calculation:** Uses **whichever price is newer** between yesterday's 4:00 PM ET close (`prevClose`) and the position's open/execution price (`openPrice`), with exact blended calculation when you add shares intraday to an existing overnight position.
- **Manual Asset Class Overrides:** Click the Asset Class badge on any row in the **Positions Ledger** to reclassify a holding (built-in classes or a **Custom Asset Class** name), apply to either that single account or **all accounts holding that ticker + future syncs**, and manage saved rules via **Class Overrides (N)**. Overrides update Holdings, Asset Allocation, and Flow charts immediately.

### 5.4 Trading & AI Risk Analysis (Monthly %, All Tickers & Tax-Bucket Drill-Down)

Press `4` to open **Trading**:

![Trading & Realized P&L View](screenshots/07-trading-ai-en.png)

- **Four Performance Chart Modes** (with Win Rate, Profit Factor, Avg Win/Loss, Fees, PNG Snapshot, and Minimize/Maximize controls):
  1. **Cumulative P&L:** FIFO Long & Short cumulative realized P&L curve over time.
  2. **Monthly P&L (`$` / `%` Toggle):** Monthly realized P&L bar chart with a **`$` / `%`** unit switcher to inspect either dollar realized P&L or monthly return percentage relative to month-start portfolio value.
  3. **By Ticker (All Traded Tickers + Full-Height Snapshot):** Vertically scrollable canvas listing **every** traded ticker (no truncated top-N cutoff). Clicking the `📷` snapshot button exports a full-height PNG containing all traded tickers, even those below the scroll fold.
  4. **By Tax Bucket (with Cash→Taxable, Bank Interest & Account Drill-Down):** Breaks down realized P&L & interest income across **Taxable** (combining Cash/CMA accounts and bank account interest income from Bank of America, Citi, checking, savings, and CDs), **Tax-Deferred**, **Tax-Free**, and **HSA**. **Click any tax bucket bar** to drill down into **all accounts belonging to that tax bucket** (showing realized P&L + bank interest per account), and click the `← All Tax Buckets` pill to return.

![Trading By Tax Bucket Breakdown & Drill-Down](screenshots/15-trading-tax-bucket-en.png)
- **Three Ledger Views:**
  1. **FIFO Round-Trips:** Matched buy/sell lots with Open/Close date, Hold days, Realized P&L, and Return %.
  2. **Aggregated Trades:** Consolidates all same-day, same-symbol, same-action orders across **all account types** (IRA, HSA, Taxable, Roth, etc.) into single logical trades and recalculates trading performance metrics accordingly.
  3. **All Orders & Activity** + **Broker Orders:** Complete searchable order and activity ledger.
- **AI Trading Style & Net-Worth Risk Analysis (`✦ AI Analysis`):**
  - **Pluggable AI Providers:** Configure any AI in **AI Settings** — **Google Gemini**, **OpenAI (ChatGPT/GPT/o3)**, **Anthropic Claude**, **Local Ollama** (100% offline/free), **Custom OpenAI-Compatible API** (DeepSeek, OpenRouter, Groq, xAI, vLLM), or a **Local Desktop CLI Agent** (`jetski`, `gemini`, `claude -p -`, `codex exec -`).
  - **Period & Scope Controls:** Analyze Last Month, Last Quarter, YTD, Last Year, All Time, or Custom Date Range; choose FIFO round-trips or **Account-Type-Agnostic Aggregated Trades**.
  - **Net-Worth-Aware Risk Engine:** Evaluates position sizing, drawdowns, leverage, concentration, win/loss asymmetry, and turnover relative to your **Total Net Worth**.
  - **Privacy Dollar Anonymization:** Optional checkbox replaces exact `$` figures with `[REDACTED]` while sending all `% of Total Net Worth` and risk ratios intact.
  - **No Forced Timeout + Stop Button:** Displays a live elapsed timer and a **Stop** button so deep reasoning models finish uninterrupted.
  - **Bilingual EN / 中文 AI Reports:** Automatically generates reports in the currently active language (`EN` or `中文`) and lets you translate saved reports on demand.

### 5.5 Cash Flow & Passive Income

Press `5` to view Monthly Contributions vs Withdrawals vs Dividends/Interest stacked charts, a dedicated Passive Income chart, Invested Capital vs Portfolio Value growth decomposition, and a sortable Monthly Cash Flow table.

### 5.6 Spending & Income (Per-Institution Filter & Category Rules)

Press `7` to open **Spending**:

![Spending & Income View](screenshots/08-spending-en.png)

- **Per-Institution Account Selector:** Filter by institution pills or open **Select Accounts** to pick exact checking/savings/credit card accounts per institution (persists across reloads).
- **Charts & Tables:** Income vs Spending monthly bar chart, Spending by Category interactive donut (click a slice to filter), Top Merchants & Payees, and searchable Transactions Ledger with `All | Spending | Income | Excluded Transfers` tabs plus **Date** (default newest-first) and **Amount** (largest / smallest) sorting via either the clickable column headers or the Sort dropdown.
- **Recurring & Upcoming Charges:** Automatically detects fixed and variable recurring bills/subscriptions (Weekly, Bi-weekly, Monthly, Bi-monthly, Quarterly, Semi-annual, Annual) across your full selected account history, estimates monthly & annual recurring spend, forecasts **Upcoming** incoming charges (Next 14d / 30d / 60d / 90d) with due countdowns and price-hike alerts, and tracks **Paused** subscriptions. Click any recurring bill to filter its full charge history in the Transactions table.
- **Charge Anomaly Detection & Confirmation:** Automatically flags suspicious charges — **Unknown / First-Time Entities** (including cryptic descriptors and `$0.01–$2.00` card-testing micro-charges), **Duplicate Charges** (same merchant & exact dollar amount within 0–2 days), **Recurring Bill Hikes**, and **Amount Spikes** — with 1-click **`Confirm Anomaly`** (pins under `Confirmed` for bank dispute/follow-up), **`Mark Safe`**, **`Mark All Safe`** (bulk-clears all currently unreviewed alerts with confirmation), **`Trust Entity`** (silences future unknown-entity alerts for that merchant), **`Mark Resolved`**, and **`Undo`** actions that persist and sync conflict-free across Desktop & Android.
- **Editable Spending Categories & Bulk Rules:** Click any transaction's category pill to re-categorize it (or create a **Custom Category**), optionally check **Also update all similar transactions & future syncs** with a customizable merchant pattern, and manage/reset rules in **Category Rules**.

### 5.7 Fixed Assets (Houses & Vehicles Online Valuation)

Press `9` to track **Real Estate** and **Vehicles**:
- **Automatic Online Valuation:** Enter a US property address (US Census Geocoder + Zillow Research ZHVI home value index) or vehicle VIN/Year/Make/Model (US DOT NHTSA vPIC decoder) for automated valuation & historical value curves.
- **Net Worth Toggle:** Include or exclude Fixed Assets from Total Net Worth with a single toggle.

### 5.8 Retirement Planning & Monte Carlo Projection

Press `8` to open **Retirement**:

![Retirement Planning & Monte Carlo View](screenshots/09-retirement-en.png)

- **Past-Year Baseline Auto-Estimator:** Automatically estimates reasonable defaults for **Annual Savings**, **Annual Spending**, and **Expected Return / Volatility** from your past 12 months of actual Income, Spending, and Portfolio Return (click **Apply Estimates** anytime).
- **Wide Return Controls (0%–200%):** Pre-Retirement and Post-Retirement expected return inputs and sliders support up to **200%** so you can model conservative to aggressive return assumptions freely.
- **Projections:** 500-run **Monte Carlo Fan** (`P10–P90` + Median), **By Tax Bucket** withdrawal sequencing (Taxable / Tax-Deferred / Roth & HSA), **Retirement Cash Flow**, Today's `$` vs Future `$` toggle, FI/FIRE milestone, Max Safe Spending, and year-by-year projection table.

### 5.9 Statements & Manual Balance Snapshots

Press `6` to reconcile monthly statements (`Beginning + Additions − Withdrawals + Market Change = Ending`), inspect per-account breakdowns, open archived original PDFs, or record manual statement/balance snapshots for offline institutions.

---

## 6. Standalone Android App Guide

MyNetWorth Android adapts the full desktop engine to touch-first mobile ergonomics (`0px` horizontal overflow in portrait and compact landscape):

| Overview (English) | Holdings & Fidelity CSV Banner (简体中文) |
|---|---|
| ![Android Overview (English)](screenshots/10-android-overview-en.png) | ![Android Holdings (Chinese)](screenshots/11-android-holdings-zh.png) |

- **5-Tab Material Bottom Navigation Bar:** **Overview**, **Holdings**, **Spending**, **Accounts** (opens slide-over Accounts drawer with badge count), and **More** (opens Material bottom sheet for Trading, Cash Flow, Wealth Flow, Fixed Assets, Retirement, Statements, plus quick toggles for **Privacy Mode**, **Hide Account Names**, Theme, EN/中文 Language, and Sync & Import).
- **Touch-Scrubbing Charts & PNG Snapshots:** Drag your finger across any HTML5 Canvas chart to scrub daily Net Worth, Drawdown, or P&L values with haptic feedback, or tap `📷` on any of the 11 charts to save a high-resolution PNG via Android's Save-As picker (`ACTION_CREATE_DOCUMENT`).
- **Two-Way Encrypted Sync with Desktop:** Configure **Home Wi-Fi Sync** (1-tap LAN scan or paste pairing code), **GitHub Private Repo Sync** (works on cellular / anywhere), or **Google Drive Cloud Sync** directly on your phone. Android automatically pulls and merges changes whenever you return to the app (`onResume`), pushes local edits after a short debounce, and runs your configured periodic auto-sync.
- **In-App GitHub APK Auto-Updater:** Automatically checks GitHub Releases (`android-latest`) for newer APK builds and shows an update banner + **More → Android App Update** card with current build number, commit notes, live download progress bar, **SHA-256 integrity verification**, and 1-tap native Android `FileProvider` package installation (preserving all vault data and sync keys).
- **Direct On-Device Brokerage & Bank Sync:** Configure SnapTrade and Plaid Trial directly on your phone; completing OAuth deep-links straight back into the app (`mynetworth://open`) and triggers an immediate sync.
- **Native File Picker & Backups:** Import Fidelity CSVs, Empower CSVs, or Fidelity PDF statements directly from Android Downloads/Files (`ACTION_OPEN_DOCUMENT`), and save **Vault JSON** or **Full Backup (Data + Keys)** to any phone folder (`ACTION_CREATE_DOCUMENT`).
- **System Back Navigation:** Android's Back gesture/button closes open modals, bottom sheets, drawers, or returns to Overview cleanly.

---

## 7. Global Controls, Backups, Single-Account Reset & Shortcuts

### Header & Panel Tools
- **Compact Single-Line Desktop Header:** All 9 navigation tabs (including **Statements**), enlarged global timeframe buttons (`1M`–`ALL`), Account Scope Picker, and quick-action controls fit cleanly on a single 44px row with zero clipping across laptop and desktop widths (`1024px`–`1600px+`) in both English and 简体中文.
- **Account Scope Picker (`All Accounts`):** Filter the entire app to a single institution, tax bucket, or individual account.
- **Bilingual Toggle (`中文` / `EN`):** Instantly switches all UI labels, Canvas charts, Holdings detail pop-ups, mobile navigation, and AI trading analysis between English and 简体中文.
- **Hide Account Names Switch (`N` / ID-badge icon in top bar, or More → Quick Controls on Android):** Independently toggles whether financial account names display as generic **`Account Type ••••`** (default ON — e.g., `Roth IRA ••••`, `Traditional IRA #1 ••••`, `HSA ••••`) or reveal your **real account names** whenever you need to check which specific account is which. Persists across reloads.
- **Privacy Mode (`P` / 👁 icon):** Master privacy shield that masks all dollar amounts (`$••••`), share quantities (`•••`), account names (even if the Hide Account Names switch is off), last-4 account digits (`••••`), and fixed-asset names/street addresses across both DOM tables/modals and HTML5 Canvas charts/PNG snapshots while keeping percentages and chart geometry intact.
- **Theme Switcher:** Cycles `System / Light / Dark`.
- **Window Resizing (`─` Minimize / `⤢` Maximize):** Available on panels across Overview, Holdings, Trading, Cash Flow, Spending, Retirement, and Fixed Assets to collapse a panel to its title bar or expand it to fill the workspace.
- **PNG Chart Snapshots (`📷` button):** Available on all **11 charts & diagrams** — exports a crisp, high-resolution PNG snapshot (with title, scope, period metadata, and Privacy Mode respected) directly to your Downloads folder.

### Clear Single Account (Fresh Re-Sync)
Need to wipe and re-pull just one broken or stale account without touching any other account?
1. Open **Sync Accounts → CSV / PDF & Watcher → Import Log & Vault Tools**.
2. Choose the target account in **Clear single account (keeps others)…** and click **Clear Account**.
3. Only that account's positions, transactions, orders, and balance history are cleared; the next SnapTrade/Plaid sync or CSV import populates it cleanly from scratch.

### Vault JSON vs Full Backup — Where Backups Are Saved
- **Export Vault JSON:** Exports portfolio data only (`vault.json` — **excludes** API keys/secrets; safe for sharing/archiving).
- **Export Full Backup (Data + Keys):** Exports `vault.json` **plus** `snaptrade_config.json`, `plaid_config.json`, `ai_config.json`, `wifi_sync_config.json`, `github_sync_config.json`, and `gdrive_sync_config.json` in one private JSON file for device migration or disaster recovery.
- **Where backups are saved:**
  - **Desktop App / Browser:** Saved by your browser to your default **Downloads** folder (e.g., `~/Downloads/mynetworth-full-backup-YYYY-MM-DD.json` or `mynetworth-vault-YYYY-MM-DD.json`).
  - **Android App:** Opens Android's native **Save As** picker (`ACTION_CREATE_DOCUMENT`), letting you choose `Downloads`, Google Drive, or any local folder.
- **Live Data Directory on Disk:**
  - **Desktop:** Inside your MyNetWorth repository folder (`vault.json`, `snaptrade_config.json`, `plaid_config.json`, `ai_config.json`, `wifi_sync_config.json`, `github_sync_config.json`, `gdrive_sync_config.json`, `backups/`, `statements_archive/`).
  - **Android:** Private app storage (`filesDir/mynetworth_data/`).

### Desktop Keyboard Shortcuts

| Key | Action |
|---|---|
| `1` – `5` | Switch to **Overview**, **Flow**, **Holdings**, **Trading**, **Cash Flow** |
| `6` – `9` | Switch to **Statements** (`6`), **Spending** (`7`), **Retirement** (`8`), **Assets** (`9`) |
| `I` | Open **Sync & Import Accounts** modal |
| `P` | Toggle **Privacy Mode** (mask all `$` amounts, quantities, account names & numbers) |
| `N` | Toggle **Hide Account Names** (switch between `Account Type ••••` and real account names) |
| `Esc` | Close open modals, popovers, or pinned Holdings Map pop-ups |

---

## 8. Troubleshooting & FAQ

**Q: I traded on Fidelity today and uploaded the Positions CSV — will the next auto-sync overwrite my holdings?**
- **No.** All accounts whose holdings or cash changed in the CSV stay protected across intraday, post-close, and holiday/weekend SnapTrade syncs (up to 4 days), even when market prices move or Akoya updates `brokerSyncedAt`. Once Fidelity's overnight batch settles your trades, SnapTrade resumes automatically.

**Q: Why is Fidelity "Today's Gain/Loss" in the CSV different from MyNetWorth's "Today's Change"?**
- Fidelity's CSV `Today's Gain/Loss` column only reflects currently open lots and ignores realized intraday P&L from positions you sold earlier in the day. MyNetWorth calculates account-level **Today's Change** against your prior trading day's closing balance so **Today's Change** always matches your real **Total Net Worth** change.

**Q: My Bank of America balance looks doubled after linking Plaid.**
- Make sure you are on the latest version (relaunch Desktop app or update Android APK) and run one sync. MyNetWorth deduplicates Bank of America accounts linked via both SnapTrade and Plaid by institution + last-4 digits and heals legacy duplicates automatically on load.

**Q: My Android APK upgrade failed or wiped my setup.**
- Android blocks in-place upgrades when an APK is signed with a different key (such as an ephemeral debug keystore). Ensure the 4 release signing secrets (`ANDROID_KEYSTORE_*`) are configured in GitHub Actions so every APK uses your persistent signing key. As an extra safeguard, save an **Export Full Backup (Data + Keys)** before any major migration.

**Q: On Linux/ChromeOS, the running desktop app shows a generic icon instead of the pinned MyNetWorth icon.**
- Re-run `python3 desktop/install_desktop_launcher.py`, close all MyNetWorth windows, and launch from the pinned launcher. The launcher sets `StartupWMClass=chrome-127.0.0.1__mynetworth-Default` matching the app's dedicated `/mynetworth` window class.

**Q: Where does the Next Trading Day Estimate get extended-hours and weekend/holiday quotes?**
- On weekday pre-market, after-hours, and overnight sessions, from the **CNBC Quote REST API** (`quote.cnbc.com`). During **weekends and US market holidays** (when NYSE/NASDAQ and CNBC extended sessions are closed), MyNetWorth automatically overlays live **Hyperliquid 24/7** public perpetual quotes (`api.hyperliquid.xyz/info`, no API key required) — covering direct HIP-3 `xyz:` stocks/ETFs plus implied spot & leveraged/inverse ETFs (such as `ETHD`, `TSLZ`, `BITU`, `VOO`, `QQQ`) measured from the exact 4:00 PM ET close candle of the last US trading day, while keeping CNBC's last after-hours quote for tickers not traded on Hyperliquid.

**Q: Clicking Save or Sync on Home Wi-Fi, GitHub, or Google Drive Sync does nothing or says "older version" / HTTP 404.**
- Your Desktop app or `serve_networth.py` process was started before the latest code update was pulled. Close all MyNetWorth windows completely and relaunch the Desktop app (or restart `serve_networth.py`) so the embedded Python backend loads the new sync routes.

**Q: Which Desktop ↔ Android sync method should I pick (Home Wi-Fi vs GitHub vs Google Drive)?**
- Pick **GitHub Sync** (Tab 5) for the fastest 30-second setup that works anywhere (Wi-Fi + cellular) with encrypted Git version history and zero OAuth app creation. Pick **Home Wi-Fi Sync** (Tab 4) if you want zero cloud accounts and strictly local LAN transfers. Pick **Google Drive Cloud Sync** (Tab 6) if you prefer storing your encrypted file inside your hidden Google Drive App Data folder.

**Q: What happens if I make different changes on Desktop and Android before they sync?**
- Neither device overwrites the other. All three sync methods run the exact same **conflict-free field-level merge** (merging transactions/orders/statements/AI reports by ID, per-key rules/overrides with delete tombstones, and highest-priority balance history per day), save a rolling `0600` pre-merge backup in `backups/`, and retry atomically on simultaneous pushes.

**Q: On a freshly installed Android app (which shows sample data), will enabling GitHub Sync mess up my real data saved on GitHub?**
- **No — triple protection:** (1) On a fresh install, sample/demo data (`isDemo: true`) and local defaults are ignored when pulling from GitHub and **zero** commits are pushed back to GitHub (and MyNetWorth refuses to upload sample data to an empty repo). (2) Background auto-sync stays paused after saving credentials until you complete your first explicit sync choice. (3) Click **Use GitHub Data (Override Local)** anytime on a new Android or Desktop install to perform a read-only pull that replaces 100% of local data, settings, and synced API keys directly from GitHub without touching GitHub.

**Q: Can GitHub Sync accidentally leak my financial data if I mistype a public repository name?**
- **No — double protection:** MyNetWorth verifies `private: true` via the GitHub API before every config save and refuses to upload to any public repository; and even inside your private repository, every byte is encrypted locally (`MNWENC1`) using your passphrase before upload.

**Q: I bought a Fidelity brokered CD (e.g., in an IRA or HSA) — why did Net Worth double-count it or jump across my historical chart?**
- Fidelity brokered CDs trigger two distinct brokerage/API quirks: (1) on settlement day, Akoya `/positions` can briefly list both the settled CD and the un-debited `FDIC99*` core cash sweeps, and (2) once the `BUY <CD>` and unmatched `SWEEP_OUT FDIC99*` transactions settle overnight, SnapTrade's backwards `/balanceHistory` walk can shift the preceding 365 days upward by `+CD_buy + FDIC_SWEEP_OUT`. MyNetWorth's dedicated `py/fidelity_cd.py` module and structural merge overwrite guard handle both automatically — simply relaunch the Desktop app (or update to the latest Android APK) to self-heal existing history on startup and prevent future shifts.

**Q: Why did my Net Worth curve previously show a negative dip or huge jump after a sync?**
- Par-100 brokered CDs (`pos_par100` unit mismatch) or reverse-split anchoring can distort raw broker history points. MyNetWorth includes built-in **Net Worth curve integrity protection** (automatically self-healing on startup/sync) and an automated regression test run on every code change to guard against negative or corrupted balance curves.

**Q: Why did Android show a different "Today's Change" from Desktop after yesterday's trades?**
- On Fidelity/Schwab, pre-settlement Akoya snapshots can lag behind yesterday's trades if only Desktop received a Positions CSV. MyNetWorth now calibrates pre-settlement Akoya positions and reconciles live quotes on load and after every sync/merge so both devices match — and enabling **Home Wi-Fi**, **GitHub**, or **Google Drive Sync** automatically carries Desktop's CSV overrides straight to Android.
