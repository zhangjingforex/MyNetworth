  // --- Dual-Mode Persistence (Local Loopback Server + Standalone file:// localStorage) ---
  const LS_VAULT_KEY = "mynetworth.vault.v1";
  let saveTimer = null;
  let pollTimer = null;

  function readServerBoot() {
    const node = document.getElementById("nw-server-boot");
    if (!node) return null;
    try {
      return JSON.parse(node.textContent || "null");
    } catch (_) {
      return null;
    }
  }

  function loadLocalStorageVault() {
    try {
      const raw = localStorage.getItem(LS_VAULT_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && parsed.accounts) {
        const base = createEmptyVault();
        Object.assign(base, parsed);
        base.settings = Object.assign(base.settings, parsed.settings || {});
        return base;
      }
    } catch (_) {}
    return null;
  }

  function saveLocalStorageVault(vault) {
    try {
      localStorage.setItem(LS_VAULT_KEY, JSON.stringify(vault));
      return true;
    } catch (err) {
      console.warn("[MyNetWorth] localStorage quota warning:", err);
      return false;
    }
  }

  function persistVault({ replaceFull = false, settingsOnly = false } = {}) {
    APP.vault.settings = Object.assign({}, APP.vault.settings, {
      privacyMode: APP.privacyMode,
      hideAccountNames: APP.hideAccountNames,
      theme: APP.theme,
      language: APP.lang || "en",
      defaultTimeframe: APP.timeframe,
      chartMode: APP.nwMode,
      chartScale: APP.nwScale,
      flowMode: APP.flowMode,
      railGroupBy: APP.railGroupBy,
      rankAgeGroup: APP.rankAgeGroup,
      rankBasis: APP.rankBasis,
      retirementPlan: APP.retirementPlanCustomized ? APP.retirementPlan : null,
      includeFixedAssetsInNetWorth: APP.includeFixedAssets,
      spendingAccountSelection: APP.spendAcctSelection || {},
      spendingInstitutionFilter: APP.spendInstFilter || "",
      spendingCategoryOverrides: APP.spendCategoryOverrides || {},
      spendingCategoryRules: APP.spendCategoryRules || [],
      spendingAnomalyStatuses: APP.spendAnomalyStatuses || {},
      spendingTrustedMerchants: APP.spendTrustedMerchants || {},
      holdingClassOverrides: APP.holdingClassOverrides || {},
      extQuoteAutoSyncMinutes: Number.isFinite(Number(APP.extQuoteAutoSyncMinutes)) ? Number(APP.extQuoteAutoSyncMinutes) : 5,
      nwPeriodMode: APP.nwPeriodMode || "GLOBAL",
      nwDateStart: APP.nwDateStart || "",
      nwDateEnd: APP.nwDateEnd || "",
      nwAccountIds: Array.isArray(APP.nwAccountIds) ? APP.nwAccountIds.slice() : null,
    });
    if (!APP.serverMode) {
      saveLocalStorageVault(APP.vault);
      return Promise.resolve();
    }
    // Never write in-memory demo/sample balanceHistory or statements onto an empty disk vault
    const effectiveSettingsOnly = settingsOnly || (Boolean(APP.vault && APP.vault.isDemo) && !replaceFull);
    const payload = replaceFull
      ? { replaceFull: true, vault: APP.vault }
      : (effectiveSettingsOnly
          ? { settingsOnly: true, settings: APP.vault.settings }
          : {
              settings: APP.vault.settings,
              balanceHistory: APP.vault.balanceHistory,
              statements: APP.vault.statements,
            });
    return fetch("/api/vault", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then((r) => r.json())
      .then((res) => {
        if (res && res.ok && res.rev) {
          APP.serverRev = res.rev;
        }
      })
      .catch((err) => console.warn("[MyNetWorth] server save error:", err));
  }

  function scheduleSettingsSave() {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      saveTimer = null;
      persistVault({ replaceFull: false, settingsOnly: true });
    }, 350);
  }

  function arrayBufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    const chunk = 0x8000;
    let bin = "";
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  function formatImportSummaryLine(summary) {
    if (!summary) return "";
    const parts = [`+${(summary.added || 0).toLocaleString("en-US")}`];
    if (summary.accountsLinked) parts.push(`${summary.accountsLinked} accts linked`);
    if (summary.crossSourceDedup) parts.push(`${summary.crossSourceDedup.toLocaleString("en-US")} overlap deduped`);
    else if (summary.skippedDup) parts.push(`${summary.skippedDup.toLocaleString("en-US")} dup skipped`);
    return `${summary.filename} (${summary.kind}): ${parts.join(", ")}`;
  }

  function setClientImportStatus(patch) {
    APP.importStatus = Object.assign({
      importing: false,
      fileIndex: 1,
      totalFiles: 1,
      queuedFiles: 0,
      filename: "",
      message: "",
      rowsDone: 0,
      rowsTotal: 0,
      percent: 0,
      lastSummaries: [],
      lastErrors: [],
    }, APP.importStatus || {}, patch || {});
    if (typeof renderHeaderAndStatus === "function") renderHeaderAndStatus();
    if (typeof renderSyncModalState === "function") renderSyncModalState();
  }

  function nextPaintTick() {
    return new Promise((resolve) => setTimeout(resolve, 16));
  }

  async function importFileUniversal(file, { fileIndex = 1, totalFiles = 1 } = {}) {
    const filename = file.name || "upload.csv";
    const isPdf = filename.toLowerCase().endsWith(".pdf") || file.type === "application/pdf";

    if (APP.serverMode) {
      setClientImportStatus({
        importing: true,
        fileIndex,
        totalFiles,
        filename,
        message: `Uploading ${filename} to local server...`,
        percent: 5,
      });
      // Non-blocking background import (?async=1 -> HTTP 202 Accepted) matching SnapTrade sync!
      const resp = await fetch("/api/import?async=1", {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Filename": encodeURIComponent(filename),
        },
        body: file,
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) {
        setClientImportStatus({ importing: false, lastErrors: [res.error || `Failed to import ${filename}`] });
        throw new Error(res.error || `Failed to import ${filename}`);
      }
      if (res.importStatus) APP.importStatus = res.importStatus;
      if (res.vault) {
        APP.vault = res.vault;
        APP.serverRev = res.rev || APP.serverRev;
        APP.watcher = res.watcher || APP.watcher;
        notify("import");
        return res.summary;
      }
      wasImporting = true;
      if (typeof renderHeaderAndStatus === "function") renderHeaderAndStatus();
      if (typeof renderSyncModalState === "function") renderSyncModalState();
      scheduleFastPoll(250);
      return { async: true, filename, importStatus: res.importStatus };
    }

    // Standalone file:// mode (staged progress updates yielding to paint loop)
    if (isPdf) {
      throw new Error(
        `PDF Statement parsing requires pdftotext via the local server. Run "python3 serve_networth.py --open" and drop "${filename}" there (or enter the monthly totals manually in the Statements tab).`
      );
    }
    const basePct = ((fileIndex - 1) / Math.max(1, totalFiles)) * 100;
    const scalePct = (p) => Math.min(99, Math.round(basePct + (p / Math.max(1, totalFiles))));
    setClientImportStatus({ importing: true, fileIndex, totalFiles, filename, message: `Reading ${filename}...`, percent: scalePct(15), lastErrors: [] });
    await nextPaintTick();
    const text = await file.text();

    setClientImportStatus({ importing: true, fileIndex, totalFiles, filename, message: `Parsing ${filename}...`, percent: scalePct(55) });
    await nextPaintTick();
    const parsed = parseFidelityCsvClient(filename, text);

    setClientImportStatus({ importing: true, fileIndex, totalFiles, filename, message: `Linking accounts & deduplicating ${filename}...`, percent: scalePct(85) });
    await nextPaintTick();
    const summary = mergeParsedIntoVaultClient(APP.vault, parsed);
    const saved = saveLocalStorageVault(APP.vault);
    if (!saved) {
      summary.quotaWarning = true;
      showToast("Large CSV loaded into session (>5 MB browser storage limit). Run serve_networth.py to persist to disk.", "info", 6500);
    }
    const done = fileIndex >= totalFiles;
    setClientImportStatus({
      importing: !done,
      fileIndex,
      totalFiles,
      filename,
      message: done ? formatImportSummaryLine(summary) : `Finished ${filename}`,
      percent: done ? 100 : scalePct(99),
      lastSummaries: [...(APP.importStatus?.lastSummaries || []), summary],
      lastErrors: [],
    });
    notify("import");
    return summary;
  }

  async function triggerWatcherScan(force = false) {
    if (!APP.serverMode) return null;
    const resp = await fetch("/api/watch/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force }),
    });
    const res = await resp.json();
    if (res && res.ok) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      APP.watcher = res.watcher || APP.watcher;
      notify("watcher-scan");
      return res.scan;
    }
    throw new Error((res && res.error) || "Folder scan failed");
  }

  async function updateWatcherConfig(watchDownloads) {
    if (!APP.serverMode) return null;
    const resp = await fetch("/api/watch/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ watchDownloads: Boolean(watchDownloads) }),
    });
    const res = await resp.json();
    if (res && res.ok) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      APP.watcher = res.watcher || APP.watcher;
      notify("watcher-config");
      return res.watcher;
    }
    throw new Error((res && res.error) || "Failed to update watcher config");
  }

  async function resetVaultAll() {
    if (APP.serverMode) {
      const resp = await fetch("/api/reset", { method: "POST" });
      const res = await resp.json();
      if (res && res.ok) {
        APP.vault = res.vault;
        APP.serverRev = res.rev || APP.serverRev;
        APP.watcher = res.watcher || APP.watcher;
      }
    } else {
      const savedSettings = Object.assign({}, APP.vault.settings);
      APP.vault = createEmptyVault();
      APP.vault.settings = savedSettings;
      saveLocalStorageVault(APP.vault);
    }
    APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    notify("reset");
  }

  async function clearAccountDataUniversal(accountId, { removeAccount = false } = {}) {
    const aid = String(accountId || "").trim();
    if (!aid) throw new Error("Missing account ID");

    if (APP.serverMode) {
      const resp = await fetch("/api/account/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ accountId: aid, removeAccount: Boolean(removeAccount) }),
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to clear account data");
      if (res.vault) {
        APP.vault = res.vault;
        APP.serverRev = res.rev || APP.serverRev;
      }
      if ((removeAccount || aid.startsWith("FA_")) && APP.scope && APP.scope.kind === "account" && APP.scope.value === aid) {
        APP.scope = { kind: "all", value: "all", label: "All Accounts" };
      }
      notify("update");
      return res.cleared;
    }

    // Standalone file:// mode parity
    const accts = APP.vault.accounts || {};
    const acct = accts[aid];
    if (!acct) throw new Error(`Account not found: ${aid}`);
    const acctName = String(acct.name || aid);

    const oldPos = APP.vault.positions || [];
    APP.vault.positions = oldPos.filter((p) => !p || p.accountId !== aid);
    const removedPositions = oldPos.length - APP.vault.positions.length;

    const oldTxs = APP.vault.transactions || [];
    APP.vault.transactions = oldTxs.filter((t) => !t || t.accountId !== aid);
    const removedTransactions = oldTxs.length - APP.vault.transactions.length;

    const oldOrd = APP.vault.orders || [];
    APP.vault.orders = oldOrd.filter((o) => !o || o.accountId !== aid);
    const removedOrders = oldOrd.length - APP.vault.orders.length;

    const oldBh = APP.vault.balanceHistory || [];
    APP.vault.balanceHistory = oldBh.filter((pt) => !pt || pt.accountId !== aid);
    const removedBalancePoints = oldBh.length - APP.vault.balanceHistory.length;

    const newSnaps = [];
    for (const snap of (APP.vault.positionSnapshots || [])) {
      if (!snap || typeof snap !== "object") continue;
      if (snap.accounts && Object.prototype.hasOwnProperty.call(snap.accounts, aid)) {
        const rem = {};
        let tot = 0;
        for (const [k, v] of Object.entries(snap.accounts)) {
          if (k !== aid) { rem[k] = v; tot += Number(v || 0); }
        }
        const keys = Object.keys(rem).sort();
        if (keys.length) {
          newSnaps.push(Object.assign({}, snap, { accounts: rem, totalValue: +tot.toFixed(2), key: `${snap.date || ""}|${keys.join(",")}` }));
        }
      } else {
        newSnaps.push(snap);
      }
    }
    APP.vault.positionSnapshots = newSnaps;

    let removedStatements = 0;
    const newStmts = [];
    for (const st of (APP.vault.statements || [])) {
      if (!st || !Array.isArray(st.accounts)) { newStmts.push(st); continue; }
      if (st.accounts.some((sa) => sa && sa.accountId === aid)) {
        const remSa = st.accounts.filter((sa) => !sa || sa.accountId !== aid);
        if (remSa.length) {
          const beg = remSa.reduce((s, sa) => s + Number(sa.beginningValue || 0), 0);
          const end = remSa.reduce((s, sa) => s + Number(sa.endingValue || 0), 0);
          newStmts.push(Object.assign({}, st, { accounts: remSa, beginningValue: +beg.toFixed(2), endingValue: +end.toFixed(2) }));
        } else {
          removedStatements++;
        }
      } else {
        newStmts.push(st);
      }
    }
    APP.vault.statements = newStmts;

    let keptShell = true;
    if (aid.startsWith("FA_")) {
      APP.vault.fixedAssets = (APP.vault.fixedAssets || []).filter((a) => !a || a.id !== aid);
      if (typeof syncFixedAssetsIntoVaultClient === "function") syncFixedAssetsIntoVaultClient(APP.vault);
      keptShell = false;
    } else if (removeAccount) {
      delete accts[aid];
      keptShell = false;
    } else {
      acct.currentValue = 0;
      acct.cashValue = 0;
      acct.investedValue = 0;
      acct.costBasis = 0;
      acct.dayGain = 0;
      acct.totalGain = 0;
      acct.asOf = "";
      delete acct.dayPrevDate;
      delete acct.dayGainSource;
      delete acct.valuationSource;
      acct.clearedAt = new Date().toISOString();
    }

    if (!keptShell && APP.scope && APP.scope.kind === "account" && APP.scope.value === aid) {
      APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    }
    saveLocalStorageVault(APP.vault);
    notify("update");
    return {
      accountId: aid,
      accountName: acctName,
      removedPositions,
      removedTransactions,
      removedOrders,
      removedBalancePoints,
      removedStatements,
      keptShell,
    };
  }

  async function saveSnapTradeConfig(payload) {
    const resp = await fetch("/api/snaptrade/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error(res.error || "Failed to save SnapTrade config");
    APP.snaptrade = res.snaptrade;
    notify("snaptrade-config");
    return res.snaptrade;
  }

  async function requestSnapTradeConnectUrl(broker = undefined) {
    const body = broker !== undefined ? { broker } : {};
    const resp = await fetch("/api/snaptrade/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error(res.error || "Failed to generate SnapTrade OAuth link");
    APP.snaptrade = res.snaptrade || APP.snaptrade;
    return res.redirectURI;
  }

  async function syncSnapTradeNow() {
    const resp = await fetch("/api/snaptrade/sync", { method: "POST" });
    const res = await resp.json();
    if (res && res.snaptrade) APP.snaptrade = res.snaptrade;
    if (!resp.ok || !res.ok) throw new Error(res.error || "SnapTrade sync failed");
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
    }
    notify("snaptrade-sync-start");
    if (APP.snaptrade && APP.snaptrade.syncing) {
      scheduleFastPoll();
    }
    return res;
  }

  async function disconnectSnapTrade() {
    const resp = await fetch("/api/snaptrade/disconnect", { method: "POST" });
    const res = await resp.json();
    if (res && res.snaptrade) APP.snaptrade = res.snaptrade;
    notify("snaptrade-disconnect");
    return APP.snaptrade;
  }

  async function savePlaidConfig(payload) {
    const resp = await fetch("/api/plaid/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to save Plaid config");
    APP.plaid = res.plaid;
    notify("plaid-config");
    return res.plaid;
  }

  async function startPlaidHostedLink(relinkItemId = "") {
    const body = relinkItemId ? { relinkItemId } : {};
    const resp = await fetch("/api/plaid/link/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const res = await resp.json();
    if (res && res.plaid) APP.plaid = res.plaid;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to start Plaid Hosted Link");
    notify("plaid-config");
    wasPlaidLinking = true;
    scheduleFastPoll(2000);
    return res;
  }

  async function pollPlaidLinkNow() {
    const resp = await fetch("/api/plaid/link/poll", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ autoSync: true }),
    });
    const res = await resp.json();
    if (res && res.plaid) APP.plaid = res.plaid;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to check Plaid link status");
    notify("plaid-config");
    if (APP.plaid && (APP.plaid.syncing || (APP.plaid.pendingLink && APP.plaid.pendingLink.active))) {
      scheduleFastPoll(1000);
    }
    return res;
  }

  async function syncPlaidNow(fullResync = false) {
    const resp = await fetch("/api/plaid/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fullResync: Boolean(fullResync) }),
    });
    const res = await resp.json();
    if (res && res.plaid) APP.plaid = res.plaid;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Plaid sync failed");
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
    }
    notify("plaid-sync-start");
    if (APP.plaid && APP.plaid.syncing) {
      wasPlaidSyncing = true;
      scheduleFastPoll(1000);
    }
    return res;
  }

  async function removePlaidItem(itemId) {
    const resp = await fetch("/api/plaid/item/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ itemId }),
    });
    const res = await resp.json();
    if (res && res.plaid) APP.plaid = res.plaid;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to unlink Plaid institution");
    notify("plaid-config");
    return APP.plaid;
  }

  async function disconnectPlaid() {
    const resp = await fetch("/api/plaid/disconnect", { method: "POST" });
    const res = await resp.json();
    if (res && res.plaid) APP.plaid = res.plaid;
    notify("plaid-disconnect");
    return APP.plaid;
  }

  function _apiErrorMessage(resp, res, fallback) {
    if (resp && resp.status === 404) {
      return "Local MyNetWorth backend is running an older version. Close and relaunch the MyNetWorth app to activate Cloud & Wi-Fi Sync.";
    }
    return (res && res.error) || fallback;
  }

  async function saveGDriveConfig(payload) {
    const resp = await fetch("/api/gdrive/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to save Google Drive settings"));
    if (res.gdrive) APP.gdrive = res.gdrive;
    notify("gdrive-config");
    return APP.gdrive;
  }

  async function startGDriveOAuth() {
    const resp = await fetch("/api/gdrive/oauth/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.gdrive) APP.gdrive = res.gdrive;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to start Google Sign-In"));
    notify("gdrive-config");
    wasGDriveOAuthPending = true;
    scheduleFastPoll(1800);
    return res;
  }

  async function exchangeGDriveManualCode(code) {
    const resp = await fetch("/api/gdrive/oauth/exchange", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: String(code || "").trim() }),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.gdrive) APP.gdrive = res.gdrive;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to complete Google Sign-In"));
    notify("gdrive-config");
    if (APP.gdrive && APP.gdrive.syncing) {
      wasGDriveSyncing = true;
      scheduleFastPoll(900);
    }
    return APP.gdrive;
  }

  async function syncGDriveNow(force = false) {
    const resp = await fetch("/api/gdrive/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: Boolean(force) }),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.gdrive) APP.gdrive = res.gdrive;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Google Drive sync failed"));
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      applyVaultSettingsToUI(APP.vault, { forceAll: true });
    }
    notify("gdrive-sync-start");
    if (APP.gdrive && APP.gdrive.syncing) {
      wasGDriveSyncing = true;
      scheduleFastPoll(900);
    }
    return res;
  }

  async function disconnectGDrive(deleteRemote = false) {
    const resp = await fetch("/api/gdrive/disconnect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ deleteRemote: Boolean(deleteRemote) }),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.gdrive) APP.gdrive = res.gdrive;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to disconnect Google Drive"));
    notify("gdrive-disconnect");
    return APP.gdrive;
  }

  async function saveWifiSyncConfig(payload) {
    const resp = await fetch("/api/wifi-sync/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to save Home Wi-Fi Sync settings"));
    if (res.wifiSync) APP.wifiSync = res.wifiSync;
    notify("wifi-config");
    return APP.wifiSync;
  }

  async function generateWifiSyncKey() {
    const resp = await fetch("/api/wifi-sync/generate-key", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to generate pairing key"));
    return String(res.passphrase || "");
  }

  async function fetchWifiPairingCode() {
    const resp = await fetch("/api/wifi-sync/pairing-code", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to build pairing code"));
    return res;
  }

  async function discoverWifiPeers() {
    const resp = await fetch("/api/wifi-sync/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ timeoutSec: 1.2 }),
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Home Wi-Fi scan failed"));
    if (res.wifiSync) APP.wifiSync = res.wifiSync;
    return Array.isArray(res.peers) ? res.peers : [];
  }

  async function pingWifiPeer(peerUrl) {
    const resp = await fetch("/api/wifi-sync/ping", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(peerUrl ? { peerUrl } : {}),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.wifiSync) APP.wifiSync = res.wifiSync;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Peer connection test failed"));
    notify("wifi-config");
    return res;
  }

  async function syncWifiPeerNow(peerUrl = "") {
    const resp = await fetch("/api/wifi-sync/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(peerUrl ? { peerUrl } : {}),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.wifiSync) APP.wifiSync = res.wifiSync;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Home Wi-Fi sync failed"));
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      applyVaultSettingsToUI(APP.vault, { forceAll: true });
    }
    notify("wifi-sync-start");
    if (APP.wifiSync && APP.wifiSync.syncing) {
      wasWifiSyncing = true;
      scheduleFastPoll(800);
    }
    return res;
  }

  async function disconnectWifiSync() {
    const resp = await fetch("/api/wifi-sync/disconnect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.wifiSync) APP.wifiSync = res.wifiSync;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to reset Home Wi-Fi Sync"));
    notify("wifi-disconnect");
    return APP.wifiSync;
  }

  async function saveGitHubSyncConfig(payload) {
    const resp = await fetch("/api/github-sync/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json().catch(() => ({}));
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to save GitHub Sync settings"));
    if (res.githubSync) APP.githubSync = res.githubSync;
    notify("github-config");
    return APP.githubSync;
  }

  async function syncGitHubNow(force = false, mode = "merge") {
    const resp = await fetch("/api/github-sync/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: Boolean(force), mode: String(mode || "merge") }),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.githubSync) APP.githubSync = res.githubSync;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "GitHub sync failed"));
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      applyVaultSettingsToUI(APP.vault, { forceAll: true });
    }
    notify("github-sync-start");
    if (APP.githubSync && APP.githubSync.syncing) {
      wasGitHubSyncing = true;
      githubSyncUserInitiated = true;
      scheduleFastPoll(900);
    }
    return res;
  }

  async function disconnectGitHubSync(deleteRemote = false) {
    const resp = await fetch("/api/github-sync/disconnect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ deleteRemote: Boolean(deleteRemote) }),
    });
    const res = await resp.json().catch(() => ({}));
    if (res && res.githubSync) APP.githubSync = res.githubSync;
    if (!resp.ok || !res.ok) throw new Error(_apiErrorMessage(resp, res, "Failed to disconnect GitHub Sync"));
    notify("github-disconnect");
    return APP.githubSync;
  }

  async function saveAiConfigApi(payload) {
    const resp = await fetch("/api/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to save AI settings");
    if (res.ai) APP.ai = res.ai;
    notify("ai-config");
    return APP.ai;
  }

  async function disconnectAiApi() {
    const resp = await fetch("/api/ai/disconnect", { method: "POST" });
    const res = await resp.json();
    if (res && res.ai) APP.ai = res.ai;
    notify("ai-config");
    return APP.ai;
  }

  async function fetchTradingMetricsApi(payload) {
    const resp = await fetch("/api/trading/metrics", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to compute trading metrics");
    if (res.ai) APP.ai = res.ai;
    return res;
  }

  async function runTradingAiAnalysisApi(payload, { wait = false } = {}) {
    const url = wait ? "/api/trading/ai-analyze?wait=1" : "/api/trading/ai-analyze";
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const res = await resp.json();
    if (res && res.ai) APP.ai = res.ai;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "AI trading analysis failed");
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      if (res.report && res.report.id) APP.trAiActiveReportId = res.report.id;
      notify("server-sync");
      return res;
    }
    wasAiAnalyzing = true;
    lastAiJobKind = "analyze";
    notify("ai-analyze-start");
    if (APP.ai && APP.ai.analyzing) {
      scheduleFastPoll(900);
    }
    return res;
  }

  async function translateAiReportApi(reportId, targetLanguage, { wait = false } = {}) {
    const url = wait ? "/api/trading/ai-report/translate?wait=1" : "/api/trading/ai-report/translate";
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: reportId, targetLanguage: targetLanguage || (APP.lang === "zh" ? "zh" : "en") }),
    });
    const res = await resp.json();
    if (res && res.ai) APP.ai = res.ai;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "AI report translation failed");
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      if (res.report && res.report.id) APP.trAiActiveReportId = res.report.id;
      notify("server-sync");
      return res;
    }
    wasAiAnalyzing = true;
    lastAiJobKind = "translate";
    notify("ai-analyze-start");
    if (APP.ai && APP.ai.analyzing) {
      scheduleFastPoll(900);
    }
    return res;
  }

  async function stopTradingAiAnalysisApi() {
    const resp = await fetch("/api/trading/ai-stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const res = await resp.json();
    if (res && res.ai) APP.ai = res.ai;
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to stop AI analysis");
    wasAiAnalyzing = false;
    lastAiJobKind = "analyze";
    notify("ai-config");
    return res;
  }

  async function deleteAiReportApi(reportId) {
    if (!APP.serverMode) {
      APP.vault.aiTradingReports = (APP.vault.aiTradingReports || []).filter((r) => r && r.id !== reportId);
      saveLocalStorageVault(APP.vault);
      notify("update");
      return { ok: true, removed: true };
    }
    const resp = await fetch("/api/trading/ai-report/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: reportId }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error((res && res.error) || "Failed to delete report");
    if (res.vault) {
      APP.vault = res.vault;
      APP.serverRev = res.rev || APP.serverRev;
      notify("update");
    }
    return res;
  }

  async function refreshMarketQuotes() {
    if (!APP.serverMode) throw new Error("Live quote refresh requires local server mode.");
    const resp = await fetch("/api/quotes/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    if (data.extQuotes) APP.extQuotes = data.extQuotes;
    if (data.vault) {
      APP.vault = data.vault;
      APP.serverRev = data.rev || APP.serverRev;
      notify("quotes-refresh");
    }
    return data;
  }

  async function saveExtQuoteConfig(autoSyncMinutes) {
    const mins = Math.max(0, Math.min(1440, Math.round(Number(autoSyncMinutes || 0))));
    APP.extQuoteAutoSyncMinutes = mins;
    APP.vault.settings = Object.assign({}, APP.vault.settings, { extQuoteAutoSyncMinutes: mins });
    if (!APP.serverMode) {
      saveLocalStorageVault(APP.vault);
      notify("ext-quote-config");
      return { enabled: false, autoSyncMinutes: mins };
    }
    const resp = await fetch("/api/quotes/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ autoSyncMinutes: mins }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    if (data.rev) APP.serverRev = data.rev;
    if (data.extQuotes) {
      APP.extQuotes = data.extQuotes;
      APP.extQuoteAutoSyncMinutes = Number(data.extQuotes.autoSyncMinutes || 0);
    }
    notify("ext-quote-config");
    return APP.extQuotes;
  }

  async function fetchFedBenchmarks() {
    if (!APP.serverMode) return null;
    try {
      const resp = await fetch("/api/fed/benchmarks");
      if (!resp.ok) return null;
      const data = await resp.json();
      if (data && data.ok && data.fedBenchmarks) {
        APP.fedBenchmarks = data.fedBenchmarks;
        APP.fedRev = data.fedBenchmarks.rev || APP.fedRev;
        if (typeof renderUsNetWorthRank === "function") renderUsNetWorthRank();
        if (typeof usRankChart !== "undefined" && usRankChart) usRankChart.draw(true);
        return data.fedBenchmarks;
      }
    } catch (_) {}
    return null;
  }

  async function refreshFedBenchmarks(forceScf = false) {
    if (!APP.serverMode) throw new Error("Automatic Federal Reserve updates require local server mode.");
    const resp = await fetch(`/api/fed/refresh${forceScf ? "?force=1" : ""}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await resp.json();
    if (data && data.fedBenchmarks) {
      APP.fedBenchmarks = data.fedBenchmarks;
      APP.fedRev = data.fedBenchmarks.rev || APP.fedRev;
      if (typeof renderUsNetWorthRank === "function") renderUsNetWorthRank();
      if (typeof usRankChart !== "undefined" && usRankChart) usRankChart.draw(true);
    }
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data.fedBenchmarks;
  }

  async function estimateFixedAssetApi(payload) {
    const resp = await fetch("/api/fixed-assets/estimate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data.estimate;
  }

  async function decodeVinApi(vin) {
    const resp = await fetch("/api/fixed-assets/decode-vin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ vin }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data.vehicle;
  }

  async function fetchVehicleModelsApi(make, year) {
    try {
      const resp = await fetch(`/api/fixed-assets/models?make=${encodeURIComponent(make)}&year=${encodeURIComponent(year)}`);
      if (!resp.ok) return [];
      const data = await resp.json();
      return (data && data.ok && Array.isArray(data.models)) ? data.models : [];
    } catch (_) {
      return [];
    }
  }

  async function saveFixedAssetUniversal(rawAsset) {
    if (APP.serverMode) {
      const resp = await fetch("/api/fixed-assets/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ asset: rawAsset }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      if (data.vault) {
        APP.vault = data.vault;
        APP.serverRev = data.rev || APP.serverRev;
      }
      notify("fixed-assets");
      return data.asset;
    }
    const asset = normalizeFixedAssetClient(rawAsset);
    if (!Array.isArray(APP.vault.fixedAssets)) APP.vault.fixedAssets = [];
    const idx = APP.vault.fixedAssets.findIndex((a) => a && a.id === asset.id);
    if (idx >= 0) APP.vault.fixedAssets[idx] = asset;
    else APP.vault.fixedAssets.push(asset);
    syncFixedAssetsIntoVaultClient(APP.vault);
    saveLocalStorageVault(APP.vault);
    notify("fixed-assets");
    return asset;
  }

  async function deleteFixedAssetUniversal(assetId) {
    if (APP.serverMode) {
      const resp = await fetch("/api/fixed-assets/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: assetId }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      if (data.vault) {
        APP.vault = data.vault;
        APP.serverRev = data.rev || APP.serverRev;
      }
      notify("fixed-assets");
      return true;
    }
    APP.vault.fixedAssets = (APP.vault.fixedAssets || []).filter((a) => a && a.id !== assetId);
    syncFixedAssetsIntoVaultClient(APP.vault);
    saveLocalStorageVault(APP.vault);
    notify("fixed-assets");
    return true;
  }

  async function refreshFixedAssetsUniversal(assetId = null) {
    if (APP.serverMode) {
      const resp = await fetch("/api/fixed-assets/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(assetId ? { id: assetId } : {}),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      if (data.vault) {
        APP.vault = data.vault;
        APP.serverRev = data.rev || APP.serverRev;
      }
      notify("fixed-assets");
      return data;
    }
    let updated = 0;
    const list = APP.vault.fixedAssets || [];
    for (let i = 0; i < list.length; i++) {
      const a = list[i];
      if (!a || (assetId && a.id !== assetId)) continue;
      if (a.kind === "car") {
        const est = estimateCarClient(Object.assign({}, a.valuationMeta || {}, { purchasePrice: a.purchasePrice, purchaseDate: a.purchaseDate }));
        list[i] = normalizeFixedAssetClient(Object.assign({}, a, { estimatedValue: est.estimatedValue, asOf: est.asOf, valuationSource: est.valuationSource, valuationMeta: est.valuationMeta, history: est.history, valuationMode: "auto" }));
        updated++;
      } else if (a.kind === "house") {
        const est = estimateHouseClientFallback(Object.assign({}, a.valuationMeta || {}, { purchasePrice: a.purchasePrice, purchaseDate: a.purchaseDate }));
        list[i] = normalizeFixedAssetClient(Object.assign({}, a, { estimatedValue: est.estimatedValue, asOf: est.asOf, valuationSource: est.valuationSource, valuationMeta: est.valuationMeta, history: est.history, valuationMode: "auto" }));
        updated++;
      }
    }
    syncFixedAssetsIntoVaultClient(APP.vault);
    saveLocalStorageVault(APP.vault);
    notify("fixed-assets");
    return { ok: true, updated };
  }

  async function setGlobalIncludeFixedAssets(includeOn) {
    const on = Boolean(includeOn);
    APP.includeFixedAssets = on;
    APP.vault.settings = Object.assign({}, APP.vault.settings, { includeFixedAssetsInNetWorth: on });
    // Optimistically sync client vault immediately so KPIs, charts & rail update in <15ms
    syncFixedAssetsIntoVaultClient(APP.vault);
    // If the currently isolated account was a fixed asset that just got hidden, return scope to All Accounts
    if (!on && APP.scope && APP.scope.kind === "account" && String(APP.scope.value || "").startsWith("FA_")) {
      APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    }
    notify("fixed-assets");
    if (APP.serverMode) {
      await persistVault({ replaceFull: false, settingsOnly: true });
    } else {
      saveLocalStorageVault(APP.vault);
    }
    return on;
  }

  let fastPollTimer = null;
  let wasSnapSyncing = false;
  let wasPlaidSyncing = false;
  let wasPlaidLinking = false;
  let wasGDriveSyncing = false;
  let wasGDriveOAuthPending = false;
  let wasWifiSyncing = false;
  let wasGitHubSyncing = false;
  let githubSyncUserInitiated = false;
  let wasAppUpdateChecking = false;
  let wasAppUpdateDownloading = false;
  let appUpdateSilentCheck = false;
  let appUpdateAutoInstallPending = false;
  let wasImporting = false;
  let wasAiAnalyzing = false;
  let lastAiJobKind = "analyze";
  let pollInFlight = false;

  function getInstalledAndroidVersionInfo() {
    let versionCode = Number((APP.appUpdate && APP.appUpdate.currentVersionCode) || 0);
    let versionName = String((APP.appUpdate && APP.appUpdate.currentVersionName) || "").trim();
    try {
      if (typeof window !== "undefined" && window.MyNetWorthAndroid) {
        if (typeof window.MyNetWorthAndroid.getAppVersionCode === "function") {
          const c = Number(window.MyNetWorthAndroid.getAppVersionCode());
          if (Number.isFinite(c) && c > 0) versionCode = c;
        }
        if (typeof window.MyNetWorthAndroid.getAppVersion === "function") {
          const v = String(window.MyNetWorthAndroid.getAppVersion() || "").trim();
          if (v) versionName = v;
        }
      }
    } catch (_) {}
    return { versionCode, versionName };
  }

  function triggerAndroidApkInstall(apkPath) {
    const p = String(apkPath || (APP.appUpdate && APP.appUpdate.downloadedApkPath) || "").trim();
    if (!p) {
      showToast("No downloaded APK ready to install yet.", "err", 3800);
      return { ok: false, error: "No downloaded APK path." };
    }
    try {
      if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.installApk === "function") {
        const raw = window.MyNetWorthAndroid.installApk(p);
        const parsed = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {});
        if (parsed && parsed.ok) {
          if (parsed.status === "permission_required") {
            showToast("Enable 'Install unknown apps' for MyNetWorth — installation will resume automatically.", "info", 5600);
          } else {
            showToast("Opening Android installer… Tap Update to upgrade in place.", "ok", 4800);
          }
          return parsed;
        }
        const err = (parsed && parsed.error) || "Could not launch Android package installer.";
        showToast(err, "err", 5200);
        return { ok: false, error: err };
      }
    } catch (err) {
      const msg = (err && err.message) || "Could not launch Android package installer.";
      showToast(msg, "err", 5200);
      return { ok: false, error: msg };
    }
    // Fallback outside native Android bridge: open GitHub release page
    const relUrl = (APP.appUpdate && (APP.appUpdate.downloadUrl || APP.appUpdate.releaseUrl)) || "";
    if (relUrl) window.open(relUrl, "_blank", "noopener,noreferrer");
    return { ok: false, error: "Android installer bridge unavailable." };
  }

  async function checkAndroidAppUpdate({ silent = false, asyncMode = true } = {}) {
    if (!APP.serverMode) return null;
    appUpdateSilentCheck = Boolean(silent);
    const ver = getInstalledAndroidVersionInfo();
    const url = asyncMode ? "/api/android/update/check?async=1" : "/api/android/update/check";
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ver),
    });
    const data = await resp.json().catch(() => ({}));
    if (data && data.appUpdate) {
      APP.appUpdate = data.appUpdate;
      wasAppUpdateChecking = Boolean(data.appUpdate.checking);
      notify("app-update");
    }
    if (!resp.ok) {
      throw new Error((data && data.error) || `Update check failed (HTTP ${resp.status})`);
    }
    if (wasAppUpdateChecking) {
      scheduleFastPoll(450);
    } else if (!silent && APP.appUpdate) {
      if (APP.appUpdate.lastError) {
        showToast(`Update check failed: ${APP.appUpdate.lastError}`, "err", 5200);
      } else if (APP.appUpdate.updateAvailable) {
        showToast(`New Android APK available: v${APP.appUpdate.latestVersionName}`, "ok", 4600);
      } else {
        showToast(`MyNetWorth is up to date (v${ver.versionName || APP.appUpdate.latestVersionName || "1.0.0"}).`, "ok", 3400);
      }
    }
    return data.appUpdate || null;
  }

  async function downloadAndroidAppUpdate({ autoInstall = true } = {}) {
    if (!APP.serverMode) return null;
    const ver = getInstalledAndroidVersionInfo();
    appUpdateAutoInstallPending = Boolean(autoInstall);
    const resp = await fetch("/api/android/update/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ver),
    });
    const data = await resp.json().catch(() => ({}));
    if (data && data.appUpdate) {
      APP.appUpdate = data.appUpdate;
      wasAppUpdateDownloading = Boolean(data.appUpdate.downloading);
      notify("app-update");
    }
    if (!resp.ok) {
      appUpdateAutoInstallPending = false;
      throw new Error((data && data.error) || `APK download failed (HTTP ${resp.status})`);
    }
    if (wasAppUpdateDownloading) {
      scheduleFastPoll(350);
    } else if (APP.appUpdate && APP.appUpdate.downloadedApkPath && appUpdateAutoInstallPending) {
      appUpdateAutoInstallPending = false;
      triggerAndroidApkInstall(APP.appUpdate.downloadedApkPath);
    }
    return data.appUpdate || null;
  }

  async function cancelAndroidAppUpdateDownload() {
    if (!APP.serverMode) return null;
    appUpdateAutoInstallPending = false;
    const resp = await fetch("/api/android/update/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await resp.json().catch(() => ({}));
    if (data && data.appUpdate) {
      APP.appUpdate = data.appUpdate;
      wasAppUpdateDownloading = Boolean(data.appUpdate.downloading);
      notify("app-update");
    }
    return data.appUpdate || null;
  }

  function formatGitHubSyncSummary(gs) {
    if (!gs || typeof gs !== "object") return "GitHub sync complete.";
    const act = gs.action || gs.mode || "";
    const repo = gs.fullRepo || "GitHub";
    const accts = Number(gs.accountsCount || 0);
    const txs = Number(gs.transactionsCount || 0);
    if (act === "pulled_override") return `Replaced local data & settings from GitHub ${repo} (${accts} account(s), ${txs.toLocaleString("en-US")} txs — GitHub untouched).`;
    if (act === "up_to_date") return `GitHub (${repo}) is already up to date (${accts} account(s)).`;
    if (act === "initial_upload") return `Uploaded encrypted vault to GitHub ${repo} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "merged_both") return `Merged multi-device changes with GitHub ${repo} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "pulled") return `Pulled encrypted updates from GitHub ${repo} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "pushed") return `Pushed encrypted updates to GitHub ${repo} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    return `GitHub sync complete (${accts} account(s)).`;
  }

  function formatWifiSyncSummary(ws) {
    if (!ws || typeof ws !== "object") return "Home Wi-Fi sync complete.";
    const act = ws.action || "";
    const peer = ws.peerName || ws.peerUrl || "peer";
    const accts = Number(ws.accountsCount || 0);
    const txs = Number(ws.transactionsCount || 0);
    if (act === "up_to_date") return `Already up to date with ${peer} (${accts} account(s)).`;
    if (act === "merged_both") return `Merged changes both ways with ${peer} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "pulled") return `Pulled encrypted updates from ${peer} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "pushed") return `Pushed encrypted updates to ${peer} (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    return `Home Wi-Fi sync complete with ${peer} (${accts} account(s)).`;
  }

  function formatGDriveSyncSummary(gs) {
    if (!gs || typeof gs !== "object") return "Cloud sync complete.";
    const act = gs.action || gs.mode || "";
    const accts = Number(gs.accountsCount || 0);
    const txs = Number(gs.transactionsCount || 0);
    if (act === "up_to_date") return `Google Drive is already up to date (${accts} account(s)).`;
    if (act === "initial_upload") return `Encrypted vault uploaded to Google Drive (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "merged_both") return `Merged Desktop & mobile changes (${accts} account(s), ${txs.toLocaleString("en-US")} txs) and updated Google Drive.`;
    if (act === "pulled") return `Pulled & merged encrypted updates from Google Drive (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    if (act === "pushed") return `Pushed encrypted updates to Google Drive (${accts} account(s), ${txs.toLocaleString("en-US")} txs).`;
    return `Google Drive sync complete (${accts} account(s)).`;
  }

  function applyVaultSettingsToUI(vault, { forceAll = false, prevSettings = null } = {}) {
    if (APP.scope && APP.scope.kind === "account" && !(vault && vault.accounts && vault.accounts[APP.scope.value])) {
      APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    }
    const s = (vault && vault.settings && typeof vault.settings === "object") ? vault.settings : null;
    if (!s) return;
    if (forceAll && saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    const prev = (prevSettings && typeof prevSettings === "object") ? prevSettings : null;
    const shouldApply = (key) => {
      if (forceAll) return true;
      if (saveTimer) return false;
      if (!prev) return true;
      try {
        return JSON.stringify(prev[key]) !== JSON.stringify(s[key]);
      } catch (_) {
        return prev[key] !== s[key];
      }
    };
    if (shouldApply("theme") && typeof s.theme === "string" && s.theme && s.theme !== APP.theme && typeof applyTheme === "function") {
      applyTheme(s.theme);
    }
    if (shouldApply("language") && (s.language === "zh" || s.language === "en") && s.language !== APP.lang && typeof applyLang === "function") {
      applyLang(s.language, { silent: true });
    }
    if (shouldApply("privacyMode") && typeof s.privacyMode === "boolean" && s.privacyMode !== APP.privacyMode && typeof applyPrivacy === "function") {
      applyPrivacy(s.privacyMode);
    }
    if (shouldApply("hideAccountNames") && typeof s.hideAccountNames === "boolean" && s.hideAccountNames !== APP.hideAccountNames && typeof applyHideAccountNames === "function") {
      applyHideAccountNames(s.hideAccountNames);
    }
    if (shouldApply("defaultTimeframe") && typeof s.defaultTimeframe === "string" && s.defaultTimeframe && s.defaultTimeframe !== APP.timeframe) {
      APP.timeframe = s.defaultTimeframe;
      document.querySelectorAll(".tf-btn, .m-tf-btn").forEach((b) => b.classList.toggle("active", b.dataset.tf === APP.timeframe));
    }
    if (shouldApply("chartMode") && typeof s.chartMode === "string" && s.chartMode && s.chartMode !== APP.nwMode) {
      APP.nwMode = s.chartMode;
      document.querySelectorAll("#nw-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === APP.nwMode));
    }
    if (shouldApply("chartScale") && typeof s.chartScale === "string" && s.chartScale && s.chartScale !== APP.nwScale) {
      APP.nwScale = s.chartScale;
      document.querySelectorAll("#nw-scale-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.scale === APP.nwScale));
    }
    if (shouldApply("flowMode") && typeof s.flowMode === "string" && s.flowMode && s.flowMode !== APP.flowMode) {
      APP.flowMode = s.flowMode;
      document.querySelectorAll("#flow-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.flow === APP.flowMode));
    }
    if (shouldApply("railGroupBy") && typeof s.railGroupBy === "string") {
      const nextRail = s.railGroupBy === "institution" ? "institution" : "tax";
      if (nextRail !== APP.railGroupBy) {
        APP.railGroupBy = nextRail;
        document.querySelectorAll("#rail-group-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.railGrp === APP.railGroupBy));
      }
    }
    if (shouldApply("rankAgeGroup") && typeof s.rankAgeGroup === "string" && typeof getUsRankCohort === "function") {
      const nextAge = getUsRankCohort(s.rankAgeGroup).key;
      if (nextAge !== APP.rankAgeGroup) {
        APP.rankAgeGroup = nextAge;
        const rSel = document.getElementById("us-rank-age-sel");
        if (rSel) rSel.value = APP.rankAgeGroup;
      }
    }
    if (shouldApply("rankBasis") && typeof s.rankBasis === "string") {
      const nextBasis = s.rankBasis === "scf" ? "scf" : "dfa";
      if (nextBasis !== APP.rankBasis) {
        APP.rankBasis = nextBasis;
        document.querySelectorAll("#us-rank-basis-group .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.basis === APP.rankBasis));
      }
    }
    if (shouldApply("retirementPlan") && typeof sanitizeRetirementPlan === "function") {
      const nextCust = Boolean(s.retirementPlan && typeof s.retirementPlan === "object");
      const nextPlan = sanitizeRetirementPlan(s.retirementPlan);
      if (nextCust !== APP.retirementPlanCustomized || JSON.stringify(nextPlan) !== JSON.stringify(APP.retirementPlan)) {
        APP.retirementPlanCustomized = nextCust;
        APP.retirementPlan = nextPlan;
        APP.retProjVersion = (APP.retProjVersion || 0) + 1;
        if (typeof syncRetirementInputsFromPlan === "function") syncRetirementInputsFromPlan();
      }
    }
    if (shouldApply("includeFixedAssetsInNetWorth") && typeof s.includeFixedAssetsInNetWorth === "boolean") {
      APP.includeFixedAssets = s.includeFixedAssetsInNetWorth;
      const gfaChk = document.getElementById("fa-global-include-chk");
      if (gfaChk) gfaChk.checked = APP.includeFixedAssets;
    }
    if (shouldApply("spendingCategoryOverrides")) {
      if (s.spendingCategoryOverrides && typeof s.spendingCategoryOverrides === "object" && !Array.isArray(s.spendingCategoryOverrides)) {
        APP.spendCategoryOverrides = Object.assign({}, s.spendingCategoryOverrides);
      } else {
        APP.spendCategoryOverrides = {};
      }
    }
    if (shouldApply("spendingCategoryRules")) {
      if (Array.isArray(s.spendingCategoryRules)) {
        APP.spendCategoryRules = s.spendingCategoryRules.map((r) => Object.assign({}, r));
      } else {
        APP.spendCategoryRules = [];
      }
    }
    if (shouldApply("spendingAnomalyStatuses")) {
      if (s.spendingAnomalyStatuses && typeof s.spendingAnomalyStatuses === "object" && !Array.isArray(s.spendingAnomalyStatuses)) {
        APP.spendAnomalyStatuses = Object.assign({}, s.spendingAnomalyStatuses);
      } else {
        APP.spendAnomalyStatuses = {};
      }
    }
    if (shouldApply("spendingTrustedMerchants")) {
      if (s.spendingTrustedMerchants && typeof s.spendingTrustedMerchants === "object" && !Array.isArray(s.spendingTrustedMerchants)) {
        APP.spendTrustedMerchants = Object.assign({}, s.spendingTrustedMerchants);
      } else {
        APP.spendTrustedMerchants = {};
      }
    }
    if (shouldApply("holdingClassOverrides")) {
      if (s.holdingClassOverrides && typeof s.holdingClassOverrides === "object" && !Array.isArray(s.holdingClassOverrides)) {
        APP.holdingClassOverrides = Object.assign({}, s.holdingClassOverrides);
      } else {
        APP.holdingClassOverrides = {};
      }
    }
    if (shouldApply("extQuoteAutoSyncMinutes") && typeof s.extQuoteAutoSyncMinutes === "number") {
      APP.extQuoteAutoSyncMinutes = s.extQuoteAutoSyncMinutes;
    }
    if (shouldApply("spendingAccountSelection")) {
      if (s.spendingAccountSelection && typeof s.spendingAccountSelection === "object" && !Array.isArray(s.spendingAccountSelection)) {
        APP.spendAcctSelection = Object.assign({}, s.spendingAccountSelection);
      } else {
        APP.spendAcctSelection = {};
      }
      APP.spendAcctSelectionVersion = (APP.spendAcctSelectionVersion || 0) + 1;
    }
    if (shouldApply("spendingInstitutionFilter")) {
      APP.spendInstFilter = (typeof s.spendingInstitutionFilter === "string") ? s.spendingInstitutionFilter : "";
    }
    if (shouldApply("nwPeriodMode") || shouldApply("nwDateStart") || shouldApply("nwDateEnd") || shouldApply("nwAccountIds")) {
      if (typeof s.nwPeriodMode === "string") {
        APP.nwPeriodMode = s.nwPeriodMode;
        APP.nwDateStart = String(s.nwDateStart || "");
        APP.nwDateEnd = String(s.nwDateEnd || "");
        APP.nwAccountIds = Array.isArray(s.nwAccountIds) ? s.nwAccountIds.slice() : null;
        APP.nwFilterVersion = (APP.nwFilterVersion || 0) + 1;
      }
    }
  }

  async function pollServerOnce() {
    if (!APP.serverMode || pollInFlight) return;
    pollInFlight = true;
    try {
      const resp = await fetch(`/api/vault?since=${APP.serverRev}`);
      if (!resp.ok) return;
      const data = await resp.json();
      const prevSyncing = wasSnapSyncing || Boolean(APP.snaptrade && APP.snaptrade.syncing);
      const prevPlaidSyncing = wasPlaidSyncing || Boolean(APP.plaid && APP.plaid.syncing);
      const prevPlaidLinking = wasPlaidLinking || Boolean(APP.plaid && APP.plaid.pendingLink && APP.plaid.pendingLink.active);
      const prevPlaidItems = Number((APP.plaid && APP.plaid.linkedItemsCount) || 0);
      const prevGDriveSyncing = wasGDriveSyncing || Boolean(APP.gdrive && APP.gdrive.syncing);
      const prevGDriveConnected = Boolean(APP.gdrive && APP.gdrive.connected);
      const prevGDriveOAuthPending = wasGDriveOAuthPending || Boolean(APP.gdrive && APP.gdrive.oauthPending);
      const prevWifiSyncing = wasWifiSyncing || Boolean(APP.wifiSync && APP.wifiSync.syncing);
      const prevGitHubSyncing = wasGitHubSyncing || Boolean(APP.githubSync && APP.githubSync.syncing);
      const prevAppUpdChecking = wasAppUpdateChecking || Boolean(APP.appUpdate && APP.appUpdate.checking);
      const prevAppUpdDownloading = wasAppUpdateDownloading || Boolean(APP.appUpdate && APP.appUpdate.downloading);
      const prevImporting = wasImporting || Boolean(APP.importStatus && APP.importStatus.importing);
      const prevAiAnalyzing = wasAiAnalyzing || Boolean(APP.ai && APP.ai.analyzing);
      APP.watcher = data.watcher || APP.watcher;
      APP.snaptrade = data.snaptrade || APP.snaptrade;
      APP.plaid = data.plaid || APP.plaid;
      APP.ai = data.ai || APP.ai;
      APP.gdrive = data.gdrive || APP.gdrive;
      APP.wifiSync = data.wifiSync || APP.wifiSync;
      APP.githubSync = data.githubSync || APP.githubSync;
      if (data.appUpdate) APP.appUpdate = data.appUpdate;
      APP.importStatus = data.importStatus || APP.importStatus;
      if (data.extQuotes) {
        const prevExtNext = APP.extQuotes ? APP.extQuotes.nextSyncAt : null;
        const prevExtMins = APP.extQuotes ? APP.extQuotes.autoSyncMinutes : null;
        const prevExtLast = APP.extQuotes ? APP.extQuotes.lastSyncAt : null;
        const prevExtWin = APP.extQuotes ? APP.extQuotes.inExtendedWindow : null;
        const prevExtActive = APP.extQuotes ? APP.extQuotes.autoSyncActiveNow : null;
        APP.extQuotes = data.extQuotes;
        if (typeof data.extQuotes.autoSyncMinutes === "number") {
          APP.extQuoteAutoSyncMinutes = data.extQuotes.autoSyncMinutes;
        }
        if (
          data.unchanged
          && (
            prevExtNext !== data.extQuotes.nextSyncAt
            || prevExtMins !== data.extQuotes.autoSyncMinutes
            || prevExtLast !== data.extQuotes.lastSyncAt
            || prevExtWin !== data.extQuotes.inExtendedWindow
            || prevExtActive !== data.extQuotes.autoSyncActiveNow
          )
        ) {
          if (typeof renderNextDayEstimate === "function") renderNextDayEstimate();
          if (typeof renderSyncModalState === "function") renderSyncModalState();
        }
      }
      if (data.fedMeta && data.fedMeta.rev && data.fedMeta.rev !== APP.fedRev) {
        fetchFedBenchmarks();
      }
      const nowSyncing = Boolean(APP.snaptrade && APP.snaptrade.syncing);
      const nowPlaidSyncing = Boolean(APP.plaid && APP.plaid.syncing);
      const nowPlaidLinking = Boolean(APP.plaid && APP.plaid.pendingLink && APP.plaid.pendingLink.active);
      const nowPlaidItems = Number((APP.plaid && APP.plaid.linkedItemsCount) || 0);
      const nowGDriveSyncing = Boolean(APP.gdrive && APP.gdrive.syncing);
      const nowGDriveConnected = Boolean(APP.gdrive && APP.gdrive.connected);
      const nowGDriveOAuthPending = Boolean(APP.gdrive && APP.gdrive.oauthPending);
      const nowWifiSyncing = Boolean(APP.wifiSync && APP.wifiSync.syncing);
      const nowGitHubSyncing = Boolean(APP.githubSync && APP.githubSync.syncing);
      const nowAppUpdChecking = Boolean(APP.appUpdate && APP.appUpdate.checking);
      const nowAppUpdDownloading = Boolean(APP.appUpdate && APP.appUpdate.downloading);
      const nowImporting = Boolean(APP.importStatus && APP.importStatus.importing);
      const nowAiAnalyzing = Boolean(APP.ai && APP.ai.analyzing);
      wasSnapSyncing = nowSyncing;
      wasPlaidSyncing = nowPlaidSyncing;
      wasPlaidLinking = nowPlaidLinking;
      wasGDriveSyncing = nowGDriveSyncing;
      wasGDriveOAuthPending = nowGDriveOAuthPending;
      wasWifiSyncing = nowWifiSyncing;
      wasGitHubSyncing = nowGitHubSyncing;
      wasAppUpdateChecking = nowAppUpdChecking;
      wasAppUpdateDownloading = nowAppUpdDownloading;
      wasImporting = nowImporting;
      wasAiAnalyzing = nowAiAnalyzing;

      if (prevAppUpdChecking && !nowAppUpdChecking && APP.appUpdate) {
        const wasSilent = appUpdateSilentCheck;
        appUpdateSilentCheck = false;
        if (typeof renderAndroidUpdateUI === "function") renderAndroidUpdateUI();
        if (!wasSilent) {
          if (APP.appUpdate.lastError) {
            showToast(`Update check failed: ${APP.appUpdate.lastError}`, "err", 5200);
          } else if (APP.appUpdate.updateAvailable) {
            showToast(`New Android APK available: v${APP.appUpdate.latestVersionName}`, "ok", 4600);
          } else {
            showToast(`MyNetWorth is up to date (v${APP.appUpdate.currentVersionName || APP.appUpdate.latestVersionName || "1.0.0"}).`, "ok", 3400);
          }
        }
      } else if (prevAppUpdDownloading && !nowAppUpdDownloading && APP.appUpdate) {
        const wantInstall = appUpdateAutoInstallPending;
        appUpdateAutoInstallPending = false;
        if (typeof renderAndroidUpdateUI === "function") renderAndroidUpdateUI();
        if (APP.appUpdate.lastError) {
          showToast(`APK download failed: ${APP.appUpdate.lastError}`, "err", 5800);
        } else if (APP.appUpdate.downloadedApkPath) {
          if (wantInstall) {
            triggerAndroidApkInstall(APP.appUpdate.downloadedApkPath);
          } else {
            showToast(`APK v${APP.appUpdate.downloadedVersionName || APP.appUpdate.latestVersionName} downloaded and verified!`, "ok", 4500);
          }
        }
      } else if (nowAppUpdChecking || nowAppUpdDownloading) {
        if (typeof renderAndroidUpdateUI === "function") renderAndroidUpdateUI();
      }

      if ((prevGDriveOAuthPending || !prevGDriveConnected) && nowGDriveConnected && !prevGDriveConnected) {
        const em = (APP.gdrive && APP.gdrive.userEmail) ? ` (${APP.gdrive.userEmail})` : "";
        showToast(`Google Drive connected${em}!`, "ok", 4500);
        if (typeof setGDriveFeedback === "function") {
          setGDriveFeedback(`Google Drive connected${em}.${APP.gdrive && APP.gdrive.ready ? " Encrypted sync is ready!" : " Set an Encryption Passphrase to start syncing."}`, "ok");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      }

      if (prevPlaidLinking && !nowPlaidLinking && (nowPlaidItems > prevPlaidItems || nowPlaidSyncing)) {
        showToast("Plaid bank linked! Pulling balances & up to 24 months of transactions…", "ok", 5200);
        if (typeof setPlaidFeedback === "function") {
          setPlaidFeedback("Bank linked via Plaid OAuth! Initial sync started in the background.", "ok");
        }
      }

      if (!data.unchanged && data.vault) {
        const prevImp0 = (APP.vault && Array.isArray(APP.vault.imports) && APP.vault.imports[0]) ? APP.vault.imports[0] : null;
        const prevImpSig = prevImp0 ? `${prevImp0.importedAt || ""}|${prevImp0.filename || ""}|${prevImp0.rowsAdded || 0}` : "";
        const prevWasDemo = Boolean(APP.vault && APP.vault.isDemo);
        const prevSettings = (APP.vault && APP.vault.settings && typeof APP.vault.settings === "object") ? APP.vault.settings : null;
        const syncJustCompleted = Boolean(
          (prevGitHubSyncing && !nowGitHubSyncing)
          || (prevGDriveSyncing && !nowGDriveSyncing)
          || (prevWifiSyncing && !nowWifiSyncing)
        );
        APP.vault = data.vault;
        APP.serverRev = data.rev;
        if (prevAiAnalyzing && !nowAiAnalyzing && APP.ai && APP.ai.lastReportId) {
          APP.trAiActiveReportId = APP.ai.lastReportId;
        }
        applyVaultSettingsToUI(APP.vault, {
          forceAll: syncJustCompleted || (prevWasDemo && !APP.vault.isDemo),
          prevSettings,
        });
        notify("server-sync");
        if (typeof renderSyncModalState === "function") renderSyncModalState();
        if (prevWifiSyncing && !nowWifiSyncing && APP.wifiSync && APP.wifiSync.lastSummary) {
          const wfMsg = formatWifiSyncSummary(APP.wifiSync.lastSummary);
          showToast(wfMsg, "ok", 4600);
          if (typeof setWifiSyncFeedback === "function") setWifiSyncFeedback(wfMsg, "ok");
        } else if (prevGitHubSyncing && !nowGitHubSyncing && APP.githubSync && APP.githubSync.lastSummary) {
          const ghTrigger = String(
            (APP.githubSync.lastSummary && APP.githubSync.lastSummary.trigger)
            || APP.githubSync.lastTrigger
            || ""
          ).toLowerCase();
          const ghSilentBg = !githubSyncUserInitiated && (ghTrigger === "local_change" || ghTrigger === "auto");
          githubSyncUserInitiated = false;
          const ghMsg = formatGitHubSyncSummary(APP.githubSync.lastSummary);
          if (!ghSilentBg) showToast(ghMsg, "ok", 4800);
          if (typeof setGitHubSyncFeedback === "function") setGitHubSyncFeedback(ghMsg, "ok");
        } else if (prevGDriveSyncing && !nowGDriveSyncing && APP.gdrive && APP.gdrive.lastSummary) {
          const gdMsg = formatGDriveSyncSummary(APP.gdrive.lastSummary);
          showToast(gdMsg, "ok", 4800);
          if (typeof setGDriveFeedback === "function") setGDriveFeedback(gdMsg, "ok");
        } else if (prevAiAnalyzing && !nowAiAnalyzing) {
          const isTrJob = lastAiJobKind === "translate";
          lastAiJobKind = "analyze";
          if (APP.ai && APP.ai.lastError) {
            showToast(
              isTrJob ? `AI report translation failed: ${APP.ai.lastError}` : `AI trading analysis failed: ${APP.ai.lastError}`,
              "err",
              6500
            );
          } else {
            showToast(
              isTrJob ? "AI trading report translation is ready!" : "AI trading analysis report is ready!",
              "ok",
              5200
            );
          }
          if (typeof renderTradingAiReportAndStatus === "function") renderTradingAiReportAndStatus();
        } else if (prevImporting && !nowImporting) {
          const ist = APP.importStatus || {};
          const okLines = (ist.lastSummaries || []).map(formatImportSummaryLine);
          const errLines = ist.lastErrors || [];
          const combined = [...okLines, ...errLines].join(" | ");
          if (typeof setImportFeedback === "function" && combined) {
            setImportFeedback(combined, errLines.length && !okLines.length ? "err" : "ok");
          }
          if (okLines.length) showToast(okLines[0], "ok", 5200);
          if (errLines.length) showToast(errLines[0], "err", 5600);
        } else if (prevPlaidSyncing && !nowPlaidSyncing && APP.plaid && APP.plaid.lastSyncSummary) {
          const ps = APP.plaid.lastSyncSummary;
          const instSuffix = (ps.institutions && ps.institutions.length) ? ` (${ps.institutions.join(", ")})` : "";
          const linkedNote = ps.accountsLinked ? ` • ${ps.accountsLinked} merged` : "";
          const msg = `Plaid sync complete${instSuffix}: ${ps.accountCount} account(s)${linkedNote}, ${ps.transactionCount} transaction(s)`;
          showToast(msg, "ok", 5200);
          if (typeof setPlaidFeedback === "function") setPlaidFeedback(msg, "ok");
        } else if (prevSyncing && !nowSyncing && APP.snaptrade && APP.snaptrade.lastSyncSummary) {
          const s = APP.snaptrade.lastSyncSummary;
          const instSuffix = (s.institutions && s.institutions.length) ? ` across ${s.institutions.join(", ")}` : "";
          const msg = `Account sync complete: ${s.accountCount} account(s)${instSuffix}, ${s.positionCount} position(s), ${s.transactionCount} transaction(s)`;
          showToast(msg, "ok", 5200);
          if (typeof setSnapTradeFeedback === "function") setSnapTradeFeedback(msg, "ok");
        } else if (!nowImporting) {
          const latest = (data.vault.imports || [])[0];
          const latestSig = latest ? `${latest.importedAt || ""}|${latest.filename || ""}|${latest.rowsAdded || 0}` : "";
          if (latest && latestSig !== prevImpSig) {
            showToast(`Synced ${latest.filename} (+${(latest.rowsAdded || 0).toLocaleString("en-US")})`, "ok");
          }
        }
      } else if (prevAiAnalyzing && !nowAiAnalyzing) {
        if (APP.ai && APP.ai.lastError) {
          showToast(`AI trading analysis failed: ${APP.ai.lastError}`, "err", 6500);
        } else if (APP.ai && APP.ai.stoppedByUser) {
          showToast("AI trading analysis stopped", "info", 3200);
        }
        if (typeof renderTradingAiReportAndStatus === "function") renderTradingAiReportAndStatus();
      } else if (prevImporting && !nowImporting) {
        const ist = APP.importStatus || {};
        const errLines = ist.lastErrors || [];
        const okLines = (ist.lastSummaries || []).map(formatImportSummaryLine);
        if (errLines.length) {
          showToast(`Import failed: ${errLines[0]}`, "err", 6000);
          if (typeof setImportFeedback === "function") setImportFeedback(errLines.join(" | "), "err");
        } else if (okLines.length) {
          showToast(okLines[0], "ok", 5000);
          if (typeof setImportFeedback === "function") setImportFeedback(okLines.join(" | "), "ok");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (prevPlaidSyncing && !nowPlaidSyncing) {
        if (APP.plaid && APP.plaid.lastSyncError) {
          showToast(`Plaid sync failed: ${APP.plaid.lastSyncError}`, "err", 6500);
          if (typeof setPlaidFeedback === "function") setPlaidFeedback(APP.plaid.lastSyncError, "err");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (prevSyncing && !nowSyncing) {
        if (APP.snaptrade && APP.snaptrade.lastSyncError) {
          const st = APP.snaptrade;
          const hasAuto = Boolean((st.autoSyncMinutes || 0) > 0 || (st.autoSyncMarketOpenMinutes || 0) > 0 || (st.autoSyncMarketClosedMinutes || 0) > 0);
          const retryHint = (hasAuto && st.nextAutoSyncAt)
            ? ` (auto-retry at ${fmtLocalDateTime(st.nextAutoSyncAt)})`
            : "";
          showToast(`Account sync failed: ${st.lastSyncError}${retryHint}`, "err", 6500);
          if (typeof setSnapTradeFeedback === "function") setSnapTradeFeedback(`${st.lastSyncError}${retryHint}`, "err");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (prevWifiSyncing && !nowWifiSyncing) {
        if (APP.wifiSync && APP.wifiSync.lastError) {
          showToast(`Home Wi-Fi sync failed: ${APP.wifiSync.lastError}`, "err", 6000);
          if (typeof setWifiSyncFeedback === "function") setWifiSyncFeedback(APP.wifiSync.lastError, "err");
        } else if (APP.wifiSync && APP.wifiSync.lastSummary) {
          const wfMsg = formatWifiSyncSummary(APP.wifiSync.lastSummary);
          showToast(wfMsg, "ok", 4200);
          if (typeof setWifiSyncFeedback === "function") setWifiSyncFeedback(wfMsg, "ok");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (prevGitHubSyncing && !nowGitHubSyncing) {
        const ghTrigger = String(
          (APP.githubSync && APP.githubSync.lastSummary && APP.githubSync.lastSummary.trigger)
          || (APP.githubSync && APP.githubSync.lastTrigger)
          || ""
        ).toLowerCase();
        const ghSilentBg = !githubSyncUserInitiated && (ghTrigger === "local_change" || ghTrigger === "auto");
        githubSyncUserInitiated = false;
        if (APP.githubSync && APP.githubSync.lastError) {
          if (!ghSilentBg) showToast(`GitHub sync failed: ${APP.githubSync.lastError}`, "err", 6500);
          if (typeof setGitHubSyncFeedback === "function") setGitHubSyncFeedback(APP.githubSync.lastError, "err");
        } else if (APP.githubSync && APP.githubSync.lastSummary) {
          const ghMsg = formatGitHubSyncSummary(APP.githubSync.lastSummary);
          if (!ghSilentBg) showToast(ghMsg, "ok", 4200);
          if (typeof setGitHubSyncFeedback === "function") setGitHubSyncFeedback(ghMsg, "ok");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (prevGDriveSyncing && !nowGDriveSyncing) {
        if (APP.gdrive && APP.gdrive.lastError) {
          showToast(`Cloud sync failed: ${APP.gdrive.lastError}`, "err", 6500);
          if (typeof setGDriveFeedback === "function") setGDriveFeedback(APP.gdrive.lastError, "err");
        } else if (APP.gdrive && APP.gdrive.lastSummary) {
          const gdMsg = formatGDriveSyncSummary(APP.gdrive.lastSummary);
          showToast(gdMsg, "ok", 4200);
          if (typeof setGDriveFeedback === "function") setGDriveFeedback(gdMsg, "ok");
        }
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
      } else if (nowSyncing || nowPlaidSyncing || nowPlaidLinking || nowGDriveSyncing || nowGDriveOAuthPending || nowWifiSyncing || nowGitHubSyncing || nowImporting || nowAiAnalyzing) {
        // Live progress update without triggering heavy chart recompute
        renderHeaderAndStatus();
        if (typeof renderSyncModalState === "function") renderSyncModalState();
        if (nowAiAnalyzing && typeof renderTradingAiReportAndStatus === "function") renderTradingAiReportAndStatus();
      }

      if (nowImporting || nowAppUpdDownloading) {
        scheduleFastPoll(300);
      } else if (nowAppUpdChecking) {
        scheduleFastPoll(500);
      } else if (nowSyncing || nowPlaidSyncing || nowGDriveSyncing || nowWifiSyncing || nowGitHubSyncing || nowAiAnalyzing) {
        scheduleFastPoll(1000);
      } else if (nowPlaidLinking || nowGDriveOAuthPending) {
        scheduleFastPoll(2200);
      } else if (fastPollTimer) {
        clearTimeout(fastPollTimer);
        fastPollTimer = null;
      }
    } catch (_) {
    } finally {
      pollInFlight = false;
    }
  }

  function scheduleFastPoll(delayMs = 1000) {
    if (fastPollTimer) clearTimeout(fastPollTimer);
    fastPollTimer = setTimeout(() => {
      fastPollTimer = null;
      pollServerOnce();
    }, delayMs);
  }

  function startServerPoller() {
    if (!APP.serverMode || pollTimer) return;
    wasSnapSyncing = Boolean(APP.snaptrade && APP.snaptrade.syncing);
    wasPlaidSyncing = Boolean(APP.plaid && APP.plaid.syncing);
    wasPlaidLinking = Boolean(APP.plaid && APP.plaid.pendingLink && APP.plaid.pendingLink.active);
    wasGDriveSyncing = Boolean(APP.gdrive && APP.gdrive.syncing);
    wasGDriveOAuthPending = Boolean(APP.gdrive && APP.gdrive.oauthPending);
    wasWifiSyncing = Boolean(APP.wifiSync && APP.wifiSync.syncing);
    wasGitHubSyncing = Boolean(APP.githubSync && APP.githubSync.syncing);
    wasAppUpdateChecking = Boolean(APP.appUpdate && APP.appUpdate.checking);
    wasAppUpdateDownloading = Boolean(APP.appUpdate && APP.appUpdate.downloading);
    wasImporting = Boolean(APP.importStatus && APP.importStatus.importing);
    wasAiAnalyzing = Boolean(APP.ai && APP.ai.analyzing);
    if (wasImporting || wasAppUpdateDownloading) scheduleFastPoll(300);
    else if (wasAppUpdateChecking) scheduleFastPoll(500);
    else if (wasSnapSyncing || wasPlaidSyncing || wasGDriveSyncing || wasWifiSyncing || wasGitHubSyncing || wasAiAnalyzing) scheduleFastPoll(1000);
    else if (wasPlaidLinking || wasGDriveOAuthPending) scheduleFastPoll(2200);
    pollTimer = setInterval(() => {
      const busy = Boolean(
        (APP.snaptrade && APP.snaptrade.syncing)
        || (APP.plaid && (APP.plaid.syncing || (APP.plaid.pendingLink && APP.plaid.pendingLink.active)))
        || (APP.gdrive && (APP.gdrive.syncing || APP.gdrive.oauthPending))
        || (APP.wifiSync && APP.wifiSync.syncing)
        || (APP.githubSync && APP.githubSync.syncing)
        || (APP.appUpdate && (APP.appUpdate.checking || APP.appUpdate.downloading))
        || (APP.importStatus && APP.importStatus.importing)
        || (APP.ai && APP.ai.analyzing)
      );
      if (document.hidden && !busy) return;
      pollServerOnce();
    }, 4500);
  }
