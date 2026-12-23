# MyNetWorth Standalone Android App

100% standalone native Android app (`com.mynetworth.app`, Android 8.0+ / API 26+, 64-bit `arm64-v8a` & `x86_64`) that embeds the full MyNetWorth Python 3.12 engine (via Chaquopy) and mobile-first HTML5 Canvas UI directly inside a single `.apk` — **zero desktop computer or external server required**.

## Fully Standalone On-Device Capabilities

- **Zero desktop dependency:** Runs the exact same MyNetWorth backend natively on your phone (`127.0.0.1` loopback inside the app process, `allowBackup="false"`, HTTPS-only for all external network requests):
  - **Direct SnapTrade OAuth Sync:** Configure your SnapTrade Personal API keys directly on your phone, connect Fidelity, Charles Schwab, Citi, Bank of America, and other institutions via official OAuth, and auto-sync on US market-open / market-closed schedules. Completing OAuth deep-links straight back into the app (`mynetworth://open`) and starts syncing automatically.
  - **Direct Plaid Trial OAuth Sync:** Link Bank of America checking, savings, and credit cards directly from your phone via Plaid Hosted Link, with automatic background completion detection and up to 24 months of Spending & Income transactions.
  - **Live Market Quotes (`Day Return %` / `Today's Profit`):** Fetches real-time Yahoo Finance quotes and reconciles ex-dividend prior closes directly on-device.
  - **Federal Reserve US Net Worth Rank:** Automatically pulls quarterly Federal Reserve DFA & triennial SCF updates directly from `federalreserve.gov`.
  - **Fixed Assets Online Valuation:** Estimates houses (US Census Geocoder + Zillow Research ZHVI) and vehicles (US DOT NHTSA vPIC VIN decoder & models) directly on-device.
  - **Native CSV, PDF & Vault Backup:** Import Fidelity CSVs, Empower CSVs (2018–present), Bank of America/Citi CSVs, and **Fidelity Consolidated Statement PDFs** (via bundled pure-Python `pypdf`) using Android's document picker (`ACTION_OPEN_DOCUMENT`), and export full `vault.json` backups via `ACTION_CREATE_DOCUMENT`.
  - **Unlimited Private Vault Storage:** Persists `vault.json` and `0600` API credentials atomically in Android app-private storage (`filesDir/mynetworth_data/`), with no 5 MB WebView `localStorage` cap.
- **Mobile-first Android UI (English + 简体中文):**
  - 5-tab Material Bottom Navigation Bar (**Overview**, **Holdings**, **Spending**, **Accounts**, **More**).
  - Hero Net Worth card + 2-column KPI grid on Overview, full-screen subviews, horizontally scrollable timeframe pills, touch-scrubbing crosshairs on every HTML5 Canvas chart, sticky ticker column on Positions Ledger, slide-over Accounts drawer, Material "More Views & Tools" bottom sheet, compact landscape mode, haptic ticks, and Android system Back navigation.

## Building via GitHub Actions (Recommended)

Every push to `main` touching `src/`, `py/`, `android/`, or `networth_dashboard.html` (or manual trigger via **Actions → Build Android APK → Run workflow**) automatically:

1. Rebuilds `networth_dashboard.html` and runs `tests/test_python_suite.py`.
2. Syncs `networth_dashboard.html` and `py/*.py` into `android/app/src/main/assets/` and `android/app/src/main/python/`.
3. Compiles the standalone `MyNetWorth.apk` (embedding Python 3.12 + `tzdata`, `certifi`, `pypdf`) and uploads it as a workflow artifact (`MyNetWorth-Android-APK-v*`).

To install on your Android phone, download the artifact zip, extract `MyNetWorth.apk`, and open it (enable **Install unknown apps** if prompted).

### Optional: Signed Release APKs

Add these four repository secrets in GitHub (**Settings → Secrets and variables → Actions**) to automatically build signed release APKs alongside debug builds:

- `ANDROID_KEYSTORE_BASE64`: Base64-encoded `.jks`/`.keystore` file (`base64 -w0 release.keystore`)
- `ANDROID_KEYSTORE_PASSWORD`: Keystore password
- `ANDROID_KEY_ALIAS`: Signing key alias
- `ANDROID_KEY_PASSWORD`: Signing key password

## Building Locally (Optional)

With Android SDK (API 35), JDK 17, Gradle 8.11.1, and Python 3.12 installed:

```bash
python3 -m py.builder
python3 py/sync_android_assets.py
cd android
CHAQUOPY_BUILD_PYTHON="$(which python3.12)" gradle assembleDebug
# APK output: android/app/build/outputs/apk/debug/app-debug.apk
```
