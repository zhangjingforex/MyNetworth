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
    if (moreDot) moreDot.hidden = !MOBILE_SECONDARY_VIEWS.has(v);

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
  }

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
