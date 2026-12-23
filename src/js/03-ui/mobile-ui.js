  // --- Mobile & Native Android Navigation, Bottom Sheets, Back Handler & Desktop LAN Sync ---
  const LAN_URL_STORAGE_KEY = "mynetworth_lan_server_url_v1";
  const MOBILE_SECONDARY_VIEWS = new Set(["trading", "cashflow", "flow", "assets", "retirement", "statements"]);
  const MOBILE_TF_VIEWS = new Set(["overview", "trading", "cashflow", "spending"]);

  let mobileLanPulling = false;

  function isAndroidApp() {
    return Boolean(typeof window !== "undefined" && window.MyNetWorthAndroid);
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

  function readSavedLanUrl() {
    try {
      return (localStorage.getItem(LAN_URL_STORAGE_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function writeSavedLanUrl(url) {
    try {
      if (url) localStorage.setItem(LAN_URL_STORAGE_KEY, url);
      else localStorage.removeItem(LAN_URL_STORAGE_KEY);
    } catch (_) {}
  }

  function normalizeLanUrl(raw) {
    let s = String(raw || "").trim();
    if (!s) return "";
    if (!/^https?:\/\//i.test(s)) {
      s = `http://${s}`;
    }
    try {
      const u = new URL(s);
      if (!u.port && u.protocol === "http:") {
        u.port = "8780";
      }
      return `${u.protocol}//${u.host}`;
    } catch (_) {
      return s.replace(/\/+$/, "");
    }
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

    const lanCard = document.getElementById("mobile-lan-card");
    if (lanCard) {
      // Hide LAN pull card when already directly connected to the desktop HTTP server
      lanCard.hidden = Boolean(APP.serverMode && !isAndroidApp());
    }
  }

  function setLanSyncUiStatus(state, message) {
    const mobileStatus = document.getElementById("mobile-lan-status");
    const modalPill = document.getElementById("modal-lan-pill");
    const modalFb = document.getElementById("modal-lan-feedback");
    const btns = [
      document.getElementById("mobile-lan-pull-btn"),
      document.getElementById("modal-lan-pull-btn"),
    ].filter(Boolean);

    btns.forEach((b) => {
      b.disabled = state === "busy";
      b.textContent = nwTr(state === "busy" ? "Pulling…" : "Pull Vault");
    });

    if (mobileStatus) {
      mobileStatus.classList.remove("ok", "err");
      if (state === "ok") {
        mobileStatus.classList.add("ok");
        mobileStatus.textContent = nwTr("Synced");
      } else if (state === "err") {
        mobileStatus.classList.add("err");
        mobileStatus.textContent = nwTr("Error");
      } else if (state === "busy") {
        mobileStatus.textContent = nwTr("Pulling…");
      } else {
        mobileStatus.textContent = nwTr("Local");
      }
    }

    if (modalPill) {
      modalPill.classList.remove("active", "busy");
      if (state === "ok") {
        modalPill.classList.add("active");
        modalPill.textContent = nwTr("Synced");
      } else if (state === "busy") {
        modalPill.classList.add("busy");
        modalPill.textContent = nwTr("Pulling…");
      } else {
        modalPill.textContent = "Android";
      }
    }

    if (modalFb) {
      if (message) {
        modalFb.hidden = false;
        modalFb.className = `import-feedback ${state === "err" ? "err" : "ok"}`;
        modalFb.textContent = nwTr(message);
      } else {
        modalFb.hidden = true;
      }
    }
  }

  function applyPulledVaultPayload(pulledVault, pulledFed) {
    const prevLang = APP.lang || "en";
    const prevTheme = APP.theme || "system";
    const prevPriv = Boolean(APP.privacyMode);
    const base = createEmptyVault();
    Object.assign(base, pulledVault);
    base.settings = Object.assign(
      {},
      base.settings || {},
      pulledVault.settings || {},
      { language: prevLang, theme: prevTheme, privacyMode: prevPriv }
    );
    APP.vault = base;
    if (typeof base.settings.includeFixedAssetsInNetWorth === "boolean") {
      APP.includeFixedAssets = base.settings.includeFixedAssetsInNetWorth;
      const gfaChk = document.getElementById("fa-global-include-chk");
      if (gfaChk) gfaChk.checked = APP.includeFixedAssets;
    }
    if (pulledFed && typeof pulledFed === "object") {
      APP.fedBenchmarks = pulledFed;
      APP.fedRev = pulledFed.rev || APP.fedRev;
    }
    saveLocalStorageVault(APP.vault);
    APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    notify("server-sync");
    if (typeof renderSyncModalState === "function") renderSyncModalState();
  }

  async function pullVaultFromDesktopServer(rawInputUrl) {
    if (mobileLanPulling) return;
    const url = normalizeLanUrl(rawInputUrl);
    if (!url) {
      showToast(nwTr("Enter your desktop server URL (e.g. http://192.168.1.50:8780)"), "err", 4200);
      return;
    }
    writeSavedLanUrl(url);
    const mIn = document.getElementById("mobile-lan-url");
    const sIn = document.getElementById("modal-lan-url");
    if (mIn && mIn.value !== url) mIn.value = url;
    if (sIn && sIn.value !== url) sIn.value = url;

    mobileLanPulling = true;
    setLanSyncUiStatus("busy", `Connecting to ${url}…`);

    // Native Android path: CORS-free background HTTP in Kotlin + atomic private-file persistence
    if (isAndroidApp() && typeof window.MyNetWorthAndroid.fetchServerVault === "function") {
      try {
        window.MyNetWorthAndroid.fetchServerVault(url);
      } catch (err) {
        mobileLanPulling = false;
        const msg = err && err.message ? err.message : String(err);
        setLanSyncUiStatus("err", msg);
        showToast(msg, "err", 4800);
      }
      return;
    }

    // Browser fallback (e.g. mobile web or local testing)
    try {
      const resp = await fetch(`${url}/api/vault`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status} from ${url}`);
      const data = await resp.json();
      if (!data || !data.vault || typeof data.vault !== "object") {
        throw new Error("Server returned an unexpected vault payload.");
      }
      let fed = null;
      try {
        const fResp = await fetch(`${url}/api/fed/benchmarks`);
        if (fResp.ok) {
          const fData = await fResp.json();
          if (fData && fData.ok && fData.fedBenchmarks) fed = fData.fedBenchmarks;
        }
      } catch (_) {}
      applyPulledVaultPayload(data.vault, fed);
      const accts = Object.keys(APP.vault.accounts || {}).length;
      const msg = `Pulled ${accts} account(s) from ${url}`;
      setLanSyncUiStatus("ok", msg);
      showToast(nwTr(msg), "ok", 4200);
    } catch (err) {
      const msg = `Could not reach ${url}: ${(err && err.message) || err}`;
      setLanSyncUiStatus("err", msg);
      showToast(nwTr(msg), "err", 5200);
    } finally {
      mobileLanPulling = false;
    }
  }

  // Native Kotlin callback once background LAN fetch finishes
  window.__mnwOnServerVault = function (ok, detailMsg) {
    mobileLanPulling = false;
    if (!ok) {
      const msg = String(detailMsg || "Could not pull vault from desktop server.");
      setLanSyncUiStatus("err", msg);
      showToast(nwTr(msg), "err", 5200);
      return;
    }
    try {
      const rawVault = window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.loadVault === "function"
        ? window.MyNetWorthAndroid.loadVault()
        : "";
      if (!rawVault) throw new Error("Saved vault file was empty.");
      const parsedVault = JSON.parse(rawVault);
      let parsedFed = null;
      if (window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.loadFedBenchmarks === "function") {
        const rawFed = window.MyNetWorthAndroid.loadFedBenchmarks();
        if (rawFed) {
          try { parsedFed = JSON.parse(rawFed); } catch (_) {}
        }
      }
      applyPulledVaultPayload(parsedVault, parsedFed);
      const accts = Object.keys(APP.vault.accounts || {}).length;
      const pos = (APP.vault.positions || []).length;
      const msg = detailMsg || `Synced ${accts} account(s) & ${pos} holding(s) from desktop`;
      setLanSyncUiStatus("ok", msg);
      showToast(nwTr(msg), "ok", 4200);
      if (isMobileMoreSheetOpen()) closeMobileMoreSheet();
    } catch (err) {
      const msg = (err && err.message) || String(err);
      setLanSyncUiStatus("err", msg);
      showToast(nwTr(msg), "err", 5200);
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
      const lanSec = document.getElementById("android-lan-sync-section");
      if (lanSec) lanSec.hidden = false;
    }

    const savedUrl = readSavedLanUrl();
    const mLanIn = document.getElementById("mobile-lan-url");
    const sLanIn = document.getElementById("modal-lan-url");
    if (mLanIn && savedUrl) mLanIn.value = savedUrl;
    if (sLanIn && savedUrl) sLanIn.value = savedUrl;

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

    // Desktop Server LAN Sync buttons (More sheet & Sync Modal)
    const mPullBtn = document.getElementById("mobile-lan-pull-btn");
    const sPullBtn = document.getElementById("modal-lan-pull-btn");
    if (mPullBtn && mLanIn) {
      mPullBtn.addEventListener("click", () => {
        androidHapticTick();
        pullVaultFromDesktopServer(mLanIn.value);
      });
    }
    if (sPullBtn && sLanIn) {
      sPullBtn.addEventListener("click", () => {
        androidHapticTick();
        pullVaultFromDesktopServer(sLanIn.value);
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
