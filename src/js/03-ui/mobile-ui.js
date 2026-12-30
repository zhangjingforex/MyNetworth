  // --- Mobile & Standalone Android Navigation, Bottom Sheets, Back Handler & OAuth Resume ---
  const MOBILE_SECONDARY_VIEWS = new Set(["trading", "cashflow", "flow", "assets", "retirement", "statements"]);
  const MOBILE_TF_VIEWS = new Set(["overview", "trading", "cashflow", "spending"]);

  function isAndroidApp() {
    return Boolean((typeof window !== "undefined" && window.MyNetWorthAndroid) || APP.androidMode);
  }

  function isMobileViewport() {
    if (typeof window === "undefined") return false;
    return window.innerWidth <= 860 || (window.innerHeight <= 500 && window.innerWidth <= 960);
  }

  function androidHapticTick() {
    try {
      if (window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.vibrateTick === "function") {
        window.MyNetWorthAndroid.vibrateTick();
      }
    } catch (_) {}
  }

  function openMobileAccountsDrawer() {
    const rail = document.getElementById("side-rail");
    const bd = document.getElementById("mobile-drawer-backdrop");
    closeMobileMoreSheet();
    if (rail) rail.classList.add("mobile-open");
    if (bd) bd.hidden = false;
    syncMobileNavActive();
  }

  function closeMobileAccountsDrawer() {
    const rail = document.getElementById("side-rail");
    const bd = document.getElementById("mobile-drawer-backdrop");
    if (rail) rail.classList.remove("mobile-open");
    if (bd) bd.hidden = true;
    syncMobileNavActive();
  }

  function isMobileAccountsDrawerOpen() {
    const rail = document.getElementById("side-rail");
    return Boolean(rail && rail.classList.contains("mobile-open"));
  }

  function openMobileMoreSheet() {
    closeMobileAccountsDrawer();
    const sheet = document.getElementById("mobile-more-sheet");
    if (!sheet) return;
    sheet.hidden = false;
    syncMobileMoreSheetState();
    syncMobileNavActive();
    if (isZh()) translateDomTree(sheet);
  }

  function closeMobileMoreSheet() {
    const sheet = document.getElementById("mobile-more-sheet");
    if (sheet) sheet.hidden = true;
    syncMobileNavActive();
  }

  function isMobileMoreSheetOpen() {
    const sheet = document.getElementById("mobile-more-sheet");
    return Boolean(sheet && !sheet.hidden);
  }

  function syncMobileNavActive() {
    const drawerOpen = isMobileAccountsDrawerOpen();
    const moreOpen = isMobileMoreSheetOpen();
    const v = APP.activeView || "overview";

    document.body.classList.toggle("mobile-subview", v !== "overview");
    document.body.classList.toggle("mobile-hide-tf", !MOBILE_TF_VIEWS.has(v));
    if (isAndroidApp()) {
      document.body.classList.add("is-android-app");
    }

    document.querySelectorAll(".m-nav-item").forEach((btn) => {
      const target = btn.dataset.mnav;
      let isAct = false;
      if (drawerOpen) {
        isAct = target === "accounts";
      } else if (moreOpen) {
        isAct = target === "more";
      } else if (target === "more") {
        isAct = MOBILE_SECONDARY_VIEWS.has(v);
      } else {
        isAct = target === v;
      }
      btn.classList.toggle("active", isAct);
      if (isAct) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });

    const moreDot = document.getElementById("m-nav-more-dot");
    const hasAppUpd = Boolean(isAndroidApp() && APP.appUpdate && APP.appUpdate.updateAvailable);
    if (moreDot) moreDot.hidden = !(MOBILE_SECONDARY_VIEWS.has(v) || hasAppUpd);

    const badge = document.getElementById("m-nav-acct-badge");
    if (badge && APP.derived) {
      const cnt = (APP.derived.allAccounts || []).length;
      badge.hidden = cnt <= 0;
      badge.textContent = String(cnt);
    }

    const allBtn = document.getElementById("rail-mobile-all-btn");
    if (allBtn) {
      allBtn.hidden = !(APP.scope && APP.scope.kind !== "all");
    }

    document.querySelectorAll(".m-tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === APP.timeframe);
    });
  }

  function syncMobileMoreSheetState() {
    document.querySelectorAll(".m-view-tile").forEach((tile) => {
      tile.classList.toggle("active", tile.dataset.mview === APP.activeView);
    });

    const privPill = document.getElementById("m-quick-privacy");
    const privVal = document.getElementById("m-quick-privacy-val");
    if (privPill) privPill.classList.toggle("active", Boolean(APP.privacyMode));
    if (privVal) privVal.textContent = nwTr(APP.privacyMode ? "ON" : "OFF");

    const maskPill = document.getElementById("m-quick-mask-acct");
    const maskVal = document.getElementById("m-quick-mask-acct-val");
    if (maskPill) maskPill.classList.toggle("active", Boolean(APP.hideAccountNames));
    if (maskVal) maskVal.textContent = nwTr(APP.hideAccountNames ? "Hidden" : "Visible");

    const themeVal = document.getElementById("m-quick-theme-val");
    if (themeVal) {
      const t = APP.theme || "system";
      const lbl = t === "dark" ? "Dark" : (t === "light" ? "Light" : "System");
      themeVal.textContent = nwTr(lbl);
    }

    const langK = document.getElementById("m-quick-lang-k");
    const langV = document.getElementById("m-quick-lang-val");
    if (langK) langK.textContent = isZh() ? "语言" : "Language";
    if (langV) langV.textContent = isZh() ? "简体中文" : "English";

    renderAndroidUpdateUI();
  }

  const LS_DISMISSED_APK_CODE = "mynetworth.dismissedApkVerCode.v1";
  const LS_LAST_APK_CHECK_MS = "mynetworth.lastApkCheckMs.v1";
  const APK_AUTO_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;

  function _readDismissedApkCode() {
    try {
      return Number(localStorage.getItem(LS_DISMISSED_APK_CODE) || "0") || 0;
    } catch (_) {
      return 0;
    }
  }

  function _saveDismissedApkCode(code) {
    try {
      localStorage.setItem(LS_DISMISSED_APK_CODE, String(Number(code || 0)));
    } catch (_) {}
  }

  function _fmtMb(bytes) {
    const b = Number(bytes || 0);
    if (!Number.isFinite(b) || b <= 0) return "";
    return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  }

  function renderAndroidUpdateUI() {
    const androidOn = isAndroidApp();
    const banner = document.getElementById("android-update-banner");
    const card = document.getElementById("m-app-update-card");
    const upd = APP.appUpdate || null;
    const verInfo = typeof getInstalledAndroidVersionInfo === "function"
      ? getInstalledAndroidVersionInfo()
      : { versionCode: 0, versionName: "" };

    const moreDot = document.getElementById("m-nav-more-dot");
    if (moreDot) {
      const hasUpd = Boolean(androidOn && upd && upd.updateAvailable);
      moreDot.hidden = !(MOBILE_SECONDARY_VIEWS.has(APP.activeView || "overview") || hasUpd);
    }

    if (!androidOn) {
      if (banner) banner.hidden = true;
      if (card) card.hidden = true;
      return;
    }

    const curName = verInfo.versionName || (upd && upd.currentVersionName) || "1.0.0";
    const curCode = verInfo.versionCode || (upd && upd.currentVersionCode) || 0;
    const latestName = (upd && upd.latestVersionName) || "";
    const latestCode = Number((upd && upd.latestVersionCode) || 0);
    const avail = Boolean(upd && upd.updateAvailable);
    const checking = Boolean(upd && upd.checking);
    const downloading = Boolean(upd && upd.downloading);
    const pct = Math.max(0, Math.min(100, Number((upd && upd.downloadProgress) || 0)));
    const dlUrl = (upd && upd.downloadUrl) || "";
    const relUrl = (upd && upd.releaseUrl) || "https://github.com/zhangjingforex/MyNetworth/releases";
    const readyApk = Boolean(
      upd && upd.downloadedApkPath
      && (!latestCode || !upd.downloadedVersionCode || Number(upd.downloadedVersionCode) === latestCode)
    );

    // 1. Top Android Update Banner (shown only when a newer APK is detected and not dismissed)
    if (banner) {
      const dismissedCode = _readDismissedApkCode();
      const showBanner = avail && (latestCode <= 0 || dismissedCode !== latestCode);
      banner.hidden = !showBanner;
      if (showBanner) {
        const bBadge = document.getElementById("aub-badge");
        const bTitle = document.getElementById("aub-title");
        const bSub = document.getElementById("aub-sub");
        const bBtn = document.getElementById("aub-update-btn");
        if (bBadge) bBadge.textContent = isZh() ? "新版本" : "UPDATE";
        if (bTitle) {
          bTitle.textContent = isZh()
            ? `发现新版 Android APK：v${latestName}`
            : `New Android APK available: v${latestName}`;
        }
        if (bSub) {
          if (downloading) {
            bSub.textContent = isZh() ? `正在下载更新… ${pct}%` : `Downloading update… ${pct}%`;
          } else if (readyApk) {
            bSub.textContent = isZh() ? "已校验完成，点击立即安装升级" : "Verified & ready — tap Update to install";
          } else {
            const szTxt = upd && upd.apkSize ? ` • ${_fmtMb(upd.apkSize)}` : "";
            bSub.textContent = isZh()
              ? `当前 v${curName} → 新版 v${latestName}${szTxt}`
              : `Installed v${curName} → v${latestName}${szTxt}`;
          }
        }
        if (bBtn) {
          bBtn.disabled = downloading;
          bBtn.textContent = downloading
            ? `${pct}%`
            : (readyApk ? nwTr("Install") : nwTr("Update"));
        }
      }
    }

    // 2. Android App Update Card inside More bottom sheet
    if (!card) return;
    card.hidden = false;
    card.classList.toggle("has-update", avail);

    const curVerEl = document.getElementById("m-upd-cur-ver");
    const statePill = document.getElementById("m-upd-state-pill");
    const statusEl = document.getElementById("m-upd-status");
    const notesEl = document.getElementById("m-upd-notes");
    const progWrap = document.getElementById("m-upd-progress-wrap");
    const progFill = document.getElementById("m-upd-progress-fill");
    const progLbl = document.getElementById("m-upd-progress-lbl");
    const checkBtn = document.getElementById("m-upd-check-btn");
    const dlBtn = document.getElementById("m-upd-download-btn");
    const instBtn = document.getElementById("m-upd-install-btn");
    const cancelBtn = document.getElementById("m-upd-cancel-btn");
    const ghLink = document.getElementById("m-upd-github-link");

    if (curVerEl) {
      curVerEl.textContent = curCode > 0 ? `v${curName} (#${curCode})` : `v${curName}`;
    }
    if (ghLink) ghLink.href = relUrl;

    if (statePill) {
      statePill.className = "m-upd-state-pill";
      if (downloading) {
        statePill.classList.add("avail");
        statePill.textContent = isZh() ? `下载中 ${pct}%` : `Downloading ${pct}%`;
      } else if (checking) {
        statePill.textContent = nwTr("Checking…");
      } else if (upd && upd.lastError) {
        statePill.classList.add("err");
        statePill.textContent = nwTr("Error");
      } else if (readyApk && avail) {
        statePill.classList.add("ready");
        statePill.textContent = nwTr("Ready to Install");
      } else if (avail) {
        statePill.classList.add("avail");
        statePill.textContent = `v${latestName}`;
      } else if (upd && upd.lastCheckedAt) {
        statePill.textContent = nwTr("Up to Date");
      } else {
        statePill.textContent = "GitHub";
      }
    }

    if (statusEl) {
      if (downloading) {
        const dlMb = _fmtMb(upd && upd.downloadedBytes);
        const totMb = _fmtMb((upd && upd.totalBytes) || (upd && upd.apkSize));
        const byteStr = dlMb && totMb ? ` (${dlMb} / ${totMb})` : (dlMb ? ` (${dlMb})` : "");
        statusEl.textContent = isZh()
          ? `正在从 GitHub 下载 v${latestName}… ${pct}%${byteStr}`
          : `Downloading v${latestName} from GitHub… ${pct}%${byteStr}`;
      } else if (checking) {
        statusEl.textContent = nwTr("Checking GitHub for newer Android APK…");
      } else if (upd && upd.lastError) {
        statusEl.textContent = nwTr(upd.lastError);
      } else if (readyApk && avail) {
        statusEl.textContent = isZh()
          ? `APK v${latestName} 已下载并通过 SHA-256 校验，可原地无损升级。`
          : `APK v${latestName} downloaded & SHA-256 verified — ready to upgrade in place.`;
      } else if (avail) {
        const szTxt = upd && upd.apkSize ? ` (${_fmtMb(upd.apkSize)})` : "";
        if (dlUrl) {
          statusEl.textContent = isZh()
            ? `GitHub 上有新版 v${latestName}${szTxt}，支持一键下载并原地保留数据升级。`
            : `Newer build v${latestName}${szTxt} is available on GitHub — upgrades in place without losing data.`;
        } else {
          statusEl.textContent = isZh()
            ? `GitHub Actions 已构建新版 v${latestName}，请点击 GitHub ↗ 下载安装。`
            : `New CI build v${latestName} is on GitHub Actions — tap GitHub ↗ to download.`;
        }
      } else if (upd && upd.lastCheckedAt) {
        statusEl.textContent = isZh()
          ? `当前已是最新版本（v${curName}）。`
          : `You are on the latest version (v${curName}).`;
      } else {
        statusEl.textContent = nwTr("Check GitHub for newer Android APK builds.");
      }
    }

    if (notesEl) {
      const msg = (upd && upd.latestCommitMessage) || "";
      const sha = (upd && upd.latestCommit) || "";
      const pub = (upd && upd.publishedAt) ? String(upd.publishedAt).slice(0, 10) : "";
      const parts = [];
      if (sha) parts.push(sha);
      if (pub) parts.push(pub);
      if (msg) parts.push(msg);
      const line = parts.join(" • ");
      notesEl.hidden = !line;
      notesEl.textContent = line;
    }

    if (progWrap) {
      progWrap.hidden = !downloading;
      if (progFill) progFill.style.width = `${pct}%`;
      if (progLbl) progLbl.textContent = `${pct}%`;
    }

    if (checkBtn) {
      checkBtn.hidden = downloading;
      checkBtn.disabled = checking;
      checkBtn.textContent = checking ? nwTr("Checking…") : nwTr("Check for Updates");
    }
    if (dlBtn) {
      dlBtn.hidden = !(avail && dlUrl && !downloading && !readyApk);
      dlBtn.textContent = isZh()
        ? `下载并安装 v${latestName}`
        : `Download & Install v${latestName}`;
    }
    if (instBtn) {
      instBtn.hidden = !(readyApk && !downloading);
      instBtn.textContent = isZh()
        ? `立即安装 v${(upd && upd.downloadedVersionName) || latestName}`
        : `Install v${(upd && upd.downloadedVersionName) || latestName}`;
    }
    if (cancelBtn) {
      cancelBtn.hidden = !downloading;
      cancelBtn.textContent = nwTr("Cancel");
    }
  }

  function maybeAutoCheckAndroidUpdate() {
    if (!isAndroidApp() || !APP.serverMode || typeof checkAndroidAppUpdate !== "function") return;
    let lastMs = 0;
    try {
      lastMs = Number(localStorage.getItem(LS_LAST_APK_CHECK_MS) || "0") || 0;
    } catch (_) {}
    if (Date.now() - lastMs < APK_AUTO_CHECK_INTERVAL_MS) return;
    try {
      localStorage.setItem(LS_LAST_APK_CHECK_MS, String(Date.now()));
    } catch (_) {}
    checkAndroidAppUpdate({ silent: true, asyncMode: true }).catch(() => {});
  }

  window.__mnwOnInstallPermissionResult = function (granted) {
    if (granted) {
      showToast(nwTr("Install permission granted — launching Android installer…"), "ok", 3600);
    } else {
      showToast(nwTr("Install permission not enabled. Tap Install APK again after enabling it in Settings."), "info", 4800);
    }
    renderAndroidUpdateUI();
  };

  // Called by MainActivity.onResume / onNewIntent (e.g. returning from SnapTrade/Plaid/Google Drive OAuth browser)
  let lastResumeCloudSyncMs = 0;
  window.__mnwOnResume = function (source) {
    if (!APP.serverMode) return;
    if (source === "snaptrade" && APP.snaptrade && APP.snaptrade.registered) {
      if (!APP.snaptrade.syncing && typeof runSnapTradeSyncUI === "function") {
        runSnapTradeSyncUI();
      } else if (typeof scheduleFastPoll === "function") {
        scheduleFastPoll(800);
      }
      return;
    }
    if (source === "gdrive") {
      if (typeof pollServerOnce === "function") pollServerOnce();
      if (typeof scheduleFastPoll === "function") scheduleFastPoll(800);
      return;
    }
    if (typeof pollServerOnce === "function") {
      pollServerOnce();
    }
    if (
      source === "resume"
      && (Date.now() - lastResumeCloudSyncMs > 60000)
    ) {
      let triggered = false;
      if (APP.wifiSync && APP.wifiSync.peerReady && !APP.wifiSync.syncing && typeof syncWifiPeerNow === "function") {
        syncWifiPeerNow().catch(() => {});
        triggered = true;
      }
      if (APP.githubSync && APP.githubSync.ready && !APP.githubSync.syncing && typeof syncGitHubNow === "function") {
        syncGitHubNow(false).catch(() => {});
        triggered = true;
      }
      if (APP.gdrive && APP.gdrive.ready && !APP.gdrive.syncing && typeof syncGDriveNow === "function") {
        syncGDriveNow(false).catch(() => {});
        triggered = true;
      }
      if (triggered) lastResumeCloudSyncMs = Date.now();
    }
    if (source === "resume") {
      maybeAutoCheckAndroidUpdate();
    }
  };

  // Android system Back button / gesture stack unwinding
  window.__mnwHandleBack = function () {
    const openModalEl = document.querySelector(".modal-backdrop:not([hidden])");
    if (openModalEl) {
      openModalEl.hidden = true;
      return true;
    }
    const acctPop = document.getElementById("acct-pop");
    if (acctPop && !acctPop.hidden) {
      acctPop.hidden = true;
      const pBtn = document.getElementById("acct-picker-btn");
      if (pBtn) pBtn.setAttribute("aria-expanded", "false");
      return true;
    }
    if (isMobileMoreSheetOpen()) {
      closeMobileMoreSheet();
      return true;
    }
    if (isMobileAccountsDrawerOpen()) {
      closeMobileAccountsDrawer();
      return true;
    }
    if (APP.activeView && APP.activeView !== "overview") {
      setView("overview");
      const mainCol = document.getElementById("main-col");
      if (mainCol) mainCol.scrollTop = 0;
      syncMobileNavActive();
      return true;
    }
    return false;
  };

  function syncMobileChrome() {
    syncMobileNavActive();
    renderAndroidUpdateUI();
    if (isMobileMoreSheetOpen()) syncMobileMoreSheetState();
  }

  function initMobileUI() {
    if (isAndroidApp()) {
      document.body.classList.add("is-android-app");
    }

    // 5-Tab Bottom Navigation
    document.querySelectorAll(".m-nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        androidHapticTick();
        const target = btn.dataset.mnav;
        if (target === "accounts") {
          if (isMobileAccountsDrawerOpen()) closeMobileAccountsDrawer();
          else openMobileAccountsDrawer();
          return;
        }
        if (target === "more") {
          if (isMobileMoreSheetOpen()) closeMobileMoreSheet();
          else openMobileMoreSheet();
          return;
        }
        closeMobileAccountsDrawer();
        closeMobileMoreSheet();
        setView(target);
        const mainCol = document.getElementById("main-col");
        if (mainCol) mainCol.scrollTop = 0;
        syncMobileNavActive();
      });
    });

    // Mobile Timeframe Strip (bidirectional sync with desktop #tf-group)
    document.querySelectorAll(".m-tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        androidHapticTick();
        const tf = btn.dataset.tf;
        if (!tf) return;
        APP.timeframe = tf;
        document.querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b.dataset.tf === tf));
        document.querySelectorAll(".m-tf-btn").forEach((b) => b.classList.toggle("active", b.dataset.tf === tf));
        scheduleSettingsSave();
        notify("timeframe");
      });
    });

    // Mobile Accounts Drawer backdrop, close button, "All Accounts" reset & auto-close on selection
    const drawerBd = document.getElementById("mobile-drawer-backdrop");
    const drawerClose = document.getElementById("rail-mobile-close-btn");
    const drawerAllBtn = document.getElementById("rail-mobile-all-btn");
    const railList = document.getElementById("rail-accounts-list");

    if (drawerBd) drawerBd.addEventListener("click", closeMobileAccountsDrawer);
    if (drawerClose) drawerClose.addEventListener("click", closeMobileAccountsDrawer);
    if (drawerAllBtn) {
      drawerAllBtn.addEventListener("click", () => {
        androidHapticTick();
        setScope("all", "all", "All Accounts");
        closeMobileAccountsDrawer();
      });
    }
    if (railList) {
      railList.addEventListener("click", (e) => {
        if (!isMobileViewport() || !isMobileAccountsDrawerOpen()) return;
        if (e.target.closest(".rail-acct-clear-btn") || e.target.closest(".link-btn")) return;
        if (e.target.closest(".rail-acct-card") || e.target.closest(".rail-group-hdr.clickable")) {
          androidHapticTick();
          setTimeout(() => closeMobileAccountsDrawer(), 90);
        }
      });
    }

    // Mobile "More Views & Tools" Bottom Sheet
    const moreSheet = document.getElementById("mobile-more-sheet");
    const moreClose = document.getElementById("mobile-more-close");
    if (moreClose) moreClose.addEventListener("click", closeMobileMoreSheet);
    if (moreSheet) {
      moreSheet.addEventListener("click", (e) => {
        if (e.target === moreSheet) closeMobileMoreSheet();
      });
    }

    document.querySelectorAll(".m-view-tile").forEach((tile) => {
      tile.addEventListener("click", () => {
        androidHapticTick();
        const v = tile.dataset.mview;
        closeMobileMoreSheet();
        setView(v);
        const mainCol = document.getElementById("main-col");
        if (mainCol) mainCol.scrollTop = 0;
        syncMobileNavActive();
      });
    });

    const qPriv = document.getElementById("m-quick-privacy");
    if (qPriv) {
      qPriv.addEventListener("click", () => {
        androidHapticTick();
        applyPrivacy(!APP.privacyMode);
        scheduleSettingsSave();
        notify("privacy");
        syncMobileMoreSheetState();
      });
    }

    const qMaskAcct = document.getElementById("m-quick-mask-acct");
    if (qMaskAcct) {
      qMaskAcct.addEventListener("click", () => {
        androidHapticTick();
        applyHideAccountNames(!APP.hideAccountNames);
        scheduleSettingsSave();
        notify("mask-acct");
        syncMobileMoreSheetState();
        showToast(nwTr(APP.hideAccountNames ? "Account names hidden (Account Type ••••)" : "Showing real account names"), "info", 1800);
      });
    }

    const qTheme = document.getElementById("m-quick-theme");
    if (qTheme) {
      qTheme.addEventListener("click", () => {
        androidHapticTick();
        const order = ["system", "light", "dark"];
        const next = order[(order.indexOf(APP.theme) + 1) % order.length];
        applyTheme(next);
        scheduleSettingsSave();
        syncMobileMoreSheetState();
        showToast(nwTr(`Theme: ${next.charAt(0).toUpperCase() + next.slice(1)}`), "info", 1800);
      });
    }

    const qLang = document.getElementById("m-quick-lang");
    if (qLang) {
      qLang.addEventListener("click", () => {
        androidHapticTick();
        const next = APP.lang === "zh" ? "en" : "zh";
        applyLang(next);
        scheduleSettingsSave();
        syncMobileMoreSheetState();
        showToast(next === "zh" ? "已切换为简体中文" : "Switched to English", "info", 1800);
      });
    }

    const qSync = document.getElementById("m-quick-sync");
    if (qSync) {
      qSync.addEventListener("click", () => {
        androidHapticTick();
        closeMobileMoreSheet();
        openModal("sync-modal");
      });
    }

    // Android In-App GitHub APK Update Banner & More Sheet Controls
    const aubUpdateBtn = document.getElementById("aub-update-btn");
    if (aubUpdateBtn) {
      aubUpdateBtn.addEventListener("click", () => {
        androidHapticTick();
        const upd = APP.appUpdate || {};
        if (upd.downloadedApkPath && typeof triggerAndroidApkInstall === "function") {
          triggerAndroidApkInstall(upd.downloadedApkPath);
          return;
        }
        openMobileMoreSheet();
        if (upd.downloadUrl && !upd.downloading && typeof downloadAndroidAppUpdate === "function") {
          downloadAndroidAppUpdate({ autoInstall: true }).catch((err) => {
            showToast(`APK download failed: ${(err && err.message) || err}`, "err", 5200);
          });
        }
      });
    }

    const aubDismissBtn = document.getElementById("aub-dismiss-btn");
    if (aubDismissBtn) {
      aubDismissBtn.addEventListener("click", () => {
        const code = Number((APP.appUpdate && APP.appUpdate.latestVersionCode) || 0);
        if (code > 0) _saveDismissedApkCode(code);
        const banner = document.getElementById("android-update-banner");
        if (banner) banner.hidden = true;
      });
    }

    const updCheckBtn = document.getElementById("m-upd-check-btn");
    if (updCheckBtn) {
      updCheckBtn.addEventListener("click", () => {
        androidHapticTick();
        if (typeof checkAndroidAppUpdate !== "function") return;
        try { localStorage.setItem(LS_LAST_APK_CHECK_MS, String(Date.now())); } catch (_) {}
        checkAndroidAppUpdate({ silent: false, asyncMode: true }).catch((err) => {
          showToast(`Update check failed: ${(err && err.message) || err}`, "err", 5200);
        });
      });
    }

    const updDlBtn = document.getElementById("m-upd-download-btn");
    if (updDlBtn) {
      updDlBtn.addEventListener("click", () => {
        androidHapticTick();
        if (typeof downloadAndroidAppUpdate !== "function") return;
        downloadAndroidAppUpdate({ autoInstall: true }).catch((err) => {
          showToast(`APK download failed: ${(err && err.message) || err}`, "err", 5200);
        });
      });
    }

    const updInstBtn = document.getElementById("m-upd-install-btn");
    if (updInstBtn) {
      updInstBtn.addEventListener("click", () => {
        androidHapticTick();
        if (typeof triggerAndroidApkInstall !== "function") return;
        triggerAndroidApkInstall(APP.appUpdate && APP.appUpdate.downloadedApkPath);
      });
    }

    const updCancelBtn = document.getElementById("m-upd-cancel-btn");
    if (updCancelBtn) {
      updCancelBtn.addEventListener("click", () => {
        androidHapticTick();
        if (typeof cancelAndroidAppUpdateDownload === "function") {
          cancelAndroidAppUpdateDownload().catch(() => {});
        }
      });
    }

    // Delayed silent auto-check on Android app launch (throttled to every 6 hours)
    setTimeout(() => {
      if (isAndroidApp() && APP.serverMode) {
        renderAndroidUpdateUI();
        maybeAutoCheckAndroidUpdate();
      }
    }, 1800);

    // Redraw active canvas cleanly after mobile orientation / viewport resize
    let resizeTimer = null;
    window.addEventListener("resize", () => {
      if (!isMobileViewport() && isMobileAccountsDrawerOpen()) {
        closeMobileAccountsDrawer();
      }
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        resizeTimer = null;
        if (typeof scheduleActiveCanvasRedraw === "function") scheduleActiveCanvasRedraw();
      }, 120);
    });

    syncMobileNavActive();
  }
