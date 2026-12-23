# MyNetWorth Android App

Native Kotlin `WebView` app (`com.mynetworth.app`, Android 8.0+ / API 26+) that packages the full offline-capable `networth_dashboard.html` wealth suite (English + 简体中文) into a standalone `.apk` with a mobile-first Android interface.

## Android-Specific Capabilities

- **Single shared codebase:** Bundles `networth_dashboard.html` via `WebViewAssetLoader` (`https://appassets.androidplatform.net/assets/networth_dashboard.html`), keeping 100% feature parity with desktop across all 9 views (Overview, Holdings, Spending, Accounts, Trading, Cash Flow, Wealth Flow, Fixed Assets, Retirement, Statements).
- **Mobile-first Android UI:**
  - Persistent 5-tab Material Bottom Navigation Bar (**Overview**, **Holdings**, **Spending**, **Accounts**, **More**) with live account badge and secondary-view indicator.
  - Hero Total Net Worth card + compact 2-column KPI grid on Overview, automatically hidden on secondary tabs for maximum vertical screen space.
  - Horizontally scrollable timeframe pills (`1M`–`ALL`), touch-scrubbing & tap-to-inspect crosshairs on every HTML5 Canvas chart, sticky ticker column on Positions Ledger, slide-over Accounts drawer, Material "More Views & Tools" bottom sheet, and compact landscape phone mode.
  - Native Android system Back gesture / button support (unwinds modals → sheets → drawer → subviews → Overview → exit) and subtle haptic feedback.
- **Large Vault Storage (No 5 MB WebView Limit):** Persists multi-megabyte `vault.json` files atomically to app-private internal storage (`filesDir/mynetworth_vault.json`, `allowBackup="false"` so financial data never leaves your phone).
- **Desktop Wi-Fi / LAN Sync:** Pull your latest SnapTrade & Plaid synced vault and Federal Reserve US Rank benchmarks straight from your computer over home Wi-Fi or Tailscale:
  1. On your computer, run:
     ```bash
     python3 serve_networth.py --host 0.0.0.0
     ```
  2. In the Android app, open **More → Desktop Server Sync (Wi-Fi / LAN)** (or **Sync Accounts → CSV / PDF & Watcher**), enter your computer's LAN address (e.g., `http://192.168.1.50:8780`), and tap **Pull Vault**.
  3. Cleartext `http://` is restricted strictly to private LAN/loopback/Tailscale addresses; public hosts require `https://`.
- **Native File Import & Export:** Multi-file CSV / `vault.json` import via Android's document picker (`ACTION_OPEN_DOCUMENT`) and JSON backup export via `ACTION_CREATE_DOCUMENT`.

## Building via GitHub Actions (Recommended)

Every push to `main` touching `src/`, `py/`, `android/`, or `networth_dashboard.html` (or manual trigger via **Actions → Build Android APK → Run workflow**) automatically:

1. Rebuilds `networth_dashboard.html` and runs `tests/test_python_suite.py`.
2. Syncs `networth_dashboard.html` into `android/app/src/main/assets/`.
3. Builds `MyNetWorth.apk` and uploads it as a workflow artifact (`MyNetWorth-Android-APK-v*`).

To install on an Android device, download the artifact zip, extract `MyNetWorth.apk`, and open it on your phone (enable **Install unknown apps** if prompted).

### Optional: Signed Release APKs

Add these four repository secrets in GitHub (**Settings → Secrets and variables → Actions**) to automatically build signed release APKs alongside debug builds:

- `ANDROID_KEYSTORE_BASE64`: Base64-encoded `.jks`/`.keystore` file (`base64 -w0 release.keystore`)
- `ANDROID_KEYSTORE_PASSWORD`: Keystore password
- `ANDROID_KEY_ALIAS`: Signing key alias
- `ANDROID_KEY_PASSWORD`: Key password

## Building Locally (Optional)

With Android SDK (API 35), JDK 17, and Gradle 8.11.1 installed:

```bash
python3 -m py.builder
python3 py/sync_android_assets.py
cd android
gradle assembleDebug
# APK output: android/app/build/outputs/apk/debug/app-debug.apk
```
